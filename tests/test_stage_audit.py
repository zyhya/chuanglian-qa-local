from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json

import pytest

from backend import stage_audit
from backend.store import Store


class BrokenStore:
    def connect(self):
        raise RuntimeError("audit storage unavailable")


def test_attempt_and_usage_are_recorded(tmp_path):
    store = Store(tmp_path)
    ident = stage_audit.begin(
        store,
        ticket_id=7,
        batch_id=3,
        lease="lease-a",
        stage="data_prepare",
        provider="codex",
        model="gpt-stage",
        effort="high",
        token_budget=1000,
        metadata={"runtime": "codex", "runnerMode": "app_server"},
    )
    stage_audit.finish(
        store,
        ident,
        result="passed",
        usage={
            "status": "reported",
            "input_tokens": 120,
            "cached_input_tokens": 20,
            "output_tokens": 30,
            "reasoning_tokens": 10,
            "total_tokens": 150,
        },
        metadata={"fallbackReason": "", "budgetExceeded": False},
    )

    with closing(store.connect()) as db:
        row = db.execute(
            "SELECT * FROM qa_stage_attempt WHERE id=?", (ident,),
        ).fetchone()
        event = db.execute(
            "SELECT * FROM qa_usage_event WHERE stage_attempt_id=?", (ident,),
        ).fetchone()

    assert row["result"] == "passed"
    assert row["finished"] >= row["started"]
    assert row["wall_ms"] is not None and row["wall_ms"] >= 0
    assert row["input_tokens"] == 120
    assert row["cached_input_tokens"] == 20
    assert row["output_tokens"] == 30
    assert row["reasoning_tokens"] == 10
    assert row["total_tokens"] == 150
    assert row["usage_status"] == "reported"
    assert json.loads(row["metadata"]) == {
        "runtime": "codex",
        "runnerMode": "app_server",
        "fallbackReason": "",
        "budgetExceeded": False,
    }
    assert event["usage_status"] == "reported"
    assert event["total_tokens"] == 150
    assert json.loads(event["raw"])["input_tokens"] == 120


def test_attempt_numbers_are_scoped_by_batch_and_stage(tmp_path):
    store = Store(tmp_path)
    first = stage_audit.begin(
        store, ticket_id=7, batch_id=3, lease="a", stage="data_prepare",
    )
    second = stage_audit.begin(
        store, ticket_id=7, batch_id=3, lease="a", stage="data_prepare",
    )
    other_batch = stage_audit.begin(
        store, ticket_id=7, batch_id=4, lease="a", stage="data_prepare",
    )
    other_stage = stage_audit.begin(
        store, ticket_id=7, batch_id=3, lease="a", stage="smoke",
    )

    with closing(store.connect()) as db:
        attempts = {
            row["id"]: row["attempt"]
            for row in db.execute("SELECT id,attempt FROM qa_stage_attempt")
        }

    assert attempts == {
        first: 1, second: 2, other_batch: 1, other_stage: 1,
    }


def test_concurrent_begins_do_not_collide_on_attempt_number(tmp_path):
    store = Store(tmp_path)

    def begin(_):
        return stage_audit.try_begin(
            store, ticket_id=9, batch_id=5, lease="parallel", stage="data_prepare",
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        identifiers = list(pool.map(begin, range(8)))

    assert None not in identifiers
    with closing(store.connect()) as db:
        attempts = [
            row["attempt"]
            for row in db.execute(
                "SELECT attempt FROM qa_stage_attempt ORDER BY attempt",
            )
        ]
    assert attempts == list(range(1, 9))


def test_audit_failures_never_replace_the_business_exception():
    def business_work():
        try:
            raise LookupError("business failure")
        finally:
            assert not stage_audit.try_finish(
                BrokenStore(), 1, result="failed",
            )

    with pytest.raises(LookupError, match="business failure"):
        try:
            business_work()
        finally:
            assert stage_audit.try_begin(
                BrokenStore(),
                ticket_id=1, batch_id=0, lease="a", stage="review",
            ) is None


def test_finishing_a_missing_attempt_is_a_noop(tmp_path):
    store = Store(tmp_path)
    stage_audit.finish(store, 999, result="failed")
