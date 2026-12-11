"""Read-only team and personal ticket conversations."""

import asyncio
import json
import re
import time

from . import acceptance, defects as issue_records, execution_reports, quality, requirement_qa, roles, submitters, workspace_read
from .chat_codex import ChatUnavailable


class ChatConflict(Exception):
    pass


def setup(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS ticket_chat_turns (
            id INTEGER PRIMARY KEY,
            ticket_id INTEGER NOT NULL REFERENCES tickets(id),
            actor TEXT NOT NULL, author TEXT NOT NULL, request_key TEXT NOT NULL,
            question TEXT NOT NULL, created INTEGER NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('queued','running','answered','failed')),
            answer TEXT NOT NULL DEFAULT '', sources TEXT NOT NULL DEFAULT '[]',
            error TEXT NOT NULL DEFAULT '',
            audience TEXT NOT NULL DEFAULT 'team',
            UNIQUE(ticket_id,actor,request_key)
        );
    """)
    if "audience" not in {column[1] for column in db.execute("PRAGMA table_info(ticket_chat_turns)")}:
        db.execute("ALTER TABLE ticket_chat_turns ADD COLUMN audience TEXT NOT NULL DEFAULT 'team'")
    db.executescript("""
        CREATE INDEX IF NOT EXISTS ticket_chat_audience_history ON ticket_chat_turns(ticket_id,audience,id);
        CREATE UNIQUE INDEX IF NOT EXISTS ticket_chat_active_by_audience ON ticket_chat_turns(ticket_id,audience)
            WHERE status IN ('queued','running');
        CREATE TABLE IF NOT EXISTS ticket_chat_images (
            id INTEGER PRIMARY KEY,
            turn_id INTEGER NOT NULL REFERENCES ticket_chat_turns(id) ON DELETE CASCADE,
            name TEXT NOT NULL, media_type TEXT NOT NULL, digest TEXT NOT NULL, data BLOB NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ticket_chat_images_turn ON ticket_chat_images(turn_id,id);
        DROP INDEX IF EXISTS ticket_chat_active;
        DROP INDEX IF EXISTS ticket_chat_history;
    """)


def scrub(text):
    if not isinstance(text, str):
        return ""
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    text = re.sub(r"(?i)\b(?:https?|mysql|mongodb(?:\+srv)?)://[^\s<>\"'，。；、]+", "[链接已隐藏]", text)
    text = re.sub(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]+", "[凭据已隐藏]", text)
    text = re.sub(r"(?i)[\"']?(?:authorization|set-cookie|cookie|password|passwd|secret|api[-_ ]?key|access[-_ ]?token|token|密码|口令|密钥|令牌)[\"']?\s*[:：=][^\r\n，。；]*", "[凭据已隐藏]", text)
    return re.sub(r"\b(?:sk-[A-Za-z0-9_-]{12,}|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)\b", "[凭据已隐藏]", text)


def excerpt(record, fields, limit=500):
    return {field: scrub(record[field])[:limit] for field in fields if isinstance(record.get(field), str) and record[field]}


def check_access(db, ticket_id, user, *, personal=False):
    menu = "my-tickets" if personal else "tickets"
    if (personal and user["role"] != "submitter") or menu not in roles.current_permissions(db, user):
        raise PermissionError(f"账号的角色未获{roles.MENUS[menu]}权限")
    if not 0 < ticket_id < 2**63:
        raise KeyError(ticket_id)
    if personal:
        if not submitters.owns(db, user["id"], ticket_id):
            raise KeyError(ticket_id)
        return f"personal:{user['id']}"
    if not db.execute("SELECT 1 FROM tickets WHERE id=?", (ticket_id,)).fetchone():
        raise KeyError(ticket_id)
    return "team"


def verify_access(store, ticket_id, user, *, personal=False):
    with quality.transaction(store) as db:
        check_access(db, ticket_id, user, personal=personal)


def public(row, images=()):
    return {key: row[key] for key in ("id", "author", "question", "created", "status", "answer", "error")} | {
        "sources": json.loads(row["sources"]),
        "images": [{"id": image["id"], "name": image["name"]} for image in images],
    }


def history(store, ticket_id, user, before=None, *, personal=False):
    with quality.transaction(store) as db:
        audience = check_access(db, ticket_id, user, personal=personal)
        rows = db.execute("""
            SELECT * FROM ticket_chat_turns WHERE ticket_id=? AND audience=? AND (? IS NULL OR id<?)
            ORDER BY id DESC LIMIT 31
        """, (ticket_id, audience, before, before)).fetchall()
        images = {row["id"]: [] for row in rows[:30]}
        if images:
            placeholders = ",".join("?" for _ in images)
            for image in db.execute(
                f"SELECT id,turn_id,name FROM ticket_chat_images WHERE turn_id IN ({placeholders}) ORDER BY id",
                tuple(images),
            ):
                images[image["turn_id"]].append(image)
    return {"turns": [public(row, images[row["id"]]) for row in reversed(rows[:30])],
            "before": rows[29]["id"] if len(rows) > 30 else None}


def image_data(store, ticket_id, image_id, user, *, personal=False):
    with quality.transaction(store) as db:
        audience = check_access(db, ticket_id, user, personal=personal)
        if not 0 < image_id < 2**63:
            raise KeyError(image_id)
        image = db.execute("""
            SELECT i.data,i.media_type FROM ticket_chat_images i
            JOIN ticket_chat_turns t ON t.id=i.turn_id
            WHERE i.id=? AND t.ticket_id=? AND t.audience=?
        """, (image_id, ticket_id, audience)).fetchone()
        if image is None:
            raise KeyError(image_id)
        return image["data"], image["media_type"]


def enqueue(store, ticket_id, user, request_key, question, unavailable, *, images=(), personal=False):
    question = scrub(question).strip()
    if not question and not images:
        raise ValueError("请输入消息或添加图片")
    attachments = [(image.name, image.media_type, image.digest, image.data) for image in images]
    with quality.transaction(store, True) as db:
        audience = check_access(db, ticket_id, user, personal=personal)
        actor = "admin" if user["role"] == "superadmin" else f"account:{user['id']}"
        if personal:
            actor = audience
        author = "管理员" if actor == "admin" else user.get("displayName") or user["username"]
        previous = db.execute("SELECT * FROM ticket_chat_turns WHERE ticket_id=? AND actor=? AND request_key=?",
                              (ticket_id, actor, request_key)).fetchone()
        if previous:
            saved = db.execute("SELECT id,name,digest FROM ticket_chat_images WHERE turn_id=? ORDER BY id",
                               (previous["id"],)).fetchall()
            if previous["question"] != question or [(i["name"], i["digest"]) for i in saved] != [
                (name, digest) for name, _, digest, _ in attachments
            ]:
                raise ChatConflict("此发送请求已用于另一条消息。")
            return public(previous, saved)
        if unavailable:
            raise ChatUnavailable(unavailable)
        if db.execute("SELECT 1 FROM ticket_chat_turns WHERE ticket_id=? AND audience=? AND status IN ('queued','running')",
                      (ticket_id, audience)).fetchone():
            raise ChatConflict("这段对话已有问题正在处理，请等回复后再发送。")
        row = db.execute("""
            INSERT INTO ticket_chat_turns(ticket_id,actor,author,request_key,question,created,status,audience)
            VALUES(?,?,?,?,?,?,'queued',?) RETURNING *
        """, (ticket_id, actor, author, request_key, question, time.time_ns() // 1_000_000, audience)).fetchone()
        saved = [db.execute("""
            INSERT INTO ticket_chat_images(turn_id,name,media_type,digest,data) VALUES(?,?,?,?,?) RETURNING id,name
        """, (row["id"], *image)).fetchone() for image in attachments]
        return public(row, saved)


def current_block_reason(result):
    note = result.get("note", "")
    if not isinstance(note, str):
        return ""
    if match := re.search(r"用例 ([\w.-]{1,80}) 与本单测试类型不一致，请分开提测", note):
        return f"执行前的测试类型校验未通过：用例 {match[1]} 与本单登记的测试类型不一致。"
    if "执行前检查未完成、已过期或环境已变更" in note:
        return "执行前检查未完成、已过期或环境已变更。"
    if any(text in note for text in ("评审依据或用例定义已经变化", "需求答疑已更新")):
        return "当前评审依据已变更，请核对最新需求答疑和用例评审。"
    return ""


def is_current_block_question(question):
    return bool(re.fullmatch(
        r"(?:请问[，, ]*)?(?:QA-\d+[：:，, ]*)?(?:本单|这张提测单|这张单|这条提测单)?(?:现在|目前|当前)?(?:的)?"
        r"(?:执行状态)?(?:为什么|为何|怎么)(?:会|是)?(?:显示)?(?:[「“])?(?:已阻塞|阻塞)(?:[」”])?(?:状态)?[？?。 ]*",
        question.strip(), re.IGNORECASE,
    ))


def build_prompt(store, turn):
    ident = turn["ticket_id"]
    sources = {}
    context = {}

    def add(section, label, data):
        context[section] = data
        sources[section] = {"section": section, "label": label}

    with quality.transaction(store) as db:
        if turn["actor"] != "admin":
            user = {"role": "submitter", "id": int(turn["actor"].split(":", 1)[1])}
            try:
                check_access(db, ident, user, personal=turn["audience"] != "team")
            except (PermissionError, KeyError):
                raise ChatUnavailable("发送人的提测权限或提测单归属已变更。") from None
        row = db.execute(f"""
            SELECT payload, result, {workspace_read.CURRENT_STATUS} status, {workspace_read.RESULT_SUITE} AS resultSuite,
                   {workspace_read.PROJECT_NAME} project, updated
            FROM tickets WHERE id=?
        """, (ident,)).fetchone()
        ticket = json.loads(row["payload"])
        result = json.loads(row["result"] or "{}")
        current = {"id": ident, "status": row["status"], "suite": ticket.get("suite"), "resultSuite": row["resultSuite"],
                   "requirementQa": requirement_qa.list_states(db, [ident]).get(ident)}
        acceptance.list_summaries(db, [current])
        details = {
            **excerpt(ticket, ("title", "product", "version", "scope", "regressionScope"), 1500),
            "项目": scrub(row["project"]),
            "提测单": f"QA-{ident:04d}", "当前执行状态": row["status"], "更新时间": row["updated"],
            "计划测试范围": ticket.get("suite"), "登记测试类型": ticket.get("kind"),
            "当前验收状态": {"pending": "待验收", "repair": "待修复", "review": "待人工验收", "passed": "验收通过",
                         "manual": "人工验收通过", "retested": "复测通过"}[current["acceptance"]["state"]],
            "人工放行用例数": current["acceptance"]["waived"],
        }
        if row["status"] == "blocked":
            details["当前阻塞原因"] = current_block_reason(result) or "当前可引用资料未提供明确的本轮阻塞原因。"
        add("details", "提测信息", details)
        review = db.execute("SELECT id,document FROM requirement_reviews WHERE ticket_id=? ORDER BY id DESC LIMIT 1", (ident,)).fetchone()
        if review:
            questions = json.loads(review["document"]).get("questions", [])
            ordered = sorted(questions, key=lambda q: (str(q.get("id", "")).casefold() not in turn["question"].casefold(), q.get("status") == "answered"))
            add("questions", "需求答疑", {"总数": len(questions), "当前清单": [
                excerpt(q, ("id", "title", "ask", "status", "decision"), 360) for q in ordered[:10]
            ]})
        cases = db.execute("""
            SELECT code,definition,outcome FROM ticket_cases WHERE ticket_id=? ORDER BY
            instr(lower(?),lower(code)) > 0 DESC,
            CASE json_extract(outcome,'$.status') WHEN '未通过' THEN 0 WHEN '阻塞' THEN 1 ELSE 2 END,
            rowid LIMIT 12
        """, (ident, turn["question"])).fetchall()
        if cases:
            add("cases", "测试用例", [{"编号": scrub(case["code"])[:60],
                                      **excerpt(json.loads(case["definition"]), ("用例标题", "预期结果"), 300),
                                      **excerpt(json.loads(case["outcome"] or "{}"), ("status", "actual_result", "reason"), 300)}
                                     for case in cases])
        issues = db.execute("SELECT * FROM qa_issues WHERE ticket=? ORDER BY id DESC LIMIT 8", (ident,)).fetchall()
        if issues:
            add("defects", "缺陷报告", [{
                "编号": scrub(issue_records.number(issue))[:80], "状态": issue_records.STATES[issue["state"]],
                "处理人": scrub(issue["handler"])[:80], "修复说明": scrub(issue["resolution"])[:260],
                **excerpt(json.loads(issue["record"]), ("title", "actual", "expected"), 260)
            } for issue in issues])
        batches = execution_reports.index(store, db, ident)
        if batches:
            batch = batches[0]
            current_report = row["status"] not in ("queued", "running") and bool(result.get("runId")) and result["runId"] == batch.run_id
            report = {"批次": batch.ref, "报告名称": scrub(batch.label), "结论": batch.status, "结果计数": batch.counts,
                      "完成时间": batch.finished, "与本轮状态关系": "本轮执行报告" if current_report else "已有报告，仅供历史结果参考"}
            if batch.counts and (batch.counts.get("failed") or batch.counts.get("blocked")):
                try:
                    compared = quality.report(store, db, ident, batch.ref)["cases"]
                    report["未通过或阻塞明细"] = [
                        {"编号": scrub(case["code"])[:60],
                         "有留存证据引用": bool(case["outcome"].get("evidence")),
                         **excerpt(case["outcome"], ("status", "actual_result", "reason"), 350)}
                        for case in compared if case["outcome"].get("status") in ("未通过", "阻塞")
                    ][:8]
                except (KeyError, ValueError, OSError, TypeError):
                    report["明细"] = "本批的逐条结果未能读取"
            add("report", "执行报告 · " + scrub(batch.label), report)
            sources["report"]["reportRef"] = batch.ref
        previous = db.execute("""
            SELECT question,answer FROM ticket_chat_turns
            WHERE ticket_id=? AND audience=? AND id<? AND status='answered' ORDER BY id DESC LIMIT 6
        """, (ident, turn["audience"], turn["id"])).fetchall()
        images = [(row["media_type"], row["data"]) for row in db.execute(
            "SELECT media_type,data FROM ticket_chat_images WHERE turn_id=? ORDER BY id", (turn["id"],),
        )]

    data = {"本单资料": context, "可引用来源": list(sources.values()),
            "近期对话": [excerpt(dict(item), ("question", "answer"), 800) for item in reversed(previous)],
            "当前提问": turn["question"] or "请说明本条消息中的图片内容，并结合本单资料指出需要核对的测试点。"}
    if images:
        data["当前消息图片数量"] = len(images)
    direct = None
    if not images and row["status"] == "blocked" and is_current_block_question(turn["question"]):
        direct = {"answer": f"{details['提测单']} 当前显示「已阻塞」。{details['当前阻塞原因']}", "sources": ["details"]}
    return json.dumps(data, ensure_ascii=False), sources, images, direct


class TicketChat:
    def __init__(self, store, codex):
        self.store = store
        self.codex = codex
        self.wake = asyncio.Event()

    def recover(self):
        with quality.transaction(self.store, True) as db:
            db.execute("UPDATE ticket_chat_turns SET status='failed',error=? WHERE status IN ('queued','running')",
                       ("服务已重启，请重试原问题。",))

    def claim(self):
        with quality.transaction(self.store, True) as db:
            return db.execute("""
                UPDATE ticket_chat_turns SET status='running'
                WHERE id=(SELECT min(id) FROM ticket_chat_turns WHERE status='queued') RETURNING *
            """).fetchone()

    def finish(self, ident, *, answer="", sources=(), error=""):
        with quality.transaction(self.store, True) as db:
            db.execute("UPDATE ticket_chat_turns SET status=?,answer=?,sources=?,error=? WHERE id=? AND status='running'",
                       ("failed" if error else "answered", answer, json.dumps(sources, ensure_ascii=False), error, ident))

    async def run_next(self):
        turn = await asyncio.to_thread(self.claim)
        if turn is None:
            return False
        try:
            prompt, sources, images, direct = await asyncio.to_thread(build_prompt, self.store, turn)
            reply = direct if direct is not None else await self.codex.answer(prompt, images=images)
            answer = scrub(reply["answer"]).strip()[:8000]
            if not answer or not isinstance(reply["sources"], list):
                raise ValueError("invalid answer")
            links = [sources[key] for key in sources if key in reply["sources"]]
            await asyncio.to_thread(self.finish, turn["id"], answer=answer, sources=links)
        except TimeoutError:
            await asyncio.to_thread(self.finish, turn["id"], error="Codex 回答超时，请重试原问题。")
        except ChatUnavailable as exc:
            await asyncio.to_thread(self.finish, turn["id"], error=str(exc))
        except (KeyError, OSError, ValueError, TypeError):
            await asyncio.to_thread(self.finish, turn["id"], error="暂时无法生成答复，请重试原问题。")
        return True

    async def serve(self):
        while True:
            self.wake.clear()
            while await self.run_next():
                pass
            await self.wake.wait()
