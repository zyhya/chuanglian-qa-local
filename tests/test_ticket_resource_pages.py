"""Standalone case and defect list menus, permissions, and legacy role migration."""

import json
import sqlite3

import pytest

from test_defects import automatic, setup_ticket
from test_quality_workflow import HEADERS, authenticated
from test_roles import account, role

from backend import roles


@pytest.mark.anyio
async def test_standalone_resource_menus_support_ticket_scoped_reads(platform):
    client, store = platform
    await authenticated(client)
    tid, pid, _ = setup_ticket(store)
    automatic(store, tid)
    root = f"/api/tickets/{tid}"
    both = await role(client, "用例缺陷管理员", ["case-list", "defect-list"])
    cases = await role(client, "仅用例列表", ["case-list"])
    defects = await role(client, "仅缺陷列表", ["defect-list"])
    _, credentials = await account(client, "resource-admin", both)
    cases_id, cases_login = await account(client, "cases-only", cases)
    _, defects_login = await account(client, "defects-only", defects)
    assert cases_id
    await client.post("/api/auth/login", headers=HEADERS, json=credentials)

    listing = await client.get("/api/tickets")
    assert listing.status_code == 200 and listing.json()["total"] >= 1
    assert any(row["id"] == tid for row in listing.json()["items"])
    for path in (
        root,
        root + "/casework",
        root + "/casework/activity",
        root + "/casework/export/cases",
        root + "/casework/export/defects",
        root + "/casework/defects.xlsx",
        root + "/quality",
        root + "/review",
        f"/api/products/{pid}/library",
        "/api/catalog?kinds=projects",
        "/api/case-library/template?kind=ui",
    ):
        response = await client.get(path)
        assert response.status_code == 200, (path, response.text)
    catalog = (await client.get("/api/catalog?kinds=projects&kinds=products&kinds=environments")).json()
    assert catalog["projects"] and catalog["products"] and catalog["environments"]
    quality_book = (await client.get(root + "/quality")).json()
    assert quality_book["issues"][0]["record"]["reporter"] == "平台"

    assert (await client.post("/api/auth/login", headers=HEADERS, json=cases_login)).status_code == 200
    assert (await client.get(root + "/casework")).status_code == 200
    assert (await client.get(root + "/quality")).status_code == 403

    assert (await client.post("/api/auth/login", headers=HEADERS, json=defects_login)).status_code == 200
    assert (await client.get(root + "/quality")).status_code == 200
    assert (await client.get(root + "/casework")).status_code == 403


def test_ticket_resource_menu_migration_only_adds_once(tmp_path):
    db = sqlite3.connect(tmp_path / "roles.sqlite3")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE submitter_accounts(id INTEGER PRIMARY KEY);
        CREATE TABLE workspace_roles(
            id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            menus TEXT NOT NULL, builtin INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO workspace_roles VALUES(7,'旧管理员','["tickets","home"]',0);
    """)
    try:
        roles.setup(db)
        migrated = json.loads(db.execute("SELECT menus FROM workspace_roles WHERE id=7").fetchone()[0])
        assert migrated == ["home", "tickets", "case-list", "defect-list"]
        db.execute("UPDATE workspace_roles SET menus='[\"tickets\"]' WHERE id=7")
        roles.setup(db)
        again = json.loads(db.execute("SELECT menus FROM workspace_roles WHERE id=7").fetchone()[0])
        assert again == ["tickets"], "迁移只执行一次，不能撤销管理员后续显式取消的菜单"
    finally:
        db.close()
