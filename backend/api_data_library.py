"""Product API documents and reviewed, bounded HTTP data capabilities."""
import base64
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
import re
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
import yaml
from pydantic import BaseModel, Field, StringConstraints
from typing import Annotated, Literal

from . import quality

Key = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
PLACE = re.compile(r"\$\{([A-Za-z][A-Za-z0-9_]{0,63})\}")


class Endpoint(BaseModel):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    path: str = Field(min_length=1, max_length=1000)
    query: dict = Field(default_factory=dict)
    body: dict = Field(default_factory=dict)
    resultPointer: str = Field(default="", max_length=500)
    totalPointer: str = Field(default="", max_length=500)


class CapabilityInput(BaseModel):
    key: Key
    name: Name
    environmentId: int = Field(gt=0)
    documentId: int | None = Field(default=None, gt=0)
    basePath: str = Field(default="", max_length=500)
    query: Endpoint
    create: Endpoint | None = None
    update: Endpoint | None = None
    cleanup: Endpoint | None = None
    idPointer: str = Field(default="/id", max_length=500)
    createIdPointer: str = Field(default="/id", max_length=500)
    fields: dict[str, str] = Field(default_factory=dict)
    match: dict = Field(default_factory=dict)
    queryComplete: bool = False
    idempotencyHeader: Literal["", "Idempotency-Key", "X-Request-Id"] = ""
    scriptPath: str = Field(default="", max_length=300)
    scriptDigest: str = Field(default="", max_length=64)
    maxCreate: int = Field(default=1, ge=0, le=50)
    revision: int | None = Field(default=None, ge=0)


def setup(db):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS api_data_documents(
        id INTEGER PRIMARY KEY, product INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
        name TEXT NOT NULL, reference TEXT NOT NULL, format TEXT NOT NULL, digest TEXT NOT NULL,
        content BLOB, candidates TEXT NOT NULL, actor TEXT NOT NULL, created INTEGER NOT NULL);
      CREATE TABLE IF NOT EXISTS api_data_capabilities(
        id INTEGER PRIMARY KEY, product INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
        key TEXT NOT NULL, environment INTEGER NOT NULL REFERENCES environments(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL, state TEXT NOT NULL, config TEXT NOT NULL, target TEXT NOT NULL,
        UNIQUE(product,key,environment));
      CREATE TABLE IF NOT EXISTS api_data_versions(
        capability INTEGER NOT NULL REFERENCES api_data_capabilities(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL, state TEXT NOT NULL, config TEXT NOT NULL, target TEXT NOT NULL,
        actor TEXT NOT NULL, created INTEGER NOT NULL, PRIMARY KEY(capability,revision,state));
      CREATE TABLE IF NOT EXISTS api_data_locks(
        id INTEGER PRIMARY KEY, product INTEGER NOT NULL, environment INTEGER NOT NULL, key TEXT NOT NULL,
        ticket INTEGER NOT NULL, state TEXT NOT NULL, note TEXT NOT NULL, created INTEGER NOT NULL, updated INTEGER NOT NULL);
      CREATE UNIQUE INDEX IF NOT EXISTS api_data_active_lock ON api_data_locks(product,environment,key) WHERE state='held';
      CREATE TABLE IF NOT EXISTS api_data_actions(
        id INTEGER PRIMARY KEY, capability INTEGER NOT NULL REFERENCES api_data_capabilities(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL, action TEXT NOT NULL, record_id TEXT NOT NULL, actor TEXT NOT NULL,
        state TEXT NOT NULL, created INTEGER NOT NULL, resolution TEXT NOT NULL DEFAULT '');
      CREATE TABLE IF NOT EXISTS api_data_auth(
        environment INTEGER PRIMARY KEY REFERENCES environments(id) ON DELETE CASCADE,
        credential BLOB NOT NULL, target TEXT NOT NULL);
    """)

    if "resolution" not in {r[1] for r in db.execute("PRAGMA table_info(api_data_actions)")}:
        db.execute("ALTER TABLE api_data_actions ADD COLUMN resolution TEXT NOT NULL DEFAULT ''")
    db.execute("UPDATE api_data_actions SET state='unknown' WHERE state='submitted'")


def stamp():
    return quality.stamp()


def target(env):
    return quality.digest([env["id"], env["entry"], env["terminal"]])


def product_exists(db, product):
    if not db.execute("SELECT 1 FROM products WHERE id=?", (product,)).fetchone():
        raise KeyError("产品不存在")


def environment(db, product, eid):
    row = db.execute("SELECT * FROM environments WHERE id=? AND productId=? AND enabled", (eid, product)).fetchone()
    if not row:
        raise ValueError("请选择当前产品已启用的测试环境")
    return dict(row)


def safe_path(path, template=False):
    checked = PLACE.sub("value", path) if template else path
    if (not checked.startswith("/") or checked.startswith("//") or "\\" in checked or "%" in checked
            or "?" in checked or "#" in checked or any(p in (".", "..") for p in checked.split("/"))
            or any(ord(c) < 32 for c in checked)):
        raise ValueError("接口路径须为不含主机、查询串或上级目录的绝对路径")
    return path


def pointer(doc, path):
    if path == "":
        return doc
    if not path.startswith("/"):
        raise ValueError("JSON 路径须为空或以 / 开头")
    try:
        for part in path[1:].split("/"):
            part = part.replace("~1", "/").replace("~0", "~")
            doc = doc[int(part)] if isinstance(doc, list) else doc[part]
        return doc
    except (KeyError, IndexError, ValueError, TypeError):
        raise ValueError("接口响应缺少配置的 JSON 路径") from None


def render(value, params, *, path=False):
    if isinstance(value, dict):
        return {k: render(v, params) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, params) for v in value]
    if not isinstance(value, str):
        return value
    def get(name):
        if name not in params:
            raise ValueError("缺少接口参数 " + name)
        return params[name]
    match = PLACE.fullmatch(value)
    if match and not path:
        return get(match[1])
    return PLACE.sub(lambda m: quote(str(get(m[1])), safe="") if path else str(get(m[1])), value)



def local_schema(doc, schema):
    for _ in range(8):
        if not isinstance(schema, dict) or not str(schema.get("$ref", "")).startswith("#/"):
            break
        try:
            schema = pointer(doc, schema["$ref"][1:])
        except ValueError:
            return {}
    return schema if isinstance(schema, dict) else {}


def operation_fields(doc, operations, operation):
    a, b = operations.get("parameters") or [], operation.get("parameters") or []
    if not isinstance(a, list) or not isinstance(b, list):
        return {"queryFields": [], "bodyFields": []}
    parameters = [*a, *b]
    query, body = [], []
    for raw in parameters:
        param = local_schema(doc, raw)
        if param.get("in") == "query" and isinstance(param.get("name"), str):
            query.append(param["name"])
        if param.get("in") == "body":
            schema = local_schema(doc, param.get("schema", {}))
            props = schema.get("properties", {})
            if isinstance(props, dict):
                body.extend(props.keys())
    request = local_schema(doc, operation.get("requestBody", {}))
    media = request.get("content", {}).get("application/json", {})
    schema = local_schema(doc, media.get("schema", {}))
    props = schema.get("properties", {})
    if isinstance(props, dict):
        body.extend(props.keys())
    return {"queryFields": list(dict.fromkeys(str(k)[:80] for k in query))[:50],
            "bodyFields": list(dict.fromkeys(str(k)[:80] for k in body))[:50]}

def parse_document(content, filename):
    if len(content) > 5 * 1024 * 1024:
        raise ValueError("接口文档不能超过 5 MB")
    if filename.lower().endswith(".har"):
        try:
            entries = json.loads(content)["log"]["entries"]
            candidates = []
            for entry in entries[:2000]:
                req = entry.get("request", {})
                method = str(req.get("method", "")).upper()
                path = urlsplit(str(req.get("url", ""))).path
                if method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                    try:
                        safe_path(path)
                    except ValueError:
                        continue
                    candidates.append({"method": method, "path": path, "summary": "浏览器请求候选"})
            return "har", list({(c["method"], c["path"]): c for c in candidates}.values())
        except (ValueError, TypeError, KeyError, AttributeError):
            raise ValueError("无法解析 HAR 请求记录") from None
    if not filename.lower().endswith((".json", ".yaml", ".yml", ".md", ".txt", ".pdf")):
        raise ValueError("支持 JSON、YAML、Markdown、TXT 和 PDF 文档")
    if filename.lower().endswith((".md", ".txt", ".pdf")):
        return "reference", []
    try:
        doc = yaml.safe_load(content)
    except (yaml.YAMLError, UnicodeError, RecursionError):
        raise ValueError("无法解析 JSON 或 YAML 文档") from None
    if not isinstance(doc, dict) or not (doc.get("openapi") or doc.get("swagger")) or not isinstance(doc.get("paths"), dict):
        raise ValueError("JSON/YAML 须为包含 paths 的 OpenAPI 或 Swagger 文档")
    candidates = []
    for path, operations in doc["paths"].items():
        if not isinstance(path, str) or not isinstance(operations, dict):
            continue
        # OpenAPI path parameters use {name}; translate to the platform template.
        path = re.sub(r"(?<!\$)\{([A-Za-z][A-Za-z0-9_]{0,63})\}", r"${\1}", path)
        try:
            safe_path(path, True)
        except ValueError:
            continue
        for method, operation in operations.items():
            if str(method).upper() in ("GET", "POST", "PUT", "PATCH", "DELETE") and isinstance(operation, dict):
                candidates.append({"method": str(method).upper(), "path": path,
                                   "summary": str(operation.get("summary") or operation.get("operationId") or "")[:120],
                                   **operation_fields(doc, operations, operation)})
                if len(candidates) >= 2000:
                    raise ValueError("文档接口数量超过 2000，请拆分后上传")
    return "openapi", candidates


def documents(db, product):
    product_exists(db, product)
    return [dict(r) | {"candidates": json.loads(r["candidates"])} for r in db.execute(
        "SELECT id,name,reference,format,digest,candidates,actor,created FROM api_data_documents WHERE product=? ORDER BY id DESC", (product,))]


def add_document(db, vault, product, filename, reference, content, actor):
    product_exists(db, product)
    filename = filename.replace("\\", "/").split("/")[-1][:120]
    if not filename:
        raise ValueError("请填写文档名称")
    if reference:
        u = urlsplit(reference)
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password or u.query or u.fragment:
            raise ValueError("文档链接须为不含凭据和查询参数的 HTTP(S) 地址")
    if not content and not reference:
        raise ValueError("请选择文件或填写文档链接")
    fmt, candidates = parse_document(content, filename) if content else ("link", [])
    if fmt == "har":
        # Never persist HAR headers, cookies, query strings or bodies.
        content = json.dumps({"candidates": candidates}, ensure_ascii=False).encode()
    digest = hashlib.sha256(content or reference.encode()).hexdigest()
    sealed = vault.seal(base64.b64encode(content).decode()) if content else None
    cursor = db.execute("""INSERT INTO api_data_documents(product,name,reference,format,digest,content,candidates,actor,created)
                            VALUES(?,?,?,?,?,?,?,?,?)""",
                        (product, filename, reference, fmt, digest, sealed, json.dumps(candidates, ensure_ascii=False), actor, stamp()))
    return next(d for d in documents(db, product) if d["id"] == cursor.lastrowid)



def script_source(path):
    """Only administrator-managed Python files inside the approved script directory."""
    root = os.getenv("CHUANGLIAN_APPROVED_SCRIPT_DIR", "").strip()
    if not root or not Path(root).is_absolute():
        raise ValueError("请先在执行机配置已审核脚本目录")
    if not re.fullmatch(r"(?:[A-Za-z0-9_-]+/)*[A-Za-z][A-Za-z0-9_]*\.py", path):
        raise ValueError("脚本须为已审核目录内的相对 Python 文件路径")
    root = Path(root).resolve()
    file = root / path
    try:
        if file.resolve(strict=True) != file or not file.is_file() or file.stat().st_size > 1024 * 1024:
            raise ValueError("脚本须为目录内不超过 1 MB 的普通文件")
        return file.read_bytes()
    except OSError:
        raise ValueError("无法读取已审核脚本") from None


def script_hash(path):
    return hashlib.sha256(script_source(path)).hexdigest() if path else ""

def validate_config(config):
    safe_path(config.basePath) if config.basePath else None
    if not config.query.totalPointer and not config.queryComplete:
        raise ValueError("请配置查询总数路径，或确认查询返回完整结果")
    if config.query.method != "GET":
        raise ValueError("查询接口必须使用 GET，避免将写入作为查询")
    if config.create and config.create.method != "POST":
        raise ValueError("创建接口必须使用 POST，每次仅提交一条")
    if config.update and config.update.method not in ("PUT", "PATCH", "POST"):
        raise ValueError("更新接口须使用 PUT、PATCH 或 POST")
    if config.cleanup and config.cleanup.method not in ("DELETE", "POST", "PATCH"):
        raise ValueError("清理接口须使用 DELETE、POST 或 PATCH")
    for endpoint in (config.query, config.create, config.update, config.cleanup):
        if endpoint:
            safe_path(endpoint.path, True)
            if any(p and not p.startswith("/") for p in (endpoint.resultPointer, endpoint.totalPointer)):
                raise ValueError("响应路径须为 JSON Pointer")
    for p in [config.idPointer, config.createIdPointer, *config.fields.values()]:
        if p and not p.startswith("/"):
            raise ValueError("字段映射须为 JSON Pointer")
    if not config.fields or not config.match:
        raise ValueError("请配置返回字段映射和匹配条件，避免误用其他数据")
    if not set(config.match) <= set(config.fields):
        raise ValueError("匹配条件必须对应已配置的返回字段")


def capabilities(db, product):
    product_exists(db, product)
    result = []
    for row in db.execute("SELECT * FROM api_data_capabilities WHERE product=? ORDER BY id DESC", (product,)):
        r = dict(row)
        r["config"] = json.loads(r["config"])
        env = db.execute("SELECT * FROM environments WHERE id=?", (r["environment"],)).fetchone()
        r["currentEnvironment"] = bool(env and env["enabled"] and target(env) == r["target"])
        result.append(r)
    return result


def save(db, product, body, actor, cid=None):
    product_exists(db, product)
    env = environment(db, product, body.environmentId)
    validate_config(body)
    if body.documentId and not db.execute("SELECT 1 FROM api_data_documents WHERE id=? AND product=?", (body.documentId, product)).fetchone():
        raise ValueError("文档不属于当前产品")
    old = db.execute("SELECT * FROM api_data_capabilities WHERE product=? AND key=? AND environment=?",
                     (product, body.key, body.environmentId)).fetchone()
    if old and old["id"] != cid:
        raise ValueError("当前环境已有相同能力标识")
    config = body.model_dump(exclude={"revision"})
    config["scriptDigest"] = script_hash(body.scriptPath)
    encoded = json.dumps(config, ensure_ascii=False)
    if cid is None:
        cid = db.execute("""INSERT INTO api_data_capabilities(product,key,environment,revision,state,config,target)
                            VALUES(?,?,?,1,'draft',?,?)""", (product, body.key, body.environmentId, encoded, target(env))).lastrowid
    else:
        cur = db.execute("""UPDATE api_data_capabilities SET key=?,environment=?,revision=revision+1,state='draft',config=?,target=?
                            WHERE id=? AND product=? AND revision=?""",
                         (body.key, body.environmentId, encoded, target(env), cid, product, body.revision))
        if not cur.rowcount:
            raise ValueError("能力已变化，请刷新后重试")
    row = db.execute("SELECT * FROM api_data_capabilities WHERE id=?", (cid,)).fetchone()
    db.execute("INSERT INTO api_data_versions VALUES(?,?,?,?,?,?,?)",
               (cid, row["revision"], "draft", encoded, row["target"], actor, stamp()))
    return next(r for r in capabilities(db, product) if r["id"] == cid)


def approve(db, product, cid, revision, actor):
    row = db.execute("SELECT * FROM api_data_capabilities WHERE id=? AND product=?", (cid, product)).fetchone()
    if not row or row["revision"] != revision or row["state"] != "draft":
        raise ValueError("能力已变化或已审核，请刷新")
    env = environment(db, product, row["environment"])
    if target(env) != row["target"]:
        raise ValueError("环境入口已变化，请重新编辑并审核")
    config = CapabilityInput.model_validate(json.loads(row["config"]))
    validate_config(config)
    if script_hash(config.scriptPath) != config.scriptDigest:
        raise ValueError("脚本内容已变化，请重新保存并审核")
    db.execute("UPDATE api_data_capabilities SET state='approved' WHERE id=?", (cid,))
    db.execute("INSERT INTO api_data_versions VALUES(?,?,?,?,?,?,?)",
               (cid, revision, "approved", row["config"], row["target"], actor, stamp()))
    return next(r for r in capabilities(db, product) if r["id"] == cid)


def auth_save(db, vault, product, eid, mode, value):
    env = environment(db, product, eid)
    if mode == "none":
        db.execute("DELETE FROM api_data_auth WHERE environment=?", (eid,))
        return
    if mode not in ("bearer", "basic") or not isinstance(value, str) or not value or len(value) > 4096:
        raise ValueError("请填写 Bearer Token 或 Basic 用户名:密码")
    db.execute("""INSERT INTO api_data_auth VALUES(?,?,?) ON CONFLICT(environment)
                  DO UPDATE SET credential=excluded.credential,target=excluded.target""",
               (eid, vault.seal({"mode": mode, "value": value}), target(env)))


def auth_read(db, vault, env):
    row = db.execute("SELECT * FROM api_data_auth WHERE environment=?", (env["id"],)).fetchone()
    if not row:
        return None
    if row["target"] != target(env):
        raise ValueError("接口凭据绑定的环境入口已变化，请重新配置")
    return vault.open(row["credential"])


def response_value(doc, endpoint):
    value = pointer(doc, endpoint.resultPointer)
    if endpoint.totalPointer:
        total = pointer(doc, endpoint.totalPointer)
        if type(total) is not int or not isinstance(value, list) or total != len(value):
            raise ValueError("查询结果不完整，请缩小筛选范围或调整分页")
    return value


def request_endpoint(client, env, config, endpoint, params, auth):
    base = urlsplit(env["entry"])
    if base.scheme not in ("http", "https") or not base.hostname or base.username or base.password:
        raise ValueError("测试环境入口须为 HTTP(S) 地址")
    path = safe_path(render(endpoint.path, params, path=True))
    prefix = config.basePath.rstrip("/")
    url = urlunsplit((base.scheme, base.netloc, prefix + path, "", ""))
    headers = {"Accept": "application/json"}
    if endpoint is config.create and config.idempotencyHeader:
        headers[config.idempotencyHeader] = str(params.get("marker", ""))
    if auth:
        if auth["mode"] == "bearer":
            headers["Authorization"] = "Bearer " + auth["value"]
        else:
            headers["Authorization"] = "Basic " + base64.b64encode(auth["value"].encode()).decode()
    if config.scriptPath:
        source = script_source(config.scriptPath)
        if hashlib.sha256(source).hexdigest() != config.scriptDigest:
            raise ValueError("已审核脚本内容变化，请重新保存并审核")
        payload = {"method": endpoint.method, "url": url, "query": render(endpoint.query, params),
                   "body": render(endpoint.body, params), "auth": auth, "limit": 1,
                   "idempotencyKey": headers.get(config.idempotencyHeader, ""),
                   "action": "query" if endpoint is config.query else "create" if endpoint is config.create else "update" if endpoint is config.update else "cleanup"}
        # Execute the verified bytes, avoiding a file replacement between hash check and launch.
        try:
            result = subprocess.run([sys.executable, "-c", source.decode("utf-8")],
                input=json.dumps(payload, ensure_ascii=False), text=True, capture_output=True,
                timeout=30, env={k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR", "LANG") if k in os.environ})
            if result.returncode or len(result.stdout) > 4 * 1024 * 1024:
                raise ValueError("已审核脚本执行失败，写入操作须先核对实际结果")
            return response_value(json.loads(result.stdout), endpoint)
        except (OSError, UnicodeError, subprocess.TimeoutExpired, json.JSONDecodeError):
            raise ValueError("已审核脚本执行失败或超时，写入操作须先回查") from None
    try:
        response = client.request(endpoint.method, url, params=render(endpoint.query, params),
                                  json=render(endpoint.body, params) if endpoint.body else None, headers=headers)
        if not 200 <= response.status_code < 300:
            raise ValueError(f"接口返回 HTTP {response.status_code}，请核对环境、权限和参数")
        if len(response.content) > 4 * 1024 * 1024:
            raise ValueError("接口响应超过 4 MB，请缩小查询范围")
        return response_value(response.json(), endpoint)
    except (httpx.HTTPError, json.JSONDecodeError):
        raise ValueError("接口连接或响应解析失败，写入时须先核对实际结果") from None


def query_rows(client, env, config, params, auth):
    rows = request_endpoint(client, env, config, config.query, params, auth)
    if not isinstance(rows, list) or len(rows) > 1000:
        raise ValueError("查询结果须为不超过 1000 条的数组，请配置准确的结果路径")
    expected = render(config.match, params)
    result = []
    ids = set()
    for row in rows:
        fields = {name: pointer(row, p) for name, p in config.fields.items()}
        rid = str(pointer(row, config.idPointer))
        if not rid or rid == "None" or rid in ids:
            raise ValueError("查询结果缺少唯一记录 ID")
        ids.add(rid)
        if all(fields.get(k) == v for k, v in expected.items()):
            result.append((rid, fields))
    return result


def approved(db, product, key, eid):
    row = db.execute("""SELECT * FROM api_data_capabilities WHERE product=? AND key=? AND environment=? AND state='approved'""",
                     (product, key, eid)).fetchone()
    if not row:
        return None
    env = environment(db, product, eid)
    if row["target"] != target(env):
        return None
    return CapabilityInput.model_validate(json.loads(row["config"])), env


def test_query(store, product, cid, params):
    with quality.transaction(store) as db:
        row = db.execute("SELECT * FROM api_data_capabilities WHERE id=? AND product=?", (cid, product)).fetchone()
        if not row:
            raise KeyError("能力不存在")
        env = environment(db, product, row["environment"])
        if row["target"] != target(env):
            raise ValueError("环境入口已变化，请重新保存")
        config = CapabilityInput.model_validate(json.loads(row["config"]))
        if config.scriptPath and row["state"] != "approved":
            raise ValueError("Python 脚本须先审核启用后才能执行")
        auth = auth_read(db, store.vault, env)
    with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as client:
        rows = query_rows(client, env, config, params, auth)
    return {"count": len(rows), "fields": list(config.fields)}


def select_capabilities(db, job, scope, plans):
    """Only explicit keys or exact dataset keys, for a single configured environment."""
    product = job.get("productId")
    if not product:
        return {}
    selected = {}
    for code, requirements in plans.items():
        choices = []
        for item in requirements:
            key = item.get("api_capability") or item.get("dataset")
            ids = __import__("backend.test_data", fromlist=["targets"]).targets(item, scope["environments"])
            if not key or len(ids) != 1 or item["mode"] == "absent":
                break
            found = approved(db, product, key, ids[0])
            if not found:
                break
            config, env = found
            if item["mode"] != "select" and not config.create:
                break
            choices.append((item, config, env))
        else:
            if choices:
                selected[code] = choices
    return selected


def params_for(item, run, code, index=0):
    params = dict(item.get("api_params") or {})
    params.update(run_id=run, case_id=code, data_key=item["key"], index=index,
                  marker=f"自动化测试-{run}-{code}-{item['key']}-{index}")
    return params



def acquire(store, product, env, key, ticket):
    import sqlite3
    with quality.transaction(store, True) as db:
        try:
            now = stamp()
            return db.execute("""INSERT INTO api_data_locks(product,environment,key,ticket,state,note,created,updated)
                                 VALUES(?,?,?,?,'held','',?,?)""", (product, env, key, ticket, now, now)).lastrowid
        except sqlite3.IntegrityError:
            raise ValueError("该能力有执行中或待核实的创建，请先查看接口能力的操作锁") from None


def release(store, lock):
    with quality.transaction(store, True) as db:
        db.execute("UPDATE api_data_locks SET state='released',updated=? WHERE id=? AND state='held'", (stamp(), lock))


def locks(db, product):
    return [dict(r) for r in db.execute("SELECT * FROM api_data_locks WHERE product=? AND state='held' ORDER BY id DESC", (product,))]


def resolve_lock(db, product, lock, actor, note):
    row = db.execute("SELECT ticket FROM api_data_locks WHERE product=? AND id=? AND state='held'", (product, lock)).fetchone()
    if not row:
        raise ValueError("操作锁已变化，请刷新")
    if (db.execute("SELECT 1 FROM tickets WHERE id=? AND status='running'", (row["ticket"],)).fetchone()
            or db.execute("SELECT 1 FROM case_runs WHERE ticket_id=? AND status='running'", (row["ticket"],)).fetchone()):
        raise ValueError("提测仍在执行，请先结束执行并核对业务记录")
    cur = db.execute("""UPDATE api_data_locks SET state='resolved',note=?,updated=?
                        WHERE product=? AND id=? AND state='held'""", (actor + "：" + note, stamp(), product, lock))
    if not cur.rowcount:
        raise ValueError("操作锁已变化，请刷新")

async def prepare_selected(store, job, scope, selected, root, batch, manifest, check):
    """Execute reviewed HTTP templates without sending response bodies to the model."""
    import asyncio
    from . import data_budget, data_budget_runtime as runtime, test_data
    from .requirement_qa import ExecutionBlocked
    bindings = []
    run = manifest["run_id"]
    for code, choices in selected.items():
        for item, config, env in choices:
            check()
            key = item["key"]
            mode = item["mode"]
            required = item.get("expected_count", 1)
            budget = None
            lock = None
            uncertain_write = False
            try:
                if required > 1000:
                    raise ValueError("接口准备单项最多核验 1000 条，请拆分用例")
                if mode != "select":
                    lock = acquire(store, job["productId"], env["id"], config.key, job["id"])
                with quality.transaction(store) as db:
                    auth = auth_read(db, store.vault, env)
                with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as client:
                    params = params_for(item, run, code)
                    rows = await asyncio.to_thread(query_rows, client, env, config, params, auth)
                    existing = min(len(rows), required)
                    gap = required if mode == "create" else required - existing
                    if mode == "select" and gap:
                        raise ValueError(f"已核验 {existing} 条，缺少 {gap} 条，当前方案仅允许查询")
                    if gap:
                        if not config.create or gap > config.maxCreate or gap > item.get("max_create", config.maxCreate):
                            raise ValueError("缺口超过能力或用例允许的创建数量")
                        plan = {code: [dict(key=key, mode="create", expected_count=gap, max_create=gap,
                                           prepare="已审核接口", fallback_create="已审核接口")]}
                        budget = await data_budget.open_plan(store, job["id"], plan, root, check)
                        bid, ledger, _ = budget
                        created_ids = []
                        for index in range(gap):
                            check()
                            p = params_for(item, run, code, index)
                            op = runtime.reserve(ledger, code + ":" + key, 1, f"{run}:{code}:{key}:{index}")
                            with quality.transaction(store, True) as db:
                                data_budget.sync(db, bid, ledger)
                            try:
                                uncertain_write = True
                                response = await asyncio.to_thread(request_endpoint, client, env, config, config.create, p, auth)
                                rid = str(pointer(response, config.createIdPointer))
                                if rid in ("", "None") or rid in created_ids:
                                    raise ValueError("创建响应缺少唯一记录编号")
                                verified = await asyncio.to_thread(query_rows, client, env, config, p, auth)
                                if rid not in {r[0] for r in verified}:
                                    raise ValueError("创建后未能独立回查该记录，请核对实际写入")
                                proof = root / ("api-data-proof-" + op + ".json")
                                proof.write_text(json.dumps(dict(operation=op, created=1, verified=1,
                                    source="已审核接口独立回查", checked_at=datetime.now(timezone.utc).isoformat())), encoding="utf-8")
                                runtime.reconcile(ledger, op, 1, 1, proof)
                                with quality.transaction(store, True) as db:
                                    data_budget.sync(db, bid, ledger)
                                created_ids.append(rid)
                                uncertain_write = False
                            except BaseException:
                                runtime.uncertain(ledger, op)
                                raise
                        rows = await asyncio.to_thread(query_rows, client, env, config, params, auth)
                        if not set(created_ids) <= {r[0] for r in rows}:
                            raise ValueError("新增记录未出现在最终回查结果中")
                        if mode == "create":
                            rows = [r for r in rows if r[0] in created_ids]
                        data_budget.close(store, budget)
                        budget = None
                    if len(rows) < required:
                        raise ValueError("最终回查数量不足")
                    rows = rows[:required]
                    rid, fields = rows[0]
                    observed = dict(fields)
                    if "结果总数" in item["check_fields"]:
                        observed["结果总数"] = len(rows)
                        if mode == "select_or_create":
                            observed["已核验已有数量"] = existing
                            observed["本轮新增数量"] = required - existing
                    observed["记录编号列表"] = [r[0] for r in rows]
                    if not set(item["check_fields"]) <= observed.keys():
                        raise ValueError("能力返回字段缺少用例要求的核对字段")
                    method = "created" if gap else "located"
                    binding = dict(case_id=code, key=key, environment_id=env["id"], status="ready",
                        method=method, record_id=rid, business_key=rid, observed=observed)
                    if gap:
                        binding["owned_by_run"] = True
                    filename = "api-data-" + hashlib.sha256((code + ":" + key).encode()).hexdigest()[:24] + ".json"
                    proof = dict(binding, target_key=scope["target_key"], source="已审核接口查询 " + config.key,
                                 checked_at=datetime.now(timezone.utc).isoformat())
                    test_data.write_json(batch / filename, proof)
                    bindings.append(binding | {"evidence": [filename]})
            except (ValueError, httpx.HTTPError, OSError, __import__("sqlite3").Error) as exc:
                bindings.append(dict(case_id=code, key=key, environment_id=env["id"], status="blocked",
                                     reason=str(exc)[:240]))
            finally:
                if budget:
                    data_budget.close(store, budget)
                if lock and not uncertain_write:
                    release(store, lock)
    return bindings



def versions(db, product, cid):
    if not db.execute("SELECT 1 FROM api_data_capabilities WHERE id=? AND product=?", (cid, product)).fetchone():
        raise KeyError("能力不存在")
    return [dict(r) | {"config": json.loads(r["config"])} for r in db.execute(
        "SELECT revision,state,config,actor,created FROM api_data_versions WHERE capability=? ORDER BY revision DESC,created DESC", (cid,))]


def auth_status(db, product):
    return [{"environmentId": r["environment"], "configured": True, "currentEnvironment": r["target"] == target(r)}
            for r in db.execute("""SELECT a.environment,a.target,e.id,e.entry,e.terminal FROM api_data_auth a
                                   JOIN environments e ON e.id=a.environment WHERE e.productId=?""", (product,))]



def document_content(db, vault, product, doc_id):
    row = db.execute("SELECT name,content FROM api_data_documents WHERE product=? AND id=?", (product, doc_id)).fetchone()
    if not row or not row["content"]:
        raise KeyError("文件不存在，链接请直接打开")
    return row["name"], base64.b64decode(vault.open(row["content"]))


def action_history(db, product, cid):
    if not db.execute("SELECT 1 FROM api_data_capabilities WHERE product=? AND id=?", (product, cid)).fetchone():
        raise KeyError("能力不存在")
    return [dict(r) for r in db.execute("SELECT * FROM api_data_actions WHERE capability=? ORDER BY id DESC LIMIT 100", (cid,))]


def mutate(store, product, cid, action, params, record_id, actor):
    """Explicit administrator operation on one verified, marked test record."""
    if action not in ("update", "cleanup") or not record_id or len(record_id) > 250:
        raise ValueError("操作或记录编号无效")
    with quality.transaction(store) as db:
        row = db.execute("SELECT * FROM api_data_capabilities WHERE product=? AND id=? AND state='approved'", (product, cid)).fetchone()
        if not row:
            raise ValueError("能力尚未审核")
        config = CapabilityInput.model_validate(json.loads(row["config"]))
        env = environment(db, product, row["environment"])
        if row["target"] != target(env):
            raise ValueError("环境入口已变化")
        auth = auth_read(db, store.vault, env)
    endpoint = getattr(config, action)
    if not endpoint or "${record_id}" not in json.dumps(endpoint.model_dump(), ensure_ascii=False):
        raise ValueError("操作接口须明确包含 ${record_id} 以限定单条记录")
    params = dict(params, record_id=record_id)
    with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as client:
        rows = query_rows(client, env, config, params, auth)
        match = next((fields for rid, fields in rows if rid == record_id), None)
        if not match or not any(isinstance(v, str) and v.startswith("自动化测试") for v in match.values()):
            raise ValueError("只能操作查询确认且字段包含「自动化测试」标记的记录")
        with quality.transaction(store, True) as db:
            if db.execute("SELECT 1 FROM api_data_actions WHERE capability=? AND record_id=? AND state IN ('submitted','unknown')",
                          (cid, record_id)).fetchone():
                raise ValueError("该记录有未核实的操作，请先人工核对，避免重复提交")
            aid = db.execute("INSERT INTO api_data_actions(capability,revision,action,record_id,actor,state,created) VALUES(?,?,?,?,?,'submitted',?)",
                             (cid, row["revision"], action, record_id, actor, stamp())).lastrowid
        try:
            request_endpoint(client, env, config, endpoint, params, auth)
            after = query_rows(client, env, config, params, auth)
            exists = record_id in {rid for rid, _ in after}
            if action == "cleanup" and exists or action == "update" and not exists:
                raise ValueError("操作后回查结果不符合预期，请人工核对")
        except (ValueError, httpx.HTTPError):
            with quality.transaction(store, True) as db:
                db.execute("UPDATE api_data_actions SET state='unknown' WHERE id=?", (aid,))
            raise ValueError("操作结果不确定，请先回查记录，勿重复提交") from None
        with quality.transaction(store, True) as db:
            db.execute("UPDATE api_data_actions SET state='checked' WHERE id=?", (aid,))
    return {"recordId": record_id, "state": "checked", "exists": exists}



def resolve_action(db, product, cid, aid, actor, note):
    cur = db.execute("""UPDATE api_data_actions SET state='resolved',resolution=? WHERE id=? AND capability=?
                        AND state='unknown' AND capability IN (SELECT id FROM api_data_capabilities WHERE product=?)""",
                     (actor + "：" + note, aid, cid, product))
    if not cur.rowcount:
        raise ValueError("操作记录已变化，请刷新")
