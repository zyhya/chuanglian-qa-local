import httpx
import pytest

from backend.app import create_app


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def platform(tmp_path, monkeypatch):
    monkeypatch.setenv("CHUANGLIAN_ADMIN_PASSWORD", "fixture-password")
    app = create_app(tmp_path, start_runner=False)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client,
    ):
        yield client, app.state.store


@pytest.fixture
def python_runner_fixture(monkeypatch):
    """Launch Python CLI fixtures on hosts without executable shebangs."""
    import sys
    from backend import cli_process
    original = cli_process.command

    def launch(binary, args):
        from pathlib import Path
        if Path(binary).name in {"regression-fixture", "fake-codex", "codex-fixture.exe", "zcode-fixture.exe"}:
            return [sys.executable, "-X", "utf8", str(binary), *args]
        return original(binary, args)

    monkeypatch.setattr(cli_process, "command", launch)
