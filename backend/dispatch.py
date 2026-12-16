"""Dispatch review and business work using the queue transaction as the admission lock."""
from dataclasses import dataclass
import json
import os


def capacity():
    try:
        return max(1, min(32, int(os.getenv("CHUANGLIAN_MAX_PARALLEL", "2"))))
    except ValueError:
        return 2


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS review_desktops(ticket INTEGER NOT NULL, batch INTEGER NOT NULL,
                  PRIMARY KEY(ticket,batch))""")
    columns = {r[1] for r in db.execute("PRAGMA table_info(tickets)")}
    if "dispatchPhase" not in columns:
        db.execute("ALTER TABLE tickets ADD COLUMN dispatchPhase TEXT NOT NULL DEFAULT 'review'")
        db.execute("UPDATE tickets SET dispatchPhase='execute' WHERE status='running'")
    if "dispatchReady" not in columns:
        db.execute("ALTER TABLE tickets ADD COLUMN dispatchReady INTEGER NOT NULL DEFAULT 0")
    if "dispatchCheckpoint" not in columns:
        db.execute("ALTER TABLE tickets ADD COLUMN dispatchCheckpoint TEXT NOT NULL DEFAULT ''")


@dataclass(frozen=True)
class Work:
    ticket: int
    batch: int
    status: str
    phase: str
    ready: int
    product: str
    group: str
    desktop: bool
    route: str
    keyed: bool
    engine: str
    preparation_only: bool = False
    request_key: str = ""
    retest: bool = False
    case_ids: tuple[str, ...] = ()
    regression_codes: tuple[str, ...] = ()


def queue(db):
    # Cross-product retests use their frozen target, including its actual product.
    rows = db.execute("""
        WITH work(ticket,batch,status,phase,ready,target) AS (
            SELECT id,0,status,dispatchPhase,coalesce(nullif(dispatchReady,0),created),NULL
            FROM tickets WHERE status IN ('running','queued')
            UNION ALL
            SELECT r.ticket_id,r.id,r.status,r.mode,r.updated,g.target
            FROM case_runs r LEFT JOIN qa_targets g ON g.run=r.id WHERE r.status IN ('queued','running')
        )
        SELECT w.*,EXISTS(SELECT 1 FROM review_desktops d WHERE d.ticket=w.ticket AND d.batch=w.batch) requiresDesktop, t.payload->>'$.projectId' project,
            coalesce(w.target->>'$.productId',t.payload->>'$.productId') product,
            p.executionGroup grp,coalesce(w.target->>'$.kind',t.payload->>'$.kind') kind,
            (SELECT definitions FROM case_runs WHERE id=w.batch) definitions,
            (SELECT request_key LIKE 'prepare-only:%' FROM case_runs WHERE id=w.batch) preparation_only,
            (SELECT request_key FROM case_runs WHERE id=w.batch) request_key,
            (SELECT items FROM qa_targets WHERE run=w.batch) target_items,
            coalesce((SELECT json_group_array(json_extract(definition,'$.用例编号'))
                FROM ticket_cases WHERE ticket_id=w.ticket),'[]') ticket_codes,
            w.target->'$.caseKinds' kinds,t.payload->>'$.prototypeUrl' prototype,
            t.payload->>'$.requirements' requirements,
            coalesce(t.payload->>'$.execution.pageDriver',s.pageDriver,'agent') driver,
            coalesce(t.payload->>'$.execution.agentType','codex') agent,
            coalesce(t.payload->>'$.execution.engine','codex') engine,
            EXISTS(SELECT 1 FROM model_keys k WHERE k.modelId=t.payload->>'$.execution.modelId'
              AND k.engine=t.payload->>'$.execution.engine' AND k.baseUrl=coalesce(t.payload->>'$.execution.baseUrl','')) keyed
        FROM work w JOIN tickets t ON t.id=w.ticket
        LEFT JOIN products p ON p.id=coalesce(w.target->>'$.productId',t.payload->>'$.productId')
        LEFT JOIN workflow_skills s ON s.id=coalesce(t.payload->>'$.execution.skillId',
            (SELECT id FROM workflow_skills WHERE builtin=1))
        ORDER BY w.ready,w.ticket,w.batch""")
    jobs = []
    for r in rows:
        preparation_only = bool(r["preparation_only"])
        request_key = r["request_key"] or ""
        retest = request_key.startswith("retest-")
        definitions = json.loads(r["definitions"] or "[]")
        case_ids = tuple(sorted({
            str(item.get("用例编号")) for item in definitions
            if isinstance(item, dict) and item.get("用例编号")
        })) if definitions else tuple(sorted(set(json.loads(r["ticket_codes"] or "[]"))))
        regression_codes = tuple(sorted({
            str(source.get("sourceCode"))
            for item in json.loads(r["target_items"] or "[]") if isinstance(item, dict)
            for source in item.get("sources", []) if isinstance(source, dict)
            and source.get("kind") != "original" and source.get("sourceCode")
        })) if retest else ()
        review = r["phase"] != "execute"
        interactive = bool(r["prototype"] or (r["requirements"] or "").startswith(("http://","https://"))
                           or r["requiresDesktop"])
        kind = r["kind"]
        if not review and r["definitions"]:
            cases = json.loads(r["definitions"])
            kinds = json.loads(r["kinds"] or "{}")
            if cases and all(kinds.get(c.get("用例编号")) == "api" or c.get("case_type") == "api"
                             or bool(c.get("请求数据")) for c in cases):
                kind = "api"
        desktop = not preparation_only and r["driver"] != "playwright" and (interactive if review else kind not in ("api", "stress"))
        jobs.append(Work(r["ticket"], r["batch"], r["status"], r["phase"], r["ready"],
                         f"product:{r['product']}" if r["product"] else f"project:{r['project']}",
                         r["grp"] or "", desktop, r["agent"]+"/"+r["engine"], bool(r["keyed"]), r["engine"],
                         preparation_only, request_key, retest, case_ids, regression_codes))
    return jobs


def same_resource(a, b):
    return a.product == b.product or bool(a.group and a.group == b.group)


def retest_parallel(a, b):
    """A retest may overlap main execution only for cases outside the active scope."""
    if a.phase != "execute" or b.phase != "execute" or a.retest == b.retest:
        return False
    retest, other = (a, b) if a.retest else (b, a)
    return not (set(retest.regression_codes) & set(other.case_ids))


def conflict(job, running, earlier):
    for other in running:
        if other.ticket == job.ticket:
            if job.phase == other.phase == "execute" and job.preparation_only != other.preparation_only:
                continue
            if retest_parallel(job, other):
                continue
            return "等待本单当前批次结束", other.ticket
    if job.phase == "execute" and not job.preparation_only:
        for other in [*running, *earlier]:
            if other.phase == "execute" and not other.preparation_only and same_resource(job, other):
                if retest_parallel(job, other):
                    continue
                if other.product != job.product:
                    return "等待共享执行组内的任务", other.ticket
                return ("同产品有任务正在执行" if other.status == "running" else "等待前序产品任务"), other.ticket
    if job.desktop:
        for other in running:
            if other.desktop:
                return "等待测试机桌面", other.ticket
    if len(running) >= capacity():
        return "等待空闲运行名额", None
    return "", None


def eligible(job, engines, shared):
    return job.route in engines and (job.keyed or job.engine in shared)


def next_job(jobs, engines, shared):
    running = [j for j in jobs if j.status == "running"]
    earlier = []
    for job in jobs:
        if job.status != "queued" or not eligible(job, engines, shared):
            continue
        if not conflict(job, running, earlier)[0]:
            return job
        earlier.append(job)
    return None


def business_turn(store, tid, lease, checkpoint, stamp):
    """Persist readiness and release this worker if another task owns the product or desktop."""
    from .quality import transaction
    with transaction(store, True) as db:
        row = db.execute("SELECT dispatchPhase FROM tickets WHERE id=? AND lease=? AND status='running'",
                         (tid, lease)).fetchone()
        if not row:
            raise ValueError("本次任务已停止")
        if row[0] == "execute":
            return True
        db.execute("UPDATE tickets SET dispatchPhase='execute',dispatchReady=?,dispatchCheckpoint=? WHERE id=?",
                   (stamp, checkpoint, tid))
        jobs = queue(db)
        current = next(j for j in jobs if j.ticket == tid and not j.batch)
        others = [j for j in jobs if j != current]
        reason, blocker = conflict(current, [j for j in others if j.status == "running"],
                                   [j for j in others if j.status == "queued" and (j.ready,j.ticket,j.batch) < (stamp,tid,0)])
        if reason:
            detail = reason + (f" · QA-{blocker:04d}" if blocker else "")
            db.execute("""UPDATE tickets SET status='queued',lease=NULL,heartbeat=NULL,updated=?,
                       events=json_insert(events,'$[#]',json(?)) WHERE id=?""",
                       (stamp,json.dumps({"at":stamp,"text":"用例评审已完成，"+detail},ensure_ascii=False),tid))
        return not reason


def summaries(db):
    jobs = queue(db)
    running = [j for j in jobs if j.status == "running"]
    earlier, result = [], {}
    for j in jobs:
        stage = "业务测试" if j.phase == "execute" else "需求及用例评审"
        reason, blocker = ("", None) if j.status == "running" else conflict(j,running,earlier)
        if j.ticket not in result or j.status == "running":
            result[j.ticket] = {"phase":stage,"reason":reason,"blocker":blocker}
        if j.status == "queued":
            earlier.append(j)
    return result


def request_desktop(store, ticket, batch, lease, stamp):
    from .quality import transaction
    with transaction(store, True) as db:
        table, ident = ("case_runs", batch) if batch else ("tickets", ticket)
        changed = db.execute(f"UPDATE {table} SET status='queued',lease=NULL,heartbeat=NULL,updated=? WHERE id=? AND lease=?",
                             (stamp, ident, lease)).rowcount
        if changed:
            db.execute("INSERT OR IGNORE INTO review_desktops VALUES(?,?)", (ticket,batch))


def review_again(store, ticket, lease, stamp):
    from .quality import transaction
    with transaction(store, True) as db:
        text = "评审依据已更新，重新排队核对用例"
        db.execute("""UPDATE tickets SET dispatchPhase='review',dispatchReady=0,dispatchCheckpoint='',
            lease=NULL,heartbeat=NULL,status='queued',updated=?,events=json_insert(events,'$[#]',json(?))
            WHERE id=? AND lease=?""", (stamp,json.dumps({"at":stamp,"text":text},ensure_ascii=False),ticket,lease))
