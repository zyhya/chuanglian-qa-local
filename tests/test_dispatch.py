import io
import json
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from uuid import uuid4

from backend import casefiles, dispatch, skill_library
from backend.store import Store, now
from test_workflow import add_project, fields


def add_skill(store, driver):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("workflow/SKILL.md", f"---\nname: fixture-{driver}\ndescription: QA fixture\n---\nCheck the page.")
        zipped.writestr(f"workflow/references/{driver}-execution.md", "Use this driver.")
    with closing(store.connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        skill = skill_library.save(db, skill_library.prepare("workflow.zip", archive.getvalue()))
        db.commit()
    assert skill["pageDriver"] == driver
    model = store.save_entry("models", dict(name=driver, code="", enabled=True, effort=""))
    return store.save_entry("agents", dict(name=driver, modelId=model["id"], skillId=skill["id"], enabled=True, instructions=""))


def product(store, project, name, group=""):
    entry = store.save_entry("products", dict(projectId=project["id"], name=name, executionGroup=group, enabled=True))
    env = store.save_entry("environments", dict(name="web", productId=entry["id"], terminal="web", enabled=True,
        environment="测试", entry="https://example.test/", device=""))
    return dict(productId=entry["id"], environmentIds=[env["id"]])


def submit(store, target, agent, **extra):
    return store.create(str(uuid4()), fields(**target, agentId=agent["id"], kind="ui", **extra))["id"]


def test_products_share_reviews_and_yield_the_worker_at_execution(tmp_path, monkeypatch):
    monkeypatch.setenv("CHUANGLIAN_MAX_PARALLEL", "2")
    store = Store(tmp_path)
    project = add_project(store)
    x, y = product(store, project, "X"), product(store, project, "Y")
    agent = add_skill(store, "playwright")
    a, b, c = (submit(store, p, agent) for p in (x, x, y))
    with ThreadPoolExecutor(4) as pool:
        leases = {job["id"]: token for item in pool.map(lambda _: store.claim(), range(4)) if item for job, token in [item]}
    assert set(leases) == {a, b}
    assert dispatch.business_turn(store, a, leases[a], "a-review", now())
    assert not dispatch.business_turn(store, b, leases[b], "b-review", now())
    job, token = store.claim()
    assert job["id"] == c and not job["reviewDesktop"]
    assert dispatch.business_turn(store, c, token, "c-review", now())
    with closing(store.connect()) as db:
        assert dispatch.summaries(db)[b] == {"phase":"业务测试", "reason":"同产品有任务正在执行", "blocker":a}
    assert store.claim() is None
    assert store.finish(a, leases[a], "passed", {"note":"finished","files":[]}, {}) is not False
    # The queued checkpoint survives a new Store instance and an old lease cannot finish it.
    assert not store.pulse(b, leases[b])
    restored, token_b = Store(tmp_path).claim()
    assert restored["id"] == b and restored["businessReady"] and restored["reviewCheckpoint"] == "b-review"
    assert store.pulse(c, token) and store.pulse(b, token_b)


def test_skill_decides_desktop_for_review_and_business(tmp_path):
    store = Store(tmp_path)
    project = add_project(store)
    x, y, z = (product(store, project, name) for name in "XYZ")
    desktop, headless = (add_skill(store, driver) for driver in ("computer-use", "playwright"))
    a, b, c = (submit(store, target, runner, prototypeUrl="https://example.test/prototype")
               for target, runner in [(x,desktop),(y,desktop),(z,headless)])
    first, first_token = store.claim()
    second, second_token = store.claim()
    assert (first["id"],first["reviewDesktop"]) == (a,True)
    assert (second["id"],second["reviewDesktop"]) == (c,False)
    assert dispatch.business_turn(store,a,first_token,"a",now())
    assert dispatch.business_turn(store,c,second_token,"c",now())
    with closing(store.connect()) as db:
        assert dispatch.summaries(db)[b]["reason"] == "等待测试机桌面"
    assert store.claim() is None
    store.finish(a,first_token,"blocked",{"note":"stopped","files":[]},{})
    assert store.claim()[0]["id"] == b


def test_shared_group_and_frozen_retest_target(tmp_path):
    store = Store(tmp_path)
    project = add_project(store)
    x, y, z = (product(store,project,name,grp) for name,grp in [("X","one"),("Y","one"),("Z","")])
    runner = add_skill(store,"playwright")
    a, b = (submit(store,target,runner) for target in (x,y))
    first, second = store.claim(), store.claim()
    assert dispatch.business_turn(store,a,first[1],"a",now())
    assert not dispatch.business_turn(store,b,second[1],"b",now())
    with closing(store.connect()) as db:
        assert dispatch.summaries(db)[b]["reason"] == "等待共享执行组内的任务"
        tid = submit(store,z,runner)
        db.execute("UPDATE tickets SET status='passed' WHERE id=?",(tid,))
        run = db.execute("""INSERT INTO case_runs(ticket_id,request_key,mode,selection,definitions,created,updated)
            VALUES(?,?,'execute','[]','[]',1,1) RETURNING id""",(tid,str(uuid4()))).fetchone()[0]
        issue = db.execute("INSERT INTO qa_issues(ticket,product,record,state) VALUES(?,?,'{}','open') RETURNING id",
                           (tid,z["productId"])).fetchone()[0]
        retest = db.execute("INSERT INTO qa_retests(ticket,issue,request,signature,scope,created) VALUES(?,?,'r','s','[]',1) RETURNING id",
                            (tid,issue)).fetchone()[0]
        db.execute("INSERT INTO qa_targets(run,retest,target,items) VALUES(?,?,?,?)",(run,retest,json.dumps(x),"[]"))
        job = next(j for j in dispatch.queue(db) if j.batch == run)
        assert job.product == "product:"+str(x["productId"]) and job.group == "one"
    assert store.claim() is None


def test_selected_web_cases_need_playwright_junit(tmp_path):
    task = {"id": 3, "cases":[{"用例编号":"W1","用例标题":"查看结果"}]}
    manifest = casefiles.scoped_manifest(tmp_path,"qa-7",task,"mixed","codex","playwright")
    batch = tmp_path / "reports"/"qa-7"/manifest["run_id"]
    assert manifest["cases"][0]["executor"] == "playwright"
    (batch/"observation.txt").write_text("checked")
    row = dict(case_id="W1",status="已通过",actual_result="visible",expected_result="visible",
               evidence=["observation.txt"],pytest_nodeid="tests/ui/test_screen.py::test_check")
    (batch/"execution_result.json").write_text(json.dumps(dict(project_id="qa-7",run_id=manifest["run_id"],cases=[row])))
    assert casefiles.scoped_results(tmp_path,manifest) is None
    (batch/"junit.xml").write_text('<testsuite><testcase classname="tests.ui.test_screen" name="test_check[chromium]"/></testsuite>')
    assert casefiles.scoped_results(tmp_path,manifest)["rows"] == [row]


def test_same_ticket_preparation_can_run_beside_disjoint_ui_execution(tmp_path, monkeypatch):
    monkeypatch.setenv("CHUANGLIAN_MAX_PARALLEL", "2")
    store = Store(tmp_path)
    project = add_project(store)
    target = product(store, project, "Parallel")
    agent = add_skill(store, "computer-use")
    tid = submit(store, target, agent)
    with closing(store.connect()) as db:
        db.execute("UPDATE tickets SET status='passed' WHERE id=?", (tid,))
        formal, preparation = [], []
        for key, code, target_list in (("formal", "C1", formal),
                                       ("prepare-only:data", "C2", preparation)):
            row = db.execute(
                """INSERT INTO case_runs(ticket_id,request_key,mode,selection,definitions,created,updated)
                   VALUES(?,?,'execute',?,?,1,1) RETURNING id""",
                (tid, key, json.dumps([code]), json.dumps([{"用例编号": code, "case_type": "ui"}])),
            ).fetchone()
            target_list.append(row[0])
        db.execute("UPDATE case_runs SET status='running',heartbeat=? WHERE id=?", (now(), formal[0]))
        jobs = dispatch.queue(db)
        execution = next(job for job in jobs if job.batch == formal[0])
        data = next(job for job in jobs if job.batch == preparation[0])
        assert execution.desktop and not data.desktop and data.preparation_only
        assert dispatch.conflict(data, [execution], []) == ("", None)
        assert dispatch.next_job(jobs, {data.route}, {data.engine}) == data
        db.execute("UPDATE case_runs SET status='queued' WHERE id=?", (formal[0],))
        db.execute("UPDATE case_runs SET status='running',heartbeat=? WHERE id=?", (now(), preparation[0]))
        jobs = dispatch.queue(db)
        execution = next(job for job in jobs if job.batch == formal[0])
        data = next(job for job in jobs if job.batch == preparation[0])
        assert dispatch.conflict(execution, [data], []) == ("", None)
        assert dispatch.next_job(jobs, {execution.route}, {execution.engine}) == execution


def test_bug_retest_runs_beside_main_execution_without_overlapping_regression_cases():
    main = dispatch.Work(1, 0, "running", "execute", 1, "product:7", "", False,
                         "codex/playwright", False, "playwright", case_ids=("C1", "C2"))
    retest = dispatch.Work(1, 12, "queued", "execute", 2, "product:7", "", False,
                           "codex/playwright", False, "playwright",
                           request_key="retest-3-7", retest=True, case_ids=("C1",),
                           regression_codes=())
    assert dispatch.conflict(retest, [main], []) == ("", None)
    assert dispatch.conflict(main, [retest], []) == ("", None)
    # Extra regression suites that overlap cases still running in main execution must wait.
    overlapping = replace(retest, regression_codes=("C2",))
    assert dispatch.conflict(overlapping, [main], []) == ("等待本单当前批次结束", 1)
    assert dispatch.conflict(main, [overlapping], []) == ("等待本单当前批次结束", 1)
    # A second retest stays serialized, and a desktop retest yields to the shared desktop.
    assert dispatch.conflict(replace(retest, batch=13), [retest], []) == ("等待本单当前批次结束", 1)
    assert dispatch.conflict(replace(retest, desktop=True), [replace(main, desktop=True)], [])[0] == "等待测试机桌面"
