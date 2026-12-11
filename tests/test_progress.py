import asyncio
import json
from uuid import uuid4

from backend.progress import STAGES, read_stages
from backend.runner import Runner
from backend.store import Store


def make_ticket(store):
    project = store.save_entry("projects", {"name": "进度验证", "enabled": True, "description": ""})
    store.create(str(uuid4()), dict(title="步骤", project=project["name"], suite="smoke",
                                    kind="ui", target="http://example.test", scope="进度"))


def test_scope_and_partial_writes(tmp_path):
    path = tmp_path / "projects/qa-1/workflow_state.json"
    path.parent.mkdir(parents=True)
    path.write_text("{")
    assert not read_stages(tmp_path, "qa-1", None, "smoke")
    doc = dict(project_id="qa-1", status=dict.fromkeys(STAGES, "pending"))
    path.write_text(json.dumps(doc))
    assert len(read_stages(tmp_path, "qa-1", {"mode": "design"}, "smoke")) == 6
    assert [s["name"] for s in read_stages(tmp_path, "qa-1", {"mode": "execute"}, "smoke")] == [
        "执行选定用例"
    ]
    doc["status"]["function_tree"] = {"unexpected": 1}
    path.write_text(json.dumps(doc))
    assert not read_stages(tmp_path, "qa-1", None, "smoke")


def test_short_job_delivers_final_stages_and_retries_are_isolated(tmp_path, monkeypatch):
    store = Store(tmp_path)
    make_ticket(store)
    fake = tmp_path / "stage-worker"
    fake.write_text("""#!/usr/bin/env python3
import sys
from pathlib import Path
sys.stdin.read()
p=Path('projects/qa-1/workflow_state.json')
p.parent.mkdir(parents=True, exist_ok=True)
p.write_text(%r)
""" % json.dumps({"project_id": "qa-1", "status": dict.fromkeys(STAGES, "pending") |
                   {"requirement_review": "done", "function_tree": "blocked"}}))
    fake.chmod(0o700)
    monkeypatch.setenv("CHUANGLIAN_CODEX_BIN", str(fake))
    job, lease = store.claim()
    asyncio.run(Runner(store).execute(job, lease))
    row = store.all()[0]
    entries = [e for e in row["events"] if "workflow" in e]
    assert len(entries) == 1
    assert "需求分析与评审 · 已完成" in entries[0]["text"]
    assert "需求拆解 · 阻塞" in entries[0]["text"]
    assert row["events"].index(entries[0]) < len(row["events"]) - 1
    assert not store.record_progress(job["id"], lease, "stale", None, entries[0]["workflow"]["steps"])
    store.retry(job["id"], str(uuid4()))
    second, lease = store.claim()
    steps = [{"name": "需求分析与评审", "state": "in_progress"}]
    for _ in range(2):
        assert store.record_progress(second["id"], lease, "second", None, steps)
    assert sum(e.get("workflow", {}).get("run") == "second" for e in store.all()[0]["events"]) == 1
