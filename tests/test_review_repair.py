"""A failed case-review check gets one automatic model repair round."""
import json
from pathlib import Path
from uuid import uuid4

import pytest

from backend import casework, quality, requirement_qa
from backend.runner import Runner
from backend.store import Store, now
from coverage_fixture import product_scope, record_resolved_review
from test_casework import fields


def repair_driver(tmp_path: Path, *, pass_after_repair: bool):
    calls = tmp_path / "review-calls.txt"
    script = tmp_path / "review-driver"
    script.write_text('''#!/usr/bin/env python3
import json, sys
from pathlib import Path

root = Path.cwd()
job = json.loads(Path("submission.json").read_text())
project = "qa-" + str(job["id"])
prompt = sys.stdin.read()
calls = Path(COUNTER)
with calls.open("a") as output:
    if "独立复核 projects/" in prompt:
        output.write("independent\\n")
if "逐项核对本次答复" in prompt:
    with calls.open("a") as output:
        output.write("reply-review\\n")
    folder = root / "projects" / project / "artifacts"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "questions.json").write_text(json.dumps({"reviewed": True, "summary": "ok", "processed_reply_ids": [],
        "questions": [{"id": "Q1", "status": "answered", "title": "口径", "source": "需求", "description": "差异",
                       "impact": "影响", "ask": "确认", "decision": "已确认", "answer_ref": "回复", "case_ids": ["A001"]}]}, ensure_ascii=False))
    sys.exit(0)
folder = root / "projects" / project / "artifacts"
if "独立复核 projects/" in prompt:
    contract = json.loads((folder / "coverage_contract.json").read_text())
    audit = json.loads((folder / "coverage_audit.json").read_text())
    cases = json.loads((root / "projects" / project / "cases/test_cases.json").read_text())["cases"]
    count = sum(line == "independent" for line in calls.read_text().splitlines())
    checks = []
    for index, unit in enumerate(contract["units"]):
        gap = index == 0 and (count == 1 or FAIL_ALWAYS)
        checks.append({"id": unit["id"], "status": "gap" if gap else "covered",
                       "case_ids": [] if gap else [row["用例编号"] for row in cases],
                       "reason": "缺少优惠与赠课只读保留场景" if gap else "已核对原文与断言"})
    verdict = {"contract_sha256": audit["contract_sha256"], "cases_sha256": audit["cases_sha256"], "checks": checks}
    (folder / "independent_review.json").write_text(json.dumps(verdict, ensure_ascii=False))
    sys.exit(0)
if "平台自动发起第 1 轮" in prompt:
    with calls.open("a") as output:
        output.write("repair\\n")
    rows = [{"用例编号": "A001", "备注": "【冒烟】", "用例标题": "原设计覆盖", "操作步骤": ["核对"], "预期结果": ["明确断言"]},
            {"用例编号": "A002", "备注": "", "用例标题": "补充优惠赠课只读保留", "操作步骤": ["无权限重提"], "预期结果": ["只读保留"]}]
else:
    with calls.open("a") as output:
        output.write("design\\n")
    rows = None
sys.path[:0] = TEST_PATHS
from coverage_fixture import write
write(root, project, rows)
'''.replace("COUNTER", repr(str(calls))).replace("TEST_PATHS", repr([
        str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]))
            .replace("FAIL_ALWAYS", repr(not pass_after_repair)))
    script.chmod(0o700)
    return script, calls


def ticket(store):
    project = store.save_entry("projects", {"name": "自动补充评审", "enabled": True, "description": ""})
    return store.create(str(uuid4()), fields(project) | product_scope(
        store, project, "https://repair.example.test"))["id"]


@pytest.mark.anyio
@pytest.mark.parametrize("pass_after_repair", [True, False])
async def test_primary_review_repairs_once_then_passes_or_blocks(tmp_path, monkeypatch, pass_after_repair):
    monkeypatch.delenv("CHUANGLIAN_INDEPENDENT_REVIEW", raising=False)
    store = Store(tmp_path / "data")
    tid = ticket(store)
    runner = Runner(store)
    runner.binary, calls = repair_driver(tmp_path, pass_after_repair=pass_after_repair)
    job, lease = store.claim()
    await runner.execute(job, lease)
    assert calls.read_text().splitlines() == ["design", "independent", "repair", "independent"]
    current = store.all()[0]
    if pass_after_repair:
        assert current["status"] == "blocked"
        assert current["result"]["reviewPreflight"]["state"] == "awaiting_start"
        assert {c["id"] for c in casework.dossier(store, tid)["cases"]} == {"A001", "A002"}
    else:
        assert current["status"] == "blocked"
        assert "自动补充 1 轮后仍未通过" in current["result"]["note"]
        assert casework.dossier(store, tid)["cases"] == []
        with store.connect() as db:
            assert db.execute("SELECT count(*) FROM qa_design_drafts WHERE ticket=?", (tid,)).fetchone()[0] == 2


@pytest.mark.anyio
@pytest.mark.parametrize("pass_after_repair", [True, False])
async def test_manual_design_batch_also_repairs_once(tmp_path, monkeypatch, pass_after_repair):
    monkeypatch.delenv("CHUANGLIAN_INDEPENDENT_REVIEW", raising=False)
    store = Store(tmp_path / "data")
    tid = ticket(store)
    claimed, lease = store.claim()
    store.finish(tid, lease, "blocked", {"note": "等待重新评审"}, {})
    record_resolved_review(store, tid)
    casework.enqueue(store, tid, str(uuid4()), "design", [], now())
    runner = Runner(store)
    runner.binary, calls = repair_driver(tmp_path, pass_after_repair=pass_after_repair)
    batch, lease = store.claim()
    assert batch["caseTask"]["mode"] == "design"
    await runner.execute(batch, lease)
    assert calls.read_text().splitlines() == ["design", "independent", "repair", "independent"]
    rows = casework.dossier(store, tid)["runs"]
    if pass_after_repair:
        assert rows[0]["status"] == "passed", rows
        assert {c["id"] for c in casework.dossier(store, tid)["cases"]} == {"A001", "A002"}
    else:
        assert rows[0]["status"] == "blocked"
        assert "自动补充 1 轮后仍未通过" in rows[0]["note"]
        assert casework.dossier(store, tid)["cases"] == []
        with store.connect() as db:
            assert db.execute("SELECT count(*) FROM qa_design_drafts WHERE ticket=?", (tid,)).fetchone()[0] == 2


@pytest.mark.anyio
async def test_processed_replies_skip_redundant_reply_review_on_continuation(tmp_path, monkeypatch):
    monkeypatch.delenv("CHUANGLIAN_INDEPENDENT_REVIEW", raising=False)
    store = Store(tmp_path / "data")
    tid = ticket(store)
    resolved = {
        "reviewed": True, "summary": "答复已确认", "processed_reply_ids": [],
        "questions": [{"id": "Q1", "status": "answered", "title": "口径", "source": "需求",
                       "description": "差异", "impact": "影响", "ask": "确认", "decision": "已确认",
                       "answer_ref": "回复", "case_ids": ["A001"]}],
    }
    with quality.transaction(store, True) as db:
        db.execute("UPDATE tickets SET status='blocked',dispatchPhase='review',lease=NULL,updated=?,result=? WHERE id=?",
                   (now(), json.dumps({"note": "待评审", "files": []}), tid))
        review_id = db.execute("""INSERT INTO requirement_reviews(ticket_id,run,digest,document,created)
            VALUES(?,?,?,?,?)""", (tid, "qa-1-oldreview", "confirmed",
                                    json.dumps(resolved, ensure_ascii=False), now())).lastrowid
        db.execute("INSERT INTO pending_case_review VALUES(?,?)", (tid, review_id))
        quality.save_drafts(db, tid, [{"用例编号": "A001", "用例标题": "原草稿", "操作步骤": ["核对"],
                                       "预期结果": ["明确断言"], "需求依据": "Q1"}])
        batch = db.execute("""INSERT INTO case_runs(ticket_id,request_key,mode,selection,definitions,
            created,updated,resume_after_review) VALUES(?,?, 'design','[]','[]',?,?,1) RETURNING id""",
                           (tid, str(uuid4()), now(), now())).fetchone()[0]
    runner = Runner(store)
    runner.binary, calls = repair_driver(tmp_path, pass_after_repair=True)
    job, lease = store.claim()
    assert job["caseTask"]["id"] == batch and job["caseTask"]["replyReview"] is True
    await runner.execute(job, lease)
    assert calls.read_text().splitlines() == ["design", "independent", "repair", "independent"]
    runs = casework.dossier(store, tid)["runs"]
    assert runs[0]["id"] == batch and runs[0]["status"] == "passed", runs
    assert {c["id"] for c in casework.dossier(store, tid)["cases"]} == {"A001", "A002"}
    with store.connect() as db:
        assert not db.execute("SELECT 1 FROM pending_case_review WHERE ticket_id=?", (tid,)).fetchone()


def test_new_reply_without_approved_cases_only_requires_declared_case_ids(tmp_path):
    store = Store(tmp_path / "data")
    tid = ticket(store)
    question = {"id": "Q1", "status": "pending", "title": "口径", "source": "需求",
                "description": "差异", "impact": "影响", "ask": "确认"}
    previous = {"reviewed": True, "summary": "待确认", "processed_reply_ids": [], "questions": [question]}
    answered = question | {"status": "answered", "decision": "已确认", "answer_ref": "回复"}
    with quality.transaction(store, True) as db:
        quality.save_drafts(db, tid, [{"用例编号": "A001", "用例标题": "原草稿", "操作步骤": ["核对"],
                                       "预期结果": ["明确断言"], "需求依据": "Q1"}])
        current = {"reviewed": True, "summary": "已确认", "processed_reply_ids": [],
                   "questions": [answered | {"case_ids": ["A001"]}]}
        assert requirement_qa.affected_cases(db, tid, previous, current) == set()
        missing = {"reviewed": True, "summary": "已确认", "processed_reply_ids": [],
                   "questions": [answered | {"case_ids": []}]}
        assert requirement_qa.affected_cases(db, tid, previous, missing) is None
        invalid = {"reviewed": True, "summary": "已确认", "processed_reply_ids": [],
                   "questions": [answered | {"case_ids": ["UNKNOWN"]}]}
        assert requirement_qa.affected_cases(db, tid, previous, invalid) is None
