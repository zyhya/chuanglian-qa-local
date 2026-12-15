import json
from pathlib import Path

import httpx
import pytest

from backend import api_data_library as lib, quality, test_data
from backend.store import Store


@pytest.fixture
def setup(tmp_path):
    store = Store(tmp_path / "store")
    project = store.save_entry("projects", dict(name="项目", enabled=True, description=""))
    product = store.save_entry("products", dict(name="CRM", enabled=True, description="", projectId=project["id"]))
    env = store.save_entry("environments", dict(name="测试", enabled=True, productId=product["id"],
        terminal="api", environment="测试", entry="http://api.example.test/login", device=""))
    with quality.transaction(store, True) as db:
        db.execute("INSERT INTO tickets(id,submission,payload,status,created,updated,events) VALUES(1,'test','{}','running',1,1,'[]')")
    body = lib.CapabilityInput(key="leads", name="线索", environmentId=env["id"],
        query=dict(method="GET", path="/items", resultPointer="/data", totalPointer="/total"),
        create=dict(method="POST", path="/items", body={"name": "${marker}", "status": "${status}"}, resultPointer="/data"),
        fields={"状态": "/status", "名称": "/name"}, match={"状态": "${status}"}, maxCreate=3)
    with quality.transaction(store, True) as db:
        row = lib.save(db, product["id"], body, "admin")
        row = lib.approve(db, product["id"], row["id"], row["revision"], "admin")
    return store, product, env, body, row


def test_document_import_and_har_redaction(setup):
    store, product, _, _, _ = setup
    doc = b'{"openapi":"3.0.0","paths":{"/items/{id}":{"get":{"summary":"detail"}}}}'
    assert lib.parse_document(doc, "api.json")[1][0]["path"] == "/items/${id}"
    har = json.dumps({"log": {"entries": [{"request": {"method": "GET",
        "url": "https://example.test/items?token=secret", "headers": [{"value": "secret"}]}}]}}).encode()
    with quality.transaction(store, True) as db:
        row = lib.add_document(db, store.vault, product["id"], "trace.har", "", har, "admin")
        _, content = lib.document_content(db, store.vault, product["id"], row["id"])
    assert b"secret" not in content
    assert row["candidates"][0]["path"] == "/items"
    with pytest.raises(ValueError):
        lib.safe_path("//other.example.test/x")


def test_approval_revision_and_credentials(setup):
    store, product, env, body, row = setup
    with quality.transaction(store, True) as db:
        lib.auth_save(db, store.vault, product["id"], env["id"], "bearer", "test-secret")
        assert lib.auth_read(db, store.vault, env)["value"] == "test-secret"
        changed = lib.save(db, product["id"], body.model_copy(update={"revision": row["revision"]}), "admin", row["id"])
        assert changed["state"] == "draft" and changed["revision"] == 2
        assert lib.approved(db, product["id"], "leads", env["id"]) is None
        assert len(lib.versions(db, product["id"], row["id"])) == 3
        with pytest.raises(ValueError):
            lib.approve(db, product["id"], row["id"], 1, "admin")


@pytest.mark.anyio
async def test_reviewed_api_reuses_then_creates_only_gap(setup, tmp_path, monkeypatch):
    store, product, env, _, _ = setup
    items = [{"id": "1", "name": "自动化测试已有", "status": "ready"}]
    calls = []
    def handler(request):
        calls.append(request.method)
        if request.method == "GET":
            return httpx.Response(200, json={"data": items, "total": len(items)})
        body = json.loads(request.content)
        entry = body | {"id": str(len(items) + 1)}
        items.append(entry)
        return httpx.Response(201, json={"data": entry})
    client = httpx.Client
    monkeypatch.setattr(lib.httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handler), **kw))
    requirement = dict(key="leads", mode="select_or_create", dataset="leads", expected_count=2,
        api_capability="leads", api_params={"status": "ready"}, check_fields=["状态", "名称", "结果总数"])
    scope = {"target_key": "target", "environments": [{"id": env["id"], "terminal": "api"}], "plans": {"C1": [requirement]}}
    job = {"id": 1, "productId": product["id"]}
    with quality.transaction(store) as db:
        selected = lib.select_capabilities(db, job, scope, scope["plans"])
    batch = tmp_path / "batch"
    batch.mkdir()
    manifest = {"project_id": "qa-1", "run_id": "run1"}
    bindings = await lib.prepare_selected(store, job, scope, selected, tmp_path, batch, manifest, lambda: None)
    test_data.write_json(batch / test_data.REGISTER, test_data.register("qa-1", "run1", scope, bindings))
    ready, blocked = test_data.readiness(batch, manifest, scope, ["C1"])
    assert not blocked and ready["C1"][0]["observed"]["本轮新增数量"] == 1
    assert calls == ["GET", "POST", "GET", "GET"]
    with quality.transaction(store) as db:
        assert db.execute("SELECT count(*) FROM qa_data_operations WHERE state='verified'").fetchone()[0] == 1


def test_script_digest_pinned(setup, tmp_path, monkeypatch):
    store, product, _, body, _ = setup
    monkeypatch.setenv("CHUANGLIAN_APPROVED_SCRIPT_DIR", str(tmp_path))
    script = tmp_path / "adapter.py"
    script.write_text('import sys,json\nx=json.load(sys.stdin)\nprint(json.dumps({"data": [], "total": 0}))\n')
    body = body.model_copy(update={"key": "scripted", "scriptPath": "adapter.py"})
    with quality.transaction(store, True) as db:
        row = lib.save(db, product["id"], body, "admin")
        lib.approve(db, product["id"], row["id"], row["revision"], "admin")
    script.write_text('print("{}")')
    with httpx.Client() as client, quality.transaction(store) as db:
        config, env = lib.approved(db, product["id"], "scripted", body.environmentId)
        with pytest.raises(ValueError, match="内容变化"):
            lib.query_rows(client, env, config, {"status": "ready"}, None)


@pytest.mark.anyio
async def test_document_and_capability_http(platform):
    client, _ = platform
    headers = {"X-QA-Client": "workspace"}
    (await client.post("/api/auth/login", headers=headers, json={"username": "admin", "password": "fixture-password"})).raise_for_status()
    async def add(kind, value):
        res = await client.post("/api/catalog/" + kind, headers=headers, json=value)
        res.raise_for_status()
        return res.json()
    project = await add("projects", dict(name="API项目", enabled=True, description=""))
    product = await add("products", dict(name="API产品", projectId=project["id"], enabled=True, description=""))
    path = f"/api/products/{product['id']}/api-data"
    res = await client.post(path + "/documents", headers=headers,
        files={"file": ("api.json", b'{"openapi":"3.0.0","paths":{"/items":{"get":{}}}}', "application/json")})
    res.raise_for_status()
    doc = res.json()
    assert len(doc["candidates"]) == 1
    assert (await client.get(path + f"/documents/{doc['id']}/file")).status_code == 200
    assert (await client.get(path)).json()["documents"][0]["id"] == doc["id"]


@pytest.mark.anyio
async def test_preparation_uses_api_without_agent(setup, tmp_path, monkeypatch):
    from backend import data_preparation
    store, product, env, _, _ = setup
    items = [{"id": "1", "name": "自动化测试样本", "status": "ready"}]
    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": items, "total": len(items)})
        entry = json.loads(request.content) | {"id": str(len(items) + 1)}
        items.append(entry)
        return httpx.Response(201, json={"data": entry})
    client = httpx.Client
    monkeypatch.setattr(lib.httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(data_preparation, "reusable_preparation", lambda *a: {})
    monkeypatch.setattr(data_preparation, "publish", lambda *a, **kw: None)
    item = dict(key="lead", mode="select_or_create", dataset="leads", expected_count=2,
                api_capability="leads", api_params={"status": "ready"}, check_fields=["状态", "结果总数"])
    scope = {"project_id": "qa-1", "target_key": "target", "environments": [{"id": env["id"], "terminal": "api"}],
             "plans": {"C1": [item]}}
    manifest = {"project_id": "qa-1", "run_id": "run1"}
    batch = tmp_path / "batch"
    batch.mkdir()
    async def no_agent(*args, **kwargs):
        pytest.fail("已审核接口能力不应调用模型")
    blocked, ready = await data_preparation.prepare(tmp_path, {"id": 1, "productId": product["id"]}, "lease",
        store, scope, batch, manifest, [{"用例编号": "C1", "用例标题": "测试"}],
        no_agent, lambda: None, type("Redact", (), {"fields": staticmethod(lambda x: x)})())
    assert not blocked and ready["C1"][0]["method"] == "created"
    assert len(items) == 2


def test_lock_and_unknown_action_require_manual_resolution(setup):
    store, product, env, _, row = setup
    lock = lib.acquire(store, product["id"], env["id"], "leads", 1)
    with pytest.raises(ValueError, match="操作锁"):
        lib.acquire(store, product["id"], env["id"], "leads", 1)
    with quality.transaction(store, True) as db:
        with pytest.raises(ValueError, match="仍在执行"):
            lib.resolve_lock(db, product["id"], lock, "admin", "已核对")
        db.execute("UPDATE tickets SET status='blocked' WHERE id=1")
        lib.resolve_lock(db, product["id"], lock, "admin", "已核对")
        aid = db.execute("""INSERT INTO api_data_actions(capability,revision,action,record_id,actor,state,created)
                            VALUES(?,1,'cleanup','1','admin','unknown',1)""", (row["id"],)).lastrowid
        lib.resolve_action(db, product["id"], row["id"], aid, "admin", "已核实")
    assert lib.acquire(store, product["id"], env["id"], "leads", 1)
