import json
from io import BytesIO
from uuid import uuid4

import httpx
from PIL import Image
import pytest

from backend import feishu_prototype, requirement_qa
from backend.runner import Runner
from test_casework import fields


LINK = 'https://tenant.feishu.cn/docx/DocToken#heading'


def feishu_fixture(directory, *, media_failure=False):
    config = directory / feishu_prototype.CONFIG_NAME
    config.write_text(json.dumps({'app_id': 'fixture-id', 'app_secret': 'fixture-secret'}))
    config.chmod(0o600)
    png = BytesIO()
    Image.new('RGB', (5, 7), 'black').save(png, 'PNG')

    def send(request):
        assert request.url.host == 'open.feishu.cn'
        if request.url.path.endswith('/tenant_access_token/internal'):
            assert request.method == 'POST' and 'Authorization' not in request.headers
            return httpx.Response(200, json={'code': 0, 'tenant_access_token': 'fixture-token'})
        assert request.method == 'GET' and request.headers['Authorization'] == 'Bearer fixture-token'
        if request.url.path.endswith('/documents/DocToken/blocks'):
            if not request.url.params.get('page_token'):
                return httpx.Response(200, json={'code': 0, 'data': {'has_more': True, 'page_token': 'page-two', 'items': [
                    {'block_id': 'DocToken', 'children': ['heading', 'image'], 'page': {'elements': []}},
                    {'block_id': 'image', 'image': {'token': 'ImageToken'}},
                ]}})
            heading = {'block_id': 'heading', 'heading1': {'elements': [{'text_run': {'content': '配置规则'}}]}}
            return httpx.Response(200, json={'code': 0, 'data': {'has_more': False, 'items': [heading]}})
        assert request.url.path.endswith('/medias/ImageToken/download')
        assert json.loads(request.url.params['extra']) == {'doc_id': 'DocToken', 'doc_type': 'docx'}
        return httpx.Response(403) if media_failure else httpx.Response(200, content=png.getvalue())

    return httpx.MockTransport(send)


def test_missing_media_is_reported_with_body(tmp_path):
    root = tmp_path / 'job'
    result = feishu_prototype.stage(tmp_path, root, LINK, transport=feishu_fixture(tmp_path, media_failure=True))
    assert result['status'] == 'partial' and result['imageCount'] == 1 and result['images'] == []
    assert '403' in result['errors'][0]
    assert '配置规则' in (root / result['text']).read_text()
    assert not feishu_prototype.document_id('https://feishu.cn.example.test/docx/DocToken')


@pytest.mark.anyio
async def test_runner_receives_feishu_body_and_image_as_frozen_review_sources(platform, monkeypatch):
    _, store = platform
    project = store.save_entry('projects', dict(name='飞书评审', enabled=True, description=''))
    tid = store.create(str(uuid4()), fields(project) | {'prototypeUrl': LINK})['id']
    transport = feishu_fixture(store.directory)
    stage = feishu_prototype.stage

    def stage_fixture(directory, root, link):
        return stage(directory, root, link, transport=transport)

    monkeypatch.setattr(feishu_prototype, 'stage', stage_fixture)
    driver = store.directory / 'feishu-review-cli'
    driver.write_text('''#!/usr/bin/env python3
import json, sys
from pathlib import Path
submission = json.loads(Path('submission.json').read_text())
assert submission['phase'] == 'review'
assert '飞书应用只读取得' in sys.stdin.read()
prototype = submission['feishuPrototype']
assert prototype['status'] == 'ready' and prototype['imageCount'] == 1
body = Path(prototype['text']).read_text()
assert body.index('配置规则') < body.index('![飞书配图 1]')
image, = prototype['images']
assert Path(image).read_bytes().startswith(b'\\x89PNG')
path = Path('projects') / f'qa-{submission["id"]}' / 'artifacts'
contract = json.loads((path / 'coverage_contract.json').read_text())
assert {prototype['text'], image} <= {source['path'] for source in contract['source_files']}
assert contract['original_review']['snapshot_complete'] is True
assert contract['original_review']['snapshot'] == [prototype['text'], image]
assert 'fixture-secret' not in Path('submission.json').read_text()
doc = {'reviewed': True, 'questions': [dict(id='Q-001', title='核对配置', source=prototype['text'],
    description='已检查正文及图片', impact='影响配置', ask='请补充细节', status='pending')]}
(path / 'questions.json').write_text(json.dumps(doc))
''')
    driver.chmod(0o700)
    monkeypatch.setenv('CHUANGLIAN_CODEX_BIN', str(driver))
    await Runner(store).execute(*store.claim())
    book = requirement_qa.dossier(store, tid)
    assert book['reviews'][0]['document']['questions'][0]['source'] == 'inputs/feishu-prototype/document.md'
