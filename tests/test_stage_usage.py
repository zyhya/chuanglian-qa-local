import json

import pytest

from backend import stage_audit, stage_usage
from backend.store import Store

HEADERS = {"X-QA-Client": "workspace"}


def add_attempt(store, *, stage="data_prepare", provider="codex", model="gpt-stage", result="passed", usage=None, metadata=None):
    ident = stage_audit.begin(
        store, ticket_id=1, batch_id=2, lease="lease", stage=stage,
        provider=provider, model=model, effort="high", token_budget=100,
        metadata={"runtime": "codex"},
    )
    stage_audit.finish(store, ident, result=result, usage=usage, metadata=metadata or {})
    return ident


def test_empty_usage_keeps_tokens_unknown(tmp_path):
    result = stage_usage.summary(Store(tmp_path))
    assert result["attempts"] == 0
    assert result["reported"] == 0
    assert result["unknown"] == 0
    assert result["tokens"] == {field: None for field in stage_usage.TOKEN_FIELDS}


def test_mixed_usage_sums_only_reported_attempts(tmp_path):
    store = Store(tmp_path)
    add_attempt(store, usage={
        "status": "reported", "input_tokens": 10, "cached_input_tokens": 3,
        "output_tokens": 4, "reasoning_tokens": 2, "total_tokens": 14,
    }, metadata={"budgetExceeded": True})
    add_attempt(store, stage="smoke", result="blocked", usage={"status": "unknown"}, metadata={"budgetExceeded": None})

    result = stage_usage.summary(store)

    assert result["attempts"] == 2
    assert result["reported"] == 1
    assert result["unknown"] == 1
    assert result["tokens"] == {
        "input_tokens": 10, "cached_input_tokens": 3, "output_tokens": 4,
        "reasoning_tokens": 2, "total_tokens": 14,
    }
    assert result["budgetExceeded"] == 1
    assert result["byStage"][0]["stage"] == "data_prepare"
    assert result["byStage"][0]["tokens"]["total_tokens"] == 14
    assert result["byStage"][1]["tokens"]["total_tokens"] is None


def test_csv_has_utf8_bom_and_unknown_cells(tmp_path):
    store = Store(tmp_path)
    add_attempt(store, usage={"status": "unknown"})
    content = stage_usage.export_csv(store)
    assert content.startswith("\ufeff")
    assert "用量状态" in content
    assert "未知" in content


@pytest.mark.anyio
async def test_usage_dashboard_is_superadmin_only(platform):
    client, store = platform
    add_attempt(store, usage={
        "status": "reported", "input_tokens": 2, "output_tokens": 3, "total_tokens": 5,
    })
    signed_in = await client.post(
        "/api/auth/login", headers=HEADERS,
        json={"username": "admin", "password": "fixture-password"},
    )
    assert signed_in.status_code == 200
    response = await client.get("/api/stage-usage", headers=HEADERS)
    assert response.status_code == 200
    assert response.json()["tokens"]["total_tokens"] == 5
    exported = await client.get("/api/stage-usage/export.csv", headers=HEADERS)
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("text/csv")
    assert exported.text.startswith("\ufeff")

    role = await client.post("/api/roles", headers=HEADERS, json={"name": "看板受限", "menus": ["home"]})
    role_id = role.json()["id"]
    created = await client.post("/api/submitters", headers=HEADERS, json={
        "username": "dashboard-user", "displayName": "看板用户",
        "password": "fixture-user-password", "roleId": role_id,
    })
    assert created.status_code == 201
    client.cookies.clear()
    member = await client.post("/api/auth/login", headers=HEADERS, json={
        "username": "dashboard-user", "password": "fixture-user-password",
    })
    assert member.status_code == 200
    assert (await client.get("/api/stage-usage", headers=HEADERS)).status_code == 403
