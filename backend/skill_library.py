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
UPLOAD_LIMIT = 12 * 1024 * 1024
EXPANDED_LIMIT = 32 * 1024 * 1024
MAX_FILES = 1024
PUBLIC_COLUMNS = "id,name,version,digest,builtin,pageDriver"


def manifest(data):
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
    metadata = yaml.safe_load(header).get("metadata") or {}
    explicit = metadata.get("page_driver") if isinstance(metadata, dict) else None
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
