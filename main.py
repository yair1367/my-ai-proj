"""
Fast command-line chat with Gemini. The prompt appears immediately; the Gemini SDK, PyTorch
and the Atlas connection load in the background while you type, and only what a question
actually needs is waited for.

    uv run python main.py                       # interactive chat, type 'exit' to quit
    uv run python main.py "What is a SparkSession?" --show-sources
    uv run python main.py --model gemini-3.5-flash --quiet

For every question it prints what the model decided: time and tokens per model call, which
tool it wants to call with which arguments, how long the tool took, and what came back.

The API key is read from GEMINI_API_KEY (or GOOGLE_API_KEY), or from .env.
For the web app with accounts and saved history, see DEPLOY.md (server/ + frontend/).
"""
import argparse
import json
import os
import sys
import time

from dotenv import load_dotenv

import rag_core as rc
import resources
import tools

DEFAULT_MODEL = os.environ.get("RAG_MODEL", "gemini-3.1-flash-lite")


def ask(question: str, messages: list, coll, embedder, args) -> None:
    mark = len(messages)                                # to roll back a failed turn cleanly
    messages.append(rc.user_message(question))
    started = time.perf_counter()
    try:
        for ev in rc.run_turn(messages, coll, embedder, model=args.model,
                              k=args.k, min_score=args.min_score):
            kind = ev["type"]
            if kind == "model" and not args.quiet:
                nxt = ("wants to call: " + ", ".join(ev["tool_names"])) if ev["tool_names"] else "final answer"
                print(f"  - model call: {ev['seconds']:.1f}s, {ev['prompt_tokens']} in / "
                      f"{ev['completion_tokens']} out tokens -> {nxt}", flush=True)
            elif kind == "tool" and not args.quiet:
                print(f"  - tool call: {ev['name']}({json.dumps(ev['args'], ensure_ascii=False)})", flush=True)
            elif kind == "tool_result" and not args.quiet:
                extra = f", {ev['new_sources']} passage(s)" if ev["new_sources"] else ""
                print(f"  - tool result: {ev['seconds']:.1f}s{extra}: {ev['preview']}", flush=True)
            elif kind == "text":
                print(f"\n{ev['text']}\n", flush=True)
            elif kind == "done":
                if ev["truncated"]:
                    print("[Stopped: too many tool rounds for one question.]")
                if args.show_sources:
                    print("Sources retrieved:" if ev["sources"] else "(No document search was used.)")
                    for i, h in enumerate(ev["sources"], 1):
                        page = f", page {h['page'] + 1}" if h.get("page") is not None else ""
                        print(f"  [{i}] {h['source']}{page}  (score {h['score']:.3f})")
        if not args.quiet:
            print(f"  (total {time.perf_counter() - started:.1f}s)")
    except rc.RagError as e:
        del messages[mark:]                             # drop the unanswered question and any partial turn
        print(f"Error: {e}", file=sys.stderr)


def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser(description="Chat with Gemini; it can search your Atlas documents.")
    ap.add_argument("question", nargs="?", help="question to ask; omit for an interactive chat")
    ap.add_argument("--model", default=DEFAULT_MODEL, help=f"Gemini model id (default {DEFAULT_MODEL})")
    ap.add_argument("--k", type=int, default=5, help="passages per search (default 5)")
    ap.add_argument("--min-score", type=float, default=0.5, help="minimum Atlas cosine score 0-1")
    ap.add_argument("--show-sources", action="store_true", help="list retrieved passages after each answer")
    ap.add_argument("--quiet", action="store_true", help="hide the per-step model/tool diagnostics")
    args = ap.parse_args()

    if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
        print("Note: GEMINI_API_KEY is not set - model calls will fail until you set it.")
    uri = os.environ.get("MONGODB_URI")
    if not uri:
        print("Note: MONGODB_URI is not set - the search tool will report an error if used.")
    embedder = resources.lazy_embedder()
    coll = resources.lazy_collection(uri) if uri else None

    print(f"Model: {rc.normalize_model(args.model)}")
    print("Tools: " + ", ".join(t.name for t in tools.DOCUMENT_TOOLS))
    print("Loading libraries in the background - you can start typing now.")
    resources.preload_async(*[r for r in (rc.sdk, embedder, coll) if r is not None])

    messages: list = []                                 # conversation memory
    if args.question:
        ask(args.question, messages, coll, embedder, args)
        return

    print("Chat (type 'exit' to quit).")
    while True:
        try:
            q = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if q.lower() in {"exit", "quit", ""}:
            break
        ask(q, messages, coll, embedder, args)


if __name__ == "__main__":
    main()
