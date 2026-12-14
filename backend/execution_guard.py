"""Per-invocation limits shared by CLI and App Server runners."""
import asyncio
from contextlib import closing
import json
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


class Guard:
    def __init__(self, store, ticket, batch, policy, root):
        self.current = usage.unknown()
        self.root = root
        self.idle = stage_config._integer('CHUANGLIAN_IDLE_SECONDS', 300)
        self.max_tools = stage_config._integer('CHUANGLIAN_MAX_TOOLS', 200)
        self.last_progress = time.monotonic()
        self.files = self.snapshot()
        self.tools = self.repeats = 0
        self.failure = None
        self.last_success = None
        self.stop = None
        with closing(store.connect()) as db:
            row = db.execute('''
                SELECT SUM(tokens), SUM(CASE WHEN stage=? AND batch_id=? THEN tokens ELSE 0 END)
                FROM (SELECT stage,batch_id,COALESCE(total_tokens,input_tokens+output_tokens) tokens
                      FROM qa_stage_attempt WHERE ticket_id=?)
            ''', (policy.stage, batch, ticket)).fetchone()
        self.limits = [
            ('工单', row[0] or 0, stage_config._integer('CHUANGLIAN_TICKET_TOKEN_BUDGET', 500000)),
            (policy.stage, row[1] or 0, policy.token_budget),
            ('单次调用', 0, stage_config._integer('CHUANGLIAN_CALL_TOKEN_BUDGET', 200000)),
        ]

    def snapshot(self):
        files = {}
        for pattern in ('reports/*/*/execution_result.json', 'reports/*/*/test_data_register.json',
                        'projects/*/artifacts/*.json', 'workflow_state.json'):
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
        for label, used, limit in self.limits:
            if limit and used + (total(self.current) or 0) >= limit:
                raise Paused('TOKEN_LIMIT', f'{label} Token 预算已达 {limit}，请核对用量并调整预算后继续。')
        if self.idle and time.monotonic() - self.last_progress >= self.idle:
            raise Paused('NO_PROGRESS', f'{self.idle} 秒无进展，请核对最后一次操作后继续。')

    def event(self, message, measured=None):
        if not isinstance(message, dict):
            return
        found = measured if measured is not None else usage.normalize(message.get('usage') or message)
        if found['status'] == 'reported':
            self.current = dict(found, total_tokens=total(found))
        params = message.get('params') or {}
        if not isinstance(params, dict):
            return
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
            return task.result()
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
