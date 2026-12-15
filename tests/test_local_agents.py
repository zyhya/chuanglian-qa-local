import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from backend import local_agents, providers
from backend.runner import Runner
from backend.store import Store


def test_local_agent_commands_and_provider_separation(tmp_path):
    path = tmp_path / "instructions.md"
    args, stdin = local_agents.command("opencode", "/bin/opencode", "provider/model", "secret", instruction_file=path)
    assert args[:5] == ["/bin/opencode", "run", "--format", "json", "--model"]
    assert str(path) in args and stdin is None and "secret" not in args
    for agent in ("claude", "geminicli"):
        args, stdin = local_agents.command(agent, "/bin/agent", "model", "secret")
        assert "--model" in args and "secret" not in args and stdin == b"secret"
        assert providers.runtimes(agent) == (agent,)
    assert providers.runtimes("gemini", "openai-chat-completions") != ("geminicli",)


@pytest.mark.anyio
async def test_local_discovery_and_recheck(tmp_path, monkeypatch):
    runner = Runner(Store(tmp_path / "db"))
    monkeypatch.setattr(local_agents, "executable", lambda agent: "/fake/opencode" if agent == "opencode" else None)
    monkeypatch.setattr("backend.runner.cli_probe", AsyncMock(return_value=(0, b"version")))
    monkeypatch.setenv("CHUANGLIAN_CODEX_BIN", "/nonexistent/codex")
    monkeypatch.setenv("CHUANGLIAN_ZCODE_BIN", "/nonexistent/zcode")
    await runner.check()
    assert "opencode" in runner.info["agentOptions"]
    assert runner.local_binaries == {"opencode": "/fake/opencode"}
    monkeypatch.setattr(local_agents, "executable", lambda agent: None)
    await runner.check()
    assert "opencode" not in runner.info["agentOptions"] and not runner.local_binaries
