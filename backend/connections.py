import base64
import hashlib
import hmac
import json
import os
import re
import sqlite3
import ssl
import tempfile
from contextlib import closing
from typing import Annotated, Literal

import pymongo
import pymysql
from bson import json_util
from bson.errors import BSONError
from cryptography.fernet import Fernet
from pydantic import (
    BaseModel,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from .catalog import Short


class ConnectionInput(BaseModel):
    name: Short
    engine: Literal["mysql", "mongo"]
    host: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=253)
    ]
    port: int = Field(ge=1, le=65535)
    database: Short
    username: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=128)
    ] = ""
    password: Annotated[str, StringConstraints(max_length=2048)] | None = None
    authSource: Short = "admin"
    tls: bool = True
    enabled: bool = True

    @field_validator("host")
    @classmethod
    def hostname(cls, v):
        if not re.fullmatch(r"[a-zA-Z0-9_.:-]+", v):
            raise ValueError("请填写数据库主机名或 IP")
        return v

    @model_validator(mode="after")
    def account(self):
        if self.engine == "mysql" and not self.username:
            raise ValueError("请填写 MySQL 用户名")
        if not self.username and self.password:
            raise ValueError("请同时填写数据库用户名")
        return self


def canonical(data):
    return json.dumps(
        data, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode()


class Vault:
    def __init__(self, directory, db):
        db.execute("BEGIN IMMEDIATE")
        path = directory / "credentials.key"
        if not path.exists():
            if db.execute(
                "SELECT 1 FROM project_databases UNION ALL SELECT 1 FROM ticket_inputs "
                "UNION ALL SELECT 1 FROM ticket_logins UNION ALL SELECT 1 FROM environment_logins UNION ALL SELECT 1 FROM model_keys LIMIT 1"
            ).fetchone():
                raise RuntimeError("数据目录缺少 credentials.key，请恢复配套密钥")
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
                tmp.write(Fernet.generate_key())
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
        key = path.read_bytes()
        self.cipher = Fernet(key)
        self.signing_key = hmac.digest(
            base64.urlsafe_b64decode(key), b"submission fingerprint", "sha256"
        )
        db.commit()

    def seal(self, data):
        return self.cipher.encrypt(canonical(data))

    def open(self, value):
        return json.loads(self.cipher.decrypt(value))

    def signature(self, data):
        return hmac.new(self.signing_key, canonical(data), hashlib.sha256).hexdigest()


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS environment_logins(
            environment_id INTEGER PRIMARY KEY REFERENCES environments(id), credential BLOB NOT NULL,
            account_count INTEGER NOT NULL, revision INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS account_migrations(name TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS ticket_logins(
            ticket_id INTEGER PRIMARY KEY REFERENCES tickets(id), credential BLOB NOT NULL
        );
        CREATE TABLE IF NOT EXISTS project_databases(
            id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id),
            name TEXT NOT NULL COLLATE NOCASE, settings TEXT NOT NULL, credential BLOB NOT NULL,
            UNIQUE(project_id,name)
        );
        CREATE TABLE IF NOT EXISTS ticket_inputs(
            ticket_id INTEGER PRIMARY KEY REFERENCES tickets(id), fingerprint TEXT NOT NULL, access BLOB NOT NULL
        );
        CREATE TABLE IF NOT EXISTS materials(
            id TEXT PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id),
            metadata TEXT NOT NULL, contents BLOB NOT NULL
        );
    """)


def public_connection(row):
    return dict(id=row["id"], **json.loads(row["settings"]))


def connection_settings(db, vault, project_id, entry_id, values):
    if not db.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
        raise LookupError
    old = None
    if entry_id is not None:
        old = db.execute(
            "SELECT * FROM project_databases WHERE id=? AND project_id=?",
            (entry_id, project_id),
        ).fetchone()
        if not old:
            raise LookupError
    password = values["password"]
    settings = {k: v for k, v in values.items() if k != "password"}
    if password is None and old:
        previous = public_connection(old)
        if previous["hasPassword"] and any(
            settings[k] != previous[k]
            for k in ("engine", "host", "port", "username", "tls", "authSource")
        ):
            raise ValueError("连接主机、协议或账号已更改，请重新填写密码")
        password = vault.open(old["credential"])
    return settings | {"hasPassword": bool(password)}, password or ""


def save_connection(store, project_id, entry_id, values, probe):
    with closing(store.connect()) as db:
        if not probe:
            db.execute("BEGIN IMMEDIATE")
        settings, password = connection_settings(
            db, store.vault, project_id, entry_id, values
        )
        if not probe:
            args = (
                settings["name"],
                canonical(settings).decode(),
                store.vault.seal(password),
            )
            try:
                if entry_id is None:
                    entry_id = db.execute(
                        "INSERT INTO project_databases(name,settings,credential,project_id) VALUES(?,?,?,?)",
                        (*args, project_id),
                    ).lastrowid
                else:
                    db.execute(
                        "UPDATE project_databases SET name=?,settings=?,credential=? WHERE id=?",
                        (*args, entry_id),
                    )
            except sqlite3.IntegrityError as exc:
                raise ValueError("本项目中已有同名数据库连接") from exc
            db.commit()
            return settings | {"id": entry_id}
    read_database(settings | {"password": password}, None)
    return {"ok": True}


def for_ticket(db, vault, project_id):
    result = []
    for row in db.execute(
        "SELECT * FROM project_databases WHERE project_id=? ORDER BY id", (project_id,)
    ):
        config = public_connection(row)
        if config["enabled"]:
            result.append(config | {"password": vault.open(row["credential"])})
    return result


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[\w-]{1,128}", value):
        raise ValueError("数据表、集合和字段必须使用普通名称")
    return value


class Lookup(BaseModel):
    connection: Short
    table: Short
    where: dict = Field(min_length=1, max_length=12)
    columns: list[str] = Field(min_length=1, max_length=32)
    limit: int = Field(default=20, ge=1, le=100)

    @model_validator(mode="after")
    def keys(self):
        for name in (self.table, *self.where, *self.columns):
            identifier(name)
        return self


def scalar(value, mongo):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if (
        mongo
        and isinstance(value, dict)
        and set(value) in ({"$oid"}, {"$date"})
        and isinstance(next(iter(value.values())), str)
    ):
        try:
            return json_util.loads(json.dumps(value))
        except (BSONError, ValueError, OverflowError) as exc:
            raise ValueError("MongoDB 字段值格式无效") from exc
    raise ValueError("核对条件只接受明确的字段值")


class DatabaseUnavailable(Exception):
    pass


def read_database(config, query: Lookup | None):
    mongo = config["engine"] == "mongo"
    where = {k: scalar(v, mongo) for k, v in query.where.items()} if query else {}
    try:
        if mongo:
            with pymongo.MongoClient(
                host=config["host"],
                port=config["port"],
                username=config["username"] or None,
                password=config["password"] if config["username"] else None,
                authSource=config["authSource"],
                tls=config["tls"],
                serverSelectionTimeoutMS=5000,
                connectTimeoutMS=5000,
                socketTimeoutMS=7000,
            ) as client:
                db = client[config["database"]]
                if query is None:
                    db.command("ping")
                    return []
                projection = {key: 1 for key in query.columns}
                projection.setdefault("_id", 0)
                rows = list(
                    db[query.table]
                    .find(where, projection)
                    .limit(query.limit)
                    .max_time_ms(5000)
                )
                return json.loads(json_util.dumps(rows))
        with closing(
            pymysql.connect(
                host=config["host"],
                port=config["port"],
                user=config["username"],
                password=config["password"],
                database=config["database"],
                charset="utf8mb4",
                connect_timeout=5,
                read_timeout=7,
                write_timeout=5,
                ssl=ssl.create_default_context() if config["tls"] else None,
                ssl_disabled=not config["tls"],
                cursorclass=pymysql.cursors.DictCursor,
            )
        ) as db:
            with db.cursor() as cur:
                cur.execute("START TRANSACTION READ ONLY")
                if query is None:
                    cur.execute("SELECT 1")
                    return []
                cols = ", ".join(f"\x60{x}\x60" for x in query.columns)
                conditions = " AND ".join(f"\x60{k}\x60 <=> %s" for k in where)
                cur.execute(
                    f"SELECT {cols} FROM \x60{query.table}\x60 WHERE {conditions} LIMIT %s",
                    (*where.values(), query.limit),
                )
                return list(cur.fetchall())
    except (pymysql.MySQLError, pymongo.errors.PyMongoError, OSError) as exc:
        raise DatabaseUnavailable(
            "无法完成数据库读取，请检查主机、网络、TLS、账号权限和库表名称"
        ) from exc
