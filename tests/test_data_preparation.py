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
