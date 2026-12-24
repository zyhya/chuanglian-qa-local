import json
from contextlib import closing
from uuid import uuid4

import pytest

from backend import case_activity, casefiles, casework, progress, test_data
from backend.store import Store, now


def ticket(store, project, title):
    return store.create(
        str(uuid4()),
        dict(
            title=title,
            project=project["name"],
            projectId=project["id"],
            owner="测试员",
            version="v1",
            kind="ui",
            target="http://example.test",
            suite="smoke",
            scope="列表验证",
        ),
    )


@pytest.mark.anyio
async def test_project_deletion_preserves_references_and_project_ids(platform):
    client, store = platform
    headers = {"X-QA-Client": "workspace"}

    def project(name):
        return store.save_entry("projects", {"name": name, "enabled": True, "description": ""})

    with_ticket = project("已有提测")
    original = ticket(store, with_ticket, "历史提测")
    with_product = project("已有产品")
    store.save_entry("products", {
        "name": "课程", "enabled": True, "description": "", "projectId": with_product["id"],
    })
    with_database = project("已有数据库")
    with_attachment = project("已有附件")
    with closing(store.connect()) as db:
        db.execute("INSERT INTO project_databases(project_id,name,settings,credential) VALUES(?,'样例','{}',x'00')", (with_database["id"],))
        db.execute("INSERT INTO materials VALUES('fixture',?,'{}',x'00')", (with_attachment["id"],))
    empty = project("空项目")
    path = f"/api/catalog/projects/{empty['id']}"
    assert (await client.delete(path, headers=headers)).status_code == 401
    (await client.post("/api/auth/login", headers=headers, json={
        "username": "admin", "password": "fixture-password",
    })).raise_for_status()
    assert (await client.delete(path)).status_code == 403
    for item, relation in (
        (with_ticket, "提测单"), (with_product, "产品"),
        (with_database, "数据库配置"), (with_attachment, "提测附件"),
    ):
        blocked = await client.delete(f"/api/catalog/projects/{item['id']}", headers=headers)
        assert blocked.status_code == 409 and relation in blocked.json()["detail"]
    assert (await client.delete(path, headers=headers)).json() == {"id": empty["id"]}
    assert empty["id"] not in {
        row["id"] for row in (await client.get("/api/catalog?kinds=projects")).json()["projects"]
    }
    replacement = project(empty["name"])
    assert replacement["id"] > empty["id"]
    assert (await client.delete(path, headers=headers)).status_code == 404
    assert (await client.get(f"/api/tickets/{original['id']}")).json()["projectId"] == with_ticket["id"]


def test_existing_ticket_reads_latest_project_name_by_id(tmp_path):
    store = Store(tmp_path)
    fields = {"enabled": True, "description": ""}
    renamed = store.save_entry("projects", fields | {"name": "Platform"})
    other = store.save_entry("projects", fields | {"name": "其他项目"})
    original = ticket(store, renamed, "已有提测")
    unrelated = ticket(store, other, "其他提测")
    with closing(store.connect()) as db:
        db.execute("UPDATE tickets SET payload=json_set(payload,'$.project','Platform') WHERE id=?", (original["id"],))
        db.execute("UPDATE projects SET name=? WHERE id=?", ("PLATFORM", renamed["id"]))

    actual = {row["id"]: row for row in store.all()}
    assert actual[original["id"]] == (original | {"project": "PLATFORM"})
    assert actual[unrelated["id"]] == unrelated


def test_progress_is_visible_before_finish_and_bound_to_lease(tmp_path):
    store = Store(tmp_path)
    pr = store.save_entry(
        "projects", {"name": "样例", "enabled": True, "description": ""}
    )
    t = ticket(store, pr, "表单")
    tid = t["id"]
    _, lease = store.claim()
    rows = [{"用例编号": c, "用例标题": c} for c in ("C1", "C2", "C3")]
    store.finish(
        tid,
        lease,
        "blocked",
        {"note": "初始状态", "files": []},
        {},
        pack={"cases": rows},
    )
    from coverage_fixture import record_resolved_review
    record_resolved_review(store, tid)
    casework.enqueue(store, tid, str(uuid4()), "execute", ["C1", "C2", "C3"], now())
    job, lease = store.claim()
    task = job["caseTask"]
    root = tmp_path / "runs" / "qa-1-12345678"
    m = casefiles.scoped_manifest(root, "qa-1", task, "ui")
    location = root / "reports" / "qa-1" / m["run_id"]
    evidence = location / "evidence"
    evidence.mkdir()
    (evidence / "C1-check.txt").write_text("first observation")
    (evidence / "C30-check.txt").write_text("different case")
    (location / "case_progress.json").write_text(
        json.dumps(
            {"project_id": "qa-1", "run_id": m["run_id"], "started": ["C2", "foreign"]}
        )
    )

    def sync(token=lease):
        live = case_activity.observe(root, "qa-1", "smoke", m)
        case_activity.sync(store, tid, token, task["id"], live)
        return casework.dossier(store, tid)["activity"]["runs"][0]["outcomes"]

    assert sync("old-lease") == [
        {"case_id": code, "status": "等待单条回传"} for code in ("C1", "C2", "C3")
    ]
    assert [r["status"] for r in sync()] == [
        case_activity.EVIDENCE,
        "执行中",
        case_activity.WAITING,
    ]
    done = dict(
        case_id="C1",
        status="已通过",
        actual_result="可见",
        expected_result="可见",
        evidence=["evidence/C1-check.txt"],
    )
    result = location / "execution_result.json"
    result.write_text(
        json.dumps(
            {
                "project_id": "qa-1",
                "run_id": m["run_id"],
                "cases": [done, {"case_id": "C3", "status": "待执行"}],
            }
        )
    )
    assert sync()[0] == done
    assert casefiles.scoped_results(root, m) is None
    result.write_text("{")
    assert sync()[0] == done
    store.finish(tid, lease, "blocked", {"note": "执行器停止", "files": []}, {})
    book = casework.dossier(store, tid)
    assert not book["activity"]["runs"] and [
        r["status"] for r in book["runs"][0]["outcomes"]
    ] == ["已通过", "阻塞", "阻塞"]
    case_activity.sync(
        store, tid, lease, task["id"], {"C1": {"case_id": "C1", "status": "执行中"}}
    )
    assert casework.dossier(store, tid)["cases"][0]["outcome"] == done


def test_live_observation_keeps_raw_result_until_data_register_exists(tmp_path):
    project = "qa-1"
    requirement = {
        "key": "lead",
        "mode": "select",
        "condition": "存在有效线索",
        "prepare": "在线索列表查询",
        "locate": "按线索名称定位",
        "check_fields": ["状态"],
        "cleanup": "只读，无需清理",
    }
    job = {"projectId": 1, "productId": 2, "testEnvironments": [
        {"id": 2, "terminal": "web", "entry": "https://crm.example.test/"},
    ]}
    scope = test_data.context(project, job, [{"用例编号": "C1", test_data.FIELD: [requirement]}])
    test_data.write_json(tmp_path / test_data.CONTEXT, scope)
    batch = tmp_path / "reports" / project / "smoke"
    (batch / "evidence").mkdir(parents=True)
    (batch / "evidence" / "C1.txt").write_text("实际页面结果")
    manifest = {"project_id": project, "run_id": "smoke", "suite": "smoke",
                "cases": [{"case_id": "C1", "executor": "codex-computer-use"}]}
    test_data.write_json(batch / "execution_manifest.json", manifest)
    test_data.write_json(batch / "execution_result.json", {
        "project_id": project, "run_id": "smoke",
        "cases": [{"case_id": "C1", "status": "未通过", "actual_result": "实际失败",
                   "expected_result": "应成功", "evidence": ["evidence/C1.txt"]}],
    })
    assert case_activity.observe(tmp_path, project, "smoke")["C1"]["status"] == "未通过"
    strict = casefiles.scoped_results(tmp_path, manifest)
    assert strict["rows"][0]["status"] == "阻塞" and strict["data_adjusted"] is True


def test_active_batch_hides_stale_blocked_outcomes_and_keeps_live_progress():
    row = {
        "id": 192, "request_key": "continue", "mode": "execute", "status": "running",
        "selection": json.dumps(["A", "B", "C", "D"]), "definitions": "[]",
        "created": 1, "updated": 2, "note": "执行中",
        "outcomes": json.dumps([
            {"case_id": "A", "status": "已通过", "actual_result": "保留通过结果"},
            {"case_id": "B", "status": "阻塞", "reason": "上次执行器已停止"},
            {"case_id": "C", "status": "执行中", "live": True},
            {"case_id": "D", "status": "阻塞", "reason": "上次阻塞", "live": True},
        ], ensure_ascii=False),
    }
    active = casework.batch_summary(row, 12)
    assert [(item["case_id"], item["status"]) for item in active["outcomes"]] == [
        ("A", "已通过"), ("B", "等待单条回传"), ("C", "执行中"), ("D", "阻塞"),
    ]
    assert all("live" not in item for item in active["outcomes"])
    finished = casework.batch_summary(row | {"status": "blocked"}, 12)
    assert [item["status"] for item in finished["outcomes"]] == ["已通过", "阻塞", "执行中", "阻塞"]


def test_active_batch_list_progress_does_not_count_previous_blockers(tmp_path):
    store = Store(tmp_path)
    project = store.save_entry("projects", {"name": "进度", "enabled": True, "description": ""})
    tid = ticket(store, project, "续跑进度")["id"]
    codes = ["A", "B", "C"]
    stale = [{"case_id": code, "status": "阻塞", "reason": "执行器已停止"} for code in codes]
    with closing(store.connect()) as db:
        db.execute(
            """INSERT INTO case_runs(ticket_id,request_key,mode,selection,definitions,status,created,updated,outcomes)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (tid, "continue", "execute", json.dumps(codes), "[]", "running", now(), now(), json.dumps(stale)),
        )
        snapshot = progress.list_snapshots(db, [tid])[tid]
        assert snapshot["summary"] == "执行中 · 等待 3 条用例回传"
        assert "metric" not in snapshot
        live = stale + [{"case_id": "A", "status": "执行中", "live": True}]
        db.execute("UPDATE case_runs SET outcomes=? WHERE ticket_id=?", (json.dumps(live), tid))
        snapshot = progress.list_snapshots(db, [tid])[tid]
        assert snapshot["summary"] == "执行中 · 已回传进度 1/3 条"
        assert "metric" not in snapshot
        complete = stale + [{"case_id": "A", "status": "已通过", "live": True}]
        db.execute("UPDATE case_runs SET outcomes=? WHERE ticket_id=?", (json.dumps(complete), tid))
        snapshot = progress.list_snapshots(db, [tid])[tid]
        assert snapshot["summary"] == "已执行 1/3 条"
        assert snapshot["metric"] == {"completed": 1, "total": 3, "unit": "条"}


def test_primary_manifest_and_verified_result_survive_worker_interruption(tmp_path):
    store = Store(tmp_path)
    project = store.save_entry(
        "projects", {"name": "主单", "enabled": True, "description": ""}
    )
    tid = ticket(store, project, "冒烟")["id"]
    _, lease = store.claim()
    store.save_design(tid, lease, [{"用例编号": "A1", "用例标题": "课程"}])
    root = tmp_path / "runs" / "qa-1-aaaaaaaa"
    folder = root / "reports/qa-1/smoke-1"
    folder.mkdir(parents=True)
    ident = {"project_id": "qa-1", "run_id": folder.name}
    (folder / "execution_manifest.json").write_text(
        json.dumps(
            dict(
                ident,
                suite="smoke",
                cases=[{"case_id": "A1", "executor": "codex-computer-use"}],
            )
        )
    )
    (folder / "observed.txt").write_text("observed")
    done = dict(
        case_id="A1",
        status="已通过",
        actual_result="可见",
        expected_result="可见",
        evidence=["observed.txt"],
    )
    (folder / "execution_result.json").write_text(json.dumps(dict(ident, cases=[done])))
    case_activity.sync(
        store, tid, lease, 0, case_activity.observe(root, "qa-1", "smoke")
    )
    assert casework.dossier(store, tid)["activity"]["primary"][0]["status"] == "已通过"
    with closing(store.connect()) as db:
        db.execute("UPDATE tickets SET heartbeat=0 WHERE id=?", (tid,))
    store.claim()
    book = casework.dossier(store, tid)
    assert (
        book["activity"]["primary"] == []
        and book["cases"][0]["outcome"]["actual_result"] == "可见"
    )


@pytest.mark.anyio
async def test_split_reads_and_change_revisions(platform):
    client, store = platform
    for url in (
        "/api/dashboard",
        "/api/tickets",
        "/api/catalog",
        "/api/runner",
        "/api/changes",
    ):
        assert (await client.get(url)).status_code == 401
    (
        await client.post(
            "/api/auth/login",
            headers={"X-QA-Client": "workspace"},
            json={"username": "admin", "password": "fixture-password"},
        )
    ).raise_for_status()
    p = store.save_entry(
        "projects", {"name": "拆分验证", "enabled": True, "description": ""}
    )
    for i in range(13):
        ticket(store, p, "课程" + str(i))
    last = ticket(store, p, "内容%_校验")
    page = (await client.get("/api/tickets?page=2&size=10")).json()
    assert page["total"] == 14 and len(page["items"]) == 4
    assert not {"events", "attachments", "scope", "result"} & set(page["items"][0])
    assert (await client.get("/api/tickets", params={"q": "QA-0014"})).json()["items"][
        0
    ]["id"] == last["id"]
    assert (await client.get("/api/tickets", params={"q": "%_"})).json()["total"] == 1
    assert (await client.get("/api/tickets?reports=true")).json()["total"] == 0
    assert (await client.get("/api/tickets/14")).json()["events"]
    assert "tickets" not in (await client.get("/api/workspace")).json()
    assert len((await client.get("/api/workspace?legacy=true")).json()["tickets"]) == 14
    assert (await client.get("/api/dashboard")).json()["counts"]["queued"] == 14
    assert set((await client.get("/api/catalog?kinds=models")).json()) == {"models"}
    assert "modelOptions" not in (await client.get("/api/runner")).json()
    job, lease = store.claim()
    with closing(store.connect()) as db:

        def versions():
            return dict(
                db.execute("SELECT topic, rev FROM view_revisions WHERE scope IN (0,1)")
            )

        before = versions()
        store.pulse(job["id"], lease)
        assert versions() == before
        store.pulse(job["id"], lease, "阶段更新")
        after = versions()
        assert after["ticket"] > before["ticket"] and after["list"] == before["list"]
