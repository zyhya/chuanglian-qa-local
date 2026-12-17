"""Versioned requirement questions and product reply attachments, scoped to one ticket."""
import hashlib
import io
import json
import re
from contextlib import closing
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED
from . import casefiles, roles, submitters
from .materials import safe_name, FILE_LIMIT, TOTAL_LIMIT

ALLOWED = {'.md','.txt','.docx','.pdf','.xlsx','.png','.jpg','.jpeg'}


class ExecutionBlocked(ValueError):
    """The latest requirements do not authorize a business test run."""


def review_content(document):
    """Compare the answers in a worker file with the published version, independent of evidence locations."""
    return {**{k: v for k, v in document.items() if k not in ("questions", "evidence_files", "word_file")},
            "questions": [{k: v for k, v in q.items() if k not in ("evidence", "evidence_indexes")}
                          for q in document.get("questions", [])]}


def review_basis(document):
    return {k: v for k, v in review_content(document).items() if k != "summary"}


def execution_block(db, ticket_id, *, require_design=True):
    row = db.execute(
        "SELECT document FROM requirement_reviews WHERE ticket_id=? ORDER BY id DESC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    if not row:
        return "尚无已评审的需求答疑清单，请先在「需求答疑」继续评审。"
    replies = [r[0] for r in db.execute("""
        SELECT r.id FROM requirement_replies r LEFT JOIN requirement_text_replies x USING(id)
        WHERE r.ticket_id=? AND (x.id IS NULL OR x.submitted_at IS NOT NULL)
    """, (ticket_id,))]
    try:
        validate(json.loads(row[0]), replies, require_resolved=True)
    except (TypeError, ValueError) as exc:
        return str(exc)
    if require_design and db.execute("SELECT 1 FROM pending_case_review WHERE ticket_id=?", (ticket_id,)).fetchone():
        return "需求答疑已更新，请先按最新答复完成用例评审。"
    return ""

def affected_cases(db, ticket_id, previous, current):
    """Return the known impact of changed questions, or None if it is ambiguous."""
    from . import quality

    if not previous:
        return None
    has_approvals = bool(db.execute(
        "SELECT 1 FROM qa_approvals WHERE ticket=? AND decision='approved'", (ticket_id,)
    ).fetchone())
    before = {q["id"]: q for q in review_basis(previous)["questions"]}
    after = {q["id"]: q for q in review_basis(current)["questions"]}
    definitions = quality.working_definitions(db, ticket_id)
    affected = set()
    for question_id in before.keys() | after.keys():
        if before.get(question_id) == after.get(question_id):
            continue
        if not has_approvals:
            changed = after.get(question_id)
            declared = changed.get("case_ids", []) if changed else []
            if not isinstance(declared, list) or not declared or any(
                not isinstance(code, str) or code not in definitions for code in declared
            ):
                return None
            continue
        linked = set()
        for question in (before.get(question_id), after.get(question_id)):
            if question:
                declared = question.get("case_ids", [])
                if not isinstance(declared, list) or any(
                    not isinstance(code, str) or code not in definitions for code in declared
                ):
                    return None
                linked.update(
                    code for code, definition in definitions.items()
                    if quality.question_applies(definition, question)
                )
        if has_approvals and not linked:
            return None
        affected.update(linked)
    return affected


def setup(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS pending_case_review(
      ticket_id INTEGER PRIMARY KEY REFERENCES tickets(id), review_id INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS requirement_reviews(
      id INTEGER PRIMARY KEY, ticket_id INTEGER NOT NULL REFERENCES tickets(id),
      run TEXT NOT NULL, digest TEXT NOT NULL, document TEXT NOT NULL, created INTEGER NOT NULL,
      UNIQUE(ticket_id,run,digest));
    CREATE TABLE IF NOT EXISTS requirement_replies(
      id TEXT PRIMARY KEY, ticket_id INTEGER NOT NULL REFERENCES tickets(id),
      request_key TEXT NOT NULL, name TEXT NOT NULL, content BLOB NOT NULL,
      sha256 TEXT NOT NULL, created INTEGER NOT NULL, UNIQUE(ticket_id,request_key));
    CREATE TABLE IF NOT EXISTS requirement_text_replies(
      id TEXT PRIMARY KEY REFERENCES requirement_replies(id),
      review_id INTEGER NOT NULL REFERENCES requirement_reviews(id), question_id TEXT NOT NULL,
      author TEXT NOT NULL, body TEXT NOT NULL,
      submitted_at INTEGER, revision INTEGER NOT NULL DEFAULT 0);
    ''')
    db.execute("BEGIN IMMEDIATE")
    try:
        columns = {row[1] for row in db.execute("PRAGMA table_info(requirement_text_replies)")}
        if "submitted_at" not in columns:
            db.execute("ALTER TABLE requirement_text_replies ADD COLUMN submitted_at INTEGER")
            # Existing text saved before an explicit review request was already
            # submitted. Archived review versions also prove a reply was consumed.
            db.execute("""
                UPDATE requirement_text_replies AS x SET submitted_at=(
                    SELECT min(stamp) FROM (
                        SELECT b.created AS stamp
                        FROM case_runs b JOIN requirement_replies r ON r.ticket_id=b.ticket_id
                        WHERE r.id=x.id AND b.created>=r.created AND b.mode='design'
                          AND (b.resume_after_review=1 OR b.request_key LIKE 'smoke-supplement:t%:%')
                        UNION ALL
                        SELECT v.created
                        FROM requirement_reviews v JOIN requirement_replies r ON r.ticket_id=v.ticket_id,
                             json_each(v.document,'$.processed_reply_ids') p
                        WHERE r.id=x.id AND p.value=x.id
                    ))
            """)
        if "revision" not in columns:
            db.execute("ALTER TABLE requirement_text_replies ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
        db.commit()
    except Exception:
        db.rollback()
        raise


def validate(doc, reply_ids=(), *, require_resolved=False):
    if not isinstance(doc,dict) or doc.get('reviewed') is not True or not isinstance(doc.get('questions'),list):
        raise ValueError('需求答疑未登记；须逐节评审后生成 questions.json，无疑问也需明确记录')
    known=set();pending=[]
    for q in doc['questions']:
        if not isinstance(q,dict) or any(not isinstance(q.get(k),str) or not q[k].strip() for k in ['id','title','source','description','impact','ask']):
            raise ValueError('答疑问题缺少编号、出处、差异、影响或待确认内容')
        if q['id'] in known or q.get('status') not in ['pending','answered','clarify']:
            raise ValueError('答疑编号重复或状态无效')
        known.add(q['id'])
        if q['status']=='answered':
            if not all(isinstance(q.get(k), str) and q[k].strip() for k in ('decision','answer_ref')):
                raise ValueError('已答复的问题缺少结论或回复出处：' + q['id'])
        else:pending.append(q['id'])
    if require_resolved and pending:raise ValueError('需求答疑仍待确认：'+', '.join(pending))
    processed = doc.get('processed_reply_ids', [])
    if not isinstance(processed, list) or any(not isinstance(ident, str) or not ident.strip() for ident in processed):
        raise ValueError('已解析的产品回复须按编号逐项登记')
    if not set(reply_ids) <= set(processed):
        raise ValueError('新上传的产品回复尚未解析，不能沿用旧评审结论')
    return pending

def separate_execution_issues(document, baseline, allowed_codes):
    """Keep explicitly scoped run issues out of the product requirement record."""
    if not isinstance(document, dict) or not isinstance(document.get("questions"), list):
        return document, {}
    published = {question["id"] for question in baseline.get("questions", [])}
    issues, questions = {}, []
    for question in document["questions"]:
        if not isinstance(question, dict):
            questions.append(question)
            continue
        code_list = question.get("case_ids")
        if (question.get("kind") != "case_execution" or question.get("id") in published
                or not isinstance(code_list, list) or not code_list
                or not all(isinstance(code, str) and code in allowed_codes for code in code_list)
                or not isinstance(question.get("description"), str) or not question["description"].strip()
                or not isinstance(question.get("ask"), str) or not question["ask"].strip()):
            questions.append(question)
            continue
        for code in code_list:
            issues[code] = f"卡在：{question['description']}\n怎么继续：{question['ask']}"
    return dict(document, questions=questions), issues


def markdown(doc):
    lines=['# 需求答疑清单','',str(doc.get('summary','')),'']
    if not doc['questions']:lines+=['已完成需求评审，本轮未登记疑问。','']
    states={'pending':'待产品回复','answered':'已确认','clarify':'仍需澄清'}
    for q in doc['questions']:
        lines += ['## '+q['id']+' '+q['title'],'','状态：'+states[q['status']],'','出处：'+q['source'],'','差异/疑问：'+q['description'],'','影响：'+q['impact'],'','请确认：'+q['ask'],'']
        if q.get('decision'):lines+=['确认口径：'+q['decision'],'','答复依据：'+q.get('answer_ref',''),'']
        for index in q.get('evidence_indexes',[]):lines+=['![问题证据](evidence/'+str(index)+'.png)','']
    return '\n'.join(lines)

def ingest(store,ticket_id,lease,root,project,redactor,stamp, *, scoped=False, document=None):
    path=casefiles.local_file(root,root/'projects'/project/'artifacts/questions.json')
    if not path or path.stat().st_size>2*1024*1024:return
    doc=redactor.fields(json.loads(path.read_text()) if document is None else document)
    validate(doc)
    evidence=[]
    evidence_size=0
    artifact_dir=path.parent
    for q in doc['questions']:
        q['evidence_indexes']=[]
        for name in q.pop('evidence',[])[:8]:
            p=casefiles.local_file(root,artifact_dir/str(name))
            if not p or not p.resolve().is_relative_to((artifact_dir/'requirement-evidence').resolve()) or p.suffix.lower() not in {'.png','.jpg','.jpeg'} or p.stat().st_size>5*1024*1024:
                raise ValueError('答疑图片必须位于本批 artifacts/requirement-evidence 且不大于5MB')
            evidence_size += p.stat().st_size
            if len(evidence) >= 32 or evidence_size > TOTAL_LIMIT:
                raise ValueError('单版答疑图片最多32张，合计最多25MB')
            q['evidence_indexes'].append(len(evidence));evidence.append(str(p.relative_to(store.directory/'runs')))
    doc['evidence_files']=evidence
    word=casefiles.local_file(root,artifact_dir/'requirement_questions.docx')
    if word and word.stat().st_size<=25*1024*1024:doc['word_file']=str(word.relative_to(store.directory/'runs'))
    value=json.dumps(doc,ensure_ascii=False,sort_keys=True)
    digest=hashlib.sha256(value.encode()).hexdigest()
    with closing(store.connect()) as db:
        db.execute('BEGIN IMMEDIATE')
        active=db.execute("SELECT 1 FROM tickets WHERE id=? AND lease=? AND status='running' UNION ALL SELECT 1 FROM case_runs WHERE ticket_id=? AND lease=? AND status='running'",(ticket_id,lease,ticket_id,lease)).fetchone()
        if not active:return
        latest = db.execute('SELECT id,run,document FROM requirement_reviews WHERE ticket_id=? ORDER BY id DESC LIMIT 1', (ticket_id,)).fetchone()
        if latest:
            unresolved = validate(json.loads(latest['document']))
            missing = set(unresolved) - {q['id'] for q in doc['questions']}
            if missing:
                raise ExecutionBlocked('需求答疑仍待确认：' + ', '.join(sorted(missing)))
        review_id = latest["id"] if latest else None
        if not latest or latest['run'] != root.name or latest['document'] != value:
            # A reopened question may produce identical content to an older revision.
            if latest:
                digest = hashlib.sha256(f"{latest['id']}:{digest}".encode()).hexdigest()
            review_id = db.execute('INSERT INTO requirement_reviews(ticket_id,run,digest,document,created) VALUES(?,?,?,?,?)',(ticket_id,root.name,digest,value,stamp)).lastrowid
            if scoped:
                affected = affected_cases(db, ticket_id, json.loads(latest["document"]) if latest else None, doc)
                if affected is None:
                    raise ExecutionBlocked("请明确变更答疑关联的用例编号后再复审。")
                db.executemany("DELETE FROM qa_approvals WHERE ticket=? AND code=?",
                               [(ticket_id, code) for code in sorted(affected)])
            else:
                db.execute("INSERT OR REPLACE INTO pending_case_review VALUES(?,?)", (ticket_id, review_id))
            ticket=db.execute('SELECT events FROM tickets WHERE id=?',(ticket_id,)).fetchone();events=json.loads(ticket[0])
            events.append(dict(at=stamp,text='需求答疑清单已更新，可在“需求答疑”查看和下载；待确认 '+str(sum(q['status']!='answered' for q in doc['questions']))+' 项。'))
            db.execute('UPDATE tickets SET events=?,updated=? WHERE id=?',(json.dumps(events,ensure_ascii=False),stamp,ticket_id))
        db.execute("""
            UPDATE requirement_text_replies SET submitted_at=?
            WHERE submitted_at IS NULL AND id IN (
                SELECT r.id FROM requirement_replies r, json_each(?) p
                WHERE r.ticket_id=? AND r.id=p.value
            )
        """, (stamp, json.dumps(doc.get("processed_reply_ids", [])), ticket_id))
        submitters.notify_pending(db, ticket_id, review_id, doc, stamp)
        db.commit()
        return review_id

def dossier(store,ticket_id):
    with closing(store.connect()) as db:
        if not db.execute('SELECT 1 FROM tickets WHERE id=?',(ticket_id,)).fetchone():raise KeyError(ticket_id)
        reviews=[]
        for r in db.execute('SELECT * FROM requirement_reviews WHERE ticket_id=? ORDER BY id DESC',(ticket_id,)):
            doc=json.loads(r['document']);doc.pop('evidence_files',None);word=bool(doc.pop('word_file',None))
            reviews.append(dict(id=r['id'],created=r['created'],document=doc,hasWord=word))
        processed=set(reviews[0]['document'].get('processed_reply_ids',[])) if reviews else set()
        replies=[dict(id=r['id'],name=r['name'],size=r['size'],created=r['created'],processed=r['id'] in processed) for r in db.execute('SELECT id,name,length(content) AS size,created FROM requirement_replies WHERE ticket_id=? ORDER BY created,id',(ticket_id,))]
        active=bool(db.execute("SELECT 1 FROM tickets WHERE id=? AND status IN ('queued','running') UNION ALL SELECT 1 FROM case_runs WHERE ticket_id=? AND status IN ('queued','running')",(ticket_id,ticket_id)).fetchone())
        text_replies = [
            dict(id=r["id"], versionId=r["review_id"], questionId=r["question_id"],
                 author=r["author"], text=r["body"], created=r["created"], processed=r["id"] in processed,
                 submitted=r["submitted_at"] is not None or r["id"] in processed, revision=r["revision"])
            for r in db.execute("""
                SELECT x.*,r.created FROM requirement_text_replies x JOIN requirement_replies r USING(id)
                WHERE r.ticket_id=? ORDER BY r.created,r.id
            """, (ticket_id,))
        ]
        return dict(reviews=reviews,replies=replies,active=active,textReplies=text_replies)

def check_reply_access(db, ticket_id, user):
    permissions = roles.current_permissions(db, user)
    if "tickets" not in permissions and not (
        permissions & roles.PERSONAL and submitters.owns(db, user["id"], ticket_id)
    ):
        raise KeyError(ticket_id)
    return permissions


def save_reply(store,ticket_id,key,name,data,stamp, user=None):
    safe_name(name)
    if Path(name).suffix.lower() not in ALLOWED:raise ValueError('支持 MD、TXT、Word、PDF、Excel 和图片回复')
    if not data or len(data)>FILE_LIMIT:raise ValueError('回复附件不能为空，每份最多10MB')
    sha=hashlib.sha256(data).hexdigest()
    with closing(store.connect()) as db:
        db.execute('BEGIN IMMEDIATE')
        ticket=db.execute('SELECT events FROM tickets WHERE id=?',(ticket_id,)).fetchone()
        if not ticket:raise KeyError(ticket_id)
        if db.execute("SELECT 1 FROM ticket_regressions WHERE ticket=?",(ticket_id,)).fetchone():
            raise ValueError("回归单已冻结答疑结论，请在来源提测单处理。")
        if user is not None:
            check_reply_access(db, ticket_id, user)
        previous=db.execute('SELECT id,name,sha256 FROM requirement_replies WHERE ticket_id=? AND request_key=?',(ticket_id,key)).fetchone()
        if previous:
            if previous['sha256']!=sha or previous['name']!=name:raise ValueError('上传标识已用于其他回复')
            return previous['id']
        ident=str(uuid4())
        db.execute('INSERT INTO requirement_replies VALUES(?,?,?,?,?,?,?)',(ident,ticket_id,key,name,data,sha,stamp))
        events=json.loads(ticket[0]);events.append(dict(at=stamp,text='已上传产品回复 '+name+'，等待解析；可继续需求评审。'))
        db.execute('UPDATE tickets SET events=?,updated=? WHERE id=?',(json.dumps(events,ensure_ascii=False),stamp,ticket_id));db.commit()
        return ident

def text_reply_file(question, version, author, text):
    question_id = question["id"]
    safe_id = re.sub(r"[^\w-]", "_", question_id)[:40]
    name = f"站内答复-{version}-{safe_id}.md"
    content = (
        f"# 产品答复\n\n问题编号：{question_id}\n问题：{question['title']}\n"
        f"答复人：{author}\n\n{text}\n"
    ).encode()
    return name, content


def editable_question(db, ticket_id, version_id, question_id):
    review = db.execute("""
        SELECT id,document FROM requirement_reviews WHERE ticket_id=? ORDER BY id DESC LIMIT 1
    """, (ticket_id,)).fetchone()
    if not review or review["id"] != version_id:
        raise ValueError("答疑清单已更新，请切换到最新版本")
    document = json.loads(review["document"])
    question = next((q for q in document["questions"] if q["id"] == question_id), None)
    if not question or question["status"] == "answered":
        raise ValueError("该问题已确认或不在最新答疑清单中")
    return question, document.get("processed_reply_ids", [])


def save_text_reply(store, ticket_id, user, version_id, question_id, request_key, text, stamp):
    with closing(store.connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        check_reply_access(db, ticket_id, user)
        if db.execute("SELECT 1 FROM ticket_regressions WHERE ticket=?",(ticket_id,)).fetchone():
            raise ValueError("回归单已冻结答疑结论，请在来源提测单处理。")
        previous = db.execute("""
            SELECT r.id,x.review_id,x.question_id,x.body FROM requirement_replies r
            LEFT JOIN requirement_text_replies x USING(id) WHERE r.ticket_id=? AND r.request_key=?
        """, (ticket_id, request_key)).fetchone()
        if previous:
            if (previous["review_id"], previous["question_id"], previous["body"]) != (version_id, question_id, text):
                raise ValueError("相同请求标识对应的答复已变更")
            return previous["id"]
        question, processed = editable_question(db, ticket_id, version_id, question_id)
        awaiting_review = db.execute("""
            SELECT 1 FROM requirement_text_replies x JOIN requirement_replies r USING(id)
            WHERE r.ticket_id=? AND x.question_id=? AND x.id NOT IN (SELECT value FROM json_each(?))
            LIMIT 1
        """, (ticket_id, question_id, json.dumps(processed))).fetchone()
        if awaiting_review:
            raise ValueError("该问题已回复，正在等待评审")
        author = user.get("displayName", user["username"])
        name, data = text_reply_file(question, version_id, author, text)
        ident = str(uuid4())
        db.execute("INSERT INTO requirement_replies VALUES(?,?,?,?,?,?,?)",
                   (ident, ticket_id, request_key, name, data, hashlib.sha256(data).hexdigest(), stamp))
        db.execute("INSERT INTO requirement_text_replies(id,review_id,question_id,author,body) VALUES(?,?,?,?,?)",
                   (ident, version_id, question_id, author, text))
        log = {"at": stamp, "text": f"{author} 回复了需求问题 {question_id}，等待评审。"}
        db.execute("""
            UPDATE tickets SET events=json_insert(events,'$[#]',json(?)),updated=? WHERE id=?
        """, (json.dumps(log, ensure_ascii=False), stamp, ticket_id))
        db.commit()
        return ident


def edit_text_reply(store, ticket_id, reply_id, user, version_id, revision, text, stamp):
    with closing(store.connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        check_reply_access(db, ticket_id, user)
        if db.execute("SELECT 1 FROM ticket_regressions WHERE ticket=?", (ticket_id,)).fetchone():
            raise ValueError("回归单已冻结答疑结论，请在来源提测单处理。")
        reply = db.execute("""
            SELECT x.* FROM requirement_text_replies x JOIN requirement_replies r USING(id)
            WHERE r.ticket_id=? AND x.id=?
        """, (ticket_id, reply_id)).fetchone()
        if not reply:
            raise KeyError(reply_id)
        if reply["submitted_at"] is not None:
            raise ValueError("答复已提交评审，不能修改。")
        question, processed = editable_question(db, ticket_id, version_id, reply["question_id"])
        if reply_id in processed:
            raise ValueError("答复已纳入评审，不能修改。")
        if reply["revision"] != revision:
            raise ValueError("答复已被更新，请刷新后重新编辑。")
        name, data = text_reply_file(question, version_id, reply["author"], text)
        db.execute("UPDATE requirement_replies SET name=?,content=?,sha256=? WHERE id=?",
                   (name, data, hashlib.sha256(data).hexdigest(), reply_id))
        db.execute("UPDATE requirement_text_replies SET review_id=?,body=?,revision=revision+1 WHERE id=?",
                   (version_id, text, reply_id))
        actor = user.get("displayName", user["username"])
        event = json.dumps({"at": stamp, "text": f"{actor} 更新了 {reply['question_id']} 的未提交答复。"}, ensure_ascii=False)
        db.execute("UPDATE tickets SET events=json_insert(events,'$[#]',json(?)),updated=? WHERE id=?",
                   (event, stamp, ticket_id))
        db.commit()
        return revision + 1


def submit_text_replies(db, ticket_id, stamp):
    # Freeze the current draft revisions in the same transaction that queues the review.
    db.execute("""
        WITH latest AS (
            SELECT document FROM requirement_reviews WHERE ticket_id=? ORDER BY id DESC LIMIT 1
        )
        UPDATE requirement_text_replies AS x SET submitted_at=?
        WHERE x.submitted_at IS NULL
          AND EXISTS(SELECT 1 FROM requirement_replies r WHERE r.id=x.id AND r.ticket_id=?)
          AND EXISTS(SELECT 1 FROM latest, json_each(latest.document,'$.questions') q
                     WHERE q.value->>'$.id'=x.question_id AND q.value->>'$.status'<>'answered')
    """, (ticket_id, stamp, ticket_id))


def list_states(db, ticket_ids):
    """Report unresolved questions and replies awaiting review in one paginated read."""
    ids = json.dumps(ticket_ids)
    reviews = db.execute("""
        SELECT r.ticket_id,r.document FROM requirement_reviews r JOIN (
            SELECT max(id) AS id FROM requirement_reviews
            WHERE ticket_id IN (SELECT value FROM json_each(?)) GROUP BY ticket_id
        ) latest USING(id)
    """, (ids,))
    replies = {}
    for row in db.execute("""
        SELECT r.ticket_id,r.id,x.question_id,x.submitted_at FROM requirement_replies r
        LEFT JOIN requirement_text_replies x USING(id)
        WHERE r.ticket_id IN (SELECT value FROM json_each(?))
    """, (ids,)):
        replies.setdefault(row["ticket_id"], []).append(row)
    result = {}
    for row in reviews:
        tid = row["ticket_id"]
        doc = json.loads(row["document"])
        processed = set(doc.get("processed_reply_ids", []))
        unanswered = {q["id"] for q in doc["questions"] if q["status"] != "answered"}
        pending_replies = [
            reply for reply in replies.get(tid, [])
            if reply["id"] not in processed and (
                reply["question_id"] is None or reply["submitted_at"] is not None or reply["question_id"] in unanswered
            )
        ]
        replied = {reply["question_id"] for reply in pending_replies}
        pending = len(unanswered - replied)
        if pending or pending_replies:
            result[tid] = {"awaitingReply": pending, "reviewPending": bool(pending_replies)}
    return result


def reply(store,ticket_id,ident):
    with closing(store.connect()) as db:
        r=db.execute('SELECT name,content FROM requirement_replies WHERE ticket_id=? AND id=?',(ticket_id,ident)).fetchone()
        return (r['name'],r['content']) if r else None

def export_inputs(store,ticket_id,root):
    book=dossier(store,ticket_id);sources=[];ids=[]
    folder=root/'inputs/product-replies';folder.mkdir(parents=True,exist_ok=True)
    drafts = {item["id"] for item in book["textReplies"] if not item["submitted"]}
    for item in book['replies']:
        if item["id"] in drafts:
            continue
        name,data=reply(store,ticket_id,item['id']);p=folder/(item['id']+'-'+name);p.write_bytes(data)
        ids.append(item['id']);sources.append(p.relative_to(root).as_posix())
    if book['reviews']:
        p=folder/'previous-questions.json';p.write_text(json.dumps(book['reviews'][0]['document'],ensure_ascii=False,indent=2))
        sources.append(p.relative_to(root).as_posix())
    return sources,ids

def document(store,ticket_id,version):
    with closing(store.connect()) as db:
        r=db.execute('SELECT document FROM requirement_reviews WHERE ticket_id=? AND id=?',(ticket_id,version)).fetchone()
        return json.loads(r[0]) if r else None

def evidence(store,ticket_id,doc,index):
    paths=doc.get('evidence_files',[])
    return casefiles.ticket_file(store.directory,ticket_id,paths[index]) if 0<=index<len(paths) else None

def bundle(store,ticket_id,doc):
    data=io.BytesIO()
    with ZipFile(data,'w',ZIP_DEFLATED) as z:
        z.writestr('需求答疑清单.md',markdown(doc))
        for n in range(len(doc.get('evidence_files',[]))):
            p=evidence(store,ticket_id,doc,n)
            if p:z.write(p,'evidence/'+str(n)+'.png')
        if p:=casefiles.ticket_file(store.directory,ticket_id,doc.get('word_file')):z.write(p,'需求答疑清单.docx')
    return data.getvalue()
