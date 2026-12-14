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


def summary(store, *, days: int = 30, ticket_id: int | None = None) -> dict:
    """Return aggregate stage usage without double-counting usage events."""
    days = max(1, min(int(days), 3650))
    attempts = _load(store, days, ticket_id)
    for row in attempts:
        row["budgetExceeded"] = _budget_exceeded(row)
    reported = [row for row in attempts if row["usage_status"] == "reported"]
    forecast_blocked = sum(row["error_code"] == "TOKEN_FORECAST" for row in attempts)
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
        "unknown": len(attempts) - len(reported) - forecast_blocked,
        "forecastBlocked": forecast_blocked,
        "tokens": _tokens(attempts, reported),
        "budgetExceeded": sum(1 for row in attempts if row["budgetExceeded"] is True),
        "averageWallMs": _average([row.get("wall_ms") for row in attempts]),
        "byTicket": sorted(_groups(attempts, ("ticket_id", "title", "project")),
                           key=lambda group: group["tokens"]["total_tokens"] or 0, reverse=True),
        "byGroupSize": _group_sizes(attempts),
        "byStage": _groups(attempts, ("stage",)),
        "byModel": _groups(attempts, ("provider", "model", "effort")),
        "recentAttempts": [_public(row) for row in attempts[:50]],
    }


def export_csv(store, *, days: int = 30, ticket_id: int | None = None) -> str:
    """Export attempts as an Excel-friendly UTF-8 CSV document."""
    days = max(1, min(int(days), 3650))
    rows = _load(store, days, ticket_id)
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([
        "工单ID", "批次ID", "租约", "阶段", "尝试", "提供方", "模型", "推理强度",
        "开始时间", "结束时间", "耗时毫秒", "结果", "错误码",
        "输入Token", "缓存输入Token", "输出Token", "推理Token", "总Token",
        "用量状态", "阶段Token预算", "预算计入Token", "缓存输入计入百分比", "调用前预计Token", "预算超限",
    ])
    for row in rows:
        meta = _metadata(row)
        writer.writerow([
            row["ticket_id"], row["batch_id"], row["lease"], row["stage"],
            row["attempt"], row["provider"], row["model"], row["effort"],
            row["started"], row["finished"] or "", row["wall_ms"] or "", row["result"],
            row["error_code"], *[row[field] if row[field] is not None else "" for field in TOKEN_FIELDS],
            row["usage_status"], row["token_budget"] or "",
            meta.get("budgetUsed"), meta.get("budgetCachePercent"), meta.get("budgetForecast"),
            _budget_text(_budget_exceeded(row)),
        ])
    return "\ufeff" + output.getvalue()


def _load(store, days: int, ticket_id: int | None) -> list[dict]:
    since = int(time.time() * 1000) - days * 24 * 60 * 60 * 1000
    with closing(store.connect()) as db:
        rows = db.execute(
            """SELECT a.id,ticket_id,batch_id,a.lease,stage,attempt,provider,model,effort,
                      started,finished,wall_ms,a.result,error_code,input_tokens,
                      cached_input_tokens,output_tokens,reasoning_tokens,total_tokens,
                      usage_status,token_budget,metadata,
                      json_extract(t.payload,'$.title') AS title, json_extract(t.payload,'$.project') AS project
               FROM qa_stage_attempt a LEFT JOIN tickets t ON t.id=a.ticket_id
               WHERE started>=? AND (? IS NULL OR ticket_id=?)
               ORDER BY started DESC,a.id DESC""",
            (since, ticket_id, ticket_id),
        ).fetchall()
    attempts = [dict(row) for row in rows]
    for row in attempts:
        if row["total_tokens"] is None:
            if row["input_tokens"] is not None and row["output_tokens"] is not None:
                row["total_tokens"] = row["input_tokens"] + row["output_tokens"]
            else:
                row["usage_status"] = "unknown"
    return attempts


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
            "wallMs": _sum(row.get("wall_ms") for row in rows),
            "reported": len(reported),
            "unknown": len(rows) - len(reported) - sum(row["error_code"] == "TOKEN_FORECAST" for row in rows),
            "tokens": _tokens(rows, reported),
            "budgetExceeded": sum(1 for row in rows if row["budgetExceeded"] is True),
            "averageWallMs": _average([row.get("wall_ms") for row in rows]),
        })
    return result


def _public(row: dict) -> dict:
    meta = _metadata(row)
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
        "budgetUsed": meta.get("budgetUsed"),
        "budgetCachePercent": meta.get("budgetCachePercent"),
        "budgetForecast": meta.get("budgetForecast"),
    }


def _metadata(row: dict) -> dict:
    try:
        metadata = json.loads(row.get("metadata") or "{}")
        if isinstance(metadata, dict):
            return metadata
    except (json.JSONDecodeError, TypeError):
        pass
    return {}


def _budget_exceeded(row: dict) -> bool | None:
    value = _metadata(row).get("budgetExceeded")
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


def _group_sizes(attempts):
    buckets = {}
    for row in attempts:
        if row["stage"] not in ("smoke", "regression") or row["finished"] is None or row["error_code"] == "TOKEN_FORECAST":
            continue
        try:
            meta = json.loads(row["metadata"])
            size, count = meta["groupSize"], meta["caseCount"]
        except (TypeError, ValueError, KeyError):
            continue
        if type(size) is not int or type(count) is not int or count <= 0:
            continue
        key = (row["stage"], row["provider"], row["model"], row["effort"], meta.get("runnerMode"), size)
        buckets.setdefault(key, []).append((row, count, meta.get("reused") is True))
    result = []
    for key, rows in buckets.items():
        stage, provider, model, effort, mode, size = key
        known = [(r["total_tokens"], n) for r, n, _ in rows if r["total_tokens"] is not None]
        tokens = _sum(t for t, _ in known)
        result.append(dict(stage=stage, provider=provider, model=model, effort=effort,
                           runnerMode=mode, groupSize=size, attempts=len(rows),
                           reused=sum(reused for _, _, reused in rows),
                           cases=sum(n for _, n, _ in rows), unknown=len(rows)-len(known),
                           wallMs=_sum(r["wall_ms"] for r, _, _ in rows), tokens=tokens,
                           perCase=round(tokens / sum(n for _, n in known)) if known else None))
    return result
