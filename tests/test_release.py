import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
from types import SimpleNamespace

import pytest

from tools import release


def git(repository, *args):
    subprocess.run(["git", *args], cwd=repository, check=True, capture_output=True)


def test_git_release_export_uses_committed_files(tmp_path):
    repository = tmp_path / "repository"
    repository.mkdir()
    git(repository, "init")
    (repository / "CHANGELOG.md").write_text("原变更记录", encoding="utf-8")
    (repository / "app.py").write_text("original", encoding="utf-8")
    git(repository, "add", "CHANGELOG.md", "app.py")
    git(repository, "-c", "user.name=QA", "-c", "user.email=qa@example.test", "commit", "-m", "first")
    commit = release.resolve_commit(repository, "HEAD")
    (repository / "app.py").write_text("dirty", encoding="utf-8")
    (repository / "scratch.py").write_text("untracked", encoding="utf-8")
    exported = tmp_path / "exported"

    release.export_source(repository, commit, exported)

    assert (exported / "app.py").read_text(encoding="utf-8") == "original"
    assert not (exported / "scratch.py").exists()
    assert (exported / "CHANGELOG.md").read_text(encoding="utf-8") == "原变更记录"


def test_release_records_commit_only_after_service_validation(tmp_path, monkeypatch):
    commit = "a" * 40
    releases = tmp_path / "releases"
    source = releases / commit
    (source / "dist").mkdir(parents=True)
    (source / "dist" / "index.html").touch()
    release.write_json(source / "dist" / "release.json", {"commit": commit})
    python = release.python_at(source)
    python.parent.mkdir(parents=True)
    python.touch()

    class Process:
        def poll(self):
            return 0

        def wait(self):
            return 0

    def start(command, *, cwd, env):
        assert command[0] == str(python)
        assert cwd == source
        assert env["CHUANGLIAN_DATA_DIR"] == str(tmp_path)
        return Process()

    def failed_check(*_):
        raise release.ReleaseError("verification failed")

    monkeypatch.setattr(release.subprocess, "Popen", start)
    monkeypatch.setattr(release, "verify_service", failed_check)
    with pytest.raises(release.ReleaseError, match="verification failed"):
        release.serve(releases, tmp_path, commit, None, 0, publish=True)
    assert not (releases / "current.json").exists()
    assert not (releases / "history.jsonl").exists()

    monkeypatch.setattr(release, "verify_service", lambda *_: None)
    assert release.serve(releases, tmp_path, commit, None, 0, publish=True) == 0
    assert release.serve(releases, tmp_path, commit, None, 0, publish=False) == 0
    entries = (releases / "history.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(entries) == 1
    assert json.loads(entries[0])["commit"] == commit
    assert json.loads((releases / "current.json").read_text(encoding="utf-8"))["commit"] == commit


def _prepared(root, commit):
    source = root / "releases" / commit
    (source / "dist").mkdir(parents=True)
    (source / "dist" / "index.html").write_text("fixture", encoding="utf-8")
    release.write_json(source / "dist" / "release.json", {"commit": commit})
    python = release.python_at(source)
    python.parent.mkdir(parents=True)
    python.touch()
    return source


def _work_database(data, status="running"):
    data.mkdir(parents=True)
    db = sqlite3.connect(data / "platform.sqlite3")
    db.executescript("""
        CREATE TABLE tickets(id INTEGER PRIMARY KEY,status TEXT,lease TEXT);
        CREATE TABLE case_runs(id INTEGER PRIMARY KEY,ticket_id INTEGER,status TEXT);
    """)
    db.execute("INSERT INTO tickets VALUES(1,?,'lease')", (status,))
    db.execute("INSERT INTO case_runs VALUES(7,1,?)", (status,))
    db.commit()
    db.close()


def test_active_work_query_reports_tickets_and_runs(tmp_path):
    data = tmp_path / "data"
    _work_database(data)
    assert release.active_work(data) == ["提测单#1(running)", "批次#7(提测单#1,running)"]


def test_rolling_release_switches_then_drains_old_backend(tmp_path, monkeypatch):
    commit = "c" * 40
    data = tmp_path / "data"
    releases = data / "releases"
    _prepared(data, commit)
    old_route = {
        "port": 5196, "commit": "a" * 40, "pid": 43210,
        "status": str(releases / "instances/5196.json"),
        "drain": str(releases / "instances/5196.drain"),
        "hold": str(releases / "instances/5196.hold"),
    }
    release.write_json(releases / "gateway-route.json", old_route)
    monkeypatch.setattr(release, "gateway_info", lambda *_args: {"pid": os.getpid(), "port": 5186})
    monkeypatch.setattr(release, "active_work", lambda _data: ["提测单#6(running)"])
    monkeypatch.setattr(release, "internal_port", lambda _port: 5197)

    class Process:
        pid = 54321

        @staticmethod
        def poll():
            return None

    monkeypatch.setattr(release, "spawn_backend", lambda *args, **kwargs: Process())
    checked = []
    monkeypatch.setattr(release, "verify_service", lambda addresses, src, rev, process=None: checked.append(list(addresses)))
    reaped = []
    monkeypatch.setattr(release, "spawn_reaper", lambda *args: reaped.append(args) or Process())

    result = release.rollout(tmp_path, releases, data, commit, None, 5186)

    route = json.loads((releases / "gateway-route.json").read_text(encoding="utf-8"))
    assert route["port"] == 5197 and route["commit"] == commit and route["pid"] == 54321
    assert Path(old_route["drain"]).exists()
    assert not (releases / "instances/5197.hold").exists()
    assert checked == [["http://127.0.0.1:5197"], ["http://127.0.0.1:5186"]]
    assert reaped == [(releases, 43210, old_route["status"], old_route["drain"])]
    current = json.loads((releases / "current.json").read_text(encoding="utf-8"))
    assert current["rolling"] is True and current["activePort"] == 5197 and current["gateway"] is True
    assert result == {"commit": commit, "activePort": 5197, "pid": 54321}


def test_rolling_bootstrap_requires_idle_then_starts_gateway(tmp_path, monkeypatch):
    commit = "d" * 40
    data = tmp_path / "data"
    releases = data / "releases"
    _prepared(data, commit)
    monkeypatch.setattr(release, "gateway_info", lambda *_args: None)
    monkeypatch.setattr(release, "active_work", lambda _data: ["批次#9(提测单#6,running)"])
    with pytest.raises(release.ReleaseError, match="首次切换滚动网关前仍有活动任务"):
        release.rollout(tmp_path, releases, data, commit, None, 5186)

    with socket.create_server(("127.0.0.1", 0)) as probe:
        public_port = probe.getsockname()[1]
    monkeypatch.setattr(release, "active_work", lambda _data: [])
    monkeypatch.setattr(release, "internal_port", lambda _port: public_port + 1)

    class Process:
        pid = 60001

        @staticmethod
        def poll():
            return None

    monkeypatch.setattr(release, "spawn_backend", lambda *args, **kwargs: Process())
    monkeypatch.setattr(release, "spawn_gateway", lambda *_args: Process())
    checked = []
    monkeypatch.setattr(release, "verify_service", lambda addresses, src, rev, process=None: checked.append(list(addresses)))
    release.rollout(tmp_path, releases, data, commit, None, public_port)
    route = json.loads((releases / "gateway-route.json").read_text(encoding="utf-8"))
    assert route["port"] == public_port + 1
    assert checked[-1] == [f"http://127.0.0.1:{public_port}"]


def test_reaper_waits_until_backend_reports_zero_active(tmp_path, monkeypatch):
    drain = tmp_path / "backend.drain"
    drain.write_text("drain", encoding="utf-8")
    alive = True
    terminated = []
    readings = iter([
        {"pid": 99, "active": 1, "draining": True},
        {"pid": 99, "active": 0, "draining": True},
    ])
    monkeypatch.setattr(release, "pid_alive", lambda _pid: alive)
    monkeypatch.setattr(release, "read_json_file", lambda _path: next(readings))
    monkeypatch.setattr(release.time, "sleep", lambda _seconds: None)

    def stop(pid, timeout=20):
        nonlocal alive
        terminated.append((pid, timeout))
        alive = False

    monkeypatch.setattr(release, "terminate_pid", stop)
    assert release.reap(99, tmp_path / "status.json", drain, settle_seconds=0) == 0
    assert terminated == [(99, 30)]


def test_runner_release_status_records_active_work_for_drain(tmp_path, monkeypatch):
    from backend.runner import Runner

    status = tmp_path / "instance.json"
    drain = tmp_path / "instance.drain"
    hold = tmp_path / "instance.hold"
    monkeypatch.setenv("CHUANGLIAN_RELEASE_STATUS", str(status))
    monkeypatch.setenv("CHUANGLIAN_RELEASE_DRAIN", str(drain))
    monkeypatch.setenv("CHUANGLIAN_RELEASE_HOLD", str(hold))
    monkeypatch.setenv("CHUANGLIAN_RELEASE_PORT", "5197")
    monkeypatch.setenv("CHUANGLIAN_RELEASE_COMMIT", "e" * 40)
    runner = Runner(SimpleNamespace(directory=tmp_path))
    runner.active_tasks["running"] = object()
    runner.write_instance_status(draining=True, held=False)
    value = json.loads(status.read_text(encoding="utf-8"))
    assert value["pid"] == os.getpid() and value["port"] == 5197
    assert value["active"] == 1 and value["draining"] is True
    assert value["commit"] == "e" * 40
    runner.active_tasks.clear()
    runner.write_instance_status(draining=True, held=False)
    assert json.loads(status.read_text(encoding="utf-8"))["active"] == 0
