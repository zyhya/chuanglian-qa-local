from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from . import app_server, usage
from .stage_config import StagePolicy


RPC_TIMEOUT = 30


class FallbackToCli(RuntimeError):
    """The App Server failed before the first turn became active."""


class TurnStateUncertain(RuntimeError):
    """A turn may have started, so rerunning it could duplicate side effects."""


class ExecutionError(RuntimeError):
    """The active turn failed or the App Server exited."""


@dataclass(frozen=True)
class Outcome:
    thread_id: str
    turn_id: str
    status: str
    usage: dict
    returncode: int | None
    process: object


def permission_mapping(permission_args, policy: StagePolicy) -> dict | None:
    """Map --approve-for-me without weakening its review semantics."""
    args = tuple(permission_args)
    if "--approve-for-me" not in args:
        return None
    if policy.sandbox != "workspace-write" or policy.approval_policy != "on-request":
        return None
    return {
        "sandbox": "workspace-write",
        "approvalPolicy": "on-request",
        "approvalsReviewer": "auto_review",
    }


def sandbox_policy(sandbox: str, *, network_access: bool = True) -> dict:
    """Translate the platform sandbox name into the App Server turn policy."""
    if sandbox == "workspace-write":
        return {"type": "workspaceWrite", "networkAccess": network_access}
    if sandbox == "read-only":
        return {"type": "readOnly", "networkAccess": network_access}
    if sandbox == "danger-full-access":
        return {"type": "dangerFullAccess"}
    raise ValueError(f"未知沙箱策略：{sandbox}")


class Session:
    """One App Server process and thread, with independently audited turns.

    The first turn may fall back to the legacy CLI when it was rejected before
    becoming active. Once any turn has started, later turns never fall back or
    retry automatically because they may already have changed business data.
    """

    def __init__(
        self,
        *,
        binary: str,
        workspace: str | Path,
        permissions: dict,
        env: dict[str, str] | None,
        arguments: tuple[str, ...] | list[str],
        events_path: Path,
        redact,
        model: str | None = None,
        model_provider: str | None = None,
        on_process: Callable[[object], None] | None = None,
    ):
        self.binary = binary
        self.workspace = Path(workspace)
        self.permissions = dict(permissions)
        self.env = env
        self.arguments = tuple(arguments)
        self.events_path = Path(events_path)
        self.redact = redact
        self.model = model
        self.model_provider = model_provider
        self.on_process = on_process
        self.server = None
        self.thread_id = ""
        self.closed = False
        self._event_context = None
        self._events = None
        self._active = None
        self._turns_started = 0
        self.monitor = None
        self._totals = {}

    @property
    def process(self):
        return self.server.process if self.server is not None else None

    async def open(self) -> str:
        if self.closed:
            raise ExecutionError("Codex 会话已经关闭。")
        if self.server is not None:
            return self.thread_id
        self._event_context = self.redact.log(self.events_path)
        self._events = self._event_context.__enter__()
        try:
            try:
                self.server = await app_server.AppServer.open(
                    self.binary, str(self.workspace), self._handle,
                    env=self.env, arguments=self.arguments,
                )
            except (OSError, TimeoutError) as exc:
                raise FallbackToCli("App Server 启动失败：" + str(exc)[:300]) from exc
            if self.on_process is not None:
                self.on_process(self.server.process)
            try:
                await self.server.request("initialize", {
                    "clientInfo": {
                        "name": "chuanglian-qa",
                        "title": "小测执行器",
                        "version": "1",
                    },
                    "capabilities": {"experimentalApi": True},
                }, timeout=RPC_TIMEOUT)
                await self.server.send({"method": "initialized", "params": {}})
                thread_params = {
                    "cwd": str(self.workspace),
                    "ephemeral": True,
                    "approvalPolicy": self.permissions["approvalPolicy"],
                    "approvalsReviewer": self.permissions["approvalsReviewer"],
                    "sandbox": self.permissions["sandbox"],
                }
                if self.model:
                    thread_params["model"] = self.model
                if self.model_provider:
                    thread_params["modelProvider"] = self.model_provider
                thread_result = await self.server.request(
                    "thread/start", thread_params, timeout=RPC_TIMEOUT,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                raise FallbackToCli("App Server 初始化失败：" + str(exc)[:300]) from exc
            thread = (thread_result or {}).get("thread") or {}
            self.thread_id = str(thread.get("id") or "")
            if not self.thread_id:
                raise FallbackToCli("App Server 未返回线程标识。")
            return self.thread_id
        except BaseException:
            await self._close_resources()
            raise

    async def _handle(self, message: dict) -> None:
        if self._events is None:
            return
        self._events.write(json.dumps(message, ensure_ascii=False, default=str).encode() + b"\n")
        self._events.flush()
        state = self._active
        if state is None:
            return
        params = message.get("params") or {}
        if params.get("threadId") not in (None, "", self.thread_id):
            return
        if state["turn_id"] and params.get("turnId") not in (None, "", state["turn_id"]):
            return
        found = usage.normalize(params.get("usage") or (params.get("turn") or {}).get("usage"))
        if message.get("method") == "thread/tokenUsage/updated":
            cumulative = usage.normalize((params.get("tokenUsage") or {}).get("total"))
            if cumulative["status"] == "reported":
                found = cumulative.copy()
                for key, value in cumulative.items():
                    if isinstance(value, int):
                        found[key] = max(0, value - state["baseline"].get(key, 0))
                        self._totals[key] = value
                state["cumulative"] = True
        elif state["cumulative"]:
            found = state["usage"]
        if found["status"] == "reported":
            state["usage"] = found
        if self.monitor:
            self.monitor.event(message, found)
        request_id = message.get("id")
        if request_id is not None:
            state["unhandled_requests"] += 1
            await self.server.send({"id": request_id, "error": {
                "code": -32601, "message": "该自动化阶段不接受交互式请求。",
            }})
            return
        if message.get("method") != "turn/completed":
            return
        thread_id = params.get("threadId")
        turn_id = params.get("turnId") or (params.get("turn") or {}).get("id")
        if thread_id not in (None, "", self.thread_id):
            return
        current = state["turn_id"]
        if current and turn_id not in (None, "", current):
            return
        state["completed_turn_id"] = str(turn_id or "")
        state["status"] = str((params.get("turn") or {}).get("status") or "")
        state["completed"].set()

    async def turn(
        self,
        instructions: str,
        *,
        hard_timeout: float,
        model: str | None = None,
        effort: str | None = None,
        approval_policy: str | None = None,
        sandbox: str | None = None,
    ) -> Outcome:
        if self.closed:
            raise ExecutionError("Codex 会话已经关闭。")
        if self._active is not None:
            raise ExecutionError("上一个 Codex 回合尚未结束。")
        await self.open()
        state = {
            "turn_id": "",
            "completed_turn_id": "",
            "status": "",
            "usage": usage.unknown(),
            "baseline": self._totals.copy(),
            "cumulative": False,
            "unhandled_requests": 0,
            "completed": asyncio.Event(),
        }
        self._active = state
        turn_params = {
            "threadId": self.thread_id,
            "input": [{"type": "text", "text": instructions}],
        }
        if model:
            turn_params["model"] = model
        if effort:
            turn_params["effort"] = effort
        if approval_policy:
            turn_params["approvalPolicy"] = approval_policy
        if sandbox:
            turn_params["sandboxPolicy"] = sandbox_policy(sandbox)
        try:
            try:
                turn_result = await self.server.request(
                    "turn/start", turn_params, timeout=RPC_TIMEOUT,
                )
            except asyncio.CancelledError:
                raise
            except app_server.AppServerRpcError as exc:
                if self._turns_started == 0:
                    raise FallbackToCli("turn/start 被拒绝：" + str(exc)[:300]) from exc
                raise ExecutionError(
                    "repair turn/start 被拒绝，禁止回退或自动重跑：" + str(exc)[:300]
                ) from exc
            except (app_server.AppServerDisconnected, OSError, TimeoutError) as exc:
                raise TurnStateUncertain("turn/start 状态不确定：" + str(exc)[:300]) from exc
            turn = (turn_result or {}).get("turn") or {}
            state["turn_id"] = str(turn.get("id") or "")
            if not state["turn_id"]:
                raise TurnStateUncertain("turn/start 未返回回合标识，禁止自动重跑。")
            self._turns_started += 1
            completed = state["completed"]
            waiter = asyncio.create_task(completed.wait())
            try:
                await asyncio.wait_for(asyncio.wait(
                    [waiter, self.server.reader], return_when=asyncio.FIRST_COMPLETED,
                ), hard_timeout)
            except asyncio.TimeoutError as exc:
                raise ExecutionError("Codex 执行回合超过时限。") from exc
            finally:
                waiter.cancel()
                await asyncio.gather(waiter, return_exceptions=True)
            if not completed.is_set():
                raise ExecutionError("Codex 执行器在回传结果前退出。")
            if state["completed_turn_id"] and state["completed_turn_id"] != state["turn_id"]:
                raise TurnStateUncertain("收到的完成事件与当前回合不一致，禁止自动重跑。")
            if state["status"] != "completed":
                raise ExecutionError(
                    "Codex 执行回合未完成：" + (state["status"] or "unknown")
                )
            return Outcome(
                thread_id=self.thread_id,
                turn_id=state["turn_id"],
                status=state["status"],
                usage=state["usage"],
                returncode=self.process.returncode if self.process is not None else None,
                process=self.process,
            )
        except BaseException:
            # A cancelled turn/start may have reached the server without returning an ID.
            await self.close()
            raise
        finally:
            self._active = None

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        await self._close_resources()

    async def _close_resources(self) -> None:
        server, self.server = self.server, None
        if server is not None:
            try:
                await server.close()
            except Exception:
                with suppress(Exception):
                    await app_server.terminate(server.process)
        event_context, self._event_context = self._event_context, None
        self._events = None
        if event_context is not None:
            with suppress(Exception):
                event_context.__exit__(None, None, None)


async def execute(
    *,
    binary: str,
    workspace: str | Path,
    instructions: str,
    permissions: dict,
    env: dict[str, str] | None,
    arguments: tuple[str, ...] | list[str],
    events_path: Path,
    redact,
    hard_timeout: float,
    model: str | None = None,
    effort: str | None = None,
    model_provider: str | None = None,
    approval_policy: str | None = None,
    sandbox: str | None = None,
    on_process: Callable[[object], None] | None = None,
) -> Outcome:
    """Run one turn through App Server while retaining the legacy API."""
    session = Session(
        binary=binary,
        workspace=workspace,
        permissions=permissions,
        env=env,
        arguments=arguments,
        events_path=events_path,
        redact=redact,
        model=model,
        model_provider=model_provider,
        on_process=on_process,
    )
    outcome = None
    try:
        await session.open()
        outcome = await session.turn(
            instructions,
            hard_timeout=hard_timeout,
            model=model,
            effort=effort,
            approval_policy=approval_policy,
            sandbox=sandbox,
        )
    finally:
        await session.close()
    return replace(outcome, returncode=outcome.process.returncode)
