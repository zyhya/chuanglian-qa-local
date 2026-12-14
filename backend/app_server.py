from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import os
import signal
import sys
from typing import Awaitable, Callable

from . import cli_process


class AppServerError(ValueError):
    pass


class AppServerRpcError(AppServerError):
    """The server returned an explicit JSON-RPC error response."""


class AppServerDisconnected(AppServerError):
    """The stdio session ended before the request received a response."""


class AppServer:
    """Small JSON-RPC client for a private Codex App Server stdio process."""

    def __init__(self, process, handle, *, error_type=AppServerError):
        self.process = process
        self.handle = handle
        self.error_type = error_type
        self.serial = 0
        self.pending = {}
        self.reader = asyncio.create_task(self.read())

    @classmethod
    async def open(cls, binary: str, workspace: str, handle: Callable[[dict], Awaitable[None]], *,
                   env: dict[str, str] | None = None, arguments: tuple[str, ...] | list[str] = (),
                   error_type=AppServerError):
        args = [
            binary, "app-server", "--listen", "stdio://",
            "--disable", "apps", "--disable", "plugins", "--disable", "hooks",
            "--disable", "multi_agent_v2", "-c", "mcp_servers={}",
            "-c", 'shell_environment_policy.inherit="core"',
            *arguments,
        ]
        spawn = asyncio.create_task(asyncio.create_subprocess_exec(
            *cli_process.command(binary, args[1:]), cwd=workspace, env=env,
            start_new_session=True, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            limit=8 * 1024 * 1024,
        ))
        try:
            process = await asyncio.shield(spawn)
        except asyncio.CancelledError:
            process = await spawn
            await terminate(process)
            raise
        return cls(process, handle, error_type=error_type)

    async def initialize(self) -> None:
        await self.request("initialize", {"clientInfo": {
            "name": "chuanglian-qa", "title": "小测执行器", "version": "1",
        }, "capabilities": {"experimentalApi": True}})
        await self.send({"method": "initialized", "params": {}})

    async def send(self, payload: dict) -> None:
        if self.process.stdin is None:
            raise AppServerDisconnected("Codex 会话已退出。")
        self.process.stdin.write(json.dumps(payload, ensure_ascii=False).encode() + b"\n")
        await self.process.stdin.drain()

    async def request(self, method: str, params: dict, *, timeout: float = 30):
        self.serial += 1
        ident = self.serial
        future = self.pending[ident] = asyncio.get_running_loop().create_future()
        try:
            await self.send({"id": ident, "method": method, "params": params})
            return await asyncio.wait_for(future, timeout)
        finally:
            self.pending.pop(ident, None)

    async def read(self) -> None:
        try:
            while line := await self.process.stdout.readline():
                try:
                    message = json.loads(line)
                except (json.JSONDecodeError, TypeError):
                    continue
                if "method" in message:
                    try:
                        await self.handle(message)
                    except Exception as exc:
                        # A malformed notification must not strand every waiter.
                        if "id" in message:
                            await self.send({"id": message["id"], "error": {
                                "code": -32603, "message": str(exc)[:300],
                            }})
                elif future := self.pending.get(message.get("id")):
                    if not future.done():
                        if error := message.get("error"):
                            future.set_exception(AppServerRpcError(
                                str(error.get("message") or "Codex 请求失败。")[:1000]
                            ))
                        else:
                            future.set_result(message.get("result"))
        finally:
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(AppServerDisconnected("Codex 会话已退出。"))

    async def close(self) -> None:
        if self.process.returncode is None:
            if self.process.stdin is not None:
                self.process.stdin.close()
            try:
                await asyncio.wait_for(self.process.wait(), 3)
            except TimeoutError:
                await terminate(self.process)
                try:
                    await asyncio.wait_for(self.process.wait(), 5)
                except TimeoutError:
                    with suppress(ProcessLookupError):
                        self.process.kill()
                    await self.process.wait()
        self.reader.cancel()
        await asyncio.gather(self.reader, return_exceptions=True)


async def terminate(process) -> None:
    if process is None or process.returncode is not None:
        return
    if sys.platform == "win32":
        # npm launchers spawn a separate CLI process which can outlive PowerShell.
        if isinstance(process, asyncio.subprocess.Process):
            with suppress(OSError, TimeoutError):
                tree = await asyncio.create_subprocess_exec(
                    "taskkill.exe", "/PID", str(process.pid), "/T", "/F",
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                    creationflags=0x08000000,
                )
                await asyncio.wait_for(tree.wait(), 5)
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.terminate()
    else:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
    try:
        await asyncio.wait_for(process.wait(), 4)
        return
    except TimeoutError:
        pass
    if sys.platform == "win32":
        with suppress(ProcessLookupError):
            process.kill()
    else:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    await process.wait()
