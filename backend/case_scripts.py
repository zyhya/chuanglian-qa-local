"""Run a reviewed pytest asset pinned to a product case revision and test environment."""

import asyncio
import hashlib
import os
import re
import shutil
import sys
import tempfile
from contextlib import suppress
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree

from defusedxml import ElementTree as SafeXML
from defusedxml.common import DefusedXmlException

from . import app_server, casefiles, execution_resume, quality, stage_config, test_data


SCRIPT_PATH = re.compile(r"(?:[A-Za-z0-9_-]+/)*test_[A-Za-z0-9_]+\.py")
TEST_NAME = re.compile(r"(?:Test[A-Za-z0-9_]*::)?test_[A-Za-z0-9_]+")


def setup(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS qa_case_scripts(
            revision INTEGER PRIMARY KEY REFERENCES qa_revisions(id) ON DELETE CASCADE,
            environment INTEGER NOT NULL REFERENCES environments(id) ON DELETE CASCADE,
            target TEXT NOT NULL, path TEXT NOT NULL, node TEXT NOT NULL, digest TEXT NOT NULL,
            actor TEXT NOT NULL, updated INTEGER NOT NULL
        )
    """)


def environment_key(env):
    return quality.digest([env["id"], env["entry"], env["terminal"]])


def script_bytes(path):
    configured = os.getenv("CHUANGLIAN_APPROVED_SCRIPT_DIR", "").strip()
    if not configured:
        raise ValueError("请在执行机配置已审核脚本目录")
    if not Path(configured).is_absolute():
        raise ValueError("已审核脚本目录须使用绝对路径")
    if not SCRIPT_PATH.fullmatch(path):
        raise ValueError("请输入已审核目录中的相对 pytest 文件路径")
    root = Path(configured).resolve()
    file = root.joinpath(*PurePosixPath(path).parts)
    try:
        if file.resolve(strict=True) != file or not file.is_file() or file.stat().st_size > 1024 * 1024:
            raise ValueError("脚本必须是目录内不超过 1 MB 的普通文件")
        with file.open("rb") as source:
            content = source.read(1024 * 1024 + 1)
        if len(content) > 1024 * 1024:
            raise ValueError("脚本必须是目录内不超过 1 MB 的普通文件")
        return content
    except OSError as exc:
        raise ValueError("无法读取执行机上的已审核脚本") from exc


def binding(db, product, revision):
    if not quality.read_revisions(db, product, [revision]):
        raise KeyError(revision)
    record = db.execute("SELECT * FROM qa_case_scripts WHERE revision=?", (revision,)).fetchone()
    return dict(record) if record else None


def save(db, product, revision, body, actor):
    rows = quality.read_revisions(db, product, [revision])
    if not rows:
        raise KeyError(revision)
    if not body.enabled:
        db.execute("DELETE FROM qa_case_scripts WHERE revision=?", (revision,))
        return None
    if not rows[0]["approved"]:
        raise ValueError("用例修订通过评审后才能绑定脚本")
    if not TEST_NAME.fullmatch(body.node):
        raise ValueError("请填写一个 pytest 测试函数或测试类及方法")
    env = db.execute("SELECT * FROM environments WHERE id=? AND productId=? AND enabled",
                     (body.environmentId, product)).fetchone()
    if not env:
        raise ValueError("请选择当前产品中已启用的测试环境")
    digest = hashlib.sha256(script_bytes(body.path)).hexdigest()
    db.execute("""
        INSERT INTO qa_case_scripts(revision,environment,target,path,node,digest,actor,updated)
        VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(revision) DO UPDATE SET environment=excluded.environment,target=excluded.target,
          path=excluded.path,node=excluded.node,digest=excluded.digest,actor=excluded.actor,updated=excluded.updated
    """, (revision, env["id"], environment_key(env), body.path, body.node, digest, actor, quality.stamp()))
    return binding(db, product, revision)


def select(db, job, definitions):
    """Resolve an explicit suite revision or a unique unchanged product case."""
    environments = job.get("testEnvironments", [])
    if not definitions or not job.get("productId") or len(environments) != 1 or job.get("kind") not in ("api", "ui"):
        return {}
    env = environments[0]
    if job["kind"] == "ui" and env["terminal"] in ("miniapp", "native", "api"):
        return {}
    records = db.execute("""
        SELECT s.revision,s.path,s.node,s.digest,r.signature,l.code
        FROM qa_case_scripts s JOIN qa_revisions r ON r.id=s.revision JOIN qa_library l ON l.id=r.item
        WHERE l.product=? AND s.environment=? AND s.target=? AND NOT EXISTS (
            SELECT 1 FROM qa_review_needed n WHERE n.revision=r.id
        )
    """, (job["productId"], env["id"], environment_key(env))).fetchall()
    pins = {row["definition"]["用例编号"]: row["revision"] for row in job.get("suiteInputs", [])}
    selected = {}
    for definition in definitions:
        code, digest = definition["用例编号"], quality.signature(definition)
        pin = pins.get(code)
        choices = [row for row in records if row["signature"] == digest
                   and (row["revision"] == pin if pin else row["code"] == code)]
        if len(choices) == 1:
            row = choices[0]
            selected[code] = {key: row[key] for key in ("revision", "path", "node", "digest")}
    return selected


def apply_manifest(plan, bindings, kind):
    for row in plan["cases"]:
        if script := bindings.get(row["case_id"]):
            row.update(executor="playwright" if kind == "ui" else "pytest", approved_script=script)


def mark_started(batch, plan, code):
    previous = test_data.read_json(batch, "case_progress.json") or {}
    started = previous.get("started", [])
    test_data.write_json(batch / "case_progress.json", {
        "project_id": plan["project_id"], "run_id": plan["run_id"],
        "started": list(dict.fromkeys([*started, code])),
    })


def write_junit(batch, result):
    path = batch / "junit.xml"
    if path.is_symlink():
        raise ValueError("JUnit 路径无效")
    if path.exists():
        if path.stat().st_size > 32 * 1024 * 1024:
            raise ValueError("现有 JUnit 超出大小限制")
        cases = list(SafeXML.parse(path).iter("testcase"))
    else:
        cases = []
    key = result.get("classname"), result.get("name")
    cases = [row for row in cases if (row.get("classname"), row.get("name")) != key] + [result]
    envelope = ElementTree.Element("testsuites")
    suite = ElementTree.SubElement(envelope, "testsuite", name="pytest", tests=str(len(cases)))
    for field, tag in (("errors", "error"), ("failures", "failure"), ("skipped", "skipped")):
        suite.set(field, str(sum(row.find(tag) is not None for row in cases)))
    suite.extend(cases)
    with tempfile.NamedTemporaryFile(dir=batch, delete=False) as file:
        pending = Path(file.name)
        try:
            ElementTree.ElementTree(envelope).write(file, encoding="utf-8", xml_declaration=True)
            file.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


async def run_case(root, batch, job, plan, row, definition, prepared, redact):
    code, binding = row["case_id"], row["approved_script"]
    result = {"case_id": code, "status": "阻塞", "execution_source": "approved-script"}
    try:
        asset = script_bytes(binding["path"])
        if hashlib.sha256(asset).hexdigest() != binding["digest"]:
            raise ValueError("已审核脚本内容已变化，请重新审核绑定")
    except ValueError as exc:
        return result | {"reason": str(exc)}
    ui = row["executor"] == "playwright"
    name = "test_approved_" + hashlib.sha256(code.encode()).hexdigest()[:24]
    relative = Path("tests/ui" if ui else "tests/api") / (name + ".py")
    with tempfile.TemporaryDirectory(prefix=".approved-script-", dir=root) as temporary:
        isolated = Path(temporary)
        script = isolated / relative
        script.parent.mkdir(parents=True)
        script.write_bytes(asset)
        (isolated / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        (isolated / "conftest.py").write_text(
            "import pytest\n\n"
            "def pytest_collection_finish(session):\n"
            "    if len(session.items) != 1:\n"
            "        pytest.exit('The approved script must collect one test', returncode=4)\n",
            encoding="utf-8",
        )
        shutil.copyfile(Path(__file__).with_name("qa_runtime.py"), isolated / "qa_runtime.py")
        access = root / ".qa-access.json"
        if access.is_file() and not access.is_symlink():
            descriptor = isolated / access.name
            shutil.copyfile(access, descriptor)
            descriptor.chmod(0o600)
        input_path = isolated / "qa-case.json"
        test_data.write_json(input_path, {
            "case_id": code, "target": job["testEnvironments"][0]["entry"],
            "environment_id": job["testEnvironments"][0]["id"], "version": job.get("version"),
            "run_id": plan["run_id"], "bindings": prepared,
        })
        env = {key: os.environ[key] for key in (
            "PATH", "SystemRoot", "WINDIR", "LANG", "LC_ALL", "PLAYWRIGHT_BROWSERS_PATH",
        ) if key in os.environ}
        env.update(PYTHONPATH=str(isolated), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", QA_CASE_INPUT=str(input_path))
        junit = isolated / "junit.xml"
        node = relative.as_posix() + "::" + binding["node"]
        browser = ["-p", "pytest_playwright.pytest_playwright", "--browser", "chromium"] if ui else []
        timeout = stage_config._integer("CHUANGLIAN_APPROVED_SCRIPT_TIMEOUT_SECONDS", 300)
        mark_started(batch, plan, code)
        spawn = asyncio.create_task(asyncio.create_subprocess_exec(
            sys.executable, "-m", "pytest", "-c", "pytest.ini", "--confcutdir", str(isolated),
            *browser, "--junitxml", str(junit), node,
            cwd=isolated, env=env, start_new_session=True,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        ))
        try:
            process = await asyncio.shield(spawn)
        except asyncio.CancelledError:
            with suppress(OSError):
                await app_server.terminate(await spawn)
            raise
        except OSError:
            return result | {"reason": "无法启动已审核脚本，请核对执行机的 Python 环境"}
        try:
            await asyncio.wait_for(process.wait(), timeout or None)
        except TimeoutError:
            return result | {"reason": "已审核脚本超时，重试前请核对业务操作是否生效"}
        finally:
            await app_server.terminate(process)
        try:
            if junit.is_symlink() or junit.stat().st_size > 32 * 1024 * 1024:
                raise ValueError
            item, = SafeXML.parse(junit).iter("testcase")
        except (OSError, ValueError, ElementTree.ParseError, DefusedXmlException):
            return result | {"reason": "脚本未返回唯一有效的 pytest 结果，请核对测试节点及运行依赖"}
        failure = item.find("failure")
        function = binding["node"].rsplit("::", 1)[-1]
        classname = ".".join([relative.with_suffix("").as_posix().replace("/", "."), *binding["node"].split("::")[:-1]])
        valid_names = {function, function + "[chromium]"} if ui else {function}
        if (item.get("name") not in valid_names or item.get("classname") != classname
                or item.find("skipped") is not None or item.find("error") is not None
                or process.returncode != int(failure is not None)):
            return result | {"reason": "脚本未完成所绑定的测试节点，请核对跳过、初始化及运行环境"}
        actual = "已审核脚本断言通过" if failure is None else redact.text(failure.get("message") or "已审核脚本断言失败")
        verdict = "已通过" if failure is None else "未通过"
        proof_name = "approved-" + name.removeprefix("test_approved_") + ".json"
        test_data.write_json(batch / proof_name, {
            "project_id": plan["project_id"], "run_id": plan["run_id"], "case_id": code,
            "script": binding["path"], "sha256": binding["digest"], "case_revision": binding["revision"],
            "node": node, "status": verdict, "actual_result": actual[:2000],
        })
        sanitized = ElementTree.Element("testcase", classname=classname, name=item.get("name"))
        if failure is not None:
            ElementTree.SubElement(sanitized, "failure", message=actual[:2000])
        write_junit(batch, sanitized)
        return result | {
            "status": verdict, "actual_result": actual[:2000],
            "expected_result": redact.text(str(definition.get("预期结果") or "已审核脚本断言通过")),
            "pytest_nodeid": node, "evidence": [proof_name],
        }


async def execute(root, batch, job, plan, todo, kept, prepared, uncertain, check, redact):
    scripted = {row["case_id"]: row for row in plan["cases"] if "approved_script" in row}
    for definition in todo:
        code = definition["用例编号"]
        check()
        if code in uncertain:
            outcome = {"case_id": code, "status": "阻塞", "execution_source": "approved-script",
                       "reason": "上次执行中断，请核对原业务操作后再发起新批次"}
        else:
            outcome = await run_case(root, batch, job, plan, scripted[code], definition, prepared.get(code, []), redact)
        kept.append(outcome)
        execution_resume.write_results(batch, plan["project_id"], plan["run_id"], kept, {})
        check()
