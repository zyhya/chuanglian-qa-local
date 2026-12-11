"""Cover repository supplementation and its separation from the defect workflow."""

import asyncio
from threading import Barrier, Event

import pytest
from test_defects import automatic, setup_ticket
from test_quality_workflow import HEADERS, authenticated
from test_roles import account, role

from backend import casework, defect_analysis, quality


REPOSITORY = "https://git.example.test/product.git"


async def defects_for(client, root):
    return (await client.get(root + "/quality")).json()["issues"]


async def assign(client, root, issue):
    url = root + "/issues/" + str(issue["id"])
    for change in ({"action": "confirm"}, {"action": "assign", "handler": "测试处理人"}):
        (await client.post(url, json=change, headers=HEADERS)).raise_for_status()
    return url


def source_result(ref):
    commit = ref if ref == "a" * 40 else "b" * 40
    return commit, "main" if not ref else ref if ref != commit else "", [
        {"path": "goods.py", "lines": {"7": "return old_count"}}
    ]


def model_fixture(client, monkeypatch):
    model = client._transport.app.state.defect_analysis.model

    async def available():
        return ""

    async def answer(prompt):
        assert REPOSITORY not in prompt
        return {
            "overview": "保存新库存后，查询分支读取库存字段。",
            "summary": "查询分支读取旧值。",
            "locations": [
                {"path": "goods.py", "line": 7, "reason": "读取旧库存"},
                {"path": "unknown.py", "line": 9, "reason": "不在片段中"},
            ],
            "solution": "使用更新后的库存值。",
            "checks": "保存后按商品编号重新查询。",
        }

    monkeypatch.setattr(model, "unavailable", available)
    monkeypatch.setattr(model, "answer", answer)
    return model


@pytest.mark.anyio
@pytest.mark.parametrize("requested", ["", "release/v1.2", "a" * 40])
async def test_missing_repository_reads_version_before_saving(platform, monkeypatch, requested):
    client, store = platform
    await authenticated(client)
    tid, _, _ = setup_ticket(store)
    automatic(store, tid)
    root = f"/api/tickets/{tid}"
    issue, = await defects_for(client, root)
    analysis_url = root + f"/issues/{issue['id']}/analyses"
    request = {"gitRepo": REPOSITORY, "gitRef": requested, "revision": issue["revision"]}
    assert (await client.post(analysis_url, headers=HEADERS, json=request)).status_code == 409
    path = await assign(client, root, issue)
    before, = await defects_for(client, root)
    request["revision"] = before["revision"]
    ticket_before = (await client.get(root)).json()

    async def analyze(**overrides):
        return await client.post(analysis_url, headers=HEADERS, json=request | overrides)

    assert (await analyze(revision=before["revision"] + 1)).status_code == 409
    assert (await analyze(gitRepo="https://account:password@git.example.test/product.git")).status_code == 409
    assert (await analyze(gitRef="--bad-ref")).status_code == 409

    def unreachable(*_):
        raise ValueError("Git 读取失败")

    monkeypatch.setattr(defect_analysis, "read_source", unreachable)
    assert (await analyze()).status_code == 409
    assert not (await client.get(root)).json().get("gitRepo")
    assert (await client.get(analysis_url)).json() == []

    account_id, personal = await account(client, "repository-owner", await role(client, "提测成员", ["my-tickets"]))
    await client.post("/api/auth/login", headers=HEADERS, json=personal)
    assert (await analyze()).status_code == 404
    await authenticated(client)
    (await client.put(root + "/submitter", headers=HEADERS, json={"accountId": account_id})).raise_for_status()
    await client.post("/api/auth/login", headers=HEADERS, json=personal)

    def source(url, ref, _facts):
        assert (url, ref) == (REPOSITORY, requested)
        return source_result(ref)

    monkeypatch.setattr(defect_analysis, "read_source", source)
    model = model_fixture(client, monkeypatch)
    available = model.unavailable

    async def unavailable():
        return "模型暂不可用"

    monkeypatch.setattr(model, "unavailable", unavailable)
    failed = await analyze()
    assert failed.status_code == 409 and "模型暂不可用" in failed.text
    detail = await client.get(root)
    detail.raise_for_status()
    ticket_after = detail.json()
    assert (ticket_after["gitRepo"], ticket_after["gitRef"]) == (REPOSITORY, requested)
    for field in ("updated", "status", "acceptance"):
        assert ticket_after[field] == ticket_before[field]
    assert (await defects_for(client, root)) == [before]
    assert (await client.get(analysis_url)).json() == []

    monkeypatch.setattr(model, "unavailable", available)
    assert (await analyze(gitRepo="https://git.example.test/different.git")).status_code == 409
    retried = await client.post(analysis_url, headers=HEADERS, json={"revision": before["revision"]})
    retried.raise_for_status()
    result = retried.json()
    assert result["requested"] == requested
    assert result["defaultBranch"] == (requested == "")
    assert result["commit"] == source_result(requested)[0]
    assert result["actor"] == "repository-owner" and result["overview"]
    assert result["locations"] == [{"path": "goods.py", "line": 7, "reason": "读取旧库存"}]
    assert (await defects_for(client, root)) == [before]
    (await client.post(path, headers=HEADERS, json={
        "action": "handle", "resolution": "人工修复已登记", "fixVersion": "v2", "revision": before["revision"],
    })).raise_for_status()
    assert (await defects_for(client, root))[0]["state"] == "ready"


@pytest.mark.anyio
async def test_readable_repository_is_saved_when_no_source_can_be_analyzed(platform, monkeypatch):
    client, store = platform
    await authenticated(client)
    tid, _, _ = setup_ticket(store)
    automatic(store, tid)
    root = f"/api/tickets/{tid}"
    issue, = await defects_for(client, root)
    path = await assign(client, root, issue)
    assigned, = await defects_for(client, root)
    monkeypatch.setattr(defect_analysis, "read_source", lambda *_: ("b" * 40, "main", []))
    response = await client.post(path + "/analyses", headers=HEADERS, json={
        "revision": assigned["revision"], "gitRepo": REPOSITORY,
    })
    assert response.status_code == 409 and "没有可供核对的业务源码" in response.text
    assert (await client.get(root)).json()["gitRepo"] == REPOSITORY
    assert (await client.get(path + "/analyses")).json() == []


@pytest.mark.anyio
@pytest.mark.parametrize("second_ref", ["release/one", "release/two"])
async def test_two_defects_cannot_overwrite_repository(platform, monkeypatch, second_ref):
    client, store = platform
    await authenticated(client)
    tid, _, _ = setup_ticket(store)
    raw = automatic(store, tid)
    with quality.transaction(store, True) as db:
        casework.persist(db, tid, 0, {"defects": [raw | {
            "缺陷编号": "QA-0002-BUG-002", "用例编号": "C2", "标题": "第二个缺陷",
        }]})
    root = f"/api/tickets/{tid}"
    for issue in await defects_for(client, root):
        await assign(client, root, issue)
    first, second = await defects_for(client, root)
    model_fixture(client, monkeypatch)
    barrier = Barrier(2)

    def source(_url, ref, _facts):
        barrier.wait(timeout=5)
        return source_result(ref)

    monkeypatch.setattr(defect_analysis, "read_source", source)
    results = await asyncio.gather(*(
        client.post(f"{root}/issues/{issue['id']}/analyses", headers=HEADERS, json={
            "revision": issue["revision"], "gitRepo": REPOSITORY, "gitRef": ref,
        })
        for issue, ref in ((first, "release/one"), (second, second_ref))
    ))
    same = second_ref == "release/one"
    assert sorted(response.status_code for response in results) == [200, 200 if same else 409]
    original = (await client.get(root)).json()
    assert original["gitRepo"] == REPOSITORY
    successes = [response.json() for response in results if response.is_success]
    assert {result["requested"] for result in successes} == {original["gitRef"]}
    assert (await defects_for(client, root)) == [first, second]


@pytest.mark.anyio
async def test_issue_changed_during_repository_read_does_not_save(platform, monkeypatch):
    client, store = platform
    await authenticated(client)
    tid, _, _ = setup_ticket(store)
    automatic(store, tid)
    root = f"/api/tickets/{tid}"
    issue, = await defects_for(client, root)
    path = await assign(client, root, issue)
    before, = await defects_for(client, root)
    model_fixture(client, monkeypatch)
    loop = asyncio.get_running_loop()
    reading, proceed = asyncio.Event(), Event()

    def source(_url, ref, _facts):
        loop.call_soon_threadsafe(reading.set)
        assert proceed.wait(timeout=5)
        return source_result(ref)

    monkeypatch.setattr(defect_analysis, "read_source", source)
    request = asyncio.create_task(client.post(path + "/analyses", headers=HEADERS, json={
        "revision": before["revision"], "gitRepo": REPOSITORY,
    }))
    try:
        await asyncio.wait_for(reading.wait(), timeout=5)
        (await client.post(path, headers=HEADERS, json={
            "action": "handle", "resolution": "已人工登记修复", "revision": before["revision"],
        })).raise_for_status()
    finally:
        proceed.set()
    assert (await request).status_code == 409
    assert not (await client.get(root)).json().get("gitRepo")
    assert (await client.get(path + "/analyses")).json() == []
