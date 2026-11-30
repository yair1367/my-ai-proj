"""The per-chat service behind the database tools (tools/list_db_connections.py, tools/run_sql.py).

One instance per chat turn, bound to the signed-in user. It is the only code path that touches a user's
database, and it enforces, in order: the connection belongs to this user -> the SQL guard -> read-only
execution, or the user's explicit approval for writes -> audit trail.
"""
from . import sqlguard
from .dbservice import DbError, DbService
from .hostguard import HostBlocked
from .vault import VaultError


class DbToolService:
    def __init__(self, *, user_id: int, store, db: DbService, approvals, settings, emit, cancel):
        self.user_id = user_id
        self.store = store
        self.db = db
        self.approvals = approvals
        self.settings = settings
        self.emit = emit            # emit(event_dict): pushes an SSE event to the browser immediately
        self.cancel = cancel        # threading.Event: set when the user left the chat

    # ---------- tool: list_db_connections ----------
    def list_connections(self) -> str:
        rows = self.store.list_connections(self.user_id)
        if not rows:
            return ("The user has not added any database connection yet. Tell them to click the "
                    "'Databases' button to add one.")
        return "Connections:\n" + "\n".join(f"- {r['name']} ({r['kind']}, database {r['database']})" for r in rows)

    # ---------- tool: run_sql ----------
    def run_sql(self, name: str, sql: str) -> str:
        name = name.strip()
        row = self.store.get_connection_by_name(self.user_id, name) if name else None
        if row is None:
            names = [r["name"] for r in self.store.list_connections(self.user_id)]
            if not names:
                return self.list_connections()
            return f"Error: there is no connection named {name!r}. Available connections: {', '.join(names)}."

        verdict = sqlguard.classify(sql, row["kind"])
        if verdict.kind == sqlguard.BLOCKED:
            self.store.add_audit(self.user_id, row["name"], sql[:5000], "blocked", "blocked")
            return f"Blocked: {verdict.reason} The statement was NOT executed. Do not retry it unchanged."

        try:
            params = self.db.params_for(row)
        except (HostBlocked, VaultError) as e:
            self.store.add_audit(self.user_id, row["name"], verdict.sql, verdict.kind, "error")
            return f"Database error: {e}"

        if verdict.kind == sqlguard.READ:
            return self._run(params, row, verdict, write=False)

        # A write: the user must approve the exact SQL first.
        approval = self.approvals.create(self.user_id, row["name"], verdict.sql)
        self.emit({"type": "approval_required", "id": approval.id, "connection": row["name"],
                   "sql": verdict.sql, "reason": verdict.reason})
        outcome = self.approvals.wait(approval, self.settings.approval_timeout_seconds, self.cancel)
        self.emit({"type": "approval_result", "id": approval.id, "status": outcome,
                   "connection": row["name"]})
        if outcome != "approved":
            self.store.add_audit(self.user_id, row["name"], verdict.sql, "write", outcome)
            reasons = {
                "rejected": "The user REJECTED this statement.",
                "timeout": "The user did not respond in time.",
                "cancelled": "The user left the chat.",
            }
            return (f"{reasons.get(outcome, 'Not approved.')} It was NOT executed and nothing changed. "
                    "Do not retry it; ask the user what they would like instead.")
        return self._run(params, row, verdict, write=True)

    def _run(self, params: dict, row, verdict, write: bool) -> str:
        try:
            result = self.db.run_write(params, verdict.sql) if write else self.db.run_read(params, verdict.sql)
        except DbError as e:
            self.store.add_audit(self.user_id, row["name"], verdict.sql, verdict.kind, "error")
            suffix = " Nothing was changed." if write else ""
            return f"Database error: {e}.{suffix} You may fix the SQL and try again."
        self.store.add_audit(self.user_id, row["name"], verdict.sql, verdict.kind, "ok", result.row_count)
        return ("Executed after the user's approval.\n" if write else "") + result.text
