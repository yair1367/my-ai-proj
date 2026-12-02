"""
Local SQLite storage for accounts, sessions and chat history.

A new short-lived connection is opened per operation (WAL mode), which is simple and safe
across FastAPI's worker threads. Run a SINGLE app instance per database file; on a host, keep
the file on a persistent volume or it is lost on redeploy.
"""
import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    email         TEXT NOT NULL UNIQUE CHECK (email = lower(email)),   -- login lower-cases input: keep it lower-case here
    password_hash TEXT NOT NULL,                                       -- argon2id hash, never the password
    created_at    REAL NOT NULL                                        -- seconds since 1970
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at);
CREATE TABLE IF NOT EXISTS messages (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    ts      REAL NOT NULL,
    role    TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    text    TEXT NOT NULL,
    tools   TEXT NOT NULL DEFAULT '[]',
    sources TEXT NOT NULL DEFAULT '[]',
    model   TEXT
);
CREATE INDEX IF NOT EXISTS idx_messages_user ON messages(user_id, id);
CREATE TABLE IF NOT EXISTS db_connections (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name         TEXT NOT NULL COLLATE NOCASE,          -- 'prod' and 'PROD' are the same connection
    kind         TEXT NOT NULL CHECK (kind IN ('postgres', 'redshift')),
    host         TEXT NOT NULL,
    port         INTEGER NOT NULL,
    database     TEXT NOT NULL,
    username     TEXT NOT NULL,
    password_enc TEXT NOT NULL,
    sslmode      TEXT NOT NULL DEFAULT 'require',
    created_at   REAL NOT NULL,
    UNIQUE (user_id, name)
);
CREATE TABLE IF NOT EXISTS sql_audit (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    connection TEXT NOT NULL,
    sql        TEXT NOT NULL,
    kind       TEXT NOT NULL,
    status     TEXT NOT NULL,
    row_count  INTEGER,
    ts         REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_user ON sql_audit(user_id, id);
CREATE TABLE IF NOT EXISTS uploads (
    id         TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    filename   TEXT NOT NULL COLLATE NOCASE,
    size_bytes INTEGER NOT NULL,
    kind       TEXT NOT NULL,
    status     TEXT NOT NULL CHECK (status IN ('queued', 'processing', 'ready', 'error')),
    progress   INTEGER NOT NULL DEFAULT 0,
    chunks     INTEGER NOT NULL DEFAULT 0,
    error      TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE (user_id, filename)
);
"""


class EmailTaken(Exception):
    """Registration with an email that already has an account."""


class NameTaken(Exception):
    """The user already has a database connection with this name."""


class FilenameTaken(Exception):
    """The user already uploaded a file with this name."""


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Store:
    def __init__(self, path: str):
        self.path = str(path)
        Path(self.path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ---------- users ----------
    def create_user(self, email: str, password_hash: str) -> int:
        try:
            with self._conn() as c:
                cur = c.execute("INSERT INTO users (email, password_hash, created_at) VALUES (?, ?, ?)",
                                (email, password_hash, time.time()))
                return cur.lastrowid
        except sqlite3.IntegrityError as e:
            raise EmailTaken(email) from e

    def get_user_by_email(self, email: str):
        with self._conn() as c:
            return c.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()

    def count_users(self) -> int:
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    def list_users(self) -> list:
        with self._conn() as c:
            return c.execute("SELECT id, email, created_at FROM users ORDER BY id").fetchall()

    def set_password(self, email: str, password_hash: str) -> bool:
        """Change a password and sign the user out everywhere (their sessions are deleted)."""
        with self._conn() as c:
            row = c.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
            if row is None:
                return False
            c.execute("UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, row["id"]))
            c.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
            return True

    def delete_user(self, email: str) -> bool:
        """Delete a user; sessions, chat history, connections, uploads and audit rows go with them (foreign keys)."""
        with self._conn() as c:
            return c.execute("DELETE FROM users WHERE email = ?", (email,)).rowcount > 0

    # ---------- sessions ----------
    def create_session(self, user_id: int, token: str, ttl_seconds: int) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))   # lazy purge
            c.execute("INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                      (_hash_token(token), user_id, time.time() + ttl_seconds))

    def get_session_user(self, token: str):
        with self._conn() as c:
            return c.execute(
                "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id "
                "WHERE s.token_hash = ? AND s.expires_at > ?",
                (_hash_token(token), time.time())).fetchone()

    def delete_session(self, token: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM sessions WHERE token_hash = ?", (_hash_token(token),))

    # ---------- chat history ----------
    def add_exchange(self, user_id: int, question: str, answer: str, tools: list, sources: list,
                     model: str) -> None:
        """Save one question + answer atomically."""
        now = time.time()
        with self._conn() as c:
            c.execute("INSERT INTO messages (user_id, ts, role, text, model) VALUES (?, ?, 'user', ?, NULL)",
                      (user_id, now, question))
            c.execute("INSERT INTO messages (user_id, ts, role, text, tools, sources, model) "
                      "VALUES (?, ?, 'assistant', ?, ?, ?, ?)",
                      (user_id, now, answer, json.dumps(tools, ensure_ascii=False),
                       json.dumps(sources, ensure_ascii=False), model))

    def recent_messages(self, user_id: int, limit: int) -> list:
        """The last `limit` messages, oldest first."""
        with self._conn() as c:
            return c.execute(
                "SELECT * FROM (SELECT * FROM messages WHERE user_id = ? ORDER BY id DESC LIMIT ?) "
                "ORDER BY id ASC", (user_id, limit)).fetchall()

    def all_messages(self, user_id: int) -> list:
        with self._conn() as c:
            return c.execute("SELECT * FROM messages WHERE user_id = ? ORDER BY id ASC", (user_id,)).fetchall()

    def clear_messages(self, user_id: int) -> int:
        with self._conn() as c:
            return c.execute("DELETE FROM messages WHERE user_id = ?", (user_id,)).rowcount

    # ---------- database connections (always scoped to the owning user) ----------
    def add_connection(self, user_id: int, name: str, kind: str, host: str, port: int, database: str,
                       username: str, password_enc: str, sslmode: str) -> int:
        try:
            with self._conn() as c:
                cur = c.execute(
                    "INSERT INTO db_connections (user_id, name, kind, host, port, database, username, "
                    "password_enc, sslmode, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (user_id, name, kind, host, port, database, username, password_enc, sslmode, time.time()))
                return cur.lastrowid
        except sqlite3.IntegrityError as e:
            raise NameTaken(name) from e

    def list_connections(self, user_id: int) -> list:
        with self._conn() as c:
            return c.execute("SELECT * FROM db_connections WHERE user_id = ? ORDER BY name", (user_id,)).fetchall()

    def count_connections(self, user_id: int) -> int:
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) FROM db_connections WHERE user_id = ?", (user_id,)).fetchone()[0]

    def get_connection_by_name(self, user_id: int, name: str):
        with self._conn() as c:
            return c.execute("SELECT * FROM db_connections WHERE user_id = ? AND name = ? COLLATE NOCASE",
                             (user_id, name)).fetchone()

    def delete_connection(self, user_id: int, conn_id: int) -> bool:
        with self._conn() as c:
            return c.execute("DELETE FROM db_connections WHERE user_id = ? AND id = ?",
                             (user_id, conn_id)).rowcount > 0

    # ---------- uploaded files (the chunks themselves live in Atlas) ----------
    def add_upload(self, upload_id: str, user_id: int, filename: str, size_bytes: int, kind: str) -> None:
        now = time.time()
        try:
            with self._conn() as c:
                c.execute("INSERT INTO uploads (id, user_id, filename, size_bytes, kind, status, progress, chunks, "
                          "created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'queued', 0, 0, ?, ?)",
                          (upload_id, user_id, filename, size_bytes, kind, now, now))
        except sqlite3.IntegrityError as e:
            raise FilenameTaken(filename) from e

    def list_uploads(self, user_id: int) -> list:
        with self._conn() as c:
            return c.execute("SELECT * FROM uploads WHERE user_id = ? ORDER BY created_at DESC", (user_id,)).fetchall()

    def get_upload(self, user_id: int, upload_id: str):
        with self._conn() as c:
            return c.execute("SELECT * FROM uploads WHERE user_id = ? AND id = ?", (user_id, upload_id)).fetchone()

    def count_uploads(self, user_id: int) -> int:
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) FROM uploads WHERE user_id = ?", (user_id,)).fetchone()[0]

    def stored_chunks(self, user_id: int) -> int:
        """Passages already stored for this user (finished uploads)."""
        with self._conn() as c:
            return c.execute("SELECT COALESCE(SUM(chunks), 0) FROM uploads WHERE user_id = ? AND status = 'ready'",
                             (user_id,)).fetchone()[0]

    def update_upload(self, upload_id: str, **fields) -> None:
        allowed = {"status", "progress", "chunks", "error"}
        fields = {k: v for k, v in fields.items() if k in allowed}
        if not fields:
            return
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self._conn() as c:
            c.execute(f"UPDATE uploads SET {sets}, updated_at = ? WHERE id = ?",
                      (*fields.values(), time.time(), upload_id))

    def delete_upload(self, user_id: int, upload_id: str) -> bool:
        with self._conn() as c:
            return c.execute("DELETE FROM uploads WHERE user_id = ? AND id = ?", (user_id, upload_id)).rowcount > 0

    def fail_unfinished_uploads(self, reason: str) -> int:
        """At startup: jobs that were queued/processing died with the old process (their bytes are gone)."""
        with self._conn() as c:
            return c.execute("UPDATE uploads SET status = 'error', error = ?, updated_at = ? "
                             "WHERE status IN ('queued', 'processing')", (reason, time.time())).rowcount

    # ---------- SQL audit trail ----------
    def add_audit(self, user_id: int, connection: str, sql: str, kind: str, status: str,
                  row_count: int | None = None) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO sql_audit (user_id, connection, sql, kind, status, row_count, ts) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?)", (user_id, connection, sql, kind, status, row_count, time.time()))

    def list_audit(self, user_id: int, limit: int = 100) -> list:
        with self._conn() as c:
            return c.execute("SELECT * FROM sql_audit WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                             (user_id, limit)).fetchall()
