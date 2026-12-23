"""AI text-to-defect intake, review, and manual verification without a test case."""

import asyncio
import json
from uuid import uuid4

import pytest

from test_defects import setup_ticket
from test_quality_workflow import HEADERS, authenticated
from test_roles import account, role

from backend import defect_analysis, issue_intake, quality


def model_result():
    return {
        "issues": [
            {
                "title": "多选跟进动作后只显示最后一个名称",
                "module": "写跟进",
                "severity": "严重",
                "severityReason": "多选内容不可见，影响跟进记录核对",
                "preconditions": "使用当前跟进人账号打开有效线索",
                "steps": "打开写跟进，在跟进动作中依次选择建立联系和确认意向",
                "expected": "选择框展示全部已选跟进动作名称",
                "actual": "选择框只展示一个动作并折叠其余动作",
                "data": "使用已有有效线索",
                "evidenceNote": "分别单选和多选各核对一次",
                "sourceText": "1、选择多个跟进动作后，选择框只显示一个名称",
            },
            {
                "title": "到访接待人显示内部 ID",
                "module": "写跟进",
                "severity": "待评估",
                "severityReason": "",
                "preconditions": "",
                "steps": "打开写跟进并选择已完成到访",
                "expected": "到访接待人显示当前跟进人姓名",
                "actual": "到访接待人显示一串内部 ID",
                "data": "",
                "evidenceNote": "",
                "sourceText": "2、选择已完成到访后，到访接待人显示的是 id 不是名称",
            },
        ],
        "ignored": [{"text": "以下是本次测试问题", "reason": "说明文字，不是独立缺陷"}],
    }


async def wait_ready(client, tid, sid):
    for _ in range(80):
        response = await client.get(f"/api/tickets/{tid}/issue-intakes/{sid}", headers=HEADERS)
        assert response.status_code == 200, response.text
        data = response.json()
        if data["state"] != "analyzing":
            return data
        await asyncio.sleep(0.02)
    raise AssertionError("文案缺陷识别未完成")


@pytest.mark.anyio
async def test_pasted_text_is_analyzed_and_created_as_pending_defects(platform, monkeypatch):
    client, store = platform
    await authenticated(client)
    tid, pid, eid = setup_ticket(store)
    root = f"/api/tickets/{tid}"
    seen = {}

    async def fake_ask(self, store_arg, profile, payload):
        seen.update(payload)
        return model_result()

    monkeypatch.setattr(issue_intake.IssueIntakeService, "ask", fake_ask)
    request_id = str(uuid4())
    source = "1、选择多个跟进动作后，选择框只显示一个名称\n2、选择已完成到访后，到访接待人显示的是 id 不是名称"
    created = await client.post(
        root + "/issue-intakes", headers=HEADERS,
        json={"requestId": request_id, "reporter": "测试提出人甲", "text": source},
    )
    assert created.status_code == 202, created.text
    first = created.json()
    assert first["state"] == "analyzing"
    repeated = await client.post(
        root + "/issue-intakes", headers=HEADERS,
        json={"requestId": request_id, "reporter": "测试提出人甲", "text": source},
    )
    assert repeated.status_code == 202 and repeated.json()["id"] == first["id"]
    changed = await client.post(
        root + "/issue-intakes", headers=HEADERS,
        json={"requestId": request_id, "reporter": "测试提出人甲", "text": source + "\n3、新增问题"},
    )
    assert changed.status_code == 409

    ready = await wait_ready(client, tid, first["id"])
    assert ready["state"] == "ready", ready
    assert seen["source_text"] == source
    assert seen["ticket"]["product"] == "goods"
    assert ready["profile"]["engine"] == "codex"
    drafts = ready["result"]["issues"]
    assert len(drafts) == 2
    assert drafts[0]["module"] == "写跟进" and drafts[0]["severity"] == "严重"
    assert drafts[1]["severity"] == "待评估"
    assert ready["result"]["ignored"][0]["text"] == "以下是本次测试问题"

    edited = [dict(drafts[0], title="多选跟进动作未完整回显"), drafts[1]]
    confirmed = await client.post(
        root + f"/issue-intakes/{first['id']}/confirm", headers=HEADERS,
        json={"items": edited},
    )
    assert confirmed.status_code == 200, confirmed.text
    result = confirmed.json()
    assert len(result["issues"]) == 2 and result["alreadyConfirmed"] is False

    book = (await client.get(root + "/quality")).json()
    assert len(book["issues"]) == 2
    created_issue = next(item for item in book["issues"] if item["id"] == result["issues"][0]["id"])
    assert created_issue["state"] == "draft"
    assert created_issue["ai"] is True and created_issue["manual"] is True
    assert created_issue["manualVerify"] is True and created_issue["manualCase"] is False
    assert created_issue["sources"] == []
    assert created_issue["record"]["module"] == "写跟进"
    assert created_issue["record"]["title"] == "多选跟进动作未完整回显"
    assert created_issue["record"]["sourceText"].startswith("1、选择多个跟进动作")
    assert created_issue["record"]["origin"] == "ai-text"
    assert created_issue["record"]["reporter"] == "测试提出人甲"
    assert created_issue["number"].startswith(f"QA-{tid:04d}-")
    assert len(book["retests"]) == 0
    exported = (await client.get(root + "/casework/export/defects")).json()["bugs"]
    assert {bug["提出人"] for bug in exported} == {"测试提出人甲"}

    again = await client.post(
        root + f"/issue-intakes/{first['id']}/confirm", headers=HEADERS,
        json={"items": edited},
    )
    assert again.status_code == 200 and again.json()["alreadyConfirmed"] is True
    assert again.json()["issues"] == result["issues"]
    assert len((await client.get(root + "/quality")).json()["issues"]) == 2

    iid = created_issue["id"]
    issue_path = root + f"/issues/{iid}"

    async def action(name, expected=200, **fields):
        current = next(row for row in (await client.get(root + "/quality")).json()["issues"] if row["id"] == iid)
        response = await client.post(
            issue_path, headers=HEADERS,
            json={"action": name, "revision": current["revision"], **fields},
        )
        assert response.status_code == expected, response.text

    await action("confirm")
    await action("assign", handler="张三")
    await action("handle", resolution="修复多选回显逻辑")
    blocked = await client.post(
        issue_path + "/retests", headers=HEADERS,
        json={
            "requestId": str(uuid4()), "scope": "多选回显", "revision": 3,
            "targets": [{"productId": pid, "version": "v1.1", "environmentIds": [eid]}],
        },
    )
    assert blocked.status_code == 409 and "人工复测" in blocked.text
    await action("manualVerify", remark="人工复测通过")
    await action("close")
    await action("reopen")
    reopened = next(row for row in (await client.get(root + "/quality")).json()["issues"] if row["id"] == iid)
    assert reopened["state"] == "assigned"


@pytest.mark.anyio
async def test_intake_failure_validation_and_empty_model_result(platform, monkeypatch):
    client, store = platform
    await authenticated(client)
    tid, _, _ = setup_ticket(store)
    root = f"/api/tickets/{tid}"

    async def failing(self, store_arg, profile, payload):
        raise ValueError("模型暂不可用")

    monkeypatch.setattr(issue_intake.IssueIntakeService, "ask", failing)
    missing_reporter = await client.post(
        root + "/issue-intakes", headers=HEADERS,
        json={"requestId": str(uuid4()), "text": "1、缺少提出人"},
    )
    assert missing_reporter.status_code == 422
    created = await client.post(
        root + "/issue-intakes", headers=HEADERS,
        json={"requestId": str(uuid4()), "reporter": "测试提出人甲", "text": "1、提交订单后未记录来源"},
    )
    assert created.status_code == 202
    failed = await wait_ready(client, tid, created.json()["id"])
    assert failed["state"] == "failed" and "模型暂不可用" in failed["error"]
    assert (await client.get(root + "/quality")).json()["issues"] == []
    can_confirm = await client.post(
        root + f"/issue-intakes/{created.json()['id']}/confirm", headers=HEADERS,
        json={"items": [{
            "title": "标题", "steps": "步骤", "expected": "预期", "actual": "实际",
        }]},
    )
    assert can_confirm.status_code == 409

    async def empty(self, store_arg, profile, payload):
        return {"issues": [], "ignored": [{"text": "仅备注", "reason": "不是缺陷"}]}

    monkeypatch.setattr(issue_intake.IssueIntakeService, "ask", empty)
    empty_created = await client.post(
        root + "/issue-intakes", headers=HEADERS,
        json={"requestId": str(uuid4()), "reporter": "测试提出人甲", "text": "仅备注"},
    )
    empty_ready = await wait_ready(client, tid, empty_created.json()["id"])
    assert empty_ready["state"] == "ready"
    assert empty_ready["result"]["issues"] == []
    assert empty_ready["result"]["ignored"][0]["reason"] == "不是缺陷"
    bad_confirm = await client.post(
        root + f"/issue-intakes/{empty_created.json()['id']}/confirm", headers=HEADERS,
        json={"items": [{"title": "只有标题"}]},
    )
    assert bad_confirm.status_code == 422
    assert (await client.get(root + "/quality")).json()["issues"] == []


@pytest.mark.anyio
async def test_intake_personal_owner_access_and_recovery(platform, monkeypatch):
    client, store = platform
    await authenticated(client)
    tid, _, _ = setup_ticket(store)
    root = f"/api/tickets/{tid}"

    async def fake_ask(self, store_arg, profile, payload):
        return model_result()

    monkeypatch.setattr(issue_intake.IssueIntakeService, "ask", fake_ask)
    owner_id, owner = await account(client, "intake-owner", await role(client, "文案本人", ["my-tickets"]))
    other_id, other = await account(client, "intake-other", await role(client, "文案非本人", ["my-tickets"]))
    (await client.put(root + "/submitter", headers=HEADERS, json={"accountId": owner_id})).raise_for_status()
    (await client.post("/api/auth/login", headers=HEADERS, json=owner)).raise_for_status()
    created = await client.post(
        root + "/issue-intakes", headers=HEADERS,
        json={"requestId": str(uuid4()), "reporter": "测试提出人甲", "text": "1、写跟进多选回显错误"},
    )
    assert created.status_code == 202, created.text
    ready = await wait_ready(client, tid, created.json()["id"])
    assert ready["state"] == "ready"
    confirmed = await client.post(
        root + f"/issue-intakes/{ready['id']}/confirm", headers=HEADERS,
        json={"items": ready["result"]["issues"]},
    )
    assert confirmed.status_code == 200, confirmed.text

    await authenticated(client)
    (await client.put(root + "/submitter", headers=HEADERS, json={"accountId": owner_id})).raise_for_status()
    (await client.post("/api/auth/login", headers=HEADERS, json=other)).raise_for_status()
    denied = await client.post(
        root + "/issue-intakes", headers=HEADERS,
        json={"requestId": str(uuid4()), "reporter": "测试提出人甲", "text": "1、无权提交"},
    )
    assert denied.status_code == 404
    assert (await client.get(root + f"/issue-intakes/{ready['id']}", headers=HEADERS)).status_code == 404

    with quality.transaction(store, True) as db:
        sid = db.execute(
            """INSERT INTO qa_issue_intakes(ticket,request_key,text,state,actor,created)
               VALUES(?,?,'遗留分析','analyzing','admin',?)""",
            (tid, str(uuid4()), quality.stamp()),
        ).lastrowid
    issue_intake.recover(store)
    with quality.transaction(store) as db:
        restored = issue_intake.get(db, tid, sid)
    assert restored["state"] == "failed" and "服务重启" in restored["error"]


def test_model_output_is_bounded_and_invalid_severity_downgrades_to_pending():
    normalized = issue_intake.normalize_result({
        "issues": [
            {"title": "只给现象", "severity": "严重", "severityReason": "",
             "actual": "实际错误", "steps": "", "sourceText": "原始文案", "extra": "ignored"},
            {"title": "无步骤", "severity": "未知", "actual": "错误", "sourceText": "原始文案2"},
        ],
        "ignored": [{"text": "说明", "reason": "非缺陷"}],
    }, "整段原始文案")
    first = normalized["issues"][0]
    assert first["severity"] == "待评估" and first["severityReason"] == ""
    assert first["steps"] == "原始文案"
    assert "extra" not in first
    assert normalized["issues"][1]["severity"] == "待评估"
    assert normalized["ignored"] == [{"text": "说明", "reason": "非缺陷"}]


@pytest.mark.anyio
async def test_malformed_model_json_is_retried_once(monkeypatch):
    calls = 0

    async def recover(self, prompt, *, images=()):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise json.JSONDecodeError("bad", "", 0)
        return {"issues": [], "ignored": []}

    monkeypatch.setattr(defect_analysis.CodexChat, "answer", recover)
    analyst = issue_intake.IssueIntakeAnalyst(object())
    assert await analyst.answer("fixture") == {"issues": [], "ignored": []}
    assert calls == 2


def test_ai_profile_prefers_configured_api_model_then_platform_assistant(tmp_path, monkeypatch):
    from types import SimpleNamespace

    execution = {
        "engine": "custom", "protocol": "openai-responses",
        "baseUrl": "https://model.example.test/v1", "modelId": 4,
        "code": "deepseek-v4.1-flash", "effort": "high",
    }
    store = SimpleNamespace(directory=tmp_path, model_key=lambda *args: "fixture-key")
    direct = issue_intake.profile_for(store, execution)
    assert direct.engine == "custom" and direct.model == "deepseek-v4.1-flash"

    assistant = SimpleNamespace(model="deepseek-v4.1-flash")
    monkeypatch.setattr(issue_intake.chat_executor, "resolve", lambda store: assistant)
    fallback_store = SimpleNamespace(directory=tmp_path, model_key=lambda *args: None)
    assert issue_intake.profile_for(fallback_store, execution) is assistant

    other_assistant = SimpleNamespace(model="other-model")
    monkeypatch.setattr(issue_intake.chat_executor, "resolve", lambda store: other_assistant)
    local = issue_intake.profile_for(fallback_store, {"engine": "codex", "code": "gpt-codex", "effort": "high"})
    assert isinstance(local, defect_analysis.LocalAnalystProfile)
    assert local.model == "gpt-codex" and local.effort == "high"

    def unavailable(store):
        raise issue_intake.chat_executor.ChatUnavailable("未登录")

    monkeypatch.setattr(issue_intake.chat_executor, "resolve", unavailable)
    local = issue_intake.profile_for(fallback_store, {"engine": "codex", "code": "gpt-codex", "effort": "high"})
    assert isinstance(local, defect_analysis.LocalAnalystProfile)
    assert local.model == "gpt-codex" and local.effort == "high"
