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
