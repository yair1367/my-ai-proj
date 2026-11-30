"""
Decide what the model's SQL is allowed to do: read, write (needs the user's approval) or blocked.

Two independent parsers must agree before anything runs:
  1. A small PostgreSQL-aware lexer (strings, E'' strings, $$ quotes, nested comments, quoted
     identifiers) that splits the text into statements and produces a "skeleton" (literals and
     comments removed) used for keyword and function checks.
  2. sqlglot, which classifies the statement.
If the two disagree about how many statements there are, the SQL is blocked. Reads additionally run
in a READ ONLY transaction (see dbservice), so even a misclassification cannot change data.
"""
import logging
import re
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

logging.getLogger("sqlglot").setLevel(logging.ERROR)     # it warns when it falls back to a generic "Command"

READ, WRITE, BLOCKED = "read", "write", "blocked"
MAX_SQL_CHARS = 20_000


@dataclass(frozen=True)
class Verdict:
    kind: str            # "read" | "write" | "blocked"
    reason: str = ""     # why it is blocked, or what makes it a write
    sql: str = ""        # the single statement to execute


class _Unterminated(Exception):
    pass


_WORD = re.compile(r"[A-Za-z0-9_]")
_DOLLAR_TAG = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)?\$")


def lex(sql: str) -> list[str]:
    """Split into statements and return each one's skeleton (comments removed, string/dollar-quoted
    literals replaced by '', quoted identifiers unquoted). Raises _Unterminated on unclosed quotes/comments."""
    statements: list[str] = []
    cur: list[str] = []
    i, n = 0, len(sql)

    def flush():
        text = "".join(cur).strip()
        if text:
            statements.append(text)
        cur.clear()

    while i < n:
        c, nxt = sql[i], sql[i + 1] if i + 1 < n else ""
        if c == "-" and nxt == "-":                                   # line comment
            while i < n and sql[i] != "\n":
                i += 1
            cur.append(" ")
        elif c == "/" and nxt == "*":                                 # block comment (PostgreSQL nests them)
            depth, i = 1, i + 2
            while i < n and depth:
                if sql.startswith("/*", i):
                    depth, i = depth + 1, i + 2
                elif sql.startswith("*/", i):
                    depth, i = depth - 1, i + 2
                else:
                    i += 1
            if depth:
                raise _Unterminated("unterminated /* comment")
            cur.append(" ")
        elif c == "'":                                                # string literal
            escapes = i > 0 and sql[i - 1] in "eE" and (i < 2 or not _WORD.match(sql[i - 2]))   # E'..' strings
            i += 1
            closed = False
            while i < n:
                if escapes and sql[i] == "\\":
                    i += 2
                    continue
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":               # doubled quote = literal quote
                        i += 2
                        continue
                    closed = True
                    break
                i += 1
            if not closed:
                raise _Unterminated("unterminated string literal")
            i += 1
            cur.append("''")
            continue
        elif c == '"':                                                # quoted identifier
            i += 1
            ident = []
            closed = False
            while i < n:
                if sql[i] == '"':
                    if i + 1 < n and sql[i + 1] == '"':
                        ident.append('"')
                        i += 2
                        continue
                    closed = True
                    break
                ident.append(sql[i])
                i += 1
            if not closed:
                raise _Unterminated("unterminated quoted identifier")
            i += 1
            cur.append("".join(ident))
            continue
        elif c == "$" and not (i > 0 and _WORD.match(sql[i - 1])):    # $$ or $tag$ dollar quoting
            m = _DOLLAR_TAG.match(sql, i)
            if m:
                end = sql.find(m.group(0), m.end())
                if end < 0:
                    raise _Unterminated("unterminated dollar-quoted string")
                i = end + len(m.group(0))
                cur.append("''")
                continue
            cur.append(c)
        elif c == ";":
            flush()
        else:
            cur.append(c)
        i += 1
    flush()
    return statements


# Statements that must never run, even with approval: they escape the per-call sandbox
# (transaction control, session settings) or reach outside the database (files, S3, other servers).
BLOCKED_KEYWORDS = {
    "set", "reset", "do", "load", "lock", "listen", "unlisten", "notify", "prepare", "execute",
    "deallocate", "discard", "vacuum", "unload", "copy", "begin", "start", "commit", "end", "abort",
    "rollback", "savepoint", "release", "checkpoint",
}
_BLOCKED_PATTERNS = [
    (re.compile(r"\balter\s+system\b"), "ALTER SYSTEM is not allowed"),
    (re.compile(r"\bcreate\s+extension\b"), "CREATE EXTENSION is not allowed"),
    (re.compile(
        r"\b(dblink\w*|pg_read_\w+|pg_ls_\w+|pg_stat_file|pg_file_\w+|lo_\w+|pg_terminate_backend|"
        r"pg_cancel_backend|set_config|pg_reload_conf|pg_rotate_logfile|pg_switch_wal|pg_create_\w+|"
        r"pg_drop_\w+|pg_advisory_\w+|pg_promote)\s*\("),
     "this function can read files, reach other servers or change server state and is not allowed"),
]


def _types(*names):
    return tuple(t for t in (getattr(exp, n, None) for n in names) if t is not None)


_WRITE_NODES = _types("Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "TruncateTable",
                      "Grant", "Revoke", "Comment", "Analyze", "Into", "Refresh", "Command")
_BLOCKED_NODES = _types("Copy", "Transaction", "Commit", "Rollback", "Set", "Use", "Pragma")
_QUERY_NODES = _types("Query", "Select", "SetOperation", "Union", "Subquery")


def classify(sql: str, dialect: str = "postgres") -> Verdict:
    """Classify one SQL call. `dialect` is "postgres" or "redshift"."""
    text = (sql or "").strip()
    if not text:
        return Verdict(BLOCKED, "The SQL is empty.")
    if len(text) > MAX_SQL_CHARS:
        return Verdict(BLOCKED, f"The SQL is longer than {MAX_SQL_CHARS} characters.")

    try:
        skeletons = lex(text)
    except _Unterminated as e:
        return Verdict(BLOCKED, f"The SQL is malformed ({e}).")
    if len(skeletons) != 1:
        return Verdict(BLOCKED, "Only one SQL statement per call is allowed." if skeletons else "The SQL is empty.")
    skeleton = skeletons[0].lower()

    try:
        parsed = [p for p in sqlglot.parse(text, read=dialect) if p is not None]
    except SqlglotError as e:
        return Verdict(BLOCKED, f"The SQL could not be understood ({str(e).splitlines()[0][:120]}). "
                                "Rewrite it more simply.")
    if len(parsed) != 1:
        return Verdict(BLOCKED, "Only one SQL statement per call is allowed.")
    node = parsed[0]

    first = re.match(r"\s*([a-z_]+)", skeleton)
    keyword = first.group(1) if first else ""
    if keyword in BLOCKED_KEYWORDS or isinstance(node, _BLOCKED_NODES):
        return Verdict(BLOCKED, f"{(keyword or 'This statement').upper()} statements are not allowed.")
    for pattern, why in _BLOCKED_PATTERNS:
        if pattern.search(skeleton):
            return Verdict(BLOCKED, why[0].upper() + why[1:] + ".")

    statement = text[:-1].rstrip() if text.endswith(";") else text

    if isinstance(node, exp.Command):                      # statements sqlglot has no detailed model for
        if keyword == "show":
            return Verdict(READ, sql=statement)
        if keyword == "explain":
            if re.search(r"\banalyze\b", skeleton):
                return Verdict(BLOCKED, "EXPLAIN ANALYZE executes the statement. Run the statement itself, "
                                        "or use plain EXPLAIN.")
            return Verdict(READ, sql=statement)
        return Verdict(WRITE, f"{keyword.upper() or 'This statement'} may change data or structure.", statement)

    if isinstance(node, _QUERY_NODES) and not isinstance(node, _WRITE_NODES):
        modifying = node.find(*_WRITE_NODES)
        if modifying is None:
            return Verdict(READ, sql=statement)
        what = "SELECT ... INTO creates a table" if isinstance(modifying, exp.Into) else "it modifies data"
        return Verdict(WRITE, f"This query changes data ({what}).", statement)

    return Verdict(WRITE, f"{type(node).__name__.upper()} changes data or structure.", statement)
