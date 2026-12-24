import hashlib
import io
import json
import stat
import sys
import zipfile
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote
from uuid import uuid4

import httpx
import pytest

from backend import providers, skill_library
from backend.runner import Runner
from backend.store import Store
from coverage_fixture import product_scope


HEADERS = {"X-QA-Client": "workspace"}
MANIFEST = b"---\nname: order-workflow\ndescription: Test workflow\nmetadata:\n  version: '1.0'\n---\nRead references/orders.md.\n"


@pytest.mark.anyio
async def test_deepseek_model_discovery(platform, monkeypatch):
    client, store = platform
    path = "/api/models/deepseek/options"
    monkeypatch.delenv("CHUANGLIAN_DEEPSEEK_API_KEY", raising=False)
    sent = []
    result = httpx.Response(200, json={"data": [{"id":"a", "name":"Model A"}, {"id":"b"}, {"id":"a", "name":"Model A"}]})

    def provider(url, *, headers, timeout, follow_redirects):
        assert url == "https://api.deepseek.com/models" and not follow_redirects and timeout > 0
        sent.append(headers["Authorization"])
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(providers.httpx, "get", provider)
    assert (await client.post(path, json={}, headers=HEADERS)).status_code == 401
    (await client.post("/api/auth/login", json={"username":"admin","password":"fixture-password"}, headers=HEADERS)).raise_for_status()
    assert (await client.post(path, json={})).status_code == 403
    assert (await client.post(path, json={}, headers=HEADERS)).json() == {"models": [], "configured": False}
    assert not sent
    model = next(m for m in store.catalog(["models"])["models"] if m["engine"] == "deepseek")
    store.save_entry("models", model, model["id"], api_key="saved-fixture-key")
    monkeypatch.setenv("CHUANGLIAN_DEEPSEEK_API_KEY", "env-fixture-key")
    for body, source in [({}, "env"), ({"modelId":model["id"]}, "saved"),
                         ({"modelId":model["id"],"apiKey":"typed-fixture-key"}, "typed")]:
        response = await client.post(path, json=body, headers=HEADERS)
        assert response.json() == {"configured":True, "models":[{"id":"a","name":"Model A"},{"id":"b","name":"b"}]}
        assert sent[-1] == "Bearer " + source + "-fixture-key"
    assert store.model_key(model["id"]) == "saved-fixture-key"
    for result, status in [(httpx.Response(403,text="private provider diagnostic"),422),
                           (httpx.Response(429),429), (httpx.ReadTimeout("private provider diagnostic"),504),
                           (httpx.Response(200,json={"unrelated":True}),502)]:
        response = await client.post(path, json={"modelId":model["id"]}, headers=HEADERS)
        assert response.status_code == status
        assert "fixture-key" not in response.text and "private provider" not in response.text
    result = httpx.Response(200,json={"data":[]})
    assert (await client.post(path,json={},headers=HEADERS)).json() == {"configured": True, "models": []}


def archive(entries):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as f:
        for name, body in entries:
            f.writestr(name, body)
    return data.getvalue()


@pytest.mark.parametrize("engine", providers.SERVICES)
def test_each_service_model_discovery(monkeypatch, engine):
    base = "https://gateway.test/v1" if engine == "custom" else ""
    service = providers.service_config(engine, base, "openai-chat-completions")
    seen = []
    def get(url, *, headers, **kwargs):
        addr = httpx.URL(url)
        assert addr.host == httpx.URL(service.get("models") or service["base"]).host
        assert kwargs["follow_redirects"] is False
        seen.append(addr)
        n = len(seen)
        model = "fixture-" + str(n)
        if engine == "gemini":
            assert headers == {"x-goog-api-key":"fixture-key"}
            if n == 2: assert addr.params["pageToken"] == "more"
            rows = [{"name":"models/" + model,"supportedGenerationMethods":["generateContent"]},
                    {"name":"models/unrelated","supportedGenerationMethods":["embedContent"]}]
            data = {"models":rows, "nextPageToken":"more" if n==1 else ""}
        elif engine == "anthropic":
            assert headers == {"x-api-key":"fixture-key","anthropic-version":"2023-06-01"}
            if n == 2: assert addr.params["after_id"] == "fixture-1"
            data = {"data":[{"id":model}], "has_more":n==1,"last_id":model}
        else:
            assert headers == {"Authorization":"Bearer fixture-key"}
            data = {"data":[{"id":model}]}
            if engine == "qwen":
                assert addr.params["page_no"] == str(n)
                data = {"output":{"models":[{"model":model}],"total":51}}
        return httpx.Response(200,json=data)
    monkeypatch.setattr(providers.httpx, "get", get)
    ids = [row["id"] for row in providers.list_models(engine,"fixture-key", base=base)]
    assert ids == (["fixture-1","fixture-2"] if engine in {"gemini","anthropic","qwen"} else ["fixture-1"])


@pytest.mark.anyio
async def test_provider_credentials_are_isolated_after_edit_and_migration(platform, monkeypatch):
    client, store = platform
    model = next(m for m in store.catalog(["models"])["models"] if m["engine"] == "deepseek")
    mid = model["id"]
    with closing(store.connect()) as db:
        db.execute("DROP TABLE model_keys")
        db.execute("CREATE TABLE model_keys(modelId INTEGER PRIMARY KEY REFERENCES models(id), credential BLOB NOT NULL)")
        db.execute("INSERT INTO model_keys VALUES(?,?)", (mid,store.vault.seal("original-deepseek")))
    store = Store(store.directory)
    assert store.model_key(mid,"deepseek") == "original-deepseek"
    changed = store.save_entry("models", model | {"engine":"openai","code":"test-openai"}, mid)
    assert not changed["hasApiKey"] and not store.model_key(mid,"openai")
    (await client.post("/api/auth/login",json={"username":"admin","password":"fixture-password"},headers=HEADERS)).raise_for_status()
    monkeypatch.delenv("CHUANGLIAN_OPENAI_API_KEY",raising=False)
    def unexpected(*args, **kwargs):
        pytest.fail("A key was sent to a different provider")
    monkeypatch.setattr(providers.httpx,"get",unexpected)
    assert (await client.post("/api/models/openai/options",json={"modelId":mid},headers=HEADERS)).json() == {"configured":False,"models":[]}
    store.save_entry("models",changed,mid,api_key="new-openai")
    assert store.model_key(mid,"deepseek") == "original-deepseek"
    assert store.model_key(mid,"openai") == "new-openai"


def submission(store):
    project = store.save_entry("projects", {"name": "QA", "enabled": True, "description": ""})
    return {"project": "QA", "projectId": project["id"], "title": "组合验证", "version": "1", "owner": "QA",
            "kind": "api", "suite": "smoke", "scope": "Dashboard", "apiAuth": {"type": "none"},
            "apiDocUrl": "https://example.test/docs", **product_scope(store, project, "https://example.test")}


@pytest.mark.anyio
async def test_download_current_skill_package_and_upload_again(platform):
    client, _ = platform
    assert (await client.get("/api/skills/1/download")).status_code == 401
    (await client.post("/api/auth/login", json={"username": "admin", "password": "fixture-password"}, headers=HEADERS)).raise_for_status()
    assert (await client.get("/api/skills/99999/download")).status_code == 404

    manifest = MANIFEST.replace(b"order-workflow", "订单回归".encode())
    previous = None
    for doc in (manifest, manifest.replace(b"'1.0'", b"'2.0'")):
        file = ("workflow.zip", archive([("project/SKILL.md", doc), ("project/examples/order.txt", b"example")]))
        uploaded = await client.post("/api/skills", files={"file": file}, headers=HEADERS)
        uploaded.raise_for_status()
        skill = uploaded.json()
        if previous:
            assert skill["id"] == previous["id"] and skill["version"] == "2.0"
            assert skill["digest"] != previous["digest"]
        listed = (await client.get("/api/skills")).json()
        assert [s for s in listed if s["name"] == "订单回归"] == [skill]
        download = await client.get(f"/api/skills/{skill['id']}/download")
        assert download.status_code == 200 and download.headers["content-type"] == "application/zip"
        assert unquote(download.headers["content-disposition"]) == f"attachment; filename*=UTF-8''{skill['name']}-r{skill['id']}.zip"
        assert hashlib.sha256(download.content).hexdigest() == skill["digest"]
        with zipfile.ZipFile(io.BytesIO(download.content)) as bundle:
            assert bundle.read("SKILL.md") == doc
            assert bundle.read("examples/order.txt") == b"example"
        reuploaded = await client.post("/api/skills", files={"file": ("export.zip", download.content)}, headers=HEADERS)
        assert reuploaded.json() == skill
        previous = skill


@pytest.mark.anyio
async def test_skill_update_and_rename_follow_existing_bindings(platform, tmp_path):
    client, store = platform
    files = {"file": ("订单.zip", archive([("workflow/SKILL.md", MANIFEST), ("workflow/references/orders.md", b"v1")]))}
    assert (await client.post("/api/skills", files=files, headers=HEADERS)).status_code == 401
    (await client.post("/api/auth/login", json={"username": "admin", "password": "fixture-password"}, headers=HEADERS)).raise_for_status()
    async def put(path, body):
        result = await client.put("/api/" + path, json=body, headers=HEADERS)
        result.raise_for_status()
        return result.json()
    async def post(path, body):
        result = await client.post("/api/" + path, json=body, headers=HEADERS)
        result.raise_for_status()
        return result.json()
    skill = (await client.post("/api/skills", files=files, headers=HEADERS)).json()
    assert skill["name"] == "order-workflow" and skill["version"] == "1.0"
    assert (await client.post("/api/skills", files=files, headers=HEADERS)).json() == skill
    fields = submission(store)
    async def submit(**options):
        return (await post("tickets", {"submission": str(uuid4()), "fields": fields | options}))["ticket"]
    initial = await submit()
    models = (await client.get("/api/catalog?kinds=models")).json()["models"]
    model = next(m for m in models if m["engine"] == "deepseek")
    value = {"name": "订单回归", "modelId": model["id"], "agentType": "zcode", "skillId": skill["id"]}
    agent = await post("catalog/agents", value)
    await put(f"agents/{agent['id']}/default", {})
    old = await submit()
    assert old["execution"]["agentType"] == "zcode" and old["execution"]["engine"] == "deepseek"
    assert old["execution"]["skillDigest"] == skill["digest"]
    assert (await submit(agentId=initial["agentId"]))["execution"] == initial["execution"]
    uri = f"/api/skills/{skill['id']}"
    renamed = MANIFEST.replace(b"order-workflow", b"renamed-orders").replace(b"'1.0'", b"'2.0'")
    next_files = {"file": ("workflow.zip", archive([("SKILL.md", renamed), ("references/orders.md", b"v2")]))}
    assert (await client.put(uri, files=next_files)).status_code == 403
    assert (await client.put("/api/skills/99999", files=next_files, headers=HEADERS)).status_code == 404
    update = await client.put(uri, files=next_files, headers=HEADERS)
    update.raise_for_status()
    revision = update.json()
    assert revision["id"] == skill["id"] and revision["name"] == "renamed-orders"
    listed = (await client.get("/api/skills")).json()
    assert all(s["name"] != skill["name"] for s in listed)
    conflict = MANIFEST.replace(b"order-workflow", initial["execution"]["skillName"].encode())
    assert (await client.put(uri, files={"file": ("SKILL.md", conflict)}, headers=HEADERS)).status_code == 422
    assert (await client.get("/api/skills")).json() == listed
    assert (await submit())["execution"]["skillDigest"] == revision["digest"]
    saved = (await client.get(f"/api/tickets/{old['id']}")).json()["execution"]
    assert saved == (old["execution"] | {
        "skillName": revision["name"], "skillVersion": revision["version"], "skillDigest": revision["digest"],
    })
    with closing(store.connect()) as db:
        entry = tmp_path / skill_library.stage(skill_library.resolve(db, saved), tmp_path)
    assert entry.parent.name == "renamed-orders"
    assert entry.read_bytes() == renamed and (entry.parent / "references/orders.md").read_text() == "v2"
    await put(f"catalog/agents/{agent['id']}", value | {"enabled": False})
    assert (await submit())["agentId"] == initial["agentId"]
    assert (await client.put(f"/api/agents/{agent['id']}/default", headers=HEADERS)).status_code == 409


def test_skill_migration_rebinds_duplicates_and_tracks_builtin_source(tmp_path, monkeypatch):
    source = tmp_path / "bundled.zip"
    builtin_doc = MANIFEST.replace(b"order-workflow", b"bundled-workflow")
    source.write_bytes(archive([("SKILL.md", builtin_doc)]))
    monkeypatch.setattr(skill_library, "BUILTIN", source)
    monkeypatch.delenv("CHUANGLIAN_SKILL_PATH", raising=False)
    store = Store(tmp_path / "db")
    original, = store.catalog(["agents"])["skills"]
    name = original["name"]
    latest = skill_library.prepare("SKILL.md", builtin_doc.replace(b"'1.0'", b"'2.0'"))
    with closing(store.connect()) as db:
        db.execute("DROP TABLE workflow_skill_state")
        db.execute("DROP INDEX workflow_skills_name")
        db.execute("INSERT INTO workflow_skills(id,name,version,digest,content) VALUES(10,?,?,?,?)", latest)
        db.execute("UPDATE agents SET skillId=?", (original["id"],))
    ticket = store.create(str(uuid4()), submission(store))
    assert ticket["execution"]["skillId"] == original["id"]

    store = Store(store.directory)
    active, = store.catalog(["agents"])["skills"]
    assert active["id"] == 10 and active["builtin"] and active["version"] == "2.0"
    assert store.catalog(["agents"])["agents"][0]["skillId"] == active["id"]
    assert store.all()[0]["execution"]["skillId"] == active["id"]
    with closing(store.connect()) as db:
        assert not db.execute("SELECT 1 FROM workflow_skills WHERE id=?", (original["id"],)).fetchone()

    source.write_bytes(archive([("SKILL.md", builtin_doc.replace(b"'1.0'", b"'3.0'"))]))
    store = Store(store.directory)
    active, = store.catalog(["agents"])["skills"]
    assert active["id"] == 10 and active["name"] == name and active["version"] == "3.0" and active["builtin"]
    assert store.all()[0]["execution"]["skillDigest"] == active["digest"]


@pytest.mark.parametrize("files", [
    [("workflow/notes.md", b"missing manifest")],
    [("SKILL.md", MANIFEST), ("../unrelated.txt", b"invalid")],
    [("SKILL.md", MANIFEST), ("assets", b"file"), ("assets/sample.txt", b"nested")],
])
def test_invalid_skill_package(files):
    with pytest.raises(ValueError):
        skill_library.prepare("skill.zip", archive(files))
    link = zipfile.ZipInfo("asset")
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with pytest.raises(ValueError):
        skill_library.prepare("skill.zip", archive([("SKILL.md", MANIFEST), (link, b"other")]))


@pytest.mark.anyio
@pytest.mark.parametrize(("agent_type", "provider"), [
    ("codex", "codex"), ("codex", "deepseek"), ("zcode", "deepseek"), ("zcode", "zcode"),
    ("codex", "openai"), ("zcode", "anthropic"), ("zcode", "zhipu"),
    ("codex", "custom"), ("zcode", "custom"),
])
async def test_worker_uses_the_selected_agent_model_and_files(tmp_path, monkeypatch, agent_type, provider, python_runner_fixture):
    store = Store(tmp_path / "db")
    fields = submission(store)
    cli = tmp_path / (agent_type + "-fixture.exe")
    # Capture the real CLI invocation and workspace without calling a paid model.
    cli.write_text(f"#!{sys.executable}\n" + """
import json, os, sys
from pathlib import Path
from stat import S_IMODE
args = sys.argv[1:]
if args[:2] == ["login", "status"]: sys.exit(0)
if args[:2] == ["doctor", "--json"]:
    print('{"cli":{"name":"zcode"}}')
    sys.exit(0)
if "--help" in args: sys.exit(0)
job = json.loads(Path("submission.json").read_text())
profile = job["execution"]
assert Path(job["skillPath"]).read_text().endswith("Read updated workflow.\\n")
assert profile["skillName"] == "renamed-orders"
prefix = "independent" if Path("independent-instructions.md").exists() else ("review" if job["phase"] == "review" else "zcode")
text = sys.stdin.read() if args[0] == "exec" else Path(prefix + "-instructions.md").read_text()
if "independent_review.json" in text and "coverage_contract.json" in text:
    folder = Path("projects") / ("qa-" + str(job["id"])) / "artifacts"
    audit = json.loads((folder / "coverage_audit.json").read_text())
    analysis = json.loads((folder / "requirement_analysis.json").read_text())
    checks = [dict(id=u["id"], status="covered", case_ids=["A001"], reason="fixture verified") for u in audit["units"]]
    method_reviews = [dict(rule_id=rule["id"], method=method["name"], status="confirmed", reason="fixture method verified")
                      for rule in analysis["rules"] for method in rule["methods"]]
    verdict = dict(contract_sha256=audit["contract_sha256"], cases_sha256=audit["cases_sha256"],
                   checks=checks, method_reviews=method_reviews)
    (folder / "independent_review.json").write_text(json.dumps(verdict))
    sys.exit(0)
assert "renamed-orders" in text
if profile["engine"] not in ("codex","zcode"):
    engine = profile["engine"]
    if args[0] == "exec":
        assert os.environ["QA_MODEL_ACCESS_KEY"] == "fixture-secret"
        assert 'model_provider="qa_' + engine + '"' in args
        expected = {"deepseek":"https://api.deepseek.com","openai":"https://api.openai.com/v1","custom":"https://gateway.test/v1"}[engine]
        assert 'model_providers.qa_' + engine + '.base_url="' + expected + '"' in args
    else:
        path = Path(os.environ["ZCODE_PERSONAL_PROVIDER_CONFIG_FILE"])
        if os.name != "nt":
            assert S_IMODE(path.stat().st_mode) == 0o600
        conf = json.loads(path.read_text())["config"]
        rule = conf["providerConfigRules"]["providerRules"][0]["config"]
        assert rule["access"]["apiKey"] == "fixture-secret"
        assert conf["defaultModelSelection"] == {"modelId":profile["code"],"providerId":engine}
        assert rule["api"]["type"] == ("anthropic-messages" if engine=="anthropic" else "openai-chat-completions")
        if engine == "anthropic":
            assert rule["api"]["baseUrl"] == "https://api.anthropic.com/v1"
        if engine == "custom":
            assert rule["api"]["baseUrl"] == "https://gateway.test/v1"
        assert not path.is_relative_to(Path.cwd())
        Path("provider-location.txt").write_text(str(path))
assert "fixture-secret" not in str(args) and "fixture-secret" not in json.dumps(job)
if args[0] == "exec":
    assert "-C" in args
else:
    assert "--cwd" in args and "--model" not in args and "edit" in args
if job["phase"] == "review":
    assert not Path(".qa-access.json").exists()
    if args[0] == "exec":
        assert args[args.index("-s") + 1] == "workspace-write"
        assert "sandbox_workspace_write.network_access=true" in args
    else:
        blocked = args[args.index("--disallowed-tools") + 1].split()
        assert "WebFetch" not in blocked and "Bash" in blocked
        assert "--browser-use=headless" in args and "--no-browser-state" in args
    sys.path[:0] = TEST_PATHS
    from coverage_fixture import write
    write(Path.cwd(), "qa-" + str(job["id"]))
Path(job["phase"] + "-observed").write_text(profile["agentType"])
""".replace("TEST_PATHS", repr([str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)])), encoding="utf-8")
    cli.chmod(0o700)
    monkeypatch.setenv("CHUANGLIAN_CODEX_BIN", str(cli if agent_type == "codex" else tmp_path / "absent"))
    monkeypatch.setenv("CHUANGLIAN_ZCODE_BIN", str(cli if agent_type == "zcode" else tmp_path / "absent"))
    local = tmp_path / "provider.json"
    local.write_text(json.dumps({"config":{"defaultModelSelection":{"providerId":"example","modelId":"example-model"}}}))
    monkeypatch.setenv("ZCODE_PERSONAL_PROVIDER_CONFIG_FILE", str(local))
    model = next((m for m in store.catalog(["models"])["models"] if m["engine"] == provider), None)
    if not model:
        custom = {"baseUrl":"https://gateway.test/v1", "protocol":"openai-responses" if agent_type == "codex" else "openai-chat-completions"} if provider == "custom" else {}
        model = store.save_entry("models", {"name":provider,"engine":provider,"code":"fixture-model","enabled":True,"effort":""} | custom,
                                 api_key="fixture-secret" if custom else None)
    if provider in providers.SERVICES:
        store.save_entry("models", model, model["id"], api_key="fixture-secret")
    with closing(store.connect()) as db:
        skill = skill_library.save(db, skill_library.prepare("skill.md", MANIFEST))
    agent = store.save_entry("agents", {"name": "Fixture", "modelId": model["id"], "agentType": agent_type,
                                       "skillId": skill["id"], "enabled": True, "instructions": ""})
    if agent_type == "zcode":
        other = store.create(str(uuid4()), fields)
    ticket = store.create(str(uuid4()), fields | {"agentId": agent["id"]})
    runner = Runner(store)
    await runner.check()
    route = agent_type + "/" + provider
    assert runner.info["engines"][route]["online"]
    job = store.claim([route])
    assert job[0]["id"] == ticket["id"]
    with closing(store.connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        updated = MANIFEST.replace(b"order-workflow", b"renamed-orders").replace(
            b"Read references/orders.md.", b"Read updated workflow."
        )
        replacement = skill_library.save(db, skill_library.prepare("skill.md", updated), skill_id=skill["id"])
        db.commit()
    assert job[0]["execution"]["skillDigest"] != replacement["digest"]
    from coverage_fixture import run_with_preflight_pause
    await run_with_preflight_pause(runner, job, monkeypatch, [route])
    with closing(store.connect()) as db:
        reviewed = db.execute("SELECT decision,source FROM qa_approvals WHERE ticket=?", (ticket["id"],)).fetchall()
        assert [tuple(row) for row in reviewed] == [("approved", "two-rounds")]
    roots = list((store.directory / "runs").iterdir())
    assert len(roots) == 2
    assert any((p / "review-observed").is_file() and (p / "review-observed").read_text() == agent_type for p in roots)
    run = next(p for p in roots if (p / "execution-observed").exists())
    assert (run / "execution-observed").read_text() == agent_type
    assert not (run / "provider-location.txt").exists() or not Path((run / "provider-location.txt").read_text()).exists()
    assert next(t for t in store.all() if t["id"] == ticket["id"])["status"] == "blocked"  # No execution evidence.
    if agent_type == "zcode":
        assert next(t for t in store.all() if t["id"] == other["id"])["status"] == "queued"


@pytest.mark.anyio
async def test_status_lists_only_saved_profiles_and_checks_each_models_key(platform, monkeypatch):
    client, store = platform
    monkeypatch.delenv("CHUANGLIAN_DEEPSEEK_API_KEY", raising=False)
    (await client.post("/api/auth/login", json={"username":"admin","password":"fixture-password"}, headers=HEADERS)).raise_for_status()
    runner = client._transport.app.state.runner
    runner.info["engines"] = {
        "codex/codex": {"online": True, "note": "Codex CLI 已登录"},
        "zcode/deepseek": {"online": True, "runtimeOnline": True, "note": "已配置执行环境和模型密钥"},
    }
    url = "/api/runner?profiles=true"
    profiles = (await client.get(url)).json()["profiles"]
    assert [(p["name"],p["status"]) for p in profiles] == [("自动化测试 Agent", "ready")]
    fields = submission(store)
    keyless = next(m for m in store.catalog(["models"])["models"] if m["engine"] == "deepseek")
    keyed = store.save_entry("models", {"name":"已配置模型","code":"deepseek-flash","engine":"deepseek",
                                       "enabled":True,"effort":""}, api_key="fixture-key")
    for model, name in ((keyless,"待配密钥"),(keyed,"第二执行器")):
        agent = store.save_entry("agents", {"name":name,"agentType":"zcode","modelId":model["id"],
                                           "enabled":True,"instructions":""})
        store.create(str(uuid4()),fields | {"agentId":agent["id"]})
    rows = {p["name"]:p for p in (await client.get(url)).json()["profiles"]}
    assert rows["待配密钥"]["status"] == "setup" and "API Key" in rows["待配密钥"]["reason"]
    assert rows["第二执行器"]["status"] == "ready"
    assert store.claim(["zcode/deepseek"])[0]["agentId"] == agent["id"]
    store.save_entry("agents", {"name":"第二执行器","modelId":keyed["id"],"enabled":False,"instructions":""},agent["id"])
    assert next(p for p in (await client.get(url)).json()["profiles"] if p["id"] == agent["id"])["status"] == "disabled"


@pytest.mark.anyio
async def test_local_services_reflect_login_and_config_on_worker(platform, tmp_path, monkeypatch):
    client, _ = platform
    runner = client._transport.app.state.runner
    runner.home = tmp_path / "codex-home"
    (await client.post("/api/auth/login", json={"username":"admin","password":"fixture-password"}, headers=HEADERS)).raise_for_status()
    route = "/api/runner?models=true"
    assert (await client.get(route)).json()["localServices"] is None
    monkeypatch.setenv("CHUANGLIAN_CODEX_BIN", sys.executable)
    monkeypatch.setenv("CHUANGLIAN_ZCODE_BIN", sys.executable)
    path = tmp_path / "zcode.json"
    monkeypatch.setenv("ZCODE_PERSONAL_PROVIDER_CONFIG_FILE", str(path))
    signed_in = False
    async def probe(binary, args, directory):
        if args == ["login", "status"]:
            return (0 if signed_in else 1), b"private login output"
        return 0, b'{"cli":{"name":"zcode"}}'
    monkeypatch.setattr("backend.runner.cli_probe", probe)
    monkeypatch.setattr("backend.local_agents.executable", lambda agent: None)
    for config, login, expected in [
        ({}, False, []),
        ({"config":{"defaultModelSelection":{"providerId":"test","modelId":"model"}}}, False, ["zcode"]),
        ({"config":{"defaultModelSelection":{"providerId":"test","modelId":"model"}}}, True, ["codex","zcode"]),
        ({"config":{}}, True, ["codex"]),
    ]:
        signed_in = login
        path.write_text(json.dumps(config))
        await runner.check()
        data = (await client.get(route)).json()
        assert data["localServices"] == expected and "private login output" not in str(data)
    assert "localServices" not in (await client.get("/api/runner")).json()


@pytest.mark.anyio
async def test_manual_model_entry_only_for_unimplemented_custom_model_list(platform, monkeypatch):
    client, _ = platform
    (await client.post("/api/auth/login", json={"username":"admin","password":"fixture-password"}, headers=HEADERS)).raise_for_status()
    body = {"baseUrl":"https://gateway.test/v1", "apiKey":"fixture-key"}
    route = "/api/models/custom/options"
    monkeypatch.setattr(providers.httpx, "get", lambda *args, **kwargs: httpx.Response(status, json={"data":[]}))
    for status in (404, 405, 501):
        response = await client.post(route, json=body, headers=HEADERS)
        assert response.json() == {"configured":True, "models":[], "manualEntryAllowed":True}
    for status, expected in ((200, 200), (401, 422), (403, 422), (429, 429), (503, 502)):
        response = await client.post(route, json=body, headers=HEADERS)
        assert response.status_code == expected and "manualEntryAllowed" not in response.json()
    status = 404
    response = await client.post("/api/models/openai/options", json={"apiKey":"fixture-key"}, headers=HEADERS)
    assert response.status_code == 502 and "manualEntryAllowed" not in response.json()


@pytest.mark.anyio
async def test_custom_endpoint_keys_are_scoped_to_the_saved_address(platform, monkeypatch):
    client, store = platform
    (await client.post("/api/auth/login", json={"username":"admin","password":"fixture-password"}, headers=HEADERS)).raise_for_status()
    old, new = "https://a.test/team/v1", "https://a.test/other/v1"
    model = {"name":"测试网关","engine":"custom","baseUrl":old + "/", "protocol":"openai-responses","code":"gateway-chat"}
    created = (await client.post("/api/catalog/models", json=model | {"apiKey":"old-secret"}, headers=HEADERS)).json()
    mid = created["id"]
    assert created["baseUrl"] == old and created["hasApiKey"] and "old-secret" not in str(created)
    agent = store.save_entry("agents", {"name":"网关执行器","agentType":"codex","modelId":mid,"enabled":True})
    ticket = store.create(str(uuid4()), submission(store) | {"agentId":agent["id"]})
    assert ticket["execution"]["baseUrl"] == old and ticket["execution"]["protocol"] == "openai-responses"
    called = []
    def get(url, headers, **opts):
        called.append((url, headers["Authorization"]))
        assert not opts["follow_redirects"]
        return httpx.Response(200, json={"data":[{"id":"gateway-chat"}]})
    monkeypatch.setattr(providers.httpx, "get", get)
    query = "/api/models/custom/options"
    for address in ["file:///tmp/a", "https://user:pass@a.test", "https://a.test/?key=private"]:
        assert (await client.post(query,json={"baseUrl":address,"modelId":mid},headers=HEADERS)).status_code == 422
    assert (await client.post(query, json={"baseUrl":new,"modelId":mid},headers=HEADERS)).json() == {"configured":False,"models":[]}
    assert not called
    edit = "/api/catalog/models/" + str(mid)
    assert (await client.put(edit,json=model | {"baseUrl":new},headers=HEADERS)).status_code == 409
    assert (await client.put(edit,json=model | {"protocol":"openai-chat-completions"},headers=HEADERS)).status_code == 409
    (await client.put(edit,json=model | {"baseUrl":new,"apiKey":"new-secret"},headers=HEADERS)).raise_for_status()
    for address in (new, old):
        assert (await client.post(query,json={"baseUrl":address,"modelId":mid},headers=HEADERS)).json()["models"][0]["id"] == "gateway-chat"
    assert called == [(new+"/models","Bearer new-secret"),(old+"/models","Bearer old-secret")]


@pytest.mark.anyio
async def test_delete_model_checks_enabled_agents_and_frozen_tasks(platform):
    client, store = platform
    saved = {"name":"可删除的模型","engine":"openai","code":"model","enabled":True}
    model = store.save_entry("models", saved, api_key="fixture-secret")
    mid = model["id"]
    route = "/api/catalog/models/" + str(mid)
    assert (await client.delete(route,headers=HEADERS)).status_code == 401
    (await client.post("/api/auth/login", json={"username":"admin","password":"fixture-password"}, headers=HEADERS)).raise_for_status()
    assert (await client.delete(route)).status_code == 403
    agent = store.save_entry("agents", {"name":"已启用但空闲","agentType":"codex","modelId":mid,"enabled":True})
    async def blocked(text):
        result = await client.delete(route,headers=HEADERS)
        assert result.status_code == 409 and text in result.json()["detail"]
    await blocked(agent["name"])
    ticket = store.create(str(uuid4()), submission(store) | {"agentId":agent["id"]})
    store.save_entry("agents", agent | {"enabled":False}, agent["id"])
    await blocked(f"QA-{ticket['id']:04d}")
    assert store.claim(["codex/openai"])
    await blocked(f"QA-{ticket['id']:04d}")
    with closing(store.connect()) as db:
        db.execute("UPDATE tickets SET status='passed' WHERE id=?",(ticket["id"],))
        db.execute("""INSERT INTO case_runs(ticket_id,request_key,mode,selection,definitions,created,updated,status)
                      VALUES(?,'test','design','[]','[]',1,1,'running')""",(ticket["id"],))
    await blocked(f"QA-{ticket['id']:04d}")
    with closing(store.connect()) as db:
        db.execute("UPDATE case_runs SET status='passed' WHERE ticket_id=?",(ticket["id"],))
    (await client.delete(route,headers=HEADERS)).raise_for_status()
    assert (await client.delete(route,headers=HEADERS)).status_code == 404
    assert mid not in [m["id"] for m in store.catalog(["models"])["models"]]
    assert store.model_key(mid,"openai") == ""
    replacement = store.save_entry("models",saved)["id"]
    assert replacement != mid
    store.delete_model(replacement)
    with pytest.raises(ValueError, match="已删除"):
        store.retry(ticket["id"],str(uuid4()))
    assert next(t for t in store.all() if t["id"]==ticket["id"])["execution"]["modelName"] == saved["name"]


@pytest.mark.anyio
async def test_agent_discovery_and_saved_model_verification(platform, monkeypatch):
    client, store = platform
    (await client.post("/api/auth/login", json={"username":"admin","password":"fixture-password"}, headers=HEADERS)).raise_for_status()
    runner = client._transport.app.state.runner
    runner.info["agentOptions"] = ["codex"]
    assert (await client.get("/api/runner")).json()["agentOptions"] == ["codex"]
    models = store.catalog(["models"])["models"]
    zcode = next(m for m in models if m["engine"] == "zcode")
    response = await client.post("/api/catalog/agents", json={"name":"Missing CLI","agentType":"zcode","modelId":zcode["id"]}, headers=HEADERS)
    assert response.status_code in (409, 422) and "未检测到" in response.json()["detail"]
    model = next(m for m in models if m["engine"] == "deepseek")
    monkeypatch.setenv("CHUANGLIAN_DEEPSEEK_API_KEY", "fixture")
    monkeypatch.setattr("backend.providers.list_models", lambda *a, **kwargs: [{"id": model["code"]}])
    url = f"/api/models/{model['id']}/verify"
    response = await client.post(url, headers=HEADERS)
    assert response.json()["verification"] == "模型列表已确认"
    saved = next(m for m in store.catalog(["models"])["models"] if m["id"] == model["id"])
    assert saved["verifiedAt"] == response.json()["verifiedAt"] > 0
    store.save_entry("models", model | {"code":"different"}, model["id"])
    updated = next(m for m in store.catalog(["models"])["models"] if m["id"] == model["id"])
    assert not updated["verifiedAt"] and not updated["verification"]


def test_failure_report_uses_matching_batch_and_case(tmp_path):
    from backend.casefiles import report_failures
    batch = tmp_path / "run-a"
    batch.mkdir()
    def write(name, cases, run="run-a"):
        target = batch / (name + ".json")
        target.write_text(json.dumps({"project_id":"qa-7","run_id":run,"cases":cases}))
        return target
    path = write("case_reconciliation", [{"case_id":"D2","status":"未通过"}, {"case_id":"D1","status":"已通过"}])
    write("execution_manifest", [{"case_id":"D2","title":"回查","steps":["选择商品","刷新"],"expected":"已上架"}])
    write("execution_result", [{"case_id":"D2","actual_result":"未上架","evidence":["example.log"]}])
    assert report_failures(path, 7) == [{"case_id":"D2","title":"回查","steps":"选择商品\n刷新","expected":"已上架","actual":"未上架","evidence":"example.log"}]
    write("execution_result", [], "another-run")
    with pytest.raises(ValueError, match="批次"):
        report_failures(path, 7)


def test_custom_workflow_stages_and_compatibility(tmp_path):
    from backend.requirement_qa import ExecutionBlocked
    data = MANIFEST.replace(b'metadata:', b'''run_mode: skill
stage_skills: {smoke: ui/SKILL.md}
capabilities: {session_reuse: true, partial_repair: true, api_testing: false}
browser: {driver: playwright, headless: true}
metadata:''')
    with pytest.raises(ValueError, match='stage_skills'):
        skill_library.prepare('invalid.md', data)
    package = archive([('SKILL.md', data), ('ui/SKILL.md', MANIFEST)])
    _, _, _, packed = skill_library.prepare('workflow.zip', package)
    profile = skill_library.workflow(skill_library.package_files(packed))
    assert profile['reuse'] and profile['repair'] and skill_library.page_driver(packed) == 'playwright'
    job = dict(kind='ui', skillPath='main/SKILL.md', execution=dict(skillName='main'))
    text = skill_library.stage_instructions(profile, job, 'smoke', '$main main/SKILL.md', False)
    assert 'main/ui/SKILL.md' in text and '$main' not in text
    with pytest.raises(ExecutionBlocked, match='api_testing'):
        skill_library.stage_instructions(profile, dict(job, kind='api'), 'smoke', '', False)


def test_import_skill_excel_preserves_native_json(tmp_path):
    from openpyxl import Workbook
    base = tmp_path / 'projects' / 'qa-1'
    (base / 'artifacts').mkdir(parents=True)
    book = Workbook()
    book.active.append(['用例编号', '用例标题', '操作步骤', '预期结果'])
    book.active.append(['A1', '保存', '输入\n提交', '成功'])
    book.save(base / 'artifacts' / 'test_cases.xlsx')
    skill_library.import_design(tmp_path, 'qa-1')
    path = base / 'cases' / 'test_cases.json'
    assert json.loads(path.read_text('utf8'))['cases'][0]['操作步骤'] == ['输入', '提交']
    path.write_text('[]')
    skill_library.import_design(tmp_path, 'qa-1')
    assert path.read_text() == '[]'
