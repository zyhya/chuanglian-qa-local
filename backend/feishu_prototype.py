"""Read a submitted Feishu document and its embedded images using the service identity."""

import argparse
from contextlib import closing
from getpass import getpass
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
from time import monotonic
from urllib.parse import urlsplit

import httpx
from PIL import Image


BASE_URL = 'https://open.feishu.cn/open-apis/'
CONFIG_NAME = 'feishu-reader.json'
FILE_ID = re.compile(r'[a-zA-Z0-9_-]{1,128}')
IMAGE_TYPES = {'PNG': 'png', 'JPEG': 'jpg', 'WEBP': 'webp', 'GIF': 'gif', 'BMP': 'bmp'}
TEXT_PREFIXES = {'page': '# ', 'text': '', 'bullet': '- ', 'ordered': '1. ', 'quote': '> ',
                 'todo': '- ', 'callout': '', 'code': ''} | {
    f'heading{level}': '#' * min(level + 1, 6) + ' ' for level in range(1, 10)
}


class ReadError(ValueError):
    """A bounded, credential-free explanation suitable for the review input."""


def document_id(link):
    try:
        url = urlsplit(link)
        host = url.hostname or ''
        path = re.fullmatch(r'/docx/([a-zA-Z0-9_-]{1,128})/?', url.path)
        if (url.scheme == 'https' and (host == 'feishu.cn' or host.endswith('.feishu.cn'))
                and not url.username and not url.password and url.port in (None, 443) and path):
            return path[1]
    except ValueError:
        pass
    return None


def read_config(directory):
    try:
        fd = os.open(directory / CONFIG_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'r', encoding='utf-8') as source:
        metadata = os.fstat(source.fileno())
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid()
                or metadata.st_mode & 0o077 or metadata.st_size > 4096):
            raise ReadError('飞书应用凭据须为服务账号私有的 0600 文件。')
        config = json.load(source)
    if not isinstance(config, dict) or any(not isinstance(config.get(key), str) or not config[key].strip()
                                           for key in ('app_id', 'app_secret')):
        raise ReadError('飞书应用凭据不完整。')
    return {key: config[key].strip() for key in ('app_id', 'app_secret')}


def request(client, method, path, *, limit, deadline, **options):
    available = deadline - monotonic()
    if available <= 0:
        raise ReadError('飞书读取超时。')
    with client.stream(method, path, timeout=min(8, available), **options) as response:
        if not response.is_success:
            raise ReadError(f'飞书 API 返回 HTTP {response.status_code}。')
        content = bytearray()
        for chunk in response.iter_bytes():
            if monotonic() > deadline:
                raise ReadError('飞书读取超时。')
            if len(content) + len(chunk) > limit:
                raise ReadError('飞书源文件超过评审读取上限。')
            content.extend(chunk)
        return bytes(content)


def json_request(client, method, path, **options):
    payload = json.loads(request(client, method, path, limit=8 * 1024 * 1024, **options))
    if not isinstance(payload, dict) or payload.get('code') != 0:
        code = payload.get('code') if isinstance(payload, dict) else None
        raise ReadError(f'飞书 API 返回错误码 {code if isinstance(code, int) else "未知"}。')
    return payload


def read_blocks(client, ident, deadline):
    params = {'page_size': 500, 'document_revision_id': -1}
    blocks = {}
    seen_tokens = set()
    for _ in range(50):
        page = json_request(client, 'GET', f'docx/v1/documents/{ident}/blocks', params=params, deadline=deadline)['data']
        blocks.update((block['block_id'], block) for block in page['items'])
        if not page.get('has_more'):
            return blocks
        token = page.get('page_token')
        if not isinstance(token, str) or not token or token in seen_tokens:
            break
        seen_tokens.add(token)
        params['page_token'] = token
    raise ReadError('飞书文档分页未完成。')


def ordered_blocks(blocks):
    visited = set()
    stack = list(reversed(blocks))
    while stack:
        identifier = stack.pop()
        if identifier in visited:
            continue
        visited.add(identifier)
        block = blocks[identifier]
        yield block
        stack.extend(child for child in reversed(block.get('children') or []) if child in blocks)


def block_text(block):
    for kind, prefix in TEXT_PREFIXES.items():
        if kind not in block:
            continue
        parts = []
        for element in block[kind].get('elements', []):
            run = element.get('text_run') or {}
            value = run.get('content', '')
            link = ((run.get('text_element_style') or {}).get('link') or {}).get('url')
            if link and link.startswith(('https://', 'http://')) and link not in value:
                value = f'{value} ({link})'
            parts.append(value)
        text = ''.join(parts).strip()
        if text:
            return prefix + text if kind != 'code' else '```\n' + text + '\n```'
    return ''


def save_image(client, ident, token, directory, index, remaining, deadline):
    if not isinstance(token, str) or not FILE_ID.fullmatch(token):
        raise ReadError('飞书图片块缺少素材编号。')
    content = request(client, 'GET', f'drive/v1/medias/{token}/download',
                      params={'extra': json.dumps({'doc_id': ident, 'doc_type': 'docx'})},
                      limit=min(remaining, 20 * 1024 * 1024), deadline=deadline)
    try:
        with Image.open(BytesIO(content), formats=tuple(IMAGE_TYPES)) as image:
            extension = IMAGE_TYPES[image.format]
            image.verify()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ReadError('飞书素材未返回可读取的图片。') from exc
    filename = f'image-{index:03}.{extension}'
    (directory / filename).write_bytes(content)
    return filename, len(content)


def stage(directory, root, link, *, transport=None):
    ident = document_id(link)
    if not ident:
        return None
    try:
        config = read_config(directory)
        if not config:
            return None
        target = root / 'inputs' / 'feishu-prototype'
        deadline = monotonic() + 40
        with httpx.Client(base_url=BASE_URL, transport=transport, trust_env=False) as client:
            token = json_request(client, 'POST', 'auth/v3/tenant_access_token/internal',
                                 json=config, deadline=deadline)['tenant_access_token']
            client.headers['Authorization'] = f'Bearer {token}'
            blocks = read_blocks(client, ident, deadline)
            rendered = list(ordered_blocks(blocks))
            if not any(block_text(block) for block in rendered if 'page' not in block):
                raise ReadError('飞书文档未返回可用正文。')
            target.mkdir(parents=True, exist_ok=True)
            lines = [f'来源：{link}', '']
            images, errors = [], []
            remaining = 64 * 1024 * 1024
            image_count = 0
            for block in rendered:
                text = block_text(block)
                if text:
                    lines.extend([text, ''])
                if any(kind in block for kind in ('board', 'iframe')):
                    errors.append('文档含白板或嵌入页面，需单独读取其原型链接。')
                if 'image' not in block:
                    continue
                image_count += 1
                try:
                    name, size = save_image(client, ident, block['image'].get('token'), target,
                                            image_count, remaining, deadline)
                except (ReadError, httpx.HTTPError) as exc:
                    reason = str(exc) if isinstance(exc, ReadError) else '素材连接失败。'
                    errors.append(f'第 {image_count} 张图：{reason}')
                    lines.extend([f'[第 {image_count} 张图未读取]', ''])
                else:
                    remaining -= size
                    images.append((target / name).relative_to(root).as_posix())
                    lines.extend([f'![飞书配图 {image_count}]({name})', ''])
            path = target / 'document.md'
            path.write_text('\n'.join(lines), encoding='utf-8')
            return {'status': 'partial' if errors else 'ready', 'text': path.relative_to(root).as_posix(),
                    'images': images, 'imageCount': image_count, 'errors': errors}
    except ReadError as exc:
        return {'status': 'failed', 'errors': [str(exc)]}
    except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError):
        return {'status': 'failed', 'errors': ['飞书服务不可达、返回异常或本地凭据无法读取。']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, default=Path(os.getenv('CHUANGLIAN_DATA_DIR', '.runtime')))
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('configure')
    probe = commands.add_parser('probe')
    probe.add_argument('ticket_id', type=int)
    args = parser.parse_args()
    directory = args.data_dir.resolve()
    if args.command == 'configure':
        if not os.isatty(0):
            parser.error('请在部署机的交互式终端填写凭据。')
        if (directory / CONFIG_NAME).exists():
            parser.error('飞书应用凭据已存在。')
        app = input('飞书 App ID：').strip()
        secret = getpass('飞书 App Secret：').strip()
        if not app or not secret:
            parser.error('App ID 和 App Secret 均需填写。')
        fd = os.open(directory / CONFIG_NAME, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as file:
            json.dump({'app_id': app, 'app_secret': secret}, file)
        print('飞书应用凭据已保存。')
        return
    with closing(sqlite3.connect(f'{(directory / "platform.sqlite3").as_uri()}?mode=ro', uri=True)) as db:
        row = db.execute('SELECT payload FROM tickets WHERE id=?', (args.ticket_id,)).fetchone()
    if not row:
        parser.error('找不到提测单。')
    job = json.loads(row[0])
    with tempfile.TemporaryDirectory(prefix='feishu-review-') as scratch:
        summary = stage(directory, Path(scratch), job.get('prototypeUrl') or job.get('requirements') or '')
        if not summary:
            parser.error('未配置飞书应用凭据，或提测单没有可读取的飞书新版文档链接。')
        print(json.dumps({'status': summary['status'], 'textRead': bool(summary.get('text')),
                          'imagesRead': len(summary.get('images', [])), 'imageCount': summary.get('imageCount'),
                          'errors': summary['errors']}, ensure_ascii=False))
        if summary['status'] != 'ready':
            raise SystemExit(1)


if __name__ == '__main__':
    main()
