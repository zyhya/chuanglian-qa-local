from contextlib import closing

import pytest

from backend import catalog
from backend.store import Store


def test_executor_stage_models_are_independent_and_frozen(tmp_path):
    store = Store(tmp_path)
    with closing(store.connect()) as db:
        project = db.execute("INSERT INTO projects(id,name) VALUES(100,'阶段模型测试')").lastrowid
        codex = db.execute("INSERT INTO models(name,engine,code,effort) VALUES('测试 GPT','codex','gpt-6-luna','high')").lastrowid
        deepseek = db.execute("INSERT INTO models(name,engine,code) VALUES('测试 DeepSeek','deepseek','deepseek-flash')").lastrowid
        db.commit()
    first = store.save_entry("agents", catalog.Agent(name="A", modelId=codex, stageModels={"review": codex}).model_dump())
    second = store.save_entry("agents", catalog.Agent(name="B", modelId=deepseek, stageModels={"review": deepseek}).model_dump())
    with closing(store.connect()) as db:
        a = catalog.select_execution(db, {"projectId": project, "agentId": first["id"]})["execution"]
        b = catalog.select_execution(db, {"projectId": project, "agentId": second["id"]})["execution"]
    assert a["stageModels"]["review"]["engine"] == "codex"
    assert b["stageModels"]["review"]["engine"] == "deepseek"
    store.save_entry("agents", catalog.Agent(name="B", modelId=deepseek).model_dump(), second["id"])
    assert b["stageModels"]["review"]["code"] == "deepseek-flash"
    with pytest.raises(ValueError):
        store.delete_model(codex)
    with pytest.raises(ValueError):
        store.save_entry("agents", catalog.Agent(name="错误阶段", modelId=codex, stageModels={"unknown": codex}).model_dump())
