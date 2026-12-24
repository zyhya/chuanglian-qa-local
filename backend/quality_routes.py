import json
from contextlib import contextmanager
from pathlib import PureWindowsPath
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from pydantic import BaseModel, Field, StringConstraints

from . import (
    case_imports,
    case_scripts,
    casefiles,
    defect_analysis,
    defects,
    delivery_selection,
    issue_intake,
    manual_issues,
    preflight,
    product_cases,
    retests,
    review_incremental,
    ticket_functions,
)
from . import quality as q

Short = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)
]
Ids = Annotated[list[Annotated[int, Field(gt=0)]], Field(max_length=1000)]


class Suite(BaseModel):
    id: int | None = None
    version: int | None = None
    name: Short
    members: list[Annotated[int, Field(gt=0)]] = Field(max_length=case_imports.MAX_ROWS)


class Selection(BaseModel):
    choices: dict[Short, str] = Field(min_length=1, max_length=5000)
    tags: list[Short] = Field(default_factory=list, max_length=30)


class SmokeFlag(BaseModel):
    code: Short
    smoke: bool


class ManualConfirm(BaseModel):
    note: str = Field(default="", max_length=2000)


class Confirmation(BaseModel):
    token: str = Field(pattern="^[a-f0-9]{64}$")


class Edit(BaseModel):
    code: Short
    token: str = ""
    definition: dict | None = None
    featureId: Short | None = None


class Review(BaseModel):
    action: Literal["edit", "approve", "return", "revise", "resume"]
    rows: list[Edit] = Field(max_length=10000)
    resume: bool = False


class Source(BaseModel):
    ref: Short
    code: Short
    link: int | None = None


class IssueUpdate(BaseModel):
    action: Literal["save", "confirm", "assign", "handle", "close", "manualVerify", "dismiss", "reopen"]
    handler: str = Field(default="", max_length=80)
    resolution: str = Field(default="", max_length=6000)
    fixVersion: str = Field(default="", max_length=80)
    remark: str = Field(default="", max_length=2000)
    revision: int | None = Field(default=None, ge=0)
    external: str | None = Field(default=None, max_length=2000)
    record: dict[str, str] | None = None


class IssueRevision(BaseModel):
    id: int = Field(gt=0)
    revision: int = Field(ge=0)


class BatchIssueUpdate(IssueUpdate):
    action: Literal["confirm", "assign", "handle", "dismiss"]
    issues: list[IssueRevision] = Field(min_length=1, max_length=1000)


class AnalysisRequest(BaseModel):
    revision: int = Field(ge=0)
    gitRepo: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)] | None = None
    gitRef: str | None = Field(default=None, max_length=200)


class CaseScript(BaseModel):
    enabled: bool = True
    environmentId: int = Field(default=0, ge=0, lt=2**63)
    path: str = Field(default="", max_length=300)
    node: str = Field(default="", max_length=200)


class Target(BaseModel):
    productId: int = Field(gt=0)
    environmentIds: Ids
    version: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)
    ]
    suiteIds: Ids = []
    revisionIds: Ids = []


class Scope(BaseModel):
    scope: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=6000)
    ]


class Retest(Scope):
    revision: int | None = Field(default=None, ge=0)
    requestId: UUID
    targets: list[Target] = Field(min_length=1, max_length=30)


class Check(BaseModel):
    projectId: int
    productId: int
    environmentIds: Ids
    agentId: int
    manual: Ids = []


class Probe(BaseModel):
    path: str = Field(max_length=500)


@contextmanager
def errors():
    try:
        yield
    except KeyError as exc:
        raise HTTPException(404, "记录不存在") from exc
    except (ValueError, TypeError) as exc:
        raise HTTPException(409, str(exc)) from exc


def routes(same_origin, require_user):
    api = APIRouter()
    write = [Depends(same_origin)]
    CurrentUser = Annotated[dict, Depends(require_user)]

    @api.get("/case-library/template")
    def template(kind: Literal["ui", "api"] = "ui"):
        filename = (
            "页面用例导入模板.xlsx" if kind == "ui" else "接口及混合用例导入模板.xlsx"
        )
        return Response(
            case_imports.template(kind),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename)
            },
        )

    def read_sheet(file, *, allow_duplicates=False):
        name = PureWindowsPath(file.filename or "").name[:255]
        try:
            return name, case_imports.parse(
                name, file.file.read(case_imports.MAX_BYTES + 1), allow_duplicates=allow_duplicates
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.post("/case-library/parse", dependencies=write)
    def demo_parse(file: Annotated[UploadFile, File()], allowDuplicates: bool = False):
        _, rows = read_sheet(file, allow_duplicates=allowDuplicates)
        return {"rows": rows}

    @api.post("/products/{pid}/case-import/{action}", dependencies=write)
    def import_sheet(
        pid: int,
        action: Literal["preview", "confirm"],
        request: Request,
        file: Annotated[UploadFile, File()],
        token: Annotated[str, Form(max_length=64)] = "",
    ):
        name, rows = read_sheet(file)
        if action == "confirm" and not token:
            raise HTTPException(422, "请先预览用例文件")
        with (
            errors(),
            q.transaction(request.app.state.store, action == "confirm") as db,
        ):
            return case_imports.import_file(
                db, pid, name, rows, token if action == "confirm" else None
            )

    @api.get("/products/{pid}/case-catalog")
    def catalog(
        pid: int,
        request: Request,
        page: int = Query(1, ge=1),
        size: int = Query(25, ge=1, le=100),
        search: str = "",
        module: str = "",
        terminal: str = "",
        tag: str = "",
    ):
        with errors(), q.transaction(request.app.state.store) as db:
            return product_cases.catalog(
                db, pid, page, size, search.strip(), module, terminal, tag
            )

    @api.get("/products/{pid}/suites")
    def suites(pid: int, request: Request):
        with errors(), q.transaction(request.app.state.store) as db:
            return q.suite_options(db, pid)

    @api.get("/products/{pid}/case-scripts/{rid}")
    def case_script(pid: int, rid: int, request: Request, user: CurrentUser):
        if user["role"] != "superadmin":
            raise HTTPException(403, "仅超级管理员可管理已审核脚本绑定")
        with errors(), q.transaction(request.app.state.store) as db:
            return case_scripts.binding(db, pid, rid)

    @api.put("/products/{pid}/case-scripts/{rid}", dependencies=write)
    def bind_case_script(pid: int, rid: int, body: CaseScript, request: Request, user: CurrentUser):
        if user["role"] != "superadmin":
            raise HTTPException(403, "仅超级管理员可管理已审核脚本绑定")
        with errors(), q.transaction(request.app.state.store, True) as db:
            return case_scripts.save(db, pid, rid, body, user["username"])

    @api.get("/products/{pid}/versions/{vid}/release")
    def release_preview(pid: int, vid: int, request: Request):
        with errors(), q.transaction(request.app.state.store) as db:
            return product_cases.release(db, pid, vid)

    @api.post("/products/{pid}/versions/{vid}/release", dependencies=write)
    def release(pid: int, vid: int, body: Confirmation, request: Request):
        with errors(), q.transaction(request.app.state.store, True) as db:
            return product_cases.release(db, pid, vid, body.token)

    @api.get("/products/{pid}/library")
    def library(pid: int, request: Request):
        with errors(), q.transaction(request.app.state.store) as db:
            return q.library(db, pid)

    @api.post("/products/{pid}/suites", dependencies=write)
    def suite(pid: int, body: Suite, request: Request):
        with errors(), q.transaction(request.app.state.store, True) as db:
            return {"id": q.save_suite(db, pid, body.model_dump())}

    @api.get("/tickets/{tid}/review")
    def review(tid: int, request: Request):
        store = request.app.state.store
        with errors(), q.transaction(store, True) as db:
            ticket = q.ticket_row(db, tid)
            units, checkpoint = q.coverage(db, tid)
            ticket_functions.ensure(db, tid, store.directory / "runs")
            return {
                "cases": q.review_rows(db, tid),
                "coverage": units,
                "coverageSummary": q.coverage_summary(units),
                "functionTree": ticket_functions.snapshot(db, tid),
                "reReviewScope": review_incremental.preview(store, db, tid),
                "waiting": bool(
                    checkpoint
                    and ticket["status"] == "blocked"
                    and (json.loads(ticket["result"] or "{}").get("awaitingQA"))
                ),
                "active": q.active(db, tid),
            }

    @api.post("/tickets/{tid}/review/import/preview", dependencies=write)
    def import_preview(
        tid: int,
        request: Request,
        file: Annotated[UploadFile, File()],
        featureId: Annotated[str, Form(max_length=128)] = "",
    ):
        name, rows = read_sheet(file, allow_duplicates=True)
        store = request.app.state.store
        with errors(), q.transaction(store, True) as db:
            q.ticket_row(db, tid)
            ticket_functions.ensure(db, tid, store.directory / "runs")
            return ticket_functions.preview(db, tid, name, rows, featureId)

    @api.post("/tickets/{tid}/review/import/confirm", dependencies=write)
    def import_confirm(
        tid: int,
        request: Request,
        file: Annotated[UploadFile, File()],
        featureId: Annotated[str, Form(max_length=128)] = "",
        token: Annotated[str, Form(max_length=64)] = "",
    ):
        name, rows = read_sheet(file, allow_duplicates=True)
        store = request.app.state.store
        with errors(), q.transaction(store, True) as db:
            q.ticket_row(db, tid)
            ticket_functions.ensure(db, tid, store.directory / "runs")
            return ticket_functions.confirm(db, tid, name, rows, featureId, token)

    @api.post("/tickets/{tid}/review", dependencies=write)
    def decide(tid: int, body: Review, request: Request):
        with errors(), q.transaction(request.app.state.store, True) as db:
            if (body.resume or body.action == "resume") and q.requires_review(db, tid):
                info = json.loads(q.ticket_row(db, tid)["payload"])
                preflight.require(
                    db,
                    info["projectId"],
                    info["productId"],
                    info["environmentIds"],
                    info["agentId"],
                )
            return q.review(
                db, tid, [r.model_dump() for r in body.rows], body.action, body.resume,
                store=request.app.state.store,
            )

    @api.post("/tickets/{tid}/review/smoke", dependencies=write)
    def toggle_smoke(tid: int, body: SmokeFlag, request: Request):
        store = request.app.state.store
        with errors(), q.transaction(store, True) as db:
            row = next((item for item in q.review_rows(db, tid) if item["code"] == body.code), None)
            if not row:
                raise KeyError(body.code)
            definition = dict(row["definition"])
            definition["备注"] = q.with_smoke_flag(definition.get("备注"), body.smoke)
            already = q.smoke_marked(row["definition"].get("备注")) == body.smoke
            if not already:
                q.review(
                    db, tid,
                    [{"code": body.code, "token": row["token"], "definition": definition}],
                    "edit", False, store=store,
                )
            return {"changed": not already, "code": body.code, "smoke": body.smoke}

    @api.post("/tickets/{tid}/review/manual-confirm", dependencies=write)
    def manual_confirm(tid: int, body: ManualConfirm, request: Request, user=Depends(require_user)):
        store = request.app.state.store
        with errors(), q.transaction(store, True) as db:
            actor = user.get("displayName") or user.get("username") or "QA"
            return q.manual_confirm(db, tid, actor, body.note.strip())

    @api.post("/tickets/{tid}/delivery-selections", status_code=202, dependencies=write)
    async def create_delivery_selection(
        tid: int,
        request: Request,
        user: CurrentUser,
        text: Annotated[str, Form(max_length=delivery_selection.MAX_TOTAL_CHARS)] = "",
        files: list[UploadFile] = File(default=[]),
    ):
        store = request.app.state.store
        uploads = []
        for upload in files[: delivery_selection.MAX_FILES + 1]:
            data = await upload.read(delivery_selection.MAX_IMAGE_BYTES + 1)
            uploads.append((upload.filename or "清单", data))
        try:
            created = delivery_selection.create(
                store, tid, text, uploads, user.get("displayName") or user.get("username") or "QA"
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        request.app.state.delivery_selection.submit(store, created["id"])
        return created

    @api.get("/tickets/{tid}/delivery-selections/{sid}")
    def delivery_selection_view(tid: int, sid: int, request: Request, user: CurrentUser):
        with errors(), q.transaction(request.app.state.store) as db:
            return delivery_selection.get(db, tid, sid)

    @api.post("/tickets/{tid}/delivery-selections/{sid}/confirm", dependencies=write)
    def confirm_delivery_selection(tid: int, sid: int, request: Request, user: CurrentUser):
        store = request.app.state.store
        with errors(), q.transaction(store, True) as db:
            return delivery_selection.confirm(
                store, db, tid, sid, user.get("displayName") or user.get("username") or "QA"
            )

    @api.post("/tickets/{tid}/review/save", dependencies=write)
    def save_approved(tid: int, body: Selection, request: Request):
        with errors(), q.transaction(request.app.state.store, True) as db:
            return {"ids": q.import_approved(db, tid, body.choices, body.tags)}

    @api.post("/tickets/{tid}/issue-intakes", status_code=202, dependencies=write)
    async def create_issue_intake(
        tid: int, body: issue_intake.IntakeRequest, request: Request, user: CurrentUser
    ):
        store = request.app.state.store
        try:
            with errors():
                created = issue_intake.create(
                    store, tid, body.requestId, body.reporter, body.text,
                    user,
                )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        if created["state"] == "analyzing":
            request.app.state.issue_intake.submit(store, created["id"])
        return created

    @api.get("/tickets/{tid}/issue-intakes/{intake}")
    def read_issue_intake(tid: int, intake: int, request: Request, user: CurrentUser):
        try:
            with errors(), q.transaction(request.app.state.store) as db:
                retests.check_access(db, tid, user)
                return issue_intake.get(db, tid, intake)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None

    @api.post("/tickets/{tid}/issue-intakes/{intake}/confirm", dependencies=write)
    def confirm_issue_intake(
        tid: int, intake: int, body: issue_intake.ConfirmRequest, request: Request,
        user: CurrentUser,
    ):
        try:
            with errors(), q.transaction(request.app.state.store, True) as db:
                retests.check_access(db, tid, user)
                return issue_intake.confirm(
                    db, tid, intake, body,
                    user.get("displayName") or user.get("username") or "QA",
                )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None

    @api.get("/tickets/{tid}/quality")
    def book(tid: int, request: Request):
        with errors(), q.transaction(request.app.state.store) as db:
            q.ticket_row(db, tid)
            primary = q.primary_ref(db, tid)
            refs = [
                {"ref": "t" + str(i), "label": f"第 {i} 次提测"}
                for i in range(int(primary[1:]), 0, -1)
            ]
            refs += [
                {"ref": "b" + str(r[0]), "label": f"第 {r[1]} 批 · 执行用例"}
                for r in db.execute(
                    """SELECT r.id,(SELECT count(*) FROM case_runs x WHERE x.ticket_id=r.ticket_id AND x.id<=r.id) number
                       FROM case_runs r WHERE r.ticket_id=? AND r.mode='execute'
                       AND r.status NOT IN ('queued','running') ORDER BY r.id DESC""",
                    (tid,),
                )
            ]
            return retests.dossier(db, tid) | {"reports": refs}

    @api.get("/tickets/{tid}/report-cases/{ref}")
    def source(tid: int, ref: str, request: Request):
        store = request.app.state.store
        with errors(), q.transaction(store) as db:
            doc = q.report(store, db, tid, ref)
            if batch := q.execution_reports.get(store, db, tid, ref):
                _, doc["cases"] = q.execution_reports.report_view(store, db, tid, batch, doc["cases"])
            sources = {
                i["definition"]["用例编号"]: i["sources"]
                for i in doc["target"].get("suiteInputs") or []
            }
            if ref.startswith("b"):
                group = db.execute(
                    "SELECT items FROM qa_targets WHERE run=?", (int(ref[1:]),)
                ).fetchone()
                if group:
                    sources = {i["code"]: i["sources"] for i in json.loads(group[0])}
            doc["target"].pop("suiteInputs", None)
            for row in doc["cases"]:
                row["sources"] = sources.get(row["code"], [])
                row["signature"] = (
                    q.signature(row["definition"]) if row["definition"] else ""
                )
            return doc

    @api.post("/tickets/{tid}/report-cases/{ref}/definition", dependencies=write)
    def supplement(tid: int, ref: str, body: Edit, request: Request):
        store = request.app.state.store
        with errors(), q.transaction(store, True) as db:
            doc = q.report(store, db, tid, ref)
            source = next((r for r in doc["cases"] if r["code"] == body.code), None)
            if not source or source["definition"]:
                raise ValueError("仅可补录当批缺少的用例定义")
            d = body.definition or {}
            casefiles.check_rows([d], "用例编号", "用例标题")
            if d["用例编号"] != body.code:
                raise ValueError("必须使用原批次的用例编号")
            source.update(definition=d, supplemented=True)
            db.execute(
                "INSERT OR REPLACE INTO qa_report_cases VALUES(?,?,?,?)",
                (tid, ref, q.encode(doc["target"]), q.encode(doc["cases"])),
            )
            db.execute(
                "UPDATE qa_issue_sources SET snapshot=? WHERE ticket=? AND ref=? AND code=?",
                (q.encode(source | {"target": doc["target"]}), tid, ref, body.code),
            )
            return {"saved": True}

    @api.post("/tickets/{tid}/report-cases/{ref}/save", dependencies=write)
    def save_library(tid: int, ref: str, body: Selection, request: Request):
        store = request.app.state.store
        with errors(), q.transaction(store, True) as db:
            return {"ids": q.import_cases(store, db, tid, ref, body.choices, body.tags)}

    @api.post("/tickets/{tid}/issues", dependencies=write)
    def draft(tid: int, body: Source, request: Request, user: CurrentUser):
        store = request.app.state.store
        with errors(), q.transaction(store, True) as db:
            return {
                "id": retests.create_issue(
                    store, db, tid, body.ref, body.code, body.link, user["username"]
                )
            }

    @api.post("/tickets/{tid}/manual-issues", status_code=201, dependencies=write)
    async def manual_defect(tid: int, request: Request, user: CurrentUser):
        try:
            body, images = await manual_issues.read_request(request)
            with errors(), q.transaction(request.app.state.store, True) as db:
                try:
                    retests.check_access(db, tid, user)
                except PermissionError as exc:
                    raise HTTPException(403, str(exc)) from None
                return manual_issues.create(db, tid, body, images, user)
        except HTTPException:
            raise
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None

    @api.get("/tickets/{tid}/issues/{iid}/analyses")
    def analyses(tid: int, iid: int, request: Request, user: CurrentUser):
        with errors(), q.transaction(request.app.state.store) as db:
            retests.check_access(db, tid, user)
            return defect_analysis.history(db, tid, iid)

    @api.post("/tickets/{tid}/issues/{iid}/analyses", dependencies=write)
    async def analyze(
        tid: int,
        iid: int,
        body: AnalysisRequest,
        request: Request,
        user: CurrentUser,
    ):
        with errors():
            return await request.app.state.defect_analysis.analyze(
                request.app.state.store, tid, iid, user, body
            )

    @api.post("/tickets/{tid}/issues/batch", dependencies=write)
    def update_batch(tid: int, body: BatchIssueUpdate, request: Request, user: CurrentUser):
        store = request.app.state.store
        with errors(), q.transaction(store, True) as db:
            retests.check_access(db, tid, user)
            ids = [item.id for item in body.issues]
            if len(ids) != len(set(ids)):
                raise ValueError("请勿重复选择同一缺陷")
            if body.external is not None or (body.record is not None and (
                body.action != "confirm" or not body.record.keys() <= {"severity", "severityReason"}
            )):
                raise ValueError("批量确认仅可统一严重程度及判定依据，其他详情须逐条维护")
            for item in body.issues:
                issue = retests.issue_row(db, tid, item.id)
                try:
                    retests.change_issue(db, tid, item.id, body.model_copy(update={"revision": item.revision}), user["username"])
                except ValueError as exc:
                    raise ValueError(f"{defects.number(issue)}：{exc}。本批未提交任何修改。") from exc
            return {"ids": ids}

    @api.post("/tickets/{tid}/issues/{iid}", dependencies=write)
    def update(
        tid: int,
        iid: int,
        body: IssueUpdate,
        request: Request,
        user: CurrentUser,
    ):
        with errors(), q.transaction(request.app.state.store, True) as db:
            retests.check_access(db, tid, user)
            retests.change_issue(db, tid, iid, body, user["username"])
            return {"id": iid}

    @api.get("/tickets/{tid}/retest-options/{pid}")
    def retest_options(tid: int, pid: int, request: Request, user: CurrentUser):
        with errors(), q.transaction(request.app.state.store) as db:
            retests.check_access(db, tid, user)
            return retests.retest_options(db, tid, pid)

    @api.post(
        "/tickets/{tid}/issues/{iid}/retests", dependencies=write, status_code=202
    )
    def retest(tid: int, iid: int, body: Retest, request: Request, user: CurrentUser):
        store = request.app.state.store
        with errors(), q.transaction(store, True) as db:
            retests.check_access(db, tid, user)
            return {
                "id": retests.start(
                    store, db, tid, iid, body.model_dump(mode="json"), user["username"]
                )
            }

    @api.post("/tickets/{tid}/regression-suggestions", dependencies=write)
    def recommend(tid: int, body: Scope, request: Request, user: CurrentUser):
        with errors(), q.transaction(request.app.state.store) as db:
            retests.check_access(db, tid, user)
            return retests.suggestions(db, tid, body.scope)

    @api.post("/preflight", dependencies=write)
    def check(body: Check, request: Request):
        with errors():
            result = preflight.inspect(
                request.app.state.store, request.app.state.runner, body.model_dump()
            )
            return {key: result[key] for key in ("ok", "checks")}

    @api.get("/environments/{eid}/probe")
    def probe(eid: int, request: Request):
        with q.transaction(request.app.state.store) as db:
            row = db.execute(
                "SELECT path FROM qa_probe_config WHERE environment=?", (eid,)
            ).fetchone()
            return {"path": row[0] if row else ""}

    @api.put("/environments/{eid}/probe", dependencies=write)
    def configure(eid: int, body: Probe, request: Request):
        with errors(), q.transaction(request.app.state.store, True) as db:
            preflight.save_config(db, eid, body.path)
            return {"path": body.path}

    return api
