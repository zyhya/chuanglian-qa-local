"""Planning, approval and durable accounting for controlled preparation writes."""
import asyncio
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import uuid

from . import data_budget_runtime as runtime, quality
from .requirement_qa import ExecutionBlocked

DEFAULT_LIMIT = 100


def setup(db):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS qa_data_budgets(
        id TEXT PRIMARY KEY, ticket INTEGER NOT NULL REFERENCES tickets(id), attempt TEXT NOT NULL,
        items TEXT NOT NULL, ceiling INTEGER, state TEXT NOT NULL, created INTEGER NOT NULL,
        reviewer TEXT, reviewed INTEGER, finished INTEGER);
      CREATE INDEX IF NOT EXISTS qa_data_budget_ticket ON qa_data_budgets(ticket,created);
      CREATE TABLE IF NOT EXISTS qa_data_operations(
        budget TEXT NOT NULL REFERENCES qa_data_budgets(id), id TEXT NOT NULL, item TEXT NOT NULL,
        request_key TEXT NOT NULL, reserved INTEGER NOT NULL, created INTEGER, verified INTEGER,
        state TEXT NOT NULL, started INTEGER NOT NULL, updated INTEGER NOT NULL, PRIMARY KEY(budget,id));
      CREATE TABLE IF NOT EXISTS qa_data_reconciliations(
        budget TEXT NOT NULL REFERENCES qa_data_budgets(id), operation TEXT NOT NULL, actor TEXT NOT NULL,
        note TEXT NOT NULL, created INTEGER NOT NULL, verified INTEGER NOT NULL, at INTEGER NOT NULL);
      CREATE TABLE IF NOT EXISTS qa_data_observations(
        budget TEXT NOT NULL REFERENCES qa_data_budgets(id), item TEXT NOT NULL, required INTEGER NOT NULL,
        found INTEGER NOT NULL, evidence_hash TEXT NOT NULL, checked INTEGER NOT NULL, PRIMARY KEY(budget,item));
      CREATE TABLE IF NOT EXISTS submitter_budget_notifications(
        id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES submitter_accounts(id),
        ticket_id INTEGER NOT NULL REFERENCES tickets(id), budget TEXT NOT NULL UNIQUE REFERENCES qa_data_budgets(id),
        created INTEGER NOT NULL, read_at INTEGER);
    """)
    if "ledger_path" not in {r[1] for r in db.execute("PRAGMA table_info(qa_data_budgets)")}:
        db.execute("ALTER TABLE qa_data_budgets ADD COLUMN ledger_path TEXT")


def automatic_limit():
    try:
        return max(0, min(1000000, int(os.getenv("CHUANGLIAN_DATA_AUTO_LIMIT", DEFAULT_LIMIT))))
    except ValueError:
        return DEFAULT_LIMIT


def inventory_results(root, filename, target, items):
    from . import test_data
    document = test_data.read_json(root, filename)
    if not isinstance(document, dict) or document.get("target_key") != target:
        return {}
    result = {}
    for entry in document.get("items", []):
        if not isinstance(entry, dict):
            continue
        item = next((i for i in items if i["id"] == entry.get("item")), None)
        if not item or item["mode"] != "select_or_create" or item["required"] is None:
            continue
        proof = test_data.read_json(root, str(entry.get("evidence", "")))
        if (not isinstance(proof, dict) or proof.get("target_key") != target
                or proof.get("item") != item["id"] or not proof.get("source") or not proof.get("checked_at")):
            continue
        found = proof.get("found")
        if type(found) is int and 0 <= found <= item["required"]:
            result[item["id"]] = {"required": item["required"], "found": found, "evidence": entry["evidence"]}
    return result


def plan_items(plans):
    items = []
    for code, requirements in plans.items():
        for r in requirements:
            if r.get("mode") not in ("create", "select_or_create"):
                continue
            required = r.get("expected_count")
            maximum = r.get("max_create", required)
            if maximum is None:
                text = str(r.get("prepare", "")) + str(r.get("fallback_create", ""))
                explicit_bulk = re.search(r"大批量|批量|万条|大量", text)
                explicit_large_count = any(
                    int(number) > automatic_limit()
                    for number in re.findall(r"(?<!\d)(\d+)\s*[条行个笔]", text)
                )
                if not (explicit_bulk or explicit_large_count):
                    maximum = 1
            if required is None:
                required = maximum
            items.append({"id": code + ":" + r["key"], "case": code, "key": r["key"],
                          "mode": r["mode"], "maximum": maximum, "required": required})
    return items


def bulk_items(plans):
    """Return only single data items large enough to need human confirmation."""
    limit = automatic_limit()
    return [item for item in plan_items(plans)
            if item["maximum"] is None or item["maximum"] > limit]


def inline_instructions(budget, items):
    """Instructions for on-demand writes during a test run."""
    if not budget:
        return ""
    _, ledger, launcher = budget
    names = "、".join(item["id"] for item in items)
    return f"""
本批含已确认的大批量测试数据项：{names}。平台创建计划 {budget[0]} 已获准并生成受控启动器。
这些大批量项只能在真正执行到需要它们的用例时创建；每次新增或批量导入必须通过
python {launcher.name} --ledger {ledger.name} run --item '用例编号:数据键' --count 实际拟创建条数 --request-key 稳定且唯一的操作标识 -- 已审核脚本命令及参数。
启动器向脚本提供 QA_DATA_WRITE_LIMIT、QA_DATA_WRITE_ITEM、QA_DATA_WRITE_OPERATION 和 QA_DATA_REQUEST_KEY。脚本必须读取并强制限制 QA_DATA_WRITE_LIMIT，批量接口或文件导入也必须限制实际行数。每次提交后按业务标识独立回查，再运行
python {launcher.name} --ledger {ledger.name} reconcile --operation 操作ID --created 实际创建数 --verified 已回查数 --evidence 独立业务回查证据.json。
select_or_create 项在创建前先在候选范围核对已有数量，再用 observe 登记 required、found 和证据，仅创建已核验缺口。查询失败不可填零。请求失败或超时保留预留并先回查真实写入，禁止用新请求标识重复创建。
受控项在 test_data_register.json 的 observed 中必须填写整数「本轮新增数量」，与实际回查通过的创建数量一致；未创建则保持0。仅上述大批量项受此启动器约束；普通单条或小量数据在需要它的用例执行时直接准备并登记，不要提前批量创建。若在执行到该用例前中断，不要执行启动器。
"""


def totals(db, ticket):
    # Active approved plans hold their entire allocation. Finished plans retain
    # confirmed writes and reservations with an uncertain outcome.
    return db.execute("""
      SELECT coalesce(sum(CASE WHEN b.state IN ('approved','interrupted') THEN b.ceiling ELSE
        coalesce((SELECT sum(coalesce(o.created,o.reserved)) FROM qa_data_operations o WHERE o.budget=b.id),0)
        END),0) FROM qa_data_budgets b WHERE b.ticket=? AND b.state IN ('approved','finished','interrupted')
    """, (ticket,)).fetchone()[0]


def create(db, ticket, items):
    known = sum(i["maximum"] or 0 for i in items)
    unknown = any(i["maximum"] is None for i in items)
    auto = not unknown and known + totals(db, ticket) <= automatic_limit()
    bid, now = uuid.uuid4().hex, quality.stamp()
    db.execute("INSERT INTO qa_data_budgets(id,ticket,attempt,items,ceiling,state,created) VALUES(?,?,?,?,?,?,?)",
               (bid, ticket, quality.primary_ref(db, ticket), json.dumps(items, ensure_ascii=False),
                known if auto else None, "approved" if auto else "pending", now))
    if not auto:
        db.execute("""INSERT INTO submitter_budget_notifications(account_id,ticket_id,budget,created)
                      SELECT account_id,ticket_id,?,? FROM ticket_submitters WHERE ticket_id=?""", (bid, now, ticket))
    return bid


def decide(db, ticket, bid, actor, decision, ceiling=None):
    row = db.execute("SELECT * FROM qa_data_budgets WHERE id=? AND ticket=?", (bid, ticket)).fetchone()
    if not row or row["state"] != "pending":
        raise ValueError("计划已变化，请刷新后重试")
    if decision == "defer":
        state, ceiling = "deferred", None
    elif decision == "approve":
        items = json.loads(row["items"])
        known = sum(i["maximum"] or 0 for i in items)
        if type(ceiling) is not int or not 1 <= ceiling <= 1000000 or (not any(i["maximum"] is None for i in items) and ceiling > known):
            raise ValueError("请输入计划范围内的批准数量")
        state = "approved"
    else:
        raise ValueError("无效操作")
    db.execute("UPDATE qa_data_budgets SET state=?,ceiling=?,reviewer=?,reviewed=? WHERE id=?",
               (state, ceiling, actor[:100], quality.stamp(), bid))
    db.execute("UPDATE submitter_budget_notifications SET read_at=coalesce(read_at,?) WHERE budget=?", (quality.stamp(), bid))


def sync(db, bid, path, *, finish=False):
    if path.exists():
        for obs in runtime.observations(path):
            db.execute("""INSERT OR REPLACE INTO qa_data_observations VALUES(?,?,?,?,?,?)""",
                       (bid, obs["item"], obs["required"], obs["found"], obs["evidence_hash"], obs["checked"]))
        for row in runtime.events(path):
            db.execute("""INSERT INTO qa_data_operations VALUES(?,?,?,?,?,?,?,?,?,?)
              ON CONFLICT(budget,id) DO UPDATE SET created=excluded.created,verified=excluded.verified,
                state=excluded.state,updated=excluded.updated""",
              (bid, row["id"], row["item"], row["request_key"], row["reserved"], row["created"],
               row["verified"], row["state"], row["started"], row["updated"]))
    if finish:
        db.execute("UPDATE qa_data_budgets SET state='finished',finished=? WHERE id=? AND state='approved'",
                   (quality.stamp(), bid))


def listing(db, ticket):
    result = []
    definitions = quality.working_definitions(db, ticket)
    for row in db.execute("SELECT * FROM qa_data_budgets WHERE ticket=? ORDER BY created DESC LIMIT 30", (ticket,)):
        item = dict(row)
        plan_items = json.loads(item["items"])
        for plan_item in plan_items:
            definition = definitions.get(plan_item.get("case"), {})
            requirements = definition.get("测试数据方案") or []
            if isinstance(requirements, str):
                try:
                    requirements = json.loads(requirements)
                except ValueError:
                    requirements = []
            requirement = next((
                value for value in requirements if isinstance(value, dict) and value.get("key") == plan_item.get("key")
            ), {}) if isinstance(requirements, list) else {}
            plan_item["caseTitle"] = str(definition.get("用例标题") or plan_item.get("case") or "")
            plan_item["dataNeed"] = str(requirement.get("condition") or requirement.get("prepare") or "")
            plan_item["dataMethod"] = str(requirement.get("prepare") or "")
        item["items"] = plan_items
        item.pop("ledger_path", None)
        item["reconciliations"] = [dict(o) for o in db.execute(
            "SELECT * FROM qa_data_reconciliations WHERE budget=? ORDER BY at DESC", (row["id"],))]
        item["observations"] = [dict(o) for o in db.execute(
            "SELECT * FROM qa_data_observations WHERE budget=? ORDER BY checked,item", (row["id"],))]
        item["operations"] = [dict(op) for op in db.execute(
            "SELECT * FROM qa_data_operations WHERE budget=? ORDER BY started,id LIMIT 1000", (row["id"],))]
        result.append(item)
    return {"automaticLimit": automatic_limit(), "plans": result, "allocated": totals(db, ticket)}


async def open_plan(store, ticket, plans, root, check, inventory=None):
    items = plan_items(plans)
    inventory = inventory or {}
    for item in items:
        if item["id"] in inventory:
            item["inventory"] = inventory[item["id"]]
            item["maximum"] = min(item["maximum"], item["inventory"]["required"] - item["inventory"]["found"])
    if not items:
        return None
    with quality.transaction(store, True) as db:
        bid = create(db, ticket, items)
    try:
        while True:
            check()
            with quality.transaction(store) as db:
                row = db.execute("SELECT state,ceiling FROM qa_data_budgets WHERE id=?", (bid,)).fetchone()
            if row["state"] == "approved":
                break
            if row["state"] != "pending":
                raise ExecutionBlocked("数据创建计划已暂缓，请调整方案后重新执行。")
            await asyncio.sleep(2)
        ledger = root / ("qa-data-budget-" + bid + ".sqlite3")
        runtime.initialize(ledger, {i["id"]: {"maximum": i["maximum"], "mode": i["mode"], "required": i["required"]} for i in items}, row["ceiling"])
        for item in items:
            if inv := item.get("inventory"):
                runtime.observe(ledger, item["id"], inv["required"], inv["found"], root / inv["evidence"])
        with quality.transaction(store, True) as db:
            db.execute("UPDATE qa_data_budgets SET ledger_path=? WHERE id=?", (str(ledger), bid))
        launcher = root / ("qa-data-write-" + bid + ".py")
        shutil.copyfile(Path(runtime.__file__), launcher)
        return bid, ledger, launcher
    except BaseException:
        with quality.transaction(store, True) as db:
            db.execute("UPDATE qa_data_budgets SET state='deferred',finished=? WHERE id=?", (quality.stamp(), bid))
            db.execute("UPDATE submitter_budget_notifications SET read_at=coalesce(read_at,?) WHERE budget=?", (quality.stamp(), bid))
        raise


async def monitor(store, budget):
    bid, ledger, _ = budget
    while True:
        with quality.transaction(store, True) as db:
            sync(db, bid, ledger)
        await asyncio.sleep(2)


def close(store, budget):
    bid, ledger, launcher = budget
    runtime.deactivate(ledger)
    with quality.transaction(store, True) as db:
        sync(db, bid, ledger, finish=True)
    # Keep the ledger for recovery if the process was interrupted. It contains
    # operation identifiers and counts only, never credentials or business data.
    launcher.unlink(missing_ok=True)


def verify_created(batch, budget, requested, *, controlled=None):
    from . import test_data
    register = test_data.read_json(batch, test_data.REGISTER) or {}
    rows = register.get("bindings", []) if isinstance(register, dict) else []
    created = {}
    for row in rows:
        if (isinstance(row, dict) and row.get("case_id") in requested
                and row.get("method") == "created"):
            item = str(row.get("case_id")) + ":" + str(row.get("key"))
            if controlled is not None and item not in controlled:
                continue
            observed = row.get("observed") or {}
            count = observed.get("本轮新增数量") if isinstance(observed, dict) else None
            if count is None and controlled is None:
                count = 1
            if type(count) is not int or count < 1:
                raise ExecutionBlocked("新建数据缺少有效的数量记录。")
            created[item] = created.get(item, 0) + count
    if not created:
        return
    if not budget:
        raise ExecutionBlocked("发现未登记创建预算的数据，请先回查实际写入结果。")
    verified = {}
    for op in runtime.events(budget[1]):
        if op["state"] == "verified":
            verified[op["item"]] = verified.get(op["item"], 0) + (op["verified"] or 0)
    if any(verified.get(item, 0) < count for item, count in created.items()):
        raise ExecutionBlocked("新建数据缺少受控写入及回查记录，请核对已创建数量后处理，禁止重复创建。")
    if controlled is not None and any(created.get(item, 0) != verified.get(item, 0) for item in controlled):
        raise ExecutionBlocked("大批量数据的创建数量与受控写入回查结果不一致，请核对登记后继续。")


def recover(store):
    """Do not release allocations for interrupted writes without reconciliation."""
    with quality.transaction(store, True) as db:
        rows = db.execute("SELECT id,state,ledger_path FROM qa_data_budgets WHERE state IN ('pending','approved')").fetchall()
        for row in rows:
            if row["state"] == "approved":
                if row["ledger_path"] and Path(row["ledger_path"]).is_file():
                    try:
                        runtime.deactivate(Path(row["ledger_path"]))
                        sync(db, row["id"], Path(row["ledger_path"]))
                    except (OSError, ValueError, sqlite3.Error):
                        # Retain the full allocation if the ledger cannot be read.
                        pass
                db.execute("UPDATE qa_data_budgets SET state='interrupted',finished=? WHERE id=?",
                           (quality.stamp(), row["id"]))
            else:
                db.execute("UPDATE qa_data_budgets SET state='deferred',finished=? WHERE id=?",
                           (quality.stamp(), row["id"]))
        db.execute("""UPDATE submitter_budget_notifications SET read_at=coalesce(read_at,?)
          WHERE budget IN (SELECT id FROM qa_data_budgets WHERE state='deferred')""", (quality.stamp(),))


def manual_reconcile(db, ticket, bid, operation, actor, created, verified, note):
    plan = db.execute("SELECT state FROM qa_data_budgets WHERE ticket=? AND id=?", (ticket, bid)).fetchone()
    op = db.execute("SELECT * FROM qa_data_operations WHERE budget=? AND id=?", (bid, operation)).fetchone()
    if not plan or plan["state"] not in ("finished", "interrupted") or not op or op["state"] == "verified":
        raise ValueError("操作仍在运行、已回查或不存在")
    if not 0 <= verified <= created <= op["reserved"] or not note.strip():
        raise ValueError("请核对实际数量并填写业务回查依据")
    at = quality.stamp()
    state = "verified" if created == verified else "reconcile"
    db.execute("UPDATE qa_data_operations SET created=?,verified=?,state=?,updated=? WHERE budget=? AND id=?",
               (created, verified, state, at, bid, operation))
    db.execute("INSERT INTO qa_data_reconciliations VALUES(?,?,?,?,?,?,?)",
               (bid, operation, actor[:100], note[:2000], created, verified, at))
    if state == "verified" and not db.execute(
        "SELECT 1 FROM qa_data_operations WHERE budget=? AND state<>'verified'", (bid,)
    ).fetchone():
        db.execute("UPDATE qa_data_budgets SET state='finished' WHERE id=? AND state='interrupted'", (bid,))
