import io
import json
from uuid import uuid4
from zipfile import ZipFile
import pytest
from backend import requirement_qa as qa, casefiles
from backend.store import now
from test_casework import login, fields


def question(status='pending', **changes):
    return dict(id='Q01',title='数量上限冲突',source='正文6节与图14',description='正文50、图示100',impact='批量边界',ask='请确认数量上限',status=status,**changes)


def test_partial_reply_cannot_pass_qa_gate():
    doc=dict(reviewed=True,questions=[question()],processed_reply_ids=['r1'])
    with pytest.raises(ValueError,match='仍待确认'):qa.validate(doc,['r1'],require_resolved=True)
    with pytest.raises(ValueError,match='尚未解析'):qa.validate(doc,['r2'])
    doc['questions'][0]=question('answered',decision='50',answer_ref='r1')
    assert qa.validate(doc,['r1'],require_resolved=True)==[]
    doc['questions'][0]['answer_ref']=''
    with pytest.raises(ValueError,match='回复出处'):qa.validate(doc)


@pytest.mark.anyio
async def test_questions_download_reply_versions_and_ticket_scope(platform):
    client,store=platform
    project=store.save_entry('projects',dict(name='答疑项目',enabled=True,description=''))
    ticket=store.create(str(uuid4()),fields(project));tid=ticket['id']
    base=f'/api/tickets/{tid}/requirement-qa'
    assert (await client.get(base)).status_code==401
    await login(client)
    job,lease=store.claim()
    root=store.directory/'runs'/f'qa-{tid}-1234abcd';p=root/'projects'/f'qa-{tid}'/'artifacts';p.mkdir(parents=True)
    doc=dict(reviewed=True,summary='待数量确认',questions=[question()],processed_reply_ids=[])
    (p/'questions.json').write_text(json.dumps(doc))
    qa.ingest(store,tid,lease,root,f'qa-{tid}',casefiles.Redactor([]),now())
    book=(await client.get(base)).json();version=book['reviews'][0]['id']
    assert book['reviews'][0]['document']['questions'][0]['status']=='pending'
    md=await client.get(base+f'/reviews/{version}/md');assert '请确认数量上限' in md.text
    z=await client.get(base+f'/reviews/{version}/zip')
    with ZipFile(io.BytesIO(z.content)) as archive:assert '需求答疑清单.md' in archive.namelist()
    key=str(uuid4());body={'submission':json.dumps(dict(requestId=key,fields={}))}
    files={'requirement':('产品回复.md','Q01：50个'.encode())}
    assert (await client.post(base+'/replies',data=body,files=files)).status_code==403
    for _ in range(2):
        res=await client.post(base+'/replies',headers={'X-QA-Client':'workspace'},data=body,files=files)
        assert res.status_code==200
    ident=res.json()['id']
    book=(await client.get(base)).json()
    assert len(book['replies'])==1 and not book['replies'][0]['processed']
    assert book['reviews'][0]['document']['questions'][0]['status']=='pending'
    assert (await client.get(base+'/replies/'+ident)).content=='Q01：50个'.encode()
    other=store.create(str(uuid4()),fields(project))['id']
    assert (await client.get(f'/api/tickets/{other}/requirement-qa/replies/{ident}')).status_code==404
    assert (await client.get(f'/api/tickets/{other}/requirement-qa/reviews/{version}/md')).status_code==404
    sources,ids=qa.export_inputs(store,tid,root)
    assert ident in ids and any('previous-questions.json' in s for s in sources)
    doc['questions'][0]=question('answered',decision='每批最多50个',answer_ref=ident)
    doc['processed_reply_ids']=[ident]
    (p/'questions.json').write_text(json.dumps(doc))
    qa.ingest(store,tid,lease,root,f'qa-{tid}',casefiles.Redactor([]),now())
    qa.ingest(store,tid,lease,root,f'qa-{tid}',casefiles.Redactor([]),now())
    book=(await client.get(base)).json()
    assert len(book['reviews'])==2 and book['replies'][0]['processed']
    assert book['reviews'][1]['document']['questions'][0]['status']=='pending'
    assert book['reviews'][0]['document']['questions'][0]['status']=='answered'
    bad=await client.post(base+'/replies',headers={'X-QA-Client':'workspace'},data={'submission':json.dumps(dict(requestId=str(uuid4()),fields={}))},files={'requirement':('wrong.exe',b'x')})
    assert bad.status_code==422


def test_reply_attachment_validation():
    # The HTTP integration above checks authentication and same-ticket visibility.
    with pytest.raises(ValueError):qa.save_reply(None,1,'k','../escape.md',b'x',1)
    with pytest.raises(ValueError):qa.save_reply(None,1,'k','answer.md',b'',1)


@pytest.mark.anyio
async def test_continued_review_publishes_questions_from_interrupted_run(platform, monkeypatch):
    from backend import execution_resume
    from backend.runner import Runner

    client, store = platform
    await login(client)
    project = store.save_entry('projects', dict(name='续跑答疑', enabled=True, description=''))
    tid = store.create(str(uuid4()), fields(project))['id']
    _, lease = store.claim()
    project_code = f'qa-{tid}'
    root = store.directory / 'runs' / f'{project_code}-1234abcd'
    relative_path = f'projects/{project_code}/artifacts/questions.json'
    path = root / relative_path
    path.parent.mkdir(parents=True)
    doc = dict(reviewed=True, summary='待确认数量', questions=[question()])
    path.write_text(json.dumps(doc))
    (root / 'submission.json').write_text(json.dumps(dict(id=tid, phase='review')))
    execution_resume.remember(store, tid, None, lease, root.name)
    store.finish(tid, lease, 'blocked', {'note': '执行器连接中断', 'files': []}, {})

    driver = store.directory / 'resume-review-cli'
    driver.write_text(f'''#!/usr/bin/env python3
import json
from pathlib import Path
assert json.loads(Path('submission.json').read_text())['phase'] == 'review'
assert json.loads(Path({relative_path!r}).read_text()) == {doc!r}
''')
    driver.chmod(0o700)
    monkeypatch.setenv('CHUANGLIAN_CODEX_BIN', str(driver))
    target = store.execution_options(tid)['target']
    store.retry(tid, str(uuid4()), mode='continue', target=target)
    await Runner(store).execute(*store.claim())

    response = await client.get(f'/api/tickets/{tid}/requirement-qa')
    response.raise_for_status()
    assert [review['document']['questions'][0]['id'] for review in response.json()['reviews']] == ['Q01']
    ticket = store.all()[0]
    assert ticket['status'] == 'blocked' and 'Q01' in ticket['result']['note']


@pytest.mark.anyio
async def test_smoke_review_blocks_before_execution_and_survives_retries(platform, monkeypatch):
    import asyncio

    from backend import casework, runner as worker

    client, store = platform
    await login(client)
    project = store.save_entry("projects", dict(name="冒烟范围", enabled=True, description=""))
    tid = store.create(str(uuid4()), fields(project))["id"]
    driver = store.directory / "review-only-cli"
    driver.write_text("""#!/usr/bin/env python3
import sys,json,time
from pathlib import Path
job=json.loads(Path("submission.json").read_text())
if job.get("phase") != "review":
    Path("business-started").touch()
    sys.exit(1)
assert not Path(".qa-access.json").exists() and not Path("qa-pytest").exists()
sys.stdin.read()
Path("projects/qa-1/artifacts/questions.json").write_text(%r)
time.sleep(60)
""" % json.dumps({"reviewed": True, "questions": [question()]}))
    driver.chmod(0o700)
    monkeypatch.setenv("CHUANGLIAN_CODEX_BIN", str(driver))
    monkeypatch.setattr(worker, "WORKER_HEARTBEAT_INTERVAL", 0.05)
    monkeypatch.setattr(worker, "WAIT_FOR_REPLY_GRACE", 0.1)
    runner = worker.Runner(store)
    for attempt in range(2):
        if attempt:
            store.retry(tid, str(uuid4()))
        await asyncio.wait_for(runner.execute(*store.claim()), 5)
        ticket = store.all()[0]
        assert ticket["status"] == "blocked" and "Q01" in ticket["result"]["note"]
        qa_url = f"/api/tickets/{tid}/requirement-qa"
        assert not (await client.get(qa_url)).json()["active"]
        expected = {"awaitingReply": 1, "reviewPending": False}
        assert (await client.get(f"/api/tickets/{tid}")).json()["requirementQa"] == expected
        assert (await client.get("/api/tickets?include_progress=true")).json()["items"][0]["requirementQa"] == expected
    assert not list((store.directory / "runs").glob("*/business-started"))

    rows = [{"用例编号": code, "用例标题": code, "备注": "【冒烟】"} for code in ["S1", "S2"]]
    old = {"case_id": "S1", "status": "已通过", "actual_result": "上次执行"}
    with store.connect() as db:
        casework.persist(db, tid, 0, {"cases": rows, "outcomes": [old]})
    headers = {"X-QA-Client": "workspace"}
    for ids in (["S1"], ["S1", "S2"]):
        response = await client.post(f"/api/tickets/{tid}/case-runs", headers=headers,
                                     json={"mode": "execute", "caseIds": ids, "requestId": str(uuid4())})
        assert response.status_code == 409 and "Q01" in response.json()["detail"]
    assert "Q01" in casework.dossier(store, tid)["activity"]["executionBlock"]

    casework.enqueue(store, tid, str(uuid4()), "design", [], now())
    _, lease = store.claim()
    root = store.directory / "runs" / "qa-1-a1b2c3d4"
    artifacts = root / "projects/qa-1/artifacts"
    artifacts.mkdir(parents=True)
    path = artifacts / "questions.json"
    doc = {"reviewed": True, "questions": []}
    path.write_text(json.dumps(doc))
    with pytest.raises(qa.ExecutionBlocked, match="Q01"):
        qa.ingest(store, tid, lease, root, "qa-1", casefiles.Redactor([]), now())
    doc["questions"] = [question("answered", decision="50", answer_ref="产品确认")]
    path.write_text(json.dumps(doc))
    review = qa.ingest(store, tid, lease, root, "qa-1", casefiles.Redactor([]), now())
    assert "用例评审" in casework.dossier(store, tid)["activity"]["executionBlock"]
    store.save_design(tid, lease, rows, review)
    store.finish(tid, lease, "passed", {"note":"完成设计","files":[]}, {})
    batch = casework.enqueue(store, tid, str(uuid4()), "execute", ["S1"], now())
    claimed = store.claim()
    qa.save_reply(store, tid, str(uuid4()), "补充.md", b"new answer", now())
    await runner.execute(*claimed)
    book = casework.dossier(store, tid)
    assert book["runs"][0]["id"] == batch["id"] and book["runs"][0]["status"] == "blocked"
    assert "尚未解析" in book["runs"][0]["note"]
    assert book["cases"][0]["outcome"] == old
    assert not list((store.directory / "runs").glob("*/business-started"))


@pytest.mark.anyio
async def test_replies_lock_until_processed_and_clarification_is_requested(platform):
    client, store = platform
    await login(client)
    project = store.save_entry("projects", dict(name="答疑锁定", enabled=True, description=""))
    tid = store.create(str(uuid4()), fields(project))["id"]
    _, lease = store.claim()
    root = store.directory / "runs" / f"qa-{tid}-1234abcd"
    path = root / "projects" / f"qa-{tid}" / "artifacts" / "questions.json"
    path.parent.mkdir(parents=True)
    def version(status, processed, **changes):
        path.write_text(json.dumps({"reviewed": True, "questions": [question(status) | changes],
                                    "processed_reply_ids": processed}))
        return qa.ingest(store, tid, lease, root, f"qa-{tid}", casefiles.Redactor([]), now())

    url = f"/api/tickets/{tid}/requirement-qa/text-replies"
    headers = {"X-QA-Client": "workspace"}
    payload = {"requestId": str(uuid4()), "versionId": version("pending", []), "questionId": "Q01", "text": "50"}
    first = await client.post(url, headers=headers, json=payload)
    first.raise_for_status()
    ident = first.json()["id"]
    assert (await client.post(url, headers=headers, json=payload)).json()["id"] == ident
    payload.update(requestId=str(uuid4()), text="100")
    assert (await client.post(url, headers=headers, json=payload)).status_code == 409
    payload["versionId"] = version("clarify", [], ask="请明确边界值")
    assert (await client.post(url, headers=headers, json=payload)).status_code == 409
    payload["versionId"] = version("clarify", [ident], ask="请明确边界值")
    second = await client.post(url, headers=headers, json=payload)
    assert second.status_code == 201
    payload.update(requestId=str(uuid4()), versionId=version("answered", [ident, second.json()["id"]],
                                                           decision="100", answer_ref="产品回复"))
    assert (await client.post(url, headers=headers, json=payload)).status_code == 409
    assert len(qa.dossier(store, tid)["textReplies"]) == 2
    assert (await client.put(url + "/" + ident, headers=headers, json={
        "versionId": payload["versionId"], "revision": 0, "text": "再次修改",
    })).status_code == 409


@pytest.mark.anyio
async def test_submitter_notifications_and_online_replies_are_ticket_scoped(platform):
    client, store = platform
    await login(client)
    headers = {"X-QA-Client": "workspace"}
    project = store.save_entry("projects", dict(name="站内答疑", enabled=True, description=""))
    tid = store.create(str(uuid4()), fields(project))["id"]
    other = store.create(str(uuid4()), fields(project) | {"title": "别人的提测"})["id"]
    _, lease = store.claim()
    root = store.directory / "runs" / f"qa-{tid}-9876abcd"
    review_path = root / "projects" / f"qa-{tid}" / "artifacts" / "questions.json"
    review_path.parent.mkdir(parents=True)
    doc = {"reviewed": True, "questions": [question()]}
    review_path.write_text(json.dumps(doc))
    version = qa.ingest(store, tid, lease, root, f"qa-{tid}", casefiles.Redactor([]), now())
    assert (await client.get("/api/tickets?include_progress=true")).json()["items"][1]["requirementQa"] == {
        "awaitingReply": 1, "reviewPending": False,
    }
    credentials = {"username": "req-owner", "password": "fixture-secret"}
    response = await client.post("/api/submitters", headers=headers, json=credentials | {"displayName": "产品同学"})
    assert response.status_code == 201 and "password" not in response.json()
    account = response.json()["id"]
    assigned = await client.put(f"/api/tickets/{tid}/submitter", headers=headers, json={"accountId": account})
    assert assigned.json()["submitter"]["username"] == "req-owner"

    response = await client.post("/api/auth/login", json=credentials)
    assert response.status_code == 403
    response = await client.post("/api/auth/login", headers=headers, json=credentials)
    assert response.json()["user"]["role"] == "submitter"
    assert (await client.get("/api/auth/session")).json()["user"]["id"] == account
    assert (await client.get("/api/catalog")).status_code == 403
    assert (await client.get("/api/submitters")).status_code == 403
    assert (await client.get(f"/api/tickets/{tid}/casework")).status_code == 200
    assert (await client.get(f"/api/tickets/{other}/casework")).status_code == 404
    assert (await client.get(f"/api/submitter/tickets/{other}")).status_code == 404
    items = (await client.get("/api/submitter/tickets")).json()["items"]
    assert [item["id"] for item in items] == [tid]
    inbox = (await client.get("/api/submitter/notifications")).json()
    assert inbox["unread"] == 1 and inbox["items"][0]["ticketId"] == tid
    notice = inbox["items"][0]["id"]
    seen = await client.post(f"/api/submitter/notifications/{notice}/read", headers=headers)
    assert seen.status_code == 200
    qa.ingest(store, tid, lease, root, f"qa-{tid}", casefiles.Redactor([]), now())
    assert (await client.get("/api/submitter/notifications")).json()["unread"] == 0

    base = f"/api/tickets/{tid}/requirement-qa"
    payload = {"requestId": str(uuid4()), "questionId": "Q01", "versionId": version, "text": "每批最多 50 个"}
    assert (await client.post(base + "/text-replies", json=payload)).status_code == 403
    assert (await client.get(f"/api/tickets/{other}/requirement-qa")).status_code == 404
    assert (await client.post(f"/api/tickets/{other}/requirement-qa/text-replies", headers=headers, json=payload)).status_code == 404
    assert (await client.post(base + "/text-replies", headers=headers,
                              json=payload | {"versionId": version + 1})).status_code == 409
    empty_submission = await client.post(base + "/submit-review", headers=headers,
                                         json={"requestId": str(uuid4())})
    assert empty_submission.status_code == 409 and "先保存" in empty_submission.json()["detail"]
    first = await client.post(base + "/text-replies", headers=headers, json=payload)
    assert first.status_code == 201
    reply_id = first.json()["id"]
    assert (await client.post(base + "/text-replies", headers=headers, json=payload)).json()["id"] == reply_id
    book = (await client.get(base)).json()
    assert book["textReplies"][0]["author"] == "产品同学"
    assert book["textReplies"][0]["text"] == payload["text"]
    assert book["reviews"][0]["document"]["questions"][0]["status"] == "pending"
    updated = (await client.get(f"/api/submitter/tickets/{tid}")).json()
    assert updated["requirementQa"] == {"awaitingReply": 0, "reviewPending": True}
    assert not book["textReplies"][0]["submitted"]
    _, ids = qa.export_inputs(store, tid, root)
    assert ids == []
    edit_url = base + "/text-replies/" + reply_id
    edit = {"versionId": version, "revision": 0, "text": "更正为每批最多 60 个"}
    assert (await client.put(edit_url, json=edit)).status_code == 403
    assert (await client.put(f"/api/tickets/{other}/requirement-qa/text-replies/{reply_id}",
                             headers=headers, json=edit)).status_code == 404
    changed = await client.put(edit_url, headers=headers, json=edit)
    assert changed.json()["revision"] == 1
    assert (await client.put(edit_url, headers=headers, json=edit | {"text":"过期编辑"})).status_code == 409
    book = (await client.get(base)).json()
    (draft,) = book["textReplies"]
    assert draft["id"] == reply_id and draft["text"] == edit["text"] and not draft["submitted"]
    assert edit["text"] in (await client.get(base + "/replies/" + reply_id)).text

    review_url = base + "/submit-review"
    request = {"requestId": str(uuid4())}
    store.finish(tid, lease, "blocked", {"note": "原评审待答疑", "files": []}, {})
    assert (await client.post(review_url, json=request)).status_code == 403
    assert (await client.post(f"/api/tickets/{other}/requirement-qa/submit-review",
                              headers=headers, json=request)).status_code == 404
    assert (await client.post(review_url, headers=headers, json=request | {"mode": "execute"})).status_code == 422
    assert (await client.post(f"/api/tickets/{tid}/case-runs", headers=headers,
                              json=request | {"mode": "design"})).status_code == 403

    attachment = {"requirement": ("补充.md", b"Q01: 50")}
    form = {"submission": json.dumps({"requestId": str(uuid4()), "fields": {}})}
    assert (await client.post(f"/api/tickets/{other}/requirement-qa/replies",
                              headers=headers, data=form, files=attachment)).status_code == 404
    assert (await client.post(base + "/replies", headers=headers, data=form, files=attachment)).status_code == 200

    queued = await client.post(review_url, headers=headers, json=request)
    assert queued.status_code == 202 and queued.json()["mode"] == "design"
    (submitted,) = (await client.get(base)).json()["textReplies"]
    assert submitted["submitted"] and not submitted["processed"]
    assert (await client.put(edit_url, headers=headers, json=edit | {"revision":1})).status_code == 409
    paths, ids = qa.export_inputs(store, tid, root)
    assert reply_id in ids and len(ids) == 2
    text_path = next(p for p in paths if reply_id in p)
    assert edit["text"] in (root / text_path).read_text() and payload["text"] not in (root / text_path).read_text()
    assert (await client.post(review_url, headers=headers, json=request)).json()["id"] == queued.json()["id"]
    assert (await client.post(review_url, headers=headers, json={"requestId": str(uuid4())})).status_code == 409
    assert (await client.get(f"/api/submitter/tickets/{tid}")).json()["status"] == "queued"
    # The other ticket is first in the shared queue.
    other_job, other_lease = store.claim()
    store.finish(other_job["id"], other_lease, "passed", {"note": "结束", "files": []}, {})
    job, batch_lease = store.claim()
    assert job["id"] == tid and job["caseTask"]["mode"] == "design"
    assert (await client.get(f"/api/submitter/tickets/{tid}")).json()["status"] == "running"
    assert (await client.get("/api/submitter/tickets")).json()["items"][0]["status"] == "running"

    await login(client)
    team = (await client.get(f"/api/tickets/{tid}")).json()
    assert team["status"] == "blocked" and team["executionStatus"] == "running"
    assert (await client.get("/api/tickets?status=running")).json()["items"][0]["id"] == tid
    assert (await client.get("/api/tickets?status=blocked")).json()["total"] == 0
    assert (await client.get("/api/dashboard")).json()["counts"]["running"] == 1
    store.finish(tid, batch_lease, "blocked", {"note": "仍需澄清", "files": []}, {})
    finished = (await client.get(f"/api/tickets/{tid}")).json()
    assert finished.get("executionStatus", finished["status"]) == "blocked"
    assert (await client.put(edit_url, headers=headers, json=edit | {"revision":1})).status_code == 409
    assert (await client.put(f"/api/submitters/{account}/state", headers=headers, json={"enabled": False})).status_code == 200
    assert (await client.post("/api/auth/login", headers=headers, json=credentials)).status_code == 401
