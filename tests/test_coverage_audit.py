import copy
import hashlib
import json
import pytest
from backend import coverage_audit as c, casework
from backend.runner import prompt


def fixture(tmp_path):
    (tmp_path/'req.md').write_text('# 上传\n8类\n## 讲次\n5类')
    rows=[{'用例编号':'A001','备注':'【冒烟】','预期结果':['允许五类','拒绝超限']}]
    contract=c.build_contract(tmp_path,['req.md'],['OLD1'])
    links=[dict(case_id='A001',assertion='允许五类')]
    dimensions={a:{'not_applicable_reason':'独立校验其他规则，本例无该维度'} for a in c.AXES}
    dimensions['boundary']={'variants':[dict(value='上限+1',assertions=[dict(case_id='A001',assertion='拒绝超限')])]}
    audit=dict(contract_sha256=c.digest(contract),cases_sha256=c.design_digest(rows),units=[dict(id=u['id'],points=[dict(rule='类型校验',assertions=links,dimensions=copy.deepcopy(dimensions))]) for u in contract['units']],baseline=[dict(id='OLD1',assertions=links)],reviews=[dict(round=n,source_based=True,notes='原文逐节反查') for n in (1,2)],unresolved_gaps=[])
    audit['smoke']=[dict(core_function='类型校验',source_unit_ids=[contract['units'][0]['id']],case_ids=['A001'],business_endpoint='格式判定',readback='读取验证结果')]
    return contract,audit,rows


def test_coverage_valid_and_status_does_not_invalidate_design(tmp_path):
    contract,audit,rows=fixture(tmp_path)
    rows[0]['用例状态']='已通过'
    assert c.validate(contract,audit,rows,tmp_path)['baseline_cases']==1


@pytest.mark.parametrize('fault', ['chapter','baseline','assertion','dimension','source','expected','review','scope','gap','smoke','smoke_marker'])
def test_coverage_rejects_silent_loss(tmp_path,fault):
    contract,audit,rows=fixture(tmp_path)
    if fault=='chapter':audit['units'].pop()
    elif fault=='baseline':audit['baseline']=[]
    elif fault=='assertion':audit['baseline'][0]['assertions'][0]['assertion']='允许八类'
    elif fault=='dimension':audit['units'][0]['points'][0]['dimensions'].pop('boundary')
    elif fault=='source':(tmp_path/'req.md').write_text('changed')
    elif fault=='expected':rows[0]['预期结果']=['允许八类']
    elif fault=='review':audit['reviews'].pop()
    elif fault=='scope':audit['units'][0]={'id':contract['units'][0]['id'],'excluded':True,'approval':'agent guessed'}
    elif fault=='gap':audit['unresolved_gaps']=['未覆盖的校区']
    elif fault=='smoke':audit['smoke']=[]
    elif fault=='smoke_marker':rows[0]['备注']=''
    with pytest.raises(ValueError):c.validate(contract,audit,rows,tmp_path)


def test_approved_scope_exclusion(tmp_path):
    contract,audit,rows=fixture(tmp_path)
    unit=contract['units'][0]['id']
    contract['approved_exclusions'][unit]='用户明确本轮排除该章节，确认记录ref1'
    audit['contract_sha256']=c.digest(contract)
    audit['units'][0]=dict(id=unit,excluded=True,approval=contract['approved_exclusions'][unit])
    c.validate(contract,audit,rows,tmp_path)


@pytest.mark.parametrize('fault', [None, 'missing_audit', 'missing_image', 'unreadable_snapshot',
                                  'missing_line', 'invented_rule', 'missing_assertion', 'missing_dimension', 'deferred_rule', 'changed_image'])
def test_original_body_and_images_are_checked_against_design(tmp_path, fault):
    contract, audit, rows = fixture(tmp_path)
    body = tmp_path / 'req.md'
    image = tmp_path / 'screen.png'
    image.write_bytes(b'prototype-image-fixture')
    body.write_text('# 上传\n要求八类\n限制五类\n![附图](screen.png)')
    contract['source_files'][0]['sha256'] = hashlib.sha256(body.read_bytes()).hexdigest()
    contract['original_review'] = {
        'prototype': 'https://example.test/prototype', 'snapshot_complete': fault != 'unreadable_snapshot',
        'snapshot': [body.name, image.name] if fault != 'missing_image' else [body.name],
    }
    audit['contract_sha256'] = c.digest(contract)
    assertion = dict(case_id='A001', assertion='允许五类')

    def verified(path, anchors):
        return dict(path=path.name, sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    rules=[dict(locator=locator, excerpt=excerpt, status='covered', assertions=[assertion.copy()],
                                dimensions=copy.deepcopy(audit['units'][0]['points'][0]['dimensions']))
                           for locator, excerpt in anchors.items()])

    body_proof = verified(body, c.source_lines(body))
    files = [body_proof]
    if fault != 'missing_image':
        files.append(verified(image, {'上传页/类型选择器': '显示允许的类型'}))
    if fault != 'missing_audit':
        audit['original_review'] = dict(prototype_method='snapshot', files=files)
    if fault == 'missing_line':
        body_proof['rules'].pop()
    elif fault == 'invented_rule':
        body_proof['rules'][0]['excerpt'] = '要求九类'
    elif fault == 'missing_assertion':
        body_proof['rules'][0]['assertions'] = []
    elif fault == 'missing_dimension':
        body_proof['rules'][0]['dimensions'].pop('permission')
    elif fault == 'deferred_rule':
        body_proof['rules'][0].update(status='later', reason='下一批补充')
    elif fault == 'changed_image':
        image.write_bytes(b'changed-image')
    if fault:
        with pytest.raises(ValueError, match='覆盖评审未通过'):
            c.validate(contract, audit, rows, tmp_path)
    else:
        assert c.validate(contract, audit, rows, tmp_path)['status'] == 'passed'


@pytest.mark.parametrize('marker', ['手动执行', '【暂缓执行】', '学员端暂缓执行'])
def test_deferred_case_cannot_enter_smoke(tmp_path, marker):
    contract, audit, rows = fixture(tmp_path)
    rows[0]['备注'] += marker
    audit['cases_sha256'] = c.design_digest(rows)
    with pytest.raises(ValueError, match='冒烟用例须可自动执行'):
        c.validate(contract, audit, rows, tmp_path)


def test_smoke_prompt_does_not_limit_design():
    text=prompt('qa-1',{'scope':'重点上传','suite':'smoke','kind':'ui'})
    assert 'suite=smoke 只限制执行子集' in text
    assert '完整附件' in text


def test_changed_assertions_reset_current_result_but_keep_history(tmp_path):
    import sqlite3
    db=sqlite3.connect(':memory:');db.row_factory=sqlite3.Row
    db.execute('CREATE TABLE tickets(id INTEGER PRIMARY KEY)');casework.setup(db)
    old={'用例编号':'A001','备注':'【冒烟】','预期结果':['旧值']}
    result={'case_id':'A001','status':'已通过','evidence':['original.png']}
    casework.persist(db,1,1,{'cases':[old],'outcomes':[result]})
    casework.persist(db,1,2,{'cases':[old | {'备注':'说明更新'}]})
    assert json.loads(db.execute('SELECT outcome FROM ticket_cases').fetchone()[0])==result
    db.execute("INSERT INTO case_runs(ticket_id,request_key,mode,selection,definitions,status,created,updated,outcomes) VALUES(1,'before','execute','[]',?,'passed',1,1,?)",(json.dumps([old]),json.dumps([result])))
    casework.persist(db,1,3,{'cases':[old | {'预期结果':['新值']}]})
    assert db.execute('SELECT outcome FROM ticket_cases').fetchone()[0] is None
    assert json.loads(db.execute('SELECT outcomes FROM case_runs').fetchone()[0])==[result]


def test_runner_rejects_unreviewed_redesign_and_seeds_existing_cases(tmp_path, monkeypatch, python_runner_fixture):
    import asyncio
    from uuid import uuid4
    from backend.store import Store, now
    from backend.runner import Runner
    s=Store(tmp_path)
    s.save_entry('projects',dict(name='覆盖',enabled=True,description=''))
    s.create(str(uuid4()),dict(project='覆盖',title='用例',scope='上传重点',target='http://example.test',kind='ui',suite='smoke'))
    job,lease=s.claim();s.finish(job['id'],lease,'blocked',{'note':'等待设计','files':[]},{})
    original=dict(用例编号='OLD1',用例标题='原用例',操作步骤=['检查'],预期结果=['原值'])
    with s.connect() as db:casework.persist(db,job['id'],0,{'cases':[original]})
    casework.enqueue(s,job['id'],str(uuid4()),'design',[],now())
    fake=tmp_path/'fake-codex'
    fake.write_text('''#!/usr/bin/env python3
import sys,json
from pathlib import Path
sys.stdin.read()
p=Path('projects/qa-1/cases/test_cases.json')
assert json.loads(p.read_text())['cases'][0]['用例编号']=='OLD1'
contract=json.loads(Path('projects/qa-1/artifacts/coverage_contract.json').read_text())
assert contract['baseline_ids']==['OLD1']
p.write_text(json.dumps({'cases':[{'用例编号':'NEW1','用例标题':'遗漏原基线','操作步骤':['检查'],'预期结果':['新值']}]}))
''')
    fake.chmod(0o700);monkeypatch.setenv('CHUANGLIAN_CODEX_BIN',str(fake))
    runner = Runner(s)
    runner.binary = str(fake)
    asyncio.run(runner.execute(*s.claim()))
    book=casework.dossier(s,job['id'])
    assert [i['id'] for i in book['cases']]==['OLD1']
    assert book['runs'][0]['status']=='blocked'
    assert '覆盖评审未通过' in book['runs'][0]['note']
