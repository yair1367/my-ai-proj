"""First start on a new machine: the initial account is created automatically, once, and never again."""
import importlib
import re
import sqlite3
import sys

import pytest
from fastapi.testclient import TestClient

from server import bootstrap
from server.app import create_app
from server.settings import Settings, load_settings
from server.store import EmailTaken, Store

GOOD_PW = "correct-horse-battery-1"


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "app.db"))


def settings_for(tmp_path, **kw):
    return Settings(database_path=str(tmp_path / "app.db"), gemini_api_key="k", **kw)


def logged_in(tmp_path, email, password) -> bool:
    app = create_app(settings_for(tmp_path), coll=object(), embedder=object(), preload=False)
    return TestClient(app).post("/api/auth/login", json={"email": email, "password": password}).status_code == 200


def run(store, tmp_path, **kw):
    said: list[str] = []
    created = bootstrap.ensure_initial_admin(store, settings_for(tmp_path, **kw), say=said.append)
    return created, said


# ---------- credentials from the environment ----------
def test_env_credentials_create_the_account_and_the_password_is_never_printed(store, tmp_path):
    created, said = run(store, tmp_path, admin_email="  Boss@Example.COM ", admin_password=GOOD_PW)
    assert created == "boss@example.com"                              # trimmed and lower-cased like the login does
    assert store.count_users() == 1
    assert store.get_user_by_email("boss@example.com")["password_hash"].startswith("$argon2id$")
    assert logged_in(tmp_path, "boss@example.com", GOOD_PW)
    assert len(said) == 1 and "boss@example.com" in said[0] and GOOD_PW not in said[0]


def test_only_a_password_uses_the_default_email(store, tmp_path):
    created, said = run(store, tmp_path, admin_password=GOOD_PW)
    assert created == "admin@localhost" and logged_in(tmp_path, "admin@localhost", GOOD_PW)
    assert GOOD_PW not in "".join(said)


# ---------- generated password ----------
def test_without_env_vars_a_random_password_is_generated_and_printed_once(store, tmp_path):
    created, said = run(store, tmp_path)
    assert created == "admin@localhost" and len(said) == 1
    banner = said[0]
    password = re.search(r"password: (\S+)", banner).group(1)
    assert len(password) >= 16 and "email:    admin@localhost" in banner
    assert "python -m server.admin reset-password admin@localhost" in banner
    assert logged_in(tmp_path, "admin@localhost", password)           # the printed password really works


def test_only_an_email_keeps_that_email_with_a_generated_password(store, tmp_path):
    created, said = run(store, tmp_path, admin_email="me@example.com")
    password = re.search(r"password: (\S+)", said[0]).group(1)
    assert created == "me@example.com" and logged_in(tmp_path, "me@example.com", password)


def test_generated_passwords_are_not_the_same_on_every_machine(tmp_path):
    seen = set()
    for i in range(3):
        sub = tmp_path / f"m{i}"
        sub.mkdir()
        _, said = run(Store(str(sub / "app.db")), sub)
        seen.add(re.search(r"password: (\S+)", said[0]).group(1))
    assert len(seen) == 3


def test_the_generated_password_is_not_stored_in_plain_text(store, tmp_path):
    _, said = run(store, tmp_path)
    password = re.search(r"password: (\S+)", said[0]).group(1)
    raw = b"".join(p.read_bytes() for p in tmp_path.glob("app.db*"))
    assert password.encode() not in raw


# ---------- only on a truly empty users table ----------
def test_second_start_creates_nothing_and_changes_nothing(store, tmp_path):
    run(store, tmp_path, admin_email="boss@example.com", admin_password=GOOD_PW)
    created, said = run(store, tmp_path, admin_email="boss@example.com", admin_password="a-DIFFERENT-password-9")
    assert created is None and said == [] and store.count_users() == 1
    assert logged_in(tmp_path, "boss@example.com", GOOD_PW)           # the original password still works


def test_any_existing_user_prevents_creating_an_admin(store, tmp_path):
    store.create_user("someone@example.com", "x")
    created, said = run(store, tmp_path, admin_email="boss@example.com", admin_password=GOOD_PW)
    assert created is None and said == [] and [u["email"] for u in store.list_users()] == ["someone@example.com"]


def test_a_race_with_another_worker_is_harmless(store, tmp_path, monkeypatch):
    def lost_race(email, password_hash):
        raise EmailTaken(email)
    monkeypatch.setattr(store, "create_user", lost_race)
    created, said = run(store, tmp_path)
    assert created is None and said == []                             # no crash and no password printed


# ---------- bad configuration never crashes the server ----------
@pytest.mark.parametrize("bad", ["not-an-email", "two words@example.com", "@example.com", "boss@", "a@b@c.com"])
def test_invalid_admin_email_creates_nothing_and_says_why(store, tmp_path, bad):
    created, said = run(store, tmp_path, admin_email=bad, admin_password=GOOD_PW)
    assert created is None and store.count_users() == 0
    assert "ADMIN_EMAIL" in said[0] and GOOD_PW not in said[0]


@pytest.mark.parametrize("bad", ["short", "x" * 201])
def test_invalid_admin_password_creates_nothing_and_is_not_echoed(store, tmp_path, bad):
    created, said = run(store, tmp_path, admin_email="boss@example.com", admin_password=bad)
    assert created is None and store.count_users() == 0
    assert "ADMIN_PASSWORD" in said[0] and bad not in said[0]


# ---------- settings ----------
def test_empty_values_in_the_env_file_count_as_not_set_and_the_password_stays_out_of_repr():
    s = load_settings({"ADMIN_EMAIL": "", "ADMIN_PASSWORD": ""})
    assert s.admin_email is None and s.admin_password is None
    s = load_settings({"ADMIN_EMAIL": " boss@example.com ", "ADMIN_PASSWORD": GOOD_PW})
    assert s.admin_email == "boss@example.com" and s.admin_password == GOOD_PW and GOOD_PW not in repr(s)


# ---------- where it runs ----------
def test_create_app_alone_never_creates_an_account(tmp_path):
    app = create_app(settings_for(tmp_path, admin_email="boss@example.com", admin_password=GOOD_PW), coll=object(),
                     embedder=object(), preload=False)
    assert app.state.store.count_users() == 0                        # tests and tools can build an app on an empty database


def fresh_asgi(monkeypatch, tmp_path, **env):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "app.db"))
    monkeypatch.delenv("MONGODB_URI", raising=False)
    for name in ("ADMIN_EMAIL", "ADMIN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    sys.modules.pop("server.asgi", None)                             # importing it is what starts the app
    return importlib.import_module("server.asgi")


def test_the_production_entry_point_bootstraps_on_import_and_only_once(monkeypatch, tmp_path, capsys):
    mod = fresh_asgi(monkeypatch, tmp_path, ADMIN_EMAIL="boss@example.com", ADMIN_PASSWORD=GOOD_PW)
    assert "[first start] Created the initial account boss@example.com" in capsys.readouterr().err
    assert TestClient(mod.app).post("/api/auth/login", json={"email": "boss@example.com", "password": GOOD_PW}).status_code == 200

    mod = fresh_asgi(monkeypatch, tmp_path, ADMIN_EMAIL="boss@example.com", ADMIN_PASSWORD="another-password-77")   # a restart
    assert capsys.readouterr().err == ""
    assert mod.app.state.store.count_users() == 1
    assert TestClient(mod.app).post("/api/auth/login", json={"email": "boss@example.com", "password": GOOD_PW}).status_code == 200
    sys.modules.pop("server.asgi", None)


def test_the_production_entry_point_prints_a_generated_password_that_works(monkeypatch, tmp_path, capsys):
    mod = fresh_asgi(monkeypatch, tmp_path)
    err = capsys.readouterr().err
    password = re.search(r"password: (\S+)", err).group(1)
    assert TestClient(mod.app).post("/api/auth/login", json={"email": "admin@localhost", "password": password}).status_code == 200
    sys.modules.pop("server.asgi", None)


def test_the_database_file_is_created_on_a_new_machine_with_the_users_table(monkeypatch, tmp_path, capsys):
    assert not (tmp_path / "app.db").exists()
    fresh_asgi(monkeypatch, tmp_path)
    assert (tmp_path / "app.db").exists()
    cols = [r[1] for r in sqlite3.connect(tmp_path / "app.db").execute("PRAGMA table_info(users)")]
    assert cols == ["id", "email", "password_hash", "created_at"]
    sys.modules.pop("server.asgi", None)
