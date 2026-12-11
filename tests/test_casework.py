from coverage_fixture import record_resolved_review, support_review_phase
import io
import json
import os
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import uuid4

import pytest
from openpyxl import Workbook, load_workbook

from backend import accounts, casefiles, casework
from backend.runner import Runner
from backend.store import Store, now

HEADERS = {"X-QA-Client": "workspace"}


def fields(project):
    return {
        "projectId": project["id"],
        "project": project["name"],
        "title": "资料核对",
        "version": "v1",
        "owner": "QA",
        "target": "http://example.test/",
        "kind": "ui",
        "suite": "smoke",
        "scope": "核对课程列表和详情",
    }


async def login(client):
    (
        await client.post(
            "/api/auth/login",
            headers=HEADERS,
            json={"username": "admin", "password": "fixture-password"},
        )
    ).raise_for_status()


def workbook(rows):
    wb = Workbook()
    for r in rows:
        wb.active.append(r)
    blob = io.BytesIO()
    wb.save(blob)
    wb.close()
    return blob.getvalue()


@pytest.mark.anyio
async def test_manual_excel_csv_and_secret_scope(platform, monkeypatch):
    client, store = platform
    await login(client)
    project = store.save_entry(
        "projects", {"name": "资料测试", "enabled": True, "description": ""}
    )
    base = fields(project)
    roles = [
        {
            "username": "teacher",
            "password": "local-sample-pass",
            "role": "教师",
            "organization": "一校",
        }
    ]
    body = {"submission": str(uuid4()), "fields": base | {"testLogins": roles}}
    file = workbook(
        [
            ["所属组织", "测试密码", "测试账号", "角色"],
            ["二校", "00 sheet-pass", "00107", "学员"],
        ]
    )
    files = {"accountSheet": ("accounts.xlsx", file)}
    url = "/api/tickets"
    preview = await client.post(
        "/api/test-accounts/preview",
        headers=HEADERS,
        data={"submission": '{"fields":{}}'},
        files=files,
    )
    assert preview.json()["accounts"] == [
        {"username": "00107", "role": "学员", "organization": "二校"}
    ]
    # Verify an exact replay of a pre-environment submission and its legacy edit path.
    from backend.app import Submission
    from backend.accounts import parse
    legacy = Submission.model_validate(body).fields.model_dump(mode="json", exclude_none=True)
    legacy["testLogins"] += parse("accounts.xlsx", file)
    store.create(body["submission"], legacy)
    for _ in range(2):
        response = await client.post(
            url, headers=HEADERS, data={"submission": json.dumps(body)}, files=files
        )
        response.raise_for_status()
    t = response.json()["ticket"]
    tid = t["id"]
    assert t["testLoginCount"] == 2 and t["attachments"] == [] and len(store.all()) == 1
    assert "password" not in response.text and "teacher" not in response.text
    template = await client.get("/api/test-accounts/template")
    wb = load_workbook(io.BytesIO(template.content))
    assert wb.active["A1"].value == "测试账号" and wb.active["B2"].number_format == "@"
    wb.close()
    csv_data = (
        "测试账号,测试密码,角色,所属组织\nteacher,rotated-qa-password,课程管理员,一校\n"
    )
    update = f"{url}/{tid}/test-accounts"
    before = store.job_access(tid)["testLogins"]
    bad = await client.put(
        update,
        headers=HEADERS,
        files={"accountSheet": ("bad.csv", "账号,密码\nxx,\n".encode())},
        data={"submission": '{"fields":{}}'},
    )
    assert bad.status_code == 422 and store.job_access(tid)["testLogins"] == before
    updated = await client.put(
        update,
        headers=HEADERS,
        data={"submission": '{"fields":{}}'},
        files={"accountSheet": ("accounts.csv", csv_data.encode("utf-8-sig"))},
    )
    assert updated.json()["testLoginCount"] == 2
    assert (
        await client.put(
            update, headers=HEADERS, json={"fields": {"testLogins": roles * 2}}
        )
    ).status_code == 422
    assert (await client.get(f"/api/tickets/{tid}")).json()[
        "testLoginCount"
    ] == 2
    assert all(
        b"sheet-pass" not in p.read_bytes()
        and b"rotated-qa-password" not in p.read_bytes()
        for p in store.directory.glob("platform.sqlite3*")
    )
    fake = store.directory / "fixture-codex"
    fake.write_text("""#!/usr/bin/env python3
from pathlib import Path
import sys,json
sys.path.insert(0,str(Path.cwd()))
from qa_runtime import test_login
job=json.loads(Path("submission.json").read_text())
assert len(job["testAccounts"])==2 and "rotated-qa-password" not in str(job)
assert test_login(job["target"],2)["password"]=="00 sheet-pass"
for page,n in [("http://different.test/",1),(job["target"],3)]:
    try: test_login(page,n)
    except RuntimeError: pass
    else: raise AssertionError("out of scope")
secret=test_login(job["target"],1)["password"]
print(secret)
Path("ticket-note.txt").write_text("凭据读取成功 "+secret)
""")
    support_review_phase(fake)
    fake.chmod(0o700)
    monkeypatch.setenv("CHUANGLIAN_CODEX_BIN", str(fake))
    await Runner(store).execute(*store.claim())
    assert store.all()[0]["result"]["note"] .startswith("凭据读取成功 [隐藏]")
    root = next((store.directory / "runs").iterdir())
    assert b"rotated-qa-password" not in (root / "codex-events.jsonl").read_bytes()
    assert (root / "ticket-note.txt").read_text() .startswith("凭据读取成功 [隐藏]")
    assert not (root / ".qa-access.json").exists()


def case_fixture_binary(path):
    path.write_text("""#!/usr/bin/env python3
import sys,json
from pathlib import Path
root=Path.cwd()
job=json.loads((root/"submission.json").read_text())
project="qa-"+str(job["id"]); task=job.get("caseTask",{})
p=root/"projects"/project
p.joinpath("cases").mkdir(parents=True, exist_ok=True)
p.joinpath("artifacts").mkdir(exist_ok=True)
msg=sys.stdin.read()
if task.get("mode")=="execute":
    ids=task["caseIds"]; selected=json.loads((root/"selected-cases.json").read_text())
    assert ids==[c["用例编号"] for c in selected] and "只执行" in msg
    batch=next((root/"reports"/project).iterdir())
    manifest=json.loads((batch/"execution_manifest.json").read_text())
    rows=[]
    for i in ids:
        evidence=i+".txt"; (batch/evidence).write_text("fixture observed")
        rows.append(dict(case_id=i,status="未通过" if i=="C2" else "已通过",actual_result="实测",expected_result="预期",evidence=[evidence]))
    if (root.parents[1]/"mismatch").exists(): rows[0]["case_id"]="unselected"
    (batch/"execution_result.json").write_text(json.dumps(dict(project_id=project,run_id=manifest["run_id"],cases=rows)))
    if "C2" in ids:
        bug={"缺陷编号":"B1","标题":"列表条数不匹配","用例编号":"C2","复现步骤":["1. 用测试教师登录课程页","2. 打开列表并核对记录数"],"预期结果":"2 门","实际结果":"1 门","状态":"待确认"}
        (p/"artifacts/defects.json").write_text(json.dumps({"bugs":[bug]}))
elif task.get("mode")=="design":
    assert "只生成用例" in msg
    assert "prototypeUrl" in msg and "图片链接" in msg
    assert "sandbox_workspace_write.network_access=true" in sys.argv
    assert sys.argv[sys.argv.index("-s")+1] == "workspace-write"
    assert not (root/".qa-access.json").exists() and not (root/"qa-pytest").exists()
    rows=[{"用例编号":"C"+str(i),"用例标题":t,"测试模块":"课程","优先级":"高","前置条件":["教师登录"],"操作步骤":["打开课程页并核对列表"],"预期结果":["列表符合预期"],"用例状态":"待执行","备注":note}
          for i,t,note in [(1,"核心课程","【冒烟】核心路径"),(2,"课程数量",""),(3,"手动核对","手动执行")]]
    (p/"cases/test_cases.json").write_text(json.dumps({"project_id":project,"cases":rows}))
    sys.path.insert(0,'__REPO__');sys.path.insert(0,'__TESTS__')
    from coverage_fixture import write
    write(root,project,rows)
else:
    (root/"ticket-note.txt").write_text("初次提测缺少前置条件")
""".replace("__REPO__", str(__import__("pathlib").Path(__file__).resolve().parents[1])).replace("__TESTS__", str(__import__("pathlib").Path(__file__).resolve().parent)))
    path.chmod(0o700)


@pytest.mark.anyio
async def test_design_scoped_execution_reports_and_original_retry(
    platform, monkeypatch
):
    client, store = platform
    project = store.save_entry(
        "projects", {"name": "用例联调", "enabled": True, "description": ""}
    )
    t = store.create(str(uuid4()), fields(project))
    tid = t["id"]
    root = f"/api/tickets/{tid}"
    assert (await client.get(root + "/casework")).status_code == 401
    await login(client)
    fake = store.directory / "fixture-cli"
    case_fixture_binary(fake)
    monkeypatch.setenv("CHUANGLIAN_CODEX_BIN", str(fake))
    runner = Runner(store)
    await runner.execute(*store.claim())

    def start(mode, ids, key=None):
        return client.post(
            root + "/case-runs",
            headers=HEADERS,
            json={"requestId": key or str(uuid4()), "mode": mode, "caseIds": ids},
        )

    async def book():
        return (await client.get(root + "/casework")).json()

    assert not (await book())["cases"]
    (await start("design", [])).raise_for_status()
    await runner.execute(*store.claim())
    generated = await book()
    assert [c["id"] for c in generated["cases"] if c["smoke"]] == ["C1"] and len(
        generated["cases"]
    ) == 3
    assert (
        generated["runs"][0]["status"] == "passed"
        and store.all()[0]["status"] == "blocked"
    )
    assert (await start("execute", ["C3"])).status_code == 409
    assert (await start("execute", ["stranger"])).status_code == 409
    assert (await start("execute", ["C1", "C1"])).status_code == 409
    token = str(uuid4())
    first = (await start("execute", ["C1"], token)).json()
    assert (await start("execute", ["C1"], token)).json()["id"] == first["id"]
    assert (await start("execute", ["C1"])).status_code == 409
    job = store.claim()
    assert job and store.claim() is None
    await runner.execute(*job)
    book1 = await book()
    assert [bool(c["outcome"]) for c in book1["cases"]] == [
        True,
        False,
        False,
    ] and book1["runs"][0]["status"] == "passed"
    batch_ref = "b" + str(first["id"])
    reports = (await client.get(root + "/reports")).json()
    assert next(report for report in reports if report["ref"] == batch_ref)["files"] == []
    assert (await client.get(root + f"/reports/{batch_ref}/report.html")).status_code == 404
    (await start("execute", ["C1", "C2"])).raise_for_status()
    await runner.execute(*store.claim())
    book2 = await book()
    assert (
        book2["runs"][0]["status"] == "failed"
        and len(book2["runs"][0]["outcomes"]) == 2
    )
    assert book2["defects"][0]["record"]["用例编号"] == "C2"
    assert (await client.get(root + "/casework/export/defects")).json()["bugs"][0][
        "复现步骤"
    ]
    export = await client.get(root + "/casework/defects.xlsx")
    export.raise_for_status()
    wb = load_workbook(io.BytesIO(export.content), read_only=True)
    headings, values = list(wb.active.values)
    record = dict(zip(headings, values))
    assert record["缺陷编号"] == "B1" and record["用例编号"] == "C2"
    assert record["复现步骤"] == "\n".join(book2["defects"][0]["record"]["复现步骤"])
    wb.close()
    (store.directory / "mismatch").touch()
    (await start("execute", ["C1"])).raise_for_status()
    await runner.execute(*store.claim())
    assert (await book())["cases"][0]["outcome"]["status"] == "阻塞"
    assert (await book())["cases"][1]["outcome"]["status"] == "未通过"
    original_created = store.all()[0]["created"]
    key = str(uuid4())
    args = dict(headers=HEADERS, json={"requestId": key})
    (await client.post(root + "/retry", **args)).raise_for_status()
    (await client.post(root + "/retry", **args)).raise_for_status()
    (
        await client.post(
            root + "/retry", headers=HEADERS, json={"requestId": str(uuid4())}
        )
    ).raise_for_status()
    assert (
        len((await book())["attempts"]) == 1
        and store.all()[0]["created"] == original_created
    )
    job = store.claim()
    assert job
    assert (
        await client.post(
            root + "/retry", headers=HEADERS, json={"requestId": str(uuid4())}
        )
    ).status_code == 409
    await runner.execute(*job)
    assert store.claim() is None and len(store.all()) == 1
    assert Store(store.directory).all()[0]["id"] == tid


def test_retries_archive_report_files_and_competing_requests(tmp_path):
    store = Store(tmp_path)
    project = store.save_entry(
        "projects", {"name": "历史报告", "enabled": True, "description": ""}
    )
    tid = store.create(str(uuid4()), fields(project))["id"]
    job, lease = store.claim()
    path = store.directory / "runs/qa-1-12345678/reports/test/report.html"
    path.parent.mkdir(parents=True)
    path.write_text("first")
    store.finish(
        tid,
        lease,
        "passed",
        {"note": "已完成", "files": ["html"]},
        {"html": str(path.relative_to(store.directory / "runs"))},
    )
    with ThreadPoolExecutor(5) as pool:
        ids = [
            t["id"]
            for t in pool.map(lambda _: store.retry(tid, str(uuid4())), range(5))
        ]
    assert ids == [tid] * 5 and len(casework.dossier(store, tid)["attempts"]) == 1
    assert (
        store.artifact(tid, "html", 1) == path and store.artifact(tid, "html") is None
    )
    assert store.claim() and store.claim() is None


def test_scoped_api_results_need_matching_pytest_and_evidence(tmp_path):
    task = {
        "id": 4,
        "cases": [
            {"用例编号": "A1", "用例标题": "课程详情", "case_type": "api"},
            {"用例编号": "U1", "用例标题": "页面详情", "请求数据": []},
        ],
    }
    manifest = casefiles.scoped_manifest(tmp_path, "qa-2", task, "mixed")
    assert [r["executor"] for r in manifest["cases"]] == [
        "pytest",
        "codex-computer-use",
    ]
    batch = tmp_path / "reports" / "qa-2" / manifest["run_id"]
    (batch / "observed.json").write_text('{"id":42}')
    row = {
        "case_id": "A1",
        "status": "已通过",
        "actual_result": "返回 42",
        "expected_result": "返回 42",
        "pytest_nodeid": "tests/test_course.py::test_detail",
        "evidence": ["observed.json"],
    }
    blocked = {"case_id": "U1", "status": "阻塞", "reason": "联调样例没有页面"}
    result = {
        "project_id": "qa-2",
        "run_id": manifest["run_id"],
        "cases": [row, blocked],
    }
    (batch / "execution_result.json").write_text(json.dumps(result))
    junit = batch / "junit.xml"
    junit.write_text(
        '<testsuite><testcase classname="test_course" name="test_other"/></testsuite>'
    )
    assert casefiles.scoped_results(tmp_path, manifest) is None
    junit.write_text(
        '<testsuite><testcase classname="test_course" name="test_detail"><failure/></testcase></testsuite>'
    )
    assert casefiles.scoped_results(tmp_path, manifest) is None
    junit.write_text(
        '<testsuite><testcase classname="tests.test_course" name="test_detail"/></testsuite>'
    )
    assert casefiles.scoped_results(tmp_path, manifest)["rows"] == [row, blocked]
    (batch / "observed.json").unlink()
    assert casefiles.scoped_results(tmp_path, manifest) is None


def test_import_returns_validation_without_sheet_values():
    sheet = workbook([["测试账号", "测试密码"], ["001", "=A1"]])
    with pytest.raises(ValueError, match="公式或错误值"):
        accounts.parse("formula.xlsx", sheet)
    with pytest.raises(ValueError, match="读取失败"):
        accounts.parse("broken.xlsx", b"not a workbook")


def test_excel_import_keeps_displayed_leading_zeros():
    wb = Workbook()
    sheet = wb.active
    sheet.append(["测试账号", "测试密码"])
    sheet.append([17, 12])
    sheet["A2"].number_format = "0000"
    sheet["B2"].number_format = "000000"
    content = io.BytesIO()
    wb.save(content)
    wb.close()
    (entry,) = accounts.parse("accounts.xlsx", content.getvalue())
    assert (entry["username"], entry["password"]) == ("0017", "000012")


@pytest.mark.anyio
async def test_local_pytest_entrypoint_runs_only_selected_api_case(
    tmp_path, monkeypatch
):
    requests = []

    class Endpoint(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"id":17}')

    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            store = Store(tmp_path / "中文工作目录")
            project = store.save_entry(
                "projects", {"name": "课程查询", "enabled": True, "description": ""}
            )
            target = f"http://127.0.0.1:{server.server_port}"
            ticket = store.create(
                str(uuid4()),
                fields(project)
                | {
                    "kind": "api",
                    "target": target,
                    "apiDocUrl": target + "/spec",
                    "apiAuth": {"type": "none"},
                },
            )
            tid = ticket["id"]
            _, lease = store.claim()
            definitions = [
                {
                    "用例编号": code,
                    "用例标题": code,
                    "case_type": "api",
                    "备注": "【冒烟】" if code == "A17" else "",
                }
                for code in ("A17", "A18")
            ]
            store.finish(
                tid,
                lease,
                "blocked",
                {"note": "样例已准备", "files": []},
                {},
                pack={"cases": definitions},
            )
            record_resolved_review(store, tid)
            casework.enqueue(store, tid, str(uuid4()), "execute", ["A17"], now())
            cli = tmp_path / "pytest-driver"
            cli.write_text("""#!/usr/bin/env python3
import json,os,subprocess
from pathlib import Path
assert os.environ["PWD"]==str(Path.cwd()) and "OLDPWD" not in os.environ
assert b'non-utf8' not in os.environb.get(b'_',b'')
batch=next(Path('reports').glob('*/*'))
plan=json.loads((batch/'execution_manifest.json').read_text())
node='test_course.py::test_course'
assert [c['case_id'] for c in plan['cases']]==['A17']
Path('test_course.py').write_text('''from pathlib import Path
import json
from qa_runtime import api_request
def test_course():
    response=api_request("GET","/courses/17")
    batch=next(Path("reports").glob("*/*"))
    (batch/"response.json").write_text(response["text"])
    assert response["status"]==200 and json.loads(response["text"])["id"]==17
''')
subprocess.run(['./qa-pytest','-q',node,'--junitxml='+str(batch/'junit.xml')],check=True)
row=dict(case_id="A17",status="已通过",expected_result="课程 17",actual_result=(batch/'response.json').read_text(),evidence=["response.json"],pytest_nodeid=node)
(batch/'execution_result.json').write_text(json.dumps(dict(project_id=plan["project_id"],run_id=plan["run_id"],cases=[row])))
""")
            cli.chmod(0o700)
            monkeypatch.setenv("_", os.fsdecode(b"/non-utf8-\xff/python"))
            monkeypatch.setenv("CHUANGLIAN_CODEX_BIN", str(cli))
            await Runner(store).execute(*store.claim())
            result = casework.dossier(store, tid)
            assert result["runs"][0]["status"] == "passed"
            assert requests == ["/courses/17"] and result["cases"][1]["outcome"] is None
            assert json.loads(result["cases"][0]["outcome"]["actual_result"]) == {
                "id": 17
            }
        finally:
            server.shutdown()
            thread.join()


def test_stale_selected_run_keeps_each_outcome_and_old_lease_cannot_finish(tmp_path):
    store = Store(tmp_path)
    project = store.save_entry(
        "projects", {"name": "中断恢复", "enabled": True, "description": ""}
    )
    tid = store.create(str(uuid4()), fields(project))["id"]
    job, lease = store.claim()
    cases = [{"用例编号": code, "用例标题": code} for code in ("C1", "C2")]
    store.finish(
        tid,
        lease,
        "blocked",
        {"note": "准备就绪", "files": []},
        {},
        pack={"cases": cases},
    )
    record_resolved_review(store, tid)
    casework.enqueue(store, tid, str(uuid4()), "execute", ["C1"], now())
    job, lease = store.claim()
    with store.connect() as db:
        db.execute("UPDATE case_runs SET heartbeat=0 WHERE lease=?", (lease,))
    assert store.claim() is None
    book = casework.dossier(store, tid)
    assert book["runs"][0]["outcomes"] == [book["cases"][0]["outcome"]]
    assert (
        book["cases"][0]["outcome"]["status"] == "阻塞"
        and book["cases"][1]["outcome"] is None
    )
    assert not store.finish(tid, lease, "passed", {"note": "过期", "files": []}, {})


def test_pending_requirement_preserves_completed_batch_results_without_resume(tmp_path):
    store = Store(tmp_path)
    project = store.save_entry(
        "projects", {"name": "答疑中断", "enabled": True, "description": ""}
    )
    tid = store.create(str(uuid4()), fields(project))["id"]
    job, lease = store.claim()
    store.finish(tid, lease, "blocked", {"note": "已完成设计", "files": []}, {})
    passed = {
        "case_id": "C1", "status": "已通过", "actual_result": "记录已保存",
        "evidence": ["reports/evidence/C1.png"],
    }
    with store.connect() as db:
        db.execute(
            """INSERT INTO case_runs(ticket_id,request_key,mode,selection,definitions,
               status,created,updated,lease,outcomes) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (tid, "interrupted", "execute", json.dumps(["C1", "C2"]), "[]",
             "running", now(), now(), "test-lease", json.dumps([passed])),
        )
        batch = db.execute("SELECT last_insert_rowid()").fetchone()[0]
    assert store.finish(
        tid, "test-lease", "blocked", {"note": "需求答疑仍待确认", "files": []}, {},
        preserve_case_results=True,
    )
    with store.connect() as db:
        outcomes = json.loads(db.execute(
            "SELECT outcomes FROM case_runs WHERE id=?", (batch,)
        ).fetchone()[0])
    assert outcomes == [passed, {
        "case_id": "C2", "status": "阻塞", "reason": "需求答疑仍待确认",
    }]


@pytest.mark.anyio
async def test_batch_html_preview_download_and_historical_isolation(platform):
    client, store = platform
    project = store.save_entry(
        "projects", {"name": "分批查看", "enabled": True, "description": ""}
    )
    tid = store.create(str(uuid4()), fields(project))["id"]
    url = f"/api/tickets/{tid}/reports"
    assert (await client.get(url)).status_code == 401
    await login(client)

    def finish_attempt(suffix, html):
        _, lease = store.claim()
        location = store.directory / "runs" / f"qa-{tid}-{suffix}" / "reports" / f"qa-{tid}" / suffix
        location.mkdir(parents=True)
        report = location / "report.html"
        report.write_text(html + '<img src="evidence/shot.png">')
        assert store.finish(tid, lease, "passed", {"note": html, "files": ["html"], "runId": suffix},
                            {"html": str(report.relative_to(store.directory / "runs"))})
        return location

    archived_png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNg+M8AAAICAQB7CYF4AAAAAElFTkSuQmCC"
    current_png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYPgPAAEDAQAIicLsAAAAAElFTkSuQmCC"
    previous = finish_attempt("12345678", "<h1>Archived attempt</h1>")
    (previous / "evidence").mkdir()
    (previous / "evidence" / "shot.png").write_bytes(b64decode(archived_png))
    (previous / "evidence" / "private.txt").write_text("unlisted file")
    store.retry(tid, str(uuid4()))
    current = finish_attempt("87654321", "<h1>Current attempt</h1>")
    (current / "evidence").mkdir()
    (current / "evidence" / "shot.png").write_bytes(b64decode(current_png))

    definition = {"用例编号": "C-1", "用例标题": "<script>sample</script>", "操作步骤": "操作",
                  "预期结果": "应成功"}
    with store.connect() as db:
        casework.persist(db, tid, 0, {"cases": [definition]})
    record_resolved_review(store, tid)
    batch = casework.enqueue(store, tid, str(uuid4()), "execute", ["C-1"], now())["id"]
    _, lease = store.claim()
    assert store.finish(tid, lease, "failed", {"note": "选定批次失败"}, {}, pack={
        "outcomes": [{"case_id": "C-1", "status": "未通过", "actual_result": "样例失败"}],
    })

    reports = {r["ref"]: r for r in (await client.get(url)).json()}
    ref = f"b{batch}"
    assert set(reports) == {"t1", "t2", ref}
    assert reports[ref]["counts"] == {"total": 1, "passed": 0, "failed": 1, "blocked": 0, "pending": 0}
    first = (await client.get(f"{url}/t1/report.html")).text
    second = (await client.get(f"{url}/t2/report.html")).text
    assert first == f'<h1>Archived attempt</h1><img src="data:image/png;base64,{archived_png}">'
    assert second == f'<h1>Current attempt</h1><img src="data:image/png;base64,{current_png}">'
    original = await client.get(f"{url}/t1/report.html?download=true&original=true")
    assert original.text == first
    assert "attachment;" in original.headers["content-disposition"]
    assert (await client.get(f"{url}/t1/report.html?download=true")).text == first
    assert (await client.get(f"/api/files/{tid}/html?download=true")).text == second
    assert (previous / "report.html").read_text() == '<h1>Archived attempt</h1><img src="evidence/shot.png">'
    assert (await client.get(f"{url}/t1/evidence/private.txt")).status_code == 404
    assert reports[ref]["files"] == []
    assert (await client.get(f"{url}/{ref}/report.html")).status_code == 404
    assert (await client.get(f"{url}/{ref}/report.html?download=true")).status_code == 404
    failures = await client.get(f"{url}/{ref}/failures")
    assert [(r["case_id"], r["actual"]) for r in failures.json()] == [("C-1", "样例失败")]
    other = store.create(str(uuid4()), fields(project) | {"title": "另一张提测单"})["id"]
    assert (await client.get(f"/api/tickets/{other}/reports/{ref}/report.html")).status_code == 404


@pytest.mark.parametrize("judge", ["NOT_EVALUATED", "未运行", "PASS", "FAIL", "NA"])
def test_report_display_hides_only_unused_judge(judge):
    from backend.execution_reports import hide_unused_judge

    page = (
        '<style>.grid {grid-template-columns:repeat(6,minmax(0,1fr))}</style>'
        '<div class=card><div class=label>AI Judge</div>'
        f'<div class="value judge">{judge}</div></div>'
        '<div class=label>执行结论</div><h3>NOT_EVALUATED</h3><p>账号权限不足。</p>'
        f'<dl><dt>Run ID</dt><dd>first-run</dd><dt>AI Judge</dt><dd>{judge}</dd></dl>'
    )
    result = hide_unused_judge(page, {"total": 11, "passed": 0, "failed": 0, "blocked": 11, "pending": 0})
    assert "<h3>阻塞</h3><p>账号权限不足。</p>" in result
    assert "<dt>Run ID</dt><dd>first-run</dd>" in result
    if judge in {"PASS", "FAIL", "NA"}:
        assert result.count("AI Judge") == 2
        assert "repeat(6,minmax(0,1fr))" in result
    else:
        assert "AI Judge" not in result
        assert "repeat(5,minmax(0,1fr))" in result
