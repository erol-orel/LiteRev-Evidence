"""The suite's own database: created next to `DB_URL`, built with the real schema, dropped at
the end of the session (`tests/conftest.py` drives it).

The integration tests used to share the database `DB_URL` names, and nineteen files dropped
and recreated its corpus tables, each with its own column set (audit A10-01): a test passed or
failed on what the files before it had left, and the database a test ran on was not the one
production runs. Now the session creates a throwaway database on the same server, named after
the `DB_URL` database plus a suffix, builds it the way a new deployment does (schema.sql, then
the startup DDL `import main` runs, the recipe of `tests/test_fresh_db_bootstrap.py`) and points
`DB_URL` at it before any test module imports `main`. Between two tests, one TRUNCATE empties
what the test wrote; no test changes the schema (the reset says which one did).

Pure helpers, no pytest import: the fixtures live in conftest.
"""
from __future__ import annotations

import importlib.util
import os
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: Tables a reset leaves alone: the schema's own bookkeeping, not rows a test writes.
#: `schema_migration` is restored to its state after the boot instead (see RESET_SQL): it also
#: holds the tombstones of deleted scenarios, which a test writes.
KEEP = ("alembic_version", "schema_migration")

#: Postgres cuts identifiers at 63 bytes.
_MAX_NAME = 63


def bootstrap_module():
    """scripts/db_bootstrap.py (scripts/ is not a package), shared with the smoke test runner
    and the fresh-database test."""
    path = os.path.join(ROOT, "scripts", "db_bootstrap.py")
    spec = importlib.util.spec_from_file_location("db_bootstrap", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _connect(url, dbname: str | None = None, timeout: int = 5):
    import psycopg

    kwargs = {"host": url.host or "localhost", "port": url.port or 5432,
              "dbname": dbname or url.database, "user": url.username,
              "password": url.password, "connect_timeout": timeout}
    conn = psycopg.connect(**{k: v for k, v in kwargs.items() if v is not None})
    conn.autocommit = True
    return conn


def make_url_of(conn):
    """The SQLAlchemy URL of the database a psycopg connection is open on."""
    from sqlalchemy.engine import URL

    i = conn.info
    return URL.create("postgresql+psycopg", username=i.user, password=i.password or None,
                      host=i.host, port=i.port, database=i.dbname)


def database_name(base: str) -> str:
    """`<base>_t<8 hex>`, cut to fit Postgres' 63 bytes."""
    suffix = f"_t{uuid.uuid4().hex[:8]}"
    return (base or "literev")[: _MAX_NAME - len(suffix)] + suffix


def create(raw_url: str):
    """Create the throwaway database next to `raw_url` and apply schema.sql to it.

    Returns (SQLAlchemy URL of the new database, pgvector available) or raises when the
    server cannot be reached or refuses CREATE DATABASE."""
    from sqlalchemy.engine import make_url

    url = make_url(raw_url)
    name = database_name(url.database or "")
    admin = _connect(url)
    try:
        with admin.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{name}"')
    finally:
        admin.close()
    new = url.set(database=name)
    try:
        has_vector = bootstrap_module().apply_schema(new.render_as_string(hide_password=False))
    except Exception:
        drop(new)
        raise
    return new, has_vector


def boot(url) -> None:
    """Run the startup DDL `import main` runs against the database at `url`, in a process of
    its own (an import in this one would bind to the session's database)."""
    import subprocess
    import sys

    env = {**os.environ, "DB_URL": url.render_as_string(hide_password=False),
           "WRITE_API_KEY": os.environ.get("WRITE_API_KEY") or "k", "ADMIN_API_KEY": "",
           "OPENAI_API_KEY": "", "WARM_ON_STARTUP": "0", "ENRICHMENT_WORKER_ON_STARTUP": "0"}
    proc = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {ROOT!r}); import main"],
                          env=env, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(f"the startup DDL failed on {url.database}: {proc.stderr[-2000:]}")


def create_template(raw_url):
    """A database built as a new deployment's is before its first start (schema.sql, then the
    startup DDL of `import main`), to copy for the tests that need a database of their own.
    Nothing ever connects to it after this, so that CREATE DATABASE ... TEMPLATE can copy it."""
    url, _vector = create(raw_url)
    try:
        boot(url)
    except Exception:
        drop(url)
        raise
    return url


def copy_of(template_url):
    """A new database copied from `template_url` (a file copy, a fraction of a second)."""
    name = database_name(template_url.database.rsplit("_t", 1)[0])
    admin = _connect(template_url, dbname="postgres")
    try:
        with admin.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{name}" TEMPLATE "{template_url.database}"')
    finally:
        admin.close()
    return template_url.set(database=name)


def drop(url) -> None:
    """Drop the throwaway database, ending whatever still holds a connection to it."""
    admin = _connect(url, dbname="postgres")
    try:
        with admin.cursor() as cur:
            cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname = %s AND pid <> pg_backend_pid()", (url.database,))
            cur.execute(f'DROP DATABASE IF EXISTS "{url.database}"')
    finally:
        admin.close()


#: What a test may not change: the tables of `public`, their columns with type and NOT NULL,
#: their indexes and their triggers. A temporary table lives in its own schema and is free.
SCHEMA_ROWS_SQL = """
    SELECT 'column ' || c.relname || '.' || a.attname || ' ' || format_type(a.atttypid, a.atttypmod)
           || CASE WHEN a.attnotnull THEN ' not null' ELSE '' END
    FROM pg_attribute a
    JOIN pg_class c ON c.oid = a.attrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND a.attnum > 0 AND NOT a.attisdropped
    UNION ALL
    SELECT 'index ' || indexdef FROM pg_indexes WHERE schemaname = 'public'
    UNION ALL
    SELECT 'trigger ' || t.tgrelid::regclass::text || ' ' || t.tgname
    FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND NOT t.tgisinternal
"""

#: One round trip per reset: the tables a test left rows in are emptied by ONE
#: `TRUNCATE ... RESTART IDENTITY CASCADE`, every sequence it moved starts over, the migration
#: ledger goes back to what the boot recorded, and the fingerprint of the schema comes back for
#: the caller to compare. A table with no row is not truncated: a TRUNCATE of every table costs
#: 40 to 80 ms, three minutes over the suite, where the check costs about one.
RESET_SQL = """
CREATE FUNCTION pg_temp.literev_reset(keep text[]) RETURNS text LANGUAGE plpgsql AS $fn$
DECLARE
    t text;
    dirty text[] := '{}';
    found boolean;
BEGIN
    FOR t IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
               AND NOT (c.relname = ANY (keep)) LOOP
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM public.%I)', t) INTO found;
        IF found THEN
            dirty := dirty || t;
        END IF;
    END LOOP;
    IF array_length(dirty, 1) IS NOT NULL THEN
        EXECUTE 'TRUNCATE ' || (SELECT string_agg(format('public.%I', x), ', ') FROM unnest(dirty) x)
                || ' RESTART IDENTITY CASCADE';
    END IF;
    -- Every sequence a test moved starts over, those no column owns too (schema.sql's
    -- `literature_document_id_seq` and `document_chunk_id_seq`), which RESTART IDENTITY
    -- leaves where they were.
    PERFORM setval(format('public.%I', ps.sequencename)::regclass, ps.start_value, false)
    FROM pg_sequences ps WHERE ps.schemaname = 'public' AND ps.last_value IS NOT NULL;
    IF to_regclass('public.schema_migration') IS NOT NULL
       AND EXISTS ((SELECT * FROM public.schema_migration EXCEPT SELECT * FROM pg_temp.literev_boot_ledger)
                   UNION ALL
                   (SELECT * FROM pg_temp.literev_boot_ledger EXCEPT SELECT * FROM public.schema_migration)) THEN
        DELETE FROM public.schema_migration;
        INSERT INTO public.schema_migration SELECT * FROM pg_temp.literev_boot_ledger;
    END IF;
    RETURN (SELECT md5(coalesce(string_agg(r, E'\n' ORDER BY r), '')) FROM (%s) s(r));
END
$fn$
"""


class Resetter:
    """A connection of its own to the throwaway database, holding the reset function and the
    ledger and schema the boot left."""

    def __init__(self, url):
        self.conn = _connect(url)
        with self.conn.cursor() as cur:
            # A test that leaves a transaction open on a table makes the TRUNCATE wait: it says
            # so after this long rather than hanging the run.
            cur.execute("SET lock_timeout = '60s'")
            cur.execute("SET client_min_messages = warning")
            cur.execute("SELECT to_regclass('public.schema_migration') IS NOT NULL")
            if cur.fetchone()[0]:
                cur.execute("CREATE TEMP TABLE literev_boot_ledger AS SELECT * FROM public.schema_migration")
            else:                                             # pragma: no cover - schema.sql has it
                cur.execute("CREATE TEMP TABLE literev_boot_ledger (name TEXT)")
            cur.execute(RESET_SQL.replace("%s", SCHEMA_ROWS_SQL))
        self.schema_rows = self.rows()
        self.fingerprint = self.reset()

    def rows(self) -> set[str]:
        with self.conn.cursor() as cur:
            cur.execute(SCHEMA_ROWS_SQL)
            return {r[0] for r in cur.fetchall()}

    def reset(self) -> str:
        """Empty what a test wrote; return the schema's fingerprint."""
        with self.conn.cursor() as cur:
            cur.execute("SELECT pg_temp.literev_reset(%s)", (list(KEEP),))
            return cur.fetchone()[0]

    def blockers(self) -> list[str]:
        """The sessions holding the locks a reset waits for, to name them in an error."""
        with self.conn.cursor() as cur:
            cur.execute("SELECT pid, state, left(query, 160) FROM pg_stat_activity "
                        "WHERE datname = current_database() AND pid <> pg_backend_pid() "
                        "AND state <> 'idle'")
            return [f"pid {p} {s}: {q}" for p, s, q in cur.fetchall()]

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:                                     # pragma: no cover
            pass
