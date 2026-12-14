"""Product case inventory and the version release that advances its regression suites."""

import json
from collections import defaultdict

from . import quality as q


class CaseIndex:
    """Match authored cases to stable product items while retaining every execution revision."""

    def __init__(self, db, product):
        self.db, self.product = db, product
        self.suites = q.product_suites(db, product)
        self.revisions = {r["id"]: r for r in q.read_revisions(db, product)}
        self.history = defaultdict(list)
        self.heads = {}
        self.release_ids = {}
        self.by_code = {}
        self.by_signature = {}
        self.by_source = {}
        for r in self.revisions.values():
            item = r["item"]
            self.history[item].append(r)
            self.heads.setdefault(item, r)
            self.by_signature.setdefault(q.signature(r["definition"]), item)
            if r["source"].get("ticket"):
                self.by_source[r["source"]["ticket"], r["source"]["code"]] = item
            self.by_code.setdefault(self.identity(r["definition"]), item)
        for row in db.execute(
            """SELECT h.* FROM qa_case_heads h JOIN qa_library l ON l.id=h.item WHERE l.product=?""",
            (product,),
        ):
            item = row["item"]
            self.heads[item] = self.revisions[row["revision"]]
            self.release_ids[item] = row["release"] or 0
        for module, code, item in db.execute(
            "SELECT module,code,item FROM qa_case_aliases WHERE product=?", (product,)
        ):
            self.by_code[module, code] = item

    @staticmethod
    def identity(d):
        return str(d.get("测试模块", "")).strip(), d["用例编号"]

    def resolve(self, ticket, d, sig, pin=None):
        if pin in self.revisions:
            return self.revisions[pin]["item"]
        identity = self.identity(d)
        return (
            (self.by_source.get((ticket, d["用例编号"])) if ticket else None)
            or self.by_code.get(identity)
            or self.by_signature.get(sig)
            or identity
        )

    def store(self, key, row, ref, tags):
        db, d, sig = self.db, row["definition"], row["signature"]
        item = key
        if not isinstance(item, int):
            item = db.execute(
                """INSERT INTO qa_library(product,ticket,code) VALUES(?,?,?)
                   ON CONFLICT(product,ticket,code) DO UPDATE SET code=excluded.code RETURNING id""",
                (self.product, row["ticket"], row["code"]),
            ).fetchone()[0]
        previous = self.history[item]
        match = next((v for v in previous if q.signature(v["definition"]) == sig), None)
        if not match:
            # Ticket-local LIB numbers identify an execution snapshot. Keep the product code stable.
            if row.get("pin") in self.revisions:
                d = d | {
                    "用例编号": self.revisions[row["pin"]]["definition"]["用例编号"]
                }
            version = max((v["version"] for v in previous), default=0) + 1
            source = {
                "ticket": row["ticket"],
                "ref": ref,
                "code": row["code"],
                "caseKind": row.get("kind"),
            }
            if row.get("file"):
                source["file"] = row["file"]
            rid = db.execute(
                """INSERT INTO qa_revisions
                (item,version,signature,definition,terminals,tags,source,created)
                VALUES(?,?,?,?,?,?,?,?)""",
                (
                    item,
                    version,
                    sig,
                    q.encode(d),
                    q.encode(row["terminals"]),
                    q.encode(tags),
                    q.encode(source),
                    q.stamp(),
                ),
            ).lastrowid
            match = {
                "id": rid,
                "item": item,
                "version": version,
                "definition": d,
                "source": source,
                "terminals": row["terminals"],
                "tags": tags,
                "approved": row["approved"],
            }
            if not row["approved"]:
                db.execute("INSERT INTO qa_review_needed VALUES(?)", (rid,))
            previous.insert(0, match)
            self.revisions[rid] = match
        elif row["approved"] and not match["approved"]:
            db.execute("DELETE FROM qa_review_needed WHERE revision=?", (match["id"],))
            match["approved"] = True
        if not row.get("pin"):
            module, code = self.identity(d)
            db.execute(
                """INSERT OR IGNORE INTO qa_case_aliases(product,module,code,item)
                          VALUES(?,?,?,?)""",
                (self.product, module, code, item),
            )
            self.by_code[module, code] = item
        if row["ticket"]:
            self.by_source[row["ticket"], row["code"]] = item
        self.by_signature.setdefault(sig, item)
        return match


def version_rows(db, index, version_id):
    tickets = db.execute(
        """SELECT t.id,t.payload FROM tickets t JOIN product_versions v
           ON v.product_id=json_extract(t.payload,'$.productId') AND v.name=json_extract(t.payload,'$.version')
           WHERE v.product_id=? AND v.id=? ORDER BY t.created,t.id""",
        (index.product, version_id),
    )
    rows = {}
    for t in tickets:
        tid = t["id"]
        payload = json.loads(t["payload"])
        pins = {
            s["definition"]["用例编号"]: s["revision"]
            for s in payload.get("suiteInputs") or []
        }
        terminals = sorted(
            {e.get("terminal", "web") for e in payload.get("testEnvironments") or []}
        )
        questions = q.answers(db, tid)
        for entry in db.execute(
            """SELECT c.code,c.definition,a.signature approval,a.decision
                FROM ticket_cases c LEFT JOIN qa_approvals a ON a.ticket=c.ticket_id AND a.code=c.code
                WHERE c.ticket_id=? ORDER BY c.rowid""",
            (tid,),
        ):
            code, d = entry["code"], json.loads(entry["definition"])
            sig, pin = q.signature(d), pins.get(code)
            key = index.resolve(tid, d, sig, pin)
            inherited = (
                pin in index.revisions
                and q.signature(index.revisions[pin]["definition"]) == sig
            )
            row = {
                "definition": d,
                "signature": sig,
                "code": code,
                "ticket": tid,
                "terminals": terminals,
                "pin": pin,
                "inherited": inherited,
                "kind": (payload.get("caseKinds") or {}).get(code, payload.get("kind")),
                "approved": entry["decision"] == "approved"
                and entry["approval"] == q.approval_token(d, questions),
            }
            # Within a version the latest authored definition takes precedence over replayed suites.
            previous = rows.get(key)
            if not previous or not inherited or previous["inherited"]:
                rows[key] = row
            if not pin:
                index.by_signature.setdefault(sig, key)
                index.by_code.setdefault(index.identity(d), key)
    return rows


def catalog(db, product, page, size, search, module, terminal, tag):
    suites = q.product_suites(db, product)
    base = """ FROM qa_library l LEFT JOIN qa_case_heads h ON h.item=l.id
        JOIN qa_revisions c ON c.id=coalesce(h.revision,(
            SELECT id FROM qa_revisions WHERE item=l.id ORDER BY version DESC LIMIT 1))
        LEFT JOIN qa_releases r ON r.id=h.release LEFT JOIN product_versions v ON v.id=r.version_id
        WHERE l.product=?"""
    args = [product]
    filters = []
    if search:
        db.create_function(
            "qa_case_match",
            1,
            lambda v: search.casefold() in (v or "").casefold(),
            deterministic=True,
        )
        filters.append(
            "("
            + " OR ".join(
                "qa_case_match(json_extract(c.definition,'$." + field + "'))"
                for field in ("用例编号", "用例标题", "测试模块")
            )
            + ")"
        )
    if module:
        filters.append("json_extract(c.definition,'$.测试模块')=?")
        args.append(module)
    for field, value in (("terminals", terminal), ("tags", tag)):
        if value:
            filters.append(
                "EXISTS (SELECT 1 FROM json_each(c." + field + ") WHERE value=?)"
            )
            args.append(value)
    filtered = base + "".join(" AND " + f for f in filters)
    count = db.execute("SELECT count(*)" + base, (product,)).fetchone()[0]
    total = (
        db.execute("SELECT count(*)" + filtered, args).fetchone()[0]
        if filters
        else count
    )
    page = min(page, max(1, (total + size - 1) // size))
    visible = list(
        db.execute(
            "SELECT c.id,c.item,v.name released"
            + filtered
            + " ORDER BY l.id LIMIT ? OFFSET ?",
            (*args, size, (page - 1) * size),
        )
    )
    current = {
        r["id"]: r for r in q.read_revisions(db, product, [r["id"] for r in visible])
    }
    for row in db.execute("SELECT revision FROM qa_case_scripts WHERE revision IN (SELECT value FROM json_each(?))",
                          (q.encode(list(current)),)):
        current[row["revision"]]["scriptBound"] = True
    history = defaultdict(list)
    for old in db.execute(
        """SELECT id,item,version,source FROM qa_revisions WHERE item IN
             (SELECT value FROM json_each(?)) ORDER BY item,version DESC""",
        (q.encode([r["item"] for r in visible]),),
    ):
        if old["id"] not in current:
            history[old["item"]].append(
                {
                    "id": old["id"],
                    "version": old["version"],
                    "source": json.loads(old["source"]),
                }
            )
    items = [
        {
            "current": current[r["id"]],
            "releasedVersion": r["released"],
            "history": history[r["item"]],
        }
        for r in visible
    ]
    mods, ends, tags = set(), set(), set()
    for mod, end, label in db.execute(
        "SELECT DISTINCT json_extract(c.definition,'$.测试模块'),c.terminals,c.tags"
        + base,
        (product,),
    ):
        if mod:
            mods.add(str(mod))
        ends.update(json.loads(end))
        tags.update(json.loads(label))
    return {
        "items": items,
        "count": count,
        "total": total,
        "page": page,
        "modules": sorted(mods),
        "terminals": sorted(ends),
        "tags": sorted(tags),
        "suites": suites,
    }


def advance_suites(db, index, heads):
    for suite in index.suites:
        members = [heads.get(index.revisions[v]["item"], v) for v in suite["members"]]
        if members != suite["members"]:
            db.execute(
                "UPDATE qa_suites SET members=?,version=version+1 WHERE id=?",
                (q.encode(members), suite["id"]),
            )


def release(db, product, version_id, expected=None):
    version = db.execute(
        "SELECT name FROM product_versions WHERE product_id=? AND id=?",
        (product, version_id),
    ).fetchone()
    if not version:
        raise KeyError(version_id)
    prior = db.execute(
        "SELECT * FROM qa_releases WHERE version_id=?", (version_id,)
    ).fetchone()
    known = (
        dict(
            db.execute(
                "SELECT item,signature FROM qa_release_members WHERE release=?",
                (prior["id"],),
            )
        )
        if prior
        else {}
    )
    if expected is not None and prior and prior["token"] == expected:
        return json.loads(prior["summary"])
    index = CaseIndex(db, product)
    rows = version_rows(db, index, version_id)
    counts = {"added": 0, "updated": 0, "unchanged": 0}
    fingerprint = []
    changes = []
    for key, row in rows.items():
        head = index.heads.get(key)
        old_sig = q.signature(head["definition"]) if head else None
        synced = known.get(key) == row["signature"]
        superseded = bool(prior and index.release_ids.get(key, 0) > prior["id"])
        outcome = (
            "added"
            if not head
            else "unchanged"
            if synced or row["inherited"] or old_sig == row["signature"] or superseded
            else "updated"
        )
        counts[outcome] += 1
        fingerprint.append(
            [
                row["ticket"],
                row["code"],
                row["signature"],
                row["approved"],
                head and head["id"],
                synced,
                superseded,
            ]
        )
        if not synced:
            changes.append((key, row, superseded))
    token = q.digest([product, version_id, version[0], fingerprint])
    result = dict(
        version=version[0],
        total=len(rows),
        tickets=db.execute(
            """SELECT count(*) FROM tickets WHERE json_extract(payload,'$.productId')=?
        AND json_extract(payload,'$.version')=?""",
            (product, version[0]),
        ).fetchone()[0],
        **counts,
        pending=len(changes),
        token=token,
        published=prior and prior["published"],
    )
    if expected is None:
        return result
    if expected != token:
        raise ValueError("用例或产品基线已变化，请重新预览上线清单")
    if prior and not changes:
        return result
    at = q.stamp()
    release_id = (
        prior["id"]
        if prior
        else db.execute(
            """INSERT INTO qa_releases
        (version_id,published,updated,token,summary) VALUES(?,?,?,?,?)""",
            (version_id, at, at, token, "{}"),
        ).lastrowid
    )
    heads = {}
    for key, row, superseded in changes:
        head = index.heads.get(key)
        member = index.store(key, row, "release", head["tags"] if head else [])
        item = member["item"]
        db.execute(
            """INSERT INTO qa_release_members VALUES(?,?,?,?) ON CONFLICT(release,item)
            DO UPDATE SET revision=excluded.revision, signature=excluded.signature""",
            (release_id, item, member["id"], row["signature"]),
        )
        if superseded:
            continue
        rid = head["id"] if row["inherited"] and head else member["id"]
        db.execute(
            """INSERT INTO qa_case_heads VALUES(?,?,?) ON CONFLICT(item)
            DO UPDATE SET revision=excluded.revision,release=excluded.release""",
            (item, rid, release_id),
        )
        heads[item] = rid
    advance_suites(db, index, heads)
    result["published"] = prior["published"] if prior else at
    db.execute(
        "UPDATE qa_releases SET updated=?,token=?,summary=? WHERE id=?",
        (at, token, q.encode(result), release_id),
    )
    return result
