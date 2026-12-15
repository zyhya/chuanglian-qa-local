import json
from pathlib import Path
from zipfile import ZipFile

from backend.skill_library import prepare

ASSETS = Path(__file__).resolve().parents[1] / "backend" / "assets"


def test_bundled_workflows_share_priority_rules():
    manifest = json.loads((ASSETS / "workflow-skill-versions.json").read_text())
    for filename, entry in zip(
        ("a-e2e-test-workflow.zip", "a-e2e-test-workflow-playwright.zip"), manifest
    ):
        path = ASSETS / filename
        name, version, digest, _ = prepare(filename, path.read_bytes())
        assert (name, version, digest) == (entry["name"], entry["version"], entry["digest"])
        with ZipFile(path) as package:
            for member in ("references/case-design.md", "assets/starter-repo/workflow/test_case_standard.md"):
                text = package.read(member).decode()
                assert "用例优先级判定" in text
                assert all(f"| {level} |" in text for level in ("高", "中", "低"))
                assert "优先级与冒烟标记分别维护" in text
            for member in ("references/case-design/case-review-strategy.md",
                           "assets/starter-repo/workflow/references/case-review-strategy.md"):
                text = package.read(member).decode()
                assert "核对优先级" in text
                assert "优先级与冒烟标记分别核对" in text
