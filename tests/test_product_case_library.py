import io
import json
import sqlite3
from uuid import uuid4
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook
from test_quality_workflow import HEADERS, authenticated, definition, product

from backend import case_imports, casework, quality
from backend.skill_library import BUILTIN


@pytest.mark.anyio
async def test_import_suites_release_and_frozen_iterations(platform):
    client, store = platform
    await authenticated(client)
    project = store.save_entry(
        "projects", {"name": "产品迭代", "enabled": True, "description": ""}
    )["id"]
    pid, env = product(store, project, "demo")
    other, _ = product(store, project, "other")
    base = f"/api/products/{pid}"

    async def post(path, body, status=200):
        res = await client.post(path, headers=HEADERS, json=body)
        assert res.status_code == status, res.text
        return res.json()

    async def upload(data, expected=None, status=200, name="用例.xlsx"):
        action = "confirm" if expected is not None else "preview"
        res = await client.post(
            base + "/case-import/" + action,
            headers=HEADERS,
            files={"file": (name, data)},
            data={"token": expected} if expected else {},
        )
        assert res.status_code == status, res.text
        return res.json()

    async def inventory():
        return (await client.get(base + "/case-catalog")).json()

    def iterate(version, suites=()):
        return store.create(
            str(uuid4()),
            {
                "projectId": project,
                "productId": pid,
                "environmentIds": [env],
                "version": version,
                "owner": "QA",
                "title": "迭代 " + version,
                "scope": "结算回查",
                "kind": "ui",
                "suite": "regression",
                "suiteIds": list(suites),
            },
        )

    def add_cases(ticket, rows):
        with quality.transaction(store, True) as db:
            casework.persist(db, ticket["id"], 0, {"cases": rows})

    # Unreleased ticket cases must not be silently imported, even when viewing the catalog.
    old = iterate("历史版本")
    add_cases(old, [definition("OLD", "历史数据")])
    assert (await inventory())["count"] == 0
    sid = (await post(base + "/suites", {"name": "冒烟", "members": []}))["id"]
    assert (await client.get(base + "/suites")).json()[0]["members"] == []
    with pytest.raises(ValueError, match="为空"):
        iterate("空套件提交", [sid])
    await post(base + "/suites", {"name": "冒烟", "members": []}, 409)

    response = await client.get("/api/case-library/template")
    wb = load_workbook(io.BytesIO(response.content))
    ws = wb["测试用例"]
    for code, title in [("P1", "课程报名"), ("P2", "课程退费")]:
        ws.append(
            [
                code,
                "课程",
                title,
                "高",
                "教师登录",
                "提交并回查",
                "数据一致",
                "报名规则",
                "待执行",
                "【冒烟】",
            ]
        )
    out = io.BytesIO()
    wb.save(out)
    wb.close()
    raw = out.getvalue()
    preview = await upload(raw)
    assert (preview["added"], preview["updated"], preview["unchanged"]) == (2, 0, 0)
    assert (await inventory())["count"] == 0
    result = await upload(raw, preview["token"])
    assert await upload(raw, preview["token"]) == result
    book = await inventory()
    assert (
        book["count"] == 2
        and (await client.get(f"/api/products/{other}/case-catalog")).json()["count"]
        == 0
    )
    cases = {
        r["current"]["definition"]["用例编号"]: r["current"] for r in book["items"]
    }
    assert (
        cases["P1"]["source"]["file"] == "用例.xlsx"
        and cases["P1"]["source"]["ticket"] is None
    )
    assert (
        cases["P1"]["definition"]["备注"].startswith("【冒烟】")
        and not cases["P1"]["approved"]
    )
    members = [cases["P1"]["id"], cases["P2"]["id"]]
    await post(
        base + "/suites", {"id": sid, "version": 1, "name": "冒烟", "members": members}
    )
    second = (
        await post(base + "/suites", {"name": "报名专项", "members": members[:1]})
    )["id"]
    first = iterate("v1", [sid, second])
    assert (
        len(first["suiteInputs"]) == 2 and len(first["suiteInputs"][0]["sources"]) == 2
    )
    with quality.transaction(store, True) as db:
        pins = [r["definition"] for r in first["suiteInputs"]]
        quality.preserve_suite(db, first["id"], pins)
        assert all(
            r["decision"] == "pending" for r in quality.review_rows(db, first["id"])
        )

    imported = cases["P1"]["definition"]
    changed = imported | {"预期结果": "报名后生成课程订单"}
    added = definition("P3", "教师查询报名记录")
    added["备注"] = ""
    add_cases(first, [changed, added])
    vid = next(
        v["id"]
        for v in (await client.get(base + "/versions")).json()["items"]
        if v["version"] == "v1"
    )
    release = base + f"/versions/{vid}/release"
    plan = (await client.get(release)).json()
    assert (plan["added"], plan["updated"], plan["unchanged"]) == (1, 1, 1)
    assert (await inventory())["count"] == 2
    receipt = await post(release, {"token": plan["token"]})
    assert (
        receipt["published"]
        and await post(release, {"token": plan["token"]}) == receipt
    )
    assert (await client.get(release)).json()["pending"] == 0
    book = await inventory()
    assert book["count"] == 3 and {s["version"] for s in book["suites"]} == {2, 3}
    updated = next(
        i for i in book["items"] if i["current"]["item"] == cases["P1"]["item"]
    )
    assert (
        updated["current"]["version"] == 2
        and len(updated["history"]) == 1
        and updated["releasedVersion"] == "v1"
    )
    next_ticket = iterate("v2", [sid, second])
    with quality.transaction(store) as db:
        old_ticket = json.loads(quality.ticket_row(db, first["id"])["payload"])
    assert old_ticket["suiteInputs"] == first["suiteInputs"]
    assert next_ticket["suiteInputs"][0]["revision"] == updated["current"]["id"]
    assert (
        next_ticket["suiteInputs"][0]["definition"]["预期结果"] == changed["预期结果"]
    )
    # Replaying an old frozen suite after a corrected file import cannot revert its head.
    reimport = json.dumps(
        {"cases": [changed | {"预期结果": "入库后查询课程订单和状态"}]},
        ensure_ascii=False,
    ).encode()
    imp = await upload(reimport, name="修订.json")
    assert imp["updated"] == 1
    await upload(reimport, imp["token"], name="修订.json")
    current = next(
        i["current"]["id"]
        for i in (await inventory())["items"]
        if i["current"]["item"] == cases["P1"]["item"]
    )
    second_vid = next(
        v["id"]
        for v in (await client.get(base + "/versions")).json()["items"]
        if v["version"] == "v2"
    )
    path = base + f"/versions/{second_vid}/release"
    p = (await client.get(path)).json()
    await post(path, {"token": p["token"]})
    assert current in (await client.get(base + "/suites")).json()[0]["members"]
    assert (await upload(reimport, name="修订.json"))["unchanged"] == 1
    assert (await inventory())["count"] == 3


@pytest.mark.anyio
async def test_import_rejects_invalid_and_stale_files(platform):
    client, store = platform
    await authenticated(client)
    project = store.save_entry(
        "projects", {"name": "文件验证", "enabled": True, "description": ""}
    )["id"]
    pid, _ = product(store, project, "uploads")
    base = f"/api/products/{pid}"

    async def upload(content, action="preview", token=""):
        return await client.post(
            base + "/case-import/" + action,
            headers=HEADERS,
            files={"file": ("测试用例.csv", content.encode("utf-8-sig"))},
            data={"token": token},
        )

    header = "用例编号,用例标题,测试模块,操作步骤,预期结果\r\n"
    first = header + 'A,导入,课程,"第一步,第二步",成功\r\n'
    for invalid in [
        first + "B,不完整,课程,提交,\r\n",
        first + "A,重号,课程,查询,返回\r\n",
        "标题,内容\nA,B",
    ]:
        r = await upload(invalid)
        assert r.status_code == 422 and (
            "行" in r.json()["detail"] or "表头" in r.json()["detail"]
        )
    plan = (await upload(first)).json()
    second = first.replace("成功", "查询订单")
    newer = (await upload(second)).json()
    assert (await upload(second, "confirm", newer["token"])).is_success
    assert (await upload(first, "confirm", plan["token"])).status_code == 409
    book = (await client.get(base + "/case-catalog")).json()
    assert (
        book["count"] == 1
        and book["items"][0]["current"]["definition"]["预期结果"] == "查询订单"
    )
    assert (await client.get(base + "/case-catalog?search=不存在")).json()[
        "items"
    ] == []
    # A deliberate rollback and reapplication can revisit an existing immutable revision.
    for sheet in (first, second, first):
        peek = (await upload(sheet)).json()
        assert peek["updated"] == 1
        assert (await upload(sheet, "confirm", peek["token"])).is_success
    item = (await client.get(base + "/case-catalog")).json()["items"][0]
    assert item["current"]["definition"]["预期结果"] == "成功"
    assert len(item["history"]) == 1
    assert (await upload(first, "confirm", newer["token"])).status_code == 409


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["ui", "api"])
async def test_import_template_matches_bundled_workflow(platform, kind):
    client, _ = platform
    await authenticated(client)
    with ZipFile(BUILTIN) as skill:
        schema = json.loads(skill.read("assets/starter-repo/workflow/case.schema.json"))
    route = "/api/case-library/template"
    assert (await client.get(route + "?kind=other")).status_code == 422
    response = await client.get(route + "?kind=" + kind)
    assert response.is_success
    if kind == "ui":
        assert response.content == (await client.get(route)).content
    with pytest.raises(ValueError, match="没有用例"):
        case_imports.parse("空白.xlsx", response.content)
    wb = load_workbook(io.BytesIO(response.content))
    ws = wb["测试用例"]
    assert wb.sheetnames == ["测试用例"]
    assert [c.value for c in ws[1]] == schema["required"] + (
        ["请求数据", "响应数据"] if kind == "api" else []
    )
    assert ws.freeze_panes == "A2" and ws.sheet_view.showGridLines is False
    assert ws.tables["TestCaseTable"].autoFilter.ref == ws.dimensions
    rules = {str(d.sqref): d.formula1 for d in ws.data_validations.dataValidation}
    for col, field in (("I", "用例状态"), ("D", "优先级")):
        choices = ",".join(schema["properties"][field]["enum"])
        assert rules[f"{col}2:{col}{case_imports.MAX_ROWS + 1}"] == f'"{choices}"'
    wb.close()


@pytest.mark.anyio
async def test_import_workflow_master_with_smoke_images_and_api_steps(platform):
    client, _ = platform
    await authenticated(client)
    wb = load_workbook(io.BytesIO(case_imports.template("api")))
    ws = wb["测试用例"]
    page = ["UI-1", "课程", "保存草稿", "高", "1、教师登录", "1、编辑\n2、保存", "1、可回查",
            "需求一", "未通过", "【冒烟】核心", "#VALUE!"]
    api = ["API-1", "课程", "查询草稿", "中", "1、存在草稿", "1、读取\n2、核对", "1、返回草稿",
           "需求一", "已通过", "", "",
           '1. 读取\n方法：GET\n参数：{"id":"01"}\n\n2. 核对\n路径：/records/01',
           '1. 读取\nHTTP状态码：200\n\n2. 核对\n响应体：{"status":"draft"}']
    ws.append(page)
    ws.append(api)
    smoke = wb.create_sheet("冒烟用例", 0)
    smoke.append([c.value for c in ws[1][:11]])
    smoke.append(page)
    wb.create_sheet("自动化映射", 0)

    def content():
        stream = io.BytesIO()
        wb.save(stream)
        return stream.getvalue()

    response = await client.post(
        "/api/case-library/parse", headers=HEADERS, files={"file": ("工作流.xlsx", content())}
    )
    assert response.is_success, response.text
    ui, interface = [entry["definition"] for entry in response.json()["rows"]]
    assert ui["用例编号"] == "UI-1" and ui["备注"].startswith("【冒烟】")
    assert ui["操作步骤"] == ["编辑", "保存"] and ui["case_type"] == "ui"
    assert {"用例状态", "截图证据", "请求数据", "响应数据"}.isdisjoint(ui)
    assert interface["case_type"] == "api"
    assert interface["请求数据"] == [
        {"步骤": "读取", "方法": "GET", "参数": {"id": "01"}}, {"步骤": "核对", "路径": "/records/01"}
    ]
    assert interface["响应数据"] == [
        {"步骤": "读取", "HTTP状态码": 200}, {"步骤": "核对", "响应体": {"status": "draft"}}
    ]
    ws["M4"] = None
    with pytest.raises(ValueError, match="第 4 行.*缺少响应数据"):
        case_imports.parse("缺列.xlsx", content())
    ws["C3"] = "=1+1"
    with pytest.raises(ValueError, match="第 3 行.*公式"):
        case_imports.parse("公式.xlsx", content())
    wb.close()


def test_previous_import_template_keeps_its_smoke_and_metadata_columns():
    old = (
        "用例编号,用例标题,测试模块,前置条件,操作步骤,预期结果,需求依据,优先级,是否冒烟,测试类型,适用终端,标签,备注\n"
        "P1,显示课程,课程,已登录,打开列表,显示课程,需求一,高,是,页面,Web,核心,校验标题"
    )
    [row] = case_imports.parse("旧模板.csv", old.encode())
    case = row["definition"]
    assert case["备注"] == "【冒烟】校验标题" and case["case_type"] == "ui"
    assert (case["用例标题"], case["标签"], case["适用终端"]) == ("显示课程", "核心", "Web")


def test_ticket_optional_migration_retains_revisions_and_foreign_keys(tmp_path):
    with sqlite3.connect(tmp_path / "legacy.db", isolation_level=None) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript("""
            CREATE TABLE products(id INTEGER PRIMARY KEY);
            CREATE TABLE tickets(id INTEGER PRIMARY KEY);
            CREATE TABLE product_versions(id INTEGER PRIMARY KEY);
            CREATE TABLE qa_library(id INTEGER PRIMARY KEY,product INTEGER NOT NULL REFERENCES products(id),
                ticket INTEGER NOT NULL REFERENCES tickets(id),code TEXT NOT NULL,UNIQUE(product,ticket,code));
            CREATE TABLE qa_revisions(id INTEGER PRIMARY KEY,item INTEGER NOT NULL REFERENCES qa_library(id),
                version INTEGER,signature TEXT,definition TEXT,terminals TEXT,tags TEXT,source TEXT,created INTEGER);
            INSERT INTO products VALUES(1);INSERT INTO tickets VALUES(2);
            INSERT INTO qa_library VALUES(17,1,2,'C');INSERT INTO qa_revisions(id,item,signature) VALUES(4,17,'sig');
        """)
        quality.setup(db)
        quality.setup(db)
        assert (
            db.execute(
                "SELECT l.ticket FROM qa_library l JOIN qa_revisions r ON r.item=l.id WHERE r.id=4"
            ).fetchone()[0]
            == 2
        )
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        db.execute("INSERT INTO qa_library(product,ticket,code) VALUES(1,NULL,'FILE')")
