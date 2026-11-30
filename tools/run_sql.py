"""run_sql: run ONE SQL statement on one of the user's PostgreSQL / Redshift connections.

All safety logic (statement classification, read-only transactions, user approval for writes, row limits,
host checks) lives in server/dbtools.py; this file only defines what the model sees.
"""
from .base import Tool, ToolContext


def run(args: dict, ctx: ToolContext) -> str:
    if ctx.services is None:
        return "Database tools are only available in the web app."
    return ctx.services.run_sql(str(args.get("connection") or ""), str(args.get("sql") or ""))


def _label(args: dict) -> str:
    snippet = " ".join(str(args.get("sql") or "").split())
    if len(snippet) > 90:
        snippet = snippet[:87] + "..."
    return f"SQL on {args.get('connection', '?')}: {snippet}"


TOOL = Tool(
    name="run_sql",
    description=(
        "Runs exactly ONE SQL statement on one of the user's database connections (PostgreSQL or Amazon "
        "Redshift). SELECT / SHOW / EXPLAIN run immediately and return at most a few hundred rows, so "
        "use LIMIT and aggregates. Any statement that changes data or structure (INSERT, UPDATE, DELETE, "
        "DDL) is first shown to the user, who must approve it; it only runs if they approve. "
        "Before writing a query, inspect the structure (for example SELECT table_schema, table_name, "
        "column_name, data_type FROM information_schema.columns ...) - never guess table or column names. "
        "Use list_db_connections to get the connection names."
    ),
    parameters={
        "type": "object",
        "properties": {
            "connection": {"type": "string", "description": "Connection name, from list_db_connections."},
            "sql": {"type": "string", "description": "One SQL statement. No multiple statements."},
        },
        "required": ["connection", "sql"],
    },
    run=run,
    label=_label,
)
