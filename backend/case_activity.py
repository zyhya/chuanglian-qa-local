"""Observe individual cases in the current attempt without executing business actions."""

import json
import os
import re
from contextlib import closing
from pathlib import Path

from . import casefiles

WAITING = "等待单条回传"
STARTED = "执行中"
EVIDENCE = "已采集证据，待回传"
PROVISIONAL = {WAITING, STARTED, EVIDENCE}


def completed(rows):
    return {
        r["case_id"]: {key: value for key, value in r.items() if key != "live"}
        for r in rows
        if (
            r["status"] in ("已通过", "未通过")
            and r.get("evidence")
            and r.get("actual_result")
        )
        or (r["status"] == "阻塞" and r.get("reason"))
    }


def finish_primary(db, ticket_id, lease):
    record = db.execute(
        "DELETE FROM primary_case_activity WHERE ticket_id=? AND lease=? RETURNING outcomes",
        (ticket_id, lease),
    ).fetchone()
    return list(completed(json.loads(record[0])).values()) if record else []


def document(batch, name):
    try:
        value = casefiles.read_doc(batch, batch / name)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def observe_batch(root, manifest):
    project, run = manifest["project_id"], manifest["run_id"]
    location = root / "reports" / project / run
    if not location.is_dir() or not location.resolve().is_relative_to(root.resolve()):
        return {}
    ids = [row["case_id"] for row in manifest["cases"]]
    if not ids:
        return {}
    states = {code: {"case_id": code, "status": WAITING} for code in ids}
    evidence = location / "evidence"
    if evidence.is_dir() and not evidence.is_symlink():
        # Some older workers attach case-prefixed files before writing a result.
        pattern = re.compile(
            r"^("
            + "|".join(map(re.escape, sorted(ids, key=len, reverse=True)))
            + r")(?=$|[-_. ])"
        )
        for folder, dirs, files in os.walk(evidence):
            dirs[:] = [d for d in dirs if not (Path(folder) / d).is_symlink()]
            for filename in files:
                path = Path(folder) / filename
                match = pattern.match(
                    path.relative_to(evidence).parts[0]
                ) or pattern.match(filename)
                if (
                    match
                    and not path.is_symlink()
                    and path.is_file()
                    and path.stat().st_size
                ):
                    states[match[1]]["status"] = EVIDENCE
    started = document(location, "case_progress.json")
    if (
        started.get("project_id") == project
        and started.get("run_id") == run
        and isinstance(started.get("started"), list)
    ):
        for code in started["started"]:
            if isinstance(code, str) and code in states:
                states[code]["status"] = STARTED
    try:
        partial = casefiles.scoped_results(root, manifest, partial=True, verify_data=False)
    except (OSError, ValueError, SyntaxError, KeyError, TypeError, RecursionError):
        partial = None
    for row in (partial or {}).get("rows", []):
        if row["status"] != "待执行":
            states[row["case_id"]] = row
    return states


def observe(root, project, suite, selection=None, *, exclude_run=None):
    if selection is not None:
        return observe_batch(root, selection)
    reports = root / "reports" / project
    if not reports.is_dir() or not reports.resolve().is_relative_to(root.resolve()):
        return {}
    phases = []
    for folder in reports.iterdir():
        if folder.name == exclude_run or folder.is_symlink() or not folder.is_dir():
            continue
        manifest = document(folder, "execution_manifest.json")
        if (
            manifest.get("project_id") != project
            or manifest.get("run_id") != folder.name
            or manifest.get("suite")
            not in ({"smoke"} if suite == "smoke" else {"smoke", "regression"})
        ):
            continue
        rows = manifest.get("cases")
        if not isinstance(rows, list) or not all(
            isinstance(row, dict)
            and isinstance(row.get("case_id"), str)
            and row.get("executor") in ("pytest", "playwright", "codex-computer-use", "zcode-browser")
            for row in rows
        ):
            continue
        phases.append((manifest["suite"] == "regression", folder.name, manifest))
    states = {}
    for _, __, manifest in sorted(phases):
        for code, row in observe_batch(root, manifest).items():
            states[code] = row | {"phase": manifest["run_id"]}
    return states


def sync(store, ticket_id, lease, batch, observed, *, from_manifest=False):
    """Update only the owning lease. Partial writes cannot erase an observed result."""
    if not observed:
        return
    with closing(store.connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        planned_count = None
        previous_plan = None
        if batch:
            run = db.execute(
                """SELECT outcomes,selection FROM case_runs WHERE id=? AND ticket_id=?
                           AND lease=? AND mode='execute' AND status='running'""",
                (batch, ticket_id, lease),
            ).fetchone()
            if not run:
                return
            allowed = set(json.loads(run["selection"]))
            previous = run["outcomes"]
        else:
            if not db.execute(
                "SELECT 1 FROM tickets WHERE id=? AND lease=? AND status='running'",
                (ticket_id, lease),
            ).fetchone():
                return
            record = db.execute(
                "SELECT outcomes,planned_count FROM primary_case_activity WHERE ticket_id=? AND lease=?",
                (ticket_id, lease),
            ).fetchone()
            previous = record["outcomes"] if record else "[]"
            previous_plan = record["planned_count"] if record else None
            planned_count = len(observed) if from_manifest else previous_plan
            allowed = set(observed)
        saved = {row["case_id"]: row for row in json.loads(previous)}
        for code, row in observed.items():
            if code not in allowed:
                continue
            old = saved.get(code)
            if (
                old
                and old.get("phase") == row.get("phase")
                and row["status"] in PROVISIONAL
            ):
                if (
                    old["status"] not in PROVISIONAL
                    or row["status"] == WAITING
                    or old["status"] == STARTED
                ):
                    continue
            saved[code] = row | {"live": True}
        value = json.dumps(
            list(saved.values()), ensure_ascii=False, separators=(",", ":")
        )
        if value != previous or planned_count != previous_plan:
            if batch:
                db.execute(
                    "UPDATE case_runs SET outcomes=? WHERE id=? AND lease=?",
                    (value, batch, lease),
                )
            else:
                db.execute(
                    """INSERT OR REPLACE INTO primary_case_activity
                       (ticket_id,lease,outcomes,planned_count) VALUES (?,?,?,?)""",
                    (ticket_id, lease, value, planned_count),
                )
        db.commit()
