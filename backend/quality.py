"""Reviewed case revisions, product suites and immutable execution sources."""

import json
import re
import time
from collections import Counter
from contextlib import closing, contextmanager
from hashlib import sha256
from uuid import uuid4

from . import casefiles, execution_reports, requirement_qa


def encode(v):
    return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(v):
    return sha256(encode(v).encode()).hexdigest()


def stamp():
    return time.time_ns() // 1_000_000


@contextmanager
def transaction(store, write=False):
    with closing(store.connect()) as db:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db
        db.commit()


def setup(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS qa_design_drafts(
      ticket INTEGER REFERENCES tickets(id),code TEXT,definition TEXT NOT NULL,PRIMARY KEY(ticket,code));
    CREATE TABLE IF NOT EXISTS qa_approvals(
      ticket INTEGER REFERENCES tickets(id), code TEXT, signature TEXT NOT NULL, decision TEXT NOT NULL,
      at INTEGER NOT NULL, source TEXT NOT NULL DEFAULT 'manual', PRIMARY KEY(ticket,code));
    CREATE TABLE IF NOT EXISTS qa_review_context(
      ticket INTEGER PRIMARY KEY REFERENCES tickets(id), coverage TEXT NOT NULL, checkpoint TEXT NOT NULL DEFAULT '');
    CREATE TABLE IF NOT EXISTS qa_library(
      id INTEGER PRIMARY KEY, product INTEGER NOT NULL REFERENCES products(id), ticket INTEGER REFERENCES tickets(id),
      code TEXT NOT NULL, UNIQUE(product,ticket,code));
    CREATE TABLE IF NOT EXISTS qa_revisions(
      id INTEGER PRIMARY KEY, item INTEGER NOT NULL REFERENCES qa_library(id), version INTEGER NOT NULL,
      signature TEXT NOT NULL, definition TEXT NOT NULL, terminals TEXT NOT NULL, tags TEXT NOT NULL,
      source TEXT NOT NULL, created INTEGER NOT NULL, UNIQUE(item,version), UNIQUE(item,signature));
    CREATE TABLE IF NOT EXISTS qa_suites(
      id INTEGER PRIMARY KEY, product INTEGER NOT NULL REFERENCES products(id), name TEXT NOT NULL,
      version INTEGER NOT NULL, members TEXT NOT NULL, UNIQUE(product,name));
    CREATE TABLE IF NOT EXISTS qa_releases(
      id INTEGER PRIMARY KEY, version_id INTEGER NOT NULL UNIQUE REFERENCES product_versions(id),
      published INTEGER NOT NULL, updated INTEGER NOT NULL, token TEXT NOT NULL, summary TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS qa_release_members(
      release INTEGER REFERENCES qa_releases(id), item INTEGER REFERENCES qa_library(id),
      revision INTEGER NOT NULL REFERENCES qa_revisions(id), signature TEXT NOT NULL,
      PRIMARY KEY(release,item));
    CREATE TABLE IF NOT EXISTS qa_case_heads(
      item INTEGER PRIMARY KEY REFERENCES qa_library(id), revision INTEGER NOT NULL REFERENCES qa_revisions(id),
      release INTEGER REFERENCES qa_releases(id));
    CREATE TABLE IF NOT EXISTS qa_case_aliases(
      product INTEGER NOT NULL REFERENCES products(id), module TEXT NOT NULL, code TEXT NOT NULL,
      item INTEGER NOT NULL REFERENCES qa_library(id), PRIMARY KEY(product,module,code));
    CREATE TABLE IF NOT EXISTS qa_review_needed(revision INTEGER PRIMARY KEY REFERENCES qa_revisions(id));
    CREATE TABLE IF NOT EXISTS qa_case_imports(product INTEGER REFERENCES products(id),
      token TEXT NOT NULL, summary TEXT NOT NULL, PRIMARY KEY(product,token));
    CREATE TABLE IF NOT EXISTS qa_ticket_functions(
      ticket INTEGER NOT NULL REFERENCES tickets(id), feature_id TEXT NOT NULL,
      parent_id TEXT NOT NULL DEFAULT '', feature_point TEXT NOT NULL,
      source_type TEXT NOT NULL DEFAULT '', source_ref TEXT NOT NULL DEFAULT '',
      risk_level TEXT NOT NULL DEFAULT '', paths TEXT NOT NULL DEFAULT '{}',
      declared_status TEXT NOT NULL DEFAULT 'uncovered', uncovered_reason TEXT NOT NULL DEFAULT '',
      sort_order INTEGER NOT NULL DEFAULT 0, updated INTEGER NOT NULL,
      PRIMARY KEY(ticket,feature_id));
    CREATE TABLE IF NOT EXISTS qa_ticket_case_functions(
      ticket INTEGER NOT NULL REFERENCES tickets(id), feature_id TEXT NOT NULL, code TEXT NOT NULL,
      source TEXT NOT NULL DEFAULT 'matrix', updated INTEGER NOT NULL,
      PRIMARY KEY(ticket,feature_id,code));
    CREATE TABLE IF NOT EXISTS qa_ticket_case_imports(
      ticket INTEGER NOT NULL REFERENCES tickets(id), token TEXT NOT NULL, summary TEXT NOT NULL,
      PRIMARY KEY(ticket,token));
    CREATE INDEX IF NOT EXISTS qa_ticket_case_functions_code
      ON qa_ticket_case_functions(ticket,code);
    CREATE INDEX IF NOT EXISTS qa_revision_signatures ON qa_revisions(signature);
    CREATE TABLE IF NOT EXISTS qa_report_targets(
      ticket INTEGER REFERENCES tickets(id), ref TEXT, target TEXT NOT NULL, PRIMARY KEY(ticket,ref));
    CREATE TABLE IF NOT EXISTS qa_report_cases(
      ticket INTEGER REFERENCES tickets(id), ref TEXT, metadata TEXT NOT NULL, rows TEXT NOT NULL, PRIMARY KEY(ticket,ref));
    CREATE TABLE IF NOT EXISTS qa_retests(
      id INTEGER PRIMARY KEY, ticket INTEGER NOT NULL REFERENCES tickets(id), issue INTEGER NOT NULL REFERENCES qa_issues(id),
      request TEXT NOT NULL, signature TEXT NOT NULL, scope TEXT NOT NULL, created INTEGER NOT NULL, UNIQUE(ticket,request));
    CREATE TABLE IF NOT EXISTS qa_targets(
      run INTEGER PRIMARY KEY REFERENCES case_runs(id), retest INTEGER NOT NULL REFERENCES qa_retests(id),
      target TEXT NOT NULL, items TEXT NOT NULL);
    """)
    if "source" not in {r[1] for r in db.execute("PRAGMA table_info(qa_approvals)")}:
        db.execute("ALTER TABLE qa_approvals ADD COLUMN source TEXT NOT NULL DEFAULT 'manual'")
    if any(
        r[1] == "ticket" and r[3] for r in db.execute("PRAGMA table_info(qa_library)")
    ):
        # Earlier schemas required a ticket for every item. File imports have their own provenance.
        foreign_keys = db.execute("PRAGMA foreign_keys").fetchone()[0]
        db.execute("PRAGMA foreign_keys=OFF")
        try:
            db.execute("BEGIN IMMEDIATE")
            if any(
                r[1] == "ticket" and r[3]
                for r in db.execute("PRAGMA table_info(qa_library)")
            ):
                db.execute("""CREATE TABLE qa_library_new(id INTEGER PRIMARY KEY,
                    product INTEGER NOT NULL REFERENCES products(id), ticket INTEGER REFERENCES tickets(id),
                    code TEXT NOT NULL, UNIQUE(product,ticket,code))""")
                db.execute(
                    "INSERT INTO qa_library_new SELECT id,product,ticket,code FROM qa_library"
                )
                db.execute("DROP TABLE qa_library")
                db.execute("ALTER TABLE qa_library_new RENAME TO qa_library")
            db.commit()
        finally:
            db.rollback()
            db.execute(f"PRAGMA foreign_keys={foreign_keys}")


def ticket_row(db, tid):
    row = db.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    if not row:
        raise KeyError(tid)
    return row


def semantic(row):
    return {
        k: v
        for k, v in row.items()
        if k not in ("用例编号", "用例状态", "截图证据", "实际结果", "执行证据")
    }


def signature(row):
    return digest(semantic(row))


def remark_text(remark) -> str:
    if isinstance(remark, list):
        return "\n".join(str(item) for item in remark)
    return "" if remark is None else str(remark)


def smoke_marked(remark) -> bool:
    return remark_text(remark).startswith("【冒烟】")


def with_smoke_flag(remark, enabled: bool) -> str:
    """Toggle the workflow smoke marker while preserving the rest of the note."""
    marker = "【冒烟】"
    text = remark_text(remark)
    marked = smoke_marked(text)
    if enabled:
        return text if marked else marker + text
    return text[len(marker):] if marked else text


def active(db, tid):
    return bool(
        db.execute(
            """SELECT 1 FROM tickets WHERE id=? AND status IN ('queued','running')
        UNION ALL SELECT 1 FROM case_runs WHERE ticket_id=? AND status IN ('queued','running')""",
            (tid, tid),
        ).fetchone()
    )


def answers(db, tid):
    row = db.execute(
        "SELECT document FROM requirement_reviews WHERE ticket_id=? ORDER BY id DESC LIMIT 1",
        (tid,),
    ).fetchone()
    doc = json.loads(row[0]) if row else {}
    return doc.get("questions", [])


def question_applies(definition, question):
    basis = encode(
        [definition.get(k) for k in ("需求依据", "需求答疑", "关联答疑", "备注")]
    )
    return bool(re.search(
        r"(?<![A-Za-z0-9_-])" + re.escape(question["id"]) + r"(?![A-Za-z0-9_-])", basis
    )) or definition["用例编号"] in (question.get("case_ids") or [])


def approval_token(definition, questions):
    linked = [
        (q["id"], q.get("decision"), q.get("status"))
        for q in questions if question_applies(definition, q)
    ]
    return digest([signature(definition), digest(sorted(linked))])


def working_definitions(db, tid):
    rows = {
        row["code"]: json.loads(row["definition"])
        for row in db.execute(
            "SELECT code,definition FROM ticket_cases WHERE ticket_id=? ORDER BY rowid",
            (tid,),
        )
    }
    rows.update(
        {
            row["code"]: json.loads(row["definition"])
            for row in db.execute(
                "SELECT code,definition FROM qa_design_drafts WHERE ticket=? ORDER BY rowid",
                (tid,),
            )
        }
    )
    return rows


def save_drafts(db, tid, definitions):
    db.executemany(
        """INSERT INTO qa_design_drafts VALUES(?,?,?) ON CONFLICT(ticket,code)
        DO UPDATE SET definition=excluded.definition""",
        [(tid, d["用例编号"], encode(d)) for d in definitions],
    )


def review_rows(db, tid):
    answer = answers(db, tid)
    approvals = {
        r["code"]: r
        for r in db.execute("SELECT * FROM qa_approvals WHERE ticket=?", (tid,))
    }
    rows = []
    for code, definition in working_definitions(db, tid).items():
        token = approval_token(definition, answer)
        approved = approvals.get(code)
        decision = (
            approved["decision"]
            if approved and approved["signature"] == token
            else "pending"
        )
        rows.append(
            dict(code=code, definition=definition, token=token, decision=decision,
                 reviewSource=approved["source"] if decision == "approved" else "")
        )
    return rows


def requires_review(db, tid):
    # Legacy submissions without product ownership keep their historical execution contract.
    return bool(json.loads(ticket_row(db, tid)["payload"]).get("productId"))


def gate(db, tid, definitions=None):
    if not requires_review(db, tid):
        return
    current = {r["code"]: r for r in review_rows(db, tid)}
    if any(u.get("gap") for u in coverage(db, tid)[0]):
        raise ValueError("覆盖评审尚有缺口，请重新核对后执行")
    selected = (
        definitions
        if definitions is not None
        else [r["definition"] for r in current.values()]
    )
    if not selected:
        raise ValueError("尚无可确认的用例")
    selected = list(selected)
    casefiles.check_case_types(json.loads(ticket_row(db, tid)["payload"])["kind"], selected)
    missing = []
    for definition in selected:
        code = definition["用例编号"]
        r = current.get(code)
        if (
            not r
            or r["decision"] != "approved"
            or signature(definition) != signature(r["definition"])
        ):
            missing.append(code)
    if missing:
        raise ValueError("以下用例需完成两轮评审：" + "、".join(missing[:8]))


def record_reviewed_cases(db, tid, definitions):
    questions = answers(db, tid)
    reviewed_at = stamp()
    db.executemany(
        """INSERT INTO qa_approvals(ticket,code,signature,decision,at,source)
        VALUES(?,?,?,'approved',?,'two-rounds')
        ON CONFLICT(ticket,code) DO UPDATE SET signature=excluded.signature,
            decision='approved',at=excluded.at,source=excluded.source
        WHERE qa_approvals.signature<>excluded.signature OR qa_approvals.decision<>'approved'""",
        [(tid, d["用例编号"], approval_token(d, questions), reviewed_at) for d in definitions],
    )


def manually_confirmed(db, tid):
    rows = review_rows(db, tid)
    return bool(rows) and all(row["decision"] == "approved" for row in rows) and bool(
        db.execute(
            "SELECT 1 FROM qa_approvals WHERE ticket=? AND decision='approved' AND source='manual-confirm' LIMIT 1",
            (tid,),
        ).fetchone()
    )


def manual_confirm(db, tid, actor, note=""):
    """Record a human override after the reviewer explicitly confirms known gaps."""
    from . import review_preflight

    ticket = ticket_row(db, tid)
    if json.loads(ticket["payload"]).get("sourceTicketId"):
        raise ValueError("回归单沿用来源提测单的用例，请在来源提测单处理。")
    if active(db, tid):
        raise ValueError("请等待本单当前任务结束后再确认。")
    rows = review_rows(db, tid)
    pending = [row for row in rows if row["decision"] != "approved"]
    units, _ = coverage(db, tid)
    gaps = [unit for unit in units if unit.get("gap")]
    if not pending and not gaps:
        raise ValueError("当前没有待评审用例或覆盖缺口。")
    moment = stamp()
    answers_now = answers(db, tid)
    for row in pending:
        definition = row["definition"]
        db.execute(
            """INSERT INTO ticket_cases(ticket_id,code,definition) VALUES(?,?,?)
               ON CONFLICT(ticket_id,code) DO UPDATE SET definition=excluded.definition,outcome=NULL""",
            (tid, row["code"], encode(definition)),
        )
        db.execute(
            """INSERT OR REPLACE INTO qa_approvals(ticket,code,signature,decision,at,source)
               VALUES(?,?,?,'approved',?,'manual-confirm')""",
            (tid, row["code"], approval_token(definition, answers_now), moment),
        )
    if pending:
        db.execute("DELETE FROM qa_design_drafts WHERE ticket=?", (tid,))
    for unit in gaps:
        unit["gap"] = False
        unit["manuallyConfirmed"] = {
            "by": str(actor), "at": moment, "note": str(note or "")[:2000],
            "originalReason": str(unit.get("title") or unit.get("reason") or "")[:4000],
        }
    checkpoint = f"manual-{uuid4().hex[:12]}"
    db.execute(
        "UPDATE qa_review_context SET coverage=?,checkpoint=? WHERE ticket=?",
        (encode(units), checkpoint, tid),
    )
    db.execute("DELETE FROM pending_case_review WHERE ticket_id=?", (tid,))
    db.execute("UPDATE qa_review_state SET scope='' WHERE ticket=?", (tid,))
    revision = uuid4().hex
    db.execute(
        """INSERT INTO review_preflights(ticket,checkpoint,batch,revision,fingerprint,manual)
           VALUES(?,?,?,?,'','[]') ON CONFLICT(ticket) DO UPDATE SET
             checkpoint=excluded.checkpoint,batch=excluded.batch,revision=excluded.revision,
             fingerprint='',manual='[]',started=NULL,worker=NULL,passed=NULL""",
        (tid, checkpoint, None, revision),
    )
    text = f"已人工确认通过评审，等待开发交付并开始测试。操作账号 {actor}，确认待评审用例 {len(pending)} 条、覆盖缺口 {len(gaps)} 项。"
    result = {
        "awaitingQA": True, "note": text, "files": [],
        "reviewPreflight": {"state": "awaiting_start", "revision": revision, "checks": []},
    }
    db.execute(
        """UPDATE tickets SET status='blocked',dispatchPhase='review',dispatchCheckpoint='',dispatchReady=0,
           lease=NULL,heartbeat=NULL,updated=?,result=?,events=json_insert(events,'$[#]',json(?)) WHERE id=?""",
        (moment, encode(result), encode({"at": moment, "text": text, "manualReview": {"actor": str(actor), "cases": [row["code"] for row in pending], "gaps": len(gaps), "note": str(note or "")[:2000]}}), tid),
    )
    return {"confirmed": True, "cases": [row["code"] for row in pending], "gaps": len(gaps), "state": "awaiting_start"}


def coverage(db, tid):
    row = db.execute(
        "SELECT coverage,checkpoint FROM qa_review_context WHERE ticket=?", (tid,)
    ).fetchone()
    return (json.loads(row[0]), row[1]) if row else ([], "")


def coverage_summary(units):
    methods = {}
    for unit in units:
        if not isinstance(unit, dict):
            continue
        for point in unit.get("points", []):
            if not isinstance(point, dict):
                continue
            for method in point.get("methods", []):
                if not isinstance(method, dict):
                    continue
                key = (
                    method.get("itemId"), method.get("ruleId"), method.get("method"),
                    method.get("condition"), method.get("expected"),
                )
                value = methods.setdefault(key, dict(method) | {"caseIds": set()})
                value["caseIds"].update(method.get("caseIds", []))
    methods = [dict(method, caseIds=sorted(method["caseIds"])) for method in methods.values()]
    missing = [
        {
            "ruleId": method.get("ruleId", ""), "method": method.get("method", ""),
            "itemId": method.get("itemId", ""), "condition": method.get("condition", ""),
            "expected": method.get("expected", ""),
        }
        for method in methods if not method.get("caseIds")
    ]
    return {
        "units": len([unit for unit in units if isinstance(unit, dict)]),
        "rules": len({method.get("ruleId", "") for method in methods if method.get("ruleId")}),
        "methods": len({method.get("method", "") for method in methods if method.get("method")}),
        "conditions": len(methods),
        "coveredConditions": sum(bool(method.get("caseIds")) for method in methods),
        "missingConditions": missing,
    }


def coverage_point(rule, point, analysis_index=None):
    links = list(point.get("assertions", []))
    dimensions = []
    labels = {"normal": "正常", "boundary": "边界", "invalid": "异常", "state": "状态",
              "permission": "权限", "pagination": "分页", "recovery": "恢复"}
    for axis, detail in point.get("dimensions", {}).items():
        for variant in detail.get("variants", []):
            links.extend(variant["assertions"])
            dimensions.append({"axis": labels.get(axis, axis), "value": str(variant["value"]),
                               "caseIds": list(dict.fromkeys(a["case_id"] for a in variant["assertions"]))})
    grouped = {}
    for item in point.get("method_coverage", []):
        if not isinstance(item, dict):
            continue
        key = (item.get("rule_id"), item.get("method"), item.get("item_id"))
        grouped.setdefault(key, set()).add(item.get("case_id"))
    methods = []
    for (rule_id, method, item_id), case_ids in grouped.items():
        detail = (analysis_index or {}).get(item_id, {})
        methods.append({
            "ruleId": rule_id, "method": method, "itemId": item_id,
            "condition": detail.get("condition", ""), "expected": detail.get("expected", ""),
            "caseIds": sorted(code for code in case_ids if code),
        })
    return {"rule": rule, "caseIds": list(dict.fromkeys(a["case_id"] for a in links)),
            "analysisRuleIds": list(point.get("analysis_rule_ids", [])),
            "methods": methods, "dimensions": dimensions}


def capture_coverage(db, tid, contract, audit, analysis=None):
    if not isinstance(audit, dict):
        audit = {}
    analysis_index = {}
    if isinstance(analysis, dict):
        for rule in analysis.get("rules", []):
            if not isinstance(rule, dict):
                continue
            for method in rule.get("methods", []):
                if not isinstance(method, dict):
                    continue
                for item in method.get("items", []):
                    if isinstance(item, dict) and isinstance(item.get("id"), str):
                        analysis_index[item["id"]] = {
                            "condition": item.get("condition", ""),
                            "expected": item.get("expected", ""),
                        }
    units = {
        u["id"]: u
        for u in audit.get("units", [])
        if isinstance(u, dict) and u.get("id")
    }
    result = []
    sources = [] if contract.get("design_scope") == "smoke" else contract.get("units", [])
    for source in sources:
        unit = units.get(source["id"], {})
        points = [coverage_point(p.get("rule", ""), p, analysis_index) for p in unit.get("points", [])]
        result.append(
            {
                "id": source["id"],
                "title": source.get("title", source["id"]),
                "rules": [p["rule"] for p in points],
                "points": points,
                "caseIds": list(dict.fromkeys(code for point in points for code in point["caseIds"])),
                "excluded": bool(unit.get("excluded")),
            }
        )
    originals = audit.get("original_review", {}).get("files", []) if contract.get("original_review") else []
    for source in originals:
        points = [
            coverage_point(f"{rule['locator']} {rule['excerpt']}", rule, analysis_index)
            for rule in source["rules"] if rule["status"] == "covered"
        ]
        if points:
            result.append({"id": "original/" + source["path"], "title": "原始资料 · " + source["path"],
                           "points": points, "rules": [p["rule"] for p in points],
                           "caseIds": list(dict.fromkeys(code for p in points for code in p["caseIds"]))})
    for message in audit.get("unresolved_gaps", []):
        result.append(
            {
                "id": f"gap-{len(result)}",
                "title": str(message),
                "rules": [],
                "caseIds": [],
                "gap": True,
            }
        )
    db.execute(
        """INSERT INTO qa_review_context(ticket,coverage) VALUES(?,?)
        ON CONFLICT(ticket) DO UPDATE SET coverage=excluded.coverage WHERE coverage<>excluded.coverage""",
        (tid, encode(result)),
    )


def review(db, tid, rows, action, resume, store=None):
    ticket = ticket_row(db, tid)
    if json.loads(ticket["payload"]).get("sourceTicketId"):
        raise ValueError("回归单沿用已冻结的用例，请在来源提测单修改。")
    if active(db, tid):
        raise ValueError("请等待本单当前任务完成")
    if action == "resume":
        if rows:
            raise ValueError("继续执行使用本轮已评审的用例")
        resume = True
    if action == "revise":
        pending = [r for r in review_rows(db, tid) if r["decision"] != "approved"]
        if rows or resume or not pending:
            raise ValueError("本单没有待重新评审的设计")
        if store is not None:
            from . import review_incremental

            previous_result = json.loads(ticket["result"] or "{}")
            scope = review_incremental.freeze_scope(
                store, db, tid, previous_result.get("reviewBatch")
            )
            if scope is not None:
                if reason := requirement_qa.execution_block(db, tid):
                    raise ValueError(reason)
                moment = stamp()
                db.execute(
                    "UPDATE qa_review_context SET checkpoint='incremental' WHERE ticket=?", (tid,)
                )
                summary = (
                    f"增量复核 {len(scope['modifiedCaseIds'])} 条修改、"
                    f"{len(scope['addedCaseIds'])} 条新增用例，"
                    f"涉及 {len(scope['features'])} 个功能点、{len(scope['units'])} 个需求章节"
                )
                db.execute(
                    """UPDATE tickets SET status='queued',dispatchPhase='review',dispatchCheckpoint='',dispatchReady=0,result=NULL,updated=?,events=json_insert(events,'$[#]',json(?))
                    WHERE id=?""",
                    (moment, encode({"at": moment, "text": "QA 提交增量用例复核 · " + summary}), tid),
                )
                return {"resumed": True, "mode": "incremental", "scope": summary}
        if (
            not coverage(db, tid)[1]
            or ticket["status"] != "blocked"
            or not pending
        ):
            raise ValueError("本单没有待重新评审的设计")
        db.execute(
            "UPDATE qa_review_context SET checkpoint='revise' WHERE ticket=?", (tid,)
        )
        db.execute(
            """UPDATE tickets SET status='queued',dispatchPhase='review',dispatchCheckpoint='',dispatchReady=0,result=NULL,updated=?,events=json_insert(events,'$[#]',json(?))
            WHERE id=?""",
            (
                stamp(),
                encode({"at": stamp(), "text": "QA 要求重新核对设计与覆盖范围"}),
                tid,
            ),
        )
        return {"resumed": True, "mode": "full"}
    current = {r["code"]: r for r in review_rows(db, tid)}
    reason = requirement_qa.execution_block(db, tid)
    if (action == "approve" or resume) and reason:
        raise ValueError(reason)
    if len(set(r["code"] for r in rows)) != len(rows):
        raise ValueError("用例编号重复")
    for row in rows:
        code = row["code"]
        old = current.get(code)
        if row.get("token", "") != (old["token"] if old else ""):
            raise ValueError("用例或需求已更新，请刷新再评审")
        if action == "edit":
            definition = row.get("definition") or {}
            casefiles.check_rows([definition], "用例编号", "用例标题")
            if definition["用例编号"] != code or not definition.get("需求依据"):
                raise ValueError("请填写需求依据并保持用例编号一致")
            if any(u.get("gap") for u in coverage(db, tid)[0]):
                save_drafts(db, tid, [definition])
            else:
                db.execute(
                    """INSERT INTO ticket_cases(ticket_id,code,definition) VALUES(?,?,?)
                    ON CONFLICT(ticket_id,code) DO UPDATE SET definition=excluded.definition,outcome=NULL""",
                    (tid, code, encode(definition)),
                )
            if feature_id := row.get("featureId"):
                from . import ticket_functions

                ticket_functions.link_case(db, tid, code, feature_id, "manual")
        elif not old:
            raise ValueError("用例不存在")
        elif (
            action == "approve"
            and not old["definition"].get("需求依据")
            and not any(code in u["caseIds"] for u in coverage(db, tid)[0])
        ):
            raise ValueError(f"请先为 {code} 补充验收依据")
        decision = {"approve": "approved", "return": "returned", "edit": "pending"}[
            action
        ]
        token = old["token"] if old else ""
        if action == "edit":
            token = approval_token(definition, answers(db, tid))
        db.execute(
            "INSERT OR REPLACE INTO qa_approvals(ticket,code,signature,decision,at) VALUES(?,?,?,?,?)",
            (tid, code, token, decision, stamp()),
        )
    if resume:
        gate(db, tid)
        previous_result = json.loads(ticket["result"] or "{}")
        if previous_result.get("reviewPreflight"):
            raise ValueError("请在执行前检查中处理，本批次检查通过后自动继续。")
        checkpoint = coverage(db, tid)[1]
        if (
            not checkpoint
            or ticket["status"] != "blocked"
            or not previous_result.get("awaitingQA")
        ):
            raise ValueError("本单没有待继续的评审批次")
        moment = stamp()
        entry = {"at": moment, "text": "执行条件已满足，继续本轮测试"}
        if review_batch := previous_result.get("reviewBatch"):
            entry.update(reviewBatch=review_batch, reviewCheckpoint=checkpoint)
        db.execute(
            """UPDATE tickets SET status='queued',dispatchPhase='execute',dispatchCheckpoint=?,dispatchReady=?,result=NULL,updated=?,
            events=json_insert(events,'$[#]',json(?)) WHERE id=?""",
            (checkpoint, moment, moment, encode(entry), tid),
        )
    return {
        "approved": sum(r["decision"] == "approved" for r in review_rows(db, tid)),
        "resumed": resume,
    }


def product_suites(db, product):
    if not db.execute("SELECT 1 FROM products WHERE id=?", (product,)).fetchone():
        raise KeyError(product)
    return [
        dict(
            id=r["id"],
            name=r["name"],
            version=r["version"],
            members=json.loads(r["members"]),
        )
        for r in db.execute(
            "SELECT * FROM qa_suites WHERE product=? ORDER BY name", (product,)
        )
    ]


def read_revisions(db, product, ids=None):
    where = "" if ids is None else " AND v.id IN (SELECT value FROM json_each(?))"
    args = (product,) if ids is None else (product, encode(list(ids)))
    return [
        dict(
            id=r["id"],
            item=r["item"],
            version=r["version"],
            approved=bool(r["approved"]),
            definition=json.loads(r["definition"]),
            terminals=json.loads(r["terminals"]),
            tags=json.loads(r["tags"]),
            source=json.loads(r["source"]),
        )
        for r in db.execute(
            """SELECT v.*, n.revision IS NULL approved FROM qa_revisions v
               JOIN qa_library l ON l.id=v.item LEFT JOIN qa_review_needed n ON n.revision=v.id
               WHERE l.product=?"""
            + where
            + " ORDER BY v.item,v.version DESC",
            args,
        )
    ]


def library(db, product):
    return {"suites": product_suites(db, product), "cases": read_revisions(db, product)}


def suite_options(db, product):
    suites = product_suites(db, product)
    ids = {i for s in suites for i in s["members"]}
    equivalents = dict(
        db.execute(
            """SELECT v.id,min(v.id) OVER(PARTITION BY signature)
        FROM qa_revisions v JOIN qa_library l ON l.id=v.item WHERE l.product=?
        AND v.id IN (SELECT value FROM json_each(?))""",
            (product, encode(list(ids))),
        )
    )
    for suite in suites:
        keys = [equivalents[i] for i in suite["members"]]
        if keys != suite["members"]:
            suite["memberKeys"] = keys
    return suites


def save_suite(db, product, body):
    suites = product_suites(db, product)
    members = body["members"]
    valid = {r["id"]: r["item"] for r in read_revisions(db, product, members)}
    if not set(members) <= valid.keys() or len({valid[m] for m in members}) != len(
        members
    ):
        raise ValueError("请选择本产品的用例，每个用例选择一个版本")
    if any(s["name"] == body["name"] and s["id"] != body.get("id") for s in suites):
        raise ValueError("该产品已存在同名套件")
    heads = dict(
        db.execute(
            """SELECT h.item,h.revision FROM qa_case_heads h
        JOIN qa_library l ON l.id=h.item WHERE l.product=?""",
            (product,),
        )
    )
    members = [heads.get(valid[m], m) for m in members]
    if body.get("id"):
        if not db.execute(
            """UPDATE qa_suites SET name=?,members=?,version=version+1
                WHERE product=? AND id=? AND version=?""",
            (body["name"], encode(members), product, body["id"], body.get("version")),
        ).rowcount:
            raise ValueError("套件版本已变更，请刷新")
        return body["id"]
    return db.execute(
        "INSERT INTO qa_suites(product,name,version,members) VALUES(?,?,1,?)",
        (product, body["name"], encode(members)),
    ).lastrowid


def suite_items(db, product, ids, revisions=()):
    suites = {s["id"]: s for s in product_suites(db, product)}
    if not set(ids) <= suites.keys():
        raise ValueError("所选套件或用例版本不属于当前产品")
    if any(not suites[s]["members"] for s in ids):
        raise ValueError("所选回归套件为空，请先添加用例或调整选择")
    member_ids = set(revisions).union(*(suites[s]["members"] for s in ids))
    cases = {r["id"]: r for r in read_revisions(db, product, member_ids)}
    if not member_ids <= cases.keys():
        raise ValueError("所选套件或用例版本不属于当前产品")
    chosen = {}
    for vid, source in [(v, {"kind": "case", "id": v}) for v in revisions] + [
        (
            v,
            {
                "kind": "suite",
                "id": sid,
                "version": suites[sid]["version"],
                "name": suites[sid]["name"],
            },
        )
        for sid in dict.fromkeys(ids)
        for v in suites[sid]["members"]
    ]:
        r = cases[vid]
        key = signature(r["definition"])
        item = chosen.setdefault(
            key,
            {
                "definition": r["definition"],
                "revision": vid,
                "approved": r["approved"],
                "sources": [],
            },
        )
        item["sources"].append(
            source | {"revision": vid, "caseKind": r["source"].get("caseKind")}
        )
    return list(chosen.values())


def primary_ref(db, tid):
    return "t" + str(
        1
        + db.execute(
            "SELECT count(*) FROM ticket_attempts WHERE ticket_id=?", (tid,)
        ).fetchone()[0]
    )


def snapshot(db, tid, ref, meta, definitions, outcomes):
    by_code = {d["用例编号"]: d for d in definitions}
    rows = [
        {"code": o["case_id"], "definition": by_code.get(o["case_id"]), "outcome": o}
        for o in outcomes
    ]
    if rows:
        db.execute(
            "INSERT OR IGNORE INTO qa_report_cases VALUES(?,?,?,?)",
            (tid, ref, encode(meta), encode(rows)),
        )


def report(store, db, tid, ref):
    ticket = ticket_row(db, tid)
    data = json.loads(ticket["payload"])
    saved = db.execute(
        "SELECT * FROM qa_report_cases WHERE ticket=? AND ref=?", (tid, ref)
    ).fetchone()
    if saved:
        return {
            "ref": ref,
            "target": json.loads(saved["metadata"]),
            "cases": json.loads(saved["rows"]),
        }
    meta = {
        k: data.get(k)
        for k in (
            "productId",
            "environmentIds",
            "testEnvironments",
            "version",
            "target",
            "suiteInputs",
            "kind",
            "caseKinds",
        )
    }
    if re.fullmatch(r"b[1-9]\d*", ref):
        run = db.execute(
            "SELECT * FROM case_runs WHERE id=? AND ticket_id=?", (int(ref[1:]), tid)
        ).fetchone()
        if not run:
            raise KeyError(ref)
        if run["status"] in ("queued", "running"):
            raise ValueError("此批次尚未结束")
        target = db.execute(
            "SELECT target FROM qa_targets WHERE run=?", (run["id"],)
        ).fetchone()
        if target:
            meta = json.loads(target[0])
        defs = {d["用例编号"]: d for d in json.loads(run["definitions"])}
        outcomes = json.loads(run["outcomes"])
    elif ref.startswith(("t", "r")):
        if ref.startswith("r"):
            source = execution_reports.get(store, db, tid, ref)
            if not source:
                raise KeyError(ref)
            f = source.paths.get("json")
        else:
            if not re.fullmatch(r"t[1-9]\d{0,17}", ref):
                raise ValueError("无效的报告批次")
            origin = (
                ticket
                if ref == primary_ref(db, tid)
                else db.execute(
                    "SELECT files FROM ticket_attempts WHERE ticket_id=? AND attempt=?",
                    (tid, int(ref[1:])),
                ).fetchone()
            )
            if not origin:
                raise KeyError(ref)
            f = casefiles.ticket_file(store.directory, tid, json.loads(origin["files"]).get("json"))
        defs, outcomes = {}, []
        if f:
            folder = f.parent
            doc = casefiles.read_doc(folder, f) or {}
            project = f"qa-{tid}"
            if (
                doc.get("project_id", project) != project
                or doc.get("run_id", folder.name) != folder.name
            ):
                raise ValueError("报告批次与提测单不匹配")
            root = store.directory / "runs" / f.relative_to(store.directory / "runs").parts[0]
            submission = casefiles.read_doc(root, root / "submission.json") or {}
            if submission.get("id") == tid:
                for field in meta:
                    if field in submission:
                        meta[field] = submission[field]
            rows = casefiles.native_rows(
                root,
                root / "projects" / project / "cases/test_cases.json",
                "cases",
                project,
            )
            defs = {d["用例编号"]: d for d in rows}
            result = casefiles.read_doc(folder, folder / "execution_result.json") or {}
            details = {
                o["case_id"]: o
                for o in result.get("cases", [])
                if result.get("run_id", folder.name) == folder.name
                and result.get("project_id", project) == project
            }
            outcomes = [details.get(o["case_id"], {}) | o for o in doc.get("cases", [])]
    else:
        raise ValueError("无效的报告批次")
    return {
        "ref": ref,
        "target": target_snapshot(db, tid, ref, meta),
        "cases": [
            {"code": o["case_id"], "definition": defs.get(o["case_id"]), "outcome": o}
            for o in outcomes
        ],
    }


def import_cases(store, db, tid, ref, choices, tags):
    source = report(store, db, tid, ref)
    rows = {r["code"]: r for r in source["cases"]}
    selected = []
    for code, expected in choices.items():
        row = rows.get(code)
        definition = row and row.get("definition")
        if not definition:
            raise ValueError(f"{code} 缺少当批用例定义，请先补录")
        sig = signature(definition)
        if expected != sig:
            raise ValueError("所选报告已变化，请重新确认")
        selected.append(definition)
    return save_revisions(db, tid, ref, source["target"], selected, tags)


def import_approved(db, tid, choices, tags):
    payload = json.loads(ticket_row(db, tid)["payload"])
    if requirement_qa.execution_block(db, tid):
        raise ValueError("请先完成本单的需求答疑")
    rows = {r["code"]: r for r in review_rows(db, tid)}
    selected = []
    for code, token in choices.items():
        row = rows.get(code)
        if not row or row["decision"] != "approved" or row["token"] != token:
            raise ValueError("仅可保存当前 QA 已确认的用例版本")
        selected.append(row["definition"])
    gate(db, tid, selected)
    return save_revisions(db, tid, "review", payload, selected, tags)


def save_revisions(db, tid, ref, target, definitions, tags):
    product = target.get("productId")
    if not product:
        raise ValueError("历史提测缺少产品归属")
    from .product_cases import CaseIndex

    index = CaseIndex(db, product)
    pins = {
        s["definition"]["用例编号"]: s["revision"]
        for s in target.get("suiteInputs") or []
    }
    terminals = sorted(
        {e.get("terminal", "web") for e in target.get("testEnvironments") or []}
    )
    added = []
    for definition in definitions:
        code, sig = definition["用例编号"], signature(definition)
        pin = pins.get(code)
        key = index.resolve(tid, definition, sig, pin)
        matching = next(
            (
                r
                for r in index.history.get(key, [])
                if signature(r["definition"]) == sig
            ),
            None,
        )
        row = dict(
            ticket=tid,
            code=code,
            signature=sig,
            definition=definition,
            terminals=terminals,
            kind=(target.get("caseKinds") or {}).get(code, target.get("kind")),
            pin=pin,
            approved=ref == "review" or not matching or matching["approved"],
        )
        added.append(index.store(key, row, ref, tags)["id"])
    return added


def preserve_suite(db, tid, rows):
    job = json.loads(ticket_row(db, tid)["payload"])
    if not job.get("suiteInputs"):
        return
    indexed = {r["用例编号"]: signature(r) for r in rows}
    counts = Counter(indexed.values())
    decisions = answers(db, tid)
    tokens = set()
    for item in job.get("suiteInputs", []):
        definition = item["definition"]
        key = signature(definition)
        code = definition["用例编号"]
        if code not in indexed or indexed[code] != key:
            raise ValueError("本次选择的套件用例被移除或改变：" + code)
        if counts[key] != 1:
            raise ValueError("本次变更与套件包含重复用例，请合并并保留验收映射")
        if item.get("approved", True):
            tokens.add((code, approval_token(definition, decisions)))
    # Initial inclusion of an approved library revision inherits its approval. A
    # subsequent QA return or change of acceptance criteria requires a new decision.
    for code, token in tokens:
        db.execute(
            "INSERT OR IGNORE INTO qa_approvals(ticket,code,signature,decision,at,source) VALUES(?,?,?,?,?,'suite')",
            (tid, code, token, "approved", stamp()),
        )


def remember_target(db, tid, ref, job):
    metadata = {
        k: job.get(k)
        for k in (
            "projectId",
            "productId",
            "product",
            "environmentIds",
            "testEnvironments",
            "version",
            "target",
            "suiteInputs",
            "kind",
            "caseKinds",
        )
    }
    db.execute(
        "INSERT OR REPLACE INTO qa_report_targets VALUES(?,?,?)",
        (tid, ref, encode(metadata)),
    )
    return metadata


def target_snapshot(db, tid, ref, fallback):
    row = db.execute(
        "SELECT target FROM qa_report_targets WHERE ticket=? AND ref=?", (tid, ref)
    ).fetchone()
    return json.loads(row[0]) if row else fallback


def park(store, job, lease, root, rows, design_error=""):
    from . import preflight, review_preflight

    with transaction(store, True) as db:
        tid = job["id"]
        if not requires_review(db, tid):
            return False
        if not db.execute("SELECT 1 FROM tickets WHERE id=? AND status='running' AND lease=?", (tid, lease)).fetchone():
            raise ValueError("本批任务已停止")
        reason = requirement_qa.execution_block(
            db, job["id"], require_design=not design_error
        )
        if reason:
            raise ValueError(reason)
        if design_error:
            reason = design_error
            units, _ = coverage(db, job["id"])
            units = [u for u in units if u["id"] != "audit-error"]
            units.append(
                {
                    "id": "audit-error",
                    "title": design_error,
                    "rules": [],
                    "caseIds": [],
                    "gap": True,
                }
            )
            db.execute(
                """INSERT INTO qa_review_context(ticket,coverage) VALUES(?,?)
                ON CONFLICT(ticket) DO UPDATE SET coverage=excluded.coverage""",
                (job["id"], encode(units)),
            )
        else:
            try:
                gate(db, job["id"], rows)
            except ValueError as exc:
                reason = str(exc)
        if not reason:
            if job.get("continuation"):
                try:
                    preflight.require(db, job["projectId"], job["productId"], job["environmentIds"], job["agentId"])
                except ValueError as exc:
                    reason = str(exc)
            elif not review_preflight.approved(db, job):
                db.execute("UPDATE qa_review_context SET checkpoint=? WHERE ticket=?", (root.name, tid))
                review_preflight.wait_for_start(db, tid, root.name, job.get("reviewedBatch"))
                return True
        if not reason:
            db.execute(
                "UPDATE qa_review_context SET checkpoint='' WHERE ticket=?",
                (job["id"],),
            )
            return False
        result = {"awaitingQA": True, "note": reason, "files": []}
        if not db.execute(
            """UPDATE tickets SET status='blocked',result=?,lease=NULL,heartbeat=NULL,updated=?,
            events=json_insert(events,'$[#]',json(?)) WHERE id=? AND status='running' AND lease=?""",
            (
                encode(result),
                stamp(),
                encode({"at": stamp(), "text": reason}),
                job["id"],
                lease,
            ),
        ).rowcount:
            raise ValueError("本批任务已停止")
        db.execute(
            "UPDATE qa_review_context SET checkpoint=? WHERE ticket=?",
            (root.name, job["id"]),
        )
        return True


def handoff_reviewed_design(db, tid, batch_id):
    """Continue a primary test that was paused before business execution."""
    from . import execution_resume, review_preflight

    ticket = ticket_row(db, tid)
    if ticket["status"] != "blocked" or ticket["dispatchPhase"] != "review":
        return
    if requirement_qa.execution_block(db, tid, require_design=False):
        return
    try:
        gate(db, tid)
    except ValueError:
        return
    latest = db.execute(
        "SELECT id,run,document FROM requirement_reviews WHERE ticket_id=? ORDER BY id DESC LIMIT 1", (tid,)
    ).fetchone()
    checkpoint = execution_resume.source_directory(db, tid, f"b{batch_id}") or latest["run"]
    if db.execute("SELECT 1 FROM pending_case_review WHERE ticket_id=?", (tid,)).fetchone():
        previous = db.execute("""SELECT document FROM requirement_reviews
            WHERE ticket_id=? AND run=? ORDER BY id DESC LIMIT 1""", (tid, checkpoint)).fetchone()
        if (not previous or checkpoint == latest["run"] or
            requirement_qa.review_basis(json.loads(previous["document"])) !=
            requirement_qa.review_basis(json.loads(latest["document"])) or
            any(r["reviewSource"] != "two-rounds" for r in review_rows(db, tid))):
            return
        db.execute("DELETE FROM pending_case_review WHERE ticket_id=? AND review_id=?", (tid, latest["id"]))

    payload = json.loads(ticket["payload"])
    if payload.get("productId"):
        db.execute("UPDATE qa_review_context SET checkpoint=? WHERE ticket=?", (checkpoint, tid))
        review_preflight.wait_for_start(db, tid, checkpoint, batch_id)
        return

    moment = stamp()
    entry = {"at": moment, "text": "需求答疑和两轮用例评审已通过，业务测试继续排队。",
             "reviewBatch": batch_id, "reviewCheckpoint": checkpoint}
    db.execute("""UPDATE tickets SET status='queued',dispatchPhase='execute',dispatchCheckpoint=?,
        dispatchReady=?,updated=?,result=NULL,events=json_insert(events,'$[#]',json(?)) WHERE id=?""",
        (checkpoint, moment, moment, encode(entry), tid))


def merge_suite_design(root, project, pins, contract, rows):
    """Merge equivalent generated rows onto their selected revision, preserving audited assertions."""
    if not pins:
        return rows
    pinned = {signature(i["definition"]): i["definition"]["用例编号"] for i in pins}
    aliases = {
        r["用例编号"]: pinned[signature(r)]
        for r in rows
        if signature(r) in pinned and pinned[signature(r)] != r["用例编号"]
    }
    if not aliases:
        return rows
    from . import coverage_audit, impact

    base = root / "projects" / project
    audit_path = base / "artifacts/coverage_audit.json"
    analysis = casefiles.read_doc(root, base / "artifacts/requirement_analysis.json")
    audit = casefiles.read_doc(root, audit_path)
    coverage_audit.validate(contract, audit, rows, root, analysis)
    if any(
        r["用例编号"] in pinned.values() and pinned.get(signature(r)) != r["用例编号"]
        for r in rows
    ):
        raise ValueError("生成用例与所选套件的保留编号冲突")
    merged = {}
    for row in rows:
        code = aliases.get(row["用例编号"], row["用例编号"])
        merged[code] = row | {"用例编号": code}
    rows = list(merged.values())

    def remap(obj, historical=False):
        if isinstance(obj, list):
            return [remap(v, historical) for v in obj]
        if not isinstance(obj, dict):
            return obj
        out = {}
        for key, value in obj.items():
            if key == "case_id" and not historical:
                out[key] = aliases.get(value, value)
            elif key in (
                "case_ids",
                "current_case_ids",
                "compatibility_case_ids",
            ) and isinstance(value, list):
                out[key] = list(dict.fromkeys(aliases.get(v, v) for v in value))
            else:
                out[key] = remap(value, historical or key == "history_review")
        return out

    def updated(doc):
        return remap(doc) | {"cases_sha256": coverage_audit.design_digest(rows)}

    audit = updated(audit)
    coverage_audit.validate(contract, audit, rows, root, analysis)
    documents = {
        audit_path: audit,
        base / "cases/test_cases.json": {"project_id": project, "cases": rows},
    }
    if "impact_context" in contract and contract.get("design_scope") != "smoke":
        path = base / "artifacts/impact_analysis.json"
        analysis = casefiles.read_doc(root, path)
        if not analysis:
            raise ValueError("缺少历史影响分析")
        analysis = updated(analysis)
        impact.validate(contract["impact_context"], analysis, rows)
        documents[path] = analysis
    mapping_path = base / "cases/automation_map.json"
    mapping = casefiles.read_doc(root, mapping_path)
    if mapping and "cases" in mapping:
        canonical = {}
        for entry in mapping["cases"]:
            row = remap(entry)
            if row["case_id"] not in canonical or entry["case_id"] == row["case_id"]:
                canonical[row["case_id"]] = row
        documents[mapping_path] = mapping | {"cases": list(canonical.values())}
    for path, doc in documents.items():
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("用例资料超出本批范围")
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return rows
