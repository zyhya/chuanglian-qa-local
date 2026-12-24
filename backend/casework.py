"""Ticket-owned case definitions, defects, and the queue for targeted execution."""

import json
from collections import defaultdict
from hashlib import sha256
from contextlib import closing
from .casefiles import ticket_file
from .coverage_audit import execution_deferred
from . import catalog, data_preparation, requirement_qa, quality, preflight, defects, manual_issues, ticket_functions


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS ticket_cases(
            ticket_id INTEGER NOT NULL REFERENCES tickets(id), code TEXT NOT NULL,
            definition TEXT NOT NULL, outcome TEXT, PRIMARY KEY(ticket_id,code)
        );
        CREATE TABLE IF NOT EXISTS case_manual_decisions(
            id INTEGER PRIMARY KEY, ticket_id INTEGER NOT NULL REFERENCES tickets(id), code TEXT NOT NULL,
            basis TEXT NOT NULL, action TEXT NOT NULL CHECK(action IN ('pass','revoke')),
            actor TEXT NOT NULL, recorded INTEGER NOT NULL, remark TEXT NOT NULL,
            report_ref TEXT NOT NULL, run_id TEXT, scope_time INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS case_manual_decisions_latest ON case_manual_decisions(ticket_id,code,id DESC);
        CREATE TABLE IF NOT EXISTS ticket_defects(
            ticket_id INTEGER NOT NULL REFERENCES tickets(id), batch INTEGER NOT NULL,
            code TEXT NOT NULL, record TEXT NOT NULL, PRIMARY KEY(ticket_id,batch,code)
        );
        CREATE TABLE IF NOT EXISTS case_assets(
            ticket_id INTEGER NOT NULL REFERENCES tickets(id), batch INTEGER NOT NULL,
            kind TEXT NOT NULL, path TEXT NOT NULL, PRIMARY KEY(ticket_id,batch,kind)
        );
        CREATE TABLE IF NOT EXISTS case_runs(
            id INTEGER PRIMARY KEY, ticket_id INTEGER NOT NULL REFERENCES tickets(id),
            request_key TEXT NOT NULL, mode TEXT NOT NULL, selection TEXT NOT NULL,
            definitions TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
            created INTEGER NOT NULL, updated INTEGER NOT NULL, lease TEXT, heartbeat INTEGER,
            note TEXT NOT NULL DEFAULT '', outcomes TEXT NOT NULL DEFAULT '[]',
            resume_after_review INTEGER NOT NULL DEFAULT 0,
            scope_key TEXT NOT NULL DEFAULT '', scope_label TEXT NOT NULL DEFAULT '',
            UNIQUE(ticket_id,request_key)
        );
        CREATE INDEX IF NOT EXISTS case_runs_queue ON case_runs(status,id);
        CREATE TABLE IF NOT EXISTS primary_case_activity(
            ticket_id INTEGER PRIMARY KEY REFERENCES tickets(id), lease TEXT NOT NULL, outcomes TEXT NOT NULL,
            planned_count INTEGER
        );
        CREATE TABLE IF NOT EXISTS case_imports(directory TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS ticket_attempts(
            ticket_id INTEGER NOT NULL REFERENCES tickets(id), attempt INTEGER NOT NULL,
            status TEXT NOT NULL, finished INTEGER NOT NULL, result TEXT, files TEXT NOT NULL,
            PRIMARY KEY(ticket_id,attempt)
        );
        CREATE TABLE IF NOT EXISTS ticket_retries(
            ticket_id INTEGER NOT NULL REFERENCES tickets(id), request_key TEXT NOT NULL,
            PRIMARY KEY(ticket_id,request_key)
        );
    """)
    if "resume_after_review" not in {row[1] for row in db.execute("PRAGMA table_info(case_runs)")}:
        db.execute("ALTER TABLE case_runs ADD COLUMN resume_after_review INTEGER NOT NULL DEFAULT 0")
    if "planned_count" not in {row[1] for row in db.execute("PRAGMA table_info(primary_case_activity)")}:
        db.execute("ALTER TABLE primary_case_activity ADD COLUMN planned_count INTEGER")
    run_columns = {row[1] for row in db.execute("PRAGMA table_info(case_runs)")}
    if "scope_key" not in run_columns:
        db.execute("ALTER TABLE case_runs ADD COLUMN scope_key TEXT NOT NULL DEFAULT ''")
    if "scope_label" not in run_columns:
        db.execute("ALTER TABLE case_runs ADD COLUMN scope_label TEXT NOT NULL DEFAULT ''")
    defects.setup(db)
    manual_issues.setup(db)
    quality.setup(db)


def batch_numbers(db, ticket_id):
    return {row["id"]: index for index, row in enumerate(
        db.execute("SELECT id FROM case_runs WHERE ticket_id=? ORDER BY id", (ticket_id,)), 1
    )}


def batch_number(db, ticket_id, batch_id):
    if not batch_id:
        return 0
    return db.execute(
        "SELECT count(*) FROM case_runs WHERE ticket_id=? AND id<=?", (ticket_id, batch_id)
    ).fetchone()[0]


def batch_summary(row, number=None):
    outcomes = json.loads(row["outcomes"])
    if row["mode"] == "execute" and row["status"] in ("queued", "running"):
        # A resumed run keeps final pass/fail evidence, but prior blockers and
        # other provisional rows belong to the interrupted attempt. Show only
        # retained final results and progress explicitly written by this run.
        current = {
            item["case_id"]: {key: value for key, value in item.items() if key != "live"}
            for item in outcomes
            if isinstance(item, dict) and isinstance(item.get("case_id"), str) and (
                item.get("status") in ("已通过", "未通过") or item.get("live") is True
            )
        }
        outcomes = [
            current.get(code, {"case_id": code, "status": "等待单条回传"})
            for code in json.loads(row["selection"])
            if isinstance(code, str)
        ]
    else:
        outcomes = [
            item for item in outcomes
            if isinstance(item, dict)
        ]
        outcomes = [
            {key: value for key, value in item.items() if key != "live"}
            for item in outcomes
        ]
    result = {
        "id": row["id"],
        "mode": row["mode"],
        "preparationOnly": row["request_key"].startswith("prepare-only:"),
        "caseIds": json.loads(row["selection"]),
        "status": row["status"],
        "created": row["created"],
        "updated": row["updated"],
        "note": row["note"],
        "outcomes": outcomes,
    }
    if number is not None:
        result["number"] = number
    if "scope_label" in row.keys() and row["scope_label"]:
        result["scopeLabel"] = row["scope_label"]
    return result


def stop_targets(db, ticket_ids):
    """Queue membership is stable across claim and changes on each new attempt."""
    rows = db.execute("""
        WITH page(id) AS (SELECT value FROM json_each(?))
        SELECT id, 0 batch, (SELECT count(*) FROM ticket_attempts WHERE ticket_id=t.id) attempt
        FROM tickets t JOIN page USING(id) WHERE status IN ('queued','running')
        UNION ALL
        SELECT ticket_id, r.id, 0 FROM case_runs r JOIN page ON page.id=r.ticket_id
        WHERE status IN ('queued','running') ORDER BY 1,2
    """, (json.dumps(ticket_ids),))
    members = {}
    for ticket, batch, attempt in rows:
        members.setdefault(ticket, []).append(f"b{batch}" if batch else f"t{attempt}")
    for ticket, revision in db.execute("""
        SELECT id,result->>'$.reviewPreflight.revision' FROM tickets
        WHERE id IN (SELECT value FROM json_each(?)) AND status='blocked'
        AND result->>'$.reviewPreflight.state'='checking'
    """, (json.dumps(ticket_ids),)):
        members.setdefault(ticket, []).append("preflight-" + revision)
    resumed = dict(db.execute("SELECT ticket,count(*) FROM execution_resumptions WHERE ticket IN (SELECT value FROM json_each(?)) GROUP BY ticket",
                              (json.dumps(list(members)),)))
    return {ticket: sha256(f"{ticket}:{','.join(keys)}:{resumed.get(ticket,0)}".encode()).hexdigest() for ticket, keys in members.items()}


def activity(db, ticket_id):
    ticket = db.execute(
        """SELECT t.status,t.updated,p.outcomes FROM tickets t
                          LEFT JOIN primary_case_activity p ON p.ticket_id=t.id AND p.lease=t.lease
                          AND t.status='running' WHERE t.id=?""",
        (ticket_id,),
    ).fetchone()
    if not ticket:
        raise KeyError(ticket_id)
    numbers = batch_numbers(db, ticket_id)
    runs = [
        batch_summary(r, numbers.get(r["id"]))
        for r in db.execute(
            """SELECT id,request_key,mode,status,selection,outcomes,created,updated,note,scope_label FROM case_runs
           WHERE ticket_id=? AND status IN ('queued','running') AND id NOT IN (SELECT run FROM qa_targets) ORDER BY id DESC""",
            (ticket_id,),
        )
    ]
    history = db.execute(
        """SELECT count(*),max(id),max(updated) FROM case_runs
                          WHERE ticket_id=? AND status NOT IN ('queued','running')""",
        (ticket_id,),
    ).fetchone()
    design_count = db.execute(
        "SELECT count(*) FROM ticket_cases WHERE ticket_id=?", (ticket_id,)
    ).fetchone()[0]
    return {
        "runs": runs,
        "executionBlock": requirement_qa.execution_block(db, ticket_id),
        "primary": json.loads(ticket["outcomes"] or "[]"),
        "revision": json.dumps(
            [ticket["status"], ticket["updated"], *history, design_count]
        ),
    }


def result_scopes(db, ticket_id, updated, codes):
    primary = quality.primary_ref(db, ticket_id)
    scopes = dict.fromkeys(codes, (primary, updated))
    if not scopes:
        return {}
    for row in db.execute("""
        SELECT r.id,r.updated,choice.value AS code FROM case_runs r, json_each(r.selection) choice
        WHERE r.ticket_id=? AND r.mode='execute' AND r.created>=?
          AND r.status IN ('passed','failed','blocked')
          AND NOT EXISTS (SELECT 1 FROM qa_targets g WHERE g.run=r.id)
        ORDER BY r.id
    """, (ticket_id, updated)):
        if row["code"] in scopes:
            scopes[row["code"]] = (f"b{row['id']}", row["updated"])
    return scopes


def manual_case_passes(db, ticket_id, scopes, cases):
    scopes = {case["id"]: scopes[case["id"]] for case in cases
              if (case["outcome"] or {}).get("status") == "未通过"}
    if not scopes:
        return {}

    decisions = defaultdict(list)
    open_cases = set()
    for row in db.execute("""
        SELECT i.id,i.ticket,i.number,i.state,s.code,s.ref,e.action,e.at,e.detail
        FROM qa_issue_sources s JOIN qa_issues i ON i.id=s.issue AND i.ticket=s.ticket
        LEFT JOIN qa_issue_events e ON e.id=(SELECT max(id) FROM qa_issue_events WHERE issue=i.id)
        WHERE s.ticket=? ORDER BY i.id
    """, (ticket_id,)):
        scope = scopes.get(row["code"])
        if not scope or row["ref"] != scope[0]:
            continue
        if row["state"] != "closed":
            open_cases.add(row["code"])
        elif row["action"] == "dismiss" and row["at"] >= scope[1]:
            decisions[row["code"]].append({"issue": defects.number(row), "at": row["at"], "remark": row["detail"]})
    return {code: decisions[code] for code in decisions.keys() - open_cases}


def case_row(row):
    definition = json.loads(row["definition"])
    return {"id": row["code"], "definition": definition,
            "smoke": definition.get("备注", "").startswith("【冒烟】"),
            "manual": execution_deferred(definition.get("备注")),
            "outcome": json.loads(row["outcome"]) if row["outcome"] else None}


def latest_manual_decisions(db, ticket_id):
    return {row["code"]: row for row in db.execute("""
        SELECT * FROM case_manual_decisions WHERE id IN (
            SELECT max(id) FROM case_manual_decisions WHERE ticket_id=? GROUP BY code
        )
    """, (ticket_id,))}


def decision_basis(case, scope):
    return quality.digest([scope, quality.signature(case["definition"]), case["outcome"]])


def decision_version(basis, decision):
    return quality.digest([basis, decision["id"] if decision else None])


def current_manual_pass(decision, basis):
    return bool(decision and decision["basis"] == basis and decision["action"] == "pass")


def manually_verified_cases(db, ticket_id):
    decisions = {code: decision for code, decision in latest_manual_decisions(db, ticket_id).items()
                 if decision["action"] == "pass"}
    if not decisions:
        return set()
    ticket = quality.ticket_row(db, ticket_id)
    scopes = result_scopes(db, ticket_id, ticket["updated"], decisions)
    return {row["code"] for row in db.execute("""
        SELECT code,definition,outcome FROM ticket_cases
        WHERE ticket_id=? AND code IN (SELECT value FROM json_each(?))
    """, (ticket_id, json.dumps(list(decisions))))
            if current_manual_pass(decisions[row["code"]], decision_basis(case_row(row), scopes[row["code"]]))}


def change_manual_passes(store, ticket_id, targets, action, remark, actor):
    """Validate the entire selection against one snapshot before recording any decisions."""
    versions = dict(targets)
    if not versions or len(versions) != len(targets):
        raise ValueError("请选择用例，同一条用例不能重复提交。")
    codes = json.dumps(list(versions))
    with quality.transaction(store, True) as db:
        ticket = quality.ticket_row(db, ticket_id)
        cases = {row["code"]: case_row(row) for row in db.execute("""
            SELECT code,definition,outcome FROM ticket_cases
            WHERE ticket_id=? AND code IN (SELECT value FROM json_each(?))
        """, (ticket_id, codes))}
        if len(cases) != len(versions):
            raise KeyError(ticket_id)

        if ticket["status"] in ("queued", "running") or db.execute("""
            SELECT 1 FROM case_runs r WHERE r.ticket_id=? AND r.status IN ('queued','running')
              AND (r.mode='design' OR EXISTS (
                  SELECT 1 FROM json_each(r.selection) s WHERE s.value IN (SELECT value FROM json_each(?))
              )) LIMIT 1
        """, (ticket_id, codes)).fetchone():
            raise ValueError("所选用例有任务正在排队或执行，请等任务结束后再操作。")

        scopes = result_scopes(db, ticket_id, ticket["updated"], versions)
        decisions = latest_manual_decisions(db, ticket_id)
        issue_passes = manual_case_passes(db, ticket_id, scopes, cases.values())
        primary_run = json.loads(ticket["result"] or "{}").get("runId")
        recorded = quality.stamp()
        entries = []
        for code, version in versions.items():
            case = cases[code]
            basis = decision_basis(case, scopes[code])
            previous = decisions.get(code)
            if version != decision_version(basis, previous):
                raise ValueError(f"用例 {code} 的结果已变化，请刷新后再操作。")
            passed = current_manual_pass(previous, basis)
            status = (case["outcome"] or {}).get("status", "待执行")
            if action == "pass" and (passed or status not in ("未通过", "阻塞", "待执行") or code in issue_passes):
                raise ValueError(f"用例 {code} 当前无需标记人工通过。")
            if action == "revoke" and not passed:
                raise ValueError("当前没有可撤销的人工通过记录。")
            ref, scope_time = scopes[code]
            run_id = f"qa-{ticket_id}-selection-{ref[1:]}" if ref.startswith("b") else primary_run
            entries.append((ticket_id, code, basis, action, actor, recorded, remark, ref, run_id, scope_time))

        db.executemany("""
            INSERT INTO case_manual_decisions(ticket_id,code,basis,action,actor,recorded,remark,report_ref,run_id,scope_time)
            VALUES(?,?,?,?,?,?,?,?,?,?)
        """, entries)


def report_manual_passes(db, ticket_id, batch, rows):
    cases = [{"id": row["code"], "outcome": row["outcome"]} for row in rows]
    scopes = dict.fromkeys((case["id"] for case in cases), (batch.ref, batch.finished))
    passed = manual_case_passes(db, ticket_id, scopes, cases)
    original_ref = "t" + batch.ref[1:].split(":", 1)[0] if batch.ref.startswith("r") else batch.ref
    for decision in db.execute("""
        SELECT * FROM case_manual_decisions WHERE id IN (
            SELECT max(id) FROM case_manual_decisions WHERE ticket_id=? AND report_ref=?
              AND ((run_id IS NOT NULL AND run_id=?) OR (run_id IS NULL AND scope_time=?)) GROUP BY code
        ) AND action='pass'
    """, (ticket_id, original_ref, batch.run_id, batch.finished)):
        passed.setdefault(decision["code"], []).append({"actor": decision["actor"], "at": decision["recorded"], "remark": decision["remark"]})
    for case in cases:
        approval = (case["outcome"] or {}).get("manualAcceptance")
        if isinstance(approval, dict) and batch.run_id and approval.get("runId") == batch.run_id:
            passed.setdefault(case["id"], []).append({"at": approval.get("recordedAt"), "remark": approval.get("reason", "")})
    return passed


def dossier(store, ticket_id):
    with closing(store.connect()) as db:
        db.execute("BEGIN")
        ticket = db.execute("SELECT updated FROM tickets WHERE id=?", (ticket_id,)).fetchone()
        if not ticket:
            raise KeyError(ticket_id)
        cases = [case_row(row) for row in db.execute(
            "SELECT * FROM ticket_cases WHERE ticket_id=? ORDER BY rowid", (ticket_id,)
        )]
        scopes = result_scopes(db, ticket_id, ticket["updated"], (case["id"] for case in cases))
        preparations = data_preparation.after_results(db, ticket_id, scopes)
        passed = manual_case_passes(db, ticket_id, scopes, cases)
        decisions = latest_manual_decisions(db, ticket_id)
        for case in cases:
            code = case["id"]
            if code in preparations:
                case["preparation"] = preparations[code]
            basis = decision_basis(case, scopes[code])
            decision = decisions.get(code)
            case["manualVersion"] = decision_version(basis, decision)
            marks = passed.get(code, [])
            if current_manual_pass(decision, basis):
                marks.append({"actor": decision["actor"], "at": decision["recorded"], "remark": decision["remark"]})
            if marks:
                case["manualPass"] = marks
        numbers = batch_numbers(db, ticket_id)
        return {
            "cases": cases,
            "functionTree": ticket_functions.snapshot(db, ticket_id, store.directory / "runs"),
            "activity": activity(db, ticket_id),
            "defects": [
                {"batch": r["batch"], "number": numbers.get(r["batch"]), "record": json.loads(r["record"])}
                for r in db.execute(
                    "SELECT * FROM ticket_defects WHERE ticket_id=? ORDER BY batch DESC, rowid",
                    (ticket_id,),
                )
            ],
            "runs": [
                batch_summary(r, numbers.get(r["id"]))
                for r in db.execute(
                    "SELECT * FROM case_runs WHERE ticket_id=? ORDER BY id DESC",
                    (ticket_id,),
                )
            ],
            "assets": [
                dict(r) | {"number": numbers.get(r["batch"])}
                for r in db.execute(
                    "SELECT batch,kind FROM case_assets WHERE ticket_id=? ORDER BY batch DESC,kind",
                    (ticket_id,),
                )
            ],
            "attempts": [
                {
                    "number": r["attempt"],
                    "status": r["status"],
                    "finished": r["finished"],
                    "result": json.loads(r["result"]) if r["result"] else None,
                }
                for r in db.execute(
                    "SELECT * FROM ticket_attempts WHERE ticket_id=? ORDER BY attempt DESC",
                    (ticket_id,),
                )
            ],
        }


def enqueue(store, ticket_id, request_key, mode, ids, stamp, *, review_submitter=None):
    from . import smoke_design

    if (mode == "design") != (not ids) or len(ids) != len(set(ids)):
        raise ValueError("生成用例无需选择编号，执行用例须指定不重复的本单编号")
    with closing(store.connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        ticket = db.execute(
            "SELECT status,result FROM tickets WHERE id=?", (ticket_id,)
        ).fetchone()
        if not ticket:
            raise KeyError(ticket_id)
        if review_submitter is not None:
            permissions = requirement_qa.check_reply_access(db, ticket_id, review_submitter)
        supplement_key = smoke_design.request_key(db, ticket_id) + ":" + request_key if mode == "design" else request_key
        previous = db.execute(
            "SELECT * FROM case_runs WHERE ticket_id=? AND request_key IN (?,?)",
            (ticket_id, request_key, supplement_key),
        ).fetchone()
        supplement = (mode == "design"
                      and smoke_design.staged(json.loads(quality.ticket_row(db, ticket_id)["payload"]))
                      and smoke_design.status(db, ticket_id) == "blocked")
        if previous:
            if previous["mode"] != mode or set(
                json.loads(previous["selection"])
            ) != set(ids):
                raise ValueError("本次请求标识已用于其他执行范围")
            return batch_summary(previous, batch_number(db, ticket_id, previous["id"]))
        if review_submitter is not None and "tickets" not in permissions:
            pending = requirement_qa.list_states(db, [ticket_id]).get(ticket_id, {})
            if not pending.get("reviewPending"):
                raise ValueError("请先保存本单的答复，再提交评审")
        if mode == "design" and json.loads(quality.ticket_row(db,ticket_id)["payload"]).get("sourceTicketId"):
            raise ValueError("回归单沿用已评审用例，请在来源提测单重新评审。")
        catalog.check_ticket_model(db, ticket_id)
        if ticket["status"] in ("queued", "running"):
            raise ValueError("本单首次执行尚在队列中，请等待该轮结束")
        for r in db.execute(
            "SELECT mode,selection FROM case_runs WHERE ticket_id=? AND status IN ('queued','running')",
            (ticket_id,),
        ):
            if (
                mode == "design"
                or r["mode"] == "design"
                or set(ids).intersection(json.loads(r["selection"]))
            ):
                raise ValueError("用例生成或所选用例已有任务在队列中")
        rows = db.execute(
            """SELECT code,definition FROM ticket_cases WHERE ticket_id=?
                             AND code IN (SELECT value FROM json_each(?))""",
            (ticket_id, json.dumps(ids)),
        )
        definitions = {r["code"]: json.loads(r["definition"]) for r in rows}
        if len(definitions) != len(ids):
            raise ValueError("包含不属于当前提测单的用例编号")
        if any(execution_deferred(r.get("备注")) for r in definitions.values()):
            raise ValueError("标记手动执行或暂缓执行的用例不能提交给自动化执行器")
        if request_key.startswith("prepare-only:") and any(not d.get("测试数据方案") for d in definitions.values()):
            raise ValueError("仅准备数据须选择有数据方案的用例")
        proof = None
        if mode == "execute":
            pending = json.loads(ticket["result"] or "{}").get("reviewPreflight") or {}
            if pending and pending.get("state") != "awaiting_start":
                raise ValueError("本单正在等待执行前检查，通过后将自动继续原批次。")
            reason = requirement_qa.execution_block(db, ticket_id)
            if reason:
                raise requirement_qa.ExecutionBlocked(reason)
            quality.gate(db,ticket_id,definitions.values())
            if quality.requires_review(db,ticket_id):
                payload=json.loads(quality.ticket_row(db,ticket_id)["payload"])
                proof = preflight.require(db,payload["projectId"],payload["productId"],payload["environmentIds"],payload["agentId"])
        row = db.execute(
            """INSERT INTO case_runs(ticket_id,request_key,mode,selection,definitions,created,updated,resume_after_review)
                  VALUES (?,?,?,?,?,?,?,?) RETURNING *""",
            (
                ticket_id,
                supplement_key if supplement else request_key,
                mode,
                json.dumps(ids),
                json.dumps([definitions[i] for i in ids], ensure_ascii=False),
                stamp,
                stamp,
                int(mode == "design" and review_submitter is not None and not supplement),
            ),
        ).fetchone()
        if proof:
            db.execute("INSERT INTO qa_run_preflight VALUES(?,?)",(row["id"],proof))
        if review_submitter is not None:
            requirement_qa.submit_text_replies(db, ticket_id, stamp)
        db.commit()
        return batch_summary(row, batch_number(db, ticket_id, row["id"]))


def enqueue_data_followup(db, ticket_id, batch_id, codes, stamp):
    """Transfer unprepared cases to a follow-up while committing the first batch."""
    source = db.execute(
        "SELECT r.definitions,p.fingerprint FROM case_runs r JOIN qa_run_preflight p ON p.run=r.id "
        "WHERE r.ticket_id=? AND r.id=? AND r.mode='execute'", (ticket_id, batch_id)
    ).fetchone()
    if not source:
        raise ValueError("原批次缺少数据接续所需的执行前检查")
    selected = set(codes)
    definitions = [row for row in json.loads(source["definitions"]) if row["用例编号"] in selected]
    if len(definitions) != len(selected):
        raise ValueError("数据接续用例超出原批次范围")
    batch = db.execute("""
        INSERT INTO case_runs(ticket_id,request_key,mode,selection,definitions,created,updated)
        VALUES (?,?,'execute',?,?,?,?) RETURNING id
    """, (ticket_id, f"data-followup:{batch_id}", json.dumps([row["用例编号"] for row in definitions]),
          json.dumps(definitions, ensure_ascii=False), stamp, stamp)).fetchone()[0]
    db.execute("INSERT INTO qa_run_preflight VALUES(?,?)", (batch, source["fingerprint"]))


def claim(db, token, stamp, batch):
    row = db.execute(
        """UPDATE case_runs SET status='running',lease=?,heartbeat=?,updated=?
           WHERE id=? AND status='queued' RETURNING *""", (token, stamp, stamp, batch),
    ).fetchone()
    task = {"id": row["id"], "mode": row["mode"], "caseIds": json.loads(row["selection"]),
            "cases": json.loads(row["definitions"])}
    if row["resume_after_review"]:
        task["replyReview"] = True
    if row["request_key"].startswith("prepare-only:"):
        task["preparationOnly"] = True
    if row["request_key"].startswith("smoke-supplement:"):
        task["supplement"] = True
    return task


def persist(db, ticket_id, batch, pack):
    isolated = batch > 0 and db.execute("SELECT 1 FROM qa_targets WHERE run=?", (batch,)).fetchone()
    for definition in ([] if isolated else pack.get("cases", [])):
        previous = db.execute("SELECT definition FROM ticket_cases WHERE ticket_id=? AND code=?",
                              (ticket_id, definition["用例编号"])).fetchone()
        if previous:
            old = json.loads(previous["definition"])
            if any(old.get(k) != definition.get(k) for k in ("前置条件", "操作步骤", "预期结果")):
                db.execute("UPDATE ticket_cases SET outcome=NULL WHERE ticket_id=? AND code=?",
                           (ticket_id, definition["用例编号"]))
        db.execute(
            """INSERT INTO ticket_cases(ticket_id,code,definition) VALUES (?,?,?)
                      ON CONFLICT(ticket_id,code) DO UPDATE SET definition=excluded.definition""",
            (
                ticket_id,
                definition["用例编号"],
                json.dumps(definition, ensure_ascii=False),
            ),
        )
    for row in ([] if isolated else pack.get("outcomes", [])):
        db.execute(
            "UPDATE ticket_cases SET outcome=? WHERE ticket_id=? AND code=?",
            (json.dumps(row, ensure_ascii=False), ticket_id, row["case_id"]),
        )
    for record in pack.get("defects", []):
        db.execute(
            """INSERT INTO ticket_defects VALUES (?,?,?,?) ON CONFLICT(ticket_id,batch,code)
                      DO UPDATE SET record=excluded.record""",
            (
                ticket_id,
                batch,
                record["缺陷编号"],
                json.dumps(record, ensure_ascii=False),
            ),
        )
    if pack.get("defects"):
        defects.sync(db, ticket_id, batch, pack["defects"])
    for kind, path in pack.get("assets", {}).items():
        db.execute(
            "INSERT OR REPLACE INTO case_assets VALUES (?,?,?,?)",
            (ticket_id, batch, kind, path),
        )


def asset(store, ticket_id, batch, kind):
    with closing(store.connect()) as db:
        row = db.execute(
            "SELECT path FROM case_assets WHERE ticket_id=? AND batch=? AND kind=?",
            (ticket_id, batch, kind),
        ).fetchone()
    return ticket_file(store.directory, ticket_id, row["path"] if row else None)
