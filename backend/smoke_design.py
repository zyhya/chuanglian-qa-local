"""Track the design batch that follows a smoke-only execution."""
import json


def staged(payload):
    return payload.get("designScope") == "full" and payload["suite"] == "smoke" and bool(payload.get("productId"))


def request_key(db, ticket):
    attempt = 1 + db.execute("SELECT count(*) FROM ticket_attempts WHERE ticket_id=?", (ticket,)).fetchone()[0]
    return f"smoke-supplement:t{attempt}"


def status(db, ticket):
    key = request_key(db, ticket)
    row = db.execute(
        """SELECT status FROM case_runs WHERE ticket_id=? AND (request_key=? OR request_key LIKE ?)
           ORDER BY id DESC LIMIT 1""",
        (ticket, key, key + ":%"),
    ).fetchone()
    return row["status"] if row else None


def enqueue(db, ticket, result, stamp):
    if result.get("suite") != "smoke" or not result.get("runId") or not result.get("counts"):
        return
    payload = json.loads(db.execute("SELECT payload FROM tickets WHERE id=?", (ticket,)).fetchone()[0])
    if not staged(payload):
        return
    added = db.execute(
        """INSERT OR IGNORE INTO case_runs(ticket_id,request_key,mode,selection,definitions,created,updated)
           VALUES (?,?,'design','[]','[]',?,?)""",
        (ticket, request_key(db, ticket), stamp, stamp),
    ).rowcount
    if added:
        db.execute(
            "UPDATE tickets SET events=json_insert(events,'$[#]',json(?)) WHERE id=?",
            (json.dumps({"at": stamp, "text": "冒烟批次结束，剩余用例补充与评审已排队"}, ensure_ascii=False), ticket),
        )
