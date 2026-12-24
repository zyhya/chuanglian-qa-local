"""Current workflow packages owned by the platform, staged per execution."""

import hashlib
import io
import os
import re
import stat
import unicodedata
import zipfile
import zlib
from pathlib import Path

import yaml


BUILTIN = Path(__file__).with_name("assets") / "a-e2e-test-workflow.zip"
PLAYWRIGHT_BUNDLE = BUILTIN.with_name("a-e2e-test-workflow-playwright.zip")
# Only migrate unmodified platform distributions. Preserve independently edited uploads.
PLAYWRIGHT_RELEASE_DIGESTS = {
    "be2d8a59311b415556937855d0dcc20cec2b9bcd759086947a837b190960138f",
    "65dcabbb1361e2ec6f65e3765a756cdb7badc3ee027836096846da6606fef49a",
    "3cc7592554467ee1cffbeab77703ec1ad685a75b2a71566a727ea1badcb54d71",
    "ba9562c0f4ba1fc77239bd7fc7d91c0f571bd95a566ff65920092f9d4f3b0c86",
    "5f5ac222453a5aad01bd74ad5cbf77c3b73f82520e0a531128419c1a81779c7f",
    "d70310b559a2db7e618f233005bd48aad65d5e1c54e1c4a673bc90e7fb1d0be3",
    "feba1f109c69b3e06e3a7f6c382b0ba60dd85487f26571274d8b924d8e02e53f",
    # Bundled 2.1.1-playwright.10, safe to replace with the on-demand .11 package.
    "75561cbb486a8b582fc57ece77b741c56420dfcf53f31e5b971259cce0e61775",
    # Bundled 2.1.1-playwright.11, safe to replace with the text-length rule .12 package.
    "0758000d9114773d6251ebc1454c0bee9c59a45eb2eace6e9b054673440fa61b",
    # Bundled 2.1.1-playwright.12, safe to replace with the requirement-analysis .13 package.
    "87ec15c90b895ac4c896346c0cfc7702d736ed8f7e210baf85391f84cf20e18d",
    # Bundled 2.1.1-playwright.13, safe to replace with the auxiliary-backend .14 package.
    "995e033ac7a9dbbecc82110189d6ebc0167423cc30d8850e926e7fa35f26318d",
}
UPLOAD_LIMIT = 12 * 1024 * 1024
EXPANDED_LIMIT = 32 * 1024 * 1024
MAX_FILES = 1024
PUBLIC_COLUMNS = "id,name,version,digest,builtin,pageDriver"


def header(data):
    if len(data) > 512 * 1024:
        raise ValueError("SKILL.md 超过 512 KB")
    text = data.decode("utf-8-sig").replace("\r\n", "\n")
    match = re.match(r"\A---[ \t]*\n(.+?)\n---[ \t]*(?:\n|\Z)", text, re.S)
    if not match or not text[match.end():].strip():
        raise ValueError("SKILL.md 需要 YAML 信息和正文")
    if len(match[1]) > 16384:
        raise ValueError("SKILL.md 的 YAML 信息过长")
    try:
        meta = yaml.safe_load(match[1])
    except (yaml.YAMLError, RecursionError, ValueError) as exc:
        raise ValueError("SKILL.md 的 YAML 信息无效") from exc
    return meta


def manifest(data):
    meta = header(data)
    name = meta.get("name") if isinstance(meta, dict) else None
    if not isinstance(name, str) or not re.fullmatch(r"[\w-][\w .-]{0,78}[\w-]|[\w-]", name):
        raise ValueError("请在 SKILL.md 的 name 中填写 1 至 80 个字母、汉字、数字、空格或短横线")
    if not isinstance(meta.get("description"), str) or not meta["description"].strip():
        raise ValueError("请在 SKILL.md 中填写 description")
    details = meta.get("metadata")
    version = meta.get("version") or (details.get("version") if isinstance(details, dict) else "")
    return name, str(version)[:64] if isinstance(version, (str, float, int)) else ""


def package_files(content):
    files = {}
    seen = set()
    total = 0
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        members = archive.infolist()
        if len(members) > MAX_FILES:
            raise ValueError("Skill 包内文件过多")
        for info in members:
            path = info.filename.rstrip("/")
            parts = path.split("/")
            if (any(p in ("", ".", "..") or p.endswith((".", " ")) or len(p) > 220 for p in parts)
                    or len(path) > 1024 or any(ord(c) < 32 or c in '\\:<>"|?*' for c in path)):
                raise ValueError("Skill 包含不安全的文件路径")
            if any(p == "__MACOSX" or p == ".DS_Store" or p.startswith("._") for p in parts):
                continue
            mode = info.external_attr >> 16
            if stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR) or info.flag_bits & 1:
                raise ValueError("Skill 包不能含链接、特殊文件或加密条目")
            if info.is_dir():
                continue
            key = unicodedata.normalize("NFC", path).casefold()
            if key in seen:
                raise ValueError("Skill 包含重复路径")
            seen.add(key)
            total += info.file_size
            if total > EXPANDED_LIMIT:
                raise ValueError("Skill 解压后最多 32 MB")
            files[path] = (archive.read(info), bool(mode & 0o111))
    for path in seen:
        parts = path.split("/")
        if any("/".join(parts[:n]) in seen for n in range(1, len(parts))):
            raise ValueError("Skill 文件路径与目录冲突")
    if "SKILL.md" not in files:
        folders = {path.split("/")[0] for path in files}
        if len(folders) != 1 or next(iter(folders)) + "/SKILL.md" not in files:
            raise ValueError("ZIP 根目录或唯一的顶层文件夹中需要有 SKILL.md")
        files = {path.split("/", 1)[1]: item for path, item in files.items()}
    return files


def prepare(filename, content):
    if not content or len(content) > UPLOAD_LIMIT:
        raise ValueError("Skill 文件不能为空，最大 12 MB")
    suffix = Path(filename).suffix.lower()
    if suffix == ".md":
        files = {"SKILL.md": (content, False)}
    elif suffix == ".zip":
        try:
            files = package_files(content)
        except (zipfile.BadZipFile, NotImplementedError, OSError, EOFError, RuntimeError, zlib.error) as exc:
            raise ValueError("无法读取 Skill ZIP 文件") from exc
    else:
        raise ValueError("请选择含 SKILL.md 的 ZIP 或独立的 Markdown skill")
    try:
        name, version = manifest(files["SKILL.md"][0])
        workflow(files)
    except UnicodeDecodeError as exc:
        raise ValueError("SKILL.md 需要使用 UTF-8 编码") from exc
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for path, (data, executable) in sorted(files.items()):
            info = zipfile.ZipInfo(path)
            info.create_system = 3
            info.external_attr = (0o100700 if executable else 0o100600) << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    packed = output.getvalue()
    return name, version, hashlib.sha256(packed).hexdigest(), packed


def rebind(db, skill, old_id):
    if old_id != skill["id"]:
        db.execute("UPDATE agents SET skillId=? WHERE skillId=?", (skill["id"], old_id))
    db.execute("""UPDATE tickets SET payload=json_set(payload,
        '$.execution.skillId', ?, '$.execution.skillName', ?,
        '$.execution.skillVersion', ?, '$.execution.skillDigest', ?, '$.execution.pageDriver', ?)
        WHERE json_extract(payload, '$.execution.skillId')=?""",
        (skill["id"], skill["name"], skill["version"], skill["digest"], skill["pageDriver"], old_id))


def page_driver(content):
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        files = set(archive.namelist())
        header = archive.read("SKILL.md").decode("utf-8-sig").replace("\r\n", "\n").split("\n---", 1)[0]
    info = yaml.safe_load(header)
    metadata = info.get("metadata") or {}
    explicit = metadata.get("page_driver") if isinstance(metadata, dict) else None
    explicit = (info.get("browser") or {}).get("driver", explicit)
    if explicit is not None:
        if explicit not in ("playwright", "computer-use", "agent"):
            raise ValueError("Skill 的 metadata.page_driver 无效")
        return explicit
    # Both existing workflow packages ship a distinct execution specification.
    for driver in ("playwright", "computer-use"):
        if f"references/{driver}-execution.md" in files:
            return driver
    return "agent"


def save(db, package, *, skill_id=None):
    name, version, digest, content = package
    driver = page_driver(content)
    named = db.execute(f"SELECT {PUBLIC_COLUMNS} FROM workflow_skills WHERE name=?", (name,)).fetchone()
    current = named
    if skill_id is not None:
        current = db.execute(f"SELECT {PUBLIC_COLUMNS} FROM workflow_skills WHERE id=?", (skill_id,)).fetchone()
        if current is None:
            raise LookupError("找不到要更新的 Skill")
        if current["builtin"] and current["name"] != name:
            raise ValueError("平台内置 Skill 的 name 需沿用原名称")
        if named and named["id"] != skill_id:
            raise ValueError("已有同名 Skill，请在该 Skill 的列表行更新，或填写其他 name")
    if current is not None:
        if current["digest"] == digest:
            return dict(current)
        if current["pageDriver"] != driver and db.execute(
            """SELECT 1 FROM tickets t WHERE payload->>'$.execution.skillId'=? AND
                (t.status='running' OR EXISTS(SELECT 1 FROM case_runs r WHERE r.ticket_id=t.id AND r.status='running')) LIMIT 1""", (current["id"],)
        ).fetchone():
            raise ValueError("有任务正在使用此 Skill，结束后可更新页面执行方式")
        db.execute("UPDATE workflow_skills SET name=?,version=?,digest=?,content=?,pageDriver=? WHERE id=?",
                   (*package, driver, current["id"]))
        updated = dict(current) | dict(name=name, version=version, digest=digest, pageDriver=driver)
        rebind(db, updated, current["id"])
        return updated
    new_id = db.execute("UPDATE workflow_skill_state SET last_id=last_id+1 RETURNING last_id").fetchone()[0]
    db.execute("INSERT INTO workflow_skills(id,name,version,digest,content,pageDriver) VALUES(?,?,?,?,?,?)",
               (new_id, name, version, digest, content, driver))
    return dict(id=new_id, name=name, version=version, digest=digest, builtin=0, pageDriver=driver)


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS workflow_skills(
        id INTEGER PRIMARY KEY, name TEXT NOT NULL, version TEXT NOT NULL, digest TEXT NOT NULL UNIQUE,
        builtin INTEGER NOT NULL DEFAULT 0, content BLOB NOT NULL)""")
    if "pageDriver" not in {r[1] for r in db.execute("PRAGMA table_info(workflow_skills)")}:
        db.execute("ALTER TABLE workflow_skills ADD COLUMN pageDriver TEXT NOT NULL DEFAULT 'agent'")
        for row in db.execute("SELECT id,content FROM workflow_skills").fetchall():
            db.execute("UPDATE workflow_skills SET pageDriver=? WHERE id=?", (page_driver(row["content"]), row["id"]))
    db.execute("""CREATE TABLE IF NOT EXISTS workflow_skill_state(
        id INTEGER PRIMARY KEY CHECK(id=1), last_id INTEGER NOT NULL, source_digest TEXT NOT NULL)""")
    db.execute("""INSERT OR IGNORE INTO workflow_skill_state(id,last_id,source_digest)
        SELECT 1,coalesce(max(id),0),'' FROM workflow_skills""")
    previous_builtin = db.execute("SELECT digest FROM workflow_skills WHERE builtin=1").fetchone()
    current_by_name = {}
    for row in db.execute(f"SELECT {PUBLIC_COLUMNS} FROM workflow_skills ORDER BY id DESC").fetchall():
        current = current_by_name.setdefault(row["name"], row)
        if current["id"] != row["id"]:
            rebind(db, current, row["id"])
            db.execute("DELETE FROM workflow_skills WHERE id=?", (row["id"],))
            if row["builtin"]:
                db.execute("UPDATE workflow_skills SET builtin=1 WHERE id=?", (current["id"],))
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS workflow_skills_name ON workflow_skills(name)")
    content = BUILTIN.read_bytes()
    # An explicitly configured legacy installation can seed its own default on migration.
    configured = os.getenv("CHUANGLIAN_SKILL_PATH")
    if configured and Path(configured).is_file():
        entry = Path(configured).resolve()
        if entry.name != "SKILL.md":
            raise ValueError("CHUANGLIAN_SKILL_PATH 应指向工作流的 SKILL.md")
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            size = 0
            for base, dirs, names in os.walk(entry.parent):
                dirs[:] = [d for d in dirs if d not in {".git", ".venv", "__pycache__", "node_modules", ".pytest_cache"}]
                for name in sorted(names):
                    source = Path(base) / name
                    if source.is_symlink() or not source.is_file() or name == ".DS_Store" or name.endswith(".pyc"):
                        continue
                    size += source.stat().st_size
                    if size > EXPANDED_LIMIT or len(archive.filelist) >= MAX_FILES:
                        raise ValueError("配置的默认 Skill 超出平台包大小限制")
                    archive.write(source, source.relative_to(entry.parent))
        content = output.getvalue()
    package = prepare(BUILTIN.name, content)
    source_digest = db.execute("SELECT source_digest FROM workflow_skill_state").fetchone()[0]
    if not source_digest and previous_builtin:
        source_digest = previous_builtin["digest"]
    if package[2] != source_digest or not previous_builtin:
        row = save(db, package)
        db.execute("UPDATE workflow_skills SET builtin=(id=?) WHERE builtin=1 OR id=?", (row["id"], row["id"]))
    db.execute("UPDATE workflow_skill_state SET source_digest=? WHERE source_digest<>?", (package[2], package[2]))
    playwright = db.execute("SELECT digest FROM workflow_skills WHERE name=?",
                            ("a-e2e-test-workflow-playwright",)).fetchone()
    if playwright and playwright["digest"] in PLAYWRIGHT_RELEASE_DIGESTS:
        save(db, prepare(PLAYWRIGHT_BUNDLE.name, PLAYWRIGHT_BUNDLE.read_bytes()))


def listing(db):
    return [dict(row) for row in db.execute(
        f"SELECT {PUBLIC_COLUMNS} FROM workflow_skills ORDER BY builtin DESC,id DESC")]


def resolve(db, config):
    if config.get("skillId") is None:
        row = db.execute("SELECT * FROM workflow_skills WHERE builtin=1").fetchone()
    else:
        row = db.execute("SELECT * FROM workflow_skills WHERE id=?", (config["skillId"],)).fetchone()
    if not row or (config.get("skillDigest") and row["digest"] != config["skillDigest"]):
        raise ValueError("提测单绑定的 Skill 版本缺失")
    return row


def stage(row, root):
    if hashlib.sha256(row["content"]).hexdigest() != row["digest"]:
        raise ValueError("Skill 包校验失败")
    slug = row["name"] if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", row["name"]) else "workflow-" + row["digest"][:12]
    relative = Path(".agents", "skills", slug)
    directory = root / relative
    directory.mkdir(parents=True, exist_ok=False)
    for path, (data, executable) in package_files(row["content"]).items():
        target = directory / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as file:
            file.write(data)
        target.chmod(0o700 if executable else 0o600)
    return (relative / "SKILL.md").as_posix()


MODES = {
    "managed": "平台托管，严格按平台步骤执行，仅用技能补充领域规则。",
    "hybrid": "混合模式，平台控制阶段和验收，技能决定阶段内的业务步骤。",
    "skill": "技能自主安排本阶段内的操作顺序与实现方式，平台建议步骤可按需替换。",
}
STAGES = ("review", "independent", "data_prepare", "repair", "smoke", "regression")


def workflow(files, builtin=False):
    info = header(files["SKILL.md"][0])
    mode = info.get("run_mode", "hybrid")
    if not isinstance(mode, str) or mode not in MODES:
        raise ValueError("run_mode 请选择 managed、hybrid 或 skill")
    caps, paths, browser, output = [info.get(k, {}) for k in ("capabilities", "stage_skills", "browser", "output")]
    if not all(isinstance(v, dict) for v in (caps, paths, browser, output)):
        raise ValueError("capabilities、stage_skills、browser、output 需为 YAML 映射")
    if any(not isinstance(value, bool) for value in caps.values()):
        raise ValueError("capabilities 各项须为 true 或 false")
    if browser.get("driver", "agent") not in ("playwright", "computer-use", "agent") or browser.get("headless", True) is not True:
        raise ValueError("请检查 browser.driver，平台 Playwright 使用无头模式")
    for field, formats in (("testcase", ("json", "xlsx")), ("execution", ("json", "junit", "playwright")), ("report", ("html",))):
        if field in output and output[field] not in formats:
            raise ValueError(f"output.{field} 支持 {', '.join(formats)}")
    for stage_name, path in paths.items():
        if stage_name not in STAGES or not isinstance(path, str) or path not in files or not path.endswith("/SKILL.md"):
            raise ValueError(f"stage_skills.{stage_name} 请指定包内子目录中的 SKILL.md")
        manifest(files[path][0])
    reuse = caps.get("session_reuse", builtin)
    if caps.get("partial_repair") and not reuse:
        raise ValueError("partial_repair 需要启用 session_reuse")
    return dict(mode=mode, paths=paths, caps=caps, output=output, reuse=reuse,
                repair=reuse and caps.get("partial_repair", builtin))


def stage_instructions(profile, job, stage_name, instructions, reused):
    from .requirement_qa import ExecutionBlocked

    needs = {"review": ["requirement_analysis"], "independent": ["requirement_analysis"],
             "data_prepare": ["data_preparation"], "repair": ["partial_repair"]}
    execution = {"ui": ["ui_testing"], "api": ["api_testing"], "stress": ["api_testing"]}
    required = needs.get(stage_name, execution.get(job["kind"], ["ui_testing", "api_testing"]))
    if stage_name == "reply-review":
        stage_name = "review"
        required = needs["review"]
    elif stage_name == "review":
        required.append("testcase_generation")
    for capability in required:
        if profile["caps"].get(capability) is False:
            raise ExecutionBlocked(f"当前 Skill 声明不支持 {capability}，请更换技能或调整任务范围。")
    mode = profile["mode"]
    entry = profile["paths"].get(stage_name)
    if entry:
        path = (Path(job["skillPath"]).parent / entry).as_posix()
        instructions = instructions.replace(job["skillPath"], path).replace("$" + job["execution"]["skillName"], "")
        if not reused or stage_name == "repair":
            instructions = f"本阶段只读取技能入口 {path} 及相关资源。\n" + instructions
    if mode == "managed":
        instructions = instructions.replace("$" + job["execution"]["skillName"], "")
    if not reused:
        instructions = MODES[mode] + "平台范围、审批、证据、冻结清单与验收要求始终有效。\n" + instructions
    if stage_name == "review" and profile["output"].get("testcase") == "xlsx":
        instructions += "\n新增设计可交付到项目 artifacts/test_cases.xlsx 的首个工作表，首行使用平台原生中文字段。已有 JSON 时须同步更新 JSON，以 JSON 为准。"
    if stage_name in ("smoke", "regression") and profile["output"].get("execution") in ("junit", "playwright"):
        instructions += "\n把 JUnit 交付为批次目录 junit.xml。Playwright 使用 pytest-playwright，逐条保留 pytest_nodeid、实测结论和相对证据路径，供平台交叉核验。"
    return instructions


def import_design(root, project):
    import json
    from openpyxl import load_workbook
    from .casefiles import check_rows, local_file
    from .requirement_qa import ExecutionBlocked

    base = root / "projects" / project
    target = base / "cases" / "test_cases.json"
    source = local_file(root, base / "artifacts" / "test_cases.xlsx")
    if not source or target.exists():
        return
    if not target.resolve().is_relative_to(root.resolve()):
        raise ExecutionBlocked("用例输出路径无效")
    try:
        with zipfile.ZipFile(source) as archive:
            if sum(info.file_size for info in archive.infolist()) > EXPANDED_LIMIT:
                raise ValueError("Excel 内容过大")
        book = load_workbook(source, read_only=True, data_only=True)
        try:
            sheet = book.worksheets[0]
            if (sheet.max_column or 0) > 128 or (sheet.max_row or 0) > 50000:
                raise ValueError("Excel 范围过大")
            rows = sheet.iter_rows(values_only=True)
            columns = [str(v or "").strip() for v in next(rows)]
            if "用例编号" not in columns or len(columns) != len(set(columns)):
                raise ValueError("Excel 表头无效")
            cases = []
            for row in rows:
                if not any(row):
                    continue
                case = {key: value for key, value in zip(columns, row) if key and value is not None}
                for field in ("操作步骤", "预期结果"):
                    if isinstance(case.get(field), str):
                        case[field] = case[field].splitlines()
                cases.append(case)
            check_rows(cases, "用例编号", "用例标题")
            content = json.dumps(dict(project_id=project, cases=cases), ensure_ascii=False, default=str)
        finally:
            book.close()
    except Exception as exc:
        raise ExecutionBlocked("无法转换测试用例，请检查首个工作表的用例编号及中文表头。") from exc
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8") as stream:
        stream.write(content)
