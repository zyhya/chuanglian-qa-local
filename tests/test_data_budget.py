import asyncio
import json
import sqlite3
from pathlib import Path

import pytest

from backend import data_budget as budget, data_budget_runtime as runtime, quality, test_data
from backend.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "store")
    with quality.transaction(s, True) as db:
        db.execute("""INSERT INTO tickets(id,submission,payload,status,created,updated,events)
                      VALUES(1,'test','{}','running',1,1,'[]')""")
    return s


def test_plan_uses_verified_gap_and_preserves_unknown(tmp_path):
    plans = {"C1": [{"key": "leads", "mode": "select_or_create", "expected_count": 10000, "max_create": 500},
                    {"key": "new", "mode": "create", "prepare": "批量创建"}]}
    items = budget.plan_items(plans)
    assert items[0]["required"] == 10000 and items[0]["maximum"] == 500
    assert items[1]["maximum"] is None
    test_data.write_json(tmp_path / "proof.json", {"target_key": "t", "item": "C1:leads",
        "source": "专用线索列表", "checked_at": "2026-12-15", "found": 9800})
    test_data.write_json(tmp_path / "inventory.json", {"target_key": "t", "items": [
        {"item": "C1:leads", "evidence": "proof.json"}]})
    assert budget.inventory_results(tmp_path, "inventory.json", "t", items)["C1:leads"]["found"] == 9800
    assert not budget.inventory_results(tmp_path, "inventory.json", "other", items)


def test_bulk_detection_ignores_small_incidental_counts():
    plans = {
        "FU-012": [{"key":"lead_void", "mode":"select_or_create",
                    "prepare":"必要时由顾问写多条不同结果跟进",
                    "fallback_create":"作废其中一条有效跟进"}],
        "OR-003": [{"key":"order_products", "mode":"select_or_create",
                    "condition":"存在2个可售产品",
                    "prepare":"添加购买行与赠课行",
                    "fallback_create":"添加购买行与赠课行至合计 10 行、数量填 1 与 99999 等边界"}],
        "BULK-1": [{"key":"leads", "mode":"select_or_create",
                     "prepare":"批量导入测试数据", "fallback_create":""}],
        "BULK-2": [{"key":"leads", "mode":"create",
                     "prepare":"创建 101 条线索", "fallback_create":""}],
    }
    items = {item["id"]: item for item in budget.plan_items(plans)}
    assert items["FU-012:lead_void"]["maximum"] == 1
    assert items["OR-003:order_products"]["maximum"] == 1
    assert items["BULK-1:leads"]["maximum"] is None
    assert items["BULK-2:leads"]["maximum"] is None


def test_ledger_reserves_only_verified_gap_and_never_retries_unknown(tmp_path):
    ledger = tmp_path / "ledger.sqlite3"
    runtime.initialize(ledger, {"C1:leads": {"mode": "select_or_create", "maximum": 5}}, 5)
    with pytest.raises(ValueError, match="先核验"):
        runtime.reserve(ledger, "C1:leads", 1, "r1")
    test_data.write_json(tmp_path / "lookup.json", {"item": "C1:leads", "source": "列表", "checked_at": "now", "found": 95})
    runtime.observe(ledger, "C1:leads", 100, 95, tmp_path / "lookup.json")
    op = runtime.reserve(ledger, "C1:leads", 3, "r1")
    runtime.uncertain(ledger, op)
    with pytest.raises(ValueError, match="标识"):
        runtime.reserve(ledger, "C1:leads", 1, "r1")
    with pytest.raises(ValueError):
        runtime.reserve(ledger, "C1:leads", 3, "r2")
    test_data.write_json(tmp_path / "result.json", {"operation": op, "created": 2, "verified": 2,
        "source": "按批次回查", "checked_at": "now"})
    runtime.reconcile(ledger, op, 2, 2, tmp_path / "result.json")
    assert runtime.reserve(ledger, "C1:leads", 3, "r2")
    assert len(runtime.events(ledger)) == 2


@pytest.mark.anyio
async def test_large_plan_waits_for_decision_and_records_usage(store, tmp_path, monkeypatch):
    monkeypatch.setenv("CHUANGLIAN_DATA_AUTO_LIMIT", "50")
    plans = {"C1": [{"key": "leads", "mode": "select_or_create", "expected_count": 100}]}
    task = asyncio.create_task(budget.open_plan(store, 1, plans, tmp_path, lambda: None))
    await asyncio.sleep(0.05)
    with quality.transaction(store, True) as db:
        row = db.execute("SELECT id,state FROM qa_data_budgets").fetchone()
        assert row["state"] == "pending"
        with pytest.raises(ValueError):
            budget.decide(db, 1, row["id"], "admin", "approve", 101)
        budget.decide(db, 1, row["id"], "admin", "approve", 100)
    result = await asyncio.wait_for(task, 4)
    bid, ledger, _ = result
    op = runtime.reserve  # select_or_create still requires a live lookup
    with pytest.raises(ValueError):
        op(ledger, "C1:leads", 1, "request")
    test_data.write_json(tmp_path / "lookup.json", {"item": "C1:leads", "source": "列表", "checked_at": "now", "found": 99})
    runtime.observe(ledger, "C1:leads", 100, 99, tmp_path / "lookup.json")
    op(ledger, "C1:leads", 1, "request")
    budget.close(store, result)
    with quality.transaction(store, True) as db:
        listing = budget.listing(db, 1)
        assert listing["plans"][0]["operations"][0]["state"] == "submitted"
        assert listing["allocated"] == 1
        operation = listing["plans"][0]["operations"][0]["id"]
        budget.manual_reconcile(db, 1, bid, operation, "admin", 1, 1, "已核对业务记录")
        with pytest.raises(ValueError):
            budget.manual_reconcile(db, 1, bid, operation, "admin", 1, 1, "重复")


def test_automatic_budget_is_cumulative_and_restart_holds_unknown(store, monkeypatch):
    monkeypatch.setenv("CHUANGLIAN_DATA_AUTO_LIMIT", "50")
    with quality.transaction(store, True) as db:
        a = budget.create(db, 1, [{"id": "A", "maximum": 30}])
        b = budget.create(db, 1, [{"id": "B", "maximum": 25}])
        assert db.execute("SELECT state FROM qa_data_budgets WHERE id=?", (b,)).fetchone()[0] == "pending"
    budget.recover(store)
    with quality.transaction(store) as db:
        assert db.execute("SELECT state FROM qa_data_budgets WHERE id=?", (a,)).fetchone()[0] == "interrupted"
        assert budget.totals(db, 1) == 30


def test_budget_listing_exposes_readable_case_and_data_requirements(store):
    definition = {
        "用例编号": "C1", "用例标题": "创建订单并核对收款流水",
        "测试数据方案": [{"key": "order", "mode": "create", "condition": "需要一笔可创建订单的专用测试数据"}],
    }
    with quality.transaction(store, True) as db:
        db.execute(
            "INSERT INTO ticket_cases(ticket_id,code,definition,outcome) VALUES(?,?,?,NULL)",
            (1, "C1", json.dumps(definition, ensure_ascii=False)),
        )
        budget.create(db, 1, [{"id": "C1:order", "case": "C1", "key": "order", "mode": "create", "maximum": 1}])
    with quality.transaction(store) as db:
        item = budget.listing(db, 1)["plans"][0]["items"][0]
    assert item["caseTitle"] == "创建订单并核对收款流水"
    assert item["dataNeed"] == "需要一笔可创建订单的专用测试数据"


def test_defer_does_not_create_or_continue(store):
    with quality.transaction(store, True) as db:
        bid = budget.create(db, 1, [{"id": "A", "maximum": 101}])
        budget.decide(db, 1, bid, "user", "defer")
        with pytest.raises(ValueError):
            budget.decide(db, 1, bid, "user", "approve", 100)
        assert budget.totals(db, 1) == 0


def test_default_auto_limit_is_100(store, monkeypatch):
    monkeypatch.delenv("CHUANGLIAN_DATA_AUTO_LIMIT", raising=False)
    assert budget.automatic_limit() == 100
    with quality.transaction(store, True) as db:
        first = budget.create(db, 1, [{"id": "A", "maximum": 100}])
        second = budget.create(db, 1, [{"id": "B", "maximum": 1}])
        assert db.execute("SELECT state FROM qa_data_budgets WHERE id=?", (first,)).fetchone()[0] == "approved"
        assert db.execute("SELECT state FROM qa_data_budgets WHERE id=?", (second,)).fetchone()[0] == "pending"
