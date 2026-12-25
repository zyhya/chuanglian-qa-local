"""Platform-side constraints for creatable test blockers.

The workflow Skill explains how to prepare temporary roles, accounts, product
configuration and business samples through this ticket's auxiliary backends.
This module enforces the same rule in the platform: generic "scope too large"
or "no time" replies are not final results, and a blocker that looks like
missing creatable data triggers one bounded preparation-and-retry turn before
it may be accepted.
"""

import json
import re
import tempfile
from pathlib import Path


ATTEMPTS = "data-creation-attempts.json"

EXECUTION_RULE = """
平台执行约束：用例按小组下发，每次只处理 selected-cases.json 当前清单，禁止用范围大、任务大或时间有限作为阻塞理由。遇到缺专用角色、权限组合、数据范围账号、产品配置或业务状态样本时，先按 submission.json 的 testEnvironments 与 testAccounts 使用本单辅助后台（用户管理中心、统一管理后台、产品管理平台、学管平台等）的超管账号实际创建最小权限的临时角色、账号、产品或状态样本，记录原值并在用完后清理；不得用超管身份代替受限角色执行权限验证。只有入口未下发、接口持续失败、定时任务/第三方回调/流水序号等确实无法通过页面或已批准接口创建的边界条件才登记阻塞，并写明已尝试的入口、账号索引、操作和实际结果。平台会拦截可创建条件的直接阻塞并强制发起一次补数尝试。
""".strip()

_APPROVAL = re.compile(
    r"大批量.{0,20}(?:未获|待确认|确认后|审批)|超过.{0,20}(?:上限|预算|额度)"
    r"|待人工(?:确认|审批)|需要人工(?:确认|审批)|待审批|预算不足"
)
_ENVIRONMENT = re.compile(
    r"定时任务|定时触发|定时调度|无法触发(?:定时|任务)|保护期到期|临近到期"
    r"|到期(?:提醒|任务|时间)|无法调整(?:到期)?时间|调整.{0,8}到期时间"
    r"|时间窗口|窗口未到|时间未到|当日流水"
    r"|流水(?:序?号)?.{0,10}(?:9998|9999|10000|10001)|(?:9998|9999|10000|10001).{0,10}流水"
    r"|(?:支付|退款).{0,8}回调|回调.{0,8}(?:无法|不能|触发)|真实支付|真实退款|真实短信"
    r"|短信.{0,8}(?:通道|未接入|无法|收不到)|外部(?:系统|渠道|接口).{0,10}(?:故障|不可控|不可用)"
    r"|故障注入|异常注入|无法模拟|不可控"
    r"|入口.{0,10}(?:未下发|无法访问|访问失败|404|502|503)"
    r"|(?:接口|服务).{0,10}(?:持续|返回).{0,8}(?:404|500|502|503)"
    r"|页面无.{0,12}(?:调整|修改|触发).{0,8}入口"
)
_EXCUSE = re.compile(
    r"时间有限|时间不足|范围(?:太|过)?大|任务(?:太|过)?大|本轮(?:暂不|无法).{0,6}(?:执行|完成)"
    r"|来不及|超出本轮|下一轮"
)
_CREATABLE = re.compile(
    r"未准备|尚未准备|需(?:要)?准备|待准备|未备齐|未找到|没有找到|尚未找到|未定位|尚未定位"
    r"|未建立|未创建|未绑定|未配置|未生成|未完成.{0,12}(?:创建|绑定|准备|配置)"
    r"|缺少.{0,12}(?:角色|账号|权限|数据范围|产品|样本|订单|线索|学员|校区|班级|配置|方案)"
    r"|缺乏.{0,12}(?:角色|账号|权限|数据范围|产品|样本|订单|线索|学员|校区|班级|配置|方案)"
    r"|没有.{0,40}(?:角色|账号|产品|样本|订单|线索|学员|校区|配置)"
    r"|无(?:可用|符合|对应).{0,20}(?:角色|账号|产品|样本|订单|线索|学员)"
    r"|专用.{0,8}(?:账号|角色|用户|产品|样本|订单|线索|学员|校区|班级|配置)"
    r"|(?:角色|账号|权限|产品|样本|订单|线索|学员|配置).{0,12}(?:未|缺|不足|没有)"
)


def kind(reason):
    """Classify a blocker reason before deciding whether a retry is required."""
    if not isinstance(reason, str) or not reason.strip():
        return None
    text = reason.strip()
    if _APPROVAL.search(text):
        return "approval"
    if _ENVIRONMENT.search(text):
        return "environment"
    if _EXCUSE.search(text):
        return "excuse"
    if _CREATABLE.search(text):
        return "creatable"
    return None


def is_excuse(row):
    return row.get("status") == "阻塞" and kind(row.get("reason")) == "excuse"


def preparers(job):
    """Return authorized auxiliary backends and their test-account indexes."""
    if not isinstance(job, dict):
        return []
    auxiliary = {value for value in job.get("auxiliaryEnvironmentIds") or () if type(value) is int}
    if not auxiliary:
        return []
    environments = {
        row.get("id"): row
        for row in job.get("testEnvironments") or []
        if isinstance(row, dict) and type(row.get("id")) is int
    }
    accounts = job.get("testAccounts") or []
    result = []
    for env_id in sorted(auxiliary):
        environment = environments.get(env_id) or {}
        if not environment.get("entry"):
            continue
        env_accounts = [
            {"index": account.get("index"), "role": account.get("role") or "",
             "organization": account.get("organization") or ""}
            for account in accounts
            if isinstance(account, dict) and account.get("environmentId") == env_id
            and type(account.get("index")) is int
        ]
        if not env_accounts:
            continue
        result.append({
            "id": env_id,
            "name": environment.get("name") or f"环境 #{env_id}",
            "entry": environment["entry"],
            "accounts": env_accounts,
        })
    return result


def load_attempts(batch):
    path = Path(batch) / ATTEMPTS
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    cases = doc.get("cases") if isinstance(doc, dict) else None
    return dict(cases) if isinstance(cases, dict) else {}


def record_attempts(batch, plan, codes, detail):
    """Persist attempted case ids so a batch never loops on the same blocker."""
    cases = load_attempts(batch)
    for code in codes:
        cases[code] = dict(detail)
    document = {
        "project_id": plan.get("project_id"),
        "run_id": plan.get("run_id"),
        "cases": cases,
    }
    path = Path(batch) / ATTEMPTS
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        pending = Path(handle.name)
        try:
            json.dump(document, handle, ensure_ascii=False, indent=2)
            handle.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def attempt_prompt(job, blocked_rows, codes):
    """Build the focused preparation-and-retry instruction for blocked cases."""
    lines = [
        "平台数据准备门禁：以下用例以缺少可准备的专用角色、账号、产品配置或业务状态样本为由登记了阻塞，不能直接作为最终结论。",
        "本次只处理以下编号：先在本单已授权的辅助后台完成准备，再重新执行这些用例并逐条回传真实结果。",
        "",
        "受阻用例：",
    ]
    for code in codes:
        reason = blocked_rows.get(code, {}).get("reason") or ""
        reason = " ".join(str(reason).split())
        lines.append(f"- {code}：{reason[:700]}")
    preparers_list = preparers(job)
    lines.extend(["", "本单已下发的辅助后台入口和账号索引（仅限本单授权范围，禁止猜测其他端口或地址）："])
    for env in preparers_list:
        labels = []
        for item in env["accounts"]:
            parts = [part for part in (f"角色：{item['role']}" if item['role'] else "",
                                       f"组织：{item['organization']}" if item['organization'] else "") if part]
            labels.append(f"索引 {item['index']}" + (f"（{'，'.join(parts)}）" if parts else ""))
        accounts = "；".join(labels)
        lines.append(f"- 环境 #{env['id']}「{env['name']}」入口 {env['entry']}；可用账号：{accounts}")
    lines.extend([
        "",
        "必须实际完成以下准备后再重跑受阻用例：",
        "1. 缺专用角色、账号、权限或数据范围组合时，用对应后台超管账号创建最小权限临时角色并绑定临时测试账号；创建后退出超管，切换到受限角色账号登录业务主系统验证，不得用超管代替受限角色。",
        "2. 缺产品配置、校区可售、定价学时等条件时，用产品管理平台创建或临时调整本轮专用产品并记录原值，测试后恢复。",
        "3. 缺待审核、已驳回、待财务确认、无效线索、缺必填项学员等状态样本时，用具备权限的账号沿正常提交、审批、驳回流程创建，不得直接改数据库伪造状态。",
        "4. 先查已有合格样本，能复用则复用并登记定位依据；本轮新建数据使用「自动化测试」名称前缀，并记录清理方法。",
        "5. 若实际尝试后仍无法创建，才可保留阻塞，并在 reason 写明已登录的后台、账号索引、实际操作步骤或接口、看到的错误和继续所需条件；禁止只写未准备、未找到、范围大或时间有限。",
        "",
        "准备完成后立即重新执行以上编号，只更新这些编号在 execution_result.json 中的结果和证据；不得修改 execution_manifest.json、其他已冻结用例或已有证据。",
    ])
    return "\n".join(lines)
