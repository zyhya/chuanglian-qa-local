"""Ticket-level function tree, manual case import and deduplication."""

from __future__ import annotations

import json
from collections import defaultdict
from hashlib import sha256
from pathlib import Path

from . import case_imports
from . import quality as q


PATH_FIELDS = (
    "normal_path",
    "boundary_path",
    "empty_path",
    "exception_path",
    "recovery_path",
    "pagination_path",
)
PATH_LABELS = {
    "normal_path": "正常",
    "boundary_path": "边界",
    "empty_path": "空态",
    "exception_path": "异常",
    "recovery_path": "恢复",
    "pagination_path": "分页",
}


def _feature_nodes(matrix):
    rows = matrix.get("matrix") if isinstance(matrix, dict) else matrix
    if not isinstance(rows, list):
        return []
    nodes = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or not str(row.get("feature_id") or "").strip():
            continue
        feature_id = str(row["feature_id"]).strip()
        paths = {
            key: str(row.get(key) or "").strip()
            for key in PATH_FIELDS
            if str(row.get(key) or "").strip()
        }
        case_ids = [
            str(code).strip()
            for code in (row.get("case_ids") or [])
            if str(code).strip()
        ]
        nodes.append(
            {
                "feature_id": feature_id,
                "parent_id": str(row.get("parent_id") or "").strip(),
                "feature_point": str(row.get("feature_point") or feature_id).strip(),
                "source_type": str(row.get("source_type") or "").strip(),
                "source_ref": str(row.get("source_ref") or "").strip(),
                "risk_level": str(row.get("risk_level") or "").strip(),
                "paths": paths,
                "declared_status": str(row.get("coverage_status") or "uncovered").strip(),
                "uncovered_reason": str(row.get("uncovered_reason") or "").strip(),
                "sort_order": index,
                "case_ids": list(dict.fromkeys(case_ids)),
            }
        )
    return nodes


def _fallback_nodes(db, tid):
    units, _ = q.coverage(db, tid)
    nodes = []
    for index, unit in enumerate(units):
        if not isinstance(unit, dict) or not unit.get("id"):
            continue
        raw_id = str(unit["id"])
        feature_id = "SRC-" + sha256(raw_id.encode("utf-8")).hexdigest()[:8]
        rules = [str(rule).strip() for rule in unit.get("rules") or [] if str(rule).strip()]
        case_ids = set()
        for code in unit.get("caseIds") or []:
            if str(code).strip():
                case_ids.add(str(code).strip())
        for point in unit.get("points") or []:
            for code in point.get("caseIds") or []:
                if str(code).strip():
                    case_ids.add(str(code).strip())
        excluded = bool(unit.get("excluded"))
        gap = bool(unit.get("gap"))
        declared = "not_applicable" if excluded else ("covered" if case_ids else "uncovered")
        nodes.append(
            {
                "feature_id": feature_id,
                "parent_id": "",
                "feature_point": str(unit.get("title") or raw_id).strip(),
                "source_type": "coverage",
                "source_ref": raw_id,
                "risk_level": "",
                "paths": {"normal_path": "；".join(rules)} if rules else {},
                "declared_status": declared,
                "uncovered_reason": str(unit.get("reason") or ("覆盖复核发现缺口" if gap else "尚未关联用例")),
                "sort_order": index,
                "case_ids": sorted(case_ids),
            }
        )
    return nodes


def _matrix_path(runs_dir, tid):
    if runs_dir is None:
        return None
    root = Path(runs_dir)
    project = f"qa-{tid}"
    candidates = []
    for run in root.glob(project + "-*"):
        path = run / "projects" / project / "artifacts" / "coverage_matrix.json"
        if path.is_file():
            candidates.append(path)
    for path in sorted(candidates, key=lambda item: item.stat().st_mtime, reverse=True):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if _feature_nodes(doc):
            return doc
    return None


def _save_nodes(db, tid, nodes, *, replace):
    stamp = q.stamp()
    if replace:
        db.execute("DELETE FROM qa_ticket_functions WHERE ticket=?", (tid,))
        db.execute("DELETE FROM qa_ticket_case_functions WHERE ticket=? AND source='matrix'", (tid,))
    else:
        db.execute("DELETE FROM qa_ticket_functions WHERE ticket=?", (tid,))
        db.execute(
            """DELETE FROM qa_ticket_case_functions
               WHERE ticket=? AND feature_id NOT IN (SELECT feature_id FROM qa_ticket_functions WHERE ticket=?)""",
            (tid, tid),
        )
    for node in nodes:
        db.execute(
            """INSERT INTO qa_ticket_functions(
                   ticket,feature_id,parent_id,feature_point,source_type,source_ref,risk_level,
                   paths,declared_status,uncovered_reason,sort_order,updated
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(ticket,feature_id) DO UPDATE SET
                 parent_id=excluded.parent_id,feature_point=excluded.feature_point,
                 source_type=excluded.source_type,source_ref=excluded.source_ref,
                 risk_level=excluded.risk_level,paths=excluded.paths,
                 declared_status=excluded.declared_status,
                 uncovered_reason=excluded.uncovered_reason,
                 sort_order=excluded.sort_order,updated=excluded.updated""",
            (
                tid,
                node["feature_id"],
                node["parent_id"],
                node["feature_point"],
                node["source_type"],
                node["source_ref"],
                node["risk_level"],
                q.encode(node["paths"]),
                node["declared_status"],
                node["uncovered_reason"],
                node["sort_order"],
                stamp,
            ),
        )


def capture_matrix(db, tid, matrix):
    nodes = _feature_nodes(matrix)
    if not nodes:
        return False
    feature_ids = {node["feature_id"] for node in nodes}
    _save_nodes(db, tid, nodes, replace=True)
    db.execute(
        """DELETE FROM qa_ticket_case_functions
           WHERE ticket=? AND (source='matrix' OR feature_id NOT IN (SELECT value FROM json_each(?)))""",
        (tid, q.encode(sorted(feature_ids))),
    )
    stamp = q.stamp()
    for node in nodes:
        for code in node["case_ids"]:
            db.execute(
                """INSERT INTO qa_ticket_case_functions(ticket,feature_id,code,source,updated)
                   VALUES(?,?,?,'matrix',?)
                   ON CONFLICT(ticket,feature_id,code) DO UPDATE SET
                     source=CASE WHEN qa_ticket_case_functions.source='manual' THEN 'manual' ELSE 'matrix' END,
                     updated=excluded.updated""",
                (tid, node["feature_id"], code, stamp),
            )
    return True


def ensure(db, tid, runs_dir=None):
    existing = db.execute("SELECT count(*) FROM qa_ticket_functions WHERE ticket=?", (tid,)).fetchone()[0]
    if existing:
        return
    matrix = _matrix_path(runs_dir, tid)
    if matrix and capture_matrix(db, tid, matrix):
        return
    nodes = _fallback_nodes(db, tid)
    if not nodes:
        return
    _save_nodes(db, tid, nodes, replace=True)
    stamp = q.stamp()
    for node in nodes:
        for code in node["case_ids"]:
            db.execute(
                """INSERT INTO qa_ticket_case_functions(ticket,feature_id,code,source,updated)
                   VALUES(?,?,?,'matrix',?)
                   ON CONFLICT(ticket,feature_id,code) DO NOTHING""",
                (tid, node["feature_id"], code, stamp),
            )


def _linked_codes(db, tid):
    linked = defaultdict(set)
    for row in db.execute(
        "SELECT feature_id,code FROM qa_ticket_case_functions WHERE ticket=?", (tid,)
    ):
        linked[row["feature_id"]].add(row["code"])
    return linked


def snapshot(db, tid, runs_dir=None):
    ensure(db, tid, runs_dir)
    definitions = q.working_definitions(db, tid)
    reviews = {row["code"]: row for row in q.review_rows(db, tid)}
    links = _linked_codes(db, tid)
    nodes = []
    counts = {"covered": 0, "pending": 0, "uncovered": 0, "excluded": 0}
    for row in db.execute(
        """SELECT * FROM qa_ticket_functions WHERE ticket=?
           ORDER BY sort_order,feature_id""",
        (tid,),
    ):
        feature_id = row["feature_id"]
        codes = sorted(code for code in links.get(feature_id, set()) if code in definitions)
        approved = [code for code in codes if reviews.get(code, {}).get("decision") == "approved"]
        pending = [code for code in codes if code not in approved]
        declared = row["declared_status"]
        if declared == "not_applicable":
            state = "excluded"
        elif pending:
            state = "pending"
        elif codes and declared == "covered":
            state = "covered"
        elif codes:
            state = "pending"
        else:
            state = "uncovered"
        counts[state] += 1
        nodes.append(
            {
                "featureId": feature_id,
                "parentId": row["parent_id"] or None,
                "featurePoint": row["feature_point"],
                "sourceType": row["source_type"],
                "sourceRef": row["source_ref"],
                "riskLevel": row["risk_level"],
                "paths": [
                    {"key": key, "label": PATH_LABELS[key], "value": value}
                    for key, value in json.loads(row["paths"] or "{}").items()
                    if str(value).strip()
                ],
                "declaredStatus": declared,
                "state": state,
                "uncoveredReason": row["uncovered_reason"] if state == "uncovered" else "",
                "caseIds": codes,
                "approvedCaseIds": approved,
                "pendingCaseIds": pending,
                "linkedCases": [
                    {
                        "code": code,
                        "title": str(definitions[code].get("用例标题") or code),
                        "priority": str(definitions[code].get("优先级") or ""),
                        "decision": reviews.get(code, {}).get("decision") or "pending",
                    }
                    for code in codes
                ],
            }
        )
    return {"nodes": nodes, "summary": {"total": len(nodes), **counts}}


def write_run_snapshot(store, tid, root):
    runs = store.directory / "runs"
    with q.transaction(store, True) as db:
        ensure(db, tid, runs)
        tree = snapshot(db, tid)
        links = [
            {"featureId": row["feature_id"], "code": row["code"], "source": row["source"]}
            for row in db.execute(
                "SELECT feature_id,code,source FROM qa_ticket_case_functions WHERE ticket=? ORDER BY feature_id,code",
                (tid,),
            )
        ]
    if not tree["nodes"]:
        return False
    folder = Path(root) / "inputs"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ticket-functions.json").write_text(
        json.dumps({"ticket": tid, "functionTree": tree, "links": links}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return True


def link_case(db, tid, code, feature_id, source="manual"):
    feature_id = str(feature_id or "").strip()
    if not feature_id:
        return
    if not db.execute(
        "SELECT 1 FROM qa_ticket_functions WHERE ticket=? AND feature_id=?", (tid, feature_id)
    ).fetchone():
        raise ValueError(f"功能点不存在：{feature_id}")
    db.execute(
        """INSERT INTO qa_ticket_case_functions(ticket,feature_id,code,source,updated)
           VALUES(?,?,?,?,?)
           ON CONFLICT(ticket,feature_id,code) DO UPDATE SET
             source=CASE WHEN qa_ticket_case_functions.source='manual' THEN 'manual' ELSE excluded.source END,
             updated=excluded.updated""",
        (tid, feature_id, code, source, q.stamp()),
    )


def _feature_values(row):
    values = []
    for key in ("功能点编号", "功能点"):
        raw = row.get(key)
        if isinstance(raw, list):
            values.extend(str(item).strip() for item in raw if str(item).strip())
        elif raw is not None:
            values.extend(
                item.strip()
                for item in str(raw).replace("，", ",").replace("、", ",").replace("；", ",").split(",")
                if item.strip()
            )
    return list(dict.fromkeys(values))


def _resolve_features(nodes, values, default_feature_id=""):
    tokens = values or ([default_feature_id] if default_feature_id else [])
    if not tokens:
        return [], ["未指定功能点"]
    by_id = {node["featureId"]: node for node in nodes}
    by_id_fold = {key.casefold(): key for key in by_id}
    by_name = {node["featurePoint"].casefold(): node["featureId"] for node in nodes}
    matched, invalid = [], []
    for token in tokens:
        key = by_id_fold.get(token.casefold()) or by_name.get(token.casefold())
        if key:
            if key not in matched:
                matched.append(key)
        else:
            invalid.append(token)
    return matched, invalid


def _existing_signatures(db, tid):
    rows = q.working_definitions(db, tid)
    by_code = {code: q.signature(definition) for code, definition in rows.items()}
    by_signature = defaultdict(list)
    for code, signature in by_code.items():
        by_signature[signature].append(code)
    return rows, by_code, by_signature


def _library_signatures(db, tid):
    payload = json.loads(q.ticket_row(db, tid)["payload"])
    product = payload.get("productId")
    if not product:
        return set()
    return {
        row[0]
        for row in db.execute(
            """SELECT DISTINCT v.signature FROM qa_revisions v
               JOIN qa_library l ON l.id=v.item WHERE l.product=?""",
            (product,),
        )
    }


def _import_plan(db, tid, filename, rows, default_feature_id, nodes):
    definitions, by_code, by_signature = _existing_signatures(db, tid)
    reviews = {row["code"]: row for row in q.review_rows(db, tid)}
    library_signatures = _library_signatures(db, tid)
    nodes_by_id = {node["featureId"]: node for node in nodes}
    default_id = str(default_feature_id or "").strip()
    if default_id and default_id not in nodes_by_id:
        raise ValueError(f"所选功能点不存在：{default_id}")
    seen_loc, seen_code, seen_sig = {}, {}, {}
    plan = []
    for entry in rows:
        location = entry["location"]
        code = str(entry["definition"].get("用例编号") or "").strip()
        raw_features = _feature_values(entry["definition"])
        definition = {
            key: value
            for key, value in entry["definition"].items()
            if key not in ("功能点", "功能点编号")
        }
        features, invalid_features = _resolve_features(nodes, raw_features, default_id)
        if features:
            first = nodes_by_id[features[0]]
            if not str(definition.get("测试模块") or "").strip():
                definition["测试模块"] = first["featurePoint"]
            if not str(definition.get("需求依据") or "").strip():
                definition["需求依据"] = first["sourceRef"] or first["featurePoint"]
        signature = q.signature(definition)
        action = "new"
        existing_code = ""
        reason = ""
        if code in seen_code:
            earlier = seen_code[code]
            if earlier["signature"] == signature:
                action, existing_code = "unchanged", code
                earlier["featureIds"] = list(dict.fromkeys([*earlier["featureIds"], *features]))
                reason = f"与{seen_loc[code]}重复，已自动合并"
            else:
                action, existing_code = "conflict", code
                reason = f"用例编号与{seen_loc[code]}重复但内容不同"
        elif signature in seen_sig:
            action, existing_code = "merged", seen_sig[signature]
            reason = f"与{seen_loc[seen_sig[signature]]}内容相同，复用已有用例"
        elif code in definitions:
            existing_code = code
            if by_code[code] == signature:
                action = "unchanged"
                reason = "当前提测单已有完全相同用例"
            else:
                action = "update"
                reason = "用例编号已存在，确认后更新为待评审版本"
        elif by_signature.get(signature):
            action, existing_code = "merged", sorted(by_signature[signature])[0]
            reason = "内容与当前提测单已有用例相同，复用已有编号"
        library_match = action == "new" and signature in library_signatures
        if library_match:
            reason = "产品用例库已有相同内容，评审入库时复用已有产品用例"
        if invalid_features or not features:
            if action != "conflict":
                action = "unmapped"
            reason = (reason + "；" if reason else "") + "未匹配功能点：" + "、".join(invalid_features or ["未指定"])
        item = {
            "location": location,
            "code": code,
            "title": str(definition.get("用例标题") or code),
            "priority": str(definition.get("优先级") or ""),
            "action": action,
            "existingCode": existing_code,
            "featureIds": features,
            "reason": reason,
            "libraryMatch": library_match,
            "signature": signature,
            "definition": definition,
            "token": reviews.get(existing_code or code, {}).get("token", ""),
        }
        plan.append(item)
        seen_code.setdefault(code, item)
        seen_sig.setdefault(signature, code)
        seen_loc.setdefault(code, location)
        seen_loc.setdefault(signature, location)
    counts = {key: 0 for key in ("new", "update", "unchanged", "merged", "conflict", "unmapped")}
    for item in plan:
        counts[item["action"]] += 1
    state = [[code, by_code[code]] for code in sorted(by_code)]
    token = q.digest(
        [
            tid,
            filename,
            default_id,
            counts,
            [[item["code"], item["signature"], item["action"], item["existingCode"], item["featureIds"]] for item in plan],
            state,
        ]
    )
    file_key = q.digest([filename, [[row["location"], row["definition"]] for row in rows]])
    result = {
        **counts,
        "added": counts["new"],
        "updated": counts["update"],
        "skipped": counts["unchanged"],
        "total": len(plan),
        "token": token,
        "fileKey": file_key,
    }
    return result, plan, reviews


def preview(db, tid, filename, rows, default_feature_id=""):
    if q.active(db, tid):
        raise ValueError("请等待当前用例任务结束")
    tree = snapshot(db, tid)
    result, plan, _ = _import_plan(db, tid, filename, rows, default_feature_id, tree["nodes"])
    return result | {"rows": [{key: value for key, value in item.items() if key not in ("definition", "signature", "token")} for item in plan[:200]]}


def confirm(db, tid, filename, rows, default_feature_id, expected):
    if not expected:
        raise ValueError("请先预览用例文件")
    file_key = q.digest([filename, [[row["location"], row["definition"]] for row in rows]])
    receipt = db.execute(
        "SELECT summary FROM qa_ticket_case_imports WHERE ticket=? AND token=?", (tid, expected)
    ).fetchone()
    if receipt:
        stored = json.loads(receipt[0])
        if stored.get("fileKey") == file_key:
            return stored["result"]
    if q.active(db, tid):
        raise ValueError("请等待当前用例任务结束")
    tree = snapshot(db, tid)
    result, plan, reviews = _import_plan(db, tid, filename, rows, default_feature_id, tree["nodes"])
    if result["token"] != expected:
        raise ValueError("用例或功能树已变化，请重新预览文件")
    blocking = [item for item in plan if item["action"] in ("conflict", "unmapped")]
    if blocking:
        details = "；".join(f"{item['location']} {item['reason']}" for item in blocking[:5])
        raise ValueError("导入文件仍有冲突或未匹配功能点：" + details)
    edits, links = [], defaultdict(set)
    for item in plan:
        action = item["action"]
        target_code = item["existingCode"] if action in ("unchanged", "merged") else item["code"]
        links[target_code].update(item["featureIds"])
        if action == "new":
            edits.append({"code": item["code"], "token": "", "definition": item["definition"]})
        elif action == "update":
            edits.append(
                {
                    "code": item["code"],
                    "token": reviews.get(item["code"], {}).get("token", ""),
                    "definition": item["definition"],
                }
            )
    if edits:
        q.review(db, tid, edits, "edit", False)
    for code, feature_ids in links.items():
        for feature_id in sorted(feature_ids):
            link_case(db, tid, code, feature_id, "manual")
    result = {
        "added": result["new"],
        "updated": result["update"],
        "skipped": result["unchanged"],
        "merged": result["merged"],
        "linked": sum(len(items) for items in links.values()),
        "total": result["total"],
        "changedCodes": sorted({item["code"] for item in plan if item["action"] in ("new", "update")}),
    }
    db.execute(
        """INSERT INTO qa_ticket_case_imports(ticket,token,summary) VALUES(?,?,?)
           ON CONFLICT(ticket,token) DO UPDATE SET summary=excluded.summary""",
        (tid, expected, q.encode({"fileKey": file_key, "result": result})),
    )
    return result
