"""The terms of measure of an epidemiological parameter, and the per-article flag that says
whether a title or an abstract carries one.

Two readers ask "does this article report a parameter?" over a whole scenario: the
threshold curve (`api/relevance.py`, its `with_parameter_*` columns, over every candidate
article, relevant or not) and the parameter candidate scan (`api/variables.py`, over the
relevant subset). Both asked it with a case-insensitive regex over the title and the
abstract of every row, on every call: 4.5 s of the 4.9 s of a threshold curve on a corpus of
41,000 articles (local measure, WP-18, audit A3-28).

The answer depends on the text of the article and on the regex, never on the scenario. It is
therefore computed ONCE per article and kept in a narrow side table, `document_param_terms`,
written at ingest by a trigger on `literature_document` (an insert, or a change of the title
or the abstract), with the version of the regex and a hash of the text it was computed from.
A reader takes the stored flag only when both still match, and falls back to the regex itself
otherwise (`reports_param_ta_sql`): the answer is the same in every state, before the backfill
has reached a row, after a change of the terms below, after a write that bypassed the trigger,
or when the table is empty. Checking the hash costs about 1 microsecond per article (53 ms on
41,000), against about 110 for the regex.

A side table, like `document_search`, and not a column: the backfill rewrites narrow rows,
never the wide rows of `literature_document` and the entries of their trigram indexes. It has
no foreign key, so it is created at startup whatever exists yet (a fresh database of the CI
has no `literature_document` at that point); a row left behind by a deleted document cannot
mislead a reader, since its hash no longer matches anything, and a trigger removes it anyway
where it can be created.
"""
from __future__ import annotations

import re
import threading
import time
import zlib
from typing import Any

from sqlalchemy import text

from .core import engine, logger

# Termes de MESURE par paramètre (EN + FR). Une même source pour le pré-filtre SQL, le
# filtre Python et le drapeau rangé par article : pas de divergence possible entre eux.
_PARAM_PHRASES: dict[str, tuple[str, ...]] = {
    "r0": ("basic reproduction number", "reproduction number", "reproductive number",
           "reproduction ratio", "nombre de reproduction", "taux de reproduction"),
    "serial_interval_days": ("serial interval", "generation interval", "generation time",
                             "intervalle sériel", "intervalle de génération"),
    "incubation_period_days": ("incubation period", "période d'incubation", "periode d'incubation",
                               "latent period", "période de latence"),
    "infectious_period_days": ("infectious period", "infectiousness duration", "duration of infectiousness",
                               "shedding duration", "duration of viremia", "période infectieuse",
                               "durée d'infectiosité"),
    "cfr": ("case fatality", "case-fatality", "fatality rate", "fatality ratio",
            "létalité", "letalite", "taux de décès", "death rate among cases"),
    "immunity_duration_days": ("duration of immunity", "immunity duration", "waning immunity",
                               "duration of protection", "durée de l'immunité", "durée de protection",
                               "seroprotection duration"),
}
# Sigles courts : exigent des frontières de mot, sinon « R0 » matche « macro0 ».
_PARAM_TOKENS: dict[str, tuple[str, ...]] = {
    "r0": ("R0", "R-0", "R_0", "Rzero"),
}


def _param_regex(params=None, boundary: str = r"\b") -> str:
    """Alternation regex des termes de mesure (paramètres demandés, ou tous). `boundary`
    vaut r'\\b' pour Python et r'\\y' pour Postgres. Pur."""
    names = tuple(params or _PARAM_PHRASES)
    parts: list[str] = []
    for name in names:
        parts.extend(re.escape(p) for p in _PARAM_PHRASES.get(name, ()))
        parts.extend(f"{boundary}{re.escape(t)}{boundary}" for t in _PARAM_TOKENS.get(name, ()))
    return "|".join(parts)


#: The regex as Postgres reads it (`~*`), for every parameter.
PARAM_RX = _param_regex(boundary=r"\y")
#: The version a stored flag was computed with: a checksum of the regex itself, so a change
#: of the terms above makes every stored flag stale without anyone having to bump a number.
PARAM_RX_VERSION = zlib.crc32(PARAM_RX.encode("utf-8")) & 0x7FFFFFFF


def title_abstract_sql(doc: str = "d") -> str:
    """The text the flag is about: the title, a space, the abstract. Pure."""
    return f"(COALESCE({doc}.title, '') || ' ' || COALESCE({doc}.abstract, ''))"


def param_terms_join_sql(doc: str = "d", flag: str = "pt") -> str:
    """The join that brings the stored flag of `doc` beside it. A LEFT join: a document the
    backfill has not reached has no row, and is answered by the regex. Pure."""
    return f"LEFT JOIN document_param_terms {flag} ON {flag}.document_id = {doc}.id"


def title_abstract_hash_sql(doc: str = "d") -> str:
    """The hash the stored flag was computed from (`hashtext`, an int4). Pure."""
    return f"hashtext({title_abstract_sql(doc)})"


def reports_param_ta_sql(doc: str = "d", flag: str = "pt", rx: str = ":rx") -> str:
    """TRUE when a term of measure appears in the title or the abstract of `doc`, else FALSE.

    The stored flag when it was computed with the current regex AND from the current text,
    the regex itself (bound as `rx`, `PARAM_RX`) otherwise: the same answer in every state,
    the second only slower. Needs `param_terms_join_sql(doc, flag)` in the FROM. Pure."""
    return (f"(CASE WHEN {flag}.rx_version = {PARAM_RX_VERSION}"
            f" AND {flag}.ta_hash = {title_abstract_hash_sql(doc)} THEN {flag}.in_title_abstract"
            f" ELSE {title_abstract_sql(doc)} ~* {rx} END)")


def _sql_literal(s: str) -> str:
    """A standard SQL string literal (standard_conforming_strings: backslashes are literal,
    a quote is doubled). The regex carries an apostrophe ("période d'incubation"). Pure."""
    return "'" + s.replace("'", "''") + "'"


#: The side table, its two functions and its three triggers. Idempotent, applied at startup by
#: `schema_boot` (never from a worker thread). The function is replaced at every start, so a
#: change of the terms reaches the trigger with the code that made it.
def param_terms_ddl() -> list[str]:
    rx = _sql_literal(PARAM_RX)

    def trigger(name: str, timing: str, fn: str) -> str:
        return f"""
        DO $$
        BEGIN
            IF to_regclass('literature_document') IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM pg_trigger t
                               WHERE t.tgname = '{name}' AND t.tgrelid = to_regclass('literature_document')) THEN
                CREATE TRIGGER {name} {timing}
                    EXECUTE PROCEDURE {fn}();
            END IF;
        END
        $$
        """
    return [
        """
        CREATE TABLE IF NOT EXISTS document_param_terms (
            document_id       BIGINT PRIMARY KEY,
            in_title_abstract BOOLEAN NOT NULL,
            rx_version        INTEGER NOT NULL,
            ta_hash           INTEGER NOT NULL,
            updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
        f"""
        CREATE OR REPLACE FUNCTION literev_param_terms_doc() RETURNS TRIGGER
        LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO document_param_terms (document_id, in_title_abstract, rx_version, ta_hash, updated_at)
            VALUES (NEW.id, {title_abstract_sql('NEW')} ~* {rx}, {PARAM_RX_VERSION},
                    {title_abstract_hash_sql('NEW')}, now())
            ON CONFLICT (document_id) DO UPDATE
                SET in_title_abstract = EXCLUDED.in_title_abstract, rx_version = EXCLUDED.rx_version,
                    ta_hash = EXCLUDED.ta_hash, updated_at = now();
            RETURN NULL;
        END
        $$
        """,
        """
        CREATE OR REPLACE FUNCTION literev_param_terms_doc_del() RETURNS TRIGGER
        LANGUAGE plpgsql AS $$
        BEGIN
            DELETE FROM document_param_terms WHERE document_id = OLD.id;
            RETURN NULL;
        END
        $$
        """,
        trigger("trg_param_terms_doc_ins", "AFTER INSERT ON literature_document FOR EACH ROW",
                "literev_param_terms_doc"),
        trigger("trg_param_terms_doc_upd",
                "AFTER UPDATE OF title, abstract ON literature_document FOR EACH ROW"
                " WHEN (OLD.title IS DISTINCT FROM NEW.title OR OLD.abstract IS DISTINCT FROM NEW.abstract)",
                "literev_param_terms_doc"),
        trigger("trg_param_terms_doc_del", "AFTER DELETE ON literature_document FOR EACH ROW",
                "literev_param_terms_doc_del"),
    ]


#: Documents per backfill transaction, and the pause between two batches: the regex costs
#: about 0.1 ms per article, so a batch holds its transaction for a fraction of a second.
PARAM_TERMS_BATCH = 2000
PARAM_TERMS_PAUSE_S = 0.2


def backfill_param_terms(batch: int = PARAM_TERMS_BATCH, max_batches: int | None = None,
                         pause: float = 0.0) -> dict[str, int]:
    """Compute the flag of the documents that have none, or one computed with an older regex
    or from an older text, walking the library by `batch` documents in the order of their
    id, each batch in its own transaction. Idempotent: a second pass writes nothing.
    Returns {"written", "batches", "documents"}."""
    out = {"written": 0, "batches": 0, "documents": 0}
    upsert = text(f"""
        INSERT INTO document_param_terms (document_id, in_title_abstract, rx_version, ta_hash, updated_at)
        SELECT d.id, {title_abstract_sql('d')} ~* :rx, {PARAM_RX_VERSION}, {title_abstract_hash_sql('d')}, now()
        FROM literature_document d
        LEFT JOIN document_param_terms p ON p.document_id = d.id
        WHERE d.id = ANY(CAST(:ids AS bigint[]))
          AND (p.document_id IS NULL OR p.rx_version <> {PARAM_RX_VERSION}
               OR p.ta_hash <> {title_abstract_hash_sql('d')})
        ON CONFLICT (document_id) DO UPDATE
            SET in_title_abstract = EXCLUDED.in_title_abstract, rx_version = EXCLUDED.rx_version,
                ta_hash = EXCLUDED.ta_hash, updated_at = now()
    """)
    after = 0
    while max_batches is None or out["batches"] < max_batches:
        with engine.begin() as conn:
            ids = [int(r[0]) for r in conn.execute(text(
                "SELECT id FROM literature_document WHERE id > :after ORDER BY id LIMIT :n"),
                {"after": after, "n": max(1, int(batch))})]
            if not ids:
                break
            out["written"] += int(conn.execute(upsert, {"rx": PARAM_RX, "ids": ids}).rowcount or 0)
        out["batches"] += 1
        out["documents"] += len(ids)
        after = ids[-1]
        if len(ids) < batch:
            break
        if pause:
            time.sleep(pause)
    return out


_backfill_lock = threading.Lock()
_backfill_started = False


def start_param_terms_backfill() -> bool:
    """Run the backfill once in a daemon thread, after the app has started serving. Returns
    whether it was started now. Never raises: until it is done the readers use the regex."""
    global _backfill_started
    with _backfill_lock:
        if _backfill_started:
            return False
        _backfill_started = True

    def _run() -> None:
        try:
            t0 = time.time()
            done = backfill_param_terms(pause=PARAM_TERMS_PAUSE_S)
            if done["written"]:
                logger.info(f"document_param_terms: {done['written']} documents flagged in "
                            f"{time.time() - t0:.0f} s ({done['batches']} batches).")
        except Exception as e:                               # noqa: BLE001 - the readers fall back
            logger.warning(f"document_param_terms backfill: {e}")
    threading.Thread(target=_run, daemon=True, name="param-terms-backfill").start()
    return True


def param_terms_state() -> dict[str, Any]:
    """How many documents carry a current flag, for a reader who wonders why a curve is
    slow: the others are answered by the regex."""
    with engine.connect() as conn:
        row = conn.execute(text(
            "SELECT COUNT(*) FILTER (WHERE rx_version = :v) AS current, COUNT(*) AS rows "
            "FROM document_param_terms"), {"v": PARAM_RX_VERSION}).mappings().first()
    return {"version": PARAM_RX_VERSION, "current": int(row["current"] or 0), "rows": int(row["rows"] or 0)}
