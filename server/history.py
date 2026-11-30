"""Chat history: context reloaded into the model, and the markdown export."""
import json
from datetime import datetime, timezone

import rag_core as rc


def recent_context(store, user_id: int, turns: int) -> list:
    """The last `turns` exchanges as Gemini `Content` objects (oldest first).

    Only question and final-answer text are replayed. Past tool calls are deliberately NOT
    replayed: it keeps the context small and avoids stale tool state / thought signatures.
    """
    rows = list(store.recent_messages(user_id, turns * 2))
    while rows and rows[0]["role"] != "user":        # always start with a user turn
        rows.pop(0)
    types = rc.sdk.types
    return [
        types.Content(role="user" if r["role"] == "user" else "model",
                      parts=[types.Part(text=r["text"])])
        for r in rows
    ]


def _utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def to_markdown(email: str, rows) -> str:
    """Render a user's whole history as a readable markdown document."""
    lines = [f"# Chat history - {email}", "",
             f"_Exported {_utc(datetime.now(tz=timezone.utc).timestamp())} - {len(rows)} messages_", ""]
    for r in rows:
        if r["role"] == "user":
            lines += ["---", "", f"## {_utc(r['ts'])}", "", f"**You:** {r['text']}", ""]
            continue
        model = f" (`{r['model']}`)" if r["model"] else ""
        lines += [f"**Assistant**{model}:", "", r["text"], ""]
        tools = json.loads(r["tools"] or "[]")
        sources = json.loads(r["sources"] or "[]")
        if tools:
            lines += [f"> Tools used: {'; '.join(tools)}", ">"]
        if sources:
            cites = "; ".join(
                f"{s.get('source', '?')}" + (f", p. {s['page'] + 1}" if s.get("page") is not None else "")
                + f" ({s.get('score', 0):.3f})" for s in sources)
            lines += [f"> Sources: {cites}"]
        lines.append("")
    if not rows:
        lines.append("_No messages yet._")
    return "\n".join(lines).rstrip() + "\n"
