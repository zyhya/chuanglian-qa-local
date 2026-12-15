"""Standalone controlled write launcher and durable operation ledger for preparation."""
import argparse
import os
import json
import hashlib
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import uuid


def connect(path):
    db = sqlite3.connect(path, timeout=20)
    db.row_factory = sqlite3.Row
    return db


def initialize(path, items, limit):
    with connect(path) as db:
        db.executescript("""
          CREATE TABLE IF NOT EXISTS policy(id INTEGER PRIMARY KEY CHECK(id=1), items TEXT, ceiling INTEGER, active INTEGER DEFAULT 1);
          CREATE TABLE IF NOT EXISTS observations(item TEXT PRIMARY KEY, required INTEGER, found INTEGER,
            evidence_hash TEXT, checked INTEGER);
          CREATE TABLE IF NOT EXISTS operations(id TEXT PRIMARY KEY, item TEXT, request_key TEXT UNIQUE,
            reserved INTEGER, created INTEGER, verified INTEGER, state TEXT, started INTEGER, updated INTEGER);
        """)
        db.execute("INSERT OR IGNORE INTO policy(id,items,ceiling) VALUES(1,?,?)", (json.dumps(items), limit))


def observe(path, item, required, found, evidence):
    if type(required) is not int or type(found) is not int or not 0 <= found <= required or required < 1:
        raise ValueError("查询数量无效")
    file = Path(evidence).resolve()
    root = Path(path).resolve().parent
    if not file.is_relative_to(root) or not file.is_file() or file.stat().st_size > 1024 * 1024:
        raise ValueError("请提供本批目录内的脱敏回查 JSON")
    raw = file.read_bytes()
    proof = json.loads(raw)
    if not isinstance(proof, dict) or not proof.get("source") or not proof.get("checked_at") or proof.get("found") != found or proof.get("item") != item:
        raise ValueError("回查证据须包含 source、checked_at 和实际 found 数量")
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        policy = db.execute("SELECT * FROM policy WHERE id=1").fetchone()
        if not policy["active"]:
            raise ValueError("本轮预算已关闭")
        rules = json.loads(policy["items"])
        if item in rules and rules[item].get("required") is not None and required != rules[item]["required"]:
            raise ValueError("查询目标数量与已审计划不一致")
        if item not in rules:
            raise ValueError("数据项不在授权计划中")
        old = db.execute("SELECT * FROM observations WHERE item=?", (item,)).fetchone()
        if old and db.execute("SELECT 1 FROM operations WHERE item=?", (item,)).fetchone():
            raise ValueError("已有创建请求，请先完成原请求对账")
        db.execute("INSERT OR REPLACE INTO observations VALUES(?,?,?,?,?)",
                   (item, required, found, hashlib.sha256(raw).hexdigest(), int(time.time()*1000)))


def reserve(path, item, count, request_key):
    if type(count) is not int or count < 1 or not request_key or len(request_key) > 160:
        raise ValueError("需要正整数数量和稳定的请求标识")
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        policy = db.execute("SELECT * FROM policy WHERE id=1").fetchone()
        if not policy["active"]:
            raise ValueError("本轮预算已关闭")
        limits = json.loads(policy["items"])
        if item not in limits:
            raise ValueError("数据项不在授权计划中")
        if db.execute("SELECT 1 FROM operations WHERE request_key=?", (request_key,)).fetchone():
            raise ValueError("请求标识已使用，请先核对原操作结果")
        if db.execute("SELECT 1 FROM operations WHERE item=? AND state<>'verified'", (item,)).fetchone():
            raise ValueError("本项已有结果待核实的请求，请先回查")
        # An uncertain or failed submission keeps its reservation until reconciled.
        used = db.execute("SELECT coalesce(sum(coalesce(created,reserved)),0) FROM operations").fetchone()[0]
        item_used = db.execute("SELECT coalesce(sum(coalesce(created,reserved)),0) FROM operations WHERE item=?", (item,)).fetchone()[0]
        rule = limits[item]
        ceiling = rule["maximum"]
        observation = db.execute("SELECT * FROM observations WHERE item=?", (item,)).fetchone()
        if rule["mode"] == "select_or_create" and not observation:
            raise ValueError("请先核验并登记已有数量，再创建缺口")
        if observation and item_used + count > observation["required"] - observation["found"]:
            raise ValueError("超过已核验的缺口数量")
        if used + count > policy["ceiling"] or (ceiling is not None and item_used + count > ceiling):
            raise ValueError("超过已批准的创建数量，请重新核对并申请计划")
        op, now = uuid.uuid4().hex, int(time.time() * 1000)
        db.execute("INSERT INTO operations VALUES(?,?,?,?,NULL,NULL,'submitted',?,?)",
                   (op, item, request_key, count, now, now))
        return op


def reconcile(path, op, created, verified, evidence):
    proof_path = Path(evidence).resolve()
    if not proof_path.is_relative_to(Path(path).resolve().parent) or not proof_path.is_file():
        raise ValueError("请提供本批目录内的独立业务回查证据")
    proof = json.loads(proof_path.read_text(encoding="utf-8"))
    if (not isinstance(proof, dict) or proof.get("operation") != op or proof.get("created") != created
            or proof.get("verified") != verified or not proof.get("source") or not proof.get("checked_at")):
        raise ValueError("回查证据须包含操作标识、创建数、回查数、来源和时间")
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM operations WHERE id=?", (op,)).fetchone()
        if not row or row["state"] == "verified":
            raise ValueError("操作不存在或已经完成对账")
        if not (type(created) is int and type(verified) is int and 0 <= verified <= created <= row["reserved"]):
            raise ValueError("实际数量须满足 0 ≤ 已回查 ≤ 已创建 ≤ 已预留")
        db.execute("UPDATE operations SET created=?,verified=?,state=?,updated=? WHERE id=?",
                   (created, verified, "verified" if verified == created else "reconcile", int(time.time()*1000), op))


def uncertain(path, op):
    with connect(path) as db:
        db.execute("UPDATE operations SET state='unknown',updated=? WHERE id=? AND state='submitted'",
                   (int(time.time()*1000), op))


def deactivate(path):
    with connect(path) as db:
        db.execute("UPDATE policy SET active=0 WHERE id=1")


def events(path):
    with connect(path) as db:
        return [dict(row) for row in db.execute("SELECT * FROM operations ORDER BY started,id")]


def checked_command(command, ledger):
    """Only launch a batch-local Python or Playwright script with a budget contract."""
    root = Path(ledger).resolve().parent
    if len(command) < 2:
        raise ValueError("请使用本批 Python 或 qa-playwright 脚本")
    executable = Path(command[0]).name.lower()
    if executable not in ("python", "python3", "python.exe", "python3.exe", "qa-playwright", "qa-playwright.exe"):
        raise ValueError("受控写入仅支持本批 Python 或 qa-playwright 脚本")
    script = Path(command[1]).resolve()
    if not script.is_relative_to(root) or script.suffix != ".py" or not script.is_file():
        raise ValueError("写入脚本须位于当前批次目录")
    if b"QA_DATA_WRITE_LIMIT" not in script.read_bytes():
        raise ValueError("写入脚本须读取并限制 QA_DATA_WRITE_LIMIT")
    if executable.startswith("python"):
        command[0] = sys.executable
    command[1] = str(script)
    return command


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ledger", required=True)
    sub = parser.add_subparsers(dest="action", required=True)
    run = sub.add_parser("run")
    run.add_argument("--item", required=True)
    run.add_argument("--count", type=int, required=True)
    run.add_argument("--request-key", required=True)
    run.add_argument("command", nargs=argparse.REMAINDER)
    obs = sub.add_parser("observe")
    obs.add_argument("--item", required=True)
    obs.add_argument("--required", type=int, required=True)
    obs.add_argument("--found", type=int, required=True)
    obs.add_argument("--evidence", required=True)
    rec = sub.add_parser("reconcile")
    rec.add_argument("--operation", required=True)
    rec.add_argument("--created", type=int, required=True)
    rec.add_argument("--verified", type=int, required=True)
    rec.add_argument("--evidence", required=True)
    args = parser.parse_args()
    try:
        if args.action == "observe":
            observe(args.ledger, args.item, args.required, args.found, args.evidence)
            return
        if args.action == "reconcile":
            reconcile(args.ledger, args.operation, args.created, args.verified, args.evidence)
            return
        command = args.command
        if command and command[0] == "--":
            command = command[1:]
        if not command:
            parser.error("请提供已审核的写入命令")
        command = checked_command(command, args.ledger)
        op = reserve(args.ledger, args.item, args.count, args.request_key)
        print(json.dumps({"operation": op}), flush=True)
        try:
            env = os.environ.copy()
            env.update(QA_DATA_WRITE_LIMIT=str(args.count), QA_DATA_WRITE_ITEM=args.item,
                       QA_DATA_WRITE_OPERATION=op, QA_DATA_REQUEST_KEY=args.request_key)
            result = subprocess.run(command, check=False, env=env)
            if result.returncode:
                uncertain(args.ledger, op)
            else:
                # Successful exit does not prove the business write succeeded.
                uncertain(args.ledger, op)
            raise SystemExit(result.returncode)
        except BaseException:
            uncertain(args.ledger, op)
            raise
    except (ValueError, sqlite3.Error, OSError) as exc:
        parser.exit(2, str(exc) + "\n")


if __name__ == "__main__":
    main()


def observations(path):
    with connect(path) as db:
        return [dict(row) for row in db.execute("SELECT * FROM observations ORDER BY checked,item")]
