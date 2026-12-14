"""Helpers copied into an individual test run for its pytest cases."""

import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler


class _TargetFailure(RuntimeError):
    pass


def _call(operation, payload):
    connection = json.loads(Path(__file__).with_name(".qa-access.json").read_text())
    request = Request(
        connection["url"] + "/" + operation,
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": "Bearer " + connection["token"],
            "Content-Type": "application/json",
        },
    )
    try:
        with build_opener(ProxyHandler({})).open(request, timeout=35) as response:
            return json.load(response)
    except HTTPError as exc:
        message = json.load(exc).get("error", "本次测试操作失败")
        if operation == "api" and exc.code == 502:
            raise _TargetFailure(message) from None
        raise RuntimeError(message) from None


def api_request(method, path, *, params=None, json=None, headers=None, data=None):
    """Call the ticket's test origin with its configured credentials. Returns status and text."""
    return _call(
        "api",
        dict(
            method=method,
            path=path,
            params=params,
            json=json,
            headers=headers,
            data=data,
        ),
    )


def run_steps(page, steps):
    """Playwright sync helper for repeated menu, form and verification actions."""
    for step in steps:
        action = step[0]
        if action == "click":
            page.locator(step[1]).click()
        elif action == "fill":
            page.locator(step[1]).fill(step[2])
        elif action == "select":
            page.locator(step[1]).select_option(step[2])
        elif action == "visible":
            page.locator(step[1]).wait_for(state="visible")
        elif action == "text":
            from playwright.sync_api import expect
            expect(page.locator(step[1])).to_have_text(step[2])
        else:
            raise ValueError("不支持的页面操作")


def check_record(connection, table, where, expected):
    """Verify a unique row without exposing the raw query result to the agent."""
    if not where or not expected:
        raise ValueError("回查要求明确的定位条件和预期字段")
    rows = lookup(connection, table, where, list(expected), limit=2)
    if isinstance(rows, dict):
        rows = rows["rows"]
    if len(rows) != 1:
        raise AssertionError("回查未唯一定位记录")
    if any(key not in rows[0] or rows[0][key] != value for key, value in expected.items()):
        raise AssertionError("回查字段与预期不一致")
    return {"matches": 1, "verifiedFields": list(expected)}


def stress_test(run_id, case_id, method, path, *, check=None, **options):
    """Run one approved interface scenario and save aggregate measurements beside its report."""
    import hashlib
    import math
    import time
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    root = Path(__file__).resolve().parent
    job = json.loads((root / "submission.json").read_text(encoding="utf-8"))
    if job.get("kind") != "stress" or not run_id or Path(run_id).name != run_id:
        raise ValueError("压测仅适用于本次压力测试的执行批次")
    plan = job["stress"]
    clients, total = plan["concurrency"], plan["requests"]
    if not 1 <= clients <= 50 or not clients <= total <= 10000:
        raise ValueError("压测并发数或请求总数无效")
    project = f"qa-{job['id']}"
    folder = (root / "reports" / project / run_id).resolve()
    if not folder.is_relative_to(root) or run_id == "..":
        raise ValueError("批次目录无效")
    manifest = json.loads((folder / "execution_manifest.json").read_text(encoding="utf-8"))
    if manifest.get("project_id") != project or manifest.get("run_id") != run_id or not any(
        row.get("case_id") == case_id and row.get("executor") == "pytest" for row in manifest["cases"]
    ):
        raise ValueError("压测场景与本批次的 pytest 执行清单不一致")

    ready = Barrier(clients, timeout=15)

    def worker(index):
        samples = []
        ready.wait()
        for _ in range(index, total, clients):
            start = time.perf_counter()
            try:
                response = api_request(method, path, **options)
            except (_TargetFailure, TimeoutError):
                response = None
            latency = (time.perf_counter() - start) * 1000
            ok = response is not None and (bool(check(response)) if check else 200 <= response["status"] < 300)
            samples.append((latency, ok))
        return samples

    with ThreadPoolExecutor(max_workers=clients) as pool:
        started = time.perf_counter()
        results = [sample for group in pool.map(worker, range(clients)) for sample in group]
        elapsed = time.perf_counter() - started
    latency = sorted(ms for ms, _ in results)
    failed = sum(not ok for _, ok in results)
    filename = "stress-" + hashlib.sha256(case_id.encode()).hexdigest()[:16] + ".json"
    metrics = {
        "run_id": run_id, "case_id": case_id, "concurrency": clients, "requests": len(results),
        "failed": failed, "errorPercent": round(100 * failed / total, 4),
        "requestsPerSecond": round(total / elapsed, 3), "meanMs": round(sum(latency) / total, 3),
        "p95Ms": round(latency[math.ceil(total * .95) - 1], 3), "evidence": filename,
    }
    temporary = folder / (filename + ".tmp")
    temporary.write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    temporary.replace(folder / filename)
    return metrics


def lookup(connection, table, where, columns, limit=20):
    """Read specific fields by equality filters from a named MySQL table or MongoDB collection."""
    return _call(
        "lookup",
        dict(
            connection=connection,
            table=table,
            where=where,
            columns=columns,
            limit=limit,
        ),
    )


def test_login(page_url, account=1):
    """Return this ticket's login for its target origin. Keep the values out of logs."""
    return _call("test-login", {"url": page_url, "account": account})


test_login.__test__ = False


def test_device_login(environment_id, account=1):
    """Get a login bound to this ticket's miniapp/native environment; never use on a Web page."""
    return _call("test-device-login", {"environmentId": environment_id, "account": account})


test_device_login.__test__ = False


def verified_phone(case_id, index):
    """Read an input for this run only. Never log it or include it in reports."""
    return _call("verified-phone", {"case_id": case_id, "index": index})


def prepare_login(page_url, account=1):
    """Stage one authorized login for Computer Use without printing its values."""
    import os
    import tempfile

    credential = test_login(page_url, account)
    root = Path(__file__).resolve().parent
    target = root / f".qa-login-{account}.json"
    with tempfile.NamedTemporaryFile(mode="w", dir=root, prefix=".qa-login-", suffix=".json", delete=False) as file:
        json.dump({"url": page_url, "account": account, **credential}, file)
    os.replace(file.name, target)
    return target


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=["prepare-login"])
    parser.add_argument("url")
    parser.add_argument("--account", type=int, default=1)
    options = parser.parse_args()
    path = prepare_login(options.url, options.account)
    print(f"已准备本单登录凭据，使用后删除 {path.name}")
