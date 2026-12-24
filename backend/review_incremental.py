"""Scoped re-review for manually edited or added test cases.

A complete review creates an immutable baseline.  Later manual changes only
revalidate the changed cases and the requirement/function slices they touch.
The merged result becomes the next baseline, so unrelated approvals and proof
remain usable without another whole-ticket review.
"""

from __future__ import annotations

import json
import re
import shutil
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from . import casefiles, coverage_audit, impact, quality as q, review_preflight


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def _doc_digest(value) -> str:
    return coverage_audit.digest(value)


def _root(store) -> Path:
    return store.directory / "review_baselines"


def _directory(store, relative: str) -> Path:
    path = (_root(store) / relative).resolve()
    if not path.is_relative_to(_root(store).resolve()):
        raise ValueError("评审基线目录无效")
    return path


def setup(db) -> None:
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS qa_review_baselines(
          id INTEGER PRIMARY KEY,
          ticket INTEGER NOT NULL REFERENCES tickets(id),
          version INTEGER NOT NULL,
          parent INTEGER REFERENCES qa_review_baselines(id),
          directory TEXT NOT NULL,
          contract_sha256 TEXT NOT NULL,
          cases_sha256 TEXT NOT NULL,
          audit_sha256 TEXT NOT NULL,
          verdict_sha256 TEXT NOT NULL,
          matrix_sha256 TEXT NOT NULL DEFAULT '',
          impact_sha256 TEXT NOT NULL DEFAULT '',
          analysis_sha256 TEXT NOT NULL DEFAULT '',
          created INTEGER NOT NULL,
          UNIQUE(ticket,version)
        );
        CREATE TABLE IF NOT EXISTS qa_review_state(
          ticket INTEGER PRIMARY KEY REFERENCES tickets(id),
          baseline INTEGER REFERENCES qa_review_baselines(id),
          scope TEXT NOT NULL DEFAULT ''
        );
        """
    )
    columns = {row[1] for row in db.execute("PRAGMA table_info(qa_review_baselines)")}
    if "analysis_sha256" not in columns:
        db.execute("ALTER TABLE qa_review_baselines ADD COLUMN analysis_sha256 TEXT NOT NULL DEFAULT ''")


def _artifact_paths(root: Path, project: str) -> dict[str, Path]:
    base = Path(root) / "projects" / project
    artifacts = base / "artifacts"
    return {
        "cases": base / "cases" / "test_cases.json",
        "contract": artifacts / "coverage_contract.json",
        "analysis": artifacts / "requirement_analysis.json",
        "audit": artifacts / "coverage_audit.json",
        "verdict": artifacts / "independent_review.json",
        "matrix": artifacts / "coverage_matrix.json",
        "impact": artifacts / "impact_analysis.json",
        "impact_md": artifacts / "impact_analysis.md",
    }


def _load_root(root: Path, project: str) -> dict:
    paths = _artifact_paths(root, project)
    cases_doc = _read(paths["cases"])
    rows = cases_doc.get("cases") if isinstance(cases_doc, dict) else cases_doc
    if not isinstance(rows, list):
        raise ValueError("评审基线缺少用例清单")
    contract = _read(paths["contract"])
    analysis = _read(paths["analysis"]) if paths["analysis"].is_file() else None
    audit = _read(paths["audit"])
    verdict = _read(paths["verdict"])
    matrix = _read(paths["matrix"]) if paths["matrix"].is_file() else {"project_id": project, "matrix": []}
    impact_doc = _read(paths["impact"]) if paths["impact"].is_file() else None
    return {
        "rows": rows,
        "contract": contract,
        "analysis": analysis,
        "audit": audit,
        "verdict": verdict,
        "matrix": matrix,
        "impact": impact_doc,
        "impact_md": paths["impact_md"].read_text(encoding="utf-8") if paths["impact_md"].is_file() else "",
    }


def _validate_docs(docs: dict, root: Path, contract: dict | None = None) -> None:
    contract = docs["contract"] if contract is None else contract
    rows = docs["rows"]
    audit = docs["audit"]
    analysis = docs.get("analysis")
    coverage_audit.validate(contract, audit, rows, root, analysis)
    if contract.get("independent_review"):
        verdict = docs.get("verdict")
        if not isinstance(verdict, dict) or verdict.get("mode") not in (None, "full", "incremental-merged"):
            raise ValueError("已通过的评审缺少可复用的独立复核结论")
        gaps = coverage_audit.independent_gaps(contract, rows, verdict, analysis)
        if gaps:
            raise ValueError("已通过的评审仍存在独立复核缺口")
    if contract.get("impact_context") is not None and contract.get("design_scope") != "smoke":
        if not isinstance(docs.get("impact"), dict):
            raise ValueError("评审基线缺少影响分析")
        impact.validate(contract["impact_context"], docs["impact"], rows)
        if not str(docs.get("impact_md") or "").strip():
            raise ValueError("评审基线缺少可阅读的影响分析文档")


def _copy_sources(source_root: Path, destination: Path, contract: dict) -> None:
    for item in contract.get("source_files", []):
        relative = Path(str(item.get("path") or ""))
        if not relative.parts or relative.is_absolute() or ".." in relative.parts:
            raise ValueError("评审基线来源路径无效")
        source = source_root / relative
        if not source.is_file() or source.is_symlink():
            raise ValueError("评审基线来源文件缺失：" + str(relative))
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def _write_materialized(store, directory: Path, project: str, docs: dict, source_root: Path, metadata: dict) -> None:
    artifacts = directory / "projects" / project / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    (directory / "projects" / project / "cases").mkdir(parents=True, exist_ok=True)
    _copy_sources(source_root, directory, docs["contract"])
    _write(artifacts / "coverage_contract.json", docs["contract"])
    if isinstance(docs.get("analysis"), dict):
        _write(artifacts / "requirement_analysis.json", docs["analysis"])
    _write(artifacts / "coverage_audit.json", docs["audit"])
    _write(artifacts / "independent_review.json", docs["verdict"])
    _write(artifacts / "coverage_matrix.json", docs["matrix"])
    if isinstance(docs.get("impact"), dict):
        _write(artifacts / "impact_analysis.json", docs["impact"])
        (artifacts / "impact_analysis.md").write_text(str(docs.get("impact_md") or ""), encoding="utf-8")
    _write(directory / "projects" / project / "cases" / "test_cases.json", {"project_id": project, "cases": docs["rows"]})
    _write(directory / "baseline.json", metadata)


def _insert_baseline(store, db, tid: int, directory: str, project: str, docs: dict, parent: int | None) -> int:
    version = db.execute(
        "SELECT coalesce(max(version),0)+1 FROM qa_review_baselines WHERE ticket=?", (tid,)
    ).fetchone()[0]
    baseline_id = db.execute(
        """INSERT INTO qa_review_baselines(
             ticket,version,parent,directory,contract_sha256,cases_sha256,audit_sha256,verdict_sha256,
             matrix_sha256,impact_sha256,analysis_sha256,created)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            tid,
            version,
            parent,
            directory,
            _doc_digest(docs["contract"]),
            coverage_audit.design_digest(docs["rows"]),
            _doc_digest(docs["audit"]),
            _doc_digest(docs["verdict"]),
            _doc_digest(docs["matrix"]),
            _doc_digest(docs["impact"]) if isinstance(docs.get("impact"), dict) else "",
            _doc_digest(docs["analysis"]) if isinstance(docs.get("analysis"), dict) else "",
            q.stamp(),
        ),
    ).lastrowid
    db.execute(
        """INSERT INTO qa_review_state(ticket,baseline,scope) VALUES(?,?,'')
           ON CONFLICT(ticket) DO UPDATE SET baseline=excluded.baseline,scope=''""",
        (tid, baseline_id),
    )
    return baseline_id


def capture_full(store, tid: int, root: Path, project: str) -> int | None:
    """Persist a successful complete review as the first reusable baseline."""
    try:
        docs = _load_root(root, project)
        if docs["contract"].get("design_scope") == "smoke":
            return None
        _validate_docs(docs, root)
    except (OSError, ValueError, TypeError, KeyError):
        return None
    base = _root(store)
    relative = f"qa-{tid}/v{coverage_audit.digest([coverage_audit.design_digest(docs['rows'])])[:10]}-{uuid4().hex[:6]}"
    destination = base / relative
    temporary = destination.with_name(destination.name + ".tmp")
    try:
        if temporary.exists():
            shutil.rmtree(temporary)
        with q.transaction(store, True) as db:
            q.ticket_row(db, tid)
            parent_row = db.execute(
                "SELECT b.id,b.version FROM qa_review_state s JOIN qa_review_baselines b ON b.id=s.baseline WHERE s.ticket=?",
                (tid,),
            ).fetchone()
            parent = parent_row["id"] if parent_row else None
            version = db.execute(
                "SELECT coalesce(max(version),0)+1 FROM qa_review_baselines WHERE ticket=?", (tid,)
            ).fetchone()[0]
            metadata = {"ticket": tid, "version": version, "parent": parent, "created": q.stamp(), "mode": "full"}
            _write_materialized(store, temporary, project, docs, root, metadata)
            temporary.replace(destination)
            return _insert_baseline(store, db, tid, relative, project, docs, parent)
    except Exception:
        if temporary.exists():
            shutil.rmtree(temporary, ignore_errors=True)
        if destination.exists() and not _baseline_registered(store, tid, relative):
            shutil.rmtree(destination, ignore_errors=True)
        raise


def _baseline_registered(store, tid: int, relative: str) -> bool:
    with q.transaction(store) as db:
        return bool(db.execute("SELECT 1 FROM qa_review_baselines WHERE ticket=? AND directory=?", (tid, relative)).fetchone())


def _state(store, db, tid: int):
    return db.execute(
        """SELECT s.baseline,s.scope,b.* FROM qa_review_state s
           LEFT JOIN qa_review_baselines b ON b.id=s.baseline WHERE s.ticket=?""",
        (tid,),
    ).fetchone()


def _load_baseline(store, record) -> dict:
    directory = _directory(store, record["directory"])
    project = f"qa-{record['ticket']}"
    docs = _load_root(directory, project)
    checks = [
        (_doc_digest(docs["contract"]), record["contract_sha256"], "需求基线"),
        (coverage_audit.design_digest(docs["rows"]), record["cases_sha256"], "用例基线"),
        (_doc_digest(docs["audit"]), record["audit_sha256"], "覆盖审计"),
        (_doc_digest(docs["verdict"]), record["verdict_sha256"], "独立复核"),
        (_doc_digest(docs["matrix"]), record["matrix_sha256"], "功能映射"),
        (_doc_digest(docs["impact"]) if isinstance(docs.get("impact"), dict) else "", record["impact_sha256"], "影响分析"),
        (_doc_digest(docs["analysis"]) if isinstance(docs.get("analysis"), dict) else "", record["analysis_sha256"], "需求分析与测试设计"),
    ]
    for actual, expected, label in checks:
        if actual != expected:
            raise ValueError(f"{label}基线校验失败，请重新完成完整评审")
    _validate_docs(docs, directory)
    docs["directory"] = directory
    return docs


def ensure_baseline(store, db, tid: int):
    """Return the current baseline record, migrating the latest complete run when possible."""
    state = _state(store, db, tid)
    if state and state["baseline"]:
        return db.execute("SELECT * FROM qa_review_baselines WHERE id=?", (state["baseline"],)).fetchone()

    runs = [r[0] for r in db.execute(
        "SELECT run FROM requirement_reviews WHERE ticket_id=? GROUP BY run ORDER BY max(id) DESC", (tid,)
    ).fetchall()]
    checkpoint = db.execute("SELECT checkpoint FROM qa_review_context WHERE ticket=?", (tid,)).fetchone()
    if checkpoint and checkpoint[0] and re.fullmatch(re.escape(f"qa-{tid}") + r"-[a-f0-9]{8}", checkpoint[0]):
        runs.append(checkpoint[0])
    current = q.working_definitions(db, tid)
    pending = {r["code"] for r in q.review_rows(db, tid) if r["decision"] != "approved"}
    for run in dict.fromkeys(runs):
        if not re.fullmatch(re.escape(f"qa-{tid}") + r"-[a-f0-9]{8}", run):
            continue
        root = store.directory / "runs" / run
        if root.is_symlink() or not root.is_dir():
            continue
        try:
            docs = _load_root(root, f"qa-{tid}")
            _validate_docs(docs, root)
            baseline = {r["用例编号"]: r for r in docs["rows"]}
            if set(baseline) != set(current):
                continue
            if any(
                code not in pending
                and q.signature(baseline[code]) != q.signature(current[code])
                for code in current
            ):
                continue
            # A pending edit is allowed to differ from the old snapshot while it is migrated.
            relative = f"qa-{tid}/v1-{uuid4().hex[:8]}"
            destination = _root(store) / relative
            temporary = destination.with_name(destination.name + ".tmp")
            metadata = {"ticket": tid, "version": 1, "parent": None, "created": q.stamp(), "mode": "migrated", "run": run}
            _write_materialized(store, temporary, f"qa-{tid}", docs, root, metadata)
            temporary.replace(destination)
            _insert_baseline(store, db, tid, relative, f"qa-{tid}", docs, None)
            return db.execute("SELECT * FROM qa_review_baselines WHERE ticket=? ORDER BY id DESC LIMIT 1", (tid,)).fetchone()
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return None


def _definition_map(rows: list[dict]) -> dict[str, dict]:
    return {str(row.get("用例编号")): row for row in rows if isinstance(row, dict) and row.get("用例编号")}


def _assertion_case_ids(value, target: set[str]) -> None:
    if isinstance(value, dict):
        code = value.get("case_id")
        if isinstance(code, str):
            target.add(code)
        for nested in value.values():
            _assertion_case_ids(nested, target)
    elif isinstance(value, list):
        for nested in value:
            _assertion_case_ids(nested, target)


def _feature_links(db, tid: int) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for row in db.execute("SELECT feature_id,code FROM qa_ticket_case_functions WHERE ticket=?", (tid,)):
        result.setdefault(row["feature_id"], set()).add(row["code"])
    return result


def _display_unit_title(unit_id: str, title: str) -> str:
    clean = title.lstrip("#").strip() or unit_id
    if clean == "产品答复":
        name = Path(unit_id.split("#", 1)[0]).stem
        match = re.search(r"(?:站内答复|答复)-(.+)$", name)
        return "产品答复 · " + (match.group(1) if match else name)
    return clean


def _scope_mapping(db, tid: int, docs: dict, scope_codes: set[str], current_defs: dict[str, dict], baseline_defs: dict[str, dict]):
    baseline_links = _feature_links(db, tid)
    matrix_rows = docs["matrix"].get("matrix", []) if isinstance(docs["matrix"], dict) else []
    nodes = {str(row.get("feature_id")): row for row in matrix_rows if isinstance(row, dict) and row.get("feature_id")}
    affected_features: set[str] = set()
    for feature_id, codes in baseline_links.items():
        if codes & scope_codes:
            affected_features.add(feature_id)
    baseline_modules = {
        str(baseline_defs[code].get("测试模块") or "").strip()
        for code in scope_codes if code in baseline_defs
    }
    current_modules = {
        str(current_defs[code].get("测试模块") or "").strip()
        for code in scope_codes if code in current_defs
    }
    touched_modules = (baseline_modules | current_modules) - {""}
    for feature_id, row in nodes.items():
        name = str(row.get("feature_point") or "").strip()
        if name and any(name == module or name in module for module in touched_modules):
            affected_features.add(feature_id)
    features = [
        {"featureId": feature_id, "featurePoint": str((nodes.get(feature_id) or {}).get("feature_point") or feature_id)}
        for feature_id in sorted(affected_features)
    ]

    unit_to_cases = coverage_audit.audit_unit_case_ids(docs["audit"])
    affected_units: set[str] = set()
    for unit_id, codes in unit_to_cases.items():
        if codes & scope_codes:
            affected_units.add(unit_id)
    feature_cases: set[str] = set()
    for feature_id in affected_features:
        feature_cases.update(baseline_links.get(feature_id, set()))
    for unit_id, codes in unit_to_cases.items():
        if codes & feature_cases:
            affected_units.add(unit_id)
    for module in touched_modules:
        same_module = {code for code, row in baseline_defs.items() if str(row.get("测试模块") or "").strip() == module}
        for unit_id, codes in unit_to_cases.items():
            if codes & same_module:
                affected_units.add(unit_id)
    valid_units = {
        str(unit.get("id")): _display_unit_title(str(unit.get("id")), str(unit.get("title") or unit.get("id")))
        for unit in docs["contract"].get("units", [])
    }
    affected_units &= set(valid_units)
    units = [{"id": unit_id, "title": valid_units[unit_id]} for unit_id in sorted(affected_units)]
    return features, units


def _empty_scope(mode: str, reason: str, **values) -> dict:
    return {
        "mode": mode,
        "available": False,
        "reason": reason,
        "baselineVersion": values.pop("baselineVersion", None),
        "added": values.pop("added", 0),
        "modified": values.pop("modified", 0),
        "unchanged": values.pop("unchanged", 0),
        "caseIds": values.pop("caseIds", []),
        "features": values.pop("features", []),
        "units": values.pop("units", []),
        "summary": values.pop("summary", ""),
        **values,
    }


def _summary(scope: dict) -> str:
    if scope["mode"] == "incremental":
        return (
            f"本次仅复核 {scope['modified']} 条修改、{scope['added']} 条新增，"
            f"涉及 {len(scope['features'])} 个功能点、{len(scope['units'])} 个需求章节，"
            f"其余 {scope['unchanged']} 条沿用已评审结论。"
        )
    if scope["mode"] == "initial-full":
        return f"尚未建立已通过基线，本次将完成首次完整评审，共 {scope['modified']} 条待评审用例。"
    return scope["reason"]


def _scope_from_preview(scope: dict) -> dict:
    return scope | {"summary": _summary(scope)}


def _frozen_view(scope: dict) -> dict:
    return _scope_from_preview({
        "mode": "incremental",
        "available": True,
        "reason": "",
        "baselineVersion": scope.get("baselineVersion"),
        "added": len(scope.get("addedCaseIds", [])),
        "modified": len(scope.get("modifiedCaseIds", [])),
        "unchanged": scope.get("unchanged", 0),
        "caseIds": scope.get("caseIds", []),
        "features": scope.get("features", []),
        "units": scope.get("units", []),
        "frozen": True,
    })


def preview(store, db, tid: int) -> dict:
    state = _state(store, db, tid)
    if state and state["scope"]:
        try:
            return _frozen_view(json.loads(state["scope"]))
        except (ValueError, TypeError):
            pass
    baseline = ensure_baseline(store, db, tid)
    rows = q.review_rows(db, tid)
    pending = {row["code"] for row in rows if row["decision"] != "approved"}
    ticket = q.ticket_row(db, tid)
    if not baseline:
        units, checkpoint = q.coverage(db, tid)
        if pending and ticket["status"] == "blocked" and checkpoint:
            links = _feature_links(db, tid)
            features = [
                {"featureId": feature_id, "featurePoint": feature_id}
                for feature_id, codes in sorted(links.items()) if codes & pending
            ]
            scope_units = [
                {"id": unit["id"], "title": unit.get("title", unit["id"])}
                for unit in units if set(unit.get("caseIds") or []) & pending
            ]
            return _scope_from_preview({
                "mode": "initial-full", "available": True, "reason": "", "baselineVersion": None,
                "added": 0, "modified": len(pending), "unchanged": len(rows) - len(pending),
                "caseIds": sorted(pending), "features": features, "units": scope_units,
            })
        return _scope_from_preview(_empty_scope(
            "unavailable", "尚未建立可复用的已通过评审基线，无法增量复核。请保留当前修改，平台不会自动启动全量评审。"
        ))
    try:
        docs = _load_baseline(store, baseline)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return _scope_from_preview(_empty_scope("unavailable", str(exc), baselineVersion=baseline["version"]))
    current_rows = q.working_definitions(db, tid)
    baseline_defs = _definition_map(docs["rows"])
    current_defs = dict(current_rows)
    added = set(current_defs) - set(baseline_defs)
    removed = set(baseline_defs) - set(current_defs)
    modified = {
        code for code in set(current_defs) & set(baseline_defs)
        if q.signature(current_defs[code]) != q.signature(baseline_defs[code])
    }
    changed = added | modified
    common = {"baselineVersion": baseline["version"], "unchanged": len(current_defs) - len(pending)}
    if removed:
        return _scope_from_preview(_empty_scope("unavailable", "检测到用例被移除，无法进行增量复核。", **common))
    if not pending:
        return _scope_from_preview(_empty_scope("unavailable", "暂无待评审的修改或新增用例。", **common))
    if pending != changed:
        return _scope_from_preview(_empty_scope(
            "unavailable", "待评审内容包含需求口径变化或基线不一致，需执行完整评审，本次未启动执行器。", **common
        ))
    features, units = _scope_mapping(db, tid, docs, pending, current_defs, baseline_defs)
    if not features and not units:
        return _scope_from_preview(_empty_scope(
            "unavailable", "修改或新增用例尚未关联有效功能点或需求章节，请先补充功能关联后再提交。", **common
        ))
    return _scope_from_preview({
        "mode": "incremental", "available": True, "reason": "", **common,
        "added": len(added & pending), "modified": len(modified & pending),
        "caseIds": sorted(pending), "features": features, "units": units,
    })


def freeze_scope(store, db, tid: int, review_batch: int | None = None) -> dict | None:
    """Validate and persist the exact scope for the queued incremental job.

    Returns None for the legacy first-review retry path.
    """
    view = preview(store, db, tid)
    if not view["available"]:
        raise ValueError(view["reason"])
    if view["mode"] == "initial-full":
        return None
    baseline_row = _state(store, db, tid)
    baseline = _load_baseline(store, baseline_row)
    current_rows = q.working_definitions(db, tid)
    baseline_defs = _definition_map(baseline["rows"])
    scope_codes = set(view["caseIds"])
    scope = {
        "schema": 1,
        "mode": "incremental",
        "baselineId": baseline_row["baseline"],
        "baselineVersion": baseline_row["version"],
        "caseIds": sorted(scope_codes),
        "addedCaseIds": sorted(code for code in scope_codes if code not in baseline_defs),
        "modifiedCaseIds": sorted(
            code for code in scope_codes
            if code in baseline_defs and q.signature(current_rows[code]) != q.signature(baseline_defs[code])
        ),
        "features": view["features"],
        "units": view["units"],
        "unchanged": view["unchanged"],
        "contractSha256": _doc_digest(baseline["contract"]),
        "baseCasesSha256": coverage_audit.design_digest(baseline["rows"]),
        "casesSha256": coverage_audit.design_digest(list(current_rows.values())),
        "baseAuditSha256": _doc_digest(baseline["audit"]),
        "baseVerdictSha256": _doc_digest(baseline["verdict"]),
        "signatures": {code: q.signature(current_rows[code]) for code in sorted(scope_codes)},
        "baseSignatures": {code: q.signature(baseline_defs[code]) for code in sorted(scope_codes) if code in baseline_defs},
        "reviewBatch": review_batch,
    }
    db.execute("UPDATE qa_review_state SET scope=? WHERE ticket=?", (q.encode(scope), tid))
    return scope


def _baseline_context(store, job: dict) -> tuple[dict, dict]:
    scope = job.get("incrementalReview")
    if not isinstance(scope, dict) or scope.get("mode") != "incremental":
        raise ValueError("缺少冻结的增量复核范围")
    tid = job["id"]
    with q.transaction(store) as db:
        state = _state(store, db, tid)
        if not state or state["baseline"] != scope.get("baselineId"):
            raise ValueError("评审基线已变化，请刷新后重新提交")
        docs = _load_baseline(store, state)
        current_rows = q.working_definitions(db, tid)
        pending = {row["code"] for row in q.review_rows(db, tid) if row["decision"] != "approved"}
        links = _feature_links(db, tid)
    if pending != set(scope["caseIds"]):
        raise ValueError("待评审用例已变化，请刷新后重新提交")
    if coverage_audit.design_digest(list(current_rows.values())) != scope.get("casesSha256"):
        raise ValueError("用例内容已变化，请刷新后重新提交")
    if _doc_digest(docs["contract"]) != scope.get("contractSha256"):
        raise ValueError("需求基线已变化，请刷新后重新提交")
    if coverage_audit.design_digest(docs["rows"]) != scope.get("baseCasesSha256"):
        raise ValueError("用例基线已变化，请刷新后重新提交")
    return docs, {"rows": current_rows, "links": links, "scope": scope}


def _source_excerpt(root: Path, contract: dict, unit_id: str, limit: int = 6000) -> str:
    match = re.match(r"(.+)#L(\d+)$", unit_id)
    if not match:
        return ""
    relative, start_text = match.groups()
    source = root / relative
    if not source.is_file() or source.suffix.lower() not in {".md", ".txt"}:
        return ""
    lines = source.read_text(encoding="utf-8-sig").splitlines()
    start = max(0, int(start_text) - 1)
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if re.match(r"^\s{0,3}#{1,6}\s+\S", lines[index]):
            end = index
            break
    return "\n".join(lines[start:end]).strip()[:limit]


def _assertions_for(value, scope_codes: set[str]) -> list[dict]:
    return [
        item for item in value
        if isinstance(item, dict) and item.get("case_id") in scope_codes
    ] if isinstance(value, list) else []


def _compact_point(point: dict, scope_codes: set[str]) -> dict:
    assertions = _assertions_for(point.get("assertions"), scope_codes)
    method_coverage = [
        item for item in point.get("method_coverage", [])
        if isinstance(item, dict) and item.get("case_id") in scope_codes
    ]
    scope_dimensions = {}
    unaffected_axes = []
    for axis, detail in (point.get("dimensions") or {}).items():
        if not isinstance(detail, dict):
            continue
        variants = []
        has_unaffected = False
        for variant in detail.get("variants", []):
            if not isinstance(variant, dict):
                continue
            scoped = _assertions_for(variant.get("assertions"), scope_codes)
            if scoped:
                variants.append({"value": variant.get("value", ""), "assertions": scoped})
            if any(
                isinstance(item, dict) and item.get("case_id") not in scope_codes
                for item in variant.get("assertions", [])
            ):
                has_unaffected = True
        if variants:
            scope_dimensions[axis] = {"variants": variants}
        if has_unaffected:
            unaffected_axes.append(axis)
    all_ids: set[str] = set()
    _assertion_case_ids(point, all_ids)
    return {
        "rule": point.get("rule", ""),
        "analysisRuleIds": list(point.get("analysis_rule_ids", [])),
        "scopeAssertions": assertions,
        "scopeMethodCoverage": method_coverage,
        "scopeDimensions": scope_dimensions,
        "axesWithUnaffectedCoverage": sorted(unaffected_axes),
        "hasUnaffectedAssertions": bool(all_ids - scope_codes),
    }


def prepare_run(store, job: dict, root: Path) -> dict:
    docs, current = _baseline_context(store, job)
    scope = current["scope"]
    project = f"qa-{job['id']}"
    base_defs = _definition_map(docs["rows"])
    current_defs = current["rows"]
    scope_codes = set(scope["caseIds"])
    unit_ids = [unit["id"] for unit in scope["units"]]
    feature_ids = [item["featureId"] for item in scope["features"]]
    matrix_rows = docs["matrix"].get("matrix", []) if isinstance(docs["matrix"], dict) else []
    features = [row for row in matrix_rows if isinstance(row, dict) and row.get("feature_id") in set(feature_ids)]
    audit_units = {unit["id"]: unit for unit in docs["audit"].get("units", []) if isinstance(unit, dict)}
    verdict_checks = {item.get("id"): item for item in docs["verdict"].get("checks", []) if isinstance(item, dict)}
    contract_units = {unit["id"]: unit for unit in docs["contract"].get("units", []) if isinstance(unit, dict)}
    evidence = {
        "unitEvidence": [
            {
                "contract": contract_units.get(unit_id, {"id": unit_id}),
                "baselineAudit": {
                    "id": unit_id,
                    "points": [
                        _compact_point(point, scope_codes)
                        for point in (audit_units.get(unit_id) or {}).get("points", [])
                        if isinstance(point, dict)
                    ],
                },
                "baselineVerdict": verdict_checks.get(unit_id),
                "sourceExcerpt": _source_excerpt(docs["directory"], docs["contract"], unit_id),
            }
            for unit_id in unit_ids
        ],
        "features": features,
    }
    analysis_doc = docs.get("analysis")
    if isinstance(analysis_doc, dict):
        affected_units = set(unit_ids)
        evidence["analysisRules"] = [
            rule for rule in analysis_doc.get("rules", [])
            if isinstance(rule, dict) and affected_units & set(rule.get("unit_ids", []))
        ]
    allowed_rules: list[dict] = []
    original = docs["audit"].get("original_review")
    if isinstance(original, dict):
        scoped_codes = set(scope.get("modifiedCaseIds", []))
        for file in original.get("files", []):
            if not isinstance(file, dict):
                continue
            for rule in file.get("rules", []):
                ids: set[str] = set()
                _assertion_case_ids(rule, ids)
                if ids & scoped_codes:
                    item = {"path": file.get("path"), "locator": rule.get("locator"), "rule": rule}
                    allowed_rules.append(item)
    evidence["originalRules"] = allowed_rules
    allowed_baseline = []
    for item in docs["audit"].get("baseline", []):
        ids: set[str] = set()
        _assertion_case_ids(item, ids)
        if ids & scope_codes:
            allowed_baseline.append(item)
    evidence["baselineAssertions"] = allowed_baseline
    scope_smoke = [item for item in docs["audit"].get("smoke", []) if set(item.get("case_ids", [])) & scope_codes]
    evidence["smoke"] = scope_smoke
    allowed_smoke = set(scope.get("scope_smoke_case_ids", []))
    allowed_smoke.update(
        code for item in scope_smoke for code in item.get("case_ids", []) if isinstance(code, str)
    )
    _write(root / "inputs/review-scope.json", {
        "ticket": job["id"], "project": project, "baselineVersion": scope["baselineVersion"],
        "contract_sha256": scope["contractSha256"], "base_cases_sha256": scope["baseCasesSha256"],
        "cases_sha256": scope["casesSha256"], "affected_unit_ids": unit_ids,
        "affected_feature_ids": feature_ids, "scope_case_ids": scope["caseIds"],
        "added_case_ids": scope["addedCaseIds"], "modified_case_ids": scope["modifiedCaseIds"],
        "unchanged_case_count": scope["unchanged"],
        "allowed_original_rules": [{"path": item["path"], "locator": item["locator"]} for item in allowed_rules],
        "allowed_baseline_ids": [item.get("id") for item in allowed_baseline],
        "scope_smoke_case_ids": sorted(scope_codes & {row["用例编号"] for row in current_defs.values() if str(row.get("备注", "")).startswith("【冒烟】")}),
        "allowed_smoke_case_ids": sorted(allowed_smoke),
    })
    _write(root / "inputs/scope-cases.json", {
        "cases": [current_defs[code] for code in sorted(scope_codes)],
        "previousCases": [base_defs[code] for code in scope.get("modifiedCaseIds", []) if code in base_defs],
    })
    _write(root / "inputs/scope-evidence.json", evidence)
    (root / "artifacts").mkdir(parents=True, exist_ok=True)
    return {
        "store": store, "job": job, "root": root, "project": project, "docs": docs,
        "current_rows": list(current_defs.values()), "current_defs": current_defs,
        "links": current["links"], "scope": scope, "unit_ids": unit_ids,
        "allowed_rules": {(item["path"], item["locator"]) for item in allowed_rules},
        "allowed_baseline": {item.get("id") for item in allowed_baseline},
    }


def primary_prompt(project: str) -> str:
    return f"""增量用例复核 projects/{project}。只复核本次修改和新增的用例及其影响范围。
先读取 inputs/review-scope.json、inputs/scope-cases.json、inputs/scope-evidence.json。不要读取或改写全量用例、完整需求文档或其他功能点，也不要执行业务操作，不要修改 cases/test_cases.json。
逐条核对 scope-cases.json 中当前用例与对应原始需求片段、已确认口径、基线覆盖断言、测试设计方法和功能点。根据规则重新检查等价类、边界、判定表、流程分支或权限场景是否仍被本次用例完整覆盖。两轮均须基于资料，不能仅自查覆盖矩阵。
只写 projects/{project}/artifacts/incremental_review.json，格式如下：
{{
  "mode": "incremental",
  "baseline_version": <review-scope.json 的 baselineVersion>,
  "contract_sha256": "<review-scope.json 的 contract_sha256>",
  "base_cases_sha256": "<review-scope.json 的 base_cases_sha256>",
  "cases_sha256": "<review-scope.json 的 cases_sha256>",
  "unit_patches": [每项含 id 和 points 增量补丁；必须恰好覆盖 affected_unit_ids。每个 point 含 rule、analysis_rule_ids、assertions（仅当前范围用例的新断言）、method_coverage（仅当前范围用例，每项含 rule_id、method、item_id、case_id，必须引用 scope-evidence.json 的 analysisRules 中已有方法条件）和 dimensions（仅当前范围用例在受影响维度的断言，无覆盖可写 not_applicable_reason）。平台会移除基线中本次用例的旧断言、方法映射并保留其他用例后合并。],
  "original_review_rules": [仅替换 allowed_original_rules 中确有需要修改的规则，每项含 path 和 rule（保持 locator、excerpt，更新 assertions/dimensions/status/reason）],
  "baseline_assertions": [仅替换 allowed_baseline_ids 中确有需要修改的历史基线断言，每项含 id、assertions],
  "smoke": [当前 scope 内【冒烟】用例的完整核心功能映射，字段含 core_function、source_unit_ids、case_ids、business_endpoint、readback；没有 scope 冒烟用例时为空数组],
  "review_notes": {{"round1": "第一轮针对本次范围的具体结论", "round2": "第二轮从原始资料反查的具体结论"}},
  "unresolved_gaps": ["如存在缺口，写明具体功能点和缺少的场景；通过时必须为空数组"]
}}
只能复核并报告结果，不得自动改写、扩充、删除或重编号用例。所有未受影响功能点和用例沿用基线结论。"""


def _replace_original_rules(audit: dict, replacements, allowed: set[tuple[str, str]]) -> None:
    if replacements is None:
        return
    if not isinstance(replacements, list):
        raise ValueError("增量原始规则替换格式无效")
    files = {item.get("path"): item for item in (audit.get("original_review") or {}).get("files", []) if isinstance(item, dict)}
    for item in replacements:
        if not isinstance(item, dict):
            raise ValueError("增量原始规则替换无效")
        key = (item.get("path"), (item.get("rule") or {}).get("locator"))
        if key not in allowed or key[0] not in files:
            raise ValueError("增量复核试图改写范围外的原始需求规则")
        rules = files[key[0]].get("rules", [])
        for index, existing in enumerate(rules):
            if existing.get("locator") == key[1]:
                if item["rule"].get("status") != existing.get("status"):
                    raise ValueError("增量复核不得降低已有原始需求规则的评审状态")
                rules[index] = item["rule"]
                break
        else:
            raise ValueError("增量原始规则定位不存在")


def _replace_baseline(audit: dict, replacements, allowed: set[str]) -> None:
    if replacements is None:
        return
    if not isinstance(replacements, list):
        raise ValueError("增量历史基线替换格式无效")
    items = audit.get("baseline", [])
    positions = {item.get("id"): index for index, item in enumerate(items) if isinstance(item, dict)}
    for replacement in replacements:
        ident = replacement.get("id") if isinstance(replacement, dict) else None
        if ident not in allowed or ident not in positions:
            raise ValueError("增量复核试图改写范围外的历史基线断言")
        items[positions[ident]] = replacement


def _merge_unit_patch(unit: dict, patch: dict, scope_codes: set[str]) -> dict:
    merged = json.loads(json.dumps(unit, ensure_ascii=False))
    points = merged.get("points", [])
    by_rule = {str(point.get("rule", "")): point for point in points if isinstance(point, dict)}
    # Preserve unaffected assertions and remove only the scope cases from proof.
    for point in points:
        if not isinstance(point, dict):
            continue
        point["assertions"] = [
            item for item in point.get("assertions", [])
            if not (isinstance(item, dict) and item.get("case_id") in scope_codes)
        ]
        point["method_coverage"] = [
            item for item in point.get("method_coverage", [])
            if not (isinstance(item, dict) and item.get("case_id") in scope_codes)
        ]
        dimensions = point.get("dimensions") or {}
        for axis in list(dimensions):
            detail = dimensions[axis]
            if not isinstance(detail, dict) or "variants" not in detail:
                continue
            variants = []
            for variant in detail.get("variants", []):
                kept = [
                    item for item in variant.get("assertions", [])
                    if not (isinstance(item, dict) and item.get("case_id") in scope_codes)
                ]
                if kept:
                    variants.append(variant | {"assertions": kept})
            if variants:
                detail["variants"] = variants
            else:
                dimensions.pop(axis, None)
        point["dimensions"] = dimensions

    patch_points = patch.get("points")
    if not isinstance(patch_points, list):
        raise ValueError("增量需求章节补丁缺少 points")
    for incoming in patch_points:
        if not isinstance(incoming, dict) or str(incoming.get("rule", "")) not in by_rule:
            raise ValueError("增量复核包含基线中不存在的验收规则")
        point = by_rule[str(incoming["rule"])]
        incoming_rule_ids = incoming.get("analysis_rule_ids")
        if incoming_rule_ids is not None:
            if not isinstance(incoming_rule_ids, list) or not all(isinstance(item, str) for item in incoming_rule_ids):
                raise ValueError("增量需求规则编号格式无效")
            point["analysis_rule_ids"] = list(dict.fromkeys([
                *point.get("analysis_rule_ids", []), *incoming_rule_ids,
            ]))
        new_assertions = incoming.get("assertions")
        if not isinstance(new_assertions, list):
            raise ValueError("增量复核断言格式无效")
        for item in new_assertions:
            if not isinstance(item, dict) or item.get("case_id") not in scope_codes:
                raise ValueError("增量复核断言超出本次用例范围")
        point.setdefault("assertions", []).extend(new_assertions)
        incoming_coverage = incoming.get("method_coverage")
        if incoming_coverage is None:
            incoming_coverage = []
        if not isinstance(incoming_coverage, list):
            raise ValueError("增量方法覆盖映射格式无效")
        for item in incoming_coverage:
            if not isinstance(item, dict) or item.get("case_id") not in scope_codes:
                raise ValueError("增量方法覆盖映射超出本次用例范围")
            point.setdefault("method_coverage", []).append(item)
        patch_dimensions = incoming.get("dimensions") or {}
        if not isinstance(patch_dimensions, dict):
            raise ValueError("增量复核维度格式无效")
        dimensions = point.setdefault("dimensions", {})
        for axis, detail in patch_dimensions.items():
            if not isinstance(detail, dict):
                raise ValueError("增量复核维度内容无效")
            if "not_applicable_reason" in detail:
                current = dimensions.get(axis) or {}
                if current.get("variants"):
                    raise ValueError("增量复核覆盖了未受影响用例的维度断言")
                dimensions[axis] = {"not_applicable_reason": str(detail["not_applicable_reason"])}
                continue
            variants = detail.get("variants")
            if not isinstance(variants, list):
                raise ValueError("增量复核维度缺少 variants")
            current = dimensions.setdefault(axis, {"variants": []})
            existing_variants = current.setdefault("variants", [])
            by_value = {str(item.get("value", "")): item for item in existing_variants if isinstance(item, dict)}
            for variant in variants:
                if not isinstance(variant, dict) or not isinstance(variant.get("assertions"), list):
                    raise ValueError("增量复核维度断言格式无效")
                additions = variant["assertions"]
                if not additions or any(
                    not isinstance(item, dict) or item.get("case_id") not in scope_codes
                    for item in additions
                ):
                    raise ValueError("增量复核维度断言超出本次用例范围")
                value = str(variant.get("value", ""))
                if value in by_value:
                    by_value[value].setdefault("assertions", []).extend(additions)
                else:
                    row = {"value": variant.get("value", ""), "assertions": list(additions)}
                    existing_variants.append(row)
                    by_value[value] = row
    merged["points"] = points
    return merged


def apply_primary(context: dict, output, root: Path) -> dict:
    scope = context["scope"]
    if not isinstance(output, dict) or output.get("mode") != "incremental":
        raise ValueError("增量复核未产出有效结果")
    for field, expected in (
        ("contract_sha256", scope["contractSha256"]),
        ("base_cases_sha256", scope["baseCasesSha256"]),
        ("cases_sha256", scope["casesSha256"]),
    ):
        if output.get(field) != expected:
            raise ValueError("增量复核结果与冻结版本不一致")
    if output.get("baseline_version") != scope["baselineVersion"]:
        raise ValueError("增量复核基线版本不一致")
    scope_codes = set(scope["caseIds"])
    gaps = output.get("unresolved_gaps") or []
    if gaps:
        raise ValueError("增量复核发现缺口：" + "；".join(str(item) for item in gaps)[:1000])
    patches = output.get("unit_patches")
    if not isinstance(patches, list):
        raise ValueError("增量复核缺少受影响需求章节")
    received = [item.get("id") for item in patches if isinstance(item, dict)]
    expected = set(context["unit_ids"])
    if len(received) != len(set(received)) or set(received) != expected:
        raise ValueError("增量复核没有恰好核对冻结范围的需求章节")
    audit = json.loads(json.dumps(context["docs"]["audit"], ensure_ascii=False))
    positions = {item.get("id"): index for index, item in enumerate(audit.get("units", [])) if isinstance(item, dict)}
    for patch in patches:
        if patch.get("id") not in positions:
            raise ValueError("增量复核包含无效需求章节")
        audit["units"][positions[patch["id"]]] = _merge_unit_patch(
            audit["units"][positions[patch["id"]]], patch, scope_codes
        )
    _replace_original_rules(audit, output.get("original_review_rules"), context["allowed_rules"])
    _replace_baseline(audit, output.get("baseline_assertions"), context["allowed_baseline"])
    smoke = output.get("smoke")
    if not isinstance(smoke, list):
        raise ValueError("增量复核缺少冒烟覆盖映射")
    allowed_smoke = set(scope.get("allowed_smoke_case_ids", scope_codes))
    for item in smoke:
        if not isinstance(item, dict) or not isinstance(item.get("case_ids"), list):
            raise ValueError("增量复核冒烟映射格式无效")
        if not set(item.get("case_ids", [])) <= allowed_smoke:
            raise ValueError("增量复核试图改写范围外的冒烟用例映射")
    audit["smoke"] = [
        item for item in audit.get("smoke", [])
        if not (isinstance(item, dict) and set(item.get("case_ids", [])) & scope_codes)
    ] + smoke
    notes = output.get("review_notes")
    if not isinstance(notes, dict) or not all(isinstance(notes.get(key), str) and notes.get(key, "").strip() for key in ("round1", "round2")):
        raise ValueError("增量复核缺少两轮具体评审说明")
    reviews = audit.get("reviews", [])
    if len(reviews) != 2:
        raise ValueError("评审基线缺少两轮评审记录")
    for index, key in enumerate(("round1", "round2")):
        reviews[index]["notes"] = (
            str(reviews[index].get("notes") or "").rstrip()
            + f"\n增量复核第{index + 1}轮："
            + notes[key].strip()
        )
        reviews[index]["round"] = index + 1
        reviews[index]["source_based"] = True
    audit["cases_sha256"] = scope["casesSha256"]
    audit["contract_sha256"] = scope["contractSha256"]
    audit["unresolved_gaps"] = []
    _validate_merged(context, audit)
    _write(root / "artifacts/incremental_review_merged_audit.json", audit)
    return audit


def _validate_merged(context: dict, audit: dict) -> None:
    coverage_audit.validate(
        context["docs"]["contract"], audit, context["current_rows"],
        context["docs"]["directory"], context["docs"].get("analysis"),
    )


def independent_prompt(project: str) -> str:
    return f"""增量独立复核 projects/{project}，只检查本次冻结的受影响需求章节，不重复全量复核，也不得修改用例或覆盖文件。
先读取 inputs/review-scope.json、inputs/scope-cases.json、inputs/incremental-independent.json。不要读取完整需求文档、全部用例或其他功能点，不得执行业务操作或修改已有材料。
输入中的 analysis_rules 是本次受影响规则及方法推导。独立按原始资料重新检查等价类、边界、判定表规则列、流程分支、状态迁移或权限场景，不只核对已有映射。
只写 projects/{project}/artifacts/incremental_independent.json，包含：
{{"mode":"incremental","base_cases_sha256":"<inputs/incremental-independent.json 的 base_cases_sha256>","contract_sha256":"<contract_sha256>","cases_sha256":"<cases_sha256>","checks":[{{"id":"<每个 affected_unit_ids 恰好一项>","status":"covered|gap","case_ids":["当前用例编号"],"reason":"原文依据及增量核验结论"}}],"method_reviews":[{{"rule_id":"<analysis_rules 的规则编号>","method":"<该方法名>","status":"confirmed|gap","reason":"独立推导依据"}}]}}
method_reviews 必须恰好覆盖 analysis_rules 中每条规则使用的每个方法。未受影响章节沿用基线，不要输出。存在遗漏时 status 写 gap 并在 reason 说明缺少的条件或场景。"""


def prepare_independent(context: dict, merged_audit: dict) -> None:
    scope = context["scope"]
    units = {item["id"]: item for item in merged_audit.get("units", []) if isinstance(item, dict)}
    affected = set(context["unit_ids"])
    analysis = context["docs"].get("analysis")
    rules = [
        rule for rule in (analysis or {}).get("rules", [])
        if isinstance(rule, dict) and affected & set(rule.get("unit_ids", []))
    ]
    _write(context["root"] / "inputs/incremental-independent.json", {
        "ticket": context["job"]["id"], "project": context["project"],
        "contract_sha256": scope["contractSha256"], "base_cases_sha256": scope["baseCasesSha256"],
        "cases_sha256": scope["casesSha256"], "affected_unit_ids": context["unit_ids"],
        "units": [units[unit_id] for unit_id in context["unit_ids"] if unit_id in units],
        "analysis_rules": rules,
    })


def apply_independent(context: dict, output) -> dict:
    if not isinstance(output, dict):
        raise ValueError("增量独立复核未产出有效结果")
    scope = context["scope"]
    baseline = context["docs"]["verdict"]
    try:
        verdict = coverage_audit.merge_incremental_review(
            context["docs"]["contract"], context["current_rows"], baseline, output,
            context["unit_ids"], context["docs"].get("analysis"),
        )
    except (ValueError, TypeError, KeyError) as exc:
        raise ValueError(str(exc)) from exc
    verdict["contract_sha256"] = scope["contractSha256"]
    verdict["cases_sha256"] = scope["casesSha256"]
    return verdict


def _updated_matrix(context: dict) -> dict:
    matrix = json.loads(json.dumps(context["docs"]["matrix"], ensure_ascii=False))
    rows = matrix.setdefault("matrix", []) if isinstance(matrix, dict) else []
    feature_ids = {item["featureId"] for item in context["scope"]["features"]}
    feature_names = {item["featureId"]: item["featurePoint"] for item in context["scope"]["features"]}
    current_codes = set(context["current_defs"])
    for row in rows:
        if not isinstance(row, dict) or row.get("feature_id") not in feature_ids:
            continue
        linked = set(context["links"].get(row["feature_id"], set()))
        name = feature_names.get(row["feature_id"], "")
        if name:
            linked.update(
                code for code in context["scope"]["caseIds"]
                if str(context["current_defs"][code].get("测试模块") or "").strip() == name
            )
        codes = sorted(linked & current_codes)
        row["case_ids"] = codes
        row["coverage_status"] = "covered" if codes else "uncovered"
    return matrix


def _updated_impact(context: dict) -> tuple[dict | None, str]:
    baseline = context["docs"].get("impact")
    if not isinstance(baseline, dict):
        return None, ""
    updated = json.loads(json.dumps(baseline, ensure_ascii=False))
    updated["cases_sha256"] = context["scope"]["casesSha256"]
    markdown = str(context["docs"].get("impact_md") or "").rstrip()
    markdown += "\n\n## 增量复核记录\n"
    markdown += f"第 {context['scope']['baselineVersion']} 版基线后，仅对本次 {len(context['scope']['caseIds'])} 条新增或修改用例及受影响功能点完成增量复核。\n"
    return updated, markdown


def commit_success(store, job: dict, lease: str, root: Path, context: dict, merged_audit: dict, merged_verdict: dict) -> int:
    scope = context["scope"]
    tid = job["id"]
    contract = context["docs"]["contract"]
    matrix = _updated_matrix(context)
    impact_doc, impact_md = _updated_impact(context)
    docs = {
        "rows": context["current_rows"], "contract": contract,
        "analysis": context["docs"].get("analysis"), "audit": merged_audit,
        "verdict": merged_verdict, "matrix": matrix, "impact": impact_doc, "impact_md": impact_md,
    }
    relative = f"qa-{tid}/v{scope['baselineVersion'] + 1}-{uuid4().hex[:8]}"
    destination = _root(store) / relative
    temporary = destination.with_name(destination.name + ".tmp")
    metadata = {
        "ticket": tid, "version": scope["baselineVersion"] + 1, "parent": scope["baselineId"],
        "created": q.stamp(), "mode": "incremental", "scope": scope["caseIds"],
    }
    if temporary.exists():
        shutil.rmtree(temporary)
    shutil.copytree(context["docs"]["directory"], temporary)
    artifacts = temporary / "projects" / context["project"] / "artifacts"
    _write(artifacts / "coverage_audit.json", merged_audit)
    _write(artifacts / "independent_review.json", merged_verdict)
    _write(artifacts / "coverage_matrix.json", matrix)
    if isinstance(impact_doc, dict):
        _write(artifacts / "impact_analysis.json", impact_doc)
        (artifacts / "impact_analysis.md").write_text(impact_md, encoding="utf-8")
    _write(temporary / "projects" / context["project"] / "cases/test_cases.json", {"project_id": context["project"], "cases": context["current_rows"]})
    _write(temporary / "baseline.json", metadata)
    temporary.replace(destination)
    try:
        with q.transaction(store, True) as db:
            ticket = q.ticket_row(db, tid)
            if ticket["status"] != "running" or ticket["lease"] != lease:
                raise ValueError("本次复核任务已停止或发生变化")
            state = _state(store, db, tid)
            if not state or state["baseline"] != scope["baselineId"] or not state["scope"]:
                raise ValueError("评审基线已变化，本次结果未写入")
            current = q.working_definitions(db, tid)
            if coverage_audit.design_digest(list(current.values())) != scope["casesSha256"]:
                raise ValueError("用例在复核期间发生变化，本次结果未写入")
            approval_at = q.stamp()
            answers = q.answers(db, tid)
            for code in scope["caseIds"]:
                definition = current[code]
                db.execute(
                    """INSERT OR REPLACE INTO qa_approvals(ticket,code,signature,decision,at,source)
                       VALUES(?,?,?,'approved',?,'incremental')""",
                    (tid, code, q.approval_token(definition, answers), approval_at),
                )
            db.execute(
                "DELETE FROM qa_design_drafts WHERE ticket=? AND code IN (SELECT value FROM json_each(?))",
                (tid, q.encode(scope["caseIds"])),
            )
            _insert_baseline(store, db, tid, relative, context["project"], docs, scope["baselineId"])
            db.execute("UPDATE qa_review_state SET scope='' WHERE ticket=?", (tid,))
            # The matrix is validated and merged before capture; manual links remain owned by the UI.
            from . import ticket_functions
            ticket_functions.capture_matrix(db, tid, matrix)
            q.capture_coverage(db, tid, contract, merged_audit, docs.get("analysis"))
            db.execute("UPDATE qa_review_context SET checkpoint=? WHERE ticket=?", (root.name, tid))
            review_preflight.wait_for_start(db, tid, root.name, scope.get("reviewBatch"))
            return state["baseline"]
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise


def finish_failure(store, job: dict, lease: str, reason: str) -> None:
    tid = job["id"]
    with q.transaction(store, True) as db:
        db.execute("UPDATE qa_review_state SET scope='' WHERE ticket=?", (tid,))
    note = "增量复核未通过：" + reason[:1200]
    store.finish(tid, lease, "blocked", {"awaitingQA": True, "note": note, "files": []}, {})
