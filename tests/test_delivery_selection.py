"""Partial-delivery checklist analysis, validation and selected execution."""

import asyncio
import json
from pathlib import Path

import pytest

from backend import delivery_selection, preflight, quality, ticket_functions
from test_incremental_review import _row, _ticket



def _awaiting_start(store, tid):
    with quality.transaction(store, True) as db:
        ticket = quality.ticket_row(db, tid)
        result = json.loads(ticket["result"] or "{}")
        result["reviewPreflight"] = {"state": "awaiting_start", "revision": "fixture", "checks": []}
        db.execute("UPDATE tickets SET status='blocked',result=? WHERE id=?", (quality.encode(result), tid))


async def wait_ready(client, tid, sid, headers):
    for _ in range(80):
        response = await client.get(f"/api/tickets/{tid}/delivery-selections/{sid}", headers=headers)
        assert response.status_code == 200, response.text
        data = response.json()
        if data["state"] != "analyzing":
            return data
        await asyncio.sleep(0.02)
    raise AssertionError("selection analysis did not finish")


@pytest.mark.anyio
async def test_image_checklist_is_analyzed_expanded_and_runs_selected_cases(platform, monkeypatch):
    client, store = platform
    rows = [
        _row("A001", "核心创建", "创建成功并回查", smoke=True),
        _row("B001", "关联修改", "修改成功并回查"),
        _row("C001", "无关功能", "其他模块不受影响", module="模块二"),
    ]
    tid = _ticket(store, rows)
    _awaiting_start(store, tid)
    with quality.transaction(store, True) as db:
        db.execute("UPDATE tickets SET payload=json_set(payload,'$.agentId',1) WHERE id=?", (tid,))
        db.execute("DELETE FROM qa_ticket_case_functions WHERE ticket=? AND code='C001'", (tid,))
    headers = {"X-QA-Client": "workspace"}
    assert (await client.post("/api/auth/login", headers=headers, json={"username": "admin", "password": "fixture-password"})).is_success
    seen = {}
    monkeypatch.setattr(
        delivery_selection, "recognize_images", lambda paths: ["交付线索专业字段的新建、编辑、列表与导出"]
    )
    async def fake_ask(self, store_arg, profile, payload, images=()):
        seen["payload"] = payload
        seen["images"] = images
        return {"items": [
            {
                "item_index": 0, "function_ids": ["F1"], "direct_case_ids": [],
                "regression_case_ids": ["B001"], "reason": "文字清单确认本次交付模块一",
            },
            {
                "item_index": 1, "function_ids": ["F1"], "direct_case_ids": [],
                "regression_case_ids": ["B001"], "reason": "截图识别到线索专业字段编辑和导出",
            },
        ], "unmatched": []}
    monkeypatch.setattr(delivery_selection.SelectionService, "ask", fake_ask)
    response = await client.post(
        f"/api/tickets/{tid}/delivery-selections", headers=headers,
        data={"text": "本次交付模块一"},
        files=[("files", ("delivery.png", b"\x89PNG\r\n\x1a\nfixture", "image/png"))],
    )
    assert response.status_code == 202, response.text
    created = response.json()
    ready = await wait_ready(client, tid, created["id"], headers)
    assert ready["state"] == "ready", ready
    assert ready["files"][0]["kind"] == "image" and ready["files"][0]["mediaType"] == "image/png"
    assert seen["images"] == []
    assert seen["payload"]["checklist_items"][1]["text"] == (
        "图片交付清单（delivery.png）：交付线索专业字段的新建、编辑、列表与导出"
    )
    result = ready["result"]
    assert result["executable"] is True and result["unmatched"] == []
    assert result["recognizedImages"] == [{"name": "delivery.png", "chars": 20}]
    assert {item["code"] for item in result["cases"]} == {"A001", "B001"}
    assert result["functions"][0]["featureId"] == "F1" and result["functions"][0]["caseIds"] == ["A001", "B001"]
    assert any("direct" == kind or "function" == kind for item in result["cases"] for kind in item["selectionTypes"])
    monkeypatch.setattr(delivery_selection.preflight, "require", lambda *args: "fixture-preflight-proof")
    confirmed = await client.post(f"/api/tickets/{tid}/delivery-selections/{created['id']}/confirm", headers=headers)
    assert confirmed.status_code == 200, confirmed.text
    payload = confirmed.json()
    assert payload["cases"] == ["A001", "B001"] and payload["alreadyConfirmed"] is False
    again = await client.post(f"/api/tickets/{tid}/delivery-selections/{created['id']}/confirm", headers=headers)
    assert again.status_code == 200 and again.json()["alreadyConfirmed"] is True and again.json()["run"] == payload["run"]
    with quality.transaction(store) as db:
        run = db.execute("SELECT * FROM case_runs WHERE id=?", (payload["run"],)).fetchone()
        assert run["mode"] == "execute" and json.loads(run["selection"]) == ["A001", "B001"]
        assert db.execute("SELECT 1 FROM qa_run_preflight WHERE run=?", (payload["run"],)).fetchone()
        ticket = quality.ticket_row(db, tid)
        assert json.loads(ticket["result"])["reviewPreflight"]["state"] == "awaiting_start"
        assert db.execute("SELECT code FROM ticket_cases WHERE ticket_id=? ORDER BY rowid", (tid,)).fetchall()[2]["code"] == "C001"


@pytest.mark.anyio
async def test_unmatched_checklist_blocks_execution(platform, monkeypatch):
    client, store = platform
    tid = _ticket(store, [_row("A001", "核心创建", "创建成功并回查", smoke=True)])
    _awaiting_start(store, tid)
    headers = {"X-QA-Client": "workspace"}
    assert (await client.post("/api/auth/login", headers=headers, json={"username": "admin", "password": "fixture-password"})).is_success
    async def fake_ask(self, store_arg, profile, payload, images=()):
        return {"items": [], "unmatched": [{"item_index": 0, "reason": "清单中的功能不在已评审范围"}]}
    monkeypatch.setattr(delivery_selection.SelectionService, "ask", fake_ask)
    created = (await client.post(f"/api/tickets/{tid}/delivery-selections", headers=headers, data={"text": "未交付的功能"})).json()
    ready = await wait_ready(client, tid, created["id"], headers)
    assert ready["state"] == "ready" and ready["result"]["executable"] is False
    assert ready["result"]["unmatched"][0]["text"] == "未交付的功能"
    blocked = await client.post(f"/api/tickets/{tid}/delivery-selections/{created['id']}/confirm", headers=headers)
    assert blocked.status_code == 409 and "未匹配事项" in blocked.json()["detail"]


@pytest.mark.anyio
async def test_runtime_blocked_case_can_be_selected_for_execution_while_awaiting_start(platform, monkeypatch):
    from uuid import uuid4
    from backend import preflight

    client, store = platform
    tid = _ticket(store, [_row("FU-005", "短信记录核对", "无到访提醒短信")])
    _awaiting_start(store, tid)
    headers = {"X-QA-Client": "workspace"}
    assert (await client.post("/api/auth/login", headers=headers, json={"username": "admin", "password": "fixture-password"})).is_success
    monkeypatch.setattr(preflight, "require", lambda *args: "fixture-proof")
    response = await client.post(f"/api/tickets/{tid}/case-runs", headers=headers, json={
        "requestId": str(uuid4()), "mode": "execute", "caseIds": ["FU-005"],
    })
    assert response.status_code == 202, response.text
    run = response.json()
    assert run["caseIds"] == ["FU-005"] and run["status"] == "queued"
    with quality.transaction(store) as db:
        assert db.execute("SELECT 1 FROM qa_run_preflight WHERE run=?", (run["id"],)).fetchone()


def test_ocr_text_replaces_private_placeholder_without_sending_image(monkeypatch, tmp_path):
    image = tmp_path / "截图.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
    monkeypatch.setattr(delivery_selection, "recognize_images", lambda paths: [" 新增线索\n\n导入线索  "])
    checklist = "图片交付清单：截图.png"
    effective, remaining, metadata = delivery_selection.prepare_image_checklist(
        checklist, [(
            {"name": "截图.png", "kind": "image", "mediaType": "image/png"}, image,
        )]
    )
    assert effective == "图片交付清单（截图.png）：新增线索；导入线索"
    assert remaining == [] and metadata == [{"name": "截图.png", "chars": 9}]
    assert delivery_selection.checklist_items(effective) == ["图片交付清单（截图.png）：新增线索；导入线索"]


@pytest.mark.anyio
async def test_module_batches_split_by_feature_and_cap_size(platform, monkeypatch):
    _, store = platform
    monkeypatch.setenv("CHUANGLIAN_DATA_MODULE_SIZE", "1")
    tid = _ticket(store, [
        _row("A001", "第一项", "成功"), _row("B001", "第二项", "成功"),
        _row("C001", "第三项", "成功", module="模块二"),
    ])
    with quality.transaction(store, True) as db:
        db.execute("UPDATE qa_ticket_functions SET feature_point='模块二' WHERE ticket=? AND feature_id='F2'", (tid,))
        db.execute("UPDATE qa_ticket_functions SET feature_point='模块一' WHERE ticket=? AND feature_id='F1'", (tid,))
        db.execute("DELETE FROM qa_ticket_case_functions WHERE ticket=? AND code='C001'", (tid,))
        ticket_functions.link_case(db, tid, "C001", "F2", "manual")
        groups = delivery_selection.module_batches(db, tid, {"cases": [
            {"code": "A001", "featureIds": ["F1"], "module": "模块一"},
            {"code": "B001", "featureIds": ["F1"], "module": "模块一"},
            {"code": "C001", "featureIds": ["F2"], "module": "模块二"},
        ]})
    assert [(group["label"], group["codes"]) for group in groups] == [
        ("模块一（1/2）", ["A001"]),
        ("模块一（2/2）", ["B001"]),
        ("模块二", ["C001"]),
    ]


@pytest.mark.anyio
async def test_blocked_preparation_case_can_retry_alone(platform, monkeypatch):
    from backend import data_preparation, preflight

    _, store = platform
    tid = _ticket(store, [_row("A001", "已就绪", "成功"), _row("B001", "数据阻塞", "成功")])
    _awaiting_start(store, tid)
    with quality.transaction(store, True) as db:
        for code, title, state, reason in (
            ("A001", "已就绪", "ready", ""), ("B001", "数据阻塞", "blocked", "缺少专用测试样本"),
        ):
            db.execute(
                """INSERT INTO qa_data_preparation(ticket,attempt,code,title,state,reason,lease,recorded)
                   VALUES(?, 't1', ?, ?, ?, ?, 'old', 1)""", (tid, code, title, state, reason),
            )
    monkeypatch.setattr(preflight, "require", lambda *args: "fixture-proof")
    result = data_preparation.retry_blocked(store, tid, "B001", "retry-request-1", "admin")
    assert result["caseIds"] == ["B001"]
    assert "单独补跑" in result["scopeLabel"]
    again = data_preparation.retry_blocked(store, tid, "B001", "retry-request-1", "admin")
    assert again["id"] == result["id"]
    with quality.transaction(store) as db:
        run = db.execute("SELECT * FROM case_runs WHERE id=?", (result["id"],)).fetchone()
        assert json.loads(run["selection"]) == ["B001"]
        assert db.execute("SELECT 1 FROM qa_run_preflight WHERE run=?", (result["id"],)).fetchone()
    with pytest.raises(ValueError, match="不是数据准备阻塞"):
        data_preparation.retry_blocked(store, tid, "A001", "retry-request-2", "admin")


@pytest.mark.anyio
async def test_selected_blocked_preparations_create_independent_runs(platform, monkeypatch):
    from backend import data_preparation, preflight

    _, store = platform
    tid = _ticket(store, [
        _row("A001", "已就绪", "成功"), _row("B001", "数据阻塞一", "成功"),
        _row("C001", "数据阻塞二", "成功"),
    ])
    _awaiting_start(store, tid)
    with quality.transaction(store, True) as db:
        for code, title, state in (("A001", "已就绪", "ready"), ("B001", "数据阻塞一", "blocked"),
                                   ("C001", "数据阻塞二", "blocked")):
            db.execute(
                """INSERT INTO qa_data_preparation(ticket,attempt,code,title,state,reason,lease,recorded)
                   VALUES(?, 't1', ?, ?, ?, '缺少样本', 'old', 1)""", (tid, code, title, state),
            )
    monkeypatch.setattr(preflight, "require", lambda *args: "fixture-proof")
    runs = data_preparation.retry_blocked_many(store, tid, ["B001", "C001"], "bulk-request-1", "admin")
    assert len(runs) == 2
    assert [run["caseIds"] for run in runs] == [["B001"], ["C001"]]
    assert len({run["id"] for run in runs}) == 2
    assert all("单独补跑" in run["scopeLabel"] for run in runs)
    repeated = data_preparation.retry_blocked_many(store, tid, ["B001", "C001"], "bulk-request-1", "admin")
    assert [run["id"] for run in repeated] == [run["id"] for run in runs]
    with pytest.raises(ValueError, match="不是数据准备阻塞"):
        data_preparation.retry_blocked_many(store, tid, ["A001"], "bulk-request-2", "admin")


@pytest.mark.anyio
async def test_empty_model_output_has_actionable_error(monkeypatch):
    calls = 0

    async def empty(self, prompt, *, images=()):
        nonlocal calls
        calls += 1
        return json.loads(b"")

    monkeypatch.setattr(delivery_selection.CodexChat, "answer", empty)
    analyst = delivery_selection.SelectionAnalyst(object())
    with pytest.raises(ValueError, match="连续两次未返回"):
        await analyst.answer("fixture")
    assert calls == 2


@pytest.mark.anyio
async def test_empty_model_output_retries_once(monkeypatch):
    calls = 0

    async def recover(self, prompt, *, images=()):
        nonlocal calls
        calls += 1
        if calls == 1:
            return json.loads(b"")
        return {"items": [], "unmatched": []}

    monkeypatch.setattr(delivery_selection.CodexChat, "answer", recover)
    analyst = delivery_selection.SelectionAnalyst(object())
    assert await analyst.answer("fixture") == {"items": [], "unmatched": []}
    assert calls == 2


def test_model_cannot_reference_unapproved_or_unknown_cases():
    catalog = {
        "functions": [{"featureId": "F1", "featurePoint": "功能一", "caseIds": ["A1"]}],
        "cases": [{"code": "A1", "title": "已批准"}],
    }
    raw = {"items": [{
        "item_index": 0, "function_ids": ["F-NO"], "direct_case_ids": ["X999"],
        "regression_case_ids": ["A1"], "reason": "仅引用有效回归用例",
    }], "unmatched": []}
    # Guesses are ignored: an invalid function and an unmentioned case cannot run.
    result = delivery_selection.expand(catalog, "交付功能一", raw)
    assert result["executable"] is False and result["unmatched"][0]["index"] == 0
    # Explicitly mentioning a valid case code allows a direct match.
    explicit = delivery_selection.expand(catalog, "只补跑 A1 用例", {
        "items": [{"item_index": 0, "function_ids": ["F-NO"], "direct_case_ids": ["A1"],
                   "regression_case_ids": [], "reason": "清单明确指定 A1"}], "unmatched": []
    })
    assert explicit["executable"] is True
    assert [item["code"] for item in explicit["cases"]] == ["A1"]
    invalid = delivery_selection.expand(catalog, "未知交付", {
        "items": [{"item_index": 0, "function_ids": ["F-NO"], "direct_case_ids": ["X999"],
                   "regression_case_ids": [], "reason": "无"}], "unmatched": []
    })
    assert invalid["executable"] is False and invalid["unmatched"][0]["index"] == 0


def test_broad_model_guess_without_functions_is_blocked():
    catalog = {
        "functions": [{"featureId": "F1", "featurePoint": "线索", "caseIds": ["L1"]},
                      {"featureId": "F2", "featurePoint": "订单", "caseIds": ["O1"]}],
        "cases": [
            {"code": "L1", "title": "线索录入", "featureIds": ["F1"]},
            {"code": "O1", "title": "订单支付", "featureIds": ["F2"]},
        ],
    }
    raw = {"items": [{
        "item_index": 0, "function_ids": [], "direct_case_ids": ["L1", "O1"],
        "regression_case_ids": ["O1"], "reason": "猜测所有相关用例",
    }], "unmatched": []}
    result = delivery_selection.expand(catalog, "交付线索功能，订单以后提测", raw)
    assert result["executable"] is False and result["cases"] == []
    assert result["unmatched"][0]["text"] == "交付线索功能，订单以后提测"


@pytest.mark.anyio
async def test_scope_change_or_model_failure_never_creates_run(tmp_path, monkeypatch):
    from backend.store import Store
    store = Store(tmp_path / "data")
    rows = [_row("A001", "核心创建", "创建成功并回查", smoke=True)]
    tid = _ticket(store, rows)
    _awaiting_start(store, tid)
    # Create without scheduling so the test can simulate a concurrent case change.
    with quality.transaction(store, True) as db:
        sid = db.execute(
            """INSERT INTO qa_delivery_selections(
                 ticket,request_key,checklist,files,state,scope_signature,actor,created)
               VALUES(?,?,?,'[]','analyzing',?,'admin',?)""",
            (tid, "delivery-change", "模块一交付", delivery_selection.scope_signature(db, tid), quality.stamp()),
        ).lastrowid
    async def fake_ask(self, store_arg, profile, payload, images=()):
        with quality.transaction(store_arg, True) as db:
            db.execute("UPDATE ticket_cases SET definition=json_set(definition,'$.预期结果',json('[\"并发修改\"]')) WHERE ticket_id=? AND code='A001'", (tid,))
        return {"items": [{"item_index": 0, "function_ids": ["F1"], "direct_case_ids": [],
                           "regression_case_ids": [], "reason": "匹配"}], "unmatched": []}
    monkeypatch.setattr(delivery_selection.SelectionService, "ask", fake_ask)
    service = delivery_selection.SelectionService()
    await service._process(store, sid)
    with quality.transaction(store) as db:
        view = delivery_selection.get(db, tid, sid)
        assert view["state"] == "failed" and "发生变化" in view["error"]
        assert db.execute("SELECT count(*) FROM case_runs").fetchone()[0] == 0


def test_checklist_accepts_text_markdown_excel_and_image():
    import io
    from openpyxl import Workbook
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "本次交付"
    sheet.append(["功能", "交付说明"])
    sheet.append(["线索专业", "支持编辑、列表及导出"])
    stream = io.BytesIO()
    workbook.save(stream)
    workbook.close()
    text, records = delivery_selection.combine_checklist("补充：线索专业导入", [
        ("说明.md", "## 页面入口\n线索列表 → 编辑线索".encode()),
        ("交付清单.xlsx", stream.getvalue()),
        ("截图.png", b"\x89PNG\r\n\x1a\nfixture"),
    ])
    assert "补充：线索专业导入" in text and "线索列表 → 编辑线索" in text
    assert "线索专业 | 支持编辑、列表及导出" in text
    assert [item["kind"] for item in records] == ["document", "document", "image"]


def test_markdown_checklist_skips_layout_rows_and_normalizes_table_items():
    text = """【交付说明.md】
# 本期交付

| 模块 | 本期新增或修改 |
| --- | --- |
| 线索基础信息 | 新增专业字段，支持编辑和导出 |
| 首次跟进 | **新建线索**时同步登记首次跟进 |
| 线索列表 | 新增筛选条件 |

---
```
订单列表
```
"""
    assert delivery_selection.checklist_items(text) == [
        "线索基础信息：新增专业字段，支持编辑和导出",
        "首次跟进：新建线索时同步登记首次跟进",
        "线索列表：新增筛选条件",
        "订单列表",
    ]



def test_custom_codex_responses_profile_keeps_protocol_for_selection(tmp_path):
    from types import SimpleNamespace
    store = SimpleNamespace(directory=tmp_path, model_key=lambda *args: "fixture-key")
    execution = {
        "engine": "custom", "modelId": 4, "code": "deepseek-v4.1-flash", "effort": "",
        "protocol": "openai-responses", "baseUrl": "https://model.example.test/v1",
        "stageModels": {},
    }
    snapshot = delivery_selection.execution_snapshot(execution)
    assert snapshot["protocol"] == "openai-responses" and snapshot["baseUrl"] == execution["baseUrl"]
    profile = delivery_selection.profile_for(store, snapshot)
    assert profile.model == "deepseek-v4.1-flash" and profile.engine == "custom"
