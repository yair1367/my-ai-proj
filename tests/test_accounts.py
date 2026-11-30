"""Registration, login, sessions, cookies, throttling, CSRF origin check, invite code."""
import sqlite3
import time

from conftest import PASSWORD, login, make_client, register


def test_register_sets_secure_session_cookie(tmp_path):
    c = make_client(tmp_path, cookie_secure=True)
    r = register(c)
    assert r.status_code == 201 and r.json() == {"email": "alice@example.com"}
    cookie = r.headers["set-cookie"].lower()
    assert "session=" in cookie and "httponly" in cookie and "samesite=lax" in cookie and "secure" in cookie


def test_register_validation(client):
    assert register(client, password="short").status_code == 422          # < 10 chars
    assert register(client, email="not-an-email").status_code == 422
    assert register(client).status_code == 201
    dup = register(client, email="ALICE@example.com")                       # emails are case-insensitive
    assert dup.status_code == 409


def test_passwords_are_hashed_not_stored(client, tmp_path):
    register(client)
    row = sqlite3.connect(tmp_path / "app.db").execute("SELECT password_hash FROM users").fetchone()
    assert row[0].startswith("$argon2id$") and PASSWORD not in row[0]


def test_session_token_is_stored_only_as_hash(client, tmp_path):
    token = register(client).cookies["session"]
    rows = sqlite3.connect(tmp_path / "app.db").execute("SELECT token_hash FROM sessions").fetchall()
    assert rows and all(token not in r[0] and len(r[0]) == 64 for r in rows)


def test_me_requires_login(client):
    assert client.get("/api/me").status_code == 401
    register(client)
    assert client.get("/api/me").json() == {"email": "alice@example.com"}


def test_login_wrong_password_and_unknown_email_look_identical(client):
    register(client)
    client.cookies.clear()
    bad_pw = login(client, password="wrong password!!")
    unknown = login(client, email="nobody@example.com")
    assert bad_pw.status_code == unknown.status_code == 401
    assert bad_pw.json() == unknown.json()


def test_login_then_logout_invalidates_session(client):
    register(client)
    client.cookies.clear()
    assert login(client).status_code == 200
    assert client.get("/api/me").status_code == 200
    token = client.cookies["session"]
    assert client.post("/api/auth/logout").status_code == 200
    client.cookies.set("session", token)                                    # replay the old cookie
    assert client.get("/api/me").status_code == 401


def test_expired_session_is_rejected(client, tmp_path):
    register(client)
    with sqlite3.connect(tmp_path / "app.db") as db:
        db.execute("UPDATE sessions SET expires_at = ?", (time.time() - 10,))
    assert client.get("/api/me").status_code == 401


def test_failed_logins_are_throttled(client):
    register(client)
    client.cookies.clear()
    codes = [login(client, password="wrong password!!").status_code for _ in range(8)]
    assert codes == [401] * 8
    assert login(client, password="wrong password!!").status_code == 429
    assert login(client).status_code == 429                                 # even the right password, while blocked


def test_cross_origin_post_is_blocked(client):
    r = client.post("/api/auth/register", json={"email": "a@example.com", "password": PASSWORD},
                    headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    ok = client.post("/api/auth/register", json={"email": "a@example.com", "password": PASSWORD},
                     headers={"Origin": "http://testserver"})
    assert ok.status_code == 201


def test_allowed_dev_origin_passes(tmp_path):
    c = make_client(tmp_path, allowed_origins=("http://localhost:5173",))
    r = c.post("/api/auth/register", json={"email": "a@example.com", "password": PASSWORD},
               headers={"Origin": "http://localhost:5173"})
    assert r.status_code == 201


def test_invite_code_gates_registration(tmp_path):
    c = make_client(tmp_path, invite_code="open-sesame")
    assert register(c).status_code == 403
    assert register(c, invite_code="wrong").status_code == 403
    assert register(c, invite_code="open-sesame").status_code == 201
