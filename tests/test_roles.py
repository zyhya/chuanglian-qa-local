import json
from uuid import uuid4

import pytest

from backend.auth import COOKIE

from test_casework import login


HEADERS = {"X-QA-Client": "workspace"}


async def role(client, name, menus):
    response = await client.post("/api/roles", headers=HEADERS, json={"name": name, "menus": menus})
    assert response.status_code == 201
    return response.json()["id"]


async def account(client, username, role_id):
    fields = {"username": username, "password": "fixture-user-password"}
    response = await client.post("/api/submitters", headers=HEADERS,
                                 json=fields | {"displayName": username, "roleId": role_id})
    assert response.status_code == 201
    return response.json()["id"], fields


@pytest.mark.anyio
async def test_role_menus_bind_accounts_and_enforce_api_access(platform):
    client, _ = platform
    await login(client)
    assert (await client.get("/api/roles")).json()["roles"][0]["menus"] == ["my-tickets", "notifications"]
    first = await role(client, "项目管理员", ["projects"])
    second = await role(client, "通知查看者", ["notifications"])
    account_id, credentials = await account(client, "workspace-user", first)

    assert (await client.post("/api/auth/login", headers=HEADERS, json=credentials)).json()["user"]["menus"] == ["projects"]
    assert (await client.get("/api/catalog?kinds=projects")).status_code == 200
    assert (await client.get("/api/catalog?kinds=models")).json() == {}
    assert (await client.get("/api/tickets")).status_code == 403
    assert (await client.get("/api/dashboard")).status_code == 403
    assert (await client.get("/api/submitter/notifications")).status_code == 403
    assert (await client.put(f"/api/submitters/{account_id}/role", headers=HEADERS,
                             json={"roleId": second})).status_code == 403

    await login(client)
    changed = await client.put(f"/api/submitters/{account_id}/role", headers=HEADERS, json={"roleId": second})
    assert changed.json()["roleName"] == "通知查看者"
    assert (await client.post("/api/auth/login", headers=HEADERS, json=credentials)).json()["user"]["menus"] == ["notifications"]
    assert (await client.get("/api/submitter/notifications")).status_code == 200
    assert (await client.get("/api/submitter/tickets")).status_code == 403
    assert (await client.get("/api/catalog?kinds=projects")).status_code == 403


@pytest.mark.anyio
async def test_managers_cannot_grant_or_modify_roles_outside_their_menu_scope(platform):
    client, _ = platform
    await login(client)
    privileged = await role(client, "强权限角色", ["roles", "accounts", "models"])
    privileged_id, _ = await account(client, "privileged-user", privileged)
    delegated = await role(client, "有限管理员", ["roles", "accounts", "notifications"])
    _, credentials = await account(client, "delegated-user", delegated)
    await client.post("/api/auth/login", headers=HEADERS, json=credentials)
    assert (await client.get("/api/roles")).status_code == 200
    assert (await client.post("/api/roles", headers=HEADERS,
                              json={"name": "越权角色", "menus": ["models"]})).status_code == 403
    assert (await client.put(f"/api/roles/{privileged}", headers=HEADERS,
                             json={"name": "越权改写", "menus": ["notifications"]})).status_code == 403
    assert (await client.post("/api/submitters", headers=HEADERS, json={
        "username": "escalated-user", "displayName": "测试", "password": "fixture-user-password", "roleId": privileged,
    })).status_code == 403
    assert (await client.put(f"/api/submitters/{privileged_id}/state", headers=HEADERS,
                             json={"enabled": False})).status_code == 403
    assert (await client.put(f"/api/submitters/{privileged_id}/password", headers=HEADERS,
                             json={"password": "forbidden-reset-fixture"})).status_code == 403

    limited = await role(client, "答疑消息", ["notifications"])
    limited_id, limited_credentials = await account(client, "limited-user", limited)
    assert (await client.put(f"/api/submitters/{limited_id}/role", headers=HEADERS,
                             json={"roleId": privileged})).status_code == 403
    await client.post("/api/auth/login", headers=HEADERS, json=limited_credentials)
    assert (await client.get("/api/submitter/notifications")).status_code == 200
    assert (await client.get("/api/submitters")).status_code == 403


@pytest.mark.anyio
async def test_password_reset_revokes_old_sessions_and_preserves_the_account_role(platform):
    client, _ = platform
    await login(client)
    submitter_role = await role(client, "消息接收者", ["notifications"])
    account_id, old_credentials = await account(client, "reset-fixture", submitter_role)
    path = f"/api/submitters/{account_id}/password"
    new_password = "fixture-new-password"
    old_tokens = []
    for _ in range(2):
        client.cookies.clear()
        signed_in = await client.post("/api/auth/login", headers=HEADERS, json=old_credentials)
        assert signed_in.status_code == 200
        old_tokens.append(signed_in.cookies[COOKIE])
    assert old_tokens[0] != old_tokens[1]
    for token in old_tokens:
        session = await client.get("/api/auth/session", headers={"Cookie": f"{COOKIE}={token}"})
        assert session.json()["user"]["id"] == account_id
    assert (await client.put(path, headers=HEADERS, json={"password": new_password})).status_code == 403

    client.cookies.clear()
    await login(client)
    assert (await client.put(path, json={"password": new_password})).status_code == 403
    short_password = await client.put(path, headers=HEADERS, json={"password": "short"})
    assert short_password.status_code == 422
    result = await client.put(path, headers=HEADERS, json={"password": new_password})
    assert result.status_code == 200 and result.json() == {"reset": True}
    for token in old_tokens:
        cookie = {"Cookie": f"{COOKIE}={token}"}
        assert (await client.get("/api/auth/session", headers=cookie)).json()["user"] is None
        assert (await client.get("/api/submitter/notifications", headers=cookie)).status_code == 401

    assert (await client.post("/api/auth/login", headers=HEADERS, json=old_credentials)).status_code == 401
    signed_in = await client.post("/api/auth/login", headers=HEADERS,
                                  json=old_credentials | {"password": new_password})
    assert signed_in.status_code == 200
    assert signed_in.json()["user"]["id"] == account_id
    assert signed_in.json()["user"]["roleId"] == submitter_role
    assert signed_in.json()["user"]["menus"] == ["notifications"]


@pytest.mark.anyio
async def test_member_can_update_only_their_own_display_name(platform):
    client, _ = platform
    path = "/api/auth/profile"
    body = {"displayName": "  提测人甲  "}
    assert (await client.patch(path, headers=HEADERS, json=body)).status_code == 401
    await login(client)
    assert (await client.patch(path, headers=HEADERS, json=body)).status_code == 403
    role_id = await role(client, "仅消息成员", ["notifications"])
    member, credentials = await account(client, "self-profile", role_id)
    other, other_credentials = await account(client, "another-profile", role_id)
    await client.post("/api/auth/login", headers=HEADERS, json=credentials)

    assert (await client.patch(path, json=body)).status_code == 403
    assert (await client.patch(path, headers=HEADERS, json={"displayName": "  "})).status_code == 422
    assert (await client.patch(path, headers=HEADERS, json=body | {"id": other})).status_code == 422
    assert (await client.patch(path, headers=HEADERS, json=body | {"roleId": 1})).status_code == 422
    result = await client.patch(path, headers=HEADERS, json=body)
    assert result.status_code == 200 and result.json() == {"displayName": "提测人甲"}
    current = (await client.get("/api/auth/session")).json()["user"]
    assert (current["id"], current["username"], current["displayName"], current["roleId"]) == (
        member, credentials["username"], "提测人甲", role_id,
    )
    other = await client.post("/api/auth/login", headers=HEADERS, json=other_credentials)
    assert other.json()["user"]["displayName"] == other_credentials["username"]


@pytest.mark.anyio
async def test_member_can_change_their_password_and_revoke_only_their_sessions(platform):
    client, _ = platform
    path = "/api/auth/password"
    await login(client)
    role_id = await role(client, "个人账号设置", ["my-tickets", "notifications"])
    account_id, credentials = await account(client, "self-password", role_id)
    other_id, other_credentials = await account(client, "other-password", role_id)
    other_login = await client.post("/api/auth/login", headers=HEADERS, json=other_credentials)
    other_cookie = {"Cookie": f"{COOKIE}={other_login.cookies[COOKIE]}"}
    sessions = []
    for _ in range(2):
        client.cookies.clear()
        signed_in = await client.post("/api/auth/login", headers=HEADERS, json=credentials)
        sessions.append(signed_in.cookies[COOKIE])
    body = {"currentPassword": credentials["password"], "newPassword": "self-service-password-new"}

    assert (await client.post(path, json=body)).status_code == 403
    assert (await client.post(path, headers=HEADERS, json=body | {"newPassword": "short"})).status_code == 422
    wrong = await client.post(path, headers=HEADERS, json=body | {"currentPassword": "wrong-fixture-password"})
    assert wrong.status_code == 400 and wrong.json()["detail"] == "当前密码不正确"
    assert (await client.post(path, headers=HEADERS, json=body | {"newPassword": credentials["password"]})).status_code == 400
    assert (await client.get("/api/auth/session")).json()["user"]["id"] == account_id
    changed = await client.post(path, headers=HEADERS, json=body)
    assert changed.status_code == 200 and changed.json() == {"changed": True}
    for token in sessions:
        cookie = {"Cookie": f"{COOKIE}={token}"}
        assert (await client.get("/api/auth/session", headers=cookie)).json()["user"] is None
        assert (await client.post(path, headers=HEADERS | cookie, json=body)).status_code == 401
    assert (await client.get("/api/auth/session", headers=other_cookie)).json()["user"]["id"] == other_id
    assert (await client.post("/api/auth/login", headers=HEADERS, json=credentials)).status_code == 401
    signed_in = await client.post("/api/auth/login", headers=HEADERS, json=credentials | {"password": body["newPassword"]})
    assert signed_in.status_code == 200
    assert signed_in.json()["user"]["id"] == account_id
    assert signed_in.json()["user"]["roleId"] == role_id


@pytest.mark.anyio
async def test_submitter_can_create_own_ticket_with_existing_form_options(platform, monkeypatch):
    from backend.runner import Runner
    from test_products import fields

    client, store = platform
    await login(client)
    role_id = await role(client, "可提测", ["my-tickets"])
    user_id, credentials = await account(client, "submitting-user", role_id)
    inbox_id, inbox_credentials = await account(client, "inbox-user", await role(client, "只看消息", ["notifications"]))
    project = store.save_entry("projects", {"name": "个人提测项目", "enabled": True})
    product = store.save_entry("products", {"name": "个人提测产品", "enabled": True, "projectId": project["id"]})
    env = store.save_entry("environments", {
        "name": "体验端", "enabled": True, "productId": product["id"], "terminal": "miniapp",
        "environment": "验收", "entry": "fixture-device-entry", "device": "fixture",
    })
    existing = store.create(str(uuid4()), fields(project, product, [env]))
    monkeypatch.setattr(Runner, "profile_statuses", lambda self: [{"id": existing["agentId"], "status": "ready"}])

    signed_in = await client.post("/api/auth/login", headers=HEADERS, json=credentials)
    assert signed_in.json()["user"]["id"] == user_id
    options = (await client.get("/api/submitter/submission-options")).json()
    assert options["projects"] == [{"id": project["id"], "name": project["name"], "enabled": True}]
    assert options["environments"][0]["id"] == env["id"]
    assert "entry" not in options["environments"][0]
    assert "baseUrl" not in options["models"][0]
    assert (await client.get(f"/api/submitter/products/{product['id']}/version-names")).json() == ["1.3"]
    assert (await client.get(f"/api/submitter/products/{product['id']}/suites")).json() == []
    check = await client.post("/api/submitter/preflight", headers=HEADERS, json={
        "projectId": project["id"], "productId": product["id"], "environmentIds": [env["id"]],
        "agentId": existing["agentId"], "manual": [env["id"]],
    })
    assert check.json()["ok"] is True and all("href" not in row for row in check.json()["checks"])

    submission = {"submission": str(uuid4()), "fields": fields(project, product, [env]) | {
        "owner": "他人姓名", "submitterId": inbox_id,
    }}
    assert (await client.post("/api/tickets", headers=HEADERS, json=submission)).status_code == 403
    assert (await client.post("/api/submitter/tickets", json=submission)).status_code == 403
    blocked = await client.post("/api/submitter/tickets", headers=HEADERS, json={
        **submission, "fields": submission["fields"] | {"attachmentIds": [str(uuid4())]},
    })
    assert blocked.status_code == 422

    multipart = dict(
        data={"submission": json.dumps(submission)},
        files={"requirement": ("需求.md", "个人提测附件".encode())},
    )
    submitted = await client.post("/api/submitter/tickets", headers=HEADERS, **multipart)
    assert submitted.status_code == 201
    ticket = submitted.json()["ticket"]
    assert ticket["status"] == "queued" and ticket["owner"] == "submitting-user"
    assert "execution" not in ticket
    retry = await client.post("/api/submitter/tickets", headers=HEADERS, **multipart)
    assert retry.json()["ticket"]["id"] == ticket["id"]
    my_list = (await client.get("/api/submitter/tickets")).json()
    assert [row["id"] for row in my_list["items"]] == [ticket["id"]]
    assert (await client.get(f"/api/submitter/tickets/{existing['id']}")).status_code == 404
    base = f"/api/tickets/{ticket['id']}"
    foreign = f"/api/tickets/{existing['id']}"
    for suffix in ("", "/casework", "/casework/activity", "/casework/export/cases", "/quality", "/reports"):
        assert (await client.get(base + suffix)).status_code == 200, suffix
        assert (await client.get(foreign + suffix)).status_code == 404, suffix
    detail = (await client.get(base)).json()
    assert detail["scope"] == submission["fields"]["scope"]
    assert detail["testEnvironments"][0]["entry"] == "fixture-device-entry"
    assert "baseUrl" not in detail["execution"]
    assert not {"apiAuth", "databases", "testAccounts", "suiteInputs", "submitter"} & detail.keys()
    attachment = detail["attachments"][0]["id"]
    assert (await client.get(f"{base}/attachments/{attachment}")).content == "个人提测附件".encode()
    assert (await client.get(f"{foreign}/attachments/{attachment}")).status_code == 404
    assert (await client.post(base + "/case-runs", headers=HEADERS, json={
        "requestId": str(uuid4()), "mode": "design", "caseIds": [],
    })).status_code == 403
    for suffix in ("/execution-options", "/impact-analysis", "/ai-chat"):
        assert (await client.get(base + suffix)).status_code == 403
    with store.connect() as db:
        assert db.execute("SELECT account_id FROM ticket_submitters WHERE ticket_id=?", (ticket["id"],)).fetchone()[0] == user_id
    assert store.all()[0]["attachments"][0]["name"] == "需求.md"

    await client.post("/api/auth/login", headers=HEADERS, json=inbox_credentials)
    assert (await client.get("/api/submitter/submission-options")).status_code == 403
    assert (await client.post("/api/submitter/tickets", headers=HEADERS, json=submission)).status_code == 403
    assert (await client.get(base)).status_code == 403


@pytest.mark.anyio
async def test_my_ticket_filters_and_progress_stay_scoped_to_the_submitter(platform):
    from test_casework import fields

    client, store = platform
    await login(client)
    role_id = await role(client, "查看我的提测", ["my-tickets"])
    account_id, credentials = await account(client, "list-fixture", role_id)
    other_id, _ = await account(client, "other-fixture", role_id)
    project = store.save_entry("projects", {"name": "列表检索验证", "enabled": True})
    base = fields(project) | {"title": "课程列表回归"}
    first = store.create(str(uuid4()), base | {"submitterId": account_id})["id"]
    _, lease = store.claim()
    internal_note = "仅执行管理员可见的运行备注"
    store.finish(first, lease, "blocked", {"note": internal_note, "files": []}, {})
    second = store.create(str(uuid4()), base | {"submitterId": account_id})["id"]
    other = store.create(str(uuid4()), base | {"submitterId": other_id})["id"]

    path = "/api/submitter/tickets"
    await client.post("/api/auth/login", headers=HEADERS, json=credentials)
    page = (await client.get(path, params={"q": project["name"], "size": 1, "page": 2})).json()
    assert (page["total"], page["page"], [row["id"] for row in page["items"]]) == (2, 2, [first])
    assert [row["id"] for row in (await client.get(path)).json()["items"]] == [second, first]
    params = {"q": f"qa-{first:04d}", "status": "blocked", "include_progress": "true"}
    row, = (await client.get(path, params=params)).json()["items"]
    assert row["progress"]["stage"] == "执行已阻塞"
    assert internal_note not in row["progress"]["detail"]
    assert "stopTarget" not in row and "queueOnly" not in row
    assert (await client.get(path, params=params | {"status": "passed"})).json()["total"] == 0
    assert (await client.get(path, params={"q": f"QA-{other:04d}"})).json()["total"] == 0
    assert (await client.get(f"{path}/{other}")).status_code == 404
    assert internal_note not in (await client.get(f"/api/tickets/{first}")).text

    await login(client)
    admin, = (await client.get("/api/tickets", params=params)).json()["items"]
    assert internal_note in admin["progress"]["detail"]
