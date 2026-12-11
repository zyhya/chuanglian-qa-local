"""Parse ticket test accounts without persisting the uploaded workbook."""

import csv
import io
import re
from pathlib import Path
from typing import Annotated
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from pydantic import BaseModel, Field, StringConstraints, ValidationError, model_serializer

LIMIT = 200
FILE_LIMIT = 1024 * 1024
COLUMNS = {
    "测试账号": "username",
    "测试密码": "password",
    "角色": "role",
    "所属组织": "organization",
    "环境编号": "environmentId",
}
ALIASES = {
    "账号": "username",
    "用户名": "username",
    "密码": "password",
    "组织": "organization",
    **COLUMNS,
    **{key: key for key in COLUMNS.values()},
}


class InvalidAccountSheet(ValueError):
    """A validation message that can be returned without exposing cell contents."""


class TestLogin(BaseModel):
    environmentId: int | None = Field(default=None, gt=0)
    @model_serializer(mode="wrap")
    def serialize(self, handler):
        value = handler(self)
        if value.get("environmentId") is None: value.pop("environmentId", None)
        return value

    username: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)
    ]
    password: Annotated[str, StringConstraints(min_length=1, max_length=1024)]
    role: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] = ""
    organization: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=256)
    ] = ""


class LoginFields(BaseModel):
    testLogins: list[TestLogin] = Field(default_factory=list, max_length=LIMIT)


class LoginSubmission(BaseModel):
    fields: LoginFields


def distinct(rows):
    if len(rows) > LIMIT:
        raise InvalidAccountSheet(f"每张提测单最多 {LIMIT} 个测试账号")
    seen = set()
    for row in rows:
        key = (row["username"], row.get("organization", ""), row.get("environmentId"))
        if key in seen:
            raise InvalidAccountSheet("同一所属组织内存在重复测试账号，请核对后提交")
        seen.add(key)
    return rows


def template(*, for_environment=False):
    wb = Workbook()
    sheet = wb.active
    sheet.title = "测试账号"
    sheet.append([c for c in COLUMNS if not for_environment or c != "环境编号"])
    sheet.freeze_panes = "A2"
    for column in ("ABCD" if for_environment else "ABCDE"):
        sheet.column_dimensions[column].width = 26
        sheet[column + "1"].font = Font(bold=True)
        for i in range(2, LIMIT + 2):
            sheet[f"{column}{i}"].number_format = "@"
    data = io.BytesIO()
    wb.save(data)
    wb.close()
    return data.getvalue()


def _cell_value(cell):
    value = cell.value
    if type(value) is int and re.fullmatch(r"0{2,256}", cell.number_format or ""):
        digits = str(abs(value)).zfill(len(cell.number_format))
        return ("-" if value < 0 else "") + digits
    return value


def _xlsx(data):
    with ZipFile(io.BytesIO(data)) as archive:
        if (
            sum(f.file_size for f in archive.infolist()) > 12 * 1024 * 1024
            or len(archive.infolist()) > 300
        ):
            raise InvalidAccountSheet("表格内容过大")
    wb = load_workbook(
        io.BytesIO(data), read_only=True, data_only=False, keep_links=False
    )
    try:
        # Only the first sheet is the account table. Reset untrusted worksheet dimensions.
        sheet = wb.worksheets[0]
        sheet.reset_dimensions()
        for row in sheet.iter_rows(max_col=32):
            if any(cell.data_type in ("f", "e") for cell in row):
                raise InvalidAccountSheet(
                    "测试账号表包含公式或错误值，请使用文本单元格"
                )
            yield [_cell_value(cell) for cell in row]
    finally:
        wb.close()


def parse(name, data):
    if not data or len(data) > FILE_LIMIT:
        raise ValueError("账号表不能为空且最多 1 MB")
    ext = Path(name or "").suffix.lower()
    if ext not in (".xlsx", ".csv"):
        raise ValueError("请导入 .xlsx 或 UTF-8 编码的 .csv 账号表")
    try:
        rows = (
            _xlsx(data)
            if ext == ".xlsx"
            else csv.reader(
                io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True
            )
        )
        header = next(rows, [])
        keys = [ALIASES.get(str(h or "").strip()) for h in header]
        known = [key for key in keys if key]
        if len(known) != len(set(known)) or not {"username", "password"} <= set(known):
            raise InvalidAccountSheet(
                "账号表首行需要唯一的「测试账号」和「测试密码」列，可选「角色」「所属组织」"
            )
        result = []
        for number, row in enumerate(rows, 2):
            if number > 5000:
                raise InvalidAccountSheet("账号表行数过多，请删除多余空行")
            if not any(value is not None and value != "" for value in row):
                continue
            values = {}
            for key, value in zip(keys, row):
                if not key or value is None:
                    continue
                if isinstance(value, bool) or not isinstance(value, (str, int)):
                    raise InvalidAccountSheet(
                        f"第 {number} 行包含不支持的单元格格式，请使用文本格式"
                    )
                values[key] = str(value)
            try:
                result.append(TestLogin.model_validate(values).model_dump())
            except ValidationError:
                raise InvalidAccountSheet(
                    f"第 {number} 行测试账号、密码为空或字段超长"
                ) from None
            if len(result) > LIMIT:
                raise InvalidAccountSheet(f"账号表最多导入 {LIMIT} 个测试账号")
        if not result:
            raise InvalidAccountSheet("账号表没有可导入的账号")
        return distinct(result)
    except UnicodeError:
        raise ValueError("CSV 编码无效，请另存为 UTF-8") from None
    except InvalidAccountSheet:
        raise
    except Exception:
        raise ValueError("账号表读取失败，请检查文件格式或使用模板") from None
