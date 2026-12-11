"""List acceptance is a projection over execution, case waivers and defect history."""

import json
from uuid import uuid4

import pytest
from test_casework import fields
from test_defects import automatic, setup_ticket
from test_quality_workflow import HEADERS, authenticated, definition, origin
from test_roles import account, role

from backend import casework, quality, workspace_read


def summary(store, tid):
    rows = workspace_read.tickets(store, 1, 10, "", None, False, include_progress=True)[
        "items"
    ]
    return next(row["acceptance"] for row in rows if row["id"] == tid)


@pytest.mark.anyio
async def test_smoke_only_waivers_and_dismissal_match_both_lists(platform):
    client, store = platform
    await authenticated(client)
    tid, _, _ = setup_ticket(store)
    project = store.save_entry("projects", {"name": "其他项目", "enabled": True})
    auto_passed = store.create(str(uuid4()), fields(project) | {"title": "自动通过样例"})["id"]
    auto_job, lease = store.claim()
    assert auto_job["id"] == auto_passed
    store.finish(auto_passed, lease, "passed", {"note": "自动通过", "files": []}, {})
    other = store.create(str(uuid4()), fields(project))["id"]
    uid, credentials = await account(
        client, "acceptance-owner", await role(client, "验收提测人", ["my-tickets"])
    )
    root = f"/api/tickets/{tid}"
    (
        await client.put(root + "/submitter", headers=HEADERS, json={"accountId": uid})
    ).raise_for_status()
    automatic(store, tid)
    iid = (await client.get(root + "/quality")).json()["issues"][0]["id"]
    issue = root + f"/issues/{iid}"
    counts = {"total": 14, "passed": 6, "failed": 1, "blocked": 7, "pending": 0}
    waiver = {"reason": "独立的放行备注", "runId": "secret-run", "recordedAt": 1}
    with quality.transaction(store, True) as db:
        db.execute(
            "UPDATE tickets SET result=? WHERE id=?",
            (
                json.dumps(
                    {"note": "本次仅完成冒烟阶段。", "counts": counts, "files": []}
                ),
                tid,
            ),
        )
        cases = [definition(f"C{i}", f"冒烟{i}") for i in range(3, 15)]
        cases += [definition(f"R{i}", "后续回归") | {"备注": "回归"} for i in range(61)]
        outcomes = [
            {
                "case_id": f"C{i}",
                "status": "未通过" if i == 1 else "阻塞" if i > 7 else "已通过",
                **({"manualAcceptance": waiver} if i == 1 or i > 7 else {}),
            }
            for i in range(1, 15)
        ]
        casework.persist(db, tid, 0, {"cases": cases, "outcomes": outcomes})

    assert summary(store, tid)["state"] == "repair"
    assert summary(store, other)["state"] == "pending"
    overall_url = root + "/reports/overall/"
    before = (await client.get(root)).json()
    assert before["acceptance"] == summary(store, tid)
    before_report = (await client.get(overall_url + "summary.json")).json()
    assert before_report["acceptance"] == before["acceptance"]
    assert before_report["counts"]["total"] == 14
    assert (await client.get("/api/tickets/99999/reports/overall/summary.json")).status_code == 404
    passed_url = "/api/tickets?status=passed&include_progress=true"
    assert [row["id"] for row in (await client.get(passed_url)).json()["items"]] == [auto_passed]
    for failed in ("failed", "smoke_failed"):
        page = (await client.get("/api/tickets", params={"status": failed})).json()
        assert [row["id"] for row in page["items"]] == [tid]
    (
        await client.post(issue, headers=HEADERS, json={"action": "dismiss"})
    ).raise_for_status()
    for failed in ("failed", "smoke_failed"):
        page = (await client.get("/api/tickets", params={"status": failed, "size": 1})).json()
        assert page["total"] == 0 and page["items"] == []
    (admin,) = (await client.get("/api/tickets", params={"include_progress": True, "q": f"QA-{tid:04d}"})).json()["items"]
    assert admin["suite"] == "regression" and admin["resultSuite"] == "smoke"
    assert admin["status"] == "failed"
    assert admin["acceptance"] == {
        "state": "manual",
        "execution": "failed",
        "defects": 1,
        "open": 0,
        "dismissed": 1,
        "waived": 8,
        "outstanding": 0,
    }
    detail = (await client.get(root)).json()
    assert detail["result"] == before["result"]
    assert detail["acceptance"] == admin["acceptance"]
    report = (await client.get(overall_url + "summary.json")).json()
    assert report["acceptance"] == admin["acceptance"]
    assert report["counts"] == {"total": 14, "passed": 14, "failed": 0, "blocked": 0, "pending": 0}
    assert report["defects"][0]["验收结论"] == "直接关闭"
    assert report["reportReady"] is False and report["files"] == []
    assert report["executionCounts"] == counts
    assert "7 条阻塞" in report["note"]
    assert (await client.get(overall_url + "report.html")).status_code == 404
    assert (await client.get(overall_url + "case_reconciliation.json")).status_code == 404
    recent = (await client.get("/api/tickets", params={"include_acceptance": True, "q": f"QA-{tid:04d}"})).json()["items"]
    assert recent[0]["acceptance"] == admin["acceptance"]
    assert "progress" not in recent[0]
    counts = (await client.get("/api/dashboard")).json()["counts"]
    assert counts["passed"] == 2 and counts["failed"] == 0 and counts["all"] == 3
    page_one = (await client.get(passed_url + "&size=1")).json()
    page_two = (await client.get(passed_url + "&size=1&page=2")).json()
    assert page_one["total"] == page_two["total"] == 2
    assert [row["id"] for row in page_one["items"] + page_two["items"]] == [auto_passed, tid]
    assert page_two["items"][0]["status"] == "failed"
    assert page_two["items"][0]["acceptance"]["state"] == "manual"
    searched = (await client.get(passed_url, params={"q": f"QA-{tid:04d}"})).json()
    assert searched["total"] == 1 and searched["items"][0]["id"] == tid
    (
        await client.post("/api/auth/login", headers=HEADERS, json=credentials)
    ).raise_for_status()
    response = await client.get("/api/submitter/tickets?include_progress=true&status=passed")
    (personal,) = response.json()["items"]
    assert personal["id"] == tid and personal["acceptance"] == admin["acceptance"]
    assert (await client.get(root)).json()["acceptance"] == personal["acceptance"]
    assert (await client.get(overall_url + "summary.json")).json()["acceptance"] == personal["acceptance"]
    assert (await client.get(f"/api/tickets/{other}/reports/overall/report.html")).status_code == 404
    assert "secret-run" not in response.text and "独立的放行备注" not in response.text
    for failed in ("failed", "smoke_failed"):
        assert (await client.get("/api/submitter/tickets", params={"status": failed})).json()["total"] == 0
    (
        await client.post(issue, headers=HEADERS, json={"action": "reopen"})
    ).raise_for_status()
    assert summary(store, tid)["state"] == "repair"
    assert summary(store, tid)["waived"] == 8
    assert (await client.get("/api/submitter/tickets?status=passed")).json()["total"] == 0
    for failed in ("failed", "smoke_failed"):
        page = (await client.get("/api/submitter/tickets", params={"status": failed})).json()
        assert [row["id"] for row in page["items"]] == [tid]
    (
        await client.post(issue, headers=HEADERS, json={"action": "dismiss"})
    ).raise_for_status()
    store.retry(tid, str(uuid4()))
    assert summary(store, tid)["state"] == "pending"
    assert summary(store, tid)["waived"] == 0
    job, lease = store.claim()
    if job["id"] == other:
        store.finish(other, lease, "blocked", {"note": "停止", "files": []}, {})
        job, lease = store.claim()
    assert job["id"] == tid
    store.finish(tid, lease, "blocked", {"note": "新批次未执行", "files": []}, {})
    assert summary(store, tid)["state"] == "review"
    assert summary(store, tid)["waived"] == 0


@pytest.mark.anyio
async def test_dismissal_cannot_mask_another_failure_blocker_or_new_attempt(platform):
    client, store = platform
    await authenticated(client)
    tid, _, _ = setup_ticket(store)
    automatic(store, tid)
    root = f"/api/tickets/{tid}"
    issue = (await client.get(root + "/quality")).json()["issues"][0]
    (
        await client.post(
            root + "/issues/" + str(issue["id"]),
            headers=HEADERS,
            json={"action": "dismiss"},
        )
    ).raise_for_status()
    assert summary(store, tid)["state"] == "manual"
    assert (await client.get("/api/tickets?status=regression_failed")).json()["total"] == 0
    for status in ("阻塞", "未通过", "待执行"):
        with quality.transaction(store, True) as db:
            casework.persist(
                db, tid, 0, {"outcomes": [{"case_id": "C2", "status": status}]}
            )
        assert summary(store, tid)["state"] == "review"
        assert summary(store, tid)["outstanding"] == 1
        page = (await client.get("/api/tickets?status=regression_failed")).json()
        assert [row["id"] for row in page["items"]] == [tid]
    with quality.transaction(store, True) as db:
        casework.persist(
            db, tid, 0, {"outcomes": [{"case_id": "C2", "status": "已通过"}]}
        )
        db.execute(
            "UPDATE tickets SET result=json_set(result,'$.counts.failed',2) WHERE id=?",
            (tid,),
        )
    assert summary(store, tid)["state"] == "review"
    with quality.transaction(store, True) as db:
        db.execute(
            "UPDATE tickets SET result=json_set(result,'$.counts.failed',1) WHERE id=?",
            (tid,),
        )
        db.execute(
            """INSERT INTO case_runs(ticket_id,request_key,mode,selection,definitions,status,created,updated,outcomes)
                      VALUES(?,?,'execute','["C1"]','[]','failed',?,?,?)""",
            (
                tid,
                str(uuid4()),
                quality.stamp(),
                quality.stamp(),
                json.dumps([{"case_id": "C1", "status": "未通过"}]),
            ),
        )
    assert summary(store, tid)["state"] == "review"
    store.retry(tid, str(uuid4()))
    assert summary(store, tid)["state"] == "pending"
    _, lease = store.claim()
    store.finish(
        tid,
        lease,
        "failed",
        {"note": "本轮仍有失败", "files": []},
        {},
        pack={
            "outcomes": [
                {"case_id": "C1", "status": "未通过"},
                {"case_id": "C2", "status": "已通过"},
            ]
        },
    )
    assert summary(store, tid)["state"] == "review"


@pytest.mark.anyio
async def test_passed_smoke_checks_explicit_extra_suite_and_skips_unrequested_cases(
    platform,
):
    _, store = platform
    tid, pid, eid = setup_ticket(store)
    with quality.transaction(store) as db:
        project = json.loads(quality.ticket_row(db, tid)["payload"])["projectId"]
    smoke = definition("S", "冒烟")
    extra = definition("R", "回归") | {"备注": "回归"}
    passed, _ = origin(store, project, pid, eid, [smoke])
    with quality.transaction(store, True) as db:
        db.execute(
            "UPDATE tickets SET result=json_set(result,'$.suite','smoke') WHERE id=?",
            (passed,),
        )
        casework.persist(db, passed, 0, {"cases": [extra]})
    assert summary(store, passed)["state"] == "passed"
    with quality.transaction(store, True) as db:
        db.execute(
            "UPDATE tickets SET payload=json_set(payload,'$.suiteInputs',json(?)) WHERE id=?",
            (json.dumps([{"definition": extra}]), passed),
        )
    assert summary(store, passed)["state"] == "review"
    with quality.transaction(store, True) as db:
        casework.persist(
            db, passed, 0, {"outcomes": [{"case_id": "R", "status": "已通过"}]}
        )
    assert summary(store, passed)["state"] == "passed"


@pytest.mark.anyio
async def test_successful_selected_rerun_moves_ticket_to_passed_filter(platform):
    from coverage_fixture import record_resolved_review

    client, store = platform
    await authenticated(client)
    project = store.save_entry("projects", {"name": "直接复测", "enabled": True})
    source = store.create(str(uuid4()), fields(project) | {"suite": "regression"})
    tid = source["id"]
    _, lease = store.claim()
    counts = {"total": 1, "passed": 0, "failed": 1, "blocked": 0, "pending": 0}
    assert store.finish(tid, lease, "failed", {"note": "原执行结果", "counts": counts}, {}, pack={
        "cases": [definition("C1", "待复测")],
        "outcomes": [{"case_id": "C1", "status": "未通过"}],
    })
    record_resolved_review(store, tid)
    overall_url = f"/api/tickets/{tid}/reports/overall/"
    original = (await client.get(overall_url + "summary.json")).json()
    assert original["counts"] == counts
    casework.enqueue(store, tid, str(uuid4()), "execute", ["C1"], quality.stamp())
    _, lease = store.claim()
    assert store.finish(tid, lease, "passed", {"note": "本轮复测通过"}, {}, pack={
        "outcomes": [{"case_id": "C1", "status": "已通过"}],
    })
    assert summary(store, tid)["state"] == "retested"
    row, = (await client.get("/api/tickets?status=passed&include_progress=true")).json()["items"]
    assert row["id"] == tid and row["status"] == "failed"
    assert row["acceptance"]["state"] == "retested"
    assert (await client.get("/api/tickets?status=failed")).json()["total"] == 0
    overall = (await client.get(overall_url + "case_reconciliation.json")).json()
    assert overall["counts"] == counts | {"passed": 1, "failed": 0}
    assert overall["acceptance"] == row["acceptance"]
    assert overall["updated"] >= original["updated"]
    refs = [entry["ref"] for entry in (await client.get(f"/api/tickets/{tid}/reports")).json()]
    assert "t1" in refs and overall["cases"][0]["sourceRef"] in refs
    assert overall["cases"][0]["resolution"] == "用例重跑通过"
