"""Manual case edits only re-review the frozen change scope and baseline."""
import json
from pathlib import Path
from uuid import uuid4

import pytest

from backend import casework, coverage_audit, quality, review_incremental
from backend.runner import Runner
from backend.store import Store, now
from coverage_fixture import AXES, method_reviews, product_scope, record_resolved_review
from test_casework import fields


def _row(code, title, expected, module="模块一", smoke=False):
    return {
        "用例编号": code,
        "用例标题": title,
        "测试模块": module,
        "前置条件": "已登录",
        "操作步骤": ["执行步骤"],
        "预期结果": [expected],
        "需求依据": "scope.md#L1",
        "优先级": "高",
        "备注": "【冒烟】" if smoke else "",
    }


def _write_run(store, tid, rows, *, gap=False, full_marker=False):
    project = f"qa-{tid}"
    root = store.directory / "runs" / f"{project}-{uuid4().hex[:8]}"
    (root / "projects" / project / "artifacts").mkdir(parents=True)
    (root / "projects" / project / "cases").mkdir(parents=True)
    (root / "scope.md").write_text("# 范围\n核对创建和修改后的业务结果\n", encoding="utf-8")
    contract = coverage_audit.build_contract(root, ["scope.md"])
    contract["independent_review"] = True
    contract["source_base"] = "../.."
    unit_id = contract["units"][0]["id"]
    assertions = [{"case_id": row["用例编号"], "assertion": row["预期结果"][0]} for row in rows]
    dims = {axis: {"not_applicable_reason": "夹具不涉及该维度"} for axis in AXES}
    rule = {
        "id": "R001", "unit_ids": [unit_id], "statement": "创建或修改后回查成功",
        "categories": ["crud"],
        "methods": [{"name": "scenario", "items": [{
            "id": "R001-S1", "condition": "创建或修改业务", "expected": "结果独立回查成功",
        }]}],
    }
    analysis = {
        "schema_version": 2, "contract_sha256": coverage_audit.analysis_digest(contract),
        "rules": [rule],
    }
    audit = {
        "contract_sha256": coverage_audit.digest(contract),
        "analysis_sha256": coverage_audit.digest(analysis),
        "cases_sha256": coverage_audit.design_digest(rows),
        "units": [{"id": unit_id, "points": [{
            "rule": "创建或修改后回查成功", "analysis_rule_ids": ["R001"],
            "assertions": assertions, "dimensions": dims,
            "method_coverage": [{
                "rule_id": "R001", "method": "scenario", "item_id": "R001-S1",
                "case_id": rows[0]["用例编号"],
            }],
        }]}],
        "baseline": [],
        "smoke": [{
            "core_function": "核心创建", "source_unit_ids": [unit_id],
            "case_ids": [row["用例编号"] for row in rows if row["备注"].startswith("【冒烟】")],
            "business_endpoint": "保存成功", "readback": "按编号独立回查",
        }] if any(row["备注"].startswith("【冒烟】") for row in rows) else [],
        "reviews": [
            {"round": 1, "source_based": True, "notes": "按原文逐条核对"},
            {"round": 2, "source_based": True, "notes": "从原文再次反查"},
        ],
        "unresolved_gaps": [],
    }
    checks = [{
        "id": unit_id, "status": "gap" if gap else "covered", "case_ids": [] if gap else [r["用例编号"] for r in rows],
        "reason": "缺少更新后回查" if gap else "已核对原文与当前断言",
    }]
    verdict = {"mode": "full" if full_marker else "incremental-merged", "contract_sha256": audit["contract_sha256"],
               "cases_sha256": audit["cases_sha256"], "checks": checks,
               "method_reviews": method_reviews(analysis)}
    matrix = {"project_id": project, "matrix": [{
        "feature_id": "F1", "feature_point": "模块一", "source_type": "coverage", "source_ref": "scope.md#L1",
        "case_ids": [row["用例编号"] for row in rows], "coverage_status": "covered", "uncovered_reason": "",
    }, {
        "feature_id": "F2", "feature_point": "模块二", "source_type": "coverage", "source_ref": "scope.md#L1",
        "case_ids": [], "coverage_status": "uncovered", "uncovered_reason": "尚无关联用例",
    }]}
    artifacts = root / "projects" / project / "artifacts"
    (artifacts / "coverage_contract.json").write_text(json.dumps(contract, ensure_ascii=False))
    (artifacts / "requirement_analysis.json").write_text(json.dumps(analysis, ensure_ascii=False))
    (artifacts / "coverage_audit.json").write_text(json.dumps(audit, ensure_ascii=False))
    (artifacts / "independent_review.json").write_text(json.dumps(verdict, ensure_ascii=False))
    (artifacts / "coverage_matrix.json").write_text(json.dumps(matrix, ensure_ascii=False))
    (root / "projects" / project / "cases/test_cases.json").write_text(json.dumps({"project_id": project, "cases": rows}, ensure_ascii=False))
    return root, contract, audit, verdict, matrix


def _ticket(store, rows, *, gap=False, full_marker=False):
    project = store.save_entry("projects", {"name": "增量复核", "enabled": True, "description": ""})
    payload = fields(project) | product_scope(store, project, "https://incremental.example.test") | {
        "scope": "核对创建和修改后的业务结果",
    }
    tid = store.create(str(uuid4()), payload)["id"]
    record_resolved_review(store, tid)
    root, contract, audit, verdict, matrix = _write_run(store, tid, rows, gap=gap, full_marker=full_marker)
    if not gap:
        with quality.transaction(store, True) as db:
            ticket = quality.ticket_row(db, tid)
            casework.persist(db, tid, 0, {"cases": rows})
            quality.record_reviewed_cases(db, tid, rows)
            quality.capture_coverage(db, tid, contract, audit)
            from backend import ticket_functions
            ticket_functions.capture_matrix(db, tid, matrix)
            db.execute("UPDATE qa_review_context SET checkpoint=? WHERE ticket=?", (root.name, tid))
            db.execute(
                """UPDATE tickets SET status='blocked',dispatchPhase='review',lease=NULL,result=?,updated=? WHERE id=?""",
                (json.dumps({"awaitingQA": True, "note": "两轮用例评审已通过，等待开发交付并开始测试。", "files": [], "reviewBatch": 1}), now(), tid),
            )
        review_incremental.capture_full(store, tid, root, f"qa-{tid}")
    return tid


def _edit(store, tid, code, definition, *, feature_id=None):
    with quality.transaction(store, True) as db:
        row = next((item for item in quality.review_rows(db, tid) if item["code"] == code), {"token": ""})
        quality.review(
            db, tid, [{"code": code, "token": row["token"], "definition": definition, "featureId": feature_id}],
            "edit", False, store=store,
        )


def _driver(tmp_path, *, independent_gap=False):
    calls = tmp_path / "incremental-calls.txt"
    script = tmp_path / "incremental-driver"
    script.write_text('''#!/usr/bin/env python3
import json, sys
from pathlib import Path
root = Path.cwd()
prompt = sys.stdin.read()
calls = Path(CALLS_PATH)
def log(name):
    with calls.open("a") as out: out.write(name + "\\n")
def read(path): return json.loads(path.read_text())
if "增量用例复核 projects/" in prompt:
    log("incremental-review")
    spec = read(root / "inputs/review-scope.json")
    evidence = read(root / "inputs/scope-evidence.json")
    cases = read(root / "inputs/scope-cases.json")["cases"]
    compact = evidence["unitEvidence"][0]["baselineAudit"]
    analysis_rules = {rule["id"]: rule for rule in evidence.get("analysisRules", [])}
    patch_points = []
    for point in compact.get("points", []):
        method_coverage = []
        for rule_id in point.get("analysisRuleIds", []):
            for method in analysis_rules[rule_id].get("methods", []):
                for item in method.get("items", []):
                    for row in cases:
                        method_coverage.append({"rule_id": rule_id, "method": method["name"],
                                                "item_id": item["id"], "case_id": row["用例编号"]})
        patch_points.append({
            "rule": point["rule"],
            "analysis_rule_ids": point.get("analysisRuleIds", []),
            "assertions": [{"case_id": row["用例编号"], "assertion": row["预期结果"][0]} for row in cases],
            "dimensions": {},
            "method_coverage": method_coverage,
        })
    patch = {"id": compact["id"], "points": patch_points}
    out = {"mode": "incremental", "baseline_version": spec["baselineVersion"],
           "contract_sha256": spec["contract_sha256"], "base_cases_sha256": spec["base_cases_sha256"],
           "cases_sha256": spec["cases_sha256"], "unit_patches": [patch], "original_review_rules": [],
           "baseline_assertions": [], "smoke": evidence["smoke"] if spec["scope_smoke_case_ids"] else [], "review_notes": {"round1": "核对本次修改断言", "round2": "再次从原始片段反查"},
           "unresolved_gaps": []}
    (root / "artifacts/incremental_review.json").write_text(json.dumps(out, ensure_ascii=False))
    sys.exit(0)
if "只检查本次冻结" in prompt:
    log("independent-incremental")
    spec = read(root / "inputs/incremental-independent.json")
    scope = read(root / "inputs/review-scope.json")
    checks = []
    for ident in spec["affected_unit_ids"]:
        gap = GAP and ident == spec["affected_unit_ids"][0]
        checks.append({"id": ident, "status": "gap" if gap else "covered",
                       "case_ids": [] if gap else scope["scope_case_ids"],
                       "reason": "缺少边界场景" if gap else "已按原始片段核对本次新增与修改用例"})
    out = {"mode": "incremental", "base_cases_sha256": spec["base_cases_sha256"],
           "contract_sha256": spec["contract_sha256"], "cases_sha256": spec["cases_sha256"], "checks": checks}
    reviews = []
    for rule in spec.get("analysis_rules", []):
        for method in rule.get("methods", []):
            method_gap = GAP and len(reviews) == 0
            reviews.append({"rule_id": rule["id"], "method": method["name"],
                            "status": "gap" if method_gap else "confirmed",
                            "reason": "缺少等价类或流程条件" if method_gap else "已按原始资料独立推导确认"})
    out["method_reviews"] = reviews
    (root / "artifacts/incremental_independent.json").write_text(json.dumps(out, ensure_ascii=False))
    sys.exit(0)
log("unexpected-full-review")
sys.exit(2)
'''.replace("CALLS_PATH", repr(str(calls))).replace("GAP", repr(independent_gap)))
    script.chmod(0o700)
    return script, calls


@pytest.mark.anyio
@pytest.mark.parametrize("scenario", ["modified", "added", "module_changed"])
async def test_manual_change_runs_only_scoped_incremental_review(tmp_path, monkeypatch, scenario):
    monkeypatch.delenv("CHUANGLIAN_INDEPENDENT_REVIEW", raising=False)
    store = Store(tmp_path / "data")
    rows = [_row("A001", "核心创建", "创建成功并回查", smoke=True), _row("B001", "原有修改", "修改成功并回查")]
    tid = _ticket(store, rows)
    with quality.transaction(store) as db:
        before = {row["code"]: row for row in quality.review_rows(db, tid)}
    if scenario == "modified":
        edited = rows[1] | {"预期结果": ["修改后的预期并独立回查"]}
        _edit(store, tid, "B001", edited, feature_id="F1")
        expected_modified, expected_added = 1, 0
    elif scenario == "added":
        added = _row("C001", "新增校验", "新增场景回查成功")
        _edit(store, tid, "C001", added, feature_id="F1")
        expected_modified, expected_added = 0, 1
    else:
        edited = rows[1] | {"测试模块": "模块二", "预期结果": ["修改后的预期并独立回查"]}
        _edit(store, tid, "B001", edited, feature_id="F1")
        expected_modified, expected_added = 1, 0
    with quality.transaction(store) as db:
        preview = review_incremental.preview(store, db, tid)
        assert preview["available"] and preview["mode"] == "incremental", preview
        assert preview["modified"] == expected_modified and preview["added"] == expected_added
        assert preview["features"] and preview["units"]
        if scenario == "module_changed":
            assert {item["featureId"] for item in preview["features"]} == {"F1", "F2"}
        assert f"其余 {preview['unchanged']} 条沿用已评审结论" in preview["summary"]
        result = quality.review(db, tid, [], "revise", False, store=store)
        assert result["mode"] == "incremental"
    job, lease = store.claim()
    assert job["incrementalReview"]["caseIds"]
    runner = Runner(store)
    runner.binary, calls = _driver(tmp_path)
    await runner.execute(job, lease)
    assert calls.read_text().splitlines() == ["incremental-review", "independent-incremental"]
    current = store.all()[0]
    assert current["status"] == "blocked"
    assert current["result"]["reviewPreflight"]["state"] == "awaiting_start"
    with quality.transaction(store) as db:
        after = {row["code"]: row for row in quality.review_rows(db, tid)}
        assert all(row["decision"] == "approved" for row in after.values())
        assert after["A001"]["token"] == before["A001"]["token"]
        assert db.execute("SELECT source FROM qa_approvals WHERE ticket=? AND code='A001'", (tid,)).fetchone()[0] == "two-rounds"
        if scenario == "modified":
            assert db.execute("SELECT source FROM qa_approvals WHERE ticket=? AND code='B001'", (tid,)).fetchone()[0] == "incremental"
            assert after["B001"]["definition"]["预期结果"] == ["修改后的预期并独立回查"]
        if scenario == "added":
            assert db.execute("SELECT source FROM qa_approvals WHERE ticket=? AND code='C001'", (tid,)).fetchone()[0] == "incremental"
            assert db.execute("SELECT count(*) FROM qa_review_baselines WHERE ticket=?", (tid,)).fetchone()[0] == 2
    run_root = store.directory / "runs" / job.get("reviewRun", "") if job.get("reviewRun") else None
    # The newest run root contains only the frozen scope inputs, not a full ticket attachment tree.
    newest = max((store.directory / "runs").glob(f"qa-{tid}-*"), key=lambda p: p.stat().st_mtime)
    assert (newest / "inputs/review-scope.json").is_file()
    assert not (newest / "inputs/requirement").exists()
    assert not (newest / "projects" / f"qa-{tid}" / "cases/test_cases.json").exists()


@pytest.mark.anyio
async def test_incremental_gap_keeps_pending_without_full_review(tmp_path, monkeypatch):
    monkeypatch.delenv("CHUANGLIAN_INDEPENDENT_REVIEW", raising=False)
    store = Store(tmp_path / "data")
    rows = [_row("A001", "核心创建", "创建成功并回查", smoke=True)]
    tid = _ticket(store, rows)
    _edit(store, tid, "A001", rows[0] | {"预期结果": ["更新后的校验"]}, feature_id="F1")
    with quality.transaction(store) as db:
        quality.review(db, tid, [], "revise", False, store=store)
    job, lease = store.claim()
    runner = Runner(store)
    runner.binary, calls = _driver(tmp_path, independent_gap=True)
    await runner.execute(job, lease)
    assert calls.read_text().splitlines() == ["incremental-review", "independent-incremental"]
    current = store.all()[0]
    assert current["status"] == "blocked"
    assert "增量复核未通过" in current["result"]["note"]
    with quality.transaction(store) as db:
        rows_now = quality.review_rows(db, tid)
        assert rows_now[0]["decision"] == "pending"
        assert db.execute("SELECT count(*) FROM qa_review_baselines WHERE ticket=?", (tid,)).fetchone()[0] == 1


@pytest.mark.anyio
async def test_no_baseline_and_stale_scope_never_fall_back_to_full(tmp_path):
    store = Store(tmp_path / "data")
    project = store.save_entry("projects", {"name": "无基线", "enabled": True, "description": ""})
    tid = store.create(str(uuid4()), fields(project) | product_scope(store, project, "https://none.example.test"))["id"]
    with store.connect() as db:
        db.execute("UPDATE tickets SET status='blocked',result=? WHERE id=?", (json.dumps({"note": "无基线"}), tid))
        db.commit()
    # No completed review checkpoint: explicit unavailable state, no queued full run.
    with quality.transaction(store) as db:
        preview = review_incremental.preview(store, db, tid)
        assert not preview["available"] and preview["mode"] == "unavailable"
    with pytest.raises(ValueError, match="没有待重新评审"):
        with quality.transaction(store, True) as db:
            quality.review(db, tid, [], "revise", False, store=store)
    assert store.all()[0]["status"] == "blocked"


@pytest.mark.anyio
async def test_frozen_scope_rejects_case_change_before_execution(tmp_path):
    store = Store(tmp_path / "data")
    rows = [_row("A001", "核心创建", "创建成功并回查", smoke=True)]
    tid = _ticket(store, rows)
    edited = rows[0] | {"预期结果": ["第一版修改预期"]}
    _edit(store, tid, "A001", edited, feature_id="F1")
    with quality.transaction(store, True) as db:
        quality.review(db, tid, [], "revise", False, store=store)
        db.execute("UPDATE ticket_cases SET definition=? WHERE ticket_id=? AND code='A001'", (json.dumps(rows[0] | {"预期结果": ["并发覆盖"]}, ensure_ascii=False), tid))
    job, lease = store.claim()
    runner = Runner(store)
    script, calls = _driver(tmp_path)
    runner.binary = script
    await runner.execute(job, lease)
    assert not calls.exists()
    current = store.all()[0]
    assert current["status"] == "blocked"
    assert "用例内容已变化" in current["result"]["note"]


@pytest.mark.anyio
async def test_successful_incremental_review_becomes_next_baseline(tmp_path, monkeypatch):
    monkeypatch.delenv("CHUANGLIAN_INDEPENDENT_REVIEW", raising=False)
    store = Store(tmp_path / "data")
    rows = [_row("A001", "核心创建", "创建成功并回查", smoke=True), _row("B001", "原有修改", "修改成功并回查")]
    tid = _ticket(store, rows)
    _edit(store, tid, "B001", rows[1] | {"预期结果": ["第一次增量修改"]}, feature_id="F1")
    with quality.transaction(store) as db:
        quality.review(db, tid, [], "revise", False, store=store)
    job, lease = store.claim()
    runner = Runner(store)
    first_dir = tmp_path / "first"
    first_dir.mkdir()
    runner.binary, calls = _driver(first_dir)
    await runner.execute(job, lease)
    assert calls.read_text().splitlines() == ["incremental-review", "independent-incremental"]
    with quality.transaction(store, True) as db:
        assert db.execute("SELECT max(version) FROM qa_review_baselines WHERE ticket=?", (tid,)).fetchone()[0] == 2
        definition = next(row["definition"] for row in quality.review_rows(db, tid) if row["code"] == "B001")
        definition["预期结果"] = ["第二次增量修改"]
        quality.review(db, tid, [{"code": "B001", "token": next(row["token"] for row in quality.review_rows(db, tid) if row["code"] == "B001"), "definition": definition}], "edit", False, store=store)
        preview = review_incremental.preview(store, db, tid)
        assert preview["available"] and preview["baselineVersion"] == 2
        quality.review(db, tid, [], "revise", False, store=store)
    job, lease = store.claim()
    second_dir = tmp_path / "second"
    second_dir.mkdir()
    runner.binary, calls = _driver(second_dir)
    await runner.execute(job, lease)
    assert calls.read_text().splitlines() == ["incremental-review", "independent-incremental"]
    with quality.transaction(store) as db:
        assert db.execute("SELECT max(version) FROM qa_review_baselines WHERE ticket=?", (tid,)).fetchone()[0] == 3
        assert db.execute("SELECT source FROM qa_approvals WHERE ticket=? AND code='A001'", (tid,)).fetchone()[0] == "two-rounds"
        assert next(row for row in quality.review_rows(db, tid) if row["code"] == "B001")["definition"]["预期结果"] == ["第二次增量修改"]


def test_smoke_flag_round_trip_preserves_remark():
    assert quality.with_smoke_flag("", True) == "【冒烟】"
    assert quality.with_smoke_flag("核心回归", True) == "【冒烟】核心回归"
    assert quality.with_smoke_flag("【冒烟】核心回归", True) == "【冒烟】核心回归"
    assert quality.with_smoke_flag("【冒烟】核心回归", False) == "核心回归"
    assert quality.with_smoke_flag(["【冒烟】", "核心回归"], False) == "\n核心回归"


@pytest.mark.anyio
async def test_smoke_marker_api_toggles_only_requested_case(platform):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from coverage_fixture import record_resolved_review
    client, store = platform
    rows = [_row("A001", "核心创建", "创建成功并回查", smoke=True), _row("B001", "普通校验", "修改成功并回查")]
    project = store.save_entry("projects", {"name": "冒烟标记", "enabled": True, "description": ""})
    payload = fields(project) | product_scope(store, project, "https://smoke.example.test")
    tid = store.create(str(uuid4()), payload)["id"]
    record_resolved_review(store, tid)
    root, contract, audit, verdict, matrix = _write_run(store, tid, rows)
    with quality.transaction(store, True) as db:
        casework.persist(db, tid, 0, {"cases": rows})
        quality.record_reviewed_cases(db, tid, rows)
        quality.capture_coverage(db, tid, contract, audit)
        db.execute("UPDATE qa_review_context SET checkpoint=? WHERE ticket=?", (root.name, tid))
        db.execute("UPDATE tickets SET status='blocked',dispatchPhase='review',lease=NULL,result=?,updated=? WHERE id=?", (json.dumps({"awaitingQA": True, "note": "待开始测试"}), now(), tid))
    review_incremental.capture_full(store, tid, root, f"qa-{tid}")
    headers = {"X-QA-Client": "workspace"}
    assert (await client.post("/api/auth/login", headers=headers, json={"username": "admin", "password": "fixture-password"})).is_success
    first = await client.post(f"/api/tickets/{tid}/review/smoke", headers=headers, json={"code": "B001", "smoke": True})
    assert first.status_code == 200 and first.json()["changed"] is True
    with quality.transaction(store) as db:
        after = {row["code"]: row for row in quality.review_rows(db, tid)}
        assert after["B001"]["definition"]["备注"] == "【冒烟】"
        assert after["B001"]["decision"] == "pending"
        assert after["A001"]["decision"] == "approved"
    again = await client.post(f"/api/tickets/{tid}/review/smoke", headers=headers, json={"code": "B001", "smoke": True})
    assert again.status_code == 200 and again.json()["changed"] is False
    removed = await client.post(f"/api/tickets/{tid}/review/smoke", headers=headers, json={"code": "A001", "smoke": False})
    assert removed.status_code == 200 and removed.json()["changed"] is True
    with quality.transaction(store) as db:
        after = {row["code"]: row for row in quality.review_rows(db, tid)}
        assert after["A001"]["definition"]["备注"] == ""
        assert after["A001"]["decision"] == "pending"


def test_full_execution_order_is_high_medium_low_with_stable_ties():
    from backend import regression
    rows = [
        {"用例编号": "L1", "优先级": "低", "备注": ""},
        {"用例编号": "U1", "备注": ""},
        {"用例编号": "H1", "优先级": "高", "备注": ""},
        {"用例编号": "M1", "优先级": "中", "备注": ""},
        {"用例编号": "H2", "优先级": "高", "备注": ""},
        {"用例编号": "MAN", "优先级": "高", "备注": "【手动执行】"},
    ]
    auto, smoke = regression.split(rows)
    assert [row["用例编号"] for row in smoke] == []
    assert [row["用例编号"] for row in regression.execution_order(auto)] == ["H1", "H2", "M1", "L1", "U1"]


@pytest.mark.anyio
async def test_manual_confirm_approves_pending_records_gaps_and_unlocks_gate(platform):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from coverage_fixture import record_resolved_review
    from backend import requirement_qa
    client, store = platform
    rows = [_row("A001", "核心创建", "创建成功并回查", smoke=True), _row("B001", "普通校验", "修改成功并回查")]
    project = store.save_entry("projects", {"name": "人工确认", "enabled": True, "description": ""})
    payload = fields(project) | product_scope(store, project, "https://manual.example.test")
    tid = store.create(str(uuid4()), payload)["id"]
    record_resolved_review(store, tid)
    root, contract, audit, verdict, matrix = _write_run(store, tid, rows)
    with quality.transaction(store, True) as db:
        casework.persist(db, tid, 0, {"cases": rows})
        quality.record_reviewed_cases(db, tid, rows)
        quality.capture_coverage(db, tid, contract, audit)
        db.execute("UPDATE qa_review_context SET checkpoint=? WHERE ticket=?", (root.name, tid))
        db.execute("UPDATE tickets SET status='blocked',dispatchPhase='review',lease=NULL,result=? WHERE id=?", (json.dumps({"awaitingQA": True, "note": "待开始"}), tid))
    review_incremental.capture_full(store, tid, root, f"qa-{tid}")
    _edit(store, tid, "B001", rows[1] | {"预期结果": ["修改后预期"]})
    with quality.transaction(store, True) as db:
        units, _ = quality.coverage(db, tid)
        units.append({"id": "audit-error", "title": "存在覆盖缺口", "rules": [], "caseIds": [], "gap": True})
        db.execute("UPDATE qa_review_context SET coverage=?,checkpoint='qa-1-failedrun' WHERE ticket=?", (quality.encode(units), tid))
        db.execute("INSERT OR REPLACE INTO pending_case_review(ticket_id,review_id) VALUES(?,?)", (tid, 1))
        db.execute("UPDATE tickets SET status='blocked',result=? WHERE id=?", (json.dumps({"awaitingQA": True, "note": "存在覆盖缺口"}), tid))
    headers = {"X-QA-Client": "workspace"}
    assert (await client.post("/api/auth/login", headers=headers, json={"username": "admin", "password": "fixture-password"})).is_success
    response = await client.post(f"/api/tickets/{tid}/review/manual-confirm", headers=headers, json={"note": "已人工确认当前范围"})
    assert response.status_code == 200, response.text
    assert response.json()["cases"] == ["B001"] and response.json()["gaps"] == 1
    with quality.transaction(store) as db:
        after = {row["code"]: row for row in quality.review_rows(db, tid)}
        assert after["B001"]["reviewSource"] == "manual-confirm"
        quality.gate(db, tid)
        assert not requirement_qa.execution_block(db, tid)
        assert not db.execute("SELECT 1 FROM pending_case_review WHERE ticket_id=?", (tid,)).fetchone()
        units, _ = quality.coverage(db, tid)
        assert not any(unit.get("gap") for unit in units)
        assert next(unit for unit in units if unit["id"] == "audit-error")["manuallyConfirmed"]["by"] == "admin"
        assert quality.manually_confirmed(db, tid)
        ticket = quality.ticket_row(db, tid)
        assert ticket["status"] == "blocked" and json.loads(ticket["result"])["reviewPreflight"]["state"] == "awaiting_start"
    queued = (await client.get("/api/tickets", params={"status": "queued"})).json()
    assert [item["id"] for item in queued["items"]] == [tid]
    counts = (await client.get("/api/dashboard")).json()["counts"]
    assert counts.get("queued") == 1 and counts.get("running", 0) == 0 and counts.get("blocked", 0) == 0
