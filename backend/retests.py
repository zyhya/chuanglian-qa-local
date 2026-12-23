"""Defect sources and frozen multi-product runs owned by the original ticket."""

import json

from . import (
    casefiles,
    catalog,
    defects,
    environment_accounts,
    preflight,
    requirement_qa,
    roles,
    submitters,
)
from . import manual_issues
from . import quality as q
from .coverage_audit import execution_deferred


def check_access(db, tid, user):
    """Recheck the current role and ticket assignment inside the operation's transaction."""
    permissions = roles.current_permissions(db, user)
    if "tickets" in permissions:
        return
    if "my-tickets" not in permissions or not submitters.owns(db, user["id"], tid):
        raise KeyError(tid)


def retest_options(db, tid, pid):
    """Only expose choices for this project's retest, without case bodies or credentials."""
    ticket = json.loads(q.ticket_row(db, tid)["payload"])
    project = ticket.get("projectId")
    products = [
        dict(r)
        for r in db.execute(
            """SELECT p.id,p.name,p.enabled,p.projectId FROM products p
               JOIN projects j ON j.id=p.projectId
               WHERE p.projectId=? AND p.enabled AND j.enabled ORDER BY p.name""",
            (project,),
        )
    ]
    if not any(p["id"] == pid for p in products):
        raise KeyError(pid)
    environments = [
        dict(r)
        for r in db.execute(
            """SELECT e.id,e.name,e.enabled,e.productId FROM environments e
               JOIN products p ON p.id=e.productId
               WHERE p.projectId=? AND p.enabled AND e.enabled ORDER BY e.name""",
            (project,),
        )
    ]
    cases = [
        {
            "id": r["id"],
            "version": r["version"],
            "approved": bool(r["approved"]),
            "tags": json.loads(r["tags"]),
            "definition": {"用例标题": r["title"], "测试模块": r["module"]},
        }
        for r in db.execute(
            """SELECT v.id,v.version,v.tags,n.revision IS NULL approved,
                      json_extract(v.definition,'$.用例标题') title,
                      json_extract(v.definition,'$.测试模块') module
               FROM qa_revisions v JOIN qa_library l ON l.id=v.item
               LEFT JOIN qa_review_needed n ON n.revision=v.id
               WHERE l.product=? ORDER BY v.item,v.version DESC""",
            (pid,),
        )
    ]
    return {
        "targets": {
            "products": products,
            "environments": environments,
            "agentId": ticket.get("agentId"),
            "environmentIds": ticket.get("environmentIds") or [],
        },
        "library": {"suites": q.product_suites(db, pid), "cases": cases},
    }


def issue_row(db, tid, iid):
    row = db.execute(
        "SELECT * FROM qa_issues WHERE ticket=? AND id=?", (tid, iid)
    ).fetchone()
    if not row:
        raise KeyError(iid)
    return row


def create_issue(store, db, tid, ref, code, link=None, actor="系统"):
    saved = db.execute(
        "SELECT issue FROM qa_issue_sources WHERE ticket=? AND ref=? AND code=?",
        (tid, ref, code),
    ).fetchone()
    if saved:
        return saved[0]
    report = q.report(store, db, tid, ref)
    source = next((c for c in report["cases"] if c["code"] == code), None)
    if not source or source["outcome"]["status"] != "未通过":
        raise ValueError("请选择本批次已验证的失败用例")
    if ref.startswith("b"):
        original = defects.original_issue(db, tid, int(ref[1:]), [code])
        if original:
            return original
    target = report["target"]
    product = target.get("productId")
    if not product:
        raise ValueError("缺少所属产品")
    record = defects.source_record(target, source)
    if link:
        issue = issue_row(db, tid, link)
        if issue["product"] != product or issue["state"] in ("closed", "retest"):
            raise ValueError("请选择相同产品且未关闭、未在复测中的缺陷")
        iid = issue["id"]
        state = issue["state"]
        if state == "verified":
            state = "ready" if issue["handler"] else "open"
        defects.transition(
            db, issue, actor, "link", state, f"关联失败用例 {ref} · {code}"
        )
    else:
        iid = defects.insert(db, tid, ref, product, record)
    db.execute(
        "INSERT INTO qa_issue_sources VALUES(?,?,?,?,?)",
        (tid, ref, code, iid, q.encode(source | {"target": target})),
    )
    return iid


def conclusion(statuses):
    if "未通过" in statuses:
        return "未通过"
    if any(s in ("执行中", "等待单条回传", "已采集证据，待回传") for s in statuses):
        return "执行中"
    if "阻塞" in statuses:
        return "阻塞"
    if any(s != "已通过" for s in statuses):
        return "待执行"
    return "已通过" if statuses else "未选择"


def retest_book(db, row):
    groups = []
    states = {"original": [], "regression": []}
    numbers = dict(db.execute("""SELECT r.id,(SELECT count(*) FROM case_runs x
        WHERE x.ticket_id=r.ticket_id AND x.id<=r.id) FROM case_runs r WHERE r.ticket_id=?""", (row["ticket"],)))
    for group in db.execute(
        """SELECT t.*,r.status,r.outcomes FROM qa_targets t JOIN case_runs r ON r.id=t.run
            WHERE retest=? ORDER BY t.run""",
        (row["id"],),
    ):
        outcomes = {o["case_id"]: o for o in json.loads(group["outcomes"])}
        entries = []
        for item in json.loads(group["items"]):
            outcome = outcomes.get(item["code"], {})
            status = outcome.get("status", "待执行")
            if group["status"] == "queued":
                status = "待执行"
            elif group["status"] == "running":
                status = outcome.get("status", "等待单条回传")
            elif status not in ("已通过", "未通过", "阻塞"):
                status = "阻塞" if group["status"] == "blocked" else "待执行"
            for kind in {s["kind"] for s in item["sources"]}:
                states["original" if kind == "original" else "regression"].append(
                    status
                )
            entries.append(item | {"status": status, "outcome": outcome})
        groups.append(
            {
                "run": group["run"],
                "number": numbers.get(group["run"]),
                "target": json.loads(group["target"]),
                "items": entries,
                "status": group["status"],
            }
        )
    return {
        "id": row["id"],
        "issue": row["issue"],
        "scope": row["scope"],
        "created": row["created"],
        "groups": groups,
        "original": conclusion(states["original"]),
        "regression": conclusion(states["regression"]),
        "overall": conclusion(states["original"] + states["regression"]),
    }


def all_originals_passed(db, iid, run):
    sources = {
        (s["ref"], s["code"])
        for s in db.execute(
            "SELECT ref,code FROM qa_issue_sources WHERE issue=?", (iid,)
        )
    }
    verified = {
        (s["ref"], s["code"])
        for g in run["groups"]
        for item in g["items"]
        if item["status"] == "已通过"
        for s in item["sources"]
        if s["kind"] == "original"
    }
    return bool(sources) and sources <= verified and run["original"] == "已通过"


def dossier(db, tid):
    groups = [
        retest_book(db, r)
        for r in db.execute(
            "SELECT * FROM qa_retests WHERE ticket=? ORDER BY id DESC", (tid,)
        )
    ]
    issues = []
    for r in db.execute(
        "SELECT * FROM qa_issues WHERE ticket=? ORDER BY id DESC", (tid,)
    ):
        events = [
            dict(e)
            for e in db.execute(
                "SELECT at,actor,action,detail,previous,state FROM qa_issue_events WHERE issue=? ORDER BY id DESC",
                (r["id"],),
            )
        ]
        sources = [
            dict(
                ref=s["ref"],
                code=s["code"],
                manual=bool(s["manual"]),
                manualCase=bool(s["manualCase"]),
            )
            for s in db.execute(
                """SELECT ref,code,
                          coalesce(json_extract(snapshot,'$.manual'),0) manual,
                          coalesce(json_extract(snapshot,'$.manualCase'),0) manualCase
                   FROM qa_issue_sources WHERE issue=? ORDER BY rowid""",
                (r["id"],),
            )
        ]
        issues.append(
            dict(
                id=r["id"],
                productId=r["product"],
                parent=r["parent"],
                state=r["state"],
                number=defects.number(r),
                handler=r["handler"],
                resolution=r["resolution"],
                fixVersion=r["fix_version"],
                revision=r["revision"],
                events=events,
                originRef=r["origin_ref"],
                external=r["external"],
                record=json.loads(r["record"]),
                sources=sources,
                manual=any(source["manual"] for source in sources)
                or json.loads(r["record"]).get("origin") == "ai-text",
                manualCase=any(source["manualCase"] for source in sources),
                manualVerify=any(source["manualCase"] for source in sources)
                or json.loads(r["record"]).get("origin") == "ai-text",
                ai=json.loads(r["record"]).get("origin") == "ai-text",
            )
        )
    primary = q.primary_ref(db, tid)
    assets = [
        dict(a)
        | {"ref": defects.batch_ref(db, tid, a["batch"]) if a["batch"] else primary,
           "number": db.execute("SELECT count(*) FROM case_runs WHERE ticket_id=? AND id<=?", (tid, a["batch"])).fetchone()[0]
           if a["batch"] > 0 else None}
        for a in db.execute(
            "SELECT batch,kind FROM case_assets WHERE ticket_id=? AND kind IN ('defects','evidence') ORDER BY batch DESC",
            (tid,),
        )
    ]
    return {"issues": issues, "retests": groups, "defectAssets": assets}


def latest_retest(db, iid):
    row = db.execute(
        "SELECT * FROM qa_retests WHERE issue=? ORDER BY id DESC LIMIT 1", (iid,)
    ).fetchone()
    return retest_book(db, row) if row else None


def settle(db, tid=None):
    """Finalize once, in the transaction committing the last target (including stop/lease loss)."""
    for issue in db.execute(
        "SELECT * FROM qa_issues WHERE state='retest' AND (? IS NULL OR ticket=?)",
        (tid, tid),
    ).fetchall():
        run = latest_retest(db, issue["id"])
        if not run or any(g["status"] in ("queued", "running") for g in run["groups"]):
            continue
        if run["original"] == "未通过":
            state = "assigned" if issue["handler"] else "open"
            note = "原失败用例复测未通过"
        elif all_originals_passed(db, issue["id"], run):
            state, note = "verified", "原失败用例全部复测通过"
        else:
            state = "ready" if issue["handler"] else "open"
            note = "复测阻塞或未完成"
        defects.transition(
            db, issue, "系统", "result", state, f"复测 #{run['id']} · {note}"
        )
        if state == "verified" and db.execute(
            """SELECT 1 FROM qa_issue_sources
               WHERE issue=? AND json_extract(snapshot,'$.manual')=1
                 AND coalesce(json_extract(snapshot,'$.manualCase'),0)=0 LIMIT 1""",
            (issue["id"],),
        ).fetchone():
            manual_issues.sync_manual_cases(
                db, issue["ticket"], issue["id"], passed=True,
                remark=f"复测 #{run['id']} 通过",
            )


def check_revision(issue, revision):
    if revision is not None and revision != issue["revision"]:
        raise ValueError("缺陷已更新，请刷新后重试")


def active_blocks_retest(db, tid):
    """Allow a fix retest beside main execution; serialize reviews, preparation and other retests."""
    ticket = db.execute("SELECT status,dispatchPhase FROM tickets WHERE id=?", (tid,)).fetchone()
    if not ticket:
        raise KeyError(tid)
    if ticket["status"] in ("queued", "running") and ticket["dispatchPhase"] != "execute":
        return True
    for row in db.execute("""SELECT mode,request_key FROM case_runs
            WHERE ticket_id=? AND status IN ('queued','running')""", (tid,)):
        if row["mode"] != "execute":
            return True
        key = row["request_key"] or ""
        if key.startswith("prepare-only:") or key.startswith("retest-"):
            return True
    return False


def change_issue(db, tid, iid, body, actor):
    issue = issue_row(db, tid, iid)
    check_revision(issue, body.revision)
    action, state = body.action, issue["state"]
    allowed = {
        "confirm": ("draft",),
        "assign": ("open", "assigned"),
        "handle": ("assigned",),
        "close": ("verified",),
        "manualVerify": ("ready",),
        "dismiss": ("draft", "open", "assigned", "ready", "verified"),
        "reopen": ("closed",),
        "save": ("draft",),
    }
    if state not in allowed[action]:
        raise ValueError("当前缺陷状态不允许此操作，请刷新后重试")
    manual_only = manual_issues.is_manual_issue(db, iid)
    manual_verify_only = manual_issues.requires_manual_verify(db, iid)
    if action == "manualVerify" and not manual_verify_only:
        raise ValueError("自动执行用例请发起复测")
    if action == "manualVerify" and state != "ready":
        raise ValueError("当前缺陷状态不允许人工复测")
    changes = {}
    if action in ("confirm", "save"):
        values = json.loads(issue["record"])
        old_severity = values.get("severity") or defects.PENDING_SEVERITY
        for key, value in (body.record or {}).items():
            if key in ("severity", "severityReason"):
                value = value.strip()
                if key == "severity" and value != old_severity and value not in defects.SEVERITIES:
                    raise ValueError("严重程度仅允许致命、严重、一般、轻微")
                if key == "severityReason" and len(value) > 2000:
                    raise ValueError("严重程度判定依据最多 2000 字")
                values[key] = value
            if key in (
                "title",
                "steps",
                "preconditions",
                "expected",
                "actual",
                "evidence",
                "data",
                "module",
                "reporter",
            ):
                values[key] = value.strip()
        severity = values.get("severity") or defects.PENDING_SEVERITY
        if severity != old_severity and not values.get("severityReason", "").strip():
            raise ValueError("请填写严重程度判定依据")
        if action == "confirm":
            if not all(
                values.get(k) and str(values[k]).strip()
                for k in ("title", "steps", "expected", "actual")
            ):
                raise ValueError("请补齐标题、复现步骤、预期与实际结果")
            if severity not in defects.SEVERITIES and severity != old_severity:
                raise ValueError("请选择有效的严重程度")
            if severity == defects.PENDING_SEVERITY or not severity:
                raise ValueError("请评估缺陷严重程度")
            state, detail = "open", "确认缺陷"
            if severity != old_severity:
                detail += f" · 严重程度 {old_severity} → {severity} · {values['severityReason']}"
        else:
            detail = "补充缺陷信息"
            if severity != old_severity:
                detail += f" · 严重程度 {old_severity} → {severity} · {values['severityReason']}"
        changes["record"] = q.encode(values)
        if body.external is not None:
            changes["external"] = body.external.strip()
    elif action == "assign":
        handler = body.handler.strip()
        if not handler:
            raise ValueError("请填写处理人")
        if issue["handler"] == handler:
            raise ValueError("请指定不同的处理人")
        state = "assigned"
        changes["handler"] = handler
        detail = (
            f"由 {issue['handler']} 重新分配给 " if issue["handler"] else "分配给 "
        ) + handler
    elif action == "handle":
        if not issue["handler"] or not body.resolution.strip():
            raise ValueError("请先分配处理人并填写修复说明")
        state = "ready"
        changes.update(
            resolution=body.resolution.strip(), fix_version=body.fixVersion.strip()
        )
        detail = f"登记 {issue['handler']} 的修复说明 · {changes['resolution']}"
        if changes["fix_version"]:
            detail += " · 修复版本 " + changes["fix_version"]
    elif action == "close":
        if manual_verify_only:
            latest = db.execute(
                "SELECT action FROM qa_issue_events WHERE issue=? ORDER BY id DESC LIMIT 1",
                (iid,),
            ).fetchone()
            if not latest or latest["action"] != "manualVerify":
                raise ValueError("请先登记人工复测通过")
            state, detail = "closed", "确认人工复测结果并关闭缺陷"
        else:
            latest = latest_retest(db, iid)
            if (
                not latest
                or not all_originals_passed(db, iid, latest)
                or any(g["status"] in ("queued", "running") for g in latest["groups"])
            ):
                raise ValueError("原缺陷的必跑用例尚未全部通过")
            state, detail = "closed", "确认复测结果并关闭缺陷"
    elif action == "dismiss":
        state, detail = "closed", "直接关闭（非缺陷）"
    elif action == "manualVerify":
        state, detail = "verified", "人工复测通过"
    else:
        state, detail = ("assigned" if issue["handler"] else "open"), "重新打开缺陷"
        last = db.execute(
            "SELECT action,previous FROM qa_issue_events WHERE issue=? ORDER BY id DESC LIMIT 1",
            (iid,),
        ).fetchone()
        # Undo a dismissal at the stage where it occurred, including unconfirmed drafts.
        if (
            last
            and last["action"] == "dismiss"
            and last["previous"] in allowed["dismiss"]
        ):
            state = last["previous"]
    if body.remark.strip():
        detail += " · 备注 " + body.remark.strip()
    defects.transition(db, issue, actor, action, state, detail, **changes)
    if manual_only and action == "manualVerify":
        manual_issues.sync_manual_cases(db, tid, iid, passed=True, remark=body.remark)
    elif manual_only and action == "reopen":
        manual_issues.sync_manual_cases(db, tid, iid, passed=False)


def start(store, db, tid, iid, body, actor):
    issue = issue_row(db, tid, iid)
    fingerprint = q.digest({k: v for k, v in body.items() if k != "requestId"})
    prev = db.execute(
        "SELECT * FROM qa_retests WHERE ticket=? AND request=?",
        (tid, body["requestId"]),
    ).fetchone()
    if prev:
        if prev["signature"] != fingerprint or prev["issue"] != iid:
            raise ValueError("本次请求的复测范围已变化")
        return prev["id"]
    check_revision(issue, body.get("revision"))
    if issue["state"] not in ("ready", "verified"):
        raise ValueError("仅待复测或待关闭的缺陷可发起复测")
    if manual_issues.is_text_issue(db, iid):
        raise ValueError("该缺陷由文案登记且未关联执行用例，请由测试人员登记人工复测通过")
    if manual_issues.is_manual_issue(db, iid):
        raise ValueError("该缺陷关联手动执行用例，请由测试人员登记人工复测通过")
    if not db.execute(
        "SELECT 1 FROM qa_issue_sources WHERE issue=?", (iid,)
    ).fetchone():
        raise ValueError("缺少关联的原失败用例，无法复测")
    if active_blocks_retest(db, tid):
        raise ValueError("本单已有任务，请等待完成")
    blocked = requirement_qa.execution_block(db, tid)
    if blocked:
        raise ValueError(blocked)
    catalog.check_ticket_model(db, tid)
    ticket = json.loads(q.ticket_row(db, tid)["payload"])
    groups = body["targets"]
    if len({g["productId"] for g in groups}) != len(groups) or not any(
        g["productId"] == issue["product"] for g in groups
    ):
        raise ValueError("请为原缺陷产品及各关联产品分别指定一个执行目标")
    now = q.stamp()
    rid = db.execute(
        "INSERT INTO qa_retests(ticket,issue,request,signature,scope,created) VALUES(?,?,?,?,?,?)",
        (tid, iid, body["requestId"], fingerprint, body["scope"], now),
    ).lastrowid
    for g in groups:
        product = g["productId"]
        envs = environment_accounts.selected(
            db, ticket["projectId"], product, g["environmentIds"]
        )
        target = dict(
            projectId=ticket["projectId"],
            productId=product,
            product=db.execute(
                "SELECT name FROM products WHERE id=?", (product,)
            ).fetchone()[0],
            environmentIds=g["environmentIds"],
            testEnvironments=envs,
            target=environment_accounts.target(envs),
            kind=ticket["kind"],
            version=g["version"],
        )
        fingerprint = preflight.require(
            db, ticket["projectId"], product, g["environmentIds"], ticket["agentId"]
        )
        by_sig = {}
        if product == issue["product"]:
            for s in db.execute("SELECT * FROM qa_issue_sources WHERE issue=?", (iid,)):
                original = json.loads(s["snapshot"])
                definition = original.get("definition")
                if not definition:
                    raise ValueError("原批次缺少用例定义，请先补录该失败用例")
                key = q.signature(definition)
                by_sig.setdefault(key, {"definition": definition, "sources": []})[
                    "sources"
                ].append(
                    {
                        "kind": "original",
                        "ref": s["ref"],
                        "code": s["code"],
                        "signature": key,
                        "caseKind": "api"
                        if original["outcome"].get("pytest_nodeid") and original["target"].get("kind") not in ("ui", "stress")
                        else (original["target"].get("caseKinds") or {}).get(
                            s["code"], original["target"].get("kind")
                        ),
                    }
                )
        for choice in q.suite_items(db, product, g["suiteIds"], g["revisionIds"]):
            if not choice["approved"]:
                raise ValueError(
                    "回归用例尚未完成评审，请在提测单完成评审并将该版本入库"
                )
            d = choice["definition"]
            by_sig.setdefault(q.signature(d), {"definition": d, "sources": []})[
                "sources"
            ].extend(choice["sources"])
        if not by_sig:
            raise ValueError("关联产品至少要选一个套件或用例")
        items, definitions, ids = [], [], []
        for key, entry in by_sig.items():
            d = entry["definition"]
            code = d["用例编号"]
            if code in ids:
                code = f"RT-{len(ids) + 1}-" + key[:12]
            if execution_deferred(d.get("备注")):
                raise ValueError("包含需手动执行或暂缓执行的用例，请调整范围")
            ids.append(code)
            definitions.append(d | {"用例编号": code})
            items.append(
                {
                    "code": code,
                    "sourceCode": d["用例编号"],
                    "title": d["用例标题"],
                    "signature": key,
                    "sources": entry["sources"],
                }
            )
        casefiles.check_case_types(target["kind"], definitions)
        target["caseKinds"] = {
            item["code"]: "api"
            for item in items
            if any(s.get("caseKind") == "api" for s in item["sources"])
        }
        db.execute(
            "INSERT OR IGNORE INTO product_versions(product_id,name) VALUES(?,?)",
            (product, g["version"]),
        )
        run = db.execute(
            """INSERT INTO case_runs(ticket_id,request_key,mode,selection,definitions,created,updated)
            VALUES(?,?,'execute',?,?,?,?)""",
            (
                tid,
                f"retest-{rid}-{product}",
                q.encode(ids),
                q.encode(definitions),
                now,
                now,
            ),
        ).lastrowid
        db.execute("INSERT INTO qa_run_preflight VALUES(?,?)", (run, fingerprint))
        db.execute(
            "INSERT INTO qa_targets VALUES(?,?,?,?)",
            (run, rid, q.encode(target), q.encode(items)),
        )
    defects.transition(
        db, issue, actor, "retest", "retest", f"发起复测 #{rid} · {body['scope']}"
    )
    return rid


def suggestions(db, tid, scope):
    ticket = json.loads(q.ticket_row(db, tid)["payload"])
    history = ticket.get("regressionScope") or ""
    rows = db.execute(
        """SELECT s.id,s.name,s.version,p.id product,p.name productName,
        json_extract(v.definition,'$.测试模块') module,v.tags FROM qa_suites s
        JOIN products p ON p.id=s.product JOIN json_each(s.members) m JOIN qa_revisions v ON v.id=m.value
        WHERE p.projectId=? AND p.enabled ORDER BY p.name,s.name,v.id""",
        (ticket["projectId"],),
    )
    historical = set()
    for row in db.execute(
        """SELECT g.items FROM qa_targets g JOIN qa_retests r ON r.id=g.retest
            JOIN tickets t ON t.id=r.ticket WHERE json_extract(t.payload,'$.productId')=?
            AND r.scope=?""",
        (ticket.get("productId"), scope),
    ):
        historical.update(
            s.get("id")
            for item in json.loads(row[0])
            for s in item["sources"]
            if s["kind"] == "suite"
        )
    candidates = {}
    broad = any(word in scope for word in ("公共", "核心", "不明确", "不清楚", "未知"))
    for row in rows:
        reason = ""
        for label in [*json.loads(row["tags"]), row["module"]]:
            if label and label in scope:
                reason = "改动范围涉及「" + label + "」"
                break
            if label and label in history:
                reason = "历史影响涉及「" + label + "」"
        if not reason and row["id"] in historical:
            reason = "相同改动范围的历史复测曾选用"
        if not reason and broad and "核心" in row["name"]:
            reason = "公共链路或范围待明确，建议核对核心回归"
        if reason:
            candidates.setdefault(
                row["id"],
                dict(
                    productId=row["product"],
                    product=row["productName"],
                    suiteId=row["id"],
                    name=row["name"],
                    version=row["version"],
                    reason=reason,
                ),
            )
    return list(candidates.values())
