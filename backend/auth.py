import hashlib
import hmac
import json
import os
import secrets
import time
from contextlib import closing

from .store import Store

COOKIE = "clqa_session"
LIFETIME = 12 * 60 * 60
ADMIN = {"username": "admin", "role": "superadmin"}


def password_hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(
        password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 << 20
    )


def token_hash(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


class TooManyAttempts(Exception):
    pass


class InactiveSession(Exception):
    pass


def record_failed_attempt(db, key, stamp):
    db.execute(
        """INSERT INTO login_attempts VALUES(?,1,?)
           ON CONFLICT(client) DO UPDATE SET count=count+1""",
        (key, stamp + 300),
    )


class AdminAuth:
    def __init__(self, store: Store):
        self.store = store
        with closing(store.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS admin_account (
                    id INTEGER PRIMARY KEY CHECK(id=1), salt BLOB NOT NULL, digest BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS admin_sessions (token BLOB PRIMARY KEY, expires INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS submitter_sessions (
                    token BLOB PRIMARY KEY, expires INTEGER NOT NULL,
                    account_id INTEGER NOT NULL REFERENCES submitter_accounts(id)
                );
                CREATE TABLE IF NOT EXISTS login_attempts (client TEXT PRIMARY KEY, count INTEGER NOT NULL, until INTEGER NOT NULL);
            """)
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM admin_account").fetchone():
                password = os.environ.get("CHUANGLIAN_ADMIN_PASSWORD")
                if not password:
                    path = store.directory / "admin-initial-password"
                    try:
                        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    except FileExistsError:
                        password = path.read_text().strip()
                        if not password:
                            raise RuntimeError(
                                "初始密码文件为空，请在首次启动时设置 CHUANGLIAN_ADMIN_PASSWORD"
                            )
                    else:
                        password = "123456"
                        with os.fdopen(fd, "w") as file:
                            file.write(password + "\n")
                            file.flush()
                            os.fsync(file.fileno())
                if len(password) > 256:
                    raise ValueError("超管密码最多 256 个字符")
                salt = secrets.token_bytes(16)
                db.execute(
                    "INSERT INTO admin_account VALUES(1,?,?)",
                    (salt, password_hash(password, salt)),
                )
            db.commit()

    def login(self, username, password, client):
        now = int(time.time())
        with closing(self.store.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM login_attempts WHERE until<=?", (now,))
            attempts = db.execute(
                "SELECT count FROM login_attempts WHERE client=?", (client,)
            ).fetchone()
            if attempts and attempts["count"] >= 8:
                raise TooManyAttempts
            admin = username == ADMIN["username"]
            person = None if admin else db.execute(
                "SELECT id,salt,digest FROM submitter_accounts WHERE username=? AND enabled=1", (username,)
            ).fetchone()
            account = person or db.execute("SELECT salt,digest FROM admin_account").fetchone()
            valid = hmac.compare_digest(password_hash(password, account["salt"]), account["digest"])
            if not (admin or person) or not valid:
                record_failed_attempt(db, client, now)
                db.commit()
                return None
            db.execute("DELETE FROM login_attempts WHERE client=?", (client,))
            db.execute("DELETE FROM admin_sessions WHERE expires<=?", (now,))
            db.execute("DELETE FROM submitter_sessions WHERE expires<=?", (now,))
            token = secrets.token_urlsafe(32)
            session = (token_hash(token), now + LIFETIME)
            if admin:
                db.execute("INSERT INTO admin_sessions VALUES(?,?)", session)
            else:
                db.execute("INSERT INTO submitter_sessions VALUES(?,?,?)", (*session, person["id"]))
            db.commit()
            return token

    def _active_member(self, db, token, stamp):
        row = db.execute("""
            SELECT a.id,a.salt,a.digest FROM submitter_sessions s
            JOIN submitter_accounts a ON a.id=s.account_id
            WHERE s.token=? AND s.expires>? AND a.enabled=1
        """, (token_hash(token), stamp)).fetchone()
        if row is None:
            raise InactiveSession
        return row

    def update_profile(self, token, display_name):
        with closing(self.store.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            member = self._active_member(db, token, int(time.time()))
            db.execute("UPDATE submitter_accounts SET display_name=? WHERE id=?", (display_name, member["id"]))
            db.commit()

    def change_password(self, token, current_password, new_password):
        with closing(self.store.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            stamp = int(time.time())
            member = self._active_member(db, token, stamp)
            account_id = member["id"]
            key = f"password:{account_id}"
            db.execute("DELETE FROM login_attempts WHERE client=? AND until<=?", (key, stamp))
            attempts = db.execute("SELECT count FROM login_attempts WHERE client=?", (key,)).fetchone()
            if attempts and attempts["count"] >= 8:
                raise TooManyAttempts
            if not hmac.compare_digest(password_hash(current_password, member["salt"]), member["digest"]):
                record_failed_attempt(db, key, stamp)
                db.commit()
                raise ValueError("当前密码不正确")
            if current_password == new_password:
                raise ValueError("新密码须与当前密码不同")
            salt = secrets.token_bytes(16)
            digest = password_hash(new_password, salt)
            db.execute("UPDATE submitter_accounts SET salt=?,digest=? WHERE id=?", (salt, digest, account_id))
            db.execute("DELETE FROM submitter_sessions WHERE account_id=?", (account_id,))
            db.execute("DELETE FROM login_attempts WHERE client=?", (key,))
            db.commit()

    def user(self, token):
        if not token:
            return None
        key, stamp = token_hash(token), int(time.time())
        with closing(self.store.connect()) as db:
            if db.execute("SELECT 1 FROM admin_sessions WHERE token=? AND expires>?", (key, stamp)).fetchone():
                return ADMIN
            row = db.execute("""
                SELECT a.id,a.username,a.display_name AS displayName,r.id AS roleId,r.name AS roleName,r.menus
                FROM submitter_sessions s JOIN submitter_accounts a ON a.id=s.account_id
                JOIN workspace_account_roles ar ON ar.account_id=a.id JOIN workspace_roles r ON r.id=ar.role_id
                WHERE s.token=? AND s.expires>? AND a.enabled=1
            """, (key, stamp)).fetchone()
            return dict(row) | {"role": "submitter", "menus": json.loads(row["menus"])} if row else None

    def authenticated(self, token):
        user = self.user(token)
        return bool(user and user["role"] == "superadmin")

    def logout(self, token):
        if token:
            with closing(self.store.connect()) as db:
                db.execute(
                    "DELETE FROM admin_sessions WHERE token=?", (token_hash(token),)
                )
                db.execute("DELETE FROM submitter_sessions WHERE token=?", (token_hash(token),))
