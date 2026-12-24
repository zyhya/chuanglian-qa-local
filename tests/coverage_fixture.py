import json
from hashlib import sha256
from pathlib import Path
from backend.coverage_audit import digest, design_digest, AXES, analysis_digest

def write(root, project, rows=None, replacement_excerpt=None):
    root=Path(root);project_path=root/'projects'/project
    (project_path/'artifacts/questions.json').write_text(json.dumps(dict(reviewed=True,questions=[],processed_reply_ids=[])))
    contract=json.loads((project_path/'artifacts/coverage_contract.json').read_text())
    rows=rows or [{'用例编号':'A001','备注':'【冒烟】','用例标题':'夹具完整设计','操作步骤':['核对夹具'],'预期结果':['明确断言']}]
    (project_path/'cases').mkdir(exist_ok=True)
    (project_path/'cases/test_cases.json').write_text(json.dumps({'project_id':project,'cases':rows}))
    links=[dict(case_id=rows[0]['用例编号'],assertion=rows[0]['预期结果'][0])]
    dims={a:dict(not_applicable_reason='夹具无此业务维度') for a in AXES}
    rules=[]
    points=[]
    for index,u in enumerate(contract['units'],1):
        rule_id=f'R{index:03d}'
        item_id=f'{rule_id}-S1'
        rules.append(dict(id=rule_id,unit_ids=[u['id']],statement='夹具规则',categories=['ui'],methods=[dict(name='scenario',items=[dict(id=item_id,condition='夹具完整场景',expected=rows[0]['预期结果'][0])])]))
        points.append(dict(id=u['id'],points=[dict(rule='夹具规则',analysis_rule_ids=[rule_id],assertions=links,dimensions=dims,method_coverage=[dict(rule_id=rule_id,method='scenario',item_id=item_id,case_id=rows[0]['用例编号'])])]))
    analysis=dict(schema_version=2,contract_sha256=analysis_digest(contract),rules=rules)
    (project_path/'artifacts/requirement_analysis.json').write_text(json.dumps(analysis,ensure_ascii=False))
    audit=dict(contract_sha256=digest(contract),analysis_sha256=digest(analysis),cases_sha256=design_digest(rows),units=points,baseline=[dict(id=i,assertions=links) for i in contract['baseline_ids']],reviews=[dict(round=n,source_based=True,notes='夹具原文复核') for n in (1,2)],unresolved_gaps=[])
    audit['smoke']=[dict(core_function='核心功能',source_unit_ids=[contract['units'][0]['id']],case_ids=[r['用例编号'] for r in rows if r.get('备注','').startswith('【冒烟】')],business_endpoint='保存结果',readback='独立回查')]
    if replacement_excerpt:
        source, = contract['original_review']['attachments']
        raw = (root / source).read_bytes()
        assert replacement_excerpt in raw.decode()
        audit['original_review'] = dict(prototype_method='attachment', replacement_path=source,
                                        replacement_basis='夹具接口附件包含本场景完整规则',
                                        files=[dict(path=source, sha256=sha256(raw).hexdigest(),
                                                    rules=[dict(locator='sample', excerpt=replacement_excerpt,
                                                                status='covered', assertions=links, dimensions=dims)])])
    (project_path/'artifacts/coverage_audit.json').write_text(json.dumps(audit))
    if ctx := contract.get("impact_context"):
        report = dict(reviewed=True, context_sha256=digest(ctx), cases_sha256=design_digest(rows),
                      chains=[dict(change="夹具更新", historical_impact="夹具回归", nodes=[
                          dict(environment_id=e["id"],case_ids=[rows[0]["用例编号"]],business_endpoint="提交完成",readback="读取同一记录")
                          for e in ctx["environments"]],compatibility_not_applicable_reason="本夹具没有兼容分支")],
                      history_review=[],excluded_environments=[],unresolved_gaps=[])
        (project_path/"artifacts/impact_analysis.json").write_text(json.dumps(report))
        (project_path/"artifacts/impact_analysis.md").write_text("已核对夹具环境")


def method_reviews(analysis, *, status="confirmed", reason="已独立复核测试设计方法"):
    return [
        {"rule_id": rule["id"], "method": method["name"], "status": status, "reason": reason}
        for rule in analysis.get("rules", [])
        for method in rule.get("methods", [])
    ]


def method_coverage(rules, case_ids):
    return [
        {"rule_id": rule["id"], "method": method["name"],
         "item_id": item["id"], "case_id": code}
        for rule in rules
        for method in rule.get("methods", [])
        for item in method.get("items", [])
        for code in case_ids
    ]


def product_scope(store, project, target):
    prod = store.save_entry("products", dict(name="夹具产品",projectId=project["id"],enabled=True,description=""))
    env = store.save_entry("environments", dict(name="测试端",productId=prod["id"],terminal="web",
                          enabled=True,environment="测试",entry=target,device=""))
    return {"productId":prod["id"],"environmentIds":[env["id"]]}


def record_resolved_review(store, ticket_id):
    with store.connect() as db:
        db.execute(
            "INSERT INTO requirement_reviews(ticket_id,run,digest,document,created) VALUES(?,?,?,?,0)",
            (ticket_id, "fixture-review", "resolved", json.dumps({"reviewed": True, "questions": []})),
        )


def record_preflight(store, tid):
    """Provide a fresh environment check for a fixture whose business operations are isolated."""
    from backend import quality, preflight
    with quality.transaction(store, True) as db:
        payload = json.loads(quality.ticket_row(db, tid)["payload"])
        _, key = preflight.context(db, payload["projectId"],payload["productId"],payload["environmentIds"],payload["agentId"])
        db.execute("INSERT OR REPLACE INTO qa_preflight VALUES(?,?,?)",(key,quality.stamp(),"[]"))


def complete_review_preflight(store, runner, monkeypatch):
    from backend import preflight, quality, review_preflight
    def check(store, runner, body, **kwargs):
        with quality.transaction(store) as db:
            _, fingerprint = preflight.context(
                db, body["projectId"], body["productId"], body["environmentIds"], body["agentId"],
            )
        return {"ok": True, "checks": [], "fingerprint": fingerprint}
    with monkeypatch.context() as patch:
        patch.setattr(preflight, "inspect", check)
        assert review_preflight.run_next(store, runner)


async def run_with_preflight_pause(runner, job, monkeypatch, engines=None):
    """Exercise the real checkpoint handoff with an isolated probe result."""
    from backend import quality, review_preflight
    store, tid = runner.store, job[0]["id"]
    await runner.execute(*job)
    with quality.transaction(store) as db:
        ticket = quality.ticket_row(db, tid)
        assert ticket["status"] == "blocked"
        result = json.loads(ticket["result"])
        check = result.get("reviewPreflight", {})
        if check.get("state") == "awaiting_start":
            review_preflight.retry(db, ticket, check["revision"], [])
            ticket = quality.ticket_row(db, tid)
            result = json.loads(ticket["result"])
        assert result.get("reviewPreflight", {}).get("state") == "checking", result
        assert {r["reviewSource"] for r in quality.review_rows(db, tid)} == {"two-rounds"}
    complete_review_preflight(store, runner, monkeypatch)
    resumed = store.claim(engines)
    assert resumed and resumed[0]["id"] == tid
    await runner.execute(*resumed)


def support_review_phase(path, *, replacement_excerpt=None):
    """A fixture CLI must complete the review pass before using live test helpers."""
    body = path.read_text()
    first, remaining = body.split("\n", 1)
    setup = f"""
import json, sys
from pathlib import Path
job = json.loads(Path("submission.json").read_text())
if job.get("phase") == "review":
    sys.stdin.read()
    assert not Path(".qa-access.json").exists() and not Path("qa-pytest").exists()
    sys.path[:0] = [{str(Path(__file__).resolve().parents[1])!r}, {str(Path(__file__).resolve().parent)!r}]
    from coverage_fixture import write
    write(Path.cwd(), f"qa-{{job['id']}}", replacement_excerpt={replacement_excerpt!r})
    sys.exit(0)
"""
    path.write_text(first + "\n" + setup + remaining)
