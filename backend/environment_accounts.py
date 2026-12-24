"""Environment-owned login sets. Only the per-environment editor can read usernames."""
from collections import defaultdict
import json

from . import accounts


def key(row):
    return row["username"], row.get("organization", "")


def read(db, vault, eid):
    row = db.execute("SELECT credential,revision FROM environment_logins WHERE environment_id=?", (eid,)).fetchone()
    return (vault.open(row["credential"]), row["revision"]) if row else ([], 0)


def write(db, vault, eid, rows, revision):
    db.execute("""INSERT INTO environment_logins VALUES(?,?,?,?)
                  ON CONFLICT(environment_id) DO UPDATE SET credential=excluded.credential,
                  account_count=excluded.account_count,revision=excluded.revision""",
               (eid, vault.seal(rows), len(rows), revision + 1))


def update(db, vault, eid, additions, removals, revision):
    saved, current = read(db, vault, eid)
    if revision != current:
        raise ValueError("环境账号已被更新，请重新打开后再保存")
    for row in additions:
        if row.get("environmentId") not in (None, eid):
            raise ValueError("账号表中的环境编号与当前环境不一致")
    incoming = accounts.distinct([r | {"environmentId": eid} for r in additions])
    merged = {key(r): r for r in saved}
    for row in removals:
        merged.pop(key(row), None)
    merged.update((key(r), r) for r in incoming)
    rows = accounts.distinct(list(merged.values()))
    if saved != rows:
        write(db, vault, eid, rows, current)
    return len(rows)


def selected(db, project_id, product_id, ids, *, enabled=True):
    if not ids or len(set(ids)) != len(ids):
        raise ValueError("请选择至少一个测试终端，环境不能重复")
    rows = db.execute("""SELECT e.*,coalesce(a.account_count,0) AS testLoginCount FROM environments e
        JOIN products p ON p.id=e.productId JOIN projects j ON j.id=p.projectId
        LEFT JOIN environment_logins a ON a.environment_id=e.id
        WHERE p.id=? AND j.id=? AND e.id IN (SELECT value FROM json_each(?))
        AND (?=0 OR (j.enabled AND p.enabled AND e.enabled))""",
        (product_id, project_id, json.dumps(ids), int(enabled)))
    by_id = {row["id"]: dict(row) for row in rows}
    if set(ids) != by_id.keys():
        raise ValueError("所选测试终端已停用或与项目、产品不匹配，请检查产品环境配置")
    return [by_id[eid] for eid in ids]


def target(endpoints):
    return next((e["entry"] for e in endpoints if e["terminal"] not in ("native","miniapp")), "")


def ticket_target(snapshot, endpoints):
    """Keep the ticket's original target when auxiliary environments are appended."""
    auxiliary = {int(value) for value in snapshot.get("auxiliaryEnvironmentIds") or ()}
    primary = [endpoint for endpoint in endpoints if endpoint["id"] not in auxiliary]
    return target(primary or endpoints)


def migrate(db, vault):
    """Import only unambiguous explicit bindings to the original product and endpoint, once."""
    db.execute("BEGIN IMMEDIATE")
    if db.execute("SELECT 1 FROM account_migrations WHERE name='environment-v1'").fetchone():
        db.commit()
        return
    candidates = {}
    imported = defaultdict(dict)
    conflicts = set()
    for row in db.execute("""SELECT t.id,t.payload,l.credential FROM tickets t LEFT JOIN ticket_logins l
                             ON l.ticket_id=t.id WHERE json_extract(payload,'$.productId') IS NOT NULL"""):
        p = json.loads(row["payload"])
        ids = p.get("environmentIds", [])
        try:
            envs = selected(db, p.get("projectId"), p["productId"], ids, enabled=False)
        except ValueError:
            continue
        previous = {e["id"]: e for e in p.get("testEnvironments", [])}
        logins = vault.open(row["credential"]) if row["credential"] else []
        if any(a.get("environmentId") not in ids for a in logins):
            continue
        if any((previous.get(e["id"], {}).get("entry"), previous.get(e["id"], {}).get("terminal"))
               != (e["entry"], e["terminal"]) for e in envs):
            continue
        candidates[row["id"]] = ids
        for a in logins:
            eid = a["environmentId"]
            group = imported[eid]
            if key(a) in group and group[key(a)] != a:
                conflicts.add(eid)
            group[key(a)] = a
    conflicts.update(eid for eid, rows in imported.items() if len(rows) > accounts.LIMIT)
    for eid, rows in imported.items():
        if eid not in conflicts:
            write(db, vault, eid, list(rows.values()), 0)
    for tid, ids in candidates.items():
        if conflicts.isdisjoint(ids):
            db.execute("UPDATE tickets SET payload=json_set(payload,'$.accountSource','environment') WHERE id=?", (tid,))
    db.execute("INSERT INTO account_migrations VALUES('environment-v1')")
    db.commit()
