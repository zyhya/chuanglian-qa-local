import json
from uuid import uuid4

import pytest

from backend.runner import Runner
from backend.store import Store
from test_products import fields, login, setup


@pytest.mark.anyio
async def test_environment_editor_and_ticket_runtime(platform, monkeypatch):
    client, store = platform
    headers = {"X-QA-Client":"workspace"}
    spec = dict(name="管理端", productId=1, terminal="admin", environment="QA", entry="https://qa.example.test", enabled=True, device="")
    payload = dict(environment=spec, fields={"testLogins":[dict(username="qaA", password="old-secret",role="教务")]})
    assert (await client.post("/api/environments", headers=headers, json=payload)).status_code == 401
    (await client.post("/api/auth/login",headers=headers,json={"username":"admin","password":"fixture-password"})).raise_for_status()
    pr = store.save_entry("projects", dict(name="测试", description="",enabled=True))
    product = store.save_entry("products", dict(name="业务",projectId=pr["id"],description="",enabled=True))
    assert (await client.post("/api/environments",json=payload)).status_code == 403
    env = (await client.post("/api/environments",headers=headers,json=payload)).json()
    assert env["testLoginCount"] == 1
    eid = env["id"]
    other = store.save_entry("environments",spec | {"name":"学员端","terminal":"student","entry":"https://student.example.test"},
        login_changes=dict(additions=[dict(username="student",password="other-secret",organization="",role="")],removals=[],revision=0))
    body = {"submission":str(uuid4()),"fields":fields(pr,product,[env])}
    assert (await client.post("/api/tickets",headers=headers,json=body | {"fields":body["fields"] | {"testLogins":[login(env)]}})).status_code == 409
    assert (await client.post("/api/tickets",headers=headers,json=body | {"fields":body["fields"] | {"productId":None}})).status_code == 409
    ticket=(await client.post("/api/tickets",headers=headers,json=body)).json()["ticket"]
    tid=ticket["id"]
    base=f"/api/environments/{eid}"
    old=(await client.get(base+"/accounts")).json()
    assert old["revision"]==1 and old["accounts"][0]["username"]=="qaA" and "password" not in old["accounts"][0]
    # A single form atomically changes the address and rotates credentials via CSV.
    new=dict(environment=spec|{"entry":"https://new.example.test/login"},fields={},revision=1)
    res=await client.put(base,headers=headers,data={"submission":json.dumps(new)},
                         files={"accountSheet":("change.csv","测试账号,测试密码,角色,所属组织\nqaA,new-secret,新教务,\n".encode())})
    res.raise_for_status()
    stale=await client.put(base,headers=headers,json=payload|{"revision":1})
    assert stale.status_code==409 and store.catalog(["environments"])["environments"][0]["entry"]==new["environment"]["entry"]
    assert (await client.put(f"/api/tickets/{tid}/test-accounts",headers=headers,json={"fields":payload["fields"]})).status_code==422
    access=store.job_access(tid)
    assert access["target"]=="https://new.example.test/login"
    assert [(r["environmentId"],r["password"]) for r in access["testLogins"]]==[(eid,"new-secret")]
    detail=(await client.get(f"/api/tickets/{tid}")).json()
    assert detail["testEnvironments"][0]["entry"]==access["target"] and detail["testLoginCount"]==1
    catalog=(await client.get("/api/catalog?kinds=environments")).text
    assert all(secret not in catalog+json.dumps(detail) for secret in ("old-secret","new-secret","other-secret","qaA"))
    fake=store.directory/"review-only"
    fake.write_text("#!/usr/bin/env python3\nimport sys\nsys.stdin.read()\n")
    fake.chmod(0o700)
    monkeypatch.setenv("CHUANGLIAN_CODEX_BIN",str(fake))
    await Runner(store).execute(*store.claim())
    job=json.loads(next((store.directory/"runs").glob("*/submission.json")).read_text())
    assert job["target"]==access["target"] and job["testAccounts"][0]["role"]=="新教务"
    assert [e["id"] for e in job["testEnvironments"]]==[eid] and "new-secret" not in json.dumps(job)
    res=await client.put(base,headers=headers,json=new|{"revision":2,"removed":[["qaA",""]]})
    assert res.json()["testLoginCount"]==0 and store.job_access(tid)["testLogins"]==[]
    store.save_entry("environments",spec|{"enabled":False},eid)
    with pytest.raises(ValueError,match="已停用"):store.job_access(tid)
    assert store.environment_logins(other["id"])["accounts"][0]["username"]=="student"


def test_migration_preserves_explicit_bindings_and_does_not_restore_removed_accounts(tmp_path):
    store,p,product,envs=setup(tmp_path)
    ticket=store.create(str(uuid4()),fields(p,product,envs)|{"testLogins":[login(envs[0])]})
    with store.connect() as db:
        db.execute("DELETE FROM account_migrations")
    migrated=Store(tmp_path)
    assert migrated.all()[0]["accountSource"]=="environment"
    assert len(migrated.environment_logins(envs[0]["id"])["accounts"])==1
    migrated.save_entry("environments",envs[0],envs[0]["id"],
                        login_changes=dict(revision=1,additions=[],removals=[login(envs[0])]))
    assert Store(tmp_path).job_access(ticket["id"])["testLogins"]==[]


def test_append_auxiliary_environments_keeps_target_and_adds_accounts(tmp_path):
    store,p,product,_=setup(tmp_path)

    def add_env(name, entry):
        return store.save_entry(
            "environments",
            dict(name=name, enabled=True, productId=product["id"], terminal="web",
                 environment="测试", entry=entry, device=""),
            login_changes=dict(
                additions=[dict(username=name, password="test-only", role="超级管理员", organization="")],
                removals=[], revision=0,
            ),
        )

    auxiliary = add_env("用户管理中心", "https://umc.example.test/students")
    product_admin = add_env("产品管理平台", "https://pmp.example.test/product-management")
    primary = add_env("销售管理后台", "https://crm.example.test/login")
    ticket = store.create(str(uuid4()), fields(p, product, [primary]))
    assert ticket["environmentIds"] == [primary["id"]]

    # Simulate a reviewed ticket waiting for its first execution preflight.
    with store.connect() as db:
        db.execute(
            "UPDATE tickets SET status='blocked',dispatchPhase='review',result=? WHERE id=?",
            (json.dumps({"awaitingQA": True, "files": [], "note": "等待开始测试",
                         "reviewPreflight": {"state": "awaiting_start", "revision": "old", "checks": []}}), ticket["id"]),
        )
        db.execute(
            "INSERT INTO review_preflights(ticket,checkpoint,batch,revision,fingerprint,manual) VALUES(?,?,?,?,?,?)",
            (ticket["id"], "checkpoint-old", None, "old", "old-fingerprint", "[]"),
        )

    updated = store.append_environments(
        ticket["id"], [auxiliary["id"], product_admin["id"]], actor="admin"
    )
    assert updated["environmentIds"] == [primary["id"], auxiliary["id"], product_admin["id"]]
    assert updated["auxiliaryEnvironmentIds"] == [auxiliary["id"], product_admin["id"]]
    assert updated["target"] == primary["entry"]
    assert "用户管理中心、产品管理平台" in updated["events"][-1]["text"]
    assert updated["result"]["reviewPreflight"]["state"] == "awaiting_start"
    assert updated["result"]["reviewPreflight"]["revision"] != "old"

    access = store.job_access(ticket["id"])
    assert [env["id"] for env in access["testEnvironments"]] == [
        primary["id"], auxiliary["id"], product_admin["id"]
    ]
    assert access["target"] == primary["entry"]
    assert {(row["environmentId"], row["username"]) for row in access["testLogins"]} == {
        (primary["id"], "销售管理后台"),
        (auxiliary["id"], "用户管理中心"),
        (product_admin["id"], "产品管理平台"),
    }

    again = store.append_environments(ticket["id"], [auxiliary["id"]])
    assert again["environmentIds"] == updated["environmentIds"]

    disabled = add_env("停用后台", "https://disabled.example.test/login")
    store.save_entry(
        "environments",
        dict(name=disabled["name"], enabled=False, productId=product["id"], terminal="web",
             environment="测试", entry=disabled["entry"], device=""),
        disabled["id"],
    )
    with pytest.raises(ValueError, match="已停用或与项目、产品不匹配"):
        store.append_environments(ticket["id"], [disabled["id"]])

    other_product = store.save_entry(
        "products", dict(name="其他产品", enabled=True, description="", projectId=p["id"])
    )
    other_env = store.save_entry(
        "environments",
        dict(name="其他后台", enabled=True, productId=other_product["id"], terminal="web",
             environment="测试", entry="https://other.example.test/login", device=""),
    )
    with pytest.raises(ValueError, match="不匹配"):
        store.append_environments(ticket["id"], [other_env["id"]])


@pytest.mark.anyio
async def test_append_environment_api_requires_login_and_blocks_active_ticket(platform):
    client,store=platform
    headers={"X-QA-Client":"workspace"}
    p=store.save_entry("projects", dict(name="提测项目", enabled=True, description=""))
    product=store.save_entry("products", dict(name="销售产品", enabled=True, description="", projectId=p["id"]))

    def add_env(name, entry):
        return store.save_entry(
            "environments",
            dict(name=name, enabled=True, productId=product["id"], terminal="web",
                 environment="测试", entry=entry, device=""),
            login_changes=dict(
                additions=[dict(username=name, password="test-only", role="管理员", organization="")],
                removals=[], revision=0,
            ),
        )

    primary=add_env("销售后台", "https://crm-api.example.test/login")
    auxiliary=add_env("用户管理中心", "https://umc-api.example.test/students")
    pending=add_env("产品管理平台", "https://pmp-api.example.test/product-management")
    ticket=store.create(str(uuid4()), fields(p, product, [primary]))
    with store.connect() as db:
        db.execute("UPDATE tickets SET status='blocked' WHERE id=?", (ticket["id"],))
    path=f"/api/tickets/{ticket['id']}/environments"

    assert (await client.post(path, headers=headers, json={"environmentIds":[auxiliary["id"]]})).status_code == 401
    (await client.post("/api/auth/login", headers=headers,
                       json={"username":"admin","password":"fixture-password"})).raise_for_status()
    response=await client.post(path, headers=headers, json={"environmentIds":[auxiliary["id"]]})
    assert response.status_code == 200
    saved=response.json()["ticket"]
    assert saved["environmentIds"] == [primary["id"], auxiliary["id"]]
    assert saved["target"] == primary["entry"]
    assert "test-only" not in response.text

    detail=(await client.get(f"/api/tickets/{ticket['id']}", headers=headers)).json()
    assert [env["id"] for env in detail["testEnvironments"]] == [primary["id"], auxiliary["id"]]
    assert detail["target"] == primary["entry"] and detail["testLoginCount"] == 2
    assert "test-only" not in json.dumps(detail)

    assert (await client.post(path, headers=headers, json={"environmentIds":[]})).status_code == 422
    with store.connect() as db:
        db.execute("UPDATE tickets SET status='queued' WHERE id=?", (ticket["id"],))
    active=await client.post(path, headers=headers, json={"environmentIds":[pending["id"]]})
    assert active.status_code == 409 and "正在执行" in active.json()["detail"]
