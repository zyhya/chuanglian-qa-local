"""Automatically check the environment before handing a reviewed batch to execution."""

import json
import logging
from uuid import uuid4

from . import preflight, quality as q, requirement_qa, submitters

CHECKING = "两轮用例评审已通过，开始执行前检查。"
LABELS = {
    "awaiting_start": "用例已评审，待开始测试",
    "checking": "执行前检查中",
    "manual": "待人工核验环境",
    "failed": "执行前检查未通过",
}


def setup(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS review_preflights(
            ticket INTEGER PRIMARY KEY REFERENCES tickets(id),
            checkpoint TEXT NOT NULL,
            batch INTEGER,
            revision TEXT NOT NULL,
            started INTEGER,
            worker TEXT,
            fingerprint TEXT NOT NULL DEFAULT '',
            manual TEXT NOT NULL DEFAULT '[]',
            passed INTEGER
        )
    """)


def inputs(ticket):
    payload = json.loads(ticket["payload"])
    return {k: payload[k] for k in ("projectId", "productId", "environmentIds", "agentId")}


def configuration(db, body):
    return preflight.context(db, body["projectId"], body["productId"], body["environmentIds"], body["agentId"])[1]


def start(db, tid, checkpoint, batch=None, *, fingerprint="", manual=()):
    revision = uuid4().hex
    db.execute("""
        INSERT INTO review_preflights(ticket,checkpoint,batch,revision,fingerprint,manual)
        VALUES(?,?,?,?,?,?) ON CONFLICT(ticket) DO UPDATE SET
        checkpoint=excluded.checkpoint,batch=excluded.batch,revision=excluded.revision,
        fingerprint=excluded.fingerprint,manual=excluded.manual,started=NULL,worker=NULL,passed=NULL
    """, (tid, checkpoint, batch, revision, fingerprint, q.encode(list(manual))))
    save_status(db, tid, batch, revision, "checking", CHECKING, [])


def wait_for_start(db, tid, checkpoint, batch=None):
    """Keep reviewed cases available without touching the test environment."""
    revision = uuid4().hex
    db.execute("""
        INSERT INTO review_preflights(ticket,checkpoint,batch,revision,fingerprint,manual)
        VALUES(?,?,?,?, '', '[]') ON CONFLICT(ticket) DO UPDATE SET
        checkpoint=excluded.checkpoint,batch=excluded.batch,revision=excluded.revision,
        fingerprint='',manual='[]',started=NULL,worker=NULL,passed=NULL
    """, (tid, checkpoint, batch, revision))
    save_status(db, tid, batch, revision, "awaiting_start",
                "两轮用例评审已通过，等待开发交付并开始测试。", [])


def save_status(db, tid, batch, revision, state, note, checks):
    result = {
        "awaitingQA": True, "note": note, "files": [],
        "reviewPreflight": {"state": state, "revision": revision, "checks": checks},
    }
    if batch:
        result["reviewBatch"] = batch
    moment = q.stamp()
    db.execute("""
        UPDATE tickets SET status='blocked',dispatchPhase='review',dispatchCheckpoint='',dispatchReady=0,
        lease=NULL,heartbeat=NULL,updated=?,result=?,
        events=json_insert(events,'$[#]',json(?)) WHERE id=?
    """, (moment, q.encode(result), q.encode({"at": moment, "text": note}), tid))


def pending(ticket):
    if ticket["status"] == "blocked" and ticket["dispatchPhase"] == "review":
        return json.loads(ticket["result"] or "{}").get("reviewPreflight")
    return None


def verify_design(db, ticket, checkpoint):
    tid = ticket["id"]
    if not checkpoint or checkpoint != q.coverage(db, tid)[1] or q.active(db, tid):
        raise ValueError("原评审批次已变化，请刷新提测单。")
    if reason := requirement_qa.execution_block(db, tid):
        raise ValueError(reason)
    q.gate(db, tid)


def restore_legacy(store):
    """Recover reviewed batches that were parked solely because their check expired."""
    with q.transaction(store, True) as db:
        for ticket in db.execute("""
            SELECT * FROM tickets WHERE status='blocked' AND dispatchPhase='review'
            AND result->>'$.awaitingQA' = 1 AND instr(result->>'$.note', ?) > 0
            AND result->>'$.reviewPreflight' IS NULL
        """, (preflight.MISSING,)).fetchall():
            tid = ticket["id"]
            if not q.requires_review(db, tid):
                continue
            checkpoint = q.coverage(db, tid)[1]
            try:
                verify_design(db, ticket, checkpoint)
            except ValueError:
                continue
            start(db, tid, checkpoint, json.loads(ticket["result"]).get("reviewBatch"))


def retry(db, ticket, revision, manual):
    current = pending(ticket)
    if not current or current["revision"] != revision or current["state"] == "checking":
        raise ValueError("执行前检查已经变化，请刷新提测单。")
    job = db.execute("SELECT * FROM review_preflights WHERE ticket=?", (ticket["id"],)).fetchone()
    if not job or job["revision"] != revision:
        raise ValueError("原评审批次已变化，请刷新提测单。")
    verify_design(db, ticket, job["checkpoint"])
    allowed = {c["id"] for c in current["checks"] if c["state"] == "manual" and "id" in c}
    if not set(manual) <= allowed:
        raise ValueError("仅可确认当前检查中需要人工核验的环境。")
    accepted = set(json.loads(job["manual"])) | set(manual)
    start(db, ticket["id"], job["checkpoint"], job["batch"],
          fingerprint=job["fingerprint"], manual=sorted(accepted))


def run_next(store, runner):
    worker = uuid4().hex
    with q.transaction(store, True) as db:
        job = db.execute("""
            SELECT p.* FROM review_preflights p JOIN tickets t ON t.id=p.ticket
            WHERE t.status='blocked' AND t.dispatchPhase='review'
            AND t.result->>'$.reviewPreflight.state'='checking'
            AND t.result->>'$.reviewPreflight.revision'=p.revision
            AND (p.started IS NULL OR p.started<?)
            ORDER BY t.updated,t.id LIMIT 1
        """, (q.stamp() - 30 * 60 * 1000,)).fetchone()
        if not job:
            return False
        tid = job["ticket"]
        ticket = q.ticket_row(db, tid)
        db.execute("UPDATE review_preflights SET started=?,worker=? WHERE ticket=?", (q.stamp(), worker, tid))
    body = inputs(ticket) | {"manual": json.loads(job["manual"])}
    try:
        answer = preflight.inspect(store, runner, body, manual_fingerprint=job["fingerprint"])
    except ValueError as exc:
        answer = {"checks": [{"name": "测试配置", "state": "failed", "detail": str(exc)}]}
    except Exception:
        logging.getLogger(__name__).exception("提测单 %s 执行前检查失败", tid)
        answer = {"checks": [{"name": "执行前检查", "state": "failed", "detail": "检查暂时不可用，请重新检查。"}]}
    finish(store, job, worker, body, answer)
    return True


def finish(store, job, worker, body, answer):
    tid, revision, checkpoint, batch = (job[k] for k in ("ticket", "revision", "checkpoint", "batch"))
    with q.transaction(store, True) as db:
        ticket = q.ticket_row(db, tid)
        current = pending(ticket)
        if not current or current["revision"] != revision or not db.execute("""
            SELECT 1 FROM review_preflights WHERE ticket=? AND worker=? AND revision=?
        """, (tid, worker, revision)).fetchone():
            return
        try:
            verify_design(db, ticket, checkpoint)
        except ValueError as exc:
            db.execute("DELETE FROM review_preflights WHERE ticket=?", (tid,))
            db.execute("UPDATE tickets SET result=?,updated=? WHERE id=?", (
                q.encode({"awaitingQA": True, "note": str(exc), "files": []}), q.stamp(), tid))
            submitters.resolve_preflight(db, tid, q.stamp())
            return
        fingerprint = answer.get("fingerprint", "")
        checks = answer["checks"]
        try:
            selection = inputs(ticket)
            if (any(body[k] != value for k, value in selection.items()) or
                    fingerprint and configuration(db, selection) != fingerprint):
                raise ValueError("环境或执行器配置已变化，请重新检查。")
        except ValueError as exc:
            fingerprint = ""
            checks = [{"name": "测试配置", "state": "failed", "detail": str(exc)}]
        moment = q.stamp()
        if fingerprint and answer.get("ok"):
            entry = {"at": moment, "text": "执行前检查已通过，继续原批次业务测试。",
                     "reviewCheckpoint": checkpoint}
            if batch:
                entry["reviewBatch"] = batch
            db.execute("UPDATE review_preflights SET fingerprint=?,passed=? WHERE ticket=?", (fingerprint, moment, tid))
            db.execute("""
                UPDATE tickets SET status='queued',dispatchPhase='execute',dispatchCheckpoint=?,dispatchReady=?,
                updated=?,result=NULL,events=json_insert(events,'$[#]',json(?)) WHERE id=?
            """, (checkpoint, moment, moment, q.encode(entry), tid))
            submitters.resolve_preflight(db, tid, moment)
        else:
            state = "failed" if any(c["state"] == "failed" for c in checks) else "manual"
            note = LABELS[state] + "。处理后重新检查，通过即继续原批次。"
            manual = body["manual"] if fingerprint and fingerprint == job["fingerprint"] else []
            db.execute("UPDATE review_preflights SET fingerprint=?,manual=? WHERE ticket=?",
                       (fingerprint, q.encode(manual), tid))
            save_status(db, tid, batch, revision, state, note, checks)
            submitters.notify_preflight(db, tid, state, q.digest([state, checks]), moment)


def approved(db, job):
    """The proof belongs to this handoff and still matches the active configuration."""
    if not job.get("businessReady"):
        return False
    row = db.execute("""
        SELECT fingerprint FROM review_preflights WHERE ticket=? AND checkpoint=? AND passed IS NOT NULL
    """, (job["id"], job.get("reviewCheckpoint"))).fetchone()
    if not row:
        return False
    try:
        return row["fingerprint"] == configuration(db, job)
    except ValueError:
        return False
