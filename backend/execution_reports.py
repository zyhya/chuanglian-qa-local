"""Resolve each report to the immutable attempt or selected run that produced it."""

import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from .casefiles import data_outcomes, local_file, read_doc, ticket_file, scoped_results
from .report_images import HTML_LIMIT as HTML_LIMIT
from .report_images import embed_report_images

KINDS = {
    "html": ("report.html", "text/html"),
    "json": ("case_reconciliation.json", "application/json"),
    "xlsx": (
        "test_cases.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ),
    "zip": ("evidence.zip", "application/zip"),
}
VALID = {"已通过": "passed", "未通过": "failed", "阻塞": "blocked", "待执行": "pending"}


ACTIVE = ("queued", "running")
SUITE_LABELS = {"smoke": "冒烟", "regression": "完整回归"}
STATUS_LABELS = {"passed": "已通过", "failed": "未通过", "blocked": "已阻塞"}


def batch_doc(batch, name):
    try:
        return read_doc(batch, batch / name)
    except (ValueError, OSError, RecursionError):
        return None


def checked_counts(manifest, execution, reconciliation):
    rows = reconciliation.get("cases")
    if not isinstance(rows, list) or not rows:
        return None
    try:
        plan = [item["case_id"] for item in manifest["cases"]]
        measured = {item["case_id"]: item["status"] for item in execution["cases"]}
        compared = {item["case_id"]: item["status"] for item in rows}
        if (
            len(set(plan)) != len(plan)
            or len(rows) != len(plan)
            or len(execution["cases"]) != len(plan)
            or set(plan) != set(compared)
            or compared != measured
        ):
            return None
        counts = dict(total=len(plan), passed=0, failed=0, blocked=0, pending=0)
        for state in compared.values():
            counts[VALID[state]] += 1
        return counts if counts == reconciliation["counts"] else None
    except (KeyError, TypeError):
        return None


def verified_without_junit(root, manifest, execution):
    if any(case.get("executor") not in ("pytest", "playwright", "codex-computer-use", "zcode-browser")
           for case in manifest["cases"]):
        return False
    automated = {case["case_id"] for case in manifest["cases"]
                 if case.get("executor") in ("pytest", "playwright")}
    if not automated:
        return False
    statuses = {row["case_id"]: row["status"] for row in execution["cases"]}
    if any(statuses[code] not in ("阻塞", "待执行") for code in automated):
        return False
    # No pytest result is claimed. Other cases still need independently verified evidence.
    try:
        return bool(scoped_results(root, manifest))
    except (KeyError, TypeError, ValueError, OSError, RecursionError):
        return False


def verified_batches(root: Path, project: str, name: str | None = None):
    root = root.resolve()
    folder = root / "reports" / project
    if not folder.is_dir() or not folder.resolve().is_relative_to(root):
        return []
    choices = []
    directories = [folder / name] if name is not None else sorted(
        folder.iterdir(),
        key=lambda p: p.stat().st_mtime if not p.is_symlink() else 0,
        reverse=True,
    )
    for batch in directories:
        if batch.is_symlink() or not batch.is_dir() or batch.resolve().parent != folder.resolve():
            continue
        manifest, execution, summary, recon = [
            batch_doc(batch, n)
            for n in (
                "execution_manifest.json",
                "execution_result.json",
                "summary.json",
                "case_reconciliation.json",
            )
        ]
        if not all(isinstance(v, dict) for v in (manifest, execution, summary, recon)):
            continue
        if any(
            doc.get("project_id") != project or doc.get("run_id") != batch.name
            for doc in (manifest, summary)
        ):
            continue
        if any(
            doc.get("run_id", batch.name) != batch.name
            or doc.get("project_id", project) != project
            for doc in (execution, recon)
        ):
            continue
        if summary.get("suite") != manifest.get("suite") or manifest.get(
            "suite"
        ) not in ("smoke", "regression"):
            continue
        counts = checked_counts(manifest, execution, recon)
        if not counts or (
            manifest.get("executor") in ("pytest", "mixed")
            and not local_file(batch, batch / "junit.xml")
            and not verified_without_junit(root, manifest, execution)
        ):
            continue
        submission = batch_doc(root, "submission.json") or {}
        if submission.get("kind") == "stress":
            if not submission.get("stress") or not scoped_results(root, manifest):
                continue
        elif (submission.get("execution") or {}).get("pageDriver") == "playwright":
            # Use the frozen definitions to distinguish API checks from browser cases.
            definitions = batch_doc(root, "qa-approved-cases.json")
            if not isinstance(definitions, list):
                source = batch_doc(root / "projects" / project / "cases", "test_cases.json") or {}
                definitions = source.get("cases", []) if isinstance(source, dict) else source
            api_cases = {c.get("用例编号") for c in definitions if isinstance(c,dict)
                         and (c.get("case_type") == "api" or c.get("请求数据"))}
            if any(c.get("executor") != ("pytest" if submission.get("kind") == "api" or c["case_id"] in api_cases
                                          else "playwright") for c in manifest["cases"]):
                continue
            if not scoped_results(root, manifest):
                continue
        rows = data_outcomes(root, manifest, execution["cases"])
        adjusted = any(row["status"] != saved["status"] for row, saved in zip(rows, execution["cases"]))
        if adjusted:
            counts = tally(len(rows), rows)
        files = {}
        for kind, (name, _) in KINDS.items():
            if adjusted:
                break  # Preserve the original files on disk, serve the reconciled platform result.
            if kind == "html" and submission.get("platformReportPolicy") and not scope_complete(counts):
                continue
            candidate = (
                root / "projects" / project / "artifacts" / name
                if kind == "xlsx"
                else batch / name
            )
            if f := local_file(root if kind == "xlsx" else batch, candidate):
                files[kind] = f
        choices.append(
            dict(
                batch=batch.name,
                parent=manifest.get("parent_run_id"),
                finished=batch.stat().st_mtime_ns // 1_000_000,
                suite=manifest["suite"],
                counts=counts,
                files=files,
                rows=rows,
                data_adjusted=adjusted,
            )
        )
    return choices


def tally(total, outcomes):
    counts = dict(total=total, passed=0, failed=0, blocked=0)
    for outcome in outcomes:
        key = VALID.get(outcome.get("status"))
        if key and key != "pending":
            counts[key] += 1
    counts["pending"] = total - counts["passed"] - counts["failed"] - counts["blocked"]
    return counts


def count_note(c):
    return f"通过 {c['passed']}，未通过 {c['failed']}，阻塞 {c['blocked']}，待执行 {c['pending']}。"


def scope_complete(counts):
    return bool(counts and counts.get("total", 0) > 0 and not counts.get("blocked") and not counts.get("pending")
                and counts.get("passed", 0) + counts.get("failed", 0) == counts["total"])


@dataclass
class BatchReport:
    ref: str
    label: str
    status: str
    finished: int
    note: str
    counts: dict | None
    run_id: str | None
    paths: dict = field(repr=False)
    folder: Path | None = field(default=None, repr=False)
    manual_passed: int = 0
    original_counts: dict | None = None

    def has_report(self):
        return "html" in self.paths or (not self.ref.startswith("b") and scope_complete(self.original_counts or self.counts))

    def summary(self):
        files = ["html", *(k for k in self.paths if k != "html")] if self.has_report() else []
        summary = dict(ref=self.ref, label=self.label, status=self.status,
                       finished=self.finished, note=self.note, counts=self.counts,
                       runId=self.run_id, files=files)
        if self.manual_passed:
            summary.update(manualPassed=self.manual_passed, originalCounts=self.original_counts)
            if files and "json" not in files:
                summary["files"].append("json")
        return summary


def attempt_rows(db, tid, ref):
    ticket = db.execute("SELECT status,updated,result,files FROM tickets WHERE id=?", (tid,)).fetchone()
    if not ticket:
        raise KeyError(tid)
    archived = db.execute(
        "SELECT attempt,status,finished,result,files FROM ticket_attempts WHERE ticket_id=? ORDER BY attempt DESC",
        (tid,),
    ).fetchall()
    current = archived[0]["attempt"] + 1 if archived else 1
    if ticket["status"] not in ACTIVE and (ref is None or ref == current):
        yield current, ticket["updated"], ticket
    for row in archived:
        if ref is None or ref == row["attempt"]:
            yield row["attempt"], row["finished"], row


def primary_reports(store, db, tid, attempt=None, *, sibling=None, discover=True):
    project = f"qa-{tid}"
    for number, finished, row in attempt_rows(db, tid, attempt):
        saved = json.loads(row["result"] or "{}")
        files = json.loads(row["files"])
        paths = {
            kind: path for kind in KINDS
            if (path := ticket_file(store.directory, tid, files.get(kind)))
        }
        if not paths and not saved.get("counts"):
            continue
        anchor = paths.get("json") or paths.get("html") or paths.get("zip")
        folder = anchor.parent if anchor else None
        job_root = folder.parent.parent.parent if folder else None
        # Discover siblings only inside the job referenced by the archived result.
        verified_folder = bool(
            job_root and folder.parent == job_root / "reports" / project
            and job_root.parent == store.directory / "runs"
        )
        run_id = saved.get("runId") or (folder.name if verified_folder else None)
        label = f"第 {number} 次提测"
        if sibling is None:
            manifest = batch_doc(folder, "execution_manifest.json") if verified_folder else None
            suite = manifest.get("suite") if isinstance(manifest, dict) else None
            current_label = f"{label} · {SUITE_LABELS[suite]}" if isinstance(suite, str) and suite in SUITE_LABELS else label
            yield BatchReport(f"t{number}", current_label, row["status"], finished, saved.get("note", ""),
                              saved.get("counts"), run_id, paths, folder)
        if not discover or not verified_folder or folder.name != run_id:
            continue
        for batch in verified_batches(job_root, project, sibling):
            name = batch["batch"]
            if name == run_id:
                continue
            counts = batch["counts"]
            status = "failed" if counts["failed"] else "passed" if counts["passed"] == counts["total"] else "blocked"
            files = {k: v for k, v in batch["files"].items() if k != "xlsx"}
            yield BatchReport(f"r{number}:{name}", f"{label} · {SUITE_LABELS[batch['suite']]}",
                              status, min(finished, batch["finished"]), count_note(counts), counts,
                              name, files, folder.parent / name)


def selected_reports(store, db, tid, batch=None):
    for row in db.execute(
        """SELECT r.id,r.status,r.updated,r.note,r.selection,r.outcomes
           FROM case_runs r WHERE r.ticket_id=? AND r.mode='execute'
           AND r.status NOT IN ('queued','running') AND (? IS NULL OR r.id=?)""",
        (tid, batch, batch),
    ):
        bid = row["id"]
        run_id = f"qa-{tid}-selection-{bid}"
        assets = dict(db.execute(
            "SELECT kind,path FROM case_assets WHERE ticket_id=? AND batch=?",
            (tid, bid),
        ).fetchall())
        paths = {}
        folder = None
        for kind, key in (("html", "html"), ("zip", "evidence")):
            if path := ticket_file(store.directory, tid, assets.get(key)):
                if path.parent.name == run_id:
                    paths[kind] = path
                    folder = path.parent
        if folder:
            for kind, (name, _) in KINDS.items():
                if kind not in paths and (path := local_file(folder, folder / name)):
                    paths[kind] = path
        counts = tally(len(json.loads(row["selection"])), json.loads(row["outcomes"]))
        number = db.execute("SELECT count(*) FROM case_runs WHERE ticket_id=? AND id<=?", (tid, bid)).fetchone()[0]
        yield BatchReport(f"b{bid}", f"第 {number} 批 · 执行用例", row["status"], row["updated"],
                          row["note"], counts, run_id, paths, folder)


def index(store, db, tid):
    items = [*primary_reports(store, db, tid), *selected_reports(store, db, tid)]
    return sorted(items, key=lambda item: item.finished, reverse=True)


def get(store, db, tid, ref):
    if m := re.fullmatch(r"([bt])([1-9][0-9]{0,17})", ref):
        kind, number = m[1], int(m[2])
        choices = (selected_reports(store, db, tid, number) if kind == "b"
                   else primary_reports(store, db, tid, number, discover=False))
        return next(choices, None)
    if m := re.fullmatch(r"r([1-9][0-9]{0,17}):([^/]{1,255})", ref):
        return next(primary_reports(store, db, tid, int(m[1]), sibling=m[2]), None)
    return None


def report_view(store, db, tid, batch, rows=None):
    """Project recorded manual decisions into the formal report without changing execution evidence."""
    from . import casework, quality

    if not batch.counts or batch.counts["passed"] == batch.counts["total"]:
        return batch, rows
    if rows is None:
        try:
            rows = quality.report(store, db, tid, batch.ref)["cases"]
        except (ValueError, OSError, TypeError, KeyError):
            return batch, None
    marks = casework.report_manual_passes(db, tid, batch, rows)
    if not marks:
        return batch, rows

    counts = batch.counts.copy()
    projected = []
    manual = 0
    counted = set()
    for row in rows:
        outcome = row["outcome"]
        status = outcome.get("status")
        key = VALID.get(status)
        approvals = marks.get(row["code"])
        if approvals and key in ("failed", "blocked", "pending") and counts[key] > 0 and row["code"] not in counted:
            counted.add(row["code"])
            counts[key] -= 1
            counts["passed"] += 1
            manual += 1
            row = row | {"outcome": outcome | {"status": "已通过", "execution_status": status, "manual_pass": approvals}}
        projected.append(row)
    if not manual:
        return batch, rows
    status = "failed" if counts["failed"] else "passed" if counts["passed"] == counts["total"] else "blocked"
    note = count_note(counts) + f" 其中人工通过 {manual} 条。"
    return replace(batch, status=status, counts=counts, note=note, manual_passed=manual,
                   original_counts=batch.counts), projected


_UNUSED_AI_JUDGE = r"(?:NOT_EVALUATED|未运行|未评估|未使用|未配置|—)"
_LEGACY_JUDGE_CARD = re.compile(
    r"""<div class=(?:"card"|'card'|card)>\s*<div class=(?:"label"|'label'|label)>\s*AI Judge\s*</div>\s*"""
    r"""<div class=(?:"value judge"|'value judge')>\s*""" + _UNUSED_AI_JUDGE + r"\s*</div>\s*</div>",
    re.IGNORECASE,
)
_LEGACY_JUDGE_METADATA = re.compile(
    r"<dt>\s*AI Judge\s*</dt>\s*<dd>\s*" + _UNUSED_AI_JUDGE + r"\s*</dd>", re.IGNORECASE,
)
_LEGACY_CONCLUSION = re.compile(
    r"""(<div class=(?:"label"|'label'|label)>\s*执行结论\s*</div>\s*<h3>)\s*NOT_EVALUATED\s*(</h3>)""",
    re.IGNORECASE,
)


def report_conclusion(counts):
    if not isinstance(counts, dict):
        return None
    for key, label in (("failed", "未通过"), ("blocked", "阻塞"), ("pending", "待执行")):
        value = counts.get(key)
        if isinstance(value, int) and value > 0:
            return label
    total = counts.get("total")
    if isinstance(total, int) and total > 0 and counts.get("passed") == total:
        return "已通过"
    return None


def hide_unused_judge(source, counts):
    source, removed = _LEGACY_JUDGE_CARD.subn("", source, count=1)
    source = _LEGACY_JUDGE_METADATA.sub("", source, count=1)
    if removed:
        # The old template reserved a sixth column for the optional card.
        source = source.replace("repeat(6,minmax(0,1fr))", "repeat(5,minmax(0,1fr))", 1)
    if label := report_conclusion(counts):
        source = _LEGACY_CONCLUSION.sub(lambda match: match[1] + label + match[2], source, count=1)
    return source


def report_html(path, *, folder=None, counts=None):
    """Keep native report layout and make both previews and downloads portable."""
    source = path.read_text(encoding="utf-8")
    if counts is None and "NOT_EVALUATED" in source:
        recon = batch_doc(path.parent, "case_reconciliation.json")
        if isinstance(recon, dict):
            counts = recon.get("counts")
    display = hide_unused_judge(source, counts)
    return embed_report_images(display, folder or path.parent)
