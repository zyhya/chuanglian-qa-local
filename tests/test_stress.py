import importlib.util
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Barrier, Lock, Thread

import pytest

from backend import casefiles
from backend.run_access import run_access


def test_pressure_scenario_collects_only_measured_results(tmp_path):
    received = []
    lock = Lock()
    first_wave = Barrier(3, timeout=5)

    class Endpoint(BaseHTTPRequestHandler):
        def do_GET(self):
            with lock:
                received.append((self.path, self.headers.get("Authorization")))
                number = len(received)
            if number <= 3:
                first_wave.wait()
            self.send_response(503 if number == 4 else 200)
            self.end_headers()

        def log_message(self, *args):
            pass

    task = {"id": 7, "cases": [{"用例编号": "S01", "用例标题": "并发查询", "case_type": "api"}]}
    plan = {"concurrency": 3, "requests": 8}
    job = dict(id=12, kind="stress", stress=plan)
    (tmp_path / "submission.json").write_text(json.dumps(job))
    manifest = casefiles.scoped_manifest(tmp_path, "qa-12", task, "stress", page_driver="playwright")
    assert manifest["cases"][0]["executor"] == "pytest"
    run_id = manifest["run_id"]
    batch = tmp_path / "reports" / "qa-12" / run_id
    access = {"auth": {"type": "bearer", "secret": "fixture-secret"}, "databases": []}
    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            with run_access(tmp_path, f"http://127.0.0.1:{server.server_port}", access, stress=True):
                spec = importlib.util.spec_from_file_location("worker", tmp_path / "qa_runtime.py")
                worker = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(worker)
                with pytest.raises(ValueError):
                    worker.stress_test(run_id, "other", "GET", "/items")
                metrics = worker.stress_test(run_id, "S01", "GET", "/items")
        finally:
            server.shutdown()
            thread.join()
    assert received == [("/items", "Bearer fixture-secret")] * 8
    assert metrics["failed"] == 1 and metrics["errorPercent"] == 12.5
    assert metrics["requestsPerSecond"] > 0 and metrics["p95Ms"] >= metrics["meanMs"] > 0
    evidence = batch / metrics["evidence"]
    assert "fixture-secret" not in evidence.read_text()
    (batch / "junit.xml").write_text('<testsuite><testcase classname="tests.test_load" name="test_read"><failure/></testcase></testsuite>')
    outcome = dict(case_id="S01", pytest_nodeid="tests/test_load.py::test_read", status="未通过",
                   expected_result="无失败", actual_result="失败率 12.5%", evidence=[metrics["evidence"]])
    (batch / "execution_result.json").write_text(json.dumps(dict(project_id="qa-12", run_id=run_id, cases=[outcome])))
    assert casefiles.scoped_results(tmp_path, manifest)["rows"] == [outcome]
    evidence.write_text(json.dumps(metrics | {"requests": 7}))
    assert casefiles.scoped_results(tmp_path, manifest) is None


def test_separate_case_types_keep_historical_selections():
    ui = {"用例编号": "W01", "用例标题": "页面", "case_type": "ui"}
    api = {"用例编号": "A01", "用例标题": "接口", "请求数据": "GET /items"}
    task = {"id": 1, "cases": [ui, api]}
    for kind in ("ui", "api", "stress"):
        with pytest.raises(ValueError, match="分开提测"):
            casefiles.selection_manifest("qa-1", task, kind)
    legacy = casefiles.selection_manifest("qa-1", task, "mixed")
    assert [row["executor"] for row in legacy["cases"]] == ["codex-computer-use", "pytest"]
