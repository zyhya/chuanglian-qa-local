"""Publish small, transaction-consistent revision numbers to visible team pages."""

import asyncio
import json
from contextlib import closing
from time import monotonic

from . import roles


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS view_revisions(
        topic TEXT NOT NULL, scope INTEGER NOT NULL, rev INTEGER NOT NULL, PRIMARY KEY(topic,scope))""")
    # Only changes to user-visible fields invalidate a view. Worker heartbeats are excluded.
    resources = [
        ("tickets", "list", "0", ("status", "updated")),
        ("product_versions", "versions", "0", ("name",)),
        ("tickets", "ticket", "id", ("events", "result", "payload", "status")),
        ("ticket_submitters", "ticket", "ticket_id", ("account_id",)),
        ("case_runs", "runs", "ticket_id", ("status",)),
        ("tickets", "queue", "0", ("status", "dispatchPhase")),
        ("case_runs", "queue", "0", ("status",)),
        ("case_runs", "activity", "ticket_id", ("outcomes",)),
        ("primary_case_activity", "activity", "ticket_id", ("outcomes",)),
        ("ticket_cases", "cases", "ticket_id", ("definition", "outcome")),
        ("qa_data_preparation", "cases", "ticket", ("state", "reason", "recorded")),
        ("qa_data_preparation", "list", "0", ("state",)),
        ("case_manual_decisions", "cases", "ticket_id", None),
        ("case_manual_decisions", "list", "0", None),
        ("ticket_defects", "cases", "ticket_id", ("record",)),
        ("case_assets", "cases", "ticket_id", ("path",)),
        ("ticket_cases", "review", "ticket_id", ("definition",)),
        ("qa_design_drafts", "review", "ticket", ("definition",)),
        ("qa_approvals", "review", "ticket", ("decision","signature")),
        ("qa_review_context", "review", "ticket", ("coverage","checkpoint")),
        ("qa_issues", "runs", "ticket", None),
        ("qa_issue_sources", "runs", "ticket", None),
        ("qa_issues", "list", "0", ("state",)),
        ("qa_issue_sources", "list", "0", None),
        ("qa_issues", "cases", "ticket", ("state",)),
        ("qa_issue_sources", "cases", "ticket", None),
        ("qa_retests", "runs", "ticket", None),
        ("qa_report_cases", "cases", "ticket", None),
        ("qa_revisions", "library", "0", None),
        ("qa_case_heads", "library", "0", None),
        ("qa_review_needed", "library", "0", None),
        ("qa_releases", "versions", "0", None),
        ("qa_suites", "library", "0", None),
        ("requirement_reviews", "questions", "ticket_id", ("digest",)),
        ("requirement_replies", "questions", "ticket_id", None),
        *(
            (table, "catalog", "0", None)
            for table in ("projects", "products", "environments", "agents", "models", "model_keys", "workflow_skills", "project_databases", "environment_logins")
        ),
    ]
    for table, topic, key, fields in resources:
        for action, ref in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD")):
            scope = "0" if key == "0" else ref + "." + key
            check = ""
            operation = action
            if action == "UPDATE" and fields:
                operation += " OF " + ",".join(fields)
                check = " WHEN " + " OR ".join(
                    f"OLD.{f} IS NOT NEW.{f}" for f in fields
                )
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS rev_{table}_{topic}_{action}
                AFTER {operation} ON {table}{check} BEGIN
                INSERT INTO view_revisions VALUES ('{topic}',{scope},1)
                ON CONFLICT(topic,scope) DO UPDATE SET rev=rev+1;
                END""")


class Feed:
    def __init__(self, store, runner):
        self.store, self.runner = store, runner
        self.signal = asyncio.Condition()
        self.clients = 0
        self.generation = 0

    async def watch(self):
        with closing(self.store.connect()) as db:
            last = None
            while True:
                if self.clients:
                    key = (
                        db.execute("PRAGMA data_version").fetchone()[0],
                        self.runner.info["online"],
                        self.runner.info["note"],
                        self.runner.info.get("checkedAt", 0),
                    )
                    if key != last:
                        last = key
                        async with self.signal:
                            self.generation += 1
                            self.signal.notify_all()
                await asyncio.sleep(1)

    def revisions(self, db, ticket_id):
        values = dict(
            db.execute(
                "SELECT topic,rev FROM view_revisions WHERE scope=0 OR scope=?",
                (ticket_id,),
            )
        )
        values["runner"] = [self.runner.info["online"], self.runner.info["note"], self.runner.info.get("checkedAt", 0)]
        return values

    async def stream(self, request, ticket_id, auth, token):
        self.clients += 1
        try:
            with closing(self.store.connect()) as db:
                last, verified = None, monotonic()
                while not await request.is_disconnected():
                    if monotonic() - verified >= 20:
                        user = auth.user(token)
                        if not user:
                            yield "event: expired\ndata: {}\n\n"
                            return
                        if not roles.allowed(user, "tickets", "case-list", "defect-list"):
                            ticket_id = 0
                        verified = monotonic()
                    generation = self.generation
                    current = self.revisions(db, ticket_id)
                    if current != last:
                        yield (
                            "data: "
                            + json.dumps(
                                current, ensure_ascii=False, separators=(",", ":")
                            )
                            + "\n\n"
                        )
                        last = current
                    async with self.signal:
                        try:
                            await asyncio.wait_for(
                                self.signal.wait_for(
                                    lambda: generation != self.generation
                                ),
                                20,
                            )
                        except asyncio.TimeoutError:
                            pass
                    if generation == self.generation:
                        yield ": keepalive\n\n"
        finally:
            self.clients -= 1
