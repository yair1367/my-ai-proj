"""Login, sessions, cookies, throttling, CSRF origin check, and the absence of public sign-up.

Accounts are created only by the administrator (server/admin.py); `register()` in conftest does the same thing
directly in the database and then signs in.
"""
import sqlite3
import time

import pytest

from conftest import PASSWORD, login, make_client, register


@pytest.fixture
def app_client(tmp_path):
    """A client for a fresh app with NO accounts."""
    c = make_client(tmp_path)
    c.db_path = tmp_path / "app.db"
    return c


@pytest.fixture
def client(app_client):
    """The same app, signed in as the administrator-created user alice@example.com."""
    register(app_client)
    return app_client


# ---------- no public sign-up ----------
@pytest.mark.parametrize("path", ["/api/auth/register", "/api/auth/signup", "/api/register", "/api/users"])
def test_there_is_no_sign_up_endpoint(client, path):
    body = {"email": "intruder@example.com", "password": "a-long-password-1", "invite_code": "anything"}
    assert client.post(path, json=body).status_code in (404, 405)
    assert client.get("/api/me").json() == {"email": "alice@example.com"}      # nothing changed for the real user


def test_a_stranger_cannot_create_an_account_and_then_log_in(app_client):
    app_client.post("/api/auth/register", json={"email": "intruder@example.com", "password": "a-long-password-1"})
    assert login(app_client, "intruder@example.com", "a-long-password-1").status_code == 401
    users = [r[0] for r in sqlite3.connect(app_client.db_path).execute("SELECT email FROM users")]
    assert users == []


# ---------- login ----------
def test_admin_created_user_can_log_in_with_a_secure_session_cookie(tmp_path):
    c = make_client(tmp_path, cookie_secure=True)
    r = register(c)
    assert r.status_code == 200 and r.json() == {"email": "alice@example.com"}
    cookie = r.headers["set-cookie"].lower()
    assert "session=" in cookie and "httponly" in cookie and "samesite=lax" in cookie and "secure" in cookie


def test_login_is_case_insensitive_for_the_email(client):
    client.cookies.clear()
    assert login(client, "ALICE@Example.COM").status_code == 200


def test_passwords_are_hashed_not_stored(client, tmp_path):
    row = sqlite3.connect(tmp_path / "app.db").execute("SELECT password_hash FROM users").fetchone()
    assert row[0].startswith("$argon2id$") and PASSWORD not in row[0]


def test_session_token_is_stored_only_as_hash(client, tmp_path):
    token = client.cookies["session"]
    rows = sqlite3.connect(tmp_path / "app.db").execute("SELECT token_hash FROM sessions").fetchall()
    assert rows and all(token not in r[0] and len(r[0]) == 64 for r in rows)


def test_me_requires_login(app_client):
    assert app_client.get("/api/me").status_code == 401
    register(app_client)
    assert app_client.get("/api/me").json() == {"email": "alice@example.com"}


def test_login_wrong_password_and_unknown_email_look_identical(client):
    client.cookies.clear()
    bad_pw = login(client, password="wrong password!!")
    unknown = login(client, email="nobody@example.com")
    assert bad_pw.status_code == unknown.status_code == 401
    assert bad_pw.json() == unknown.json()


def test_login_then_logout_invalidates_session(client):
    client.cookies.clear()
    assert login(client).status_code == 200
    assert client.get("/api/me").status_code == 200
    token = client.cookies["session"]
    assert client.post("/api/auth/logout").status_code == 200
    client.cookies.set("session", token)                                    # replay the old cookie
    assert client.get("/api/me").status_code == 401


def test_expired_session_is_rejected(client, tmp_path):
    with sqlite3.connect(tmp_path / "app.db") as db:
        db.execute("UPDATE sessions SET expires_at = ?", (time.time() - 10,))
    assert client.get("/api/me").status_code == 401


def test_failed_logins_are_throttled(client):
    client.cookies.clear()
    codes = [login(client, password="wrong password!!").status_code for _ in range(8)]
    assert codes == [401] * 8
    assert login(client, password="wrong password!!").status_code == 429
    assert login(client).status_code == 429                                 # even the right password, while blocked


def test_cross_origin_login_is_blocked(client):
    client.cookies.clear()
    evil = client.post("/api/auth/login", json={"email": "alice@example.com", "password": PASSWORD},
                       headers={"Origin": "https://evil.example"})
    assert evil.status_code == 403
    ok = client.post("/api/auth/login", json={"email": "alice@example.com", "password": PASSWORD},
                     headers={"Origin": "http://testserver"})
    assert ok.status_code == 200


def test_allowed_dev_origin_passes(tmp_path):
    c = make_client(tmp_path, allowed_origins=("http://localhost:5173",))
    register(c)
    c.cookies.clear()
    r = c.post("/api/auth/login", json={"email": "alice@example.com", "password": PASSWORD},
               headers={"Origin": "http://localhost:5173"})
    assert r.status_code == 200
