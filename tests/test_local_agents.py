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


def test_generated_review_model_moves_to_stage_without_changing_execution(tmp_path):
    import json
    from contextlib import closing
    store = Store(tmp_path / "db")
    with closing(store.connect()) as db:
        primary = db.execute("SELECT modelId FROM agents LIMIT 1").fetchone()[0]
        legacy = db.execute("""INSERT INTO models(name,engine,code,effort)
            VALUES('Codex 评审模型','codex','gpt-6.2-sol','medium')""").lastrowid
        db.execute("UPDATE agents SET stageModels=? WHERE modelId=?", (json.dumps({"review": legacy}), primary))
        from backend.catalog import migrate_generated_review_models
        migrate_generated_review_models(db)
        agent = db.execute("SELECT stageModels,stageCodes,stageEfforts FROM agents WHERE modelId=?", (primary,)).fetchone()
        assert json.loads(agent["stageModels"]) == {}
        assert json.loads(agent["stageCodes"]) == {"review": "gpt-6.2-sol"}
        assert json.loads(agent["stageEfforts"]) == {"review": "medium"}
        assert db.execute("SELECT deleted FROM models WHERE id=?", (legacy,)).fetchone()[0] == 1
        assert db.execute("SELECT deleted FROM models WHERE id=?", (primary,)).fetchone()[0] == 0
        db.commit()
