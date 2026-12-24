import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from backend import casefiles, coverage_audit, execution_reports, execution_resume, test_data


def requirement(mode="create", **changes):
    return dict(key="course", mode=mode, condition="未发布录播课程", prepare="由教师准备本轮专用课程",
                locate="按本轮唯一名称查询列表和详情", check_fields=["授课形式", "发布状态"],
                cleanup="清理本轮专用课程", **changes)


def test_find_or_create_requires_fallback_and_checks_created_ownership(tmp_path):
    import pytest

    with pytest.raises(ValueError, match="备用创建"):
        test_data.plan([requirement("select_or_create")])
    definition = {"用例编号": "C1", test_data.FIELD: [requirement("select_or_create", fallback_create="指定教师新建专用课程")]}
    batch, manifest, scope, rows = setup_batch(tmp_path, "smoke", [(10, "web")], plans=[definition])
    bindings = bind(batch, manifest, scope, rows, [("C1", 10, "fixture-course", "fixture-course")])
    del bindings[0]["owned_by_run"]
    test_data.write_json(batch / test_data.REGISTER, test_data.register("qa-1", "smoke", scope, bindings))
    ready, blocked = test_data.readiness(batch, manifest, scope, ["C1"])
    assert not ready and "本轮专用" in blocked["C1"]
    bindings[0]["method"] = "located"
    test_data.write_json(batch / test_data.REGISTER, test_data.register("qa-1", "smoke", scope, bindings))
    ready, blocked = test_data.readiness(batch, manifest, scope, ["C1"])
    assert not blocked and ready["C1"][0]["record_id"] == "fixture-course"


def setup_batch(root, run, terminals, *, rows=None, plans=None, auxiliary=()):
    project = "qa-1"
    job = {"projectId": 1, "productId": 2, "testEnvironments": [
        {"id": id, "terminal": terminal, "entry": f"https://{id}.example.test/"} for id, terminal in terminals
    ], "auxiliaryEnvironmentIds": list(auxiliary)}
    scope = test_data.context(project, job, plans if plans is not None else [
        {"用例编号": "C1", test_data.FIELD: [requirement()]},
    ])
    batch = root / "reports" / project / run
    batch.mkdir(parents=True)
    test_data.write_json(root / test_data.CONTEXT, scope)
    if rows is None:
        rows = [{"case_id": "C1", "status": "已通过", "actual_result": "显示已保存", "expected_result": "能保存",
                 "evidence": ["after.txt"]}]
    manifest = {"project_id": project, "run_id": run, "suite": "regression", "executor": "codex-computer-use",
                "cases": [{"case_id": r["case_id"], "executor": "codex-computer-use"} for r in rows]}
    test_data.write_json(batch / "execution_manifest.json", manifest)
    (batch / "after.txt").write_text("操作后重新读取详情确认")
    return batch, manifest, scope, rows


def bind(batch, manifest, scope, rows, targets):
    bindings = []
    for code, env, ident, business_key in targets:
        path = f"data-{code}-{env}.json"
        facts = {"case_id": code, "key": "course", "environment_id": env,
                 "record_id": ident, "business_key": business_key, "observed": {"授课形式": "录播", "发布状态": "未发布"}}
        test_data.write_json(batch / path, facts | {"target_key": scope["target_key"],
                             "source": "管理后台课程详情", "checked_at": "2026-12-07T15:00:00+08:00"})
        bindings.append(facts | {"status": "ready", "method": "created", "owned_by_run": True, "evidence": [path]})
    for row in rows:
        refs = [{k: b[k] for k in ("key", "environment_id", "record_id")} for b in bindings if b["case_id"] == row["case_id"]]
        if refs:
            row["data_refs"] = refs
    test_data.write_json(batch / test_data.REGISTER, test_data.register(manifest["project_id"], batch.name, scope, bindings))
    test_data.write_json(batch / "execution_result.json", {**manifest, "cases": rows})
    return bindings


def test_auxiliary_environments_do_not_expand_data_binding_targets(tmp_path):
    batch, manifest, scope, rows = setup_batch(
        tmp_path,
        "smoke",
        [(2, "web"), (7, "web"), (8, "web"), (9, "web")],
        auxiliary=[7, 8, 9],
    )
    assert scope["environments"] == [{"id": 2, "terminal": "web"}]
    bindings = bind(batch, manifest, scope, rows, [("C1", 2, "fixture-course", "fixture-course")])
    assert len(bindings) == 1
    ready, blocked = test_data.readiness(batch, manifest, scope, ["C1"])
    assert not blocked and ready["C1"][0]["environment_id"] == 2
    result = casefiles.scoped_results(tmp_path, manifest)
    assert result["rows"][0]["status"] == "已通过" and result["data_adjusted"] is False


def test_target_and_run_bindings_isolate_reused_case_definitions(tmp_path):
    # The temporary business store deliberately contains an edited old sample and lacks the deleted sample.
    business = {10: {"old-edited": {"发布状态": "已发布"}}, 20: {}}

    def run(number, env):
        root = tmp_path / number
        batch, manifest, scope, rows = setup_batch(root, number, [(env, "web")])
        unique = f"qa-1-{number}-C1"
        # The intended domain setup uses a run-specific key. A failed write can be retried after reading it.
        records = business[env]
        try:
            records[unique] = {"发布状态": "未发布"}
            raise TimeoutError("响应丢失")
        except TimeoutError:
            assert records[unique]["发布状态"] == "未发布"
        bind(batch, manifest, scope, rows, [("C1", env, unique, unique)])
        return root, batch, manifest, scope, unique

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(run, "first", 10), pool.submit(run, "second", 10)
        first, second = first.result(), second.result()
    third = run("third", 20)
    assert business[10]["old-edited"]["发布状态"] == "已发布"
    assert "old-deleted" not in business[10] and len(business[10]) == 3
    assert len({run[4] for run in (first, second, third)}) == 3
    for root, _, manifest, scope, record_id in (first, second, third):
        result = casefiles.scoped_results(root, manifest)["rows"][0]
        assert result["status"] == "已通过"
        assert result["data_bindings"][0]["record_id"] == record_id
    (third[1] / test_data.REGISTER).write_bytes((first[1] / test_data.REGISTER).read_bytes())
    assert casefiles.scoped_results(third[0], third[2])["rows"][0]["status"] == "阻塞"


def test_only_cases_without_valid_data_are_blocked(tmp_path):
    rows = [{"case_id": code, "status": status, "expected_result": "能保存", "actual_result": "接口返回结果",
             "evidence": ["after.txt"]} for code, status in [("C1", "已通过"), ("C2", "未通过"), ("C3", "未通过")]]
    plans = [{"用例编号": code, test_data.FIELD: [requirement(terminals=["admin", "student"])]} for code in ("C1", "C2", "C3")]
    batch, manifest, scope, rows = setup_batch(tmp_path, "smoke", [(10, "admin"), (20, "student")], rows=rows, plans=plans)
    bind(batch, manifest, scope, rows, [
        ("C1", 10, "a1", "course-1"), ("C1", 20, "s1", "different-course"),
        ("C2", 10, "a2", "course-2"), ("C2", 20, "s2", "course-2"),
    ])
    checked = casefiles.scoped_results(tmp_path, manifest)["rows"]
    assert [row["status"] for row in checked] == ["阻塞", "未通过", "阻塞"]
    assert "跨端记录" in checked[0]["reason"] and "缺少" in checked[2]["reason"]
    assert {b["business_key"] for b in checked[1]["data_bindings"]} == {"course-2"}
    counts = execution_reports.tally(len(rows), rows)
    test_data.write_json(batch / "summary.json", {**manifest, "counts": counts})
    test_data.write_json(batch / "case_reconciliation.json", {**manifest, "cases": rows, "counts": counts})
    (batch / "report.html").write_text("未校验的原始报告")
    report, = execution_reports.verified_batches(tmp_path, "qa-1")
    assert report["counts"]["failed"] == 1 and report["counts"]["blocked"] == 2
    assert "html" not in report["files"]


def test_resume_keeps_only_completed_bindings_and_preserves_prior_evidence(tmp_path):
    old = tmp_path / "old"
    new = tmp_path / "new"
    rows = [{"case_id": "C1", "status": "已通过", "actual_result": "可见", "expected_result": "可见", "evidence": ["after.txt"]}]
    batch, manifest, scope, rows = setup_batch(old, "smoke", [(10, "web")], rows=rows)
    bind(batch, manifest, scope, rows, [("C1", 10, "original", "original")])
    manifest["suite"] = "smoke"
    manifest["cases"] += [
        {"case_id": "C2", "executor": "codex-computer-use"},
        {"case_id": "C3", "executor": "codex-computer-use"},
    ]
    test_data.write_json(batch / "execution_manifest.json", manifest)
    test_data.write_json(batch / "execution_result.json", manifest | {"cases": rows + [
        {"case_id": "C3", "status": "阻塞", "reason": "权限不足，未执行"},
    ]})
    registered = test_data.read_json(batch, test_data.REGISTER)
    registered["bindings"].append({"case_id": "C2", "key": "course", "environment_id": 10, "record_id": "candidate"})
    test_data.write_json(batch / test_data.REGISTER, registered)
    new.mkdir()
    test_data.write_json(new / test_data.CONTEXT, scope)
    saved = execution_resume.restore_reports(old, new, "qa-1", "regression", None, [])
    copied = new / "reports/qa-1/smoke"
    assert saved["smoke"]["remaining"] == ["C2"]
    assert [row["case_id"] for row in saved["smoke"]["completed"]] == ["C1", "C3"]
    assert {r["record_id"] for r in test_data.read_json(copied, test_data.REGISTER)["bindings"]} == {"original", "candidate"}
    assert {r["record_id"] for r in test_data.read_json(copied, "previous_test_data_register.json")["bindings"]} == {"candidate"}
    assert (batch / test_data.REGISTER).read_bytes() == (copied / test_data.REGISTER).read_bytes()


def test_resume_ignores_legacy_pre_execution_data_blockers(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    relative = Path("reports/qa-1/smoke")
    batch = old / relative
    batch.mkdir(parents=True)
    manifest = {"project_id":"qa-1", "run_id":"smoke", "suite":"smoke",
                "cases":[{"case_id":code, "executor":"codex-computer-use"} for code in ("A","B")]}
    (batch / "execution_manifest.json").write_text(json.dumps(manifest))
    (batch / "A.txt").write_text("实测通过")
    legacy_blocker = {"case_id":"B", "status":"阻塞", "data_blocked":True,
                      "reason":"测试数据准备未通过：缺少本轮核验登记"}
    (batch / "execution_result.json").write_text(json.dumps({
        **manifest, "cases":[{"case_id":"A", "status":"已通过", "actual_result":"可见",
                              "expected_result":"可见", "evidence":["A.txt"]}, legacy_blocker]
    }))
    new.mkdir()
    test_data.write_json(new / test_data.CONTEXT, test_data.context("qa-1", {"testEnvironments":[]}, []))
    checkpoint = execution_resume.restore_reports(old, new, "qa-1", "smoke", None, [legacy_blocker])
    assert checkpoint["smoke"]["remaining"] == ["B"]
    assert [row["case_id"] for row in checkpoint["smoke"]["completed"]] == ["A"]
    rows = json.loads((new / relative / "execution_result.json").read_text())["cases"]
    assert [row["case_id"] for row in rows] == ["A"]
    execution_resume.keep_evidence(old / relative, new / relative, [{"case_id":"B", "status":"阻塞"}])


def test_legacy_digest_is_compatible_and_plan_changes_require_review():
    row = {"用例编号": "C1", "测试模块": "课程"}
    old_digest = coverage_audit.digest([{k: row.get(k) for k in coverage_audit.DESIGN_FIELDS} | {"smoke": False}])
    assert coverage_audit.design_digest([row]) == old_digest
    assert old_digest != coverage_audit.design_digest([row | {test_data.FIELD: [requirement()]}])


def test_legacy_case_with_portable_steps_can_bind_without_rewriting_the_case(tmp_path):
    old_definition = {"用例编号": "C1", "前置条件": "按本轮名称在课程列表查询未发布课程"}
    batch, manifest, scope, rows = setup_batch(tmp_path, "legacy", [(7, "web")], plans=[old_definition])
    assert "C1" not in scope["plans"]
    bindings = bind(batch, manifest, scope, rows, [("C1", 7, "new-course", "new-course")])
    bindings[0]["method"] = "located"
    test_data.write_json(batch / test_data.REGISTER, test_data.register("qa-1", batch.name, scope, bindings,
                                                                        {"C1": [requirement(mode="select")]}))
    checked = casefiles.scoped_results(tmp_path, manifest)["rows"][0]
    assert checked["status"] == "已通过" and checked["data_bindings"][0]["record_id"] == "new-course"
    rows[0]["data_refs"][0]["record_id"] = "old-course"
    test_data.write_json(batch / "execution_result.json", {**manifest, "cases": rows})
    assert "数据记录与本轮登记不一致" in casefiles.scoped_results(tmp_path, manifest)["rows"][0]["reason"]
