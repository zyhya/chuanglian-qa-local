"""Manual-execution case failures, defect intake and evidence storage."""

import json
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from . import chat_images, defects, quality as q
from .coverage_audit import execution_deferred
from .materials import safe_name

PENDING = "待评估"
FIELD_LIMIT = 2 * 1024 * 1024
IMAGE_LIMIT = chat_images.IMAGE_LIMIT
TOTAL_LIMIT = chat_images.TOTAL_LIMIT
MAX_IMAGES = chat_images.MAX_IMAGES
EXTENSIONS = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}


class ManualIssueInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requestId: UUID
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    preconditions: Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)] = ""
    steps: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=6000)]
    expected: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    actual: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    data: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ""
    severity: Literal["待评估", "致命", "严重", "一般", "轻微"] = PENDING
    severityReason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ""
    evidenceNote: Annotated[str, StringConstraints(strip_whitespace=True, max_length=6000)] = ""

    @model_validator(mode="after")
    def severity_reason(self):
        if self.severity != PENDING and not self.severityReason:
            raise ValueError("请填写严重程度判定依据")
        return self


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS qa_issue_evidence(
            issue INTEGER NOT NULL REFERENCES qa_issues(id) ON DELETE CASCADE,
            ticket INTEGER NOT NULL REFERENCES tickets(id),
            path TEXT NOT NULL, name TEXT NOT NULL, media_type TEXT NOT NULL,
            digest TEXT NOT NULL, data BLOB NOT NULL,
            PRIMARY KEY(issue, path)
        );
        CREATE INDEX IF NOT EXISTS qa_issue_evidence_ticket
            ON qa_issue_evidence(ticket, issue);
        CREATE TABLE IF NOT EXISTS qa_manual_issue_requests(
            ticket INTEGER NOT NULL REFERENCES tickets(id), request TEXT NOT NULL,
            issue INTEGER NOT NULL REFERENCES qa_issues(id), fingerprint TEXT NOT NULL,
            PRIMARY KEY(ticket, request)
        );
    """)


async def read_request(request: Request):
    media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media not in ("application/json", "multipart/form-data"):
        raise HTTPException(415, "请使用 JSON 或表单上传缺陷信息")
    bound = FIELD_LIMIT + (TOTAL_LIMIT if media == "multipart/form-data" else 0)
    length = request.headers.get("content-length", "")
    if length.isascii() and length.isdecimal() and int(length) > bound:
        raise HTTPException(413, "缺陷资料过大")

    async def stream():
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > bound:
                raise MultiPartException("缺陷资料过大")
            yield chunk

    try:
        if media == "application/json":
            return ManualIssueInput.model_validate_json(b"".join([chunk async for chunk in stream()])), []
        form = await MultiPartParser(
            request.headers, stream(), max_fields=1, max_files=MAX_IMAGES,
            max_part_size=FIELD_LIMIT,
        ).parse()
        try:
            raw = form.get("issue")
            if not isinstance(raw, str):
                raise ValueError("缺少缺陷表单内容")
            body = ManualIssueInput.model_validate_json(raw)
            images, total = [], 0
            for key, part in form.multi_items():
                if key == "issue" and isinstance(part, str):
                    continue
                if key != "image" or not isinstance(part, UploadFile):
                    raise ValueError("截图字段无效")
                name = safe_name(part.filename or "")
                data = await part.read(IMAGE_LIMIT + 1)
                total += len(data)
                if len(data) > IMAGE_LIMIT or total > TOTAL_LIMIT:
                    raise HTTPException(413, "每张截图最多 5 MB，合计最多 10 MB")
                try:
                    image = chat_images.identify(name, data)
                except ValueError:
                    raise ValueError("截图仅支持可读取的 PNG、JPEG 或 WebP 图片") from None
                images.append(image)
            return body, images
        finally:
            await form.close()
    except HTTPException:
        raise
    except MultiPartException:
        raise HTTPException(413, "截图最多 4 张，文件或表单过大") from None
    except ValidationError as exc:
        issue = exc.errors(include_input=False, include_url=False, include_context=False)[0]
        raise HTTPException(422, issue["msg"].removeprefix("Value error, ")) from None
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(422, str(exc)) from None


def _result(db, tid, iid):
    row = db.execute("SELECT * FROM qa_issues WHERE ticket=? AND id=?", (tid, iid)).fetchone()
    if not row:
        raise KeyError(iid)
    return {"id": row["id"], "number": defects.number(row), "state": row["state"]}


def _fingerprint(body, images):
    return q.digest([
        body.model_dump(mode="json"),
        [(image.name, sha256(image.data).hexdigest()) for image in images],
    ])


def _reviewed_case(db, tid, code):
    row = db.execute(
        """SELECT c.definition,c.outcome,a.signature,a.decision
           FROM ticket_cases c LEFT JOIN qa_approvals a
             ON a.ticket=c.ticket_id AND a.code=c.code
           WHERE c.ticket_id=? AND c.code=?""",
        (tid, code),
    ).fetchone()
    if not row:
        raise ValueError("本提测单不存在该用例")
    definition = json.loads(row["definition"])
    if q.requires_review(db, tid):
        token = q.approval_token(definition, q.answers(db, tid))
        if row["decision"] != "approved" or row["signature"] != token:
            raise ValueError("该用例尚未通过评审，请先完成用例评审")
    return (
        definition,
        json.loads(row["outcome"]) if row["outcome"] else None,
        execution_deferred(definition.get("备注")),
    )


def create(db, tid, body, images, user):
    ticket = q.ticket_row(db, tid)
    fingerprint = _fingerprint(body, images)
    previous = db.execute(
        "SELECT issue,fingerprint FROM qa_manual_issue_requests WHERE ticket=? AND request=?",
        (tid, str(body.requestId)),
    ).fetchone()
    if previous:
        if previous["fingerprint"] != fingerprint:
            raise ValueError("本次提交请求已用于另一条缺陷")
        return _result(db, tid, previous["issue"])

    definition, previous_outcome, manual_case = _reviewed_case(db, tid, body.code)
    if ticket["status"] in ("queued", "running") or db.execute(
        """SELECT 1 FROM case_runs r WHERE r.ticket_id=? AND r.status IN ('queued','running')
           AND (r.mode='design' OR EXISTS (
               SELECT 1 FROM json_each(r.selection) s WHERE s.value=?
           )) LIMIT 1""",
        (tid, body.code),
    ).fetchone():
        raise ValueError("本提测单或该用例正在排队或执行，请等任务结束后再登记")

    payload = json.loads(ticket["payload"])
    product = payload.get("productId")
    if not isinstance(product, int) or product <= 0:
        raise ValueError("本提测单尚未关联所属产品，请先补齐产品信息")
    target = {
        "productId": product,
        "version": payload.get("version", ""),
        "environmentIds": payload.get("environmentIds") or [],
        "testEnvironments": payload.get("testEnvironments") or [],
        "kind": payload.get("kind", ""),
    }
    actor = user.get("displayName") or user.get("username") or "测试人员"
    evidence_paths = []
    attachments = []
    for image in images:
        extension = EXTENSIONS[image.media_type]
        path = f"缺陷截图/{uuid4().hex}{extension}"
        evidence_paths.append(path)
        attachments.append((path, image))

    record = {
        "module": definition.get("测试模块", ""),
        "title": body.title,
        "version": target["version"],
        "environments": target["testEnvironments"],
        "environmentIds": target["environmentIds"],
        "steps": body.steps,
        "preconditions": body.preconditions,
        "expected": body.expected,
        "actual": body.actual,
        "evidence": "\n".join([part for part in [body.evidenceNote, *evidence_paths] if part]),
        "data": body.data,
        "severity": body.severity,
        "severityReason": body.severityReason,
        "reporter": "平台",
    }
    now = q.stamp()
    iid = db.execute(
        """INSERT INTO qa_issues(ticket,product,parent,record,state,origin_ref,number)
           VALUES(?,?,?,?,?,?,NULL)""",
        (tid, product, None, q.encode(record), "draft", q.primary_ref(db, tid)),
    ).lastrowid
    issue = db.execute("SELECT * FROM qa_issues WHERE id=?", (iid,)).fetchone()
    number = defects.number(issue)
    for path, image in attachments:
        db.execute(
            """INSERT INTO qa_issue_evidence(issue,ticket,path,name,media_type,digest,data)
               VALUES(?,?,?,?,?,?,?)""",
            (iid, tid, path, image.name, image.media_type,
             sha256(image.data).hexdigest(), image.data),
        )

    outcome = {
        "case_id": body.code,
        "status": "未通过",
        "actual_result": body.actual,
        "expected_result": body.expected,
        "reason": f"手工登记缺陷 {number}",
        "evidence": evidence_paths,
        "manual": True,
    }
    snapshot = {
        "code": body.code,
        "definition": definition,
        "outcome": outcome,
        "target": target,
        "manual": True,
        "manualCase": manual_case,
    }
    db.execute(
        "INSERT INTO qa_issue_sources VALUES(?,?,?,?,?)",
        (tid, q.primary_ref(db, tid), body.code, iid, q.encode(snapshot)),
    )
    db.execute(
        """INSERT INTO qa_issue_events(issue,at,actor,action,detail,previous,state)
           VALUES(?,?,?,?,?,?,?)""",
        (iid, now, actor, "report", f"登记缺陷 · 关联用例 {body.code}", "", "draft"),
    )
    merged = dict(previous_outcome or {})
    if previous_outcome and previous_outcome.get("manual") and previous_outcome.get("status") == "未通过":
        merged["evidence"] = list(dict.fromkeys([*(previous_outcome.get("evidence") or []), *evidence_paths]))
        prior = previous_outcome.get("reason", "")
        prior = prior.removeprefix("手工登记缺陷 ").removeprefix("手工累计登记缺陷：")
        merged["reason"] = "手工累计登记缺陷：" + "、".join(filter(None, [prior, number]))
    else:
        merged = outcome
    merged.update(case_id=body.code, status="未通过", actual_result=body.actual, expected_result=body.expected, manual=True)
    db.execute(
        "UPDATE ticket_cases SET outcome=? WHERE ticket_id=? AND code=?",
        (q.encode(merged), tid, body.code),
    )
    db.execute(
        "INSERT INTO qa_manual_issue_requests VALUES(?,?,?,?)",
        (tid, str(body.requestId), iid, fingerprint),
    )
    return _result(db, tid, iid)


def is_manual_issue(db, iid):
    return bool(db.execute(
        "SELECT 1 FROM qa_issue_sources WHERE issue=? AND json_extract(snapshot,'$.manualCase')=1 LIMIT 1",
        (iid,),
    ).fetchone())


def is_text_issue(db, iid):
    row = db.execute(
        "SELECT json_extract(record,'$.origin') FROM qa_issues WHERE id=?", (iid,)
    ).fetchone()
    return bool(row and row[0] == "ai-text")


def requires_manual_verify(db, iid):
    return is_manual_issue(db, iid) or is_text_issue(db, iid)


def sync_manual_cases(db, tid, iid, *, passed, remark=""):
    """Keep manually executed case status aligned after manual verification or reopen."""
    codes = [
        row[0] for row in db.execute(
            """SELECT DISTINCT code FROM qa_issue_sources
               WHERE issue=? AND ticket=? AND json_extract(snapshot,'$.manual')=1""",
            (iid, tid),
        )
    ]
    for code in codes:
        if passed:
            unresolved = db.execute(
                """SELECT 1 FROM qa_issue_sources s JOIN qa_issues i ON i.id=s.issue
                   WHERE s.ticket=? AND s.code=? AND i.id<>?
                     AND i.state NOT IN ('verified','closed') LIMIT 1""",
                (tid, code, iid),
            ).fetchone()
            if unresolved:
                continue
        row = db.execute(
            "SELECT outcome FROM ticket_cases WHERE ticket_id=? AND code=?", (tid, code)
        ).fetchone()
        if not row:
            continue
        outcome = json.loads(row["outcome"]) if row["outcome"] else {"case_id": code}
        if passed:
            outcome.update(
                status="已通过",
                actual_result=remark.strip() or "人工复测通过",
                reason="",
                manual=True,
            )
        else:
            issue = db.execute("SELECT * FROM qa_issues WHERE ticket=? AND id=?", (tid, iid)).fetchone()
            record = json.loads(issue["record"])
            outcome.update(
                status="未通过",
                actual_result=record.get("actual") or outcome.get("actual_result") or "复测发现问题",
                reason=f"缺陷 {defects.number(issue)} 已重新打开",
                manual=True,
            )
        db.execute(
            "UPDATE ticket_cases SET outcome=? WHERE ticket_id=? AND code=?",
            (q.encode(outcome), tid, code),
        )
