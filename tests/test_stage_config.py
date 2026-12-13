from dataclasses import replace
import os

import pytest

from backend import stage_config
from backend.runner import stage_app_server_arguments, stage_model_arguments


@pytest.fixture(autouse=True)
def clean_stage_environment(monkeypatch):
    for key in list(os.environ):
        if key.startswith("CHUANGLIAN_STAGE_") or key in {
            "CHUANGLIAN_RUNNER_APP_SERVER",
            "CHUANGLIAN_RUNNER_REPAIR_TURN",
        }:
            monkeypatch.delenv(key, raising=False)


def test_data_prepare_defaults_keep_workspace_permissions():
    policy = stage_config.get("data_prepare")

    assert policy.stage == "data_prepare"
    assert policy.sandbox == "workspace-write"
    assert policy.approval_policy == "on-request"
    assert not policy.sandbox_overridden
    assert not policy.approval_policy_overridden
    assert policy.model is None
    assert policy.effort is None
    assert policy.hard_timeout_seconds >= policy.soft_timeout_seconds > 0


def test_policy_applies_stage_specific_environment_overrides(monkeypatch):
    monkeypatch.setenv("CHUANGLIAN_STAGE_REGRESSION_MODEL", "gpt-stage")
    monkeypatch.setenv("CHUANGLIAN_STAGE_REGRESSION_EFFORT", "high")
    monkeypatch.setenv("CHUANGLIAN_STAGE_REGRESSION_SANDBOX", "workspace-write")
    monkeypatch.setenv("CHUANGLIAN_STAGE_REGRESSION_APPROVAL_POLICY", "on-request")
    monkeypatch.setenv("CHUANGLIAN_STAGE_REGRESSION_SOFT_TIMEOUT_SECONDS", "50")
    monkeypatch.setenv("CHUANGLIAN_STAGE_REGRESSION_HARD_TIMEOUT_SECONDS", "100")
    monkeypatch.setenv("CHUANGLIAN_STAGE_REGRESSION_MAX_REPAIRS", "2")
    monkeypatch.setenv("CHUANGLIAN_STAGE_REGRESSION_TOKEN_BUDGET", "70000")
    monkeypatch.setenv("CHUANGLIAN_STAGE_REGRESSION_TOOLS", "shell, browser, pytest")

    policy = stage_config.get("regression")

    assert policy.model == "gpt-stage"
    assert policy.effort == "high"
    assert policy.sandbox_overridden
    assert policy.approval_policy_overridden
    assert policy.soft_timeout_seconds == 50
    assert policy.hard_timeout_seconds == 100
    assert policy.max_repairs == 2
    assert policy.token_budget == 70000
    assert policy.tools == ("shell", "browser", "pytest")


@pytest.mark.parametrize("value", ["0", "01", "enabled", " true "])
def test_app_server_flag_requires_exact_one(monkeypatch, value):
    monkeypatch.setenv("CHUANGLIAN_RUNNER_APP_SERVER", value)
    assert not stage_config.app_server_enabled()


def test_app_server_is_enabled_explicitly(monkeypatch):
    assert not stage_config.app_server_enabled()
    monkeypatch.setenv("CHUANGLIAN_RUNNER_APP_SERVER", "1")
    assert stage_config.app_server_enabled()


def test_invocation_stage_uses_the_narrowest_active_gate():
    assert stage_config.invocation_stage(
        review_only=True, preparing_data=True, suite="regression", repair=True,
    ) == "repair"
    assert stage_config.invocation_stage(
        review_only=True, preparing_data=True, suite="regression",
    ) == "data_prepare"
    assert stage_config.invocation_stage(
        review_only=True, preparing_data=False, suite="smoke",
    ) == "review"
    assert stage_config.invocation_stage(
        review_only=False, preparing_data=False, suite="smoke",
    ) == "smoke"
    assert stage_config.invocation_stage(
        review_only=False, preparing_data=False, suite="regression",
    ) == "regression"


def test_stage_model_arguments_replace_defaults_without_losing_provider_settings():
    policy = replace(
        stage_config.get("data_prepare"), model="gpt-stage", effort="high",
    )
    arguments = [
        "--model", "old-model",
        "-c", "model_provider=qa_deepseek",
        "-c", "model_reasoning_effort=\"low\"",
        "-c", "custom=true",
    ]

    result = stage_model_arguments(policy, arguments)

    assert result == [
        "--model", "gpt-stage",
        "-c", "model_provider=qa_deepseek",
        "-c", "model_reasoning_effort=\"high\"",
        "-c", "custom=true",
    ]
    assert arguments[1] == "old-model"


def test_stage_model_arguments_add_overrides_when_absent():
    policy = replace(
        stage_config.get("review"), model="gpt-review", effort="medium",
    )
    arguments = ["-c", "model_provider=qa_custom"]

    assert stage_model_arguments(policy, arguments) == [
        "--model", "gpt-review",
        "-c", "model_provider=qa_custom",
        "-c", "model_reasoning_effort=\"medium\"",
    ]


def test_app_server_arguments_leave_model_and_effort_to_rpc():
    policy = replace(
        stage_config.get("data_prepare"), model="gpt-stage", effort="high",
    )
    arguments = [
        "--model", "old-model",
        "-c", "model_provider=qa_deepseek",
        "-c", "model_reasoning_effort=\"low\"",
        "-c", "custom=true",
        "--disable", "apps",
    ]

    result = stage_app_server_arguments(
        policy, arguments, ["-c", "network=true"],
    )

    assert result == [
        "-c", "model_provider=qa_deepseek",
        "-c", "custom=true",
        "--disable", "apps",
        "-c", "network=true",
    ]


def test_invalid_policy_values_fail_before_execution(monkeypatch):
    monkeypatch.setenv("CHUANGLIAN_STAGE_SMOKE_SOFT_TIMEOUT_SECONDS", "11")
    monkeypatch.setenv("CHUANGLIAN_STAGE_SMOKE_HARD_TIMEOUT_SECONDS", "10")
    with pytest.raises(ValueError, match="不能大于硬超时"):
        stage_config.get("smoke")

    monkeypatch.delenv("CHUANGLIAN_STAGE_SMOKE_SOFT_TIMEOUT_SECONDS")
    monkeypatch.delenv("CHUANGLIAN_STAGE_SMOKE_HARD_TIMEOUT_SECONDS")
    monkeypatch.setenv("CHUANGLIAN_STAGE_SMOKE_SANDBOX", "unsafe")
    with pytest.raises(ValueError, match="必须是以下值之一"):
        stage_config.get("smoke")


def test_unknown_stage_is_rejected():
    with pytest.raises(ValueError, match="未知执行阶段"):
        stage_config.get("unknown")
