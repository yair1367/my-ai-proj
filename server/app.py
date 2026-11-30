"""FastAPI app: accounts (SQLite), per-user chat history, RAG chat over SSE, and the built SPA."""
import asyncio
import json
import os
import queue
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

import rag_core as rc
import resources
import tools

from . import auth, history
from . import uploads as up
from .approvals import Approvals
from .dbservice import DbError, DbService
from .dbtools import DbToolService
from .hostguard import HostBlocked
from .schemas import ApprovalIn, ChatIn, ConnectionIn, LoginIn, RegisterIn
from .settings import Settings, load_settings
from .store import EmailTaken, FilenameTaken, NameTaken, Store
from .vault import Vault, VaultError

_END = object()                  # marks the end of a chat turn in the event queue

DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _public_sources(sources: list, user_id: int) -> list:
    """Hits as sent to the browser: no server file paths, no other users' ids, trimmed text.
    `scope` says whether a passage comes from the shared documents or from this user's own upload."""
    return [{"source": os.path.basename(s.get("source") or "unknown"), "page": s.get("page"),
             "score": round(float(s.get("score", 0)), 3), "text": (s.get("text") or "")[:400],
             "scope": "yours" if s.get("owner") == f"user:{user_id}" else "shared"}
            for s in sources]


def create_app(settings: Settings | None = None, *, store: Store | None = None, coll=None,
               embedder=None, preload: bool = True, db_connect=None, upload_process=None) -> FastAPI:
    load_dotenv()
    settings = settings or load_settings()
    store = store or Store(settings.database_path)
    embedder = embedder if embedder is not None else resources.lazy_embedder()
    if coll is None:
        uri = os.environ.get("MONGODB_URI")                   # Atlas: document vector search only
        coll = resources.lazy_collection(uri) if uri else None

    @asynccontextmanager
    async def lifespan(_app):
        if preload:     # warm the Gemini SDK, embedding model and Atlas connection in the background
            resources.preload_async(*[r for r in (rc.sdk, embedder, coll) if r is not None])
        yield

    app = FastAPI(title="Document chat", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings, app.state.store = settings, store
    app.state.throttle = auth.LoginThrottle()
    app.state.chat_limiter = auth.UsageLimiter(settings.chat_limit_per_hour)
    # Database tool: encrypted credentials, the driver wrapper (injectable for tests), pending approvals.
    vault = Vault(settings.secret_key, Path(settings.database_path).resolve().parent)
    dbservice = DbService(settings, vault, connect=db_connect)
    approvals = Approvals()
    app.state.approvals = approvals
    # File uploads: a body-size guard, an hourly cap, and one background worker (marks jobs of a previous run failed).
    max_upload_bytes = settings.max_upload_mb * 1024 * 1024
    app.add_middleware(up.UploadBodyLimit, path="/api/files", limit=max_upload_bytes + 256 * 1024)
    app.state.upload_limiter = auth.UsageLimiter(settings.uploads_per_hour)
    upload_manager = up.UploadManager(store, coll, embedder, settings, process=upload_process or up.process_upload)
    app.state.upload_manager = upload_manager

    def start_session(response: Response, user_id: int) -> None:
        token = auth.new_token()
        ttl = settings.session_days * 86400
        store.create_session(user_id, token, ttl)
        response.set_cookie(auth.COOKIE_NAME, token, max_age=ttl, httponly=True, samesite="lax",
                            secure=settings.cookie_secure, path="/")

    # ---------- accounts ----------
    @app.post("/api/auth/register", status_code=201)
    def register(body: RegisterIn, request: Request, response: Response):
        auth.check_origin(request)
        if settings.invite_code and body.invite_code != settings.invite_code:
            raise HTTPException(status_code=403, detail="A valid invite code is required.")
        email = body.email.strip().lower()
        try:
            user_id = store.create_user(email, auth.hash_password(body.password))
        except EmailTaken:
            raise HTTPException(status_code=409, detail="An account with this email already exists.")
        start_session(response, user_id)
        return {"email": email}

    @app.post("/api/auth/login")
    def login(body: LoginIn, request: Request, response: Response):
        auth.check_origin(request)
        email = body.email.strip().lower()
        key = f"{request.client.host if request.client else '?'}|{email}"
        if app.state.throttle.blocked(key):
            raise HTTPException(status_code=429, detail="Too many failed attempts. Try again in a few minutes.")
        user = store.get_user_by_email(email)
        if user is None:
            auth.burn_verify(body.password)
            ok = False
        else:
            ok = auth.verify_password(user["password_hash"], body.password)
        if not ok:
            app.state.throttle.fail(key)
            raise HTTPException(status_code=401, detail="Incorrect email or password.")   # same message either way
        app.state.throttle.reset(key)
        start_session(response, user["id"])
        return {"email": user["email"]}

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response):
        auth.check_origin(request)
        token = request.cookies.get(auth.COOKIE_NAME)
        if token:
            store.delete_session(token)
        response.delete_cookie(auth.COOKIE_NAME, path="/")
        return {"ok": True}

    @app.get("/api/me")
    def me(user=Depends(auth.current_user)):
        return {"email": user["email"]}

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    # ---------- chat ----------
    @app.post("/api/chat")
    async def chat(body: ChatIn, request: Request, user=Depends(auth.current_user)):
        auth.check_origin(request)
        # Users never supply a key: every chat uses the server's own Gemini key.
        key = settings.gemini_api_key
        if not key:
            raise HTTPException(status_code=503,
                                detail="The server has no Gemini API key configured. Set GEMINI_API_KEY and restart.")
        user_id = user["id"]
        if not app.state.chat_limiter.allow(user_id):
            raise HTTPException(
                status_code=429,
                detail=f"Message limit reached ({settings.chat_limit_per_hour} per hour). Please try again later.")
        messages = await run_in_threadpool(history.recent_context, store, user_id, settings.history_turns)
        messages.append(rc.user_message(body.message))

        # The model loop runs in a worker thread and pushes events into a queue. Tools can push events
        # too (e.g. "approval needed") while they are blocked waiting for the user, which is why the
        # loop cannot simply be iterated inside the response generator.
        events: queue.Queue = queue.Queue()
        cancel = threading.Event()
        services = DbToolService(user_id=user_id, store=store, db=dbservice, approvals=approvals,
                                 settings=settings, emit=events.put, cancel=cancel)

        def worker():
            try:
                for ev in rc.run_turn(messages, coll, embedder, model=body.model, api_key=key,
                                      k=settings.retrieval_k, min_score=settings.min_score, max_rounds=8,
                                      enabled_tools=tools.TOOLS, services=services,
                                      doc_owners=["shared", f"user:{user_id}"]):
                    events.put(ev)
            except rc.RagError as e:
                events.put({"type": "error", "message": str(e)})
            except Exception:
                events.put({"type": "error", "message": "Something went wrong on the server."})
            finally:
                events.put(_END)

        threading.Thread(target=worker, daemon=True, name=f"chat-{user_id}").start()

        async def stream():
            text_parts, tool_labels = [], []
            try:
                while True:
                    try:
                        ev = await asyncio.to_thread(events.get, True, 1.0)
                    except queue.Empty:
                        if await request.is_disconnected():
                            return
                        yield ": keep-alive\n\n"          # SSE comment: keeps proxies from closing an idle stream
                        continue
                    if ev is _END:
                        return
                    kind = ev["type"]
                    if kind == "done":
                        sources = _public_sources(ev["sources"], user_id)
                        answer = "\n\n".join(text_parts).strip() or "(no answer)"
                        await run_in_threadpool(store.add_exchange, user_id, body.message, answer,
                                                tool_labels, sources, rc.normalize_model(body.model))
                        yield _sse({"type": "done", "sources": sources, "truncated": ev["truncated"]})
                    elif kind == "text":
                        text_parts.append(ev["text"])
                        yield _sse(ev)
                    elif kind == "tool":
                        tool_labels.append(ev["label"])
                        yield _sse({"type": "tool", "name": ev["name"], "args": ev["args"], "label": ev["label"]})
                    elif kind == "tool_result":
                        yield _sse({k: ev[k] for k in ("type", "name", "seconds", "preview", "new_sources")})
                    elif kind == "approval_result":
                        tool_labels.append(f"SQL write on {ev['connection']}: {ev['status']}")
                        yield _sse(ev)
                    else:     # model, error, approval_required
                        yield _sse(ev)
            finally:
                cancel.set()      # the client is gone or the turn is over: release any blocked approval wait

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    # ---------- database connections ----------
    def _public_connection(row) -> dict:      # never includes the password
        return {"id": row["id"], "name": row["name"], "kind": row["kind"], "host": row["host"],
                "port": row["port"], "database": row["database"], "username": row["username"],
                "sslmode": row["sslmode"]}

    @app.get("/api/connections")
    def list_connections(user=Depends(auth.current_user)):
        return [_public_connection(r) for r in store.list_connections(user["id"])]

    @app.post("/api/connections", status_code=201)
    def add_connection(body: ConnectionIn, request: Request, user=Depends(auth.current_user)):
        auth.check_origin(request)
        if store.count_connections(user["id"]) >= settings.max_connections_per_user:
            raise HTTPException(status_code=409,
                                detail=f"You can save at most {settings.max_connections_per_user} connections.")
        try:
            params = dbservice.build_params(body.host, body.port, body.database, body.username,
                                            body.password, body.sslmode)
        except HostBlocked as e:
            raise HTTPException(status_code=400, detail=str(e))
        try:
            dbservice.test(params)                  # must work before it is saved
        except DbError as e:
            raise HTTPException(status_code=400, detail=str(e))
        try:
            store.add_connection(user["id"], body.name.strip(), body.kind, body.host.strip(), body.port,
                                 body.database, body.username, vault.encrypt(body.password), body.sslmode)
        except NameTaken:
            raise HTTPException(status_code=409, detail="You already have a connection with this name.")
        return _public_connection(store.get_connection_by_name(user["id"], body.name.strip()))

    @app.delete("/api/connections/{conn_id}")
    def delete_connection(conn_id: int, request: Request, user=Depends(auth.current_user)):
        auth.check_origin(request)
        if not store.delete_connection(user["id"], conn_id):
            raise HTTPException(status_code=404, detail="Connection not found.")
        return {"ok": True}

    @app.post("/api/approvals/{approval_id}")
    def decide_approval(approval_id: str, body: ApprovalIn, request: Request, user=Depends(auth.current_user)):
        auth.check_origin(request)
        outcome = approvals.resolve(approval_id, user["id"], body.approve)
        if outcome == "missing":
            raise HTTPException(status_code=404, detail="This request is no longer waiting for a decision.")
        if outcome == "already":
            raise HTTPException(status_code=409, detail="This request was already decided.")
        return {"status": "approved" if body.approve else "rejected"}

    # ---------- uploaded files ----------
    def _public_upload(row) -> dict:
        return {"id": row["id"], "filename": row["filename"], "size_bytes": row["size_bytes"], "kind": row["kind"],
                "status": row["status"], "progress": row["progress"], "chunks": row["chunks"],
                "error": row["error"], "created_at": row["created_at"]}

    @app.get("/api/files")
    def list_files(user=Depends(auth.current_user)):
        return [_public_upload(r) for r in store.list_uploads(user["id"])]

    @app.post("/api/files", status_code=202)
    async def upload_file(request: Request, file: UploadFile, user=Depends(auth.current_user)):
        auth.check_origin(request)
        if coll is None:
            raise HTTPException(status_code=503, detail="Document storage is not configured on this server "
                                                        "(MONGODB_URI).")
        if not app.state.upload_limiter.allow(user["id"]):
            raise HTTPException(status_code=429,
                                detail=f"Upload limit reached ({settings.uploads_per_hour} per hour). Try again later.")
        filename = up.safe_filename(file.filename)
        data = await file.read(max_upload_bytes + 1)
        try:
            kind = up.validate(data, filename, max_upload_bytes)
        except up.UploadError as e:
            raise HTTPException(status_code={"type": 415, "size": 413}.get(e.code, 400), detail=str(e))
        if store.count_uploads(user["id"]) >= settings.max_files_per_user:
            raise HTTPException(status_code=409,
                                detail=f"You can keep at most {settings.max_files_per_user} files. Delete one first.")
        upload_id = uuid.uuid4().hex
        try:
            store.add_upload(upload_id, user["id"], filename, len(data), kind)
        except FilenameTaken:
            raise HTTPException(status_code=409,
                                detail="You already uploaded a file with this name. Delete it first to replace it.")
        try:
            upload_manager.submit(upload_id=upload_id, user_id=user["id"], filename=filename, kind=kind, data=data)
        except up.QueueFull:
            store.delete_upload(user["id"], upload_id)
            raise HTTPException(status_code=429,
                                detail="The server is busy processing other files. Please try again in a minute.")
        return _public_upload(store.get_upload(user["id"], upload_id))

    @app.delete("/api/files/{upload_id}")
    def delete_file(upload_id: str, request: Request, user=Depends(auth.current_user)):
        auth.check_origin(request)
        if store.get_upload(user["id"], upload_id) is None:          # also covers other users' ids
            raise HTTPException(status_code=404, detail="File not found.")
        upload_manager.cancel(upload_id)                              # stops a running job and cleans its passages
        if coll is not None:
            try:                                                      # owner comes from the session, never the request
                coll.delete_many({"file_id": upload_id, "owner": f"user:{user['id']}"})
            except Exception:
                raise HTTPException(status_code=502, detail="Could not remove the file's passages from the search "
                                                            "index. Please try again.")
        store.delete_upload(user["id"], upload_id)
        return {"ok": True}

    # ---------- history ----------
    @app.get("/api/history")
    def get_history(user=Depends(auth.current_user)):
        return [{"id": r["id"], "ts": r["ts"], "role": r["role"], "text": r["text"],
                 "tools": json.loads(r["tools"]), "sources": json.loads(r["sources"]), "model": r["model"]}
                for r in store.all_messages(user["id"])]

    @app.get("/api/history.md")
    def history_markdown(user=Depends(auth.current_user)):
        md = history.to_markdown(user["email"], store.all_messages(user["id"]))
        return Response(md, media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="chat-history.md"'})

    @app.delete("/api/history")
    def delete_history(request: Request, user=Depends(auth.current_user)):
        auth.check_origin(request)
        return {"deleted": store.clear_messages(user["id"])}

    # ---------- the built React app ----------
    if DIST.is_dir():
        if (DIST / "assets").is_dir():
            app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            if path.startswith("api/"):
                raise HTTPException(status_code=404)
            candidate = (DIST / path).resolve()
            if path and candidate.is_file() and candidate.is_relative_to(DIST.resolve()):
                return FileResponse(candidate)
            return FileResponse(DIST / "index.html")

    return app
