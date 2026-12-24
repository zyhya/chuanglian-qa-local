"""Serve only evidence named by this ticket's defect or its frozen failed cases."""

import json
import re
from pathlib import Path, PurePosixPath

from . import casefiles, execution_reports, quality, retests
from .evidence_files import IMAGES, batch_reader, image_mime, safe_name

MAX_BYTES = 16 * 1024 * 1024
TYPES = {
    **IMAGES,
    ".json": "application/json",
    ".txt": "text/plain",
    ".log": "text/plain",
}

EVIDENCE_PATH = re.compile(
    r"(?:^|[\s\u3000：:，,、；;（(\[`])"
    r"((?:\./)?(?:evidence|reference|缺陷截图)/"
    r"[^\s\u3000：:，,、；;。\"'<>（）()\[\]`]+)"
)


def batch_number(db, tid, ref):
    if not ref or not re.fullmatch(r"[tb][1-9]\d{0,17}", ref):
        return None
    if ref.startswith("b"):
        return int(ref[1:])
    return 0 if ref == quality.primary_ref(db, tid) else -int(ref[1:])


def paths(value):
    for part in value if isinstance(value, list) else [value]:
        if isinstance(part, dict):
            part = part.get("path")
        if not isinstance(part, str):
            continue
        for line in part.splitlines():
            candidates = [line.strip(), *EVIDENCE_PATH.findall(line)]
            for candidate in dict.fromkeys(candidates):
                name = candidate.replace("\\", "/").removeprefix("./")
                path = PurePosixPath(name)
                if safe_name(name) and path.suffix.lower() in TYPES:
                    yield name


def manifest(db, tid, iid):
    issue = retests.issue_row(db, tid, iid)
    files = {}

    def add(ref, value):
        for name in paths(value):
            path = PurePosixPath(name)
            key = quality.digest([tid, iid, ref, name])[:32]
            files[key] = dict(
                key=key,
                ref=ref,
                path=name,
                name=path.name,
                image=path.suffix.lower() in IMAGES,
            )

    # The editable evidence notes are not a filesystem allowlist.
    ref = issue["origin_ref"]
    if issue["number"] and ref:
        row = db.execute(
            "SELECT record FROM ticket_defects WHERE ticket_id=? AND batch=? AND code=?",
            (tid, batch_number(db, tid, ref), issue["number"]),
        ).fetchone()
        if row:
            add(ref, json.loads(row["record"]).get("证据"))
    for source in db.execute(
        "SELECT ref,json_extract(snapshot,'$.outcome.evidence') AS raw,json_type(snapshot,'$.outcome.evidence') AS kind FROM qa_issue_sources WHERE issue=? AND ticket=? ORDER BY rowid",
        (iid, tid),
    ):
        value = source["raw"]
        add(
            source["ref"],
            json.loads(value) if source["kind"] in ("array", "object") else value,
        )
    for attachment in db.execute(
        "SELECT path,name FROM qa_issue_evidence WHERE issue=? AND ticket=? ORDER BY rowid",
        (iid, tid),
    ):
        add(ref, attachment["path"])
        for file in files.values():
            if file["path"] == attachment["path"]:
                file["name"] = attachment["name"]
    return files


def locations(store, db, tid, ref):
    report = execution_reports.get(store, db, tid, ref)
    folder = report.folder if report else None
    archive = report.paths.get("zip") if report else None
    if not archive:
        row = db.execute(
            "SELECT path FROM case_assets WHERE ticket_id=? AND batch=? AND kind='evidence'",
            (tid, batch_number(db, tid, ref)),
        ).fetchone()
        if row:
            archive = casefiles.ticket_file(store.directory, tid, row[0])
    if not folder and archive:
        folder = archive.parent
    roots = []
    if folder or archive:
        roots.append((folder, archive))
    for extra in workspace_folders(store, db, tid, ref):
        if all(existing != extra for existing, _ in roots):
            roots.append((extra, None))
    return roots


def workspace_root(store, db, tid, ref):
    row = db.execute(
        "SELECT directory FROM execution_workspaces WHERE ticket=? AND ref=?", (tid, ref)
    ).fetchone()
    directory = row["directory"] if row else ""
    if not re.fullmatch(rf"qa-{tid}-[0-9a-f]{{8}}", directory or ""):
        return None
    runs = (store.directory / "runs").resolve()
    job_root = runs / directory
    try:
        if job_root.is_symlink() or not job_root.is_dir() or job_root.resolve() != job_root:
            return None
        if not job_root.is_relative_to(runs):
            return None
        return job_root
    except (OSError, RuntimeError):
        return None


def safe_child_folder(parent, name):
    try:
        if parent.is_symlink() or not parent.is_dir():
            return None
        parent_resolved = parent.resolve()
        candidate = parent / name
        if candidate.is_symlink() or not candidate.is_dir():
            return None
        resolved = candidate.resolve()
        if resolved.parent != parent_resolved:
            return None
        return resolved
    except (OSError, RuntimeError):
        return None


def workspace_folders(store, db, tid, ref):
    """Bounded evidence roots inside the one execution workspace for this ticket/ref."""
    job_root = workspace_root(store, db, tid, ref)
    if not job_root:
        return []
    folders = []
    reports = safe_child_folder(job_root, "reports")
    report_root = safe_child_folder(reports, f"qa-{tid}") if reports else None
    match = re.fullmatch(r"b([1-9]\d{0,17})", ref or "")
    if report_root and match:
        selected = safe_child_folder(report_root, f"qa-{tid}-selection-{match.group(1)}")
        if selected:
            folders.append(selected)
    elif report_root:
        try:
            children = [path for path in report_root.iterdir() if not path.is_symlink() and path.is_dir()]
            for child in sorted(children, key=lambda path: path.name, reverse=True):
                if safe_child_folder(report_root, child.name):
                    resolved = child.resolve()
                    if resolved not in folders:
                        folders.append(resolved)
        except (OSError, RuntimeError):
            pass
    projects = safe_child_folder(job_root, "projects")
    project = safe_child_folder(projects, f"qa-{tid}") if projects else None
    artifacts = safe_child_folder(project, "artifacts") if project else None
    if artifacts and artifacts not in folders:
        folders.append(artifacts)
    return folders


def load(store, tid, iid, key):
    with quality.transaction(store) as db:
        entry = manifest(db, tid, iid)[key]
        stored = db.execute(
            "SELECT media_type,data FROM qa_issue_evidence WHERE ticket=? AND issue=? AND path=?",
            (tid, iid, entry["path"]),
        ).fetchone()
        if stored:
            return entry, bytes(stored["data"]), stored["media_type"]
        roots = locations(store, db, tid, entry["ref"])
    for folder, archive in roots:
        with batch_reader(folder, archive) as read:
            data = read(entry["path"], MAX_BYTES)
        if data is None:
            continue
        if not data or len(data) > MAX_BYTES:
            raise KeyError(key)
        mime = TYPES[Path(entry["name"]).suffix.lower()]
        if entry["image"] and not (mime := image_mime(data)):
            raise KeyError(key)
        return entry, data, mime
    raise KeyError(key)
