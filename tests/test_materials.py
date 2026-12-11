import json
from contextlib import closing
from uuid import uuid4

import pytest
from bson import ObjectId

from backend import connections
from backend.connections import Lookup, read_database
from backend.materials import FILE_LIMIT
from backend.runner import Runner
from backend.store import Store

HEADERS = {"X-QA-Client": "workspace"}


@pytest.fixture
async def team(platform):
    client, store = platform
    login = await client.post(
        "/api/auth/login",
        headers=HEADERS,
        json={"username": "admin", "password": "fixture-password"},
    )
    login.raise_for_status()
    project = (
        await client.post(
            "/api/catalog/projects", headers=HEADERS, json={"name": "资料联调"}
        )
    ).json()
    fields = {
        "project": project["name"],
        "projectId": project["id"],
        "title": "课程状态核对",
        "version": "v1",
        "owner": "验证员",
        "target": "https://example.test/",
        "scope": "核对一条测试记录",
        "kind": "api",
        "suite": "smoke",
        "gitRepo": "git@git.example.test:group/courses.git",
        "prototypeUrl": "https://example.test/prototype",
        "apiAuth": {
            "type": "header",
            "header": "X-Testing-Token",
            "secret": "test-token-628",
        },
    }
    from coverage_fixture import product_scope
    fields.update(product_scope(store, project, fields["target"]))
    return client, store, fields


async def submit(client, fields, files=(), key=None):
    body = {"submission": key or str(uuid4()), "fields": fields}
    if files:
        return await client.post(
            "/api/tickets",
            headers=HEADERS,
            data={"submission": json.dumps(body)},
            files=files,
        )
    return await client.post("/api/tickets", headers=HEADERS, json=body)


@pytest.mark.anyio
async def test_materials_roundtrip_replay_copy_and_history(team):
    c, s, f = team
    f = f | {"gitRef": "release/v1"}
    files = [
        ("requirement", ("课程需求.md", b"# with prototype")),
        ("api", ("openapi.json", b'{"openapi":"3.1.0"}')),
    ]
    key = str(uuid4())
    response = await submit(c, f, files, key)
    assert response.status_code == 201
    ticket = response.json()["ticket"]
    assert (
        ticket["gitRepo"] == f["gitRepo"]
        and ticket["gitRef"] == "release/v1"
        and ticket["prototypeUrl"] == f["prototypeUrl"]
    )
    assert ticket["apiAuth"] == {"type": "header", "header": "X-Testing-Token"}
    assert (await submit(c, f, files, key)).json()["ticket"] == ticket
    assert (
        await submit(c, f, files[:1] + [("api", ("openapi.json", b"changed"))], key)
    ).status_code == 409
    assert (
        await submit(c, f | {"apiAuth": {"type": "none"}}, files, key)
    ).status_code == 409
    attachments = ticket["attachments"]
    for doc, (_, (_, content)) in zip(attachments, files):
        url = f"/api/tickets/{ticket['id']}/attachments/{doc['id']}"
        result = await c.get(url)
        assert (
            result.content == content
            and "attachment;" in result.headers["content-disposition"]
        )
        assert (
            await c.get(url.replace("/tickets/1/", "/tickets/999/"))
        ).status_code == 404
    ids = [doc["id"] for doc in attachments]
    copied = (await submit(c, f | {"attachmentIds": ids})).json()["ticket"]
    assert copied["attachments"] == attachments
    p = (
        await c.post(
            "/api/catalog/projects", headers=HEADERS, json={"name": "另一个项目"}
        )
    ).json()
    assert (
        await submit(c, f | {"projectId": p["id"], "attachmentIds": ids})
    ).status_code == 409
    assert f["apiAuth"]["secret"] not in (await c.get("/api/workspace?legacy=true")).text
    with closing(s.connect()) as db:
        assert db.execute("SELECT count(*) FROM materials").fetchone()[0] == 2
        assert (
            f["apiAuth"]["secret"]
            not in db.execute("SELECT payload FROM tickets LIMIT 1").fetchone()[0]
        )
    restarted = Store(s.directory)
    assert (
        restarted.job_access(ticket["id"])["auth"]["secret"] == f["apiAuth"]["secret"]
    )
    await c.post("/api/auth/logout", headers=HEADERS)
    assert (
        await c.get(f"/api/tickets/{ticket['id']}/attachments/{ids[0]}")
    ).status_code == 401


@pytest.mark.anyio
async def test_conditional_validation_and_atomic_uploads(team):
    c, s, f = team
    with_docs = f | {
        "apiDocUrl": "https://example.test/swagger",
        "apiAuth": {"type": "none"},
    }
    assert (await submit(c, f)).status_code == 409
    assert (await submit(c, with_docs | {"kind": "mixed"})).status_code == 422
    for kind in ("api", "stress"):
        plan = {"concurrency": 3, "requests": 15} if kind == "stress" else None
        payload = with_docs | {"kind": kind, "stress": plan}
        assert (await submit(c, payload | {"apiAuth": None})).status_code == 409
        response = await submit(c, payload)
        assert response.status_code == 201
        assert response.json()["ticket"].get("stress") == plan
    for plan in (None, {"concurrency": 0, "requests": 15}, {"concurrency": 4, "requests": 2},
                 {"concurrency": 2, "requests": 10001}, {"concurrency": 2.5, "requests": 10}):
        assert (await submit(c, with_docs | {"kind":"stress", "stress":plan})).status_code == 422
    ui = f | {"kind": "ui", "gitRepo": "", "apiAuth": None, "prototypeUrl": ""}
    result = (await submit(c, ui, [("requirement", ("需求.md", b"file only"))])).json()[
        "ticket"
    ]
    assert (
        result["apiAuth"] is None
        and not result.get("apiDocUrl")
        and len(result["attachments"]) == 1
    )
    assert (await submit(c, ui, [("api", ("wrong.txt", b"api"))])).status_code == 409
    assert (
        await submit(
            c, with_docs | {"gitRepo": "https://user:secret@example.test/r.git"}
        )
    ).status_code == 422
    assert (
        await submit(c, with_docs | {"apiAuth": {"type": "bearer", "secret": ""}})
    ).status_code == 422
    assert (
        await submit(c, ui, [("requirement", ("empty.txt", b""))])
    ).status_code == 422
    assert (
        await submit(
            c, ui, [("requirement", ("oversize.pdf", b"x" * (FILE_LIMIT + 1)))]
        )
    ).status_code == 413
    with closing(s.connect()) as db:
        assert db.execute("SELECT count(*) FROM materials").fetchone()[0] == 1


@pytest.mark.anyio
async def test_multiple_project_databases_secret_retention_and_snapshot(
    team, monkeypatch
):
    c, s, f = team
    url = f"/api/projects/{f['projectId']}/databases"
    mysql = dict(
        name="主库",
        engine="mysql",
        host="mysql.test",
        port=3306,
        database="school",
        username="reader",
        password="mysql-fixture-password",
    )
    mongo = dict(
        name="日志库",
        engine="mongo",
        host="mongo.test",
        port=27017,
        database="logs",
        username="audit",
        password="mongo-fixture-password",
        authSource="authdb",
    )
    first = (await c.post(url, headers=HEADERS, json=mysql)).json()
    second = (await c.post(url, headers=HEADERS, json=mongo)).json()
    assert first["hasPassword"] and second["engine"] == "mongo"
    assert (await c.post(url, headers=HEADERS, json=mysql)).status_code == 409
    other = (
        await c.post(
            "/api/catalog/projects", headers=HEADERS, json={"name": "隔离项目"}
        )
    ).json()
    assert (
        await c.put(
            f"/api/projects/{other['id']}/databases/{first['id']}",
            headers=HEADERS,
            json=mysql,
        )
    ).status_code == 404
    key = str(uuid4())
    fields = f | {"apiDocUrl": "https://example.test/docs"}
    before = (await submit(c, fields, key=key)).json()["ticket"]
    assert [d["name"] for d in before["databases"]] == ["主库", "日志库"]
    observed = []
    monkeypatch.setattr(
        connections, "read_database", lambda cfg, q: observed.append(cfg)
    )
    edit = {k: v for k, v in mysql.items() if k != "password"}
    assert (
        await c.post(
            url + "/test", params={"entry_id": first["id"]}, headers=HEADERS, json=edit
        )
    ).status_code == 200
    assert observed[0]["password"] == mysql["password"]
    assert (
        await c.post(
            url + "/test",
            params={"entry_id": first["id"]},
            headers=HEADERS,
            json=edit | {"host": "changed.test"},
        )
    ).status_code == 409
    assert len(observed) == 1
    assert (
        await c.put(
            url + "/" + str(first["id"]),
            headers=HEADERS,
            json=edit | {"enabled": False},
        )
    ).status_code == 200
    assert (
        await c.put(
            url + "/" + str(second["id"]),
            headers=HEADERS,
            json=mongo | {"password": "new-secret"},
        )
    ).status_code == 200
    assert (await submit(c, fields, key=key)).json()["ticket"] == before
    after = (await submit(c, fields)).json()["ticket"]
    assert [d["name"] for d in after["databases"]] == ["日志库"]
    assert [d["password"] for d in s.job_access(before["id"])["databases"]] == [
        mysql["password"],
        mongo["password"],
    ]
    assert s.job_access(after["id"])["databases"][0]["password"] == "new-secret"
    public = (await c.get("/api/workspace?legacy=true")).text
    for secret in (
        mysql["password"],
        mongo["password"],
        "new-secret",
        f["apiAuth"]["secret"],
    ):
        assert secret not in public
        assert all(
            secret.encode() not in path.read_bytes()
            for path in s.directory.glob("platform.sqlite3*")
        )


@pytest.mark.anyio
async def test_runner_reads_input_files_and_uses_job_bound_helpers(team, monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    c, s, f = team
    received = []

    class Target(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append((self.path, self.headers.get("X-Testing-Token")))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"id":17}')

        def log_message(self, *args):
            pass

    api = ThreadingHTTPServer(("127.0.0.1", 0), Target)
    thread = Thread(
        target=api.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    env = s.catalog(["environments"])["environments"][0]
    s.save_entry("environments", env | {"entry": f"http://127.0.0.1:{api.server_port}"}, env["id"])
    db_config = {
        "name": "课程库",
        "engine": "mysql",
        "host": "local.test",
        "port": 3306,
        "database": "school",
        "username": "ro",
        "password": "private-db-sample",
    }
    (
        await c.post(
            f"/api/projects/{f['projectId']}/databases", headers=HEADERS, json=db_config
        )
    ).raise_for_status()
    (
        await submit(
            c,
            f | {"target": f"http://127.0.0.1:{api.server_port}"},
            [("api", ("spec.json", b'{"sample":17}'))],
        )
    ).raise_for_status()

    def checked_lookup(config, q):
        assert config["password"] == "private-db-sample" and q.where == {"id": 17}
        return [{"id": 17}]

    monkeypatch.setattr("backend.run_access.read_database", checked_lookup)
    fake = s.directory / "codex-fixture"
    fake.write_text("""#!/usr/bin/env python3
import json,sys
from pathlib import Path
sys.path.insert(0,str(Path.cwd()))
from qa_runtime import api_request,lookup
job=json.loads(Path("submission.json").read_text())
assert json.loads(Path(job['attachments'][0]['path']).read_text())['sample']==17
assert 'qa_runtime.lookup' in sys.stdin.read()
response=api_request('GET','/courses/17')
assert response['status']==200 and json.loads(response['text'])=={'id':17}
assert lookup('课程库','courses',{'id':17},['id'])==[{'id':17}]
try: api_request('GET','https://elsewhere.invalid/')
except RuntimeError: pass
else: raise AssertionError('Scope error')
Path('ticket-note.txt').write_text('附件、鉴权接口和数据回查均已验证')
""")
    from coverage_fixture import support_review_phase
    support_review_phase(fake, replacement_excerpt='"sample":17')
    fake.chmod(0o700)
    monkeypatch.setenv("CHUANGLIAN_CODEX_BIN", str(fake))
    try:
        from coverage_fixture import run_with_preflight_pause
        await run_with_preflight_pause(Runner(s), s.claim(), monkeypatch)
    finally:
        api.shutdown()
        api.server_close()
        thread.join()
    assert received == [("/courses/17", f["apiAuth"]["secret"])]
    assert s.all()[0]["result"]["note"] .startswith("附件、鉴权接口和数据回查均已验证")
    root = next(p for p in (s.directory / "runs").iterdir() if (p / "codex-events.jsonl").exists())
    assert not (root / ".qa-access.json").exists()
    for p in (
        root / "submission.json",
        root / "codex-events.jsonl",
        root / "codex-stderr.log",
    ):
        assert (
            f["apiAuth"]["secret"] not in p.read_text()
            and db_config["password"] not in p.read_text()
        )


def test_filtered_mysql_and_mongo_reads(monkeypatch):
    calls = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, *args):
            calls.append(args)

        def fetchall(self):
            return [{"id": "record"}]

    class MySQL:
        def cursor(self):
            return Cursor()

        def close(self):
            pass

    monkeypatch.setattr(connections.pymysql, "connect", lambda **kw: MySQL())
    cfg = dict(
        engine="mysql",
        host="localhost",
        port=3306,
        username="reader",
        password="pw",
        database="school",
        tls=False,
        authSource="admin",
    )
    query = Lookup(
        connection="业务",
        table="courses",
        where={"id": "record"},
        columns=["id"],
        limit=2,
    )
    assert read_database(cfg, query) == [{"id": "record"}]
    assert calls[0] == ("START TRANSACTION READ ONLY",)
    assert calls[1][1] == ("record", 2) and "record" not in calls[1][0]
    oid = ObjectId()

    class Mongo:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def __getitem__(self, key):
            calls.append(key)
            return self

        def find(self, where, projection):
            calls.append((where, projection))
            return self

        def limit(self, n):
            return self

        def max_time_ms(self, n):
            return [{"_id": oid}]

    monkeypatch.setattr(connections.pymongo, "MongoClient", lambda **kw: Mongo())
    mq = Lookup(
        connection="业务",
        table="courses",
        where={"_id": {"$oid": str(oid)}},
        columns=["_id"],
    )
    assert read_database(cfg | {"engine": "mongo"}, mq) == [{"_id": {"$oid": str(oid)}}]
    assert ({"_id": oid}, {"_id": 1}) in calls
    with pytest.raises(ValueError):
        Lookup(connection="业务", table="courses", where={}, columns=["id"])
    with pytest.raises(ValueError):
        read_database(
            cfg | {"engine": "mongo"},
            mq.model_copy(update={"where": {"_id": {"$oid": "invalid"}}}),
        )
