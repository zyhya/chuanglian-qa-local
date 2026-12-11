import re
import sqlite3
import json

import httpx
import pytest

from backend import data_preparation as prep
from backend.run_access import run_access


def test_mobile_pool_is_distinct_and_only_for_new_input():
    fresh = [{"mode": "absent", "condition": "未占用的手机号"}]
    pools = prep.phone_candidates({"A": fresh, "B": fresh, "C": [{"mode":"select","condition":"已有手机号"}]})
    assert set(pools) == {"A", "B"}
    values = pools["A"] + pools["B"]
    assert len(values) == len(set(values)) == 32
    assert all(re.fullmatch(r"1[3-9][0-9]{9}", v) for v in values)
    assert all(v[:3] in prep.PHONE_PREFIXES for v in values)


def test_mobile_pool_covers_ten_rows_with_main_and_backup_numbers():
    plans = {"CP-006": [{"mode": "absent", "condition": "本轮 10 条独立测试姓名及主备手机号未占用。"}]}
    numbers = prep.phone_candidates(plans)["CP-006"]
    assert len(numbers) == 100  # 20 required numbers, with one bulk pool for collisions
    assert len(set(numbers)) == len(numbers)


def test_separately_authorized_authentication_origin():
    origin = "https://5000.example.test"
    hint = prep.authentication_hint(origin)
    assert origin in hint and "页面登录、查询" in hint and "其他跨源请求仍须拦截" in hint
    for invalid in ("http://5000.example.test", "https://user@example.test", "https://example.test/path"):
        with pytest.raises(ValueError):
            prep.authentication_hint(invalid)

    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE qa_preparation_access(ticket INTEGER PRIMARY KEY,target TEXT,entry TEXT,credential BLOB)")
    db.execute("CREATE TABLE tickets(id INTEGER PRIMARY KEY,status TEXT,lease TEXT)")
    db.execute("CREATE TABLE case_runs(ticket_id INTEGER,status TEXT,lease TEXT)")
    prep.setup(db)
    assert "auth_origin" in {row[1] for row in db.execute("PRAGMA table_info(qa_preparation_access)")}
    assert "linked_apps" in {row[1] for row in db.execute("PRAGMA table_info(qa_preparation_access)")}
    assert "allow_cross_origin" in {row[1] for row in db.execute("PRAGMA table_info(qa_preparation_access)")}


def test_ticket_cross_origin_preparation_hint_keeps_credentials_on_login_page():
    assert prep.cross_origin_hint(False) == ""
    hint = prep.cross_origin_hint(True)
    assert "不要因来源变化拦截浏览器请求" in hint
    assert "登录凭据只在对应的测试登录页输入" in hint


def test_linked_preparation_app_is_tied_to_exact_entry_and_existing_account():
    entry = "http://channel.example.test/login"
    value = json.dumps([{"entry": entry, "account_index": 3, "label": "渠道管理平台"}])
    assert prep.linked_app_entries(value, 12, ["http://crm.example.test/login"]) == [
        (entry, 3, "渠道管理平台")]
    auxiliary = json.dumps([{"entry": "http://users.example.test/login", "account_index": 13,
                             "label": "用户管理中心"}])
    assert prep.linked_app_entries(auxiliary, 13, ["http://crm.example.test/login"]) == [
        ("http://users.example.test/login", 13, "用户管理中心")]
    for invalid in (
        json.dumps([{"entry": "http://crm.example.test/login", "account_index": 3, "label": "重复"}]),
        json.dumps([{"entry": "http://other.example.test/login?token=x", "account_index": 3, "label": "带参数"}]),
        json.dumps([{"entry": entry, "account_index": 13, "label": "越界"}]),
    ):
        with pytest.raises(ValueError):
            prep.linked_app_entries(invalid, 12, ["http://crm.example.test/login"])


def test_linked_preparation_login_cannot_be_used_on_another_origin(tmp_path):
    entry = "http://channel.example.test/login"
    access = {
        "databases": [], "auth": None,
        "testEnvironments": [{"id": -14, "terminal": "web", "entry": entry}],
        "testLogins": [{"environmentId": -14, "username": "test-account", "password": "test-secret"}],
    }
    with run_access(tmp_path, "", access):
        connection = json.loads((tmp_path / ".qa-access.json").read_text())
        headers = {"Authorization": "Bearer " + connection["token"]}
        endpoint = connection["url"] + "/test-login"
        allowed = httpx.post(endpoint, headers=headers, json={"url": entry, "account": 1})
        denied = httpx.post(endpoint, headers=headers, json={"url": "http://other.example.test/login", "account": 1})
        assert allowed.status_code == 200
        assert allowed.json()["username"] == "test-account"
        assert denied.status_code == 422


def test_preparation_batch_summary_identifies_preparation_only():
    from backend import casework

    row = {"id": 1, "mode": "execute", "request_key": "prepare-only:batch",
           "selection": '["A"]', "status": "running", "created": 1,
           "updated": 1, "note": "", "outcomes": "[]"}
    assert casework.batch_summary(row)["preparationOnly"] is True
    assert casework.batch_summary(row | {"request_key": "batch"})["preparationOnly"] is False


def test_note_scoped_to_ticket_attempt_and_blocked_case():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE tickets(id INTEGER PRIMARY KEY, status, lease);
        CREATE TABLE ticket_attempts(ticket_id);
        CREATE TABLE case_runs(ticket_id,status,lease);
    """)
    prep.setup(db)
    for tid in (1,2):
        db.execute("INSERT INTO qa_data_preparation VALUES(?,'t1','A','测试','blocked','缺样本','',1)", (tid,))
    prep.supplement(db,1,"A","入口一")
    prep.supplement(db,1,"A","入口二")
    def row(tid):
        return prep.details(db,tid,"blocked",1,12)["items"][0]
    assert row(1)["supplement"] == "入口二" and "supplement" not in row(2)
    assert prep.summary(db,1)["blocked"] == 1
    db.execute("UPDATE qa_data_preparation SET state='ready' WHERE ticket=1")
    with pytest.raises(ValueError):
        prep.supplement(db,1,"A","过期修改")
    db.execute("INSERT INTO ticket_attempts VALUES(2)")
    assert prep.details(db,2,"blocked",1,12)["total"] == 0


@pytest.mark.anyio
async def test_save_blocked_note(platform):
    from uuid import uuid4
    from test_casework import HEADERS, fields, login

    client, store = platform
    project = store.save_entry("projects", {"name": "补充资料", "enabled": True})
    tid = store.create(str(uuid4()), fields(project))["id"]
    job, lease = store.claim()
    prep.publish(store, job, lease, {"A":"测试"}, {}, {"A":"缺入口"})
    url = f"/api/tickets/{tid}/data-preparation"
    body = {"note": "首页进入渠道管理"}
    assert (await client.put(url+"/A", headers=HEADERS, json=body)).status_code == 401
    await login(client)
    assert (await client.put(url+"/B", headers=HEADERS, json=body)).status_code == 409
    assert (await client.put(url+"/A", headers=HEADERS, json=body)).status_code == 200
    result = (await client.get(url)).json()["items"][0]
    assert result["supplement"] == body["note"] and result["state"] == "blocked"


def test_data_and_business_blockers_are_distinct():
    import json
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE tickets(id INTEGER PRIMARY KEY, status, lease);
        CREATE TABLE ticket_attempts(ticket_id);
        CREATE TABLE case_runs(ticket_id,status,lease);
        CREATE TABLE qa_report_cases(ticket, ref, rows);
    """)
    prep.setup(db)
    for code, state in (("A", "ready"), ("B", "blocked")):
        db.execute("INSERT INTO qa_data_preparation VALUES(1,'t1',?,'测试',?,'','',1)", (code, state))
    rows = [{"code": k, "definition": {"测试数据方案": [] if k == "C" else [{}]},
             "outcome": {"status": "阻塞"}} for k in "ABC"]
    db.execute("INSERT INTO qa_report_cases VALUES(1,'t1',?)", (json.dumps(rows),))
    assert prep.report_scope(db, 1) == {"total": 3, "exempt": ["C"], "otherBlocked": ["A", "C"]}
    db.execute("DELETE FROM qa_data_preparation WHERE code='B'")
    assert prep.report_scope(db, 1) is None


@pytest.mark.anyio
async def test_batch_append_and_invalid_set(platform):
    from uuid import uuid4
    from test_casework import HEADERS, fields, login
    client, store = platform
    project = store.save_entry("projects", {"name":"批量资料","enabled":True})
    tid = store.create(str(uuid4()), fields(project))["id"]
    job, lease = store.claim()
    prep.publish(store, job, lease, {"A":"甲","B":"乙"}, {}, {"A":"缺资料","B":"缺资料"})
    url = f"/api/tickets/{tid}/data-preparation"
    await login(client)
    for notes, status in [({"A":"a","B":"b"},200),({"A":"错","C":"错"},409),({"A":"说明","B":"说明"},200)]:
        assert (await client.put(url,headers=HEADERS,json={"notes":notes})).status_code == status
    assert [r["supplement"] for r in (await client.get(url)).json()["items"]] == ["a\n说明","b\n说明"]


@pytest.mark.anyio
async def test_prepare_only_preserves_outcomes(platform):
    from uuid import uuid4
    from test_casework import fields, login
    from backend import casework, quality
    from backend.store import now
    client, store = platform
    project = store.save_entry("projects", {"name":"仅准备","enabled":True})
    tid = store.create(str(uuid4()), fields(project))["id"]
    job, lease = store.claim()
    case = {"用例编号":"A","用例标题":"示例","测试数据方案":[{"key":"sample"}]}
    other_case = {"用例编号": "B", "用例标题": "正式执行"}
    prior = {"case_id":"A","status":"阻塞","reason":"历史记录"}
    with quality.transaction(store, True) as db:
        casework.persist(db, tid, 0, {"cases":[case, other_case], "outcomes":[prior]})
    store.finish(tid,lease,"blocked",{"note":"缺少数据","files":[]},{})
    with quality.transaction(store, True) as db:
        batch = db.execute("""INSERT INTO case_runs(ticket_id,request_key,mode,selection,definitions,created,updated)
            VALUES(?,?,'execute',?,?,?,?) RETURNING id""",
            (tid,"prepare-only:"+str(uuid4()),quality.encode(["A"]),quality.encode([case]),now(),now())).fetchone()[0]
        assert casework.claim(db,"lease",now(),batch)["preparationOnly"]
        queued = db.execute("""INSERT INTO case_runs(ticket_id,request_key,mode,selection,definitions,created,updated)
            VALUES(?,?,'execute',?,?,?,?) RETURNING id""",
            (tid, str(uuid4()), quality.encode(["B"]), quality.encode([other_case]), now(), now())).fetchone()[0]
    await login(client)
    url = f"/api/tickets/{tid}/casework"
    dossier = (await client.get(url)).raise_for_status().json()
    activity = (await client.get(url + "/activity")).raise_for_status().json()
    assert dossier["activity"] == activity
    assert [(run["id"], run["status"], run["preparationOnly"]) for run in activity["runs"]] == [
        (queued, "queued", False), (batch, "running", True),
    ]
    store.finish(tid,"lease","blocked",{"note":"仅准备数据，待补充 1 条","files":[]},{})
    assert casework.dossier(store,tid)["cases"][0]["outcome"]["reason"]=="历史记录"


@pytest.mark.anyio
async def test_batch_reports_live_preparation_progress(platform):
    from uuid import uuid4
    from test_casework import fields
    from backend import casework, execution_resume, quality, test_data, workspace_read
    from backend.store import now
    _, store = platform
    project = store.save_entry("projects", {"name":"准备中","enabled":True})
    tid = store.create(str(uuid4()), fields(project))["id"]
    job, lease = store.claim()
    store.finish(tid,lease,"blocked",{"note":"待补","files":[]},{})
    sample = {"key": "sample", "mode": "select", "check_fields": ["状态"]}
    definitions = [{"用例编号": code, "用例标题": code, test_data.FIELD: [sample]}
                   for code in ("A", "B")]
    with quality.transaction(store, True) as db:
        batch = db.execute("""INSERT INTO case_runs(ticket_id,request_key,mode,selection,definitions,created,updated)
            VALUES(?,?,'execute',?,?,?,?) RETURNING id""",
            (tid,"prepare-only:"+str(uuid4()),quality.encode(["A","B"]),quality.encode(definitions),now(),now())).fetchone()[0]
        job["caseTask"] = casework.claim(db,"lease",now(),batch)
    project_id = f"qa-{tid}"
    run_id = f"{project_id}-selection-{batch}"
    root = store.directory / "runs" / f"{project_id}-1234abcd"
    folder = root / "reports" / project_id / run_id
    folder.mkdir(parents=True)
    execution_resume.remember(store, tid, job["caseTask"], "lease", root.name)
    scope = {"project_id": project_id, "target_key": "test-environment",
             "environments": [{"id": 2, "terminal": "web"}], "plans": {"A": [sample], "B": [sample]}}
    test_data.write_json(root / test_data.CONTEXT, scope)
    test_data.write_json(root / "qa-data-preparation.json", scope | {
        "run_id": run_id, "cases": {"A": "甲", "B": "乙"}, "phone_candidates": {},
    })
    prep.publish(store,job,"lease",{"A":"甲","B":"乙"})

    def list_progress():
        result = workspace_read.tickets(store, 1, 10, "", None, False, include_progress=True)
        return result["items"][0]["progress"]

    assert list_progress()["summary"] == "已就绪 0/2 条"
    binding = {"case_id": "A", "key": "sample", "environment_id": 2, "status": "ready",
               "method": "located", "record_id": "1", "business_key": "1",
               "observed": {"状态": "有效"}, "evidence": ["verified.json"]}
    test_data.write_json(folder / test_data.REGISTER, test_data.register(project_id, run_id, scope, [binding]))
    assert list_progress()["summary"] == "已就绪 0/2 条"
    test_data.write_json(folder / "verified.json", binding | {
        "target_key": scope["target_key"], "source": "样本详情", "checked_at": "2026-12-10T12:00:00+08:00",
    })
    assert list_progress() == {
        "stage": "测试数据准备", "summary": "已就绪 1/2 条",
        "detail": f"选定用例 · 批次 #{batch} · 已就绪 1/2 条。本批仅准备数据。",
        "metric": {"completed": 1, "total": 2, "unit": "条"},
    }
    with quality.transaction(store) as db:
        assert {row[0] for row in db.execute("SELECT state FROM qa_data_preparation WHERE ticket=?", (tid,))} == {"preparing"}


def test_verified_phone_survives_deletion_only_in_current_broker(tmp_path):
    import runpy
    from backend.run_access import run_access

    pools = prep.phone_candidates({"C":[{"condition":"手机号","mode":"absent"}]})
    phone = pools["C"][3]
    entry = {"method":"checked_absent","matches":0,"observed":{"行明细":[
        {"index":3,"matches":0,"masked":phone[:3]+"****"+phone[-4:]},
        {"index":4,"matches":1,"masked":"invalid"},
        {"index":-1,"matches":0,"masked":"invalid"}]}}
    access = {"databases":[],"auth":None}
    with run_access(tmp_path,"http://example.test",access):
        get = runpy.run_path(str(tmp_path/"qa_runtime.py"))["verified_phone"]
        with pytest.raises(RuntimeError):
            get("C",3)
        access["verifiedPhones"]=prep.checked_phones(pools, {"C":[entry]})
        assert get("C",3)==phone
        for key in [("D",3),("C",4),("C",-1)]:
            with pytest.raises(RuntimeError):
                get(*key)
    assert not (tmp_path/".qa-access.json").exists()
    assert not any(phone.encode() in p.read_bytes() for p in tmp_path.iterdir() if p.is_file())


def test_reuse_preserves_verified_evidence_and_respects_version(tmp_path):
    from backend import casework, preflight, quality, test_data
    from backend.execution_resume import setup as setup_resume

    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE tickets(id INTEGER PRIMARY KEY, events TEXT)")
    casework.setup(db)
    preflight.setup(db)
    setup_resume(db)
    prep.setup(db)
    definition = {
        "用例编号": "A", "用例标题": "查线索",
        test_data.FIELD: [{"key": "lead", "mode": "select", "condition": "有效线索",
                           "prepare": "查询列表", "locate": "按编号定位", "cleanup": "无需清理",
                           "check_fields": ["状态"]}],
    }
    encoded = json.dumps([definition], ensure_ascii=False)
    for batch_id, key in [(1, "prepare-only:fixture"), (2, "execute-fixture")]:
        db.execute("""INSERT INTO case_runs(id,ticket_id,request_key,mode,selection,definitions,status,created,updated)
            VALUES (?,3,?,'execute','["A"]',?,'passed',?,?)""",
                   (batch_id, key, encoded, quality.stamp(), quality.stamp()))
        db.execute("INSERT INTO qa_run_preflight VALUES(?, 'fingerprint')", (batch_id,))
    source = tmp_path / "runs/qa-3-12345678"
    db.execute("INSERT INTO execution_workspaces(ticket,ref,directory) VALUES(3,'b1',?)", (source.name,))
    job = {"id": 3, "version": "1.0", "caseTask": {"mode": "execute", "id": 2}}
    scope = test_data.context("qa-3", job, [definition])
    batch = source / "reports/qa-3/qa-3-selection-1"
    batch.mkdir(parents=True)
    test_data.write_json(source / "submission.json", job)
    test_data.write_json(source / test_data.CONTEXT, scope)
    test_data.write_json(batch / "execution_manifest.json", {"project_id": "qa-3", "run_id": batch.name})
    binding = {"case_id": "A", "key": "lead", "environment_id": 0, "record_id": "test-1",
               "business_key": "test-1", "observed": {"状态": "有效"}, "status": "ready",
               "method": "located", "evidence": ["proof.json"]}
    test_data.write_json(batch / "proof.json", binding | {
        "target_key": scope["target_key"], "source": "线索列表", "checked_at": "2026-12-11T10:00:00+08:00",
    })
    test_data.write_json(batch / test_data.REGISTER, test_data.register("qa-3", batch.name, scope, [binding]))
    sources = prep.reusable_preparation(db, tmp_path, job, scope, [definition])
    assert set(sources) == {"A"}
    target = tmp_path / "target"
    target.mkdir()
    copied = prep.copy_preparation(target, sources)[0]
    assert test_data.evidence_verifier(target, scope)(copied)
    assert not prep.reusable_preparation(db, tmp_path, job | {"version": "2.0"}, scope, [definition])
    db.execute("UPDATE qa_run_preflight SET fingerprint='new' WHERE run=2")
    assert not prep.reusable_preparation(db, tmp_path, job, scope, [definition])
