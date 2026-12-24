import json
from contextlib import closing
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from backend import preflight, quality, review_preflight, workspace_read
from backend.approved_workflow import extend_smoke
from coverage_fixture import record_preflight, record_resolved_review

HEADERS = {"X-QA-Client": "workspace"}


async def authenticated(client):
    response = await client.post(
        "/api/auth/login",
        headers=HEADERS,
        json={"username": "admin", "password": "fixture-password"},
    )
    response.raise_for_status()


def product(store, project, name, terminal="web"):
    p = store.save_entry(
        "products",
        {"name": name, "description": "", "enabled": True, "projectId": project},
    )
    e = store.save_entry(
        "environments",
        {
            "name": name + "端",
            "productId": p["id"],
            "environment": "测试",
            "enabled": True,
            "terminal": terminal,
            "entry": "https://" + name + ".example.test",
            "device": "",
        },
    )
    store.save_entry(
        "environments",
        e,
        e["id"],
        login_changes=dict(
            additions=[
                dict(
                    username=name,
                    password="fixture-only-" + name,
                    role=name,
                    organization="",
                    environmentId=e["id"],
                )
            ],
            revision=0,
            removals=[],
        ),
    )
    return p["id"], e["id"]


def definition(code, title):
    return {
        "用例编号": code,
        "用例标题": title,
        "测试模块": "商品",
        "前置条件": "登录运营端",
        "操作步骤": "操作商品 QA-128，按编号重新查询",
        "预期结果": title + "结果与库存流水一致",
        "需求依据": "库存更新",
        "备注": "【冒烟】",
    }


def origin(store, project, p, e, rows, failed=None):
    created = store.create(
        str(uuid4()),
        {
            "projectId": project,
            "project": "商品平台",
            "owner": "QA",
            "title": "修复验证",
            "productId": p,
            "environmentIds": [e],
            "version": "1.0",
            "suite": "regression",
            "kind": "ui",
            "scope": "库存更新",
        },
    )
    tid = created["id"]
    job, lease = store.claim()
    assert job["id"] == tid
    outcomes = [
        {
            "case_id": d["用例编号"],
            "status": "未通过" if d["用例编号"] == failed else "已通过",
            "expected_result": d["预期结果"],
            "actual_result": "库存回查记录 QA-128",
            "evidence": ["readback.json"],
        }
        for d in rows
    ]
    record_resolved_review(store, tid)
    store.finish(
        tid,
        lease,
        "failed" if failed else "passed",
        {"note": "完成", "files": []},
        {},
        pack={"cases": rows, "outcomes": outcomes},
    )
    return tid, created["agentId"]


@pytest.mark.anyio
async def test_original_issue_and_cross_product_regression(platform, monkeypatch):
    client, store = platform
    await authenticated(client)
    project = store.save_entry(
        "projects", dict(name="商品平台", enabled=True, description="")
    )["id"]
    goods, web = product(store, project, "goods")
    stock, api = product(store, project, "stock")
    original = definition("C3", "业务结果回查")
    regular = [
        definition("C1", "单个商品上架"),
        definition("C2", "部分失败的数据一致性"),
    ]
    tid, agent = origin(store, project, goods, web, [original, *regular], "C3")
    # Matching codes across products are intentional and must never share state.
    other, _ = origin(store, project, stock, api, [definition("C3", "库存展示")])
    runner = client._transport.app.state.runner
    monkeypatch.setattr(
        runner, "profile_statuses", lambda: [{"id": agent, "status": "ready"}]
    )
    original_client = httpx.Client
    monkeypatch.setattr(
        preflight.httpx,
        "Client",
        lambda **opts: original_client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200)), **opts
        ),
    )

    async def post(path, body, status=200):
        response = await client.post("/api/" + path, headers=HEADERS, json=body)
        assert response.status_code == status, response.text
        return response.json()

    path = f"tickets/{tid}"

    async def make_suite(ticket, p, expected_codes):
        prefix = f"tickets/{ticket}/report-cases/t1"
        report = (await client.get("/api/" + prefix)).json()
        ids = (
            await post(
                prefix + "/save",
                {
                    "choices": {
                        r["code"]: r["signature"]
                        for r in report["cases"]
                        if r["code"] in expected_codes
                    },
                    "tags": ["库存更新"],
                },
            )
        )["ids"]
        sid = (
            await post(f"products/{p}/suites", {"name": "核心回归", "members": ids})
        )["id"]
        return sid, ids

    g_suite, members = await make_suite(tid, goods, ["C1", "C2"])
    s_suite, _ = await make_suite(other, stock, ["C3"])
    matches = await post(
        path + "/regression-suggestions", {"scope": "修复影响库存更新"}
    )
    assert {r["productId"] for r in matches} == {goods, stock}
    assert all("库存更新" in r["reason"] for r in matches)
    ticket = (await client.get("/api/" + path + "/report-cases/t1")).json()
    issue = (await post(path + "/issues", dict(ref="t1", code="C3")))["id"]
    assert (await post(path + "/issues", dict(ref="t1", code="C3")))["id"] == issue
    await post(path + "/issues", dict(ref="t1", code="C1"), 409)
    endpoint = f"{path}/issues/{issue}"
    await post(endpoint, dict(action="assign", handler="张三"), 409)
    await post(endpoint, dict(action="handle", resolution="修复"), 409)
    await post(endpoint, dict(action="confirm", external="TEAM-42"))
    await post(endpoint, dict(action="confirm"), 409)
    await post(endpoint, dict(action="handle", resolution="修复"), 409)
    await post(endpoint, dict(action="assign", handler="  "), 409)
    await post(endpoint, dict(action="assign", handler="张三", remark="跟进"))
    await post(endpoint, dict(action="assign", handler="张三"), 409)
    await post(endpoint, dict(action="assign", handler="李四", revision=1), 409)
    await post(endpoint, dict(action="assign", handler="李四", revision=2))
    await post(endpoint, dict(action="handle", resolution="   "), 409)
    await post(endpoint, dict(action="handle", resolution="已修复库存", fixVersion="1.1", remark="待验"))
    await post(endpoint, dict(action="close"), 409)
    await post(endpoint, dict(action="assign", handler="张三"), 409)
    groups = [
        {
            "productId": goods,
            "version": "1.1",
            "environmentIds": [web],
            "suiteIds": [g_suite],
            "revisionIds": [members[0]],
        },
        {
            "productId": stock,
            "version": "2.0",
            "environmentIds": [api],
            "suiteIds": [s_suite],
        },
    ]
    body = dict(requestId=str(uuid4()), scope="库存更新", targets=groups)
    await post(endpoint + "/retests", body, 409)
    for pid, eid in [(goods, web), (stock, api)]:
        checked = await post(
            "preflight",
            dict(
                projectId=project,
                productId=pid,
                environmentIds=[eid],
                agentId=agent,
                manual=[eid],
            ),
        )
        assert checked["ok"], checked
    wrong = dict(body, targets=[groups[0], dict(groups[1], environmentIds=[web])])
    await post(endpoint + "/retests", wrong, 409)
    rid = (await post(endpoint + "/retests", body, 202))["id"]
    assert (await post(endpoint + "/retests", body, 202))["id"] == rid
    await post(endpoint + "/retests", dict(body, scope="不同范围"), 409)
    # Change the suite after admission. Both original child manifests must stay frozen.
    await post(
        f"products/{goods}/suites",
        {"id": g_suite, "version": 1, "name": "核心回归", "members": [members[0]]},
    )
    await post(endpoint, dict(action="close"), 409)
    for pid, count, user in [(goods, 3, "goods"), (stock, 1, "stock")]:
        job, lease = store.claim()
        task = job["caseTask"]
        assert (job["id"], job["productId"], job["version"], len(task["cases"])) == (
            tid,
            pid,
            "1.1" if pid == goods else "2.0",
            count,
        )
        access = store.job_access(tid, task["targetGroup"])
        assert [a["username"] for a in access["testLogins"]] == [user]
        status = "已通过" if pid == goods else "未通过"
        outcomes = [
            dict(
                case_id=d["用例编号"],
                status=status,
                actual_result="按 QA-128 查询库存",
                expected_result=d["预期结果"],
                evidence=["inventory.json"],
            )
            for d in task["cases"]
        ]
        store.finish(
            tid,
            lease,
            "passed" if pid == goods else "failed",
            {"note": status, "files": []},
            {},
            pack={"outcomes": outcomes},
        )
    state = (await client.get("/api/" + path + "/quality")).json()
    batch = state["retests"][0]
    assert (batch["original"], batch["regression"], batch["overall"]) == (
        "已通过",
        "未通过",
        "未通过",
    )
    assert state["issues"][0]["state"] == "verified"
    assert batch["groups"][0]["items"][1]["sources"][0]["revision"] == members[0]
    new_ref = "b" + str(batch["groups"][1]["run"])
    # The original is fixed, but the extra regression product still has a failure.
    await post(endpoint, dict(action="close"))

    def acceptance():
        rows = workspace_read.tickets(
            store, 1, 10, "", None, False, include_progress=True
        )["items"]
        return next(row["acceptance"] for row in rows if row["id"] == tid)

    assert acceptance()["state"] == "review"
    assert acceptance()["outstanding"] == 1
    secondary = (await post(path + "/issues", dict(ref=new_ref, code="C3")))["id"]
    await post(f"{path}/issues/{secondary}", dict(action="confirm"))
    assert acceptance()["state"] == "repair"
    state = (await client.get("/api/" + path + "/quality")).json()
    assert [(i["id"], i["parent"], i["state"]) for i in state["issues"]] == [
        (secondary, issue, "open"),
        (issue, None, "closed"),
    ]
    assert (await client.get("/api/" + path + "/report-cases/t1")).json() == ticket
    await post(f"{path}/issues/{secondary}", dict(action="dismiss"))
    assert acceptance()["state"] == "manual"
    with closing(store.connect()) as db:
        assert (
            json.loads(
                db.execute(
                    "SELECT outcome FROM ticket_cases WHERE ticket_id=? AND code='C3'",
                    (tid,),
                ).fetchone()[0]
            )["status"]
            == "未通过"
        )


@pytest.mark.anyio
async def test_review_version_suite_freeze_and_requirement_gate(platform):
    client, store = platform
    await authenticated(client)
    project = store.save_entry(
        "projects", dict(name="QA", enabled=True, description="")
    )["id"]
    p, e = product(store, project, "review")
    d = definition("A", "更新库存")
    tid, agent = origin(store, project, p, e, [d])
    path = f"/api/tickets/{tid}"

    async def edit(action, rows):
        return await client.post(
            path + "/review", headers=HEADERS, json=dict(action=action, rows=rows)
        )

    async def row():
        return (await client.get(path + "/review")).json()["cases"][0]

    new = await row()
    code_token = {"code": "A", "token": new["token"]}
    assert (await edit("approve", [code_token])).is_success
    save_url = path + "/review/save"
    choice = {"choices": {"A": new["token"]}}
    v1 = (await client.post(save_url, headers=HEADERS, json=choice)).json()["ids"][0]
    assert (await client.post(save_url, headers=HEADERS, json=choice)).json()[
        "ids"
    ] == [v1]
    suite = (
        await client.post(
            f"/api/products/{p}/suites",
            headers=HEADERS,
            json=dict(name="冒烟", members=[v1]),
        )
    ).json()["id"]
    assert (
        await edit(
            "edit", [code_token | {"definition": d | {"预期结果": "重新查询库存总数"}}]
        )
    ).is_success
    newer = await row()
    assert newer["decision"] == "pending"
    assert (await edit("approve", [code_token])).status_code == 409
    assert (
        await client.post(save_url, headers=HEADERS, json=choice)
    ).status_code == 409
    run = await client.post(
        path + "/case-runs",
        headers=HEADERS,
        json=dict(requestId=str(uuid4()), mode="execute", caseIds=["A"]),
    )
    assert run.status_code == 409
    assert (await edit("approve", [dict(code="A", token=newer["token"])])).is_success
    v2 = (
        await client.post(
            save_url, headers=HEADERS, json={"choices": {"A": newer["token"]}}
        )
    ).json()["ids"][0]
    assert v1 != v2
    original = store.all()[0]
    fields = {
        k: original[k]
        for k in (
            "title",
            "projectId",
            "project",
            "suite",
            "kind",
            "owner",
            "scope",
            "version",
            "productId",
            "environmentIds",
        )
    }
    ticket = store.create(str(uuid4()), fields | {"suiteIds": [suite]})
    assert ticket["suiteInputs"][0]["revision"] == v1
    assert ticket["suiteInputs"][0]["definition"]["预期结果"] == d["预期结果"]
    with quality.transaction(store, True) as db:
        db.execute(
            "UPDATE requirement_reviews SET document=? WHERE ticket_id=?",
            (
                json.dumps(
                    {"reviewed": True, "questions": [{"id": "Q1", "status": "pending"}]}
                ),
                tid,
            ),
        )
    assert (await edit("approve", [])).status_code == 409


@pytest.mark.anyio
async def test_environment_proof_checks_auth_and_expires_on_changes(
    platform, monkeypatch
):
    client, store = platform
    await authenticated(client)
    project = store.save_entry(
        "projects", dict(name="核验", enabled=True, description="")
    )["id"]
    p, e = product(store, project, "access")
    agent = store.catalog(["agents"])["agents"][0]["id"]
    runner = client._transport.app.state.runner
    monkeypatch.setattr(
        runner, "profile_statuses", lambda: [dict(id=agent, status="ready")]
    )
    flags = {"valid": False}

    def gateway(req):
        if req.url.path == "/whoami":
            return httpx.Response(
                200 if flags["valid"] and "authorization" in req.headers else 401
            )
        assert "authorization" not in req.headers
        return httpx.Response(200)

    cls = httpx.Client
    monkeypatch.setattr(
        preflight.httpx,
        "Client",
        lambda **opts: cls(transport=httpx.MockTransport(gateway), **opts),
    )
    check = dict(projectId=project, productId=p, environmentIds=[e], agentId=agent)

    async def probe():
        return (await client.post("/api/preflight", headers=HEADERS, json=check)).json()

    assert (await probe())["checks"][1]["state"] == "manual"
    config = store.catalog(["environments"])["environments"][0]
    store.save_entry("environments", config | {"probePath": "/whoami"}, e)
    assert not (await probe())["ok"]
    flags["valid"] = True
    assert (await probe())["ok"]
    with quality.transaction(store) as db:
        assert preflight.require(db, project, p, [e], agent)
    store.save_entry("environments", config | {"probePath": "/new-id"}, e)
    with quality.transaction(store) as db, pytest.raises(ValueError, match="已变更"):
        preflight.require(db, project, p, [e], agent)
    with pytest.raises(ValueError):
        store.save_entry(
            "environments", config | {"probePath": "//other.example.test/me"}, e
        )
    monkeypatch.setattr(
        runner,
        "profile_statuses",
        lambda: [dict(id=agent, status="setup", reason="未登录")],
    )
    summary = await probe()
    assert not summary["ok"] and summary["checks"][0]["detail"] == "未登录"


def test_smoke_plus_suite_uses_reviewed_union():
    cases = [
        SimpleNamespace(
            case_id=id, module="库存", notes="【冒烟】" if id == "S" else ""
        )
        for id in ["S", "R", "X"]
    ]
    select = extend_smoke(
        lambda rows: [x for x in rows if x.notes.startswith("【冒烟】")], {"R"}
    )
    assert [x.case_id for x in select(cases)] == ["S", "R"]
    assert [x.case_id for x in select(cases, "R")] == ["R"]
    with pytest.raises(ValueError):
        select(cases, "X")


def test_duplicate_generated_case_keeps_suite_revision_and_coverage(tmp_path):
    from backend import coverage_audit
    from coverage_fixture import write

    root = tmp_path
    project = "qa-10"
    folder = root / "projects" / project
    (folder / "artifacts").mkdir(parents=True)
    (root / "scope.md").write_text("库存更新")
    contract = coverage_audit.build_contract(root, ["scope.md"])
    (folder / "artifacts/coverage_contract.json").write_text(json.dumps(contract))
    pin = definition("LIB-8", "可售库存") | {"预期结果": ["可售库存与流水一致"]}
    generated = pin | {"用例编号": "AI-1"}
    write(root, project, [generated, pin])
    rows = quality.merge_suite_design(
        root, project, [{"definition": pin}], contract, [generated, pin]
    )
    assert rows == [pin]
    audit = json.loads((folder / "artifacts/coverage_audit.json").read_text())
    assert audit["units"][0]["points"][0]["assertions"][0]["case_id"] == "LIB-8"
    assert audit["smoke"][0]["case_ids"] == ["LIB-8"]
    analysis = json.loads((folder / "artifacts/requirement_analysis.json").read_text())
    assert coverage_audit.validate(contract, audit, rows, root, analysis)["status"] == "passed"


@pytest.mark.anyio
async def test_missing_legacy_definition_must_be_supplemented(platform):
    client, store = platform
    await authenticated(client)
    proj = store.save_entry(
        "projects", dict(name="历史", enabled=True, description="")
    )["id"]
    pid, e = product(store, proj, "legacy")
    old = definition("L", "历史业务规则")
    tid, _ = origin(store, proj, pid, e, [old], "L")
    path = f"/api/tickets/{tid}/report-cases/t1"
    with quality.transaction(store, True) as db:
        db.execute(
            "UPDATE qa_report_cases SET rows=json_set(rows,'$[0].definition',NULL) WHERE ticket=?",
            (tid,),
        )
        db.execute(
            "UPDATE ticket_cases SET definition=? WHERE ticket_id=?",
            (quality.encode(old | {"预期结果": "后续版本不同"}), tid),
        )
    doc = (await client.get(path)).json()
    assert doc["cases"][0]["definition"] is None
    assert (
        await client.post(path + "/save", headers=HEADERS, json={"choices": {"L": ""}})
    ).status_code == 409
    assert (
        await client.post(
            path + "/definition", headers=HEADERS, json=dict(code="L", definition=old)
        )
    ).is_success
    doc = (await client.get(path)).json()
    assert doc["cases"][0]["supplemented"] and doc["cases"][0]["definition"] == old
    assert (
        await client.post(
            path + "/definition", headers=HEADERS, json=dict(code="L", definition=old)
        )
    ).status_code == 409
    assert (
        await client.post(
            path + "/save",
            headers=HEADERS,
            json={"choices": {"L": doc["cases"][0]["signature"]}},
        )
    ).is_success


@pytest.mark.anyio
async def test_incomplete_coverage_is_editable_without_replacing_the_approved_table(
    platform,
):
    client, store = platform
    await authenticated(client)
    project = store.save_entry(
        "projects", dict(name="评审", enabled=True, description="")
    )["id"]
    pid, eid = product(store, project, "coverage")
    original = definition("C1", "原验收规则")
    tid, _ = origin(store, project, pid, eid, [original])
    store.retry(tid, str(uuid4()))
    job, lease = store.claim()
    revised = original | {"预期结果": "需要确认的断言"}
    with quality.transaction(store, True) as db:
        quality.save_drafts(db, tid, [revised])
    assert quality.park(
        store, job, lease, store.directory / "review-root", [], "缺少库存边界覆盖"
    )
    path = f"/api/tickets/{tid}"
    review = (await client.get(path + "/review")).json()
    assert review["waiting"] and review["coverage"][-1]["gap"]
    assert review["cases"][0]["definition"] == revised
    with quality.transaction(store) as db:
        source = db.execute(
            "SELECT definition FROM ticket_cases WHERE ticket_id=?", (tid,)
        ).fetchone()
        assert json.loads(source[0]) == original
        with pytest.raises(ValueError, match="覆盖"):
            quality.gate(db, tid)
    response = await client.post(
        path + "/review", headers=HEADERS, json={"action": "revise", "rows": []}
    )
    assert response.is_success
    claimed, _ = store.claim()
    assert claimed["id"] == tid and claimed["reviewCheckpoint"] == "revise"


@pytest.mark.anyio
@pytest.mark.parametrize(("first_check", "summary_changed"), [
    ("passed", False), ("manual", False), ("failed", False), ("passed", True), ("stopped", False),
])
async def test_product_reply_review_hands_off_to_primary_execution(platform, first_check, summary_changed, monkeypatch):
    client, store = platform
    await authenticated(client)
    project = store.save_entry("projects", dict(name="交接", enabled=True, description=""))["id"]
    pid, eid = product(store, project, "handoff")
    reviewed = definition("C1", "已按答复复核库存")
    tid, _ = origin(store, project, pid, eid, [reviewed])
    checkpoint = f"qa-{tid}-12345678"
    owner = {"username": "preflight-owner", "password": "fixture-password"}
    account = (await client.post("/api/submitters", headers=HEADERS, json=owner | {"displayName": "提测人"})).json()["id"]
    (await client.put(f"/api/tickets/{tid}/submitter", headers=HEADERS, json={"accountId": account})).raise_for_status()
    with quality.transaction(store, True) as db:
        db.execute("""UPDATE tickets SET status='blocked',dispatchPhase='review',result=?
                      WHERE id=?""", (quality.encode({"note": "需求答疑仍待确认"}), tid))
        db.execute("UPDATE requirement_reviews SET run=? WHERE ticket_id=?", (checkpoint, tid))
        db.execute("INSERT INTO qa_review_context(ticket,coverage) VALUES(?,'[]')", (tid,))
        review_id = db.execute("SELECT max(id) FROM requirement_reviews WHERE ticket_id=?", (tid,)).fetchone()[0]
    response = await client.post(f"/api/tickets/{tid}/requirement-qa/submit-review", headers=HEADERS,
                                 json={"requestId": str(uuid4())})
    response.raise_for_status()
    job, lease = store.claim()
    assert job["caseTask"]["mode"] == "design"
    store.save_design(tid, lease, [reviewed], review_id)
    if summary_changed:
        with quality.transaction(store, True) as db:
            batch = job["caseTask"]["id"]
            db.execute("INSERT INTO execution_workspaces(ticket,ref,directory) VALUES(?,?,?)", (tid, f"b{batch}", checkpoint))
            newer = db.execute("""INSERT INTO requirement_reviews(ticket_id,run,digest,document,created)
                SELECT ticket_id,?,'different-summary',json_set(document,'$.summary','更新了摘要'),created
                FROM requirement_reviews WHERE id=? RETURNING id""",
                (f"qa-{tid}-87654321", review_id)).fetchone()[0]
            db.execute("INSERT INTO pending_case_review VALUES(?,?)", (tid, newer))
    record_preflight(store, tid)
    assert store.finish(tid, lease, "passed", {"note": "评审通过"}, {})
    assert store.claim() is None
    waiting = (await client.get(f"/api/tickets/{tid}")).json()["reviewPreflight"]
    assert waiting["state"] == "awaiting_start" and not review_preflight.run_next(store, None)
    started = await client.post(f"/api/tickets/{tid}/review-preflight", headers=HEADERS,
                                json={"revision": waiting["revision"]})
    assert started.status_code == 202
    calls = []
    def inspect(_, runner, body, *, manual_fingerprint):
        with quality.transaction(store) as db:
            _, fingerprint = preflight.context(db, project, pid, [eid], body["agentId"])
        calls.append(body["manual"])
        if first_check == "stopped":
            row = workspace_read.tickets(store, 1, 10, "", None, False, include_progress=True)["items"][0]
            assert store.stop(tid, row["stopTarget"]) == []
        state = ("passed" if first_check == "stopped" else first_check) if len(calls) == 1 else (
            "manual" if first_check == "manual" and (body["manual"] != [eid] or fingerprint != manual_fingerprint) else "passed"
        )
        return {"ok": state == "passed", "fingerprint": fingerprint, "checks": [
            {"id": eid, "name": "测试端", "state": state, "detail": "夹具检查结果"},
        ]}
    monkeypatch.setattr(preflight, "inspect", inspect)
    assert review_preflight.run_next(store, None)
    assert calls == [[]]
    (await client.post("/api/auth/login", headers=HEADERS, json=owner)).raise_for_status()
    inbox = "/api/submitter/notifications"
    detail = f"/api/tickets/{tid}"
    if first_check == "stopped":
        assert store.claim() is None
        assert (await client.get(detail)).json().get("reviewPreflight") is None
        assert (await client.get(inbox)).json() == {"items": [], "unread": 0}
        return
    if first_check != "passed":
        current = (await client.get(detail)).json()
        check = current["reviewPreflight"]
        assert current["status"] == "blocked" and check["state"] == first_check
        assert (await client.get("/api/submitter/tickets?include_progress=true")).json()["items"][0]["reviewPreflightState"] == first_check
        assert store.claim() is None
        notices = (await client.get(inbox)).json()
        assert notices["unread"] == 1 and notices["items"][0]["kind"] == "preflight"
        action = detail + "/review-preflight"
        manual = [eid] if first_check == "manual" else []
        reply = {"revision": check["revision"], "manual": manual}
        assert (await client.post(action, headers=HEADERS, json=reply | {"manual": [eid + 1]})).status_code == 409
        assert (await client.post(action, json=reply)).status_code == 403
        assert (await client.post(action, headers=HEADERS, json=reply)).status_code == 202
        assert (await client.post(action, headers=HEADERS, json=reply)).status_code == 409
        assert review_preflight.run_next(store, None) and calls == [[], manual]
        notices = (await client.get(inbox)).json()
        assert notices["unread"] == 0 and notices["items"][0]["state"] == "resolved"
    else:
        assert (await client.get(inbox)).json() == {"items": [], "unread": 0}
    job, _ = store.claim()
    assert job["id"] == tid and job["status"] == "running" and job["businessReady"]
    assert job["reviewCheckpoint"] == checkpoint and "caseTask" not in job
    assert job["reviewedBatch"] == response.json()["id"]


@pytest.mark.anyio
async def test_changed_reply_uses_only_linked_case_scope(platform):
    from backend import requirement_qa

    _, store = platform
    project = store.save_entry("projects", dict(name="答疑影响", enabled=True, description=""))["id"]
    pid, eid = product(store, project, "reply-scope")
    linked = definition("C1", "核对规则归属")
    linked["需求依据"] = "CRM-Q021"
    unrelated = definition("C2", "核对线索列表")
    tid, _ = origin(store, project, pid, eid, [linked, unrelated])
    with quality.transaction(store, True) as db:
        quality.record_reviewed_cases(db, tid, [linked, unrelated])
        question = {"id": "CRM-Q021", "status": "pending"}
        previous = {"questions": [question]}
        current = {"questions": [question | {"status": "answered", "decision": "明确验收口径"}]}
        assert requirement_qa.affected_cases(db, tid, previous, current) == {"C1"}
        assert requirement_qa.affected_cases(db, tid, current, current) == set()
        current["questions"].append({"id": "CRM-Q022", "status": "answered"})
        assert requirement_qa.affected_cases(db, tid, previous, current) is None


def test_execution_issues_cannot_replace_published_questions_or_escape_case_scope():
    from backend import requirement_qa

    published = {"id": "Q1", "title": "原需求", "source": "需求", "description": "冲突",
                 "impact": "验收条件", "ask": "确认规则", "status": "pending"}
    issue = published | {"id": "Q2", "kind": "case_execution", "case_ids": ["C1"]}
    baseline = {"questions": [published]}
    document = {"reviewed": True, "questions": [published, issue]}
    filtered, blockers = requirement_qa.separate_execution_issues(document, baseline, {"C1", "C2"})
    assert set(blockers) == {"C1"}
    assert requirement_qa.validate(filtered) == ["Q1"]
    invalid = {"reviewed": True, "questions": [
        published | {"kind": "case_execution", "case_ids": ["C1"]}, issue | {"case_ids": ["C3"]},
    ]}
    assert requirement_qa.separate_execution_issues(invalid, baseline, {"C1"}) == (invalid, {})
