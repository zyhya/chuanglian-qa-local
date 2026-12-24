"""Read the workflow's native artifacts and verify a frozen selection before applying results."""

import json
import math
import io
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from defusedxml import ElementTree
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import test_data

STATUSES = {"已通过", "未通过", "阻塞", "待执行"}
WORKBOOKS = {"cases": "test_cases.xlsx", "defects": "defects.xlsx"}
DOWNLOADS = {**WORKBOOKS, "evidence": "evidence.zip", "html": "report.html"}


def approved_case_workbook(root, project, kind, definitions, outcomes):
    """Export the frozen definitions with observed statuses using the workflow template."""
    template = Path(__file__).with_name("assets") / f"case-template-{kind}.xlsx"
    book = load_workbook(template)
    artifact = root / "projects" / project / "artifacts"
    output = artifact / WORKBOOKS["cases"]
    if output.resolve() != root.resolve() / "projects" / project / "artifacts" / output.name:
        raise ValueError("用例 Excel 的输出路径无效")
    artifact.mkdir(parents=True, exist_ok=True)
    statuses = {row["case_id"]: row["status"] for row in outcomes}

    def fill(sheet, rows):
        headers = [cell.value for cell in sheet[1]]
        styles = [cell._style for cell in sheet[2]]
        height = sheet.row_dimensions[2].height
        for index, definition in enumerate(rows, 2):
            values = definition | {"用例状态": statuses.get(definition["用例编号"], "待执行")}
            for column, (header, style) in enumerate(zip(headers, styles), 1):
                value = values.get(header, "")
                if isinstance(value, list):
                    value = "\n".join(f"{n}. {part}" for n, part in enumerate(value, 1))
                elif not isinstance(value, str):
                    value = json.dumps(value, ensure_ascii=False)
                cell = sheet.cell(index, column)
                cell.value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value)[:32767]
                cell.data_type = "s"
                cell._style = style
            sheet.row_dimensions[index].height = height
        sheet.auto_filter.ref = sheet.dimensions

    sheet = book.active
    smoke = [d for d in definitions if str(d.get("备注", "")).startswith("【冒烟】")]
    try:
        if smoke:
            smoke_sheet = book.copy_worksheet(sheet)
            smoke_sheet.title = "冒烟用例"
            smoke_sheet.freeze_panes = "A2"
            fill(smoke_sheet, smoke)
        fill(sheet, definitions)
        with tempfile.NamedTemporaryFile(dir=artifact, suffix=".xlsx", delete=False) as file:
            pending = Path(file.name)
        try:
            book.save(pending)
            pending.replace(output)
        finally:
            pending.unlink(missing_ok=True)
    finally:
        book.close()


def defect_workbook(records):
    columns = [
        "缺陷编号",
        "严重程度",
        "优先级",
        "测试模块",
        "用例编号",
        "标题",
        "前置条件",
        "复现步骤",
        "实际结果",
        "预期结果",
        "测试数据/记录",
        "环境/版本",
        "发现版本",
        "证据",
        "状态",
        "关闭原因",
        "处理人",
        "修复说明",
        "修复版本",
        "外部缺陷单",
        "备注",
        "执行批次",
        "严重程度判定依据",
    ]
    wb = Workbook()
    sheet = wb.active
    sheet.title = "缺陷报告"
    sheet.append(columns)
    for cell, width in zip(
        sheet[1], [18, 12, 12, 20, 22, 36, 42, 76, 45, 45, 32, 35, 18, 42, 14, 40, 16, 48, 18, 28, 40, 20, 42]
    ):
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="54469B")
        sheet.column_dimensions[get_column_letter(cell.column)].width = width
    for entry in records:
        batch = entry["batch"]
        record = entry["record"] | {
            "执行批次": f"用例批次 #{batch}"
            if batch > 0
            else f"第 {-batch} 次提测"
            if batch < 0
            else "本轮提测"
        }
        values = []
        for name in columns:
            value = record.get(name, "")
            if isinstance(value, list):
                value = "\n".join(
                    v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
                    for v in value
                )
            elif not isinstance(value, str):
                value = json.dumps(value, ensure_ascii=False)
            if len(value) > 32767:
                raise ValueError("记录超过 Excel 单元格长度，请使用 JSON 导出完整内容")
            values.append(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value))
        sheet.append(values)
        for cell in sheet[sheet.max_row]:
            cell.data_type = "s"
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    out = io.BytesIO()
    wb.save(out)
    wb.close()
    return out.getvalue()


def local_file(root, path):
    try:
        resolved = path.resolve()
        return (
            resolved
            if resolved.is_relative_to(root.resolve()) and resolved.is_file()
            else None
        )
    except (OSError, RuntimeError):
        return None


def ticket_file(directory, ticket_id, relative):
    if not relative:
        return None
    path = Path(relative)
    if not path.parts or not re.fullmatch(
        rf"qa-{ticket_id}-[0-9a-f]{{8}}", path.parts[0]
    ):
        return None
    job_root = directory / "runs" / path.parts[0]
    if job_root.is_symlink():
        return None
    return local_file(job_root, directory / "runs" / path)


def read_doc(root, path):
    path = local_file(root, path)
    if path and path.stat().st_size <= 48 * 1024 * 1024:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    return None


def failure_detail(code, title, steps, expected, actual, evidence):
    def describe(value):
        if isinstance(value, list):
            return "\n".join(describe(item) for item in value if item)
        if isinstance(value, dict):
            return json.dumps(value, ensure_ascii=False)
        return str(value or "")

    return dict(case_id=code, title=describe(title), steps=describe(steps),
                expected=describe(expected), actual=describe(actual), evidence=describe(evidence))


def report_failures(path, ticket_id):
    """Join only records from the reconciliation's own batch and frozen manifest."""
    folder = path.parent
    def rows(filename):
        doc = read_doc(folder, folder / filename)
        if doc is None:
            return []
        if not isinstance(doc, dict) or not isinstance(doc.get("cases"), list) or not all(isinstance(r, dict) for r in doc["cases"]):
            raise ValueError("报告用例格式无效")
        if doc.get("project_id", f"qa-{ticket_id}") != f"qa-{ticket_id}" or doc.get("run_id", folder.name) != folder.name:
            raise ValueError("报告批次不匹配")
        return doc.get("cases", [])

    reconciled = rows(path.name)
    if not any(r.get("status") == "未通过" for r in reconciled):
        return []
    plans = {r["case_id"]: r for r in rows("execution_manifest.json") if r.get("case_id")}
    outcomes = {r["case_id"]: r for r in rows("execution_result.json") if r.get("case_id")}
    failures = []
    for row in reconciled:
        if row.get("status") != "未通过" or not (code := row.get("case_id")):
            continue
        plan = plans.get(code, {})
        outcome = row | {key: value for key, value in outcomes.get(code, {}).items() if value}
        failures.append(failure_detail(
            code, outcome.get("title") or plan.get("title"),
            [plan.get("preconditions"), plan.get("steps")],
            outcome.get("expected_result") or plan.get("expected"),
            outcome.get("actual_result") or outcome.get("reason"),
            outcome.get("evidence"),
        ))
    return failures


def native_rows(root, path, key, project):
    doc = read_doc(root, path)
    if doc is None:
        return []
    if isinstance(doc, dict):
        if doc.get("project_id", project) != project:
            raise ValueError("工作流文件的项目与提测单不匹配")
        doc = doc[key]
    if not isinstance(doc, list) or not all(isinstance(row, dict) for row in doc):
        raise ValueError("工作流清单格式无效")
    return doc


def check_rows(rows, id_key, title_key):
    seen = set()
    for row in rows:
        code = row.get(id_key)
        if (
            not isinstance(code, str)
            or not code.strip()
            or code in seen
            or not isinstance(row.get(title_key), str)
            or not row[title_key].strip()
        ):
            raise ValueError("工作流清单包含无效或重复的编号、标题")
        if id_key == "用例编号" and (
            len(code) > 256
            or not isinstance(row.get("备注", ""), str)
            or not all(row.get(k) for k in ("操作步骤", "预期结果"))
        ):
            raise ValueError("用例缺少操作步骤、预期结果或编号无效")
        if id_key == "用例编号":
            test_data.plan(row.get(test_data.FIELD))
        seen.add(code)
    return rows


def linked_ids(record, known):
    links = record.get("用例编号", "")
    values = links if isinstance(links, list) else [links]
    return {
        i
        for value in values
        for i in re.split(r"[,，、;；/\s]+", str(value))
        if i in known
    }


def collect_artifacts(root, project, result=None, task=None):
    base = root / "projects" / project
    artifacts = base / "artifacts"
    pack = {"cases": [], "defects": [], "outcomes": [], "assets": {}, "warnings": []}
    batch = (root / "reports" / project / result["batch"]) if result else None
    data_adjusted = bool(result and result.get("data_adjusted"))
    selection = task is not None and task["mode"] == "execute"
    if not selection:
        try:
            rows = native_rows(
                root, base / "cases" / "test_cases.json", "cases", project
            )
            pack["cases"] = check_rows(rows, "用例编号", "用例标题")
        except (ValueError, KeyError, TypeError, OSError):
            pack["warnings"].append("用例清单格式无效，未入库。")
    if result:
        pack["outcomes"] = result.get("rows", [])
    data_blocked = {r["case_id"] for r in pack["outcomes"] if r.get("data_blocked")}
    if not task or selection:
        known = (
            set(task["caseIds"])
            if selection
            else {c["用例编号"] for c in pack["cases"]}
        )
        try:
            records = {}
            paths = [artifacts / "defects.json"]
            if batch:
                paths.append(batch / "defects.json")
            for path in paths:
                rows = check_rows(
                    native_rows(root, path, "bugs", project), "缺陷编号", "标题"
                )
                for row in rows:
                    linked = linked_ids(row, known)
                    if (not selection or linked) and not linked.intersection(data_blocked):
                        records[row["缺陷编号"]] = row
            pack["defects"] = list(records.values())
        except (ValueError, KeyError, TypeError, OSError):
            pack["warnings"].append("缺陷清单格式无效，未入库。")
    for kind, name in (() if data_adjusted else WORKBOOKS.items()):
        candidates = ([batch / name] if batch else []) + [artifacts / name]
        if kind == "defects":
            for folder in filter(None, [batch, artifacts]):
                if folder.resolve().is_relative_to(root.resolve()) and folder.is_dir():
                    candidates.extend(
                        p
                        for p in sorted(folder.glob("*.xlsx"))
                        if "缺陷" in p.stem
                        or "defect" in p.stem.lower()
                        or "bug" in p.stem.lower()
                    )
        for path in candidates:
            if verified := local_file(root, path):
                pack["assets"][kind] = str(verified.relative_to(root.parent.resolve()))
                break
    if batch and not data_adjusted:
        for kind in ("html", "evidence"):
            if path := local_file(root, batch / DOWNLOADS[kind]):
                pack["assets"][kind] = str(path.relative_to(root.parent.resolve()))
    return pack


def check_case_types(kind, definitions):
    if kind == "mixed":  # Previously submitted combined tickets can still be resumed.
        return
    for case in definitions:
        api = case.get("case_type") == "api" or bool(case.get("请求数据") or case.get("响应数据"))
        ui = case.get("case_type") == "ui"
        if (kind == "ui" and api) or (kind in ("api", "stress") and ui):
            raise ValueError(f"用例 {case.get('用例编号', '')} 与本单测试类型不一致，请分开提测")


def selection_manifest(project, task, kind, agent_type="codex", page_driver="agent"):
    run_id = f"{project}-selection-{task['id']}"
    cases = []
    ui_executor = {"playwright": "playwright", "computer-use": "codex-computer-use"}.get(
        page_driver, "zcode-browser" if agent_type == "zcode" else "codex-computer-use")
    check_case_types(kind, task["cases"])
    for row in task["cases"]:
        is_api = (
            row.get("case_type") == "api" or bool(row.get("请求数据")) or kind in ("api", "stress")
            or (kind == "mixed" and task.get("caseKinds", {}).get(row["用例编号"]) == "api")
        )
        cases.append(
            {
                "case_id": row["用例编号"],
                "title": row["用例标题"],
                "executor": "pytest" if is_api else ui_executor,
            }
        )
    return {
        "project_id": project,
        "run_id": run_id,
        "suite": "selected",
        "cases": cases,
    }


def scoped_manifest(root, project, task, kind, agent_type="codex", page_driver="agent"):
    manifest = selection_manifest(project, task, kind, agent_type, page_driver)
    batch = root / "reports" / project / manifest["run_id"]
    batch.mkdir(parents=True)
    (batch / "execution_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (root / "selected-cases.json").write_text(
        json.dumps(task["cases"], ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


def valid_stress_metrics(batch, row, config):
    for path in row["evidence"]:
        if not path.startswith("stress-") or not path.endswith(".json"):
            continue
        metrics = read_doc(batch, batch / path)
        if not isinstance(metrics, dict) or metrics.get("case_id") != row["case_id"] or metrics.get("run_id") != batch.name:
            continue
        if any(metrics.get(key) != config[key] for key in ("concurrency", "requests")):
            continue
        failed = metrics.get("failed")
        if type(failed) is not int or not 0 <= failed <= config["requests"]:
            continue
        if metrics.get("errorPercent") != round(100 * failed / config["requests"], 4):
            continue
        if all(type(metrics.get(k)) in (int, float) and math.isfinite(metrics[k]) and metrics[k] >= 0
               for k in ("requestsPerSecond", "meanMs", "p95Ms")):
            return metrics["requestsPerSecond"] > 0 and (failed < config["requests"] or row["status"] != "已通过")
    return False


def scoped_results(root, manifest, *, partial=False, verify_data=True):
    batch = root / "reports" / manifest["project_id"] / manifest["run_id"]
    if not batch.resolve().is_relative_to(root.resolve()):
        return None
    doc = read_doc(batch, batch / "execution_result.json")
    if not isinstance(doc, dict) or any(
        doc.get(k) != manifest[k] for k in ("project_id", "run_id")
    ):
        return None
    rows = doc.get("cases")
    plan = {r["case_id"]: r for r in manifest["cases"]}
    if not isinstance(rows, list) or not all(
        isinstance(r, dict) and isinstance(r.get("case_id"), str) for r in rows
    ):
        return None
    codes = {r["case_id"] for r in rows}
    if (
        len(codes) != len(rows)
        or not codes <= plan.keys()
        or (not partial and len(plan) != len(rows))
    ):
        return None
    submission = read_doc(root, root / "submission.json") or {}
    stress = submission.get("stress") if submission.get("kind") == "stress" else None
    pytest_tests = None
    matched_tests = set()

    def verified(row):
        nonlocal pytest_tests
        status = row.get("status")
        if not isinstance(status, str) or status not in STATUSES:
            return False
        if status in ("阻塞", "待执行"):
            if not isinstance(row.get("reason"), str) or not row["reason"].strip():
                return False
            return True
        evidence = row.get("evidence")
        if not all(
            isinstance(row.get(k), str) and row[k].strip()
            for k in ("actual_result", "expected_result")
        ):
            return False
        if (
            not isinstance(evidence, list)
            or not evidence
            or not all(
                isinstance(path, str)
                and not Path(path).is_absolute()
                and local_file(batch, batch / path)
                and Path(path).name
                not in ("execution_manifest.json", "execution_result.json")
                and (batch / path).stat().st_size
                for path in evidence
            )
        ):
            return False
        if stress and (plan[row["case_id"]]["executor"] != "pytest" or not valid_stress_metrics(batch, row, stress)):
            return False
        if plan[row["case_id"]]["executor"] in ("pytest", "playwright"):
            junit = local_file(batch, batch / "junit.xml")
            node = row.get("pytest_nodeid") or plan[row["case_id"]].get("pytest_nodeid", "")
            if plan[row["case_id"]]["executor"] == "playwright" and (not isinstance(node, str) or not node.startswith("tests/ui/")):
                return False
            if (
                not junit
                or junit.stat().st_size > 32 * 1024 * 1024
                or not isinstance(node, str)
                or "::" not in node
            ):
                return False
            name = node.rsplit("::", 1)[-1]
            suite_path = node.split("::")[:-1]
            classname = ".".join(
                [suite_path[0].removesuffix(".py").replace("/", ".")] + suite_path[1:]
            )
            if pytest_tests is None:
                try:
                    pytest_tests = list(ElementTree.parse(junit).iter("testcase"))
                except (OSError, ValueError, ElementTree.ParseError):
                    return False
            tests = [
                t
                for t in pytest_tests
                if (t.get("name") == name or (plan[row["case_id"]]["executor"] == "playwright"
                    and t.get("name") == name + "[chromium]"))
                and (
                    t.get("classname") == classname
                    or ("." + classname).endswith("." + t.get("classname", ""))
                )
            ]
            if (
                len(tests) != 1
                or tests[0] in matched_tests
                or tests[0].find("skipped") is not None
            ):
                return False
            failure = (
                tests[0].find("failure") is not None
                or tests[0].find("error") is not None
            )
            if (status == "未通过") != failure:
                return False
            matched_tests.add(tests[0])
        return True

    if verify_data:
        rows = data_outcomes(root, manifest, rows)
    checked = [row for row in rows if verified(row)]
    if not partial and len(checked) != len(rows):
        return None
    return {"batch": manifest["run_id"], "rows": checked, "data_adjusted": any(r.get("data_blocked") for r in checked)}


def data_outcomes(root, manifest, rows):
    scope = read_doc(root, root / test_data.CONTEXT)
    batch = root / "reports" / manifest["project_id"] / manifest["run_id"]
    return test_data.reconcile(batch, manifest, scope, rows)


class Redactor:
    def __init__(self, passwords):
        words = {
            text
            for p in passwords
            if p
            for text in (
                p,
                json.dumps(p)[1:-1],
                json.dumps(p, ensure_ascii=False)[1:-1],
            )
        }
        self.pattern = (
            re.compile(
                "|".join(re.escape(s) for s in sorted(words, key=len, reverse=True))
            )
            if words
            else None
        )

    def text(self, value):
        return self.pattern.sub("[隐藏]", value) if self.pattern else value

    def scrub_file(self, path):
        if not self.pattern or path.is_symlink() or not path.is_file():
            return
        with (
            path.open(encoding="utf-8", errors="replace") as source,
            tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, delete=False
            ) as clean,
        ):
            try:
                for line in source:
                    clean.write(self.text(line))
                clean.flush()
                os.replace(clean.name, path)
            finally:
                Path(clean.name).unlink(missing_ok=True)

    def fields(self, value):
        if not self.pattern:
            return value
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.fields(v) for v in value]
        if isinstance(value, dict):
            stable = {
                "用例编号",
                "缺陷编号",
                "case_id",
                "status",
                "用例状态",
                "case_type",
            }
            return {k: v if k in stable else self.fields(v) for k, v in value.items()}
        return value

    @contextmanager
    def log(self, path):
        if not self.pattern:
            with path.open("wb") as stream:
                yield stream
            return
        # A browser tool may echo a filled field. Keep raw CLI output unlinked.
        with tempfile.TemporaryFile(dir=path.parent) as stream:
            try:
                yield stream
            finally:
                stream.seek(0)
                with path.open("w", encoding="utf-8") as saved:
                    for line in stream:
                        saved.write(self.text(line.decode("utf-8", errors="replace")))
