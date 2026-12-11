"""Resolve the platform executor used exclusively by the ticket assistant."""

import json
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from sqlite3 import Row

from . import providers, skill_library


NAME = "codex+deepseek"
KEY_ENV = "QA_MODEL_ACCESS_KEY"


class ChatUnavailable(Exception):
    pass


@dataclass(frozen=True)
class ChatExecutor:
    model: str
    engine: str
    label: str
    base_url: str
    effort: str
    home: Path
    skill: Row | None = field(repr=False)
    key: str = field(repr=False)

    @property
    def provider(self):
        return f"qa_{self.engine}"

    @property
    def arguments(self):
        prefix = f"model_providers.{self.provider}."
        settings = {
            "model": self.model, "model_provider": self.provider,
            prefix + "name": self.label, prefix + "base_url": self.base_url,
            prefix + "wire_api": "responses", prefix + "env_key": KEY_ENV,
        }
        if self.effort:
            settings["model_reasoning_effort"] = self.effort
        return [arg for name, value in settings.items() for arg in ("-c", f"{name}={json.dumps(value)}")]

    def environment(self):
        self.home.mkdir(mode=0o700, exist_ok=True)
        return {"CODEX_HOME": str(self.home), KEY_ENV: self.key}


def resolve(store, *, with_skill=False):
    with closing(store.connect()) as db:
        db.execute("BEGIN")
        model = db.execute("""SELECT m.*,s.id AS skillId FROM agents a JOIN models m ON m.id=a.modelId
            LEFT JOIN workflow_skills s ON s.id=a.skillId OR (a.skillId IS NULL AND s.builtin=1)
            WHERE a.name=? AND a.agentType='codex' AND a.enabled=1 AND m.enabled=1 AND m.deleted=0""",
                           (NAME,)).fetchone()
        if not model:
            raise ChatUnavailable(f"小测的执行器 {NAME} 未配置或已停用，请联系平台管理员。")
        engine = model["engine"]
        if not model["code"] or engine not in providers.SERVICES or "codex" not in providers.runtimes(engine, model["protocol"]):
            raise ChatUnavailable(f"小测的执行器 {NAME} 需要配置支持 Codex Responses 的模型。")
        service = providers.service_config(engine, model["baseUrl"], model["protocol"])
        if model["skillId"] is None:
            raise ChatUnavailable(f"小测的执行器 {NAME} 缺少已配置的 Skill。")
        skill = skill_library.resolve(db, dict(skillId=model["skillId"])) if with_skill else None
    key = store.model_key(model["id"], engine, model["baseUrl"]) or providers.environment_key(engine)
    if not key:
        raise ChatUnavailable(f"小测的执行器 {NAME} 缺少模型 API Key，请联系平台管理员。")
    return ChatExecutor(model["code"], engine, service["name"], service["responses"], model["effort"],
                        store.directory.resolve() / "ticket-chat-codex", skill, key)
