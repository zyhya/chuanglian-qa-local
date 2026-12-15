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


def test_bundled_defect_severity_rules():
    manifest = json.loads((ASSETS / "workflow-skill-versions.json").read_text())
    for filename, entry in zip(
        ("a-e2e-test-workflow.zip", "a-e2e-test-workflow-playwright.zip"), manifest
    ):
        _, _, digest, _ = prepare(filename, (ASSETS / filename).read_bytes())
        assert digest == entry["digest"]
        with ZipFile(ASSETS / filename) as package:
            for member in ("references/defect-record.md",
                           "assets/starter-repo/workflow/defect_record_standard.md"):
                content = package.read(member).decode()
                assert "严重程度判定" in content
                assert all(f"| {level} |" in content for level in ("致命", "严重", "一般", "轻微"))
                assert "待评估" in content
            assert "严重程度判定依据" in package.read("assets/starter-repo/framework/report.py").decode()
