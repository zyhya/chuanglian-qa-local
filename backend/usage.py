from __future__ import annotations

import json
from pathlib import Path
from typing import Any


_ALIASES = {
    "input_tokens": ("input_tokens", "inputTokens"),
    "cached_input_tokens": ("cached_input_tokens", "cachedInputTokens"),
    "output_tokens": ("output_tokens", "outputTokens"),
    "reasoning_tokens": ("reasoning_tokens", "reasoningTokens", "reasoning_output_tokens", "reasoningOutputTokens"),
    "total_tokens": ("total_tokens", "totalTokens"),
}
_FIELDS = tuple(_ALIASES)


def unknown() -> dict:
    return {field: None for field in _FIELDS} | {"status": "unknown"}


def normalize(value: Any) -> dict:
    candidates = []
    _collect(value, candidates)
    if not candidates:
        return unknown()
    # Prefer the most complete token object; document order wins ties, so the
    # latest event is also the latest candidate.
    usage, score = max(enumerate(candidates), key=lambda item: (item[1][1], item[0]))[1]
    result = {field: usage.get(field) for field in _FIELDS}
    return result | {"status": "reported"}


def read_events(path: Path) -> dict:
    latest = unknown()
    try:
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    value = json.loads(line)
                except (json.JSONDecodeError, TypeError):
                    continue
                found = normalize(value)
                if found["status"] == "reported":
                    latest = found
    except OSError:
        pass
    return latest


def budget_exceeded(usage: dict, budget: int) -> bool | None:
    if budget <= 0:
        return False
    total = usage.get("total_tokens")
    if total is None:
        return None
    return total > budget


def _collect(value: Any, output: list[tuple[dict, int]]) -> None:
    if isinstance(value, dict):
        normalized = {}
        for field, aliases in _ALIASES.items():
            for key in aliases:
                if key in value:
                    number = _integer(value[key])
                    if number is not None:
                        normalized[field] = number
                        break
        if normalized:
            output.append((normalized, len(normalized)))
        for nested in value.values():
            if isinstance(nested, (dict, list)):
                _collect(nested, output)
    elif isinstance(value, list):
        for nested in value:
            _collect(nested, output)


def _integer(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float) and value.is_integer():
        return int(value) if value >= 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None
