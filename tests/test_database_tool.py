"""Database connections + the run_sql tool, with a fake DB driver and scripted Gemini replies."""
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import rag_core as rc
import tools
from conftest import PASSWORD, SERVER_KEY, login, register, sse_events
from server import hostguard
from server.app import create_app
from server.dbtools import DbToolService
from server.settings import Settings

DB_PASSWORD = "S3cret-db-password!"
PUBLIC_IP = "93.184.216.34"


# ---------- fake database driver (psycopg2 subset) ----------
class FakeCursor:
    def __init__(self, conn):
        self.conn, self.description, self.rowcount, self._rows = conn, None, -1, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.conn.executed.append(sql)
        if sql.startswith("SET statement_timeout"):
            return
        if self.conn.fail_on and self.conn.fail_on in sql:
            raise RuntimeError(f'relation "missing" does not exist (password was {self.conn.params["password"]})')
        if sql.upper().startswith(("SELECT", "SHOW", "EXPLAIN")):
            self.description = [("id",), ("name",)]
            self._rows = [(i, f"user{i}") for i in range(1, self.conn.driver.table_rows + 1)]
            self.rowcount = len(self._rows)
        else:
            self.description, self.rowcount = None, 3

    def fetchone(self):
        return (1,)

    def fetchmany(self, n):
        return self._rows[:n]


class FakeConn:
    def __init__(self, driver, params):
        self.driver, self.params = driver, params
        self.executed, self.readonly = [], None
        self.committed = self.rolled_back = 0
        self.closed = False
        self.fail_on = driver.fail_on

    def set_session(self, readonly=None, autocommit=None):
        self.readonly = readonly

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.committed += 1

    def rollback(self):
        self.rolled_back += 1

    def close(self):
        self.closed = True


class FakeDriver:
    def __init__(self):
        self.connections: list[FakeConn] = []
        self.fail_connect: str | None = None
        self.fail_on: str | None = None
        self.table_rows = 3

    def __call__(self, **params):
        if self.fail_connect:
            raise RuntimeError(self.fail_connect.replace("{pw}", params["password"]))
        conn = FakeConn(self, params)
        self.connections.append(conn)
        return conn

    def user_queries(self):       # what actually ran, excluding SET statement_timeout and the connection test
        return [(c.readonly, [s for s in c.executed if not s.startswith("SET ")]) for c in self.connections
                if any(s != "SELECT 1" and not s.startswith("SET ") for s in c.executed)]


# ---------- scripted Gemini ----------
class ScriptedGemini:
    """Replies from a script: ("tool_name", {args}) makes a function call, a str is the final text."""

    def __init__(self, script):
        self.script, self.calls = list(script), []

    def generate_content(self, model, contents, config):
        types = rc.sdk.types
        if isinstance(contents, str):
            return types.GenerateContentResponse(candidates=[types.Candidate(
                content=types.Content(role="model", parts=[types.Part(text="pong")]))])
        self.calls.append(list(contents))
        step = self.script.pop(0)
        if isinstance(step, tuple):
            part = types.Part(function_call=types.FunctionCall(id=f"f{len(self.calls)}", name=step[0], args=step[1]))
        else:
            part = types.Part(text=step)
        return types.GenerateContentResponse(
            candidates=[types.Candidate(content=types.Content(role="model", parts=[part]))],
            usage_metadata=types.GenerateContentResponseUsageMetadata(prompt_token_count=1, candidates_token_count=1))

    def tool_results(self):
        """Every function-response text the model has received so far."""
        out = []
        for contents in self.calls[-1:]:
            for c in contents:
                for p in c.parts or []:
                    if p.function_response:
                        out.append(p.function_response.response["result"])
        return out


@pytest.fixture
def driver():
    return FakeDriver()


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    table = {"db.example.com": [PUBLIC_IP]}
    monkeypatch.setattr(hostguard, "_resolve", lambda host, port: table[host])
    return table


def make_app(tmp_path, driver, **overrides):
    overrides.setdefault("gemini_api_key", SERVER_KEY)
    settings = Settings(database_path=str(tmp_path / "app.db"), **overrides)
    return create_app(settings, coll=object(), embedder=object(), preload=False, db_connect=driver)


def script(monkeypatch, steps):
    gem = ScriptedGemini(steps)
    monkeypatch.setattr(rc, "_client", lambda api_key: SimpleNamespace(models=gem))
    return gem


def conn_body(**overrides):
    body = {"name": "prod", "kind": "postgres", "host": "db.example.com", "port": 5432, "database": "dw",
            "username": "reader", "password": DB_PASSWORD, "sslmode": "require"}
    body.update(overrides)
    return body


@pytest.fixture
def app(tmp_path, driver):
    return make_app(tmp_path, driver)


@pytest.fixture
def client(app):
    c = TestClient(app)
    assert register(c).status_code == 200
    return c


@pytest.fixture
def with_conn(client):
    r = client.post("/api/connections", json=conn_body())
    assert r.status_code == 201, r.text
    return client


def chat(c, message="how many users?"):
    return c.post("/api/chat", json={"message": message, "model": "gemini-3.1-flash-lite"})


# ====================== connections API ======================
def test_create_connection_tests_it_and_never_returns_the_password(client, driver):
    r = client.post("/api/connections", json=conn_body())
    assert r.status_code == 201
    assert DB_PASSWORD not in r.text and "password" not in r.json()
    assert r.json()["name"] == "prod" and r.json()["kind"] == "postgres"
    conn = driver.connections[0]
    assert conn.executed[0] == "SELECT 1"                                     # connection was tested
    assert conn.params["hostaddr"] == PUBLIC_IP and conn.params["host"] == "db.example.com"
    assert conn.params["password"] == DB_PASSWORD and conn.params["sslmode"] == "require"
    assert conn.closed
    assert DB_PASSWORD not in client.get("/api/connections").text


def test_test_endpoint_checks_without_saving(client, driver):
    r = client.post("/api/connections/test", json=conn_body())
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert driver.connections[0].executed[0] == "SELECT 1" and driver.connections[0].closed
    assert client.get("/api/connections").json() == []                        # nothing saved


def test_test_endpoint_reports_failures_and_blocks_internal_hosts(client, driver):
    driver.fail_connect = "FATAL: password authentication failed (tried {pw})"
    r = client.post("/api/connections/test", json=conn_body())
    assert r.status_code == 400 and "Could not connect" in r.json()["detail"]
    assert DB_PASSWORD not in r.text
    n = len(driver.connections)
    assert client.post("/api/connections/test", json=conn_body(host="10.0.0.5")).status_code == 400
    assert len(driver.connections) == n                                       # blocked host never contacted


def test_test_endpoint_requires_login(app):
    assert TestClient(app).post("/api/connections/test", json=conn_body()).status_code == 401


def test_password_is_encrypted_at_rest(client, tmp_path):
    client.post("/api/connections", json=conn_body())
    raw = b"".join(p.read_bytes() for p in tmp_path.glob("app.db*"))
    assert DB_PASSWORD.encode() not in raw and b"gAAAA" in raw                # Fernet tokens start with gAAAA


@pytest.mark.parametrize("host,why", [("127.0.0.1", "private"), ("10.0.0.5", "private"),
                                      ("169.254.169.254", "private"), ("::1", "private"),
                                      ("localhost", "private")])
def test_internal_hosts_are_rejected_and_never_contacted(client, driver, public_dns, host, why):
    public_dns["localhost"] = ["127.0.0.1"]
    r = client.post("/api/connections", json=conn_body(host=host))
    assert r.status_code == 400 and why in r.json()["detail"]
    assert driver.connections == []


def test_connect_failure_is_reported_without_leaking_the_password(client, driver):
    driver.fail_connect = "FATAL: password authentication failed (tried {pw})"
    r = client.post("/api/connections", json=conn_body())
    assert r.status_code == 400 and "Could not connect" in r.json()["detail"]
    assert DB_PASSWORD not in r.text and "***" in r.json()["detail"]
    assert client.get("/api/connections").json() == []                        # nothing saved


def test_duplicate_name_limit_and_validation(tmp_path, driver):
    c = TestClient(make_app(tmp_path, driver, max_connections_per_user=2))
    register(c)
    assert c.post("/api/connections", json=conn_body()).status_code == 201
    assert c.post("/api/connections", json=conn_body(name="PROD")).status_code == 409        # same name, any case
    assert c.post("/api/connections", json=conn_body(name="second")).status_code == 201
    assert c.post("/api/connections", json=conn_body(name="third")).status_code == 409       # limit of 2
    assert c.post("/api/connections", json=conn_body(kind="mysql")).status_code == 422
    assert c.post("/api/connections", json=conn_body(port=0)).status_code == 422
    assert c.post("/api/connections", json=conn_body(name="bad/name")).status_code == 422


def test_connections_require_login_and_a_same_origin_request(app, client):
    anon = TestClient(app)
    assert anon.get("/api/connections").status_code == 401
    assert anon.post("/api/connections", json=conn_body()).status_code == 401
    r = client.post("/api/connections", json=conn_body(), headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_connections_are_private_to_their_owner(app, client):
    client.post("/api/connections", json=conn_body())
    other = TestClient(app)
    register(other, "bob@example.com")
    assert other.get("/api/connections").json() == []
    conn_id = client.get("/api/connections").json()[0]["id"]
    assert other.delete(f"/api/connections/{conn_id}").status_code == 404
    assert len(client.get("/api/connections").json()) == 1
    assert client.delete(f"/api/connections/{conn_id}").status_code == 200
    assert client.get("/api/connections").json() == []


# ====================== run_sql: reads ======================
def test_read_query_runs_read_only_with_timeout_and_model_sees_rows(with_conn, driver, monkeypatch):
    gem = script(monkeypatch, [("list_db_connections", {}),
                               ("run_sql", {"connection": "prod", "sql": "SELECT id, name FROM users LIMIT 3;"}),
                               "There are 3 users."])
    r = chat(with_conn)
    events = sse_events(r)
    assert [e["type"] for e in events if e["type"] in ("tool", "text", "done")] == ["tool", "tool", "text", "done"]
    assert events[-1]["type"] == "done"
    labels = [e["label"] for e in events if e["type"] == "tool"]
    assert labels[0] == "listed the database connections"
    assert labels[1] == "SQL on prod: SELECT id, name FROM users LIMIT 3;"
    ran = driver.user_queries()
    assert ran == [(True, ["SELECT id, name FROM users LIMIT 3"])]            # read-only session, trailing ; removed
    conn = [c for c in driver.connections if c.readonly is True][0]
    assert "SET statement_timeout = 30000" in conn.executed
    assert conn.rolled_back == 1 and conn.committed == 0 and conn.closed
    results = gem.tool_results()
    assert "Connections:" in results[0] and "- prod (postgres, database dw)" in results[0]
    assert "Returned 3 row(s)." in results[1] and "1 | user1" in results[1]
    assert DB_PASSWORD not in r.text and all(DB_PASSWORD not in t for t in results)


def test_row_cap_is_applied_and_explained(tmp_path, driver, monkeypatch):
    driver.table_rows = 10
    c = TestClient(make_app(tmp_path, driver, sql_max_rows=4))
    register(c)
    c.post("/api/connections", json=conn_body())
    gem = script(monkeypatch, [("run_sql", {"connection": "prod", "sql": "SELECT * FROM big"}), "done"])
    chat(c)
    text = gem.tool_results()[0]
    assert "first 4 row(s)" in text and "more" in text and "4 | user4" in text and "5 | user5" not in text


def test_blocked_sql_never_reaches_the_database(with_conn, driver, monkeypatch):
    gem = script(monkeypatch, [("run_sql", {"connection": "prod", "sql": "SELECT 1; DROP TABLE users"}),
                               ("run_sql", {"connection": "prod", "sql": "SET ROLE admin"}),
                               ("run_sql", {"connection": "prod", "sql": "SELECT pg_read_file('/etc/passwd')"}),
                               "I could not do that."])
    chat(with_conn)
    assert driver.user_queries() == []
    assert all(t.startswith("Blocked:") for t in gem.tool_results())
    assert "one SQL statement" in gem.tool_results()[0]


def test_unknown_connection_name_lists_the_real_ones(with_conn, monkeypatch, driver):
    gem = script(monkeypatch, [("run_sql", {"connection": "nope", "sql": "SELECT 1"}), "ok"])
    chat(with_conn)
    assert "no connection named 'nope'" in gem.tool_results()[0] and "prod" in gem.tool_results()[0]


def test_user_without_connections_is_told_to_add_one(client, monkeypatch):
    gem = script(monkeypatch, [("run_sql", {"connection": "prod", "sql": "SELECT 1"}), "ok"])
    chat(client)
    assert "Databases" in gem.tool_results()[0]


def test_database_errors_are_returned_to_the_model_without_the_password(with_conn, driver, monkeypatch):
    driver.fail_on = "missing"
    gem = script(monkeypatch, [("run_sql", {"connection": "prod", "sql": "SELECT * FROM missing"}), "sorry"])
    chat(with_conn)
    text = gem.tool_results()[0]
    assert text.startswith("Database error:") and "does not exist" in text
    assert DB_PASSWORD not in text and "***" in text


def test_dns_rebinding_after_saving_is_blocked_at_query_time(with_conn, driver, public_dns, monkeypatch):
    gem = script(monkeypatch, [("run_sql", {"connection": "prod", "sql": "SELECT 1"}), "ok"])
    public_dns["db.example.com"] = ["169.254.169.254"]                        # record flipped after it was saved
    n = len(driver.connections)
    chat(with_conn)
    assert "private or internal" in gem.tool_results()[0]
    assert len(driver.connections) == n                                      # never connected


def test_changed_secret_key_gives_a_clear_error(tmp_path, driver, monkeypatch):
    a = TestClient(make_app(tmp_path, driver, secret_key="first-secret-first-secret"))
    register(a)
    a.post("/api/connections", json=conn_body())
    b = TestClient(make_app(tmp_path, driver, secret_key="other-secret-other-secret"))
    login(b)
    gem = script(monkeypatch, [("run_sql", {"connection": "prod", "sql": "SELECT 1"}), "ok"])
    chat(b)
    assert "SECRET_KEY" in gem.tool_results()[0]


def test_audit_trail_and_history_labels(with_conn, app, driver, monkeypatch):
    script(monkeypatch, [("run_sql", {"connection": "prod", "sql": "SELECT 1 AS one"}),
                         ("run_sql", {"connection": "prod", "sql": "SET ROLE x"}), "done"])
    chat(with_conn)
    audit = app.state.store.list_audit(1)
    assert [(a["sql"], a["kind"], a["status"]) for a in audit] == [
        ("SET ROLE x", "blocked", "blocked"), ("SELECT 1 AS one", "read", "ok")]
    hist = with_conn.get("/api/history").json()
    assert hist[1]["tools"] == ["SQL on prod: SELECT 1 AS one", "SQL on prod: SET ROLE x"]


# ====================== run_sql: writes need approval ======================
def pending(app, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        items = list(app.state.approvals._items.values())
        if items:
            return items[0]
        time.sleep(0.02)
    raise AssertionError("no approval became pending")


def run_chat_in_thread(app, c, message="delete user 5"):
    result = {}

    def target():
        result["resp"] = chat(c, message)
    t = threading.Thread(target=target)
    t.start()
    return t, result


def second_session(app, email="alice@example.com"):
    c = TestClient(app)
    assert login(c, email).status_code == 200
    return c


WRITE_SQL = "DELETE FROM users WHERE id = 5;"


def test_write_runs_only_after_approval_and_executes_exactly_that_sql(app, with_conn, driver, monkeypatch):
    gem = script(monkeypatch, [("run_sql", {"connection": "prod", "sql": WRITE_SQL}), "Deleted user 5."])
    t, out = run_chat_in_thread(app, with_conn)
    item = pending(app)
    assert item.sql == "DELETE FROM users WHERE id = 5" and item.connection == "prod"
    assert driver.user_queries() == []                                         # nothing ran while waiting
    r = second_session(app).post(f"/api/approvals/{item.id}", json={"approve": True})
    assert r.status_code == 200 and r.json() == {"status": "approved"}
    t.join(10)
    events = sse_events(out["resp"])
    req = next(e for e in events if e["type"] == "approval_required")
    assert req["sql"] == "DELETE FROM users WHERE id = 5" and req["connection"] == "prod" and req["reason"]
    assert next(e for e in events if e["type"] == "approval_result")["status"] == "approved"
    assert driver.user_queries() == [(False, ["DELETE FROM users WHERE id = 5"])]
    write_conn = [c for c in driver.connections if c.readonly is False][0]
    assert write_conn.committed == 1 and write_conn.closed
    assert "Executed after the user's approval" in gem.tool_results()[0] and "3 row(s) affected" in gem.tool_results()[0]
    assert [a["status"] for a in app.state.store.list_audit(1)][0] == "ok"
    tools_saved = with_conn.get("/api/history").json()[1]["tools"]
    assert tools_saved == ["SQL on prod: DELETE FROM users WHERE id = 5;", "SQL write on prod: approved"]


def test_rejected_write_is_not_executed_and_the_model_is_told(app, with_conn, driver, monkeypatch):
    gem = script(monkeypatch, [("run_sql", {"connection": "prod", "sql": WRITE_SQL}), "Okay, I won't."])
    t, out = run_chat_in_thread(app, with_conn)
    item = pending(app)
    assert second_session(app).post(f"/api/approvals/{item.id}", json={"approve": False}).json() == {"status": "rejected"}
    t.join(10)
    assert driver.user_queries() == []
    assert next(e for e in sse_events(out["resp"]) if e["type"] == "approval_result")["status"] == "rejected"
    result = gem.tool_results()[0]
    assert "REJECTED" in result and "NOT executed" in result and "Do not retry" in result
    assert app.state.store.list_audit(1)[0]["status"] == "rejected"


def test_unanswered_write_times_out_and_is_not_executed(tmp_path, driver, monkeypatch):
    app = make_app(tmp_path, driver, approval_timeout_seconds=1)
    c = TestClient(app)
    register(c)
    c.post("/api/connections", json=conn_body())
    gem = script(monkeypatch, [("run_sql", {"connection": "prod", "sql": WRITE_SQL}), "ok"])
    chat(c)
    assert driver.user_queries() == []
    assert "did not respond in time" in gem.tool_results()[0]
    assert app.state.store.list_audit(1)[0]["status"] == "timeout"
    assert app.state.approvals._items == {}                                    # nothing left pending


def test_another_user_cannot_approve_and_ids_cannot_be_probed(app, with_conn, driver, monkeypatch):
    script(monkeypatch, [("run_sql", {"connection": "prod", "sql": WRITE_SQL}), "ok"])
    t, out = run_chat_in_thread(app, with_conn)
    item = pending(app)
    bob = TestClient(app)
    register(bob, "bob@example.com")
    assert bob.post(f"/api/approvals/{item.id}", json={"approve": True}).status_code == 404
    assert bob.post("/api/approvals/" + "0" * 32, json={"approve": True}).status_code == 404   # same answer
    assert driver.user_queries() == []                                         # still waiting for the real owner
    assert TestClient(app).post(f"/api/approvals/{item.id}", json={"approve": True}).status_code == 401
    second_session(app).post(f"/api/approvals/{item.id}", json={"approve": False})
    t.join(10)


def test_a_decision_can_only_be_made_once(app, with_conn, driver, monkeypatch):
    script(monkeypatch, [("run_sql", {"connection": "prod", "sql": WRITE_SQL}), "ok"])
    t, out = run_chat_in_thread(app, with_conn)
    item = pending(app)
    owner = second_session(app)
    assert owner.post(f"/api/approvals/{item.id}", json={"approve": True}).status_code == 200
    assert owner.post(f"/api/approvals/{item.id}", json={"approve": False}).status_code in (404, 409)
    t.join(10)
    assert driver.user_queries() == [(False, ["DELETE FROM users WHERE id = 5"])]   # approved once, ran once


def test_failed_write_is_rolled_back_and_reported(app, with_conn, driver, monkeypatch):
    driver.fail_on = "DELETE"
    gem = script(monkeypatch, [("run_sql", {"connection": "prod", "sql": WRITE_SQL}), "failed"])
    t, out = run_chat_in_thread(app, with_conn)
    second_session(app).post(f"/api/approvals/{pending(app).id}", json={"approve": True})
    t.join(10)
    write_conn = [c for c in driver.connections if c.readonly is False][0]
    assert write_conn.committed == 0 and write_conn.rolled_back >= 1
    assert "Nothing was changed" in gem.tool_results()[0] and DB_PASSWORD not in gem.tool_results()[0]


def test_approvals_are_scoped_to_the_exact_sql_shown(app, with_conn, driver, monkeypatch):
    """The model cannot swap the statement after approval: execution uses the stored, approved text."""
    script(monkeypatch, [("run_sql", {"connection": "prod", "sql": "UPDATE users SET admin = false"}), "ok"])
    t, out = run_chat_in_thread(app, with_conn)
    item = pending(app)
    assert item.sql == "UPDATE users SET admin = false"
    second_session(app).post(f"/api/approvals/{item.id}", json={"approve": True})
    t.join(10)
    assert driver.user_queries() == [(False, ["UPDATE users SET admin = false"])]


def test_leaving_the_chat_cancels_a_pending_write():
    """Unit level: the 'cancel' event (set when the browser disconnects) releases the wait without executing."""
    from server.approvals import Approvals
    events, cancel = [], threading.Event()
    svc = DbToolService(user_id=1, store=SimpleNamespace(
        get_connection_by_name=lambda uid, name: {"id": 1, "name": "prod", "kind": "postgres", "host": "h", "port": 5432,
                                                  "database": "d", "username": "u", "password_enc": "x", "sslmode": "require"},
        add_audit=lambda *a, **k: events.append(("audit", a[3:5])), list_connections=lambda uid: []),
        db=SimpleNamespace(params_for=lambda row: {}, run_write=lambda *a: pytest.fail("must not run")),
        approvals=Approvals(), settings=SimpleNamespace(approval_timeout_seconds=30),
        emit=lambda ev: events.append(("emit", ev["type"], ev.get("status"))), cancel=cancel)
    threading.Timer(0.3, cancel.set).start()
    started = time.monotonic()
    out = svc.run_sql("prod", "DROP TABLE t")
    assert time.monotonic() - started < 5 and "left the chat" in out
    assert ("emit", "approval_result", "cancelled") in events and ("audit", ("write", "cancelled")) in events


# ====================== tool wiring ======================
def test_cli_cannot_reach_database_tools(monkeypatch):
    """Without enabled_tools/services (the CLI), a model that invents run_sql just gets an error."""
    import tools.search_documents as sd
    monkeypatch.setattr(sd, "retrieve", lambda *a, **k: [])
    script(monkeypatch, [("run_sql", {"connection": "prod", "sql": "DROP TABLE users"}), "done"])
    events = list(rc.run_turn([rc.user_message("hi")], None, None, model="gemini-3.1-flash-lite", api_key="k"))
    result = next(e for e in events if e["type"] == "tool_result")
    assert "unknown tool" in result["preview"]


def test_function_declarations_build_with_the_real_sdk():
    cfg = rc._config(tools.TOOLS)
    decls = {d.name: d for d in cfg.tools[0].function_declarations}
    assert set(decls) == {"search_documents", "list_db_connections", "run_sql"}
    assert decls["list_db_connections"].parameters_json_schema is None            # Gemini rejects empty OBJECT schemas
    assert decls["run_sql"].parameters_json_schema["required"] == ["connection", "sql"]
    assert "approve" in decls["run_sql"].description.lower()
    assert "run_sql" in cfg.system_instruction                                    # database paragraph present
    assert "run_sql" not in rc._config().system_instruction                       # default (CLI): documents only


def test_password_is_nowhere_in_history_exports_or_responses(with_conn, driver, monkeypatch):
    script(monkeypatch, [("run_sql", {"connection": "prod", "sql": "SELECT 1"}), "done"])
    r = chat(with_conn)
    everything = " ".join([r.text, with_conn.get("/api/history").text, with_conn.get("/api/history.md").text,
                           with_conn.get("/api/connections").text])
    assert DB_PASSWORD not in everything
