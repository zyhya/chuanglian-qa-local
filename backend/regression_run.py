"""Run a locked case set. The platform releases the second stage only after checking smoke evidence."""
import copy
import hashlib
import json
import os
import shutil
import tempfile
from itertools import groupby
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from . import blocker_gate, case_scripts, casefiles, execution_reports, execution_resume, regression, skill_reports, stage_config
from .requirement_qa import ExecutionBlocked


def prompt(job, skill, login, page_tool):
    purpose = "本单只执行首轮已评审的冒烟批次。剩余用例由平台在冒烟结束后另行安排补充。"
    if job.get("sourceTicketId"):
        purpose = "本单为已有用例回归，已完成评审。终端映射见 regression.terminalMap。"
    elif job.get("platformStages") and not job.get("smokeExecution"):
        purpose = "本单沿用两轮评审确认的用例，按平台安排逐阶段执行。"
    text = f"""{skill}
{purpose}直接执行平台指定的用例，禁止重新解析需求、访问原型、设计或改写用例及其业务预期。
读取 submission.json 的 testEnvironments 和 testAccounts。仅按映射使用本次目标，忽略用例中的历史入口和旧账号。允许适配定位及脚本。严格遵守前置、清理和同一业务记录独立回查要求。条件不符或缺少指定数据库时记录阻塞。
{login} 仅在账号绑定的同源入口使用凭据，设备使用 qa_runtime.test_device_login(environment_id, account=索引)。跨端关联相同业务 ID。
页面按清单使用{page_tool}，Playwright 使用独立无头浏览器和 tests/ui/ 的 pytest 节点。接口通过 ./qa-pytest 和 qa_runtime.api_request 调用。只读查库使用 qa_runtime.lookup。严禁在日志、代码、证据或交付文件中输出凭据。
按 selected-cases.json 逐条执行，只执行其中的编号，不得自行启动其他阶段。每条开始时更新批次目录 case_progress.json 的 project_id、run_id、started 数组。逐条原子更新 execution_result.json，含 project_id、run_id、cases 数组，保留原有行。每条含 case_id、status（已通过、未通过、阻塞、待执行），实测需 actual_result、expected_result 和 evidence（相对批次目录的证据文件路径数组），未执行写 reason。pytest 和 Playwright 必须提供 pytest_nodeid 和本批 junit.xml。页面通过留脱敏观察记录，失败或阻塞留关键截图；接口留脱敏请求、响应和回查证据。
缺陷写入 projects/qa-{job['id']}/artifacts/defects.json 的 bugs 和 defects.xlsx，保留本轮先前缺陷。复现步骤写明入口、角色、输入、操作、数据定位与核验。更新项目 artifacts/test_cases.xlsx。只回传结果和证据，报告由平台在整个阶段对账完成后生成。不要生成或刷新 report.html、调用 finalize-execution，或改写执行清单、原已核实证据。"""
    if job["kind"] == "stress":
        text += f" 仅按已确认的压测目标和参数 {job['stress']}，每场景在 pytest 调用一次 qa_runtime.stress_test(run_id, case_id, method, path, ...)，按验收标准断言并保存返回的指标 JSON 到 evidence。"
    text += "\n" + blocker_gate.EXECUTION_RULE
    if job["execution"].get("instructions"):
        text += "\n本次范围内的补充关注点：" + job["execution"]["instructions"]
    return text


def write(folder, name, value):
    path = folder / name
    if path.is_symlink() or not path.resolve().is_relative_to(folder.resolve()):
        raise ExecutionBlocked("批次文件路径无效")
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def locked_files(folder, rows):
    files = {}
    for row in rows:
        for rel in row.get("evidence", []):
            if not isinstance(rel, str) or "\\" in rel or rel == "evidence.zip":
                raise ExecutionBlocked("既有证据路径无效")
            path = casefiles.local_file(folder, folder / rel)
            if not path or path != folder.resolve() / rel or ".." in Path(rel).parts or Path(rel).is_absolute():
                raise ExecutionBlocked("既有证据路径无效")
            files[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files


def carry_smoke(old, new, rows):
    """Give the final report its own evidence and verified measurements, never reissue a request."""
    copied = copy.deepcopy(rows)
    for row in copied:
        names = {}
        for i, rel in enumerate(row.get("evidence", [])):
            path = casefiles.local_file(old, old / rel)
            if not path or ".." in Path(rel).parts or Path(rel).is_absolute():
                raise ExecutionBlocked("冒烟证据缺失")
            name = "smoke-" + hashlib.sha256(rel.encode()).hexdigest()[:20] + path.suffix
            if rel.startswith("stress-") and rel.endswith(".json"):
                name = "stress-" + name
                doc = casefiles.read_doc(old, path)
                write(new, name, dict(doc, sourceRunId=old.name, run_id=new.name, evidence=name))
            else:
                if (new / name).is_symlink():
                    raise ExecutionBlocked("冒烟证据路径无效")
                shutil.copyfile(path, new / name)
            row["evidence"][i] = name
            names[rel] = name
        for binding in row.get("data_bindings", []):
            binding["evidence"] = [names.get(path, path) for path in binding["evidence"]]
    if casefiles.local_file(old, old / "junit.xml"):
        if (new / "junit.xml").is_symlink():
            raise ExecutionBlocked("报告路径无效")
        shutil.copyfile(old / "junit.xml", new / "junit.xml")
    return copied


def record_results(batch, plan, rows):
    counts = execution_reports.tally(len(plan["cases"]), rows)
    base = {k: plan[k] for k in ("project_id", "run_id", "suite")}
    write(batch, "summary.json", base | {"counts": counts})
    write(batch, "case_reconciliation.json", base | {"counts": counts, "cases": rows})
    return counts


def publish_report(root, batch, plan, counts, rows, cases, title):
    if (batch / "evidence.zip").is_symlink() or (batch / "report.html").is_symlink():
        raise ExecutionBlocked("报告或证据归档路径无效")
    if not casefiles.local_file(batch, batch / "evidence.zip"):
        with ZipFile(batch / "evidence.zip", "w", ZIP_DEFLATED) as bundle:
            for path in locked_files(batch, rows):
                bundle.write(batch / path, path)
    if casefiles.local_file(batch, batch / "report.html"):
        return
    project = plan["project_id"]
    scope = execution_reports.SUITE_LABELS[plan["suite"]]
    status = "failed" if counts["failed"] else "passed"
    report = execution_reports.BatchReport("stage", scope, status, batch.stat().st_mtime_ns // 1_000_000,
        execution_reports.count_note(counts), counts, plan["run_id"],
        {"json": batch / "case_reconciliation.json", "zip": batch / "evidence.zip"}, batch)
    definitions = {c["用例编号"]: c for c in cases}
    measured = [{"code": row["case_id"], "definition": definitions.get(row["case_id"]), "outcome": row} for row in rows]
    defects = casefiles.native_rows(root, root / "projects" / project / "artifacts" / "defects.json", "bugs", project)
    html = skill_reports.render(f"{title} · {scope}测试报告", project, report, measured, defects=defects)
    (batch / "report.html").write_text(html, encoding="utf-8")


async def attempt_creation(root, batch, plan, definitions_by_code, rows, frozen, invoke, check,
                           instructions, *, job, log_label):
    """Force one bounded preparation-and-retry turn for creatable blockers."""
    if not blocker_gate.preparers(job):
        return False
    attempted = blocker_gate.load_attempts(batch)
    blocked = {}
    for row in rows:
        code = row.get("case_id")
        if (not isinstance(code, str) or code in attempted or code not in definitions_by_code
                or row.get("status") != "阻塞"
                or blocker_gate.kind(row.get("reason")) != "creatable"):
            continue
        blocked[code] = row
    if not blocked:
        return False
    codes = [code for code in definitions_by_code if code in blocked]
    blocker_gate.record_attempts(batch, plan, codes, {
        "log_prefix": log_label,
        "reasons": {code: str(blocked[code].get("reason") or "")[:1000] for code in codes},
    })
    write(root, "selected-cases.json", [definitions_by_code[code] for code in codes])
    evidence = locked_files(batch, frozen.values())
    prompt_text = instructions + "\n\n" + blocker_gate.attempt_prompt(job, blocked, codes)
    await invoke(prompt_text, log_prefix=log_label)
    check()
    if (casefiles.read_doc(root, batch / "execution_manifest.json") != plan
            or locked_files(batch, frozen.values()) != evidence):
        raise ExecutionBlocked("阻塞数据准备尝试更改了执行清单或已核实的证据，请核对后继续。")
    return True


async def execute_groups(root, batch, plan, todo, kept, instructions, invoke, check, group_size, *, job=None):
    """Keep a verified prefix and merge pytest output before releasing more work."""
    run = plan["run_id"]
    size = group_size or len(todo)
    frozen = {row["case_id"]: row for row in kept}
    definitions_by_code = {str(row["用例编号"]): row for row in todo}
    for offset in range(0, len(todo), size):
        check()
        group = todo[offset:offset + size]
        write(root, "selected-cases.json", group)
        expected = {row["用例编号"] for row in group}
        evidence = locked_files(batch, frozen.values())
        nodes = {r["pytest_nodeid"] for r in frozen.values() if r.get("pytest_nodeid")}
        prompt_text = instructions if not offset else f"继续同一阶段 {run}，重新读取 selected-cases.json，沿用前一组操作与证据规范。"
        prompt_text += f" 本组仅执行清单中的 {len(group)} 条，保留之前的结论，逐条更新结果。"
        with tempfile.TemporaryDirectory() as archive:
            junit = casefiles.local_file(batch, batch / "junit.xml")
            if nodes and junit:
                shutil.copyfile(junit, Path(archive) / "junit.xml")
            try:
                await invoke(prompt_text, log_prefix=run if not offset else f"{run}-{offset}")
            finally:
                if nodes and junit and casefiles.local_file(batch, batch / "junit.xml"):
                    execution_resume.merge_junit(Path(archive), batch, nodes)
        check()
        if casefiles.read_doc(root, batch / "execution_manifest.json") != plan or locked_files(batch, frozen.values()) != evidence:
            raise ExecutionBlocked("分组执行更改了原清单或既有证据。")
        document = casefiles.read_doc(root, batch / "execution_result.json") or {}
        measured = casefiles.scoped_results(root, plan, partial=True, verify_data=False) or {}
        actual = {row["case_id"]: row for row in measured.get("rows", [])}
        if (actual.keys() != frozen.keys() | expected or len(document.get("cases", [])) != len(actual)
                or any(actual.get(k) != v for k, v in frozen.items())):
            raise ExecutionBlocked("本组用例缺少有效结果、超出范围或已核验结果被修改，请核对后继续。")
        blocked_rows = [actual[code] for code in expected if actual[code].get("status") == "阻塞"]
        if blocked_rows and job is not None:
            protected = dict(frozen)
            protected.update({code: actual[code] for code in expected if actual[code].get("status") != "阻塞"})
            attempted = await attempt_creation(
                root, batch, plan, definitions_by_code, blocked_rows, protected, invoke, check,
                instructions, job=job, log_label=f"{run}-data-attempt-{offset // size + 1}",
            )
            if attempted:
                measured = casefiles.scoped_results(root, plan, partial=True, verify_data=False) or {}
                after = {row["case_id"]: row for row in measured.get("rows", [])}
                if any(code in after and after[code] != row for code, row in protected.items()):
                    raise ExecutionBlocked("阻塞数据准备尝试修改了已核实的执行结论。")
                for code in expected:
                    if code in after:
                        actual[code] = after[code]
        frozen = actual
        execution_resume.write_results(batch, plan["project_id"], run, list(actual.values()), {})


async def execute_until_complete(root, batch, plan, definitions, instructions, invoke, check, on_pending=None, *, job=None):
    """Continue a selected batch when a model exits normally with cases still pending."""
    run = plan["run_id"]
    try:
        maximum = max(1, min(20, int(os.getenv("CHUANGLIAN_AUTO_CONTINUE_ROUNDS", "6"))))
    except ValueError:
        maximum = 6
    try:
        max_stalls = max(1, min(3, int(os.getenv("CHUANGLIAN_AUTO_CONTINUE_STALLS", "1"))))
    except ValueError:
        max_stalls = 1
    try:
        group_size = stage_config._integer("CHUANGLIAN_GROUP_SIZE", 8)
    except ValueError:
        group_size = 8
    planned = [row["case_id"] for row in plan["cases"]]
    definitions_by_code = {str(row["用例编号"]): row for row in definitions}

    def measured():
        result = casefiles.scoped_results(root, plan, partial=True, verify_data=False) or {}
        rows = {}
        for row in result.get("rows", []):
            if row.get("status") == "待执行" or blocker_gate.is_excuse(row):
                continue
            rows[row["case_id"]] = row
        return rows

    frozen = measured()
    write_results = lambda: execution_resume.write_results(
        batch, plan["project_id"], run, [frozen[code] for code in planned if code in frozen], {}
    )
    write_results()
    stalls = 0
    turn = 0
    stop_reason = ""
    while True:
        pending = [code for code in planned if code not in frozen]
        if not pending:
            break
        if any(code not in definitions_by_code for code in pending):
            stop_reason = "执行清单缺少部分用例定义，无法自动续跑。"
            break
        if on_pending:
            on_pending(pending)
        check()
        before = len(frozen)
        size = group_size if group_size > 0 else len(pending)
        for offset in range(0, len(pending), size):
            chunk = pending[offset:offset + size]
            chunk_index = offset // size
            write(root, "selected-cases.json", [definitions_by_code[code] for code in chunk])
            evidence = locked_files(batch, frozen.values())
            nodes = {row["pytest_nodeid"] for row in frozen.values() if row.get("pytest_nodeid")}
            if turn == 0 and chunk_index == 0:
                prompt_text = instructions
                log_prefix, phase_label = None, None
            elif turn == 0:
                prompt_text = instructions + f"""

平台按小组下发执行清单，本组仅处理 selected-cases.json 中的 {len(chunk)} 条用例，此前各组已完成结果保留在 execution_result.json。实际执行本组每条用例；需要数据先查已有合格记录，缺少时按本单辅助后台实际创建并回查，不得以范围大、时间有限为由跳过。逐条回传结果后结束本组。
"""
                log_prefix, phase_label = f"{run}-group-{chunk_index + 1}", None
            else:
                prompt_text = instructions + f"""

平台检测到上一轮正常结束后仍有 {len(pending)} 条用例待执行，现自动发起第 {turn} 轮续跑（本组 {len(chunk)} 条）。
重新读取 selected-cases.json，它只包含本轮本组剩余编号。保留 execution_result.json 和证据中已经通过、未通过、阻塞的结论，不重复操作这些用例。
仅对本组清单中的编号实际执行并逐条回传；有进展后可以正常结束本组，平台会继续下发仍未完成的编号。不要为了结束回合而把尚未实际执行的用例标为通过或以时间、范围为由标为阻塞。
"""
                log_prefix = f"auto-continue-{turn}" + (f"-{chunk_index + 1}" if chunk_index else "")
                phase_label = f"测试执行自动续跑 #{turn}"
            with tempfile.TemporaryDirectory() as archive:
                junit = casefiles.local_file(batch, batch / "junit.xml")
                if nodes and junit:
                    shutil.copyfile(junit, Path(archive) / "junit.xml")
                try:
                    await invoke(prompt_text, log_prefix=log_prefix, phase_label=phase_label)
                finally:
                    if nodes and junit and casefiles.local_file(batch, batch / "junit.xml"):
                        execution_resume.merge_junit(Path(archive), batch, nodes)
            check()
            if (casefiles.read_doc(root, batch / "execution_manifest.json") != plan
                    or locked_files(batch, frozen.values()) != evidence):
                raise ExecutionBlocked("自动续跑更改了原执行清单或已核实证据，请核对后继续。")
            actual = measured()
            if any(code in actual and actual[code] != row for code, row in frozen.items()):
                raise ExecutionBlocked("自动续跑修改了已登记的执行结论，请核对后继续。")
            for code, row in actual.items():
                if code in chunk and row.get("status") != "阻塞":
                    frozen[code] = row
            blocked_rows = [
                actual[code] for code in chunk
                if code in actual and actual[code].get("status") == "阻塞"
            ]
            if blocked_rows and job is not None:
                attempted = await attempt_creation(
                    root, batch, plan, definitions_by_code, blocked_rows, frozen, invoke, check,
                    instructions, job=job,
                    log_label=f"{log_prefix or run}-data-attempt-{chunk_index + 1}",
                )
                if attempted:
                    actual = measured()
                    if any(code in actual and actual[code] != row for code, row in frozen.items()):
                        raise ExecutionBlocked("阻塞数据准备尝试修改了已登记的执行结论。")
            for code, row in actual.items():
                if code not in frozen:
                    frozen[code] = row
            write_results()
        progress = len(frozen) - before
        stalls = 0 if progress else stalls + 1
        turn += 1
        if all(code in frozen for code in planned):
            break
        if stalls >= max_stalls:
            stop_reason = f"自动续跑连续 {stalls} 轮没有新增完成用例"
            break
        if turn > maximum:
            stop_reason = f"自动续跑已达到 {maximum} 轮上限"
            break
    if stop_reason:
        pending = [code for code in planned if code not in frozen]
        for code in pending:
            frozen[code] = {
                "case_id": code, "status": "阻塞",
                "reason": f"{stop_reason}，仍有 {len(pending)} 条待执行。请人工继续原批次或拆分后重试。",
            }
        write_results()


async def execute(root, job, definitions, instructions, invoke, stage, previous, checkpoints, manual, check, *,
                  smoke_only=False, prepare=None, verify_preparation=None, grouped=False, scripts=None, redact=None):
    project = f"qa-{job['id']}"
    auto, smoke = regression.split(definitions)
    ordered_auto = regression.execution_order(auto)
    folder = root / "reports" / project
    smoke_id = project + "-smoke"
    final_id = project + "-regression"
    prior = []
    smoke_dir = folder / smoke_id
    # Smoke is always released first in its original order. Only after every smoke
    # case passes does the full phase execute the remaining cases high→medium→low.
    phases = ([("smoke", smoke, smoke_id)] if smoke else []) + [("regression", ordered_auto, final_id)]
    if smoke_only:
        # Additional cases from explicitly selected regression suites are part of this batch.
        phases = [("smoke", auto, smoke_id)]
    for suite, cases, run in phases:
        check()
        batch = folder / run
        if batch.resolve() != root.resolve() / "reports" / project / run:
            raise ExecutionBlocked("回归批次目录无效")
        batch.mkdir(exist_ok=True, parents=True)
        plan = casefiles.selection_manifest(project, dict(id=job["id"],cases=cases),
            job["kind"],job["execution"]["agentType"],job["execution"]["pageDriver"])
        plan.update(run_id=run,suite=suite)
        if suite == "regression" and smoke:
            plan["parent_run_id"] = smoke_id
        existing = casefiles.read_doc(root, batch / "execution_manifest.json")
        if scripts and existing != plan:
            case_scripts.apply_manifest(plan, scripts, job["kind"])
        if existing and existing != plan:
            raise ExecutionBlocked("已保存的执行范围与回归快照不一致。")
        write(batch,"execution_manifest.json",plan)
        if manual and suite == "smoke":
            if manual != run:
                raise ExecutionBlocked("人工验收与冒烟批次不符。")
            measured = casefiles.scoped_results(root, plan)
            if not measured:
                raise ExecutionBlocked("人工验收的冒烟证据已缺失。")
            prior = measured["rows"]
            stage("smoke","done")
            continue
        kept = checkpoints.get(run, {}).get("completed", [])
        if suite == "regression" and prior:
            # On resume, keep the already copied phase rows and add any missing smoke decisions.
            ids = {r["case_id"] for r in kept}
            missing = [r for r in prior if r["case_id"] not in ids]
            if missing:
                carried = carry_smoke(smoke_dir, batch, missing)
                execution_resume.carry_data_bindings(root, project, smoke_dir, batch, carried)
                kept = kept + carried
        keep = {r["case_id"]: r for r in kept}
        todo = [r for r in cases if r["用例编号"] not in keep]
        prepared = {}
        if prepare:
            data_blockers, prepared = await prepare(batch, plan, todo)
            kept = kept + data_blockers
            keep.update({r["case_id"]: r for r in data_blockers})
            todo = [r for r in todo if r["用例编号"] not in keep]
        write(root,"selected-cases.json",todo)
        execution_resume.write_results(batch,project,run,kept,{})
        evidence = locked_files(batch,kept)
        if suite == "regression" and prior:
            stage("report", "pending")
        stage(suite,"in_progress")
        if todo:
            # A resumed execution can carry a report written before these cases were rerun.
            for name in ("report.html", "evidence.zip"):
                (batch / name).unlink(missing_ok=True)
            job["regressionStage"] = suite
            write(root,"submission.json",job)
            suffix = f"\n当前阶段 {suite}，仅使用 reports/{project}/{run}/execution_manifest.json。run_id={run}。本阶段共待执行 {len(todo)} 条，按本组清单分配。"
            suffix += "只对 selected-cases.json 的编号执行业务操作。保留 execution_result.json 的既有结论和数据准备阻塞行。"
            if prepared:
                suffix += "已就绪的记录已冻结。若临执行时初始状态失效，将该条登记为阻塞并说明变化。"
            if manual:
                suffix += "冒烟阶段已人工验收，保持原始实测状态。"
            size = stage_config._integer("CHUANGLIAN_GROUP_SIZE", 8) if grouped else 0
            scripted = {row["case_id"] for row in plan["cases"] if row.get("approved_script")}
            if scripted & {row["用例编号"] for row in todo}:
                completed = list(kept)
                uncertain = set(checkpoints.get(run, {}).get("verifyBeforeRetry", []))
                for is_scripted, segment in groupby(todo, lambda row: row["用例编号"] in scripted):
                    segment = list(segment)
                    if is_scripted:
                        await case_scripts.execute(root, batch, job, plan, segment, completed, prepared, uncertain, check, redact)
                    else:
                        await execute_groups(root, batch, plan, segment, completed, instructions + suffix, invoke, check, size, job=job)
                    measured = casefiles.scoped_results(root, plan, partial=True, verify_data=False)
                    if not measured:
                        raise ExecutionBlocked("本组执行缺少可核验的结果")
                    completed = measured["rows"]
            elif size and len(todo) > size:
                await execute_groups(root, batch, plan, todo, kept, instructions + suffix, invoke, check, size, job=job)
            else:
                await invoke(instructions + suffix, log_prefix=run)
        check()
        if verify_preparation:
            verify_preparation(batch, plan, prepared)
        if casefiles.read_doc(root,batch/"execution_manifest.json") != plan or evidence != locked_files(batch,kept):
            raise ExecutionBlocked("回归清单或已核实的证据被修改。")
        if previous and run in checkpoints:
            execution_resume.reconcile(previous,root,project,{run:checkpoints[run]})
        if suite == "regression" and prior:
            nodes = {r["pytest_nodeid"] for r in prior if r.get("pytest_nodeid")}
            if nodes:
                execution_resume.merge_junit(smoke_dir,batch,nodes)
        measured = casefiles.scoped_results(root,plan)
        if not measured or any(r != keep[r["case_id"]] for r in measured["rows"] if r["case_id"] in keep):
            raise ExecutionBlocked("本阶段未完成逐条对账，或已保留的结果被改写。请核对证据后继续。")
        rows = measured["rows"]
        if measured["data_adjusted"]:
            execution_resume.write_results(batch, project, run, rows, {})
        counts = record_results(batch, plan, rows)
        finished = execution_reports.scope_complete(counts)
        passed = counts["passed"] == counts["total"]
        stage(suite, "done" if finished and (passed or suite == "regression") else "blocked")
        if finished:
            stage("report", "in_progress")
            if scripts:
                casefiles.approved_case_workbook(root, project, job["kind"], redact.fields(definitions), rows)
            publish_report(root, batch, plan, counts, rows, cases, job["title"])
            stage("report", "done")
        if suite == "smoke" and passed and not smoke_only:
            prior = rows
            continue
        result = execution_reports.verified_batches(root,project,run)
        if not result:
            raise ExecutionBlocked("阶段结果与执行清单不匹配。")
        return dict(result[0], complete=smoke_only or suite=="regression")
