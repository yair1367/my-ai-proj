"""
Model-callable tools. The chat loop in rag_core.py sends the enabled tools to the model and
dispatches its calls by name.

Add a tool in three steps:
  1. Create tools/<your_tool>.py exposing `TOOL = Tool(name=..., description=..., parameters=...,
     run=<fn(args, ctx) -> str>, label=<fn(args) -> str>)`  (see search_documents.py).
  2. Import it below and add its TOOL to DOCUMENT_TOOLS (works everywhere, including the CLI) or to
     DATABASE_TOOLS (web app only: they need the signed-in user's services).
  3. Nothing else.

A tool can only be called if it was enabled for that request: a model that invents another tool name
gets an error, so the CLI can never reach the database tools.
"""
import json

from .base import Tool, ToolContext
from . import list_db_connections, run_sql, search_documents

__all__ = ["Tool", "ToolContext", "TOOLS", "DOCUMENT_TOOLS", "DATABASE_TOOLS", "schemas", "parse_args",
           "describe", "execute"]

DOCUMENT_TOOLS: list[Tool] = [
    search_documents.TOOL,        # the user's own documents (Atlas vector search)
]
DATABASE_TOOLS: list[Tool] = [
    list_db_connections.TOOL,     # which connections the user has added
    run_sql.TOOL,                 # one SQL statement; writes need the user's approval
]
TOOLS: list[Tool] = DOCUMENT_TOOLS + DATABASE_TOOLS

_BY_NAME = {t.name: t for t in TOOLS}


def schemas(tool_list: list[Tool] | None = None) -> list[dict]:
    """Tool definitions in OpenAI-style function format (for inspection and tests)."""
    return [t.schema for t in (TOOLS if tool_list is None else tool_list)]


def parse_args(raw: str | dict | None) -> dict:
    """Tool-call arguments arrive as a JSON string; never trust them to be valid."""
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def describe(name: str, args: dict) -> str:
    """Short human-readable description of a tool call, for the UI / terminal."""
    tool = _BY_NAME.get(name)
    return (tool.label(args) if tool else "") or f"used tool {name}"


def execute(name: str, args: dict, ctx: ToolContext, available: list[Tool] | None = None) -> str:
    """Run a tool by name (only among `available`, default: every tool). Errors become text the model can read."""
    tool = {t.name: t for t in available}.get(name) if available is not None else _BY_NAME.get(name)
    if tool is None:
        return f"Error: unknown tool '{name}'."
    try:
        return tool.run(args, ctx)
    except Exception as e:                       # e.g. Atlas unreachable, quota exhausted
        # Be explicit: models otherwise tend to answer from memory (and get facts like the date wrong).
        return (f"Tool error ({name}): {str(e)[:300]}\n"
                "The tool failed, so you do NOT have this information. Do not guess or answer from "
                "memory; tell the user plainly that it could not be looked up and why.")
