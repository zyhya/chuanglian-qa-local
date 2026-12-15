from __future__ import annotations

from dataclasses import dataclass
import os


SANDBOXES = ("read-only", "workspace-write", "danger-full-access")
APPROVALS = ("untrusted", "on-request", "never")


def _text(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    return default if value is None else value.strip() or None


def _integer(name: str, default: int) -> int:
    value = os.getenv(name, "").strip()
    if not value:
        return default
    try:
        number = int(value)
    except ValueError as exc:
        raise ValueError(f"{name} 必须是整数") from exc
    if number < 0:
        raise ValueError(f"{name} 不能为负数")
    return number


def _choice(name: str, default: str, choices: tuple[str, ...]) -> tuple[str, bool]:
    if name not in os.environ:
        return default, False
    value = os.getenv(name, "").strip()
    if value not in choices:
        allowed = ", ".join(choices)
        raise ValueError(f"{name} 必须是以下值之一：{allowed}")
    return value, True


@dataclass(frozen=True)
class StagePolicy:
    """Resolved, observable limits for one execution stage.

    Model and effort remain ``None`` unless the stage explicitly overrides
    the ticket executor. This keeps existing jobs byte-for-byte compatible
    while allowing a stage to be tuned independently during a grey release.
    """

    stage: str
    model: str | None
    effort: str | None
    sandbox: str
    approval_policy: str
    sandbox_overridden: bool
    approval_policy_overridden: bool
    soft_timeout_seconds: int
    hard_timeout_seconds: int
    max_repairs: int
    token_budget: int
    tools: tuple[str, ...]

    def resolved_model(self, fallback: str | None) -> str | None:
        return self.model if self.model is not None else fallback

    def resolved_effort(self, fallback: str | None) -> str | None:
        return self.effort if self.effort is not None else fallback


_BASE = {
    "review": {
        "sandbox": "workspace-write", "approval_policy": "on-request",
        "soft": 3600, "hard": 7200, "repairs": 0, "budget": 180_000,
        "tools": ("shell", "files", "qa_runtime", "qa_coverage"),
    },
    "data_prepare": {
        "sandbox": "workspace-write", "approval_policy": "on-request",
        "soft": 1800, "hard": 7200, "repairs": 2, "budget": 120_000,
        "tools": ("shell", "files", "qa_runtime", "qa_test_data", "browser"),
    },
    "smoke": {
        "sandbox": "workspace-write", "approval_policy": "on-request",
        "soft": 3600, "hard": 7200, "repairs": 1, "budget": 240_000,
        "tools": ("shell", "files", "qa_runtime", "qa_test_data", "browser", "pytest"),
    },
    "regression": {
        "sandbox": "workspace-write", "approval_policy": "on-request",
        "soft": 5400, "hard": 7200, "repairs": 1, "budget": 360_000,
        "tools": ("shell", "files", "qa_runtime", "qa_test_data", "browser", "pytest"),
    },
    "defect_analysis": {
        "sandbox": "read-only", "approval_policy": "never",
        "soft": 120, "hard": 120, "repairs": 0, "budget": 40_000,
        "tools": (),
    },
    "repair": {
        "sandbox": "workspace-write", "approval_policy": "never",
        "soft": 900, "hard": 1800, "repairs": 0, "budget": 40_000,
        "tools": ("shell", "files", "qa_test_data"),
    },
}

# Keep this explicit: an unknown stage must not silently inherit broad limits.
STAGES = tuple(_BASE)


def get(stage: str) -> StagePolicy:
    if stage not in _BASE:
        raise ValueError(f"未知执行阶段：{stage}")
    base = _BASE[stage]
    prefix = "CHUANGLIAN_STAGE_" + stage.upper() + "_"
    hard = _integer(prefix + "HARD_TIMEOUT_SECONDS", base["hard"])
    soft = _integer(prefix + "SOFT_TIMEOUT_SECONDS", base["soft"])
    if soft > hard:
        raise ValueError(f"{prefix}SOFT_TIMEOUT_SECONDS 不能大于硬超时")
    sandbox, sandbox_overridden = _choice(
        prefix + "SANDBOX", base["sandbox"], SANDBOXES
    )
    approval, approval_overridden = _choice(
        prefix + "APPROVAL_POLICY", base["approval_policy"], APPROVALS
    )
    tools = _text(prefix + "TOOLS")
    return StagePolicy(
        stage=stage,
        model=_text(prefix + "MODEL"),
        effort=_text(prefix + "EFFORT"),
        sandbox=sandbox,
        approval_policy=approval,
        sandbox_overridden=sandbox_overridden,
        approval_policy_overridden=approval_overridden,
        soft_timeout_seconds=soft,
        hard_timeout_seconds=hard,
        max_repairs=_integer(prefix + "MAX_REPAIRS", base["repairs"]),
        token_budget=_integer(prefix + "TOKEN_BUDGET", base["budget"]),
        tools=tuple(item.strip() for item in tools.split(",") if item.strip())
        if tools is not None
        else tuple(base["tools"]),
    )


def invocation_stage(*, review_only: bool, preparing_data: bool, suite: str, repair: bool = False) -> str:
    """Choose a gate by what the current turn is allowed to do, not by queue type alone."""
    if repair:
        return "repair"
    if preparing_data:
        return "data_prepare"
    if review_only:
        return "review"
    return "smoke" if suite == "smoke" else "regression"


def app_server_enabled() -> bool:
    return os.getenv("CHUANGLIAN_RUNNER_APP_SERVER", "0").strip() == "1"


def repair_turn_enabled() -> bool:
    return os.getenv("CHUANGLIAN_RUNNER_REPAIR_TURN", "0").strip() == "1"
