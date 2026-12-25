"""Continue a ticket attempt or a case batch under its existing history identity."""
import filecmp
import json
import re
import shutil
import tempfile
from contextlib import closing
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile, is_zipfile

from . import acceptance, blocker_gate, case_activity, casefiles, defects, catalog, preflight, progress, quality, requirement_qa
from .execution_reports import verified_batches
from . import test_data


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS execution_workspaces(
            ticket INTEGER NOT NULL REFERENCES tickets(id), ref TEXT NOT NULL,
            directory TEXT NOT NULL, continuing INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(ticket,ref));
        CREATE TABLE IF NOT EXISTS execution_resumptions(
            ticket INTEGER NOT NULL REFERENCES tickets(id), request_key TEXT NOT NULL,
            target TEXT NOT NULL, PRIMARY KEY(ticket,request_key));
        CREATE TABLE IF NOT EXISTS primary_retained_results(
            ticket INTEGER NOT NULL REFERENCES tickets(id), ref TEXT NOT NULL,
            results TEXT NOT NULL, PRIMARY KEY(ticket,ref));
    """)
    if not any(row[1] == "smoke_run" for row in db.execute("PRAGMA table_info(execution_workspaces)")):
        db.execute("ALTER TABLE execution_workspaces ADD COLUMN smoke_run TEXT NOT NULL DEFAULT ''")
    if not any(row[1] == "mode" for row in db.execute("PRAGMA table_info(execution_resumptions)")):
        db.execute("ALTER TABLE execution_resumptions ADD COLUMN mode TEXT NOT NULL DEFAULT 'continue'")
    if not any(row[1] == "manual_smoke" for row in db.execute("PRAGMA table_info(execution_resumptions)")):
        db.execute("ALTER TABLE execution_resumptions ADD COLUMN manual_smoke TEXT NOT NULL DEFAULT ''")


def preflight_fields(payload):
    names = {env["id"]: env["name"] for env in payload.get("testEnvironments", [])}
    return {
        "projectId": payload["projectId"], "productId": payload["productId"], "agentId": payload["agentId"],
        "environments": [{"id": eid, "name": names.get(eid, f"终端 #{eid}")} for eid in payload["environmentIds"]],
    }


def reviewed_execution(db, tid, ticket, batch):
    primary = quality.primary_ref(db, tid)
    if db.execute("SELECT 1 FROM qa_report_targets WHERE ticket=? AND ref=?", (tid, primary)).fetchone() or retained_primary(db, tid, primary):
        return "本轮提测已经进入业务执行，本次用例评审已结束。", {}
    reason = requirement_qa.execution_block(db, tid)
    if reason:
        return reason, {}
    review = db.execute("SELECT run FROM requirement_reviews WHERE ticket_id=? ORDER BY id DESC LIMIT 1", (tid,)).fetchone()
    if not review or not review["run"] or review["run"] != source_directory(db, tid, f"b{batch}"):
        return "最近一次评审与本批的用例不匹配，请按最新资料重新评审。", {}
    try:
        quality.gate(db, tid)
    except ValueError as exc:
        return str(exc), {}
    handoff = {"reviewBatch": batch, "description": f"沿用本批已评审的用例，继续第 {primary[1:]} 次提测的业务测试。"}
    payload = json.loads(ticket["payload"])
    if payload.get("productId"):
        handoff["preflight"] = preflight_fields(payload)
    return "", handoff


def target_token(db, tid, ref, updated):
    generation = db.execute("SELECT count(*) FROM execution_resumptions WHERE ticket=? AND target LIKE ?",
                            (tid, ref + "@%")).fetchone()[0]
    return f"{ref}@{updated}-{generation}"


def approved_smoke(db, tid, ref):
    row = db.execute("""SELECT manual_smoke FROM execution_resumptions
        WHERE ticket=? AND (target LIKE ? OR target LIKE ?) AND manual_smoke<>'' ORDER BY rowid DESC LIMIT 1""",
        (tid, ref + "@%", "m" + ref[1:] + "@%")).fetchone()
    return row["manual_smoke"] if row else None


def smoke_retry_plan(db, directory, tid, ref, ticket):
    if ticket["status"] not in ("failed", "blocked"):
        return None
    result = json.loads(ticket["result"] or "{}")
    if result.get("suite") == "regression":
        return None
    name = source_directory(db, tid, ref)
    if not re.fullmatch(rf"qa-{tid}-[0-9a-f]{{8}}", name):
        return None
    root = directory / "runs" / name
    project = f"qa-{tid}"
    reports = root / "reports" / project
    if root.is_symlink() or not reports.is_dir() or not reports.resolve().is_relative_to(root.resolve()):
        return None
    try:
        manifests = []
        for batch in reports.iterdir():
            if not batch.is_dir() or batch.is_symlink():
                continue
            manifest = case_activity.document(batch, "execution_manifest.json")
            if manifest.get("run_id") == batch.name and manifest.get("project_id") == project:
                manifests.append(manifest)
        if any(item.get("suite") == "regression" for item in manifests):
            return None
        candidates = [item for item in manifests if item.get("suite") == "smoke"
                      and (not result.get("runId") or item.get("run_id") == result["runId"])]
        if len(candidates) != 1:
            return None
        manifest = candidates[0]
        run_id = manifest["run_id"]
        codes = [case["case_id"] for case in manifest["cases"]]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", run_id) or not codes or len(set(codes)) != len(codes):
            return None
        verified = casefiles.scoped_results(root, manifest, partial=True) or {}
    except (KeyError, TypeError, ValueError, OSError, RecursionError):
        return None
    passed = sum(row["status"] == "已通过" for row in verified.get("rows", []))
    if passed == len(codes):
        return None
    payload = json.loads(ticket["payload"])
    plan = {
        "target": target_token(db, tid, ref, ticket["updated"]), "runId": run_id,
        "kept": passed, "remaining": len(codes) - passed,
        "fullRegression": payload.get("suite") == "regression",
    }
    if payload.get("productId"):
        plan["preflight"] = preflight_fields(payload)
    return plan


def manual_regression_plan(db, directory, tid, primary, ticket, smoke):
    if not smoke or not smoke["fullRegression"]:
        return None
    current = {"id": tid, "status": ticket["status"], "suite": "regression", "resultSuite": "smoke",
               "requirementQa": requirement_qa.list_states(db, [tid]).get(tid)}
    acceptance.list_summaries(db, [current])
    if current["acceptance"]["state"] != "manual":
        return None
    run_id = smoke["runId"]
    root = directory / "runs" / source_directory(db, tid, primary)
    if not any(batch["suite"] == "smoke" and batch["batch"] == run_id for batch in verified_batches(root, f"qa-{tid}", run_id)):
        return None
    return {"target": target_token(db, tid, "m" + primary[1:], ticket["updated"]), "manualRegression": True,
            "description": "本轮冒烟已人工验收通过。继续执行完整回归，保留原冒烟结论。",
            **({"preflight": smoke["preflight"]} if "preflight" in smoke else {})}


def options(db, tid, directory):
    ticket = db.execute("SELECT status,updated,result,dispatchPhase,payload FROM tickets WHERE id=?", (tid,)).fetchone()
    if not ticket:
        raise KeyError(tid)
    _, batch, _ = progress.latest_jobs(db, [tid])[0]
    row = db.execute("SELECT mode,status,updated,selection,outcomes FROM case_runs WHERE id=? AND ticket_id=?", (batch, tid)).fetchone() if batch else ticket
    primary = quality.primary_ref(db, tid)
    ref = f"b{batch}" if batch else primary
    label = f"第 {ref[1:]} 次提测"
    if batch:
        from . import smoke_design
        number = db.execute("SELECT count(*) FROM case_runs WHERE ticket_id=? AND id<=?", (tid, batch)).fetchone()[0]
        label = ("补充用例及评审" if row["mode"] == "design" and smoke_design.staged(json.loads(ticket["payload"]))
                 and db.execute("SELECT request_key LIKE 'smoke-supplement:%' FROM case_runs WHERE id=?", (batch,)).fetchone()[0]
                 else "需求及用例评审" if row["mode"] == "design" else "选定用例执行") + f" · 第 {number} 批"
    active = quality.active(db, tid)
    reason = ""
    handoff = {}
    if active:
        reason = "本单有任务正在排队或执行。"
    elif (batch and row["mode"] == "design" and row["status"] == "passed"
          and ticket["status"] == "blocked" and ticket["dispatchPhase"] == "review"
          and not json.loads(ticket["result"] or "{}").get("counts")):
        reason, handoff = reviewed_execution(db, tid, ticket, batch)
    elif row["status"] in ("passed", "failed"):
        reason = "该批次已有最终结果。"
        if row["status"] == "failed":
            if batch:
                measured = {r["case_id"] for r in json.loads(row["outcomes"]) if r["status"] in ("已通过", "未通过")}
                incomplete = set(json.loads(row["selection"])) - measured
            else:
                counts = json.loads(ticket["result"] or "{}").get("counts", {})
                incomplete = counts.get("blocked") or counts.get("pending")
            if incomplete:
                reason = ""
    smoke = smoke_retry_plan(db, directory, tid, primary, ticket) if not active else None
    payload = json.loads(ticket["payload"])
    if payload.get("sourceTicketId") and not active and not batch and (not reason or smoke):
        from . import regression
        try:
            regression.frozen(db, payload | {"id": tid})
        except ValueError as exc:
            return {"target": target_token(db, tid, ref, row["updated"]), "label": label, "status": row["status"],
                    "canResume": False, "reason": str(exc), "active": False, "smokeRetry": None}
    manual = manual_regression_plan(db, directory, tid, primary, ticket, smoke)
    if manual:
        return {"label": f"第 {primary[1:]} 次提测", "status": ticket["status"], "canResume": True,
                "reason": "", "active": False, "smokeRetry": smoke, **manual}
    if (not active and not batch and ticket["status"] in ("failed", "blocked")
            and json.loads(ticket["result"] or "{}").get("suite") != "regression" and approved_smoke(db, tid, primary)):
        reason = ""
        handoff = {"description": "本轮冒烟已人工验收通过。接着执行完整回归。", "manualRegression": True}
        payload = json.loads(ticket["payload"])
        if payload.get("productId"):
            handoff["preflight"] = preflight_fields(payload)
    payload = json.loads(ticket["payload"])
    if payload.get("sourceTicketId") and not batch:
        handoff["preflight"] = preflight_fields(payload)
        if not reason and not handoff.get("manualRegression"):
            handoff["description"] = "保留已核实的回归结果，只执行剩余用例。"
    target_ref = "m" + primary[1:] if handoff.get("manualRegression") else ref
    result = {"target": target_token(db, tid, target_ref, row["updated"]), "label": label, "status": row["status"],
              "canResume": not reason, "reason": reason, "active": active, "smokeRetry": smoke, **handoff}
    if (result["canResume"] and not result.get("preflight") and batch
            and row["mode"] == "execute" and quality.requires_review(db, tid)):
        payload = json.loads(ticket["payload"])
        if payload.get("productId"):
            result["preflight"] = preflight_fields(payload)
    return result


def source_directory(db, tid, ref):
    stored = db.execute("SELECT directory FROM execution_workspaces WHERE ticket=? AND ref=?", (tid, ref)).fetchone()
    if stored and stored[0]:
        return stored[0]
    # Older installations recorded run directories in the workflow timeline.
    events = json.loads(db.execute("SELECT events FROM tickets WHERE id=?", (tid,)).fetchone()[0])
    batch = int(ref[1:]) if ref.startswith("b") else 0
    for entry in reversed(events):
        if not batch and re.fullmatch(r"第 \d+ 次提测已重新排队", entry["text"]):
            break
        workflow = entry.get("workflow", {})
        if workflow.get("batch") == batch and workflow.get("run"):
            return workflow["run"]
    return ""


def enqueue(db, directory, tid, request_key, target, stamp, *, mode="continue", actor="系统"):
    prior = db.execute("SELECT target,mode FROM execution_resumptions WHERE ticket=? AND request_key=?", (tid, request_key)).fetchone()
    if prior:
        if tuple(prior) != (target, mode):
            raise ValueError("请求已用于其他批次，请重新选择。")
        return
    if db.execute("SELECT 1 FROM ticket_retries WHERE ticket_id=? AND request_key=?", (tid, request_key)).fetchone():
        raise ValueError("请求已用于开启新批次。")
    choice = options(db, tid, directory)
    smoke = choice["smokeRetry"] if mode == "retry-smoke" else None
    if mode == "retry-smoke" and not smoke:
        raise ValueError("当前整单没有可重跑的冒烟结果，请刷新批次。")
    if smoke:
        choice = {**smoke, "canResume": True}
    if choice["target"] != target:
        raise ValueError("最近批次已经变化，请重新打开手动执行。")
    if not choice["canResume"]:
        raise ValueError(choice["reason"])
    catalog.check_ticket_model(db, tid)
    ref = target.split("@")[0]
    if choice.get("manualRegression"):
        ref = "t" + ref[1:]
    run = source_directory(db, tid, ref)
    text = f"第 {ref[1:]} 次提测继续执行"
    details = {}
    manual_smoke = ""
    if check := choice.get("preflight"):
        preflight.require(db, check["projectId"], check["productId"], [e["id"] for e in check["environments"]], check["agentId"])
    if choice.get("manualRegression"):
        if reason := requirement_qa.execution_block(db, tid):
            raise ValueError(reason)
        manual_smoke = choice["smokeRetry"]["runId"] if choice["smokeRetry"] else approved_smoke(db, tid, ref)
        text = f"第 {ref[1:]} 次提测 · 冒烟人工验收通过，继续完整回归"
        details = {"manualSmokeRun": manual_smoke, "actor": actor}
        db.execute("""UPDATE tickets SET status='queued',dispatchPhase='execute',dispatchCheckpoint=?,
                   dispatchReady=?,updated=?,lease=NULL,heartbeat=NULL WHERE id=?""", (run, stamp, stamp, tid))
    elif smoke:
        if reason := requirement_qa.execution_block(db, tid):
            raise ValueError(reason)
        text = f"第 {ref[1:]} 次提测 · 重跑未通过的冒烟用例"
        db.execute("""UPDATE tickets SET status='queued',dispatchPhase='execute',dispatchCheckpoint=?,
                   dispatchReady=?,updated=?,lease=NULL,heartbeat=NULL WHERE id=?""", (run, stamp, stamp, tid))
    elif choice.get("reviewBatch"):
        primary = quality.primary_ref(db, tid)
        text = f"第 {primary[1:]} 次提测继续执行 · 接续评审批次 #{choice['reviewBatch']}"
        details = {"reviewBatch": choice["reviewBatch"], "reviewCheckpoint": run}
        db.execute("""UPDATE tickets SET status='queued',dispatchPhase='execute',dispatchCheckpoint=?,
                   dispatchReady=?,updated=?,result=NULL,lease=NULL,heartbeat=NULL WHERE id=?""", (run, stamp, stamp, tid))
    elif ref.startswith("b"):
        batch = db.execute("SELECT * FROM case_runs WHERE id=? AND ticket_id=?", (int(ref[1:]), tid)).fetchone()
        if batch["mode"] == "execute":
            reason = requirement_qa.execution_block(db, tid)
            if reason:
                raise ValueError(reason)
            group = db.execute("SELECT target FROM qa_targets WHERE run=?", (batch["id"],)).fetchone()
            if not group:
                quality.gate(db, tid, json.loads(batch["definitions"]))
            if quality.requires_review(db, tid):
                payload = json.loads(quality.ticket_row(db, tid)["payload"])
                if group:
                    payload.update(json.loads(group["target"]))
                proof = preflight.require(db, payload["projectId"], payload["productId"], payload["environmentIds"], payload["agentId"])
                db.execute("INSERT OR REPLACE INTO qa_run_preflight VALUES(?,?)", (batch["id"], proof))
        retest = db.execute("""SELECT i.*,r.id AS rid FROM qa_targets g JOIN qa_retests r ON g.retest=r.id
            JOIN qa_issues i ON i.id=r.issue WHERE g.run=?""", (batch["id"],)).fetchone()
        if retest:
            latest = db.execute("SELECT MAX(id) FROM qa_retests WHERE issue=?", (retest["id"],)).fetchone()[0]
            if retest["rid"] != latest or retest["state"] != "ready":
                raise ValueError("请在缺陷列表中按当前状态处理并发起复测")
            defects.transition(db, retest, actor, "resume", "retest", f"继续复测 #{latest}")
        text = ("用例设计" if batch["mode"] == "design" else "选定用例") + f" #{batch['id']} · 继续本批次"
        retained = [
            row for row in json.loads(batch["outcomes"] or "[]")
            if isinstance(row, dict) and row.get("status") in ("已通过", "未通过")
        ]
        db.execute(
            "UPDATE case_runs SET status='queued',lease=NULL,heartbeat=NULL,updated=?,note=?,outcomes=? WHERE id=?",
            (stamp, text, json.dumps(retained, ensure_ascii=False, separators=(",", ":")), batch["id"]),
        )
    else:
        db.execute("""UPDATE tickets SET status='queued',updated=?,lease=NULL,heartbeat=NULL,
                    dispatchReady=? WHERE id=?""", (stamp, stamp, tid))
    db.execute("UPDATE tickets SET events=json_insert(events,'$[#]',json(?)) WHERE id=?",
               (json.dumps({"at": stamp, "text": text, **details}, ensure_ascii=False), tid))
    if not choice.get("reviewBatch"):
        db.execute("INSERT OR REPLACE INTO execution_workspaces(ticket,ref,directory,continuing,smoke_run) VALUES(?,?,?,1,?)",
                   (tid, ref, run, smoke["runId"] if smoke else ""))
    db.execute("INSERT INTO execution_resumptions(ticket,request_key,target,mode,manual_smoke) VALUES(?,?,?,?,?)",
               (tid, request_key, target, mode, manual_smoke))


def retained_primary(db, tid, ref):
    record = db.execute("SELECT results FROM primary_retained_results WHERE ticket=? AND ref=?", (tid, ref)).fetchone()
    return json.loads(record[0]) if record else []


def save_primary(db, tid, rows):
    if not rows:
        return
    ref = quality.primary_ref(db, tid)
    measured = {(r.get("phase"), r["case_id"]): r for r in retained_primary(db, tid, ref)}
    measured.update({(r.get("phase"), r["case_id"]): r for r in rows if r["status"] in ("已通过", "未通过")})
    db.execute("INSERT OR REPLACE INTO primary_retained_results VALUES(?,?,?)",
               (tid, ref, json.dumps(list(measured.values()), ensure_ascii=False)))


def claimed(db, job):
    task = job.get("caseTask")
    ref = "b" + str(task["id"]) if task else quality.primary_ref(db, job["id"])
    row = db.execute("SELECT directory,smoke_run FROM execution_workspaces WHERE ticket=? AND ref=? AND continuing=1",
                     (job["id"], ref)).fetchone()
    if row:
        saved = (json.loads(db.execute("SELECT outcomes FROM case_runs WHERE id=?", (task["id"],)).fetchone()[0])
                 if task else retained_primary(db, job["id"], ref))
        job["continuation"] = {"ref": ref, "directory": row[0], "outcomes": [r for r in saved if r["status"] in ("已通过", "未通过")]}
        if row["smoke_run"]:
            job["continuation"]["smokeRun"] = row["smoke_run"]
        elif not task and (approval := approved_smoke(db, job["id"], ref)):
            job["continuation"]["manualSmoke"] = approval
    elif not task and job.get("businessReady") and job.get("reviewCheckpoint"):
        for event in reversed(job["events"]):
            if event.get("reviewBatch") and event.get("reviewCheckpoint") == job["reviewCheckpoint"]:
                job["reviewedBatch"] = event["reviewBatch"]
                return


def remember(store, tid, task, lease, directory):
    with closing(store.connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        if task:
            owner = db.execute("SELECT 1 FROM case_runs WHERE ticket_id=? AND id=? AND lease=?", (tid, task["id"], lease)).fetchone()
            ref = f"b{task['id']}"
        else:
            owner = db.execute("SELECT 1 FROM tickets WHERE id=? AND lease=?", (tid, lease)).fetchone()
            ref = quality.primary_ref(db, tid)
        if not owner:
            raise ValueError("本次执行已结束。")
        db.execute("""INSERT INTO execution_workspaces(ticket,ref,directory,continuing) VALUES(?,?,?,0)
                      ON CONFLICT(ticket,ref) DO UPDATE SET directory=excluded.directory""", (tid, ref, directory))
        db.commit()


def previous_workspace(root, job):
    request = job.get("continuation")
    if not request:
        return None
    name = request["directory"]
    if not name:
        # A legacy worker could be stopped before its first workflow event.
        # Its submission snapshot still identifies the batch, including the primary attempt.
        candidates = []
        for path in root.parent.glob(f"qa-{job['id']}-????????"):
            if path == root or path.is_symlink() or not re.fullmatch(rf"qa-{job['id']}-[0-9a-f]{{8}}", path.name):
                continue
            try:
                snapshot = casefiles.read_doc(path, path / "submission.json")
                if not isinstance(snapshot, dict) or snapshot.get("id") != job["id"]:
                    continue
                if task := snapshot.get("caseTask"):
                    ref = f"b{task.get('id')}"
                else:
                    ref = "t1"
                    for entry in reversed(snapshot.get("events", [])):
                        match = re.fullmatch(r"第 (\d+) 次提测已重新排队", entry.get("text", ""))
                        if match:
                            ref = "t" + match[1]
                            break
                if ref == request["ref"]:
                    candidates.append(((path / "submission.json").stat().st_mtime_ns, path.name))
            except (OSError, ValueError, TypeError):
                continue
        if not candidates:
            return None
        name = max(candidates)[1]
    if not re.fullmatch(rf"qa-{job['id']}-[0-9a-f]{{8}}", name):
        raise ValueError("最近批次的工作目录无效。")
    previous = root.parent / name
    if previous.is_symlink() or not previous.is_dir():
        raise ValueError("最近批次的工作目录已缺失，请开启新批次。")
    submission = casefiles.read_doc(previous, previous / "submission.json") or {}
    if submission.get("id") != job["id"] or (submission.get("caseTask") or {}).get("id") != (job.get("caseTask") or {}).get("id"):
        raise ValueError("最近批次的工作目录与提测单不匹配。")
    return previous


def copy_outputs(previous, root, paths):
    """Copy ordinary work products only. Each invocation gets fresh inputs, tools and credentials."""
    for name in paths:
        source = previous / name
        if source.is_symlink() or not source.resolve().is_relative_to(previous.resolve()):
            continue
        target = root / name
        if source.is_dir():
            target.parent.mkdir(parents=True, exist_ok=True)
            def excluded(folder, names):
                return [n for n in names if n.startswith(".") or n == "__pycache__"
                        or (Path(folder) / n).is_symlink()
                        or not ((Path(folder) / n).is_file() or (Path(folder) / n).is_dir())]
            shutil.copytree(source, target, dirs_exist_ok=True, ignore=excluded)
        elif source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


def restore_reports(previous, root, project, suite, selection, saved, *, smoke_retry=None, manual_smoke=None, job=None):
    reports = Path("reports") / project
    if not (previous / reports).is_dir():
        if saved:
            raise ValueError("原批次的执行证据目录已缺失。")
        return {}
    preserved = {}
    # Pre-execution data blockers belonged to the retired preparation stage.
    # They are not product results and must not suppress direct execution.
    saved = [row for row in saved if not row.get("data_blocked")]
    if smoke_retry:
        saved = [row for row in saved if row.get("phase") == smoke_retry and row["status"] == "已通过"]
    if manual_smoke:
        if not verified_batches(previous, project, manual_smoke):
            raise requirement_qa.ExecutionBlocked("人工验收的原冒烟报告已缺失，请核对原批次。")
        copy_outputs(previous, root, [reports / manual_smoke])
        saved = [row for row in saved if row.get("phase") != manual_smoke]
    for folder in sorted((previous / reports).iterdir()):
        if folder.is_symlink() or not folder.is_dir() or folder.name == manual_smoke or (smoke_retry and folder.name != smoke_retry):
            continue
        try:
            manifest = casefiles.read_doc(previous, folder / "execution_manifest.json")
        except (ValueError, OSError):
            continue
        if not isinstance(manifest, dict) or not isinstance(manifest.get("cases"), list):
            continue
        if not all(isinstance(r, dict) and isinstance(r.get("case_id"),str) for r in manifest["cases"]):
            continue
        if manifest.get("project_id") != project or manifest.get("run_id") != folder.name:
            continue
        if selection:
            if (folder.name != selection["run_id"] or manifest.get("suite") != "selected"
                    or [(r["case_id"],r.get("executor")) for r in manifest["cases"]]
                    != [(r["case_id"],r["executor"]) for r in selection["cases"]]):
                continue
        elif manifest.get("suite") not in ({"smoke"} if suite == "smoke" or smoke_retry else {"smoke", "regression"}):
            continue
        copy_outputs(previous, root, [reports / folder.name])
        copy = root / reports / folder.name
        # A stop can interrupt an in-place JSON write after the last database sync.
        try:
            result = casefiles.read_doc(previous, folder / "execution_result.json") or {}
        except (ValueError, OSError):
            result = {}
        retained = {r["case_id"]:r for r in saved if selection or r.get("phase") == folder.name}
        candidates = {}
        if isinstance(result, dict) and result.get("run_id") == folder.name and result.get("project_id") == project:
            rows = result.get("cases")
            if isinstance(rows, list):
                candidates = {
                    r["case_id"]: r for r in rows
                    if isinstance(r, dict) and isinstance(r.get("case_id"), str)
                    and not r.get("data_blocked")
                }
        candidates.update(retained)
        write_results(copy, project, folder.name, list(candidates.values()), result)
        result = casefiles.scoped_results(root, manifest, partial=True) or {}
        keep = ("已通过",) if smoke_retry else ("已通过", "未通过", "阻塞")
        completed = [r for r in result.get("rows", []) if r["status"] in keep]
        if job is not None and blocker_gate.preparers(job):
            attempts = blocker_gate.load_attempts(copy)
            requeue = {
                row["case_id"] for row in completed
                if row.get("status") == "阻塞" and row["case_id"] not in retained
                and row["case_id"] not in attempts
                and blocker_gate.kind(row.get("reason")) == "creatable"
            }
            if requeue:
                completed = [row for row in completed if row["case_id"] not in requeue]
        finished = {r["case_id"] for r in completed}
        if not retained.keys() <= finished:
            raise ValueError("已回传用例的证据缺失，请核对原批次后开启新批次。")
        remaining = [r["case_id"] for r in manifest["cases"] if r["case_id"] not in finished]
        preserved[folder.name] = {"completed": completed, "remaining": remaining}
        if not smoke_retry or any(row.get("approved_script") for row in manifest["cases"]):
            states = case_activity.observe_batch(previous, manifest)
            uncertain = [code for code in remaining if states.get(code, {}).get("status") in
                         (case_activity.STARTED, case_activity.EVIDENCE)]
            if uncertain:
                preserved[folder.name]["verifyBeforeRetry"] = uncertain
        write_results(copy, project, folder.name, completed, result)
        scope = test_data.read_json(root, test_data.CONTEXT)
        registered = test_data.read_json(copy, test_data.REGISTER)
        if scope and test_data.matching(registered, project, copy.name, scope):
            rows = [r for r in registered["bindings"] if isinstance(r, dict)]
            test_data.write_json(copy / "previous_test_data_register.json", registered | {
                "bindings": [r for r in rows if r.get("case_id") in remaining],
            })
            # Keep verified bindings for pending cases in the working register so a
            # continuation can resume execution without preparing their data again.
            test_data.write_json(copy / test_data.REGISTER, registered)
        if smoke_retry:
            for item in ("case_progress.json", "report.html", "summary.json", "case_reconciliation.json", "evidence.zip"):
                (copy / item).unlink(missing_ok=True)
    if not {r["case_id"] for r in saved} <= {r["case_id"] for phase in preserved.values() for r in phase["completed"]}:
        raise ValueError("原批次已有实测结果，但对应的执行清单已缺失。")
    return preserved


def write_results(folder, project, name, rows, document):
    path = folder / "execution_result.json"
    value = dict(document) if isinstance(document, dict) else {}
    value.update(project_id=project, run_id=name, cases=rows)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=folder, delete=False) as tmp:
        json.dump(value, tmp, ensure_ascii=False, indent=2)
    Path(tmp.name).replace(path)


def prepare_smoke_retry(root, project, run_id, suite):
    batch = root / "reports" / project / run_id
    path = batch / "execution_manifest.json"
    manifest = case_activity.document(batch, path.name)
    if manifest.get("run_id") != run_id or manifest.get("suite") != "smoke":
        raise requirement_qa.ExecutionBlocked("原冒烟执行清单已缺失，请开启新批次。")
    if suite == "regression":
        child = manifest.get("regression_run_id", "")
        if not isinstance(child, str) or child == run_id or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", child):
            manifest["regression_run_id"] = run_id + "-regression"
    else:
        manifest.pop("regression_run_id", None)
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return batch, manifest


def verify_smoke_retry(root, batch, manifest):
    if case_activity.document(batch, "execution_manifest.json") != manifest:
        raise requirement_qa.ExecutionBlocked("冒烟重跑时执行清单发生变更，请核对原批次。")
    result = casefiles.scoped_results(root, manifest)
    if result is None:
        raise requirement_qa.ExecutionBlocked("冒烟重跑结果尚未完整对账，请核对本批证据。")
    return {row["case_id"]: row for row in result["rows"]}


def keep_evidence(original, folder, rows):
    copies = {}
    for row in rows:
        for i, relative in enumerate(row.get("evidence", [])):
            source = casefiles.local_file(original, original / relative)
            current = casefiles.local_file(folder, folder / relative)
            if source is None:
                raise ValueError("原批次的用例证据已缺失。")
            if current and filecmp.cmp(source, current, shallow=False):
                continue
            if relative not in copies:
                with tempfile.NamedTemporaryFile(dir=folder, prefix="retained-", suffix=source.suffix, delete=False) as out:
                    with source.open("rb") as contents:
                        shutil.copyfileobj(contents, out)
                copies[relative] = Path(out.name).name
            row["evidence"][i] = copies[relative]
        for binding in row.get("data_bindings", []):
            binding["evidence"] = [copies.get(path, path) for path in binding.get("evidence", [])]
    archive = casefiles.local_file(folder, folder / "evidence.zip")
    if copies and archive and is_zipfile(archive):
        with ZipFile(archive, "a") as bundle:
            for name in copies.values():
                bundle.write(folder / name, name)


def carry_data_bindings(root, project, original, folder, rows):
    bindings = [binding for row in rows for binding in row.get("data_bindings", [])]
    if not bindings:
        return
    scope = test_data.read_json(root, test_data.CONTEXT)
    before = test_data.read_json(original, test_data.REGISTER)
    current = test_data.read_json(folder, test_data.REGISTER)
    if not scope or not test_data.matching(before, project, original.name, scope):
        raise ValueError("已核实的原批次数据登记缺失或目标环境已变更。")
    if not test_data.matching(current, project, folder.name, scope):
        current = test_data.register(project, folder.name, scope)
    codes = {b["case_id"] for b in bindings}
    other = [b for b in current["bindings"] if isinstance(b, dict) and b.get("case_id") not in codes]
    previous_plans = {k: v for k, v in before.get("legacy_plans", {}).items() if k in codes}
    test_data.write_json(folder / test_data.REGISTER, current | {
        "bindings": other + bindings, "legacy_plans": current.get("legacy_plans", {}) | previous_plans,
    })


def reconcile(previous, root, project, checkpoints):
    for name, data in checkpoints.items():
        saved = {r["case_id"]: r for r in data["completed"]}
        if not saved:
            continue
        relative = Path("reports") / project / name
        folder = root / relative
        if folder.resolve() != root.resolve() / relative:
            raise ValueError("原批次报告目录发生变化。")
        current = casefiles.read_doc(root, folder / "execution_result.json") or {}
        if current.get("project_id") != project or current.get("run_id") != name:
            raise ValueError("续跑结果与原批次不匹配。")
        rows = list(saved.values()) + [r for r in current.get("cases", []) if r.get("case_id") not in saved]
        # Fresh pytest output can replace junit.xml. Retain the original verified pytest nodes.
        nodes = {r["pytest_nodeid"] for r in saved.values() if r.get("pytest_nodeid")}
        if nodes:
            merge_junit(previous / relative, folder, nodes)
        keep_evidence(previous / relative, folder, saved.values())
        carry_data_bindings(root, project, previous / relative, folder, saved.values())
        write_results(folder, project, name, rows, current)
        manifest = casefiles.read_doc(root, folder / "execution_manifest.json") or {}
        checked = casefiles.scoped_results(root, manifest, partial=True) or {}
        if not saved.keys() <= {r["case_id"] for r in checked.get("rows", [])}:
            raise ValueError("续跑结果缺少原批次已核实的证据。")


def merge_junit(original, folder, nodes):
    old = casefiles.local_file(original, original / "junit.xml")
    new = casefiles.local_file(folder, folder / "junit.xml")
    if not old or not new or max(old.stat().st_size, new.stat().st_size) > 32 * 1024 * 1024:
        raise ValueError("续跑缺少原始 pytest 结果。")
    if filecmp.cmp(old, new, shallow=False):
        return
    def key(case):
        return case.get("classname", ""), case.get("name", "")
    wanted = {(n.split("::")[0].removesuffix(".py").replace("/", ".") +
               "".join("." + s for s in n.split("::")[1:-1]), n.split("::")[-1]) for n in nodes}
    try:
        archived = {key(c): c for c in ElementTree.parse(old).iter("testcase")
                    if any(key(c)[1] in (name, name + "[chromium]") and ("." + module).endswith("." + key(c)[0])
                           for module, name in wanted)}
        tree = ElementTree.parse(new)
        cases = [c for c in tree.iter("testcase") if key(c) not in archived]
        cases.extend(archived.values())
        merged = ElementTree.Element("testsuites")
        suite = ElementTree.SubElement(merged, "testsuite", name="pytest", tests=str(len(cases)))
        for field, tag in (("errors","error"), ("failures","failure"), ("skipped","skipped")):
            suite.set(field, str(sum(c.find(tag) is not None for c in cases)))
        suite.extend(cases)
        ElementTree.ElementTree(merged).write(new, encoding="utf-8", xml_declaration=True)
    except ElementTree.ParseError as exc:
        raise ValueError("续跑的 pytest 结果格式无效。") from exc
