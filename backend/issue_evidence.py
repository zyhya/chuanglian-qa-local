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
    if not folder:
        folder = selected_workspace_folder(store, db, tid, ref)
    return folder, archive


def selected_workspace_folder(store, db, tid, ref):
    """Resolve selected-batch evidence when no HTML report or ZIP was produced."""
    match = re.fullmatch(r"b([1-9]\d{0,17})", ref or "")
    if not match:
        return None
    row = db.execute(
        "SELECT directory FROM execution_workspaces WHERE ticket=? AND ref=?", (tid, ref)
    ).fetchone()
    directory = row["directory"] if row else ""
    if not re.fullmatch(rf"qa-{tid}-[0-9a-f]{{8}}", directory or ""):
        return None
    runs = (store.directory / "runs").resolve()
    job_root = runs / directory
    parent = job_root / "reports" / f"qa-{tid}"
    folder = parent / f"qa-{tid}-selection-{match.group(1)}"
    try:
        if job_root.is_symlink() or folder.is_symlink() or not folder.is_dir():
            return None
        resolved = folder.resolve()
        if resolved.parent != parent.resolve() or not resolved.is_relative_to(runs):
            return None
        return resolved
    except (OSError, RuntimeError):
        return None


def load(store, tid, iid, key):
    with quality.transaction(store) as db:
        entry = manifest(db, tid, iid)[key]
        stored = db.execute(
            "SELECT media_type,data FROM qa_issue_evidence WHERE ticket=? AND issue=? AND path=?",
            (tid, iid, entry["path"]),
        ).fetchone()
        if stored:
            return entry, bytes(stored["data"]), stored["media_type"]
        location = locations(store, db, tid, entry["ref"])
    with batch_reader(*location) as read:
        data = read(entry["path"], MAX_BYTES)
    if not data or len(data) > MAX_BYTES:
        raise KeyError(key)
    mime = TYPES[Path(entry["name"]).suffix.lower()]
    if entry["image"] and not (mime := image_mime(data)):
        raise KeyError(key)
    return entry, data, mime
