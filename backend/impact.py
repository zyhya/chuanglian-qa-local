"""Freeze product history and require an actionable impact-to-case review."""
import json
from .coverage_audit import digest, design_digest


def context(db, job):
    previous = []
    if job.get('productId'):
        for row in db.execute("SELECT id,payload FROM tickets WHERE id<>? AND json_extract(payload,'$.productId')=? ORDER BY id DESC", (job['id'], job['productId'])):
            payload = json.loads(row['payload'])
            cases = [json.loads(r['definition']) for r in db.execute('SELECT definition FROM ticket_cases WHERE ticket_id=? ORDER BY rowid', (row['id'],))]
            previous.append(dict(ticket_id=row['id'], version=payload['version'], cases=cases))
    return dict(product_id=job.get('productId'), product=job.get('product', ''), environments=job.get('testEnvironments', []), requested_scope=job.get('regressionScope',''), history=previous)


def validate(context, analysis, cases):
    def check(ok, reason):
        if not ok: raise ValueError('影响分析未通过: '+reason)
    check(isinstance(analysis, dict), '缺少 impact_analysis.json')
    check(analysis.get('context_sha256') == digest(context), '产品/环境/历史基线已变更')
    check(analysis.get('cases_sha256') == design_digest(cases), '用例已变更，需重新关联回归')
    check(analysis.get('reviewed') is True, '未完成历史影响评审')
    ids={r['用例编号'] for r in cases}; envs={e['id'] for e in context['environments']}
    chains=analysis.get('chains', [])
    check(bool(chains), '未列出变更业务链路')
    used=set()
    for chain in chains:
        check(bool(chain.get('change')) and bool(chain.get('historical_impact')), '需说明变更与历史影响')
        nodes=chain.get('nodes', [])
        check(bool(nodes), '缺少链路节点')
        for node in nodes:
            check(node.get('environment_id') in envs or (not envs and node.get('environment_id') is None), '链路端环境不属于本单')
            used.add(node.get('environment_id'))
            check(bool(node.get('case_ids')) and set(node['case_ids']) <= ids, '链路未关联有效用例')
            check(bool(node.get('business_endpoint')) and bool(node.get('readback')), '链路缺少终点或同一业务记录回查')
        check(bool(chain.get('compatibility_case_ids')) and set(chain['compatibility_case_ids']) <= ids or bool(chain.get('compatibility_not_applicable_reason')), '缺少历史兼容对照或明确不适用理由')
    exclusions=analysis.get('excluded_environments', [])
    check(all(x.get('environment_id') in envs and x.get('reason') for x in exclusions), '终端排除需说明依据')
    check(envs <= used | {x['environment_id'] for x in exclusions}, '提测涉及的终端未评审')
    old={(h['ticket_id'],r['用例编号']) for h in context['history'] for r in h['cases']}
    review=analysis.get('history_review', [])
    check(len(review)==len(old) and {(x.get('ticket_id'),x.get('case_id')) for x in review}==old, '历史用例未逐项分析影响')
    for item in review:
        check(bool(item.get('reason')), '历史用例选择/排除缺少理由')
        check(item.get('decision') in ('regression','unaffected','superseded'), '历史用例处理无效')
        if item['decision']=='regression': check(bool(item.get('current_case_ids')) and set(item['current_case_ids'])<=ids, '历史回归未落到本轮用例')
    check(not analysis.get('unresolved_gaps'), '尚有未解决的链路缺口')
