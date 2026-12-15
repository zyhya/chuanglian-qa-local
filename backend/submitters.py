"""Account ownership and in-platform requirement notifications."""

import hashlib
import json
import re
import secrets
from contextlib import closing

from . import roles


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS submitter_accounts(
            id INTEGER PRIMARY KEY,
            username TEXT NOT NULL COLLATE NOCASE UNIQUE,
            display_name TEXT NOT NULL,
            salt BLOB NOT NULL,
            digest BLOB NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS ticket_submitters(
            ticket_id INTEGER PRIMARY KEY REFERENCES tickets(id),
            account_id INTEGER NOT NULL REFERENCES submitter_accounts(id)
        );
        CREATE INDEX IF NOT EXISTS ticket_submitters_account ON ticket_submitters(account_id,ticket_id);
        CREATE TABLE IF NOT EXISTS submitter_notifications(
            id INTEGER PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES submitter_accounts(id),
            ticket_id INTEGER NOT NULL REFERENCES tickets(id),
            review_id INTEGER NOT NULL REFERENCES requirement_reviews(id),
            fingerprint TEXT NOT NULL,
            pending INTEGER NOT NULL,
            created INTEGER NOT NULL,
            read_at INTEGER,
            UNIQUE(account_id,ticket_id)
        );
        CREATE TABLE IF NOT EXISTS submitter_preflight_notifications(
            id INTEGER PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES submitter_accounts(id),
            ticket_id INTEGER NOT NULL REFERENCES tickets(id),
            state TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            created INTEGER NOT NULL,
            read_at INTEGER,
            UNIQUE(account_id,ticket_id)
        );
        CREATE TABLE IF NOT EXISTS submitter_data_notifications(
            id INTEGER PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES submitter_accounts(id),
            ticket_id INTEGER NOT NULL REFERENCES tickets(id),
            attempt TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            pending INTEGER NOT NULL,
            created INTEGER NOT NULL,
            read_at INTEGER,
            UNIQUE(account_id,ticket_id)
        );
    """)


def listing(db, user=None):
    own = roles.current_permissions(db, user) if user else set()
    return [
        {k: row[k] for k in ("id", "username", "displayName", "enabled", "roleId", "roleName")}
        | {"manageable": set(json.loads(row["menus"])) <= own}
        for row in db.execute("""
            SELECT a.id,a.username,a.display_name AS displayName,a.enabled,
                   r.id AS roleId,r.name AS roleName,r.menus
            FROM submitter_accounts a JOIN workspace_account_roles ar ON ar.account_id=a.id
            JOIN workspace_roles r ON r.id=ar.role_id ORDER BY a.id DESC
        """)
    ]


def options(db):
    return [dict(row) for row in db.execute(
        "SELECT id,username,display_name AS displayName,enabled FROM submitter_accounts ORDER BY username"
    )]


def create(store, user, username, name, password, role_id, password_hash):
    username = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,63}", username) or username == "admin":
        raise ValueError("账号须为 2–64 位字母、数字、点、下划线或短横线，以字母或数字开头")
    salt = secrets.token_bytes(16)
    digest = password_hash(password, salt)
    with closing(store.connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        role = roles.by_id(db, role_id)
        roles.assert_manage(db, user, "accounts", role["menus"])
        row = db.execute("""
            INSERT INTO submitter_accounts(username,display_name,salt,digest) VALUES (?,?,?,?)
            ON CONFLICT(username) DO NOTHING
            RETURNING id,username,display_name AS displayName,enabled
        """, (username, name, salt, digest)).fetchone()
        if not row:
            raise ValueError("该账号已存在")
        db.execute("INSERT INTO workspace_account_roles VALUES(?,?)", (row["id"], role["id"]))
        db.commit()
        return dict(row) | {"roleId": role["id"], "roleName": role["name"], "manageable": True}


def reset_password(store, user, account_id, password, password_hash):
    salt = secrets.token_bytes(16)
    digest = password_hash(password, salt)
    with closing(store.connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        role = roles.account_role(db, account_id)
        roles.assert_manage(db, user, "accounts", role["menus"])
        db.execute("UPDATE submitter_accounts SET salt=?,digest=? WHERE id=?", (salt, digest, account_id))
        db.execute("DELETE FROM submitter_sessions WHERE account_id=?", (account_id,))
        db.commit()


def owner(db, ticket_id):
    row = db.execute("""
        SELECT a.id,a.username,a.display_name AS displayName
        FROM ticket_submitters t JOIN submitter_accounts a ON a.id=t.account_id WHERE t.ticket_id=?
    """, (ticket_id,)).fetchone()
    return dict(row) if row else None


def owns(db, account_id, ticket_id):
    return bool(db.execute(
        """SELECT 1 FROM ticket_submitters t JOIN submitter_accounts a ON a.id=t.account_id
           WHERE t.account_id=? AND t.ticket_id=? AND a.enabled=1""",
        (account_id, ticket_id),
    ).fetchone())


def notify_pending(db, ticket_id, review_id, document, stamp, *, reopened=False):
    account = owner(db, ticket_id)
    if not account:
        return
    pending = sorted((q["id"], q["title"], q["ask"], q["status"]) for q in document["questions"]
                     if q["status"] != "answered")
    if not pending:
        db.execute("UPDATE submitter_notifications SET pending=0 WHERE account_id=? AND ticket_id=?",
                   (account["id"], ticket_id))
        return
    fingerprint = hashlib.sha256(json.dumps(pending, ensure_ascii=False).encode()).hexdigest()
    db.execute("""
        INSERT INTO submitter_notifications(account_id,ticket_id,review_id,fingerprint,pending,created)
        VALUES(?,?,?,?,?,?) ON CONFLICT(account_id,ticket_id) DO UPDATE SET
        review_id=excluded.review_id,fingerprint=excluded.fingerprint,pending=excluded.pending,
        created=excluded.created,read_at=NULL
        WHERE submitter_notifications.fingerprint<>excluded.fingerprint
           OR submitter_notifications.pending=0 OR ?
    """, (account["id"], ticket_id, review_id, fingerprint, len(pending), stamp, reopened))


def assign(db, ticket_id, account_id, stamp):
    if not db.execute("SELECT 1 FROM tickets WHERE id=?", (ticket_id,)).fetchone():
        raise KeyError(ticket_id)
    previous = owner(db, ticket_id)
    if account_id is None:
        db.execute("DELETE FROM ticket_submitters WHERE ticket_id=?", (ticket_id,))
        return None
    if not db.execute("SELECT 1 FROM submitter_accounts WHERE id=? AND enabled=1", (account_id,)).fetchone():
        raise ValueError("请选择有效的提测人账号")
    db.execute("""
        INSERT INTO ticket_submitters VALUES(?,?) ON CONFLICT(ticket_id) DO UPDATE SET account_id=excluded.account_id
    """, (ticket_id, account_id))
    review = db.execute("""
        SELECT id, document FROM requirement_reviews WHERE ticket_id=? ORDER BY id DESC LIMIT 1
    """, (ticket_id,)).fetchone()
    if review:
        notify_pending(db, ticket_id, review["id"], json.loads(review["document"]), stamp,
                       reopened=not previous or previous["id"] != account_id)
    if not previous or previous["id"] != account_id:
        pending = db.execute("""
            SELECT result->>'$.reviewPreflight.state', result->>'$.reviewPreflight.checks'
            FROM tickets WHERE id=? AND status='blocked'
        """, (ticket_id,)).fetchone()
        if pending and pending[0] in ("failed", "manual"):
            from .quality import digest
            notify_preflight(db, ticket_id, pending[0], digest([pending[0], json.loads(pending[1])]), stamp)
        notify_data_preparation(db, ticket_id, stamp)
    return owner(db, ticket_id)


def notify_preflight(db, ticket_id, state, fingerprint, stamp):
    account = owner(db, ticket_id)
    if account:
        db.execute("""
            INSERT INTO submitter_preflight_notifications(account_id,ticket_id,state,fingerprint,created)
            VALUES(?,?,?,?,?) ON CONFLICT(account_id,ticket_id) DO UPDATE SET
                state=excluded.state,fingerprint=excluded.fingerprint,created=excluded.created,read_at=NULL
            WHERE state<>excluded.state OR fingerprint<>excluded.fingerprint
        """, (account["id"], ticket_id, state, fingerprint, stamp))


def resolve_preflight(db, ticket_id, stamp):
    db.execute("""
        UPDATE submitter_preflight_notifications SET state='resolved',read_at=coalesce(read_at,?)
        WHERE ticket_id=? AND state<>'resolved'
    """, (stamp, ticket_id))


def notify_data_preparation(db, ticket_id, stamp):
    from .quality import digest, primary_ref

    account = owner(db, ticket_id)
    if not account:
        return
    attempt = primary_ref(db, ticket_id)
    blocked = [tuple(row) for row in db.execute("""
        SELECT code,reason FROM qa_data_preparation WHERE ticket=? AND attempt=? AND state='blocked'
        ORDER BY code
    """, (ticket_id, attempt))]
    if not blocked:
        db.execute("""
            UPDATE submitter_data_notifications SET pending=0,read_at=coalesce(read_at,?)
            WHERE ticket_id=? AND attempt=?
        """, (stamp, ticket_id, attempt))
        return
    db.execute("""
        INSERT INTO submitter_data_notifications(account_id,ticket_id,attempt,fingerprint,pending,created)
        VALUES(?,?,?,?,?,?) ON CONFLICT(account_id,ticket_id) DO UPDATE SET
            attempt=excluded.attempt,fingerprint=excluded.fingerprint,pending=excluded.pending,
            created=excluded.created,read_at=NULL
        WHERE attempt<>excluded.attempt OR fingerprint<>excluded.fingerprint OR pending=0
    """, (account["id"], ticket_id, attempt, digest(blocked), len(blocked), stamp))


def inbox(db, account_id):
    visible = """
        SELECT n.id,n.ticket_id AS ticketId,n.pending,n.created,n.read_at AS readAt,'questions' AS kind,NULL AS state,
               json_extract(t.payload,'$.title') AS title
        FROM submitter_notifications n JOIN ticket_submitters s USING (ticket_id,account_id)
        JOIN tickets t ON t.id=n.ticket_id
        WHERE n.account_id=?
        UNION ALL
        SELECT n.id,n.ticket_id,0,n.created,n.read_at,'preflight',n.state,t.payload->>'$.title'
        FROM submitter_preflight_notifications n JOIN ticket_submitters s USING (ticket_id,account_id)
        JOIN tickets t ON t.id=n.ticket_id
        WHERE n.account_id=? AND (n.state='resolved' OR
             (t.status='blocked' AND t.result->>'$.reviewPreflight.state' IS NOT NULL))
        UNION ALL
        SELECT n.id,n.ticket_id,n.pending,n.created,n.read_at,'data',NULL,t.payload->>'$.title'
        FROM submitter_data_notifications n JOIN ticket_submitters s USING (ticket_id,account_id)
        JOIN tickets t ON t.id=n.ticket_id
        WHERE n.account_id=? AND n.attempt='t'||(1+(SELECT count(*) FROM ticket_attempts WHERE ticket_id=t.id))
        UNION ALL
        SELECT n.id,n.ticket_id,1,n.created,n.read_at,'budget',b.state,t.payload->>'$.title'
        FROM submitter_budget_notifications n JOIN ticket_submitters s USING (ticket_id,account_id)
        JOIN tickets t ON t.id=n.ticket_id JOIN qa_data_budgets b ON b.id=n.budget
        WHERE n.account_id=?
    """
    args = (account_id, account_id, account_id, account_id)
    rows = db.execute(f"SELECT * FROM ({visible}) ORDER BY created DESC,id DESC LIMIT 100", args).fetchall()
    unread = db.execute(f"SELECT count(*) FROM ({visible}) WHERE readAt IS NULL", args).fetchone()[0]
    return {"items": [dict(row) for row in rows], "unread": unread}


def mark_read(db, account_id, notice_id, stamp, kind="questions"):
    table = {
        "questions": "submitter_notifications",
        "preflight": "submitter_preflight_notifications",
        "data": "submitter_data_notifications",
        "budget": "submitter_budget_notifications",
    }[kind]
    return bool(db.execute(f"""
        UPDATE {table} SET read_at=coalesce(read_at,?)
        WHERE id=? AND account_id=? AND EXISTS(
            SELECT 1 FROM ticket_submitters s WHERE s.ticket_id={table}.ticket_id AND s.account_id=?
        )
    """, (stamp, notice_id, account_id, account_id)).rowcount)
