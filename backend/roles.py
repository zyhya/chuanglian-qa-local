"""Workspace roles, menu permissions and limits on delegated administration."""

import json

MENUS = {
    "home": "工作台",
    "tickets": "提测列表",
    "case-list": "用例列表",
    "defect-list": "缺陷列表",
    "my-tickets": "我的提测",
    "notifications": "消息通知",
    "projects": "项目管理",
    "models": "模型配置",
    "agents": "Agent 配置",
    "runner": "执行器状态",
    "accounts": "账号管理",
    "roles": "角色管理",
}
PERSONAL = {"my-tickets", "notifications"}
DEFAULT_MENUS = ["my-tickets", "notifications"]
PERSONAL_TICKET_READS = {
    "/api/tickets/{ticket_id}",
    "/api/tickets/{ticket_id}/attachments/{file_id}",
    "/api/tickets/{ticket_id}/casework",
    "/api/tickets/{ticket_id}/casework/activity",
    "/api/tickets/{ticket_id}/casework/export/{kind}",
    "/api/tickets/{ticket_id}/casework/defects.xlsx",
    "/api/tickets/{ticket_id}/casework/files/{batch}/{kind}",
    "/api/tickets/{ticket_id}/reports",
    "/api/tickets/{ticket_id}/reports/{ref}/failures",
    "/api/tickets/{ticket_id}/reports/{ref}/{filename}",
    "/api/tickets/{tid}/quality",
    "/api/tickets/{tid}/issues/{iid}/analyses",
    "/api/tickets/{tid}/retest-options/{pid}",
    "/api/tickets/{ticket_id}/issues/{issue_id}/evidence",
    "/api/tickets/{ticket_id}/issues/{issue_id}/evidence/{key}",
    "/api/tickets/{tid}/issue-intakes/{intake}",
    "/api/files/{ticket_id}/{kind}",
}
PERSONAL_DEFECT_POSTS = {
    "/api/tickets/{tid}/issue-intakes",
    "/api/tickets/{tid}/issue-intakes/{intake}/confirm",
    "/api/tickets/{tid}/manual-issues",
    "/api/tickets/{tid}/issues/{iid}",
    "/api/tickets/{tid}/issues/batch",
    "/api/tickets/{tid}/issues/{iid}/analyses",
    "/api/tickets/{tid}/issues/{iid}/retests",
    "/api/tickets/{tid}/regression-suggestions",
}


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS workspace_roles(
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            menus TEXT NOT NULL,
            builtin INTEGER NOT NULL DEFAULT 0
        );
        CREATE UNIQUE INDEX IF NOT EXISTS workspace_default_role ON workspace_roles(builtin) WHERE builtin=1;
        CREATE TABLE IF NOT EXISTS workspace_account_roles(
            account_id INTEGER PRIMARY KEY REFERENCES submitter_accounts(id),
            role_id INTEGER NOT NULL REFERENCES workspace_roles(id)
        );
        CREATE TABLE IF NOT EXISTS workspace_role_migrations(
            name TEXT PRIMARY KEY
        );
    """)
    if not db.execute("SELECT 1 FROM workspace_roles WHERE builtin=1").fetchone():
        db.execute("INSERT OR IGNORE INTO workspace_roles(name,menus,builtin) VALUES(?,?,1)",
                   ("提测人", json.dumps(DEFAULT_MENUS)))
    db.execute("""
        INSERT OR IGNORE INTO workspace_account_roles
        SELECT a.id,r.id FROM submitter_accounts a CROSS JOIN workspace_roles r WHERE r.builtin=1
    """)
    if not db.execute(
        "SELECT 1 FROM workspace_role_migrations WHERE name='ticket-resource-menus-v1'"
    ).fetchone():
        for row in db.execute("SELECT id,menus FROM workspace_roles").fetchall():
            menus = json.loads(row["menus"])
            if "tickets" in menus and ({"case-list", "defect-list"} - set(menus)):
                selected = set(menus) | {"case-list", "defect-list"}
                db.execute(
                    "UPDATE workspace_roles SET menus=? WHERE id=?",
                    (json.dumps([key for key in MENUS if key in selected]), row["id"]),
                )
        db.execute(
            "INSERT INTO workspace_role_migrations VALUES('ticket-resource-menus-v1')"
        )


def menu_set(user):
    return set(MENUS if user["role"] == "superadmin" else user.get("menus", []))


def allowed(user, *menus):
    return bool(menu_set(user).intersection(menus))


def current_permissions(db, user):
    if user["role"] == "superadmin":
        return set(MENUS)
    row = db.execute("""
        SELECT r.menus FROM workspace_roles r JOIN workspace_account_roles ar ON ar.role_id=r.id
        JOIN submitter_accounts a ON a.id=ar.account_id
        WHERE a.id=? AND a.enabled=1
    """, (user["id"],)).fetchone()
    return set(json.loads(row["menus"])) if row else set()


def assert_manage(db, user, permission, target_menus):
    own = current_permissions(db, user)
    if permission not in own or not set(target_menus) <= own:
        raise PermissionError("只能管理权限范围内的角色和账号")


def by_id(db, role_id=None):
    if role_id is None:
        row = db.execute("SELECT * FROM workspace_roles WHERE builtin=1").fetchone()
    else:
        row = db.execute("SELECT * FROM workspace_roles WHERE id=?", (role_id,)).fetchone()
    if not row:
        raise KeyError(role_id)
    return dict(row) | {"menus": json.loads(row["menus"])}


def listing(db, user):
    own = current_permissions(db, user)
    result = []
    for row in db.execute("SELECT * FROM workspace_roles ORDER BY builtin DESC,id"):
        menus = json.loads(row["menus"])
        result.append(dict(row) | {"menus": menus, "manageable": set(menus) <= own})
    return result


def save(db, user, name, menus, role_id=None):
    selected = set(menus)
    if not selected <= set(MENUS):
        raise ValueError("包含不支持的菜单")
    if role_id is not None:
        assert_manage(db, user, "roles", by_id(db, role_id)["menus"])
    assert_manage(db, user, "roles", selected)
    if db.execute("SELECT 1 FROM workspace_roles WHERE name=? AND id IS NOT ?", (name, role_id)).fetchone():
        raise ValueError("该角色名称已存在")
    encoded = json.dumps([key for key in MENUS if key in selected])
    if role_id is None:
        role_id = db.execute("INSERT INTO workspace_roles(name,menus) VALUES(?,?)", (name, encoded)).lastrowid
    else:
        db.execute("UPDATE workspace_roles SET name=?,menus=? WHERE id=?", (name, encoded, role_id))
    return by_id(db, role_id)


def account_role(db, account_id):
    row = db.execute("SELECT role_id FROM workspace_account_roles WHERE account_id=?", (account_id,)).fetchone()
    if not row:
        raise KeyError(account_id)
    return by_id(db, row["role_id"])


def assign(db, user, account_id, role_id):
    assert_manage(db, user, "accounts", account_role(db, account_id)["menus"])
    role = by_id(db, role_id)
    assert_manage(db, user, "accounts", role["menus"])
    db.execute("UPDATE workspace_account_roles SET role_id=? WHERE account_id=?", (role["id"], account_id))
    return {"id": account_id, "roleId": role["id"], "roleName": role["name"]}


def route_menus(path, method, kind=None):
    """Grant routes by their workspace feature. Unmapped routes stay superadmin-only."""
    group = path.removeprefix("/api/").split("/", 1)[0]
    if group == "tickets":
        if path == "/api/tickets" and method == "GET":
            return ("tickets", "home", "projects", "case-list", "defect-list")
        if path == "/api/tickets/{ticket_id}" and method == "GET":
            return ("tickets", "case-list", "defect-list")
        if path == "/api/tickets/{ticket_id}/casework/export/{kind}":
            return ("tickets", "case-list") if kind == "cases" else ("tickets", "defect-list")
        if path == "/api/tickets/{ticket_id}/casework/files/{batch}/{kind}":
            return ("tickets", "case-list", "defect-list")
        if path == "/api/tickets/{tid}/manual-issues":
            return ("tickets", "case-list", "defect-list")
        if path in {
            "/api/tickets/{ticket_id}/casework",
            "/api/tickets/{ticket_id}/casework/activity",
            "/api/tickets/{ticket_id}/casework/manual-pass",
            "/api/tickets/{ticket_id}/casework/manual-pass/batch",
            "/api/tickets/{ticket_id}/case-runs",
        } or path.startswith("/api/tickets/{tid}/review"):
            return ("tickets", "case-list")
        if path in {
            "/api/tickets/{tid}/quality",
            "/api/tickets/{tid}/issues",
            "/api/tickets/{tid}/issues/batch",
            "/api/tickets/{tid}/issues/{iid}",
            "/api/tickets/{tid}/issues/{iid}/analyses",
            "/api/tickets/{tid}/issues/{iid}/retests",
            "/api/tickets/{tid}/retest-options/{pid}",
            "/api/tickets/{tid}/regression-suggestions",
            "/api/tickets/{tid}/issue-intakes",
            "/api/tickets/{tid}/issue-intakes/{intake}",
            "/api/tickets/{tid}/issue-intakes/{intake}/confirm",
            "/api/tickets/{ticket_id}/issues/{issue_id}/evidence",
            "/api/tickets/{ticket_id}/issues/{issue_id}/evidence/{key}",
            "/api/tickets/{ticket_id}/casework/defects.xlsx",
            "/api/tickets/{ticket_id}/impact-analysis",
        }:
            return ("tickets", "defect-list")
        return ("tickets",)
    if group == "files":
        return ("tickets",)
    if group == "dashboard":
        return ("home",)
    if group == "submitters":
        return ("accounts",)
    if group == "roles":
        return ("accounts", "roles") if method == "GET" else ("roles",)
    if group == "submitter-options":
        return ("tickets", "accounts")
    if group in ("products", "projects", "environments", "databases"):
        if method == "GET" and path.rsplit("/", 1)[-1] in {"version-names", "versions", "library", "suites"}:
            return ("tickets", "projects", "case-list", "defect-list")
        return ("projects",)
    if group == "case-library":
        return ("projects", "case-list") if method == "GET" or path.endswith("/parse") else ("projects",)
    if group == "preflight":
        return ("tickets", "projects", "case-list", "defect-list")
    if group == "test-accounts":
        return ("tickets", "projects")
    if group in ("models", "agents"):
        return (group,)
    if group == "skills":
        return ("agents", "tickets") if method == "GET" else ("agents",)
    if group == "catalog":
        if method == "GET":
            return ("projects", "models", "agents", "tickets", "runner", "case-list", "defect-list")
        return ({"products": "projects", "environments": "projects"}.get(kind, kind),) if kind else ()
    if group in ("workspace", "changes", "runner"):
        return tuple(set(MENUS) - PERSONAL)
    return ()
