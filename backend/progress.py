"""Project only the workflow's own stage statuses into the team activity log."""

import json
import re

from . import data_preparation
from .casefiles import local_file

STAGES = {
    "requirement_review": "需求分析与评审",
    "requirement_qa": "需求答疑",
    "function_tree": "需求拆解",
    "coverage_matrix": "测试覆盖分析",
    "test_design": "编写测试用例",
    "case_review": "用例评审",
    "automation_mapping": "自动化执行方式映射",
    "data_preparation": "测试数据准备",
    "execution": "测试执行",
    "report": "生成测试报告",
}
STATUS = {"pending": "待开始", "in_progress": "进行中", "blocked": "阻塞", "done": "已完成"}


def read_stages(root, project, task, suite):
    path = local_file(root, root / "projects" / project / "workflow_state.json")
    if not path:
        return []
    try:
        with path.open("rb") as stream:
            raw = stream.read(32769)
        if len(raw) > 32768:
            return []
        doc = json.loads(raw)
    except (OSError, ValueError, UnicodeError, RecursionError):
        return []
    if not isinstance(doc, dict) or doc.get("project_id") != project:
        return []
    values = doc.get("status")
    if not isinstance(values, dict):
        return []
    keys = list(STAGES)
    if task:
        keys = keys[:keys.index("case_review") + 1] if task["mode"] == "design" else ["execution"]
    steps = []
    for key in keys:
        value = values.get(key)
        if not isinstance(value, str) or value not in STATUS:
            return []  # Ignore incomplete writes until the next heartbeat.
        label = STAGES[key]
        if key == "execution":
            label = "执行选定用例" if task else ("执行冒烟测试" if suite == "smoke" else "执行冒烟与回归测试")
        step = {"name": label, "state": value}
        metrics = doc.get("stage_progress")
        metric = metrics.get(key) if isinstance(metrics, dict) else None
        if isinstance(metric, dict):
            done, total = metric.get("completed"), metric.get("total")
            if (type(done) is int and type(total) is int and 0 <= done <= total <= 10_000_000
                    and total and metric.get("unit") in ("项", "节", "条", "份", "个")):
                step["metric"] = {"completed": done, "total": total, "unit": metric["unit"]}
        steps.append(step)
    return steps


def transition(steps, previous):
    changes = [
        step["name"] + " · " + STATUS[step["state"]]
        for i, step in enumerate(steps)
        if (i >= len(previous) or previous[i] != step)
        and (previous or step["state"] != "pending")
    ]
    if not changes:
        return "流程已就绪 · 待开始" + steps[0]["name"]
    return " / ".join(changes)


def latest_jobs(db, ticket_ids):
    jobs = []
    for row in db.execute("""
        SELECT t.id, t.status, r.id batch, r.mode, r.status batch_status, r.updated batch_at,
               (SELECT json_array(e.key,e.value->>'$.at') FROM json_each(t.events) e
                WHERE e.value->>'$.text' = '执行器已领取任务'
                   OR e.value->>'$.text' GLOB '第 [0-9]* 次提测已重新排队'
                   OR e.value->>'$.reviewBatch' IS NOT NULL
                ORDER BY e.key DESC LIMIT 1) attempt
        FROM tickets t LEFT JOIN case_runs r ON r.id=(
            SELECT b.id FROM case_runs b WHERE b.ticket_id=t.id
            ORDER BY CASE b.status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END,
                     CASE WHEN b.status='queued' THEN b.id END, b.updated DESC,
                     EXISTS(SELECT 1 FROM execution_workspaces w WHERE w.ticket=b.ticket_id AND w.ref='b'||b.id) DESC,
                     b.id DESC LIMIT 1)
        WHERE t.id IN (SELECT value FROM json_each(?))
    """, (json.dumps(ticket_ids),)):
        start, stamp = json.loads(row["attempt"] or "[-1,0]")
        batch_status = row["batch_status"]
        # An independently running batch can still own the worker when a primary retry is queued.
        after_start = row["batch_at"] is not None and row["batch_at"] > stamp
        if row["batch_at"] == stamp and batch_status not in ("running", "queued"):
            # SQLite timestamps have millisecond precision; resolve ties by event order.
            after_start = db.execute("""
                SELECT 1 FROM tickets t, json_each(t.events) e
                WHERE t.id=? AND e.key>? AND (e.value->>'$.workflow.batch'=?
                    OR e.value->>'$.text' LIKE ? OR e.value->>'$.text' LIKE ?) LIMIT 1
            """, (row["id"], start, row["batch"], f"选定用例执行 #{row['batch']} · %",
                  f"生成用例 #{row['batch']} · %")).fetchone() is not None
        use_batch = batch_status == "running" or (
            row["status"] not in ("running", "queued") and row["batch"] is not None
            and (batch_status == "queued" or after_start)
        )
        jobs.append([row["id"], row["batch"] if use_batch else 0, start])
    return jobs


def list_snapshots(db, ticket_ids, *, runs=None, include_internal_notes=True):
    """Summarize only the requested page, inside the list reader's transaction."""
    jobs = latest_jobs(db, ticket_ids)
    rows = db.execute("""
        WITH jobs AS (
            SELECT value->>0 ticket, value->>1 batch, value->>2 start FROM json_each(?)
        )
        SELECT t.id, j.batch, r.mode, coalesce(r.status,t.status) status,
               (SELECT e.value->'$.workflow.steps' FROM json_each(t.events) e
                WHERE e.value->>'$.workflow.batch'=j.batch AND (j.batch<>0 OR e.key>j.start)
                ORDER BY e.key DESC LIMIT 1) steps,
               CASE WHEN j.batch=0 AND t.status NOT IN ('queued','running') THEN
                   (SELECT e.value->'$.preparationFollowup' FROM json_each(t.events) e
                    WHERE e.key>j.start AND e.value->'$.preparationFollowup' IS NOT NULL
                      AND e.value->>'$.preparationFollowup.runId'=t.result->>'$.runId'
                    ORDER BY e.key DESC LIMIT 1) END preparation_followup,
               CASE WHEN j.batch=0 THEN
                   (SELECT CASE WHEN e.value->>'$.text' LIKE '已启动需求及用例评审 %'
                            THEN '需求及用例评审' ELSE '测试执行' END
                    FROM json_each(t.events) e WHERE e.key>j.start AND
                       (e.value->>'$.text' LIKE '已启动需求及用例评审 %' OR e.value->>'$.text' LIKE '已启动测试执行 %')
                    ORDER BY e.key DESC LIMIT 1) END phase,
               r.request_key LIKE 'prepare-only:%' preparation_only,
               (SELECT count(*) FROM qa_data_preparation d WHERE d.ticket=t.id AND d.lease=r.lease
                    AND d.state='preparing') preparing_count,
               w.directory,
               CASE WHEN r.status='running' THEN r.definitions END definitions,
               json_array_length(r.selection) selected, a.planned_count planned,
               (SELECT json_group_object(state,n) FROM (
                    SELECT item.value->>'$.status' state,count(*) n
                    FROM json_each(CASE
                        WHEN r.status IN ('queued','running') AND r.mode='execute' THEN coalesce(r.outcomes,'[]')
                        ELSE coalesce(r.outcomes,a.outcomes,'[]') END) item
                    WHERE NOT (r.status IN ('queued','running') AND r.mode='execute')
                       OR item.value->>'$.status' IN ('已通过','未通过')
                       OR coalesce(json_extract(item.value,'$.live'),0)=1
                    GROUP BY item.value->>'$.status'
               )) outcomes,
               CASE WHEN j.batch=0 THEN t.result->'$.counts' END final_counts,
               CASE WHEN j.batch=0 THEN coalesce(t.result->>'$.suite',
                   CASE WHEN instr(t.result->>'$.note','本次仅完成冒烟阶段。') > 0 THEN 'smoke' END) END result_suite,
               j.batch=0 AND t.files->>'$.html' IS NOT NULL has_report,
               substr(coalesce(r.note,t.result->>'$.note',''),1,220) note
               ,CASE WHEN r.id IS NOT NULL THEN
                    (SELECT count(*) FROM case_runs x WHERE x.ticket_id=t.id AND x.id<=r.id)
                    ELSE 0 END batch_number
        FROM jobs j JOIN tickets t ON t.id=j.ticket
        LEFT JOIN case_runs r ON r.id=j.batch AND r.ticket_id=t.id
        LEFT JOIN execution_workspaces w ON w.ticket=t.id AND w.ref='b'||j.batch AND r.status='running'
        LEFT JOIN primary_case_activity a ON j.batch=0 AND a.ticket_id=t.id AND a.lease=t.lease
    """, (json.dumps(jobs),))
    return {row["id"]: describe_snapshot(row, runs=runs, include_internal_notes=include_internal_notes)
            for row in rows}


def counted_progress(total, passed, failed):
    completed = passed + failed
    if total and 0 <= completed <= total:
        return {"completed": completed, "total": total, "unit": "条"}
    return None


def describe_snapshot(row, *, runs=None, include_internal_notes=True):
    status = row["status"]
    detail_number = row["batch_number"] if "batch_number" in row.keys() and row["batch_number"] else row["batch"]
    scope = "本次提测" if not row["batch"] else (
        ("用例设计" if row["mode"] == "design" else "选定用例") + f" · 第 {detail_number} 批"
    )
    live = status == "running"
    if status == "queued":
        return {"stage": "等待执行", "detail": scope + " · 已排队，等待执行器领取。"}

    if row["batch"] and row["mode"] == "execute":
        preparing = row["preparing_count"]
        if live and (preparing or (row["note"] or "").startswith("已启动测试数据准备")):
            total = preparing or row["selected"]
            ready = data_preparation.live_ready_count(
                runs, row["id"], row["batch"], row["directory"], row["definitions"], preparing
            ) if runs is not None and preparing else 0
            summary = f"已就绪 {ready}/{total} 条"
            next_step = "本批仅准备数据。" if row["preparation_only"] else "数据核验后执行已就绪用例。"
            return {"stage": "测试数据准备", "summary": summary, "detail": scope + " · " + summary + "。" + next_step,
                    "metric": {"completed": ready, "total": total, "unit": "条"}}
        if row["preparation_only"]:
            return {"stage": "测试数据准备" if live else "数据准备结束",
                    "summary": "仅准备数据" if live else (row["note"] if include_internal_notes else "未执行用例"),
                    "detail": scope + " · 本批仅准备数据，请在测试用例页查看准备情况。"}
        if live and (row["note"] or "").startswith("已启动测试执行"):
            scope += " · 已进入业务执行"
    counts = json.loads(row["final_counts"] or "{}") or {}
    preparation = json.loads(row["preparation_followup"] or "null")
    if preparation:
        label = "冒烟" if preparation["scope"] == "smoke" else "本轮"
        ready, blocked = preparation["ready"], preparation["blocked"]
        state = "待补充" if blocked else "已就绪"
        summary = f"就绪 {ready} · 待补充 {blocked} 条"
        return {"stage": f"{label}数据{state}", "summary": summary,
                "detail": f"已核对 {ready + blocked} 条{label}数据依赖。{summary}。请在测试用例页查看逐条准备情况。",
                "metric": {"completed": ready, "total": ready + blocked, "unit": "条"}}

    if not live and counts.get("total"):
        label = {"smoke": "冒烟", "regression": "完整回归"}.get(row["result_suite"], "本轮测试")
        summary = f"实测通过 {counts.get('passed', 0)} · 未通过 {counts.get('failed', 0)} · 阻塞 {counts.get('blocked', 0)}"
        if counts.get("pending"):
            summary += f" · 待执行 {counts['pending']}"
        stage = label + ("报告已生成" if row["has_report"] else "已有结果")
        detail = f"{label}共 {counts['total']} 条。{summary}。"
        if include_internal_notes and row["note"]:
            note = re.sub(r"^通过 \d+，未通过 \d+，阻塞 \d+，待执行 \d+。(?:本次仅完成冒烟阶段。)?", "", row["note"]).strip()
            if note:
                detail += "\n" + note
        metric = counted_progress(counts["total"], counts.get("passed", 0), counts.get("failed", 0))
        return {"stage": stage, "summary": summary, "detail": detail,
                **({"metric": metric} if metric else {})}

    steps = json.loads(row["steps"] or "[]")
    parts = [scope]
    order = ("in_progress", "blocked", "pending") if live else ("blocked", "in_progress", "pending")
    step = next((s for state in order
                 for s in steps if s["state"] == state), steps[-1] if steps else None)
    if step:
        stage = step["name"]
        state = STATUS[step["state"]]
        if not live and status == "blocked" and step["state"] == "in_progress":
            state = "阻塞"
        elif not live and step["state"] in ("in_progress", "pending"):
            state = "最后回传为" + state + "（本轮已结束）"
        parts.append(f"{stage} · {state}")
    else:
        stage = row["phase"] or {"running": "等待步骤回传", "passed": "执行已结束",
                 "failed": "执行已结束", "blocked": "执行已阻塞"}[status]
        if row["phase"]:
            parts.append("已启动该阶段，尚未回传具体步骤。" if live else "本轮结束前已启动该阶段，未回传具体步骤。")
        else:
            parts.append("执行器已领取任务，尚未回传步骤。" if live else "本轮未记录具体步骤。")

    outcomes = json.loads(row["outcomes"] or "{}")
    if live and row["mode"] == "execute" and (row["note"] or "").startswith("已启动测试执行"):
        stage = "执行选定用例"
        parts = [scope, "正在执行已就绪的用例。"]
    elif not step and live and outcomes:
        stage = "执行选定用例" if row["mode"] == "execute" else "测试执行"
        parts[-1] = "执行器已回传用例清单。"
    execution = (row["mode"] == "execute"
                 or stage in ("执行冒烟测试", "执行冒烟与回归测试", "测试执行", "冒烟测试", "完整回归测试"))
    summary = ""
    metric = None
    waiting_execution = False
    if execution:
        passed = counts.get("passed", outcomes.get("已通过", 0))
        failed = counts.get("failed", outcomes.get("未通过", 0))
        blocked = counts.get("blocked", outcomes.get("阻塞", 0))
        total = row["selected"] or row["planned"] or counts.get("total")
        if live and not passed and not failed:
            waiting_execution = True
            reported = sum(outcomes.get(key, 0) for key in (
                "执行中", "等待单条回传", "已采集证据，待回传", "阻塞",
            ))
            if reported and total:
                summary = f"执行中 · 已回传进度 {reported}/{total} 条"
            elif total:
                summary = f"执行中 · 等待 {total} 条用例回传"
            else:
                summary = "执行中 · 等待用例结果回传"
            parts.append(summary)
        else:
            metric = counted_progress(total, passed, failed)
        if not waiting_execution and (metric or passed or failed or blocked):
            completed = str(passed + failed)
            if metric:
                completed += "/" + str(metric["total"])
            summary = f"已执行 {completed} 条"
            parts.append(f"{summary}（通过 {passed}，未通过 {failed}，阻塞 {blocked}）")
        if live and outcomes.get("执行中"):
            parts.append(f"正在执行 {outcomes['执行中']} 条")
    stage_metric = step.get("metric") if step else None
    if stage_metric and metric is None and not waiting_execution:
        metric = stage_metric
        summary = f"已完成 {metric['completed']}/{metric['total']} {metric['unit']}"
        parts.append("本步" + summary)
    elif step and live and step["state"] == "in_progress" and (not execution or len(parts) == 2):
        parts.append("本步尚未回传完成量。")
    if include_internal_notes and status in ("blocked", "failed") and row["note"]:
        parts.append(row["note"])
    if not live and row["has_report"]:
        stage = "报告已生成"
    elif status == "blocked" and step and (
        step["state"] == "blocked" or (not live and step["state"] == "in_progress")
    ):
        stage += "受阻"
    return {"stage": stage, "detail": "\n".join(parts), **({"summary": summary} if summary else {}),
            **({"metric": metric} if metric else {})}
