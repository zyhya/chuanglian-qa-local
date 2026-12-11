"""Render a report view with the platform's bundled Skill template."""
import json
import re
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from .evidence_files import safe_name
from .execution_reports import HTML_LIMIT, KINDS, STATUS_LABELS, batch_doc, count_note, report_conclusion, tally
from .report_images import embed_report_images, image_name, report_image_names
from .skill_library import BUILTIN

_TEMPLATE = "assets/starter-repo/framework/"
_SECTION = r'<section\b[^>]*\bid=["\']{}["\'][^>]*>.*?</section>'


def archive_html(path):
    try:
        if path and path.stat().st_size <= HTML_LIMIT:
            return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        pass
    return ""


def preserve_style(rendered, original):
    # Both supported Skills use these sections. Keep the batch's actual stylesheet
    # and native evidence captions when rendering an updated acceptance view.
    if not all(re.search(_SECTION.format(name), original, re.S) for name in ("overview", "failures")):
        return rendered
    if style := re.search(r"<style\b[^>]*>.*?</style>", original, re.S | re.I):
        rendered = re.sub(r"<style\b[^>]*>.*?</style>", lambda _: style[0], rendered, count=1, flags=re.S | re.I)
    for name in ("comparisons", "gallery"):
        pattern = _SECTION.format(name)
        if section := re.search(pattern, original, re.S):
            rendered = re.sub(pattern, lambda _: section[0], rendered, count=1, flags=re.S)
    return rendered


def artifact(report, name):
    doc = batch_doc(report.folder, name) if report.folder else None
    return doc if isinstance(doc, dict) else {}


def evidence_list(value):
    if isinstance(value, str):
        value = value.splitlines()
    if not isinstance(value, list):
        return []
    return [p for v in value if isinstance(p := v.get("path") if isinstance(v, dict) else v, str)]


def stage_evidence(folder, names):
    # The renderer needs the paths for its gallery and evidence links. Embed bytes
    # from the original, scoped batch only after rendering the portable HTML.
    for name in sorted(n for n in names if n and safe_name(n)):
        path = folder / name
        if any(parent.is_file() for parent in path.parents if parent.is_relative_to(folder)):
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.is_dir():
            path.touch()


def render(title, project, report, rows, *, notes=(), conclusion=None, defects=None):
    original = archive_html(report.paths.get("html"))
    rows = rows or []
    executions = []
    manual_notes = []
    for row in rows:
        case = row["definition"] or {}
        outcome = row["outcome"]
        if resolution := outcome.get("resolution"):
            actual = outcome.get("actual_result")
            result = f"{resolution} · 来源 {outcome['sourceRef']}"
            outcome = outcome | {"actual_result": f"{result}\n{actual}" if actual else result}
        executions.append(outcome | dict(case_id=row["code"], title=case.get("用例标题") or row["code"],
                                         module=case.get("测试模块") or outcome.get("module")))
        if approvals := outcome.get("manual_pass"):
            line = f"{row['code']} · 人工通过 · 原执行结果 {outcome['execution_status']}"
            remarks = [mark["remark"] for mark in approvals if mark.get("remark")]
            manual_notes.append(" · ".join([line, *remarks]))

    summary = artifact(report, "summary.json")
    context = artifact(report, "report_context.json")
    manifest = artifact(report, "execution_manifest.json")
    original_cases = artifact(report, "case_reconciliation.json")
    counts = report.counts or tally(len(executions), executions)
    suite = original_cases.get("suite") or summary.get("suite") or manifest.get("suite")
    recon = dict(counts=counts, cases=executions, suite=suite)
    verdict = conclusion or report_conclusion(counts) or STATUS_LABELS[report.status]
    notes = list(notes) + list(summary.get("report_notes") or [])
    judge = summary.get("deterministic_judge")
    reason = (judge.get("reason") if isinstance(judge, dict) else None) or report.note
    if report.manual_passed:
        reason = report.note
        if report.original_counts:
            notes = ["原始执行统计 · " + count_note(report.original_counts)] + [
                f"原始执行记录 · {note}" for note in notes
            ]
        notes = manual_notes + notes
        # Historical per-phase totals describe automated outcomes before manual decisions.
        summary.pop("regression", None)
    summary.update(project_id=project, run_id=report.run_id, report_title=summary.get("report_title") or title,
                   suite=suite or report.label, status=verdict, report_notes=notes,
                   report_type=summary.get("report_type") or ("selected" if report.ref.startswith("b") else "full"),
                   deterministic_judge=dict(verdict=verdict, reason=reason), case_reconciliation=recon)

    names = set(report_image_names(original))
    comparisons = []
    for comparison in summary.get("comparisons") or []:
        if not isinstance(comparison, dict):
            continue
        reference = image_name(comparison.get("reference"))
        actual = image_name(comparison.get("actual"))
        if reference and actual:
            names.update((reference, actual))
            comparisons.append(dict(name=comparison.get("name") or "原型对照", reference=reference, actual=actual,
                case_ids=comparison.get("case_ids") or [], bug_ids=comparison.get("bug_ids") or [],
                conclusion=comparison.get("conclusion")))
    summary["comparisons"] = comparisons
    bugs = artifact(report, "defects.json").get("bugs", []) if defects is None else defects
    clean_bugs = []
    for bug in bugs if isinstance(bugs, list) else []:
        if not isinstance(bug, dict):
            continue
        evidence = [p for p in evidence_list(bug.get("证据")) if safe_name(p)]
        names.update(image_name(p) for p in evidence)
        clean_bugs.append(bug | {"证据": evidence})
    for execution in executions:
        names.update(p for v in evidence_list(execution.get("evidence")) if (p := image_name(v)))

    with TemporaryDirectory(prefix="qa-skill-report-") as tmp:
        root = Path(tmp)
        renderer = root / "renderer"
        renderer.mkdir()
        # Load only the reviewed assets shipped with the platform. An uploaded
        # workflow package must never run in the HTTP report handler.
        with ZipFile(BUILTIN) as bundle:
            for filename in ("report.py", "report.css"):
                (renderer / filename).write_bytes(bundle.read(_TEMPLATE + filename))
        output = root / "report"
        output.mkdir()
        links = {name: (summary.get("report_links") or {}).get(name, kind)
                 for kind, (name, _) in KINDS.items() if kind != "html" and kind in report.paths}
        if report.manual_passed:
            links["case_reconciliation.json"] = "全量用例对账 JSON"
        for name in links:
            (output / name).touch()
        stage_evidence(output, names)
        for name, document in (("report_context.json", context),
                               ("execution_manifest.json", manifest),
                               ("defects.json", {"bugs": clean_bugs})):
            (output / name).write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
        summary.update(report_links=links, artifacts={"evidence_dir": str(output)})
        write_reports = runpy.run_path(str(renderer / "report.py"))["write_reports"]
        write_reports(output, summary, reconciliation=recon)
        html = preserve_style((output / "report.html").read_text(encoding="utf-8"), original)
    return embed_report_images(html, report.folder) if report.folder else html
