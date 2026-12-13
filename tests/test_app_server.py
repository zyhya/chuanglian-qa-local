import asyncio
import signal
from types import SimpleNamespace

import pytest

from backend import app_server


class Process:
    def __init__(self, *, terminate_gracefully=True):
        self.pid = 1234
        self.returncode = None
        self.terminate_gracefully = terminate_gracefully
        self.terminated = False
        self.killed = False

    def terminate(self):
        self.terminated = True
        if self.terminate_gracefully:
            self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9

    async def wait(self):
        if self.returncode is None:
            raise asyncio.TimeoutError
        return self.returncode


@pytest.mark.anyio
async def test_terminate_on_windows_waits_for_graceful_exit(monkeypatch):
    monkeypatch.setattr(app_server.sys, "platform", "win32")
    process = Process()

    await app_server.terminate(process)

    assert process.terminated
    assert not process.killed
    assert process.returncode == -15


@pytest.mark.anyio
async def test_terminate_on_windows_escalates_to_kill(monkeypatch):
    monkeypatch.setattr(app_server.sys, "platform", "win32")
    process = Process(terminate_gracefully=False)

    await app_server.terminate(process)

    assert process.terminated
    assert process.killed
    assert process.returncode == -9


@pytest.mark.anyio
async def test_terminate_on_unix_targets_the_process_group(monkeypatch):
    monkeypatch.setattr(app_server.sys, "platform", "linux")
    process = Process()
    calls = []

    def killpg(pid, sig):
        calls.append((pid, sig))
        process.returncode = -sig

    monkeypatch.setattr(app_server, "os", SimpleNamespace(killpg=killpg))

    await app_server.terminate(process)

    assert calls == [(process.pid, signal.SIGTERM)]


@pytest.mark.anyio
async def test_terminate_does_nothing_for_an_exited_process(monkeypatch):
    monkeypatch.setattr(app_server.sys, "platform", "win32")
    process = Process()
    process.returncode = 0

    await app_server.terminate(process)

    assert not process.terminated
    assert not process.killed
