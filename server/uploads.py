"""
File uploads: validation, in-memory loading, and a background worker that puts the text into the Atlas vector index.

The chunk / embed / store steps are the ones in mongodb_rag.py (chunking, embed, store), called unchanged.
What this module adds around them: safe handling of untrusted bytes (nothing is written to disk and the file
name is only a label), per-user ownership on every stored passage, progress reporting, cancellation, and
cleanup so a failed or cancelled upload leaves no passages behind.

Every stored passage carries:  owner ("user:<id>"), file_id, source (file name), page, chunk_index, text, embedding
"""
import io
import logging
import queue
import re
import threading
from dataclasses import dataclass

from langchain_core.documents import Document
from pypdf import PdfReader

log = logging.getLogger("uploads")

ALLOWED_EXTENSIONS = {".pdf": "pdf", ".txt": "text", ".md": "text", ".csv": "text"}
ACCEPTED_TYPES_TEXT = "PDF, TXT, MD or CSV"
EMBED_BATCH = 32
STORE_BATCH = 200
MAX_EXTRACTED_CHARS = 2_000_000


class UploadError(Exception):
    """A problem with the file that can be shown to the user. `code` is one of: type, size, content."""

    def __init__(self, message: str, code: str = "content"):
        super().__init__(message)
        self.code = code


class Cancelled(Exception):
    """The upload was cancelled (the user deleted it while it was being processed)."""


class QueueFull(Exception):
    """Too many files are already waiting to be processed."""


# ---------- validation ----------
def safe_filename(name: str | None) -> str:
    """A display label only: no directories, no control characters, bounded length."""
    base = re.split(r"[\\/]", name or "")[-1]
    base = re.sub(r"[\x00-\x1f\x7f]", "", base)
    base = " ".join(base.split()).strip(". ")
    if not base:
        return "file"
    if len(base) > 120:
        stem, dot, ext = base.rpartition(".")
        base = (stem[:115] + "." + ext) if dot and len(ext) <= 5 else base[:120]
    return base


def detect_kind(filename: str) -> str:
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    kind = ALLOWED_EXTENSIONS.get(ext)
    if kind is None:
        raise UploadError(f"Unsupported file type. Please upload a {ACCEPTED_TYPES_TEXT} file.", "type")
    return kind


def validate(data: bytes, filename: str, max_bytes: int) -> str:
    """Check type, size and content signature. Returns the kind ("pdf" or "text")."""
    kind = detect_kind(filename)
    if len(data) > max_bytes:
        raise UploadError(f"The file is larger than {max_bytes // (1024 * 1024)} MB.", "size")
    if not data:
        raise UploadError("The file is empty.")
    if kind == "pdf" and not data.startswith(b"%PDF-"):
        raise UploadError("This file does not look like a PDF.")
    if kind == "text" and b"\x00" in data[:8192]:
        raise UploadError("This looks like a binary file, not text.")
    return kind


# ---------- loading (in memory) ----------
def _decode_text(data: bytes) -> str:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def load_pages(data: bytes, kind: str, source: str, *, max_pdf_pages: int = 300,
               max_chars: int = MAX_EXTRACTED_CHARS) -> list[Document]:
    """The file as LangChain Documents (what mongodb_rag.chunking expects): one per PDF page, or one for text."""
    if kind == "pdf":
        try:
            reader = PdfReader(io.BytesIO(data), strict=False)
            if reader.is_encrypted and not reader.decrypt(""):
                raise UploadError("This PDF is password-protected, which is not supported.")
            if len(reader.pages) > max_pdf_pages:
                raise UploadError(f"This PDF has more than {max_pdf_pages} pages.")
            pages, total = [], 0
            for i, page in enumerate(reader.pages):
                text = (page.extract_text() or "").strip()
                total += len(text)
                if total > max_chars:
                    raise UploadError("This PDF contains too much text.")
                if text:
                    pages.append(Document(page_content=text, metadata={"source": source, "page": i}))
        except UploadError:
            raise
        except Exception as e:                       # pypdf raises many different errors on damaged files
            raise UploadError("Could not read this PDF (it may be damaged).") from e
    else:
        text = _decode_text(data).strip()
        if len(text) > max_chars:
            raise UploadError("This file contains too much text.")
        pages = [Document(page_content=text, metadata={"source": source})] if text else []
    if not pages:
        raise UploadError("No readable text was found (scanned images are not supported).")
    return pages


# ---------- processing ----------
def process_upload(coll, embedder, *, owner: str, file_id: str, filename: str, data: bytes, kind: str,
                   progress=None, cancel: threading.Event | None = None, max_chunks: int | None = None,
                   max_pdf_pages: int = 300, rag=None) -> int:
    """Chunk, embed and store one file with mongodb_rag's functions. Returns the number of passages stored.

    Progress is 0-100 (loading ~5%, embedding ~85%, storing ~10%). On any failure or cancel, everything already
    stored for this (file_id, owner) is deleted before the exception propagates.
    """
    if rag is None:
        import mongodb_rag as rag          # imported late: it pulls in LangChain, which the web app loads lazily

    def report(pct: float):
        if progress:
            progress(max(0, min(100, int(pct))))

    def check():
        if cancel is not None and cancel.is_set():
            raise Cancelled()

    report(2)
    pages = load_pages(data, kind, filename, max_pdf_pages=max_pdf_pages)
    chunks = rag.chunking(pages)
    if max_chunks is not None and len(chunks) > max_chunks:
        raise UploadError(f"This file would add {len(chunks)} passages, more than your remaining allowance "
                          f"of {max_chunks}. Delete another file first.")
    report(5)
    try:
        docs: list[dict] = []
        for start in range(0, len(chunks), EMBED_BATCH):
            check()
            docs += rag.embed(chunks[start:start + EMBED_BATCH], embedder)
            report(5 + 85 * len(docs) / len(chunks))
        for i, doc in enumerate(docs):         # ownership is attached here, never taken from the request
            doc["owner"], doc["file_id"], doc["chunk_index"] = owner, file_id, i
        for start in range(0, len(docs), STORE_BATCH):
            check()
            rag.store(docs[start:start + STORE_BATCH], coll)
            report(90 + 10 * min(start + STORE_BATCH, len(docs)) / len(docs))
    except BaseException:
        try:
            coll.delete_many({"file_id": file_id, "owner": owner})
        except Exception:
            log.exception("could not clean up partial upload %s", file_id)
        raise
    report(100)
    return len(chunks)


class _TooLarge(Exception):
    pass


class UploadBodyLimit:
    """ASGI middleware: reject an upload body over `limit` bytes while it is being received.

    FastAPI parses a multipart body (spooling large parts to a temp file) before our handler runs, so a size check in
    the handler alone would let a client stream gigabytes first. This counts the bytes as they arrive, so the limit
    holds even when the client sends no Content-Length or lies about it.
    """

    def __init__(self, app, *, path: str, limit: int):
        self.app, self.path, self.limit = app, path, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] != self.path:
            return await self.app(scope, receive, send)
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > self.limit:
            return await self._reject(send)
        received = 0
        rejected = False

        async def limited_receive():
            nonlocal received, rejected
            message = await receive()
            if message["type"] == "http.request" and not rejected:
                received += len(message.get("body", b""))
                if received > self.limit:
                    rejected = True
                    # Answer right now: FastAPI turns any error raised while reading the body into its own
                    # "400 error parsing the body", so the 413 cannot be produced by raising.
                    await self._reject(send)
                    raise _TooLarge()
            return message

        async def guarded_send(message):
            if not rejected:                      # after our 413, drop whatever the app tries to send
                await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except Exception:
            if not rejected:
                raise

    @staticmethod
    async def _reject(send):
        body = b'{"detail":"The file is too large."}'
        await send({"type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                                (b"connection", b"close")]})
        await send({"type": "http.response.body", "body": body})


@dataclass
class Job:
    upload_id: str
    user_id: int
    filename: str
    kind: str
    data: bytes | None


class UploadManager:
    """One background worker, one file at a time (embedding is CPU heavy), with a bounded waiting line."""

    def __init__(self, store, coll, embedder, settings, process=process_upload):
        self.store, self.coll, self.embedder, self.settings, self._process = store, coll, embedder, settings, process
        self._queue: queue.Queue = queue.Queue(maxsize=settings.upload_queue_max)
        self._cancels: dict[str, threading.Event] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        # Jobs from a previous process are gone (their bytes lived in memory): tell the users.
        store.fail_unfinished_uploads("The server restarted before this file finished. Please upload it again.")

    def submit(self, *, upload_id: str, user_id: int, filename: str, kind: str, data: bytes) -> None:
        cancel = threading.Event()
        with self._lock:
            self._cancels[upload_id] = cancel
        try:
            self._queue.put_nowait(Job(upload_id, user_id, filename, kind, data))
        except queue.Full:
            with self._lock:
                self._cancels.pop(upload_id, None)
            raise QueueFull() from None
        self._ensure_worker()

    def cancel(self, upload_id: str) -> None:
        with self._lock:
            event = self._cancels.get(upload_id)
        if event:
            event.set()

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, daemon=True, name="upload-worker")
                self._thread.start()

    def _loop(self) -> None:
        while True:
            job = self._queue.get()
            try:
                self._run(job)
            except Exception:                       # never let the worker die
                log.exception("upload worker error")
            finally:
                job.data = None                      # drop the file's bytes
                with self._lock:
                    self._cancels.pop(job.upload_id, None)
                self._queue.task_done()

    def _run(self, job: Job) -> None:
        with self._lock:
            cancel = self._cancels.get(job.upload_id)
        if cancel is None or cancel.is_set():
            return                                   # deleted while waiting in line
        s = self.store
        s.update_upload(job.upload_id, status="processing", progress=1)
        last = [1]

        def progress(pct: int):
            if pct != last[0]:
                last[0] = pct
                s.update_upload(job.upload_id, progress=pct)

        try:
            remaining = max(0, self.settings.max_chunks_per_user - s.stored_chunks(job.user_id))
            n = self._process(self.coll, self.embedder, owner=f"user:{job.user_id}", file_id=job.upload_id,
                              filename=job.filename, data=job.data, kind=job.kind, progress=progress,
                              cancel=cancel, max_chunks=remaining, max_pdf_pages=self.settings.max_pdf_pages)
            s.update_upload(job.upload_id, status="ready", progress=100, chunks=n, error=None)
        except Cancelled:
            pass                                     # the endpoint that cancelled it removes the row
        except UploadError as e:
            s.update_upload(job.upload_id, status="error", error=str(e))
        except Exception:
            log.exception("processing %s failed", job.upload_id)
            s.update_upload(job.upload_id, status="error",
                            error="Could not process this file right now. Please try again later.")
