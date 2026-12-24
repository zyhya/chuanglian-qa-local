import asyncio
import json
from uuid import uuid4

import pytest

from backend import casework, data_budget, quality, regression
from backend.runner import Runner
from coverage_fixture import product_scope, record_preflight, record_resolved_review, run_with_preflight_pause
from test_casework import HEADERS, fields, login


pytestmark = pytest.mark.usefixtures("python_runner_fixture")


def seed(store, smoke=True, *, portable=False, bulk=False, **overrides):
    project = store.save_entry("projects",dict(name="隔离回归",enabled=True,description=""))
    config = product_scope(store,project,"https://fixture.example.test")
    source = store.create(str(uuid4()), fields(project) | config | overrides)
    tid = source["id"]
    _, lease = store.claim()
    rows = [dict(用例编号=code,用例标题="查看"+code,操作步骤=["查看"],预期结果=["可见"],实际结果="原记录",
                 备注="手动执行" if code=="M" else "【冒烟】" if smoke and code.startswith("S") else "")
            for code in ("S1","S2","R","M")]
    if portable:
        from test_portable_data import requirement
        for case in rows:
            plan = requirement() if case["用例编号"] != "M" else None
            if bulk and case["用例编号"] == "S1":
                plan = requirement("select_or_create", fallback_create="由教师新建本轮专用录播课程",
                                   dataset="bulk_course", expected_count=101, max_create=101)
                plan["check_fields"] = [*plan["check_fields"], "结果总数"]
            case["测试数据方案"] = [plan] if plan else []
    store.finish(tid,lease,"passed",{"note":"原结果"},{},pack={"cases":rows})
    record_resolved_review(store,tid)
    with quality.transaction(store,True) as db:
        quality.record_reviewed_cases(db,tid,rows)
    record_preflight(store,tid)
    option = store.execution_options(tid)["regression"]
    assert option.get("total")==4,option
    body = dict(requestId=str(uuid4()),revision=option["revision"],version="V2",agentId=source["agentId"],
                environmentIds=config["environmentIds"],confirmed=True,withoutSmoke=not smoke)
    return tid,body


def fake_runner(store, failure=False, interrupt=False, missing_data=None):
    runner = Runner(store)
    fake = store.directory / "regression-fixture"
    fake.write_text('''#!/usr/bin/env python3
import json,sys
from pathlib import Path
prompt=sys.stdin.read()
assert 'coverage_contract' not in prompt and 'product-history' not in prompt
j=json.loads(Path("submission.json").read_text())
assert j["phase"]=="execution"
if j.get("sourceTicketId"):
    assert not Path("inputs/submission-scope.md").exists()
project="qa-"+str(j["id"])
scope=json.loads(Path("qa-test-data.json").read_text())
if "执行「测试数据准备」阶段" in prompt:
    preparation=json.loads(Path("qa-data-preparation.json").read_text())
    batch=Path(preparation["batch"])
    codes=list(preparation["cases"])
    with (Path.cwd().parent.parent/"seen").open("a") as file:
        print("prepare",batch.name.rsplit("-",1)[-1],",".join(codes),file=file)
    register=batch/"test_data_register.json"
    data=json.loads(register.read_text())
    for code in codes:
        env=scope["environments"][0]["id"]
        if code==MISSING:
            data["bindings"].append(dict(case_id=code,key="course",environment_id=env,status="blocked",reason="需专用录播样本"))
            continue
        # Simulate the controlled write and independent verification ledger.
        import subprocess
        launcher=next(Path.cwd().glob("qa-data-write-*.py"))
        ledger=Path.cwd()/launcher.name.replace("qa-data-write-", "qa-data-budget-").replace(".py", ".sqlite3")
        command=[sys.executable,str(launcher),"--ledger",str(ledger)]
        script=Path("controlled-fixture.py")
        script.write_text("import os" + chr(10) + "assert int(os.environ['QA_DATA_WRITE_LIMIT']) == 1" + chr(10))
        run=subprocess.run(command+["run","--item",code+":course","--count","1","--request-key",batch.name+code,
                                     "--","python",str(script)],capture_output=True,text=True,check=True)
        operation=json.loads(run.stdout)["operation"]
        evidence=Path("verified-"+code+".json")
        evidence.write_text(json.dumps(dict(operation=operation,created=1,verified=1,source="fixture",checked_at="now")))
        subprocess.run(command+["reconcile","--operation",operation,"--created","1","--verified","1",
                                "--evidence",str(evidence)],check=True)
        ident=batch.name+"-"+str(env)+"-"+code
        details=dict(case_id=code,key="course",environment_id=env,record_id=ident,business_key=ident,
                     observed={"授课形式":"录播","发布状态":"未发布"})
        proof=code+"-data.json"
        (batch/proof).write_text(json.dumps(details|dict(target_key=scope["target_key"],source="课程详情",checked_at="2026-12-07T15:00:00+08:00")))
        data["bindings"].append(details|dict(status="ready",method="created",owned_by_run=True,evidence=[proof]))
    register.write_text(json.dumps(data))
    sys.exit(0)
stage=j["regressionStage"]
assert "执行「测试数据准备」阶段" not in prompt
batch=Path("reports")/project/(project+"-"+stage)
selected=json.loads(Path("selected-cases.json").read_text())
with (Path.cwd().parent.parent/"seen").open("a") as file:
    print(stage,",".join(r["用例编号"] for r in selected),file=file)
path=batch/"execution_result.json"
doc=json.loads(path.read_text())
register=batch/"test_data_register.json"
data=json.loads(register.read_text()) if register.exists() else dict(schema_version=2,project_id=project,run_id=batch.name,target_key=scope["target_key"],bindings=[])
if INTERRUPT and stage=="regression" and not j.get("continuation"):
    sys.exit(2)
for r in selected:
    code=r["用例编号"]
    assert "实际结果" not in r and code!="M"
    fail=FAILURE and code=="S2" and not j.get("continuation")
    if r.get("测试数据方案") and MISSING and code==MISSING:
        doc["cases"].append(dict(case_id=code,status="阻塞",reason="需专用录播样本"))
        continue
    (batch/(code+".txt")).write_text("实际观测")
    doc["cases"].append(dict(case_id=code,status="未通过" if fail else "已通过",actual_result="观测",expected_result="可见",evidence=[code+".txt"]))
    if r.get("测试数据方案"):
        requirement=r["测试数据方案"][0]
        env=scope["environments"][0]["id"]
        ident=batch.name+"-"+str(env)+"-"+code
        expected=requirement.get("expected_count")
        observed={field:"已核验" for field in requirement["check_fields"]}
        if expected:
            observed["结果总数"]=expected
            if requirement["mode"]=="select_or_create":
                observed["已核验已有数量"]=0
                observed["本轮新增数量"]=expected
        if expected and expected>100:
            assert "受控启动器" in prompt and "qa-data-write-" in prompt
            import os, subprocess
            launcher=next(Path.cwd().glob("qa-data-write-*.py"))
            ledger=Path.cwd()/launcher.name.replace("qa-data-write-","qa-data-budget-").replace(".py",".sqlite3")
            observe=batch/(code+"-before.json")
            observe.write_text(json.dumps(dict(item=code+":"+requirement["key"],source="inline fixture",checked_at="now",found=0)))
            command=[sys.executable,str(launcher),"--ledger",str(ledger)]
            if requirement["mode"]=="select_or_create":
                subprocess.run(command+["observe","--item",code+":"+requirement["key"],"--required",str(expected),"--found","0","--evidence",str(observe)],check=True)
            script=Path("controlled-inline.py")
            script.write_text("import os"+chr(10)+"assert int(os.environ['QA_DATA_WRITE_LIMIT']) == "+str(expected)+chr(10))
            run=subprocess.run(command+["run","--item",code+":"+requirement["key"],"--count",str(expected),"--request-key",batch.name+"-"+code,"--","python",str(script)],capture_output=True,text=True,check=True)
            operation=json.loads(run.stdout)["operation"]
            reconciled=batch/(code+"-write.json")
            reconciled.write_text(json.dumps(dict(operation=operation,created=expected,verified=expected,source="inline fixture",checked_at="now")))
            subprocess.run(command+["reconcile","--operation",operation,"--created",str(expected),"--verified",str(expected),"--evidence",str(reconciled)],check=True)
        details=dict(case_id=code,key=requirement["key"],environment_id=env,record_id=ident,business_key=ident,observed=observed)
        proof=code+"-data.json"
        (batch/proof).write_text(json.dumps(details|dict(target_key=scope["target_key"],source="inline fixture",checked_at="now")))
        binding=details|dict(status="ready",method="created",owned_by_run=True,evidence=[proof])
        data["bindings"].append(binding)
        doc["cases"][-1]["data_refs"]=[{key:binding[key] for key in ("key","environment_id","record_id")}]
if data["bindings"]:
    register.write_text(json.dumps(data))
if j["kind"] == "api":
    import xml.etree.ElementTree as xml
    suite=xml.Element("testsuite")
    for row in doc["cases"]:
        if row["case_id"] in [r["用例编号"] for r in selected]:
            node="test_"+row["case_id"]
            row["pytest_nodeid"]="tests/test_api.py::"+node
            xml.SubElement(suite,"testcase",classname="tests.test_api",name=node)
    xml.ElementTree(suite).write(batch/"junit.xml")
path.write_text(json.dumps(doc))
(Path("projects")/project/"artifacts/test_cases.xlsx").write_bytes(b"fixture")
'''.replace("FAILURE",repr(failure)).replace("INTERRUPT",repr(interrupt)).replace("MISSING",repr(missing_data)))
    fake.chmod(0o700)
    runner.binary = str(fake)
    return runner


@pytest.mark.anyio
@pytest.mark.parametrize("smoke,fail",[(True,False),(False,False),(True,True)])
async def test_direct_flow(platform,smoke,fail):
    client,store=platform
    await login(client)
    tid,body=seed(store,smoke)
    url=f"/api/tickets/{tid}"
    opts=(await client.get(url+"/execution-options")).json()["regression"]
    assert opts["manual"]==1 and opts["smoke"]==(2 if smoke else 0)
    response=await client.post(url+"/regressions",json=body,headers=HEADERS)
    assert response.status_code==201,response.text
    child=response.json()["ticket"]["id"]
    assert (await client.post(url+"/regressions",json=body,headers=HEADERS)).json()["ticket"]["id"]==child
    assert (await client.get(url)).json()["relatedRegressions"][0]["id"]==child
    assert (await client.post(url+"/regressions",json=body|{"version":"V3"},headers=HEADERS)).status_code==409
    job,lease=store.claim()
    assert job["id"]==child and job["businessReady"] and job["sourceTicketId"]==tid
    runner=fake_runner(store,fail)
    await runner.execute(job,lease)
    detail=f"/api/tickets/{child}"
    data=(await client.get(detail)).json()
    if fail:
        assert data["status"]=="failed",data["result"]
        assert data["result"]["counts"]["failed"] == 1 and "html" in data["result"]["files"]
        retry=store.execution_options(child)["smokeRetry"]
        assert retry["kept"]==1
        store.retry(child,str(uuid4()),"retry-smoke",retry["target"])
        await runner.execute(*store.claim())
        data=(await client.get(detail)).json()
    assert data["status"]=="passed",data["result"]
    assert data["result"]["counts"]["passed"]==3
    reports = [r for r in (await client.get(detail + "/reports")).json() if "html" in r["files"]]
    assert reports and "完整回归" in reports[0]["label"]
    if smoke:
        assert any("冒烟" in r["label"] for r in reports)
    assert (await client.get(detail + f"/reports/{reports[0]['ref']}/report.html")).status_code == 200
    assert (store.directory/"seen").read_text().splitlines()==(
        (["smoke S1,S2"]+(["smoke S2"] if fail else [])+["regression R"]) if smoke else ["regression S1,S2,R"])
    assert (await client.get(url)).json()["result"]["note"]=="原结果"
    assert len(casework.dossier(store,child)["cases"])==4


@pytest.mark.anyio
@pytest.mark.parametrize("selected,scenario", [
    ({"S1", "S2", "R"}, "pass"), ({"S1", "R"}, "pass"),
    ({"S1", "S2", "R"}, "drift"), ({"S1", "S2", "R"}, "fail"),
])
async def test_reviewed_scripts_run_through_the_normal_regression_queue(platform, monkeypatch, tmp_path, selected, scenario):
    client, store = platform
    await login(client)
    tid, body = seed(store)
    assets = tmp_path / "reviewed-assets"
    assets.mkdir()
    monkeypatch.setenv("CHUANGLIAN_APPROVED_SCRIPT_DIR", str(assets))
    script = assets / "test_data.py"
    script.write_text(
        "import json, os\nfrom pathlib import Path\n\n"
        "def test_current_target():\n"
        "    case = json.loads(Path(os.environ['QA_CASE_INPUT']).read_text())\n"
        "    assert case['target'] == 'https://fixture.example.test'\n"
        "    assert case['case_id'] in {'S1', 'S2', 'R'} and case['version'] == 'V2'\n"
        + ("    assert case['case_id'] != 'S1', '样本数量不符'\n" if scenario == "fail" else ""),
        encoding="utf-8",
    )
    with quality.transaction(store, True) as db:
        ticket = json.loads(quality.ticket_row(db, tid)["payload"])
        definitions = [json.loads(row[0]) for row in db.execute(
            "SELECT definition FROM ticket_cases WHERE ticket_id=? ORDER BY code", (tid,)
        )]
        definitions = [d for d in definitions if d["用例编号"] in selected]
        revisions = quality.save_revisions(db, tid, "review", ticket, definitions, [])
    for revision in revisions:
        response = await client.put(
            f"/api/products/{ticket['productId']}/case-scripts/{revision}", headers=HEADERS,
            json={"path": "test_data.py", "node": "test_current_target", "environmentId": body["environmentIds"][0]},
        )
        assert response.status_code == 200, response.text
        assert len(response.json()["digest"]) == 64
    if scenario == "drift":
        script.write_text("def test_current_target(): raise AssertionError('不得执行变更后的脚本')", encoding="utf-8")
    response = await client.post(f"/api/tickets/{tid}/regressions", json=body, headers=HEADERS)
    assert response.status_code == 201, response.text
    child = response.json()["ticket"]["id"]
    runner = fake_runner(store)
    await runner.execute(*store.claim())
    result = (await client.get(f"/api/tickets/{child}")).json()
    if scenario == "drift":
        assert result["status"] == "blocked", result["result"]
        assert not (store.directory / "seen").exists()
        reg = next((store.directory / "runs").glob(f"qa-{child}-*/reports/*/*/execution_result.json"))
        assert all("脚本内容已变化" in row["reason"] for row in json.loads(reg.read_text())["cases"])
    elif scenario == "fail":
        assert result["status"] == "failed" and result["result"]["counts"]["failed"] == 1
        assert not (store.directory / "seen").exists()
        batch = next((store.directory / "runs").glob(f"qa-{child}-*/reports/*/*-smoke/execution_result.json"))
        failed = next(r for r in json.loads(batch.read_text())["cases"] if r["status"] == "未通过")
        assert failed["case_id"] == "S1" and "样本数量不符" in failed["actual_result"]
    else:
        assert result["status"] == "passed", result["result"]
        assert result["result"]["counts"]["passed"] == 3
        log = store.directory / "seen"
        if len(selected) == 3:
            assert not log.exists()
        else:
            assert log.read_text().splitlines() == ["smoke S2"]
        batch = next((store.directory / "runs").glob(f"qa-{child}-*/reports/*/*-regression/execution_result.json"))
        rows = json.loads(batch.read_text())["cases"]
        assert {r["case_id"] for r in rows if r.get("execution_source") == "approved-script"} == selected


@pytest.mark.anyio
async def test_configuration_and_snapshot(platform):
    _,store=platform
    tid,body=seed(store,False)
    for changes in ({"confirmed":False},{"withoutSmoke":False},{"databaseIds":[888]},
                    {"revision":"0"*64},{"environmentIds":[888]}):
        with pytest.raises(ValueError):
            regression.create(store,tid,regression.Request(**(body|changes)),"test")
    child=regression.create(store,tid,regression.Request(**body),"test")
    with quality.transaction(store,True) as db:
        db.execute("DELETE FROM qa_approvals WHERE ticket=?",(tid,))
        assert "reason" in regression.options(db,store.vault,tid)
        assert len(regression.frozen(db,child)[0])==4
        db.execute("UPDATE environments SET entry='https://changed.example.test'")
    await fake_runner(store).execute(*store.claim())
    assert store.all()[0]["status"]=="blocked"
    assert not (store.directory/"seen").exists()
    choice = store.execution_options(child["id"])
    assert not choice["canResume"] and "重新确认" in choice["reason"]


@pytest.mark.anyio
async def test_portable_cases_use_current_environment_and_carry_verified_smoke(platform):
    from backend import preflight
    _, store = platform
    tid, body = seed(store, portable=True)
    options = store.execution_options(tid)["regression"]
    original_env, = body["environmentIds"]
    environment = store.save_entry("environments", dict(name="隔离回归环境", productId=options["productId"],
        terminal="web", enabled=True, environment="验证", entry="https://next.example.test", device=""))
    body.update(environmentIds=[environment["id"]], revision=store.execution_options(tid)["regression"]["revision"])
    with quality.transaction(store, True) as db:
        _, key = preflight.context(db, options["projectId"], options["productId"], body["environmentIds"], body["agentId"])
        db.execute("INSERT INTO qa_preflight VALUES(?,?,?)", (key, quality.stamp(), "[]"))
    child = regression.create(store, tid, regression.Request(**body), "test")["id"]
    await fake_runner(store).execute(*store.claim())
    latest = store.all()[0]
    assert latest["status"] == "passed", latest["result"]
    assert (store.directory/"seen").read_text().splitlines() == ["smoke S1,S2", "regression R"]
    assert latest["result"]["counts"]["passed"] == 3
    with quality.transaction(store) as db:
        assert db.execute("SELECT count(*) FROM qa_data_budgets WHERE ticket=?", (child,)).fetchone()[0] == 0
    bindings = [case["outcome"]["data_bindings"][0] for case in casework.dossier(store, child)["cases"] if case["outcome"]]
    assert len(bindings) == 3 and {b["environment_id"] for b in bindings} == {environment["id"]} != {original_env}
    assert len([b for b in bindings if "-smoke-" in b["record_id"]]) == 2


@pytest.mark.anyio
async def test_bulk_data_is_confirmed_before_execution_and_created_on_demand(platform):
    _, store = platform
    tid, body = seed(store, portable=True, bulk=True)
    child = regression.create(store, tid, regression.Request(**body), "test")["id"]
    runner = fake_runner(store)
    job, lease = store.claim()
    task = asyncio.create_task(runner.execute(job, lease))
    pending = None
    for _ in range(100):
        with quality.transaction(store) as db:
            pending = db.execute(
                "SELECT id,items,state,ceiling FROM qa_data_budgets WHERE ticket=? ORDER BY created DESC LIMIT 1",
                (child,),
            ).fetchone()
        if pending or task.done():
            break
        await asyncio.sleep(0.05)
    assert pending and pending["state"] == "pending"
    items = json.loads(pending["items"])
    assert [item["id"] for item in items] == ["S1:course"]
    assert not (store.directory / "seen").exists()
    with quality.transaction(store, True) as db:
        data_budget.decide(db, child, pending["id"], "admin", "approve", 101)
    await asyncio.wait_for(task, 10)
    ticket = store.all()[0]
    assert ticket["status"] == "passed", ticket["result"]
    assert (store.directory / "seen").read_text().splitlines() == ["smoke S1,S2", "regression R"]
    with quality.transaction(store) as db:
        budget = db.execute("SELECT state FROM qa_data_budgets WHERE id=?", (pending["id"],)).fetchone()
        operations = db.execute("SELECT item,created,verified,state FROM qa_data_operations WHERE budget=?", (pending["id"],)).fetchall()
    assert budget["state"] == "finished"
    assert [tuple(row) for row in operations] == [("S1:course", 101, 101, "verified")]


@pytest.mark.anyio
async def test_smoke_with_missing_sample_runs_other_cases_without_preparation_stage(platform):
    client, store = platform
    await login(client)
    tid, body = seed(store, portable=True)
    child = regression.create(store, tid, regression.Request(**body), "test")["id"]
    member = {"username": "data-owner", "password": "fixture-password"}
    account = await client.post("/api/submitters", headers=HEADERS, json=member | {"displayName": "补数提测人"})
    account.raise_for_status()
    url = f"/api/tickets/{child}"
    (await client.put(url + "/submitter", headers=HEADERS, json={"accountId": account.json()["id"]})).raise_for_status()
    await fake_runner(store, missing_data="S2").execute(*store.claim())
    ticket = (await client.get(url)).json()
    assert ticket["status"] == "blocked", ticket["result"]
    assert ticket["result"]["counts"]["passed"] == 1
    assert ticket["result"]["counts"]["blocked"] == 1
    assert "html" not in ticket["result"]["files"]
    assert not list((store.directory / "runs").glob("**/report.html"))
    summary = (await client.get(url + "/reports/overall/summary.json")).json()
    assert not summary["reportReady"] and not summary["files"]
    assert (await client.get(url + "/reports/overall/report.html")).status_code == 404
    assert ticket.get("dataPreparation") is None
    assert (store.directory/"seen").read_text().splitlines() == ["smoke S1,S2"]
    assert (await client.get(url + "/data-preparation")).json()["total"] == 0


@pytest.mark.anyio
async def test_finished_smoke_report_remains_available_while_full_regression_is_blocked(platform):
    client, store = platform
    await login(client)
    tid, body = seed(store, portable=True)
    child = regression.create(store, tid, regression.Request(**body), "test")["id"]
    await fake_runner(store, missing_data="R").execute(*store.claim())
    url = f"/api/tickets/{child}/reports"
    reports = (await client.get(url)).json()
    smoke, = [report for report in reports if "html" in report["files"]]
    assert "冒烟" in smoke["label"]
    assert (await client.get(f"{url}/{smoke['ref']}/report.html")).status_code == 200
    assert (await client.get(f"{url}/t1/report.html")).status_code == 404
    assert not list((store.directory / "runs").glob("**/*-regression/report.html"))
    assert (await client.get(f"{url}/overall/summary.json")).json()["reportReady"] is False


@pytest.mark.anyio
async def test_new_ticket_prepares_smoke_before_releasing_regression(platform, monkeypatch):
    from pathlib import Path
    _, store = platform
    project = store.save_entry("projects",dict(name="新单数据准备",enabled=True,description=""))
    store.create(str(uuid4()), fields(project) | product_scope(store, project, "https://fixture.example.test")
                 | {"suite": "regression"})
    runner = fake_runner(store)
    script = Path(runner.binary)
    first, body = script.read_text().split("\n", 1)
    review_stub = """
import json,sys
from pathlib import Path
j=json.loads(Path("submission.json").read_text())
if j["phase"] == "review":
    prompt = sys.stdin.read()
    if "独立复核 projects/" in prompt:
        folder = Path("projects") / ("qa-" + str(j["id"])) / "artifacts"
        audit = json.loads((folder / "coverage_audit.json").read_text())
        analysis = json.loads((folder / "requirement_analysis.json").read_text())
        checks = [dict(id=u["id"], status="covered", case_ids=["S1"], reason="核对课程状态") for u in audit["units"]]
        methods = [dict(rule_id=rule["id"], method=method["name"], status="confirmed", reason="已按原文核对方法")
                   for rule in analysis["rules"] for method in rule["methods"]]
        (folder / "independent_review.json").write_text(json.dumps(dict(checks=checks,
            contract_sha256=audit["contract_sha256"], cases_sha256=audit["cases_sha256"], method_reviews=methods)))
        sys.exit(0)
    sys.path[:0]=TEST_PATHS
    from coverage_fixture import write
    plan=dict(key="course",mode="create",condition="未发布录播",prepare="创建专用课程",
              locate="按编号回查",check_fields=["授课形式","发布状态"],cleanup="清理专用课程")
    rows=[dict(用例编号=code,用例标题=code,操作步骤=["查看"],预期结果=["可见"],
               备注="【冒烟】" if code == "S1" else "", 测试数据方案=[plan]) for code in ("S1","R")]
    write(Path.cwd(),"qa-"+str(j["id"]),rows)
    sys.exit(0)
""".replace("TEST_PATHS", repr([str(Path(__file__).resolve().parents[1]), str(Path(__file__).parent)]))
    script.write_text(first + "\n" + review_stub + body)
    await run_with_preflight_pause(runner, store.claim(), monkeypatch)
    ticket = store.all()[0]
    assert ticket["status"] == "passed", ticket["result"]
    assert (store.directory/"seen").read_text().splitlines() == ["smoke S1", "regression R"]


@pytest.mark.anyio
async def test_resume_without_repeating_smoke(platform):
    _, store = platform
    tid, body = seed(store)
    child = regression.create(store, tid, regression.Request(**body), "test")["id"]
    runner = fake_runner(store, interrupt=True)
    await runner.execute(*store.claim())
    choice = store.execution_options(child)
    assert choice["canResume"] and not choice["smokeRetry"]
    store.retry(child, str(uuid4()), "continue", choice["target"])
    await runner.execute(*store.claim())
    ticket = store.all()[0]
    assert ticket["status"] == "passed", ticket["result"]
    assert (store.directory/"seen").read_text().splitlines() == ["smoke S1,S2", "regression R", "regression R"]


@pytest.mark.anyio
async def test_api_auth_is_bound_to_target_and_ticket(platform):
    from backend import preflight
    _, store = platform
    tid, body = seed(store, kind="api", apiDocUrl="https://fixture.example.test/docs", apiAuth={"type":"bearer","secret":"old-value"})
    options = store.execution_options(tid)["regression"]
    env = store.save_entry("environments", dict(name="回归端", productId=options["productId"], terminal="web",
        enabled=True, environment="验证", entry="https://staging.example.test", device=""))
    body.update(environmentIds=[env["id"]], revision=store.execution_options(tid)["regression"]["revision"])
    with quality.transaction(store, True) as db:
        _, key = preflight.context(db,options["projectId"],options["productId"],body["environmentIds"],body["agentId"])
        db.execute("INSERT INTO qa_preflight VALUES(?,?,?)",(key,quality.stamp(),"[]"))
    with pytest.raises(ValueError, match="鉴权"):
        regression.create(store,tid,regression.Request(**body),"test")
    child = regression.create(store,tid,regression.Request(**body, apiAuth={"type":"bearer","secret":"new-value"}),"test")
    assert "new-value" not in json.dumps(child)
    assert store.job_access(child["id"])["auth"]["secret"] == "new-value"
    assert store.job_access(tid)["auth"]["secret"] == "old-value"
    await fake_runner(store).execute(*store.claim())
    result = store.all()[0]
    assert result["status"] == "passed" and result["result"]["counts"]["passed"] == 3, result["result"]
    assert (store.directory/"seen").read_text().splitlines() == ["smoke S1,S2","regression R"]
    body.update(requestId=str(uuid4()), revision=store.execution_options(child["id"])["regression"]["revision"])
    with pytest.raises(ValueError, match="鉴权"):
        regression.create(store,child["id"],regression.Request(**body),"test")


@pytest.mark.anyio
async def test_manual_smoke_acceptance_keeps_original_failure(platform):
    _, store = platform
    tid, body = seed(store)
    child = regression.create(store,tid,regression.Request(**body),"test")["id"]
    runner = fake_runner(store, failure=True)
    await runner.execute(*store.claim())
    run = store.execution_options(child)["smokeRetry"]["runId"]
    with quality.transaction(store, True) as db:
        waiver = json.dumps(dict(reason="人工核实", runId=run, recordedAt=quality.stamp()))
        db.execute("UPDATE ticket_cases SET outcome=json_set(outcome,'$.manualAcceptance',json(?)) WHERE ticket_id=? AND code='S2'", (waiver,child))
    option = store.execution_options(child)
    assert option["manualRegression"]
    store.retry(child,str(uuid4()),"continue",option["target"])
    await runner.execute(*store.claim())
    result = store.all()[0]["result"]
    assert result.get("suite") == "regression" and result["counts"]["failed"] == 1, result
    assert (store.directory/"seen").read_text().splitlines() == ["smoke S1,S2","regression R"]


@pytest.mark.anyio
async def test_only_selected_database_permitted_and_frozen(platform):
    from backend import connections
    _, store = platform
    tid, body = seed(store)
    project = store.execution_options(tid)["regression"]["projectId"]
    for name in ["before", "after"]:
        config = connections.ConnectionInput(name=name,engine="mysql",host="fixture.test",port=3306,
            database="demo",username="reader",password="fixture-secret")
        connections.save_connection(store,project,None,config.model_dump(),False)
    option = store.execution_options(tid)["regression"]
    assert "fixture-secret" not in json.dumps(option)
    selected = option["databases"][1]["id"]
    body.update(revision=option["revision"],databaseIds=[selected])
    child = regression.create(store,tid,regression.Request(**body),"test")["id"]
    assert [d["name"] for d in store.job_access(child)["databases"]] == ["after"]
    connections.save_connection(store,project,selected,config.model_dump() | {"enabled":False},False)
    with pytest.raises(ValueError,match="重新确认"):
        store.job_access(child)
