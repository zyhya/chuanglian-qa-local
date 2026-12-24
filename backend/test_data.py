"""Versioned data requirements and per-run bindings. Shared with the bundled Skill."""

import hashlib
import json
import re
import tempfile
from pathlib import Path


FIELD = "测试数据方案"
CONTEXT = "qa-test-data.json"
REGISTER = "test_data_register.json"
MODES = {"create": "创建专用数据", "select": "按条件查询", "select_or_create": "查找或创建专用数据", "absent": "核查不存在"}
METHODS = {
    "create": {"created", "revalidated"},
    "select": {"located", "revalidated"},
    "select_or_create": {"located", "created", "revalidated"},
    "absent": {"checked_absent"},
}
TERMINALS = {"admin", "student", "teacher", "web", "h5", "miniapp", "native", "api"}
KEY = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")

BLOCK_REASON = """逐条写给需要补资料的同事看。阻塞的 reason 用两行，总共不超过 200 字：
卡在：说清停在哪个页面或操作、实际看到什么、缺什么。数据要说业务名称和必要状态，账号要说入口、角色和所需权限。
怎么继续：说清要补的入口、文档、账号或样本条件，以及补好后从哪一步继续。缺项尚未核实时，写明谁要核对什么。
优先用界面和业务叫法。reason 不写密码、令牌、真实手机号，不用内部的数据键或账号索引代替业务说明。"""

DESIGN = """每个新写或修订的用例在 JSON 填写「测试数据方案」数组。无业务数据依赖时写 []。
每个数据项包含 key（用例内唯一的字母开头标识）、mode（create 本轮专用、select 按条件查找、select_or_create 优先查找、absent 验证尚不存在）、condition（目标初始条件）、prepare（授权入口及准备步骤）、locate（稳定定位条件和排序）、check_fields（初始状态字段数组）、cleanup（结束后清理或恢复方法）。select_or_create 须另写 fallback_create，明确可创建专用记录的授权角色、真实入口、输入和步骤。跨端时填写 terminals 数组（例如 ["admin","student"]），未写时使用本轮第一个环境。
同一套只读数据可在各用例的 select 数据项中填写相同 dataset（如 crm-export-boundary）及 share_read_only=true。确认这些用例全程不改变或清理共享样本，并写明一致的角色、筛选条件和核验方法。创建或查找后创建可填写 max_create 限制本项最大新增数。批量数据可填 expected_count（精确条数），并在 check_fields 中包含「结果总数」。同一数据集的不同筛选范围分别核验。
可选 api_capability 填写产品已审核的数据接口能力标识，api_params 填写无凭据的简单参数。平台按当前产品和环境精确匹配，缺少匹配时沿用原准备流程。
用例正文与数据选择遵循当前绑定的 Skill。内部数据键只在结构化方案及执行登记中使用。"""

PREPARATION = """开始每条业务操作前读取根目录 qa-test-data.json 的目标环境和已评审数据方案。平台提供就绪用例清单时，只执行列出的编号，使用已回查并冻结的绑定。临执行时复核容易变化的初始条件。按当前环境准备，使用批次和用例号标记本轮专用数据。查找或写入后按本轮实际业务 ID 独立回查字段。创建请求超时先查同一测试标记再决定是否重试。select_or_create 仅在没有合格样本且能满足已评审 fallback_create 的权限、入口和范围时创建专用数据。
先只准备本批冒烟清单内有数据依赖的用例。冒烟全部通过并完成对账后，再准备完整回归中仍需执行的用例，已通过的冒烟绑定随证据带入。
对带 expected_count 的数据集，先用已审入口核验已有的合格数量。只读查询不得造数。仅在已审方案明确允许批量创建时，使用批量导入或脚本补齐差额。计数失败不能按零条处理。中断后先按数据集标记核对成功数量，再计算剩余差额。模型只读取数量、筛选键及少量脱敏样本。全量校验和逐行导出对账由程序处理。
在 observed 中以整数填写「结果总数」。对带 expected_count 的 select_or_create，再填写「已核验已有数量」和「本轮新增数量」。记录可重复定位的筛选键及实际集合标识，保留真实回查证据。
在当前 execution_manifest.json 同目录原子维护 test_data_register.json，字段 schema_version=2、project_id、run_id（与清单相同）、target_key（来自 qa-test-data.json）和 bindings 数组。每条 binding 填 case_id、key、environment_id、status=ready、method（created/located/revalidated/checked_absent）、record_id（实际 ID；不存在场景填本轮唯一查询值）、business_key（跨端保持同一业务标识）、observed（实际核对字段与值）、evidence（批次内相对路径数组）。create 需 owned_by_run=true，absent 需 matches=0。每条登记的 evidence 至少引用一份数据回查 JSON，包含 target_key、case_id、key、environment_id、record_id、business_key、observed（与登记相同），以及记录实际查询入口的 source、核对时间 checked_at。账号、凭据不写进登记。跨端同一数据键每端独立登记和回查。清理仅依该用例的授权步骤进行并填写 cleanup_result。
有数据依赖的实测结果填写 data_refs，逐项写入该次实际操作使用的 key、environment_id、record_id。对账前运行 python3 qa_test_data.py reports/<项目ID>/<run_id>/execution_manifest.json。核验报出数据缺口时将对应条目回传为阻塞并记录原因，冒烟含阻塞时按原门禁处理。
同环境继续时，previous_test_data_register.json 只用于识别未完成用例的候选数据，重新回查后才能登记本轮结果。其它环境和历史报告里的 ID 不直接用于执行。已完成行和证据保持原样。既有用例若有可复用的自然语言准备方法，可在登记的 legacy_plans[用例编号] 提供等价的结构化方案，不改冻结用例。旧用例若只有失效的固定记录，或者无法获得具备条件的数据，标记该条阻塞并写明需修订数据方案、缺少的条件、入口或权限。独立用例照常执行。""" + "\n" + BLOCK_REASON

EXECUTION = """平台不设置独立的前置数据准备阶段，评审和执行前检查通过后直接执行测试。开始每条业务操作前读取根目录 qa-test-data.json 的目标环境和已评审数据方案；需要数据时，先按方案在当前环境查找已有合格记录，缺少的在执行到该用例时再创建、导入或补齐，不提前准备后续用例的数据。普通单条或小量数据直接在当前用例中完成并登记，所需权限或入口不足时只阻塞该条并继续其他用例。
执行前如提供 qa-data-write-*.py 受控启动器，仅 qa-test-data.json 标明的大批量项必须通过该启动器创建；启动器未生成时不得自行创建大批量数据，先回传该条阻塞并说明需要人工确认。小量数据不走批量启动器。查找、创建或写入后按本轮实际业务 ID 独立回查字段；创建请求超时先查同一测试标记再决定是否重试。select_or_create 仅在没有合格样本且满足已评审 fallback_create 的权限、入口和范围时创建专用数据。
""" + PREPARATION.split("\n", 2)[2]


def string(value, limit=1000):
    return isinstance(value, str) and 0 < len(value.strip()) <= limit


def names(values, *, allowed=None, size=20):
    return (isinstance(values, list) and 0 < len(values) <= size
            and all(string(v, 100) and (allowed is None or v in allowed) for v in values)
            and len(set(values)) == len(values))


def plan(value):
    """Return a structured plan, or None for a case originally authored without one."""
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > 20:
        raise ValueError("测试数据方案须为最多 20 项的数组")
    seen = set()
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("key"), str):
            raise ValueError("测试数据方案缺少数据键")
        key = item["key"]
        if not KEY.fullmatch(key) or key in seen:
            raise ValueError("测试数据方案的数据键无效或重复")
        if item.get("mode") not in tuple(MODES) or not all(string(item.get(k)) for k in ("condition", "prepare", "locate", "cleanup")):
            raise ValueError(f"数据 {key} 缺少准备方式、条件、定位方法或清理步骤")
        if item["mode"] == "select_or_create" and not string(item.get("fallback_create"), 4000):
            raise ValueError(f"数据 {key} 缺少已授权的备用创建步骤")
        if not names(item.get("check_fields")):
            raise ValueError(f"数据 {key} 至少需要一个执行前核对字段")
        if "terminals" in item and not names(item["terminals"], allowed=TERMINALS, size=len(TERMINALS)):
            raise ValueError(f"数据 {key} 的适用终端无效")
        if "dataset" in item and (
            item["mode"] not in ("select", "select_or_create")
            or not isinstance(item["dataset"], str) or not KEY.fullmatch(item["dataset"])
        ):
            raise ValueError(f"数据 {key} 的数据集标识无效")
        if "share_read_only" in item and (
            type(item["share_read_only"]) is not bool
            or (item["share_read_only"] and (item["mode"] != "select" or not item.get("dataset")))
        ):
            raise ValueError(f"数据 {key} 须使用已有数据集才能声明只读共享")
        if "expected_count" in item and (
            not item.get("dataset") or type(item["expected_count"]) is not int
            or item["expected_count"] < 1 or "结果总数" not in item["check_fields"]
        ):
            raise ValueError(f"数据 {key} 的目标条数须为正整数，并核对结果总数")
        if "max_create" in item and (
            item["mode"] not in ("create", "select_or_create")
            or type(item["max_create"]) is not int or not 1 <= item["max_create"] <= 1000000
        ):
            raise ValueError(f"数据 {key} 的创建上限须为 1 至 1000000 的整数")
        if "api_capability" in item and (not isinstance(item["api_capability"], str) or not KEY.fullmatch(item["api_capability"])):
            raise ValueError(f"数据 {key} 的接口能力标识无效")
        if "api_params" in item and (not isinstance(item["api_params"], dict) or len(item["api_params"]) > 30
                or any(not isinstance(k, str) or not KEY.fullmatch(k) or not isinstance(v, (str, int, bool, type(None)))
                       for k, v in item["api_params"].items())):
            raise ValueError(f"数据 {key} 的接口参数须为不含凭据的简单字段")
        seen.add(key)
    return value


def digest(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def context(project, job, definitions):
    auxiliary = {value for value in job.get("auxiliaryEnvironmentIds") or () if type(value) is int}
    selected = [
        e for e in job.get("testEnvironments", [])
        if type(e.get("id")) is int and e.get("id") not in auxiliary
    ]
    if not selected:
        selected = [e for e in job.get("testEnvironments", []) if type(e.get("id")) is int]
    environments = [
        {"id": e["id"], "terminal": e.get("terminal", ""), "entry": e.get("entry", "")}
        for e in selected
    ] or [{"id": 0, "terminal": "api" if job.get("kind") in ("api", "stress") else "web", "entry": job.get("target", "")}]
    target = digest([job.get("projectId"), job.get("productId"), environments])
    return {"schema_version": 2, "project_id": project, "target_key": target,
            "environments": [{"id": e["id"], "terminal": e["terminal"]} for e in environments],
            "plans": {r["用例编号"]: requirements for r in definitions if (requirements := plan(r.get(FIELD))) is not None}}


def register(project, run, scope, bindings=(), legacy_plans=None):
    return {"schema_version": 2, "project_id": project, "run_id": run, "target_key": scope["target_key"],
            "bindings": list(bindings), "legacy_plans": legacy_plans or {}}


def matching(data, project, run, scope):
    return (isinstance(data, dict) and data.get("schema_version") == 2
            and data.get("project_id") == project and data.get("run_id") == run
            and data.get("target_key") == scope["target_key"] and isinstance(data.get("bindings"), list)
            and isinstance(data.get("legacy_plans", {}), dict))


def write_json(path, document):
    with tempfile.NamedTemporaryFile(dir=path.parent, encoding="utf-8", mode="w", delete=False) as file:
        pending = Path(file.name)
        try:
            json.dump(document, file, ensure_ascii=False, indent=2)
            file.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def targets(requirement, environments):
    terminals = requirement.get("terminals")
    if not terminals:
        return [environments[0]["id"]] if environments else []
    if not set(terminals) <= {e["terminal"] for e in environments}:
        return []
    return [e["id"] for e in environments if e["terminal"] in terminals]


def checked_bindings(requirements, rows, environments, evidence_check):
    indexed = {}
    for row in rows:
        key = row.get("key"), row.get("environment_id")
        if not isinstance(key[0], str) or type(key[1]) is not int or key in indexed:
            raise ValueError("数据登记的键或环境重复、无效")
        indexed[key] = row

    result = []
    for requirement in requirements:
        key = requirement["key"]
        mode = requirement["mode"]
        env_ids = targets(requirement, environments)
        if not env_ids:
            raise ValueError(f"数据 {key} 缺少当前批次所需的终端环境")
        business_keys = set()
        for env_id in env_ids:
            row = indexed.pop((key, env_id), {})
            if not row:
                raise ValueError(f"数据 {key} 在环境 #{env_id} 缺少本轮核验登记")
            if row.get("status") == "blocked":
                reason = row.get("reason")
                raise ValueError(f"数据 {key} 在环境 #{env_id} 准备失败：{reason[:240] if string(reason, 2000) else '请核对权限、准备入口和初始条件'}")
            observed = row.get("observed")
            evidence = row.get("evidence")
            if (row.get("status") != "ready" or row.get("method") not in tuple(METHODS[mode])
                    or not string(row.get("record_id"), 250) or not string(row.get("business_key"), 250)
                    or not isinstance(observed, dict) or any(field not in observed for field in requirement["check_fields"])
                    or not isinstance(evidence, list) or not 1 <= len(evidence) <= 8
                    or not evidence_check(row)):
                raise ValueError(f"数据 {key} 在环境 #{env_id} 的记录、初始状态或回查证据不完整")
            if mode == "absent" and (type(row.get("matches")) is not int or row["matches"] != 0):
                raise ValueError(f"数据 {key} 在环境 #{env_id} 未核验唯一标识尚不存在")
            if count := requirement.get("expected_count"):
                observed = row["observed"]
                actual = observed["结果总数"]
                if type(actual) is not int or actual != count:
                    raise ValueError(f"数据 {key} 未核验到预期的 {count} 条记录")
                if mode == "select_or_create":
                    existing = observed.get("已核验已有数量")
                    created = observed.get("本轮新增数量")
                    if (type(existing) is not int or not 0 <= existing <= count
                            or type(created) is not int or created != count - existing
                            or (created > 0 and row["method"] != "created")):
                        raise ValueError(f"数据 {key} 的已有数量和本轮新增数量无法对账")
            if (mode == "create" or row["method"] == "created") and row.get("owned_by_run") is not True:
                raise ValueError(f"数据 {key} 在环境 #{env_id} 未确认为本轮专用数据")
            business_keys.add(row["business_key"])
            result.append({k: row[k] for k in ("case_id", "key", "environment_id", "status", "method", "record_id",
                           "business_key", "observed", "evidence", "matches", "owned_by_run", "cleanup_result") if k in row})
        if len(requirement.get("terminals", [])) > 1 and len(business_keys) != 1:
            raise ValueError(f"数据 {key} 的跨端记录并非同一业务标识")
    if indexed:
        raise ValueError("数据登记含用例未要求的数据键或当前批次以外的环境")
    return result


def apply(rows, manifest, scope, data, evidence_check):
    """Turn unverifiable data-dependent results into case-level blockers."""
    if not scope:
        return rows
    planned = scope["plans"]
    valid = matching(data, manifest["project_id"], manifest["run_id"], scope)
    recorded = {}
    if isinstance(data, dict) and isinstance(data.get("bindings"), list):
        for binding in data["bindings"]:
            if isinstance(binding, dict) and isinstance(binding.get("case_id"), str):
                recorded.setdefault(binding["case_id"], []).append(binding)
    result = []
    for original in rows:
        row = {k: v for k, v in original.items() if k != "data_bindings"}
        code = row["case_id"]
        requirements = planned.get(code)
        legacy = code not in planned
        if row.get("status") not in ("已通过", "未通过"):
            result.append(row)
            continue
        try:
            if legacy and isinstance(data, dict):
                old_plans = data.get("legacy_plans")
                requirements = plan(old_plans.get(code)) if isinstance(old_plans, dict) else None
                if recorded.get(code) and not requirements:
                    raise ValueError("既有用例的数据登记缺少可复用的准备方案，请修订用例后重试")
            if requirements:
                if not valid:
                    raise ValueError("当前批次缺少数据登记，或登记的批次及目标环境不匹配")
                bindings = checked_bindings(requirements, recorded.get(code, []), scope["environments"], evidence_check)
                refs = [{k: b[k] for k in ("key", "environment_id", "record_id")} for b in bindings]
                actual_refs = row.get("data_refs")
                if not isinstance(actual_refs, list) or len(actual_refs) != len(refs) or any(ref not in actual_refs for ref in refs):
                    raise ValueError("执行结果引用的数据记录与本轮登记不一致")
                row["data_bindings"] = bindings
                evidence = row.get("evidence")
                if isinstance(evidence, list) and evidence and all(isinstance(p, str) for p in evidence):
                    row["evidence"] = list(dict.fromkeys(evidence + [path for binding in bindings for path in binding["evidence"]]))
            result.append(row)
        except ValueError as exc:
            result.append({"case_id": code, "status": "阻塞", "reason": f"测试数据准备未通过：{exc}", "data_blocked": True})
    return result


def read_json(folder, relative):
    folder = Path(folder).resolve()
    path = folder / relative
    try:
        resolved = path.resolve(strict=True)
        if resolved == path and resolved.is_relative_to(folder) and path.is_file() and path.stat().st_size <= 16 * 1024 * 1024:
            return json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError, RecursionError):
        return None
    return None


def evidence_verifier(batch, scope):
    folder = batch.resolve()
    def verify(binding):
        proof = False
        for path in binding["evidence"]:
            if not isinstance(path, str) or Path(path).is_absolute() or ".." in Path(path).parts:
                return False
            candidate = folder / path
            if candidate.name in (REGISTER, "execution_manifest.json", "execution_result.json"):
                return False
            try:
                if candidate.resolve(strict=True) != candidate or not candidate.is_file() or not candidate.stat().st_size:
                    return False
            except (OSError, RuntimeError):
                return False
            if candidate.suffix.lower() == ".json":
                doc = read_json(folder, path)
                proof |= bool(isinstance(doc, dict) and doc.get("target_key") == scope["target_key"]
                              and string(doc.get("source")) and string(doc.get("checked_at"), 80)
                              and all(doc.get(k) == binding[k] for k in ("case_id", "key", "environment_id",
                                                                        "record_id", "business_key", "observed")))
        return proof
    return verify


def reconcile(batch, manifest, scope, rows):
    if not scope or scope["project_id"] != manifest["project_id"]:
        return rows
    return apply(rows, manifest, scope, read_json(batch, REGISTER), evidence_verifier(batch, scope))


def readiness(batch, manifest, scope, codes):
    data = read_json(batch, REGISTER)
    valid = matching(data, manifest["project_id"], manifest["run_id"], scope)
    recorded = {}
    if valid:
        for row in data["bindings"]:
            if isinstance(row, dict) and isinstance(row.get("case_id"), str):
                recorded.setdefault(row["case_id"], []).append(row)
    verify = evidence_verifier(batch, scope)
    ready, blocked = {}, {}
    for code in codes:
        try:
            requirements = scope["plans"][code]
            if targets_missing := [r["key"] for r in requirements if not targets(r, scope["environments"])]:
                raise ValueError("缺少所需测试终端：" + "、".join(targets_missing))
            if not valid:
                raise ValueError("本批次缺少匹配目标环境的数据登记")
            ready[code] = checked_bindings(requirements, recorded.get(code, []), scope["environments"], verify)
        except (ValueError, OSError) as exc:
            blocked[code] = str(exc)
    return ready, blocked


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="核对当前批次的测试数据与结果")
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    batch = args.manifest.resolve().parent
    manifest = read_json(batch, args.manifest.name)
    result = read_json(batch, "execution_result.json")
    scope = read_json(Path.cwd(), CONTEXT)
    if not manifest or not result or not scope:
        parser.error("缺少执行清单、结果或 qa-test-data.json，请从任务根目录运行")
    rows = reconcile(batch, manifest, scope, result["cases"])
    blocked = [row for row in rows if row.get("data_blocked")]
    if blocked:
        print(json.dumps(blocked, ensure_ascii=False, indent=2))
        raise SystemExit(1)
