"""Per-invocation limits shared by CLI and App Server runners."""
import asyncio
from contextlib import closing
import json
import logging
import os
import sqlite3
from statistics import median_high
import time

from . import stage_config, usage
from .requirement_qa import ExecutionBlocked


class Paused(ExecutionBlocked):
    def __init__(self, code, reason):
        super().__init__(reason)
        self.code = code


def total(row):
    if row.get('total_tokens') is not None:
        return row['total_tokens']
    if row.get('input_tokens') is not None and row.get('output_tokens') is not None:
        return row['input_tokens'] + row['output_tokens']
    return None


def budget_tokens(row, cache_percent):
    raw = total(row)
    if raw is None:
        return None
    cached = min(raw, row.get('input_tokens') or 0, row.get('cached_input_tokens') or 0)
    return raw - cached * (100 - cache_percent) // 100


def scaled_limit(name, default, case_count, per_case):
    # Explicit limits remain fixed. A value of zero disables that budget.
    if name in os.environ and os.environ[name].strip():
        return stage_config._integer(name, default)
    return default + case_count * per_case


class Guard:
    def __init__(self, store, ticket, batch, policy, root, ledger=None, *,
                 ticket_cases=0, stage_cases=0, call_cases=0, provider="", model=None, effort=None):
        self.current = usage.unknown()
        self.root = root
        self.idle = stage_config._integer('CHUANGLIAN_IDLE_SECONDS', 300)
        self.max_tools = stage_config._integer('CHUANGLIAN_MAX_TOOLS', 0)
        self.last_progress = time.monotonic()
        self.started = self.last_progress
        # Token reporting is optional for some gateways and local providers.
        # Unknown usage does not pause by default; operators can opt back in.
        self.unknown_seconds = stage_config._integer('CHUANGLIAN_UNKNOWN_SECONDS', 0)
        self.unknown_tools = stage_config._integer('CHUANGLIAN_UNKNOWN_TOOLS', 0)
        self.files = self.snapshot()
        self.tools = self.repeats = 0
        self.failure = None
        self.last_success = None
        self.stop = None
        self.completed = False
        self.ledger = ledger if ledger is not None else {}
        self.stage = policy.stage
        self.token_guard = stage_config._integer('CHUANGLIAN_TOKEN_GUARD', 0) != 0
        self.cache_percent = stage_config._integer('CHUANGLIAN_CACHED_INPUT_BUDGET_PERCENT', 0)
        if self.cache_percent > 100:
            raise ValueError('CHUANGLIAN_CACHED_INPUT_BUDGET_PERCENT 必须在 0 到 100 之间')
        if not self.token_guard:
            # Keep raw usage for visibility, but skip budget arithmetic and enforcement.
            self.forecast = None
            self.stage_limit = 0
            self.limits = []
            return
        history = []
        try:
            with closing(store.connect()) as db:
                history = [dict(row) for row in db.execute('''
                    SELECT stage,batch_id,provider,model,effort,result,metadata,
                           input_tokens,cached_input_tokens,output_tokens,total_tokens
                    FROM qa_stage_attempt WHERE ticket_id=? AND finished IS NOT NULL
                    ORDER BY id DESC
                ''', (ticket,))]
                saved_cases = db.execute('SELECT count(*) FROM ticket_cases WHERE ticket_id=?', (ticket,)).fetchone()[0]
                ticket_cases = max(ticket_cases, saved_cases)
        except (sqlite3.Error, OSError):
            logging.getLogger(__name__).warning('无法读取历史用量，使用本轮内存预算')
        ticket_used = stage_used = 0
        samples = []
        for row in history:
            measured = budget_tokens(row, self.cache_percent)
            if measured is None:
                continue
            ticket_used += measured
            if (row['stage'], row['batch_id']) != (policy.stage, batch):
                continue
            stage_used += measured
            if len(samples) < 5 and call_cases and (row['provider'], row['model'], row['effort'], row['result']) == (
                provider, model or "", effort or "", "passed"
            ):
                try:
                    metadata = json.loads(row['metadata'])
                except (TypeError, ValueError):
                    continue
                if isinstance(metadata, dict) and metadata.get('caseCount') == call_cases:
                    samples.append(measured)
        self.forecast = median_high(samples) if samples else None
        for key, value in (('ticket', ticket_used), (self.stage, stage_used)):
            self.ledger[key] = max(self.ledger.get(key, 0), value)
        per_case = {'data_prepare': 10000, 'smoke': 15000, 'regression': 15000}.get(policy.stage, 0)
        self.stage_limit = scaled_limit(
            f'CHUANGLIAN_STAGE_{policy.stage.upper()}_TOKEN_BUDGET', policy.token_budget, stage_cases, per_case
        )
        self.limits = [
            ('工单', self.ledger['ticket'], scaled_limit('CHUANGLIAN_TICKET_TOKEN_BUDGET', 500000, ticket_cases, 25000)),
            (policy.stage, self.ledger[self.stage], self.stage_limit),
            ('单次调用', 0, stage_config._integer('CHUANGLIAN_CALL_TOKEN_BUDGET', 200000)),
        ]

    @property
    def budget_used(self):
        if not self.token_guard:
            return None
        return budget_tokens(self.current, self.cache_percent)

    @property
    def budget_exceeded(self):
        if not self.token_guard:
            return None
        measured = self.budget_used
        return None if measured is None else any(limit and used + measured >= limit for _, used, limit in self.limits)

    def account(self):
        if not self.token_guard:
            return
        for key in ('ticket', self.stage):
            self.ledger[key] += self.budget_used or 0

    def check_start(self):
        self.check()
        if self.forecast is not None:
            for label, used, limit in self.limits:
                if limit and self.forecast > limit - used:
                    raise Paused('TOKEN_FORECAST', f'{label} 剩余预算 {limit - used}，预计本次需要 {self.forecast}，已暂停发起调用。')

    def snapshot(self):
        files = {}
        for pattern in ('reports/*/*/execution_result.json', 'reports/*/*/test_data_register.json',
                        'projects/*/artifacts/*.json', 'workflow_state.json',
                        '*.py', '*.js', '*.mjs', '*.sh', '*.json', 'tests/**/*.py'):
            for path in self.root.glob(pattern):
                try:
                    if path.resolve().is_relative_to(self.root.resolve()):
                        files[path] = path.stat().st_mtime_ns
                except OSError:
                    continue
        return files

    def check(self):
        if self.stop:
            raise self.stop
        if self.completed:
            return
        for label, used, limit in self.limits:
            if limit and used + (self.budget_used or 0) >= limit:
                raise Paused('TOKEN_LIMIT', f'{label} 有效 Token 预算已达 {limit}，请核对用量后继续。')
        if total(self.current) is None:
            if self.unknown_seconds and time.monotonic() - self.started >= self.unknown_seconds:
                raise Paused('UNKNOWN_TIME_LIMIT', f'未收到完整用量，已运行 {self.unknown_seconds} 秒。')
            if self.unknown_tools and self.tools >= self.unknown_tools:
                raise Paused('UNKNOWN_TOOL_LIMIT', f'未收到完整用量，已调用工具 {self.tools} 次。')
        if self.idle and time.monotonic() - self.last_progress >= self.idle:
            raise Paused('NO_PROGRESS', f'{self.idle} 秒无进展，请核对最后一次操作后继续。')

    def event(self, message, measured=None):
        if not isinstance(message, dict):
            return
        source = message.get('usage') or ({} if 'item' in message else message)
        found = measured if measured is not None else usage.normalize(source)
        if found['status'] == 'reported':
            self.current = dict(found, total_tokens=total(found))
        params = message.get('params') or {}
        if not isinstance(params, dict):
            return
        turn = params.get('turn')
        if message.get('type') == 'turn.completed' or (
            message.get('method') == 'turn/completed' and isinstance(turn, dict) and turn.get('status') == 'completed'
        ):
            self.completed = True
        item = message.get('item') or params.get('item') or {}
        if message.get('method', message.get('type')) not in ('item.completed', 'item/completed'):
            return
        if not isinstance(item, dict) or item.get('type') not in ('command_execution', 'commandExecution', 'mcp_tool_call', 'mcpToolCall', 'dynamicToolCall'):
            return
        self.tools += 1
        if self.max_tools and self.tools >= self.max_tools:
            self.stop = Paused('TOOL_LIMIT', f'调用工具已达到 {self.max_tools} 次，请检查执行进度。')
        failed = item.get('status') in ('failed', 'declined') or item.get('exitCode', item.get('exit_code')) not in (0, None)
        key = (item.get('command'), item.get('server'), item.get('tool'), item.get('arguments'))
        if not failed:
            self.failure = None
            if self.last_success != key:
                self.last_progress = time.monotonic()
                self.last_success = key
            return
        self.repeats = self.repeats + 1 if key == self.failure else 1
        self.failure = key
        if self.repeats >= 3:
            self.stop = Paused('REPEATED_FAILURE', '相同工具操作连续失败三次，请检查阻塞原因。')

    async def watch(self, operation, timeout):
        self.check()
        task = asyncio.create_task(operation())
        deadline = time.monotonic() + timeout
        try:
            while not task.done():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                await asyncio.wait([task], timeout=min(0.5, remaining))
                if not task.done():
                    files = self.snapshot()
                    if files != self.files:
                        self.files = files
                        self.last_progress = time.monotonic()
                        self.failure = None
                    self.check()
            result = task.result()
            self.check()
            return result
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def stream(self, process, stdin, out):
        if stdin is not None:
            process.stdin.write(stdin)
            process.stdin.close()
        pending = b''
        while chunk := await process.stdout.read(65536):
            out.write(chunk)
            lines = (pending + chunk).split(b'\n')
            pending = lines.pop()
            if len(pending) > 8388608:
                pending = b''
            for line in lines:
                try:
                    self.event(json.loads(line))
                except (ValueError, RecursionError):
                    continue
                self.check()
        if pending:
            try:
                self.event(json.loads(pending))
            except (ValueError, RecursionError):
                pass
        await process.wait()
        self.check()
