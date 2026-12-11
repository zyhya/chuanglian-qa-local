"""Job-local entry point for a reviewed smoke run with additional suite members."""

import json
from pathlib import Path
import runpy
import sys


def extend_smoke(select, required):
    def selected(scenarios, scope=""):
        smoke = {case.case_id for case in select(scenarios)}
        available = {case.case_id for case in scenarios}
        if not required <= available:
            raise ValueError("所选套件版本不在本轮已评审设计中")
        cases = [case for case in scenarios if case.case_id in smoke | required]
        if any("手动执行" in case.notes for case in cases):
            raise ValueError("申请的自动化执行范围含手动用例")
        if scope:
            keys = {k.strip() for k in scope.replace("，", ",").split(",")}
            if keys - {k for case in cases for k in (case.case_id, case.module)}:
                raise ValueError("执行范围超出确认的冒烟及套件清单")
            cases = [
                case for case in cases if case.case_id in keys or case.module in keys
            ]
        return cases

    return selected


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    sys.path.insert(0, str(root))
    from framework import cases

    required = set(
        json.loads((root / "qa-suite-scope.json").read_text(encoding="utf-8"))
    )
    cases.select_smoke_cases = extend_smoke(cases.select_smoke_cases, required)
    runpy.run_path(str(root / "ai_testflow.py"), run_name="__main__")
