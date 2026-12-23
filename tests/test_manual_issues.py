"""Manual-execution cases can report and verify defects without entering auto batches."""

import io
import json
from uuid import uuid4

import pytest
from PIL import Image

from coverage_fixture import record_preflight
from test_quality_workflow import HEADERS, authenticated, definition, origin, product
from test_roles import account, role

from backend import quality, retests


def manual_ticket(store):
    project = store.save_entry("projects", {"name": "手动缺陷", "enabled": True, "description": ""})["id"]
    pid, eid = product(store, project, "goods")
    automatic = definition("A1", "自动核对") | {"备注": "【冒烟】"}
    manual = definition("M1", "人工核对导出") | {"备注": "手动执行"}
    tid, _ = origin(store, project, pid, eid, [automatic, manual], failed=None)
    with quality.transaction(store, True) as db:
        quality.record_reviewed_cases(db, tid, [automatic, manual])
    return tid, pid, eid


def issue_body(code="M1"):
    return {
        "requestId": str(uuid4()),
        "code": code,
        "title": "导出按钮点击后空白页",
        "preconditions": "使用具备导出权限的账号登录",
        "steps": "进入线索列表，筛选已分配数据，点击导出。",
        "expected": "下载包含筛选结果的 Excel 文件。",
        "actual": "打开空白页且没有下载文件。",
        "data": "自动化测试导出筛选数据",
        "severity": "待评估",
        "severityReason": "",
        "evidenceNote": "页面控制台提示导出任务异常",
    }


@pytest.mark.anyio
async def test_manual_case_issue_flow_uses_manual_verification(platform):
    client, store = platform
    await authenticated(client)
    tid, pid, eid = manual_ticket(store)
    root = f"/api/tickets/{tid}"

    body = issue_body()
    created = await client.post(root + "/manual-issues", headers=HEADERS, json=body)
    assert created.status_code == 201, created.text
    result = created.json()
    assert result["state"] == "draft"
    iid = result["id"]

    repeated = await client.post(root + "/manual-issues", headers=HEADERS, json=body)
    assert repeated.status_code == 201 and repeated.json()["id"] == iid
    changed = await client.post(
        root + "/manual-issues", headers=HEADERS, json=body | {"title": "另一条描述"}
    )
    assert changed.status_code == 409

    automatic = await client.post(root + "/manual-issues", headers=HEADERS, json=issue_body("A1"))
    assert automatic.status_code == 201, automatic.text
    automatic_id = automatic.json()["id"]

    async def book():
        return (await client.get(root + "/quality")).json()

    issue = next(row for row in (await book())["issues"] if row["id"] == iid)
    assert issue["manual"] is True and issue["manualCase"] is True
    assert issue["sources"][0]["code"] == "M1"
    assert issue["record"]["actual"] == body["actual"]
    assert issue["record"]["reporter"] == "平台"
    automatic_issue = next(row for row in (await book())["issues"] if row["id"] == automatic_id)
    assert automatic_issue["manual"] is True and automatic_issue["manualCase"] is False
    case = next(row for row in (await client.get(root + "/casework")).json()["cases"] if row["id"] == "M1")
    assert case["outcome"]["status"] == "未通过" and case["outcome"]["manual"] is True

    async def action(name, expected=200, **fields):
        current = next(row for row in (await book())["issues"] if row["id"] == iid)
        response = await client.post(
            root + f"/issues/{iid}", headers=HEADERS,
            json={"action": name, "revision": current["revision"], **fields},
        )
        assert response.status_code == expected, response.text
        return response

    await action("confirm", record={"severity": "严重", "severityReason": "影响全部线索导出"})
    await action("assign", handler="张三")
    await action("handle", resolution="修复导出任务空指针", fixVersion="v1.0.1")

    blocked = await client.post(
        root + f"/issues/{iid}/retests", headers=HEADERS,
        json={
            "requestId": str(uuid4()), "scope": "导出修复", "revision": 3,
            "targets": [{"productId": pid, "version": "v1.0.1", "environmentIds": [eid]}],
        },
    )
    assert blocked.status_code == 409 and "人工复测" in blocked.text

    await action("manualVerify", remark="修复后人工核对可正常下载")
    case = next(row for row in (await client.get(root + "/casework")).json()["cases"] if row["id"] == "M1")
    assert case["outcome"]["status"] == "已通过"
    await action("close")
    await action("manualVerify", expected=409)
    await action("reopen")
    reopened = next(row for row in (await book())["issues"] if row["id"] == iid)
    assert reopened["state"] == "assigned"
    case = next(row for row in (await client.get(root + "/casework")).json()["cases"] if row["id"] == "M1")
    assert case["outcome"]["status"] == "未通过"

    await action("dismiss", remark="重新核验后确认不是产品缺陷")
    case = next(row for row in (await client.get(root + "/casework")).json()["cases"] if row["id"] == "M1")
    assert case["outcome"]["status"] == "未通过"
    assert case["manualPass"] and case["manualPass"][0]["issue"] == result["number"]


@pytest.mark.anyio
async def test_manual_issue_requires_approved_case_and_idle_ticket(platform):
    client, store = platform
    await authenticated(client)
    tid, _, _ = manual_ticket(store)
    root = f"/api/tickets/{tid}"
    with quality.transaction(store, True) as db:
        db.execute("DELETE FROM qa_approvals WHERE ticket=? AND code='M1'", (tid,))
    unapproved = await client.post(root + "/manual-issues", headers=HEADERS, json=issue_body())
    assert unapproved.status_code == 409 and "评审" in unapproved.text

    with quality.transaction(store, True) as db:
        quality.record_reviewed_cases(db, tid, [definition("M1", "人工核对导出") | {"备注": "手动执行"}])
        db.execute("UPDATE tickets SET status='running' WHERE id=?", (tid,))
    running = await client.post(root + "/manual-issues", headers=HEADERS, json=issue_body())
    assert running.status_code == 409 and "任务" in running.text


@pytest.mark.anyio
async def test_manually_reported_bug_on_automatic_case_uses_normal_retest(platform):
    client, store = platform
    await authenticated(client)
    tid, pid, eid = manual_ticket(store)
    root = f"/api/tickets/{tid}"
    created = await client.post(root + "/manual-issues", headers=HEADERS, json=issue_body("A1"))
    assert created.status_code == 201, created.text
    iid = created.json()["id"]

    async def update(action, **fields):
        issue = next(
            row for row in (await client.get(root + "/quality")).json()["issues"]
            if row["id"] == iid
        )
        response = await client.post(
            root + f"/issues/{iid}", headers=HEADERS,
            json={"action": action, "revision": issue["revision"], **fields},
        )
        assert response.status_code == 200, response.text

    await update("confirm", record={"severity": "一般", "severityReason": "人工回归发现"})
    await update("assign", handler="张三")
    await update("handle", resolution="修复自动核对逻辑", fixVersion="v1.1")
    record_preflight(store, tid)
    started = await client.post(
        root + f"/issues/{iid}/retests", headers=HEADERS,
        json={
            "requestId": str(uuid4()), "scope": "修复自动核对", "revision": 3,
            "targets": [{"productId": pid, "version": "v1.1", "environmentIds": [eid]}],
        },
    )
    assert started.status_code == 202, started.text
    rid = started.json()["id"]
    with quality.transaction(store, True) as db:
        run_id = db.execute("SELECT run FROM qa_targets WHERE retest=?", (rid,)).fetchone()["run"]
        outcome = [{
            "case_id": "A1", "status": "已通过", "actual_result": "人工核对修复后正常",
            "expected_result": "按编号回查正常", "evidence": [],
        }]
        db.execute(
            "UPDATE case_runs SET status='passed',updated=?,outcomes=? WHERE id=?",
            (quality.stamp(), quality.encode(outcome), run_id),
        )
        retests.settle(db, tid)

    issue = next(row for row in (await client.get(root + "/quality")).json()["issues"] if row["id"] == iid)
    assert issue["state"] == "verified"
    case = next(row for row in (await client.get(root + "/casework")).json()["cases"] if row["id"] == "A1")
    assert case["outcome"]["status"] == "已通过"


@pytest.mark.anyio
async def test_manual_issue_evidence_upload_and_personal_owner_access(platform):
    client, store = platform
    await authenticated(client)
    tid, _, _ = manual_ticket(store)
    root = f"/api/tickets/{tid}"
    image = io.BytesIO()
    Image.new("RGB", (4, 4), "white").save(image, format="PNG")
    png = image.getvalue()
    body = issue_body()
    uploaded = await client.post(
        root + "/manual-issues", headers=HEADERS,
        data={"issue": json.dumps(body)},
        files=[("image", ("异常页面.png", png, "image/png"))],
    )
    assert uploaded.status_code == 201, uploaded.text
    iid = uploaded.json()["id"]
    issue = next(row for row in (await client.get(root + "/quality")).json()["issues"] if row["id"] == iid)
    assert "缺陷截图/" in issue["record"]["evidence"]
    files = (await client.get(root + f"/issues/{iid}/evidence")).json()
    assert len(files) == 1
    assert files[0]["name"] == "异常页面.png" and files[0]["image"] is True
    picture = await client.get(root + f"/issues/{iid}/evidence/{files[0]['key']}")
    assert picture.status_code == 200 and picture.content == png
    assert picture.headers["content-type"] == "image/png"

    bad = await client.post(
        root + "/manual-issues", headers=HEADERS,
        data={"issue": json.dumps(issue_body())},
        files=[("image", ("notes.txt", b"not an image", "text/plain"))],
    )
    assert bad.status_code == 422

    owner_id, owner = await account(client, "manual-owner", await role(client, "手动缺陷本人", ["my-tickets"]))
    other_id, other = await account(client, "manual-other", await role(client, "非本人", ["my-tickets"]))
    (await client.put(root + "/submitter", headers=HEADERS, json={"accountId": owner_id})).raise_for_status()
    (await client.post("/api/auth/login", headers=HEADERS, json=owner)).raise_for_status()
    owned = await client.post(root + "/manual-issues", headers=HEADERS, json=issue_body())
    assert owned.status_code == 201, owned.text

    await authenticated(client)
    assigned = await client.put(root + "/submitter", headers=HEADERS, json={"accountId": owner_id})
    assigned.raise_for_status()
    assert assigned.json()["submitter"]["id"] == owner_id
    switched = await client.post("/api/auth/login", headers=HEADERS, json=other)
    switched.raise_for_status()
    assert switched.json()["user"]["username"] == "manual-other"
    denied = await client.post(root + "/manual-issues", headers=HEADERS, json=issue_body())
    assert denied.status_code == 404
