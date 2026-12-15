"""Model discovery and CLI protocol selection for the configured service."""
import json
import os
import re
from pathlib import Path

import httpx
from fastapi import HTTPException
from .local_agents import NAMES as LOCAL_AGENTS


SERVICES = json.loads((Path(__file__).parent / "assets/model-providers.json").read_text("utf-8"))


def custom_base(value):
    message = "请填写完整的 HTTP(S) API 基础地址，地址中不能包含账号、密码、查询参数或片段"
    if not isinstance(value, str) or not value.strip() or len(value) > 2000:
        raise ValueError(message)
    value = value.strip()
    if any(c.isspace() or ord(c) < 32 for c in value) or any(c in value for c in ("?", "#", "\\")):
        raise ValueError(message)
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL:
        raise ValueError(message) from None
    if url.scheme not in ("http", "https") or not url.host or url.userinfo:
        raise ValueError(message)
    return str(url).rstrip("/")


def service_config(engine, base="", protocol=""):
    if engine != "custom":
        return SERVICES[engine]
    if protocol not in ("openai-chat-completions", "openai-responses"):
        raise ValueError("请选择自定义服务的接口协议")
    base = custom_base(base)
    return SERVICES[engine] | {"base": base, "protocol": protocol, "responses": base if protocol == "openai-responses" else ""}


def runtimes(engine, protocol=""):
    if engine in LOCAL_AGENTS:
        return (engine,)
    if engine not in SERVICES:
        return ()
    if engine == "custom":
        return ("codex", "zcode") if protocol == "openai-responses" else ("zcode",)
    return ("codex", "zcode") if SERVICES[engine].get("responses") else ("zcode",)


def environment_key(engine):
    return os.getenv(f"CHUANGLIAN_{engine.upper()}_API_KEY", "").strip() if engine in SERVICES and engine != "custom" else ""


class ModelListUnsupported(Exception):
    """The custom gateway does not implement GET /models."""


def _get_page(url, headers, engine):
    label = SERVICES[engine]["name"]
    try:
        result = httpx.get(url, headers=headers, timeout=8, follow_redirects=False)
    except httpx.TimeoutException:
        raise HTTPException(504, f"读取 {label} 模型列表超时，请重试") from None
    except httpx.RequestError:
        raise HTTPException(502, f"无法连接 {label}，请检查执行机网络后重试") from None
    if result.status_code in (401, 403):
        raise HTTPException(422, f"{label} 拒绝了这把 API Key，请检查服务商、密钥和权限")
    if result.status_code == 429:
        raise HTTPException(429, f"{label} 请求过于频繁，请稍后重试")
    if engine == "custom" and result.status_code in (404, 405, 501):
        raise ModelListUnsupported
    if result.status_code != 200:
        raise HTTPException(502, f"{label} 暂时无法提供模型列表，请重试")
    return result.json()


def _page(engine, data, page):
    if engine == "qwen":
        output = data["output"]
        return output["models"], str(page + 1) if page * 50 < output["total"] else ""
    if engine == "gemini":
        return data["models"], data.get("nextPageToken")
    if engine == "anthropic" and data.get("has_more"):
        return data["data"], data["last_id"]
    return data["data"], ""


def _option(engine, row):
    if not isinstance(row, dict):
        return None
    model = row.get("id")
    name = row.get("display_name") or row.get("name")
    if engine == "qwen":
        model = row.get("model")
    if engine == "gemini":
        if "generateContent" not in row.get("supportedGenerationMethods", []):
            return None
        model = row["name"].removeprefix("models/")
        name = row.get("displayName")
    caps = row.get("capabilities")
    if isinstance(caps, dict) and (caps.get("completion_chat") is False or caps.get("function_calling") is False):
        return None
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", model):
        return None
    if re.search(r"(embedding|rerank|whisper|moderation|transcrib|realtime|(?:^|[-/])(image|imagine|tts|sora|dall-e)(?:[-/]|$))", model, re.I):
        return None
    return {"id": model, "name": name if isinstance(name, str) and name else model}


def list_models(engine, key, *, base=""):
    service = service_config(engine, base, "openai-chat-completions")
    if not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
        raise HTTPException(422, "API Key 格式不正确，请检查复制的内容")
    url = service.get("models") or service["base"] + "/models"
    headers = {"Authorization": "Bearer " + key}
    if engine == "anthropic":
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    elif engine == "gemini":
        headers = {"x-goog-api-key": key}
    models = {}
    seen = set()
    params = {"page_no": 1, "page_size": 50, "capabilities": "TG", "features": "function-calling"} if engine == "qwen" else {}
    for page in range(1, 101):
        page_url = str(httpx.URL(url).copy_merge_params(params)) if params else url
        try:
            data = _get_page(page_url, headers, engine)
            rows, cursor = _page(engine, data, page)
            if not isinstance(rows, list):
                raise ValueError
            for row in rows:
                if option := _option(engine, row):
                    models[option["id"]] = option
            if not cursor:
                return list(models.values())
            if not isinstance(cursor, str) or cursor in seen:
                raise ValueError
            seen.add(cursor)
            field = {"qwen": "page_no", "gemini": "pageToken", "anthropic": "after_id"}[engine]
            params[field] = cursor
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPException(502, f"{service['name']} 返回的模型列表格式异常，请重试") from None
    raise HTTPException(502, "服务商返回的模型分页数量异常")
