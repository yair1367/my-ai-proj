"""Chat over SSE, persisted history, context reload, markdown export, isolation, server key, limits."""
import rag_core as rc
from conftest import SERVER_KEY, ask, login, make_client, register, sse_events
from server import history
from server.settings import Settings, load_settings


def test_chat_requires_login(client, fake_gemini):
    assert ask(client).status_code == 401
    assert fake_gemini.calls == []


def test_chat_uses_the_servers_key_and_users_send_none(client, fake_gemini):
    register(client)
    r = client.post("/api/chat", json={"message": "hi", "model": "gemini-3.1-flash-lite"})   # no key anywhere
    assert r.status_code == 200
    assert fake_gemini.api_keys == [SERVER_KEY]


def test_chat_without_a_server_key_gives_a_clear_error(tmp_path, fake_gemini):
    c = make_client(tmp_path, gemini_api_key=None)
    register(c)
    r = ask(c)
    assert r.status_code == 503 and "GEMINI_API_KEY" in r.json()["detail"]
    assert fake_gemini.calls == []                         # never reached the model
    assert c.get("/api/history").json() == []              # and nothing was saved


def test_key_comes_from_environment_and_never_shows_in_repr():
    s = load_settings({"GEMINI_API_KEY": "abc-secret"})
    assert s.gemini_api_key == "abc-secret" and "abc-secret" not in repr(s)
    assert load_settings({"GOOGLE_API_KEY": "g-secret"}).gemini_api_key == "g-secret"
    assert load_settings({}).gemini_api_key is None


def test_old_per_user_key_endpoint_is_gone(client):
    register(client)
    assert client.post("/api/check-key", json={}).status_code in (404, 405)


def test_chat_streams_tool_steps_then_answer(client, fake_gemini):
    register(client)
    r = ask(client)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    events = sse_events(r)
    assert [e["type"] for e in events] == ["model", "tool", "tool_result", "model", "text", "done"]
    assert events[1]["name"] == "search_documents" and events[1]["label"] == "searched documents: 'SparkSession'"
    assert events[4]["text"].startswith("A SparkSession is the entry point")
    src = events[-1]["sources"][0]
    assert src["source"] == "x.pdf" and src["page"] == 2          # basename only: no server path leaked
    assert "private" not in r.text


def test_turn_is_saved_and_survives_relogin(client, fake_gemini):
    register(client)
    ask(client, message="what is a sparksession?")
    client.post("/api/auth/logout")
    login(client)
    msgs = client.get("/api/history").json()
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[0]["text"] == "what is a sparksession?"
    assert msgs[1]["tools"] == ["searched documents: 'SparkSession'"] and msgs[1]["model"] == "gemini-3.1-flash-lite"
    assert msgs[1]["sources"][0]["source"] == "x.pdf"


def test_previous_exchanges_are_sent_to_the_model_as_context(client, fake_gemini):
    register(client)
    ask(client, message="first question")
    fake_gemini.calls.clear()
    ask(client, message="second question")
    first_call = fake_gemini.calls[0]["contents"]
    texts = [(c.role, c.parts[0].text) for c in first_call]
    assert texts[0] == ("user", "first question")
    assert texts[1][0] == "model" and "SparkSession" in texts[1][1]
    assert texts[-1] == ("user", "second question")


def test_recent_context_is_limited_and_starts_with_user(client):
    register(client)
    store = client.app.state.store
    store.add_exchange(1, "old", "old answer", [], [], "m")
    for i in range(12):
        store.add_exchange(1, f"q{i}", f"a{i}", [], [], "m")
    ctx = history.recent_context(store, 1, turns=10)
    assert len(ctx) == 20 and ctx[0].role == "user" and ctx[-1].role == "model"
    assert ctx[0].parts[0].text == "q2" and ctx[-1].parts[0].text == "a11"


def test_markdown_export(client, fake_gemini):
    register(client)
    ask(client, message="what is a sparksession?")
    r = client.get("/api/history.md")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/markdown")
    assert 'filename="chat-history.md"' in r.headers["content-disposition"]
    md = r.text
    assert md.startswith("# Chat history - alice@example.com")
    assert "**You:** what is a sparksession?" in md
    assert "A SparkSession is the entry point [1]." in md
    assert "> Tools used: searched documents: 'SparkSession'" in md
    assert "x.pdf, p. 3 (0.900)" in md and "private" not in md


def test_empty_history_markdown(client):
    register(client)
    assert "_No messages yet._" in client.get("/api/history.md").text


def test_users_cannot_see_or_delete_each_others_history(tmp_path, fake_gemini):
    a = make_client(tmp_path)
    b = make_client(tmp_path)                              # same database file, separate browser session
    register(a, "alice@example.com")
    register(b, "bob@example.com")
    ask(a, message="alice secret question")
    assert b.get("/api/history").json() == []
    assert "alice secret question" not in b.get("/api/history.md").text
    assert b.delete("/api/history").json() == {"deleted": 0}
    assert len(a.get("/api/history").json()) == 2          # alice's data untouched


def test_clear_history(client, fake_gemini):
    register(client)
    ask(client)
    assert client.delete("/api/history").json() == {"deleted": 2}
    assert client.get("/api/history").json() == []


def test_hourly_message_limit_is_per_user(tmp_path, fake_gemini):
    from fastapi.testclient import TestClient
    a = make_client(tmp_path, chat_limit_per_hour=2)
    b = TestClient(a.app)                                  # same app and limiter, separate login session
    register(a, "alice@example.com")
    register(b, "bob@example.com")
    assert [ask(a).status_code for _ in range(2)] == [200, 200]
    over = ask(a)
    assert over.status_code == 429 and "limit" in over.json()["detail"].lower()
    calls_before = len(fake_gemini.calls)
    assert ask(a).status_code == 429 and len(fake_gemini.calls) == calls_before    # blocked before the model
    assert ask(b).status_code == 200                       # bob has his own allowance


def test_model_error_is_streamed_and_not_saved(client, monkeypatch):
    from types import SimpleNamespace

    class Boom:
        def generate_content(self, **kw):
            raise rc.sdk.errors.APIError(503, {"error": {"code": 503, "status": "UNAVAILABLE", "message": "busy"}})
    monkeypatch.setattr(rc, "_client", lambda api_key: SimpleNamespace(models=Boom()))
    register(client)
    events = sse_events(ask(client))
    assert events[-1]["type"] == "error" and "overloaded" in events[-1]["message"]
    assert client.get("/api/history").json() == []         # a failed turn leaves no half-saved exchange


def test_invalid_model_name_is_rejected(client, fake_gemini):
    register(client)
    r = client.post("/api/chat", json={"message": "hi", "model": "bad model; rm -rf"})
    assert r.status_code == 422


def test_server_key_is_never_persisted_or_echoed(client, fake_gemini, tmp_path):
    register(client)
    r = ask(client)
    assert SERVER_KEY not in r.text
    client.get("/api/history.md")
    raw = b"".join(p.read_bytes() for p in tmp_path.glob("app.db*"))
    assert SERVER_KEY.encode() not in raw


def test_settings_default_has_no_key():
    assert Settings().gemini_api_key is None
