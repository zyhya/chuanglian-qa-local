"""Build the current whole-ticket report from the same projection that drives acceptance badges."""

import json

from . import defects, execution_reports, workspace_read


ACCEPTANCE_LABELS = {
    "pending": "待验收", "repair": "待修复", "review": "待人工验收",
    "passed": "验收通过", "manual": "人工验收通过", "retested": "复测通过",
}
RESOLUTION_LABELS = {"manual": "用例人工通过", "dismiss": "关联缺陷直接关闭", "close": "缺陷修复复测验收通过", "rerun": "用例重跑通过"}


def current_defects(db, ticket_id):
    return [
        {
            "缺陷编号": row["number"] or f"DEF-{row['id']:04d}",
            "标题": record.get("title") or "缺陷",
            "严重程度": record.get("severity") or defects.PENDING_SEVERITY,
            "严重程度判定依据": record.get("severityReason", ""),
            "状态": defects.STATES.get(row["state"], row["state"]),
            "验收结论": {"close": "修复复测验收通过", "dismiss": "直接关闭"}.get(row["action"]),
            "修复版本": row["fix_version"],
        }
        for row in db.execute("""
            SELECT i.id,i.number,i.state,i.record,i.fix_version,e.action
            FROM qa_issues i
            LEFT JOIN qa_issue_events e ON e.id=(SELECT max(id) FROM qa_issue_events WHERE issue=i.id)
            WHERE i.ticket=? ORDER BY i.id
        """, (ticket_id,))
        for record in (json.loads(row["record"]),)
    ]


def build(db, ticket_id):
    ticket = workspace_read.ticket_summary(db, ticket_id, include_results=True)
    data = ticket["overall"]
    acceptance = ticket["acceptance"]
    expanded = {
        row["code"]: (json.loads(row["definition"]), json.loads(row["outcome"] or "{}"))
        for row in db.execute("SELECT code,definition,outcome FROM ticket_cases WHERE ticket_id=?", (ticket_id,))
    }
    rows = []
    for result in sorted(data["cases"], key=lambda row: row["code"]):
        code = result["code"]
        definition, source = expanded.get(code, ({}, {}))
        outcome = source if source.get("status") == result["executionStatus"] else {}
        # Batch-relative evidence paths belong to their own reports. The overall report carries the source ref.
        outcome = {k: outcome[k] for k in ("actual_result", "expected_result", "reason", "data_bindings") if k in outcome}
        outcome.update(case_id=code, status=result["status"], sourceRef=result["ref"])
        if result["resolution"]:
            outcome.update(resolution=RESOLUTION_LABELS[result["resolution"]], execution_status=result["executionStatus"])
        rows.append(dict(code=code, definition=definition, outcome=outcome))
    counts = execution_reports.tally(len(rows), [r["outcome"] for r in rows])
    executed = execution_reports.tally(len(data["cases"]), [
        {"status": row["executionStatus"]} for row in data["cases"]
    ])
    for key, count in data["unitemized"].items():
        counts[key] += count
        counts["total"] += count
        executed[key] += count
        executed["total"] += count
    updated = db.execute("""
        SELECT max(value) FROM (
            SELECT updated value FROM tickets WHERE id=:id UNION ALL
            SELECT max(updated) FROM case_runs WHERE ticket_id=:id AND mode='execute' AND status NOT IN ('queued','running') UNION ALL
            SELECT max(e.at) FROM qa_issue_events e JOIN qa_issues i ON i.id=e.issue WHERE i.ticket=:id UNION ALL
            SELECT max(recorded) FROM case_manual_decisions WHERE ticket_id=:id
        )
    """, {"id": ticket_id}).fetchone()[0]
    accepted = acceptance["state"] in ("passed", "manual", "retested")
    scoped_counts = bool(counts["total"])
    status = ticket["status"] if ticket["status"] in ("queued", "running") else (
        "passed" if accepted else "failed" if counts["failed"] else "blocked"
    )
    note = f"缺陷 {acceptance['defects']} 条，未关闭 {acceptance['open']} 条，已关闭 {acceptance['defects'] - acceptance['open']} 条。"
    if data["regressions"]:
        additional = sum(row["status"] != "已通过" for row in data["regressions"])
        note += f" 复测补充检查 {len(data['regressions'])} 项，尚未通过 {additional} 项。"
    if ticket["resultSuite"] == "smoke" and ticket["suite"] == "regression":
        note += " 当前汇总范围为冒烟阶段。"
    ready = ticket["status"] not in ("queued", "running") and execution_reports.scope_complete(executed)
    if not ready:
        scope = execution_reports.SUITE_LABELS.get(ticket["resultSuite"] or ticket["suite"], "本次")
        note = f"{scope}范围内的用例全部执行完成后生成报告。"
        if executed["blocked"] or executed["pending"]:
            note += f" 还有 {executed['blocked']} 条阻塞、{executed['pending']} 条待执行。"
    report = execution_reports.BatchReport("overall", "总体测试报告", status, updated, note,
                                          counts if scoped_counts else None, None, {})
    summary = report.summary() | {
        "files": ["html", "json"] if ready else [], "acceptance": acceptance, "resultSuite": ticket["resultSuite"],
        "reportReady": ready, "executionCounts": executed,
        "updated": updated, "unitemized": data["unitemized"], "regressions": data["regressions"],
        "defects": current_defects(db, ticket_id),
        "acceptedCases": sum("resolution" in row["outcome"] for row in rows),
    }
    return ticket, report, summary, rows
