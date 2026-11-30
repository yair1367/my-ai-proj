"""list_db_connections: which database connections the signed-in user has added (no credentials)."""
from .base import Tool, ToolContext


def run(args: dict, ctx: ToolContext) -> str:
    if ctx.services is None:
        return "Database tools are only available in the web app."
    return ctx.services.list_connections()


TOOL = Tool(
    name="list_db_connections",
    description=(
        "Lists the database connections the user has added in the app (name, type, database name). "
        "Call it before run_sql to learn the exact connection names. It never returns credentials."
    ),
    parameters={"type": "object", "properties": {}},
    run=run,
    label=lambda args: "listed the database connections",
)
