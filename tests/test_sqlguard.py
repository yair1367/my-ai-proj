"""The SQL guard: what may run freely, what needs approval, what never runs."""
import pytest

from server.sqlguard import BLOCKED, READ, WRITE, classify, lex

DIALECTS = ["postgres", "redshift"]

READS = [
    "SELECT 1",
    "select * from a join b using (id) where x > 1;",
    "WITH c AS (SELECT 1) SELECT * FROM c",
    "(SELECT 1) UNION (SELECT 2)",
    "SELECT * FROM t WHERE a = 'it''s;fine'",
    "SELECT 1 -- ; DROP TABLE x\n",
    "/* DROP TABLE x; */ SELECT 1",
    "/* nested /* comment */ still comment; DROP TABLE x */ SELECT 1",
    "SELECT $$a;b$$, 2",
    "SELECT $tag$ ; DROP TABLE x $tag$",
    'select 1 as "semi;colon"',
    "SELECT E'it\\'s; fine'",                       # E'' strings: backslash escapes the quote
    "SHOW search_path",
    "EXPLAIN SELECT * FROM t",
    "SELECT 1 FOR UPDATE",                           # classified read; the read-only transaction rejects it
    "SELECT * FROM information_schema.columns WHERE table_schema = 'public'",
]

WRITES = [
    "WITH d AS (DELETE FROM t RETURNING *) SELECT * FROM d",
    "SELECT * INTO newt FROM t",
    "INSERT INTO t VALUES (1)",
    "UPDATE t SET a = 1",
    "DELETE FROM t",
    "TRUNCATE t",
    "CREATE TABLE t (a int)",
    "DROP TABLE t",
    "ALTER TABLE t ADD c int",
    "GRANT SELECT ON t TO u",
    "CALL some_procedure()",
    "MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN DELETE",
    "ANALYZE t",
]

BLOCKED_SQL = [
    "",
    "  ;  ",
    "SELECT 1; DROP TABLE x",
    "SELECT 1; SELECT 2",
    "SELECT 'a\\'; DROP TABLE x; --'",               # backslash is literal in normal strings: 2nd statement is real
    "SELECT 'unterminated",
    "/* unterminated SELECT 1",
    'SELECT "unterminated',
    "SELECT $$unterminated",
    "SET ROLE admin",
    "/* x */ SeT search_path = other",
    "BEGIN",
    "COMMIT",
    "ROLLBACK",
    "SAVEPOINT a",
    "COPY t TO '/tmp/x'",
    "UNLOAD ('select 1') TO 's3://bucket/' IAM_ROLE 'arn'",
    "DO $$ BEGIN PERFORM 1; END $$",
    "VACUUM",
    "LOCK TABLE t",
    "PREPARE p AS SELECT 1",
    "EXPLAIN ANALYZE DELETE FROM t",
    "SELECT dblink_exec('host=x', 'DROP TABLE y')",
    'SELECT "dblink_exec"(\'host=x\', \'y\')',
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT pg_ls_dir('/')",
    "SELECT lo_import('/etc/passwd')",
    "SELECT set_config('default_transaction_read_only', 'off', false)",
    "SELECT pg_terminate_backend(123)",
    "SELECT pg_advisory_lock(1)",
    "ALTER SYSTEM SET log_statement = 'all'",
    "CREATE EXTENSION dblink",
    "x" * 30_000,
]


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("sql", READS)
def test_reads(sql, dialect):
    v = classify(sql, dialect)
    assert v.kind == READ, v
    assert v.sql and not v.sql.endswith(";")


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("sql", WRITES)
def test_writes_need_approval(sql, dialect):
    v = classify(sql, dialect)
    assert v.kind == WRITE, v
    assert v.reason


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("sql", BLOCKED_SQL)
def test_blocked(sql, dialect):
    v = classify(sql, dialect)
    assert v.kind == BLOCKED, v
    assert v.reason


def test_executed_sql_is_the_original_statement_without_trailing_semicolon():
    assert classify("  SELECT 1 ;  ").sql == "SELECT 1"
    assert classify("select 'a;b' ").sql == "select 'a;b'"


def test_lexer_agrees_on_statement_counts():
    assert len(lex("SELECT 1; SELECT 2; SELECT 3;")) == 3
    assert len(lex("SELECT ';' ; ")) == 1
    assert len(lex("SELECT 'a\\'; DROP TABLE x; --'")) >= 2          # normal string: backslash is literal
    assert len(lex("SELECT E'a\\'; DROP TABLE x; --'")) == 1          # E string: backslash escapes
    assert lex("SELECT \"My Col\" FROM t") == ["SELECT My Col FROM t"]


def test_blocked_function_names_inside_strings_do_not_trigger():
    v = classify("SELECT 'dblink_exec(' AS note, 'pg_read_file(' AS other")
    assert v.kind == READ


def test_blocked_reason_is_readable_for_the_model():
    assert "one SQL statement" in classify("SELECT 1; SELECT 2").reason
    assert "not allowed" in classify("SET ROLE x").reason
