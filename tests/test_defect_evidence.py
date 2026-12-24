"""Evidence is scoped to the immutable report, regardless of the editable notes."""

from base64 import b64decode
import json
from zipfile import ZipFile

import pytest
from test_defects import setup_ticket
from test_quality_workflow import HEADERS, authenticated, definition
from test_roles import account, role

from backend import casework, issue_evidence, quality

PNG = b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def test_evidence_note_extracts_each_path_without_mixing_names():
    note = "证据：evidence/one.png、./evidence/第二张.png；截图 evidence/original.png。"
    assert list(issue_evidence.paths(note)) == [
        "evidence/one.png",
        "evidence/第二张.png",
        "evidence/original.png",
    ]


def fixture(store, tid):
    root = store.directory / "runs"
    report = root / f"qa-{tid}-aabbccdd" / "reports" / f"qa-{tid}" / "batch"
    folder = report / "evidence"
    folder.mkdir(parents=True)
    (folder / "one.png").write_bytes(PNG)
    (folder / "fake.png").write_bytes(b"<html>bad</html>")
    (folder / "private.png").write_bytes(PNG)
    (report / "outside.png").write_bytes(PNG)
    (folder / "escaped.png").symlink_to(report / "outside.png")
    archive = report / "evidence.zip"
    with ZipFile(archive, "w") as z:
        z.writestr("evidence/第二张.png", PNG)
        z.writestr("evidence/details.json", b'{"id":42}')
        z.writestr("evidence/not-listed.png", PNG)
    raw = [
        "evidence/one.png",
        "evidence/第二张.png",
        "evidence/details.json",
        "evidence/one.png",
        "evidence/../outside.png",
        "evidence/escaped.png",
        "evidence/fake.png",
        "evidence/missing.png",
        "https://example.test/a.png",
        "/tmp/private.png",
        "evidence/action.svg",
        "evidence/../../other.json",
    ]
    with quality.transaction(store, True) as db:
        casework.persist(
            db,
            tid,
            0,
            dict(
                defects=[
                    {"缺陷编号": "BUG-1", "严重程度": "一般", "标题": "旧值", "用例编号": "C1", "证据": raw}
                ],
                assets={"evidence": str(archive.relative_to(root))},
            ),
        )
        iid = db.execute("SELECT id FROM qa_issues WHERE ticket=?", (tid,)).fetchone()[
            0
        ]
    return f"/api/tickets/{tid}/issues/{iid}", report


@pytest.mark.anyio
async def test_evidence_files_are_bound_to_ticket_defect_and_attempt(
    platform, monkeypatch
):
    client, store = platform
    await authenticated(client)
    tid, _, _ = setup_ticket(store)
    issue, folder = fixture(store, tid)
    root = issue + "/evidence"
    entries = (await client.get(root)).json()
    assert [e["name"] for e in entries] == [
        "one.png",
        "第二张.png",
        "details.json",
        "escaped.png",
        "fake.png",
        "missing.png",
    ]
    assert len({f["key"] for f in entries}) == len(entries)
    urls = [root + "/" + e["key"] for e in entries]
    for url in urls[:2]:
        response = await client.get(url)
        assert (
            response.content == PNG and response.headers["content-type"] == "image/png"
        )
        assert response.headers["content-disposition"].startswith("inline;")
        assert response.headers["x-content-type-options"] == "nosniff"
        assert "no-store" in response.headers["cache-control"]
        assert (
            (await client.get(url + "?download=true"))
            .headers["content-disposition"]
            .startswith("attachment;")
        )
    log = await client.get(urls[2])
    assert log.json() == {"id": 42} and log.headers["content-disposition"].startswith(
        "attachment;"
    )
    for url in urls[3:] + [
        root + "/bogus",
        urls[0].replace(f"/tickets/{tid}/", "/tickets/999/"),
    ]:
        assert (await client.get(url)).status_code == 404
    assert (
        await client.post(
            issue,
            headers=HEADERS,
            json={"action": "confirm", "record": {"evidence": "evidence/private.png"}},
        )
    ).status_code == 200
    assert (await client.get(root)).json() == entries
    # The old batch is archived, then a newer run uses the same filename.
    with quality.transaction(store, True) as db:
        db.execute("UPDATE ticket_defects SET batch=-1 WHERE ticket_id=?", (tid,))
        db.execute("UPDATE case_assets SET batch=-1 WHERE ticket_id=?", (tid,))
        db.execute(
            "INSERT INTO ticket_attempts(ticket_id,attempt,status,finished,files) VALUES(?,1,'failed',0,'{}')",
            (tid,),
        )
        new = folder.parent / "other" / "evidence.zip"
        new.parent.mkdir()
        with ZipFile(new, "w") as z:
            z.writestr("evidence/第二张.png", PNG + b"other-batch")
        db.execute(
            "INSERT INTO case_assets VALUES(?,0,'evidence',?)",
            (tid, str(new.relative_to(store.directory / "runs"))),
        )
    assert (await client.get(urls[1])).content == PNG
    monkeypatch.setattr(issue_evidence, "MAX_BYTES", 10)
    for url in urls[:2]:
        assert (await client.get(url)).status_code == 404


@pytest.mark.anyio
async def test_evidence_personal_read_is_scoped_to_owner(platform):
    client, store = platform
    await authenticated(client)
    tid, _, _ = setup_ticket(store)
    issue, _ = fixture(store, tid)
    root = issue + "/evidence"
    url = root + "/" + (await client.get(root)).json()[0]["key"]
    role_id = await role(client, "仅本人", ["my-tickets"])
    uid, owner = await account(client, "proof-owner", role_id)
    _, other = await account(client, "proof-other", role_id)
    assert (
        await client.put(
            f"/api/tickets/{tid}/submitter", headers=HEADERS, json={"accountId": uid}
        )
    ).status_code == 200
    client.cookies.clear()
    assert (await client.get(url)).status_code == 401
    for credentials, expected in [(other, 404), (owner, 200)]:
        assert (
            await client.post("/api/auth/login", headers=HEADERS, json=credentials)
        ).status_code == 200
        assert (await client.get(root)).status_code == expected
        assert (await client.get(url)).status_code == expected
        assert (
            await client.post(issue, headers=HEADERS, json={"action": "confirm"})
        ).status_code == expected
    assert (await client.get(url)).content == PNG


@pytest.mark.anyio
async def test_selected_batch_evidence_without_report_archive(platform):
    client, store = platform
    await authenticated(client)
    tid, _, _ = setup_ticket(store)
    run = f"qa-{tid}-deadbeef"
    report = store.directory / "runs" / run / "reports" / f"qa-{tid}" / f"qa-{tid}-selection-7"
    (report / "evidence" / "OR-019").mkdir(parents=True)
    (report / "evidence" / "OR-019" / "owner-changed-no-reason.png").write_bytes(PNG)
    evidence = "evidence/OR-019/owner-changed-no-reason.png"
    with quality.transaction(store, True) as db:
        db.execute(
            """INSERT INTO case_runs(id,ticket_id,request_key,mode,selection,definitions,status,created,updated,outcomes)
               VALUES(7,?,?,?,?,?,?,?,?,?)""",
            (
                tid,
                "execute-evidence-fixture",
                "execute",
                json.dumps(["C1"]),
                json.dumps([definition("C1", "商品库存")], ensure_ascii=False),
                "failed",
                quality.stamp(),
                quality.stamp(),
                json.dumps([{"case_id": "C1", "status": "未通过", "evidence": [evidence]}], ensure_ascii=False),
            ),
        )
        db.execute(
            "INSERT INTO execution_workspaces(ticket,ref,directory) VALUES(?,?,?)",
            (tid, "b7", run),
        )
        casework.persist(
            db,
            tid,
            7,
            {
                "defects": [
                    {
                        "缺陷编号": "BUG-SEL-001",
                        "严重程度": "严重",
                        "标题": "证据读取回归",
                        "用例编号": "C1",
                        "证据": evidence + "；红框标出结果区域",
                    }
                ]
            },
        )
        iid = db.execute(
            "SELECT id FROM qa_issues WHERE ticket=? AND number=?", (tid, "BUG-SEL-001")
        ).fetchone()[0]
    root = f"/api/tickets/{tid}/issues/{iid}/evidence"
    entries = (await client.get(root)).json()
    images = [entry for entry in entries if entry["image"]]
    assert [entry["path"] for entry in images] == [evidence]
    response = await client.get(root + "/" + images[0]["key"])
    assert response.status_code == 200
    assert response.content == PNG and response.headers["content-type"] == "image/png"


@pytest.mark.anyio
async def test_legacy_evidence_falls_back_within_ticket_workspace(platform):
    client, store = platform
    await authenticated(client)
    tid, _, _ = setup_ticket(store)
    run = f"qa-{tid}-deadbeef"
    root = store.directory / "runs" / run
    old_report = root / "reports" / f"qa-{tid}" / f"qa-{tid}-older-report" / "evidence"
    artifacts = root / "projects" / f"qa-{tid}" / "artifacts" / "evidence"
    old_report.mkdir(parents=True)
    artifacts.mkdir(parents=True)
    (old_report / "older.png").write_bytes(PNG)
    (artifacts / "annotated.png").write_bytes(PNG)
    with quality.transaction(store, True) as db:
        db.execute("INSERT INTO execution_workspaces(ticket,ref,directory) VALUES(?,?,?)", (tid, "t1", run))
        casework.persist(
            db,
            tid,
            0,
            {
                "defects": [
                    {
                        "缺陷编号": "BUG-LEGACY-001",
                        "严重程度": "严重",
                        "标题": "历史证据回退路径",
                        "用例编号": "C1",
                        "证据": ["evidence/older.png", "evidence/annotated.png"],
                    }
                ]
            },
        )
        iid = db.execute(
            "SELECT id FROM qa_issues WHERE ticket=? AND number=?", (tid, "BUG-LEGACY-001")
        ).fetchone()[0]
    base = f"/api/tickets/{tid}/issues/{iid}/evidence"
    entries = {entry["path"]: entry for entry in (await client.get(base)).json()}
    for path in ("evidence/older.png", "evidence/annotated.png"):
        response = await client.get(base + "/" + entries[path]["key"])
        assert response.status_code == 200, path
        assert response.content == PNG and response.headers["content-type"] == "image/png"
