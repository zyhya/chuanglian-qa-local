import json
import sqlite3
from io import BytesIO
from uuid import uuid4

import pytest
from PIL import Image

from backend import quality, ticket_chat
from backend.chat_codex import ChatUnavailable
from test_casework import HEADERS, fields, login
from test_roles import account, role


class FakeCodex:
    def __init__(self):
        self.prompts = []
        self.images = []
        self.issue = ""
        self.failure = None
        self.checks = 0

    async def unavailable(self):
        self.checks += 1
        return self.issue

    async def answer(self, prompt, *, images=()):
        self.prompts.append(json.loads(prompt))
        self.images.append(list(images))
        if self.failure:
            raise self.failure
        return {"answer": "已核对本单记录。token: demo-value", "sources": ["details", "report", "other-ticket", "report"]}


def fixture_ticket(store, title, **overrides):
    project = store.save_entry("projects", {"name": title + "所属项目", "enabled": True})
    return store.create(str(uuid4()), fields(project) | {"title": title} | overrides)


def message(question):
    return {"requestId": str(uuid4()), "question": question}


@pytest.mark.anyio
async def test_chat_attachments_stay_with_the_turn_and_its_audience(platform):
    client, store = platform
    chat = client._transport.app.state.ticket_chat
    fake = chat.codex = FakeCodex()
    await login(client)
    reader_role = await role(client, "图片验收提测人", ["my-tickets"])
    owner_id, owner = await account(client, "image-owner", reader_role)
    next_id, next_owner = await account(client, "image-next-owner", reader_role)
    ticket = fixture_ticket(store, "图片对话", submitterId=owner_id)
    team = f"/api/tickets/{ticket['id']}/ai-chat"
    personal = f"/api/submitter/tickets/{ticket['id']}/ai-chat"
    picture = BytesIO()
    Image.new("RGB", (12, 12), "red").save(picture, format="PNG")
    png = picture.getvalue()
    draft = {"message": json.dumps(message(""))}
    upload = [("image", ("截图.png", png, "application/octet-stream"))]

    posted = (await client.post(team, headers=HEADERS, data=draft, files=upload)).raise_for_status().json()
    attachment, = posted["images"]
    assert posted["question"] == "" and attachment["name"] == "截图.png"
    assert (await client.post(team, headers=HEADERS, data=draft, files=upload)).json() == posted
    assert (await client.post(team, headers=HEADERS, data=draft, files=[
        ("image", ("另一张.png", png, "image/png")),
    ])).status_code == 409
    assert await chat.run_next()
    assert fake.images == [[("image/png", png)]]
    assert fake.prompts[0]["当前消息图片数量"] == 1
    assert (await client.get(team)).json()["turns"][0]["images"] == [attachment]
    resource = f"/images/{attachment['id']}"
    preview = (await client.get(team + resource)).raise_for_status()
    assert preview.content == png and preview.headers["content-type"] == "image/png"
    assert preview.headers["cache-control"] == "private, no-store"
    assert (await client.post(team, headers=HEADERS, data=draft, files=[
        ("image", ("伪造截图.png", b"\x89PNG\r\n\x1a\n<html>", "image/png")),
    ])).status_code == 422
    assert (await client.post(team, headers=HEADERS, json=message("  "))).status_code == 422

    await client.post("/api/auth/login", headers=HEADERS, json=owner)
    assert (await client.get(team + resource)).status_code == 403
    assert (await client.get(personal + resource)).status_code == 404
    private = (await client.post(personal, headers=HEADERS, data=draft, files=upload)).raise_for_status().json()
    private_resource = f"/images/{private['images'][0]['id']}"
    assert (await client.get(personal + private_resource)).content == png
    await login(client)
    assert (await client.get(team + private_resource)).status_code == 404
    (await client.put(f"/api/tickets/{ticket['id']}/submitter", headers=HEADERS,
                      json={"accountId": next_id})).raise_for_status()
    await client.post("/api/auth/login", headers=HEADERS, json=next_owner)
    assert (await client.get(personal + private_resource)).status_code == 404
    await client.post("/api/auth/login", headers=HEADERS, json=owner)
    assert (await client.get(personal + private_resource)).status_code == 404


@pytest.mark.anyio
async def test_authorized_collaboration_and_read_only_ticket_context(platform):
    client, store = platform
    chat = client._transport.app.state.ticket_chat
    fake = chat.codex = FakeCodex()
    first = fixture_ticket(store, "订单保存", scope="确认订单保存\n密码=NEVER-SEND")
    _, lease = store.claim()
    store.finish(first["id"], lease, "failed", {"note": "诊断 PRIVATE-RUNTIME-NOTE", "files": [],
                 "counts": {"total": 1, "failed": 1, "passed": 0, "blocked": 0, "pending": 0}}, {},
                 pack={"cases": [{"用例编号": "C001", "用例标题": "保存同一订单", "预期结果": "订单可回查"}]})
    second = fixture_ticket(store, "另一单的保密内容")
    with quality.transaction(store, True) as db:
        db.execute("UPDATE ticket_cases SET outcome=? WHERE ticket_id=? AND code='C001'",
                   (json.dumps({"status": "未通过", "actual_result": "回查返回空列表", "raw": "PRIVATE-RAW"}), first["id"]))
    original = store.all()
    path = f"/api/tickets/{first['id']}/ai-chat"
    other_path = f"/api/tickets/{second['id']}/ai-chat"
    question = message("C001 为什么失败？ Authorization: Bearer DO-NOT-FORWARD")
    assert (await client.get(path)).status_code == 401
    await login(client)
    _, qa = await account(client, "qa-chat", await role(client, "业务 QA", ["tickets"]))
    _, submitter = await account(client, "submit-chat", await role(client, "仅提测", ["my-tickets"]))
    assert (await client.post(path, json=question)).status_code == 403
    response = await client.post(path, headers=HEADERS, json=question)
    assert response.status_code == 202
    queued = response.json()
    assert queued["status"] == "queued" and queued["author"] == "管理员"
    assert (await client.post(path, headers=HEADERS, json=question)).json() == queued
    assert (await client.post(path, headers=HEADERS, json=question | {"question": "换一个问题"})).status_code == 409
    assert (await client.post(path, headers=HEADERS, json=message("并发问题"))).status_code == 409
    assert await chat.run_next()
    prompt, = fake.prompts
    assert prompt["本单资料"]["cases"][0]["actual_result"] == "回查返回空列表"
    assert prompt["本单资料"]["report"]["结果计数"]["failed"] == 1
    transmitted = json.dumps(prompt, ensure_ascii=False)
    assert all(secret not in transmitted for secret in (
        "NEVER-SEND", "PRIVATE-RUNTIME-NOTE", "PRIVATE-RAW", "另一单的保密内容", "DO-NOT-FORWARD", "example.test",
    ))

    await client.post("/api/auth/login", headers=HEADERS, json=qa)
    turn, = (await client.get(path)).json()["turns"]
    assert turn["status"] == "answered" and "demo-value" not in turn["answer"]
    assert [source["section"] for source in turn["sources"]] == ["details", "report"]
    assert turn["sources"][1]["reportRef"] == "t1"
    assert (await client.get(other_path)).json()["turns"] == []
    assert (await client.post(path, headers=HEADERS, json=message("修复后优先复测哪条？"))).json()["author"] == "qa-chat"
    assert await chat.run_next()
    assert fake.prompts[-1]["近期对话"][0]["question"] == turn["question"]
    assert (await client.post(other_path, headers=HEADERS, json=message("有报告了吗？"))).status_code == 202
    assert await chat.run_next()
    assert "report" not in fake.prompts[-1]["本单资料"] and not fake.prompts[-1]["近期对话"]
    assert store.all() == original

    await client.post("/api/auth/login", headers=HEADERS, json=submitter)
    assert (await client.get(path)).status_code == 403
    assert (await client.post(path, headers=HEADERS, json=message("越过角色查看材料"))).status_code == 403


@pytest.mark.anyio
async def test_current_blocking_answer_uses_current_record_without_the_model(platform):
    client, store = platform
    await login(client)
    chat = client._transport.app.state.ticket_chat
    fake = chat.codex = FakeCodex()
    ticket = fixture_ticket(store, "历史单续跑")
    _, lease = store.claim()
    store.finish(ticket["id"], lease, "blocked", {
        "note": "用例覆盖需复核：用例 V12-F004 与本单测试类型不一致，请分开提测",
        "files": [],
    }, {}, pack={"cases": [{"用例编号": "OLD", "用例标题": "旧冒烟", "预期结果": "有样本"}],
                 "outcomes": [{"case_id": "OLD", "status": "阻塞", "reason": "旧样本不足"}]})
    path = f"/api/tickets/{ticket['id']}/ai-chat"
    sent = await client.post(path, headers=HEADERS, json=message("现在的执行状态为什么是已阻塞"))
    assert sent.status_code == 202
    assert await chat.run_next()
    turn = (await client.get(path)).json()["turns"][0]
    assert "V12-F004" in turn["answer"] and "测试类型校验" in turn["answer"]
    assert "旧样本" not in turn["answer"] and not fake.prompts
    assert [source["section"] for source in turn["sources"]] == ["details"]


@pytest.mark.anyio
async def test_restart_timeout_and_codex_unavailability_preserve_history(platform):
    client, store = platform
    chat = client._transport.app.state.ticket_chat
    fake = chat.codex = FakeCodex()
    path = f"/api/tickets/{fixture_ticket(store, '恢复场景')['id']}/ai-chat"
    await login(client)

    async def submit(question):
        result = await client.post(path, headers=HEADERS, json=message(question))
        result.raise_for_status()
        return result.json()

    await submit("排队中的问题")
    chat.claim()
    chat.recover()
    previous, = (await client.get(path)).json()["turns"]
    assert previous["status"] == "failed" and "重启" in previous["error"]
    assert previous["question"] == "排队中的问题"

    fake.failure = TimeoutError()
    await submit(previous["question"])
    assert await chat.run_next()
    assert "超时" in (await client.get(path)).json()["turns"][-1]["error"]
    fake.failure = ChatUnavailable("请恢复执行机登录。")
    await submit("再查一次")
    assert await chat.run_next()
    assert (await client.get(path)).json()["turns"][-1]["error"] == "请恢复执行机登录。"

    fake.issue = "Codex 隔离检查未通过。"
    assert (await client.post(path, headers=HEADERS, json=message("仍可阅读历史"))).status_code == 503
    history = (await client.get(path)).json()
    assert len(history["turns"]) == 3 and history["unavailable"] == fake.issue


@pytest.mark.anyio
async def test_personal_chat_is_scoped_to_current_owner_and_separates_conversation_history(platform):
    client, store = platform
    chat = client._transport.app.state.ticket_chat
    fake = chat.codex = FakeCodex()
    await login(client)
    owner_role = await role(client, "个人提测", ["my-tickets"])
    owner, credentials = await account(client, "ticket-owner", owner_role)
    other, other_credentials = await account(client, "next-owner", owner_role)
    _, inbox = await account(client, "notifications-only", await role(client, "消息角色", ["notifications"]))
    tid = fixture_ticket(store, "本人单", submitterId=owner)["id"]
    foreign_id = fixture_ticket(store, "他人单", submitterId=other)["id"]
    team = f"/api/tickets/{tid}/ai-chat"
    personal = f"/api/submitter/tickets/{tid}/ai-chat"
    foreign = f"/api/submitter/tickets/{foreign_id}/ai-chat"

    shared = message("管理员共享讨论")
    assert (await client.post(team, headers=HEADERS, json=shared)).status_code == 202
    await client.post("/api/auth/login", headers=HEADERS, json=credentials)
    assert (await client.get(personal)).json()["turns"] == []
    assert (await client.get(team)).status_code == 403
    checks = fake.checks
    assert (await client.get(foreign)).status_code == 404
    assert (await client.post(foreign, headers=HEADERS, json=message("尝试读取他人的单"))).status_code == 404
    assert fake.checks == checks
    assert (await client.post(personal, json=message("同源校验"))).status_code == 403
    own = message("本人提测的问题")
    queued = await client.post(personal, headers=HEADERS, json=own)
    assert queued.status_code == 202
    assert (await client.post(personal, headers=HEADERS, json=own)).json() == queued.json()
    assert (await client.post(personal, headers=HEADERS, json=message("同时发送"))).status_code == 409
    assert await chat.run_next()  # Team and personal requests can coexist on the same ticket.
    assert await chat.run_next()
    assert fake.prompts[-1]["本单资料"]["details"]["title"] == "本人单"
    assert fake.prompts[-1]["近期对话"] == []
    assert [turn["question"] for turn in (await client.get(personal)).json()["turns"]] == [own["question"]]

    assert (await client.post(personal, headers=HEADERS, json=message("继续追问"))).status_code == 202
    assert await chat.run_next()
    assert [turn["question"] for turn in fake.prompts[-1]["近期对话"]] == [own["question"]]
    await client.post("/api/auth/login", headers=HEADERS, json=inbox)
    assert (await client.get(personal)).status_code == 403
    assert (await client.post(personal, headers=HEADERS, json=message("没有我的提测菜单"))).status_code == 403

    await client.post("/api/auth/login", headers=HEADERS, json=credentials)
    assert (await client.post(personal, headers=HEADERS, json=message("归属变更前排队"))).status_code == 202
    await login(client)
    assert [turn["question"] for turn in (await client.get(team)).json()["turns"]] == [shared["question"]]
    response = await client.put(f"/api/tickets/{tid}/submitter", headers=HEADERS, json={"accountId": other})
    assert response.status_code == 200
    prompts = len(fake.prompts)
    assert await chat.run_next()
    assert len(fake.prompts) == prompts
    await client.post("/api/auth/login", headers=HEADERS, json=other_credentials)
    assert (await client.get(personal)).json()["turns"] == []
    assert (await client.post(personal, headers=HEADERS, json=message("新提测人的问题"))).status_code == 202
    await client.post("/api/auth/login", headers=HEADERS, json=credentials)
    assert (await client.get(personal)).status_code == 404
    assert (await client.post(personal, headers=HEADERS, json=message("归属变更后发送"))).status_code == 404


def test_existing_chat_history_migrates_to_team_audience():
    with sqlite3.connect(":memory:") as db:
        db.executescript("""
            CREATE TABLE ticket_chat_turns (
                id INTEGER PRIMARY KEY, ticket_id INTEGER NOT NULL, actor TEXT NOT NULL, author TEXT NOT NULL,
                request_key TEXT NOT NULL, question TEXT NOT NULL, created INTEGER NOT NULL, status TEXT NOT NULL,
                answer TEXT NOT NULL DEFAULT '', sources TEXT NOT NULL DEFAULT '[]', error TEXT NOT NULL DEFAULT '',
                UNIQUE(ticket_id,actor,request_key)
            );
            CREATE UNIQUE INDEX ticket_chat_active ON ticket_chat_turns(ticket_id) WHERE status IN ('queued','running');
            INSERT INTO ticket_chat_turns(ticket_id,actor,author,request_key,question,created,status,answer)
            VALUES(1,'admin','管理员','abc','原问题',1,'answered','原回复');
        """)
        ticket_chat.setup(db)
        ticket_chat.setup(db)
        assert db.execute("SELECT question,answer,audience FROM ticket_chat_turns").fetchall() == [("原问题", "原回复", "team")]
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='ticket_chat_active'").fetchone()
