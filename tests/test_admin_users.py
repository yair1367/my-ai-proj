"""Administrator user commands (server/admin.py): create, list, reset password, delete, hash helper."""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from conftest import SERVER_KEY
from server import admin
from server.app import create_app
from server.settings import Settings

PW = "a-strong-password-1"


@pytest.fixture
def db(tmp_path, monkeypatch):
    """The SQLite file the admin commands use (DATABASE_PATH, like the server)."""
    path = tmp_path / "app.db"
    monkeypatch.setenv("DATABASE_PATH", str(path))
    monkeypatch.delenv("MONGODB_URI", raising=False)
    return path


@pytest.fixture
def passwords(monkeypatch):
    """Feed the hidden password prompts: the first answer is used for every prompt unless a list is given."""
    queue = []

    def fake_getpass(prompt=""):
        return queue.pop(0) if len(queue) > 1 else queue[0]
    monkeypatch.setattr(admin.getpass, "getpass", fake_getpass)
    return queue


def rows(db, sql="SELECT email FROM users ORDER BY id"):
    return [r[0] for r in sqlite3.connect(db).execute(sql)]


def login_works(db, tmp_path, email, password) -> bool:
    app = create_app(Settings(database_path=str(db), gemini_api_key=SERVER_KEY), coll=object(), embedder=object(),
                     preload=False)
    return TestClient(app).post("/api/auth/login", json={"email": email, "password": password}).status_code == 200


def test_users_table_is_created_in_the_sqlite_file_with_the_documented_columns(db, capsys):
    admin.main(["list-users"])                                  # first use creates the file and the tables
    assert db.exists()
    cols = {r[1]: r[2] for r in sqlite3.connect(db).execute("PRAGMA table_info(users)")}
    assert cols == {"id": "INTEGER", "email": "TEXT", "password_hash": "TEXT", "created_at": "REAL"}
    assert "0 user(s)" in capsys.readouterr().out


def test_create_user_then_they_can_log_in(db, tmp_path, passwords, capsys):
    passwords.append(PW)
    admin.main(["create-user", "  Person@Example.COM "])
    assert rows(db) == ["person@example.com"]                    # stored lower-case and trimmed
    assert "Created user person@example.com" in capsys.readouterr().out
    stored = rows(db, "SELECT password_hash FROM users")[0]
    assert stored.startswith("$argon2id$") and PW not in stored
    assert login_works(db, tmp_path, "Person@Example.com", PW)
    assert not login_works(db, tmp_path, "person@example.com", "wrong-password-xx")


@pytest.mark.parametrize("bad", ["", "not-an-email", "a@b", "two words@example.com", "@example.com"])
def test_bad_emails_are_refused(db, passwords, bad):
    admin.main(["list-users"])                                   # creates the file and tables first
    passwords.append(PW)
    with pytest.raises(SystemExit, match="valid email"):
        admin.main(["create-user", bad])
    assert rows(db) == []


def test_short_long_and_mismatched_passwords_are_refused(db, passwords):
    for pw, match in [("short", "at least 10"), ("x" * 201, "at most 200")]:
        passwords[:] = [pw]
        with pytest.raises(SystemExit, match=match):
            admin.main(["create-user", "a@example.com"])
    passwords[:] = [PW, "a-different-password"]                  # first prompt, then the repeat prompt
    with pytest.raises(SystemExit, match="differ"):
        admin.main(["create-user", "a@example.com"])
    assert rows(db) == []


def test_creating_the_same_user_twice_is_refused_and_keeps_the_password(db, tmp_path, passwords):
    passwords.append(PW)
    admin.main(["create-user", "a@example.com"])
    passwords[:] = ["another-password-22"]
    with pytest.raises(SystemExit, match="already exists"):
        admin.main(["create-user", "A@example.com"])
    assert rows(db) == ["a@example.com"] and login_works(db, tmp_path, "a@example.com", PW)


def test_list_users_never_shows_hashes(db, passwords, capsys):
    passwords.append(PW)
    admin.main(["create-user", "a@example.com"])
    admin.main(["create-user", "b@example.com"])
    capsys.readouterr()
    admin.main(["list-users"])
    out = capsys.readouterr().out
    assert "2 user(s)" in out and "a@example.com" in out and "b@example.com" in out and "argon2" not in out


def test_reset_password_changes_it_and_signs_the_user_out(db, tmp_path, passwords):
    passwords.append(PW)
    admin.main(["create-user", "a@example.com"])
    app = create_app(Settings(database_path=str(db), gemini_api_key=SERVER_KEY), coll=object(), embedder=object(),
                     preload=False)
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"email": "a@example.com", "password": PW}).status_code == 200
    assert c.get("/api/me").status_code == 200
    passwords[:] = ["brand-new-password-3"]
    admin.main(["reset-password", "a@example.com"])
    assert c.get("/api/me").status_code == 401                   # the old session is gone
    assert not login_works(db, tmp_path, "a@example.com", PW)
    assert login_works(db, tmp_path, "a@example.com", "brand-new-password-3")


def test_reset_password_for_unknown_user(db, passwords):
    passwords.append(PW)
    with pytest.raises(SystemExit, match="No user"):
        admin.main(["reset-password", "ghost@example.com"])


def test_delete_user_is_a_dry_run_without_yes_and_removes_their_data_with_it(db, passwords, capsys):
    passwords.append(PW)
    admin.main(["create-user", "a@example.com"])
    admin.main(["create-user", "b@example.com"])
    con = sqlite3.connect(db)
    con.execute("PRAGMA foreign_keys=ON")
    uid = con.execute("SELECT id FROM users WHERE email='a@example.com'").fetchone()[0]
    con.execute("INSERT INTO messages (user_id, ts, role, text) VALUES (?, 1, 'user', 'hi')", (uid,))
    con.execute("INSERT INTO db_connections (user_id, name, kind, host, port, database, username, password_enc, "
                "created_at) VALUES (?, 'p', 'postgres', 'h', 5432, 'd', 'u', 'ENC', 1)", (uid,))
    con.commit()
    capsys.readouterr()

    with pytest.raises(SystemExit, match="Dry run"):
        admin.main(["delete-user", "a@example.com"])
    assert rows(db) == ["a@example.com", "b@example.com"]

    admin.main(["delete-user", "a@example.com", "--yes"])
    assert rows(db) == ["b@example.com"]
    assert rows(db, "SELECT COUNT(*) FROM messages") == [0] and rows(db, "SELECT COUNT(*) FROM db_connections") == [0]


def test_hash_password_helper_gives_a_hash_that_works_in_a_manual_insert(db, tmp_path, passwords, capsys):
    admin.main(["list-users"])                                   # the SQLite file and its users table exist first
    passwords.append(PW)
    admin.main(["hash-password"])
    out = capsys.readouterr().out
    hash_line = next(line for line in out.splitlines() if line.startswith("$argon2id$"))
    assert "INSERT INTO users" in out and PW not in out
    con = sqlite3.connect(db)
    con.execute("INSERT INTO users (email, password_hash, created_at) VALUES ('manual@example.com', ?, strftime('%s', 'now'))",
                (hash_line,))
    con.commit()
    assert login_works(db, tmp_path, "manual@example.com", PW)


def test_manual_insert_with_a_capital_letter_is_rejected_by_the_database(db):
    admin.main(["list-users"])                                   # make sure the file and table exist
    con = sqlite3.connect(db)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        con.execute("INSERT INTO users (email, password_hash, created_at) VALUES ('Bob@Example.com', 'x', 1)")
