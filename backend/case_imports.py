"""Read user-selected case files and atomically apply their preview to one product."""

import csv
import io
import json
import re
from pathlib import Path
from zipfile import ZipFile

from openpyxl import load_workbook

from . import casefiles, test_data
from . import quality as q
from .product_cases import CaseIndex, advance_suites

MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 5000
REQUIRED = ("用例编号", "用例标题", "操作步骤", "预期结果")
STEP_COLUMNS = ("前置条件", "操作步骤", "预期结果")
API_COLUMNS = ("请求数据", "响应数据")
WORKFLOW_HEADERS = {
    *REQUIRED, *STEP_COLUMNS, "测试模块", "优先级", "需求依据", "用例状态", "备注", "截图证据",
}
TEMPLATES = {"ui": "case-template-ui.xlsx", "api": "case-template-api.xlsx"}
ALIASES = {
    "用例ID": "用例编号",
    "用例名称": "用例标题",
    "测试步骤": "操作步骤",
    "所属模块": "测试模块",
}
KINDS = {
    "接口": "api",
    "接口测试": "api",
    "api": "api",
    "页面": "ui",
    "页面测试": "ui",
    "ui": "ui",
}


def template(kind="ui"):
    return (Path(__file__).with_name("assets") / TEMPLATES[kind]).read_bytes()


def step_items(value):
    # The workflow numbers each item with a Chinese enumeration comma. An item
    # may itself span multiple lines.
    if value.startswith("1、"):
        return [s.strip() for s in re.split(r"(?:^|\n)\d+、", value)[1:] if s.strip()]
    return [line.strip() for line in value.splitlines() if line.strip()]


def exchange_records(value):
    # export_cases.mjs writes numbered steps separated by a blank line and
    # full-width colons between each field name and its value.
    blocks = re.split(r"\n[ \t]*\n(?=\d+\. )", value.replace("\r\n", "\n"))
    records = []
    for block in blocks:
        heading, _, body = block.partition("\n")
        match = re.fullmatch(r"\d+\. (.+)", heading)
        if not match:
            return [{"步骤": "接口调用", "说明": value}]
        fields = {}
        key = ""
        for line in body.splitlines():
            label, separator, text = line.partition("：")
            if separator and label.strip():
                key = label.strip()
                if key in fields or key == "步骤":
                    fields = {}
                    break
                fields[key] = text
            elif key:
                fields[key] += "\n" + line
            elif line.strip():
                break
        if not fields:
            fields["说明"] = body or match[1]
        for key, text in fields.items():
            if text.startswith(("{", "[")) or key == "HTTP状态码":
                try:
                    fields[key] = json.loads(text)
                except json.JSONDecodeError:
                    pass
        records.append({"步骤": match[1], **fields})
    return records


def workflow_row(row, location):
    for field in STEP_COLUMNS:
        if field in row:
            row[field] = step_items(row[field])
    if any(field in row for field in API_COLUMNS):
        for field in API_COLUMNS:
            if field not in row:
                raise ValueError(f"{location} 接口用例缺少{field}")
            row[field] = exchange_records(row[field])
        if [s["步骤"] for s in row["请求数据"]] != [s["步骤"] for s in row["响应数据"]]:
            raise ValueError(f"{location} 请求数据和响应数据的步骤不对应")
        row["case_type"] = "api"
    else:
        row.setdefault("case_type", KINDS.get(row.get("测试类型", "").lower(), "ui"))
    return row


def table_rows(rows, sheet):
    keys = None
    workflow = False
    for number, cells in enumerate(rows, 1):
        if number > MAX_ROWS + 100:
            raise ValueError(f"{sheet}行数过多，请删除多余空行")
        if not any(v is not None and v != "" for v in cells):
            continue
        if keys is None:
            keys = [str(c or "").strip() for c in cells]
            keys = [ALIASES.get(k, k) for k in keys]
            if not set(REQUIRED) <= set(keys):
                raise ValueError(
                    f"{sheet}表头缺少必填列："
                    + "、".join(k for k in REQUIRED if k not in keys)
                )
            used = [k for k in keys if k]
            if len(set(used)) != len(used):
                raise ValueError(f"{sheet}表头有重名列")
            workflow = WORKFLOW_HEADERS.issubset(used)
        else:
            location = f"{sheet}第 {number} 行"
            row = {
                k: str(v).strip()
                for k, v in zip(keys, cells)
                if k and v is not None and str(v).strip()
            }
            yield location, workflow_row(row, location) if workflow else row


def excel_rows(data):
    with ZipFile(io.BytesIO(data)) as archive:
        if (
            len(archive.infolist()) > 1000
            or sum(e.file_size for e in archive.infolist()) > 48 * 1024 * 1024
        ):
            raise ValueError("Excel 表格解压后过大")
    wb = load_workbook(
        io.BytesIO(data), read_only=True, data_only=False, keep_links=False
    )
    try:
        sheet = next(
            (wb[n] for n in ("全部用例", "全量用例", "测试用例") if n in wb.sheetnames),
            wb.worksheets[0],
        )
        sheet.reset_dimensions()

        def values():
            evidence_column = None
            found_header = False
            for i, row in enumerate(sheet.iter_rows(max_col=128), 1):
                cells = []
                for column, cell in enumerate(row):
                    if column == evidence_column:
                        # Excel exposes the Skill's in-cell screenshot as #VALUE!.
                        cells.append(None)
                    elif cell.data_type in ("e", "f"):
                        raise ValueError(
                            f"{sheet.title}第 {i} 行包含公式或错误值，请先转为文本"
                        )
                    else:
                        cells.append(cell.value)
                if not found_header and any(v is not None and v != "" for v in cells):
                    found_header = True
                    evidence_column = next(
                        (n for n, v in enumerate(cells) if str(v).strip() == "截图证据"), None
                    )
                yield cells

        yield from table_rows(values(), sheet.title + " · ")
    finally:
        wb.close()


def parse(name, data, *, allow_duplicates=False):
    if not data or len(data) > MAX_BYTES:
        raise ValueError("用例文件不能为空，最大 8 MB")
    ext = Path(name).suffix.lower()
    try:
        if ext == ".xlsx":
            rows = excel_rows(data)
        elif ext == ".csv":
            rows = table_rows(
                csv.reader(
                    io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True
                ),
                "",
            )
        elif ext == ".json":
            doc = json.loads(data.decode("utf-8-sig"))
            entries = doc.get("cases") if isinstance(doc, dict) else doc
            if not isinstance(entries, list):
                raise ValueError("JSON 需要用例数组或含 cases 数组的平台导出文件")
            rows = ((f"第 {i} 条", r) for i, r in enumerate(entries, 1))
        else:
            raise ValueError("请选择 .xlsx、UTF-8 CSV 或平台用例 JSON 文件")
        items, seen = [], {}
        for loc, raw in rows:
            if len(items) >= MAX_ROWS:
                raise ValueError(f"每次最多导入 {MAX_ROWS} 条用例")
            if not isinstance(raw, dict) or not raw:
                raise ValueError(f"{loc} 用例格式错误")
            d = {
                k: (v.strip() if isinstance(v, str) else v)
                for k, v in (
                    q.semantic(raw) | {"用例编号": raw.get("用例编号")}
                ).items()
                if v is not None and v != ""
            }
            test_data.plan(d.get(test_data.FIELD))
            missing = [k for k in REQUIRED if not d.get(k)]
            if missing:
                raise ValueError(f"{loc} 缺少" + "、".join(missing))
            if kind := KINDS.get(str(d.get("测试类型", "")).lower()):
                d.setdefault("case_type", kind)
            elif any(d.get(field) for field in API_COLUMNS):
                d.setdefault("case_type", "api")
            elif WORKFLOW_HEADERS.issubset(raw):
                d.setdefault("case_type", "ui")
            if any(
                not isinstance(d.get(k, ""), str)
                for k in ("用例编号", "用例标题", "测试模块", "备注")
            ):
                raise ValueError(f"{loc} 编号、标题、模块和备注需为文本")
            smoke = str(d.pop("是否冒烟", "")).strip().lower()
            if smoke and smoke not in ("是", "否", "1", "0", "true", "false", "y", "n"):
                raise ValueError(f"{loc} 是否冒烟请填是或否")
            if smoke in ("是", "1", "true", "y") and not d.get("备注", "").startswith(
                "【冒烟】"
            ):
                d["备注"] = "【冒烟】" + d.get("备注", "")
            if smoke in ("否", "0", "false", "n") and d.get("备注", "").startswith(
                "【冒烟】"
            ):
                d["备注"] = d["备注"].removeprefix("【冒烟】").strip()
            try:
                casefiles.check_rows([d], "用例编号", "用例标题")
            except ValueError as exc:
                raise ValueError(f"{loc} {exc}") from exc
            key = CaseIndex.identity(d)
            if not allow_duplicates and key in seen:
                raise ValueError(f"{loc} 和{seen[key]}的模块及用例编号重复")
            seen[key] = loc
            items.append({"location": loc, "definition": d})
        if not items:
            raise ValueError("文件中没有用例，请在表头下填写数据")
        return items
    except (UnicodeError, csv.Error, json.JSONDecodeError) as exc:
        raise ValueError("文件编码或格式无效，请检查 UTF-8 编码和文件内容") from exc
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("无法读取用例文件，请检查文件是否损坏或加密") from exc


def labels(value):
    values = (
        value if isinstance(value, list) else re.split(r"[,，、;；]", str(value or ""))
    )
    return list(dict.fromkeys(str(v).strip() for v in values if str(v).strip()))


def import_file(db, product, filename, rows, expected=None):
    index = CaseIndex(db, product)
    plan, fingerprint, counts = [], [], {"added": 0, "updated": 0, "unchanged": 0}
    for entry in rows:
        d = entry["definition"]
        identity = index.identity(d)
        key = index.by_code.get(identity, identity)
        head = index.heads.get(key)
        sig = q.signature(d)
        action = (
            "added"
            if not head
            else "unchanged"
            if sig == q.signature(head["definition"])
            else "updated"
        )
        fingerprint.append([identity, sig, head and head["id"]])
        counts[action] += 1
        plan.append((key, entry, action, sig))
    token = q.digest([product, filename, fingerprint])
    summary = dict(**counts, total=len(rows), token=token)
    if expected is None:
        return summary | {
            "rows": [
                {
                    "location": e["location"],
                    "code": e["definition"]["用例编号"],
                    "title": e["definition"]["用例标题"],
                    "action": action,
                }
                for _, e, action, _ in plan[:100]
            ]
        }
    file_key = q.digest([filename, [entry["definition"] for entry in rows]])
    if expected != token:
        receipt = db.execute(
            "SELECT summary FROM qa_case_imports WHERE product=? AND token=?",
            (product, expected),
        ).fetchone()
        if receipt:
            stored = json.loads(receipt[0])
            if stored["fileKey"] == file_key:
                return stored["result"]
        raise ValueError("产品用例已变化，请重新预览文件")
    heads = {}
    for key, entry, action, sig in plan:
        if action == "unchanged":
            continue
        d = entry["definition"]
        head = index.heads.get(key) or {}
        row = {
            "definition": d,
            "code": d["用例编号"],
            "signature": sig,
            "ticket": None,
            "file": filename,
            "approved": False,
            "kind": d.get("case_type"),
            "terminals": labels(d["适用终端"])
            if "适用终端" in d
            else head.get("terminals", []),
        }
        member = index.store(
            key, row, "file", labels(d["标签"]) if "标签" in d else head.get("tags", [])
        )
        heads[member["item"]] = member["id"]
        db.execute(
            """INSERT INTO qa_case_heads VALUES(?,?,NULL) ON CONFLICT(item)
            DO UPDATE SET revision=excluded.revision,release=NULL""",
            (member["item"], member["id"]),
        )
    advance_suites(db, index, heads)
    db.execute(
        """INSERT INTO qa_case_imports VALUES(?,?,?) ON CONFLICT(product,token)
           DO UPDATE SET summary=excluded.summary""",
        (product, token, q.encode({"fileKey": file_key, "result": summary})),
    )
    return summary
