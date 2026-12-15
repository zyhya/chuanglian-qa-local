import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from backend import data_preparation, quality, test_data
from backend.requirement_qa import ExecutionBlocked


class FakeDB:
    def execute(self, sql, params=()):
        return []


class IdentityRedactor:
    def fields(self, value):
        return value


def ready_binding(case_id, *, business_key="record-1", record_id=1):
    return {
        "case_id": case_id,
        "key": "account",
        "environment_id": 1,
        "method": "select",
        "record_id": record_id,
        "business_key": business_key,
        "observed": {"状态": "正常"},
        "matches": 1,
        "owned_by_run": False,
        "cleanup_result": "",
        "evidence": [],
    }


class PreparationHarness:
    def __init__(self, tmp_path, monkeypatch, readiness_steps, *, definitions=None):
        self.root = tmp_path
        self.project = "qa-1"
        self.run = "qa-1-run"
        self.batch = tmp_path / "reports" / self.project / self.run
        self.batch.mkdir(parents=True)
        self.manifest = {"project_id": self.project, "run_id": self.run}
        self.definitions = definitions or [{"用例编号": "C1", "用例标题": "用例一"}]
        self.scope = {
            "project_id": self.project,
            "target_key": "target-1",
            "environments": [{"id": 1, "terminal": "web", "entry": "https://example.test"}],
            "plans": {item["用例编号"]: [{"key": "account"}] for item in self.definitions},
        }
        (self.batch / "execution_manifest.json").write_text(
            json.dumps(self.manifest, ensure_ascii=False), encoding="utf-8"
        )
        (tmp_path / test_data.CONTEXT).write_text(
            json.dumps(self.scope, ensure_ascii=False), encoding="utf-8"
        )
        self.steps = list(readiness_steps)
        self.readiness_calls = 0
        self.invoke_calls = []
        self.check_calls = 0
        self.publish_calls = []

        @contextmanager
        def transaction(store, write=False):
            yield FakeDB()

        monkeypatch.setattr(data_preparation.quality, "transaction", transaction)
        monkeypatch.setattr(data_preparation.quality, "primary_ref", lambda db, tid: "t1")
        monkeypatch.setattr(data_preparation, "reusable_preparation", lambda *args: {})
        monkeypatch.setattr(data_preparation, "publish", self.publish)
        monkeypatch.setattr(data_preparation.test_data, "readiness", self.readiness)

    def readiness(self, batch, manifest, scope, cases):
        index = min(self.readiness_calls, len(self.steps) - 1)
        self.readiness_calls += 1
        return self.steps[index]

    def publish(self, store, job, lease, cases, ready=None, blocked=None):
        self.publish_calls.append((cases, ready, blocked))

    def check(self):
        self.check_calls += 1

    async def invoke(self, instructions, **options):
        self.invoke_calls.append((instructions, options))

    async def prepare(self, *, max_repairs=2, can_repair=None, invoke=None):
        job = {"id": 1, "skillPath": "a-e2e-test-workflow"}
        return await data_preparation.prepare(
            self.root,
            job,
            "lease-1",
            SimpleNamespace(directory=self.root),
            self.scope,
            self.batch,
            self.manifest,
            self.definitions,
            invoke or self.invoke,
            self.check,
            IdentityRedactor(),
            can_repair=can_repair,
            max_repairs=max_repairs,
        )


def dataset_requirement(count, **overrides):
    return {
        "key": "leads", "mode": "select", "condition": "隔离校区按批次标签筛选",
        "prepare": "用获准角色查询线索", "locate": "按批次标签筛选",
        "cleanup": "无需清理", "check_fields": ["结果总数"],
        "dataset": "crm-export-boundary", "expected_count": count,
        "share_read_only": True,
    } | overrides


@pytest.mark.anyio
async def test_shared_datasets_prepare_each_distinct_filter_and_copy_verified_binding(tmp_path, monkeypatch):
    real_readiness = test_data.readiness
    base = dataset_requirement(10000)
    plans = {"C1": [base], "C2": [base.copy()], "C3": [dataset_requirement(10001)]}
    definitions = [{"用例编号": code, "用例标题": code} for code in plans]
    harness = PreparationHarness(tmp_path, monkeypatch, [], definitions=definitions)
    monkeypatch.setattr(test_data, "readiness", real_readiness)
    harness.scope["plans"] = plans
    test_data.write_json(tmp_path / test_data.CONTEXT, harness.scope)

    async def prepare_data(*args, **kwargs):
        request = test_data.read_json(tmp_path, "qa-data-preparation.json")
        assert set(request["cases"]) == {"C1", "C3"}
        assert [row["expected_count"] for row in request["datasets"]["crm-export-boundary"]] == [10000, 10001]
        binding = ready_binding("C1", record_id="export-a") | {
            "key": "leads", "method": "located", "status": "ready",
            "observed": {"结果总数": 10000}, "evidence": ["lookup.json"],
        }
        test_data.write_json(harness.batch / "lookup.json", binding | {
            "target_key": "target-1", "source": "隔离校区线索列表", "checked_at": "2026-12-14T11:00:00+08:00",
        })
        test_data.write_json(harness.batch / test_data.REGISTER,
                             test_data.register(harness.project, harness.run, harness.scope, [binding]))

    blocked, ready = await harness.prepare(invoke=prepare_data)
    assert [row["case_id"] for row in blocked] == ["C3"]
    assert ready["C1"][0]["record_id"] == ready["C2"][0]["record_id"]
    derived = test_data.read_json(harness.batch, ready["C2"][0]["evidence"][0])
    assert derived["shared_from_case"] == "C1"
    assert derived["shared_from_evidence"] == "lookup.json"


def test_bulk_preparation_requires_verified_count_and_only_the_shortfall():
    requirement = dataset_requirement(10000, mode="select_or_create", share_read_only=False,
                                      fallback_create="批量导入到隔离校区")
    test_data.plan([requirement])
    binding = ready_binding("C1", record_id="export-a") | {
        "key": "leads", "method": "created", "status": "ready", "owned_by_run": True,
        "observed": {"结果总数": 10000, "已核验已有数量": 9980, "本轮新增数量": 20},
        "evidence": ["proof.json"],
    }
    environments = [{"id": 1, "terminal": "web"}]
    assert test_data.checked_bindings([requirement], [binding], environments, lambda b: True)
    for fields in [{"结果总数": 10001}, {"已核验已有数量": None}, {"本轮新增数量": 10000}]:
        invalid = binding | {"observed": binding["observed"] | fields}
        with pytest.raises(ValueError):
            test_data.checked_bindings([requirement], [invalid], environments, lambda b: True)


def test_shared_preparation_keeps_case_specific_notes_and_mutable_data_separate():
    base = dataset_requirement(10000)
    plans = {
        "C1": [base],
        "C2": [base],
        "C3": [base],
        "C4": [base | {"share_read_only": False}],
        "C5": [base | {"prepare": "以另一角色查询"}],
    }
    assert data_preparation.shared_item_aliases(plans, plans, {"C3": "指定隔离校区"}) == {
        ("C2", "leads"): ("C1", "leads")
    }


def test_shared_items_merge_partial_plans_and_preserve_distinct_conditions():
    base = dataset_requirement(10)
    plans = {
        "C1": [base, base | {"key": "other", "condition": "另一筛选"}],
        "C2": [base | {"key": "sample"}, base | {"key": "write", "mode": "create", "share_read_only": False}],
        "C3": [base | {"key": "sample", "expected_count": 11}],
        "C4": [base | {"key": "sample", "prepare": "另一角色查询"}],
    }
    assert data_preparation.shared_item_aliases(plans, plans, {}) == {
        ("C2", "sample"): ("C1", "leads")
    }


def test_shared_item_evidence_remaps_local_keys_and_requires_verified_source(tmp_path):
    base = dataset_requirement(10)
    scope = {"target_key": "target-1", "environments": [{"id": 1, "terminal": "web"}],
             "plans": {"C1": [base], "C2": [base | {"key": "sample"}]}}
    binding = {"case_id": "C1", "key": "leads", "environment_id": 1, "status": "ready",
               "method": "located", "record_id": "r1", "business_key": "b1",
               "observed": {"结果总数": 10}, "evidence": ["proof.json"]}
    proof = binding | {"target_key": "target-1", "source": "线索列表", "checked_at": "2026-12-15T10:00:00+08:00"}
    test_data.write_json(tmp_path / "proof.json", proof)
    test_data.write_json(tmp_path / test_data.REGISTER, {"bindings": [binding]})
    aliases = data_preparation.shared_item_aliases(scope["plans"], scope["plans"], {})
    data_preparation.bind_shared_items(tmp_path, scope, aliases)
    rows = test_data.read_json(tmp_path, test_data.REGISTER)["bindings"]
    assert rows[1]["key"] == "sample" and rows[1]["record_id"] == "r1"
    assert test_data.evidence_verifier(tmp_path, scope)(rows[1])
    (tmp_path / "proof.json").unlink()
    data_preparation.bind_shared_items(tmp_path, scope, aliases)
    assert len(test_data.read_json(tmp_path, test_data.REGISTER)["bindings"]) == 1


@pytest.mark.anyio
async def test_partial_shared_plan_requests_only_missing_items(tmp_path, monkeypatch):
    real_readiness = test_data.readiness
    base = dataset_requirement(10)
    plans = {"C1": [base], "C2": [base | {"key": "sample"}, base | {
        "key": "other", "condition": "另一筛选", "expected_count": 11
    }]}
    definitions = [{"用例编号": code, "用例标题": code} for code in plans]
    harness = PreparationHarness(tmp_path, monkeypatch, [], definitions=definitions)
    monkeypatch.setattr(test_data, "readiness", real_readiness)
    harness.scope["plans"] = plans
    test_data.write_json(tmp_path / test_data.CONTEXT, harness.scope)

    async def prepare_data(*args, **kwargs):
        request = test_data.read_json(tmp_path, "qa-data-preparation.json")
        assert [p["key"] for p in request["plans"]["C2"]] == ["other"]
        bindings = []
        for code, key, count in (("C1", "leads", 10), ("C2", "other", 11)):
            binding = {"case_id": code, "key": key, "environment_id": 1, "status": "ready",
                       "method": "located", "record_id": "r-" + key, "business_key": "b-" + key,
                       "observed": {"结果总数": count}, "evidence": [key + ".json"]}
            test_data.write_json(harness.batch / (key + ".json"), binding | {
                "target_key": "target-1", "source": "线索列表", "checked_at": "2026-12-15T10:00:00+08:00"
            })
            bindings.append(binding)
        test_data.write_json(harness.batch / test_data.REGISTER,
                             test_data.register(harness.project, harness.run, harness.scope, bindings))

    blocked, ready = await harness.prepare(invoke=prepare_data)
    assert not blocked
    assert {r["key"]: r["record_id"] for r in ready["C2"]} == {"sample": "r-leads", "other": "r-other"}


@pytest.mark.anyio
async def test_prepare_passes_without_repair_when_readiness_is_clean(tmp_path, monkeypatch):
    binding = ready_binding("C1")
    harness = PreparationHarness(
        tmp_path,
        monkeypatch,
        [({"C1": [binding]}, {})],
    )

    def unexpected_repair():
        raise AssertionError("readiness passed; repair eligibility must not be queried")

    blocked, ready = await harness.prepare(can_repair=unexpected_repair)

    assert blocked == []
    assert ready == {"C1": [binding]}
    assert harness.readiness_calls == 1
    assert len(harness.invoke_calls) == 1
    assert harness.invoke_calls[0][1]["repair"] is False
    assert harness.invoke_calls[0][1]["repair_index"] == 0


@pytest.mark.anyio
async def test_prepare_repairs_repairable_error_in_same_invocation_scope(tmp_path, monkeypatch):
    binding = ready_binding("C1")
    harness = PreparationHarness(
        tmp_path,
        monkeypatch,
        [
            ({}, {"C1": ValueError("缺少匹配目标环境的数据登记")}),
            ({"C1": [binding]}, {}),
        ],
    )
    session = {"id": "preparation-thread"}
    eligibility = []

    def can_repair():
        assert session == {"id": "preparation-thread"}
        eligibility.append(True)
        return True

    blocked, ready = await harness.prepare(can_repair=can_repair)

    assert blocked == []
    assert ready == {"C1": [binding]}
    assert eligibility == [True]
    assert [(item[1]["repair"], item[1]["repair_index"]) for item in harness.invoke_calls] == [
        (False, 0), (True, 1),
    ]
    repair_instructions = harness.invoke_calls[1][0]
    assert "同一个 Codex thread" in repair_instructions
    assert "DATA_BINDING_MISSING" in repair_instructions
    assert "C1" in repair_instructions
    assert not (tmp_path / "qa-data-preparation.json").exists()
    assert not (tmp_path / "data-readiness-errors.json").exists()


@pytest.mark.anyio
async def test_prepare_stops_after_two_repairs_and_cleans_temporary_files(tmp_path, monkeypatch):
    harness = PreparationHarness(
        tmp_path,
        monkeypatch,
        [({}, {"C1": ValueError("缺少匹配目标环境的数据登记")})],
    )

    blocked, ready = await harness.prepare(can_repair=lambda: True, max_repairs=2)

    assert ready == {}
    assert blocked == [{
        "case_id": "C1",
        "status": "阻塞",
        "reason": "测试数据准备未通过：缺少匹配目标环境的数据登记",
        "data_blocked": True,
    }]
    assert harness.readiness_calls == 3
    assert [(item[1]["repair"], item[1]["repair_index"]) for item in harness.invoke_calls] == [
        (False, 0), (True, 1), (True, 2),
    ]
    assert not (tmp_path / "qa-data-preparation.json").exists()
    assert not (tmp_path / "data-readiness-errors.json").exists()


@pytest.mark.anyio
async def test_prepare_does_not_repair_unavailable_environment(tmp_path, monkeypatch):
    harness = PreparationHarness(
        tmp_path,
        monkeypatch,
        [({}, {"C1": ValueError("缺少所需测试终端：mobile")})],
    )
    eligibility = []

    def can_repair():
        eligibility.append(True)
        return True

    blocked, ready = await harness.prepare(can_repair=can_repair)

    assert ready == {}
    assert len(blocked) == 1
    assert blocked[0]["data_blocked"] is True
    assert "缺少所需测试终端" in blocked[0]["reason"]
    assert eligibility == []
    assert len(harness.invoke_calls) == 1


@pytest.mark.anyio
async def test_prepare_blocks_if_frozen_manifest_changes(tmp_path, monkeypatch):
    harness = PreparationHarness(
        tmp_path,
        monkeypatch,
        [({}, {"C1": ValueError("缺少匹配目标环境的数据登记")})],
    )

    async def mutate_manifest(instructions, **options):
        harness.invoke_calls.append((instructions, options))
        (harness.batch / "execution_manifest.json").write_text(
            json.dumps({"project_id": "qa-1", "run_id": "changed"}, ensure_ascii=False),
            encoding="utf-8",
        )

    with pytest.raises(ExecutionBlocked, match="冻结"):
        await harness.prepare(can_repair=lambda: True, invoke=mutate_manifest)

    assert len(harness.invoke_calls) == 1
    assert not (tmp_path / "qa-data-preparation.json").exists()
    assert not (tmp_path / "data-readiness-errors.json").exists()


@pytest.mark.anyio
async def test_prepare_blocks_if_repair_changes_ready_binding(tmp_path, monkeypatch):
    definitions = [
        {"用例编号": "C1", "用例标题": "已就绪用例"},
        {"用例编号": "C2", "用例标题": "待修复用例"},
    ]
    original = ready_binding("C1", business_key="record-1", record_id=1)
    changed = ready_binding("C1", business_key="record-2", record_id=2)
    harness = PreparationHarness(
        tmp_path,
        monkeypatch,
        [
            ({"C1": [original]}, {"C2": ValueError("缺少匹配目标环境的数据登记")}),
            ({"C1": [changed]}, {}),
        ],
        definitions=definitions,
    )

    with pytest.raises(ExecutionBlocked, match="已核验就绪"):
        await harness.prepare(can_repair=lambda: True)

    assert harness.readiness_calls == 2
    assert len(harness.invoke_calls) == 2
    assert not (tmp_path / "qa-data-preparation.json").exists()
    assert not (tmp_path / "data-readiness-errors.json").exists()
