import asyncio
from contextlib import contextmanager
from dataclasses import replace
import json

import pytest

from backend import app_server, runner_session, stage_config


VALID_PERMISSIONS = {
    "sandbox": "workspace-write",
    "approvalPolicy": "on-request",
    "approvalsReviewer": "auto_review",
}


class FakeProcess:
    def __init__(self):
        self.pid = 4321
        self.returncode = None
        self.terminated = False
        self.killed = False

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9

    async def wait(self):
        if self.returncode is None:
            await asyncio.Event().wait()
        return self.returncode


class FakeServer:
    def __init__(self, handle, responder, *, reader_done=False):
        self.handle = handle
        self.responder = responder
        self.process = FakeProcess()
        self.requests = []
        self.sent = []
        self.closed = False
        self.close_calls = 0
        self.reader = asyncio.create_task(self._reader(reader_done))

    async def _reader(self, done):
        if done:
            return
        await asyncio.Event().wait()

    async def request(self, method, params, *, timeout=30):
        self.requests.append((method, params, timeout))
        return await self.responder(self, method, params)

    async def send(self, payload):
        self.sent.append(payload)

    async def close(self):
        self.close_calls += 1
        self.closed = True
        if self.process.returncode is None:
            self.process.returncode = 0
        self.reader.cancel()
        await asyncio.gather(self.reader, return_exceptions=True)


class IdentityRedactor:
    @contextmanager
    def log(self, path):
        with path.open("wb") as stream:
            yield stream


def install_server(monkeypatch, responder, *, reader_done=False):
    created = {}

    async def open_server(binary, workspace, handle, *, env=None,
                          arguments=(), error_type=app_server.AppServerError):
        server = FakeServer(handle, responder, reader_done=reader_done)
        created["server"] = server
        created["arguments"] = tuple(arguments)
        return server

    monkeypatch.setattr(app_server.AppServer, "open", open_server)
    return created


async def execute_session(monkeypatch, tmp_path, *, responder, reader_done=False,
                          hard_timeout=1.0, **overrides):
    created = install_server(monkeypatch, responder, reader_done=reader_done)
    values = {
        "binary": "codex-test",
        "workspace": tmp_path,
        "instructions": "prepare test data",
        "permissions": {
            "sandbox": "workspace-write",
            "approvalPolicy": "on-request",
            "approvalsReviewer": "auto_review",
        },
        "env": {},
        "arguments": ["-c", "model_provider=qa_test"],
        "events_path": tmp_path / "events.jsonl",
        "redact": IdentityRedactor(),
        "hard_timeout": hard_timeout,
        "model": "gpt-stage",
        "effort": "high",
        "model_provider": "qa_test",
    }
    values.update(overrides)
    outcome = await runner_session.execute(**values)
    return outcome, created["server"], created


@pytest.mark.anyio
async def test_execute_completes_turn_and_records_usage(tmp_path, monkeypatch):
    async def responder(server, method, params):
        if method == "initialize":
            return {"userAgent": "fake"}
        if method == "thread/start":
            return {"thread": {"id": "thread-1"}}
        if method == "turn/start":
            await server.handle({
                "method": "turn/completed",
                "params": {
                    "threadId": "thread-1",
                    "turnId": "turn-1",
                    "turn": {"id": "turn-1", "status": "completed"},
                    "usage": {"inputTokens": 9, "outputTokens": 4, "totalTokens": 13},
                },
            })
            return {"turn": {"id": "turn-1"}}
        raise AssertionError(method)

    outcome, server, created = await execute_session(
        monkeypatch, tmp_path, responder=responder,
    )

    assert outcome.thread_id == "thread-1"
    assert outcome.turn_id == "turn-1"
    assert outcome.status == "completed"
    assert outcome.usage["total_tokens"] == 13
    assert outcome.returncode == 0
    assert outcome.process is server.process
    assert server.closed
    assert created["arguments"] == ("-c", "model_provider=qa_test")
    assert [item[0] for item in server.requests] == [
        "initialize", "thread/start", "turn/start",
    ]
    assert server.requests[1][1]["model"] == "gpt-stage"
    assert server.requests[2][1]["effort"] == "high"
    event_lines = (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(event_lines[0])["method"] == "turn/completed"


def test_permission_mapping_requires_equivalent_permissions():
    policy = stage_config.get("data_prepare")
    assert runner_session.permission_mapping(["--approve-for-me"], policy) == {
        "sandbox": "workspace-write",
        "approvalPolicy": "on-request",
        "approvalsReviewer": "auto_review",
    }
    assert runner_session.permission_mapping(["-s", "workspace-write"], policy) is None
    assert runner_session.permission_mapping(
        ["--approve-for-me"], replace(policy, sandbox="read-only"),
    ) is None
    assert runner_session.permission_mapping(
        ["--approve-for-me"], replace(policy, approval_policy="never"),
    ) is None


@pytest.mark.anyio
async def test_open_failure_falls_back_before_a_turn_starts(tmp_path, monkeypatch):
    async def fail_open(*args, **kwargs):
        raise OSError("cannot launch")

    monkeypatch.setattr(app_server.AppServer, "open", fail_open)
    with pytest.raises(runner_session.FallbackToCli, match="启动失败"):
        await runner_session.execute(
            binary="codex-test", workspace=tmp_path, instructions="x",
            permissions=VALID_PERMISSIONS, env={}, arguments=[],
            events_path=tmp_path / "events.jsonl", redact=IdentityRedactor(),
            hard_timeout=1,
        )


@pytest.mark.anyio
@pytest.mark.parametrize("failure_method", ["initialize", "thread/start", "turn/start"])
async def test_explicit_rpc_rejection_falls_back(tmp_path, monkeypatch, failure_method):
    async def responder(server, method, params):
        if method == failure_method:
            raise app_server.AppServerRpcError("rejected")
        if method == "thread/start":
            return {"thread": {"id": "thread-1"}}
        if method == "turn/start":
            return {"turn": {"id": "turn-1"}}
        return {}

    created = install_server(monkeypatch, responder)
    with pytest.raises(runner_session.FallbackToCli):
        await runner_session.execute(
            binary="codex-test", workspace=tmp_path, instructions="x",
            permissions=VALID_PERMISSIONS, env={}, arguments=[],
            events_path=tmp_path / "events.jsonl", redact=IdentityRedactor(),
            hard_timeout=1,
        )
    assert created["server"].closed


@pytest.mark.anyio
@pytest.mark.parametrize("failure", [asyncio.TimeoutError(), app_server.AppServerDisconnected("lost")])
async def test_turn_start_transport_failure_is_uncertain(tmp_path, monkeypatch, failure):
    async def responder(server, method, params):
        if method == "thread/start":
            return {"thread": {"id": "thread-1"}}
        if method == "turn/start":
            raise failure
        return {}

    install_server(monkeypatch, responder)
    with pytest.raises(runner_session.TurnStateUncertain):
        await runner_session.execute(
            binary="codex-test", workspace=tmp_path, instructions="x",
            permissions=VALID_PERMISSIONS, env={}, arguments=[],
            events_path=tmp_path / "events.jsonl", redact=IdentityRedactor(),
            hard_timeout=1,
        )


@pytest.mark.anyio
async def test_process_exit_after_turn_id_is_an_execution_error(tmp_path, monkeypatch):
    async def responder(server, method, params):
        if method == "thread/start":
            return {"thread": {"id": "thread-1"}}
        if method == "turn/start":
            return {"turn": {"id": "turn-1"}}
        return {}

    install_server(monkeypatch, responder, reader_done=True)
    with pytest.raises(runner_session.ExecutionError, match="回传结果前退出"):
        await runner_session.execute(
            binary="codex-test", workspace=tmp_path, instructions="x",
            permissions=VALID_PERMISSIONS, env={}, arguments=[],
            events_path=tmp_path / "events.jsonl", redact=IdentityRedactor(),
            hard_timeout=1,
        )


@pytest.mark.anyio
async def test_hard_timeout_after_turn_id_is_an_execution_error(tmp_path, monkeypatch):
    async def responder(server, method, params):
        if method == "thread/start":
            return {"thread": {"id": "thread-1"}}
        if method == "turn/start":
            return {"turn": {"id": "turn-1"}}
        return {}

    install_server(monkeypatch, responder)
    with pytest.raises(runner_session.ExecutionError, match="超过时限"):
        await runner_session.execute(
            binary="codex-test", workspace=tmp_path, instructions="x",
            permissions=VALID_PERMISSIONS, env={}, arguments=[],
            events_path=tmp_path / "events.jsonl", redact=IdentityRedactor(),
            hard_timeout=0.01,
        )


@pytest.mark.anyio
async def test_failed_turn_status_is_an_execution_error(tmp_path, monkeypatch):
    async def responder(server, method, params):
        if method == "thread/start":
            return {"thread": {"id": "thread-1"}}
        if method == "turn/start":
            await server.handle({
                "method": "turn/completed",
                "params": {
                    "threadId": "thread-1",
                    "turnId": "turn-1",
                    "turn": {"id": "turn-1", "status": "failed"},
                },
            })
            return {"turn": {"id": "turn-1"}}
        return {}

    install_server(monkeypatch, responder)
    with pytest.raises(runner_session.ExecutionError, match="未完成"):
        await runner_session.execute(
            binary="codex-test", workspace=tmp_path, instructions="x",
            permissions=VALID_PERMISSIONS, env={}, arguments=[],
            events_path=tmp_path / "events.jsonl", redact=IdentityRedactor(),
            hard_timeout=1,
        )


async def open_session(monkeypatch, tmp_path, responder, *, reader_done=False):
    created = install_server(monkeypatch, responder, reader_done=reader_done)
    session = runner_session.Session(
        binary="codex-test",
        workspace=tmp_path,
        permissions=VALID_PERMISSIONS,
        env={},
        arguments=["-c", "model_provider=qa_test"],
        events_path=tmp_path / "events.jsonl",
        redact=IdentityRedactor(),
        model="gpt-stage",
        model_provider="qa_test",
    )
    await session.open()
    return session, created["server"]


@pytest.mark.anyio
async def test_session_reuses_thread_for_independent_turns(tmp_path, monkeypatch):
    turn_number = 0

    async def responder(server, method, params):
        nonlocal turn_number
        if method == "initialize":
            return {}
        if method == "thread/start":
            return {"thread": {"id": "thread-shared"}}
        if method == "turn/start":
            turn_number += 1
            turn_id = f"turn-{turn_number}"
            await server.handle({
                "method": "turn/completed",
                "params": {
                    "threadId": "thread-shared",
                    "turnId": turn_id,
                    "turn": {"id": turn_id, "status": "completed"},
                    "usage": {"inputTokens": turn_number, "outputTokens": 2, "totalTokens": turn_number + 2},
                },
            })
            return {"turn": {"id": turn_id}}
        raise AssertionError(method)

    session, server = await open_session(monkeypatch, tmp_path, responder)
    first = await session.turn(
        "prepare", hard_timeout=1, model="gpt-prepare", effort="high",
        approval_policy="on-request", sandbox="workspace-write",
    )
    second = await session.turn(
        "repair", hard_timeout=1, model="gpt-repair", effort="medium",
        approval_policy="never", sandbox="workspace-write",
    )
    await session.close()
    await session.close()

    assert [item[0] for item in server.requests] == [
        "initialize", "thread/start", "turn/start", "turn/start",
    ]
    first_params = server.requests[2][1]
    second_params = server.requests[3][1]
    assert first_params["threadId"] == second_params["threadId"] == "thread-shared"
    assert first_params["model"] == "gpt-prepare"
    assert second_params["model"] == "gpt-repair"
    assert first_params["effort"] == "high"
    assert second_params["effort"] == "medium"
    assert first_params["approvalPolicy"] == "on-request"
    assert second_params["approvalPolicy"] == "never"
    assert first_params["sandboxPolicy"] == {
        "type": "workspaceWrite", "networkAccess": True,
    }
    assert first.turn_id == "turn-1"
    assert second.turn_id == "turn-2"
    assert first.usage["total_tokens"] == 3
    assert second.usage["total_tokens"] == 4
    assert server.close_calls == 1


@pytest.mark.anyio
async def test_repair_turn_rpc_rejection_does_not_fall_back_or_retry(tmp_path, monkeypatch):
    turn_number = 0

    async def responder(server, method, params):
        nonlocal turn_number
        if method == "initialize":
            return {}
        if method == "thread/start":
            return {"thread": {"id": "thread-shared"}}
        if method == "turn/start":
            turn_number += 1
            if turn_number == 2:
                raise app_server.AppServerRpcError("repair rejected")
            await server.handle({
                "method": "turn/completed",
                "params": {
                    "threadId": "thread-shared",
                    "turnId": "turn-1",
                    "turn": {"id": "turn-1", "status": "completed"},
                },
            })
            return {"turn": {"id": "turn-1"}}
        raise AssertionError(method)

    session, server = await open_session(monkeypatch, tmp_path, responder)
    await session.turn("prepare", hard_timeout=1)
    with pytest.raises(runner_session.ExecutionError, match="禁止回退或自动重跑"):
        await session.turn("repair", hard_timeout=1)
    await session.close()

    assert [item[0] for item in server.requests].count("turn/start") == 2
    assert [item[0] for item in server.requests].count("thread/start") == 1


@pytest.mark.anyio
async def test_repair_turn_transport_failure_is_uncertain_without_retry(tmp_path, monkeypatch):
    turn_number = 0

    async def responder(server, method, params):
        nonlocal turn_number
        if method == "initialize":
            return {}
        if method == "thread/start":
            return {"thread": {"id": "thread-shared"}}
        if method == "turn/start":
            turn_number += 1
            if turn_number == 2:
                raise asyncio.TimeoutError()
            await server.handle({
                "method": "turn/completed",
                "params": {
                    "threadId": "thread-shared",
                    "turnId": "turn-1",
                    "turn": {"id": "turn-1", "status": "completed"},
                },
            })
            return {"turn": {"id": "turn-1"}}
        raise AssertionError(method)

    session, server = await open_session(monkeypatch, tmp_path, responder)
    await session.turn("prepare", hard_timeout=1)
    with pytest.raises(runner_session.TurnStateUncertain):
        await session.turn("repair", hard_timeout=1)
    await session.close()

    assert [item[0] for item in server.requests].count("turn/start") == 2
    assert [item[0] for item in server.requests].count("initialize") == 1


@pytest.mark.anyio
async def test_shared_thread_charges_only_turn_delta(tmp_path, monkeypatch):
    totals = iter([100, 140])

    async def respond(server, method, params):
        if method == 'initialize':
            return {}
        if method == 'thread/start':
            return {'thread': {'id': 'shared'}}
        amount = next(totals)
        turn = {'id': str(amount), 'status': 'completed'}
        await server.handle({'method': 'thread/tokenUsage/updated', 'params': {
            'threadId': 'shared', 'turnId': turn['id'], 'tokenUsage': {
                'total': {'totalTokens': amount}, 'last': {'totalTokens': 5}}}})
        await server.handle({'method': 'turn/completed', 'params': {'threadId': 'shared', 'turn': turn}})
        return {'turn': turn}

    session, _ = await open_session(monkeypatch, tmp_path, respond)
    try:
        assert (await session.turn('first', hard_timeout=2)).usage['total_tokens'] == 100
        assert (await session.turn('second', hard_timeout=2)).usage['total_tokens'] == 40
    finally:
        await session.close()


@pytest.mark.anyio
async def test_cancel_turn_closes_server(tmp_path, monkeypatch):
    started = asyncio.Event()

    async def respond(server, method, params):
        if method == 'thread/start':
            return {'thread': {'id': 'test'}}
        if method == 'turn/start':
            started.set()
            return {'turn': {'id': 'pending'}}
        return {}

    session, server = await open_session(monkeypatch, tmp_path, respond)
    task = asyncio.create_task(session.turn('prepare', hard_timeout=3))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert server.closed and session.closed
    with pytest.raises(runner_session.ExecutionError, match='关闭'):
        await session.turn('again', hard_timeout=1)
