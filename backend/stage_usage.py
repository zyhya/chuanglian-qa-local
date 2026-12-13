from __future__ import annotations

import csv
import io
import json
import time
from contextlib import closing


TOKEN_FIELDS = (
    "input_tokens", "cached_input_tokens", "output_tokens",
    "reasoning_tokens", "total_tokens",
)
RESULT_FIELDS = ("running", "passed", "failed", "blocked", "cancelled")


def summary(store, *, days: int = 30) -> dict:
    """Return aggregate stage usage without double-counting usage events."""
    days = max(1, min(int(days), 3650))
    attempts = _load(store, days)
    for row in attempts:
        row["budgetExceeded"] = _budget_exceeded(row)
    reported = [row for row in attempts if row["usage_status"] == "reported"]
    unknown = [row for row in attempts if row["usage_status"] != "reported"]
    counts = {key: 0 for key in RESULT_FIELDS}
    for row in attempts:
        result = str(row.get("result") or "running")
        counts[result] = counts.get(result, 0) + 1
    return {
        "days": days,
        "generatedAt": int(time.time() * 1000),
        "attempts": len(attempts),
        "results": counts,
        "reported": len(reported),
        "unknown": len(unknown),
        "tokens": _tokens(attempts, reported),
        "budgetExceeded": sum(1 for row in attempts if row["budgetExceeded"] is True),
        "averageWallMs": _average([row.get("wall_ms") for row in attempts]),
        "byStage": _groups(attempts, ("stage",)),
        "byModel": _groups(attempts, ("provider", "model", "effort")),
        "recentAttempts": [_public(row) for row in attempts[:50]],
    }


def export_csv(store, *, days: int = 30) -> str:
    """Export attempts as an Excel-friendly UTF-8 CSV document."""
    days = max(1, min(int(days), 3650))
    rows = _load(store, days)
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([
        "工单ID", "批次ID", "租约", "阶段", "尝试", "提供方", "模型", "推理强度",
        "开始时间", "结束时间", "耗时毫秒", "结果", "错误码",
        "输入Token", "缓存输入Token", "输出Token", "推理Token", "总Token",
        "用量状态", "Token预算", "预算超限",
    ])
    for row in rows:
        writer.writerow([
            row["ticket_id"], row["batch_id"], row["lease"], row["stage"],
            row["attempt"], row["provider"], row["model"], row["effort"],
            row["started"], row["finished"] or "", row["wall_ms"] or "", row["result"],
            row["error_code"], *[row[field] if row[field] is not None else "" for field in TOKEN_FIELDS],
            row["usage_status"], row["token_budget"] or "",
            _budget_text(_budget_exceeded(row)),
        ])
    return "\ufeff" + output.getvalue()


def _load(store, days: int) -> list[dict]:
    since = int(time.time() * 1000) - days * 24 * 60 * 60 * 1000
    with closing(store.connect()) as db:
        rows = db.execute(
            """SELECT id,ticket_id,batch_id,lease,stage,attempt,provider,model,effort,
                      started,finished,wall_ms,result,error_code,input_tokens,
                      cached_input_tokens,output_tokens,reasoning_tokens,total_tokens,
                      usage_status,token_budget,metadata
               FROM qa_stage_attempt WHERE started>=?
               ORDER BY started DESC,id DESC""",
            (since,),
        ).fetchall()
    return [dict(row) for row in rows]


def _tokens(attempts: list[dict], reported: list[dict]) -> dict:
    del attempts
    return {
        field: _sum(row.get(field) for row in reported)
        for field in TOKEN_FIELDS
    }


def _groups(attempts: list[dict], fields: tuple[str, ...]) -> list[dict]:
    groups = {}
    for row in attempts:
        key = tuple(str(row.get(field) or "") for field in fields)
        groups.setdefault(key, []).append(row)
    result = []
    for key, rows in sorted(groups.items()):
        reported = [row for row in rows if row["usage_status"] == "reported"]
        result.append({
            **dict(zip(fields, key)),
            "attempts": len(rows),
            "reported": len(reported),
            "unknown": len(rows) - len(reported),
            "tokens": _tokens(rows, reported),
            "budgetExceeded": sum(1 for row in rows if row["budgetExceeded"] is True),
            "averageWallMs": _average([row.get("wall_ms") for row in rows]),
        })
    return result


def _public(row: dict) -> dict:
    return {
        "id": row["id"],
        "ticketId": row["ticket_id"],
        "batchId": row["batch_id"],
        "lease": row["lease"],
        "stage": row["stage"],
        "attempt": row["attempt"],
        "provider": row["provider"],
        "model": row["model"],
        "effort": row["effort"],
        "started": row["started"],
        "finished": row["finished"],
        "wallMs": row["wall_ms"],
        "result": row["result"],
        "errorCode": row["error_code"],
        **{field: row[field] for field in TOKEN_FIELDS},
        "usageStatus": row["usage_status"],
        "tokenBudget": row["token_budget"],
        "budgetExceeded": row["budgetExceeded"],
    }


def _budget_exceeded(row: dict) -> bool | None:
    value = None
    try:
        metadata = json.loads(row.get("metadata") or "{}")
        if isinstance(metadata, dict):
            value = metadata.get("budgetExceeded")
    except (json.JSONDecodeError, TypeError):
        pass
    return value if isinstance(value, bool) else None


def _budget_text(value: bool | None) -> str:
    if value is True:
        return "是"
    if value is False:
        return "否"
    return "未知"


def _sum(values) -> int | None:
    numbers = [value for value in values if isinstance(value, int) and not isinstance(value, bool)]
    return sum(numbers) if numbers else None


def _average(values) -> int | None:
    numbers = [value for value in values if isinstance(value, int) and not isinstance(value, bool)]
    return round(sum(numbers) / len(numbers)) if numbers else None
