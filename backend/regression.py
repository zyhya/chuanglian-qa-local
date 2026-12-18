"""Create a new execution-only ticket from a transactionally reviewed case set."""
import json
from hashlib import sha256
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from . import catalog, casework, connections, environment_accounts, preflight, quality, requirement_qa
from .materials import ApiAuth
from .coverage_audit import execution_deferred
from . import smoke_design

Id = Annotated[int, Field(strict=True, gt=0)]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    requestId: str
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    version: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    agentId: Id
    environmentIds: list[Id] = Field(min_length=1, max_length=30)
    databaseIds: list[Id] = Field(default_factory=list, max_length=100)
    apiAuth: ApiAuth | None = None
    confirmed: bool = False
    withoutSmoke: bool = False
    confirmStress: bool = False


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS ticket_regressions(
            ticket INTEGER PRIMARY KEY REFERENCES tickets(id),
            source INTEGER NOT NULL REFERENCES tickets(id),
            definitions TEXT NOT NULL, review TEXT NOT NULL, proof TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS ticket_regression_source ON ticket_regressions(source,ticket);
    """)


def related(db, tid):
    return [dict(r) for r in db.execute("""
        SELECT t.id,t.status,t.created,t.payload->>'$.version' version,
               t.payload->>'$.title' title
        FROM ticket_regressions r JOIN tickets t ON t.id=r.ticket
        WHERE r.source=? ORDER BY t.id DESC""", (tid,))]


def split(rows):
    auto = [r for r in rows if not execution_deferred(r.get("备注"))]
    return auto, [r for r in auto if r.get("备注", "").startswith("【冒烟】")]


def execution_order(rows):
    """Keep the user's order inside each priority: high, medium, low, unmarked."""
    ranks = {"高": 0, "中": 1, "低": 2}
    return [
        row for _, row in sorted(
            enumerate(rows),
            key=lambda item: (ranks.get(str(item[1].get("优先级") or "").strip(), 3), item[0]),
        )
    ]


def source(db, tid):
    payload = json.loads(quality.ticket_row(db, tid)["payload"])
    if not payload.get("productId") or not payload.get("testEnvironments"):
        raise ValueError("原单未关联产品终端，请通过新需求提测配置环境。")
    if quality.active(db, tid):
        raise ValueError("请等待本单当前任务结束。")
    if smoke_design.staged(payload) and smoke_design.status(db, tid) != "passed":
        raise ValueError("请等待冒烟后的全量用例补充及评审完成。")
    if reason := requirement_qa.execution_block(db, tid):
        raise ValueError(reason)
    rows = list(quality.working_definitions(db, tid).values())
    if not rows:
        raise ValueError("本单尚未生成测试用例。")
    quality.gate(db, tid, rows)
    definitions = [{"用例编号": r["用例编号"], **quality.semantic(r), "用例状态": "待执行", "截图证据": ""} for r in rows]
    if not split(definitions)[0]:
        raise ValueError("本单只有人工用例，无法发起自动化回归。")
    review = db.execute("SELECT * FROM requirement_reviews WHERE ticket_id=? ORDER BY id DESC LIMIT 1", (tid,)).fetchone()
    return payload, definitions, review


def db_choices(db, project):
    return [c for r in db.execute("SELECT * FROM project_databases WHERE project_id=? ORDER BY id", (project,))
            if (c := connections.public_connection(r))["enabled"]]


def summary(d):
    return {k: d[k] for k in ("id", "name", "engine", "database")}


def database_revisions(db, project, ids):
    return [(r["id"], r["settings"], sha256(r["credential"]).hexdigest()) for r in db.execute(
        "SELECT * FROM project_databases WHERE project_id=? AND id IN (SELECT value FROM json_each(?)) ORDER BY id",
        (project, quality.encode(ids)))]


def execution_proof(db, job, check):
    skill = db.execute("""SELECT s.digest FROM agents a JOIN workflow_skills s
        ON s.id=coalesce(a.skillId,(SELECT id FROM workflow_skills WHERE builtin=1)) WHERE a.id=?""",
        (job["agentId"],)).fetchone()
    if not skill:
        raise ValueError("执行器的 Skill 不可用，请重新确认回归配置。")
    databases = database_revisions(db, job["projectId"], [d["id"] for d in job["databases"]])
    return quality.digest([check, skill[0], databases])


def choices(db, vault, tid, p, rows, review):
    auto, smoke = split(rows)
    envs = []
    for r in db.execute("SELECT id FROM environments WHERE productId=? AND enabled=1 ORDER BY id", (p["productId"],)):
        e, = environment_accounts.selected(db, p["projectId"], p["productId"], [r[0]])
        logins, revision = environment_accounts.read(db, vault, r[0])
        envs.append({**e, "roles": sorted({a.get("role") or "未标注角色" for a in logins}), "revision": revision})
    services = [dict(r) for r in db.execute("""
        SELECT a.id,a.name,a.modelId,m.configRevision,a.skillId,s.digest FROM agents a
        JOIN models m ON m.id=a.modelId LEFT JOIN workflow_skills s ON s.id=coalesce(a.skillId,
        (SELECT id FROM workflow_skills WHERE builtin=1)) WHERE a.enabled AND m.enabled ORDER BY a.id""")]
    dbs = db_choices(db, p["projectId"])
    digest = quality.digest([tid, p["kind"], p.get("stress"), rows, review["id"], review["digest"], envs, services,
                             database_revisions(db, p["projectId"], [d["id"] for d in dbs])])
    return dict(revision=digest, total=len(rows), smoke=len(smoke), manual=len(rows)-len(auto),
                projectId=p["projectId"], productId=p["productId"], product=p["product"], kind=p["kind"],
                canReuseAuth=not p.get("sourceTicketId") and bool(p.get("apiAuth")),
                agentId=p["agentId"], requiresAuth=bool(p.get("apiAuth")), target=p.get("target", ""), stress=p.get("stress"),
                originals=p["testEnvironments"], environments=envs,
                agents=[dict(id=a["id"], name=a["name"]) for a in services],
                databases=[summary(d) for d in dbs], databaseIds=[d["id"] for d in p.get("databases", [])],
                versions=[r[0] for r in db.execute("SELECT name FROM product_versions WHERE product_id=? ORDER BY id DESC", (p["productId"],))])


def options(db, vault, tid):
    try:
        return choices(db, vault, tid, *source(db, tid))
    except ValueError as exc:
        return {"reason": str(exc)}


def create(store, tid, body, actor):
    from .store import public
    stamp = quality.stamp()
    try:
        key = str(UUID(body.requestId))
    except ValueError:
        raise ValueError("请使用有效的回归请求标识") from None
    signature = store.vault.signature(["regression", tid, actor, body.model_dump()])
    with quality.transaction(store, True) as db:
        existing = db.execute("SELECT t.*,i.fingerprint FROM tickets t JOIN ticket_inputs i ON t.id=i.ticket_id WHERE t.submission=?", (key,)).fetchone()
        if existing:
            if existing["fingerprint"] != signature:
                raise ValueError("该请求标识已用于其他配置。")
            return public(db, existing)
        p, rows, review = source(db, tid)
        info = choices(db, store.vault, tid, p, rows, review)
        if info["revision"] != body.revision:
            raise ValueError("来源用例、评审或环境配置已变化，请刷新后重新确认。")
        if not body.confirmed or (not info["smoke"] and not body.withoutSmoke):
            raise ValueError("请确认执行目标、业务写入范围及冒烟策略。")
        if p["kind"] == "stress" and not body.confirmStress:
            raise ValueError("请确认本次压测目标和负载。")
        base = {k: p[k] for k in ("projectId", "productId", "kind", "stress", "owner", "scope") if k in p}
        title = p["title"].removesuffix(" · 回归测试")[:93] + " · 回归测试"
        job = catalog.select_execution(db, dict(base, title=title, version=body.version, agentId=body.agentId,
            environmentIds=body.environmentIds, accountSource="environment", suite="regression",
            sourceTicketId=tid, submissionType="regression", attachments=[], requirements="", regressionScope=""))
        envs = job["testEnvironments"]
        old = info["originals"]
        if [e["terminal"] for e in envs] != [e["terminal"] for e in old]:
            raise ValueError("请逐一匹配原单的终端类型，不能遗漏或替换终端类型。")
        job["testLoginCount"] = sum(e["testLoginCount"] for e in envs)
        job["hasTestLogin"] = bool(job["testLoginCount"])
        proof = preflight.require(db, p["projectId"], p["productId"], body.environmentIds, body.agentId)
        auth = None
        if p["kind"] in ("api", "stress") or (p["kind"] == "mixed" and p.get("apiAuth")):
            if not job["target"]:
                raise ValueError("请配置 Web 或 API 目标。")
            if body.apiAuth:
                auth = body.apiAuth.model_dump()
            elif (info["canReuseAuth"] and job["target"] == p.get("target")
                  and body.environmentIds == p.get("environmentIds")
                  and all(a["entry"] == b["entry"] for a, b in zip(old, envs))):
                saved = db.execute("SELECT access FROM ticket_inputs WHERE ticket_id=?", (tid,)).fetchone()
                auth = store.vault.open(saved[0]).get("auth") if saved else None
            if not auth:
                raise ValueError("请为本次接口目标重新填写鉴权方式及凭据。")
            job["apiAuth"] = {k: v for k,v in auth.items() if k in ("type","header") and v}
        elif body.apiAuth:
            raise ValueError("此回归单不需要接口鉴权。")
        dbs = [d for d in connections.for_ticket(db, store.vault, p["projectId"]) if d["id"] in body.databaseIds]
        if len(dbs) != len(body.databaseIds):
            raise ValueError("所选数据库不属于当前项目、已停用或重复。")
        job["databases"] = [summary(d) for d in dbs]
        proof = execution_proof(db, job, proof)
        job["regression"] = dict(revision=body.revision, sourceReviewId=review["id"], actor=actor,
            confirmedAt=stamp, total=len(rows), smoke=info["smoke"], manual=info["manual"],
            terminalMap=[dict(source=a["id"], target=b["id"]) for a,b in zip(old,envs)])
        event = {"at": stamp, "text": f"{actor} 已确认环境和业务写入范围，沿用 QA-{tid:04d} 的需求与用例评审，等待执行。"}
        child = db.execute("""INSERT INTO tickets(submission,payload,created,updated,events,dispatchPhase,dispatchReady)
            VALUES(?,?,?,?,?,'execute',?)""", (key,quality.encode(job),stamp,stamp,quality.encode([event]),stamp)).lastrowid
        db.execute("INSERT INTO ticket_regressions VALUES(?,?,?,?,?)", (child,tid,quality.encode(rows),review["document"],proof))
        db.execute("INSERT INTO ticket_inputs VALUES(?,?,?)", (child,signature,store.vault.seal(dict(auth=auth,databases=dbs))))
        db.execute("INSERT OR IGNORE INTO product_versions(product_id,name) VALUES(?,?)", (p["productId"],body.version))
        db.execute("INSERT INTO ticket_submitters SELECT ?,account_id FROM ticket_submitters WHERE ticket_id=?", (child,tid))
        db.execute("""INSERT INTO requirement_reviews(ticket_id,run,digest,document,created) VALUES(?,?,?,?,?)""",
                   (child,f"inherited-{tid}-{review['id']}",review["digest"],review["document"],review["created"]))
        db.execute("INSERT INTO qa_review_context(ticket,coverage) SELECT ?,coverage FROM qa_review_context WHERE ticket=?", (child,tid))
        casework.persist(db, child, 0, {"cases": rows})
        db.execute("""INSERT INTO qa_approvals(ticket,code,signature,decision,at,source)
                    SELECT ?,code,signature,decision,at,'inherited' FROM qa_approvals WHERE ticket=?""", (child,tid))
        quality.gate(db,child,rows)
        return public(db,quality.ticket_row(db,child))


def frozen(db, job):
    row = db.execute("SELECT * FROM ticket_regressions WHERE ticket=?", (job["id"],)).fetchone()
    if not row:
        raise ValueError("回归快照缺失，请从原单重新发起回归。")
    _, check = preflight.context(db, job["projectId"],job["productId"],job["environmentIds"],job["agentId"])
    if execution_proof(db, job, check) != row["proof"]:
        raise ValueError("环境、账号、数据库或执行器已变化，请选择「复用已有用例回归」重新确认。")
    definitions = json.loads(row["definitions"])
    quality.gate(db,job["id"],definitions)
    return definitions, json.loads(row["review"])
