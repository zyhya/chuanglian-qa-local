import asyncio
import json
from pathlib import Path
from uuid import uuid4
from xml.etree import ElementTree

import pytest

from backend import casefiles, casework, execution_resume
from backend.runner import Runner
from backend.store import now
from coverage_fixture import complete_review_preflight, product_scope, record_preflight, record_resolved_review, run_with_preflight_pause
from test_casework import HEADERS, fields, login
from test_list_execution import list_row


def ticket(store):
    project = store.save_entry("projects", {"name": "续跑测试", "enabled": True, "description": ""})
    return store.create(str(uuid4()), fields(project))["id"]


@pytest.mark.anyio
@pytest.mark.parametrize("change_source", [False, True])
async def test_completed_design_continues_original_business_attempt(platform, change_source, monkeypatch):
    client, store = platform
    await login(client)
    project = store.save_entry("projects", {"name": "评审接续", "enabled": True, "description": ""})
    config = product_scope(store, project, "https://fixture.example.test")
    tid = store.create(str(uuid4()), fields(project) | config)["id"]
    _, lease = store.claim()
    store.finish(tid, lease, "blocked", {"note": "需求尚待答复"}, {})
    record_resolved_review(store, tid)
    url = f"/api/tickets/{tid}"
    response = await client.post(url + "/requirement-qa/submit-review", headers=HEADERS,
                                 json={"requestId": str(uuid4())})
    response.raise_for_status()
    batch = response.json()["id"]
    runner = Runner(store)
    fake = store.directory / "isolated-cli"
    fake.write_text('''#!/usr/bin/env python3
import json, sys
from pathlib import Path
root = Path.cwd()
job = json.loads(Path("submission.json").read_text())
project = "qa-" + str(job["id"])
if job.get("caseTask", {}).get("mode") == "design":
    sys.path[:0] = TEST_PATHS
    from coverage_fixture import write
    write(root, project)
    sys.exit(0)
assert job["phase"] == "execution" and job["reviewedBatch"]
assert json.loads(Path("qa-approved-cases.json").read_text())[0]["用例编号"] == "A001"
batch = root / "reports" / project / "smoke-fixture"
batch.mkdir(parents=True)
base = dict(project_id=project, run_id=batch.name, suite="smoke")
cases = [dict(case_id="A001", status="已通过")]
counts = dict(total=1, passed=1, failed=0, blocked=0, pending=0)
for name, data in [
    ("execution_manifest", dict(**base, cases=[dict(case_id="A001", executor="codex-computer-use")])),
    ("execution_result", dict(**base, cases=cases)), ("summary", base),
    ("case_reconciliation", dict(cases=cases, counts=counts)),
]:
    (batch / (name + ".json")).write_text(json.dumps(data))
(batch / "report.html").write_text("<h1>夹具结果</h1>")
(root / "projects" / project / "artifacts" / "test_cases.xlsx").write_bytes(b"fixture")
(root / "business-invoked").touch()
'''.replace("TEST_PATHS", repr([str(Path(__file__).resolve().parents[1]), str(Path(__file__).parent)])))
    fake.chmod(0o700)
    runner.binary = str(fake)
    await runner.execute(*store.claim())
    waiting = (await client.get(url)).json()["reviewPreflight"]
    assert waiting["state"] == "awaiting_start"
    assert store.claim() is None
    started = await client.post(url + "/review-preflight", headers=HEADERS,
                                json={"revision": waiting["revision"]})
    started.raise_for_status()
    assert (await client.get(url)).json()["reviewPreflight"]["state"] == "checking"
    with store.connect() as db:
        original = tuple(db.execute("SELECT status,updated,note FROM case_runs WHERE id=?", (batch,)).fetchone())
        version = db.execute("SELECT max(id) FROM requirement_reviews WHERE ticket_id=?", (tid,)).fetchone()[0]
        assert original[0] == "passed"
        db.execute("INSERT INTO pending_case_review VALUES(?,?)", (tid, version))
    assert not (await client.get(url + "/execution-options")).json()["canResume"]
    with store.connect() as db:
        db.execute("DELETE FROM pending_case_review WHERE ticket_id=?", (tid,))
    complete_review_preflight(store, runner, monkeypatch)
    job, lease = store.claim()
    assert job["businessReady"] and job["reviewedBatch"] == batch and not job.get("caseTask")
    if change_source:
        folder = store.directory / "ticket_context" / str(tid)
        folder.mkdir(parents=True)
        (folder / "new.md").write_text("新增验收要求")
    await runner.execute(job, lease)
    final = next(t for t in store.all() if t["id"] == tid)
    if change_source:
        assert final["status"] == "blocked" and "重新评审" in final["result"]["note"]
    else:
        assert final["status"] == "passed", final["result"]["note"]
    assert len(list((store.directory / "runs").glob("*/business-invoked"))) == int(not change_source)
    with store.connect() as db:
        assert [tuple(r) for r in db.execute("SELECT status,updated,note FROM case_runs WHERE ticket_id=?", (tid,))] == [original]
        assert db.execute("SELECT max(id) FROM requirement_reviews WHERE ticket_id=?", (tid,)).fetchone()[0] == version
        assert not db.execute("SELECT 1 FROM ticket_attempts WHERE ticket_id=?", (tid,)).fetchone()


@pytest.mark.anyio
async def test_choose_same_or_new_primary_and_reject_stale_actions(platform):
    client, store = platform
    tid = ticket(store)
    url = f"/api/tickets/{tid}"
    assert (await client.get(url + "/execution-options")).status_code == 401
    await login(client)
    stop = list_row(store, tid)["stopTarget"]
    store.stop(tid, stop, queued_only=True)
    original = (await client.get(url + "/execution-options")).json()
    assert original["canResume"] and original["label"] == "第 1 次提测"
    body = {"mode": "continue", "target": original["target"], "requestId": str(uuid4())}
    responses = await asyncio.gather(*(client.post(url + "/retry", json=body, headers=HEADERS) for _ in range(3)))
    for response in responses:
        response.raise_for_status()
    latest = list_row(store, tid)["stopTarget"]
    assert latest != stop
    assert (await client.post(url + "/stop", json={"target": stop}, headers=HEADERS)).status_code == 409
    store.stop(tid, latest)
    assert not casework.dossier(store, tid)["attempts"]
    assert (await client.post(url + "/retry", json=body | {"requestId": str(uuid4())}, headers=HEADERS)).status_code == 409
    choice = store.execution_options(tid)
    store.retry(tid, str(uuid4()), "new", choice["target"])
    assert [a["number"] for a in casework.dossier(store, tid)["attempts"]] == [1]
    job, _ = store.claim()
    assert not job.get("continuation")


@pytest.mark.anyio
@pytest.mark.parametrize("selected", [True, False])
async def test_stopped_worker_continues_same_batch_and_only_remaining_cases(platform, selected):
    client, store = platform
    await login(client)
    tid = ticket(store)
    rows = [{"用例编号":code, "用例标题":code, "操作步骤":["查看记录"], "预期结果":["记录可见"], "备注":"【冒烟】"} for code in ("A","B")]
    if selected:
        _, lease = store.claim()
        store.finish(tid, lease, "blocked", {"note":"已设计"}, {}, pack={"cases":rows})
        record_resolved_review(store, tid)
        batch = casework.enqueue(store, tid, str(uuid4()), "execute", ["A","B"], now())["id"]
    runner = Runner(store)
    fake = store.directory / "fixture-cli"
    fake.write_text('''#!/usr/bin/env python3
import json,sys,time
from pathlib import Path
root=Path.cwd()
j=json.loads(Path("submission.json").read_text()); p="qa-"+str(j["id"]); task=j.get("caseTask")
if j.get("phase")=="review":
    assert not j.get("continuation"), "执行阶段续跑不应重做评审"
    sys.path[:0]=[REPO, TESTS]
    from coverage_fixture import write
    write(root,p,ROWS); sys.exit(0)
prompt=sys.stdin.read()
run=p+"-selection-"+str(task["id"]) if task else "smoke-test"
folder=root/"reports"/p/run; folder.mkdir(parents=True,exist_ok=True)
base={"project_id":p,"run_id":run}
manifest=folder/"execution_manifest.json"
if not manifest.exists(): manifest.write_text(json.dumps(base|{"suite":"smoke","cases":[{"case_id":c,"executor":"codex-computer-use"} for c in ["A","B"]]}))
continuing=bool(j.get("continuation"))
if continuing:
    assert json.loads(Path("continuation-progress.json").read_text())[run]["remaining"]==["B"]
    if task: assert [r["用例编号"] for r in json.loads(Path("selected-cases.json").read_text())]==["B"]
    assert (folder/"A.txt").read_text()=="原批证据" and "continuation-progress" in prompt
code="B" if continuing else "A"
(folder/(code+".txt")).write_text("原批证据" if code=="A" else "续跑证据")
row={"case_id":code,"status":"已通过","actual_result":code,"expected_result":"可见","evidence":[code+".txt"]}
(folder/"execution_result.json").write_text(json.dumps(base|{"cases":[row]}))
if not continuing:
    (root/"yielded").touch()
    time.sleep(60)
if not task:
    (folder/"summary.json").write_text(json.dumps(base|{"suite":"smoke"}))
    (folder/"case_reconciliation.json").write_text(json.dumps({"cases":[{"case_id":c,"status":"已通过"} for c in ["A","B"]],"counts":{"total":2,"passed":2,"failed":0,"blocked":0,"pending":0}}))
    (root/"projects"/p/"artifacts"/"test_cases.xlsx").write_bytes(b"fixture")
(folder/"report.html").write_text("<h1>本批两条结果</h1>")
'''.replace("REPO",repr(str(Path(__file__).resolve().parents[1]))).replace("TESTS",repr(str(Path(__file__).parent))).replace("ROWS",repr(rows)))
    fake.chmod(0o700)
    runner.binary = str(fake)
    job, lease = store.claim()
    active = asyncio.create_task(runner.execute(job, lease))
    try:
        for _ in range(150):
            markers = list((store.directory / "runs").glob("*/yielded"))
            if markers or active.done():
                break
            await asyncio.sleep(.04)
        assert markers, store.all()[0]["result"]
        previous = markers[0].parent
        await runner.stop(tid, list_row(store, tid)["stopTarget"])
        await asyncio.wait_for(active, 5)
    finally:
        if not active.done():
            active.cancel()
            await asyncio.gather(active, return_exceptions=True)
    if selected:
        # A requirement reply arriving during the pause must still close the business execution gate.
        with store.connect() as db:
            db.execute("INSERT INTO pending_case_review VALUES(?,1)", (tid,))
        with pytest.raises(ValueError, match="评审"):
            store.retry(tid, str(uuid4()), "continue", store.execution_options(tid)["target"])
        with store.connect() as db:
            db.execute("DELETE FROM pending_case_review WHERE ticket_id=?", (tid,))
    choice = store.execution_options(tid)
    assert choice["target"].startswith((f"b{batch}" if selected else "t1") + "@")
    store.retry(tid, str(uuid4()), "continue", choice["target"])
    if selected:
        with store.connect() as db:
            queued = json.loads(db.execute("SELECT outcomes FROM case_runs WHERE id=?", (batch,)).fetchone()[0])
        assert all(row["status"] in ("已通过", "未通过") for row in queued)
    await runner.execute(*store.claim())
    history = casework.dossier(store, tid)
    if selected:
        assert len(history["runs"]) == 1
        final = history["runs"][0]
        assert final["status"] == "passed", final["note"]
        assert [r["case_id"] for r in final["outcomes"]] == ["A","B"]
    else:
        final = store.all()[0]
        assert final["status"] == "passed", final["result"]
        assert final["result"]["counts"]["passed"] == 2
    assert not history["attempts"]
    assert not store.execution_options(tid)["canResume"]
    assert len(list((store.directory/"runs").glob("*/yielded"))) == 1
    assert [r["case_id"] for r in json.loads(next(previous.glob("reports/*/*/execution_result.json")).read_text())["cases"]] == ["A"]


@pytest.mark.anyio
async def test_reviewed_batch_continue_includes_preflight_form(platform, monkeypatch):
    from backend import quality

    _, store = platform
    project = store.save_entry("projects", {"name": "续跑预检", "enabled": True})
    config = product_scope(store, project, "https://fixture.example.test")
    tid = store.create(str(uuid4()), fields(project) | config | {"agentId": 1, "suite": "regression"})["id"]
    _, lease = store.claim()
    store.finish(tid, lease, "blocked", {
        "note": "等待继续", "files": [],
        "reviewPreflight": {"state": "awaiting_start", "revision": "fixture", "checks": []},
    }, {})
    definitions = [{"用例编号": code, "用例标题": code} for code in ("A1", "A2")]
    with quality.transaction(store, True) as db:
        db.execute(
            """INSERT INTO case_runs(ticket_id,request_key,mode,status,selection,definitions,outcomes,created,updated,note)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (tid, "incomplete", "execute", "failed", '["A1","A2"]',
             json.dumps(definitions, ensure_ascii=False),
             json.dumps([{"case_id": "A1", "status": "已通过"}], ensure_ascii=False),
             now() - 1, now(), "已通过 1，待执行 1。"),
        )
    record_preflight(store, tid)
    monkeypatch.setattr(quality, "requires_review", lambda db, ticket: True)
    choice = store.execution_options(tid)
    assert choice["canResume"] is True
    assert choice["preflight"] == {
        "projectId": project["id"], "productId": config["productId"], "agentId": 1,
        "environments": [{"id": config["environmentIds"][0], "name": "测试端"}],
    }
    with store.connect() as db:
        from backend import preflight
        preflight_fields = choice["preflight"]
        assert preflight.require(
            db, preflight_fields["projectId"], preflight_fields["productId"],
            [env["id"] for env in preflight_fields["environments"]], preflight_fields["agentId"],
        )


@pytest.mark.anyio
async def test_legacy_design_batch_resumes_existing_draft(platform):
    _, store = platform
    tid = ticket(store)
    _, lease = store.claim()
    store.finish(tid,lease,"blocked",{"note":"待评审"},{})
    casework.enqueue(store,tid,str(uuid4()),"design",[],now())
    job,lease = store.claim()
    previous = store.directory/"runs"/f"qa-{tid}-1234abcd"
    cases = previous/"projects"/f"qa-{tid}"/"cases"
    cases.mkdir(parents=True)
    (previous/"submission.json").write_text(json.dumps(job))
    (cases/"test_cases.json").write_text(json.dumps({"cases":[{"用例编号":"D1","用例标题":"旧草稿"}]}))
    store.record_progress(tid,lease,previous.name,job["caseTask"],[{"name":"测试设计","state":"in_progress"}])
    store.stop(tid,list_row(store,tid)["stopTarget"])
    store.retry(tid,str(uuid4()),"continue",store.execution_options(tid)["target"])
    runner = Runner(store)
    fake = store.directory/"fixture-cli"
    fake.write_text('''#!/usr/bin/env python3
import json,sys
from pathlib import Path
j=json.loads(Path("submission.json").read_text())
assert j["caseTask"]["mode"]=="design" and "同一批次" in sys.stdin.read()
assert json.loads(next(Path("projects").glob("*/cases/test_cases.json")).read_text())["cases"][0]["用例编号"]=="D1"
assert not Path("qa-pytest").exists()
Path("draft-restored").touch()
''')
    fake.chmod(0o700)
    runner.binary = str(fake)
    await runner.execute(*store.claim())
    assert list((store.directory/"runs").glob("*/draft-restored"))
    assert len(casework.dossier(store,tid)["runs"]) == 1


@pytest.mark.anyio
@pytest.mark.parametrize(("suite", "fixed", "manual"), [
    ("regression", True, False), ("regression", False, False), ("smoke", True, False), ("regression", True, True),
])
async def test_smoke_retry_and_manual_acceptance_handoff(platform, suite, fixed, manual, monkeypatch):
    client, store = platform
    await login(client)
    project = store.save_entry("projects", {"name": "整单冒烟补跑", "enabled": True})
    config = product_scope(store, project, "https://fixture.example.test") if fixed and suite == "regression" else {}
    tid = store.create(str(uuid4()), fields(project) | {"suite": suite} | config)["id"]
    if config:
        record_preflight(store, tid)
    url = f"/api/tickets/{tid}"
    runner = Runner(store)
    fixture = store.directory / "smoke-fixture-cli"
    fixture.write_text('''#!/usr/bin/env python3
import json, sys
from pathlib import Path

root = Path.cwd()
job = json.loads(Path("submission.json").read_text())
project = f"qa-{job['id']}"
prompt = sys.stdin.read()
smoke, regression = "smoke-1", "regression-1"
path = root / "reports" / project / smoke
codes = ["A", "B", "C"]
base = {"project_id": project, "run_id": smoke, "suite": "smoke"}

def write(folder, name, value):
    (folder / (name + ".json")).write_text(json.dumps(value, ensure_ascii=False))

def outcome(folder, code, status):
    if status == "阻塞":
        return dict(case_id=code, status=status, reason="夹具阻塞")
    evidence = code + ".txt"
    (folder / evidence).write_text(f"实测 {code} {status}")
    return dict(case_id=code, status=status, actual_result="模拟实际", expected_result="模拟预期", evidence=[evidence])

def report(folder, meta, outcomes):
    counts = dict(total=len(outcomes), passed=0, failed=0, blocked=0, pending=0)
    for row in outcomes:
        counts[{"已通过":"passed", "未通过":"failed", "阻塞":"blocked"}[row["status"]]] += 1
    write(folder, "summary", meta)
    write(folder, "case_reconciliation", {"counts": counts, "cases": outcomes})
    (folder / "report.html").write_text("<h1>夹具报告</h1>")

if job.get("phase") == "review":
    assert not job.get("continuation")
    sys.path[:0] = FIXTURE_PATHS
    from coverage_fixture import write as design
    design(root, project, [{"用例编号": c, "用例标题": c, "操作步骤": ["核对"], "预期结果": ["结果可见"],
                           "备注": "【冒烟】" if c != "R" else ""} for c in codes + ["R"]])
    sys.exit(0)

if not job.get("continuation"):
    path.mkdir(parents=True)
    case_plan = [dict(case_id=c, executor="codex-computer-use") for c in codes]
    write(path, "execution_manifest", base | {"cases": case_plan}) # Older reports may lack a child ID.
    outcomes = [outcome(path, c, s) for c, s in zip(codes, ["已通过", "未通过", "阻塞"])]
    write(path, "execution_result", base | {"cases": outcomes})
    report(path, base, outcomes)
    (root / "projects" / project / "artifacts/test_cases.xlsx").write_bytes(b"fixture")
elif job["continuation"].get("manualSmoke"):
    assert "直接执行本轮完整回归" in prompt
    assert not Path("continuation-progress.json").exists()
    original = json.loads((path / "execution_result.json").read_text())["cases"]
    assert [r["status"] for r in original] == ["已通过", "未通过", "阻塞"]
    folder = path.parent / (smoke + "-regression")
    folder.mkdir()
    meta = base | {"run_id": folder.name, "suite": "regression", "parent_run_id": smoke}
    all_codes = codes + ["R"]
    write(folder, "execution_manifest", meta | {"cases": [dict(case_id=c, executor="codex-computer-use") for c in all_codes]})
    outcomes = [outcome(folder, c, "已通过") for c in all_codes]
    write(folder, "execution_result", meta | {"cases": outcomes})
    report(folder, meta, outcomes)
elif "不调用 run 或 finalize-execution" in prompt:
    plan = json.loads(Path("continuation-progress.json").read_text())[smoke]
    assert plan["remaining"] == ["B", "C"]
    assert [r["case_id"] for r in plan["completed"]] == ["A"]
    assert (path / "A.txt").read_text() == "实测 A 已通过"
    assert not (path / "summary.json").exists()
    new_results = [outcome(path, "B", "已通过" if FIXED else "未通过"), outcome(path, "C", "已通过")]
    write(path, "execution_result", base | {"cases": new_results})
else:
    assert "平台已合并和校验" in prompt
    outcomes = json.loads((path / "execution_result.json").read_text())["cases"]
    assert [r["case_id"] for r in outcomes] == codes
    report(path, base, outcomes)
    if "直接执行完整回归" in prompt:
        assert FIXED and job["suite"] == "regression"
        assert all(r["status"] == "已通过" for r in outcomes)
        child = json.loads((path / "execution_manifest.json").read_text())["regression_run_id"]
        folder = path.parent / child
        folder.mkdir()
        meta = base | {"run_id": child, "suite": "regression", "parent_run_id": smoke}
        write(folder, "execution_manifest", meta | {"cases": [dict(case_id="R", executor="codex-computer-use")]})
        outcomes = [outcome(folder, "R", "已通过")]
        write(folder, "execution_result", meta | {"cases": outcomes})
        report(folder, meta, outcomes)
'''.replace("FIXTURE_PATHS", repr([str(Path(__file__).resolve().parents[1]), str(Path(__file__).parent)]))
        .replace("FIXED", repr(fixed)))
    fixture.chmod(0o700)
    runner.binary = str(fixture)
    if config:
        await run_with_preflight_pause(runner, store.claim(), monkeypatch)
    else:
        await runner.execute(*store.claim())
    before = store.all()[0]
    assert before["status"] == "failed", before["result"]
    original = next((store.directory / "runs").glob("*/reports/*/smoke-1/execution_result.json"))
    original_result = original.read_bytes()
    before_option = (await client.get(url + "/execution-options")).json()
    assert not before_option.get("manualRegression")
    if manual:
        with store.connect() as db:
            waiver = json.dumps({"reason": "测试夹具人工验收", "runId": "smoke-1", "recordedAt": now()})
            db.execute("UPDATE ticket_cases SET outcome=json_set(outcome,'$.manualAcceptance',json(?)) WHERE ticket_id=? AND code='B'", (waiver, tid))
        assert not (await client.get(url + "/execution-options")).json().get("manualRegression")
        with store.connect() as db:
            db.execute("UPDATE ticket_cases SET outcome=json_set(outcome,'$.manualAcceptance',json(?)) WHERE ticket_id=? AND code='C'", (waiver, tid))
    options = (await client.get(url + "/execution-options")).json()
    assert bool(options.get("manualRegression")) == manual
    plan = options["smokeRetry"]
    assert (plan["kept"], plan["remaining"], plan["fullRegression"]) == (1, 2, suite == "regression")
    body = {"mode": "continue" if manual else "retry-smoke",
            "target": options["target"] if manual else plan["target"], "requestId": str(uuid4())}
    if manual:
        with store.connect() as db:
            db.execute("UPDATE ticket_cases SET outcome=json_remove(outcome,'$.manualAcceptance') WHERE ticket_id=? AND code='C'", (tid,))
        stale = await client.post(url + "/retry", headers=HEADERS, json=body)
        assert stale.status_code == 409 and "最近批次已经变化" in stale.json()["detail"]
        with store.connect() as db:
            db.execute("UPDATE ticket_cases SET outcome=json_set(outcome,'$.manualAcceptance',json(?)) WHERE ticket_id=? AND code='C'", (waiver, tid))
    if config:
        assert [env["id"] for env in plan["preflight"]["environments"]] == config["environmentIds"]
        with store.connect() as db:
            db.execute("DELETE FROM qa_preflight")
        stale = await client.post(url + "/retry", headers=HEADERS, json=body)
        assert stale.status_code == 409 and "执行前检查" in stale.json()["detail"]
        record_preflight(store, tid)
    for response in await asyncio.gather(*(client.post(url + "/retry", headers=HEADERS, json=body) for _ in range(2))):
        assert response.status_code == 202, response.json()
    other = "retry-smoke" if manual else "continue"
    assert (await client.post(url + "/retry", headers=HEADERS, json=body | {"mode": other})).status_code == 409
    await runner.execute(*store.claim())
    after = store.all()[0]
    assert after["status"] == ("passed" if fixed else "failed"), after["result"]
    assert after["result"]["suite"] == ("regression" if fixed and suite == "regression" else "smoke")
    assert original.read_bytes() == original_result
    if manual:
        assert after["result"]["counts"]["total"] == 4
        assert any(event.get("manualSmokeRun") == "smoke-1" for event in after["events"])
        assert len(list((store.directory / "runs").glob("*/reports/*/smoke-1/execution_result.json"))) == 2
    assert not casework.dossier(store, tid)["attempts"]
    final_plan = (await client.get(url + "/execution-options")).json()["smokeRetry"]
    assert final_plan is None if fixed else (final_plan["kept"], final_plan["remaining"]) == (2, 1)


def test_partial_api_results_keep_failed_node_and_evidence_after_resume(tmp_path):
    project, run = "qa-1", "qa-1-selection-9"
    old, current = tmp_path / "old", tmp_path / "current"
    relative = Path("reports") / project / run
    before, after = old / relative, current / relative
    before.mkdir(parents=True)
    manifest = {"project_id":project, "run_id":run, "suite":"selected",
                "cases":[{"case_id":c, "executor":"pytest"} for c in ["A","B"]]}
    (before/"execution_manifest.json").write_text(json.dumps(manifest))
    # The process was stopped in the middle of another write. The first result reached SQLite.
    (before/"execution_result.json").write_text('{"cases":[')
    (before/"request.log").write_text("A request and response")
    (before/"junit.xml").write_text('<testsuite><testcase classname="test_api" name="test_a"><failure/></testcase></testsuite>')
    first = {"case_id":"A", "status":"未通过", "actual_result":"A失败", "expected_result":"成功",
             "pytest_nodeid":"test_api.py::test_a", "evidence":["request.log"]}
    checkpoint = execution_resume.restore_reports(old,current,project,"smoke",manifest,[first])
    assert checkpoint[run]["remaining"] == ["B"]
    (after/"request.log").write_text("B request and response")
    (after/"junit.xml").write_text('<testsuite><testcase classname="test_api" name="test_b"/></testsuite>')
    second = first | {"case_id":"B", "status":"已通过", "actual_result":"B成功", "pytest_nodeid":"test_api.py::test_b"}
    (after/"execution_result.json").write_text(json.dumps({"project_id":project,"run_id":run,"suite":"selected","cases":[second]}))
    execution_resume.reconcile(old,current,project,checkpoint)
    assert json.loads((after/"execution_result.json").read_text())["suite"] == "selected"
    rows = casefiles.scoped_results(current,manifest)["rows"]
    assert [(r["case_id"],r["status"]) for r in rows] == [("A","未通过"),("B","已通过")]
    assert [(after/r["evidence"][0]).read_text() for r in rows] == ["A request and response","B request and response"]
    suite = ElementTree.parse(after/"junit.xml").find("testsuite")
    assert suite.get("tests") == "2" and suite.get("failures") == "1"
