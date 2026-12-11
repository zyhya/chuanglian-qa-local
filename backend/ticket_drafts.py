"""Private submission drafts and their attachments, isolated from execution."""

import json
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from . import quality
from .materials import FILE_COUNT, TOTAL_LIMIT, IncomingFile


class DraftModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


Identifier = Annotated[int, Field(gt=0, lt=2**63)]
AttachmentIds = Annotated[list[UUID], Field(max_length=FILE_COUNT)]


class Attachment(DraftModel):
    id: UUID
    name: Annotated[str, Field(max_length=220)]
    size: Annotated[int, Field(gt=0, le=10 * 1024 * 1024)]
    role: Literal["requirement", "api"]


class AuthChoice(DraftModel):
    type: Literal["none", "bearer", "header", "cookie", "basic"]
    header: Annotated[str, Field(max_length=100)] = ""


class StressDraft(DraftModel):
    concurrency: int | Literal[""] | None = None
    requests: int | Literal[""] | None = None


class DraftFields(DraftModel):
    title: Annotated[str, Field(max_length=100)] = ""
    project: Annotated[str, Field(max_length=64)] = ""
    projectId: Identifier | None = None
    productId: Identifier | None = None
    agentId: Identifier | None = None
    submitterId: Identifier | None = None
    environmentIds: Annotated[list[Identifier], Field(max_length=30)] = []
    suiteIds: Annotated[list[Identifier], Field(max_length=100)] = []
    version: Annotated[str, Field(max_length=80)] = ""
    owner: Annotated[str, Field(max_length=64)] = ""
    scope: Annotated[str, Field(max_length=6000)] = ""
    regressionScope: Annotated[str, Field(max_length=6000)] = ""
    suite: Literal["regression", "smoke"] = "regression"
    kind: Literal["", "ui", "api", "stress"] = ""
    stress: StressDraft | None = None
    prototypeUrl: Annotated[str, Field(max_length=2000)] = ""
    gitRepo: Annotated[str, Field(max_length=2000)] = ""
    gitRef: Annotated[str, Field(max_length=200)] = ""
    apiDocUrl: Annotated[str, Field(max_length=2000)] = ""
    apiAuth: AuthChoice | None = None
    attachments: Annotated[list[Attachment], Field(max_length=FILE_COUNT)] = []


class SaveDraft(DraftModel):
    revision: Annotated[int, Field(gt=0)] | None = None
    fields: DraftFields
    step: Literal[0, 1, 2] = 0
    attachmentProjectId: Identifier | None = None
    fileIds: AttachmentIds = []


class DraftSubmission(DraftModel):
    id: UUID
    revision: Annotated[int, Field(gt=0)]
    fileIds: AttachmentIds = []


class DraftChanged(ValueError):
    pass


def principal(user):
    return "admin" if user["role"] == "superadmin" else f"member:{user['id']}"


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS ticket_drafts (
            id TEXT PRIMARY KEY, principal TEXT NOT NULL, revision INTEGER NOT NULL,
            payload TEXT NOT NULL, saved INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ticket_drafts_owner ON ticket_drafts(principal, saved DESC, id);
        CREATE TABLE IF NOT EXISTS ticket_draft_files (
            id TEXT PRIMARY KEY, draft TEXT NOT NULL REFERENCES ticket_drafts(id) ON DELETE CASCADE,
            name TEXT NOT NULL, role TEXT NOT NULL, size INTEGER NOT NULL, content BLOB NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ticket_draft_files_draft ON ticket_draft_files(draft);
    """)


def owned(db, key, draft_id):
    row = db.execute(
        "SELECT * FROM ticket_drafts WHERE principal=? AND id=?", (key, draft_id)
    ).fetchone()
    if not row:
        raise KeyError(draft_id)
    return row


def require_revision(row, revision):
    if row["revision"] != revision:
        raise DraftChanged("草稿已在其他页面更新，请重新打开后继续操作")


def detail(db, row):
    files = [dict(file) for file in db.execute(
        "SELECT id,name,role,size FROM ticket_draft_files WHERE draft=? ORDER BY rowid", (row["id"],)
    )]
    return json.loads(row["payload"]) | {
        "id": row["id"], "status": "draft", "revision": row["revision"], "savedAt": row["saved"], "files": files,
    }


def read(store, key, draft_id):
    with quality.transaction(store) as db:
        return detail(db, owned(db, key, draft_id))


def save(store, user, draft_id, body, uploads):
    key = principal(user)
    fields = body.fields.model_dump(mode="json", exclude_none=True)
    if user["role"] == "submitter":
        fields["owner"] = user["displayName"]
        fields.pop("submitterId", None)
    kept = [str(file_id) for file_id in body.fileIds]
    with quality.transaction(store, True) as db:
        row = db.execute("SELECT * FROM ticket_drafts WHERE id=?", (draft_id,)).fetchone()
        if row and row["principal"] != key:
            raise KeyError(draft_id)
        if row:
            require_revision(row, body.revision)
        elif body.revision is not None:
            raise KeyError(draft_id)
        current_files = dict(db.execute("SELECT id,size FROM ticket_draft_files WHERE draft=?", (draft_id,)))
        if len(set(kept)) != len(kept) or any(file_id not in current_files for file_id in kept):
            raise DraftChanged("草稿附件已变化，请重新打开草稿")
        if len(kept) + len(uploads) + len(body.fields.attachments) > FILE_COUNT:
            raise ValueError("每张提测单最多上传 8 个附件")
        if sum(current_files[i] for i in kept) + sum(len(f.content) for f in uploads) + sum(
            f.size for f in body.fields.attachments
        ) > TOTAL_LIMIT:
            raise ValueError("本单附件合计最多 25 MB")
        revision = row["revision"] + 1 if row else 1
        stamp = quality.stamp()
        payload = quality.encode({"fields": fields, "step": body.step, "attachmentProjectId": body.attachmentProjectId})
        if row:
            db.execute("UPDATE ticket_drafts SET payload=?,revision=?,saved=? WHERE id=?",
                       (payload, revision, stamp, draft_id))
        else:
            db.execute("INSERT INTO ticket_drafts VALUES(?,?,?,?,?)", (draft_id, key, revision, payload, stamp))
        db.execute("""
            DELETE FROM ticket_draft_files WHERE draft=? AND id NOT IN (SELECT value FROM json_each(?))
        """, (draft_id, json.dumps(kept)))
        db.executemany("INSERT INTO ticket_draft_files VALUES(?,?,?,?,?,?)", (
            (str(uuid4()), draft_id, file.name, file.role, len(file.content), file.content) for file in uploads
        ))
        return detail(db, owned(db, key, draft_id))


def drop(store, key, draft_id, revision):
    with quality.transaction(store, True) as db:
        require_revision(owned(db, key, draft_id), revision)
        db.execute("DELETE FROM ticket_drafts WHERE id=?", (draft_id,))


def attachment(store, key, draft_id, file_id):
    with quality.transaction(store) as db:
        owned(db, key, draft_id)
        row = db.execute(
            "SELECT name,content FROM ticket_draft_files WHERE draft=? AND id=?", (draft_id, file_id)
        ).fetchone()
        if not row:
            raise KeyError(file_id)
        return row["name"], row["content"]


def files_for_submission(db, key, source):
    draft_id = str(source.id)
    require_revision(owned(db, key, draft_id), source.revision)
    unique = set(source.fileIds)
    if len(unique) != len(source.fileIds):
        raise ValueError("草稿附件不能重复")
    files = {
        row["id"]: IncomingFile(row["role"], row["name"], row["content"])
        for row in db.execute("""
            SELECT id,role,name,content FROM ticket_draft_files
            WHERE draft=? AND id IN (SELECT value FROM json_each(?))
        """, (draft_id, json.dumps([str(file_id) for file_id in unique])))
    }
    if len(files) != len(unique):
        raise ValueError("草稿附件不存在，请重新打开草稿")
    return [files[str(file_id)] for file_id in source.fileIds]


def listing(db, key, search):
    rows = db.execute("""
        SELECT d.id,d.revision,d.saved AS savedAt, 'draft' AS status,
          json_extract(d.payload,'$.fields.title') AS title,
          coalesce(p.name,json_extract(d.payload,'$.fields.project')) AS project,
          json_extract(d.payload,'$.fields.owner') AS owner,
          json_extract(d.payload,'$.fields.version') AS version,
          json_extract(d.payload,'$.fields.kind') AS kind,
          json_extract(d.payload,'$.fields.suite') AS suite
        FROM ticket_drafts d LEFT JOIN projects p ON p.id=json_extract(d.payload,'$.fields.projectId')
        WHERE d.principal=? ORDER BY d.saved DESC,d.id
    """, (key,))
    return [dict(row) for row in rows if not search or any(
        search in (row[field] or "").casefold() for field in ("title", "project", "owner", "version")
    )]
