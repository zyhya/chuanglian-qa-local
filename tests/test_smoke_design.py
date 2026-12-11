import json
from pathlib import Path
from uuid import uuid4

import pytest

from backend import casework, smoke_design, workspace_read
from backend.runner import Runner
from coverage_fixture import product_scope, record_preflight, run_with_preflight_pause
from test_casework import fields


@pytest.mark.anyio
@pytest.mark.parametrize("failure", [False, True])
async def test_smoke_before_supplement(platform, failure, monkeypatch):
    _, store = platform

    def list_row(filter_by=None):
        return workspace_read.tickets(store, 1, 10, "", filter_by, False, include_progress=True)["items"][0]

    project = store.save_entry("projects", dict(name="分段设计", enabled=True, description=""))
    tid = store.create(str(uuid4()), fields(project) | product_scope(store, project, "https://fixture.test")
                       | {"designScope": "full"})["id"]
    record_preflight(store, tid)
    fake = store.directory / "smoke-fixture"
    fake.write_text(f"""#!/usr/bin/env python3
import json, sys
from pathlib import Path
sys.path[:0] = [{str(Path.cwd())!r}, {str(Path(__file__).parent)!r}]
from coverage_fixture import write
job = json.loads(Path("submission.json").read_text())
project = 'qa-' + str(job['id'])
root = Path.cwd()
path = root / 'projects' / project / 'cases/test_cases.json'
prompt = sys.stdin.read()
smoke = dict(用例编号="S1", 用例标题="提交并核对", 备注="【冒烟】", 操作步骤=["提交"], 预期结果=["可回查"])
extra = dict(用例编号="R1", 用例标题="校验长度", 备注="", 操作步骤=["输入超长值"], 预期结果=["拒绝"])
with (root.parent.parent / "order").open("a") as log:
    if job.get("designSupplement"):
        assert "qa-approved-cases.json" not in prompt
        assert [c["用例编号"] for c in json.loads(path.read_text())["cases"]] == ["S1"]
        write(root, project, [smoke, extra])
        print("supplement", file=log)
    elif job["phase"] == "review":
        assert "本批只编写" in prompt
        write(root, project, [smoke])
        audit = path.parent.parent / "artifacts/coverage_audit.json"
        content = json.loads(audit.read_text())
        content.pop("units")
        content.pop("baseline")
        audit.write_text(json.dumps(content))
        print("design", file=log)
    elif job.get("smokeExecution"):
        cases = json.loads(Path("selected-cases.json").read_text())
        assert [r["用例编号"] for r in cases] == ["S1"]
        batch = Path("reports") / project / (project + "-smoke")
        doc = json.loads((batch / "execution_result.json").read_text())
        (batch / "evidence.txt").write_text("实际观测")
        doc["cases"].append(dict(case_id="S1", status=("未通过" if {failure!r} and not job.get("continuation") else "已通过"),
                                 actual_result="实际结果", expected_result="可回查", evidence=["evidence.txt"]))
        (batch / "execution_result.json").write_text(json.dumps(doc))
        (batch / "report.html").write_text("<h1>冒烟</h1>")
        (path.parent.parent / "artifacts/test_cases.xlsx").write_bytes(b"fixture")
        print("smoke", file=log)
    else:
        sys.exit(1)
""")
    fake.chmod(0o700)
    runner = Runner(store)
    runner.binary = str(fake)
    await run_with_preflight_pause(runner, store.claim(), monkeypatch)
    original = store.all()[0]
    assert original["status"] == ("failed" if failure else "passed"), original["result"]
    assert original["result"]["counts"]["total"] == 1
    assert original["designSupplementStatus"] == "queued"
    assert len(casework.dossier(store, tid)["cases"]) == 1
    assert "reason" in store.execution_options(tid)["regression"]
    smoke_result = "failed" if failure else "passed"
    queued = list_row("smoke_" + smoke_result)
    assert queued["status"] == "queued"
    assert queued["smokeOutcome"] == smoke_result
    assert queued["designSupplementStatus"] == "queued"
    next_job, lease = store.claim()
    assert next_job["designSupplement"] is True
    running = list_row("running")
    assert running["smokeOutcome"] == smoke_result
    assert running["designSupplementStatus"] == "running"
    assert list_row("smoke_" + smoke_result)["id"] == tid
    await runner.execute(next_job, lease)
    current = store.all()[0]
    assert current["designSupplementStatus"] == "passed", casework.dossier(store, tid)["runs"]
    assert current["result"] == original["result"]
    assert list_row()["designSupplementStatus"] == "passed"
    assert list_row()["smokeOutcome"] == smoke_result
    cases = casework.dossier(store, tid)["cases"]
    assert {c["id"] for c in cases} == {"S1","R1"}
    assert cases[0]["outcome"]["status"] == ("未通过" if failure else "已通过")
    assert not cases[1].get("outcome")
    assert store.execution_options(tid)["regression"]["total"] == 2
    assert (store.directory / "order").read_text().splitlines() == ["design","smoke","supplement"]
    assert not store.claim()
    with store.connect() as db:
        smoke_design.enqueue(db, tid, original["result"], 1)
    assert not store.claim()

    if failure:
        retry = store.execution_options(tid)["smokeRetry"]
        store.retry(tid, str(uuid4()), "retry-smoke", retry["target"])
        await runner.execute(*store.claim())
        retried = store.all()[0]
        assert retried["status"] == "passed", retried["result"]
        assert retried["designSupplementStatus"] == "passed"
        assert len(casework.dossier(store, tid)["cases"]) == 2
        assert (store.directory / "order").read_text().splitlines() == ["design", "smoke", "supplement", "smoke"]
        assert not store.claim()
