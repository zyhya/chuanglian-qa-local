import json
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest

from backend.auth import COOKIE
import backend.runner as runner_module
from backend.runner import Runner
from backend.store import Store

HEADERS = {"X-QA-Client": "workspace"}


async def login(client):
    return await client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "fixture-password"},
        headers=HEADERS,
    )


async def entry(client, kind, values, entry_id=None):
    if entry_id:
        return await client.put(
            f"/api/catalog/{kind}/{entry_id}", json=values, headers=HEADERS
        )
    return await client.post(f"/api/catalog/{kind}", json=values, headers=HEADERS)


def ticket(project, agent):
    return {
        "submission": str(uuid4()),
        "fields": {
            "title": "新功能提测",
            "owner": "研发",
            "version": "v1",
            "project": project["name"],
            "projectId": project["id"],
            "agentId": agent["id"],
            "scope": "验证列表显示",
            "target": "https://example.test/",
            "suite": "smoke",
            "kind": "api",
            "apiDocUrl": "https://example.test/docs",
            "apiAuth": {"type": "none"},
        },
    }


@pytest.mark.anyio
async def test_admin_boundaries_and_logout(platform):
    client, store = platform
    assert not (store.directory / "admin-initial-password").exists()
    assert (await client.get("/api/auth/session")).json() == {"user": None}
    for path in ("/api/workspace", "/api/files/1/html"):
        assert (await client.get(path)).status_code == 401
    assert (await entry(client, "projects", {"name": "匿名项目"})).status_code == 401
    assert (
        await client.post("/api/tickets", json={}, headers=HEADERS)
    ).status_code == 401
    assert (
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "wrong"},
            headers=HEADERS,
        )
    ).status_code == 401
    assert (
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "fixture-password"},
            headers=HEADERS | {"Origin": "https://other.invalid"},
        )
    ).status_code == 403
    response = await login(client)
    assert response.json()["user"] == {"username": "admin", "role": "superadmin"}
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert (await client.get("/api/auth/session")).json()["user"]["username"] == "admin"
    token = client.cookies.get(COOKIE)
    assert (await client.get("/api/workspace")).status_code == 200
    assert (await client.get("/api/workspace")).headers[
        "cache-control"
    ] == "private, no-store"
    assert (await client.post("/api/auth/logout", headers=HEADERS)).status_code == 200
    assert (
        await client.get("/api/workspace", headers={"Cookie": f"{COOKIE}={token}"})
    ).status_code == 401


@pytest.mark.anyio
async def test_sessions_expire_and_login_is_throttled(platform):
    client, store = platform
    assert (await login(client)).status_code == 200
    with store.connect() as db:
        db.execute("UPDATE admin_sessions SET expires=0")
    assert (await client.get("/api/workspace")).status_code == 401
    for _ in range(8):
        assert (
            await client.post(
                "/api/auth/login",
                headers=HEADERS,
                json={"username": "admin", "password": "wrong"},
            )
        ).status_code == 401
    assert (await login(client)).status_code == 429


@pytest.mark.anyio
async def test_project_model_agent_and_queued_snapshot(platform, monkeypatch):
    client, store = platform
    assert (await login(client)).status_code == 200
    project = (await entry(client, "projects", {"name": "业务平台"})).json()
    assert (await entry(client, "projects", {"name": " 业务平台 "})).status_code == 409
    model = (
        await entry(
            client,
            "models",
            {"name": "回归测试模型", "code": "fixture-model", "effort": "high"},
        )
    ).json()
    assert (
        await entry(client, "models", {"name": "空格标识", "code": "bad model"})
    ).status_code == 422
    assert (
        await entry(client, "agents", {"name": "不存在的模型", "modelId": 100})
    ).status_code == 409
    agent = (
        await entry(
            client,
            "agents",
            {
                "name": "回归 Agent",
                "modelId": model["id"],
                "instructions": "验证数据回查",
            },
        )
    ).json()
    body = ticket(project, agent)
    from coverage_fixture import product_scope
    body["fields"].update(product_scope(store, project, body["fields"]["target"]))
    saved = (await client.post("/api/tickets", json=body, headers=HEADERS)).json()[
        "ticket"
    ]
    with closing(store.connect()) as db:
        stored = json.loads(db.execute("SELECT payload FROM tickets WHERE id=?", (saved["id"],)).fetchone()[0])
    assert stored["projectId"] == project["id"] and "project" not in stored
    body["fields"].pop("project")
    assert saved["execution"]["code"] == "fixture-model"
    assert (
        await entry(
            client, "models", {"name": model["name"], "enabled": False}, model["id"]
        )
    ).status_code == 409
    assert (
        await entry(
            client,
            "projects",
            {"name": "业务平台二期", "enabled": False},
            project["id"],
        )
    ).status_code == 200
    assert (
        await entry(
            client,
            "models",
            {"name": "新模型", "code": "new-model", "effort": "low"},
            model["id"],
        )
    ).status_code == 200
    assert (
        await entry(
            client,
            "agents",
            {"name": "新 Agent", "modelId": model["id"], "enabled": False},
            agent["id"],
        )
    ).status_code == 200
    assert (await client.post("/api/tickets", json=body, headers=HEADERS)).json()[
        "ticket"
    ] == (saved | {"project": "业务平台二期"})
    detail = (await client.get(f"/api/tickets/{saved['id']}")).json()
    assert detail["project"] == "业务平台二期" and detail["projectId"] == project["id"]
    filtered = (await client.get("/api/tickets", params={"q": "业务平台二期"})).json()["items"]
    assert [(row["id"], row["project"]) for row in filtered] == [(saved["id"], "业务平台二期")]
    assert (
        await client.post(
            "/api/tickets", json=body | {"submission": str(uuid4())}, headers=HEADERS
        )
    ).status_code == 409
    assert (
        await entry(client, "projects", {"name": "业务平台二期"}, project["id"])
    ).status_code == 200
    assert (
        await client.post(
            "/api/tickets", json=body | {"submission": str(uuid4())}, headers=HEADERS
        )
    ).status_code == 409
    assert (
        await entry(
            client, "agents", {"name": "新 Agent", "modelId": model["id"]}, agent["id"]
        )
    ).status_code == 200
    new = (
        await client.post(
            "/api/tickets", json=body | {"submission": str(uuid4())}, headers=HEADERS
        )
    ).json()["ticket"]
    assert new["project"] == "业务平台二期" and new["execution"]["code"] == "new-model"
    listed = (await client.get("/api/tickets?include_progress=true")).json()["items"]
    names = {item["id"]: item["agentName"] for item in listed}
    assert names[saved["id"]] == "回归 Agent" and names[new["id"]] == "新 Agent"
    # Capture the real subprocess boundary without calling a model provider.
    fake = store.directory / "test-cli"
    fake.write_text("""#!/usr/bin/env python3
import json,sys
from pathlib import Path
Path("received.json").write_text(json.dumps({"args":sys.argv,"prompt":sys.stdin.read()}))
""")
    fake.chmod(0o700)
    monkeypatch.setenv("CHUANGLIAN_CODEX_BIN", str(fake))
    runner = Runner(store)
    await runner.execute(*store.claim())
    observed = json.loads(
        next((store.directory / "runs").glob("*/received.json")).read_text()
    )
    assert observed["args"][observed["args"].index("--model") + 1] == "fixture-model"
    assert 'model_reasoning_effort="high"' in observed["args"]
    assert (
        "$a-e2e-test-workflow" in observed["prompt"]
        and "验证数据回查" in observed["prompt"]
    )
    old = next(t for t in store.all() if t["id"] == saved["id"])
    assert (
        old["project"] == "业务平台二期" and old["execution"]["agentName"] == "回归 Agent"
    )


def test_migrates_existing_projects_once_and_preserves_tickets(tmp_path):
    with sqlite3.connect(tmp_path / "platform.sqlite3") as db:
        db.execute("""CREATE TABLE tickets (id INTEGER PRIMARY KEY AUTOINCREMENT,submission TEXT NOT NULL UNIQUE,
                   payload TEXT NOT NULL,status TEXT DEFAULT 'queued',created INTEGER NOT NULL,updated INTEGER NOT NULL,
                   events TEXT NOT NULL,result TEXT,files TEXT DEFAULT '{}',lease TEXT,heartbeat INTEGER)""")
        for name in ("早期项目", "早期项目"):
            db.execute(
                "INSERT INTO tickets(submission,payload,status,created,updated,events) VALUES(?,?,'passed',1,2,'[]')",
                (str(uuid4()), json.dumps({"project": name, "title": "旧记录"})),
            )
    store = Store(tmp_path)
    (project,) = store.catalog()["projects"]
    store.save_entry(
        "projects",
        {"name": "新名称", "description": "", "enabled": False},
        project["id"],
    )
    store = Store(tmp_path)
    assert len(store.catalog()["projects"]) == 1
    assert all(
        t["project"] == "新名称" and t["projectId"] == project["id"]
        for t in store.all()
    )


@pytest.mark.anyio
async def test_runner_suggests_only_visible_model_ids(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("CHUANGLIAN_CODEX_BIN", str(tmp_path / "no-cli"))
    (tmp_path / "models_cache.json").write_text(
        json.dumps(
            {
                "identity": "test-only",
                "models": [
                    {
                        "slug": "listed-model",
                        "visibility": "list",
                        "description": "omitted",
                    },
                    {"slug": "hidden-model", "visibility": "hide"},
                    None,
                ],
            }
        )
    )
    runner = Runner(Store(tmp_path / "platform"))
    await runner.check()
    assert runner.info["modelOptions"] == ["listed-model"]


@pytest.mark.anyio
async def test_runner_uses_codex_current_catalog_and_model(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("CHUANGLIAN_CODEX_BIN", str(tmp_path / "no-cli"))
    (tmp_path / "models_cache.json").write_text(json.dumps({"models": [
        {"slug": "stale-openai-model", "visibility": "list"},
    ]}))
    (tmp_path / "models.json").write_text(json.dumps({"models": [
        {"slug": "deepseek-flash", "visibility": "list"},
        {"slug": "deepseek-v4-pro", "visibility": "list"},
        {"slug": "hidden-model", "visibility": "hide"},
    ]}))
    catalog_path = (tmp_path / "models.json").as_posix()
    (tmp_path / "config.toml").write_text(
        'model = "deepseek-flash"\nmodel_provider = "deepseek"\n'
        f'model_catalog_json = "{catalog_path}"\n'
        '[model_providers.deepseek]\nname = "deepseek"\nbase_url = "https://api.deepseek.com/"\n'
    )
    runner = Runner(Store(tmp_path / "platform"))
    await runner.check()
    assert runner.info["modelOptions"] == ["deepseek-flash", "deepseek-v4-pro"]

    (tmp_path / "config.toml").write_text(
        'model = "custom-current"\nmodel_provider = "custom"\n'
        'model_catalog_json = "missing.json"\n'
    )
    await runner.check()
    assert runner.info["modelOptions"] == ["custom-current"]


@pytest.mark.anyio
async def test_default_codex_model_follows_local_config(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("CHUANGLIAN_CODEX_BIN", str(tmp_path / "no-cli"))
    store = Store(tmp_path / "platform")
    with closing(store.connect()) as db:
        db.execute("UPDATE models SET code='old-model',effort='low' WHERE name='Codex 默认模型'")
        db.commit()
    (tmp_path / "config.toml").write_text(
        'model = "deepseek-flash"\nmodel_provider = "deepseek"\nmodel_reasoning_effort = "high"\n'
    )
    runner = Runner(store)
    await runner.check()
    with closing(store.connect()) as db:
        model = db.execute("SELECT code,effort,configRevision,verification FROM models WHERE name='Codex 默认模型'").fetchone()
    assert model["code"] == "deepseek-flash" and model["effort"] == "high"
    assert model["configRevision"] == 1 and model["verification"] == "已从本机 Codex 配置同步"

    await runner.check()
    with closing(store.connect()) as db:
        assert db.execute("SELECT configRevision FROM models WHERE name='Codex 默认模型'").fetchone()[0] == 1

    (tmp_path / "config.toml").write_text("not valid = [")
    await runner.check()
    with closing(store.connect()) as db:
        model = db.execute("SELECT code,effort FROM models WHERE name='Codex 默认模型'").fetchone()
    assert model["code"] == "deepseek-flash" and model["effort"] == "high"


@pytest.mark.anyio
async def test_codex_custom_provider_is_ready_with_configured_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    home = tmp_path / "codex"
    home.mkdir()
    fake = tmp_path / "codex-bin"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o700)
    monkeypatch.setenv("CHUANGLIAN_CODEX_BIN", str(fake))
    (home / "config.toml").write_text(
        'model = "deepseek-flash"\nmodel_provider = "deepseek"\n'
        '[model_providers.deepseek]\nbase_url = "https://api.deepseek.com/"\n'
        'experimental_bearer_token = "fixture-token"\n'
    )

    async def probe(binary, args, directory):
        if binary == str(fake) and args == ["exec", "--help"]:
            return 0, b"--approve-for-me"
        return 1, b""

    monkeypatch.setattr(runner_module, "cli_probe", probe)
    runner = Runner(Store(tmp_path / "platform"))
    await runner.check()
    assert runner.info["engines"]["codex/codex"]["online"] is True
    profile = next(item for item in runner.profile_statuses() if item["isDefault"])
    assert profile["status"] == "ready" and profile["modelCode"] == "deepseek-flash"
