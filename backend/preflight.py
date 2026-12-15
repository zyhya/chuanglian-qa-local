"""Probe only an enabled, configured product environment from the runner host."""

import json

import httpx
from urllib.parse import urlsplit, urljoin
from . import quality as q, environment_accounts, dispatch

MISSING = "执行前检查未完成、已过期或环境已变更，请重新检查目标环境与执行器。"


def setup(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS qa_probe_config(
      environment INTEGER PRIMARY KEY REFERENCES environments(id), path TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS qa_run_preflight(
      run INTEGER PRIMARY KEY REFERENCES case_runs(id), fingerprint TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS qa_preflight(
      fingerprint TEXT PRIMARY KEY, checked INTEGER NOT NULL, details TEXT NOT NULL);
    """)


def context(db, project, product, ids, agent):
    envs = environment_accounts.selected(db, project, product, ids)
    profile = db.execute(
        """SELECT a.*,m.configRevision,m.enabled modelEnabled FROM agents a
      JOIN models m ON m.id=a.modelId WHERE a.id=?""",
        (agent,),
    ).fetchone()
    if not profile or not profile["enabled"] or not profile["modelEnabled"]:
        raise ValueError("执行器或模型已停用，请检查 Agent 配置")
    stage_models = []
    for model_id in json.loads(profile["stageModels"]).values():
        model = db.execute("SELECT id,enabled,deleted,configRevision,engine,protocol FROM models WHERE id=?", (model_id,)).fetchone()
        if not model or not model["enabled"] or model["deleted"]:
            raise ValueError("阶段模型已停用，请检查 Agent 配置")
        stage_models.append(dict(model))
    for e in envs:
        row = db.execute(
            "SELECT revision FROM environment_logins WHERE environment_id=?", (e["id"],)
        ).fetchone()
        probe = db.execute(
            "SELECT path FROM qa_probe_config WHERE environment=?", (e["id"],)
        ).fetchone()
        e.update(
            accountRevision=row[0] if row else 0, probePath=probe[0] if probe else ""
        )
    return envs, q.digest(
        [project, product, sorted(envs, key=lambda e: e["id"]), dict(profile), stage_models]
    )


def require(db, project, product, ids, agent):
    _, key = context(db, project, product, ids, agent)
    if not db.execute(
        "SELECT 1 FROM qa_preflight WHERE fingerprint=? AND checked>=?",
        (key, q.stamp() - 600000),
    ).fetchone():
        raise ValueError(MISSING)
    return key


def save_config(db, eid, path):
    if not db.execute("SELECT 1 FROM environments WHERE id=?", (eid,)).fetchone():
        raise KeyError(eid)
    if path and (
        not path.startswith("/")
        or path.startswith("//")
        or "\\" in path
        or urlsplit(path).netloc
        or "#" in path
    ):
        raise ValueError("请填写当前环境同源的受保护只读路径，如 /api/me")
    db.execute("INSERT OR REPLACE INTO qa_probe_config VALUES(?,?)", (eid, path))


def inspect(store, runner, body, *, manual_fingerprint=None):
    project, product, ids, agent = (
        body[k] for k in ("projectId", "productId", "environmentIds", "agentId")
    )
    with q.transaction(store) as db:
        envs, key = context(db, project, product, ids, agent)
        busy = sum(j.status == "running" for j in dispatch.queue(db)) >= dispatch.capacity()
        logins = {
            e["id"]: environment_accounts.read(db, store.vault, e["id"])[0]
            for e in envs
            if e["probePath"]
        }
    manual_ids = body.get("manual", []) if manual_fingerprint in (None, key) else []
    profile = next((p for p in runner.profile_statuses() if p["id"] == agent), {})
    ready = profile.get("status") == "ready"
    checks = [
        dict(
            name="执行器",
            state="passed" if ready else "failed",
            detail=("执行器忙，可排队" if busy else "可接单")
            if ready
            else (profile.get("reason") or "执行器尚未就绪，请查看配置"),
            href="#team/agents",
        )
    ]
    with httpx.Client(timeout=3, follow_redirects=False, trust_env=False) as client:
        for e in envs:
            state, detail = "passed", "入口可达"
            manual = e["id"] in manual_ids
            try:
                if e["terminal"] in ("native", "miniapp"):
                    state, detail = (
                        ("passed", "QA 已核验设备和登录条件")
                        if manual
                        else ("manual", "请在目标设备上核验入口及所需账号")
                    )
                else:
                    with client.stream("GET", e["entry"]) as response:
                        if response.status_code >= 400 and response.status_code not in (
                            401,
                            403,
                        ):
                            raise ValueError(f"入口返回 HTTP {response.status_code}")
                    if e["probePath"]:
                        address = urljoin(e["entry"], e["probePath"])
                        if urlsplit(address).netloc != urlsplit(e["entry"]).netloc:
                            raise ValueError("账号核验入口必须同源")
                        with client.stream("GET", address) as response:
                            if response.status_code not in (401, 403):
                                raise ValueError("核验路径未要求身份认证")
                        if not logins[e["id"]]:
                            raise ValueError("此环境尚未配置测试账号")
                        for account in logins[e["id"]]:
                            with client.stream(
                                "GET",
                                address,
                                auth=(account["username"], account["password"]),
                            ) as result:
                                if not result.is_success:
                                    raise ValueError("配置的测试账号未通过核验")
                        detail = "入口可达，配置的测试账号通过只读身份核验"
                    elif manual:
                        detail = "入口可达，QA 已核验登录或确认无需账号"
                    else:
                        state, detail = (
                            "manual",
                            "入口可达，请人工核验登录或确认本端无需账号",
                        )
            except (httpx.HTTPError, ValueError, UnicodeError) as exc:
                state, detail = (
                    "failed",
                    str(exc)
                    if isinstance(exc, ValueError)
                    else "无法连接配置的地址，请检查网络与服务",
                )
            checks.append(
                dict(
                    id=e["id"],
                    name=e["name"],
                    state=state,
                    detail=detail,
                    href=f"#team/projects/{project}/products/{product}/environments",
                )
            )
    ok = all(c["state"] == "passed" for c in checks)
    with q.transaction(store, True) as db:
        if context(db, project, product, ids, agent)[1] != key:
            raise ValueError("配置已改变，请重新检查")
        if ok:
            db.execute(
                "INSERT OR REPLACE INTO qa_preflight VALUES(?,?,?)",
                (key, q.stamp(), q.encode(checks)),
            )
        else:
            db.execute("DELETE FROM qa_preflight WHERE fingerprint=?", (key,))
    return {"ok": ok, "checks": checks, "fingerprint": key}
