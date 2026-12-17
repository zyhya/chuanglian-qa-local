"""Source-to-case reconciliation. Shared verbatim with the platform adapter."""
from __future__ import annotations
import hashlib
import json
import re
from pathlib import Path

DESIGN_FIELDS = ('用例编号', '测试模块', '用例标题', '前置条件', '操作步骤', '预期结果', '需求依据', 'case_type')
AXES = ('normal', 'boundary', 'invalid', 'state', 'permission', 'pagination', 'recovery')
SOURCE_TYPES = {'.md', '.txt', '.docx', '.doc', '.pdf', '.xlsx', '.xls', '.csv', '.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp'}


def execution_deferred(notes):
    return any(marker in str(notes) for marker in ('手动执行', '【暂缓执行】', '学员端暂缓执行'))

def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()

def design_digest(rows):
    return digest([
        {k: r.get(k) for k in DESIGN_FIELDS}
        | {'smoke': str(r.get('备注', '')).startswith('【冒烟】')}
        | ({'execution_deferred': True} if execution_deferred(r.get('备注')) else {})
        | ({'测试数据方案': r['测试数据方案']} if '测试数据方案' in r else {})
        for r in sorted(rows, key=lambda r: r['用例编号'])
    ])

def build_contract(root, sources, baseline=(), approved_exclusions=None):
    root = Path(root).resolve()
    units = []
    for name in sources:
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError('需求来源不存在或越出工作目录: ' + str(name))
        raw = path.read_bytes()
        if path.suffix.lower() in {'.md', '.txt'}:
            lines = raw.decode('utf-8-sig').splitlines()
            starts = [i for i, line in enumerate(lines) if re.match(r'^\s{0,3}#{1,6}\s+\S', line)]
            if not starts or starts[0] != 0:
                starts.insert(0, 0)
            for index, start in enumerate(starts):
                stop = starts[index+1] if index+1 < len(starts) else len(lines)
                content = '\n'.join(lines[start:stop]).strip()
                if content:
                    units.append(dict(id=f'{name}#L{start+1}', source=name, title=lines[start] if lines else name, sha256=digest(content)))
        else:
            # Binary documents require a separate page/section inventory during review.
            units.append(dict(id=f'{name}#document', source=name, title=name, sha256=hashlib.sha256(raw).hexdigest()))
    if not units:
        raise ValueError('缺少原始需求来源；提测摘要可登记为来源，但不能替代已提供的完整附件')
    return dict(schema_version=1, source_files=[dict(path=n, sha256=hashlib.sha256((root/n).read_bytes()).hexdigest()) for n in sources], units=units, baseline_ids=list(baseline), approved_exclusions=approved_exclusions or {})

def source_lines(path):
    """Anchor textual requirements independently of the reviewer’s checklist."""
    if path.suffix.lower() not in {'.md', '.txt'}:
        return {}
    return {
        f'L{number}': line.strip()
        for number, line in enumerate(path.read_text(encoding='utf-8-sig').splitlines(), 1)
        if line.strip() and not re.match(r'^\s*(?:!\[[^\]]*\]\([^)]*\)\s*$|来源：|[-|: ]+$)', line)
    }


def validate_original_sources(contract, audit, root, assertions, dimensions, check):
    original = contract.get('original_review')
    if not original:
        return
    check(root is not None, '无法核对原始需求文件')
    root = Path(root).resolve()
    proof = audit.get('original_review')
    check(isinstance(proof, dict), '缺少原始需求逐项反查记录')
    files = proof.get('files')
    check(isinstance(files, list) and all(isinstance(f, dict) and isinstance(f.get('path'), str) for f in files),
          '原始需求文件记录无效')
    paths = {f['path'] for f in files}
    check(len(paths) == len(files) and paths, '原始需求来源为空或重复')
    expected = set(original.get('attachments', []))
    if original.get('prototype'):
        method = proof.get('prototype_method')
        if method == 'snapshot':
            snapshot = set(original.get('snapshot', []))
            check(original.get('snapshot_complete') is True and snapshot, '原型快照未完整读取正文及配图')
            expected.update(snapshot)
        elif method == 'attachment':
            basis = proof.get('replacement_basis')
            check(proof.get('replacement_path') in expected and isinstance(basis, str) and bool(basis.strip()),
                  '须说明哪份已上传原始需求附件可作为完整替代资料')
        elif method == 'capture':
            folder = original.get('capture_dir', '')
            captured = paths - expected
            check(folder and captured and all(Path(p).is_relative_to(folder) and '..' not in Path(p).parts for p in captured),
                  '缺少原型正文或原图留档')
            check(all(Path(p).suffix.lower() in SOURCE_TYPES for p in captured), '原型留档必须是原始需求文档或图像')
            capture_basis = proof.get('capture_basis')
            check(isinstance(capture_basis, str) and bool(capture_basis.strip()), '须记录原型正文和配图的取材范围')
            expected.update(captured)
        else:
            check(False, '原型正文或配图未核实。请读取完整快照、留存原始资料或核对完整替代附件')
    check(paths == expected, '已登记的原始需求来源遗漏或超出本单授权范围')
    reviewed_business_rule = False
    for item in files:
        name = item['path']
        path = root / name
        check(path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root)
              and path.stat().st_size <= 20 * 1024 * 1024, '原始需求文件无效或不存在：' + name)
        raw = path.read_bytes()
        check(raw and item.get('sha256') == hashlib.sha256(raw).hexdigest(), '原始需求文件未核对或已变化：' + name)
        rules = item.get('rules')
        check(isinstance(rules, list) and bool(rules) and all(isinstance(rule, dict) for rule in rules),
              '原始需求缺少逐项规则：' + name)
        anchors = [rule.get('locator') for rule in rules]
        check(all(isinstance(anchor, str) and anchor.strip() for anchor in anchors), '原始需求定位为空：' + name)
        lines = source_lines(path)
        if path.suffix.lower() in {'.md', '.txt'}:
            images = re.findall(r'!\[[^\]]*\]\(\s*<?([^\s)>]+)>?(?:\s+"[^"]*")?\s*\)', raw.decode('utf-8-sig'))
            for image in images:
                asset = (path.parent / image).resolve()
                check(asset.is_relative_to(root) and asset.relative_to(root).as_posix() in paths,
                      '配图未留档或未关联原始需求审计：' + name + ' → ' + image)
            check(set(anchors) == set(lines) if lines else bool(images), '原始需求正文有未核对的条款：' + name)
        for rule in rules:
            label = f"{name}#{rule['locator']}"
            excerpt = rule.get('excerpt', '')
            check(isinstance(excerpt, str) and bool(excerpt.strip())
                  and (not lines or excerpt in lines[rule['locator']]), '缺少可定位的原文依据：' + label)
            status = rule.get('status')
            reason = rule.get('reason')
            check(status in ('covered', 'context', 'later', 'excluded'), '原始需求规则缺少有效评审状态：' + label)
            if status == 'context' or (status == 'later' and contract.get('design_scope') == 'smoke'):
                check(isinstance(reason, str) and bool(reason.strip()), '说明为何本轮没有对应断言：' + label)
            elif status == 'excluded':
                approved = contract.get('approved_exclusions', {}).get(label)
                check(bool(approved) and rule.get('approval') == approved, '范围排除没有用户确认依据：' + label)
                reviewed_business_rule = True
            elif status == 'covered':
                assertions(rule.get('assertions'), label)
                if contract.get('design_scope') != 'smoke':
                    dimensions(rule.get('dimensions'), label)
                reviewed_business_rule = True
            else:
                check(False, '全量评审不能延后核对原始需求：' + label)
    check(reviewed_business_rule, '原始需求缺少可验收规则到用例预期的映射')


def validate(contract, audit, rows, root=None):
    def check(ok, reason):
        if not ok: raise ValueError('覆盖评审未通过: ' + reason)
    check(isinstance(audit, dict) and isinstance(contract, dict), '评审文件格式错误')
    check(audit.get('contract_sha256') == digest(contract), '需求清单版本不一致')
    check(audit.get('cases_sha256') == design_digest(rows), '用例已变更，需重新评审预期及覆盖关系')
    ids = [r['用例编号'] for r in rows]
    check(bool(ids) and len(ids) == len(set(ids)), '用例为空或编号重复')
    byid = {r['用例编号']: r for r in rows}
    if root is not None:
        root = Path(root).resolve()
        for item in contract['source_files']:
            p = (root / item['path']).resolve()
            check(p.is_relative_to(root) and p.is_file(), '需求来源文件缺失')
            check(hashlib.sha256(p.read_bytes()).hexdigest() == item['sha256'], '需求文件变更，需重建清单并复核')
    smoke_only = contract.get("design_scope") == "smoke"
    expected_ids = {u['id'] for u in contract['units']}
    entries, base = [], []

    def assertions(links, label):
        check(isinstance(links, list) and bool(links) and all(isinstance(link, dict) for link in links), label + '没有关联断言')
        for link in links:
            row = byid.get(link.get('case_id'))
            check(row is not None, label + '引用不存在的用例')
            expected = row.get('预期结果', [])
            if isinstance(expected, str): expected = expected.splitlines()
            text = link.get('assertion', '')
            check(isinstance(text, str) and bool(text.strip()) and any(text in str(e) for e in expected), label + '断言不在关联用例预期中')
    def dimensions(axes, label):
        check(isinstance(axes, dict) and set(axes) == set(AXES), label + '缺少正常/边界/异常/状态/权限/分页/恢复维度评审')
        for axis, dimension in axes.items():
            variants = dimension.get('variants', [])
            if variants:
                for variant in variants:
                    check(bool(variant.get('value')), label + '维度取值为空')
                    assertions(variant.get('assertions'), label + '/' + axis)
            else:
                check(bool(dimension.get('not_applicable_reason', '').strip()), label + '/' + axis + '未列出具体取值或不适用理由')

    validate_original_sources(contract, audit, root, assertions, dimensions, check)
    if not smoke_only:
        entries = audit.get('units', [])
        check(len(entries) == len(expected_ids) and {u['id'] for u in entries} == expected_ids, '原始需求章节遗漏或重复')
        for unit in entries:
            label = unit['id']
            if unit.get('excluded'):
                approval = contract.get('approved_exclusions', {}).get(label)
                check(bool(approval) and unit.get('approval') == approval, label + '范围排除没有用户确认依据')
                continue
            points = unit.get('points', [])
            check(bool(points), label + '未拆解规则/条件；非功能章节也须登记评审说明')
            for point in points:
                check(bool(point.get('rule', '').strip()), label + '规则为空')
                assertions(point.get('assertions'), label)
                dimensions(point.get('dimensions'), label)
        base = audit.get('baseline', [])
        check(len(base) == len(contract['baseline_ids']) and {x['id'] for x in base} == set(contract['baseline_ids']), '已有基线编号遗漏或重复')
        for item in base:
            assertions(item.get('assertions'), '基线 ' + item['id'])
    smoke = audit.get('smoke', [])
    check(isinstance(smoke, list) and bool(smoke), '缺少核心功能到冒烟子集的映射')
    smoke_ids = {i for i,r in byid.items() if str(r.get('备注', '')).startswith('【冒烟】')}
    check(not any(execution_deferred(byid[code].get('备注')) for code in smoke_ids), '冒烟用例须可自动执行')
    if smoke_only:
        allowed = smoke_ids | set(contract.get("suite_case_ids", []))
        check(set(ids) <= allowed, '首轮只能提交冒烟用例与明确选入的套件用例')
        check(not any(execution_deferred(row.get('备注')) for row in rows), '首轮用例含暂缓或手动执行项')
        check(bool(smoke_ids), '首轮缺少自动化冒烟用例')
    for item in smoke:
        check(bool(item.get('core_function', '').strip()), '冒烟核心功能未命名')
        check(bool(item.get('source_unit_ids')) and set(item['source_unit_ids']) <= expected_ids, '冒烟缺少原始需求依据')
        check(bool(item.get('case_ids')) and set(item['case_ids']) <= smoke_ids, '核心功能没有关联已标记的冒烟用例')
        check(bool(item.get('business_endpoint', '').strip()) and bool(item.get('readback', '').strip()), '冒烟缺少业务终点或独立回查')
    check(set(i for item in smoke for i in item['case_ids']) == smoke_ids, '冒烟标记与核心功能映射不一致')
    reviews = audit.get('reviews', [])
    check(len(reviews) == 2 and {r.get('round') for r in reviews} == {1, 2}, '缺少两轮评审')
    for r in reviews:
        check(r.get('source_based') is True and r.get('notes', '').strip(), '两轮均须从原始需求反查，不能仅自查生成的矩阵')
    check(not audit.get('unresolved_gaps'), '仍有未覆盖的需求点')
    return dict(cases=len(rows), source_units=len(entries), baseline_cases=len(base), smoke_cases=len(smoke_ids), status='passed')

def independent_gaps(contract, rows, verdict):
    """Cross-check a second review against the original source inventory."""
    if not isinstance(verdict, dict) or verdict.get("cases_sha256") != design_digest(rows) or verdict.get("contract_sha256") != digest(contract):
        raise ValueError("独立复核缺失或版本不一致")
    expected = {unit["id"] for unit in contract["units"]}
    checks = verdict.get("checks")
    if not isinstance(checks, list) or len(checks) != len(expected):
        raise ValueError("独立复核没有逐章核对原始需求")
    codes = {row["用例编号"] for row in rows}
    gaps = []
    for check in checks:
        if not isinstance(check, dict) or check.get("id") not in expected:
            raise ValueError("独立复核章节无效或重复")
        key = check["id"]
        expected.remove(key)
        reason = check.get("reason")
        linked = check.get("case_ids")
        if not isinstance(reason, str) or not reason.strip() or not isinstance(linked, list) or not all(isinstance(code, str) and code in codes for code in linked):
            raise ValueError(f"独立复核依据或用例编号无效 {key}")
        if check.get("status") == "gap":
            gaps.append(f"{key} · {reason[:300]}")
        elif check.get("status") == "excluded" and contract.get("approved_exclusions", {}).get(key):
            continue
        elif check.get("status") != "covered" or not linked:
            raise ValueError(f"独立复核缺少覆盖依据 {key}")
    return gaps


def case_versions(rows):
    """Return a stable design hash for each case without execution fields."""
    return {row["用例编号"]: design_digest([row]) for row in rows}


def case_delta(previous_rows, rows):
    """Describe design changes between two reviewed case sets."""
    before = case_versions(previous_rows)
    after = case_versions(rows)
    return {
        "added_case_ids": sorted(set(after) - set(before)),
        "changed_case_ids": sorted(
            code for code in set(before) & set(after) if before[code] != after[code]
        ),
        "removed_case_ids": sorted(set(before) - set(after)),
    }


def _collect_assertion_case_ids(assertions, target):
    if not isinstance(assertions, list):
        return
    for item in assertions:
        if isinstance(item, dict) and isinstance(item.get("case_id"), str):
            target.add(item["case_id"])


def audit_unit_case_ids(audit):
    """Collect the case IDs mapped to each source unit in a coverage audit."""
    result = {}
    if not isinstance(audit, dict) or not isinstance(audit.get("units"), list):
        return result
    for unit in audit["units"]:
        if not isinstance(unit, dict) or not isinstance(unit.get("id"), str):
            continue
        codes = set()
        points = unit.get("points")
        if isinstance(points, list):
            for point in points:
                if not isinstance(point, dict):
                    continue
                _collect_assertion_case_ids(point.get("assertions"), codes)
                dimensions = point.get("dimensions")
                if not isinstance(dimensions, dict):
                    continue
                for detail in dimensions.values():
                    if not isinstance(detail, dict) or not isinstance(detail.get("variants"), list):
                        continue
                    for variant in detail["variants"]:
                        if isinstance(variant, dict):
                            _collect_assertion_case_ids(variant.get("assertions"), codes)
        result[unit["id"]] = codes
    return result


def incremental_plan(contract, previous_rows, rows, previous_audit, audit, baseline):
    """Select the source units affected by a case-review repair.

    Returns ``None`` when no reliable full-review baseline exists, so the caller
    must fall back to a full independent review instead of narrowing the scope.
    """
    if not isinstance(baseline, dict) or baseline.get("mode") not in (None, "full"):
        return None
    try:
        independent_gaps(contract, previous_rows, baseline)
    except (TypeError, ValueError, KeyError):
        return None
    if not isinstance(previous_audit, dict) or not isinstance(audit, dict):
        return None
    contract_hash = digest(contract)
    if previous_audit.get("contract_sha256") != contract_hash or audit.get("contract_sha256") != contract_hash:
        return None
    if previous_audit.get("cases_sha256") != design_digest(previous_rows):
        return None
    if audit.get("cases_sha256") != design_digest(rows):
        return None

    delta = case_delta(previous_rows, rows)
    changed = set(delta["added_case_ids"] + delta["changed_case_ids"] + delta["removed_case_ids"])
    old_units = {
        unit.get("id"): unit for unit in previous_audit.get("units", [])
        if isinstance(unit, dict) and isinstance(unit.get("id"), str)
    }
    new_units = {
        unit.get("id"): unit for unit in audit.get("units", [])
        if isinstance(unit, dict) and isinstance(unit.get("id"), str)
    }
    old_cases = audit_unit_case_ids(previous_audit)
    new_cases = audit_unit_case_ids(audit)
    checks = {
        check.get("id"): check for check in baseline.get("checks", [])
        if isinstance(check, dict)
    }
    affected = set()
    mapped = set()
    for unit in contract.get("units", []):
        unit_id = unit.get("id")
        if unit_id not in checks or unit_id not in old_cases or unit_id not in new_cases:
            return None
        linked = old_cases[unit_id] | new_cases[unit_id] | {
            code for code in checks[unit_id].get("case_ids", []) if isinstance(code, str)
        }
        mapped.update(linked)
        if (
            checks[unit_id].get("status") == "gap"
            or linked & changed
            or digest(old_units.get(unit_id)) != digest(new_units.get(unit_id))
        ):
            affected.add(unit_id)
    if changed - mapped:
        return None
    return {
        **delta,
        "contract_sha256": contract_hash,
        "base_cases_sha256": baseline["cases_sha256"],
        "cases_sha256": design_digest(rows),
        "affected_unit_ids": sorted(affected),
    }


def merge_incremental_review(contract, rows, baseline, delta, affected_unit_ids):
    """Merge an incremental verdict into the full baseline and validate it."""
    if not isinstance(delta, dict) or delta.get("mode") != "incremental":
        raise ValueError("增量复核结果格式错误")
    if delta.get("contract_sha256") != digest(contract):
        raise ValueError("增量复核的需求清单版本不一致")
    if delta.get("cases_sha256") != design_digest(rows):
        raise ValueError("增量复核的用例版本不一致")
    if delta.get("base_cases_sha256") != baseline.get("cases_sha256"):
        raise ValueError("增量复核的基准版本不一致")
    expected = set(affected_unit_ids)
    checks = delta.get("checks")
    if not isinstance(checks, list) or len(checks) != len(expected):
        raise ValueError("增量复核没有恰好核对受影响章节")
    partial = {}
    for check in checks:
        if not isinstance(check, dict) or not isinstance(check.get("id"), str):
            raise ValueError("增量复核章节无效")
        unit_id = check["id"]
        if unit_id not in expected or unit_id in partial:
            raise ValueError("增量复核包含未受影响或重复章节")
        partial[unit_id] = check
    if set(partial) != expected:
        raise ValueError("增量复核遗漏受影响章节")
    merged = []
    for check in baseline.get("checks", []):
        if not isinstance(check, dict) or not isinstance(check.get("id"), str):
            raise ValueError("全量复核基准无效")
        merged.append(partial.get(check["id"], check))
    verdict = {
        "mode": "incremental-merged",
        "contract_sha256": digest(contract),
        "base_cases_sha256": baseline.get("cases_sha256"),
        "cases_sha256": design_digest(rows),
        "checked_unit_ids": sorted(expected),
        "checks": merged,
    }
    gaps = independent_gaps(contract, rows, verdict)
    if gaps:
        raise ValueError("增量独立复核发现遗漏：" + "、".join(gaps)[:500])
    return verdict


def validate_project(project):
    project = Path(project)
    artifacts = project/'artifacts'
    contract = json.loads((artifacts/'coverage_contract.json').read_text())
    audit = json.loads((artifacts/'coverage_audit.json').read_text())
    data = json.loads((project/'cases/test_cases.json').read_text())
    from .requirement_qa import validate as validate_questions
    validate_questions(json.loads((artifacts/"questions.json").read_text()), contract.get("reply_ids", []), require_resolved=True)
    if contract.get("impact_context") is not None and contract.get("design_scope") != "smoke":
        if not (artifacts/"impact_analysis.md").read_text().strip(): raise ValueError("缺少影响分析文档")
        from .impact import validate as validate_impact
        validate_impact(contract["impact_context"], json.loads((artifacts/'impact_analysis.json').read_text()), data['cases'] if isinstance(data,dict) else data)
    return validate(contract, audit, data['cases'] if isinstance(data, dict) else data, (project / contract.get("source_base", ".")).resolve())
