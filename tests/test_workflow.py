import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx
import pytest

from backend.app import create_app
from backend.execution_reports import verified_batches
from backend.runner import Runner
from backend.store import Store


@pytest.fixture(autouse=True)
def isolated_initial_password(monkeypatch):
    monkeypatch.delenv("CHUANGLIAN_ADMIN_PASSWORD", raising=False)


def add_project(store):
    return store.save_entry(
        "projects", {"name": "演示项目", "enabled": True, "description": ""}
    )


async def sign_in(client, store):
    password = (store.directory / "admin-initial-password").read_text().strip()
    assert password == "123456"
    response = await client.post(
        "/api/auth/login",
        headers={"X-QA-Client": "workspace"},
        json={"username": "admin", "password": password},
    )
    assert response.status_code == 200


def fields(**extra):
    return (
        dict(
            title="平台功能自检",
            project="演示项目",
            version="v0.1",
            target="http://127.0.0.1:5186/",
            owner="本地自检",
            scope="只读检查工作台",
            suite="smoke",
            kind="api",
            requirements="",
            apiDocUrl="https://example.test/docs",
            apiAuth={"type": "none"},
        )
        | extra
    )


@pytest.mark.parametrize(("interface_status", "valid_ui_evidence", "accepted"), [
    ("阻塞", True, True), ("待执行", True, True), ("已通过", True, False),
    ("未通过", True, False), ("阻塞", False, False),
])
def test_mixed_report_requires_junit_only_for_claimed_test_results(tmp_path, interface_status, valid_ui_evidence, accepted):
    project, run = "qa-2", "regression-fixture"
    folder = tmp_path / "reports" / project / run
    folder.mkdir(parents=True)
    base = {"project_id": project, "run_id": run, "suite": "regression"}
    cases = [{"case_id": "UI", "executor": "codex-computer-use"}, {"case_id": "API", "executor": "pytest"}]
    ui = {"case_id": "UI", "status": "已通过", "actual_result": "核对结果", "expected_result": "可回查",
          "evidence": ["ui.txt"]}
    if valid_ui_evidence:
        (folder / "ui.txt").write_text("记录回查成功")
    api = {"case_id": "API", "status": interface_status, "reason": "缺少接口环境配置"}
    outcomes = [ui, api]
    counts = {"total": 2, "passed": 1, "failed": 0, "blocked": 0, "pending": 0}
    counts[{"已通过": "passed", "未通过": "failed", "阻塞": "blocked", "待执行": "pending"}[interface_status]] += 1
    for name, doc in {
        "execution_manifest": base | {"executor": "mixed", "cases": cases},
        "execution_result": base | {"cases": outcomes},
        "case_reconciliation": base | {"counts": counts, "cases": outcomes},
        "summary": base,
    }.items():
        (folder / f"{name}.json").write_text(json.dumps(doc), encoding="utf-8")
    reports = verified_batches(tmp_path, project)
    assert bool(reports) == accepted
    if accepted:
        assert reports[0]["counts"] == counts


@pytest.mark.parametrize("lan_host", [None, "192.0.2.15"])
def test_http_and_persistence(tmp_path, lan_host):
    async def verify():
        app = create_app(tmp_path, start_runner=False, lan_host=lan_host)
        base_url = f"http://{lan_host or '127.0.0.1'}:5186"
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=base_url
            ) as c,
        ):
            foreign = await c.get("/api/auth/session", headers={"Host": "other.test"})
            assert foreign.status_code == 400
            lan = await c.get("http://192.0.2.15:5186/api/auth/session")
            assert lan.status_code == (200 if lan_host else 400)
            key, headers = str(uuid4()), {"X-QA-Client": "workspace", "origin": base_url}
            body = {"submission": key, "fields": fields()}
            await sign_in(c, app.state.store)
            from coverage_fixture import product_scope
            project = add_project(app.state.store)
            body["fields"].update(product_scope(app.state.store, project, body["fields"]["target"]))
            assert (await c.post("/api/tickets", json=body)).status_code == 403
            assert (
                await c.post(
                    "/api/tickets",
                    headers=headers | {"origin": "https://other.invalid"},
                    json=body,
                )
            ).status_code == 403
            assert (
                await c.post(
                    "/api/tickets",
                    headers=headers,
                    json=body | {"fields": fields(target="bad address")},
                )
            ).status_code == 422
            one = (await c.post("/api/tickets", headers=headers, json=body)).json()[
                "ticket"
            ]
            assert one["status"] == "queued"
            assert (await c.post("/api/tickets", headers=headers, json=body)).json()[
                "ticket"
            ]["id"] == one["id"]
            assert (
                await c.post(
                    "/api/tickets",
                    headers=headers,
                    json=body | {"fields": fields(title="已变更")},
                )
            ).status_code == 409
            detail = (await c.get(f"/api/tickets/{one['id']}")).json()
            assert detail.pop("dispatch")["phase"] == "需求及用例评审"
            assert detail == one
            assert (await c.get("/api/tickets")).json()["total"] == 1
            assert (await c.get("/api/files/1/html")).status_code == 404
        assert Store(tmp_path).all()[0]["title"] == "平台功能自检"

    asyncio.run(verify())


def test_claims_are_serial_and_stale_jobs_do_not_repeat(tmp_path, monkeypatch):
    monkeypatch.setenv("CHUANGLIAN_MAX_PARALLEL", "1")
    s = Store(tmp_path)
    add_project(s)
    for _ in range(3):
        s.create(str(uuid4()), fields())
    with ThreadPoolExecutor(4) as pool:
        claimed = list(pool.map(lambda _: s.claim(), range(4)))
    assert sum(v is not None for v in claimed) == 1
    job, token = next(v for v in claimed if v)
    with s.connect() as db:
        db.execute("UPDATE tickets SET heartbeat=0 WHERE id=?", (job["id"],))
    following, _ = s.claim()
    assert following["id"] != job["id"] and not s.finish(
        job["id"], token, "passed", {"note": "迟到的结果", "files": []}, {}
    )
    assert next(j for j in s.all() if j["id"] == job["id"])["status"] == "blocked"


@pytest.mark.parametrize(
    "mode,suite,expected",
    [
        ("pass", "smoke", "passed"),
        ("fail", "smoke", "failed"),
        ("empty", "smoke", "blocked"),
        ("blocked", "smoke", "blocked"),
        ("pending", "smoke", "blocked"),
        ("partial", "smoke", "blocked"),
        ("smoke-only", "regression", "blocked"),
        ("fail", "regression", "failed"),
        ("pass", "regression", "passed"),
    ],
)
def test_runner_report_contract(tmp_path, monkeypatch, mode, suite, expected):
    # A deterministic stand-in exercises CLI invocation and the native Skill artifact contract.
    fake = tmp_path / "codex-fixture"
    fake.write_text("""#!/usr/bin/env python3
import sys,json,zipfile
from pathlib import Path
p=Path.cwd(); data=json.loads((p/'submission.json').read_text()); mode=data['scope']
assert 'exec' in sys.argv and '$a-e2e-test-workflow' in sys.stdin.read()
if mode=='empty': sys.exit(0)
pid='qa-'+str(data['id'])
sys.path.insert(0,'__REPO__')
sys.path.insert(0,'__TESTS__')
from coverage_fixture import write
write(p,pid)
if data.get('phase') == 'review': sys.exit(0)
for suite in (['smoke','regression'] if data['suite']=='regression' and mode=='pass' else ['smoke']):
 rid='run-'+suite; batch=p/'reports'/pid/rid;batch.mkdir(parents=True)
 status={'fail':'未通过','blocked':'阻塞','pending':'待执行'}.get(mode,'已通过')
 rows=[{'case_id':'A001','status':status}]
 counts=dict(total=1,passed=int(status=='已通过'),failed=int(status=='未通过'),blocked=int(status=='阻塞'),pending=int(status=='待执行'))
 base=dict(project_id=pid,run_id=rid,suite=suite)
 man=dict(**base,cases=[{'case_id':'A001'}],executor='pytest',parent_run_id='run-smoke' if suite=='regression' else None)
 for name,doc in [('execution_manifest',man),('execution_result',dict(cases=rows)),('summary',base),('case_reconciliation',dict(cases=rows,counts=counts))]:
  (batch/(name+'.json')).write_text(json.dumps(doc))
 (batch/'report.html').write_text(f'<h1>Fixture QA report: {suite}</h1>')
 (batch/'junit.xml').write_text('<testsuite tests="1"/>')
 if mode!='partial':
  x=p/'projects'/pid/'artifacts';x.mkdir(parents=True,exist_ok=True)
  with zipfile.ZipFile(x/'test_cases.xlsx','w') as z:z.writestr('stub','fixture')
""".replace("__REPO__", str(__import__("pathlib").Path(__file__).resolve().parents[1])).replace("__TESTS__", str(__import__("pathlib").Path(__file__).resolve().parent)))
    fake.chmod(0o700)
    monkeypatch.setenv("CHUANGLIAN_CODEX_BIN", str(fake))

    async def verify():
        app = create_app(tmp_path, start_runner=False)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as c,
        ):
            s = app.state.store
            await sign_in(c, s)
            add_project(s)
            job = s.create(str(uuid4()), fields(scope=mode, suite=suite))
            r = Runner(s)
            await r.execute(*s.claim())
            row = (await c.get(f"/api/tickets/{job['id']}")).json()
            assert row["id"] == job["id"] and row["status"] == expected
            listed = (await c.get("/api/tickets")).json()["items"][0]
            assert listed["suite"] == suite
            if mode == "fail" and suite == "regression":
                assert listed["resultSuite"] == "smoke"
            report_url = f"/api/tickets/{job['id']}/reports"
            reports = (await c.get(report_url)).json()
            if mode == "empty":
                assert not row["result"]["files"]
                assert reports == []
            elif mode in ("blocked", "pending"):
                assert "html" not in row["result"]["files"]
                assert reports[0]["files"] == []
                assert (await c.get(f"{report_url}/t1/report.html")).status_code == 404
                assert (await c.get(f"/api/files/{job['id']}/html")).status_code == 404
            else:
                assert reports[0]["ref"] == "t1"
                previews = {}
                for report in reports:
                    file = await c.get(f"{report_url}/{report['ref']}/report.html")
                    assert file.headers["content-disposition"].startswith("inline")
                    assert "frame-ancestors 'self'" in file.headers["content-security-policy"]
                    previews[report["runId"]] = file.text
                if suite == "regression" and mode == "pass":
                    assert set(previews) == {"run-smoke", "run-regression"}
                    assert "Fixture QA report: smoke" in previews["run-smoke"]
                    assert "Fixture QA report: regression" in previews["run-regression"]
                    smoke = await c.get(f"/api/tickets/{job['id']}/report-cases/r1:run-smoke")
                    assert smoke.json()["cases"][0]["outcome"]["case_id"] == "A001"
                else:
                    assert list(previews) == ["run-smoke"]
                html = await c.get(f"/api/files/{job['id']}/html")
                assert (
                    "Fixture QA report" in html.text
                    and "sandbox" in html.headers["content-security-policy"]
                )
                artifact = await c.get(f"/api/files/{job['id']}/json?download=true")
                assert (
                    artifact.json()["counts"]["total"] == 1
                    and "attachment" in artifact.headers["content-disposition"]
                )

    asyncio.run(verify())
