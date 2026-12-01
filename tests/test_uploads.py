"""File uploads: validation, background ingestion through mongodb_rag, ownership, limits and search scoping."""
import io
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter

import rag_core as rc
import tools.search_documents as sd
from conftest import PASSWORD, SERVER_KEY, login, register, sse_events
from fakes import FakeColl, FakeEmbedder, make_pdf
from server import uploads as up
from server.app import create_app
from server.settings import Settings

TEXT = ("The zebrafish migration study covers many rivers and lakes. " * 40).encode()      # a handful of chunks


@pytest.fixture
def coll():
    return FakeColl()


@pytest.fixture
def embedder():
    return FakeEmbedder()


def make_app(tmp_path, coll, embedder, process=None, **overrides):
    overrides.setdefault("gemini_api_key", SERVER_KEY)
    settings = Settings(database_path=str(tmp_path / "app.db"), **overrides)
    return create_app(settings, coll=coll, embedder=embedder, preload=False, upload_process=process)


@pytest.fixture
def app(tmp_path, coll, embedder):
    return make_app(tmp_path, coll, embedder)


@pytest.fixture
def client(app):
    c = TestClient(app)
    assert register(c).status_code == 200
    return c


def upload(c, name="notes.txt", data=TEXT, ctype="text/plain"):
    return c.post("/api/files", files={"file": (name, data, ctype)})


def wait_done(c, upload_id, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        row = next(r for r in c.get("/api/files").json() if r["id"] == upload_id)
        if row["status"] in ("ready", "error"):
            return row
        time.sleep(0.02)
    raise AssertionError("upload did not finish")


def wait_idle(app, timeout=10.0):
    q = app.state.upload_manager._queue
    end = time.monotonic() + timeout
    while q.unfinished_tasks and time.monotonic() < end:
        time.sleep(0.02)
    assert q.unfinished_tasks == 0, "worker did not become idle"


def encrypted_pdf() -> bytes:
    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(make_pdf(["secret words"]))))
    writer.encrypt("hunter2")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


# ====================== happy paths ======================
def test_text_upload_is_ingested_with_ownership_metadata(client, coll):
    r = upload(client)
    assert r.status_code == 202
    body = r.json()
    assert body["filename"] == "notes.txt" and body["status"] in ("queued", "processing", "ready")
    row = wait_done(client, body["id"])
    assert row["status"] == "ready" and row["progress"] == 100 and row["error"] is None
    assert row["chunks"] == len(coll.docs) > 1
    for i, d in enumerate(coll.docs):
        assert d["owner"] == "user:1" and d["file_id"] == body["id"]
        assert d["source"] == "notes.txt" and d["page"] is None and d["chunk_index"] == i
        assert len(d["embedding"]) == FakeEmbedder.DIM and d["text"]
    assert "password" not in r.text and "data" not in body


def test_pdf_keeps_page_numbers(client, coll):
    pdf = make_pdf(["alpha first page", "bravo second page", "charlie third page"])
    assert PdfReader(io.BytesIO(pdf)).pages[1].extract_text().strip() == "bravo second page"     # sanity
    row = wait_done(client, upload(client, "report.pdf", pdf, "application/pdf").json()["id"])
    assert row["status"] == "ready"
    pages = {d["page"]: d["text"] for d in coll.docs}
    assert set(pages) == {0, 1, 2} and "bravo" in pages[1]
    assert all(d["source"] == "report.pdf" for d in coll.docs)


@pytest.mark.parametrize("name,data", [("readme.md", b"# Title\n\nSome *markdown* text."),
                                       ("table.csv", b"id,name\n1,Ann\n2,Bob\n"),
                                       ("legacy.txt", "caf\u00e9 cr\u00e8me".encode("cp1252"))])
def test_markdown_csv_and_legacy_encodings(client, coll, name, data):
    row = wait_done(client, upload(client, name, data).json()["id"])
    assert row["status"] == "ready", row
    assert coll.docs and all(d["owner"] == "user:1" for d in coll.docs)


def test_files_are_listed_per_user(app, client):
    upload(client, "mine.txt")
    bob = TestClient(app)
    register(bob, "bob@example.com")
    assert [f["filename"] for f in client.get("/api/files").json()] == ["mine.txt"]
    assert bob.get("/api/files").json() == []


def test_delete_removes_passages_and_record(client, coll):
    fid = upload(client).json()["id"]
    wait_done(client, fid)
    assert client.delete(f"/api/files/{fid}").json() == {"ok": True}
    assert coll.docs == [] and client.get("/api/files").json() == []
    assert coll.deleted[-1] == {"file_id": fid, "owner": "user:1"}              # scoped by owner from the session


def test_another_user_cannot_delete_my_file(app, client, coll):
    fid = upload(client).json()["id"]
    wait_done(client, fid)
    n = len(coll.docs)
    bob = TestClient(app)
    register(bob, "bob@example.com")
    assert bob.delete(f"/api/files/{fid}").status_code == 404
    assert len(coll.docs) == n and len(client.get("/api/files").json()) == 1


def test_duplicate_file_name_is_rejected_case_insensitively(client):
    assert upload(client, "notes.txt").status_code == 202
    assert upload(client, "NOTES.TXT").status_code == 409


# ====================== validation ======================
@pytest.mark.parametrize("name,data,status", [
    ("malware.exe", b"MZ\x90\x00", 415),
    ("page.html", b"<html></html>", 415),
    ("archive.zip", b"PK\x03\x04", 415),
    ("noextension", b"hello", 415),
    ("empty.txt", b"", 400),
    ("fake.pdf", b"this is not a pdf", 400),
    ("binary.txt", b"abc\x00\x01\x02def", 400),
])
def test_bad_files_are_refused_before_processing(client, coll, name, data, status):
    r = upload(client, name, data)
    assert r.status_code == status, r.text
    assert client.get("/api/files").json() == [] and coll.docs == []


def test_path_like_file_names_become_plain_labels(client, coll):
    r = upload(client, "../../etc/passwd.txt")
    assert r.status_code == 202 and r.json()["filename"] == "passwd.txt"
    wait_done(client, r.json()["id"])
    assert {d["source"] for d in coll.docs} == {"passwd.txt"}


def test_oversize_files_are_rejected(tmp_path, coll, embedder):
    c = TestClient(make_app(tmp_path, coll, embedder, max_upload_mb=1))
    register(c)
    assert upload(c, "a.txt", b"x" * (1024 * 1024 + 10)).status_code == 413            # caught by validation
    assert upload(c, "b.txt", b"x" * (3 * 1024 * 1024)).status_code == 413            # caught while receiving
    assert c.get("/api/files").json() == []


def test_body_limit_holds_without_a_content_length(tmp_path, coll, embedder):
    c = TestClient(make_app(tmp_path, coll, embedder, max_upload_mb=1))
    register(c)
    received = []

    def chunks():                                          # valid multipart, streamed: no Content-Length to trust
        yield (b'--zzz\r\nContent-Disposition: form-data; name="file"; filename="big.txt"\r\n'
               b"Content-Type: text/plain\r\n\r\n")
        for _ in range(40):                                # 4 MB in total, limit is about 1.25 MB
            received.append(1)
            yield b"x" * (100 * 1024)
        yield b"\r\n--zzz--\r\n"

    r = c.post("/api/files", content=chunks(), headers={"content-type": "multipart/form-data; boundary=zzz"})
    assert r.status_code == 413 and "too large" in r.json()["detail"]
    assert c.get("/api/files").json() == [] and coll.docs == []


@pytest.mark.parametrize("name,data,expect", [
    ("locked.pdf", encrypted_pdf(), "password-protected"),
    ("blank.pdf", make_pdf([""]), "No readable text"),
    ("blank.txt", b"   \n\t  \n", "No readable text"),
])
def test_unreadable_files_end_in_a_clear_error_and_store_nothing(client, coll, name, data, expect):
    row = wait_done(client, upload(client, name, data).json()["id"])
    assert row["status"] == "error" and expect in row["error"]
    assert coll.docs == []


def test_damaged_pdf_ends_in_error(client, coll):
    row = wait_done(client, upload(client, "bad.pdf", b"%PDF-1.4\n\x00\x01garbage garbage").json()["id"])
    assert row["status"] == "error" and coll.docs == []


def test_pdf_page_cap(tmp_path, coll, embedder):
    c = TestClient(make_app(tmp_path, coll, embedder, max_pdf_pages=2))
    register(c)
    row = wait_done(c, upload(c, "long.pdf", make_pdf(["a b c", "d e f", "g h i"])).json()["id"])
    assert row["status"] == "error" and "more than 2 pages" in row["error"] and coll.docs == []


# ====================== quotas and limits ======================
def test_file_count_quota(tmp_path, coll, embedder):
    c = TestClient(make_app(tmp_path, coll, embedder, max_files_per_user=2))
    register(c)
    assert upload(c, "a.txt").status_code == 202 and upload(c, "b.txt").status_code == 202
    r = upload(c, "c.txt")
    assert r.status_code == 409 and "at most 2" in r.json()["detail"]


def test_passage_quota_counts_what_is_already_stored(tmp_path, coll, embedder):
    app = make_app(tmp_path, coll, embedder, max_chunks_per_user=3)
    c = TestClient(app)
    register(c)
    assert wait_done(c, upload(c, "small.txt", b"one short note").json()["id"])["chunks"] == 1
    big = wait_done(c, upload(c, "big.txt", TEXT).json()["id"])
    assert big["status"] == "error" and "remaining allowance of 2" in big["error"]
    assert len(coll.docs) == 1                                                  # only the small file is stored


def test_hourly_upload_limit(tmp_path, coll, embedder):
    c = TestClient(make_app(tmp_path, coll, embedder, uploads_per_hour=2))
    register(c)
    assert [upload(c, f"f{i}.txt").status_code for i in range(2)] == [202, 202]
    assert upload(c, "f3.txt").status_code == 429


def test_full_queue_says_busy_and_leaves_no_record(tmp_path, coll, embedder):
    started, release = threading.Event(), threading.Event()

    def slow(coll, embedder, **kw):
        started.set()
        assert release.wait(10)
        return 1

    app = make_app(tmp_path, coll, embedder, process=slow, upload_queue_max=1)
    c = TestClient(app)
    register(c)
    a = upload(c, "a.txt").json()["id"]
    assert started.wait(5)                                                      # a is being processed
    b = upload(c, "b.txt").json()["id"]                                         # b waits in line
    r = upload(c, "c.txt")                                                      # line is full
    assert r.status_code == 429 and "busy" in r.json()["detail"]
    assert {f["filename"] for f in c.get("/api/files").json()} == {"a.txt", "b.txt"}
    release.set()
    assert wait_done(c, a)["status"] == "ready" and wait_done(c, b)["status"] == "ready"


# ====================== failure handling ======================
def test_failed_insert_cleans_up_partial_passages(client, coll):
    coll.fail_insert_on_call = 2                                                # first batch stored, second fails
    big = (b"word " * 20000)
    row = wait_done(client, upload(client, "big.txt", big).json()["id"])
    assert row["status"] == "error" and "try again later" in row["error"]
    assert coll.insert_calls == 2 and coll.docs == []                           # the first batch was removed again


def test_deleting_while_processing_cancels_and_cleans_up(app, client, coll, embedder):
    embedder.gate = threading.Event()
    fid = upload(client, "slow.txt", b"word " * 20000).json()["id"]
    end = time.monotonic() + 5
    while embedder.calls < 1 and time.monotonic() < end:
        time.sleep(0.01)
    assert embedder.calls == 1                                                  # worker is inside the first batch
    assert client.delete(f"/api/files/{fid}").status_code == 200
    embedder.gate.set()                                                         # let the worker notice the cancel
    wait_idle(app)
    assert coll.docs == [] and coll.insert_calls == 0 and client.get("/api/files").json() == []


def test_jobs_interrupted_by_a_restart_are_marked_failed(tmp_path, coll, embedder):
    started, release = threading.Event(), threading.Event()

    def stuck(coll, embedder, **kw):
        started.set()
        release.wait(10)
        return 1

    first = make_app(tmp_path, coll, embedder, process=stuck)
    c1 = TestClient(first)
    register(c1)
    fid = upload(c1, "a.txt").json()["id"]
    assert started.wait(5)
    second = TestClient(make_app(tmp_path, coll, embedder))                     # "restart": new process, same database
    login(second)
    row = next(r for r in second.get("/api/files").json() if r["id"] == fid)
    assert row["status"] == "error" and "restarted" in row["error"]
    release.set()


def test_progress_is_reported_in_order_up_to_100(coll, embedder):
    seen = []
    n = up.process_upload(coll, embedder, owner="user:1", file_id="f1", filename="a.txt", data=b"word " * 5000,
                          kind="text", progress=seen.append)
    assert n == len(coll.docs) and seen == sorted(seen) and seen[0] >= 1 and seen[-1] == 100


# ====================== access control ======================
def test_upload_endpoints_need_login_and_same_origin(app, client):
    anon = TestClient(app)
    assert anon.get("/api/files").status_code == 401
    assert upload(anon).status_code == 401
    assert anon.delete("/api/files/abc").status_code == 401
    evil = {"Origin": "https://evil.example"}
    assert client.post("/api/files", files={"file": ("a.txt", b"hello")}, headers=evil).status_code == 403
    fid = upload(client).json()["id"]
    assert client.delete(f"/api/files/{fid}", headers=evil).status_code == 403


def test_storage_not_configured_gives_a_clear_error(tmp_path, embedder, monkeypatch):
    monkeypatch.delenv("MONGODB_URI", raising=False)
    c = TestClient(create_app(Settings(database_path=str(tmp_path / "app.db")), coll=None, embedder=embedder,
                              preload=False))
    register(c)
    r = upload(c)
    assert r.status_code == 503 and "MONGODB_URI" in r.json()["detail"]


# ====================== helpers ======================
@pytest.mark.parametrize("raw,expected", [
    ("report.pdf", "report.pdf"), ("../../etc/passwd", "passwd"), ("C:\\Users\\x\\secret.txt", "secret.txt"),
    ("a/b/c.md", "c.md"), ("we\x00ird\nname.txt", "weirdname.txt"), ("   ", "file"), (None, "file"), ("...", "file"),
])
def test_safe_filename(raw, expected):
    assert up.safe_filename(raw) == expected


def test_safe_filename_truncates_but_keeps_the_extension():
    name = up.safe_filename("x" * 300 + ".pdf")
    assert len(name) <= 120 and name.endswith(".pdf")


def test_text_decoding_handles_bom_crlf_and_cp1252():
    assert up.load_pages(b"\xef\xbb\xbfhello\r\nworld", "text", "a.txt")[0].page_content == "hello\nworld"
    assert up.load_pages("na\u00efve caf\u00e9".encode("cp1252"), "text", "a.txt")[0].page_content == "na\u00efve caf\u00e9"


# ====================== search scoping ======================
def _seed(coll, embedder):
    for owner, fid, text in [("user:1", "f1", "alpha apples grow here"), ("user:2", "f2", "alpha oranges grow there")]:
        up.process_upload(coll, embedder, owner=owner, file_id=fid, filename=f"{fid}.txt", data=text.encode(),
                          kind="text")
    coll.docs.append({"owner": "shared", "file_id": None, "source": "old.pdf", "page": 0, "chunk_index": 0,
                      "text": "alpha shared guide", "embedding": embedder.encode("alpha shared guide").tolist()})


def test_search_returns_only_shared_and_own_passages(coll, embedder):
    _seed(coll, embedder)
    hits = sd.retrieve("alpha grow", coll, embedder, k=10, min_score=0, owners=["shared", "user:1"])
    assert {h["owner"] for h in hits} == {"shared", "user:1"}
    assert all("oranges" not in h["text"] for h in hits)
    assert coll.pipelines[-1][0]["$vectorSearch"]["filter"] == {"owner": {"$in": ["shared", "user:1"]}}


def test_cli_search_is_unfiltered(coll, embedder):
    _seed(coll, embedder)
    hits = sd.retrieve("alpha grow", coll, embedder, k=10, min_score=0)             # owners=None, like the CLI
    assert {h["owner"] for h in hits} == {"shared", "user:1", "user:2"}
    assert "filter" not in coll.pipelines[-1][0]["$vectorSearch"]


class Scripted:
    def __init__(self, steps):
        self.steps = list(steps)

    def generate_content(self, model, contents, config):
        t = rc.sdk.types
        if isinstance(contents, str):
            return t.GenerateContentResponse(candidates=[t.Candidate(content=t.Content(
                role="model", parts=[t.Part(text="pong")]))])
        step = self.steps.pop(0)
        part = t.Part(function_call=t.FunctionCall(id="s1", name=step[0], args=step[1])) if isinstance(step, tuple) \
            else t.Part(text=step)
        return t.GenerateContentResponse(candidates=[t.Candidate(content=t.Content(role="model", parts=[part]))])


def test_chat_finds_own_uploads_but_not_other_users(app, coll, monkeypatch):
    alice, bob = TestClient(app), TestClient(app)
    register(alice, "alice@example.com")
    register(bob, "bob@example.com")
    fid = upload(alice, "zebra.txt", b"The zebrafish migration study covers many rivers and lakes.").json()["id"]
    assert wait_done(alice, fid)["status"] == "ready"
    question = {"message": "tell me about zebrafish migration", "model": "gemini-3.1-flash-lite"}

    monkeypatch.setattr(rc, "_client", lambda k: SimpleNamespace(models=Scripted(
        [("search_documents", {"query": "zebrafish migration"}), "It is a study."])))
    events = sse_events(alice.post("/api/chat", json=question))
    result = next(e for e in events if e["type"] == "tool_result")
    assert result["new_sources"] == 1 and "[1] (zebra.txt)" in result["preview"]
    src = events[-1]["sources"][0]
    assert events[-1]["type"] == "done" and src["source"] == "zebra.txt" and src["scope"] == "yours"
    assert coll.pipelines[-1][0]["$vectorSearch"]["filter"] == {"owner": {"$in": ["shared", "user:1"]}}

    monkeypatch.setattr(rc, "_client", lambda k: SimpleNamespace(models=Scripted(
        [("search_documents", {"query": "zebrafish migration"}), "Nothing found."])))
    events = sse_events(bob.post("/api/chat", json=question))
    result = next(e for e in events if e["type"] == "tool_result")
    assert result["new_sources"] == 0 and "No relevant passages" in result["preview"]
    assert coll.pipelines[-1][0]["$vectorSearch"]["filter"] == {"owner": {"$in": ["shared", "user:2"]}}
    assert events[-1]["sources"] == []


def test_shared_documents_are_visible_to_everyone_and_tagged_shared(app, coll, embedder, monkeypatch):
    coll.docs.append({"owner": "shared", "file_id": None, "source": "C:/admin/path/guide.pdf", "page": 4,
                      "chunk_index": 0, "text": "quarterly handbook policy", "embedding":
                      embedder.encode("quarterly handbook policy").tolist()})
    c = TestClient(app)
    register(c)
    monkeypatch.setattr(rc, "_client", lambda k: SimpleNamespace(models=Scripted(
        [("search_documents", {"query": "quarterly handbook policy"}), "ok"])))
    events = sse_events(c.post("/api/chat", json={"message": "policy?", "model": "gemini-3.1-flash-lite"}))
    src = events[-1]["sources"][0]
    assert src["source"] == "guide.pdf" and src["scope"] == "shared" and src["page"] == 4        # no server path leaked
