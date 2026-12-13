from __future__ import annotations

import json
import time
from contextlib import closing
from typing import Mapping


def setup(db) -> None:
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS qa_stage_attempt (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ticket_id INTEGER NOT NULL,
            batch_id INTEGER NOT NULL DEFAULT 0,
            lease TEXT NOT NULL DEFAULT '',
            stage TEXT NOT NULL,
            attempt INTEGER NOT NULL,
            provider TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL DEFAULT '',
            effort TEXT NOT NULL DEFAULT '',
            started INTEGER NOT NULL,
            finished INTEGER,
            wall_ms INTEGER,
            result TEXT NOT NULL DEFAULT 'running',
            error_code TEXT NOT NULL DEFAULT '',
            input_tokens INTEGER,
            cached_input_tokens INTEGER,
            output_tokens INTEGER,
            reasoning_tokens INTEGER,
            total_tokens INTEGER,
            usage_status TEXT NOT NULL DEFAULT 'unknown',
            token_budget INTEGER NOT NULL DEFAULT 0,
            metadata TEXT NOT NULL DEFAULT '{}'
        );
        CREATE INDEX IF NOT EXISTS qa_stage_attempt_ticket
            ON qa_stage_attempt(ticket_id, id DESC);
        CREATE UNIQUE INDEX IF NOT EXISTS qa_stage_attempt_number
            ON qa_stage_attempt(ticket_id, batch_id, stage, attempt);
        CREATE TABLE IF NOT EXISTS qa_usage_event (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            stage_attempt_id INTEGER NOT NULL REFERENCES qa_stage_attempt(id),
            recorded INTEGER NOT NULL,
            provider TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL DEFAULT '',
            input_tokens INTEGER,
            cached_input_tokens INTEGER,
            output_tokens INTEGER,
            reasoning_tokens INTEGER,
            total_tokens INTEGER,
            usage_status TEXT NOT NULL,
            raw TEXT NOT NULL DEFAULT '{}'
        );
        CREATE INDEX IF NOT EXISTS qa_usage_event_attempt
            ON qa_usage_event(stage_attempt_id, id DESC);
        """
    )


def stamp() -> int:
    return time.time_ns() // 1_000_000


def begin(store, *, ticket_id: int, batch_id: int, lease: str, stage: str,
          provider: str = "", model: str | None = None, effort: str | None = None,
          token_budget: int = 0, metadata: Mapping | None = None) -> int:
    with closing(store.connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        attempt = db.execute(
            "SELECT COALESCE(MAX(attempt),0)+1 FROM qa_stage_attempt "
            "WHERE ticket_id=? AND batch_id=? AND stage=?",
            (ticket_id, batch_id, stage),
        ).fetchone()[0]
        ident = db.execute(
            """INSERT INTO qa_stage_attempt(
                   ticket_id,batch_id,lease,stage,attempt,provider,model,effort,
                   started,token_budget,metadata
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (ticket_id, batch_id, lease, stage, attempt, provider or "", model or "",
             effort or "", stamp(), max(0, token_budget), _json(metadata or {})),
        ).lastrowid
        db.commit()
        return ident


def finish(store, ident: int, *, result: str, error_code: str = "",
           usage: Mapping | None = None, metadata: Mapping | None = None) -> None:
    usage = dict(usage or {})
    status = str(usage.get("status") or "unknown")
    values = {
        key: _integer(usage.get(key))
        for key in ("input_tokens", "cached_input_tokens", "output_tokens",
                    "reasoning_tokens", "total_tokens")
    }
    with closing(store.connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT started,metadata FROM qa_stage_attempt WHERE id=?", (ident,)
        ).fetchone()
        if row is None:
            db.rollback()
            return
        try:
            saved = json.loads(row["metadata"] or "{}")
        except (json.JSONDecodeError, TypeError):
            saved = {}
        merged = saved | dict(metadata or {}) if isinstance(saved, dict) else dict(metadata or {})
        finished = stamp()
        db.execute(
            """UPDATE qa_stage_attempt SET finished=?,wall_ms=?,result=?,error_code=?,
                   input_tokens=?,cached_input_tokens=?,output_tokens=?,reasoning_tokens=?,
                   total_tokens=?,usage_status=?,metadata=?
               WHERE id=?""",
            (finished, max(0, finished - row["started"]), result, error_code,
             values["input_tokens"], values["cached_input_tokens"], values["output_tokens"],
             values["reasoning_tokens"], values["total_tokens"], status,
             _json(merged), ident),
        )
        db.execute(
            """INSERT INTO qa_usage_event(
                   stage_attempt_id,recorded,provider,model,input_tokens,cached_input_tokens,
                   output_tokens,reasoning_tokens,total_tokens,usage_status,raw
               ) SELECT id,?,provider,model,?,?,?,?,?,?,? FROM qa_stage_attempt WHERE id=?""",
            (finished, values["input_tokens"], values["cached_input_tokens"],
             values["output_tokens"], values["reasoning_tokens"], values["total_tokens"],
             status, _json(usage), ident),
        )
        db.commit()


def try_begin(store, **values) -> int | None:
    """Start an audit row without turning bookkeeping failures into task failures."""
    try:
        return begin(store, **values)
    except Exception:
        return None


def try_finish(store, ident: int | None, **values) -> bool:
    """Finish an audit row without replacing the execution outcome or exception."""
    if ident is None:
        return False
    try:
        finish(store, ident, **values)
        return True
    except Exception:
        return False


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _integer(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float) and value.is_integer():
        return max(0, int(value))
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None
