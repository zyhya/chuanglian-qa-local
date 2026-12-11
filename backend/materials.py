import hashlib
import re
from dataclasses import dataclass
from pathlib import PurePath
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import HTTPException, Request
from pydantic import (
    BaseModel,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.concurrency import run_in_threadpool
from . import accounts

FILE_LIMIT = 10 * 1024 * 1024
TOTAL_LIMIT = 25 * 1024 * 1024
FILE_COUNT = 8
HEADER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")
RESERVED_HEADERS = {
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
    "upgrade",
    "proxy-authorization",
    "proxy-connection",
    "expect",
    "trailer",
    "te",
}


class ApiAuth(BaseModel):
    type: Literal["none", "bearer", "header", "cookie", "basic"]
    header: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] = (
        ""
    )
    username: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=256)
    ] = ""
    secret: Annotated[str, StringConstraints(max_length=8192)] = ""

    @model_validator(mode="after")
    def credentials(self):
        if self.type != "none" and (
            not self.secret.strip()
            or any(ord(c) < 32 or ord(c) == 127 for c in self.secret)
        ):
            raise ValueError("请填写有效的鉴权凭据")
        if self.type == "header" and (
            not HEADER.fullmatch(self.header) or self.header.lower() in RESERVED_HEADERS
        ):
            raise ValueError("请填写合法的鉴权请求头名称")
        if self.type == "basic" and (
            not self.username
            or ":" in self.username
            or any(ord(c) < 32 for c in self.username)
        ):
            raise ValueError("请填写有效的 Basic 用户名")
        if self.type == "none":
            self.secret = ""
        if self.type != "header":
            self.header = ""
        if self.type != "basic":
            self.username = ""
        return self


def git_address(value):
    if not value:
        return ""
    if any(c.isspace() or ord(c) < 32 for c in value):
        raise ValueError("Git 地址不能包含空白字符")
    if re.fullmatch(r"git@[A-Za-z0-9.-]+:[A-Za-z0-9_./~-]+", value):
        return value
    u = urlsplit(value)
    if (
        u.scheme not in ("http", "https", "ssh")
        or not u.hostname
        or not u.path.strip("/")
        or u.password is not None
        or (u.username is not None and (u.scheme != "ssh" or u.username != "git"))
        or u.query
        or u.fragment
    ):
        raise ValueError("请填写不含密码或令牌的 HTTP(S) 或 SSH Git 仓库地址")
    return value


def git_reference(value):
    value = value.strip()
    if not value:
        return ""
    if (len(value) > 200 or value.startswith(("-", "/", ".")) or value.endswith((".", "/"))
        or ".." in value or "//" in value or "@{" in value or value == "@"
        or any(part.startswith(".") or part.endswith(".lock") for part in value.split("/"))
        or re.search(r"[\x00-\x20\x7f~^:?*\[\\]", value)):
        raise ValueError("请填写有效的 Git 分支名或完整提交号")
    return value


class MaterialFields(accounts.LoginFields):
    gitRef: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""

    @field_validator("gitRef")
    @classmethod
    def ref(cls, value):
        return git_reference(value)

    gitRepo: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=2000)
    ] = ""
    prototypeUrl: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=2000)
    ] = ""
    apiDocUrl: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=2000)
    ] = ""
    apiAuth: ApiAuth | None = None
    attachmentIds: Annotated[list[UUID], Field(max_length=FILE_COUNT)] = []

    @field_validator("gitRepo")
    @classmethod
    def repo(cls, value):
        return git_address(value)


@dataclass
class IncomingFile:
    role: str
    name: str
    content: bytes

    def description(self):
        return {
            "role": self.role,
            "name": self.name,
            "size": len(self.content),
            "sha256": hashlib.sha256(self.content).hexdigest(),
        }


def safe_name(name):
    if (
        not name
        or name in (".", "..")
        or len(name.encode()) > 220
        or "/" in name
        or "\\" in name
        or PurePath(name).name != name
        or any(ord(c) < 32 or ord(c) == 127 for c in name)
    ):
        raise ValueError("附件文件名无效或过长")
    return name


async def submission_body(request: Request, schema, *, accounts_only=False, allow_accounts=True):
    media = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if media not in ("application/json", "multipart/form-data"):
        raise HTTPException(415, "请使用 JSON 或表单文件上传")
    fields_limit = 2 * 1024 * 1024
    bound = fields_limit
    if media == "multipart/form-data":
        bound += (accounts.FILE_LIMIT if allow_accounts else 0) + (0 if accounts_only else TOTAL_LIMIT)
    if (
        request.headers.get("content-length", "").isdigit()
        and int(request.headers["content-length"]) > bound
    ):
        raise HTTPException(413, "提测资料过大")

    async def bounded_stream():
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > bound:
                raise MultiPartException("提测资料过大")
            yield chunk

    try:
        if media == "application/json":
            return schema.model_validate_json(
                b"".join([chunk async for chunk in bounded_stream()])
            ), []
        form = await MultiPartParser(
            request.headers,
            bounded_stream(),
            max_files=1 if accounts_only else FILE_COUNT + int(allow_accounts),
            max_fields=1,
            max_part_size=fields_limit,
        ).parse()
        try:
            body = schema.model_validate_json(form["submission"])
            files = []
            total = 0
            imported = None
            for key, part in form.multi_items():
                if key == "submission" and isinstance(part, str):
                    continue
                if allow_accounts and key == "accountSheet" and isinstance(part, UploadFile):
                    if imported is not None:
                        raise ValueError("每次只支持导入一个账号表")
                    imported = await run_in_threadpool(
                        accounts.parse,
                        part.filename,
                        await part.read(accounts.FILE_LIMIT + 1),
                    )
                    continue
                if accounts_only or len(files) >= FILE_COUNT:
                    raise ValueError("附件类型或数量无效")
                if key not in ("requirement", "api") or not isinstance(
                    part, UploadFile
                ):
                    raise ValueError("未知的附件类别")
                name = safe_name(part.filename)
                if part.size is not None and part.size > FILE_LIMIT:
                    raise HTTPException(413, "每个附件最多 10 MB")
                content = await part.read(FILE_LIMIT + 1)
                if not content:
                    raise ValueError("不能上传空文件")
                total += len(content)
                if len(content) > FILE_LIMIT or total > TOTAL_LIMIT:
                    raise HTTPException(413, "附件超出每个 10 MB、合计 25 MB 的限制")
                files.append(IncomingFile(key, name, content))
            if imported:
                body.fields.testLogins.extend(
                    accounts.TestLogin.model_validate(r) for r in imported
                )
            if allow_accounts:
                accounts.distinct([r.model_dump() for r in body.fields.testLogins])
            return body, files
        finally:
            await form.close()
    except MultiPartException as exc:
        raise HTTPException(413, "附件过多、表单无效或总大小超过限制") from exc
    except (ValueError, TypeError, KeyError) as exc:
        if isinstance(exc, ValidationError):
            issues = exc.errors(
                include_input=False, include_url=False, include_context=False
            )
            message = issues[0]["msg"].removeprefix("Value error, ")
        else:
            message = str(exc) if isinstance(exc, ValueError) else "提测资料格式无效"
        raise HTTPException(422, message) from exc
