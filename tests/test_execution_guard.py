import asyncio
import io
import json

import pytest

from backend import casefiles, coverage_audit, execution_guard, qa_runtime, regression_run, stage_audit, stage_config
from backend.store import Store


def test_ticket_and_stage_limits_survive_resume(tmp_path, monkeypatch):
    monkeypatch.setenv('CHUANGLIAN_TOKEN_GUARD', '1')
    store = Store(tmp_path)
    ident = stage_audit.begin(store, ticket_id=5, batch_id=1, lease='a', stage='smoke')
    stage_audit.finish(store, ident, result='blocked', usage={'input_tokens': 7, 'output_tokens': 3})
    monkeypatch.setenv('CHUANGLIAN_STAGE_SMOKE_TOKEN_BUDGET', '10')
    policy = stage_config.get('smoke')
    with pytest.raises(execution_guard.Paused, match='smoke'):
        execution_guard.Guard(store, 5, 1, policy, tmp_path).check()
    execution_guard.Guard(store, 5, 2, policy, tmp_path).check()
    monkeypatch.setenv('CHUANGLIAN_TICKET_TOKEN_BUDGET', '10')
    with pytest.raises(execution_guard.Paused, match='工单'):
        execution_guard.Guard(store, 5, 2, policy, tmp_path).check()
    execution_guard.Guard(store, 6, 1, policy, tmp_path).check()


@pytest.mark.anyio
async def test_stream_stops_at_call_limit(tmp_path, monkeypatch):
    monkeypatch.setenv('CHUANGLIAN_TOKEN_GUARD', '1')
    monkeypatch.setenv('CHUANGLIAN_CALL_TOKEN_BUDGET', '8')
    guard = execution_guard.Guard(Store(tmp_path), 1, 0, stage_config.get('smoke'), tmp_path)
    reader = asyncio.StreamReader()
    reader.feed_data(b'bad json\n{"usage":{"input_tokens":10,"cached_input_tokens":4,"output_tokens":2}}\n')
    with pytest.raises(execution_guard.Paused, match='单次调用'):
        await guard.stream(type('Process', (), {'stdout': reader}), None, io.BytesIO())
    assert guard.current['total_tokens'] == 12
    assert guard.budget_used == 8


@pytest.mark.anyio
async def test_cli_final_usage_preserves_completed_turn(tmp_path, monkeypatch):
    monkeypatch.setenv('CHUANGLIAN_TOKEN_GUARD', '1')
    monkeypatch.setenv('CHUANGLIAN_CALL_TOKEN_BUDGET', '10')
    guard = execution_guard.Guard(Store(tmp_path), 1, 0, stage_config.get('smoke'), tmp_path)
    reader = asyncio.StreamReader()
    reader.feed_data(b'{"type":"turn.completed","usage":{"input_tokens":10,"output_tokens":2}}\n')
    reader.feed_eof()

    async def wait():
        return 0

    from types import SimpleNamespace
    await guard.watch(lambda: guard.stream(SimpleNamespace(stdout=reader, wait=wait), None, io.BytesIO()), 1)
    assert guard.budget_exceeded is True
    assert guard.budget_used == 12


def test_budget_scales_to_scope_and_checks_similar_group_before_calling(tmp_path, monkeypatch):
    monkeypatch.setenv('CHUANGLIAN_TOKEN_GUARD', '1')
    store = Store(tmp_path)
    policy = stage_config.get('regression')
    history = stage_audit.begin(store, ticket_id=5, batch_id=1, lease='a', stage='regression',
                                provider='codex', model='sample', metadata={'caseCount': 10})
    stage_audit.finish(store, history, result='passed', usage={
        'input_tokens': 4030000, 'cached_input_tokens': 4000000, 'output_tokens': 10000,
    })
    guard = execution_guard.Guard(store, 5, 1, policy, tmp_path,
                                  stage_cases=450, ticket_cases=600, call_cases=10, provider='codex', model='sample')
    assert guard.limits[0][2] == 15500000
    assert guard.stage_limit == 7110000
    assert guard.forecast == 40000
    guard.check_start()
    monkeypatch.setenv('CHUANGLIAN_STAGE_REGRESSION_TOKEN_BUDGET', '75000')
    guard = execution_guard.Guard(store, 5, 1, stage_config.get('regression'), tmp_path,
                                  stage_cases=450, call_cases=10, provider='codex', model='sample')
    with pytest.raises(execution_guard.Paused, match='剩余预算 35000') as exc:
        guard.check_start()
    assert exc.value.code == 'TOKEN_FORECAST'
    execution_guard.Guard(store, 5, 1, policy, tmp_path, call_cases=5, provider='codex', model='sample').check_start()


def test_repeat_and_idle(tmp_path):
    guard = execution_guard.Guard(Store(tmp_path), 1, 0, stage_config.get('smoke'), tmp_path)
    event = {'type': 'item.completed', 'item': {'type': 'command_execution', 'command': 'fixture', 'exit_code': 1}}
    for _ in range(3):
        guard.check()
        guard.event(event)
    with pytest.raises(execution_guard.Paused, match='连续失败'):
        guard.check()
    guard.stop = None
    guard.last_progress -= 301
    with pytest.raises(execution_guard.Paused, match='无进展'):
        guard.check()


def test_total_tool_limit_is_off_by_default_and_can_be_enabled(tmp_path, monkeypatch):
    monkeypatch.delenv('CHUANGLIAN_MAX_TOOLS', raising=False)
    guard = execution_guard.Guard(Store(tmp_path), 1, 0, stage_config.get('smoke'), tmp_path)
    for index in range(250):
        guard.event({'type': 'item.completed', 'item': {'type': 'command_execution',
                     'command': f'echo {index}', 'exit_code': 0}})
    guard.check()
    assert guard.max_tools == 0 and guard.tools == 250 and guard.stop is None
    monkeypatch.setenv('CHUANGLIAN_MAX_TOOLS', '2')
    limited = execution_guard.Guard(Store(tmp_path), 1, 0, stage_config.get('smoke'), tmp_path)
    for index in range(2):
        limited.event({'type': 'item.completed', 'item': {'type': 'command_execution',
                       'command': f'echo {index}', 'exit_code': 0}})
    with pytest.raises(execution_guard.Paused, match='调用工具已达到 2 次'):
        limited.check()


@pytest.mark.anyio
async def test_groups_verify_prior_evidence(tmp_path):
    batch = tmp_path / 'reports' / 'qa-1' / 'run'
    batch.mkdir(parents=True)
    todo = [{'用例编号': code} for code in ('A', 'B', 'C')]
    plan = dict(project_id='qa-1', run_id='run', cases=[dict(case_id=code, executor='codex-computer-use') for code in 'ABC'])
    regression_run.write(batch, 'execution_manifest.json', plan)
    calls = []
    results = []

    async def invoke(text, log_prefix):
        group = json.loads((tmp_path / 'selected-cases.json').read_text(encoding='utf-8'))
        calls.append([r['用例编号'] for r in group])
        for code in calls[-1]:
            (batch / code).write_text('observed')
            results.append(dict(case_id=code, status='已通过', actual_result='ok', expected_result='ok', evidence=[code]))
        regression_run.write(batch, 'execution_result.json', dict(project_id='qa-1', run_id='run', cases=results))

    await regression_run.execute_groups(tmp_path, batch, plan, todo, [], 'test', invoke, lambda: None, 2)
    assert calls == [['A', 'B'], ['C']]


@pytest.mark.anyio
async def test_selected_batch_automatically_continues_only_pending_cases(tmp_path, monkeypatch):
    monkeypatch.setenv("CHUANGLIAN_AUTO_CONTINUE_ROUNDS", "3")
    batch = tmp_path / "reports" / "qa-1" / "selected"
    batch.mkdir(parents=True)
    definitions = [{"用例编号": code, "用例标题": code} for code in "ABC"]
    plan = dict(project_id="qa-1", run_id="selected", cases=[
        dict(case_id=code, executor="codex-computer-use") for code in "ABC"
    ])
    regression_run.write(batch, "execution_manifest.json", plan)
    (batch / "A.txt").write_text("A ok")
    regression_run.write(batch, "execution_result.json", {
        "project_id": "qa-1", "run_id": "selected", "cases": [
            dict(case_id="A", status="已通过", actual_result="A 实测", expected_result="A 预期", evidence=["A.txt"]),
        ],
    })
    calls = []

    async def invoke(text, log_prefix=None, phase_label=None):
        selected = json.loads((tmp_path / "selected-cases.json").read_text(encoding="utf-8"))
        codes = [row["用例编号"] for row in selected]
        calls.append((codes, log_prefix))
        rows = []
        if len(calls) == 1:
            rows.append(dict(case_id="B", status="阻塞", reason="当前缺少专用样本"))
            rows.append(dict(case_id="C", status="待执行", reason="本轮尚未开始"))
        else:
            (batch / "C.txt").write_text("C ok")
            rows.append(dict(case_id="C", status="已通过", actual_result="C 实测", expected_result="C 预期", evidence=["C.txt"]))
        regression_run.write(batch, "execution_result.json", {
            "project_id": "qa-1", "run_id": "selected", "cases": rows,
        })

    remaining = []
    await regression_run.execute_until_complete(
        tmp_path, batch, plan, definitions, "执行清单", invoke, lambda: None, remaining.append,
    )
    assert calls == [(["B", "C"], None), (["C"], "auto-continue-1")]
    assert remaining == [["B", "C"], ["C"]]
    checked = casefiles.scoped_results(tmp_path, plan)
    assert {row["case_id"]: row["status"] for row in checked["rows"]} == {
        "A": "已通过", "B": "阻塞", "C": "已通过",
    }


def test_guard_treats_edited_automation_script_as_new_progress(tmp_path):
    guard = execution_guard.Guard(Store(tmp_path / "store"), 1, 0, stage_config.get("regression"), tmp_path)
    script = tmp_path / "login.py"
    script.write_text("attempt = 1\n")
    first = guard.snapshot()
    assert script in first
    script.write_text("attempt = 2\n")
    script.touch()
    assert guard.snapshot() != first


def test_independent_coverage_and_helpers(monkeypatch):
    contract = {'units': [{'id': 'a'}]}
    rows = [{'用例编号': 'A'}]
    verdict = dict(contract_sha256=coverage_audit.digest(contract), cases_sha256=coverage_audit.design_digest(rows),
                   checks=[dict(id='a', status='gap', case_ids=[], reason='遗漏边界')])
    assert coverage_audit.independent_gaps(contract, rows, verdict) == ['a · 遗漏边界']
    verdict['checks'][0].update(status='covered', case_ids=['B'])
    with pytest.raises(ValueError):
        coverage_audit.independent_gaps(contract, rows, verdict)
    monkeypatch.setattr(qa_runtime, 'lookup', lambda *args, **kwargs: [{'state': 'ok'}])
    assert qa_runtime.check_record('test', 'courses', {'id': 1}, {'state': 'ok'})['matches'] == 1


def test_unknown_usage_is_not_blocked_by_default_but_explicit_limits_still_work(tmp_path, monkeypatch):
    import sqlite3
    store = Store(tmp_path)
    monkeypatch.setattr(store, 'connect', lambda: (_ for _ in ()).throw(sqlite3.OperationalError()))
    monkeypatch.setenv('CHUANGLIAN_TICKET_TOKEN_BUDGET', '15')
    args = (store, 1, 1, stage_config.get('smoke'), tmp_path, {})
    guard = execution_guard.Guard(*args)
    guard.started -= 601
    guard.tools = 80
    guard.check()
    monkeypatch.setenv('CHUANGLIAN_UNKNOWN_SECONDS', '600')
    monkeypatch.setenv('CHUANGLIAN_UNKNOWN_TOOLS', '80')
    guard = execution_guard.Guard(*args)
    guard.started -= 601
    with pytest.raises(execution_guard.Paused, match='600 秒'):
        guard.check()
    guard.started += 601
    guard.tools = 80
    with pytest.raises(execution_guard.Paused, match='80 次'):
        guard.check()
    monkeypatch.setenv('CHUANGLIAN_TOKEN_GUARD', '1')
    with pytest.raises(execution_guard.Paused, match='工单'):
        execution_guard.Guard(store, 1, 1, stage_config.get('smoke'), tmp_path,
                              {'ticket': 15, 'smoke': 15}).check()


def test_token_guard_is_off_by_default_but_raw_usage_remains_visible(tmp_path, monkeypatch):
    monkeypatch.delenv('CHUANGLIAN_TOKEN_GUARD', raising=False)
    monkeypatch.setenv('CHUANGLIAN_CALL_TOKEN_BUDGET', '1')
    guard = execution_guard.Guard(Store(tmp_path), 1, 0, stage_config.get('smoke'), tmp_path)
    guard.event({'type': 'turn.completed', 'usage': {'input_tokens': 1000, 'output_tokens': 500}})
    guard.check_start()
    guard.check()
    assert guard.current['status'] == 'reported' and guard.current['total_tokens'] == 1500
    assert guard.limits == [] and guard.budget_used is None and guard.budget_exceeded is None
