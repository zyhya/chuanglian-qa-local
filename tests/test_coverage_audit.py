import copy
import hashlib
import json
import pytest
from backend import coverage_audit as c, casework
import backend.runner as runner_module
from backend.runner import prompt


def fixture(tmp_path):
    (tmp_path/'req.md').write_text('# 上传\n8类\n## 讲次\n5类')
    rows=[{'用例编号':'A001','备注':'【冒烟】','预期结果':['允许五类','拒绝超限']}]
    contract=c.build_contract(tmp_path,['req.md'],['OLD1'])
    links=[dict(case_id='A001',assertion='允许五类')]
    dimensions={a:{'not_applicable_reason':'独立校验其他规则，本例无该维度'} for a in c.AXES}
    dimensions['boundary']={'variants':[dict(value='上限+1',assertions=[dict(case_id='A001',assertion='拒绝超限')])]}
    rules=[]
    units=[]
    for index,unit in enumerate(contract['units'],1):
        rule_id=f'R{index:03d}'
        item_id=f'{rule_id}-S1'
        rules.append(dict(id=rule_id,unit_ids=[unit['id']],statement='类型必须符合五个类别上限',categories=['ui'],methods=[dict(name='scenario',items=[dict(id=item_id,condition='查看类型选择器',expected='允许五类')])]))
        units.append(dict(id=unit['id'],points=[dict(rule='类型校验',analysis_rule_ids=[rule_id],assertions=links,dimensions=copy.deepcopy(dimensions),method_coverage=[dict(rule_id=rule_id,method='scenario',item_id=item_id,case_id='A001')])]))
    analysis=dict(schema_version=2,contract_sha256=c.analysis_digest(contract),rules=rules)
    audit=dict(contract_sha256=c.digest(contract),analysis_sha256=c.digest(analysis),cases_sha256=c.design_digest(rows),units=units,baseline=[dict(id='OLD1',assertions=links)],reviews=[dict(round=n,source_based=True,notes='原文逐节反查') for n in (1,2)],unresolved_gaps=[])
    audit['smoke']=[dict(core_function='类型校验',source_unit_ids=[contract['units'][0]['id']],case_ids=['A001'],business_endpoint='格式判定',readback='读取验证结果')]
    return contract,audit,rows,analysis


def test_coverage_valid_and_status_does_not_invalidate_design(tmp_path):
    contract,audit,rows,analysis=fixture(tmp_path)
    rows[0]['用例状态']='已通过'
    assert c.validate(contract,audit,rows,tmp_path,analysis)['baseline_cases']==1


@pytest.mark.parametrize('fault', ['chapter','baseline','assertion','dimension','source','expected','review','scope','gap','smoke','smoke_marker'])
def test_coverage_rejects_silent_loss(tmp_path,fault):
    contract,audit,rows,analysis=fixture(tmp_path)
    if fault=='chapter':audit['units'].pop()
    elif fault=='baseline':audit['baseline']=[]
    elif fault=='assertion':audit['baseline'][0]['assertions'][0]['assertion']='允许八类'
    elif fault=='dimension':audit['units'][0]['points'][0]['dimensions'].pop('boundary')
    elif fault=='source':(tmp_path/'req.md').write_text('changed')
    elif fault=='expected':rows[0]['预期结果']=['允许八类']
    elif fault=='review':audit['reviews'].pop()
    elif fault=='scope':audit['units'][0]={'id':contract['units'][0]['id'],'excluded':True,'approval':'agent guessed'}
    elif fault=='gap':audit['unresolved_gaps']=['未覆盖的校区']
    elif fault=='smoke':audit['smoke']=[]
    elif fault=='smoke_marker':rows[0]['备注']=''
    with pytest.raises(ValueError):c.validate(contract,audit,rows,tmp_path,analysis)


def test_approved_scope_exclusion(tmp_path):
    contract,audit,rows,analysis=fixture(tmp_path)
    unit=contract['units'][0]['id']
    contract['approved_exclusions'][unit]='用户明确本轮排除该章节，确认记录ref1'
    audit['contract_sha256']=c.digest(contract)
    analysis['contract_sha256']=c.analysis_digest(contract)
    audit['analysis_sha256']=c.digest(analysis)
    audit['units'][0]=dict(id=unit,excluded=True,approval=contract['approved_exclusions'][unit])
    c.validate(contract,audit,rows,tmp_path,analysis)


@pytest.mark.parametrize('fault', [None, 'missing_audit', 'missing_image', 'unreadable_snapshot',
                                  'missing_line', 'invented_rule', 'missing_assertion', 'missing_dimension', 'deferred_rule', 'changed_image'])
def test_original_body_and_images_are_checked_against_design(tmp_path, fault):
    contract, audit, rows, analysis = fixture(tmp_path)
    body = tmp_path / 'req.md'
    image = tmp_path / 'screen.png'
    image.write_bytes(b'prototype-image-fixture')
    body.write_text('# 上传\n要求八类\n限制五类\n![附图](screen.png)')
    contract['source_files'][0]['sha256'] = hashlib.sha256(body.read_bytes()).hexdigest()
    contract['original_review'] = {
        'prototype': 'https://example.test/prototype', 'snapshot_complete': fault != 'unreadable_snapshot',
        'snapshot': [body.name, image.name] if fault != 'missing_image' else [body.name],
    }
    audit['contract_sha256'] = c.digest(contract)
    analysis['contract_sha256'] = c.analysis_digest(contract)
    audit['analysis_sha256'] = c.digest(analysis)
    assertion = dict(case_id='A001', assertion='允许五类')

    def verified(path, anchors):
        return dict(path=path.name, sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    rules=[dict(locator=locator, excerpt=excerpt, status='covered', assertions=[assertion.copy()],
                                dimensions=copy.deepcopy(audit['units'][0]['points'][0]['dimensions']))
                           for locator, excerpt in anchors.items()])

    body_proof = verified(body, c.source_lines(body))
    files = [body_proof]
    if fault != 'missing_image':
        files.append(verified(image, {'上传页/类型选择器': '显示允许的类型'}))
    if fault != 'missing_audit':
        audit['original_review'] = dict(prototype_method='snapshot', files=files)
    if fault == 'missing_line':
        body_proof['rules'].pop()
    elif fault == 'invented_rule':
        body_proof['rules'][0]['excerpt'] = '要求九类'
    elif fault == 'missing_assertion':
        body_proof['rules'][0]['assertions'] = []
    elif fault == 'missing_dimension':
        body_proof['rules'][0]['dimensions'].pop('permission')
    elif fault == 'deferred_rule':
        body_proof['rules'][0].update(status='later', reason='下一批补充')
    elif fault == 'changed_image':
        image.write_bytes(b'changed-image')
    if fault:
        with pytest.raises(ValueError, match='覆盖评审未通过'):
            c.validate(contract, audit, rows, tmp_path, analysis)
    else:
        assert c.validate(contract, audit, rows, tmp_path, analysis)['status'] == 'passed'


@pytest.mark.parametrize('marker', ['手动执行', '【暂缓执行】', '学员端暂缓执行'])
def test_deferred_case_cannot_enter_smoke(tmp_path, marker):
    contract, audit, rows, analysis = fixture(tmp_path)
    rows[0]['备注'] += marker
    audit['cases_sha256'] = c.design_digest(rows)
    with pytest.raises(ValueError, match='冒烟用例须可自动执行'):
        c.validate(contract, audit, rows, tmp_path, analysis)


def test_smoke_prompt_does_not_limit_design():
    text=prompt('qa-1',{'scope':'重点上传','suite':'smoke','kind':'ui'})
    assert 'suite=smoke 只限制执行子集' in text
    assert '完整附件' in text
    assert 'requirement_analysis.json' in text
    assert 'equivalence_partition' in runner_module.COVERAGE_INSTRUCTIONS
    assert 'decision_table' in runner_module.COVERAGE_INSTRUCTIONS


def _replace_rule(contract, audit, analysis, rule):
    rule["id"] = "R001"
    rule["unit_ids"] = [unit["id"] for unit in contract["units"]]
    analysis["rules"] = [rule]
    analysis["contract_sha256"] = c.analysis_digest(contract)
    audit["analysis_sha256"] = c.digest(analysis)
    for unit in audit["units"]:
        for point in unit["points"]:
            point["analysis_rule_ids"] = ["R001"]
            point["method_coverage"] = [
                {"rule_id": "R001", "method": method["name"], "item_id": item["id"], "case_id": "A001"}
                for method in rule.get("methods", []) for item in method.get("items", [])
            ]


def _item(ident, condition="具体条件", expected="可观察结果", **extra):
    return {"id": ident, "condition": condition, "expected": expected} | extra


def _valid_rule(category, methods, **extra):
    return {"statement": "具体验收规则", "categories": [category], "methods": methods} | extra


@pytest.mark.parametrize("category,methods,extra", [
    ("field_validation", [{"name": "equivalence_partition", "items": [
        _item("I1", classification="valid"), _item("I2", classification="invalid")]}], {}),
    ("boundary", [{"name": "boundary_value", "items": [
        _item("I1", position="below"), _item("I2", position="equal"), _item("I3", position="above")]}], {}),
    ("linkage", [{"name": "decision_table", "items": [
        _item("I1", condition="条件A"), _item("I2", condition="条件B")]}], {}),
    ("state_transition", [
        {"name": "flowchart", "items": [_item("I1", path_kind="normal"), _item("I2", path_kind="exception")]},
        {"name": "state_transition", "items": [_item("I3", allowed=True), _item("I4", allowed=False)]},
    ], {}),
    ("permission", [{"name": "permission_matrix", "items": [_item("I1", allowed=True), _item("I2", allowed=False)]}], {}),
    ("prompt", [{"name": "semantic_review", "items": [_item("I1")]}], {"prompt_match": "semantic"}),
])
def test_requirement_analysis_accepts_well_formed_methods(tmp_path, category, methods, extra):
    contract, audit, rows, analysis = fixture(tmp_path)
    _replace_rule(contract, audit, analysis, _valid_rule(category, methods, **extra))
    assert c.validate(contract, audit, rows, tmp_path, analysis)["status"] == "passed"


@pytest.mark.parametrize("rule_pattern", [
    "missing_method", "equivalence", "boundary", "decision", "flow", "transition",
    "permission", "prompt_policy", "exact_text", "empty_condition", "missing_coverage",
])
def test_requirement_analysis_rejects_incomplete_method_derivation(tmp_path, rule_pattern):
    contract, audit, rows, analysis = fixture(tmp_path)
    if rule_pattern == "missing_method":
        rule = _valid_rule("field_validation", [{"name": "scenario", "items": [_item("I1")]}])
    elif rule_pattern == "equivalence":
        rule = _valid_rule("field_validation", [{"name": "equivalence_partition", "items": [_item("I1", classification="valid")]}])
    elif rule_pattern == "boundary":
        rule = _valid_rule("boundary", [{"name": "boundary_value", "items": [
            _item("I1", position="below"), _item("I2", position="equal")]}])
    elif rule_pattern == "decision":
        rule = _valid_rule("linkage", [{"name": "decision_table", "items": [_item("I1")]}])
    elif rule_pattern == "flow":
        rule = _valid_rule("flow", [{"name": "flowchart", "items": [_item("I1", path_kind="normal")]}])
    elif rule_pattern == "transition":
        rule = _valid_rule("state_transition", [
            {"name": "flowchart", "items": [_item("I1", path_kind="normal"), _item("I2", path_kind="recovery")]},
            {"name": "state_transition", "items": [_item("I3", allowed=True)]},
        ])
    elif rule_pattern == "permission":
        rule = _valid_rule("permission", [{"name": "permission_matrix", "items": [_item("I1", allowed=True)]}])
    elif rule_pattern == "prompt_policy":
        rule = _valid_rule("prompt", [{"name": "semantic_review", "items": [_item("I1")]}])
    elif rule_pattern == "exact_text":
        rule = _valid_rule("prompt", [{"name": "exact_text", "items": [_item("I1", expected="需求规定的固定提示原文")]}], prompt_match="exact")
    elif rule_pattern == "empty_condition":
        rule = _valid_rule("ui", [{"name": "scenario", "items": [_item("I1", condition="")]}])
    else:
        rule = _valid_rule("ui", [{"name": "scenario", "items": [_item("I1")]}])
    _replace_rule(contract, audit, analysis, rule)
    if rule_pattern == "missing_coverage":
        for unit in audit["units"]:
            for point in unit["points"]:
                point["method_coverage"] = []
    with pytest.raises(ValueError, match="覆盖评审未通过"):
        c.validate(contract, audit, rows, tmp_path, analysis)


def _method_verdict(contract, rows, analysis):
    methods = [
        {"rule_id": rule["id"], "method": method["name"], "status": "confirmed", "reason": "已独立推导确认"}
        for rule in analysis["rules"] for method in rule["methods"]
    ]
    return {
        "mode": "full", "contract_sha256": c.digest(contract), "cases_sha256": c.design_digest(rows),
        "checks": [{"id": unit["id"], "status": "covered", "case_ids": ["A001"], "reason": "原文已覆盖"}
                   for unit in contract["units"]],
        "method_reviews": methods,
    }


def test_independent_review_requires_each_method_and_reports_method_gaps(tmp_path):
    contract, audit, rows, analysis = fixture(tmp_path)
    verdict = _method_verdict(contract, rows, analysis)
    assert c.independent_gaps(contract, rows, verdict, analysis) == []
    missing = json.loads(json.dumps(verdict))
    missing["method_reviews"].pop()
    with pytest.raises(ValueError, match="没有逐项核对测试设计方法"):
        c.independent_gaps(contract, rows, missing, analysis)
    gap = json.loads(json.dumps(verdict))
    gap["method_reviews"][0].update(status="gap", reason="缺少无效等价类")
    assert c.independent_gaps(contract, rows, gap, analysis) == ["R001/scenario · 缺少无效等价类"]


def test_incremental_independent_review_requires_affected_method_reviews(tmp_path):
    contract, audit, rows, analysis = fixture(tmp_path)
    after = rows + [{"用例编号": "A002", "备注": "", "预期结果": ["允许五类"]}]
    affected = [unit["id"] for unit in contract["units"]]
    baseline = _method_verdict(contract, rows, analysis)
    delta = {
        "mode": "incremental", "contract_sha256": c.digest(contract),
        "base_cases_sha256": c.design_digest(rows), "cases_sha256": c.design_digest(after),
        "checks": [{"id": ident, "status": "covered", "case_ids": ["A001", "A002"], "reason": "增量复核通过"}
                   for ident in affected],
        "method_reviews": [
            {"rule_id": rule["id"], "method": method["name"], "status": "confirmed", "reason": "受影响方法已复核"}
            for rule in analysis["rules"] for method in rule["methods"]
        ],
    }
    merged = c.merge_incremental_review(contract, after, baseline, delta, affected, analysis)
    assert merged["mode"] == "incremental-merged"
    invalid = json.loads(json.dumps(delta))
    invalid.pop("method_reviews")
    with pytest.raises(ValueError, match="缺少测试方法复核记录"):
        c.merge_incremental_review(contract, after, baseline, invalid, affected, analysis)


def test_legacy_contract_without_analysis_still_validates(tmp_path):
    contract, audit, rows, analysis = fixture(tmp_path)
    contract.pop("analysis_schema_version")
    audit["contract_sha256"] = c.digest(contract)
    audit.pop("analysis_sha256")
    assert c.validate(contract, audit, rows, tmp_path)["status"] == "passed"


def test_smoke_stage_freezes_full_analysis_without_requiring_full_case_mapping(tmp_path):
    contract, audit, rows, analysis = fixture(tmp_path)
    smoke_contract = copy.deepcopy(contract) | {"design_scope": "smoke"}
    smoke_audit = copy.deepcopy(audit)
    smoke_audit["contract_sha256"] = c.digest(smoke_contract)
    smoke_audit.pop("units")
    smoke_audit.pop("baseline")
    assert c.analysis_digest(smoke_contract) == c.analysis_digest(contract)
    assert c.validate(smoke_contract, smoke_audit, rows, tmp_path, analysis)["status"] == "passed"
    with pytest.raises(ValueError, match="缺少需求分析与测试设计记录"):
        c.validate(smoke_contract, smoke_audit, rows, tmp_path)


def test_captured_coverage_exposes_method_and_derived_condition(tmp_path):
    import sqlite3
    from backend import quality

    contract, audit, _, analysis = fixture(tmp_path)
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    quality.setup(db)
    quality.capture_coverage(db, 1, contract, audit, analysis)
    coverage = json.loads(db.execute("SELECT coverage FROM qa_review_context WHERE ticket=1").fetchone()[0])
    method = coverage[0]["points"][0]["methods"][0]
    assert method["method"] == "scenario"
    assert method["condition"] == "查看类型选择器"
    assert method["expected"] == "允许五类"
    assert method["caseIds"] == ["A001"]
    summary = quality.coverage_summary(coverage)
    assert summary["rules"] == 2 and summary["conditions"] == 2
    assert summary["coveredConditions"] == 2 and summary["missingConditions"] == []


def test_changed_assertions_reset_current_result_but_keep_history(tmp_path):
    import sqlite3
    db=sqlite3.connect(':memory:');db.row_factory=sqlite3.Row
    db.execute('CREATE TABLE tickets(id INTEGER PRIMARY KEY)');casework.setup(db)
    old={'用例编号':'A001','备注':'【冒烟】','预期结果':['旧值']}
    result={'case_id':'A001','status':'已通过','evidence':['original.png']}
    casework.persist(db,1,1,{'cases':[old],'outcomes':[result]})
    casework.persist(db,1,2,{'cases':[old | {'备注':'说明更新'}]})
    assert json.loads(db.execute('SELECT outcome FROM ticket_cases').fetchone()[0])==result
    db.execute("INSERT INTO case_runs(ticket_id,request_key,mode,selection,definitions,status,created,updated,outcomes) VALUES(1,'before','execute','[]',?,'passed',1,1,?)",(json.dumps([old]),json.dumps([result])))
    casework.persist(db,1,3,{'cases':[old | {'预期结果':['新值']}]})
    assert db.execute('SELECT outcome FROM ticket_cases').fetchone()[0] is None
    assert json.loads(db.execute('SELECT outcomes FROM case_runs').fetchone()[0])==[result]


def test_runner_rejects_unreviewed_redesign_and_seeds_existing_cases(tmp_path, monkeypatch, python_runner_fixture):
    import asyncio
    from uuid import uuid4
    from backend.store import Store, now
    from backend.runner import Runner
    s=Store(tmp_path)
    s.save_entry('projects',dict(name='覆盖',enabled=True,description=''))
    s.create(str(uuid4()),dict(project='覆盖',title='用例',scope='上传重点',target='http://example.test',kind='ui',suite='smoke'))
    job,lease=s.claim();s.finish(job['id'],lease,'blocked',{'note':'等待设计','files':[]},{})
    original=dict(用例编号='OLD1',用例标题='原用例',操作步骤=['检查'],预期结果=['原值'])
    with s.connect() as db:casework.persist(db,job['id'],0,{'cases':[original]})
    casework.enqueue(s,job['id'],str(uuid4()),'design',[],now())
    fake=tmp_path/'fake-codex'
    fake.write_text('''#!/usr/bin/env python3
import sys,json
from pathlib import Path
sys.stdin.read()
p=Path('projects/qa-1/cases/test_cases.json')
assert json.loads(p.read_text())['cases'][0]['用例编号']=='OLD1'
contract=json.loads(Path('projects/qa-1/artifacts/coverage_contract.json').read_text())
assert contract['baseline_ids']==['OLD1']
p.write_text(json.dumps({'cases':[{'用例编号':'NEW1','用例标题':'遗漏原基线','操作步骤':['检查'],'预期结果':['新值']}]}))
''')
    fake.chmod(0o700);monkeypatch.setenv('CHUANGLIAN_CODEX_BIN',str(fake))
    runner = Runner(s)
    runner.binary = str(fake)
    asyncio.run(runner.execute(*s.claim()))
    book=casework.dossier(s,job['id'])
    assert [i['id'] for i in book['cases']]==['OLD1']
    assert book['runs'][0]['status']=='blocked'
    assert '覆盖评审未通过' in book['runs'][0]['note']
