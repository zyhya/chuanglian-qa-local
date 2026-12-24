import json
from pathlib import Path
from zipfile import ZipFile

from backend.skill_library import PLAYWRIGHT_RELEASE_DIGESTS, prepare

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


def test_bundled_workflows_create_data_during_execution_with_bulk_confirmation():
    manifest = json.loads((ASSETS / "workflow-skill-versions.json").read_text())
    for filename, entry in zip(
        ("a-e2e-test-workflow.zip", "a-e2e-test-workflow-playwright.zip"), manifest
    ):
        _, _, digest, _ = prepare(filename, (ASSETS / filename).read_bytes())
        assert digest == entry["digest"]
        with ZipFile(ASSETS / filename) as package:
            main = package.read("SKILL.md").decode()
            assert "data_preparation → execution" not in main
            assert "不设置独立的前置数据准备阶段" in main
            assert "大批量" in main and "确认" in main
            starter = package.read("assets/starter-repo/ai_testflow.py").decode()
            assert '"data_preparation"' not in starter
            gates = json.loads(package.read("assets/starter-repo/workflow/process_gates.json"))
            assert all(gate["id"] != "data_preparation" for gate in gates["gates"])
            if "references/test-data.md" in package.namelist():
                reference = package.read("references/test-data.md").decode()
                assert "测试过程中按需创建数据" in reference
                assert "先准备冒烟" not in reference


def test_bundled_workflows_require_requirement_analysis_and_methods():
    manifest = json.loads((ASSETS / "workflow-skill-versions.json").read_text())
    for filename, entry in zip(
        ("a-e2e-test-workflow.zip", "a-e2e-test-workflow-playwright.zip"), manifest
    ):
        _, _, digest, _ = prepare(filename, (ASSETS / filename).read_bytes())
        assert digest == entry["digest"]
        with ZipFile(ASSETS / filename) as package:
            skill = package.read("SKILL.md").decode()
            assert "requirement_analysis.json" in skill
            assert "等价类、边界值、判定表" in skill
            assert "method_coverage" in skill and "method_reviews" in skill
            reference = package.read("references/requirement-analysis.md").decode()
            for method in ("equivalence_partition", "boundary_value", "decision_table",
                           "flowchart", "semantic_review", "exact_text"):
                assert method in reference
            methods = package.read("references/case-design/test-design-methods.md").decode()
            assert "字段联动" in methods and "只填必填保存" in methods and "全部字段保存" in methods
            audit = package.read("assets/starter-repo/framework/coverage_audit.py").decode()
            assert "ANALYSIS_SCHEMA_VERSION = 2" in audit
            assert "_validate_method_coverage" in audit


def test_previous_playwright_bundle_is_migrated_to_method_analysis_release():
    assert "87ec15c90b895ac4c896346c0cfc7702d736ed8f7e210baf85391f84cf20e18d" in PLAYWRIGHT_RELEASE_DIGESTS


def test_bundled_workflows_accept_bounded_text_input_controls():
    manifest = json.loads((ASSETS / "workflow-skill-versions.json").read_text())
    for filename, entry in zip(
        ("a-e2e-test-workflow.zip", "a-e2e-test-workflow-playwright.zip"), manifest
    ):
        _, _, digest, _ = prepare(filename, (ASSETS / filename).read_bytes())
        assert digest == entry["digest"]
        with ZipFile(ASSETS / filename) as package:
            for member in ("references/case-design.md",
                           "assets/starter-repo/workflow/test_case_standard.md"):
                text = package.read(member).decode()
                assert "文本最大长度验收口径" in text
                assert "不强制出现长度提示" in text
                assert "金额精度、证件及手机号格式仍按各自规则严格校验" in text


def test_bundled_workflows_prepare_auxiliary_backends_and_roles():
    manifest = json.loads((ASSETS / "workflow-skill-versions.json").read_text())
    for filename, entry in zip(
        ("a-e2e-test-workflow.zip", "a-e2e-test-workflow-playwright.zip"), manifest
    ):
        _, _, digest, _ = prepare(filename, (ASSETS / filename).read_bytes())
        assert digest == entry["digest"]
        with ZipFile(ASSETS / filename) as package:
            skill = package.read("SKILL.md").decode()
            assert "辅助后台" in skill and "environmentId" in skill
            reference = package.read("references/test-data.md").decode()
            assert "## 多后台环境与临时角色账号" in reference
            for term in ("临时角色", "用户管理中心", "产品管理平台", "学管平台",
                         "不得根据前端源码猜端口", "404/5xx", "不得在超管可以创建"):
                assert term in reference
            execution = "references/playwright-execution.md" if "playwright" in filename else "references/computer-use-execution.md"
            assert "辅助后台" in package.read(execution).decode()
    assert "995e033ac7a9dbbecc82110189d6ebc0167423cc30d8850e926e7fa35f26318d" in PLAYWRIGHT_RELEASE_DIGESTS
