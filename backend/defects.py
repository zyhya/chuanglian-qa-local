"""Independent defect workflow. Never write back into reports or case outcomes."""

import json
import re

from . import quality as q

SEVERITIES = ("致命", "严重", "一般", "轻微")
PENDING_SEVERITY = "待评估"

STATES = dict(
    draft="待确认",
    open="待分配",
    assigned="待处理",
    ready="待复测",
    retest="复测中",
    verified="待关闭",
    closed="已关闭",
)
FIELDS = dict(
    title="标题",
    preconditions="前置条件",
    steps="复现步骤",
    expected="预期结果",
    actual="实际结果",
    evidence="证据",
    data="测试数据/记录",
    severity="严重程度",
    environment="环境/版本",
    module="测试模块",
    reporter="提出人",
)
ISSUES = """CREATE TABLE IF NOT EXISTS qa_issues(
    id INTEGER PRIMARY KEY, ticket INTEGER NOT NULL REFERENCES tickets(id), product INTEGER REFERENCES products(id),
    parent INTEGER REFERENCES qa_issues(id), record TEXT NOT NULL, state TEXT NOT NULL, external TEXT NOT NULL DEFAULT '',
    origin_ref TEXT, number TEXT, handler TEXT NOT NULL DEFAULT '', resolution TEXT NOT NULL DEFAULT '',
    fix_version TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL DEFAULT 0,
    UNIQUE(ticket,origin_ref,number))"""
SOURCES = """CREATE TABLE IF NOT EXISTS qa_issue_sources(
    ticket INTEGER REFERENCES tickets(id), ref TEXT, code TEXT, issue INTEGER NOT NULL REFERENCES qa_issues(id),
    snapshot TEXT NOT NULL, PRIMARY KEY(ticket,ref,code,issue))"""


def setup(db):
    # Older tickets may have no product. Several distinct findings may refer to the same failure.
    foreign_keys = db.execute("PRAGMA foreign_keys").fetchone()[0]
    db.execute("PRAGMA foreign_keys=OFF")
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute(ISSUES)
        db.execute(SOURCES)
        if "revision" not in {r[1] for r in db.execute("PRAGMA table_info(qa_issues)")}:
            db.execute(ISSUES.replace("qa_issues(", "qa_issues_new(", 1))
            db.execute("""INSERT INTO qa_issues_new(id,ticket,product,parent,record,state,external)
                          SELECT id,ticket,product,parent,record,state,external FROM qa_issues""")
            db.execute(SOURCES.replace("qa_issue_sources(", "qa_issue_sources_new(", 1))
            db.execute(
                "INSERT INTO qa_issue_sources_new SELECT * FROM qa_issue_sources"
            )
            for name in ("qa_issues", "qa_issue_sources"):
                db.execute(f"DROP TABLE {name}")
                db.execute(f"ALTER TABLE {name}_new RENAME TO {name}")
        db.execute(
            "CREATE INDEX IF NOT EXISTS qa_source_issue ON qa_issue_sources(issue)"
        )
        db.execute(
            """UPDATE qa_issues
               SET record=json_set(record,'$.reporter','平台')
               WHERE coalesce(json_extract(record,'$.reporter'),'')=''"""
        )
        db.execute("""CREATE TABLE IF NOT EXISTS qa_issue_events(
            id INTEGER PRIMARY KEY, issue INTEGER NOT NULL REFERENCES qa_issues(id), at INTEGER NOT NULL,
            actor TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL, previous TEXT NOT NULL, state TEXT NOT NULL)""")
        db.execute(
            "CREATE INDEX IF NOT EXISTS qa_event_issue ON qa_issue_events(issue,id)"
        )
        db.commit()
    finally:
        db.rollback()
        db.execute(f"PRAGMA foreign_keys={foreign_keys}")


def transition(db, issue, actor, action, state, detail, **changes):
    if not changes.keys() <= {
        "handler",
        "record",
        "external",
        "resolution",
        "fix_version",
    }:
        raise ValueError("无效的缺陷字段")
    values = {**changes, "state": state, "revision": issue["revision"] + 1}
    assignments = ",".join(k + "=?" for k in values)
    updated = db.execute(
        f"UPDATE qa_issues SET {assignments} WHERE id=? AND revision=?",
        (*values.values(), issue["id"], issue["revision"]),
    )
    if not updated.rowcount:
        raise ValueError("缺陷已更新，请刷新后重试")
    db.execute(
        """INSERT INTO qa_issue_events(issue,at,actor,action,detail,previous,state)
                  VALUES(?,?,?,?,?,?,?)""",
        (issue["id"], q.stamp(), actor, action, detail, issue["state"], state),
    )


def batch_ref(db, tid, batch):
    return (
        f"b{batch}" if batch > 0 else f"t{-batch}" if batch else q.primary_ref(db, tid)
    )


def source_record(target, source):
    d, o = source.get("definition") or {}, source.get("outcome") or {}
    return dict(
        module=d.get("测试模块", ""),
        title=d.get("用例标题") or o.get("title") or source.get("code"),
        version=target.get("version"),
        environments=target.get("testEnvironments") or [],
        environmentIds=target.get("environmentIds") or [],
        steps=d.get("操作步骤") or o.get("steps", ""),
        preconditions=d.get("前置条件", ""),
        expected=o.get("expected_result") or d.get("预期结果", ""),
        actual=o.get("actual_result") or o.get("reason", ""),
        evidence=o.get("evidence", []),
        data=d.get("测试数据") or o.get("test_data", ""),
        severity=PENDING_SEVERITY,
        reporter="平台",
    )


def insert(db, tid, ref, product, record, number=None):
    parent = db.execute(
        "SELECT r.issue FROM qa_targets g JOIN qa_retests r ON r.id=g.retest WHERE g.run=?",
        (int(ref[1:]) if ref.startswith("b") else 0,),
    ).fetchone()
    return db.execute(
        "INSERT INTO qa_issues(ticket,product,parent,record,state,origin_ref,number) VALUES(?,?,?,?,?,?,?)",
        (
            tid,
            product,
            parent[0] if parent else None,
            q.encode(record),
            "draft",
            ref,
            number,
        ),
    ).lastrowid


def original_issue(db, tid, run, codes):
    """A failure of a mandatory retest is a result on the original, not a new regression."""
    if not codes or not run:
        return None
    group = db.execute(
        """SELECT r.issue, g.items FROM qa_targets g JOIN qa_retests r ON r.id=g.retest
                            WHERE g.run=? AND r.ticket=?""",
        (run, tid),
    ).fetchone()
    if group:
        original = {
            item["code"]
            for item in json.loads(group["items"])
            if any(source["kind"] == "original" for source in item["sources"])
        }
        if set(codes) <= original:
            return group["issue"]
    return None


def sync(db, tid, batch, records):
    """Join on a stable attempt, not the moving batch=0. Replayed reports never reset a workflow."""
    ref = batch_ref(db, tid, batch)
    saved = db.execute(
        "SELECT metadata,rows FROM qa_report_cases WHERE ticket=? AND ref=?", (tid, ref)
    ).fetchone()
    if saved:
        target = json.loads(saved["metadata"])
        sources = {c["code"]: c for c in json.loads(saved["rows"])}
    else:
        payload = json.loads(q.ticket_row(db, tid)["payload"])
        target = {
            k: payload.get(k)
            for k in (
                "productId",
                "version",
                "testEnvironments",
                "environmentIds",
                "kind",
            )
        }
        sources = {}
        if batch > 0:
            group = db.execute(
                "SELECT target FROM qa_targets WHERE run=?", (batch,)
            ).fetchone()
            if group:
                target = json.loads(group[0])
            run = db.execute(
                "SELECT definitions,outcomes FROM case_runs WHERE id=? AND ticket_id=?",
                (batch, tid),
            ).fetchone()
            if run:
                defs = {d["用例编号"]: d for d in json.loads(run["definitions"])}
                sources = {
                    o["case_id"]: dict(
                        code=o["case_id"], definition=defs.get(o["case_id"]), outcome=o
                    )
                    for o in json.loads(run["outcomes"])
                }
    product = target.get("productId")
    for raw in records:
        number = raw["缺陷编号"]
        linked = db.execute(
            "SELECT * FROM qa_issues WHERE ticket=? AND origin_ref=? AND number=?",
            (tid, ref, number),
        ).fetchone()
        value = raw.get("用例编号") or []
        codes = (
            value if isinstance(value, list) else re.split(r"[,，、;；\s]+", str(value))
        )
        codes = list(dict.fromkeys(str(x).strip() for x in codes if str(x).strip()))
        if not linked and batch > 0 and original_issue(db, tid, batch, codes):
            # Keep the native report in ticket_defects. It is accessible via the retest batch.
            continue
        if not linked:
            for code in codes:
                linked = db.execute(
                    """SELECT i.* FROM qa_issue_sources s JOIN qa_issues i ON i.id=s.issue
                    WHERE s.ticket=? AND s.ref=? AND s.code=? AND i.number IS NULL AND i.product IS ?
                    ORDER BY i.id LIMIT 1""",
                    (tid, ref, code, product),
                ).fetchone()
                if linked:
                    break
        first = sources.get(codes[0], {}) if codes else {}
        record = source_record(target, first)
        record.update({key: raw[name] for key, name in FIELDS.items() if raw.get(name)})
        if raw.get("严重程度判定依据"):
            record["severityReason"] = raw["严重程度判定依据"]
        if raw.get("evidence_details"):
            record["evidenceDetails"] = raw["evidence_details"]
        if linked:
            iid = linked["id"]
            if not linked["number"] or (
                linked["state"] == "draft"
                and not db.execute(
                    "SELECT 1 FROM qa_issue_events WHERE issue=? AND action='save'",
                    (iid,),
                ).fetchone()
            ):
                if linked["state"] != "draft":
                    record.update(json.loads(linked["record"]))
                if linked["number"] != number or q.encode(record) != linked["record"]:
                    db.execute(
                        "UPDATE qa_issues SET origin_ref=?,number=?,record=?,revision=revision+1 WHERE id=?",
                        (ref, number, q.encode(record), iid),
                    )
        else:
            iid = insert(db, tid, ref, product, record, number)
        for code in codes:
            source = sources.get(code)
            if not source:
                entry = db.execute(
                    "SELECT definition FROM ticket_cases WHERE ticket_id=? AND code=?",
                    (tid, code),
                ).fetchone()
                source = dict(
                    code=code,
                    definition=json.loads(entry[0]) if entry else None,
                    outcome=dict(
                        case_id=code,
                        actual_result=raw.get("实际结果", ""),
                        status="未通过",
                    ),
                )
            added = db.execute(
                "INSERT OR IGNORE INTO qa_issue_sources VALUES(?,?,?,?,?)",
                (tid, ref, code, iid, q.encode(source | {"target": target})),
            )
            if added.rowcount and linked and linked["state"] == "verified":
                linked = db.execute(
                    "SELECT * FROM qa_issues WHERE id=?", (iid,)
                ).fetchone()
                if linked["state"] == "verified":
                    transition(
                        db,
                        linked,
                        "系统",
                        "link",
                        "ready" if linked["handler"] else "open",
                        f"新增必跑用例 {code}，需重新复测",
                    )


def backfill(db):
    for tid, batch in db.execute(
        "SELECT DISTINCT ticket_id,batch FROM ticket_defects"
    ).fetchall():
        ref = batch_ref(db, tid, batch)
        rows = db.execute(
            """SELECT d.record FROM ticket_defects d LEFT JOIN qa_issues i
            ON i.ticket=d.ticket_id AND i.origin_ref=? AND i.number=d.code
            WHERE d.ticket_id=? AND d.batch=? AND i.id IS NULL""",
            (ref, tid, batch),
        ).fetchall()
        if rows:
            sync(db, tid, batch, [json.loads(r[0]) for r in rows])


def number(row):
    return row["number"] or f"QA-{row['ticket']:04d}-MAN-{row['id']:03d}"


def _text(value):
    if isinstance(value, list):
        return "\n".join(_text(item) for item in value)
    if value is None:
        return ""
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def severity_rank(value):
    label = _text(value).strip().lower()
    if not label or label == PENDING_SEVERITY:
        return 5
    if re.search(r"致命|紧急|阻断|\bs1\b|\bp0\b|critical|blocker", label):
        return 1
    if re.search(r"严重|高|\bs2\b|\bp1\b|major|high", label):
        return 2
    if re.search(r"轻微|建议|低|\bs4\b|\bp3\b|minor|low|trivial", label):
        return 4
    return 3


def export_rows(db, tid, *, query="", state="", severity="", order=""):
    primary = q.primary_ref(db, tid)
    raw = {
        (
            (batch_ref(db, tid, r["batch"]) if r["batch"] else primary),
            r["code"],
        ): json.loads(r["record"])
        for r in db.execute("SELECT * FROM ticket_defects WHERE ticket_id=?", (tid,))
    }
    needle = _text(query).strip().lower()
    state_filter = _text(state).strip()
    if state_filter and state_filter not in STATES:
        state_filter = next((key for key, label in STATES.items() if label == state_filter), state_filter)
    severity_filter = _text(severity).strip()
    order_filter = _text(order).strip()
    entries = []
    for i in db.execute(
        """SELECT i.*, (SELECT detail FROM qa_issue_events WHERE issue=i.id AND state='closed'
                         ORDER BY id DESC LIMIT 1) AS closure
           FROM qa_issues i WHERE i.ticket=? ORDER BY i.id DESC""",
        (tid,),
    ):
        sources = db.execute(
            "SELECT ref,code FROM qa_issue_sources WHERE issue=? ORDER BY rowid",
            (i["id"],),
        ).fetchall()
        ref = i["origin_ref"] or (sources[0]["ref"] if sources else primary)
        batch = (
            int(ref[1:])
            if ref.startswith("b")
            else -int(ref[1:])
            if ref.startswith("t") and ref != primary
            else 0
        )
        record = json.loads(i["record"])
        display_severity = _text(record.get("severity")).strip() or PENDING_SEVERITY
        if state_filter and i["state"] != state_filter:
            continue
        if severity_filter and display_severity != severity_filter:
            continue
        bug = raw.get((ref, i["number"]), {}).copy()
        bug.update({name: record[k] for k, name in FIELDS.items() if k in record})
        if record.get("severityReason"):
            bug["严重程度判定依据"] = record["severityReason"]
        bug.update(
            发现版本=record.get("version", ""),
            缺陷编号=number(i),
            用例编号="、".join(dict.fromkeys(s["code"] for s in sources)),
            状态=STATES[i["state"]],
            关闭原因=(i["closure"] or "") if i["state"] == "closed" else "",
            处理人=i["handler"],
            修复说明=i["resolution"],
            修复版本=i["fix_version"],
            外部缺陷单=i["external"],
        )
        if not bug.get("环境/版本"):
            bug["环境/版本"] = " · ".join(
                filter(
                    None,
                    [
                        record.get("version"),
                        *[e.get("name") for e in record.get("environments") or []],
                    ],
                )
            )
        if needle and needle not in f"{number(i)} {_text(record.get('title') or bug.get('标题') or '')}".lower():
            continue
        entries.append((display_severity, {"batch": batch, "record": bug}))
    if order_filter in ("high", "low"):
        def sort_key(entry):
            rank = severity_rank(entry[0])
            if rank == 5:
                return (1, 0)
            return (0, rank if order_filter == "high" else -rank)
        entries.sort(key=sort_key)
    return [entry for _, entry in entries]
