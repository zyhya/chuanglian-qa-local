import asyncio
from uuid import uuid4

import pytest

from backend import chat_execution, chat_executor
from test_casework import HEADERS, login
from test_roles import account, role
from test_ticket_chat import fixture_ticket


class FakeServer:
    def __init__(self, handler):
        self.handle = handler
        self.calls = []
        self.responses = []
        self.reader = asyncio.create_task(asyncio.Event().wait())

    async def request(self, method, params):
        self.calls.append((method, params))
        if method in ("thread/start", "thread/resume"):
            return {"thread": {"id": "thread-fixture"}}
        if method == "turn/start":
            return {"turn": {"id": "codex-turn"}}
        return {}

    async def send(self, response):
        self.responses.append(response)

    async def close(self):
        self.reader.cancel()
        await asyncio.gather(self.reader, return_exceptions=True)

    async def emit(self, method, *, request_id=None, **fields):
        params = {"threadId": "thread-fixture", "turnId": "codex-turn"} | fields
        await self.handle({"method": method, "params": params} | ({"id": request_id} if request_id else {}))


async def eventually(read, predicate):
    for _ in range(80):
        value = await read()
        if predicate(value):
            return value
        await asyncio.sleep(0.01)
    pytest.fail("执行会话没有到达预期状态")


@pytest.mark.anyio
async def test_admin_execution_bridge_steers_approves_and_keeps_history_private(platform, tmp_path, monkeypatch):
    client, store = platform
    ticket = fixture_ticket(store, "执行对话")
    other = fixture_ticket(store, "另一个单据")
    path = f"/api/tickets/{ticket['id']}/ai-chat/execution"
    other_path = f"/api/tickets/{other['id']}/ai-chat/execution"
    body = {"requestId": str(uuid4()), "text": "核对前置样本并准备 A001"}
    workspace = tmp_path / "project"
    workspace.mkdir()
    (workspace / ".git").mkdir()
    monkeypatch.setenv("CHUANGLIAN_CHAT_EXECUTION_ROOT", str(workspace))
    service = client._transport.app.state.execution_chat
    engine = []
    applied = []
    original_default = next(agent for agent in store.catalog(["agents"])["agents"] if agent["isDefault"])
    model = store.save_entry("models", {"name": "小测模型", "engine": "deepseek", "code": "deepseek-flash",
                                       "enabled": True}, api_key="fixture-secret")
    agent = store.save_entry("agents", {"name": chat_executor.NAME, "modelId": model["id"], "enabled": True})
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "desktop-codex"))

    async def open_server(binary, cwd, handler, profile):
        assert binary == "fixture-codex" and cwd == str(workspace)
        assert profile.environment()["CODEX_HOME"] == str(store.directory / "ticket-chat-codex")
        assert profile.environment()[chat_executor.KEY_ENV] == "fixture-secret"
        assert "fixture-secret" not in repr(profile) and "fixture-secret" not in " ".join(profile.arguments)
        server = FakeServer(handler)
        engine.append(server)
        return server

    def enqueue(received_store, tid, key, mode, cases, stamp):
        assert received_store == store and tid == ticket["id"]
        applied.append((key, mode, cases))
        return {"id": 42, "status": "queued"}

    monkeypatch.setattr(chat_execution.CodexChat, "binary", staticmethod(lambda: "fixture-codex"))
    monkeypatch.setattr(service, "connect", open_server)
    monkeypatch.setattr(chat_execution.casework, "enqueue", enqueue)
    assert (await client.get(path)).status_code == 401
    await login(client)
    staff_role = await role(client, "提测测试管理", ["tickets"])
    _, staff = await account(client, "execution-staff", staff_role)
    (await client.post("/api/auth/login", json=staff, headers=HEADERS)).raise_for_status()
    assert (await client.get(path)).status_code == 403
    assert (await client.post(path, json=body, headers=HEADERS)).status_code == 403
    await login(client)

    turn = (await client.post(path, json=body, headers=HEADERS)).raise_for_status().json()
    ident = turn["id"]
    control = path + f"/{ident}/control"
    assert (await client.post(path, json=body, headers=HEADERS)).json()["id"] == ident
    assert (await client.post(other_path, json=body | {"requestId": str(uuid4())}, headers=HEADERS)).status_code == 409
    assert (await client.post(other_path + f"/{ident}/control", json={"operation": "interrupt"}, headers=HEADERS)).status_code == 409

    async def current():
        return (await client.get(path)).raise_for_status().json()["turns"][-1]

    await eventually(current, lambda row: row.get("ready"))
    server, = engine
    assert any(method == "thread/start" and params["approvalPolicy"] == "untrusted"
               and params["sandbox"] == "workspace-write" and params["modelProvider"] == "qa_deepseek"
               and params["model"] == "deepseek-flash" for method, params in server.calls)
    (await client.post(control, json={"operation": "steer", "text": "只做补数"}, headers=HEADERS)).raise_for_status()
    assert server.calls[-1][0] == "turn/steer"

    await server.emit("item/tool/call", request_id=9, tool="qa_ticket",
                      arguments={"operation": "prepare", "caseIds": ["A001"]})
    approval, = (await current())["approvals"]
    assert approval["id"] == "9" and "仅准备测试数据" in approval["description"]
    assert not applied
    command = {"operation": "approve", "approvalId": approval["id"], "accept": True}
    (await client.post(control, json=command, headers=HEADERS)).raise_for_status()
    assert applied[0][0].startswith("prepare-only:") and applied[0][1:] == ("execute", ["A001"])
    assert server.responses[-1]["result"]["success"]
    assert (await client.post(control, json=command, headers=HEADERS)).status_code == 409

    await server.emit("item/commandExecution/requestApproval", request_id=10, command="git status")
    (await client.post(control, json=command | {"approvalId": "10", "accept": False}, headers=HEADERS)).raise_for_status()
    assert server.responses[-1]["result"] == {"decision": "decline"}
    await server.emit("item/agentMessage/delta", itemId="answer", delta="补数已排队")
    await server.emit("turn/completed", turn={"id": "codex-turn", "status": "completed"})
    final = await eventually(current, lambda row: row["status"] == "completed")
    assert final["answer"] == "补数已排队" and len(final["updates"]) == 3
    assert (await client.get(path.rsplit("/", 1)[0])).json()["turns"] == []
    assert (await client.get(other_path)).json()["turns"] == []
    assert (await client.get(path)).json()["executor"] == chat_executor.NAME
    assert store.catalog(["agents"])["agents"][0] == original_default
    assert all(item["execution"]["agentId"] == original_default["id"] for item in store.all())
    assert not (tmp_path / "desktop-codex").exists()

    (await client.post(path, json=body | {"requestId": str(uuid4())}, headers=HEADERS)).raise_for_status()
    await eventually(current, lambda row: row.get("ready"))
    assert engine[-1].calls[1][0] == "thread/resume"
    assert engine[-1].calls[1][1]["modelProvider"] == "qa_deepseek"
    store.save_entry("agents", agent | {"enabled": False}, agent["id"])
    assert "已停用" in (await client.get(path)).json()["unavailable"]
    assert "已停用" in (await client.get(path.rsplit("/", 1)[0])).json()["unavailable"]
