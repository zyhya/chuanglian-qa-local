import json

import pytest

from backend import blocker_gate, casefiles, execution_resume, regression_run


def job_fixture():
    return {
        "auxiliaryEnvironmentIds": [7, 9],
        "testEnvironments": [
            {"id": 2, "name": "销售管理后台", "entry": "https://crm.example.test/login"},
            {"id": 7, "name": "用户管理中心", "entry": "https://users.example.test/dashboard"},
            {"id": 9, "name": "产品管理平台", "entry": "https://products.example.test/products"},
        ],
        "testAccounts": [
            {"index": 1, "role": "综合顾问", "organization": "北京学校", "environmentId": 2},
            {"index": 17, "role": "超级管理员", "organization": "测试专用", "environmentId": 7},
            {"index": 19, "role": "超级管理员", "organization": "测试专用", "environmentId": 9},
        ],
    }


def test_classifies_creatable_and_environment_blockers():
    reasons = {
        "OR-016": ("creatable", "未准备含优惠100元与赠课且已驳回的专用订单；已核对综合顾问创建订单页无添加优惠/赠课按钮"),
        "OR-017": ("creatable", "未找到学时20且单价1000元的专用产品A，也未准备使用产品A的已确认与已驳回订单"),
        "OR-027": ("creatable", "现有账号缺少自定义角色账号，未在用户管理中心创建绑定；未备齐终态专用订单"),
        "OR-047": ("creatable", "现有测试账号未绑定「数据范围仅B校区」的受限账号，无法核验线索入口不可用；也需专用线索及学员样本"),
        "OR-054": ("creatable", "未找到缺必填项的正式学员样本"),
        "PR-001": ("environment", "页面显示保护期到期时间为2027-01-23，未到期且无法调整时间或触发定时任务"),
        "OR-023": ("environment", "当日流水远未到9998，页面无调整订单流水序号入口"),
        "OR-032": ("creatable", "未准备可优惠至0元的专用线索与权限账号组合"),
        "BULK": ("approval", "大批量数据待人工确认，需要审批后放行"),
        "EXCUSE": ("excuse", "范围较大、时间有限，本轮未执行，待下一轮"),
        "OTHER": (None, "接口返回业务校验失败"),
    }
    for code, (expected, reason) in reasons.items():
        assert blocker_gate.kind(reason) == expected, (code, reason)
    assert blocker_gate.is_excuse({"status": "阻塞", "reason": "时间有限，下一轮继续"})
    assert not blocker_gate.is_excuse({"status": "已通过", "reason": "时间有限"})


def test_auxiliary_preparers_and_prompt_list_authorized_accounts():
    job = job_fixture()
    preparers = blocker_gate.preparers(job)
    assert [item["id"] for item in preparers] == [7, 9]
    assert preparers[1]["accounts"][0]["index"] == 19
    prompt = blocker_gate.attempt_prompt(
        job, {"OR-017": {"reason": "未找到专用产品A"}}, ["OR-017"]
    )
    assert "OR-017" in prompt
    assert "环境 #9" in prompt and "产品管理平台" in prompt
    assert "索引 19" in prompt
    assert "不得用超管代替受限角色" in prompt
    assert blocker_gate.preparers({"auxiliaryEnvironmentIds": [7], "testAccounts": []}) == []
    assert blocker_gate.preparers(None) == []


def setup_batch(tmp_path, codes):
    project = "qa-1"
    run = "run"
    batch = tmp_path / "reports" / project / run
    batch.mkdir(parents=True)
    plan = {
        "project_id": project,
        "run_id": run,
        "suite": "regression",
        "cases": [{"case_id": code, "executor": "codex-computer-use"} for code in codes],
    }
    regression_run.write(batch, "execution_manifest.json", plan)
    definitions = [{"用例编号": code, "用例标题": f"用例 {code}"} for code in codes]
    return batch, plan, definitions


def passed_row(batch, code):
    (batch / f"{code}.txt").write_text(f"{code} 实测证据", encoding="utf-8")
    return {
        "case_id": code,
        "status": "已通过",
        "actual_result": f"{code} 实际结果",
        "expected_result": f"{code} 预期结果",
        "evidence": [f"{code}.txt"],
    }


@pytest.mark.anyio
async def test_execute_groups_forces_auxiliary_attempt_for_creatable_blocker(tmp_path):
    batch, plan, definitions = setup_batch(tmp_path, ["OR-017"])
    calls = []

    async def invoke(text, log_prefix=None):
        selected = json.loads((tmp_path / "selected-cases.json").read_text(encoding="utf-8"))
        codes = [row["用例编号"] for row in selected]
        calls.append((codes, log_prefix, text))
        if len(calls) == 1:
            rows = [{"case_id": "OR-017", "status": "阻塞",
                     "reason": "未找到专用产品A，未准备使用产品A的已确认订单"}]
        else:
            rows = [passed_row(batch, "OR-017")]
        regression_run.write(batch, "execution_result.json", {
            "project_id": "qa-1", "run_id": "run", "cases": rows,
        })

    await regression_run.execute_groups(
        tmp_path, batch, plan, definitions, [], "基础执行规则", invoke, lambda: None, 5,
        job=job_fixture(),
    )
    assert [call[0] for call in calls] == [["OR-017"], ["OR-017"]]
    assert calls[1][1] == "run-data-attempt-1"
    assert "环境 #9" in calls[1][2] and "索引 19" in calls[1][2]
    assert "OR-017" in blocker_gate.load_attempts(batch)
    measured = casefiles.scoped_results(tmp_path, plan)
    assert measured["rows"][0]["status"] == "已通过"


@pytest.mark.anyio
async def test_execute_groups_accepts_environment_block_without_attempt(tmp_path):
    batch, plan, definitions = setup_batch(tmp_path, ["PR-001"])
    calls = []

    async def invoke(text, log_prefix=None):
        selected = json.loads((tmp_path / "selected-cases.json").read_text(encoding="utf-8"))
        calls.append([row["用例编号"] for row in selected])
        regression_run.write(batch, "execution_result.json", {
            "project_id": "qa-1", "run_id": "run", "cases": [
                {"case_id": "PR-001", "status": "阻塞",
                 "reason": "保护期到期时间未到且无法调整时间或触发定时任务"},
            ],
        })

    await regression_run.execute_groups(
        tmp_path, batch, plan, definitions, [], "基础执行规则", invoke, lambda: None, 5,
        job=job_fixture(),
    )
    assert calls == [["PR-001"]]
    assert blocker_gate.load_attempts(batch) == {}
    measured = casefiles.scoped_results(tmp_path, plan)
    assert measured["rows"][0]["status"] == "阻塞"


@pytest.mark.anyio
async def test_execute_until_complete_sends_selected_cases_in_small_groups(tmp_path, monkeypatch):
    monkeypatch.setenv("CHUANGLIAN_GROUP_SIZE", "4")
    codes = [f"C{index:02d}" for index in range(1, 11)]
    batch, plan, definitions = setup_batch(tmp_path, codes)
    chunks = []
    results = {}

    async def invoke(text, log_prefix=None, phase_label=None):
        selected = json.loads((tmp_path / "selected-cases.json").read_text(encoding="utf-8"))
        chunk = [row["用例编号"] for row in selected]
        chunks.append(chunk)
        for code in chunk:
            results[code] = passed_row(batch, code)
        regression_run.write(batch, "execution_result.json", {
            "project_id": "qa-1", "run_id": "run", "cases": list(results.values()),
        })

    await regression_run.execute_until_complete(
        tmp_path, batch, plan, definitions, "基础执行规则", invoke, lambda: None,
    )
    assert chunks == [codes[:4], codes[4:8], codes[8:]]
    measured = casefiles.scoped_results(tmp_path, plan)
    assert len(measured["rows"]) == len(codes)
    assert all(row["status"] == "已通过" for row in measured["rows"])


@pytest.mark.anyio
async def test_execute_until_complete_retries_excuse_blocker(tmp_path):
    batch, plan, definitions = setup_batch(tmp_path, ["A", "B", "C"])
    calls = []
    results = {}

    async def invoke(text, log_prefix=None, phase_label=None):
        selected = json.loads((tmp_path / "selected-cases.json").read_text(encoding="utf-8"))
        chunk = [row["用例编号"] for row in selected]
        calls.append((chunk, log_prefix))
        if len(calls) == 1:
            results.update({code: passed_row(batch, code) for code in ("A", "C")})
            results["B"] = {"case_id": "B", "status": "阻塞",
                              "reason": "范围较大、时间有限，本轮未执行，待下一轮"}
        else:
            results["B"] = passed_row(batch, "B")
        regression_run.write(batch, "execution_result.json", {
            "project_id": "qa-1", "run_id": "run", "cases": list(results.values()),
        })

    await regression_run.execute_until_complete(
        tmp_path, batch, plan, definitions, "基础执行规则", invoke, lambda: None,
    )
    assert calls == [(["A", "B", "C"], None), (["B"], "auto-continue-1")]
    measured = casefiles.scoped_results(tmp_path, plan)
    assert {row["case_id"]: row["status"] for row in measured["rows"]} == {
        "A": "已通过", "B": "已通过", "C": "已通过",
    }


@pytest.mark.anyio
async def test_execute_until_complete_attempts_creatable_blocker_only_once(tmp_path):
    batch, plan, definitions = setup_batch(tmp_path, ["OR-017", "B"])
    calls = []

    async def invoke(text, log_prefix=None, phase_label=None):
        selected = json.loads((tmp_path / "selected-cases.json").read_text(encoding="utf-8"))
        codes = [row["用例编号"] for row in selected]
        calls.append((codes, log_prefix))
        rows = []
        if "B" in codes:
            rows.append(passed_row(batch, "B"))
        if "OR-017" in codes:
            rows.append({"case_id": "OR-017", "status": "阻塞",
                         "reason": "未找到专用产品A，未准备使用产品A的已确认订单"})
        regression_run.write(batch, "execution_result.json", {
            "project_id": "qa-1", "run_id": "run", "cases": rows,
        })

    await regression_run.execute_until_complete(
        tmp_path, batch, plan, definitions, "基础执行规则", invoke, lambda: None,
        job=job_fixture(),
    )
    assert [call[1] for call in calls] == [None, "run-data-attempt-1"]
    assert "OR-017" in blocker_gate.load_attempts(batch)
    measured = casefiles.scoped_results(tmp_path, plan)
    statuses = {row["case_id"]: row["status"] for row in measured["rows"]}
    assert statuses == {"OR-017": "阻塞", "B": "已通过"}


def test_resume_requeues_old_creatable_blockers_when_auxiliary_backends_exist(tmp_path):
    old = tmp_path / "old"
    new = tmp_path / "new" / "run"
    new.mkdir(parents=True)
    batch = old / "reports" / "qa-1" / "run"
    batch.mkdir(parents=True)
    codes = ["A", "OR-017", "PR-001", "OR-027"]
    manifest = {
        "project_id": "qa-1", "run_id": "run", "suite": "smoke",
        "cases": [{"case_id": code, "executor": "codex-computer-use"} for code in codes],
    }
    regression_run.write(batch, "execution_manifest.json", manifest)
    passed = passed_row(batch, "A")
    rows = [
        passed,
        {"case_id": "OR-017", "status": "阻塞", "reason": "未找到专用产品A，未准备使用产品A的订单"},
        {"case_id": "PR-001", "status": "阻塞", "reason": "保护期到期时间未到且无法触发定时任务"},
        {"case_id": "OR-027", "status": "阻塞", "reason": "缺少自定义角色账号，未在用户管理中心创建绑定"},
    ]
    regression_run.write(batch, "execution_result.json", {
        "project_id": "qa-1", "run_id": "run", "cases": rows,
    })
    blocker_gate.record_attempts(batch, manifest, ["OR-027"], {"log_prefix": "prior-attempt"})

    checkpoint = execution_resume.restore_reports(
        old, new, "qa-1", "regression", None, [passed], job=job_fixture(),
    )
    assert checkpoint["run"]["remaining"] == ["OR-017"]
    kept = {row["case_id"] for row in checkpoint["run"]["completed"]}
    assert kept == {"A", "PR-001", "OR-027"}
    restored = json.loads((new / "reports/qa-1/run/execution_result.json").read_text())["cases"]
    assert {row["case_id"] for row in restored} == kept
