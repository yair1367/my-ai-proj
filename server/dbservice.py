"""Connecting to a user's PostgreSQL / Amazon Redshift and running already-vetted SQL.

Every call opens a fresh connection and closes it again (no pool). Reads run in a READ ONLY
transaction that is always rolled back; writes (only after the user approved the exact SQL) run in a
normal transaction that is committed. Both get a statement_timeout and a cap on returned rows.
"""
from dataclasses import dataclass

from . import hostguard
from .vault import Vault

MAX_CELL_CHARS = 200
MAX_RESULT_CHARS = 12_000          # keeps one result from flooding the model's context


class DbError(Exception):
    """A database problem phrased for the user and the model (never contains the password)."""


@dataclass
class QueryResult:
    text: str          # what the model sees
    row_count: int     # rows returned (reads) or affected (writes)


def _psycopg2_connect(**params):
    import psycopg2
    return psycopg2.connect(**params)


def _cell(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<binary {len(bytes(value))} bytes>"
    text = " ".join(str(value).split())
    return text if len(text) <= MAX_CELL_CHARS else text[:MAX_CELL_CHARS - 3] + "..."


def format_result(columns: list[str], rows: list, rowcount: int, max_rows: int) -> QueryResult:
    if not columns:
        affected = max(rowcount, 0)
        return QueryResult(f"OK. {affected} row(s) affected.", affected)
    shown = rows[:max_rows]
    more_rows = len(rows) > max_rows
    lines, used, cut_for_size = [" | ".join(columns)], 0, False
    for row in shown:
        line = " | ".join(_cell(v) for v in row)
        if used + len(line) > MAX_RESULT_CHARS:
            cut_for_size = True
            break
        lines.append(line)
        used += len(line)
    returned = len(lines) - 1
    note = f"Returned {returned} row(s)."
    if more_rows or cut_for_size:
        note = (f"Returned the first {returned} row(s); there are more. "
                "Use LIMIT, filters or aggregates to narrow the question.")
    return QueryResult(note + "\n" + "\n".join(lines), returned)


class DbService:
    def __init__(self, settings, vault: Vault, connect=None):
        self.settings = settings
        self.vault = vault
        self._connect = connect or _psycopg2_connect        # tests inject a fake driver here

    # ---------- connection parameters ----------
    def build_params(self, host: str, port: int, database: str, username: str, password: str,
                     sslmode: str) -> dict:
        """Vet the host (SSRF guard) and build libpq parameters that connect to the *checked IP*."""
        ips = hostguard.resolve_safe(host, port, self.settings.db_allowed_hosts)      # raises HostBlocked
        params = {
            "host": host, "hostaddr": ips[0], "port": int(port), "dbname": database, "user": username,
            "password": password, "sslmode": sslmode, "connect_timeout": 10,
            "application_name": "document-chat",
        }
        if sslmode == "verify-full":
            import certifi
            params["sslrootcert"] = certifi.where()
        return params

    def params_for(self, row) -> dict:
        return self.build_params(row["host"], row["port"], row["database"], row["username"],
                                 self.vault.decrypt(row["password_enc"]), row["sslmode"])   # may raise VaultError

    # ---------- helpers ----------
    @staticmethod
    def _clean(error: Exception, password: str = "") -> str:
        text = str(error).strip()
        first = text.splitlines()[0] if text else error.__class__.__name__
        if password:
            first = first.replace(password, "***")
        return first[:300]

    def _open(self, params: dict):
        try:
            return self._connect(**params)
        except Exception as e:
            raise DbError(f"Could not connect: {self._clean(e, params.get('password', ''))}") from e

    def test(self, params: dict) -> None:
        conn = self._open(params)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
            conn.rollback()
        except Exception as e:
            raise DbError(f"The connection works but a test query failed: {self._clean(e, params['password'])}") from e
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _execute(self, params: dict, sql: str, readonly: bool) -> QueryResult:
        max_rows = self.settings.sql_max_rows
        conn = self._open(params)
        try:
            conn.set_session(readonly=readonly, autocommit=False)
            with conn.cursor() as cur:
                cur.execute(f"SET statement_timeout = {int(self.settings.sql_timeout_seconds) * 1000}")
                cur.execute(sql)
                if cur.description:
                    columns = [d[0] for d in cur.description]
                    rows = cur.fetchmany(max_rows + 1)
                else:
                    columns, rows = [], []
                rowcount = cur.rowcount
            if readonly:
                conn.rollback()                 # nothing to keep; leave no transaction behind
            else:
                conn.commit()
            return format_result(columns, rows, rowcount, max_rows)
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            raise DbError(self._clean(e, params["password"])) from e
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def run_read(self, params: dict, sql: str) -> QueryResult:
        return self._execute(params, sql, readonly=True)

    def run_write(self, params: dict, sql: str) -> QueryResult:
        return self._execute(params, sql, readonly=False)
