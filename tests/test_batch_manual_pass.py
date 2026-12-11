"""Batch decisions must be atomic, reversible and separate from execution evidence."""

import asyncio
import json
from uuid import uuid4

import pytest
from test_casework import fields
from test_quality_workflow import HEADERS, authenticated, definition
from test_roles import account, role

from backend import casework, quality


def make_ticket(store):
    project = store.save_entry("projects", {"name": "批量验收", "enabled": True})
    tid = store.create(str(uuid4()), fields(project))["id"]
    _, lease = store.claim()
    run = "batch-manual-fixture"
    path = (
        store.directory / "runs" / f"qa-{tid}-0000aabb" / "reports" / f"qa-{tid}" / run
    )
    path.mkdir(parents=True)
    raw = [
        {"case_id": "A", "status": "未通过", "actual_result": "原始结果"},
        {"case_id": "B", "status": "阻塞", "reason": "环境受阻"},
        {"case_id": "C", "status": "待执行"},
        {"case_id": "D", "status": "已通过"},
    ]
    counts = {"total": 4, "passed": 1, "failed": 1, "blocked": 1, "pending": 1}
    artifact = path / "case_reconciliation.json"
    artifact.write_text(json.dumps({"cases": raw, "counts": counts}))
    cases = [definition(code, "用例" + code) for code in "ABCD"]
    cases[1]["备注"] = "手动执行"
    store.finish(
        tid,
        lease,
        "failed",
        {"note": "保留原始结论", "files": ["json"], "runId": run, "counts": counts},
        {"json": str(artifact.relative_to(store.directory / "runs"))},
        pack={"cases": cases, "outcomes": raw},
    )
    with quality.transaction(store, True) as db:
        casework.persist(
            db,
            tid,
            0,
            {"defects": [{"缺陷编号": "BUG-A", "标题": "测试缺陷", "用例编号": "A"}]},
        )
    return tid, artifact


async def targets(client, tid):
    response = await client.get(f"/api/tickets/{tid}/casework")
    response.raise_for_status()
    return {
        r["id"]: {"code": r["id"], "version": r["manualVersion"]}
        for r in response.json()["cases"]
    }


@pytest.mark.anyio
async def test_batch_preserves_results_and_issues_and_allows_individual_revoke(
    platform,
):
    client, store = platform
    await authenticated(client)
    tid, artifact = make_ticket(store)
    root = f"/api/tickets/{tid}"
    endpoint = root + "/casework/manual-pass"
    original = artifact.read_bytes()
    with quality.transaction(store) as db:
        issue = dict(
            db.execute("SELECT * FROM qa_issues WHERE ticket=?", (tid,)).fetchone()
        )
    choices = await targets(client, tid)
    body = {"cases": [choices[c] for c in "ABC"], "remark": "  人工复核通过  "}
    results = await asyncio.gather(
        *(
            client.post(endpoint + "/batch", json=body, headers=HEADERS)
            for _ in range(2)
        )
    )
    assert sorted(r.status_code for r in results) == [200, 409]
    assert next(r for r in results if r.status_code == 200).json() == {
        "saved": True,
        "count": 3,
    }
    with quality.transaction(store) as db:
        saved = db.execute(
            "SELECT * FROM case_manual_decisions WHERE ticket_id=?", (tid,)
        ).fetchall()
        assert len(saved) == 3 and {r["code"] for r in saved} == set("ABC")
        assert len({r["recorded"] for r in saved}) == 1
        assert {(r["actor"], r["remark"]) for r in saved} == {("admin", "人工复核通过")}
        assert (
            dict(
                db.execute("SELECT * FROM qa_issues WHERE ticket=?", (tid,)).fetchone()
            )
            == issue
        )
    rows = (await client.get(root + "/casework")).json()["cases"]
    assert [r["outcome"] for r in rows] == json.loads(original)["cases"]
    assert [r["id"] for r in rows if r.get("manualPass")] == list("ABC")
    (report,) = (await client.get(root + "/reports")).json()
    assert report["counts"]["passed"] == 4 and report["manualPassed"] == 3
    assert report["originalCounts"] == json.loads(original)["counts"]

    updated = await targets(client, tid)
    (
        await client.post(
            endpoint, headers=HEADERS, json={**updated["B"], "action": "revoke"}
        )
    ).raise_for_status()
    (report,) = (await client.get(root + "/reports")).json()
    assert report["counts"]["blocked"] == 1 and report["manualPassed"] == 2
    assert artifact.read_bytes() == original


@pytest.mark.anyio
async def test_invalid_or_unauthorized_selection_writes_nothing(platform):
    client, store = platform
    await authenticated(client)
    tid, _ = make_ticket(store)
    endpoint = f"/api/tickets/{tid}/casework/manual-pass/batch"
    choices = await targets(client, tid)
    a, b, passed = (choices[c] for c in "ABD")
    body = {"cases": [a, b]}
    assert (await client.post(endpoint, json=body)).status_code == 403
    for selection, expected in [
        ([], 422),
        ([a, a], 409),
        ([a, passed], 409),
        ([a, {**b, "code": "missing"}], 404),
        ([a, {**b, "version": "0" * 64}], 409),
    ]:
        response = await client.post(
            endpoint, headers=HEADERS, json={"cases": selection}
        )
        assert response.status_code == expected, response.text
    with quality.transaction(store, True) as db:
        db.execute(
            """INSERT INTO case_runs(ticket_id,request_key,mode,selection,definitions,status,created,updated)
                      VALUES(?, 'busy', 'execute', '["B"]', '[]', 'running', 1, 1)""",
            (tid,),
        )
    assert (await client.post(endpoint, headers=HEADERS, json=body)).status_code == 409
    rid = await role(client, "仅个人提测", ["my-tickets"])
    _, credentials = await account(client, "personal-only", rid)
    (
        await client.post("/api/auth/login", headers=HEADERS, json=credentials)
    ).raise_for_status()
    assert (await client.post(endpoint, headers=HEADERS, json=body)).status_code == 403
    with quality.transaction(store) as db:
        assert not db.execute(
            "SELECT 1 FROM case_manual_decisions WHERE ticket_id=?", (tid,)
        ).fetchone()
