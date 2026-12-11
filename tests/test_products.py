import json
from uuid import uuid4
import httpx
import pytest
from backend.store import Store
from backend import impact
from backend.run_access import run_access
from backend.coverage_audit import digest, design_digest


def setup(tmp_path):
    store=Store(tmp_path)
    p=store.save_entry('projects',dict(name='院校',enabled=True,description=''))
    product=store.save_entry('products',dict(name='职学堂',enabled=True,description='',projectId=p['id']))
    envs=[store.save_entry('environments',dict(name=name,enabled=True,productId=product['id'],terminal=kind,environment='测试',entry=url,device='')) for name,kind,url in [('后台','admin','http://admin.example.test/login'),('学员','student','https://student.example.test/login')]]
    return store,p,product,envs


def fields(p,product,envs):
    return dict(project=p['name'],projectId=p['id'],productId=product['id'],environmentIds=[e['id'] for e in envs],title='直播迭代',version='1.3',owner='QA',target='',scope='增加直播类型',suite='smoke',kind='ui')


def login(e):
    return dict(username='same-user',password='test-only',role='管理',organization='职学堂',environmentId=e['id'])


def test_product_isolation_snapshot_and_accounts(tmp_path):
    s,p,product,envs=setup(tmp_path)
    other=s.save_entry('projects',dict(name='其他',enabled=True,description=''))
    duplicate=s.save_entry('products',dict(name='职学堂',enabled=True,description='',projectId=other['id']))
    with pytest.raises(ValueError): s.create(str(uuid4()),fields(p,duplicate,envs))
    with pytest.raises(ValueError): s.create(str(uuid4()),fields(p,product,envs)|{'testLogins':[login(envs[0])|{'environmentId':999}]})
    with pytest.raises(ValueError): s.create(str(uuid4()),fields(p,product,envs)|{'testLogins':[dict(username='u',password='p')]})
    ticket=s.create(str(uuid4()),fields(p,product,envs)|{'testLogins':[login(e) for e in envs]})
    assert ticket['product']=='职学堂' and ticket['target']==envs[0]['entry']
    assert ticket['testLoginCount']==2
    s.save_entry('environments',{k:v for k,v in envs[0].items() if k!='id'}|{'entry':'https://changed.example.test'},envs[0]['id'])
    assert s.all()[0]['testEnvironments'][0]['entry']=='http://admin.example.test/login'
    access=s.job_access(ticket['id'])
    assert access['testEnvironments'][0]['entry']==envs[0]['entry']
    root=tmp_path/'run';root.mkdir()
    with run_access(root,ticket['target'],access):
        connection=json.loads((root/'.qa-access.json').read_text())
        headers={'Authorization':'Bearer '+connection['token']}
        url=connection['url']+'/test-login'
        assert httpx.post(url,headers=headers,json={'url':'http://admin.example.test/login','account':1}).status_code==200
        assert httpx.post(url,headers=headers,json={'url':'https://student.example.test/login','account':1}).status_code==422
        assert httpx.post(url,headers=headers,json={'url':'https://student.example.test/login','account':2}).status_code==200
        assert httpx.post(url,headers=headers,json={'url':'http://admin.example.test:8080/login','account':1}).status_code==422


def test_history_chain_gate_and_same_product_only(tmp_path):
    s,p,product,envs=setup(tmp_path)
    first=s.create(str(uuid4()),fields(p,product,envs))
    row={'用例编号':'C1','预期结果':['正确展示']}
    with s.connect() as db:
        db.execute('insert into ticket_cases(ticket_id,code,definition) values(?,?,?)',(first['id'],'C1',json.dumps(row)))
    second=s.create(str(uuid4()),fields(p,product,envs)|{'version':'1.4'})
    with s.connect() as db: ctx=impact.context(db,second)
    assert [h['ticket_id'] for h in ctx['history']]==[first['id']]
    with pytest.raises(ValueError,match='缺少 impact'):impact.validate(ctx,None,[row])
    analysis=dict(reviewed=True,context_sha256=digest(ctx),cases_sha256=design_digest([row]),chains=[dict(change='增加直播',historical_impact='班级及学员学习',nodes=[dict(environment_id=e['id'],case_ids=['C1'],business_endpoint='同一课程展示',readback='课程ID回查') for e in envs],compatibility_case_ids=['C1'])],history_review=[dict(ticket_id=first['id'],case_id='C1',decision='regression',reason='影响学员展示',current_case_ids=['C1'])],unresolved_gaps=[])
    impact.validate(ctx,analysis,[row])
    analysis['history_review']=[]
    with pytest.raises(ValueError,match='历史用例'):impact.validate(ctx,analysis,[row])
    analysis['history_review']=[dict(ticket_id=first['id'],case_id='C1',decision='regression',reason='影响展示',current_case_ids=['missing'])]
    with pytest.raises(ValueError,match='未落到'):impact.validate(ctx,analysis,[row])


def test_native_entry_and_catalog_parent_validation(tmp_path):
    s,p,product,envs=setup(tmp_path)
    native=s.save_entry('environments',dict(name='小程序',enabled=True,productId=product['id'],terminal='miniapp',environment='体验版',entry='职学堂体验码',device='iOS 微信'))
    ticket=s.create(str(uuid4()),fields(p,product,[native])|{'testLogins':[login(native)]})
    access=s.job_access(ticket['id']);root=tmp_path/'native-run';root.mkdir()
    with run_access(root,'',access):
        connection=json.loads((root/'.qa-access.json').read_text());headers={'Authorization':'Bearer '+connection['token']}
        assert httpx.post(connection['url']+'/test-device-login',headers=headers,json={'environmentId':native['id'],'account':1}).status_code==200
        assert httpx.post(connection['url']+'/test-device-login',headers=headers,json={'environmentId':envs[0]['id'],'account':1}).status_code==422
        assert httpx.post(connection['url']+'/test-login',headers=headers,json={'url':'https://admin.example.test','account':1}).status_code==422
    assert ticket['target']=='' and ticket['testEnvironments'][0]['entry']=='职学堂体验码'
    with pytest.raises(ValueError):s.save_entry('environments',dict(name='坏地址',enabled=True,productId=product['id'],terminal='web',environment='测试',entry='javascript:alert(1)',device=''))
    with pytest.raises(ValueError):s.save_entry('products',dict(name='未知项目',enabled=True,projectId=999,description=''))

@pytest.mark.anyio
async def test_product_catalog_and_multiterminal_http_contract(platform):
    client,store=platform
    headers={"X-QA-Client":"workspace"}
    response=await client.post('/api/auth/login',headers=headers,json={"username":"admin","password":"fixture-password"})
    response.raise_for_status()
    async def add(kind,fields):
        response=await client.post('/api/catalog/'+kind,headers=headers,json=fields)
        response.raise_for_status();return response.json()
    p=await add('projects',dict(name='多端HTTP',enabled=True,description=''))
    product=await add('products',dict(name='课程产品',projectId=p['id'],enabled=True,description=''))
    env=await add('environments',dict(name='管理后台',productId=product['id'],enabled=True,terminal='admin',environment='测试',entry='https://admin.example.test/login',device=''))
    values={k:v for k,v in env.items() if k not in ('id','testLoginCount')}
    (await client.put(f"/api/environments/{env['id']}", headers=headers, json={'environment':values,'fields':{'testLogins':[login(env)]}})).raise_for_status()
    body=fields(p,product,[env])
    response=await client.post('/api/tickets',headers=headers,json={'submission':str(uuid4()),'fields':body})
    response.raise_for_status()
    ticket=response.json()['ticket']
    assert ticket['accountSource']=='environment' and ticket['testEnvironments'][0]['testLoginCount']==1
    assert 'test-only' not in response.text
    assert (await client.get('/api/tickets/'+str(ticket['id'])+'/impact-analysis')).status_code==404
    body['environmentIds']=[999]
    assert (await client.post('/api/tickets',headers=headers,json={'submission':str(uuid4()),'fields':body})).status_code==409


def test_account_sheet_keeps_environment_binding():
    from backend.accounts import parse, InvalidAccountSheet
    data='测试账号,测试密码,角色,所属组织,环境编号\nsame,p1,管理员,院校,1\nsame,p2,学员,院校,2\n'.encode()
    rows=parse('accounts.csv',data)
    assert [r['environmentId'] for r in rows]==[1,2]
    with pytest.raises(InvalidAccountSheet):parse('accounts.csv',data.replace(b',2\n',b',1\n'))


@pytest.mark.anyio
async def test_versions_link_only_tickets_for_the_product_and_exact_version(platform):
    client, store = platform
    (await client.post(
        "/api/auth/login",
        headers={"X-QA-Client": "workspace"},
        json={"username": "admin", "password": "fixture-password"},
    )).raise_for_status()
    project = store.save_entry("projects", dict(name="产品版本", enabled=True, description=""))
    product, other_product = [
        store.save_entry("products", dict(name=name, projectId=project["id"], enabled=True, description=""))
        for name in ("课程", "题库")
    ]
    environments = {
        row["id"]: store.save_entry("environments", dict(
            name="后台", productId=row["id"], enabled=True, terminal="admin",
            environment="测试", entry="https://example.test", device="",
        ))
        for row in (product, other_product)
    }

    def submit(product, version):
        return store.create(
            str(uuid4()),
            fields(project, product, [environments[product["id"]]]) | {"version": version},
        )["id"]

    first, second = [submit(product, "v1.2 / RC") for _ in range(2)]
    single = submit(product, "v1.2")
    submit(other_product, "v1.2 / RC")
    path = f"/api/products/{product['id']}/versions"
    data = (await client.get(path)).json()
    assert data["total"] == 2
    assert {row["version"]: row["count"] for row in data["items"]} == {"v1.2 / RC": 2, "v1.2": 1}
    assert {row["version"]: row["ticketId"] for row in data["items"]} == {"v1.2 / RC": None, "v1.2": single}
    assert len((await client.get(path, params={"page": 2, "size": 1})).json()["items"]) == 1
    matching = (await client.get(
        "/api/tickets", params={"product_id": product["id"], "version": "v1.2 / RC"}
    )).json()
    assert [row["id"] for row in matching["items"]] == [second, first]
    assert "events" not in matching["items"][0]
    assert (await client.get("/api/products/9999/versions")).status_code == 404

    # An empty version is independently editable; renaming a populated version retains all links.
    headers = {"X-QA-Client": "workspace"}
    assert (await client.post(path, json={"version": "v2"})).status_code == 403
    created = await client.post(path, headers=headers, json={"version": " v2 "})
    assert created.status_code == 201
    v2 = created.json()
    rows = (await client.get(path)).json()["items"]
    empty = next(row for row in rows if row["id"] == v2["id"])
    assert (empty["version"], empty["count"], empty["latest"], empty["ticketId"]) == ("v2", 0, None, None)
    assert (await client.post(path, headers=headers, json={"version": "v2"})).status_code == 409
    assert (await client.post(path, headers=headers, json={"version": " "})).status_code == 422
    old = next(row for row in rows if row["version"] == "v1.2 / RC")
    edit = f"{path}/{old['id']}"
    other_path = f"/api/products/{other_product['id']}/versions"
    assert (await client.put(f"{other_path}/{old['id']}", headers=headers, json={"previous": old["version"], "version": "RC"})).status_code == 404
    assert (await client.put(edit, headers=headers, json={"previous": old["version"], "version": "v2"})).status_code == 409
    assert (await client.put(edit, headers=headers, json={"previous": old["version"], "version": "RC"})).status_code == 200
    assert (await client.put(edit, headers=headers, json={"previous": old["version"], "version": "stale"})).status_code == 409
    assert (await client.get(f"/api/tickets/{first}")).json()["version"] == "RC"
    assert {r["version"]: r["count"] for r in (await client.get(path)).json()["items"]} == {"v2": 0, "RC": 2, "v1.2": 1}
    assert (await client.get(other_path)).json()["items"][0]["version"] == old["version"]
    assert set((await client.get(f"/api/products/{product['id']}/version-names")).json()) == {"v2", "RC", "v1.2"}
    # Simulate opening a pre-version-catalog database; a second start must not duplicate entries.
    with store.connect() as db:
        db.execute("DELETE FROM product_versions WHERE id=?", (old["id"],))
    Store(store.directory)
    Store(store.directory)
    assert {r["version"]: r["count"] for r in (await client.get(path)).json()["items"]} == {"v2": 0, "RC": 2, "v1.2": 1}


@pytest.mark.anyio
async def test_impact_document_view_download_scoped_to_ticket(platform):
    client,store=platform
    headers={'X-QA-Client':'workspace'}
    (await client.post('/api/auth/login',headers=headers,json={'username':'admin','password':'fixture-password'})).raise_for_status()
    p=store.save_entry('projects',dict(name='影响分析下载',enabled=True,description=''))
    product=store.save_entry('products',dict(name='课程',projectId=p['id'],enabled=True,description=''))
    e=store.save_entry('environments',dict(name='后台',productId=product['id'],enabled=True,terminal='admin',environment='测试',entry='https://a.example.test',device=''))
    ticket=store.create(str(uuid4()),fields(p,product,[e]))
    relative='qa-download/projects/qa-1/cases/test_cases.json'
    target=store.directory/'runs'/relative
    target.parent.mkdir(parents=True)
    target.write_text('{"cases":[]}')
    document=target.parent.parent/'artifacts/impact_analysis.md';document.parent.mkdir();document.write_text('# 直播影响分析\n后台创建→班级关联→学员学习')
    with store.connect() as db:db.execute('INSERT INTO case_assets VALUES(?,?,?,?)',(ticket['id'],1,'cases',relative))
    # A later execution workbook must not hide the earlier design document.
    with store.connect() as db:db.execute('INSERT INTO case_assets VALUES(?,?,?,?)',(ticket['id'],2,'cases','later-run/projects/qa-1/artifacts/test_cases.xlsx'))
    url=f'/api/tickets/{ticket["id"]}/impact-analysis'
    response=await client.get(url+'?preview=true');response.raise_for_status()
    assert '班级关联' in response.json()['content']
    response=await client.get(url);assert response.content.decode() == document.read_text()
    assert 'attachment' in response.headers['content-disposition']
    assert (await client.get('/api/tickets/999/impact-analysis')).status_code==404
