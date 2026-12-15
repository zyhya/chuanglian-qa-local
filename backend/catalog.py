import json
import os
import sqlite3
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from . import environment_accounts, providers, skill_library

Short = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
]
Effort = Literal["", "low", "medium", "high", "xhigh", "max", "ultra"]
Kind = Literal["projects", "products", "environments", "models", "agents"]


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Short
    enabled: bool = True


class Project(Entry):
    description: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=500)
    ] = ""


class Product(Project):
    executionGroup: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] = ""
    projectId: int = Field(gt=0)


class Environment(Entry):
    productId: int = Field(gt=0)
    terminal: Literal["admin", "student", "teacher", "web", "h5", "miniapp", "native", "api"] = "web"
    environment: Short = "测试环境"
    entry: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    probePath: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None
    device: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""


class Model(Entry):
    engine: str = "codex"
    baseUrl: str = Field(default="", max_length=2000)
    protocol: Literal["", "openai-chat-completions", "openai-responses"] = ""

    @field_validator("engine")
    @classmethod
    def known_service(cls, value):
        if not providers.runtimes(value):
            raise ValueError("请选择列表中的模型服务")
        return value
    code: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            max_length=128,
            pattern=r"^([a-zA-Z0-9][a-zA-Z0-9._:/-]*)?$",
        ),
    ] = ""
    effort: Effort = ""


class Agent(Entry):
    agentType: Literal["codex", "zcode", "opencode", "claude", "geminicli"] = "codex"
    modelId: int = Field(gt=0)
    skillId: int | None = Field(default=None, gt=0)
    isDefault: bool = False
    stageModels: dict[str, int] = Field(default_factory=dict)
    stageCodes: dict[str, str] = Field(default_factory=dict)
    stageEfforts: dict[str, Effort] = Field(default_factory=dict)
    instructions: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=2000)
    ] = ""


SCHEMAS = {"projects": Project, "products": Product, "environments": Environment, "models": Model, "agents": Agent}


class MissingEntry(LookupError):
    pass


def migrate_generated_review_models(db):
    """Move untouched legacy review overrides into the executor's stage settings."""
    import re
    candidates = db.execute("""SELECT id,name,code,effort FROM models
        WHERE engine='codex' AND deleted=0 AND configRevision=0 AND baseUrl='' AND code<>''""").fetchall()
    for model in candidates:
        if not re.fullmatch(r"Codex 评审模型(?:（迁移）)*", model["name"]):
            continue
        if db.execute("SELECT 1 FROM agents WHERE modelId=?", (model["id"],)).fetchone():
            continue
        references = []
        safe = True
        for agent in db.execute("""SELECT a.id,a.stageModels,a.stageCodes,a.stageEfforts,m.engine
                FROM agents a JOIN models m ON m.id=a.modelId"""):
            stages = json.loads(agent["stageModels"])
            matches = [stage for stage, mid in stages.items() if mid == model["id"]]
            if not matches:
                continue
            codes = json.loads(agent["stageCodes"])
            efforts = json.loads(agent["stageEfforts"])
            if agent["engine"] != "codex" or any(stage in codes for stage in matches):
                safe = False
                break
            for stage in matches:
                del stages[stage]
                codes[stage] = model["code"]
                efforts[stage] = model["effort"]
            references.append((json.dumps(stages), json.dumps(codes), json.dumps(efforts), agent["id"]))
        if safe and references:
            db.executemany("UPDATE agents SET stageModels=?,stageCodes=?,stageEfforts=? WHERE id=?", references)
            db.execute("UPDATE models SET deleted=1,enabled=0,name=id||char(0) WHERE id=?", (model["id"],))


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            enabled INTEGER NOT NULL DEFAULT 1, description TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS project_id_sequence (last_id INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE,
            enabled INTEGER NOT NULL DEFAULT 1, description TEXT NOT NULL DEFAULT '',
            projectId INTEGER NOT NULL REFERENCES projects(id), UNIQUE(projectId,name)
        );
        CREATE TABLE IF NOT EXISTS environments (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE,
            enabled INTEGER NOT NULL DEFAULT 1, productId INTEGER NOT NULL REFERENCES products(id),
            terminal TEXT NOT NULL, environment TEXT NOT NULL, entry TEXT NOT NULL, device TEXT NOT NULL DEFAULT '',
            UNIQUE(productId,name)
        );
        CREATE TABLE IF NOT EXISTS models (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            enabled INTEGER NOT NULL DEFAULT 1, code TEXT NOT NULL DEFAULT '', effort TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS agents (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            enabled INTEGER NOT NULL DEFAULT 1, modelId INTEGER NOT NULL REFERENCES models(id),
            instructions TEXT NOT NULL DEFAULT ''
        );
    """)
    db.execute("BEGIN IMMEDIATE")
    db.execute("""CREATE TABLE IF NOT EXISTS product_versions (
        id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id),
        name TEXT NOT NULL, UNIQUE(product_id, name)
    )""")
    db.execute("""INSERT OR IGNORE INTO product_versions(product_id,name)
        SELECT DISTINCT p.id, t.payload->>'$.version' FROM tickets t
        JOIN products p ON p.id=t.payload->>'$.productId' WHERE t.payload->>'$.version' <> ''""")
    key_columns = {r["name"] for r in db.execute("PRAGMA table_info(model_keys)")}
    migrate_keys = key_columns and "baseUrl" not in key_columns
    if migrate_keys:
        db.execute("ALTER TABLE model_keys RENAME TO legacy_model_keys")
    db.execute("""CREATE TABLE IF NOT EXISTS model_keys(
        modelId INTEGER NOT NULL REFERENCES models(id), engine TEXT NOT NULL, credential BLOB NOT NULL,
        baseUrl TEXT NOT NULL DEFAULT '', PRIMARY KEY(modelId,engine,baseUrl))""")
    if migrate_keys:
        old_engine = "engine" if "engine" in key_columns else "'deepseek'"
        db.execute(f"INSERT INTO model_keys(modelId,engine,credential) SELECT modelId,{old_engine},credential FROM legacy_model_keys")
        db.execute("DROP TABLE legacy_model_keys")
    model_columns = {r["name"] for r in db.execute("PRAGMA table_info(models)")}
    for column, definition in (("verifiedAt", "INTEGER DEFAULT 0"), ("verification", "TEXT DEFAULT ''"),
                               ("configRevision", "INTEGER DEFAULT 0")):
        if column not in model_columns:
            db.execute(f"ALTER TABLE models ADD COLUMN {column} {definition} NOT NULL")
    for column in ("baseUrl", "protocol"):
        if column not in {r["name"] for r in db.execute("PRAGMA table_info(models)")}:
            db.execute(f"ALTER TABLE models ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
    if "deleted" not in {r["name"] for r in db.execute("PRAGMA table_info(models)")}:
        db.execute("ALTER TABLE models ADD COLUMN deleted INTEGER NOT NULL DEFAULT 0")
    new_engines = "engine" not in {r["name"] for r in db.execute("PRAGMA table_info(models)")}
    if new_engines:
        db.execute("ALTER TABLE models ADD COLUMN engine TEXT NOT NULL DEFAULT 'codex'")
    agent_columns = {row["name"] for row in db.execute("PRAGMA table_info(agents)")}
    migrate_stage_models = "stageModels" not in agent_columns
    if migrate_stage_models:
        db.execute("ALTER TABLE agents ADD COLUMN stageModels TEXT NOT NULL DEFAULT '{}'")
    if "stageEfforts" not in agent_columns:
        db.execute("ALTER TABLE agents ADD COLUMN stageEfforts TEXT NOT NULL DEFAULT '{}'")
    if "stageCodes" not in agent_columns:
        db.execute("ALTER TABLE agents ADD COLUMN stageCodes TEXT NOT NULL DEFAULT '{}'")
    if "skillId" not in agent_columns:
        db.execute("ALTER TABLE agents ADD COLUMN skillId INTEGER REFERENCES workflow_skills(id)")
    if "isDefault" not in agent_columns:
        db.execute("ALTER TABLE agents ADD COLUMN isDefault INTEGER NOT NULL DEFAULT 0")
    if "agentType" not in agent_columns:
        db.execute("ALTER TABLE agents ADD COLUMN agentType TEXT NOT NULL DEFAULT 'codex'")
    if "executionGroup" not in {r[1] for r in db.execute("PRAGMA table_info(products)")}:
        db.execute("ALTER TABLE products ADD COLUMN executionGroup TEXT NOT NULL DEFAULT ''")
    skill_library.setup(db)
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_default_agent ON agents(isDefault) WHERE isDefault=1")
    db.execute("""INSERT INTO project_id_sequence
                  SELECT coalesce(max(id),0) FROM projects
                  HAVING NOT EXISTS (SELECT 1 FROM project_id_sequence)""")
    if not db.execute("SELECT 1 FROM models").fetchone():
        db.execute("INSERT INTO models(name) VALUES('Codex 默认模型')")
        db.execute("INSERT INTO agents(name, modelId) VALUES('自动化测试 Agent',1)")
    if new_engines:
        for engine, name, code in (("deepseek", "DeepSeek", "deepseek-flash"), ("zcode", "ZCode 默认模型", "")):
            while db.execute("SELECT 1 FROM models WHERE name=?", (name,)).fetchone():
                name += "（平台）"
            db.execute("INSERT INTO models(engine,name,code) VALUES(?,?,?)", (engine, name, code))
    # The first Agent integration created empty local-model placeholders. Keep
    # explicitly edited or referenced configurations and retire unused placeholders once.
    db.execute("CREATE TABLE IF NOT EXISTS catalog_migrations (name TEXT PRIMARY KEY)")
    if not db.execute("SELECT 1 FROM catalog_migrations WHERE name='retire-local-agent-placeholders'").fetchone():
        for engine, name in (("opencode", "OpenCode 默认模型"), ("claude", "Claude Code 默认模型"), ("geminicli", "Gemini CLI 默认模型")):
            rows = db.execute("""SELECT id FROM models WHERE engine=? AND name=? AND code=''
                AND configRevision=0 AND deleted=0""", (engine, name)).fetchall()
            for row in rows:
                mid = row["id"]
                if db.execute("""SELECT 1 FROM agents WHERE modelId=? OR EXISTS
                    (SELECT 1 FROM json_each(agents.stageModels) WHERE value=?)""", (mid, mid)).fetchone():
                    continue
                db.execute("UPDATE models SET deleted=1,enabled=0,name=id||char(0) WHERE id=?", (mid,))
        db.execute("INSERT INTO catalog_migrations VALUES('retire-local-agent-placeholders')")
    ensure_default(db)
    if migrate_stage_models:
        # Preserve the previous local review override for the default Codex executor.
        review_code = os.getenv("CHUANGLIAN_STAGE_REVIEW_MODEL", "").strip()
        review_effort = os.getenv("CHUANGLIAN_STAGE_REVIEW_EFFORT", "").strip()
        default = db.execute("""SELECT a.id FROM agents a JOIN models m ON m.id=a.modelId
            WHERE a.isDefault=1 AND a.agentType='codex' AND m.engine='codex'""").fetchone()
        if default and review_code and review_effort in ("", "low", "medium", "high", "xhigh", "max", "ultra"):
            db.execute("UPDATE agents SET stageCodes=?,stageEfforts=? WHERE id=?",
                       (json.dumps({"review": review_code}), json.dumps({"review": review_effort}), default["id"]))
    migrate_generated_review_models(db)
    for row in db.execute(
        "SELECT id,payload FROM tickets WHERE json_extract(payload,'$.projectId') IS NULL"
    ).fetchall():
        name = json.loads(row["payload"]).get("project", "").strip()
        if name:
            if not db.execute("SELECT 1 FROM projects WHERE name=?", (name,)).fetchone():
                db.execute("INSERT INTO projects(id,name) VALUES(?,?)", (next_project_id(db), name))
            db.execute(
                """UPDATE tickets SET payload=json_set(payload,'$.projectId',
                           (SELECT id FROM projects WHERE name=?)) WHERE id=?""",
                (name, row["id"]),
            )
    db.commit()


def next_project_id(db):
    # Keep project links and pending requests from resolving to a replacement project.
    return db.execute("""UPDATE project_id_sequence
                         SET last_id=max(last_id,(SELECT coalesce(max(id),0) FROM projects))+1
                         RETURNING last_id""").fetchone()[0]


def ensure_default(db):
    db.execute("""UPDATE agents SET isDefault=1 WHERE id=(
            SELECT a.id FROM agents a JOIN models m ON m.id=a.modelId
            WHERE a.enabled=1 AND m.enabled=1 ORDER BY a.id LIMIT 1)
            AND NOT EXISTS(SELECT 1 FROM agents WHERE isDefault=1)""")


def check_ticket_model(db, ticket_id):
    if db.execute("""SELECT 1 FROM tickets t JOIN models m ON m.deleted=1 AND
                     (m.id=t.payload->>'$.execution.modelId' OR EXISTS(
                       SELECT 1 FROM json_each(t.payload,'$.execution.stageModels') s
                       WHERE m.id=s.value->>'$.modelId')) WHERE t.id=?""", (ticket_id,)).fetchone():
        raise ValueError("本单使用的模型已删除，请选择其他执行器重新提测。")


def entries(db, kinds=None):
    result = {
        kind: [
            dict(row) | {"enabled": bool(row["enabled"])}
            for row in db.execute(f"SELECT * FROM {kind}" + (" WHERE deleted=0" if kind == "models" else "") + " ORDER BY id")
        ]
        for kind in SCHEMAS if kinds is None or kind in kinds
    }
    if "agents" in result:
        for agent in result["agents"]:
            agent["stageModels"] = json.loads(agent["stageModels"])
            agent["stageCodes"] = json.loads(agent["stageCodes"])
            agent["stageEfforts"] = json.loads(agent["stageEfforts"])
    if "models" in result:
        configured = set(map(tuple, db.execute("SELECT modelId,engine,baseUrl FROM model_keys")))
        for model in result["models"]:
            model["hasApiKey"] = (model["id"], model["engine"], model["baseUrl"]) in configured
    if "agents" in result:
        result["skills"] = skill_library.listing(db)
        for agent in result["agents"]:
            agent["isDefault"] = bool(agent["isDefault"])
    return result


def save_entry(db, kind, values, entry_id, *, agent_options=None):
    if kind not in SCHEMAS:
        raise MissingEntry
    if (
        entry_id is not None
        and not db.execute(f"SELECT 1 FROM {kind} WHERE id=?", (entry_id,)).fetchone()
    ):
        raise MissingEntry
    if entry_id is not None and kind in ("agents", "models"):
        stored = db.execute(f"SELECT * FROM {kind} WHERE id=?", (entry_id,)).fetchone()
        fields = ("agentType", "skillId") if kind == "agents" else ("engine", "baseUrl", "protocol")
        values = {field: stored[field] for field in fields} | values
    if kind == "products" and entry_id:
        previous = db.execute("SELECT executionGroup FROM products WHERE id=?", (entry_id,)).fetchone()[0]
        values = {"executionGroup": previous} | values
        if values["executionGroup"] != previous:
            from .dispatch import queue
            if any(j.status == "running" and j.phase == "execute" and j.product == f"product:{entry_id}" for j in queue(db)):
                raise ValueError("产品正在执行业务测试，结束后可更改共享执行组")
    if kind == "models":
        if entry_id and stored["deleted"]:
            raise MissingEntry
        if "\x00" in values["name"]:
            raise ValueError("模型名称不能包含空字符")
        if values.get("engine") == "custom":
            service = providers.service_config("custom", values.get("baseUrl"), values.get("protocol") or "openai-chat-completions")
            values = values | {"baseUrl": service["base"], "protocol": service["protocol"]}
        else:
            values = values | {"baseUrl": "", "protocol": ""}
    if kind in ("products", "environments"):
        parent, field = ("projects", "projectId") if kind == "products" else ("products", "productId")
        row = db.execute(f"SELECT enabled FROM {parent} WHERE id=?", (values[field],)).fetchone()
        if not row or (values["enabled"] and not row["enabled"]):
            raise ValueError("请选择已启用的所属项目或产品")
        if entry_id is not None:
            old = db.execute(f"SELECT {field} FROM {kind} WHERE id=?", (entry_id,)).fetchone()
            if old[field] != values[field]:
                raise ValueError("已建立的产品和环境不能迁移归属，请新建配置")
        if kind == "environments" and values["terminal"] not in ("miniapp", "native"):
            from urllib.parse import urlsplit
            u = urlsplit(values["entry"])
            if u.scheme not in ("http", "https") or not u.hostname or u.username is not None or u.password is not None:
                raise ValueError("Web/API 环境请填写完整 HTTP/HTTPS 地址")
    if kind == "agents":
        values = dict(values)
        agent_type = values.get("agentType", "codex")
        if agent_options is not None and agent_type not in agent_options and (entry_id is None or agent_type != stored["agentType"]):
            raise ValueError("部署机当前未检测到所选 Agent，请重新选择。")
        if values.get("skillId") is not None and not db.execute(
            "SELECT 1 FROM workflow_skills WHERE id=?", (values["skillId"],)
        ).fetchone():
            raise ValueError("请选择已上传的 Skill 版本")
        if values.get("isDefault"):
            if not values["enabled"]:
                raise ValueError("默认执行器需要启用")
            db.execute("UPDATE agents SET isDefault=0 WHERE isDefault=1")
        elif entry_id and values["enabled"]:
            values["isDefault"] = bool(db.execute("SELECT isDefault FROM agents WHERE id=?", (entry_id,)).fetchone()[0])
        from .stage_config import STAGES
        import re
        codes = values.get("stageCodes", {})
        if any(stage not in STAGES or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", code)
               for stage, code in codes.items()):
            raise ValueError("请选择有效的阶段模型标识")
        if set(codes) & set(values.get("stageModels", {})):
            raise ValueError("同一阶段只能选择一个模型")
        stage_efforts = values.get("stageEfforts", {})
        if set(stage_efforts) - set(codes):
            raise ValueError("请先选择阶段模型再设置推理强度")
        values["stageEfforts"] = json.dumps(stage_efforts, ensure_ascii=False)
        values["stageCodes"] = json.dumps(codes, ensure_ascii=False)
        stages = values.get("stageModels", {})
        if any(stage not in STAGES or type(model_id) is not int or model_id < 1
               for stage, model_id in stages.items()):
            raise ValueError("请选择有效的阶段和模型")
        for model_id in stages.values():
            stage_model = db.execute("SELECT enabled,engine,protocol FROM models WHERE id=? AND deleted=0", (model_id,)).fetchone()
            if not stage_model or (values["enabled"] and not stage_model["enabled"]):
                raise ValueError("请选择已启用的阶段模型")
            if agent_type not in providers.runtimes(stage_model["engine"], stage_model["protocol"]):
                raise ValueError("阶段模型与所选 Agent 不兼容")
            if model_id == stages.get("defect_analysis") and "codex" not in providers.runtimes(stage_model["engine"], stage_model["protocol"]):
                raise ValueError("缺陷代码分析需要支持 Codex Responses 的模型")
        values["stageModels"] = json.dumps(stages, ensure_ascii=False)
        model = db.execute(
            "SELECT enabled,engine,protocol FROM models WHERE id=? AND deleted=0", (values["modelId"],)
        ).fetchone()
        if not model or (values["enabled"] and not model["enabled"]):
            raise ValueError("请选择已启用的模型")
        if agent_type not in providers.runtimes(model["engine"], model["protocol"]):
            raise ValueError("该模型与所选 Agent 不兼容")
        if codes and model["engine"] == "zcode":
            raise ValueError("ZCode 本机默认模型不支持指定阶段模型标识")
        if "defect_analysis" in codes and "codex" not in providers.runtimes(model["engine"], model["protocol"]):
            raise ValueError("缺陷代码分析需要支持 Codex Responses 的模型")
    if (
        kind == "models"
        and not values["enabled"]
        and db.execute(
            """SELECT 1 FROM agents a WHERE a.enabled=1 AND
               (a.modelId=? OR EXISTS(SELECT 1 FROM json_each(a.stageModels) WHERE value=?))""", (entry_id, entry_id)
        ).fetchone()
    ):
        raise ValueError(
            "有已启用的 Agent 正在使用此模型，请先调整该 Agent 的模型或停用 Agent"
        )
    if kind == "models" and values.get("engine") in providers.SERVICES and not values.get("code"):
        raise ValueError("请选择该服务商的模型")
    if kind == "models" and values.get("engine") == "zcode" and values.get("code"):
        raise ValueError("ZCode 本机配置使用执行机上选定的模型")
    if kind == "models" and entry_id:
        supported = providers.runtimes(values.get("engine", "codex"), values.get("protocol"))
        if any(row[0] not in supported for row in db.execute("""SELECT agentType FROM agents a WHERE modelId=? OR
                EXISTS(SELECT 1 FROM json_each(a.stageModels) WHERE value=?)""", (entry_id, entry_id))):
            raise ValueError("该模型仍绑定不兼容的 Agent，请先调整对应执行器")
    cols = [field for field in SCHEMAS[kind].model_fields if field != "probePath"]
    args = [values[col] if col in values else SCHEMAS[kind].model_fields[col].default for col in cols]
    try:
        if entry_id is None:
            if kind == "projects":
                cols.insert(0, "id")
                args.insert(0, next_project_id(db))
            entry_id = db.execute(
                f"INSERT INTO {kind}({','.join(cols)}) VALUES({','.join('?' for _ in cols)})",
                args,
            ).lastrowid
        else:
            db.execute(
                f"UPDATE {kind} SET {','.join(col + '=?' for col in cols)} WHERE id=?",
                [*args, entry_id],
            )
    except sqlite3.IntegrityError as exc:
        raise ValueError("名称已存在，请更换名称") from exc
    if kind == "agents":
        ensure_default(db)
    row = db.execute(f"SELECT * FROM {kind} WHERE id=?", (entry_id,)).fetchone()
    result = dict(row) | {"enabled": bool(row["enabled"])}
    if kind == "agents":
        result["stageModels"] = json.loads(result["stageModels"])
        result["stageCodes"] = json.loads(result["stageCodes"])
        result["stageEfforts"] = json.loads(result["stageEfforts"])
    return result


def select_execution(db, payload):
    if payload.get("projectId"):
        project = db.execute(
            "SELECT * FROM projects WHERE id=? AND enabled=1", (payload["projectId"],)
        ).fetchone()
    else:
        project = db.execute(
            "SELECT * FROM projects WHERE name=? AND enabled=1", (payload.get("project"),)
        ).fetchone()
    if not project:
        raise ValueError("所属项目不存在或已停用，请在项目管理中维护后重新选择")
    if payload.get("productId"):
        product = db.execute("SELECT * FROM products WHERE id=? AND projectId=? AND enabled=1", (payload["productId"], project["id"])).fetchone()
        if not product:
            raise ValueError("产品与所属项目不匹配或已停用")
        endpoints = environment_accounts.selected(db, project["id"], product["id"], payload.get("environmentIds", []))
        payload = payload | {"product": product["name"], "testEnvironments": endpoints}
        payload["target"] = environment_accounts.target(endpoints)
    elif payload.get("environmentIds"):
        raise ValueError("选择测试端环境前需要选择产品")
    agent = db.execute(
        """SELECT a.id AS agentId, a.name AS agentName, a.agentType, a.instructions,
                                 m.id AS modelId, m.name AS modelName, m.code, m.effort, m.engine, m.baseUrl, m.protocol,
                                 s.id AS skillId,s.name AS skillName,s.version AS skillVersion,s.digest AS skillDigest,s.pageDriver
                          FROM agents a JOIN models m ON a.modelId=m.id
                          JOIN workflow_skills s ON s.id=coalesce(a.skillId,(SELECT id FROM workflow_skills WHERE builtin=1))
                          WHERE a.enabled=1 AND m.enabled=1
                          AND (? IS NULL OR a.id=?) ORDER BY a.isDefault DESC,a.id LIMIT 1""",
        (payload.get("agentId"), payload.get("agentId")),
    ).fetchone()
    if not agent:
        raise ValueError("请选择已启用并绑定可用模型的 Agent")
    selected = dict(agent)
    stored_stages = db.execute("SELECT stageModels,stageCodes,stageEfforts FROM agents WHERE id=?", (agent["agentId"],)).fetchone()
    selected["stageModels"] = {}
    for stage, code in json.loads(stored_stages["stageCodes"]).items():
        selected["stageModels"][stage] = {
            key: selected[key] for key in ("modelId", "modelName", "code", "effort", "engine", "baseUrl", "protocol")
        } | {"code": code, "effort": json.loads(stored_stages["stageEfforts"]).get(stage, selected["effort"])}
    for stage, model_id in json.loads(stored_stages[0]).items():
        model = db.execute("""SELECT id AS modelId,name AS modelName,code,effort,engine,baseUrl,protocol
                              FROM models WHERE id=? AND enabled=1 AND deleted=0""", (model_id,)).fetchone()
        if not model or selected["agentType"] not in providers.runtimes(model["engine"], model["protocol"]):
            raise ValueError("执行器的阶段模型不可用，请更新配置")
        selected["stageModels"][stage] = dict(model)
    snapshot = dict(payload)
    snapshot.pop("project", None)
    return snapshot | {
        "projectId": project["id"],
        "agentId": agent["agentId"],
        "execution": selected,
    }
