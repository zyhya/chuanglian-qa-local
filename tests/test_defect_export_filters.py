import io

import pytest
from openpyxl import load_workbook

from backend import defects, quality
from test_defects import setup_ticket
from test_quality_workflow import HEADERS, authenticated


def move(db, issue_id, *steps):
    for action, state, changes in steps:
        row = db.execute("SELECT * FROM qa_issues WHERE id=?", (issue_id,)).fetchone()
        defects.transition(db, row, "admin", action, state, action, **changes)


@pytest.mark.anyio
async def test_defect_exports_follow_list_filters_and_severity_order(platform):
    client, store = platform
    await authenticated(client)
    tid, pid, _ = setup_ticket(store)
    items = [
        ("BUG-1", "api 库存校验失败", "致命", "draft"),
        ("BUG-2", "订单保存异常", "严重", "open"),
        ("BUG-3", "列表筛选异常", "一般", "assigned"),
        ("BUG-4", "页面文案错误", "轻微", "ready"),
        ("BUG-5", "待评估问题", None, "closed"),
    ]
    with quality.transaction(store, True) as db:
        for number, title, severity, state in items:
            record = {"title": title} | ({"severity": severity} if severity else {})
            issue_id = defects.insert(db, tid, "t1", pid, record, number)
            if state == "open":
                move(db, issue_id, ("confirm", "open", {}))
            elif state == "assigned":
                move(db, issue_id, ("confirm", "open", {}), ("assign", "assigned", {"handler": "张三"}))
            elif state == "ready":
                move(db, issue_id,
                     ("confirm", "open", {}),
                     ("assign", "assigned", {"handler": "张三"}),
                     ("handle", "ready", {"resolution": "已修复", "fix_version": "v2"}))
            elif state == "closed":
                move(db, issue_id,
                     ("confirm", "open", {}),
                     ("dismiss", "closed", {}))

    root = f"/api/tickets/{tid}/casework"

    async def exported(query=""):
        response = await client.get(root + "/export/defects" + query)
        response.raise_for_status()
        return [row["缺陷编号"] for row in response.json()["bugs"]]

    assert set(await exported()) == {"BUG-1", "BUG-2", "BUG-3", "BUG-4", "BUG-5"}
    assert await exported("?severity=严重") == ["BUG-2"]
    assert await exported("?state=draft") == ["BUG-1"]
    assert await exported("?state=open") == ["BUG-2"]
    assert await exported("?query=API") == ["BUG-1"]
    assert await exported("?query=BUG-3") == ["BUG-3"]
    assert await exported("?query=异常&state=open&severity=严重") == ["BUG-2"]
    assert await exported("?state=open&severity=致命") == []
    assert await exported("?order=high") == ["BUG-1", "BUG-2", "BUG-3", "BUG-4", "BUG-5"]
    assert await exported("?order=low") == ["BUG-4", "BUG-3", "BUG-2", "BUG-1", "BUG-5"]
    assert await exported("?order=high&severity=一般") == ["BUG-3"]

    filtered = await client.get(root + "/defects.xlsx?severity=严重&order=high")
    filtered.raise_for_status()
    sheet = load_workbook(io.BytesIO(filtered.content)).active
    rows = list(sheet.values)
    number_col = rows[0].index("缺陷编号")
    assert [row[number_col] for row in rows[1:]] == ["BUG-2"]

    ordered = await client.get(root + "/defects.xlsx?order=low")
    ordered.raise_for_status()
    sheet = load_workbook(io.BytesIO(ordered.content)).active
    rows = list(sheet.values)
    number_col = rows[0].index("缺陷编号")
    assert [row[number_col] for row in rows[1:]] == ["BUG-4", "BUG-3", "BUG-2", "BUG-1", "BUG-5"]
