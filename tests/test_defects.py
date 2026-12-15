"""End-to-end API coverage for the shared defect lifecycle, with isolated reports and Git objects."""

import io
import json
import subprocess
from uuid import uuid4

import pytest
from coverage_fixture import record_preflight
from openpyxl import load_workbook
from test_casework import fields
from test_quality_workflow import HEADERS, authenticated, definition, origin, product
from test_roles import account, role

from backend import casework, defect_analysis, defects, quality, retests
from backend.materials import git_reference
from backend import product_datasets


def setup_ticket(store):
    project = store.save_entry(
        "projects", dict(name="商品平台", enabled=True, description="")
    )["id"]
    pid, eid = product(store, project, "goods")
    tid, _ = origin(
        store,
        project,
        pid,
        eid,
        [definition("C1", "商品库存"), definition("C2", "商品回查")],
        "C1",
    )
    return tid, pid, eid


def automatic(store, tid):
    raw = {
        "缺陷编号": "QA-0002-BUG-001",
        "标题": "库存异常",
        "用例编号": "C1",
        "复现步骤": ["登录运营端", "查库存"],
        "严重程度": "严重",
        "证据": ["original.png"],
        "预期结果": "库存 10",
        "实际结果": "库存 9",
        "状态": "新建",
    }
    with quality.transaction(store, True) as db:
        casework.persist(db, tid, 0, {"defects": [raw]})
    return raw


@pytest.mark.anyio
async def test_batch_defects_is_atomic_and_available_to_ticket_owner(platform):
    client, store = platform
    await authenticated(client)
    tid, pid, _ = setup_ticket(store)
    root = f"/api/tickets/{tid}"
    uid, personal = await account(client, "batch-owner", await role(client, "批量缺陷本人", ["my-tickets"]))
    (await client.put(root + "/submitter", headers=HEADERS, json={"accountId": uid})).raise_for_status()
    record = {"severity": "一般", "title": "库存异常", "steps": ["查库存"], "expected": "10", "actual": "9"}
    with quality.transaction(store, True) as db:
        ids = [defects.insert(db, tid, "t1", pid, record, f"BUG-BATCH-{i}") for i in (1, 2)]
    (await client.post("/api/auth/login", headers=HEADERS, json=personal)).raise_for_status()

    async def issues():
        result = await client.get(root + "/quality")
        result.raise_for_status()
        return {i["id"]: i for i in result.json()["issues"]}

    async def batch(action, **fields):
        rows = await issues()
        targets = [{"id": iid, "revision": rows[iid]["revision"]} for iid in ids]
        if fields.pop("stale", False):
            targets[1]["revision"] += 1
        return await client.post(root + "/issues/batch", headers=HEADERS, json={
            "action": action, "issues": targets, **fields,
        })

    assert (await batch("confirm", stale=True)).status_code == 409
    assert {i["state"] for i in (await issues()).values()} == {"draft"}
    for action, state, fields in [
        ("confirm", "open", {}),
        ("assign", "assigned", {"handler": "开发"}),
        ("handle", "ready", {"resolution": "库存已修复", "fixVersion": "v2"}),
        ("dismiss", "closed", {"remark": "重复记录"}),
    ]:
        (await batch(action, **fields)).raise_for_status()
        assert {i["state"] for i in (await issues()).values()} == {state}
    assert all(i["events"][0]["actor"] == "batch-owner" for i in (await issues()).values())


@pytest.mark.anyio
async def test_dataset_references_follow_product_environment_and_current_entry(platform):
    client, store = platform
    await authenticated(client)
    _, pid, eid = setup_ticket(store)
    path = f"/api/products/{pid}/datasets"
    data = {"name": "导出边界线索", "key": "crm-export-boundary", "environmentId": eid,
            "referenceCount": 10001, "locator": "隔离组织，批次标签为自动化测试"}
    created = await client.post(path, headers=HEADERS, json=data)
    assert created.status_code == 201, created.text
    row = created.json()
    assert (await client.post(path, headers=HEADERS, json=data)).status_code == 409
    assert (await client.put(path + f"/{row['id']}", headers=HEADERS, json=data | {"revision": 1})).status_code == 409

    with quality.transaction(store, True) as db:
        env = dict(db.execute("SELECT * FROM environments WHERE id=?", (eid,)).fetchone())
        product_id, project_id = db.execute("SELECT id,projectId FROM products WHERE id=?", (pid,)).fetchone()
        job = {"productId": product_id, "projectId": project_id, "testEnvironments": [env], "version": "2.0"}
        candidate = {data["key"]: {eid}}
        assert product_datasets.candidates(db, job, candidate)[data["key"]][0]["referenceCount"] == 10001
        assert not product_datasets.candidates(db, job | {"projectId": project_id + 1}, candidate)
        assert not product_datasets.candidates(db, job, {data["key"]: {eid + 1}})
        db.execute("UPDATE environments SET entry='https://moved.example.test' WHERE id=?", (eid,))
        assert not product_datasets.candidates(db, job, candidate)
        assert product_datasets.list_datasets(db, pid)[0]["currentEnvironment"] is False
    updated = await client.put(path + f"/{row['id']}", headers=HEADERS, json=data | {"revision": 0, "enabled": False})
    assert updated.status_code == 200, updated.text
    assert updated.json()["enabled"] is False


@pytest.mark.anyio
async def test_direct_manual_pass_is_reversible_and_updates_formal_report(platform):
    client, store = platform
    await authenticated(client)
    project = store.save_entry("projects", {"name": "人工通过", "enabled": True})
    tid = store.create(str(uuid4()), fields(project))["id"]
    _, lease = store.claim()
    run = "manual-pass-fixture"
    path = store.directory / "runs" / f"qa-{tid}-0000aabb" / "reports" / f"qa-{tid}" / run
    path.mkdir(parents=True)
    raw_html = "<html><body>原始执行报告：未通过</body></html>"
    (path / "report.html").write_text(raw_html)
    raw = [{"case_id": "A", "status": "未通过", "actual_result": "原始结果"},
           {"case_id": "B", "status": "阻塞", "reason": "原始环境受阻"}]
    counts = {"total": 2, "passed": 0, "failed": 1, "blocked": 1, "pending": 0}
    (path / "case_reconciliation.json").write_text(json.dumps({"cases": raw, "counts": counts}))
    store.finish(tid, lease, "failed", {"note": "保留原始结论", "files": ["html", "json"], "runId": run, "counts": counts},
                 {"html": str((path / "report.html").relative_to(store.directory / "runs")),
                  "json": str((path / "case_reconciliation.json").relative_to(store.directory / "runs"))},
                 pack={"cases": [definition("A", "失败用例"), definition("B", "阻塞用例")], "outcomes": raw})
    root = f"/api/tickets/{tid}"
    reports = root + "/reports"
    endpoint = root + "/casework/manual-pass"

    async def cases():
        return {row["id"]: row for row in (await client.get(root + "/casework")).json()["cases"]}

    with quality.transaction(store, True) as db:
        casework.persist(db, tid, 0, {"defects": [{"缺陷编号": "BUG-A", "标题": "测试缺陷", "用例编号": "A"}]})
        iid = db.execute("SELECT id FROM qa_issues WHERE ticket=?", (tid,)).fetchone()[0]
    issue = f"{root}/issues/{iid}"
    (await client.post(issue, headers=HEADERS, json={"action": "dismiss"})).raise_for_status()
    report, = (await client.get(reports)).json()
    assert report["manualPassed"] == 1 and report["counts"]["failed"] == 0
    (await client.post(issue, headers=HEADERS, json={"action": "reopen"})).raise_for_status()

    current = await cases()
    change = {"code": "A", "action": "pass", "version": current["A"]["manualVersion"], "remark": "人工回查正常"}
    assert (await client.post(endpoint, json=change)).status_code == 403
    await client.post(endpoint, json=change, headers=HEADERS)
    assert (await client.post(endpoint, json=change, headers=HEADERS)).status_code == 409
    blocked, = (await client.get(reports)).json()
    assert (blocked["status"], blocked["manualPassed"], blocked["counts"]["blocked"]) == ("blocked", 1, 1)
    current = await cases()
    assert current["A"]["outcome"]["status"] == "未通过"
    assert current["A"]["manualPass"][0]["remark"] == "人工回查正常"
    (await client.post(endpoint, headers=HEADERS, json={"code": "B", "action": "pass", "version": current["B"]["manualVersion"]})).raise_for_status()
    report, = (await client.get(reports)).json()
    assert report["status"] == "passed" and report["counts"]["passed"] == report["manualPassed"] == 2
    assert report["originalCounts"] == counts
    assert (await client.get(reports + "/t1/failures")).json() == []
    projected = (await client.get(reports + "/t1/case_reconciliation.json")).json()["cases"]
    assert {row["execution_status"] for row in projected} == {"未通过", "阻塞"}
    assert {row["status"] for row in projected} == {"已通过"}
    html = (await client.get(reports + "/t1/report.html")).text
    assert "已通过" in html and "人工回查正常" in html
    assert (await client.get(reports + "/t1/report.html?original=true")).text == raw_html

    (await client.post(endpoint, headers=HEADERS, json={"code": "A", "action": "revoke", "version": current["A"]["manualVersion"]})).raise_for_status()
    report, = (await client.get(reports)).json()
    assert report["status"] == "failed" and report["manualPassed"] == 1
    assert "manualPass" not in (await cases())["A"]
    assert store.all()[0]["result"]["counts"] == counts
    assert (path / "report.html").read_text() == raw_html


@pytest.mark.anyio
async def test_unify_freeze_export_and_replay(platform):
    client, store = platform
    await authenticated(client)
    tid, _, _ = setup_ticket(store)
    base = f"/api/tickets/{tid}"

    async def post(url, **data):
        r = await client.post(base + url, headers=HEADERS, json=data)
        assert r.status_code == 200, r.text
        return r.json()["id"]

    iid = await post("/issues", ref="t1", code="C1")
    raw = automatic(store, tid)
    assert await post("/issues", ref="t1", code="C1") == iid
    (issue,) = (await client.get(base + "/quality")).json()["issues"]
    assert (issue["state"], issue["handler"], issue["number"]) == (
        "draft",
        "",
        raw["缺陷编号"],
    )
    assert issue["record"]["evidence"] == ["original.png"]
    path = f"/issues/{iid}"
    await post(
        path,
        action="confirm",
        record={
            "title": "人工确认的库存异常",
            "data": "SKU-829",
            "evidence": "proof.png",
        },
        external="TEAM-1",
    )
    await post(path, action="assign", handler="李四", remark="请核对")
    await post(
        path,
        action="handle",
        resolution="补齐边界条件",
        fixVersion="v2",
        remark="已部署",
    )
    with quality.transaction(store, True) as db:
        db.execute(
            """UPDATE ticket_cases SET outcome=json_set(outcome,'$.manualAcceptance',json('{"reason":"放行"}'))
                      WHERE ticket_id=? AND code='C1'""",
            (tid,),
        )
        casework.persist(db, tid, 0, {"defects": [raw | {"标题": "同步改名"}]})
        defects.backfill(db)
        assert (
            json.loads(
                db.execute(
                    "SELECT outcome FROM ticket_cases WHERE ticket_id=? AND code='C1'",
                    (tid,),
                ).fetchone()[0]
            )["manualAcceptance"]["reason"]
            == "放行"
        )
        assert (
            quality.report(store, db, tid, "t1")["cases"][0]["outcome"]["status"]
            == "未通过"
        )
    (issue,) = (await client.get(base + "/quality")).json()["issues"]
    assert [e["action"] for e in issue["events"]] == ["handle", "assign", "confirm"]
    assert all(e["actor"] == "admin" for e in issue["events"])
    assert issue["state"] == "ready" and issue["handler"] == "李四"
    assert issue["record"]["title"] == "人工确认的库存异常"
    (bug,) = (await client.get(base + "/casework/export/defects")).json()["bugs"]
    xlsx = await client.get(base + "/casework/defects.xlsx")
    header, row = list(load_workbook(io.BytesIO(xlsx.content)).active.values)
    for doc in [bug, dict(zip(header, row))]:
        assert (
            doc["标题"],
            doc["状态"],
            doc["处理人"],
            doc["修复说明"],
            doc["修复版本"],
        ) == ("人工确认的库存异常", "待复测", "李四", "补齐边界条件", "v2")
        assert doc["测试数据/记录"] == "SKU-829" and doc["证据"] == "proof.png"
    with quality.transaction(store, True) as db:
        casework.persist(db, tid, 0, {"defects": [raw | {"缺陷编号": "OTHER"}]})
        assert len(retests.dossier(db, tid)["issues"]) == 2
        db.execute("UPDATE ticket_defects SET batch=-1 WHERE ticket_id=?", (tid,))
        db.execute(
            "INSERT INTO ticket_attempts(ticket_id,attempt,status,finished,files) VALUES(?,1,'failed',0,'{}')",
            (tid,),
        )
        casework.persist(db, tid, 0, {"defects": [raw]})
        defects.backfill(db)
        assert len(retests.dossier(db, tid)["issues"]) == 3
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.anyio
async def test_dismiss_is_reversible_without_overwriting_the_finding(platform):
    client, store = platform
    await authenticated(client)
    tid, _, _ = setup_ticket(store)
    raw = automatic(store, tid)
    root = f"/api/tickets/{tid}"

    async def issue():
        book = (await client.get(root + "/quality")).json()
        assert book["retests"] == []
        (item,) = book["issues"]
        return item

    path = root + "/issues/" + str((await issue())["id"])

    async def change(action, status=200, **data):
        result = await client.post(
            path, headers=HEADERS, json=dict(action=action, **data)
        )
        assert result.status_code == status, result.text

    def original_data(db):
        return (
            db.execute(
                "SELECT outcome FROM ticket_cases WHERE ticket_id=? AND code='C1'",
                (tid,),
            ).fetchone()[0],
            db.execute(
                "SELECT snapshot FROM qa_issue_sources WHERE ticket=? AND code='C1'",
                (tid,),
            ).fetchone()[0],
        )

    with quality.transaction(store, True) as db:
        db.execute(
            """UPDATE ticket_cases SET outcome=json_set(outcome,'$.manualAcceptance',json('{"reason":"放行"}'))
               WHERE ticket_id=? AND code='C1'""",
            (tid,),
        )
        original = original_data(db)

    for stage, step in [
        ("draft", None),
        ("open", dict(action="confirm")),
        ("assigned", dict(action="assign", handler="李四")),
        ("ready", dict(action="handle", resolution="已核对库存", fixVersion="v2")),
    ]:
        if step:
            await change(**step)
        before = await issue()
        assert before["state"] == stage
        await change("close", 409)
        await change("dismiss", 409, revision=before["revision"] + 1)
        await change("dismiss", revision=before["revision"], remark=" 已符合需求 ")
        await change("dismiss", 409)
        cases = (await client.get(root + "/casework")).json()["cases"]
        linked = next(case for case in cases if case["id"] == "C1")
        assert linked["outcome"]["status"] == "未通过"
        assert linked["manualPass"][0]["remark"] == "直接关闭（非缺陷） · 备注 已符合需求"
        assert not next(case for case in cases if case["id"] == "C2").get("manualPass")
        exported = (await client.get(root + "/casework/export/cases")).json()["cases"]
        exported = next(case for case in exported if case["用例编号"] == "C1")
        assert exported["用例状态"] == "已通过" and "手动通过" in exported["备注"]
        with quality.transaction(store, True) as db:
            casework.persist(db, tid, 0, {"defects": [raw]})
            assert original_data(db) == original
            assert (
                quality.report(store, db, tid, "t1")["cases"][0]["outcome"]["status"]
                == "未通过"
            )
        closed = await issue()
        assert (
            closed["state"] == "closed" and closed["revision"] == before["revision"] + 1
        )
        event = closed["events"][0]
        assert event["action"] == "dismiss" and event["previous"] == stage
        assert event["actor"] == "admin" and event["state"] == "closed"
        assert event["detail"] == "直接关闭（非缺陷） · 备注 已符合需求"
        for field in ("record", "sources", "handler", "resolution", "fixVersion"):
            assert closed[field] == before[field]
        (bug,) = (await client.get(root + "/casework/export/defects")).json()["bugs"]
        assert bug["状态"] == "已关闭" and bug["关闭原因"] == event["detail"]
        if stage == "ready":
            xlsx = await client.get(root + "/casework/defects.xlsx")
            header, row = list(load_workbook(io.BytesIO(xlsx.content)).active.values)
            assert dict(zip(header, row))["关闭原因"] == event["detail"]
        await change("reopen", revision=closed["revision"])
        cases = (await client.get(root + "/casework")).json()["cases"]
        assert "manualPass" not in next(case for case in cases if case["id"] == "C1")
        reopened = await issue()
        assert reopened["state"] == stage and reopened["events"][1] == event
        (bug,) = (await client.get(root + "/casework/export/defects")).json()["bugs"]
        assert not bug["关闭原因"]


@pytest.mark.anyio
async def test_last_dismissal_does_not_turn_a_failed_smoke_run_into_a_pass(platform):
    client, store = platform
    await authenticated(client)
    tid, _, _ = setup_ticket(store)
    raw = automatic(store, tid)
    root = f"/api/tickets/{tid}"
    with quality.transaction(store, True) as db:
        db.execute(
            "UPDATE tickets SET result=json_set(result, '$.suite', 'smoke') WHERE id=?",
            (tid,),
        )
        casework.persist(db, tid, 0, {"defects": [raw | {"缺陷编号": "SECOND"}]})

    async def assert_failed(still_pending=True):
        detail = (await client.get(root)).json()
        assert detail["status"] == "failed" and detail["resultSuite"] == "smoke"
        rows = (await client.get("/api/tickets?status=smoke_failed")).json()["items"]
        assert [row["id"] for row in rows] == ([tid] if still_pending else [])
        return detail["result"]

    before = await assert_failed()
    issues = (await client.get(root + "/quality")).json()["issues"]
    assert len(issues) == 2
    for index, issue in enumerate(issues):
        response = await client.post(
            root + f"/issues/{issue['id']}",
            headers=HEADERS,
            json={"action": "dismiss", "revision": issue["revision"]},
        )
        assert response.status_code == 200
        assert await assert_failed(still_pending=index < len(issues) - 1) == before
    book = (await client.get(root + "/quality")).json()
    assert [i["state"] for i in book["issues"]] == ["closed", "closed"]
    assert not book["retests"]


@pytest.mark.anyio
async def test_retest_failure_block_success_close_and_reopen(platform):
    client, store = platform
    await authenticated(client)
    tid, pid, eid = setup_ticket(store)
    automatic(store, tid)
    root = f"/api/tickets/{tid}"

    async def issue():
        (row,) = (await client.get(root + "/quality")).json()["issues"]
        return row

    async def acceptance():
        (row,) = (await client.get("/api/tickets?include_progress=true")).json()["items"]
        return row["acceptance"]["state"]

    async def assert_filters(passed):
        for status in ("passed", "failed", "regression_failed"):
            page = (await client.get("/api/tickets", params={"status": status, "include_progress": True})).json()
            assert [item["id"] for item in page["items"]] == ([tid] if (status == "passed") == passed else [])

    first = await issue()
    await assert_filters(False)
    path = root + "/issues/" + str(first["id"])

    async def update(action, status=200, **fields):
        response = await client.post(
            path, headers=HEADERS, json=dict(action=action, **fields)
        )
        assert response.status_code == status, response.text

    async def start(code=202):
        request = {
            "requestId": str(uuid4()),
            "scope": "修复库存",
            "targets": [dict(productId=pid, version="v2", environmentIds=[eid])],
        }
        result = await client.post(path + "/retests", headers=HEADERS, json=request)
        assert result.status_code == code, result.text
        if code == 202:
            assert (
                await client.post(path + "/retests", headers=HEADERS, json=request)
            ).json() == result.json()
            assert (await issue())["state"] == "retest"

    record_preflight(store, tid)
    await start(409)
    await update("confirm")
    await start(409)
    await update("assign", handler="王五")
    await start(409)
    await update("handle", resolution="修复库存")
    await update("handle", 409, resolution="重复操作")
    for status, outcome, expected in [
        ("failed", "未通过", "assigned"),
        ("blocked", "阻塞", "ready"),
        ("passed", "已通过", "verified"),
        ("passed", "已通过", "verified"),
    ]:
        await start()
        await start(409)
        await update("close", 409)
        await update("dismiss", 409)
        job, lease = store.claim()
        assert [d["用例编号"] for d in job["caseTask"]["cases"]] == ["C1"]
        assert store.finish(
            tid,
            lease,
            status,
            {"note": outcome, "files": []},
            {},
            pack={
                "outcomes": [dict(case_id="C1", status=outcome)],
                "defects": [
                    {"缺陷编号": "RETEST-1", "用例编号": "C1", "标题": "库存异常"}
                ]
                if status == "failed"
                else [],
            },
        )
        row = await issue()
        assert row["state"] == expected
        assert await acceptance() == "repair"
        assert (
            row["events"][0]["actor"] == "系统"
            and row["events"][0]["previous"] == "retest"
        )
        assert row["handler"] == "王五"
        if expected == "assigned":
            await update("close", 409)
            await update("handle", resolution="再修复库存")
    await update("dismiss")
    assert (await issue())["events"][0]["detail"] == "直接关闭（非缺陷）"
    await update("reopen")
    assert (await issue())["state"] == "verified"
    report_url = root + "/reports/overall/case_reconciliation.json"
    prior_report = (await client.get(report_url)).json()
    assert prior_report["counts"]["failed"] == 1
    await update("close")
    assert (await issue())["events"][0]["action"] == "close"
    assert await acceptance() == "retested"
    after_report = (await client.get(report_url)).json()
    assert after_report["counts"] == prior_report["counts"] | {"failed": 0, "passed": prior_report["counts"]["passed"] + 1}
    assert after_report["defects"][0]["验收结论"] == "修复复测验收通过"
    assert next(c for c in after_report["cases"] if c["case_id"] == "C1")["resolution"] == "缺陷修复复测验收通过"
    await assert_filters(True)
    await update("close", 409)
    await start(409)
    await update("reopen")
    await update("close", 409)
    await start(409)
    assert (await issue())["state"] == "assigned"
    assert await acceptance() == "repair"
    assert (await client.get(report_url)).json()["counts"]["failed"] == 1
    await assert_filters(False)


@pytest.mark.anyio
async def test_analysis_permissions_and_fallback_no_mutation(platform, monkeypatch):
    client, store = platform
    await authenticated(client)
    tid, _, _ = setup_ticket(store)
    automatic(store, tid)
    root = f"/api/tickets/{tid}"

    async def issue():
        return (await client.get(root + "/quality")).json()["issues"][0]

    i = await issue()
    path = root + "/issues/" + str(i["id"])

    async def analyze(**kw):
        return await client.post(
            path + "/analyses",
            headers=HEADERS,
            json={"revision": (await issue())["revision"], **kw},
        )

    assert (await analyze()).status_code == 409
    for body in (dict(action="confirm"), dict(action="assign", handler="李四")):
        assert (await client.post(path, headers=HEADERS, json=body)).status_code == 200
    assert (await analyze()).status_code == 409
    with quality.transaction(store, True) as db:
        db.execute(
            "UPDATE tickets SET payload=json_set(payload,'$.gitRepo','https://example.test/sample.git','$.gitRef','release/1') WHERE id=?",
            (tid,),
        )
    before = await issue()
    called = []

    def source(url, ref, facts):
        called.append(ref)
        assert url == "https://example.test/sample.git" and "evidence" not in facts
        return (
            "a" * 40,
            ref or "main",
            [dict(path="goods.py", lines={"7": "return old_count"})],
        )

    async def available():
        return ""

    async def answer(prompt):
        assert "original.png" not in prompt
        return dict(
            summary="库存回查错误",
            solution="回查当前库存",
            checks="按编号确认",
            locations=[
                dict(path="goods.py", line=7, reason="读了旧值"),
                dict(path="bad", line=1, reason="无效引用"),
            ],
        )

    model = client._transport.app.state.defect_analysis.model
    monkeypatch.setattr(model, "unavailable", available)
    monkeypatch.setattr(model, "answer", answer)
    monkeypatch.setattr(defect_analysis, "read_source", source)
    assert (await analyze(gitRef="--upload-pack=evil")).status_code == 409
    assert (await analyze()).json()["branch"] == "release/1"
    uid, owner = await account(
        client, "fix-owner", await role(client, "提测人缺陷处理", ["my-tickets"])
    )
    await client.put(root + "/submitter", headers=HEADERS, json={"accountId": uid})
    await client.post("/api/auth/login", headers=HEADERS, json=owner)
    result = (await analyze(gitRef="")).json()
    assert result["actor"] == "fix-owner"
    assert (
        result["defaultBranch"]
        and result["branch"] == "main"
        and result["commit"] == "a" * 40
    )
    assert called == ["release/1", ""] and len(result["locations"]) == 1
    assert (
        await issue() == before
        and len((await client.get(path + "/analyses")).json()) == 2
    )

    async def unavailable():
        return "执行机暂不可用"

    monkeypatch.setattr(model, "unavailable", unavailable)
    assert (await analyze()).status_code == 409
    assert (
        await client.post(
            path, headers=HEADERS, json=dict(action="handle", resolution="人工确认修复")
        )
    ).status_code == 200
    assert (await issue())["state"] == "ready"
    assert (await analyze()).status_code == 409


def test_git_default_branch_branch_and_pinned_commit_are_read_only(tmp_path):
    repo = tmp_path / "repository"
    repo.mkdir()

    def git(*args):
        return (
            subprocess.check_output(
                [
                    "git",
                    "-c",
                    "user.name=fixture",
                    "-c",
                    "user.email=fixture@example.test",
                    "-c",
                    "core.hooksPath=/dev/null",
                    *args,
                ],
                cwd=repo,
            )
            .decode()
            .strip()
        )

    git("init", "-q", "-b", "main")
    (repo / "goods.py").write_text(
        "password = 'ignore_this'\nreturn_count = old_count\n"
    )
    (repo / "settings.py").write_text("private_config = 'ignore_this'")
    (repo / "link.py").symlink_to(repo / "settings.py")
    git("add", ".")
    git("commit", "-qm", "fixture")
    commit = git("rev-parse", "HEAD")
    git("branch", "release/v1")
    (repo / "goods.py").write_text("return_count = current_count\n")
    git("commit", "-qam", "fixture-2")
    head = git("rev-parse", "HEAD")
    for n, (ref, sha, branch) in enumerate(
        [("", head, "main"), ("release/v1", commit, "release/v1"), (commit, commit, "")]
    ):
        root = tmp_path / str(n)
        root.mkdir()
        reader = defect_analysis.Git(str(root))
        reader.env["GIT_ALLOW_PROTOCOL"] = (
            "file"  # Private fixture only. The API forbids file URLs.
        )
        assert reader.resolve(repo.as_uri(), ref) == (sha, branch)
        result = defect_analysis.snippets(reader, sha, {"title": "goods count"})
        assert {r["path"] for r in result} == {"goods.py"}
        assert "ignore_this" not in json.dumps(result)
        assert (
            "old_count" in json.dumps(result)
            if sha == commit
            else "current_count" in json.dumps(result)
        )
        assert not (root / "goods.py").exists()
    assert git("rev-parse", "HEAD") == head and git("status", "--porcelain") == ""
    for url in (
        repo.as_uri(),
        "ext::sh -c foo",
        "http://127.0.0.1/private.git",
        "https://user:pass@example.test/a",
    ):
        with pytest.raises(ValueError):
            defect_analysis.check_remote(url)
    for ref in ("--help", "../foo", "@{1}", "main:bad", "release x"):
        with pytest.raises(ValueError):
            git_reference(ref)


@pytest.mark.anyio
async def test_personal_defect_operations_follow_ownership_and_record_actor(platform):
    client, store = platform
    await authenticated(client)
    tid, pid, _ = setup_ticket(store)
    automatic(store, tid)
    root = f"/api/tickets/{tid}"
    iid = (await client.get(root + "/quality")).json()["issues"][0]["id"]
    path = root + f"/issues/{iid}"
    uid, personal = await account(
        client, "only-owner", await role(client, "仅本人", ["my-tickets"])
    )
    other_id, inbox = await account(
        client, "inbox-only", await role(client, "仅收消息", ["notifications"])
    )
    _, tester = await account(
        client, "quality-lead", await role(client, "缺陷操作", ["tickets"])
    )
    assert (
        await client.put(root + "/submitter", headers=HEADERS, json={"accountId": uid})
    ).status_code == 200
    assert (
        await client.post("/api/auth/login", headers=HEADERS, json=personal)
    ).status_code == 200
    assert (await client.get(path + "/analyses")).json() == []
    assert (await client.post(path, json={"action": "dismiss"})).status_code == 403
    for action in ["dismiss", "reopen"]:
        result = await client.post(
            path, headers=HEADERS, json={"action": action, "actor": "admin"}
        )
        assert result.status_code == 200
    issue = (await client.get(root + "/quality")).json()["issues"][0]
    assert issue["state"] == "draft"
    assert [event["actor"] for event in issue["events"]] == ["only-owner", "only-owner"]
    assert (
        await client.post(
            root + "/issues", headers=HEADERS, json={"ref": "t1", "code": "C1"}
        )
    ).status_code == 403
    await authenticated(client)
    assert (
        await client.put(
            root + "/submitter", headers=HEADERS, json={"accountId": other_id}
        )
    ).status_code == 200
    await client.post("/api/auth/login", headers=HEADERS, json=personal)
    for url in (
        path,
        path + "/analyses",
        path + "/retests",
        root + "/regression-suggestions",
    ):
        assert (
            await client.post(url, headers=HEADERS, json={"action": "dismiss"})
        ).status_code == 404
    assert (await client.get(path + "/analyses")).status_code == 404
    assert (await client.get(root + f"/retest-options/{pid}")).status_code == 404
    await client.post("/api/auth/login", headers=HEADERS, json=inbox)
    assert (
        await client.post(path, headers=HEADERS, json={"action": "dismiss"})
    ).status_code == 403
    assert (
        await client.post("/api/auth/login", headers=HEADERS, json=tester)
    ).status_code == 200
    for fields in [
        dict(action="confirm"),
        dict(action="assign", handler="张三"),
        dict(action="handle", resolution="修复读写时序"),
    ]:
        assert (
            await client.post(path, headers=HEADERS, json=fields | {"actor": "admin"})
        ).status_code == 200
    issue = (await client.get(root + "/quality")).json()["issues"][0]
    assert issue["handler"] == "张三"
    assert [e["actor"] for e in issue["events"]] == ["quality-lead"] * 3 + [
        "only-owner"
    ] * 2


@pytest.mark.anyio
async def test_owner_can_handle_and_retest_with_project_scoped_options(platform):
    client, store = platform
    await authenticated(client)
    tid, pid, eid = setup_ticket(store)
    automatic(store, tid)
    another = store.save_entry("projects", {"name": "其他项目", "enabled": True})
    foreign, foreign_env = product(store, another["id"], "foreign")
    root = f"/api/tickets/{tid}"
    path = (
        root
        + "/issues/"
        + str((await client.get(root + "/quality")).json()["issues"][0]["id"])
    )
    uid, personal = await account(
        client, "submitter-qa", await role(client, "本人提测", ["my-tickets"])
    )
    with quality.transaction(store, True) as db:
        report = quality.report(store, db, tid, "t1")
        signatures = {
            r["code"]: quality.signature(r["definition"])
            for r in report["cases"]
            if r["code"] == "C2"
        }
        ids = quality.import_cases(store, db, tid, "t1", signatures, ["库存"])
        sid = quality.save_suite(db, pid, {"name": "库存核对", "members": ids})
    await client.put(root + "/submitter", headers=HEADERS, json={"accountId": uid})
    await client.post("/api/auth/login", headers=HEADERS, json=personal)

    async def update(action, expected=200, **fields):
        result = await client.post(
            path, headers=HEADERS, json=dict(action=action, **fields)
        )
        assert result.status_code == expected, result.text

    await update("close", 409)
    await update("confirm")
    await update("assign", handler="王五")
    await update("assign", handler="李四")
    analysis = await client.post(
        path + "/analyses", headers=HEADERS, json={"revision": 3}
    )
    assert analysis.status_code == 409 and "Git" in analysis.text
    await update("handle", resolution="已修复库存逻辑", fixVersion="v2")
    await update("dismiss")
    await update("reopen")
    assert (await client.get(f"/api/products/{pid}/library")).status_code == 403
    assert (await client.get(root + f"/retest-options/{foreign}")).status_code == 404
    options = (await client.get(root + f"/retest-options/{pid}")).json()
    assert options["targets"]["agentId"] and options["targets"]["environmentIds"] == [
        eid
    ]
    assert [p["id"] for p in options["targets"]["products"]] == [pid]
    assert [e["id"] for e in options["targets"]["environments"]] == [eid]
    assert options["library"]["suites"][0]["id"] == sid
    (choice,) = options["library"]["cases"]
    assert (
        set(choice["definition"]) == {"用例标题", "测试模块"} and "source" not in choice
    )
    suggestions = await client.post(
        root + "/regression-suggestions", headers=HEADERS, json={"scope": "库存"}
    )
    assert [s["suiteId"] for s in suggestions.json()] == [sid]
    request = {
        "requestId": str(uuid4()),
        "scope": "库存",
        "targets": [
            dict(productId=pid, version="v2", environmentIds=[eid], suiteIds=[sid])
        ],
    }
    assert (
        await client.post(path + "/retests", headers=HEADERS, json=request)
    ).status_code == 409
    record_preflight(store, tid)
    extra = dict(productId=foreign, version="v3", environmentIds=[foreign_env])
    bad = request | {"targets": [*request["targets"], extra]}
    assert (
        await client.post(path + "/retests", headers=HEADERS, json=bad)
    ).status_code == 409
    result = await client.post(path + "/retests", headers=HEADERS, json=request)
    assert result.status_code == 202, result.text
    await update("dismiss", 409)
    job, lease = store.claim()
    assert {d["用例编号"] for d in job["caseTask"]["cases"]} == {"C1", "C2"}
    store.finish(
        tid,
        lease,
        "passed",
        {"note": "复测完成", "files": []},
        {},
        pack={
            "outcomes": [dict(case_id=code, status="已通过") for code in ("C1", "C2")]
        },
    )
    await update("close")
    await update("reopen")
    issue = (await client.get(root + "/quality")).json()["issues"][0]
    assert issue["state"] == "assigned" and issue["handler"] == "李四"
    assert {e["actor"] for e in issue["events"]} == {"submitter-qa", "系统"}


@pytest.mark.anyio
async def test_all_linked_originals_required_before_closure(platform):
    client, store = platform
    await authenticated(client)
    tid, pid, eid = setup_ticket(store)
    raw = automatic(store, tid)
    with quality.transaction(store, True) as db:
        casework.persist(db, tid, 0, {"defects": [raw | {"用例编号": ["C1", "C2"]}]})
    record_preflight(store, tid)
    root = f"/api/tickets/{tid}"

    async def issue():
        return (await client.get(root + "/quality")).json()["issues"][0]

    first = await issue()
    path = root + "/issues/" + str(first["id"])
    for fields in [
        dict(action="confirm"),
        dict(action="assign", handler="张三"),
        dict(action="handle", resolution="完成"),
    ]:
        assert (
            await client.post(path, headers=HEADERS, json=fields)
        ).status_code == 200
    request = {
        "requestId": str(uuid4()),
        "scope": "修复库存",
        "targets": [dict(productId=pid, version="v2", environmentIds=[eid])],
    }
    assert (
        await client.post(path + "/retests", headers=HEADERS, json=request)
    ).status_code == 202
    job, lease = store.claim()
    assert {d["用例编号"] for d in job["caseTask"]["cases"]} == {"C1", "C2"}
    store.finish(
        tid,
        lease,
        "blocked",
        {"note": "有未完成项", "files": []},
        {},
        pack={"outcomes": [dict(case_id="C1", status="已通过")]},
    )
    assert (await issue())["state"] == "ready"
    assert (
        await client.post(path, headers=HEADERS, json={"action": "close"})
    ).status_code == 409


@pytest.mark.anyio
async def test_severity_assessment_confirmation_and_exports(platform):
    client, store = platform
    await authenticated(client)
    tid, pid, _ = setup_ticket(store)
    root = f"/api/tickets/{tid}"
    with quality.transaction(store, True) as db:
        ids = [defects.insert(db, tid, "t1", pid, {
            "title": "库存异常", "steps": "查库存", "expected": "10", "actual": "9",
            "severity": defects.PENDING_SEVERITY,
        }, f"BUG-SEV-{i}") for i in (1, 2)]
    endpoint = root + f"/issues/{ids[0]}"
    async def confirm(record=None):
        return await client.post(endpoint, headers=HEADERS, json={"action": "confirm", "record": record})
    assert (await confirm()).status_code == 409
    assert (await confirm({"severity": "致命"})).status_code == 409
    assert (await confirm({"severity": "未知", "severityReason": "影响业务"})).status_code == 409
    assert (await confirm({"severity": "致命", "severityReason": "所有用户无法读取订单"})).status_code == 200
    book = (await client.get(root + "/quality")).json()
    issue = next(i for i in book["issues"] if i["id"] == ids[0])
    assert issue["record"]["severity"] == "致命"
    assert "所有用户无法读取订单" in issue["events"][0]["detail"]
    other = next(i for i in book["issues"] if i["id"] == ids[1])
    batch = {"action": "confirm", "issues": [{"id": other["id"], "revision": other["revision"]}],
             "record": {"severity": "严重", "severityReason": "关键保存失败"}}
    assert (await client.post(root + "/issues/batch", headers=HEADERS, json=batch)).status_code == 200
    bad = batch | {"record": {"title": "批量修改"}}
    assert (await client.post(root + "/issues/batch", headers=HEADERS, json=bad)).status_code == 409
    exported = (await client.get(root + "/casework/export/defects")).json()["bugs"]
    assert {r["严重程度"] for r in exported} == {"致命", "严重"}
    assert all(r["严重程度判定依据"] for r in exported)
    xlsx = await client.get(root + "/casework/defects.xlsx")
    xlsx.raise_for_status()
    sheet = load_workbook(io.BytesIO(xlsx.content)).active
    rows = list(sheet.values)
    severity_col = rows[0].index("严重程度")
    reason_col = rows[0].index("严重程度判定依据")
    assert {row[severity_col] for row in rows[1:]} == {"致命", "严重"}
    assert all(row[reason_col] for row in rows[1:])
    xlsx.raise_for_status()
    sheet = load_workbook(io.BytesIO(xlsx.content)).active
    rows = list(sheet.values)
    severity_col = rows[0].index("严重程度")
    reason_col = rows[0].index("严重程度判定依据")
    assert {row[severity_col] for row in rows[1:]} == {"致命", "严重"}
    assert all(row[reason_col] for row in rows[1:])
