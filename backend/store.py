from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4
from urllib.parse import urlsplit

from . import accounts, case_activity, casework, catalog, changes, connections, environment_accounts, progress, providers, requirement_qa
from . import data_budget, data_preparation, dispatch, quality, defects, defect_analysis, retests, preflight, review_preflight, submitters, roles, execution_resume, ticket_chat, stage_audit
from . import case_scripts, product_datasets, review_incremental, delivery_selection, issue_intake
from . import casefiles, chat_execution, regression, smoke_design, ticket_drafts
from .casefiles import ticket_file
from .materials import FILE_COUNT, FILE_LIMIT, TOTAL_LIMIT


def now() -> int:
    return time.time_ns() // 1_000_000


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def event(text):
    return {"at": now(), "text": text}


def public(db, row):
    payload = json.loads(row["payload"])
    project = db.execute("SELECT name FROM projects WHERE id=?", (payload.get("projectId"),)).fetchone()
    design = {}
    if smoke_design.staged(payload):
        design["designSupplementStatus"] = smoke_design.status(db, row["id"])
    return {
        **payload,
        **design,
        "project": project["name"] if project else (payload.get("project") or ""),
        "id": row["id"],
        "status": row["status"],
        "created": row["created"],
        "updated": row["updated"],
        "events": json.loads(row["events"]),
        "result": json.loads(row["result"]) if row["result"] else None,
    }



class Store:
    def __init__(self, directory: Path):
        self.directory = directory.resolve()
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.file = self.directory / "platform.sqlite3"
        with closing(self.connect()) as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS tickets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, submission TEXT NOT NULL UNIQUE,
                    payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
                    created INTEGER NOT NULL, updated INTEGER NOT NULL, events TEXT NOT NULL,
                    result TEXT, files TEXT NOT NULL DEFAULT '{}', lease TEXT, heartbeat INTEGER
                );
                CREATE INDEX IF NOT EXISTS tickets_status ON tickets(status,id);
            """)
            stage_audit.setup(db)
            catalog.initialize(db)
            product_datasets.setup(db)
            from . import api_data_library
            api_data_library.setup(db)
            dispatch.setup(db)
            regression.setup(db)
            connections.setup(db)
            casework.setup(db)
            case_scripts.setup(db)
            execution_resume.setup(db)
            requirement_qa.setup(db)
            submitters.setup(db)
            data_preparation.setup(db)
            data_budget.setup(db)
            roles.setup(db)
            ticket_chat.setup(db)
            chat_execution.setup(db)
            ticket_drafts.setup(db)
            preflight.setup(db)
            review_preflight.setup(db)
            review_incremental.setup(db)
            delivery_selection.setup(db)
            issue_intake.setup(db)
            defect_analysis.setup(db)
            changes.setup(db)
            self.vault = connections.Vault(self.directory, db)
            environment_accounts.migrate(db, self.vault)
            db.execute("BEGIN IMMEDIATE")
            defects.backfill(db)
            retests.settle(db)
            db.commit()

    def connect(self):
        db = sqlite3.connect(self.file, timeout=8, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def catalog(self, kinds=None):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            result = catalog.entries(db, kinds)
            if "environments" in result:
                counts = dict(db.execute("SELECT environment_id,account_count FROM environment_logins"))
                probes = dict(db.execute("SELECT environment,path FROM qa_probe_config"))
                for env in result["environments"]:
                    env["probePath"] = probes.get(env["id"], "")
                    env["testLoginCount"] = counts.get(env["id"], 0)
            if "projects" not in result:
                return result
            projects = {p["id"]: p for p in result["projects"]}
            for p in projects.values():
                p["databases"] = []
            for row in db.execute(
                "SELECT id, project_id, settings FROM project_databases ORDER BY id"
            ):
                projects[row["project_id"]]["databases"].append(
                    connections.public_connection(row)
                )
            return result

    def save_entry(self, kind, values, entry_id=None, *, login_changes=None, api_key=None, agent_options=None):
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            old_model = db.execute("SELECT * FROM models WHERE id=?", (entry_id,)).fetchone() if kind == "models" and entry_id else None
            values = dict(values)
            probe = values.pop("probePath", None) if kind == "environments" else None
            result = catalog.save_entry(db, kind, values, entry_id, agent_options=agent_options)
            if kind == "models":
                if old_model and (api_key or any(old_model[k] != result[k] for k in ("code", "engine", "baseUrl", "protocol", "effort"))):
                    db.execute("UPDATE models SET configRevision=configRevision+1, verifiedAt=0, verification='' WHERE id=?", (entry_id,))
                    result.update(verifiedAt=0, verification="", configRevision=old_model["configRevision"] + 1)
                if api_key:
                    if result["engine"] not in providers.SERVICES or not isinstance(api_key, str) or len(api_key) > 1024 or not api_key.strip():
                        raise ValueError("请为所选模型服务填写有效的 API Key")
                    db.execute("INSERT OR REPLACE INTO model_keys(modelId,engine,baseUrl,credential) VALUES(?,?,?,?)",
                               (result["id"], result["engine"], result["baseUrl"], self.vault.seal(api_key.strip())))
                result["hasApiKey"] = bool(db.execute("SELECT 1 FROM model_keys WHERE modelId=? AND engine=? AND baseUrl=?",
                                                     (result["id"],result["engine"],result["baseUrl"])).fetchone())
                if result["engine"] == "custom" and not result["hasApiKey"]:
                    raise ValueError("请为这个 API 地址填写密钥")
            if kind == "environments":
                eid = result["id"]
                if probe is not None:
                    preflight.save_config(db,eid,probe)
                saved = db.execute("SELECT path FROM qa_probe_config WHERE environment=?",(eid,)).fetchone()
                result["probePath"] = saved[0] if saved else ""
                if login_changes:
                    result["testLoginCount"] = environment_accounts.update(db, self.vault, eid, **login_changes)
                else:
                    count = db.execute("SELECT account_count FROM environment_logins WHERE environment_id=?", (eid,)).fetchone()
                    result["testLoginCount"] = count[0] if count else 0
            db.commit()
            return result

    def model_key(self, model_id, engine="deepseek", base=""):
        with closing(self.connect()) as db:
            row = db.execute("SELECT credential FROM model_keys WHERE modelId=? AND engine=? AND baseUrl=?", (model_id,engine,base)).fetchone()
            return self.vault.open(row[0]) if row else ""

    def save_version(self, product_id, name, version_id=None, previous=None):
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM products WHERE id=?", (product_id,)).fetchone():
                raise catalog.MissingEntry
            if version_id is not None:
                row = db.execute("SELECT name FROM product_versions WHERE id=? AND product_id=?",
                                 (version_id, product_id)).fetchone()
                if not row:
                    raise catalog.MissingEntry
                if row["name"] != previous:
                    raise ValueError("版本已被修改，请刷新列表后再编辑")
            duplicate = db.execute("SELECT id FROM product_versions WHERE product_id=? AND name=?",
                                   (product_id, name)).fetchone()
            if duplicate and duplicate["id"] != version_id:
                raise ValueError("当前产品已存在相同版本号")
            if version_id is None:
                version_id = db.execute("INSERT INTO product_versions(product_id,name) VALUES(?,?)",
                                        (product_id, name)).lastrowid
            elif previous != name:
                db.execute("UPDATE product_versions SET name=? WHERE id=?", (name, version_id))
                db.execute("""UPDATE tickets SET payload=json_set(payload,'$.version',?)
                    WHERE json_extract(payload,'$.productId')=? AND json_extract(payload,'$.version')=?""",
                           (name, product_id, previous))
            db.commit()
            return {"id": version_id, "version": name}

    def environment_logins(self, eid):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM environments WHERE id=?", (eid,)).fetchone():
                raise catalog.MissingEntry
            rows, revision = environment_accounts.read(db, self.vault, eid)
            return {"revision": revision, "accounts": [{k:v for k,v in row.items() if k != "password"} for row in rows]}

    def delete_model(self, model_id):
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM models WHERE id=? AND deleted=0", (model_id,)).fetchone():
                raise catalog.MissingEntry
            active = db.execute("""SELECT t.id, t.payload->>'$.execution.agentName' AS agent
                FROM tickets t WHERE (t.payload->>'$.execution.modelId'=? OR EXISTS(
                  SELECT 1 FROM json_each(t.payload,'$.execution.stageModels') s
                  WHERE s.value->>'$.modelId'=?)) AND
                (t.status IN ('queued','running') OR EXISTS(SELECT 1 FROM case_runs r
                 WHERE r.ticket_id=t.id AND r.status IN ('queued','running'))) ORDER BY t.id LIMIT 1""", (model_id, model_id)).fetchone()
            if active:
                raise ValueError(f"不能删除。执行器「{active['agent'] or '历史执行器'}」的提测单 QA-{active['id']:04d} 有运行中或排队的任务。")
            bound = [row[0] for row in db.execute("""SELECT name FROM agents a WHERE enabled=1 AND (modelId=? OR
                EXISTS(SELECT 1 FROM json_each(a.stageModels) WHERE value=?)) ORDER BY id""", (model_id, model_id))]
            if bound:
                raise ValueError("不能删除。已启用的执行器「" + "」「".join(bound) + "」绑定了此模型。请先更换模型或停用执行器。")
            db.execute("DELETE FROM model_keys WHERE modelId=?", (model_id,))
            # Reserve the ID referenced by history and disabled agents while releasing the public name.
            db.execute("""UPDATE models SET deleted=1,enabled=0,name=id||char(0),code='',effort='',baseUrl='',protocol=''
                          WHERE id=?""", (model_id,))
            db.commit()

    def delete_project(self, project_id):
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            project = db.execute("SELECT name FROM projects WHERE id=?", (project_id,)).fetchone()
            if not project:
                raise catalog.MissingEntry
            if db.execute(
                """SELECT 1 FROM tickets WHERE json_extract(payload,'$.projectId')=?
                   OR (json_extract(payload,'$.projectId') IS NULL AND
                       trim(json_extract(payload,'$.project'))=? COLLATE NOCASE) LIMIT 1""",
                (project_id, project["name"]),
            ).fetchone():
                raise ValueError("项目关联了提测单，不能删除。可编辑项目并将状态改为停用。")
            for table, column, label in (
                ("products", "projectId", "产品"),
                ("project_databases", "project_id", "数据库配置"),
                ("materials", "project_id", "提测附件"),
            ):
                if db.execute(f"SELECT 1 FROM {table} WHERE {column}=? LIMIT 1", (project_id,)).fetchone():
                    raise ValueError(f"项目关联了{label}，不能删除。可编辑项目并将状态改为停用。")
            db.execute("DELETE FROM projects WHERE id=?", (project_id,))
            db.commit()

    def create(self, submission, payload, uploads=(), *, require_product=False, draft=None, draft_principal=None):
        payload = dict(payload)
        logins = accounts.distinct(payload.pop("testLogins", []))
        payload.pop("hasTestLogin", None)
        auth = payload.pop("apiAuth", None)
        retained = payload.pop("attachmentIds", [])
        descriptions = [f.description() for f in uploads]
        if not payload.get("suiteIds"):
            payload.pop("suiteIds", None)
        signed_fields = dict(payload)
        if signed_fields.get("projectId"):
            signed_fields.pop("project", None)
        signed = [signed_fields, auth, retained, descriptions]
        if draft is not None:
            signed.append([draft_principal, draft.model_dump(mode="json")])
        signature = self.vault.signature(signed + [logins] if logins else signed)
        stamp = now()
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM tickets WHERE submission=?", (submission,)
            ).fetchone()
            if row:
                signed = db.execute(
                    "SELECT fingerprint FROM ticket_inputs WHERE ticket_id=?",
                    (row["id"],),
                ).fetchone()
                if signed:
                    if signature != signed["fingerprint"]:
                        raise ValueError("相同提交标识对应的提测内容已改变")
                    return public(db, row)
                if auth is not None or logins or retained or uploads or draft is not None:
                    raise ValueError("相同提交标识对应的提测资料已改变")
                previous = json.loads(row["payload"])
                compared = {
                    k: v
                    for k, v in payload.items()
                    if v is not None and (k in previous or v)
                }
                if compared.get("projectId"):
                    compared.pop("project", None)
                if any(previous.get(k) != v for k, v in compared.items()):
                    raise ValueError("相同提交标识对应的提测内容已改变")
                return public(db, row)
            if draft is not None:
                saved_files = ticket_drafts.files_for_submission(db, draft_principal, draft)
                uploads = [*saved_files, *uploads]
                descriptions = [f.description() for f in uploads]
            if payload.get("kind") not in ("ui", "api", "stress"):
                raise ValueError("请分别提交页面测试、接口测试或压力测试")
            if require_product and not payload.get("productId"):
                raise ValueError("请先维护项目、产品和测试环境，再选择本次提测终端")
            if require_product and logins:
                raise ValueError("请在所属产品的测试环境中维护账号，提测单只需选择终端")
            submitter_id = payload.pop("submitterId", None)
            snapshot = catalog.select_execution(db, payload)
            if snapshot.get("productId") and not logins:
                snapshot["accountSource"] = "environment"
                snapshot["testLoginCount"] = sum(e["testLoginCount"] for e in snapshot["testEnvironments"])
                snapshot["hasTestLogin"] = bool(snapshot["testLoginCount"])
            validate_login_bindings(snapshot, logins)
            if logins:
                snapshot["hasTestLogin"] = True
                snapshot["testLoginCount"] = len(logins)
                snapshot["testAccounts"] = [{"index": i, "role": a.get("role", ""), "organization": a.get("organization", ""), "environmentId": a.get("environmentId")} for i,a in enumerate(logins,1)]
            project_id = snapshot["projectId"]
            if len(retained) + len(uploads) > FILE_COUNT or len(set(retained)) != len(
                retained
            ):
                raise ValueError("每单最多 8 个不同附件")
            attachments = []
            for file_id in retained:
                existing = db.execute(
                    "SELECT metadata FROM materials WHERE id=? AND project_id=?",
                    (file_id, project_id),
                ).fetchone()
                if not existing:
                    raise ValueError("附件与所选项目不匹配，请重新选择文件")
                attachments.append(json.loads(existing["metadata"]))
            for upload, desc in zip(uploads, descriptions):
                if not (0 < desc["size"] <= FILE_LIMIT):
                    raise ValueError("每个附件最多 10 MB，且不能为空")
                meta = {k: v for k, v in desc.items() if k != "sha256"} | {
                    "id": str(uuid4())
                }
                db.execute(
                    "INSERT INTO materials VALUES (?,?,?,?)",
                    (meta["id"], project_id, encode(meta), upload.content),
                )
                attachments.append(meta)
            if sum(f["size"] for f in attachments) > TOTAL_LIMIT:
                raise ValueError("本单附件合计最多 25 MB")
            has_api_file = any(f["role"] == "api" for f in attachments)
            if payload["kind"] == "stress" and not snapshot.get("target"):
                raise ValueError("压力测试需要选择 Web 或 API 测试环境")
            if payload["kind"] in ("stress", "api"):
                if not (payload.get("apiDocUrl") or has_api_file):
                    raise ValueError("接口测试需要接口文档地址或文档附件")
                if not auth:
                    raise ValueError("请选择鉴权方式，公开接口可选择无需鉴权")
            else:
                if has_api_file:
                    raise ValueError("页面测试无需接口文档附件")
                auth = None
                snapshot.pop("apiDocUrl", None)
            databases = connections.for_ticket(db, self.vault, project_id)
            snapshot["apiAuth"] = (
                {k: v for k, v in auth.items() if k not in ("secret", "username") and v}
                if auth
                else None
            )
            snapshot["attachments"] = attachments
            if snapshot.get("productId"):
                db.execute("INSERT OR IGNORE INTO product_versions(product_id,name) VALUES(?,?)",
                           (snapshot["productId"], snapshot["version"]))
            snapshot["databases"] = [
                {k: d[k] for k in ("id", "name", "engine", "database")}
                for d in databases
            ]
            if payload.get("suiteIds"):
                snapshot["suiteInputs"] = quality.suite_items(db, snapshot["productId"], payload["suiteIds"])
                casefiles.check_case_types(snapshot["kind"], (i["definition"] for i in snapshot["suiteInputs"]))
                for item in snapshot["suiteInputs"]:
                    item["definition"] = item["definition"] | {"用例编号": "LIB-" + str(item["revision"])}
            ticket_id = db.execute(
                "INSERT INTO tickets(submission,payload,created,updated,events) VALUES(?,?,?,?,?)",
                (
                    submission,
                    encode(snapshot),
                    stamp,
                    stamp,
                    encode([event("提测单已提交，等待所选执行器领取")]),
                ),
            ).lastrowid
            if submitter_id is not None:
                submitters.assign(db, ticket_id, submitter_id, stamp)
            for item in snapshot.get("suiteInputs", []):
                casework.persist(db, ticket_id, 0, {"cases": [item["definition"]]})
            if logins:
                db.execute(
                    "INSERT INTO ticket_logins VALUES (?,?)",
                    (ticket_id, self.vault.seal(logins)),
                )
            db.execute(
                "INSERT INTO ticket_inputs VALUES(?,?,?)",
                (
                    ticket_id,
                    signature,
                    self.vault.seal({"auth": auth, "databases": databases}),
                ),
            )
            row = db.execute(
                "SELECT * FROM tickets WHERE submission=?", (submission,)
            ).fetchone()
            result = public(db, row)
            if draft is not None:
                db.execute("DELETE FROM ticket_drafts WHERE id=?", (str(draft.id),))
            db.commit()
        return result

    def material(self, ticket_id, file_id):
        with closing(self.connect()) as db:
            row = db.execute(
                """SELECT m.metadata,m.contents FROM tickets t
                         JOIN json_each(t.payload,'$.attachments') f
                         JOIN materials m ON m.id=json_extract(f.value,'$.id')
                         WHERE t.id=? AND m.id=?""",
                (ticket_id, file_id),
            ).fetchone()
            return (json.loads(row["metadata"]), row["contents"]) if row else None

    def job_access(self, ticket_id, target_group=None):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT access FROM ticket_inputs WHERE ticket_id=?", (ticket_id,)
            ).fetchone()
            access = (
                self.vault.open(row["access"])
                if row
                else {"auth": None, "databases": []}
            )
            snapshot = json.loads(db.execute("SELECT payload FROM tickets WHERE id=?", (ticket_id,)).fetchone()[0])
            if target_group:
                envs = environment_accounts.selected(db, snapshot["projectId"], target_group["productId"], target_group["environmentIds"])
                if any(e["entry"] != previous["entry"] for e,previous in zip(envs,target_group["testEnvironments"])):
                    raise ValueError("复测目标入口已变更，请重新确认执行范围")
                same = snapshot.get("productId")==target_group["productId"] and environment_accounts.target(envs)==snapshot.get("target")
                return {"auth":access["auth"] if same else None, "databases":access["databases"],
                        "testEnvironments":envs, "target":environment_accounts.target(envs),
                        "testLogins":[a for e in envs for a in environment_accounts.read(db,self.vault,e["id"])[0]]}
            if snapshot.get("sourceTicketId"):
                regression.frozen(db, snapshot | {"id":ticket_id})
            if snapshot.get("accountSource") == "environment":
                envs = environment_accounts.selected(db, snapshot["projectId"], snapshot["productId"], snapshot["environmentIds"])
                target = environment_accounts.ticket_target(snapshot, envs)
                if access["auth"] and access["auth"]["type"] != "none":
                    def origin(url):
                        u = urlsplit(url)
                        return u.scheme, u.hostname, u.port or (443 if u.scheme == "https" else 80)
                    if origin(target) != origin(snapshot["target"]):
                        raise ValueError("环境的接口鉴权地址已变更，请按新地址重新提测并确认鉴权。")
                return access | {"testEnvironments": envs, "target": target,
                                 "testLogins": [a for e in envs for a in environment_accounts.read(db, self.vault, e["id"])[0]]}
            credential = db.execute(
                "SELECT credential FROM ticket_logins WHERE ticket_id=?", (ticket_id,)
            ).fetchone()
            if credential:
                access["testLogins"] = self.vault.open(credential["credential"])
            access["testEnvironments"] = snapshot.get("testEnvironments", [])
            return access

    def set_test_logins(self, ticket_id, additions):
        if not additions:
            raise ValueError("请填写或导入至少一个测试账号")
        accounts.distinct(additions)
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT credential FROM ticket_logins WHERE ticket_id=?", (ticket_id,)
            ).fetchone()
            logins = self.vault.open(current["credential"]) if current else []
            by_key = {
                (r["username"], r["organization"], r.get("environmentId")): r for r in [*logins, *additions]
            }
            logins = accounts.distinct(list(by_key.values()))
            ticket = db.execute("SELECT payload FROM tickets WHERE id=?", (ticket_id,)).fetchone()
            if not ticket: raise KeyError(ticket_id)
            if json.loads(ticket["payload"]).get("accountSource") == "environment":
                raise ValueError("请在所属产品的测试环境中维护账号")
            validate_login_bindings(json.loads(ticket["payload"]), logins)
            row = db.execute(
                "UPDATE tickets SET payload=json_set(payload,'$.hasTestLogin',json('true'),'$.testLoginCount',?) WHERE id=? RETURNING id",
                (len(logins), ticket_id),
            ).fetchone()
            if not row:
                raise KeyError(ticket_id)
            db.execute("UPDATE tickets SET payload=json_set(payload,'$.testAccounts',json(?)) WHERE id=?", (encode([{"index": i, "role": a.get("role", ""), "organization": a.get("organization", ""), "environmentId": a.get("environmentId")} for i,a in enumerate(logins,1)]), ticket_id))
            db.execute(
                "INSERT INTO ticket_logins VALUES (?,?) ON CONFLICT(ticket_id) DO UPDATE SET credential=excluded.credential",
                (ticket_id, self.vault.seal(logins)),
            )
            db.commit()
            return len(logins)

    def append_environments(self, ticket_id, environment_ids, actor=""):
        """Append enabled same-product auxiliary backend environments to an existing ticket."""
        requested = list(dict.fromkeys(environment_ids or ()))
        if not requested:
            raise ValueError("请选择要追加的辅助后台环境")
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone()
            if not row:
                raise KeyError(ticket_id)
            snapshot = json.loads(row["payload"])
            if not snapshot.get("productId") or not snapshot.get("projectId"):
                raise ValueError("该提测单未绑定项目和产品，无法追加辅助后台环境")
            if snapshot.get("accountSource") != "environment":
                raise ValueError("该提测单使用原单独立账号，请复制为新提测单后选择辅助后台环境")
            existing = list(snapshot.get("environmentIds") or [])
            additions = [eid for eid in requested if eid not in existing]
            if not additions:
                return public(db, row)
            if quality.active(db, ticket_id):
                raise ValueError("提测单正在执行，请等当前任务结束后再追加辅助后台环境")
            added = environment_accounts.selected(
                db, snapshot["projectId"], snapshot["productId"], additions, enabled=True
            )
            all_ids = [*existing, *additions]
            envs = environment_accounts.selected(
                db, snapshot["projectId"], snapshot["productId"], all_ids, enabled=False
            )
            auxiliary = list(dict.fromkeys([
                *(snapshot.get("auxiliaryEnvironmentIds") or []), *additions,
            ]))
            updated_snapshot = snapshot | {
                "environmentIds": all_ids,
                "auxiliaryEnvironmentIds": auxiliary,
                "testEnvironments": envs,
                "target": environment_accounts.ticket_target(
                    snapshot | {"auxiliaryEnvironmentIds": auxiliary}, envs
                ),
                "testLoginCount": sum(env["testLoginCount"] for env in envs),
                "hasTestLogin": any(env["testLoginCount"] for env in envs),
            }
            from . import review_preflight
            if review_preflight.pending(row):
                pending = db.execute(
                    "SELECT checkpoint,batch FROM review_preflights WHERE ticket=?", (ticket_id,)
                ).fetchone()
                if pending:
                    review_preflight.wait_for_start(db, ticket_id, pending["checkpoint"], pending["batch"])
            stamp = now()
            names = "、".join(env["name"] for env in added)
            note = f"追加辅助后台环境：{names}" + (f"（{actor}）" if actor else "")
            updated = db.execute(
                """UPDATE tickets SET payload=?, updated=?, events=json_insert(events,'$[#]',json(?))
                   WHERE id=? RETURNING *""",
                (encode(updated_snapshot), stamp, encode(event(note)), ticket_id),
            ).fetchone()
            db.commit()
            return public(db, updated)

    def all(self):
        with closing(self.connect()) as db:
            return [
                public(db, row)
                for row in db.execute("SELECT * FROM tickets ORDER BY id DESC")
            ]

    def claim(self, engines=None):
        stamp, token = now(), uuid4().hex
        services = ["codex", "zcode", *providers.SERVICES]
        eligible = set(engines if engines is not None else
                       [f"{agent}/{service}" for service in services for agent in providers.runtimes(service, "openai-responses")])
        shared = {s for s in services if engines is None or s in ("codex", "zcode") or providers.environment_key(s)}
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            stale = "执行器连接中断。请核对原任务状态后重新提测。"
            expired = db.execute(
                """UPDATE case_runs SET status='blocked', note=?,updated=?,lease=NULL
                          WHERE status='running' AND heartbeat<? RETURNING id,ticket_id,mode,selection,outcomes""",
                (stale, stamp, stamp - 75000),
            ).fetchall()
            for run in expired:
                if run["mode"] == "execute":
                    outcomes = self.blocked_cases(db, run, stale)
                    casework.persist(
                        db, run["ticket_id"], run["id"], {"outcomes": outcomes}
                    )
            for tid in {r["ticket_id"] for r in expired}:
                retests.settle(db, tid)
            for row in db.execute("SELECT id,lease FROM tickets WHERE status='running' AND heartbeat<?", (stamp-75000,)).fetchall():
                partial=case_activity.finish_primary(db,row["id"],row["lease"])
                execution_resume.save_primary(db, row["id"], partial)
                casework.persist(db,row["id"],0,{"outcomes":partial})
            db.execute(
                """UPDATE tickets SET status='blocked', updated=?, lease=NULL,
                          result=?, events=json_insert(events,'$[#]',json(?))
                          WHERE status='running' AND heartbeat<?""",
                (
                    stamp,
                    encode({"note": stale, "files": []}),
                    encode(event(stale)),
                    stamp - 75000,
                ),
            )
            choice = dispatch.next_job(dispatch.queue(db), eligible, shared)
            job = None
            if choice and not choice.batch:
                row = db.execute(
                    """UPDATE tickets SET status='running',updated=?,lease=?,heartbeat=?,
                       events=json_insert(events,'$[#]',json(?)) WHERE id=? AND status='queued' RETURNING *""",
                    (stamp, token, stamp, encode(event("执行器已领取任务")), choice.ticket),
                ).fetchone()
                job = public(db, row)
                if row["dispatchPhase"] == "execute":
                    job["businessReady"] = True
                    if row["dispatchCheckpoint"]:
                        job["reviewCheckpoint"] = row["dispatchCheckpoint"]
            elif choice:
                ticket_id = choice.ticket
                task = casework.claim(db, token, stamp, choice.batch)
                job = public(db, db.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone())
                group = db.execute("SELECT target,items FROM qa_targets WHERE run=?", (task["id"],)).fetchone()
                if group:
                    target = json.loads(group["target"])
                    original_product = job.get("productId")
                    job.update(target)
                    job["accountSource"] = "environment"
                    if target["productId"] != original_product:
                        job.update(attachments=[],apiAuth=None,apiDocUrl="",prototypeUrl="",requirements="",gitRepo="",gitRef="",regressionScope="")
                    job["kind"] = target.get("kind", "mixed")
                    task["caseKinds"] = target.get("caseKinds", {})
                    task["targetGroup"] = target
                if group:
                    job.pop("suiteInputs", None)
                    job.pop("suiteIds", None)
                if task.get("supplement"):
                    job["designSupplement"] = True
                job["caseTask"] = task
            if job and not job.get("caseTask"):
                _,checkpoint = quality.coverage(db,job["id"])
                if checkpoint: job.setdefault("reviewCheckpoint", checkpoint)
                frozen = db.execute(
                    "SELECT scope FROM qa_review_state WHERE ticket=?", (job["id"],)
                ).fetchone()
                if frozen and frozen[0]:
                    job["incrementalReview"] = json.loads(frozen[0])
            if job:
                job["reviewDesktop"] = choice.desktop
                execution_resume.claimed(db, job)
            db.commit()
            return (job, token) if job else None

    def pulse(self, ticket_id, lease, text=None):
        with closing(self.connect()) as db:
            if (
                db.execute(
                    """UPDATE tickets SET heartbeat=?, events=CASE WHEN ? IS NULL THEN events
                               ELSE json_insert(events,'$[#]',json(?)) END WHERE id=? AND lease=?""",
                    (
                        now(),
                        text,
                        encode(event(text)) if text else None,
                        ticket_id,
                        lease,
                    ),
                ).rowcount
                == 1
            ):
                return True
            return (
                db.execute(
                    """UPDATE case_runs SET heartbeat=?,note=COALESCE(?,note)
                                 WHERE ticket_id=? AND lease=? AND status='running'""",
                    (now(), text, ticket_id, lease),
                ).rowcount
                == 1
            )

    def record_progress(self, ticket_id, lease, run, task, steps):
        """Append an observed transition only while this attempt owns its lease."""
        batch = task["id"] if task else 0
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            if task:
                owner = db.execute(
                    "SELECT 1 FROM case_runs WHERE id=? AND ticket_id=? AND lease=? AND status='running'",
                    (batch, ticket_id, lease),
                ).fetchone()
            else:
                owner = db.execute(
                    "SELECT 1 FROM tickets WHERE id=? AND lease=? AND status='running'",
                    (ticket_id, lease),
                ).fetchone()
            if not owner:
                return False
            events = json.loads(db.execute(
                "SELECT events FROM tickets WHERE id=?", (ticket_id,)
            ).fetchone()[0])
            last = next((i for i in range(len(events) - 1, -1, -1)
                         if events[i].get("workflow", {}).get("run") == run), None)
            previous = events[last]["workflow"]["steps"] if last is not None else []
            if steps and previous != steps:
                if [(s["name"], s["state"]) for s in steps] == [(s["name"], s["state"]) for s in previous]:
                    # Keep updated within-step counts without appending another stage transition.
                    db.execute("UPDATE tickets SET events=json_set(events,?,json(?)) WHERE id=?",
                               (f"$[{last}].workflow.steps", encode(steps), ticket_id))
                    db.commit()
                    return True
                prefix = ""
                if task:
                    label = "用例设计" if task["mode"] == "design" else "选定用例"
                    prefix = f"{label} #{batch} · "
                if not previous and any(step["state"] != "pending" for step in steps):
                    prefix += "首次同步 · "
                entry = event(prefix + progress.transition(steps, previous))
                entry["workflow"] = {"run": run, "batch": batch, "steps": steps}
                db.execute(
                    "UPDATE tickets SET events=json_insert(events,'$[#]',json(?)) WHERE id=?",
                    (encode(entry), ticket_id),
                )
            db.commit()
            return True

    def save_design(self, ticket_id, lease, definitions, review_id=None):
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            owner = db.execute(
                """SELECT id FROM tickets WHERE id=? AND lease=? UNION ALL
                         SELECT ticket_id FROM case_runs WHERE ticket_id=? AND lease=? AND mode='design'""",
                (ticket_id, lease, ticket_id, lease),
            ).fetchone()
            if owner:
                if review_id is not None:
                    latest = db.execute("SELECT max(id) FROM requirement_reviews WHERE ticket_id=?", (ticket_id,)).fetchone()[0]
                    if latest != review_id or requirement_qa.execution_block(db, ticket_id, require_design=False):
                        raise requirement_qa.ExecutionBlocked("需求答疑已更新，请按最新答复重新评审。")
                    db.execute("DELETE FROM pending_case_review WHERE ticket_id=? AND review_id=?", (ticket_id, review_id))
                quality.preserve_suite(db,ticket_id,definitions)
                casework.persist(db, ticket_id, 0, {"cases": definitions})
                if review_id is not None:
                    quality.record_reviewed_cases(db, ticket_id, definitions)
                    db.execute("DELETE FROM qa_design_drafts WHERE ticket=?",(ticket_id,))
                db.commit()

    def finish(self, ticket_id, lease, status, result, files, *, pack=None, preserve_case_results=False,
               check_execution=False, deferred_preparation=()):
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            pack = pack or {}
            if check_execution and (reason := requirement_qa.execution_block(db, ticket_id)):
                status, result, files, pack = "blocked", {"note": reason, "files": []}, {}, {}
                preserve_case_results = True
                deferred_preparation = ()
            changed = db.execute(
                """UPDATE tickets SET status=?,updated=?,result=?,files=?,lease=NULL,
                              events=json_insert(events,'$[#]',json(?)) WHERE id=? AND lease=?""",
                (
                    status,
                    now(),
                    encode(result),
                    encode(files),
                    encode(event(result["note"])),
                    ticket_id,
                    lease,
                ),
            ).rowcount
            batch_id = 0
            if not changed:
                row = db.execute(
                    """UPDATE case_runs SET status=?,updated=?,note=?,lease=NULL
                         WHERE ticket_id=? AND lease=? AND status='running' RETURNING id,mode,selection,outcomes,resume_after_review,request_key""",
                    (
                        status,
                        now(),
                        result["note"],
                        ticket_id,
                        lease,
                    ),
                ).fetchone()
                if not row:
                    return False
                batch_id = row["id"]
                if row["request_key"].startswith("prepare-only:"):
                    db.execute("UPDATE tickets SET events=json_insert(events,'$[#]',json(?)) WHERE id=?",
                               (encode(event(result["note"])), ticket_id))
                    db.commit()
                    return True
                if row["mode"] == "execute" and not pack.get("outcomes"):
                    if preserve_case_results:
                        prior = case_activity.completed(json.loads(row["outcomes"]))
                        outcomes = [prior.get(code, {"case_id": code, "status": "阻塞", "reason": result["note"]})
                                    for code in json.loads(row["selection"])]
                        db.execute("UPDATE case_runs SET outcomes=? WHERE id=?", (encode(outcomes), batch_id))
                    else:
                        pack["outcomes"] = self.blocked_cases(db, row, result["note"])
                elif pack.get("outcomes"):
                    db.execute("UPDATE case_runs SET outcomes=? WHERE id=?", (encode(pack["outcomes"]),batch_id))
                label = "生成用例" if row["mode"] == "design" else "选定用例执行"
                db.execute(
                    "UPDATE tickets SET events=json_insert(events,'$[#]',json(?)) WHERE id=?",
                    (
                        encode(event(f"{label} #{batch_id} · {result['note']}")),
                        ticket_id,
                    ),
                )
            if changed:
                partial=case_activity.finish_primary(db,ticket_id,lease)
                execution_resume.save_primary(db, ticket_id, partial)
                if partial and not pack.get("outcomes") and not preserve_case_results:
                    pack["outcomes"]=partial
            if changed and pack.get("outcomes"):
                payload = json.loads(quality.ticket_row(db,ticket_id)["payload"])
                meta = quality.target_snapshot(db,ticket_id,quality.primary_ref(db,ticket_id),{k:payload.get(k) for k in ("productId","product","version","testEnvironments","environmentIds","target","suiteInputs","kind")})
                quality.snapshot(db,ticket_id,quality.primary_ref(db,ticket_id),meta,
                                 pack.get("cases",[]),pack["outcomes"])
            casework.persist(db, ticket_id, batch_id, pack)
            if changed:
                smoke_design.enqueue(db, ticket_id, result, now())
            if batch_id:
                retests.settle(db, ticket_id)
                if deferred_preparation:
                    casework.enqueue_data_followup(db, ticket_id, batch_id, deferred_preparation, now())
            if batch_id and status == "passed" and row["resume_after_review"]:
                quality.handoff_reviewed_design(db, ticket_id, batch_id)
            ref = f"b{batch_id}" if batch_id else quality.primary_ref(db, ticket_id)
            db.execute("UPDATE execution_workspaces SET continuing=0 WHERE ticket=? AND ref=?", (ticket_id, ref))
            db.commit()
            return True

    @staticmethod
    def blocked_cases(db, run, reason):
        verified = case_activity.completed(json.loads(run["outcomes"]))
        outcomes = [
            verified.get(code, {"case_id": code, "status": "阻塞", "reason": reason})
            for code in json.loads(run["selection"])
        ]
        db.execute(
            "UPDATE case_runs SET outcomes=? WHERE id=?", (encode(outcomes), run["id"])
        )
        return outcomes

    def stop(self, ticket_id, expected_target, *, queued_only=False):
        note = "用户已取消本次排队。" if queued_only else "用户已手动停止本次执行。"
        stamp = now()
        leases = []
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            ticket = db.execute("SELECT status,lease,result,dispatchPhase FROM tickets WHERE id=?", (ticket_id,)).fetchone()
            if not ticket:
                raise KeyError(ticket_id)
            target = casework.stop_targets(db, [ticket_id]).get(ticket_id)
            if target is None:
                return None
            if queued_only and (ticket["status"] == "running" or db.execute(
                "SELECT 1 FROM case_runs WHERE ticket_id=? AND status='running'", (ticket_id,)
            ).fetchone()):
                raise ValueError("执行器已领取任务，请刷新列表后选择停止执行。")
            if target != expected_target:
                raise ValueError("执行任务已变化，请刷新列表后再操作。")
            checking = (review_preflight.pending(ticket) or {}).get("state") == "checking"
            if ticket["status"] in ("queued", "running") or checking:
                result = {"note": note, "files": []}
                if ticket["lease"]:
                    leases.append(ticket["lease"])
                    activity = db.execute("SELECT json_array_length(outcomes) FROM primary_case_activity WHERE ticket_id=? AND lease=?",
                                          (ticket_id, ticket["lease"])).fetchone()
                    verified = case_activity.finish_primary(db, ticket_id, ticket["lease"])
                    execution_resume.save_primary(db, ticket_id, verified)
                    casework.persist(db, ticket_id, 0, {"outcomes": verified})
                    if activity and activity[0]:
                        statuses = [row["status"] for row in verified]
                        result["counts"] = dict(total=activity[0], passed=statuses.count("已通过"),
                                                failed=statuses.count("未通过"), blocked=statuses.count("阻塞"),
                                                pending=activity[0]-len(verified))
                db.execute("""UPDATE tickets SET status='blocked',lease=NULL,heartbeat=NULL,updated=?,result=?,
                              events=json_insert(events,'$[#]',json(?)) WHERE id=?""",
                           (stamp, encode(result), encode(event(note)), ticket_id))
                if checking:
                    db.execute("DELETE FROM review_preflights WHERE ticket=?", (ticket_id,))
                    submitters.resolve_preflight(db, ticket_id, stamp)
            batches = db.execute("""SELECT id,mode,lease,outcomes FROM case_runs
                                  WHERE ticket_id=? AND status IN ('running','queued')""", (ticket_id,)).fetchall()
            for batch in batches:
                if batch["lease"]:
                    leases.append(batch["lease"])
                verified = list(case_activity.completed(json.loads(batch["outcomes"])).values())
                casework.persist(db, ticket_id, batch["id"], {"outcomes": verified})
                db.execute("""UPDATE case_runs SET status='blocked',lease=NULL,heartbeat=NULL,
                              updated=?,note=?,outcomes=? WHERE id=?""",
                           (stamp, note, encode(verified), batch["id"]))
                label = "生成用例" if batch["mode"] == "design" else "选定用例执行"
                db.execute("UPDATE tickets SET events=json_insert(events,'$[#]',json(?)) WHERE id=?",
                           (encode(event(f"{label} #{batch['id']} · {note}")), ticket_id))
            retests.settle(db, ticket_id)
            db.execute("UPDATE execution_workspaces SET continuing=0 WHERE ticket=? AND continuing=1", (ticket_id,))
            db.commit()
        return leases

    def execution_options(self, ticket_id):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            options = execution_resume.options(db, ticket_id, self.directory)
            options["regression"] = regression.options(db, self.vault, ticket_id)
            return options

    def retry(self, ticket_id, request_key, mode="new", target=None, *, actor="系统"):
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM tickets WHERE id=?", (ticket_id,)
            ).fetchone()
            if not row:
                raise KeyError(ticket_id)
            if mode == "new" and json.loads(row["payload"]).get("sourceTicketId"):
                raise ValueError("回归单已锁定用例，请在来源提测单发起重新评审。")
            if mode in ("continue", "retry-smoke"):
                if not target:
                    raise ValueError("请选择要继续的最近批次。")
                execution_resume.enqueue(db, self.directory, ticket_id, request_key, target, now(), mode=mode, actor=actor)
                db.commit()
                return public(db, db.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone())
            if db.execute("SELECT 1 FROM execution_resumptions WHERE ticket=? AND request_key=?",
                          (ticket_id, request_key)).fetchone():
                raise ValueError("请求已用于继续已有批次。")
            if db.execute(
                "SELECT 1 FROM ticket_retries WHERE ticket_id=? AND request_key=?",
                (ticket_id, request_key),
            ).fetchone():
                return public(db, row)
            if row["status"] == "running":
                raise ValueError("提测单正在执行，请等待本次执行结束")
            if target:
                option = execution_resume.options(db, ticket_id, self.directory)
                if option["target"] != target or option["active"]:
                    raise ValueError("最近批次已经变化，请重新打开手动执行。")
            if db.execute("SELECT 1 FROM case_runs WHERE ticket_id=? AND status IN ('queued','running')", (ticket_id,)).fetchone():
                raise ValueError("本单已有任务在处理中。")
            catalog.check_ticket_model(db, ticket_id)
            if row["status"] != "queued":
                db.execute("UPDATE qa_review_context SET checkpoint='' WHERE ticket=?", (ticket_id,))
                attempt = db.execute(
                    "SELECT COALESCE(MAX(attempt),0)+1 FROM ticket_attempts WHERE ticket_id=?",
                    (ticket_id,),
                ).fetchone()[0]
                db.execute(
                    "INSERT INTO ticket_attempts VALUES (?,?,?,?,?,?)",
                    (
                        ticket_id,
                        attempt,
                        row["status"],
                        row["updated"],
                        row["result"],
                        row["files"],
                    ),
                )
                for table in ("ticket_defects", "case_assets"):
                    db.execute(
                        f"UPDATE {table} SET batch=? WHERE ticket_id=? AND batch=0",
                        (-attempt, ticket_id),
                    )
                row = db.execute(
                    """UPDATE tickets SET status='queued',dispatchPhase='review',dispatchReady=0,dispatchCheckpoint='',updated=?,result=NULL,files='{}',lease=NULL,
                            heartbeat=NULL,events=json_insert(events,'$[#]',json(?)) WHERE id=? RETURNING *""",
                    (
                        now(),
                        encode(event(f"第 {attempt + 1} 次提测已重新排队")),
                        ticket_id,
                    ),
                ).fetchone()
            db.execute(
                "INSERT INTO ticket_retries VALUES (?,?)", (ticket_id, request_key)
            )
            db.commit()
            return public(db, row)

    def artifact(self, ticket_id, kind, attempt=None):
        with closing(self.connect()) as db:
            if attempt is None:
                row = db.execute(
                    "SELECT files FROM tickets WHERE id=?", (ticket_id,)
                ).fetchone()
            else:
                row = db.execute(
                    "SELECT files FROM ticket_attempts WHERE ticket_id=? AND attempt=?",
                    (ticket_id, attempt),
                ).fetchone()
        rel = json.loads(row["files"]).get(kind) if row else None
        return ticket_file(self.directory, ticket_id, rel)


def validate_login_bindings(snapshot, logins):
    ids = {e["id"] for e in snapshot.get("testEnvironments", [])}
    for login in logins:
        eid = login.get("environmentId")
        if ids and eid not in ids:
            raise ValueError("多端提测的每个账号必须关联本单已选择的测试环境")
        if not ids and eid is not None:
            raise ValueError("账号关联环境不属于本单")
    if not ids and not snapshot.get("target"):
        raise ValueError("请填写测试地址或选择产品测试环境")
