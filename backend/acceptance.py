"""Read-only acceptance for the current list page. Execution results remain immutable."""

import json
from collections import Counter, defaultdict

from . import casework


def _summary(item, original, counts, issues, resolved, cases, regressions, projection=None):
    opened = sum(action == "open" for action in issues.values())
    dismissed = sum(action == "dismiss" for action in issues.values())
    waived = outstanding = 0
    observed = Counter()
    decisions = set()
    for ref, code, status, manual, initial in cases:
        observed[initial or "待执行"] += 1
        actions = resolved.get((ref, code)) if status == "未通过" else None
        resolution = "dismiss" if actions and "dismiss" in actions else "close" if actions else "manual" if manual and status != "已通过" else None
        if status == "已通过" and ref.startswith("b") and initial in ("未通过", "阻塞"):
            resolution = "rerun"
        if projection is not None:
            projection["cases"].append(dict(code=code, ref=ref, executionStatus=status or "待执行",
                status="已通过" if resolution else status or "待执行", resolution=resolution))
        if status == "已通过":
            if ref.startswith("b") and initial in ("未通过", "阻塞"):
                decisions.add("rerun")
            continue
        if manual:
            waived += 1
        # Only the failed observation that led to the issue is covered by closing it.
        if actions:
            decisions.update(actions)
        elif not manual:
            outstanding += 1

    # Older or partial reports can contain more failures than the current case book.
    # A later ordinary execution can replace a verdict, an isolated retest cannot.
    missing = sum(
        max(0, counts.get(key, 0) - observed[status])
        for key, status in (
            ("failed", "未通过"),
            ("blocked", "阻塞"),
            ("pending", "待执行"),
        )
    )
    expected = counts.get("total", 0) if cases or original != "passed" else 0
    outstanding += max(missing, expected - len(cases))
    if projection is not None:
        gap = {key: max(0, counts.get(key, 0) - observed[status]) for key, status in (
            ("failed", "未通过"), ("blocked", "阻塞"), ("pending", "待执行"), ("passed", "已通过"),
        )}
        if cases:
            gap["passed"] = min(gap["passed"], max(0, expected - len(cases) - gap["failed"] - gap["blocked"] - gap["pending"]))
        gap["pending"] += max(0, expected - len(cases) - sum(gap.values()))
        projection["unitemized"] = gap
        projection["regressions"] = []
    for ref, code, status in regressions:
        if projection is not None:
            closed = status == "未通过" and resolved.get((ref, code))
            projection["regressions"].append(dict(code=code, ref=ref, status="已通过" if closed else status or "待执行"))
        if status == "未通过" and (ref, code) in resolved:
            decisions.update(resolved[ref, code])
        elif status != "已通过":
            outstanding += 1

    if opened:
        state = "repair"
    elif item["status"] in ("queued", "running") or item.get("requirementQa"):
        state = "pending"
    elif outstanding or "unknown" in issues.values():
        state = "review"
    elif "dismiss" in decisions:
        state = "manual"
    elif "close" in decisions:
        state = "retested"
    elif waived:
        state = "manual"
    elif original == "passed":
        state = "passed"
    elif "rerun" in decisions:
        state = "retested"
    else:
        state = "review"
    return {
        "state": state,
        "execution": original,
        "defects": len(issues),
        "open": opened,
        "dismissed": dismissed,
        "waived": waived,
        "outstanding": outstanding,
    }


def list_summaries(db, items, *, include_results=False):
    """Use only scoped IDs and scalar projections, never send case or issue content."""
    ids = (json.dumps([item["id"] for item in items]),)
    meta = {
        tid: (status, json.loads(counts) if counts else {}, f"t{attempt}")
        for tid, status, counts, attempt in db.execute(
            """
            SELECT id,status,json_extract(result,'$.counts'),
                   1+(SELECT count(*) FROM ticket_attempts a WHERE a.ticket_id=tickets.id)
            FROM tickets WHERE id IN (SELECT value FROM json_each(?))""",
            ids,
        )
    }
    issues = defaultdict(dict)
    resolved = defaultdict(lambda: defaultdict(set))
    for tid, iid, state, action, at, ref, code, updated in db.execute(
        """
        SELECT i.ticket,i.id,i.state,e.action,e.at,s.ref,s.code,t.updated
        FROM qa_issues i JOIN tickets t ON t.id=i.ticket
        LEFT JOIN qa_issue_events e ON e.id=(SELECT max(id) FROM qa_issue_events WHERE issue=i.id)
        LEFT JOIN qa_issue_sources s ON s.issue=i.id AND s.ticket=i.ticket
        WHERE i.ticket IN (SELECT value FROM json_each(?))""",
        ids,
    ):
        if state != "closed":
            action = "open"
        elif action not in ("dismiss", "close"):
            action = "unknown"
        elif code and (action != "dismiss" or ref != meta[tid][2] or at >= updated):
            resolved[tid][ref, code].add(action)
        issues[tid][iid] = action

    # The same case code may fail again in a different attempt or selected batch.
    batches = {}
    for tid, code, run in db.execute(
        """
        SELECT r.ticket_id,c.value,max(r.id)
        FROM case_runs r JOIN tickets t ON t.id=r.ticket_id, json_each(r.selection) c
        WHERE r.ticket_id IN (SELECT value FROM json_each(?)) AND r.mode='execute'
          AND r.created>=t.updated AND r.status IN ('passed','failed','blocked')
          AND NOT EXISTS (SELECT 1 FROM qa_targets g WHERE g.run=r.id)
        GROUP BY r.ticket_id,c.value""",
        ids,
    ):
        batches[tid, code] = f"b{run}"

    # The mutable case book can still contain previous attempts' waivers. Bind
    # them to observations from this attempt, and identify selected reruns by code.
    frozen = {}
    refs = {tid: ref for tid, (_, _, ref) in meta.items() if ref != "t1"}
    refs.update({tid: meta[tid][2] for tid, _ in batches})
    if refs:
        for tid, code, status in db.execute(
            """
            SELECT a.ticket,json_extract(c.value,'$.code'),json_extract(c.value,'$.outcome.status')
            FROM json_each(?) p JOIN qa_report_cases a ON a.ticket=CAST(p.key AS INTEGER)
              AND a.ref=p.value, json_each(a.rows) c""",
            (json.dumps(refs),),
        ):
            frozen[tid, code] = status

    cases = defaultdict(list)
    smoke = {i["id"] for i in items if (i["resultSuite"] or i["suite"]) == "smoke"}
    required = {
        (tid, code)
        for tid, code in db.execute(
            """
            SELECT t.id,json_extract(s.value,'$.definition.用例编号')
            FROM tickets t, json_each(t.payload,'$.suiteInputs') s
            WHERE t.id IN (SELECT value FROM json_each(?))""",
            ids,
        )
        if code
    }
    for tid, code, status, manual, is_smoke in db.execute(
        """
        SELECT ticket_id,code,json_extract(outcome,'$.status'),
               json_type(outcome,'$.manualAcceptance')='object',
               substr(json_extract(definition,'$.备注'),1,4)='【冒烟】'
        FROM ticket_cases WHERE ticket_id IN (SELECT value FROM json_each(?))""",
        ids,
    ):
        batch = batches.get((tid, code))
        if tid not in smoke or is_smoke or batch or (tid, code) in required:
            if not batch and meta[tid][2] != "t1" and (tid, code) not in frozen:
                status, manual = None, False
            initial = frozen.get((tid, code)) if batch else status
            cases[tid].append((batch or meta[tid][2], code, status, manual, initial))
            required.discard((tid, code))
    for tid, code in required:
        cases[tid].append((meta[tid][2], code, None, False, None))

    for (tid,) in db.execute("""
        SELECT DISTINCT ticket_id FROM case_manual_decisions
        WHERE ticket_id IN (SELECT value FROM json_each(?))
    """, ids):
        approved = casework.manually_verified_cases(db, tid)
        if approved:
            cases[tid] = [(ref, code, status, manual or code in approved, initial)
                          for ref, code, status, manual, initial in cases[tid]]

    # Closing verifies the mandatory originals. Additional regression targets may
    # still have failed or been blocked in the latest retest.
    regressions = defaultdict(list)
    if issues:
        for tid, run, code, status in db.execute(
            """
            WITH latest AS (
                SELECT r.ticket,r.issue,max(r.id) id FROM qa_retests r JOIN tickets t ON r.ticket=t.id
                WHERE r.ticket IN (SELECT value FROM json_each(?)) AND r.created>=t.updated
                GROUP BY r.ticket,r.issue
            ), targets AS (
                SELECT l.ticket,g.run,g.items FROM latest l JOIN qa_targets g ON g.retest=l.id
            ), results AS MATERIALIZED (
                SELECT g.run,json_extract(o.value,'$.case_id') code,json_extract(o.value,'$.status') status
                FROM targets g JOIN case_runs r ON r.id=g.run, json_each(r.outcomes) o
            )
            SELECT g.ticket,g.run,json_extract(x.value,'$.code'),o.status
            FROM targets g JOIN json_each(g.items) x LEFT JOIN results o
              ON o.run=g.run AND o.code=json_extract(x.value,'$.code')
            WHERE EXISTS (SELECT 1 FROM json_each(x.value,'$.sources') s
                          WHERE json_extract(s.value,'$.kind')!='original')""",
            ids,
        ):
            regressions[tid].append((f"b{run}", code, status))

    for item in items:
        tid = item["id"]
        original, counts, _ = meta[tid]
        projection = {"cases": []} if include_results else None
        item["acceptance"] = _summary(
            item,
            original,
            counts,
            issues[tid],
            resolved[tid],
            cases[tid],
            regressions[tid],
            projection,
        )
        if projection is not None:
            item["overall"] = projection
