import json
from contextlib import closing
from uuid import uuid4

import pytest
from test_quality_workflow import HEADERS, authenticated, product

from backend import casework, quality, ticket_functions


def _matrix():
    base = {
        "source_type": "user_confirmed",
        "source_ref": "需求 4.1",
        "risk_level": "high",
        "normal_path": "正常路径",
        "boundary_path": "边界路径",
        "empty_path": "",
        "exception_path": "异常路径",
        "recovery_path": "恢复路径",
        "pagination_path": "",
        "coverage_status": "covered",
        "uncovered_reason": "",
        "evidence_requirement": "保留证据",
        "release_impact": "影响本次版本",
    }
    return {
        "matrix": [
            base | {"feature_id": "F1", "feature_point": "新增商品", "case_ids": ["A1", "A2"]},
            base | {"feature_id": "F2", "feature_point": "库存回查", "case_ids": ["A2"]},
        ]
    }


def _ticket(store):
    project = store.save_entry("projects", {"name": "功能树项目", "enabled": True, "description": ""})
    pid, eid = product(store, project["id"], "课程")
    tid = store.create(
        str(uuid4()),
        {
            "projectId": project["id"],
            "productId": pid,
            "environmentIds": [eid],
            "title": "功能树提测",
            "project": project["name"],
            "version": "v1",
            "owner": "QA",
            "kind": "ui",
            "suite": "regression",
            "scope": "新增商品与库存回查",
        },
    )["id"]
    job, lease = store.claim()
    store.finish(tid, lease, "blocked", {"note": "等待用例评审"}, {})
    return tid


def _seed(store, tid):
    existing = [
        {
            "用例编号": "A1",
            "用例标题": "已有新增商品用例",
            "测试模块": "商品",
            "操作步骤": "操作商品 QA-128，按编号重新查询",
            "预期结果": "已有新增商品用例结果与库存流水一致",
            "需求依据": "库存更新",
            "优先级": "高",
        },
        {
            "用例编号": "A2",
            "用例标题": "已有库存回查用例",
            "测试模块": "商品",
            "操作步骤": "操作商品 QA-128，按编号重新查询",
            "预期结果": "已有库存回查用例结果与库存流水一致",
            "需求依据": "库存更新",
            "优先级": "中",
        },
    ]
    with quality.transaction(store, True) as db:
        casework.persist(db, tid, 0, {"cases": existing})
        ticket_functions.capture_matrix(db, tid, _matrix())
        db.execute(
            """INSERT INTO qa_review_context(ticket,coverage,checkpoint) VALUES(?,?,?)
               ON CONFLICT(ticket) DO UPDATE SET checkpoint=excluded.checkpoint""",
            (tid, "[]", f"qa-{tid}-abcdef12"),
        )


def _csv(rows):
    header = "用例编号,用例标题,测试模块,操作步骤,预期结果,需求依据,优先级,功能点编号"
    return (header + "\n" + "\n".join(",".join(row) for row in rows) + "\n").encode("utf-8")


@pytest.mark.anyio
async def test_casework_exposes_function_tree_for_multi_select_execution(platform):
    client, store = platform
    await authenticated(client)
    tid = _ticket(store)
    _seed(store, tid)

    response = await client.get(f"/api/tickets/{tid}/casework")
    assert response.status_code == 200, response.text
    tree = response.json()["functionTree"]
    nodes = {node["featureId"]: node for node in tree["nodes"]}
    assert set(nodes) == {"F1", "F2"}
    assert nodes["F1"]["caseIds"] == ["A1", "A2"]
    assert nodes["F2"]["caseIds"] == ["A2"]


@pytest.mark.anyio
async def test_ticket_import_preview_deduplicates_and_records_feature_links(platform):
    client, store = platform
    await authenticated(client)
    tid = _ticket(store)
    _seed(store, tid)
    raw = _csv(
        [
            ("A1", "已有新增商品用例", "商品", "操作商品 QA-128，按编号重新查询", "已有新增商品用例结果与库存流水一致", "库存更新", "高", "F1"),
            ("A2", "已有库存回查用例", "商品", "操作商品 QA-128，按编号重新查询", "更新后的预期结果", "库存更新", "中", "F1"),
            ("A3", "已有新增商品用例", "商品", "操作商品 QA-128，按编号重新查询", "已有新增商品用例结果与库存流水一致", "库存更新", "高", "F1"),
            ("A4", "新增优惠边界", "商品", "输入优惠上限并提交", "超过上限被拦截", "", "高", "F1"),
        ]
    )
    url = f"/api/tickets/{tid}/review/import/preview"
    response = await client.post(url, headers=HEADERS, files={"file": ("补充用例.csv", raw)}, data={"featureId": "F1"})
    assert response.status_code == 200, response.text
    preview = response.json()
    by_code = {row["code"]: row["action"] for row in preview["rows"]}
    assert by_code == {"A1": "unchanged", "A2": "update", "A3": "merged", "A4": "new"}
    assert (preview["added"], preview["updated"], preview["skipped"], preview["merged"]) == (1, 1, 1, 1)

    confirmed = await client.post(
        f"/api/tickets/{tid}/review/import/confirm",
        headers=HEADERS,
        files={"file": ("补充用例.csv", raw)},
        data={"featureId": "F1", "token": preview["token"]},
    )
    assert confirmed.status_code == 200, confirmed.text
    result = confirmed.json()
    assert result["changedCodes"] == ["A2", "A4"]
    assert (await client.post(
        f"/api/tickets/{tid}/review/import/confirm",
        headers=HEADERS,
        files={"file": ("补充用例.csv", raw)},
        data={"featureId": "F1", "token": preview["token"]},
    )).json() == result

    book = (await client.get(f"/api/tickets/{tid}/review")).json()
    assert book["functionTree"]["summary"]["total"] == 2
    f1 = next(node for node in book["functionTree"]["nodes"] if node["featureId"] == "F1")
    assert {"A1", "A2", "A4"} <= set(f1["caseIds"])
    assert f1["state"] == "pending"
    assert next(row for row in book["cases"] if row["code"] == "A4")["decision"] == "pending"


@pytest.mark.anyio
async def test_ticket_import_blocks_conflicts_and_unmapped_feature(platform):
    client, store = platform
    await authenticated(client)
    tid = _ticket(store)
    _seed(store, tid)
    raw = _csv(
        [
            ("A1", "已有新增商品用例", "商品", "操作商品 QA-128，按编号重新查询", "冲突内容", "库存更新", "高", "F1"),
            ("A1", "同编号不同内容", "商品", "另一组步骤", "另一组预期", "库存更新", "高", "F1"),
            ("A9", "未匹配功能点", "商品", "提交", "返回", "库存更新", "中", "UNKNOWN"),
        ]
    )
    preview = (await client.post(
        f"/api/tickets/{tid}/review/import/preview",
        headers=HEADERS,
        files={"file": ("冲突.csv", raw)},
        data={"featureId": "F1"},
    )).json()
    assert {row["action"] for row in preview["rows"]} == {"update", "conflict", "unmapped"}
    blocked = await client.post(
        f"/api/tickets/{tid}/review/import/confirm",
        headers=HEADERS,
        files={"file": ("冲突.csv", raw)},
        data={"featureId": "F1", "token": preview["token"]},
    )
    assert blocked.status_code == 409
    assert "冲突或未匹配" in blocked.json()["detail"]


@pytest.mark.anyio
async def test_ticket_import_merges_file_duplicates_and_marks_product_library_match(platform):
    client, store = platform
    await authenticated(client)
    tid = _ticket(store)
    _seed(store, tid)
    new_row = ["A4", "新增赠课边界", "商品", "填写赠课上限", "超出上限被拦截", "库存更新", "中", "新增商品"]
    raw = _csv([new_row, new_row])
    preview = (await client.post(
        f"/api/tickets/{tid}/review/import/preview",
        headers=HEADERS,
        files={"file": ("重复行.csv", raw)},
        data={"featureId": "F1"},
    )).json()
    assert [row["action"] for row in preview["rows"]] == ["new", "unchanged"]
    assert (preview["added"], preview["skipped"]) == (1, 1)
    with closing(store.connect()) as db:
        product_id = json.loads(quality.ticket_row(db, tid)["payload"])["productId"]
    with quality.transaction(store, True) as db:
        from backend.product_cases import CaseIndex

        index = CaseIndex(db, product_id)
        definition = {
            "用例编号": "A4",
            "用例标题": "新增赠课边界",
            "测试模块": "商品",
            "操作步骤": "填写赠课上限",
            "预期结果": "超出上限被拦截",
            "需求依据": "库存更新",
            "优先级": "中",
        }
        index.store(
            ("商品", "A4"),
            {"definition": definition, "code": "A4", "signature": quality.signature(definition), "ticket": None,
             "file": "产品导入.csv", "approved": False, "kind": "ui", "terminals": []},
            "file",
            [],
        )
    matched = (await client.post(
        f"/api/tickets/{tid}/review/import/preview",
        headers=HEADERS,
        files={"file": ("重复行.csv", raw)},
        data={"featureId": "F1"},
    )).json()
    assert matched["rows"][0]["libraryMatch"] is True
    assert "产品用例库" in matched["rows"][0]["reason"]


def test_backfill_function_tree_from_latest_matrix_and_preserve_manual_link(tmp_path):
    from backend.store import Store

    store = Store(tmp_path / "data")
    tid = _ticket(store)
    run = store.directory / "runs" / f"qa-{tid}-abcdef12"
    folder = run / "projects" / f"qa-{tid}" / "artifacts"
    folder.mkdir(parents=True)
    (folder / "coverage_matrix.json").write_text(json.dumps(_matrix(), ensure_ascii=False), encoding="utf-8")
    with closing(store.connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        tree = ticket_functions.snapshot(db, tid, store.directory / "runs")
        assert {node["featureId"] for node in tree["nodes"]} == {"F1", "F2"}
        quality.save_drafts(db, tid, [{"用例编号": "M1", "用例标题": "人工补充", "操作步骤": "提交", "预期结果": "成功"}])
        ticket_functions.link_case(db, tid, "M1", "F1", "manual")
        ticket_functions.capture_matrix(db, tid, _matrix())
        linked = ticket_functions.snapshot(db, tid)["nodes"][0]["caseIds"]
        assert "M1" in linked
        db.commit()


@pytest.mark.anyio
async def test_single_case_add_links_feature_and_allows_manual_rereview(platform):
    client, store = platform
    await authenticated(client)
    tid = _ticket(store)
    _seed(store, tid)
    definition = {
        "用例编号": "MAN-1",
        "用例标题": "人工新增",
        "测试模块": "库存回查",
        "操作步骤": "打开库存回查并核对",
        "预期结果": "显示一致",
        "需求依据": "需求 4.1",
        "优先级": "高",
    }
    saved = await client.post(
        f"/api/tickets/{tid}/review",
        headers=HEADERS,
        json={"action": "edit", "rows": [{"code": "MAN-1", "token": "", "definition": definition, "featureId": "F2"}]},
    )
    assert saved.status_code == 200, saved.text
    review = (await client.get(f"/api/tickets/{tid}/review")).json()
    f2 = next(node for node in review["functionTree"]["nodes"] if node["featureId"] == "F2")
    assert "MAN-1" in f2["caseIds"]
    assert next(row for row in review["cases"] if row["code"] == "MAN-1")["definition"]["优先级"] == "高"
    queued = await client.post(f"/api/tickets/{tid}/review", headers=HEADERS, json={"action": "revise", "rows": []})
    assert queued.status_code == 200, queued.text
    assert queued.json()["resumed"] is True


@pytest.mark.anyio
async def test_runner_snapshot_exports_function_tree_and_manual_associations(platform):
    _, store = platform
    tid = _ticket(store)
    _seed(store, tid)
    with quality.transaction(store, True) as db:
        quality.save_drafts(db, tid, [{"用例编号": "M1", "用例标题": "人工补充", "操作步骤": "提交", "预期结果": "成功"}])
        ticket_functions.link_case(db, tid, "M1", "F2", "manual")
    root = store.directory / "runs" / "snapshot-run"
    assert ticket_functions.write_run_snapshot(store, tid, root)
    exported = json.loads((root / "inputs/ticket-functions.json").read_text())
    assert {node["featureId"] for node in exported["functionTree"]["nodes"]} == {"F1", "F2"}
    assert {"featureId": "F2", "code": "M1", "source": "manual"} in exported["links"]
