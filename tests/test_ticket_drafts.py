import json
from uuid import uuid4

import pytest
from test_materials import team  # noqa: F401
from test_quality_workflow import HEADERS, authenticated
from test_roles import account, role

from backend import quality


@pytest.mark.anyio
async def test_draft_upload_revision_and_atomic_submission(team):  # noqa: F811
    client, store, fields = team
    draft_id = str(uuid4())
    endpoint = f"/api/ticket-drafts/{draft_id}"
    fields = fields | {"target": "", "apiDocUrl": ""}
    payload = {"fields": {"title": "未填完整的提测单", "projectId": fields["projectId"]}, "step": 1}
    saved = await client.put(
        endpoint, headers=HEADERS, data={"submission": json.dumps(payload)},
        files=[("requirement", ("requirement.md", b"# requirement")), ("api", ("openapi.json", b"{}"))],
    )
    saved.raise_for_status()
    original = saved.json()
    assert original["status"] == "draft" and original["step"] == 1
    assert len(original["files"]) == 2
    assert store.all() == []
    assert (await client.get("/api/dashboard")).json()["counts"]["all"] == 0
    listing = (await client.get("/api/tickets?include_drafts=true&status=draft&q=未填完整")).json()
    assert listing["items"] == [] and listing["total"] == 1 and listing["drafts"][0]["id"] == draft_id
    assert (await client.get("/api/tickets?include_drafts=true&status=passed")).json()["total"] == 0

    await authenticated(client)  # A fresh login session can access the same server draft.
    assert (await client.get(endpoint)).json() == original
    file_ids = [file["id"] for file in original["files"]]
    for file_id, content in zip(file_ids, (b"# requirement", b"{}")):
        file = await client.get(f"{endpoint}/attachments/{file_id}")
        assert file.content == content
        assert file.headers["cache-control"] == "private, no-store"

    update = payload | {"revision": 1, "fileIds": file_ids, "step": 2}
    refreshed = await client.put(endpoint, headers=HEADERS, json=update)
    assert refreshed.json()["revision"] == 2
    assert refreshed.json()["files"] == original["files"]
    assert (await client.put(endpoint, headers=HEADERS, json=update)).status_code == 409
    assert (await client.delete(endpoint + "?revision=1", headers=HEADERS)).status_code == 409

    request = {
        "submission": str(uuid4()),
        "fields": fields,
        "draft": {"id": draft_id, "revision": 1, "fileIds": file_ids},
    }
    assert (await client.post("/api/tickets", headers=HEADERS, json=request)).status_code == 409
    assert (await client.get(endpoint)).json()["revision"] == 2
    assert not store.all()
    request["draft"]["revision"] = 2
    submitted = await client.post("/api/tickets", headers=HEADERS, json=request)
    submitted.raise_for_status()
    ticket = submitted.json()["ticket"]
    assert [file["name"] for file in ticket["attachments"]] == ["requirement.md", "openapi.json"]
    assert (await client.get(endpoint)).status_code == 404
    assert (await client.post("/api/tickets", headers=HEADERS, json=request)).json()["ticket"]["id"] == ticket["id"]
    for file, content in zip(ticket["attachments"], (b"# requirement", b"{}")):
        assert (await client.get(f"/api/tickets/{ticket['id']}/attachments/{file['id']}")).content == content
    with quality.transaction(store) as db:
        assert db.execute("SELECT count(*) FROM ticket_draft_files").fetchone()[0] == 0


@pytest.mark.anyio
async def test_drafts_are_account_private_and_delete_their_attachments(platform):
    client, store = platform
    await authenticated(client)
    rid = await role(client, "个人提测人", ["my-tickets"])
    _, first = await account(client, "draft-owner", rid)
    _, second = await account(client, "different-account", rid)
    draft_id = str(uuid4())
    endpoint = f"/api/ticket-drafts/{draft_id}"
    await client.post("/api/auth/login", headers=HEADERS, json=first)
    body = {"fields": {"title": "个人草稿", "apiAuth": {"type": "bearer"}}}
    leaked = {"fields": {"apiAuth": {"type": "bearer", "secret": "unsupported-value"}}}
    assert (await client.put(endpoint, headers=HEADERS, json=leaked)).status_code == 422
    saved = await client.put(endpoint, headers=HEADERS, data={"submission": json.dumps(body)},
                             files=[("requirement", ("doc.md", b"# owner"))])
    saved.raise_for_status()
    file_id = saved.json()["files"][0]["id"]
    file_url = f"{endpoint}/attachments/{file_id}"
    assert (await client.get("/api/submitter/tickets?include_drafts=true")).json()["drafts"][0]["id"] == draft_id
    assert (await client.delete(endpoint + "?revision=1")).status_code == 403
    for other in (second, {"username": "admin", "password": "fixture-password"}):
        await client.post("/api/auth/login", headers=HEADERS, json=other)
        assert (await client.get(endpoint)).status_code == 404
        assert (await client.get(file_url)).status_code == 404
        assert (await client.put(endpoint, headers=HEADERS, json=body)).status_code == 404
        assert (await client.delete(endpoint + "?revision=1", headers=HEADERS)).status_code == 404
    await client.post("/api/auth/login", headers=HEADERS, json=first)
    (await client.delete(endpoint + "?revision=1", headers=HEADERS)).raise_for_status()
    assert (await client.get(endpoint)).status_code == 404
    assert (await client.get(file_url)).status_code == 404
    assert (await client.get("/api/submitter/tickets?include_drafts=true&status=draft")).json()["total"] == 0
    with quality.transaction(store) as db:
        assert db.execute("SELECT count(*) FROM ticket_draft_files").fetchone()[0] == 0
