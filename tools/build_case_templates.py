"""Rebuild the import templates after updating the bundled workflow Skill.

Set CODEX_NODE_MODULES to the directory containing @oai/artifact-tool, then run
python -m tools.build_case_templates from the repository root.
"""

import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from backend.case_imports import MAX_ROWS
from backend.skill_library import BUILTIN


def build():
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        exporter = root / "export_cases.mjs"
        with ZipFile(BUILTIN) as skill:
            exporter.write_bytes(skill.read("assets/starter-repo/scripts/export_cases.mjs"))
        (root / "cases").mkdir()
        for kind in ("ui", "api"):
            # The Skill infers the layout from the cases present in this worksheet.
            row = {"case_type": kind}
            if kind == "api":
                row.update({"请求数据": [], "响应数据": []})
            (root / "cases" / "test_cases.json").write_text(
                json.dumps({"cases": [row]}, ensure_ascii=False), encoding="utf-8"
            )
            output = root / f"case-template-{kind}.xlsx"
            subprocess.run(["node", exporter, root, output], check=True)
            wb = load_workbook(output)
            ws = wb["测试用例"]
            for cell in ws[2]:
                cell.value = None
            ws.freeze_panes = "A2"
            for dropdown in ws.data_validations.dataValidation:
                column = get_column_letter(next(iter(dropdown.ranges)).min_col)
                dropdown.sqref = f"{column}2:{column}{MAX_ROWS + 1}"
            wb.save(BUILTIN.with_name(output.name))
            wb.close()


if __name__ == "__main__":
    build()
