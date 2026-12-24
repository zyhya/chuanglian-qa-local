"""A failed case-review check gets one automatic model repair round."""
import json
from pathlib import Path
from uuid import uuid4

import pytest

from backend import casework, coverage_audit, progress, quality, requirement_qa
from backend.runner import Runner
from backend.store import Store, now
from coverage_fixture import product_scope, record_resolved_review
from test_casework import fields


def repair_driver(tmp_path: Path, *, pass_after_repair: bool, final_pass: bool = True, initial_gap: bool = True,
                  initial_gap_count: int = 1, omit_first_independent: bool = False,
                  delay_independent: float = 0.0, initial_missing_method: bool = False):
    calls = tmp_path / "review-calls.txt"
    repair_prompt = tmp_path / "repair-prompt.txt"
    script = tmp_path / "review-driver"
    script.write_text('''#!/usr/bin/env python3
import json, sys
from pathlib import Path

root = Path.cwd()
job = json.loads(Path("submission.json").read_text())
project = "qa-" + str(job["id"])
prompt = sys.stdin.read()
calls = Path(COUNTER)

def log(name):
    with calls.open("a") as output:
        output.write(name + "\\n")

def read_json(path):
    return json.loads(path.read_text())

folder = root / "projects" / project / "artifacts"
if "逐项核对本次答复" in prompt:
    log("reply-review")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "questions.json").write_text(json.dumps({"reviewed": True, "summary": "ok", "processed_reply_ids": [],
        "questions": [{"id": "Q1", "status": "answered", "title": "口径", "source": "需求", "description": "差异",
                       "impact": "影响", "ask": "确认", "decision": "已确认", "answer_ref": "回复", "case_ids": ["A001"]}]}, ensure_ascii=False))
    sys.exit(0)

if "增量独立复核 projects/" in prompt:
    log("independent-incremental")
    spec = read_json(folder / "independent_review-delta-input.json")
    contract = read_json(folder / "coverage_contract.json")
    analysis = read_json(folder / "requirement_analysis.json")
    audit = read_json(folder / "coverage_audit.json")
    cases = read_json(root / "projects" / project / "cases/test_cases.json")["cases"]
    checks = []
    for unit in contract["units"]:
        if unit["id"] not in spec["affected_unit_ids"]:
            continue
        gap = not INCREMENTAL_PASS and unit["id"] == spec["affected_unit_ids"][0]
        checks.append({"id": unit["id"], "status": "gap" if gap else "covered",
                       "case_ids": [] if gap else [row["用例编号"] for row in cases],
                       "reason": "缺少优惠与赠课只读保留场景" if gap else "已核对新增用例与原文断言"})
    verdict = {"mode": "incremental", "base_cases_sha256": spec["base_cases_sha256"],
               "contract_sha256": audit["contract_sha256"], "cases_sha256": audit["cases_sha256"],
               "checks": checks,
               "method_reviews": [{"rule_id": rule["id"], "method": method["name"], "status": "confirmed",
                                    "reason": "增量范围方法已独立确认"}
                                   for rule in spec.get("analysis_rules", []) for method in rule.get("methods", [])]}
    (folder / "independent_review-delta.json").write_text(json.dumps(verdict, ensure_ascii=False))
    sys.exit(0)

if "独立复核 projects/" in prompt:
    final = "冻结前全量复核" in prompt
    log("independent-final" if final else "independent")
    if not final and DELAY_INDEPENDENT:
        import time
        time.sleep(DELAY_INDEPENDENT)
    if not final and OMIT_FIRST_INDEPENDENT:
        if sum(line == "independent" for line in calls.read_text().splitlines()) == 1:
            sys.exit(0)
    contract = read_json(folder / "coverage_contract.json")
    analysis = read_json(folder / "requirement_analysis.json")
    audit = read_json(folder / "coverage_audit.json")
    cases = read_json(root / "projects" / project / "cases/test_cases.json")["cases"]
    checks = []
    for index, unit in enumerate(contract["units"]):
        gap = index < INITIAL_GAP_COUNT and ((not final and INITIAL_GAP) or (final and not FINAL_PASS))
        checks.append({"id": unit["id"], "status": "gap" if gap else "covered",
                       "case_ids": [] if gap else [row["用例编号"] for row in cases],
                       "reason": (f"缺口{index + 1}：" + "核验明细" * 80) if gap else "已核对原文与断言"})
    method_reviews = [{"rule_id": rule["id"], "method": method["name"], "status": "confirmed",
                       "reason": "已按原文独立确认该方法及条件"}
                      for rule in analysis.get("rules", []) for method in rule.get("methods", [])]
    verdict = {"mode": "full", "contract_sha256": audit["contract_sha256"],
               "cases_sha256": audit["cases_sha256"], "checks": checks,
               "method_reviews": method_reviews}
    (folder / "independent_review.json").write_text(json.dumps(verdict, ensure_ascii=False))
    sys.exit(0)

if "平台自动发起第 1 轮" in prompt:
    log("repair")
    Path(REPAIR_PROMPT).write_text(prompt)
    rows = [{"用例编号": "A001", "备注": "【冒烟】", "用例标题": "夹具完整设计", "操作步骤": ["核对夹具"], "预期结果": ["明确断言"]},
            {"用例编号": "A002", "备注": "", "用例标题": "补充优惠赠课只读保留", "操作步骤": ["无权限重提"], "预期结果": ["只读保留"]}]
    sys.path[:0] = TEST_PATHS
    from coverage_fixture import write
    write(root, project, rows)
    audit = read_json(folder / "coverage_audit.json")
    for index in (0, 1):
        audit["units"][index]["points"][0]["assertions"].append(
            {"case_id": "A002", "assertion": "只读保留"})
    (folder / "coverage_audit.json").write_text(json.dumps(audit, ensure_ascii=False))
    sys.exit(0)

log("design")
sys.path[:0] = TEST_PATHS
from coverage_fixture import write
write(root, project, None)
if MISSING_METHOD:
    audit = read_json(folder / "coverage_audit.json")
    for unit in audit.get("units", []):
        for point in unit.get("points", []):
            point["method_coverage"] = []
    (folder / "coverage_audit.json").write_text(json.dumps(audit, ensure_ascii=False))
status = {name: "pending" for name in ("requirement_review", "requirement_qa", "function_tree", "coverage_matrix", "test_design", "case_review", "automation_mapping", "data_preparation", "execution", "report")}
status.update({name: "done" for name in ("requirement_review", "requirement_qa", "function_tree", "coverage_matrix", "test_design", "case_review")})
(folder.parent / "workflow_state.json").write_text(json.dumps({"project_id": project, "status": status, "stage_progress": {}}))
'''.replace("COUNTER", repr(str(calls))).replace("TEST_PATHS", repr([
        str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]))
            .replace("INCREMENTAL_PASS", repr(pass_after_repair))
            .replace("FINAL_PASS", repr(final_pass))
            .replace("INITIAL_GAP_COUNT", repr(initial_gap_count))
            .replace("INITIAL_GAP", repr(initial_gap))
            .replace("OMIT_FIRST_INDEPENDENT", repr(omit_first_independent))
            .replace("DELAY_INDEPENDENT", repr(delay_independent))
            .replace("MISSING_METHOD", repr(initial_missing_method))
            .replace("REPAIR_PROMPT", repr(str(repair_prompt))))
    script.chmod(0o700)
    return script, calls


def ticket(store):
    project = store.save_entry("projects", {"name": "自动补充评审", "enabled": True, "description": ""})
    return store.create(str(uuid4()), fields(project) | product_scope(
        store, project, "https://repair.example.test") | {
            "scope": "核对课程列表和详情\n## 补充范围\n保留只读赠课\n## 其他范围\n核对无权限提示"
        })["id"]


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
    expected_calls = ["design", "independent", "repair", "independent-incremental"]
    if pass_after_repair:
        expected_calls.append("independent-final")
    assert calls.read_text().splitlines() == expected_calls
    current = store.all()[0]
    if pass_after_repair:
        assert current["status"] == "blocked"
        assert current["result"]["reviewPreflight"]["state"] == "awaiting_start"
        assert {c["id"] for c in casework.dossier(store, tid)["cases"]} == {"A001", "A002"}
        run = next((store.directory / "runs").iterdir())
        artifacts = run / "projects" / f"qa-{tid}" / "artifacts"
        delta_input = json.loads((artifacts / "independent_review-delta-input.json").read_text())
        contract = json.loads((artifacts / "coverage_contract.json").read_text())
        assert delta_input["added_case_ids"] == ["A002"]
        assert delta_input["affected_unit_ids"] == [
            contract["units"][0]["id"], contract["units"][1]["id"]]
        assert len(delta_input["affected_unit_ids"]) < len(contract["units"])
        delta = json.loads((artifacts / "independent_review-delta.json").read_text())
        assert {item["id"] for item in delta["checks"]} == set(delta_input["affected_unit_ids"])
        final_verdict = json.loads((artifacts / "independent_review.json").read_text())
        assert final_verdict["mode"] == "full"
        assert len(final_verdict["checks"]) == len(contract["units"])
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
    expected_calls = ["design", "independent", "repair", "independent-incremental"]
    if pass_after_repair:
        expected_calls.append("independent-final")
    assert calls.read_text().splitlines() == expected_calls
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
async def test_auto_repair_closes_missing_method_mapping(tmp_path, monkeypatch):
    monkeypatch.delenv("CHUANGLIAN_INDEPENDENT_REVIEW", raising=False)
    store = Store(tmp_path / "data")
    tid = ticket(store)
    runner = Runner(store)
    runner.binary, calls = repair_driver(
        tmp_path, pass_after_repair=True, initial_gap=False, initial_missing_method=True,
    )
    job, lease = store.claim()
    await runner.execute(job, lease)
    assert calls.read_text().splitlines() == ["design", "repair", "independent-final"]
    current = store.all()[0]
    assert current["status"] == "blocked"
    assert current["result"]["reviewPreflight"]["state"] == "awaiting_start"
    run = next((store.directory / "runs").iterdir())
    artifacts = run / "projects" / f"qa-{tid}" / "artifacts"
    audit = json.loads((artifacts / "coverage_audit.json").read_text())
    assert all(
        point["method_coverage"]
        for unit in audit["units"] for point in unit["points"]
    )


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
    assert calls.read_text().splitlines() == [
        "design", "independent", "repair", "independent-incremental", "independent-final"]
    runs = casework.dossier(store, tid)["runs"]
    assert runs[0]["id"] == batch and runs[0]["status"] == "passed", runs
    assert {c["id"] for c in casework.dossier(store, tid)["cases"]} == {"A001", "A002"}
    with store.connect() as db:
        assert not db.execute("SELECT 1 FROM pending_case_review WHERE ticket_id=?", (tid,)).fetchone()


@pytest.mark.anyio
async def test_failed_freeze_review_blocks_without_approving_repair(tmp_path, monkeypatch):
    monkeypatch.delenv("CHUANGLIAN_INDEPENDENT_REVIEW", raising=False)
    store = Store(tmp_path / "data")
    tid = ticket(store)
    runner = Runner(store)
    runner.binary, calls = repair_driver(tmp_path, pass_after_repair=True, final_pass=False)
    job, lease = store.claim()
    await runner.execute(job, lease)
    assert calls.read_text().splitlines() == [
        "design", "independent", "repair", "independent-incremental", "independent-final"]
    current = store.all()[0]
    assert current["status"] == "blocked"
    assert "冻结前全量复核发现遗漏" in current["result"]["note"]
    with store.connect() as db:
        snapshot = progress.list_snapshots(
            db, [tid], runs=store.directory / "runs", include_internal_notes=True
        )[tid]
    assert "用例评审 · 阻塞" in snapshot["detail"]
    assert casework.dossier(store, tid)["cases"] == []
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM qa_design_drafts WHERE ticket=?", (tid,)).fetchone()[0] == 2


@pytest.mark.anyio
async def test_passing_first_full_review_does_not_repeat_full_review(tmp_path, monkeypatch):
    monkeypatch.delenv("CHUANGLIAN_INDEPENDENT_REVIEW", raising=False)
    store = Store(tmp_path / "data")
    tid = ticket(store)
    runner = Runner(store)
    runner.binary, calls = repair_driver(tmp_path, pass_after_repair=True, initial_gap=False)
    job, lease = store.claim()
    await runner.execute(job, lease)
    assert calls.read_text().splitlines() == ["design", "independent"]
    current = store.all()[0]
    assert current["status"] == "blocked"
    assert current["result"]["reviewPreflight"]["state"] == "awaiting_start"
    assert {c["id"] for c in casework.dossier(store, tid)["cases"]} == {"A001"}


@pytest.mark.anyio
async def test_running_independent_review_shows_in_progress_not_blocked(tmp_path, monkeypatch):
    monkeypatch.delenv("CHUANGLIAN_INDEPENDENT_REVIEW", raising=False)
    monkeypatch.setattr("backend.runner.WORKER_HEARTBEAT_INTERVAL", 0.05)
    store = Store(tmp_path / "data")
    tid = ticket(store)
    runner = Runner(store)
    runner.binary, _ = repair_driver(
        tmp_path, pass_after_repair=True, initial_gap=False, delay_independent=0.25)
    job, lease = store.claim()
    await runner.execute(job, lease)
    current = store.all()[0]
    workflow_events = [event["text"] for event in current["events"] if event.get("workflow")]
    assert any("用例评审 · 进行中" in text for text in workflow_events)
    assert not any("用例评审 · 阻塞" in text for text in workflow_events)


@pytest.mark.anyio
async def test_missing_independent_verdict_retries_without_using_repair_round(tmp_path, monkeypatch):
    monkeypatch.delenv("CHUANGLIAN_INDEPENDENT_REVIEW", raising=False)
    store = Store(tmp_path / "data")
    tid = ticket(store)
    runner = Runner(store)
    runner.binary, calls = repair_driver(
        tmp_path, pass_after_repair=True, initial_gap=False, omit_first_independent=True)
    job, lease = store.claim()
    await runner.execute(job, lease)
    assert calls.read_text().splitlines() == ["design", "independent", "independent"]
    current = store.all()[0]
    assert current["status"] == "blocked"
    assert current["result"]["reviewPreflight"]["state"] == "awaiting_start"
    assert {c["id"] for c in casework.dossier(store, tid)["cases"]} == {"A001"}


@pytest.mark.anyio
async def test_repair_prompt_receives_every_independent_gap(tmp_path, monkeypatch):
    monkeypatch.delenv("CHUANGLIAN_INDEPENDENT_REVIEW", raising=False)
    store = Store(tmp_path / "data")
    tid = ticket(store)
    runner = Runner(store)
    runner.binary, calls = repair_driver(tmp_path, pass_after_repair=True, initial_gap_count=2)
    job, lease = store.claim()
    await runner.execute(job, lease)
    assert "repair" in calls.read_text().splitlines()
    prompt = (tmp_path / "repair-prompt.txt").read_text()
    run = next((store.directory / "runs").iterdir())
    contract = json.loads((run / "projects" / f"qa-{tid}" / "artifacts/coverage_contract.json").read_text())
    assert contract["units"][0]["id"] in prompt
    assert contract["units"][1]["id"] in prompt
    assert "全部缺口章节" in prompt
    assert "缺口1：" in prompt and "缺口2：" in prompt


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


def test_incremental_plan_keeps_unaffected_checks_and_falls_back_on_unmapped_cases():
    contract = {"units": [{"id": "u1"}, {"id": "u2"}, {"id": "u3"}], "approved_exclusions": {}}
    before = [
        {"用例编号": "A001", "用例标题": "原用例", "操作步骤": ["核对"], "预期结果": ["明确断言"]}
    ]
    after = before + [
        {"用例编号": "A002", "用例标题": "新增用例", "操作步骤": ["补充"], "预期结果": ["明确断言"]}
    ]

    def audit(rows, extra=None):
        return {
            "contract_sha256": coverage_audit.digest(contract),
            "cases_sha256": coverage_audit.design_digest(rows),
            "units": [
                {"id": "u1", "points": [{"assertions": [{"case_id": "A001"}, *(
                    [{"case_id": "A002"}] if extra else [])]}]},
                {"id": "u2", "points": [{"assertions": [{"case_id": "A001"}]}]},
                {"id": "u3", "points": [{"assertions": [{"case_id": "A001"}]}]},
            ],
        }

    baseline = {
        "mode": "full",
        "contract_sha256": coverage_audit.digest(contract),
        "cases_sha256": coverage_audit.design_digest(before),
        "checks": [
            {"id": "u1", "status": "covered", "case_ids": ["A001"], "reason": "已核对"},
            {"id": "u2", "status": "gap", "case_ids": [], "reason": "上一轮遗漏"},
            {"id": "u3", "status": "covered", "case_ids": ["A001"], "reason": "已核对"},
        ],
    }
    plan = coverage_audit.incremental_plan(
        contract, before, after, audit(before), audit(after, extra=True), baseline
    )
    assert plan["added_case_ids"] == ["A002"]
    assert plan["affected_unit_ids"] == ["u1", "u2"]

    delta = {
        "mode": "incremental",
        "contract_sha256": plan["contract_sha256"],
        "base_cases_sha256": plan["base_cases_sha256"],
        "cases_sha256": plan["cases_sha256"],
        "checks": [
            {"id": "u1", "status": "covered", "case_ids": ["A001", "A002"], "reason": "新增场景已核对"},
            {"id": "u2", "status": "covered", "case_ids": ["A001"], "reason": "缺口已补齐"},
        ],
    }
    merged = coverage_audit.merge_incremental_review(contract, after, baseline, delta, plan["affected_unit_ids"])
    assert merged["checked_unit_ids"] == ["u1", "u2"]
    assert {item["id"]: item["status"] for item in merged["checks"]} == {
        "u1": "covered", "u2": "covered", "u3": "covered"}

    unmapped = before + [
        {"用例编号": "A003", "用例标题": "未映射用例", "操作步骤": ["补充"], "预期结果": ["明确断言"]}
    ]
    assert coverage_audit.incremental_plan(
        contract, before, unmapped, audit(before), audit(unmapped), baseline
    ) is None
    with pytest.raises(ValueError, match="受影响章节"):
        coverage_audit.merge_incremental_review(
            contract, after, baseline, delta | {"checks": delta["checks"][:1]}, plan["affected_unit_ids"]
        )
