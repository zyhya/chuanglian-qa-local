import base64
import hmac
import json
import secrets
import shutil
import threading
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urljoin

import httpx
from pydantic import ValidationError

from .connections import DatabaseUnavailable, Lookup, read_database
from .materials import HEADER, RESERVED_HEADERS


def api_request(target, auth, data, *, pool=None):
    method = str(data.get("method", "GET")).upper()
    path = data.get("path", "")
    if method not in {
        "GET",
        "POST",
        "PUT",
        "PATCH",
        "DELETE",
        "HEAD",
        "OPTIONS",
    } or not isinstance(path, str):
        raise ValueError("接口方法或路径无效")
    url = httpx.URL(urljoin(target.rstrip("/") + "/", path))
    base = httpx.URL(target)
    if (
        (url.scheme, url.host, url.port) != (base.scheme, base.host, base.port)
        or url.userinfo
        or url.fragment
    ):
        raise ValueError("鉴权只适用于本单测试环境的同源接口")
    provided = data.get("headers") or {}
    if not isinstance(provided, dict) or any(
        not HEADER.fullmatch(k) or k.lower() in RESERVED_HEADERS for k in provided
    ):
        raise ValueError("请求头无效")
    headers = httpx.Headers(provided)
    mode = auth["type"]
    if mode == "bearer":
        headers["Authorization"] = "Bearer " + auth["secret"]
    if mode == "cookie":
        headers["Cookie"] = auth["secret"]
    if mode == "header":
        headers[auth["header"]] = auth["secret"]
    if mode == "basic":
        pair = (auth["username"] + ":" + auth["secret"]).encode()
        headers["Authorization"] = "Basic " + base64.b64encode(pair).decode()
    options = dict(params=data.get("params"), json=data.get("json"), content=data.get("data"), headers=headers)
    if pool is None:
        with httpx.Client(follow_redirects=False, trust_env=False, timeout=20) as client:
            with client.stream(method, url, **options) as response:
                return read_response(response)
    # Reuse connections within a pressure job, keeping cookies out of other virtual clients.
    request = httpx.Request(method, url, **options)
    with closing(pool.send(request, stream=True)) as response:
        return read_response(response)


def read_response(response):
    body = bytearray()
    for chunk in response.iter_bytes(chunk_size=65536):
        body.extend(chunk)
        if len(body) > 4 * 1024 * 1024:
            raise ValueError("接口响应超过 4 MB")
    return {
        "status": response.status_code,
        "contentType": response.headers.get("content-type", ""),
        "text": body.decode(response.encoding or "utf-8", errors="replace"),
    }


@contextmanager
def run_access(root, target, access, *, stress=False):
    token = secrets.token_urlsafe(32)
    databases = {d["name"]: d for d in access["databases"]}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, status, value):
            payload = json.dumps(value, ensure_ascii=False, default=str).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            if not hmac.compare_digest(
                self.headers.get("Authorization", "").encode(),
                ("Bearer " + token).encode(),
            ):
                self.respond(403, {"error": "任务授权无效"})
                return
            try:
                self.connection.settimeout(10)
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 2 * 1024 * 1024:
                    raise ValueError("请求大小无效")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError("请求格式无效")
                if self.path == "/verified-phone":
                    idx, code = data.get("index"), data.get("case_id")
                    if type(idx) is not int or not isinstance(code, str):
                        raise ValueError("用例和行号不匹配")
                    result = access.get("verifiedPhones", {})[(code, idx)]
                elif self.path == "/lookup":
                    q = Lookup.model_validate(data)
                    if q.connection not in databases:
                        raise ValueError("本单未配置此数据库连接")
                    result = read_database(databases[q.connection], q)
                elif self.path == "/api" and access["auth"] is not None:
                    result = api_request(target, access["auth"], data, pool=pool)
                elif self.path == "/test-device-login" and access.get("testLogins"):
                    index = data.get("account", 1)
                    if type(index) is not int or not 1 <= index <= len(access["testLogins"]):
                        raise ValueError("本单没有此账号")
                    login = access["testLogins"][index-1]
                    eid = data.get("environmentId")
                    endpoint = next((e for e in access.get("testEnvironments", []) if e["id"] == eid), None)
                    if type(eid) is not int or login.get("environmentId") != eid or not endpoint or endpoint["terminal"] not in ("miniapp", "native"):
                        raise ValueError("设备账号只用于绑定的小程序或App环境")
                    result = login
                elif self.path == "/test-login" and access.get("testLogins"):
                    index = data.get("account", 1)
                    if type(index) is not int or not 1 <= index <= len(access["testLogins"]):
                        raise ValueError("本单没有此账号")
                    login = access["testLogins"][index - 1]
                    eid = login.get("environmentId")
                    endpoint = next((e for e in access.get("testEnvironments", []) if e["id"] == eid), None)
                    if eid is not None and (not endpoint or endpoint["terminal"] in ("miniapp", "native")):
                        raise ValueError("此账号需要指定设备端执行入口")
                    page = httpx.URL(data.get("url", ""))
                    base = httpx.URL(endpoint["entry"] if endpoint else target)
                    if page.userinfo or page.scheme not in ("http", "https") or (page.scheme, page.host, page.port) != (base.scheme, base.host, base.port):
                        raise ValueError("账号只用于关联的测试端环境")
                    result = access["testLogins"][index - 1]
                else:
                    self.respond(404, {"error": "本单未提供该操作"})
                    return
                self.respond(200, result)
            except (
                ValidationError,
                ValueError,
                TypeError,
                KeyError,
                UnicodeError,
                LookupError,
            ):
                self.respond(422, {"error": "请检查操作范围、连接名称、参数和字段格式"})
            except (DatabaseUnavailable, httpx.HTTPError, OSError):
                self.respond(502, {"error": "测试环境连接或读取失败，请核对环境与权限"})

    class AccessServer(ThreadingHTTPServer):
        # The configured pressure clients can all arrive at the local proxy together.
        request_queue_size = 64

    server = AccessServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    pool = httpx.Client(follow_redirects=False, trust_env=False, timeout=20) if stress else None
    descriptor = root / ".qa-access.json"
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True
    )
    thread.start()
    try:
        shutil.copyfile(
            Path(__file__).with_name("qa_runtime.py"), root / "qa_runtime.py"
        )
        descriptor.touch(mode=0o600, exist_ok=False)
        descriptor.write_text(
            json.dumps(
                {"url": f"http://127.0.0.1:{server.server_port}", "token": token}
            )
        )
        yield
    finally:
        descriptor.unlink(missing_ok=True)
        for staged in root.glob(".qa-login-*.json"):
            staged.unlink(missing_ok=True)
        server.shutdown()
        server.server_close()
        thread.join()
        if pool is not None:
            pool.close()
