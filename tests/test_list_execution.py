import asyncio
import json
import os
from uuid import uuid4

import pytest

from backend import case_activity, casework, data_preparation, workspace_read
from backend.progress import STAGES, read_stages
from backend.quality import transaction
from backend.store import now
from coverage_fixture import record_resolved_review
from test_casework import HEADERS, fields, login


def list_row(store, tid):
    page = workspace_read.tickets(store, 1, 10, "", None, False, include_progress=True)
    return next(row for row in page["items"] if row["id"] == tid)


@pytest.mark.anyio
async def test_casework_preparation_is_exposed_only_when_newer_than_result(platform):
    client, store = platform
    await login(client)
    project = store.save_entry("projects", {"name": "补数用例", "enabled": True})
    tid = store.create(str(uuid4()), fields(project))["id"]
    job, lease = store.claim()
    definition = {"用例编号": "SM-01", "用例标题": "冒烟用例", "备注": "【冒烟】"}
    outcome = {"case_id": "SM-01", "status": "阻塞", "reason": "上轮缺测试数据"}
    with transaction(store, True) as db:
        casework.persist(db, tid, 0, {"cases": [definition], "outcomes": [outcome]})
    data_preparation.publish(store, job, lease, {"SM-01": "冒烟用例"}, {"SM-01": []}, {})
    store.finish(tid, lease, "blocked", {"note": "上轮阻塞", "files": []}, {})

    async def row():
        response = await client.get(f"/api/tickets/{tid}/casework")
        return response.raise_for_status().json()["cases"][0]

    assert "preparation" not in await row()
    with transaction(store, True) as db:
        db.execute("""UPDATE qa_data_preparation
            SET recorded=(SELECT updated+1 FROM tickets WHERE id=?),reason='已回查专用样本' WHERE ticket=?""",
                   (tid, tid))
    prepared = await row()
    assert prepared["outcome"] == outcome
    assert prepared["preparation"] == {"state": "ready", "reason": "已回查专用样本"}
    with transaction(store, True) as db:
        db.execute("UPDATE tickets SET updated=updated+2 WHERE id=?", (tid,))
        casework.persist(db, tid, 0, {"outcomes": [outcome | {"reason": "新一轮业务阻塞"}]})
    assert "preparation" not in await row()
    assert (await row())["outcome"]["reason"] == "新一轮业务阻塞"


@pytest.mark.anyio
async def test_data_preparation_followup_shows_progress_without_replacing_smoke_result(platform):
    _, store = platform
    project = store.save_entry("projects", {"name": "数据补查进度", "enabled": True})
    tid = store.create(str(uuid4()), fields(project) | {"suite": "regression"})["id"]
    _, lease = store.claim()
    counts = {"total": 4, "passed": 1, "failed": 1, "blocked": 2, "pending": 0}
    result = {"counts": counts, "suite": "smoke", "runId": "smoke-fixture", "note": "已生成结果"}
    store.finish(tid, lease, "failed", result, {})
    event = {"at": now(), "text": "复核冒烟数据", "preparationFollowup": {
        "runId": "smoke-fixture", "scope": "smoke", "ready": 1, "blocked": 1,
    }}
    with transaction(store, True) as db:
        db.execute("UPDATE tickets SET events=json_insert(events,'$[#]',json(?)) WHERE id=?", (json.dumps(event), tid))
    row = list_row(store, tid)
    assert row["status"] == "failed"
    assert row["progress"]["stage"] == "冒烟数据待补充"
    assert row["progress"]["metric"] == {"completed": 1, "total": 2, "unit": "条"}
    with transaction(store) as db:
        assert json.loads(db.execute("SELECT result FROM tickets WHERE id=?", (tid,)).fetchone()[0]) == result
    with transaction(store, True) as db:
        db.execute("UPDATE tickets SET result=json_set(result,'$.runId','other-smoke') WHERE id=?", (tid,))
    assert list_row(store, tid)["progress"]["stage"] == "冒烟已有结果"


@pytest.mark.anyio
async def test_partial_execution_shows_active_batch_progress_before_awaiting_start(platform):
    _, store = platform
    project = store.save_entry("projects", {"name": "部分执行进度", "enabled": True})
    tid = store.create(str(uuid4()), fields(project))["id"]
    _, lease = store.claim()
    store.finish(tid, lease, "blocked", {
        "note": "已评审，等待整单或部分交付测试。", "files": [],
        "reviewPreflight": {"state": "awaiting_start", "revision": "fixture", "checks": []},
    }, {})
    definition = {"用例编号": "A1", "用例标题": "部分执行用例", "备注": ""}
    with transaction(store, True) as db:
        run_id = db.execute(
            """INSERT INTO case_runs(ticket_id,request_key,mode,status,selection,definitions,created,updated,note)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (tid, "partial-selection-fixture", "execute", "running", '["A1"]',
             json.dumps([definition], ensure_ascii=False), now(), now(), "已启动测试数据准备"),
        ).lastrowid

    row = list_row(store, tid)
    assert row["status"] == "running" and row["reviewPreflightState"] == "awaiting_start"
    assert row["resumable"] is False
    assert row["progress"]["stage"] == "测试数据准备"
    assert row["progress"]["summary"] == "已就绪 0/1 条"
    assert row["progress"]["metric"] == {"completed": 0, "total": 1, "unit": "条"}

    with transaction(store, True) as db:
        db.execute("UPDATE case_runs SET status='queued',note='' WHERE id=?", (run_id,))
    queued = list_row(store, tid)
    assert queued["status"] == "queued" and queued["progress"]["stage"] == "等待执行"

    with transaction(store, True) as db:
        db.execute("UPDATE case_runs SET status='passed' WHERE id=?", (run_id,))
    idle = list_row(store, tid)
    assert idle["status"] == "queued"
    assert idle["progress"]["stage"] == "用例已评审，待开始测试"


@pytest.mark.anyio
async def test_failed_incomplete_partial_batch_keeps_manual_continue_available(platform):
    _, store = platform
    project = store.save_entry("projects", {"name": "继续部分批次", "enabled": True})
    tid = store.create(str(uuid4()), fields(project))["id"]
    _, lease = store.claim()
    store.finish(tid, lease, "blocked", {
        "note": "等待继续测试", "files": [],
        "reviewPreflight": {"state": "awaiting_start", "revision": "fixture", "checks": []},
    }, {})
    definitions = [{"用例编号": code, "用例标题": code} for code in ("A1", "A2")]
    with transaction(store, True) as db:
        db.execute(
            """INSERT INTO case_runs(ticket_id,request_key,mode,status,selection,definitions,outcomes,created,updated,note)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (tid, "partial-failed", "execute", "failed", '["A1","A2"]',
             json.dumps(definitions, ensure_ascii=False),
             json.dumps([{"case_id": "A1", "status": "已通过"}], ensure_ascii=False),
             now() - 1, now(), "已通过 1，待执行 1。"),
        )
    row = list_row(store, tid)
    assert row["status"] == "queued" and row["reviewPreflightState"] == "awaiting_start"
    assert row["resumable"] is True


@pytest.mark.anyio
async def test_final_progress_uses_one_report_scope(platform):
    _, store = platform
    project = store.save_entry("projects", {"name": "回归进度", "enabled": True})
    tid = store.create(str(uuid4()), fields(project) | {"suite": "regression"})["id"]
    _, lease = store.claim()
    store.record_progress(tid, lease, "qa-fixture", None, [
        {"name": "执行冒烟与回归测试", "state": "blocked", "metric": {"completed": 14, "total": 14, "unit": "条"}},
        {"name": "生成测试报告", "state": "done"},
    ])
    counts = {"total": 75, "passed": 35, "failed": 9, "blocked": 31, "pending": 0}
    store.finish(tid, lease, "failed", {
        "counts": counts, "suite": "regression", "files": ["html"],
        "note": "通过 35，未通过 9，阻塞 31，待执行 0。接口 12 条阻塞。",
    }, {"html": "fixture/report.html"})
    snapshot = list_row(store, tid)["progress"]
    assert snapshot["stage"] == "完整回归报告已生成"
    assert snapshot["summary"] == "实测通过 35 · 未通过 9 · 阻塞 31"
    assert snapshot["metric"] == {"completed": 44, "total": 75, "unit": "条"}
    assert "75 条" in snapshot["detail"] and "14/14" not in snapshot["detail"]
    assert "接口 12 条阻塞" in snapshot["detail"]


@pytest.mark.anyio
async def test_ticket_results_follow_the_executed_suite(platform):
    client, store = platform
    await login(client)
    project = store.save_entry("projects", {"name": "验证执行结果范围", "enabled": True})
    account = (await client.post("/api/submitters", headers=HEADERS, json={
        "username": "suite-reader", "password": "fixture-suite-reader", "displayName": "提测人",
    })).raise_for_status().json()

    cases = [
        ("smoke_passed", "smoke", "passed", {"suite": "smoke"}),
        ("smoke_failed", "regression", "failed", {"suite": "smoke"}),
        ("smoke_failed", "regression", "failed", {"note": "未通过 1。本次仅完成冒烟阶段。"}),
        ("regression_passed", "regression", "passed", {}),
        ("regression_failed", "regression", "failed", {"suite": "regression"}),
    ]
    expected = {}
    for filtered_status, suite, status, result in cases:
        ticket = store.create(str(uuid4()), fields(project) | {"suite": suite, "submitterId": account["id"]})
        job, lease = store.claim()
        assert job["id"] == ticket["id"]
        store.finish(ticket["id"], lease, status, {"note": "已生成结果", "files": [], **result}, {})
        expected.setdefault(filtered_status, set()).add(ticket["id"])
        detail = (await client.get(f"/api/tickets/{ticket['id']}")).raise_for_status().json()
        assert (detail["resultSuite"], detail["status"]) == tuple(filtered_status.split("_"))

    async def assert_filters(path):
        for status, ids in expected.items():
            response = (await client.get(path, params={"status": status})).raise_for_status().json()
            assert {item["id"] for item in response["items"]} == ids
            assert response["total"] == len(ids)
            assert all(item["kind"] == "ui" for item in response["items"])

    await assert_filters("/api/tickets")
    failed = (await client.get("/api/tickets", params={"status": "failed"})).raise_for_status().json()
    assert {item["id"] for item in failed["items"]} == expected["smoke_failed"] | expected["regression_failed"]
    (await client.post("/api/auth/login", headers=HEADERS, json={
        "username": "suite-reader", "password": "fixture-suite-reader",
    })).raise_for_status()
    await assert_filters("/api/submitter/tickets")


@pytest.mark.anyio
async def test_stop_worker_and_start_new_attempt_from_list(platform):
    client, store = platform
    project = store.save_entry("projects", dict(name="操作列验证", enabled=True, description=""))
    tid = store.create(str(uuid4()), fields(project))["id"]
    url = f"/api/tickets/{tid}"
    target = list_row(store, tid)["stopTarget"]
    assert list_row(store, tid)["progress"]["stage"] == "等待执行"
    body = {"target":target}
    assert (await client.post(url + "/stop", headers=HEADERS, json=body)).status_code == 401
    await login(client)
    assert (await client.post(url + "/stop", json=body)).status_code == 403
    worker = client._transport.app.state.runner
    fake = store.directory / "test-only-worker"
    fake.write_text("#!/usr/bin/env python3\nfrom pathlib import Path\nimport os,sys,time\n"
                    "sys.stdin.read()\nPath('pid').write_text(str(os.getpid()))\ntime.sleep(40)\n")
    fake.chmod(0o700)
    worker.binary = str(fake)
    job, lease = store.claim()
    cancelled = await client.post(url + "/stop", headers=HEADERS, json=body | {"queuedOnly":True})
    assert cancelled.status_code == 409 and "已领取" in cancelled.json()["detail"]
    assert list_row(store, tid)["status"] == "running"
    active = asyncio.create_task(worker.execute(job, lease))
    try:
        for _ in range(300):
            files = list((store.directory / "runs").glob("*/pid"))
            if files:
                break
            await asyncio.sleep(.02)
        assert files
        pid = int(files[0].read_text())
        assert list_row(store, tid)["stopTarget"] == target
        assert (await client.post(url + "/stop", headers=HEADERS, json=body)).status_code == 200
        await asyncio.wait_for(active, 4)
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    finally:
        if not active.done():
            active.cancel()
            await asyncio.gather(active, return_exceptions=True)
    row = list_row(store, tid)
    assert row["stopTarget"] is None and row["status"] == "blocked"
    assert "手动停止" in row["progress"]["detail"] and not store.claim()
    assert (await client.post(url + "/stop", headers=HEADERS, json=body)).json()["stopped"] is False
    (await client.post(url + "/retry", headers=HEADERS, json={"requestId":str(uuid4())})).raise_for_status()
    row = (await client.get("/api/tickets?include_progress=true")).json()["items"][0]
    assert row["progress"]["stage"] == "等待执行" and row["stopTarget"] != target
    assert (await client.post(url + "/stop", headers=HEADERS, json=body)).status_code == 409
    assert list_row(store, tid)["status"] == "queued"
    (await client.post(url + "/stop", headers=HEADERS, json={"target":row["stopTarget"]})).raise_for_status()
    assert not store.claim()


@pytest.mark.anyio
async def test_stage_counts_and_stop_scoped_batches(platform):
    _, store = platform
    project = store.save_entry("projects", dict(name="列表快照", enabled=True, description=""))
    tid = store.create(str(uuid4()), fields(project))["id"]
    _, lease = store.claim()
    root = store.directory / "runs/qa-1-12345678"
    workflow = root / "projects/qa-1/workflow_state.json"
    workflow.parent.mkdir(parents=True)
    for done in (1, 2):
        workflow.write_text(json.dumps({"project_id":"qa-1","status":dict.fromkeys(STAGES,"pending") |
                                        {"case_review":"in_progress"},
                                        "stage_progress":{"case_review":{"completed":done,"total":5,"unit":"条"}}}))
        steps = read_stages(root, "qa-1", None, "smoke")
        store.record_progress(tid, lease, root.name, None, steps)
        snapshot = list_row(store, tid)["progress"]
        assert snapshot["stage"] == "用例评审" and f"{done}/5 条" in snapshot["detail"]
        assert snapshot["metric"] == {"completed": done, "total": 5, "unit": "条"}
    assert len([e for e in store.all()[0]["events"] if "workflow" in e]) == 1
    store.finish(tid, lease, "blocked", {"note":"初次执行结束","files":[]}, {},
                 pack={"cases":[{"用例编号":c,"用例标题":c} for c in ("A","B","C")]})
    record_resolved_review(store, tid)
    other = store.create(str(uuid4()), fields(project) | {"title":"另一单"})["id"]
    other_job, other_lease = store.claim()
    assert other_job["id"] == other
    store.finish(other, other_lease, "passed", {"note":"结束","files":[]}, {})
    batch = casework.enqueue(store, tid, str(uuid4()), "execute", ["A","B"], now())
    job, lease = store.claim()
    casework.enqueue(store, tid, str(uuid4()), "execute", ["C"], now())
    store.record_progress(tid, lease, "selected", job["caseTask"], [{"name":"执行选定用例","state":"in_progress"}])
    known = {"case_id":"A","status":"已通过","actual_result":"已验证","evidence":["ok.txt"]}
    case_activity.sync(store, tid, lease, batch["id"], {"A":known,"B":{"case_id":"B","status":"执行中"}})
    row = list_row(store, tid)
    assert row["progress"]["stage"] == "执行选定用例"
    assert "1/2 条" in row["progress"]["detail"] and "正在执行 1 条" in row["progress"]["detail"]
    assert row["progress"]["metric"] == {"completed": 1, "total": 2, "unit": "条"}
    store.retry(other, str(uuid4()))
    store.stop(tid, row["stopTarget"])
    assert list_row(store, tid)["stopTarget"] is None and list_row(store, other)["status"] == "queued"
    book = casework.dossier(store, tid)
    assert all(run["status"] == "blocked" for run in book["runs"])
    assert book["cases"][0]["outcome"] == known and book["cases"][1]["outcome"] is None
    assert not store.finish(tid, lease, "passed", {"note":"过期","files":[]}, {})


@pytest.mark.anyio
async def test_primary_progress_waits_for_manifest_total(platform):
    _, store = platform
    project = store.save_entry("projects", {"name": "清单完成量验证", "enabled": True})
    tid = store.create(str(uuid4()), fields(project))["id"]
    _, lease = store.claim()
    store.record_progress(tid, lease, "qa-run", None, [{"name":"冒烟测试","state":"in_progress"}])
    prior = {"case_id": "A", "status": "已通过", "actual_result": "核对完成", "evidence": ["checked.log"]}
    case_activity.sync(store, tid, lease, 0, {"A": prior})
    current = list_row(store, tid)
    assert current["kind"] == "ui"
    assert current["progress"]["summary"] == "已执行 1 条"
    assert "metric" not in current["progress"]
    case_activity.sync(store, tid, lease, 0, {
        "A": prior,
        "B": {"case_id":"B","status":case_activity.STARTED},
        "C": {"case_id":"C","status":case_activity.WAITING},
    }, from_manifest=True)
    current = list_row(store, tid)["progress"]
    assert current["summary"] == "已执行 1/3 条"
    assert current["metric"] == {"completed": 1, "total": 3, "unit": "条"}
