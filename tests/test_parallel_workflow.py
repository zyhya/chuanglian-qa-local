"""Parallel development/testing gates and fix-retest scheduling."""
import json
from pathlib import Path
from uuid import uuid4

import pytest

from backend import casework, dispatch, preflight, quality, review_preflight
from backend.runner import Runner
from backend.store import now
from coverage_fixture import product_scope, record_preflight
from test_casework import fields
from test_defects import automatic, setup_ticket
from test_quality_workflow import HEADERS, product


async def login(client):
    response = await client.post("/api/auth/login", headers=HEADERS,
                                 json={"username": "admin", "password": "fixture-password"})
    response.raise_for_status()


@pytest.mark.anyio
async def test_review_pauses_until_manual_start_then_runs_preflight(platform, monkeypatch):
    client, store = platform
    await login(client)
    monkeypatch.setenv("CHUANGLIAN_INDEPENDENT_REVIEW", "0")
    project = store.save_entry("projects", {"name": "并行开发", "enabled": True, "description": ""})
    tid = store.create(str(uuid4()), fields(project) | product_scope(
        store, project, "https://parallel.example.test"))["id"]
    runner = Runner(store)
    driver = store.directory / "parallel-design-cli"
    driver.write_text('''#!/usr/bin/env python3
import json, sys
from pathlib import Path
job = json.loads(Path("submission.json").read_text())
assert job["phase"] == "review"
sys.path[:0] = TEST_PATHS
from coverage_fixture import write
write(Path.cwd(), "qa-" + str(job["id"]))
'''.replace("TEST_PATHS", repr([str(Path(__file__).resolve().parents[1]), str(Path(__file__).parent)])))
    driver.chmod(0o700)
    runner.binary = str(driver)
    await runner.execute(*store.claim())

    detail = (await client.get(f"/api/tickets/{tid}")).json()
    check = detail["reviewPreflight"]
    assert detail["status"] == "blocked" and check["state"] == "awaiting_start"
    assert review_preflight.run_next(store, runner) is False
    assert store.claim() is None

    started = await client.post(f"/api/tickets/{tid}/review-preflight", headers=HEADERS,
                                json={"revision": check["revision"]})
    assert started.status_code == 202
    assert (await client.get(f"/api/tickets/{tid}")).json()["reviewPreflight"]["state"] == "checking"

    def inspect(_, runner, body, *, manual_fingerprint):
        with quality.transaction(store) as db:
            fingerprint = preflight.context(db, body["projectId"], body["productId"],
                                            body["environmentIds"], body["agentId"])[1]
        return {"ok": True, "fingerprint": fingerprint, "checks": []}

    monkeypatch.setattr(preflight, "inspect", inspect)
    assert review_preflight.run_next(store, runner)
    job, _ = store.claim()
    assert job["id"] == tid and job["businessReady"]


@pytest.mark.anyio
async def test_defect_retest_can_be_started_and_scheduled_during_main_execution(platform):
    client, store = platform
    await login(client)
    tid, pid, eid = setup_ticket(store)
    automatic(store, tid)
    issue = (await client.get(f"/api/tickets/{tid}/quality")).json()["issues"][0]
    path = f"/api/tickets/{tid}/issues/{issue['id']}"
    for action in ({"action": "confirm"}, {"action": "assign", "handler": "开发"},
                   {"action": "handle", "resolution": "已修复", "fixVersion": "v2"}):
        response = await client.post(path, headers=HEADERS, json=action)
        assert response.status_code == 200, response.text
    with quality.transaction(store, True) as db:
        db.execute("""UPDATE tickets SET status='running',dispatchPhase='execute',lease='main-worker',
            heartbeat=?,updated=?,payload=json_set(payload,'$.execution.pageDriver','playwright') WHERE id=?""",
            (now(), now(), tid))
    record_preflight(store, tid)
    request = {"requestId": str(uuid4()), "scope": "修复库存", "targets": [{
        "productId": pid, "version": "v2", "environmentIds": [eid],
    }]}
    started = await client.post(path + "/retests", headers=HEADERS, json=request)
    assert started.status_code == 202, started.text
    with quality.transaction(store) as db:
        jobs = dispatch.queue(db)
        main = next(job for job in jobs if job.ticket == tid and not job.batch)
        retest = next(job for job in jobs if job.ticket == tid and job.batch > 0)
        assert main.status == "running" and retest.retest and retest.status == "queued"
        assert dispatch.conflict(retest, [main], []) == ("", None)
        assert dispatch.next_job(jobs, {retest.route}, {retest.engine}) == retest
    claimed, lease = store.claim({retest.route})
    assert claimed["id"] == tid and claimed["caseTask"]["id"] == retest.batch


@pytest.mark.anyio
async def test_case_batch_numbers_are_local_to_each_ticket(platform):
    client, store = platform
    await login(client)
    first_project = store.save_entry("projects", {"name": "车间批次甲", "enabled": True, "description": ""})
    second_project = store.save_entry("projects", {"name": "车间批次乙", "enabled": True, "description": ""})
    first_id = store.create(str(uuid4()), fields(first_project) | product_scope(
        store, first_project, "https://batch-a.example.test"))["id"]
    second_id = store.create(str(uuid4()), fields(second_project) | product_scope(
        store, second_project, "https://batch-b.example.test"))["id"]
    with quality.transaction(store, True) as db:
        created = []
        for tid in (first_id, second_id, first_id, second_id, first_id):
            created.append(db.execute("""INSERT INTO case_runs(ticket_id,request_key,mode,selection,definitions,created,updated)
                VALUES(?,?,'design','[]','[]',?,?) RETURNING id""", (tid, str(uuid4()), now(), now())).fetchone()[0])
        assert casework.batch_numbers(db, first_id) == {created[0]: 1, created[2]: 2, created[4]: 3}
        assert casework.batch_numbers(db, second_id) == {created[1]: 1, created[3]: 2}
    response = await client.get(f"/api/tickets/{first_id}/casework")
    assert response.status_code == 200
    assert [(run["id"], run["number"]) for run in response.json()["runs"]] == [
        (created[4], 3), (created[2], 2), (created[0], 1),
    ]
