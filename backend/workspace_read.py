"""Read models for the dashboard and paginated ticket lists."""

import json
from contextlib import closing
from datetime import datetime, timedelta, timezone
from typing import Literal
from . import acceptance, casework, catalog, execution_resume, progress, requirement_qa, dispatch, review_preflight, smoke_design, ticket_drafts

SHANGHAI = timezone(timedelta(hours=8))
# Batch execution shares the ticket's queue. Keep the primary result available for reports.
CURRENT_STATUS = """CASE
    WHEN tickets.status='running' OR EXISTS (
        SELECT 1 FROM case_runs b WHERE b.ticket_id=tickets.id AND b.status='running'
    ) THEN 'running'
    WHEN tickets.status='queued' OR EXISTS (
        SELECT 1 FROM case_runs b WHERE b.ticket_id=tickets.id AND b.status='queued'
    ) THEN 'queued'
    WHEN tickets.status='blocked'
        AND json_extract(result,'$.reviewPreflight.state')='awaiting_start' THEN 'queued'
    ELSE tickets.status END"""
TicketStatusFilter = Literal[
    "draft", "queued", "running", "passed", "failed", "blocked",
    "smoke_passed", "smoke_failed", "regression_passed", "regression_failed",
]
REQUESTED_SUITE = """CASE WHEN json_extract(payload,'$.suite') IN ('smoke','regression')
    THEN json_extract(payload,'$.suite') END"""
# Older runners recorded a smoke-only result on full-test tickets in the result note.
RESULT_SUITE = f"""CASE
    WHEN tickets.status NOT IN ('passed','failed') THEN NULL
    WHEN json_extract(result,'$.suite') IN ('smoke','regression') THEN json_extract(result,'$.suite')
    WHEN instr(json_extract(result,'$.note'),'本次仅完成冒烟阶段。') > 0 THEN 'smoke'
    ELSE {REQUESTED_SUITE}
    END"""
SMOKE_OUTCOME = """CASE
    WHEN payload->>'$.designScope'='full' AND payload->>'$.suite'='smoke'
        AND result->>'$.suite'='smoke' AND result->>'$.runId' IS NOT NULL
        AND tickets.status IN ('passed','failed','blocked')
    THEN tickets.status END"""
PROJECT_NAME = """coalesce((SELECT p.name FROM projects p WHERE p.id=json_extract(tickets.payload,'$.projectId')),
    json_extract(tickets.payload,'$.project'), '')"""
SUMMARY = f"""id, {CURRENT_STATUS} AS status, {RESULT_SUITE} AS resultSuite, created, updated,
    json_extract(payload,'$.title') title, {PROJECT_NAME} project,
    {REQUESTED_SUITE} AS suite, {SMOKE_OUTCOME} AS smokeOutcome,
    CASE WHEN json_extract(payload,'$.kind') IN ('ui','api','stress','mixed')
        THEN json_extract(payload,'$.kind') END AS kind,
    json_extract(payload,'$.version') version, json_extract(payload,'$.owner') owner,
    json_extract(payload,'$.sourceTicketId') sourceTicketId,
    CASE WHEN status='blocked' THEN result->>'$.reviewPreflight.state' END reviewPreflightState,
    coalesce(json_extract(payload,'$.submissionType'),'standard') submissionType,
    json_extract(payload,'$.execution.agentName') agentName"""
PRODUCT_ID = "json_extract(payload,'$.productId')"
VERSION = "json_extract(payload,'$.version')"


def personal_detail(ticket):
    """Expose information needed by the submitter's ticket dossier."""
    fields = (
        "id", "title", "status", "executionStatus", "resultSuite", "created", "updated", "project", "projectId",
        "product", "productId", "version", "scope", "regressionScope", "owner", "suite", "kind",
        "target", "requirements", "prototypeUrl", "apiDocUrl", "gitRepo", "gitRef", "attachments",
        "accountSource", "hasTestLogin", "testLoginCount", "designScope", "designSupplementStatus",
        "acceptance", "smokeOutcome", "requirementQa", "reviewPreflight", "dataPreparation",
    )
    detail = {key: ticket[key] for key in fields if key in ticket}
    detail["testEnvironments"] = [
        {key: env[key] for key in ("id", "name", "terminal", "environment", "entry", "device", "enabled", "testLoginCount")
         if key in env}
        for env in ticket.get("testEnvironments", [])
    ]
    detail["events"] = [event for event in ticket["events"] if event.get("workflow") or (
        event["text"].startswith("第 ") and event["text"].endswith("次提测已重新排队")
    )]
    if info := ticket.get("dispatch"):
        detail["dispatch"] = {"phase": info["phase"], "reason": info["reason"], "blocker": None}
    if execution := ticket.get("execution"):
        detail["execution"] = {
            key: execution[key] for key in ("agentName", "agentType", "modelName", "effort", "skillName", "skillVersion", "skillDigest")
            if key in execution
        }
    if result := ticket.get("result"):
        detail["result"] = {"note": "", "files": result.get("files", []),
                            **{key: result[key] for key in ("counts", "awaitingQA") if key in result}}
    return detail


def ticket_summary(db, tid, *, include_results=False):
    row = db.execute(f"SELECT {SUMMARY} FROM tickets WHERE id=?", (tid,)).fetchone()
    if row is None:
        raise KeyError(tid)
    item = dict(row)
    if qa := requirement_qa.list_states(db, [tid]).get(tid):
        item["requirementQa"] = qa
    acceptance.list_summaries(db, [item], include_results=include_results)
    return item


def accepted_ticket_ids(db, where, args):
    # Keep pagination in SQL, but use the same acceptance calculation as the badge.
    # Candidate evidence alone can be stale or coexist with an unresolved failure.
    join = " AND " if where else " WHERE "
    rows = db.execute(
        f"""SELECT id, {CURRENT_STATUS} status, {RESULT_SUITE} resultSuite,
                   {REQUESTED_SUITE} suite
            FROM tickets{where}{join}{CURRENT_STATUS} IN ('failed','blocked') AND (
                EXISTS (SELECT 1 FROM case_manual_decisions d
                        WHERE d.ticket_id=tickets.id AND d.action='pass')
                OR EXISTS (SELECT 1 FROM ticket_cases c WHERE c.ticket_id=tickets.id
                           AND json_type(c.outcome,'$.manualAcceptance')='object')
                OR EXISTS (SELECT 1 FROM qa_issues i JOIN qa_issue_events e ON e.issue=i.id
                           WHERE i.ticket=tickets.id AND i.state='closed' AND e.action IN ('dismiss','close'))
                OR EXISTS (SELECT 1 FROM case_runs r WHERE r.ticket_id=tickets.id
                           AND r.mode='execute' AND r.created>=tickets.updated
                           AND r.status IN ('passed','failed','blocked')
                           AND NOT EXISTS (SELECT 1 FROM qa_targets g WHERE g.run=r.id))
            )""",
        args,
    )
    accepted = []
    while batch := rows.fetchmany(100):
        items = [dict(row) for row in batch]
        states = requirement_qa.list_states(db, [item["id"] for item in items])
        for item in items:
            item["requirementQa"] = states.get(item["id"])
        acceptance.list_summaries(db, items)
        accepted.extend(item["id"] for item in items if item["acceptance"]["state"] in ("manual", "retested"))
    return accepted


def tickets(store, page, size, search, status, reports, *, product_id=None, version=None,
            include_progress=False, include_acceptance=False, submitter_id=None, draft_principal=None):
    terms, args = [], []
    if submitter_id is not None:
        terms.append("id IN (SELECT ticket_id FROM ticket_submitters WHERE account_id=?)")
        args.append(submitter_id)
    include_accepted = status == "passed"
    exclude_accepted = status in ("failed", "blocked", "smoke_failed", "regression_failed")
    if status and not include_accepted:
        suite, separator, scoped_status = status.partition("_")
        if separator:
            terms.append(RESULT_SUITE + "=?")
            args.append(suite)
            status = scoped_status
        if suite == "smoke" and separator:
            terms.append(f"coalesce({SMOKE_OUTCOME}, {CURRENT_STATUS})=?")
        else:
            terms.append(CURRENT_STATUS + "=?")
        args.append(status)
    if reports:
        terms.append("result IS NOT NULL")
    if product_id is not None:
        terms.append(PRODUCT_ID + "=?")
        args.append(product_id)
    if version is not None:
        terms.append(VERSION + "=?")
        args.append(version)
    if search.strip():
        terms.append(f"""(instr(qa_fold(json_extract(payload,'$.title')),?) OR instr(qa_fold({PROJECT_NAME}),?)
                     OR instr(qa_fold(json_extract(payload,'$.version')),?) OR instr(qa_fold(json_extract(payload,'$.owner')),?)
                     OR instr(qa_fold(printf('QA-%04d',id)),?))""")
        args.extend([search.strip().casefold()] * 5)
    where = " WHERE " + " AND ".join(terms) if terms else ""
    with closing(store.connect()) as db:
        if search.strip():
            db.create_function(
                "qa_fold", 1, lambda text: (text or "").casefold(), deterministic=True
            )
        db.execute("BEGIN")
        drafts = []
        if draft_principal and status in (None, "draft") and not reports and product_id is None and version is None:
            drafts = ticket_drafts.listing(db, draft_principal, search.strip().casefold())
        if status == "draft":
            page = min(page, max(1, (len(drafts) + size - 1) // size))
            return {"items": [], "drafts": drafts[(page - 1) * size:page * size], "total": len(drafts), "page": page}
        if include_accepted or exclude_accepted:
            accepted = accepted_ticket_ids(db, where, args)
            if include_accepted:
                terms.append(f"({CURRENT_STATUS}='passed' OR id IN (SELECT value FROM json_each(?)))")
            else:
                terms.append("id NOT IN (SELECT value FROM json_each(?))")
            args.append(json.dumps(accepted))
            where = " WHERE " + " AND ".join(terms)
        total = db.execute("SELECT count(*) FROM tickets" + where, args).fetchone()[0] + len(drafts)
        page = min(page, max(1, (total + size - 1) // size))
        offset = (page - 1) * size
        draft_page = drafts[offset:offset + size]
        rows = db.execute(
            "SELECT "
            + SUMMARY
            + " FROM tickets"
            + where
            + " ORDER BY id DESC LIMIT ? OFFSET ?",
            [*args, size - len(draft_page), max(0, offset - len(drafts))],
        )
        items = [dict(row) for row in rows]
        if items:
            ids = [item["id"] for item in items]
            states = requirement_qa.list_states(db, ids)
            queue = dispatch.summaries(db) if any(item["status"] in ("running","queued") for item in items) else {}
            for item in items:
                if item["smokeOutcome"] is not None:
                    item["designSupplementStatus"] = smoke_design.status(db, item["id"])
                else:
                    item.pop("smokeOutcome")
                info = queue.get(item["id"])
                if info:
                    item["dispatch"] = info if submitter_id is None else {**info, "blocker": None}
                if item["id"] in states:
                    item["requirementQa"] = states[item["id"]]
        if (include_progress or include_acceptance) and items:
            acceptance.list_summaries(db, items)
        if include_progress and items:
            manage = submitter_id is None
            snapshots = progress.list_snapshots(db, ids, runs=store.directory / "runs", include_internal_notes=manage)
            active_batches = {
                row["ticket_id"] for row in db.execute(
                    """SELECT DISTINCT ticket_id FROM case_runs
                       WHERE status IN ('queued','running') AND ticket_id IN (SELECT value FROM json_each(?))""",
                    (json.dumps(ids),),
                )
            }
            targets = casework.stop_targets(db, ids) if manage else {}
            for item in items:
                if (state := item.get("reviewPreflightState")) and item["id"] not in active_batches:
                    detail = ("用例已评审。开发交付后点击开始测试，通过检查再准备数据并执行。"
                              if state == "awaiting_start" else
                              "两轮用例评审已通过。执行前检查通过后将继续原批次。")
                    item["progress"] = {"stage": review_preflight.LABELS[state],
                                        "detail": detail}
                else:
                    item["progress"] = snapshots[item["id"]]
                resume = execution_resume.options(db, item["id"], store.directory)
                item["resumable"] = bool(resume.get("canResume") and not resume.get("active"))
                if manage:
                    item["queueOnly"] = item["id"] in targets and item["status"] == "queued"
                    item["stopTarget"] = targets.get(item["id"])
        return {"items": items, "total": total, "page": page, **({"drafts": draft_page} if draft_principal else {})}


def submission_options(store):
    """Expose the enabled entries required by the submission form."""
    fields = {
        "projects": (),
        "products": ("projectId",),
        "environments": ("productId", "terminal", "environment"),
        "models": ("code", "engine", "protocol"),
        "agents": ("agentType", "modelId", "skillId", "isDefault"),
    }
    with closing(store.connect()) as db:
        db.execute("BEGIN")
        entries = catalog.entries(db, fields)
        result = {
            group: [
                {name: row[name] for name in ("id", "name", "enabled", *columns)}
                for row in entries[group] if row["enabled"]
            ]
            for group, columns in fields.items()
        }
        result["skills"] = entries["skills"]
        return result


def submission_product(db, product_id):
    if not db.execute(
        """SELECT 1 FROM products p JOIN projects j ON j.id=p.projectId
           WHERE p.id=? AND p.enabled=1 AND j.enabled=1""",
        (product_id,),
    ).fetchone():
        raise KeyError(product_id)


def product_versions(store, product_id, page, size):
    with closing(store.connect()) as db:
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM products WHERE id=?", (product_id,)).fetchone():
            raise KeyError(product_id)
        total = db.execute(
            "SELECT count(*) FROM product_versions WHERE product_id=?", (product_id,)
        ).fetchone()[0]
        page = min(page, max(1, (total + size - 1) // size))
        rows = db.execute(
            f"""WITH linked AS (
                    SELECT {VERSION} name, count(*) count, max(created) latest,
                           CASE WHEN count(*)=1 THEN min(id) END ticketId
                    FROM tickets WHERE {PRODUCT_ID}=? GROUP BY {VERSION}
                )
                SELECT v.id, v.name version, coalesce(l.count,0) count, l.latest, l.ticketId, r.published
                FROM product_versions v LEFT JOIN linked l USING(name)
                LEFT JOIN qa_releases r ON r.version_id=v.id
                WHERE v.product_id=? ORDER BY l.latest IS NULL DESC, l.latest DESC, v.id DESC LIMIT ? OFFSET ?""",
            (product_id, product_id, size, (page - 1) * size),
        )
        return {"items": [dict(row) for row in rows], "total": total, "page": page}


def dashboard(store):
    today = datetime.now(SHANGHAI).date()
    days = {
        (today - timedelta(days=n)).isoformat(): {"submitted": 0, "finished": 0}
        for n in range(13, -1, -1)
    }
    cutoff = int(
        datetime.combine(
            today - timedelta(days=13), datetime.min.time(), SHANGHAI
        ).timestamp()
        * 1000
    )
    with closing(store.connect()) as db:
        db.execute("BEGIN")
        counts = dict(db.execute(f"SELECT {CURRENT_STATUS},count(*) FROM tickets GROUP BY 1"))
        accepted = accepted_ticket_ids(db, "", [])
        for status, count in db.execute(
            f"SELECT {CURRENT_STATUS},count(*) FROM tickets WHERE id IN (SELECT value FROM json_each(?)) GROUP BY 1",
            (json.dumps(accepted),),
        ):
            counts[status] -= count
            counts["passed"] = counts.get("passed", 0) + count
        for field, metric, clause in (
            ("created", "submitted", ""),
            ("updated", "finished", " AND status IN ('passed','failed')"),
        ):
            for day, count in db.execute(
                f"""SELECT date({field}/1000,'unixepoch','+8 hours'),count(*) FROM tickets
                WHERE {field}>=? {clause} GROUP BY 1""",
                (cutoff,),
            ):
                if day in days:
                    days[day][metric] = count
    return {
        "counts": counts | {"all": sum(counts.values())},
        "days": [dict(day=d, **counts) for d, counts in days.items()],
    }
