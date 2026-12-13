import json

import pytest

from backend import usage


def test_normalize_accepts_snake_case():
    assert usage.normalize({"input_tokens": 10, "output_tokens": 5}) == {
        "input_tokens": 10,
        "cached_input_tokens": None,
        "output_tokens": 5,
        "reasoning_tokens": None,
        "total_tokens": None,
        "status": "reported",
    }


def test_normalize_accepts_camel_case_in_nested_events():
    event = {"params": {"usage": {
        "inputTokens": 100,
        "cachedInputTokens": 20,
        "outputTokens": 30,
        "reasoningOutputTokens": 10,
        "totalTokens": 130,
    }}}

    assert usage.normalize(event) == {
        "input_tokens": 100,
        "cached_input_tokens": 20,
        "output_tokens": 30,
        "reasoning_tokens": 10,
        "total_tokens": 130,
        "status": "reported",
    }


def test_normalize_prefers_the_most_complete_latest_object():
    value = [
        {"usage": {"input_tokens": 1}},
        {"usage": {"input_tokens": 2, "output_tokens": 3}},
        {"usage": {"input_tokens": 4}},
    ]

    result = usage.normalize(value)

    assert result["input_tokens"] == 2
    assert result["output_tokens"] == 3
    assert result["status"] == "reported"


def test_explicit_zero_usage_is_reported_not_unknown():
    result = usage.normalize({"usage": {"inputTokens": 0, "outputTokens": 0}})
    assert result["status"] == "reported"
    assert result["input_tokens"] == 0
    assert result["output_tokens"] == 0


@pytest.mark.parametrize("value", [
    {},
    {"usage": {}},
    {"usage": {"input_tokens": -1}},
    {"usage": {"input_tokens": True}},
    {"usage": {"input_tokens": "not-a-number"}},
    None,
])
def test_missing_or_invalid_usage_is_unknown(value):
    assert usage.normalize(value) == usage.unknown()


def test_read_events_keeps_the_latest_reported_usage(tmp_path):
    path = tmp_path / "events.jsonl"
    events = [
        {"usage": {"input_tokens": 1, "output_tokens": 2}},
        "not-json",
        {"usage": {"inputTokens": 7, "outputTokens": 8, "totalTokens": 15}},
    ]
    path.write_text(
        "\n".join(json.dumps(event) for event in events),
        encoding="utf-8",
    )

    result = usage.read_events(path)

    assert result["status"] == "reported"
    assert result["input_tokens"] == 7
    assert result["output_tokens"] == 8
    assert result["total_tokens"] == 15


def test_read_events_returns_unknown_for_missing_or_corrupt_files(tmp_path):
    assert usage.read_events(tmp_path / "missing.jsonl") == usage.unknown()
    path = tmp_path / "broken.jsonl"
    path.write_text("{broken\n[]\n", encoding="utf-8")
    assert usage.read_events(path) == usage.unknown()


def test_budget_exceeded_only_when_total_is_known():
    assert usage.budget_exceeded({"total_tokens": 11}, 10) is True
    assert usage.budget_exceeded({"total_tokens": 10}, 10) is False
    assert usage.budget_exceeded({"total_tokens": None}, 10) is None
    assert usage.budget_exceeded({"total_tokens": 11}, 0) is False
