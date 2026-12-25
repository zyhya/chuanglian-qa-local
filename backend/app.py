from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager, closing, suppress
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote, urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from pydantic import (
    BaseModel,
    ConfigDict,
    SecretStr,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from .quality_routes import Check, routes as quality_routes
from .auth import COOKIE, LIFETIME, AdminAuth, InactiveSession, TooManyAttempts, password_hash
from .chat_codex import ChatUnavailable, TicketCodexChat
from .chat_images import read_message
from .catalog import SCHEMAS, Environment, Kind, MissingEntry, Short
from .connections import ConnectionInput, DatabaseUnavailable, save_connection
from .materials import MaterialFields, submission_body
from .execution_reports import KINDS
from .runner import Runner, import_history, restore_review_confirmations
from .store import Store, now, public
from . import chat_execution, chat_executor, issue_evidence, overall_report, regression, ticket_chat
from . import accounts, casework, casefiles, changes, data_preparation, defects, defect_analysis, delivery_selection, environment_accounts, execution_reports, preflight, providers, quality, requirement_qa, review_preflight, roles, skill_library, skill_reports, submitters, workspace_read
from . import product_datasets, ticket_drafts, stage_usage, data_budget, api_data_library, issue_intake

ROOT = Path(__file__).resolve().parents[1]
Address = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
VersionName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class NewVersion(BaseModel):
    version: VersionName


class EditVersion(NewVersion):
    previous: VersionName


class LibraryLink(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    reference: str = Field(min_length=1, max_length=2000)

class LibraryApproval(BaseModel):
    revision: int = Field(ge=0)

class LibraryAuth(BaseModel):
    environmentId: int = Field(gt=0)
    mode: Literal["none", "bearer", "basic"]
    value: SecretStr = SecretStr("")

class LibraryQuery(BaseModel):
    params: dict = Field(default_factory=dict)


class LibraryAction(BaseModel):
    recordId: str = Field(min_length=1, max_length=250)
    params: dict = Field(default_factory=dict)
    confirm: Literal[True]


class LibraryResolution(BaseModel):
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    confirm: Literal[True]


class ProviderModelQuery(BaseModel):
    modelId: int | None = Field(default=None, gt=0)
    apiKey: SecretStr | None = Field(default=None, max_length=1024)
    baseUrl: str = Field(default="", max_length=2000)


class BudgetReconciliation(BaseModel):
    created: int = Field(strict=True, ge=0, le=1000000)
    verified: int = Field(strict=True, ge=0, le=1000000)
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class BudgetDecision(BaseModel):
    decision: Literal["approve", "defer"]
    ceiling: int | None = Field(default=None, strict=True, ge=1, le=1000000)


class PreparationBatch(BaseModel):
    notes: dict[Annotated[str, StringConstraints(min_length=1, max_length=256)], Annotated[str, StringConstraints(min_length=1, max_length=8000)]] = Field(min_length=1, max_length=1000)
    replace: bool = False


class PreparationNote(BaseModel):
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]


class ReviewPreflightRetry(BaseModel):
    revision: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
    manual: list[Annotated[int, Field(gt=0)]] = Field(default_factory=list, max_length=30)


class EnvironmentAppend(BaseModel):
    model_config = ConfigDict(extra="forbid")
    environmentIds: list[Annotated[int, Field(gt=0)]] = Field(min_length=1, max_length=30)


class StressPlan(BaseModel):
    concurrency: int = Field(strict=True, ge=1, le=50)
    requests: int = Field(strict=True, ge=1, le=10000)


class Fields(MaterialFields):
    title: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
    ]
    project: Short | None = None
    projectId: Annotated[int, Field(gt=0)] | None = None
    agentId: Annotated[int, Field(gt=0)] | None = None
    owner: Short
    submitterId: Annotated[int, Field(gt=0)] | None = None
    version: VersionName
    productId: Annotated[int, Field(gt=0)] | None = None
    environmentIds: list[Annotated[int, Field(gt=0)]] = Field(default_factory=list, max_length=30)
    suiteIds: list[Annotated[int, Field(gt=0)]] = Field(default_factory=list, max_length=100)
    regressionScope: Annotated[str, StringConstraints(max_length=6000)] = ""
    target: Address = ""
    scope: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=6000)
    ]
    requirements: Address = ""
    suite: Literal["regression", "smoke"]
    designScope: Literal["full"] | None = None
    kind: Literal["ui", "api", "stress"]
    stress: StressPlan | None = None

    @model_validator(mode="after")
    def project_reference(self):
        if self.kind == "stress":
            if not self.stress or self.stress.requests < self.stress.concurrency:
                raise ValueError("请填写压测参数，每个场景的请求总数至少要等于并发数")
        else:
            self.stress = None
        if self.projectId is None and self.project is None:
            raise ValueError("请选择所属项目")
        return self

    @field_validator("target", "requirements", "prototypeUrl", "apiDocUrl")
    @classmethod
    def url(cls, value, info):
        if not value:
            return value
        parsed = urlsplit(value)
        if (
            parsed.scheme not in ("https", "http")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError("请填写完整的 HTTP 或 HTTPS 地址")
        return value


class Submission(BaseModel):
    submission: UUID
    fields: Fields
    draft: ticket_drafts.DraftSubmission | None = None


class EnvironmentSave(accounts.LoginSubmission):
    environment: Environment
    revision: int = Field(default=0, ge=0)
    removed: list[tuple[str, str]] = Field(default_factory=list, max_length=accounts.LIMIT)


class Login(BaseModel):
    username: Annotated[str, StringConstraints(max_length=64)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=256)]


class SubmitterAccount(Login):
    roleId: Annotated[int, Field(gt=0)] | None = None
    displayName: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    password: Annotated[str, StringConstraints(min_length=8, max_length=256)]


class RoleInput(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    menus: list[str] = Field(max_length=len(roles.MENUS))


class AccountRole(BaseModel):
    roleId: int = Field(gt=0)


class AssignSubmitter(BaseModel):
    accountId: Annotated[int, Field(gt=0)] | None


class SubmitterState(BaseModel):
    enabled: bool


class PasswordReset(BaseModel):
    password: SecretStr = Field(min_length=8, max_length=256)


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    displayName: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    currentPassword: SecretStr = Field(min_length=1, max_length=256)
    newPassword: SecretStr = Field(min_length=8, max_length=256)


class RetryRequest(BaseModel):
    requestId: UUID


ManualRemark = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]


class ManualCaseTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    version: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class ManualCaseDecision(ManualCaseTarget):
    action: Literal["pass", "revoke"]
    remark: ManualRemark = ""


class ManualPassBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cases: list[ManualCaseTarget] = Field(min_length=1, max_length=10000)
    remark: ManualRemark = ""


class ManualExecution(RetryRequest):
    mode: Literal["new", "continue", "retry-smoke"] = "new"
    target: Annotated[str, StringConstraints(pattern=r"^[btm][1-9]\d*@\d+-\d+$", max_length=64)] | None = None


class ReviewSubmission(RetryRequest):
    model_config = {"extra": "forbid"}


ReplyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]


class TextReply(RetryRequest):
    versionId: int = Field(gt=0)
    questionId: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
    text: ReplyText


class TextReplyEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    versionId: int = Field(gt=0)
    revision: int = Field(ge=0)
    text: ReplyText


class StopRequest(BaseModel):
    queuedOnly: bool = False
    target: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class ChatExecutionRequest(RetryRequest):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]


class ChatExecutionControl(BaseModel):
    operation: Literal["steer", "interrupt", "approve"]
    text: Annotated[str, StringConstraints(strip_whitespace=True, max_length=8000)] = ""
    approvalId: Annotated[str, StringConstraints(max_length=256)] = ""
    accept: bool = False

    @model_validator(mode="after")
    def control_fields(self):
        if self.operation == "steer" and not self.text:
            raise ValueError("请填写要补充的说明。")
        if self.operation == "approve" and not self.approvalId:
            raise ValueError("请指定待确认的操作。")
        return self


class ReplyUpload(RetryRequest):
    fields: MaterialFields = Field(default_factory=MaterialFields)


class CaseRunRequest(RetryRequest):
    preparationOnly: bool = False
    mode: Literal["design", "execute"]
    caseIds: Annotated[
        list[Annotated[str, StringConstraints(min_length=1, max_length=256)]],
        Field(max_length=10000),
    ] = []


class PreparationRetryRequest(RetryRequest):
    codes: Annotated[
        list[Annotated[str, StringConstraints(min_length=1, max_length=256)]],
        Field(min_length=1, max_length=1000),
    ]


def same_origin(request: Request):
    origin = request.headers.get("origin")
    if (
        request.headers.get("x-qa-client") != "workspace"
        or (origin and origin != str(request.base_url).rstrip("/"))
        or request.headers.get("sec-fetch-site") == "cross-site"
    ):
        raise HTTPException(403, "请从当前工作区操作")


def require_user(request: Request):
    user = request.app.state.auth.user(request.cookies.get(COOKIE))
    if not user:
        raise HTTPException(401, "请登录平台")
    return user


def require_member(user=Depends(require_user)):
    if user["role"] != "submitter":
        raise HTTPException(403, "此账号不使用成员账号设置")


def require_chat_executor(user=Depends(require_user)):
    if user["role"] != "superadmin":
        raise HTTPException(403, "小测执行模式仅限超级管理员。")


def require_workspace_menu(request: Request, user=Depends(require_user)):
    path = request.scope["route"].path
    # FastAPI can expose the child router's template without the parent's /api prefix.
    if not path.startswith("/api/") and request.url.path.startswith("/api/"):
        path = "/api" + path
    params = request.path_params
    menus = roles.route_menus(path, request.method, params.get("kind"))
    if user["role"] == "superadmin" or roles.allowed(user, *menus):
        return
    personal_route = (
        request.method == "GET" and path in roles.PERSONAL_TICKET_READS
        or request.method == "POST" and path in roles.PERSONAL_DEFECT_POSTS
    )
    if personal_route and roles.allowed(user, "my-tickets"):
        try:
            ticket_id = int(params.get("ticket_id", params.get("tid")))
        except (TypeError, ValueError):
            ticket_id = 0
        if 0 < ticket_id < 2**63:
            with closing(request.app.state.store.connect()) as db:
                if submitters.owns(db, user["id"], ticket_id):
                    return
        raise HTTPException(404, "提测单不存在")
    raise HTTPException(403, "账号的角色未获此菜单权限")


def require_personal_list(user=Depends(require_user)):
    if user["role"] != "submitter" or not roles.allowed(user, "my-tickets"):
        raise HTTPException(403, "账号的角色未获我的提测权限")
    return user


def require_draft_user(user=Depends(require_user)):
    if not roles.allowed(user, "tickets", "my-tickets"):
        raise HTTPException(403, "账号的角色未获提测权限")
    return user


def require_inbox(user=Depends(require_user)):
    if user["role"] != "submitter" or not roles.allowed(user, "notifications"):
        raise HTTPException(403, "账号的角色未获消息通知权限")
    return user


def ticket_member(ticket_id: int, request: Request, user=Depends(require_user)):
    if not roles.allowed(user, "tickets"):
        if not roles.allowed(user, *roles.PERSONAL):
            raise HTTPException(403, "账号的角色未获需求答疑权限")
        with closing(request.app.state.store.connect()) as db:
            if not submitters.owns(db, user["id"], ticket_id):
                raise HTTPException(404, "提测单不存在")
    return user


def create_app(directory=None, start_runner=True, *, lan_host: str | None = None):
    @asynccontextmanager
    async def lifespan(app):
        store = Store(
            Path(directory or os.getenv("CHUANGLIAN_DATA_DIR", ROOT / ".runtime"))
        )
        app.state.defect_analysis = defect_analysis.AnalysisService()
        app.state.delivery_selection = delivery_selection.SelectionService()
        app.state.issue_intake = issue_intake.IssueIntakeService()
        await run_in_threadpool(data_budget.recover, store)
        await run_in_threadpool(delivery_selection.recover, store)
        await run_in_threadpool(issue_intake.recover, store)
        runner = Runner(store)
        await run_in_threadpool(import_history, store)
        await run_in_threadpool(restore_review_confirmations, store)
        app.state.auth = AdminAuth(store)
        app.state.store, app.state.runner = store, runner
        app.state.feed = changes.Feed(store,runner)
        chat = app.state.ticket_chat = ticket_chat.TicketChat(store, TicketCodexChat(store))
        await run_in_threadpool(chat.recover)
        execution_chat = app.state.execution_chat = chat_execution.ExecutionChat(store, runner)
        await run_in_threadpool(execution_chat.recover)
        tasks = [asyncio.create_task(app.state.feed.watch())]
        if start_runner:
            tasks.extend((asyncio.create_task(runner.serve()), asyncio.create_task(chat.serve())))
        try:
            yield
        finally:
            await execution_chat.close()
            await app.state.delivery_selection.close()
            await app.state.issue_intake.close()
            for task in tasks:
                task.cancel()
            for task in tasks:
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="创联教育自动化测试平台", version="0.1.0", lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        message = exc.errors()[0]["msg"].removeprefix("Value error, ")
        return JSONResponse({"detail": message}, status_code=422)

    allowed_hosts = ["localhost", "127.0.0.1", "[::1]", "testserver"]
    if lan_host:
        allowed_hosts.append(lan_host)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    @app.middleware("http")
    async def private_responses(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "private, no-store"
        return response

    @app.get("/api/auth/session")
    def session(request: Request):
        return {"user": request.app.state.auth.user(request.cookies.get(COOKIE))}

    @app.post("/api/auth/login", dependencies=[Depends(same_origin)])
    def login(body: Login, request: Request, response: Response):
        auth = request.app.state.auth
        try:
            token = auth.login(
                body.username,
                body.password,
                request.client.host if request.client else "local",
            )
        except TooManyAttempts as exc:
            raise HTTPException(429, "尝试次数过多，请在 5 分钟后重试") from exc
        if not token:
            raise HTTPException(401, "账号或密码错误")
        auth.logout(request.cookies.get(COOKIE))
        response.set_cookie(
            COOKIE,
            token,
            max_age=LIFETIME,
            httponly=True,
            secure=request.url.scheme == "https",
            samesite="strict",
            path="/api",
        )
        return {"user": auth.user(token)}

    @app.post("/api/auth/logout", dependencies=[Depends(same_origin)])
    def logout(request: Request, response: Response):
        request.app.state.auth.logout(request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE, path="/api", httponly=True, samesite="strict")
        return {"user": None}

    @app.patch("/api/auth/profile", dependencies=[Depends(same_origin), Depends(require_member)])
    def update_profile(body: ProfileUpdate, request: Request):
        try:
            request.app.state.auth.update_profile(request.cookies[COOKIE], body.displayName)
        except InactiveSession as exc:
            raise HTTPException(401, "请登录平台") from exc
        return {"displayName": body.displayName}

    @app.post("/api/auth/password", dependencies=[Depends(same_origin), Depends(require_member)])
    def change_password(body: PasswordChange, request: Request, response: Response):
        try:
            request.app.state.auth.change_password(
                request.cookies[COOKIE], body.currentPassword.get_secret_value(), body.newPassword.get_secret_value(),
            )
        except InactiveSession as exc:
            raise HTTPException(401, "请登录平台") from exc
        except TooManyAttempts as exc:
            raise HTTPException(429, "尝试次数过多，请在 5 分钟后重试") from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        response.delete_cookie(COOKIE, path="/api", httponly=True, samesite="strict")
        return {"changed": True}

    api = APIRouter(prefix="/api", dependencies=[Depends(require_workspace_menu)])

    account_api = APIRouter(prefix="/api")

    @api.get("/submitters")
    def list_submitters(request: Request, user=Depends(require_user)):
        with closing(request.app.state.store.connect()) as db:
            return submitters.listing(db, user)

    @api.get("/submitter-options")
    def submitter_options(request: Request):
        with closing(request.app.state.store.connect()) as db:
            return submitters.options(db)

    @api.post("/submitters", status_code=201, dependencies=[Depends(same_origin)])
    def create_submitter(body: SubmitterAccount, request: Request, user=Depends(require_user)):
        try:
            return submitters.create(request.app.state.store, user, body.username, body.displayName,
                                     body.password, body.roleId, password_hash)
        except KeyError as exc:
            raise HTTPException(404, "角色不存在") from exc
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.put("/submitters/{account_id}/role", dependencies=[Depends(same_origin)])
    def account_role(account_id: int, body: AccountRole, request: Request, user=Depends(require_user)):
        try:
            with quality.transaction(request.app.state.store, True) as db:
                return roles.assign(db, user, account_id, body.roleId)
        except KeyError as exc:
            raise HTTPException(404, "账号或角色不存在") from exc
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc

    @api.put("/submitters/{account_id}/state", dependencies=[Depends(same_origin)])
    def set_submitter_state(account_id: int, body: SubmitterState, request: Request, user=Depends(require_user)):
        try:
            with quality.transaction(request.app.state.store, True) as db:
                role = roles.account_role(db, account_id)
                roles.assert_manage(db, user, "accounts", role["menus"])
                db.execute("UPDATE submitter_accounts SET enabled=? WHERE id=?", (body.enabled, account_id))
                if not body.enabled:
                    db.execute("DELETE FROM submitter_sessions WHERE account_id=?", (account_id,))
        except KeyError as exc:
            raise HTTPException(404, "账号不存在") from exc
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        return {"enabled": body.enabled}

    @api.put("/submitters/{account_id}/password", dependencies=[Depends(same_origin)])
    def reset_submitter_password(account_id: int, body: PasswordReset, request: Request, user=Depends(require_user)):
        try:
            submitters.reset_password(
                request.app.state.store, user, account_id, body.password.get_secret_value(), password_hash,
            )
        except KeyError as exc:
            raise HTTPException(404, "账号不存在") from exc
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        return {"reset": True}

    @api.get("/roles")
    def list_roles(request: Request, user=Depends(require_user)):
        with quality.transaction(request.app.state.store) as db:
            return {"roles": roles.listing(db, user), "menus": roles.MENUS}

    @api.post("/roles", status_code=201, dependencies=[Depends(same_origin)])
    @api.put("/roles/{role_id}", dependencies=[Depends(same_origin)])
    def save_role(body: RoleInput, request: Request, role_id: int | None = None, user=Depends(require_user)):
        try:
            with quality.transaction(request.app.state.store, True) as db:
                return roles.save(db, user, body.name, body.menus, role_id)
        except KeyError as exc:
            raise HTTPException(404, "角色不存在") from exc
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.put("/tickets/{ticket_id}/submitter", dependencies=[Depends(same_origin)])
    def assign_submitter(ticket_id: int, body: AssignSubmitter, request: Request):
        try:
            with quality.transaction(request.app.state.store, True) as db:
                return {"submitter": submitters.assign(db, ticket_id, body.accountId, now())}
        except KeyError as exc:
            raise HTTPException(404, "提测单不存在") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @account_api.get("/submitter/tickets")
    def my_tickets(
        request: Request,
        page: Annotated[int, Query(ge=1)] = 1,
        size: Annotated[int, Query(ge=1, le=100)] = 20,
        q: Annotated[str, Query(max_length=256)] = "",
        status: workspace_read.TicketStatusFilter | None = None,
        include_progress: bool = False,
        include_drafts: bool = False,
        user=Depends(require_personal_list),
    ):
        return workspace_read.tickets(
            request.app.state.store, page, size, q, status, False,
            include_progress=include_progress, submitter_id=user["id"],
            draft_principal=ticket_drafts.principal(user) if include_drafts else None,
        )

    def draft_action(action, *args):
        try:
            return action(*args)
        except KeyError as exc:
            raise HTTPException(404, "草稿或附件不存在") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @account_api.get("/ticket-drafts/{draft_id}")
    def read_draft(draft_id: UUID, request: Request, user=Depends(require_draft_user)):
        return draft_action(ticket_drafts.read, request.app.state.store, ticket_drafts.principal(user), str(draft_id))

    @account_api.put("/ticket-drafts/{draft_id}", dependencies=[Depends(same_origin)])
    async def save_draft(draft_id: UUID, request: Request, user=Depends(require_draft_user)):
        body, uploads = await submission_body(request, ticket_drafts.SaveDraft, allow_accounts=False)
        return await run_in_threadpool(draft_action, ticket_drafts.save, request.app.state.store, user,
                                       str(draft_id), body, uploads)

    @account_api.delete("/ticket-drafts/{draft_id}", dependencies=[Depends(same_origin)])
    def delete_draft(draft_id: UUID, revision: Annotated[int, Query(gt=0)], request: Request,
                     user=Depends(require_draft_user)):
        draft_action(ticket_drafts.drop, request.app.state.store, ticket_drafts.principal(user), str(draft_id), revision)
        return {"deleted": True}

    @account_api.get("/ticket-drafts/{draft_id}/attachments/{file_id}")
    def download_draft(draft_id: UUID, file_id: UUID, request: Request, user=Depends(require_draft_user)):
        name, data = draft_action(ticket_drafts.attachment, request.app.state.store,
                                  ticket_drafts.principal(user), str(draft_id), str(file_id))
        return Response(data, media_type="application/octet-stream", headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        })

    @account_api.get("/submitter/submission-options", dependencies=[Depends(require_personal_list)])
    def submission_options(request: Request):
        return workspace_read.submission_options(request.app.state.store)

    @account_api.get("/submitter/products/{product_id}/version-names", dependencies=[Depends(require_personal_list)])
    def submitter_versions(product_id: int, request: Request):
        try:
            with quality.transaction(request.app.state.store) as db:
                workspace_read.submission_product(db, product_id)
                return [row[0] for row in db.execute(
                    "SELECT name FROM product_versions WHERE product_id=? ORDER BY id DESC", (product_id,),
                )]
        except KeyError as exc:
            raise HTTPException(404, "产品不存在或已停用") from exc

    @account_api.get("/submitter/products/{product_id}/suites", dependencies=[Depends(require_personal_list)])
    def submitter_suites(product_id: int, request: Request):
        try:
            with quality.transaction(request.app.state.store) as db:
                workspace_read.submission_product(db, product_id)
                return quality.suite_options(db, product_id)
        except KeyError as exc:
            raise HTTPException(404, "产品不存在或已停用") from exc

    @account_api.post("/submitter/preflight", dependencies=[Depends(require_personal_list), Depends(same_origin)])
    def submitter_preflight(body: Check, request: Request):
        try:
            result = preflight.inspect(request.app.state.store, request.app.state.runner, body.model_dump())
        except (KeyError, ValueError, TypeError) as exc:
            raise HTTPException(409, str(exc)) from exc
        for check in result["checks"]:
            check.pop("href", None)
        return {key: result[key] for key in ("ok", "checks")}

    @account_api.post("/submitter/tickets", status_code=201, dependencies=[Depends(same_origin)])
    async def submit_mine(request: Request, user=Depends(require_personal_list)):
        body, uploads = await submission_body(request, Submission)
        fields = body.fields.model_dump(mode="json", exclude_none=True)
        if fields.get("attachmentIds"):
            raise HTTPException(422, "请上传本次提测所需附件")
        fields.update(owner=user["displayName"], submitterId=user["id"])
        row = await persist_submission(request, body, fields, uploads, user)
        return {"ticket": {key: row[key] for key in ("id", "title", "project", "version", "owner", "status", "created", "updated")}}

    @account_api.get("/submitter/tickets/{ticket_id}")
    def my_ticket(ticket_id: int, request: Request, user=Depends(require_user)):
        if user["role"] != "submitter" or not roles.allowed(user, *roles.PERSONAL):
            raise HTTPException(403, "账号的角色未获我的提测权限")
        with quality.transaction(request.app.state.store) as db:
            if not submitters.owns(db, user["id"], ticket_id):
                raise HTTPException(404, "提测单不存在")
            row = db.execute("SELECT " + workspace_read.SUMMARY + " FROM tickets WHERE id=?", (ticket_id,)).fetchone()
            info = workspace_read.dispatch.summaries(db).get(ticket_id) if row["status"] in ("queued","running") else None
            ticket = quality.ticket_row(db, ticket_id)
            return dict(row) | {
                "dispatch": {**info, "blocker": None} if info else None,
                "requirementQa": requirement_qa.list_states(db, [ticket_id]).get(ticket_id),
                "reviewPreflight": review_preflight.pending(ticket),
                "dataPreparation": data_preparation.summary(db, ticket_id),
                "preparationScope": data_preparation.report_scope(db, ticket_id),
            }

    @account_api.get("/submitter/notifications")
    def my_notifications(request: Request, user=Depends(require_inbox)):
        with quality.transaction(request.app.state.store) as db:
            return submitters.inbox(db, user["id"])

    @account_api.post("/submitter/notifications/{notice_id}/read", dependencies=[Depends(same_origin)])
    def read_notification(notice_id: int, request: Request, kind: Literal["questions", "preflight", "data", "budget"] = "questions",
                          user=Depends(require_inbox)):
        with quality.transaction(request.app.state.store, True) as db:
            if not submitters.mark_read(db, user["id"], notice_id, now(), kind):
                raise HTTPException(404, "消息不存在")
        return {"read": True}

    @account_api.post("/tickets/{ticket_id}/review-preflight", status_code=202, dependencies=[Depends(same_origin)])
    def retry_review_preflight(ticket_id: int, body: ReviewPreflightRetry, request: Request, user=Depends(require_user)):
        try:
            with quality.transaction(request.app.state.store, True) as db:
                menus = roles.current_permissions(db, user)
                if "tickets" not in menus:
                    if not menus.intersection(roles.PERSONAL):
                        raise HTTPException(403, "账号的角色未获提测权限")
                    if not submitters.owns(db, user["id"], ticket_id):
                        raise KeyError(ticket_id)
                review_preflight.retry(db, quality.ticket_row(db, ticket_id), body.revision, body.manual)
        except KeyError:
            raise HTTPException(404, "提测单不存在") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"queued": True}

    @account_api.get("/tickets/{ticket_id}/data-budgets", dependencies=[Depends(ticket_member)])
    def data_budget_list(ticket_id: int, request: Request):
        with quality.transaction(request.app.state.store) as db:
            if not db.execute("SELECT 1 FROM tickets WHERE id=?", (ticket_id,)).fetchone():
                raise HTTPException(404, "提测单不存在")
            return data_budget.listing(db, ticket_id)

    @account_api.post("/tickets/{ticket_id}/data-budgets/{budget_id}/decision",
                      dependencies=[Depends(same_origin)])
    def data_budget_decision(ticket_id: int, budget_id: str, body: BudgetDecision, request: Request,
                             user=Depends(ticket_member)):
        try:
            with quality.transaction(request.app.state.store, True) as db:
                data_budget.decide(db, ticket_id, budget_id, user.get("username") or str(user["id"]),
                                   body.decision, body.ceiling)
            return {"saved": True}
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @account_api.post("/tickets/{ticket_id}/data-budgets/{budget_id}/operations/{operation_id}/reconcile",
                      dependencies=[Depends(same_origin)])
    def data_budget_reconcile(ticket_id: int, budget_id: str, operation_id: str, body: BudgetReconciliation,
                              request: Request, user=Depends(ticket_member)):
        try:
            with quality.transaction(request.app.state.store, True) as db:
                data_budget.manual_reconcile(db, ticket_id, budget_id, operation_id,
                                             user.get("username") or str(user["id"]),
                                             body.created, body.verified, body.note)
            return {"saved": True}
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @account_api.put("/tickets/{ticket_id}/data-preparation", dependencies=[Depends(same_origin), Depends(ticket_member)])
    def save_preparation_batch(ticket_id: int, body: PreparationBatch, request: Request):
        try:
            with quality.transaction(request.app.state.store, True) as db:
                data_preparation.supplement_many(db, ticket_id, body.notes, body.replace)
            return {"saved": len(body.notes)}
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @account_api.put("/tickets/{ticket_id}/data-preparation/{code}", dependencies=[Depends(same_origin), Depends(ticket_member)])
    def save_preparation_note(ticket_id: int, code: str, body: PreparationNote, request: Request):
        try:
            with quality.transaction(request.app.state.store, True) as db:
                data_preparation.supplement(db, ticket_id, code, body.note)
            return {"saved": True}
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @account_api.post("/tickets/{ticket_id}/data-preparation/{code}/retry", status_code=202,
                      dependencies=[Depends(same_origin), Depends(ticket_member)])
    def retry_blocked_preparation(ticket_id: int, code: str, body: RetryRequest, request: Request,
                                  user=Depends(require_user)):
        try:
            return data_preparation.retry_blocked(
                request.app.state.store, ticket_id, code, body.requestId,
                user.get("displayName") or user.get("username") or "QA",
            )
        except KeyError:
            raise HTTPException(404, "用例不存在") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @account_api.post("/tickets/{ticket_id}/data-preparation/retry", status_code=202,
                      dependencies=[Depends(same_origin), Depends(ticket_member)])
    def retry_blocked_preparations(ticket_id: int, body: PreparationRetryRequest, request: Request,
                                   user=Depends(require_user)):
        try:
            runs = data_preparation.retry_blocked_many(
                request.app.state.store, ticket_id, body.codes, body.requestId,
                user.get("displayName") or user.get("username") or "QA",
            )
            return {"runs": runs, "count": len(runs)}
        except KeyError:
            raise HTTPException(404, "用例不存在") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @account_api.get("/tickets/{ticket_id}/data-preparation", dependencies=[Depends(ticket_member)])
    def prepared_ticket_data(ticket_id: int, request: Request, state: Literal["preparing", "ready", "blocked"] = "blocked",
                             page: Annotated[int, Query(ge=1)] = 1, size: Annotated[int, Query(ge=1, le=30)] = 12):
        with quality.transaction(request.app.state.store) as db:
            if not db.execute("SELECT 1 FROM tickets WHERE id=?", (ticket_id,)).fetchone():
                raise HTTPException(404, "提测单不存在")
            return data_preparation.details(db, ticket_id, state, page, size)

    @api.get("/workspace")
    def workspace(request: Request, legacy: bool = False, user=Depends(require_user)):
        if not legacy:
            return {
                "platform": "chuanglian-qa",
                "resources": ["dashboard", "tickets", "catalog", "runner", "changes"],
            }
        if user["role"] != "superadmin":
            raise HTTPException(403, "限超级管理员操作")
        return {
            "tickets": request.app.state.store.all(),
            "catalog": request.app.state.store.catalog(),
            "runner": request.app.state.runner.info,
            "platform": "chuanglian-qa",
        }

    @api.get("/dashboard")
    def get_dashboard(request: Request):
        return workspace_read.dashboard(request.app.state.store)

    @api.get("/stage-usage")
    def get_stage_usage(
        request: Request,
        days: Annotated[int, Query(ge=1, le=3650)] = 30,
        ticket_id: Annotated[int | None, Query(ge=1)] = None,
    ):
        return stage_usage.summary(request.app.state.store, days=days, ticket_id=ticket_id)

    @api.get("/stage-usage/export.csv")
    def export_stage_usage(
        request: Request,
        days: Annotated[int, Query(ge=1, le=3650)] = 30,
        ticket_id: Annotated[int | None, Query(ge=1)] = None,
    ):
        return Response(
            content=stage_usage.export_csv(request.app.state.store, days=days, ticket_id=ticket_id),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": "attachment; filename=stage-usage.csv"},
        )

    async def chat_history(ticket_id, request, user, before, *, personal=False):
        chat = request.app.state.ticket_chat
        try:
            result = await run_in_threadpool(ticket_chat.history, chat.store, ticket_id, user, before, personal=personal)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        except KeyError:
            raise HTTPException(404, "提测单不存在") from None
        return result | {"unavailable": await chat.codex.unavailable(), "executor": chat_executor.NAME}

    async def queue_chat(ticket_id, request, user, *, personal=False):
        chat = request.app.state.ticket_chat
        try:
            await run_in_threadpool(ticket_chat.verify_access, chat.store, ticket_id, user, personal=personal)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        except KeyError:
            raise HTTPException(404, "提测单不存在") from None
        try:
            body, images = await read_message(request)
        except ValidationError:
            raise HTTPException(422, "消息格式无效，文字最多 4000 字") from None
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from None
        try:
            turn = await run_in_threadpool(ticket_chat.enqueue, chat.store, ticket_id, user,
                                           str(body.requestId), body.question, await chat.codex.unavailable(),
                                           images=images, personal=personal)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        except KeyError:
            raise HTTPException(404, "提测单不存在") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except ticket_chat.ChatConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except ChatUnavailable as exc:
            raise HTTPException(503, str(exc)) from None
        chat.wake.set()
        return turn

    def chat_image_response(ticket_id, image_id, request, user, *, personal=False):
        try:
            data, media = ticket_chat.image_data(request.app.state.store, ticket_id, image_id, user, personal=personal)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        except KeyError:
            raise HTTPException(404, "图片不存在") from None
        return Response(data, media_type=media, headers={"X-Content-Type-Options": "nosniff"})

    @account_api.get("/tickets/{ticket_id}/ai-chat")
    async def read_ticket_chat(ticket_id: int, request: Request,
                               before: Annotated[int | None, Query(gt=0)] = None, user=Depends(require_user)):
        return await chat_history(ticket_id, request, user, before)

    @account_api.post("/tickets/{ticket_id}/ai-chat", status_code=202, dependencies=[Depends(same_origin)])
    async def send_ticket_chat(ticket_id: int, request: Request, user=Depends(require_user)):
        return await queue_chat(ticket_id, request, user)

    @account_api.get("/tickets/{ticket_id}/ai-chat/images/{image_id}")
    def ticket_chat_image(ticket_id: int, image_id: int, request: Request, user=Depends(require_user)):
        return chat_image_response(ticket_id, image_id, request, user)

    @account_api.get("/tickets/{ticket_id}/ai-chat/execution", dependencies=[Depends(require_chat_executor)])
    def read_execution_chat(ticket_id: int, request: Request):
        try:
            return request.app.state.execution_chat.history(ticket_id)
        except KeyError:
            raise HTTPException(404, "提测单不存在") from None

    @account_api.post("/tickets/{ticket_id}/ai-chat/execution", status_code=202,
                      dependencies=[Depends(same_origin), Depends(require_chat_executor)])
    async def start_execution_chat(ticket_id: int, body: ChatExecutionRequest, request: Request):
        try:
            return await request.app.state.execution_chat.start(ticket_id, str(body.requestId), body.text)
        except KeyError:
            raise HTTPException(404, "提测单不存在") from None
        except chat_execution.TaskConflict as exc:
            raise HTTPException(409, str(exc)) from None

    @account_api.post("/tickets/{ticket_id}/ai-chat/execution/{turn_id}/control",
                      dependencies=[Depends(same_origin), Depends(require_chat_executor)])
    async def control_execution_chat(ticket_id: int, turn_id: int, body: ChatExecutionControl, request: Request):
        try:
            await request.app.state.execution_chat.control(
                ticket_id, turn_id, body.operation, text=body.text, approval_id=body.approvalId, accept=body.accept)
        except (chat_execution.TaskConflict, OSError, TimeoutError) as exc:
            raise HTTPException(409, str(exc) or "当前无法向执行器发送请求。") from None
        return {"ok": True}

    @account_api.get("/submitter/tickets/{ticket_id}/ai-chat")
    async def read_personal_chat(ticket_id: int, request: Request,
                                 before: Annotated[int | None, Query(gt=0)] = None, user=Depends(require_personal_list)):
        return await chat_history(ticket_id, request, user, before, personal=True)

    @account_api.post("/submitter/tickets/{ticket_id}/ai-chat", status_code=202, dependencies=[Depends(same_origin)])
    async def send_personal_chat(ticket_id: int, request: Request, user=Depends(require_personal_list)):
        return await queue_chat(ticket_id, request, user, personal=True)

    @account_api.get("/submitter/tickets/{ticket_id}/ai-chat/images/{image_id}")
    def personal_chat_image(ticket_id: int, image_id: int, request: Request, user=Depends(require_personal_list)):
        return chat_image_response(ticket_id, image_id, request, user, personal=True)

    @api.get("/tickets")
    def list_tickets(
        request: Request,
        page: Annotated[int, Query(ge=1)] = 1,
        size: Annotated[int, Query(ge=1, le=100)] = 10,
        q: Annotated[str, Query(max_length=256)] = "",
        status: workspace_read.TicketStatusFilter | None = None,
        reports: bool = False,
        include_progress: bool = False,
        include_acceptance: bool = False,
        include_drafts: bool = False,
        product_id: Annotated[int | None, Query(gt=0)] = None,
        version: Annotated[str | None, Query(min_length=1, max_length=80)] = None,
        user=Depends(require_user),
    ):
        if not roles.allowed(user, "tickets", "home", "case-list", "defect-list") and product_id is None:
            raise HTTPException(403, "请从产品页面查看关联提测")
        return workspace_read.tickets(
            request.app.state.store, page, size, q, status, reports,
            product_id=product_id, version=version, include_progress=include_progress and roles.allowed(user, "tickets"),
            include_acceptance=include_acceptance,
            draft_principal=ticket_drafts.principal(user) if include_drafts and roles.allowed(user, "tickets") else None,
        )

    @api.get("/products/{product_id}/datasets")
    def list_product_datasets(product_id: int, request: Request):
        with quality.transaction(request.app.state.store) as db:
            try:
                return product_datasets.list_datasets(db, product_id)
            except KeyError:
                raise HTTPException(404, "产品不存在") from None

    def save_product_dataset(request, product_id, body, dataset_id=None):
        with quality.transaction(request.app.state.store, True) as db:
            try:
                return product_datasets.save(db, product_id, body, dataset_id)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc

    @api.post("/products/{product_id}/datasets", status_code=201, dependencies=[Depends(same_origin)])
    def add_product_dataset(product_id: int, body: product_datasets.DatasetInput, request: Request):
        return save_product_dataset(request, product_id, body)

    @api.put("/products/{product_id}/datasets/{dataset_id}", dependencies=[Depends(same_origin)])
    def edit_product_dataset(product_id: int, dataset_id: int, body: product_datasets.DatasetInput, request: Request):
        return save_product_dataset(request, product_id, body, dataset_id)

    def api_library_admin(user=Depends(require_user)):
        if user["role"] != "superadmin":
            raise HTTPException(403, "接口授权、审核和试运行仅限超级管理员")
        return user

    def library_action(request, action, *args):
        try:
            with quality.transaction(request.app.state.store, True) as db:
                return action(db, *args)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.get("/products/{product_id}/api-data")
    def get_api_data(product_id: int, request: Request):
        def read(db):
            return {"documents": api_data_library.documents(db, product_id),
                    "capabilities": api_data_library.capabilities(db, product_id),
                    "auth": api_data_library.auth_status(db, product_id), "locks": api_data_library.locks(db, product_id)}
        return library_action(request, read)

    @api.post("/products/{product_id}/api-data/documents/link", dependencies=[Depends(same_origin)])
    def add_api_link(product_id: int, body: LibraryLink, request: Request, user=Depends(require_user)):
        return library_action(request, api_data_library.add_document, request.app.state.store.vault,
                              product_id, body.name, body.reference, b"", user["username"])

    @api.post("/products/{product_id}/api-data/documents", dependencies=[Depends(same_origin)])
    async def upload_api_document(product_id: int, request: Request, user=Depends(require_user)):
        async def bounded():
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > 5 * 1024 * 1024 + 65536:
                    raise MultiPartException("接口文档不能超过 5 MB")
                yield chunk
        try:
            form = await MultiPartParser(request.headers, bounded(), max_files=1, max_fields=0).parse()
            try:
                file = form.get("file")
                if not isinstance(file, UploadFile) or not file.filename:
                    raise ValueError("请选择接口文档")
                data = await file.read(5 * 1024 * 1024 + 1)
                return await run_in_threadpool(library_action, request, api_data_library.add_document,
                    request.app.state.store.vault, product_id, file.filename, "", data, user["username"])
            finally:
                await form.close()
        except (ValueError, MultiPartException) as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.post("/products/{product_id}/api-data/capabilities", dependencies=[Depends(same_origin)])
    def add_api_capability(product_id: int, body: api_data_library.CapabilityInput, request: Request,
                           user=Depends(api_library_admin)):
        return library_action(request, api_data_library.save, product_id, body, user["username"])

    @api.put("/products/{product_id}/api-data/capabilities/{cid}", dependencies=[Depends(same_origin)])
    def edit_api_capability(product_id: int, cid: int, body: api_data_library.CapabilityInput, request: Request,
                            user=Depends(api_library_admin)):
        return library_action(request, api_data_library.save, product_id, body, user["username"], cid)

    @api.post("/products/{product_id}/api-data/capabilities/{cid}/approve", dependencies=[Depends(same_origin)])
    def approve_api_capability(product_id: int, cid: int, body: LibraryApproval, request: Request,
                               user=Depends(api_library_admin)):
        return library_action(request, api_data_library.approve, product_id, cid, body.revision, user["username"])

    @api.get("/products/{product_id}/api-data/capabilities/{cid}/versions")
    def api_capability_versions(product_id: int, cid: int, request: Request):
        return library_action(request, api_data_library.versions, product_id, cid)

    @api.put("/products/{product_id}/api-data/auth", dependencies=[Depends(same_origin)])
    def save_api_auth(product_id: int, body: LibraryAuth, request: Request, user=Depends(api_library_admin)):
        library_action(request, api_data_library.auth_save, request.app.state.store.vault, product_id,
                       body.environmentId, body.mode, body.value.get_secret_value())
        return {"saved": True}

    @api.post("/products/{product_id}/api-data/capabilities/{cid}/query", dependencies=[Depends(same_origin)])
    async def query_api_capability(product_id: int, cid: int, body: LibraryQuery, request: Request,
                                   user=Depends(api_library_admin)):
        try:
            return await run_in_threadpool(api_data_library.test_query, request.app.state.store, product_id, cid, body.params)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.post("/products/{product_id}/api-data/locks/{lock_id}/resolve", dependencies=[Depends(same_origin)])
    def resolve_api_lock(product_id: int, lock_id: int, body: LibraryResolution, request: Request,
                         user=Depends(api_library_admin)):
        library_action(request, api_data_library.resolve_lock, product_id, lock_id, user["username"], body.note)
        return {"saved": True}

    @api.get("/products/{product_id}/api-data/recorder")
    def download_api_recorder(product_id: int, request: Request):
        library_action(request, api_data_library.product_exists, product_id)
        return FileResponse(ROOT / "backend/assets/qa_capture_api.py", media_type="text/x-python",
                            filename="qa_capture_api.py")

    @api.get("/products/{product_id}/api-data/documents/{doc_id}/file")
    def download_api_document(product_id: int, doc_id: int, request: Request):
        name, content = library_action(request, api_data_library.document_content,
                                       request.app.state.store.vault, product_id, doc_id)
        return Response(content, media_type="application/octet-stream",
                        headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
                                 "X-Content-Type-Options": "nosniff"})

    @api.post("/products/{product_id}/api-data/capabilities/{cid}/actions/{aid}/resolve", dependencies=[Depends(same_origin)])
    def resolve_api_action(product_id: int, cid: int, aid: int, body: LibraryResolution, request: Request,
                           user=Depends(api_library_admin)):
        library_action(request, api_data_library.resolve_action, product_id, cid, aid, user["username"], body.note)
        return {"saved": True}

    @api.get("/products/{product_id}/api-data/capabilities/{cid}/actions")
    def api_action_history(product_id: int, cid: int, request: Request):
        return library_action(request, api_data_library.action_history, product_id, cid)

    @api.post("/products/{product_id}/api-data/capabilities/{cid}/actions/{action}", dependencies=[Depends(same_origin)])
    async def api_capability_action(product_id: int, cid: int, action: str, body: LibraryAction, request: Request,
                                    user=Depends(api_library_admin)):
        try:
            return await run_in_threadpool(api_data_library.mutate, request.app.state.store, product_id, cid,
                                           action, body.params, body.recordId, user["username"])
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.get("/products/{product_id}/versions")
    def get_product_versions(
        request: Request,
        product_id: int,
        page: Annotated[int, Query(ge=1)] = 1,
        size: Annotated[int, Query(ge=1, le=100)] = 10,
    ):
        try:
            return workspace_read.product_versions(request.app.state.store, product_id, page, size)
        except KeyError:
            raise HTTPException(404, "产品不存在") from None

    @api.get("/products/{product_id}/version-names")
    def version_names(request: Request, product_id: int):
        with closing(request.app.state.store.connect()) as db:
            return [row[0] for row in db.execute(
                "SELECT name FROM product_versions WHERE product_id=? ORDER BY id DESC", (product_id,)
            )]

    def write_version(request, product_id, body, version_id=None):
        try:
            return request.app.state.store.save_version(product_id, body.version, version_id, getattr(body, "previous", None))
        except MissingEntry:
            raise HTTPException(404, "产品或版本不存在") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.post("/products/{product_id}/versions", status_code=201, dependencies=[Depends(same_origin)])
    def add_version(request: Request, product_id: int, body: NewVersion):
        return write_version(request, product_id, body)

    @api.put("/products/{product_id}/versions/{version_id}", dependencies=[Depends(same_origin)])
    def edit_version(request: Request, product_id: int, version_id: int, body: EditVersion):
        return write_version(request, product_id, body, version_id)

    @api.get("/tickets/{ticket_id}")
    def get_ticket(ticket_id: int, request: Request, user=Depends(require_user)):
        with closing(request.app.state.store.connect()) as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT * FROM tickets WHERE id=?",
                (ticket_id,),
            ).fetchone()
            if not row:
                raise HTTPException(404, "提测单不存在")
            ticket = public(db, row)
            if check := review_preflight.pending(row):
                ticket["reviewPreflight"] = check
            if preparation := data_preparation.summary(db, ticket_id):
                ticket["dataPreparation"] = preparation
                ticket["preparationScope"] = data_preparation.report_scope(db, ticket_id)
            display = workspace_read.ticket_summary(db, ticket_id)
            for key in ("resultSuite", "smokeOutcome", "requirementQa"):
                if display.get(key) is not None:
                    ticket[key] = display[key]
            execution_status = display["status"]
            if execution_status not in ("queued", "running") or display.get("smokeOutcome"):
                ticket["acceptance"] = display["acceptance"]
            if execution_status != ticket["status"]:
                ticket["executionStatus"] = execution_status
            if execution_status in ("running", "queued"):
                if info := workspace_read.dispatch.summaries(db).get(ticket_id):
                    ticket["dispatch"] = info
            if assigned := submitters.owner(db, ticket_id):
                ticket["submitter"] = assigned
            ticket.pop("suiteInputs",None)
            if linked := regression.related(db, ticket_id):
                ticket["relatedRegressions"] = linked
            if ticket.get("accountSource") == "environment" and not ticket.get("sourceTicketId"):
                envs = environment_accounts.selected(db, ticket["projectId"], ticket["productId"], ticket["environmentIds"], enabled=False)
                ticket.update(testEnvironments=envs, target=environment_accounts.ticket_target(ticket, envs))
                ticket.pop("testAccounts", None)
                ticket["testLoginCount"] = sum(e["testLoginCount"] for e in envs)
                ticket["hasTestLogin"] = bool(ticket["testLoginCount"])
            return ticket if roles.allowed(user, "tickets", "case-list", "defect-list") else workspace_read.personal_detail(ticket)

    @api.get("/catalog")
    def get_catalog(
        request: Request,
        kinds: Annotated[list[Kind] | None, Query()] = None,
        counts: bool = False,
        user=Depends(require_user),
    ):
        store = request.app.state.store
        if user["role"] != "superadmin":
            permitted = set()
            if roles.allowed(user, "tickets", "projects", "case-list", "defect-list"):
                permitted.update(("projects", "products", "environments"))
            if roles.allowed(user, "tickets", "agents", "models", "runner"):
                permitted.update(("agents", "models"))
            kinds = [kind for kind in (kinds if kinds is not None else SCHEMAS) if kind in permitted]
        result = store.catalog(kinds)
        if counts and "projects" in result:
            with closing(store.connect()) as db:
                result["projectCounts"] = dict(
                    db.execute(
                        "SELECT json_extract(payload,'$.projectId'),count(*) FROM tickets GROUP BY 1"
                    )
                )
        return result

    @api.get("/runner")
    def get_runner(request: Request, models: bool = False, profiles: bool = False):
        """agentOptions 列出部署机检测到的可执行 Agent，首次检测完成前为 null。"""
        runner = request.app.state.runner
        rows = runner.profile_statuses()
        result = {
            k: v
            for k, v in runner.info.items()
            if k != "engines" and (models or k != "modelOptions")
        }
        result["online"] = any(row["status"] == "ready" for row in rows)
        result["maxParallel"] = workspace_read.dispatch.capacity()
        if models:
            result["localServices"] = [
                agent for agent in ("codex", "zcode", "opencode", "claude", "geminicli")
                if runner.info["engines"].get(f"{agent}/{agent}", {}).get("online")
            ] if runner.info["checkedAt"] else None
        if profiles:
            result["profiles"] = rows
        return result

    @api.post("/runner/check", dependencies=[Depends(same_origin)])
    async def check_runner(request: Request):
        await request.app.state.runner.check()
        return {"checkedAt": request.app.state.runner.info["checkedAt"]}

    @api.post("/models/{provider}/options", dependencies=[Depends(same_origin)])
    def provider_options(provider: str, body: ProviderModelQuery, request: Request):
        """自定义网关未提供模型列表接口时，返回 manualEntryAllowed 供调用方切换为手动输入。"""
        if provider not in providers.SERVICES:
            raise HTTPException(404, "该服务不支持 API Key 模型列表")
        try:
            base = providers.custom_base(body.baseUrl) if provider == "custom" else ""
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        key = body.apiKey.get_secret_value().strip() if body.apiKey else ""
        if not key and body.modelId:
            key = request.app.state.store.model_key(body.modelId, provider, base)
        key = key or providers.environment_key(provider)
        try:
            options = providers.list_models(provider, key, base=base) if key else []
        except providers.ModelListUnsupported:
            return {"configured": True, "models": [], "manualEntryAllowed": True}
        return {"configured": bool(key), "models": options}

    @api.post("/models/{model_id}/verify", dependencies=[Depends(same_origin)])
    def verify_model(model_id: int, request: Request):
        store = request.app.state.store
        with closing(store.connect()) as db:
            model = db.execute("SELECT * FROM models WHERE id=? AND deleted=0", (model_id,)).fetchone()
        if not model:
            raise HTTPException(404, "模型已删除")
        checked = now()
        engine = model["engine"]
        if engine in providers.SERVICES:
            key = store.model_key(model_id, engine, model["baseUrl"]) or providers.environment_key(engine)
            message = "缺少 API Key"
            if key:
                try:
                    options = providers.list_models(engine, key, base=model["baseUrl"])
                    message = "模型列表已确认" if any(m["id"] == model["code"] for m in options) else "服务商列表中没有该模型"
                except providers.ModelListUnsupported:
                    message = "网关不提供模型列表，模型 ID 待实测"
                except HTTPException as exc:
                    message = str(exc.detail)
        else:
            info = request.app.state.runner.info
            state = info["engines"].get(f"{engine}/{engine}")
            if not state:
                raise HTTPException(409, "正在检测部署机，请稍后重试")
            message = state["note"]
            if engine == "codex" and state["online"] and model["code"]:
                message = "本机模型列表已确认" if model["code"] in info["modelOptions"] else "本机已登录，模型 ID 待实测"
            checked = info["checkedAt"]
        with closing(store.connect()) as db:
            updated = db.execute("""UPDATE models SET verifiedAt=?, verification=?
                WHERE id=? AND deleted=0 AND configRevision=? AND verifiedAt<=?""",
                (checked, message, model_id, model["configRevision"], checked))
            if not updated.rowcount:
                raise HTTPException(409, "模型配置或验证结果已更新，请刷新后重试")
            db.commit()
        return {"verifiedAt": checked, "verification": message}

    @api.get("/skills")
    def list_skills(request: Request):
        with closing(request.app.state.store.connect()) as db:
            return skill_library.listing(db)

    @api.get("/skills/{skill_id}/download", response_class=Response,
             responses={200: {"content": {"application/zip": {}}}})
    def download_skill(skill_id: int, request: Request):
        with closing(request.app.state.store.connect()) as db:
            skill = db.execute(
                "SELECT name,content FROM workflow_skills WHERE id=?", (skill_id,)
            ).fetchone()
        if skill is None:
            raise HTTPException(404, "找不到这个 Skill 版本")
        filename = quote(f"{skill['name']}-r{skill_id}.zip", safe="")
        return Response(skill["content"], media_type="application/zip", headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
        })

    @api.put("/agents/{agent_id}/default", dependencies=[Depends(same_origin)])
    def set_default_agent(agent_id: int, request: Request):
        with closing(request.app.state.store.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT a.id FROM agents a JOIN models m ON m.id=a.modelId
                              WHERE a.id=? AND a.enabled=1 AND m.enabled=1""", (agent_id,)).fetchone()
            if not row:
                raise HTTPException(409, "请选择已启用的执行器")
            db.execute("UPDATE agents SET isDefault=0 WHERE isDefault=1")
            db.execute("UPDATE agents SET isDefault=1 WHERE id=?", (agent_id,))
            db.commit()
        return {"id": agent_id}

    @api.post("/skills", status_code=201, dependencies=[Depends(same_origin)])
    @api.put("/skills/{skill_id}", dependencies=[Depends(same_origin)])
    async def upload_skill(request: Request, skill_id: int | None = None):
        if not request.headers.get("content-type", "").startswith("multipart/form-data"):
            raise HTTPException(415, "请选择一个 Skill 文件")

        async def bounded():
            total = 0
            async for chunk in request.stream():
                total += len(chunk)
                if total > skill_library.UPLOAD_LIMIT + 64 * 1024:
                    raise MultiPartException("Skill 文件最大 12 MB")
                yield chunk

        def register(filename, content):
            package = skill_library.prepare(filename, content)
            with closing(request.app.state.store.connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                row = skill_library.save(db, package, skill_id=skill_id)
                db.commit()
                return row

        try:
            form = await MultiPartParser(request.headers, bounded(), max_files=1, max_fields=0).parse()
            try:
                file = form.get("file")
                if not isinstance(file, UploadFile) or not file.filename:
                    raise ValueError("请选择一个 Skill ZIP 或 Markdown 文件")
                return await run_in_threadpool(register, file.filename, await file.read(skill_library.UPLOAD_LIMIT + 1))
            finally:
                await form.close()
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except (ValueError, MultiPartException) as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.get("/changes")
    async def watch_changes(
        request: Request, ticket_id: Annotated[int, Query(ge=0)] = 0, user=Depends(require_user),
    ):
        return StreamingResponse(
            request.app.state.feed.stream(
                request, ticket_id if roles.allowed(user, "tickets") else 0,
                request.app.state.auth, request.cookies.get(COOKIE)
            ),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no"},
        )

    @api.post("/catalog/{kind}", status_code=201, dependencies=[Depends(same_origin)])
    @api.put("/catalog/{kind}/{entry_id}", dependencies=[Depends(same_origin)])
    def save_entry(
        kind: Kind, body: dict, request: Request, entry_id: int | None = None
    ):
        if request.method == "POST" and entry_id is not None:
            raise HTTPException(422, "新建时无需指定编号")
        try:
            key = body.pop("apiKey", None) if kind == "models" else None
            values = SCHEMAS[kind].model_validate(body).model_dump()
            if entry_id is not None:
                for field in ("engine", "baseUrl", "protocol", "agentType", "skillId", "isDefault", "executionGroup"):
                    if field not in body:
                        values.pop(field, None)
            options = request.app.state.runner.info["agentOptions"] if kind == "agents" else None
            if kind == "agents" and start_runner and options is None:
                options = []
            return request.app.state.store.save_entry(kind, values, entry_id, api_key=key, agent_options=options)
        except ValidationError as exc:
            raise HTTPException(
                422, "请检查名称、字段长度、模型标识和配置选项"
            ) from exc
        except MissingEntry as exc:
            raise HTTPException(404, "配置已不存在") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.get("/environments/{eid}/accounts")
    def environment_logins(eid: int, request: Request):
        try:
            return request.app.state.store.environment_logins(eid)
        except MissingEntry:
            raise HTTPException(404, "环境不存在") from None

    @api.post("/environments", status_code=201, dependencies=[Depends(same_origin)])
    @api.put("/environments/{eid}", dependencies=[Depends(same_origin)])
    async def save_environment(request: Request, eid: int | None = None):
        body, _ = await submission_body(request, EnvironmentSave, accounts_only=True)
        additions = [r.model_dump() for r in body.fields.testLogins]
        changeset = dict(additions=additions, removals=[dict(username=u, organization=o) for u,o in body.removed],
                         revision=body.revision) if additions or body.removed else None
        try:
            return await run_in_threadpool(request.app.state.store.save_entry, "environments",
                                           body.environment.model_dump(), eid, login_changes=changeset)
        except MissingEntry:
            raise HTTPException(404, "环境不存在") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.delete("/catalog/models/{model_id}", dependencies=[Depends(same_origin)])
    def delete_model(model_id: int, request: Request):
        try:
            request.app.state.store.delete_model(model_id)
        except MissingEntry as exc:
            raise HTTPException(404, "模型已不存在") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"id": model_id}

    @api.delete("/catalog/projects/{project_id}", dependencies=[Depends(same_origin)])
    def delete_project(project_id: int, request: Request):
        try:
            request.app.state.store.delete_project(project_id)
        except MissingEntry as exc:
            raise HTTPException(404, "项目已不存在") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"id": project_id}

    async def persist_submission(request, body, fields, uploads, user):
        try:
            return await run_in_threadpool(
                request.app.state.store.create,
                str(body.submission), fields, uploads, require_product=True,
                draft=body.draft, draft_principal=ticket_drafts.principal(user),
            )
        except KeyError as exc:
            raise HTTPException(404, "草稿不存在或已提交") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.post("/tickets", status_code=201, dependencies=[Depends(same_origin)])
    async def submit(request: Request, user=Depends(require_user)):
        body, uploads = await submission_body(request, Submission)
        row = await persist_submission(
            request, body, body.fields.model_dump(mode="json", exclude_none=True), uploads, user,
        )
        return {"ticket": row}

    @api.get("/test-accounts/template")
    def account_template(for_environment: bool = False):
        return Response(
            accounts.template(for_environment=for_environment),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''"
                + quote("测试账号导入模板.xlsx")
            },
        )

    @api.post("/test-accounts/preview", dependencies=[Depends(same_origin)])
    async def preview_accounts(request: Request):
        body, _ = await submission_body(
            request, accounts.LoginSubmission, accounts_only=True
        )
        return {
            "accounts": [
                a.model_dump(exclude={"password"}) for a in body.fields.testLogins
            ]
        }

    @api.put("/tickets/{ticket_id}/test-accounts", dependencies=[Depends(same_origin)])
    async def set_test_accounts(ticket_id: int, request: Request):
        body, _ = await submission_body(
            request, accounts.LoginSubmission, accounts_only=True
        )
        try:
            count = await run_in_threadpool(
                request.app.state.store.set_test_logins,
                ticket_id,
                [r.model_dump() for r in body.fields.testLogins],
            )
        except KeyError:
            raise HTTPException(404, "提测单不存在") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"hasTestLogin": True, "testLoginCount": count}

    @api.post("/tickets/{ticket_id}/environments", dependencies=[Depends(same_origin)])
    def append_ticket_environments(ticket_id: int, body: EnvironmentAppend, request: Request,
                                   user=Depends(require_user)):
        try:
            ticket = request.app.state.store.append_environments(
                ticket_id, body.environmentIds,
                actor=user.get("displayName") or user.get("username") or "",
            )
        except KeyError:
            raise HTTPException(404, "提测单不存在") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        return {"ticket": ticket}

    @api.post("/tickets/{ticket_id}/regressions", status_code=201, dependencies=[Depends(same_origin)])
    def create_regression(ticket_id: int, body: regression.Request, request: Request, user=Depends(require_user)):
        try:
            return {"ticket": regression.create(request.app.state.store, ticket_id, body, user["username"])}
        except KeyError:
            raise HTTPException(404, "来源提测单不存在") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.get("/tickets/{ticket_id}/execution-options")
    def execution_options(ticket_id: int, request: Request):
        try:
            return request.app.state.store.execution_options(ticket_id)
        except KeyError:
            raise HTTPException(404, "提测单不存在") from None

    @api.post(
        "/tickets/{ticket_id}/retry",
        status_code=202,
        dependencies=[Depends(same_origin)],
    )
    def retry_ticket(ticket_id: int, body: ManualExecution, request: Request, user=Depends(require_user)):
        try:
            return {
                "ticket": request.app.state.store.retry(ticket_id, str(body.requestId), body.mode, body.target, actor=user["username"])
            }
        except KeyError:
            raise HTTPException(404, "提测单不存在") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.post("/tickets/{ticket_id}/stop", dependencies=[Depends(same_origin)])
    async def stop_ticket(ticket_id: int, body: StopRequest, request: Request):
        try:
            stopped = await request.app.state.runner.stop(ticket_id, body.target, queued_only=body.queuedOnly)
        except KeyError:
            raise HTTPException(404, "提测单不存在") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"id": ticket_id, "stopped": stopped}

    @api.get("/tickets/{ticket_id}/impact-analysis")
    def impact_download(ticket_id: int, request: Request, preview: bool = False):
        store = request.app.state.store
        with store.connect() as db:
            rows = db.execute("SELECT path FROM case_assets WHERE ticket_id=? AND kind='cases' ORDER BY batch DESC", (ticket_id,)).fetchall()
        base = (store.directory / "runs").resolve()
        for row in rows:
            parent = (base / row["path"]).resolve().parent
            candidates = [parent / "impact_analysis.md", parent / "artifacts/impact_analysis.md"]
            if parent.name == "cases": candidates.append(parent.parent / "artifacts/impact_analysis.md")
            for candidate in candidates:
                path = candidate.resolve()
                if path.is_relative_to(base) and path.is_file():
                    if preview: return {"content": path.read_text(encoding="utf-8")}
                    return FileResponse(path, filename="影响分析与关联回归.md")
        raise HTTPException(404, "本单尚未生成影响分析文档")

    @account_api.get("/tickets/{ticket_id}/requirement-qa", dependencies=[Depends(ticket_member)])
    def questions(ticket_id: int, request: Request):
        try:
            return requirement_qa.dossier(request.app.state.store, ticket_id)
        except KeyError as exc:
            raise HTTPException(404, "提测单不存在") from exc

    @account_api.post("/tickets/{ticket_id}/requirement-qa/text-replies", status_code=201, dependencies=[Depends(same_origin)])
    def reply_to_question(ticket_id: int, body: TextReply, request: Request, user=Depends(ticket_member)):
        try:
            ident = requirement_qa.save_text_reply(request.app.state.store, ticket_id, user,
                body.versionId, body.questionId, str(body.requestId), body.text, now())
            return {"id": ident, "status": "pending_review"}
        except KeyError as exc:
            raise HTTPException(404, "提测单不存在") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @account_api.put("/tickets/{ticket_id}/requirement-qa/text-replies/{reply_id}", dependencies=[Depends(same_origin)])
    def edit_question_reply(ticket_id: int, reply_id: UUID, body: TextReplyEdit, request: Request, user=Depends(ticket_member)):
        try:
            revision = requirement_qa.edit_text_reply(request.app.state.store, ticket_id, str(reply_id),
                                                     user, body.versionId, body.revision, body.text, now())
            return {"id": str(reply_id), "revision": revision, "status": "pending_review"}
        except KeyError as exc:
            raise HTTPException(404, "答复不存在") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @account_api.post("/tickets/{ticket_id}/requirement-qa/submit-review", status_code=202, dependencies=[Depends(same_origin)])
    def submit_reply_review(ticket_id: int, body: ReviewSubmission, request: Request, user=Depends(ticket_member)):
        try:
            return casework.enqueue(request.app.state.store, ticket_id, str(body.requestId),
                                    "design", [], now(), review_submitter=user)
        except KeyError:
            raise HTTPException(404, "提测单不存在") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @account_api.post("/tickets/{ticket_id}/requirement-qa/replies", dependencies=[Depends(same_origin)])
    async def upload_reply(ticket_id: int, request: Request, user=Depends(ticket_member)):
        body, files = await submission_body(request, ReplyUpload)
        if len(files) != 1 or files[0].role != "requirement" or body.fields.testLogins:
            raise HTTPException(422, "每次上传一份产品回复文档或图片")
        item = files[0]
        try:
            ident = await run_in_threadpool(requirement_qa.save_reply, request.app.state.store, ticket_id, str(body.requestId), item.name, item.content, now(), user)
            return {"id": ident, "status": "pending_review"}
        except KeyError as exc:
            raise HTTPException(404, "提测单不存在") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @account_api.get("/tickets/{ticket_id}/requirement-qa/replies/{reply_id}", dependencies=[Depends(ticket_member)])
    def download_reply(ticket_id: int, reply_id: UUID, request: Request):
        value = requirement_qa.reply(request.app.state.store, ticket_id, str(reply_id))
        if not value:
            raise HTTPException(404, "本单无此回复")
        return Response(value[1], media_type="application/octet-stream", headers={
            "Content-Disposition": "attachment; filename*=UTF-8''"+quote(value[0], safe=""),
            "X-Content-Type-Options": "nosniff"})

    @account_api.get("/tickets/{ticket_id}/requirement-qa/reviews/{version}/{kind}", dependencies=[Depends(ticket_member)])
    def question_document(ticket_id: int, version: int, kind: str, request: Request):
        store = request.app.state.store
        doc = requirement_qa.document(store, ticket_id, version)
        if not doc or kind not in ("md", "zip", "docx"):
            raise HTTPException(404, "本单无此答疑文件")
        if kind == "docx":
            path = casefiles.ticket_file(store.directory, ticket_id, doc.get("word_file"))
            if not path:
                raise HTTPException(404, "此版本未生成Word，支持下载Markdown和图片包")
            return FileResponse(path, filename="需求答疑清单.docx")
        data = requirement_qa.markdown(doc).encode() if kind == "md" else requirement_qa.bundle(store,ticket_id,doc)
        return Response(data, media_type="text/markdown; charset=utf-8" if kind == "md" else "application/zip", headers={
            "Content-Disposition": "attachment; filename*=UTF-8''"+quote("需求答疑清单."+kind,safe=""),
            "X-Content-Type-Options": "nosniff"})

    @account_api.get("/tickets/{ticket_id}/requirement-qa/reviews/{version}/evidence/{index}", dependencies=[Depends(ticket_member)])
    def question_evidence(ticket_id: int, version: int, index: int, request: Request):
        store=request.app.state.store
        doc=requirement_qa.document(store,ticket_id,version)
        path=requirement_qa.evidence(store,ticket_id,doc,index) if doc else None
        if not path:
            raise HTTPException(404,"本单无此答疑图片")
        return FileResponse(path,headers={"X-Content-Type-Options":"nosniff"})

    @api.get("/tickets/{ticket_id}/casework")
    def case_dossier(ticket_id: int, request: Request):
        try:
            return casework.dossier(request.app.state.store, ticket_id)
        except KeyError:
            raise HTTPException(404, "提测单不存在") from None

    @api.get("/tickets/{ticket_id}/casework/activity")
    def case_activity(ticket_id: int, request: Request):
        try:
            with closing(request.app.state.store.connect()) as db:
                db.execute("BEGIN")
                return casework.activity(db, ticket_id)
        except KeyError:
            raise HTTPException(404, "提测单不存在") from None

    def record_manual_decisions(store, ticket_id, targets, action, remark, actor):
        try:
            casework.change_manual_passes(store, ticket_id, [(c.code, c.version) for c in targets],
                                          action, remark, actor)
        except KeyError:
            raise HTTPException(404, "提测单或用例不存在") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @api.post("/tickets/{ticket_id}/casework/manual-pass", dependencies=[Depends(same_origin)])
    def manual_case_pass(ticket_id: int, body: ManualCaseDecision, request: Request, user=Depends(require_user)):
        record_manual_decisions(request.app.state.store, ticket_id, [body], body.action, body.remark, user["username"])
        return {"saved": True}

    @api.post("/tickets/{ticket_id}/casework/manual-pass/batch", dependencies=[Depends(same_origin)])
    def manual_case_pass_batch(ticket_id: int, body: ManualPassBatch, request: Request, user=Depends(require_user)):
        record_manual_decisions(request.app.state.store, ticket_id, body.cases, "pass", body.remark, user["username"])
        return {"saved": True, "count": len(body.cases)}

    @api.post(
        "/tickets/{ticket_id}/case-runs",
        status_code=202,
        dependencies=[Depends(same_origin)],
    )
    def start_cases(ticket_id: int, body: CaseRunRequest, request: Request):
        try:
            return casework.enqueue(
                request.app.state.store,
                ticket_id,
                ("prepare-only:" if body.preparationOnly and body.mode == "execute" else "") + str(body.requestId),
                body.mode,
                body.caseIds,
                now(),
            )
        except KeyError:
            raise HTTPException(404, "提测单不存在") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    def defect_rows(ticket_id, request, *, query="", state="", severity="", order=""):
        with quality.transaction(request.app.state.store) as db:
            if not db.execute("SELECT 1 FROM tickets WHERE id=?", (ticket_id,)).fetchone():
                raise HTTPException(404, "提测单不存在")
            return defects.export_rows(db, ticket_id, query=query, state=state, severity=severity, order=order)

    @api.get("/tickets/{ticket_id}/casework/export/{kind}")
    def export_casework(
        ticket_id: int, kind: Literal["cases", "defects"], request: Request,
        query: Annotated[str, Query(max_length=200)] = "",
        state: Annotated[str, Query(max_length=32)] = "",
        severity: Annotated[str, Query(max_length=32)] = "",
        order: Literal["", "high", "low"] = "",
    ):
        project = f"qa-{ticket_id}"
        if kind == "cases":
            book = case_dossier(ticket_id, request)
            rows = []
            for case in book["cases"]:
                row = case["definition"] | {"用例状态": (case["outcome"] or {}).get("status", "待执行")}
                if passed := case.get("manualPass"):
                    issues = [item["issue"] for item in passed if "issue" in item]
                    notes = [row.get("备注")]
                    if issues:
                        notes.append("手动通过（直接关闭 " + "、".join(issues) + "）")
                    notes.extend("人工通过" + (" · " + item["remark"] if item["remark"] else "")
                                 for item in passed if "issue" not in item)
                    row.update(用例状态="已通过", 备注="\n".join(filter(None, notes)))
                rows.append(row)
            body = {"project_id": project, "cases": rows}
        else:
            body = {
                "project_id": project,
                "bugs": [
                    dict(d["record"], 平台批次=d["batch"])
                    for d in defect_rows(ticket_id, request, query=query, state=state,
                                         severity=severity, order=order)
                ],
            }
        return JSONResponse(
            body,
            headers={
                "Content-Disposition": f'attachment; filename="{project}-{kind}.json"'
            },
        )

    def report_headers(name, download):
        disposition = "attachment" if download else "inline"
        return {
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": (
                "sandbox allow-scripts; default-src 'none'; style-src 'unsafe-inline'; "
                "script-src 'unsafe-inline'; img-src data:; frame-ancestors 'self'"
            ),
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(name, safe='')}",
        }

    def html_artifact(path, headers, *, folder=None, counts=None):
        if path.stat().st_size <= execution_reports.HTML_LIMIT:
            try:
                html = execution_reports.report_html(path, folder=folder, counts=counts)
                return Response(html, media_type="text/html", headers=headers)
            except UnicodeDecodeError:
                pass
        return FileResponse(path, media_type="text/html", headers=headers)

    @api.get("/tickets/{ticket_id}/issues/{issue_id}/evidence")
    def defect_evidence(ticket_id: int, issue_id: int, request: Request):
        with quality.transaction(request.app.state.store) as db:
            try:
                return list(issue_evidence.manifest(db, ticket_id, issue_id).values())
            except KeyError:
                raise HTTPException(404, "本单无此缺陷") from None

    @api.get("/tickets/{ticket_id}/issues/{issue_id}/evidence/{key}")
    def defect_evidence_file(ticket_id: int, issue_id: int, key: str, request: Request, download: bool = False):
        try:
            entry, data, mime = issue_evidence.load(request.app.state.store, ticket_id, issue_id, key)
        except (KeyError, OSError):
            raise HTTPException(404, "本批次没有可读取的证据文件，请查看原始证据包") from None
        disposition = "inline" if entry["image"] and not download else "attachment"
        return Response(data, media_type=mime, headers={
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(entry['name'], safe='')}",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'",
            "Cross-Origin-Resource-Policy": "same-origin",
        })

    @api.get("/tickets/{ticket_id}/casework/files/{batch}/{kind}")
    def download_case_asset(ticket_id: int, batch: int, kind: str, request: Request):
        if kind not in casefiles.DOWNLOADS or not (
            path := casework.asset(request.app.state.store, ticket_id, batch, kind)
        ):
            raise HTTPException(404, "本次执行没有此文件")
        if kind == "html":
            return html_artifact(path, report_headers(casefiles.DOWNLOADS[kind], True))
        return FileResponse(
            path,
            filename=casefiles.DOWNLOADS[kind],
            headers={
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox; default-src 'none'",
            },
        )

    @api.get("/tickets/{ticket_id}/casework/defects.xlsx")
    def export_defect_workbook(
        ticket_id: int, request: Request,
        query: Annotated[str, Query(max_length=200)] = "",
        state: Annotated[str, Query(max_length=32)] = "",
        severity: Annotated[str, Query(max_length=32)] = "",
        order: Literal["", "high", "low"] = "",
    ):
        try:
            data = casefiles.defect_workbook(
                defect_rows(ticket_id, request, query=query, state=state, severity=severity, order=order)
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return Response(
            data,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f'attachment; filename="qa-{ticket_id}-defects.xlsx"'
            },
        )

    def database_action(request, project_id, entry_id, body, probe):
        try:
            return save_connection(
                request.app.state.store, project_id, entry_id, body.model_dump(), probe
            )
        except LookupError as exc:
            raise HTTPException(404, "项目或数据库连接不存在") from exc
        except DatabaseUnavailable as exc:
            raise HTTPException(422, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.post(
        "/projects/{project_id}/databases",
        status_code=201,
        dependencies=[Depends(same_origin)],
    )
    def add_database(project_id: int, body: ConnectionInput, request: Request):
        return database_action(request, project_id, None, body, False)

    @api.put(
        "/projects/{project_id}/databases/{entry_id}",
        dependencies=[Depends(same_origin)],
    )
    def edit_database(
        project_id: int, entry_id: int, body: ConnectionInput, request: Request
    ):
        return database_action(request, project_id, entry_id, body, False)

    @api.post(
        "/projects/{project_id}/databases/test", dependencies=[Depends(same_origin)]
    )
    def probe_database(
        project_id: int,
        body: ConnectionInput,
        request: Request,
        entry_id: int | None = None,
    ):
        return database_action(request, project_id, entry_id, body, True)

    @api.get("/tickets/{ticket_id}/attachments/{file_id}")
    def download_material(ticket_id: int, file_id: UUID, request: Request):
        material = request.app.state.store.material(ticket_id, str(file_id))
        if not material:
            raise HTTPException(404, "本单无此附件")
        meta, data = material
        return Response(
            data,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''"
                + quote(meta["name"], safe=""),
                "X-Content-Type-Options": "nosniff",
            },
        )

    @api.get("/tickets/{ticket_id}/reports")
    def list_execution_reports(ticket_id: int, request: Request):
        store = request.app.state.store
        try:
            with quality.transaction(store) as db:
                return [execution_reports.report_view(store, db, ticket_id, batch)[0].summary()
                        for batch in execution_reports.index(store, db, ticket_id)]
        except KeyError:
            raise HTTPException(404, "提测单不存在") from None

    def execution_report(store, db, ticket_id, ref):
        try:
            if batch := execution_reports.get(store, db, ticket_id, ref):
                return batch
        except KeyError:
            pass
        raise HTTPException(404, "本单无此执行报告")

    def report_rows(store, db, ticket_id, ref):
        try:
            return quality.report(store, db, ticket_id, ref)["cases"]
        except (ValueError, OSError, TypeError, KeyError):
            raise HTTPException(422, "这次报告的用例明细无法读取") from None

    def current_overall(db, ticket_id):
        try:
            return overall_report.build(db, ticket_id)
        except KeyError:
            raise HTTPException(404, "提测单不存在") from None

    @api.get("/tickets/{ticket_id}/reports/{ref}/failures")
    def batch_report_failures(ticket_id: int, ref: str, request: Request):
        store = request.app.state.store
        with quality.transaction(store) as db:
            if ref == "overall":
                _, batch, summary, rows = current_overall(db, ticket_id)
                if not summary["reportReady"]:
                    return []
            else:
                batch = execution_report(store, db, ticket_id, ref)
                batch, rows = execution_reports.report_view(store, db, ticket_id, batch)
            if not batch.counts or not batch.counts["failed"]:
                return []
            if not batch.manual_passed and not ref.startswith("b") and (path := batch.paths.get("json")):
                try:
                    return casefiles.report_failures(path, ticket_id)
                except (ValueError, OSError, TypeError):
                    raise HTTPException(422, "这次报告的用例明细无法读取，可打开原始报告核对") from None
            return [
                casefiles.failure_detail(
                    row["code"], (row["definition"] or {}).get("用例标题"),
                    [(row["definition"] or {}).get(k) for k in ("前置条件", "操作步骤")],
                    row["outcome"].get("expected_result") or (row["definition"] or {}).get("预期结果"),
                    row["outcome"].get("actual_result") or row["outcome"].get("reason"),
                    row["outcome"].get("evidence"),
                )
                for row in (rows if rows is not None else report_rows(store, db, ticket_id, ref))
                if row["outcome"].get("status") == "未通过"
            ]

    @api.get("/tickets/{ticket_id}/reports/{ref}/{filename}")
    def batch_report_file(ticket_id: int, ref: str, filename: str, request: Request,
                          download: bool = False, original: bool = False):
        store = request.app.state.store
        headers = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox; default-src 'none'"}
        with quality.transaction(store) as db:
            if ref == "overall":
                ticket, report, summary, rows = current_overall(db, ticket_id)
                headers["Cache-Control"] = "no-store"
                if filename == "summary.json":
                    return JSONResponse(summary, headers=headers)
                if not summary["reportReady"]:
                    raise HTTPException(404, "对应范围的用例尚未全部执行完成，测试报告待生成")
                if filename == KINDS["json"][0]:
                    return JSONResponse(summary | {"cases": [r["outcome"] | {"title": r["definition"].get("用例标题")} for r in rows]},
                                        headers=headers | {"Content-Disposition": f'attachment; filename="qa-{ticket_id}-overall.json"'})
                if filename == KINDS["html"][0]:
                    notes = [report.note, f"通过验收或重跑重新确认 {summary['acceptedCases']} 条用例。"]
                    verdict = overall_report.ACCEPTANCE_LABELS[summary["acceptance"]["state"]]
                    bugs = [bug | {"状态": " · ".join(filter(None, (bug["状态"], bug["验收结论"], bug["修复版本"])))}
                            for bug in summary["defects"]]
                    html = skill_reports.render(ticket["title"] + " · 总体测试报告", f"qa-{ticket_id}", report, rows,
                                                notes=notes, conclusion=verdict, defects=bugs)
                    return Response(html, media_type="text/html",
                                    headers=report_headers(f"qa-{ticket_id}-overall.html", download) | {"Cache-Control": "no-store"})
                raise HTTPException(404, "总体测试报告无此文件")
            batch = execution_report(store, db, ticket_id, ref)
            if not batch.has_report() and filename in (KINDS["html"][0], KINDS["json"][0]):
                raise HTTPException(404, "本批次的执行记录可在测试用例中查看")
            rows = None
            if not original and filename in (KINDS["html"][0], KINDS["json"][0]):
                batch, rows = execution_reports.report_view(store, db, ticket_id, batch)
            for kind, (name, mime) in KINDS.items():
                if filename != name:
                    continue
                if kind != "html":
                    if kind == "json" and batch.manual_passed:
                        data = {"project_id": f"qa-{ticket_id}", "run_id": batch.run_id, "ref": ref,
                                "status": batch.status, "counts": batch.counts, "originalCounts": batch.original_counts,
                                "manualPassed": batch.manual_passed, "cases": [
                                    row["outcome"] | {"title": (row["definition"] or {}).get("用例标题")} for row in rows
                                ]}
                        return JSONResponse(data, headers=headers | {"Content-Disposition": f'attachment; filename="{name}"'})
                    if path := batch.paths.get(kind):
                        return FileResponse(path, media_type=mime, filename=name, headers=headers)
                    break
                name = f"qa-{ticket_id}-{ref.replace(':', '-')}-report.html" if download else name
                headers = report_headers(name, download)
                if not batch.manual_passed and (path := batch.paths.get("html")):
                    return html_artifact(path, headers, folder=batch.folder, counts=batch.counts)
                ticket = quality.ticket_row(db, ticket_id)
                title = json.loads(ticket["payload"])["title"]
                # The execution ledger remains the source of truth when the executor leaves no HTML.
                if rows is None:
                    rows = report_rows(store, db, ticket_id, ref) if batch.counts else []
                return Response(skill_reports.render(title, f"qa-{ticket_id}", batch, rows), media_type=mime,
                                headers=headers)
        raise HTTPException(404, "本批次无此报告文件")

    @api.get("/tickets/{ticket_id}/report-failures")
    def report_failures(ticket_id: int, request: Request, attempt: int | None = None):
        path = request.app.state.store.artifact(ticket_id, "json", attempt)
        if not path:
            return []
        try:
            return casefiles.report_failures(path, ticket_id)
        except (ValueError, OSError, TypeError):
            raise HTTPException(422, "这次报告的用例明细无法读取，可打开原始报告核对") from None

    @api.get("/files/{ticket_id}/{kind}")
    def file(
        ticket_id: int,
        kind: str,
        request: Request,
        download: bool = False,
        attempt: int | None = None,
    ):
        if kind not in KINDS or not (
            path := request.app.state.store.artifact(ticket_id, kind, attempt)
        ):
            raise HTTPException(404, "本轮没有此附件")
        name, mime = KINDS[kind]
        headers = {
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        }
        if kind == "html":
            return html_artifact(path, report_headers(name, download))
        return FileResponse(path, media_type=mime, filename=name, headers=headers)

    api.include_router(quality_routes(same_origin, require_user))
    app.include_router(account_api)
    app.include_router(api)
    if (ROOT / "dist").is_dir():
        app.mount("/", StaticFiles(directory=ROOT / "dist", html=True), name="site")
    return app


app = create_app()
