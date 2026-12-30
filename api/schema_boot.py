"""Startup DDL: tables, columns and indexes the app adds on top of schema.sql.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import json
import os
import re
import threading

from sqlalchemy import text, bindparam

import lexical_search as _lex
import llm_usage as _llm_usage
import runtime_settings as _runtime_settings

from .core import (
    _msg,
    _openai_pause_reason,
    _pause_after_llm_error,
    ceiling_lifted_at,
    engine,
    install_log_redaction,
    logger,
    openai_pause_summary,
    redact_keys,
)

#: The model roles the background worker calls: the embeddings, then the PICO's chat. Its
#: record names the pause of either (`openai_pause_summary`), not the "bulk" role's alone.
_WORKER_ROLES = ("embedding", "bulk")
from .documents import EmbeddingStopped, _embed_chunks_resilient  # noqa: E402
from .param_terms import param_terms_ddl, start_param_terms_backfill  # noqa: E402

# ─────────────────────────────────────────────────────────────────────────────
# Index de performance
# ─────────────────────────────────────────────────────────────────────────────
# Instructions de DDL de démarrage qui ont ÉCHOUÉ, accumulées au fil des _ensure_*.
# Le DDL de démarrage échoue OUVERT par conception (un serveur qui refuse de démarrer
# est pire) - mais jusqu'ici la seule trace était une ligne de log, et /health
# continuait d'annoncer « ok » sur une base incomplète. Cette liste rend l'état
# dégradé LISIBLE (cf. /health).
_SCHEMA_DDL_FAILURES: list[str] = []

# Tables sans lesquelles l'application ne peut pas servir ses écrans principaux.
_REQUIRED_TABLES = (
    "literature_document", "document_chunk", "article_scenarios",
    "user_scenarios", "user_scenario_folders", "scenario_settings",
)


#: The lock a startup DDL statement may wait for. `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`
#: takes the table to itself BEFORE it checks whether the column exists, so behind a long
#: read (the nightly pg_dump holds every table for about 12 minutes) it would hold up
#: `import main`, /health and the deploy. Past this, the statement gives up, is logged and
#: recorded in `schema.ok`, and the next start runs it again; the startup itself goes on.
STARTUP_DDL_LOCK_TIMEOUT = "5s"

_ALTER_TABLE_RE = re.compile(r"^\s*ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?(\w+)\s+(.*?)\s*;?\s*$",
                             re.IGNORECASE | re.DOTALL)
_ADD_COLUMN_RE = re.compile(r"^ADD\s+(?:COLUMN\s+)?IF\s+NOT\s+EXISTS\s+(\w+)\b", re.IGNORECASE)


def _added_columns(sql: str) -> tuple[str, list[str]] | None:
    """(table, columns) when `sql` is an `ALTER TABLE` made only of `ADD COLUMN IF NOT EXISTS`
    clauses, else None. Unquoted names, folded to lower case as Postgres folds them."""
    m = _ALTER_TABLE_RE.match(re.sub(r"--[^\n]*", "", sql))
    if not m:
        return None
    clauses, depth, start, body = [], 0, 0, m.group(2)
    for i, ch in enumerate(body):                 # virgules de premier niveau seulement
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            clauses.append(body[start:i])
            start = i + 1
    clauses.append(body[start:])
    cols = []
    for clause in clauses:
        c = _ADD_COLUMN_RE.match(clause.strip())
        if not c:
            return None
        cols.append(c.group(1).lower())
    return m.group(1).lower(), cols


def _columns_already_there(conn, sql: str) -> bool:
    """True when `sql` only adds columns that all exist: it would change nothing, and is not
    sent, so a normal boot takes no ACCESS EXCLUSIVE lock (information_schema takes none)."""
    parsed = _added_columns(sql)
    if not parsed:
        return False
    table, cols = parsed
    have = {r[0] for r in conn.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = :t"), {"t": table})}
    return set(cols) <= have


_ALTER_DEFAULT_RE = re.compile(r"^ALTER\s+COLUMN\s+(\w+)\s+(DROP\s+DEFAULT|SET\s+NOT\s+NULL|SET\s+DEFAULT\s+(.+))$",
                               re.IGNORECASE | re.DOTALL)


def _column_already_so(conn, sql: str) -> bool:
    """True when `sql` only drops a default already gone, or sets one or a NOT NULL already
    there. Sent at every start all the same, it asked for the whole table: on 27 December 2026
    a read held `scenario_settings` for five seconds, and the deploy was rolled back over a
    statement that had nothing left to change."""
    m = _ALTER_TABLE_RE.match(sql)
    c = _ALTER_DEFAULT_RE.match(m.group(2)) if m else None
    if not c:
        return False
    row = conn.execute(text(
        "SELECT column_default, is_nullable FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = :t AND column_name = :c"),
        {"t": m.group(1).lower(), "c": c.group(1).lower()}).first()
    if row is None:
        return False
    what = " ".join(c.group(2).upper().split())
    if what == "DROP DEFAULT":
        return row[0] is None
    if what == "SET NOT NULL":
        return row[1] == "NO"
    return row[0] is not None and row[0].lower() == c.group(3).strip().lower()


def _is_lock_timeout(e: Exception) -> bool:
    """Whether `e` is Postgres's `lock_not_available` (SQLSTATE 55P03)."""
    orig = getattr(e, "orig", e)
    return getattr(orig, "sqlstate", None) == "55P03" or getattr(orig, "pgcode", None) == "55P03"


def _exec_ddl_isolated(statements, label: str, record: bool = True) -> list[str]:
    """Exécute des instructions DDL CHACUNE DANS SA PROPRE TRANSACTION.

    Pourquoi : Postgres avorte la transaction ENTIÈRE à la première erreur. Regroupées
    dans un seul `with engine.begin()`, une instruction qui échoue (p. ex. un ALTER sur
    une table absente) annulait les CREATE TABLE réussis qui la précédaient dans le même
    bloc - la base ressortait SANS les tables que la fonction venait de créer, et le seul
    indice était un avertissement dans les logs. C'est exactement ce qui rendait toute
    base NEUVE inutilisable (voir tests/test_fresh_db_bootstrap.py).

    Renvoie la liste des instructions ayant échoué (vide = tout est passé).

    `record=False` : l'échec est journalisé et renvoyé, mais PAS inscrit dans
    _SCHEMA_DDL_FAILURES - donc sans effet sur `schema.ok`, qui est BLOQUANT au
    déploiement (scripts/check_health.py). À réserver aux objets dont l'absence
    dégrade (recherche plus lente) sans rien casser.

    Chaque instruction attend son verrou au plus STARTUP_DDL_LOCK_TIMEOUT, et un `ALTER TABLE`
    qui n'ajoute que des colonnes déjà présentes n'est pas envoyé (`_columns_already_there`) :
    un redémarrage pendant le pg_dump nocturne ne bloque plus l'API."""
    failed: list[str] = []
    for _sql in statements:
        try:
            with engine.begin() as _c:
                if _columns_already_there(_c, _sql) or _column_already_so(_c, _sql):
                    continue
                _c.execute(text(f"SET LOCAL lock_timeout = '{STARTUP_DDL_LOCK_TIMEOUT}'"))
                _c.execute(text(_sql))
        except Exception as _e:                     # noqa: BLE001 - best-effort par design
            _first = _sql.strip().split("\n")[0][:120]
            failed.append(_first)
            if record:
                _SCHEMA_DDL_FAILURES.append(f"{label}: {_first}")
            if _is_lock_timeout(_e):
                logger.warning(f"{label}: verrou non obtenu en {STARTUP_DDL_LOCK_TIMEOUT} (une longue "
                               f"lecture, le pg_dump nocturne ?), réessayée au prochain démarrage : {_first}")
            else:
                logger.warning(f"{label}: DDL ignorée ({_e.__class__.__name__}): {_first}")
    return failed


def _ensure_llm_usage_table() -> None:
    """Table de COMPTABILITÉ des appels OpenAI (cf. llm_usage.py).

    Créée AVANT le worker d'arrière-plan (lancé à l'import, plus bas) : sans elle, les
    premiers cycles d'embedding/PICO dépenseraient sans laisser de trace. `configure()`
    donne au module l'engine ; sans cet appel il n'enregistre rien (et ne casse rien)."""
    _llm_usage.configure(engine)
    _exec_ddl_isolated(_llm_usage.DDL, "_ensure_llm_usage_table")


try:
    _ensure_llm_usage_table()
except Exception as _e:                               # jamais bloquant : c'est de la mesure
    logger.warning(f"_ensure_llm_usage_table: {_e}")


def _ensure_runtime_setting_tables() -> None:
    """Les réglages que le panneau d'administration change à chaud (runtime_settings.py) : la
    table des surcharges et le journal de leurs changements. `configure()` donne l'engine au
    module ; sans les tables, chaque réglage garde la valeur du fichier du serveur."""
    _runtime_settings.configure(engine)
    _exec_ddl_isolated(_runtime_settings.DDL, "_ensure_runtime_setting_tables")


try:
    _ensure_runtime_setting_tables()
except Exception as _e:                               # jamais bloquant : le fichier s'applique
    logger.warning(f"_ensure_runtime_setting_tables: {_e}")


def _ensure_document_search() -> None:
    """Table `document_search` + fonction + triggers de la recherche PLEIN TEXTE
    (cf. lexical_search.py) : un tsvector par document, tenu à jour par triggers, qui
    remplace les LIKE '%terme%' du match booléen (55 à 240 s par requête en prod).

    `record=False` : si ces objets ne peuvent pas être créés (droits sur les tables,
    par ex.), la recherche booléenne reste sur le chemin LIKE - plus lente, pas
    cassée. Ce n'est donc pas une dégradation du schéma au sens de `schema.ok`
    (bloquant au déploiement) ; l'état est exposé dans /health → lexical_search."""
    _lex.configure(engine)
    _lex.DDL_FAILURES[:] = _exec_ddl_isolated(_lex.DDL, "_ensure_document_search", record=False)


try:
    _ensure_document_search()
except Exception as _e:
    logger.warning(f"_ensure_document_search: {_e}")


def _ensure_param_terms() -> None:
    """The side table of the per-article "reports a parameter" flag, its function and its
    two triggers on `literature_document` (api/param_terms.py). Recorded in `schema.ok`: the
    threshold curve and the parameter candidate scan join the table."""
    _exec_ddl_isolated(param_terms_ddl(), "_ensure_param_terms")


try:
    _ensure_param_terms()
except Exception as _e:
    logger.warning(f"_ensure_param_terms: {_e}")


#: L'index unique qui ferme la course entre fetchers parallèles sur le titre normalisé,
#: avec la règle de dédup de _ingest_doc_direct : même titre (≥ 20 caractères normalisés)
#: ET même DOI normalisé, un DOI absent valant ''. Il portait sur (project_context,
#: title_norm) seul : deux notices de même titre générique et de DOI différents ne
#: pouvaient pas coexister, la seconde était refusée et repliée sur la première. La clé
#: nouvelle est strictement plus lâche que l'ancienne : construite sur une table que
#: l'ancienne tenait sans doublon, elle ne peut pas en trouver.
TITLE_DOI_INDEX = "uq_litdoc_title_norm_doi"
_OLD_TITLE_INDEX = "uq_litdoc_title_norm"
_TITLE_DOI_INDEX_SQL = (
    f"CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS {TITLE_DOI_INDEX} "
    "ON literature_document (project_context, title_norm, lower(btrim(COALESCE(doi, '')))) "
    "WHERE title_norm IS NOT NULL AND length(title_norm) >= 20 "
    "AND (is_duplicate IS NULL OR is_duplicate = FALSE)")


#: Les colonnes d'un lien de scénario qui portent une décision de relecture : recopiées sur le
#: lien de la notice gardée quand seul celui du doublon en avait une.
_DECISION_COLUMNS = ("screening_status", "screening_reason", "screening_notes", "screened_at",
                     "reviewer_1_status", "reviewer_1_reason", "reviewer_2_status",
                     "reviewer_2_reason", "kappa_resolved", "kappa_final_status",
                     # Qui a décidé suit la décision (WP-39).
                     "screened_by", "reviewer_1_by", "reviewer_2_by",
                     # With their date, their corrections and the first pair of votes, which the
                     # kappa reads.
                     "reviewer_1_decided_at", "reviewer_2_decided_at", "reviewer_1_changes",
                     "reviewer_2_changes", "reviewer_1_first_status", "reviewer_2_first_status",
                     # The rule that excluded it, if a rule did: PRISMA counts it apart.
                     "screening_batch_id")

#: Le journal de chaque fusion : la notice marquée et celle qu'elle rejoint, puis chaque lien
#: déplacé et chaque décision recopiée. Assez pour tout défaire, dans l'ordre inverse.
_MERGE_LOG_DDL = (
    """CREATE TABLE IF NOT EXISTS document_merge_log (
        merged_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
        rule         TEXT   NOT NULL,
        duplicate_id BIGINT NOT NULL,
        canonical_id BIGINT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS document_merge_link_log (
        merged_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
        rule         TEXT   NOT NULL,
        action       TEXT   NOT NULL,
        scenario_id  TEXT   NOT NULL,
        duplicate_id BIGINT NOT NULL,
        canonical_id BIGINT NOT NULL
    )""",
)


def _columns(conn, table: str) -> set[str]:
    return {r[0] for r in conn.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = :t"), {"t": table})}


def _keep_order(doc_cols: set[str]) -> str:
    """L'ordre dans lequel un groupe de notices d'un même travail choisit celle qu'il garde :
    la plus complète, c'est-à-dire un résumé, puis un texte intégral, puis la plus ancienne.
    Le même pour toutes les fusions (`merge_title_doi_duplicates`,
    `merge_external_source_duplicates`). Pur."""
    return ("(NULLIF(btrim(COALESCE(abstract, '')), '') IS NOT NULL) DESC, "
            + ("COALESCE(has_fulltext_chunk, FALSE) DESC, " if "has_fulltext_chunk" in doc_cols else "")
            + "id")


def _recount_touched_scenarios(touched: list[str], label: str) -> None:
    """Après une fusion, hors de sa transaction et sans jamais lever : le nombre d'articles
    stocké de chaque scénario touché est recompté sans les doublons, et son corpus daté comme
    ayant bougé (`mark_corpus_moved`)."""
    from .scenario_store import mark_corpus_moved   # lu à l'appel : les tests le remplacent
    for sid in touched:
        # Deux transactions : un scénario sans ligne de réglages ne perd pas son compte.
        for step in ("article_count", "corpus_moved"):
            try:
                with engine.begin() as conn:
                    if step == "article_count":
                        conn.execute(text("""
                            UPDATE user_scenarios SET article_count = (
                                SELECT COUNT(DISTINCT a.document_id) FROM article_scenarios a
                                JOIN literature_document d ON d.id = a.document_id
                                WHERE a.scenario_id = :sid
                                  AND (d.is_duplicate IS NULL OR d.is_duplicate = FALSE))
                            WHERE id = :sid"""), {"sid": sid})
                    else:
                        mark_corpus_moved(conn, sid)
            except Exception as e:                           # noqa: BLE001 - jamais bloquant
                logger.warning(f"{label}, scénario {sid}, {step} : {e}")


def merge_title_doi_duplicates() -> dict:
    """Les notices qui empêchent l'index unique (titre normalisé, DOI normalisé) de naître,
    rendues à la règle de l'ingestion, en UNE transaction.

    L'index n'a jamais existé en production : ni uq_litdoc_title_norm (la migration
    d1e5f7a2b4c6 l'a sauté sur des collisions), ni uq_litdoc_title_norm_doi (sa construction
    échouait à chaque démarrage, 31 octobre 2026 : 1 263 groupes, 2 542 notices). Rien ne
    fermait donc la course entre recherches parallèles, et des doublons selon la règle même
    de `_ingest_doc_direct` (même titre de 20 caractères ou plus, même DOI, un DOI absent
    valant '') entraient encore. Les notices d'un même groupe sont un même travail : la
    seconde arrivée aurait été repliée sur la première.

    Dans chaque groupe, la notice gardée est la plus complète (un résumé, puis un texte
    intégral, puis la plus ancienne). Les autres sont MARQUÉES doublons (`is_duplicate`,
    `canonical_id`), jamais effacées : le contrat que suivent déjà les lectures et la
    maintenance du corpus (api/search.py, `_DUP_FLAG_UPDATE_SQL`). Un scénario ne perd
    rien : le lien d'un doublon vers un scénario où la notice gardée n'est pas est déplacé
    sur elle (le lien jugé d'abord, puis le mieux noté), et la décision de relecture d'un
    doublon est recopiée sur le lien de la notice gardée qui n'en avait pas. Tout est
    inscrit dans `document_merge_log` et `document_merge_link_log`.

    Ensuite, hors transaction et sans jamais lever : le nombre d'articles stocké des
    scénarios touchés est recompté, et leur corpus daté comme ayant bougé
    (`mark_corpus_moved`). Renvoie les comptes."""
    rule = "title_doi"
    out = {"marked": 0, "kept": 0, "links_moved": 0, "decisions_copied": 0, "scenarios": 0}
    touched: list[str] = []
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL lock_timeout = '30s'"))
        doc_cols, link_cols = _columns(conn, "literature_document"), _columns(conn, "article_scenarios")
        keep_order = _keep_order(doc_cols)
        conn.execute(text(f"""
            CREATE TEMP TABLE _tdc_dups ON COMMIT DROP AS
            SELECT id, keep_id FROM (
                SELECT id, FIRST_VALUE(id) OVER w AS keep_id, ROW_NUMBER() OVER w AS rn
                FROM literature_document
                WHERE project_context IS NOT NULL AND title_norm IS NOT NULL
                  AND length(title_norm) >= 20 AND (is_duplicate IS NULL OR is_duplicate = FALSE)
                WINDOW w AS (PARTITION BY project_context, title_norm,
                                          lower(btrim(COALESCE(doi, ''))) ORDER BY {keep_order})
            ) r WHERE rn > 1"""))
        out["marked"] = int(conn.execute(text("SELECT count(*) FROM _tdc_dups")).scalar() or 0)
        if not out["marked"]:
            return out
        out["kept"] = int(conn.execute(text("SELECT count(DISTINCT keep_id) FROM _tdc_dups")).scalar() or 0)
        for ddl in _MERGE_LOG_DDL:
            conn.execute(text(ddl))
        touched = [r[0] for r in conn.execute(text(
            "SELECT DISTINCT scenario_id FROM article_scenarios "
            "WHERE document_id IN (SELECT id FROM _tdc_dups)"))]

        # Les liens à déplacer : un par (scénario, notice gardée), le jugé d'abord.
        link_order = ", ".join(
            [c for c, ok in (("(a.screening_status IS NOT NULL) DESC", "screening_status" in link_cols),
                             ("a.similarity_score DESC NULLS LAST", "similarity_score" in link_cols)) if ok]
            + ["a.document_id"])
        conn.execute(text(f"""
            CREATE TEMP TABLE _tdc_move ON COMMIT DROP AS
            SELECT DISTINCT ON (a.scenario_id, x.keep_id)
                   a.scenario_id, a.document_id AS duplicate_id, x.keep_id AS canonical_id
            FROM article_scenarios a JOIN _tdc_dups x ON x.id = a.document_id
            WHERE NOT EXISTS (SELECT 1 FROM article_scenarios b
                              WHERE b.scenario_id = a.scenario_id AND b.document_id = x.keep_id)
            ORDER BY a.scenario_id, x.keep_id, {link_order}"""))
        out["links_moved"] = conn.execute(text("""
            UPDATE article_scenarios a SET document_id = m.canonical_id FROM _tdc_move m
            WHERE a.scenario_id = m.scenario_id AND a.document_id = m.duplicate_id""")).rowcount
        conn.execute(text(
            "INSERT INTO document_merge_link_log (rule, action, scenario_id, duplicate_id, canonical_id) "
            "SELECT :rule, 'moved', scenario_id, duplicate_id, canonical_id FROM _tdc_move"), {"rule": rule})

        # Les décisions : celle d'un doublon, sur le lien gardé qui n'en avait pas.
        decisions = [c for c in _DECISION_COLUMNS if c in link_cols]
        if "screening_status" in decisions:
            newest = "a.screened_at DESC NULLS LAST, " if "screened_at" in link_cols else ""
            conn.execute(text(f"""
                CREATE TEMP TABLE _tdc_copy ON COMMIT DROP AS
                SELECT DISTINCT ON (a.scenario_id, x.keep_id)
                       a.scenario_id, a.document_id AS duplicate_id, x.keep_id AS canonical_id
                FROM article_scenarios a JOIN _tdc_dups x ON x.id = a.document_id
                JOIN article_scenarios b ON b.scenario_id = a.scenario_id AND b.document_id = x.keep_id
                WHERE a.screening_status IS NOT NULL AND b.screening_status IS NULL
                ORDER BY a.scenario_id, x.keep_id, {newest}a.document_id"""))
            out["decisions_copied"] = conn.execute(text(f"""
                UPDATE article_scenarios b SET {", ".join(f"{c} = a.{c}" for c in decisions)}
                FROM _tdc_copy c JOIN article_scenarios a
                  ON a.scenario_id = c.scenario_id AND a.document_id = c.duplicate_id
                WHERE b.scenario_id = c.scenario_id AND b.document_id = c.canonical_id""")).rowcount
            conn.execute(text(
                "INSERT INTO document_merge_link_log (rule, action, scenario_id, duplicate_id, canonical_id) "
                "SELECT :rule, 'decision_copied', scenario_id, duplicate_id, canonical_id FROM _tdc_copy"),
                {"rule": rule})

        conn.execute(text(
            "INSERT INTO document_merge_log (rule, duplicate_id, canonical_id) "
            "SELECT :rule, id, keep_id FROM _tdc_dups"), {"rule": rule})
        canonical = ", canonical_id = x.keep_id" if "canonical_id" in doc_cols else ""
        conn.execute(text(f"UPDATE literature_document d SET is_duplicate = TRUE{canonical} "
                          "FROM _tdc_dups x WHERE d.id = x.id"))
    out["scenarios"] = len(touched)
    logger.warning(
        f"{TITLE_DOI_INDEX} : {out['marked']} notices marquées doublons de {out['kept']} autres "
        f"(même titre, même DOI), {out['links_moved']} liens de scénario déplacés, "
        f"{out['decisions_copied']} décisions recopiées, {out['scenarios']} scénarios touchés ; "
        "journal : document_merge_log, document_merge_link_log")
    _recount_touched_scenarios(touched, "merge_title_doi_duplicates")
    return out


def _ensure_title_doi_unique_index() -> str:
    """Bâtit uq_litdoc_title_norm_doi au démarrage, puis retire uq_litdoc_title_norm.

    Sur la table de production (2 millions de lignes), sans bloquer les écritures : le nouvel
    index est bâti CONCURRENTLY, donc hors de toute transaction (AUTOCOMMIT), AVANT que
    l'ancien soit retiré, et l'ancien n'est retiré que si le nouveau est VALIDE. Tant que
    l'index manque, les notices qui l'empêcheraient de naître sont d'abord rendues à la règle
    de l'ingestion (`merge_title_doi_duplicates`) ; une notice arrivée entre cette fusion et
    la construction la fait échouer, et une seconde fusion suivie d'un second essai la
    rattrape. Un échec laisse un index invalide, retiré aussitôt, et la relance suivante
    réessaie. Index déjà valide : une lecture du catalogue, rien d'autre. Renvoie « ok »,
    « invalid » ou « failed »."""
    def _state(conn):
        return conn.execute(text("SELECT i.indisvalid FROM pg_index i "
                                 "WHERE i.indexrelid = to_regclass(:n)"),
                            {"n": TITLE_DOI_INDEX}).scalar()
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            if _state(conn) is not True:
                for attempt in (1, 2):
                    if _state(conn) is False:             # reste d'une construction interrompue
                        conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {TITLE_DOI_INDEX}"))
                    merge_title_doi_duplicates()
                    try:
                        conn.execute(text(_TITLE_DOI_INDEX_SQL))
                        break
                    except Exception as e:                   # noqa: BLE001
                        conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {TITLE_DOI_INDEX}"))
                        if attempt == 2:
                            old = conn.execute(text("SELECT to_regclass(:n) IS NOT NULL"),
                                               {"n": _OLD_TITLE_INDEX}).scalar()
                            logger.warning(
                                f"{TITLE_DOI_INDEX} : construction impossible ({e}) ; "
                                + (f"{_OLD_TITLE_INDEX} reste en place" if old
                                   else "aucun index unique sur le titre en attendant"))
                            return "failed"
                if not _state(conn):
                    conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {TITLE_DOI_INDEX}"))
                    return "invalid"
            conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {_OLD_TITLE_INDEX}"))
        return "ok"
    except Exception as e:                               # noqa: BLE001
        logger.warning(f"_ensure_title_doi_unique_index : {e}")
        return "failed"


#: L'index unique qui ferme la course entre recherches parallèles sur l'identifiant externe :
#: une notice par (projet, identifiant externe, source). Il succède à uq_litdoc_external_source,
#: (external_id, source) sur toute la table, qui n'a jamais existé en production : le
#: 31 octobre 2026, 705 groupes de lignes partageaient sa clé, dont 57 entre notices non
#: marquées doublons, et sa construction échouait à chaque démarrage. Deux différences :
#:  - les doublons MARQUÉS en sont exclus, comme de uq_litdoc_title_norm_doi : une notice
#:    marquée garde son identifiant (on ne l'efface jamais), elle partage donc la clé de
#:    celle qu'elle rejoint, et c'était le cas de 648 des 705 groupes ;
#:  - le projet en tête, comme la règle de l'ingestion (`_ingest_doc_direct` cherche par
#:    `project_context = :ctx AND external_id = :eid`) et toute la dédup (« un literev et un
#:    gesica ne sont PAS des doublons ») : sans lui, l'ingestion d'une notice 'literev' déjà
#:    tenue en 'eva' était refusée par l'index, et sa reprise, qui cherche dans son projet,
#:    ne retrouvait rien.
#: Aucun INSERT ne le nomme : l'ingestion écrit `ON CONFLICT DO NOTHING` sans cible, qui
#: couvre tout index unique, partiel compris, et `POST /documents` de même.
EXTERNAL_SOURCE_INDEX = "uq_litdoc_ctx_external_source"
_OLD_EXTERNAL_SOURCE_INDEX = "uq_litdoc_external_source"
_EXTERNAL_SOURCE_INDEX_SQL = (
    f"CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS {EXTERNAL_SOURCE_INDEX} "
    "ON literature_document (project_context, external_id, source) "
    "WHERE external_id IS NOT NULL AND external_id <> '' "
    "AND (is_duplicate IS NULL OR is_duplicate = FALSE)")

#: Les bornes de la fusion qui précède sa construction. Elle passe dans le fil des index, après
#: que l'API sert, mais elle verrouille des lignes que les recherches écrivent : par lots de
#: groupes, chacun dans sa transaction, dont aucune attente de verrou ne dépasse
#: `_MERGE_LOCK_TIMEOUT` et aucune instruction `_MERGE_STATEMENT_TIMEOUT` ; plus aucun lot ne
#: commence après `EXTERNAL_SOURCE_MERGE_BUDGET_S` secondes, le démarrage suivant reprend.
EXTERNAL_SOURCE_MERGE_BATCH = 100
EXTERNAL_SOURCE_MERGE_BUDGET_S = 600.0
_MERGE_LOCK_TIMEOUT = "5s"
_MERGE_STATEMENT_TIMEOUT = "120s"
#: La lecture des groupes et le rattachement des doublons plus anciens parcourent la table des
#: notices (aucun index ne sert ni l'une ni l'autre) : en lecture, et une seule fois chacune.
_MERGE_SCAN_TIMEOUT = "900s"

#: Ce qu'une notice gardée prend d'un doublon quand elle ne l'a pas : (colonne, colonnes qui
#: l'accompagnent). Jamais une valeur remplacée, seulement un vide comblé, la règle de
#: `_ingest_doc_direct` qui retrouve une notice. Les faits payés par article y sont (PICO,
#: concepts, extraction, paramètres) : sans eux, la notice gardée serait relue et repayée.
#: Ni le résumé (la notice gardée en a un dès qu'un membre du groupe en a un, c'est le
#: premier critère de `_keep_order`), ni le DOI (déplacé à part, son index unique interdit de
#: le copier), ni le texte intégral (ses morceaux sont déplacés à part).
_CARRIED_COLUMNS = (
    ("year", ()), ("authors", ()), ("journal", ()), ("pmid", ()), ("url", ()),
    ("keywords", ()), ("language", ()), ("study_design", ()), ("publication_type", ()),
    ("country", ()), ("sample_size", ()), ("oa_url", ("oa_url_found_at",)),
    ("pico_json", ("pico_extracted_at",)), ("concepts_json", ()),
    ("extraction_json", ("extraction_at",)), ("epi_params_json", ("epi_params_at",)),
)

#: Les tables d'un lien (scénario, notice) autres que `article_scenarios` : un ajout à la main,
#: un article servi comme échantillon d'audit, une suggestion du modèle. Chacune a pour clé
#: (scenario_id, document_id) ; le geste du doublon passe sur la notice gardée quand elle n'en a
#: pas dans ce scénario. (table, action inscrite au journal des liens)
_SCENARIO_ROW_TABLES = (("scenario_additions", "addition_moved"),
                        ("double_blind_audit", "audit_moved"),
                        ("double_blind_suggested", "suggested_moved"),
                        ("fulltext_screening", "fulltext_moved"))

#: Le journal de ce qui n'est pas un lien de scénario : une colonne recopiée ('field', son nom),
#: un morceau de texte intégral déplacé ('document_chunk', son id), une relecture d'extraction
#: déplacée ('extraction_review', son id), un doublon plus ancien rattaché à la notice gardée
#: ('canonical_id', son id). Avec `document_merge_log` et `document_merge_link_log`, assez pour
#: tout défaire (docs/ops-runbook.md, section 26).
_MERGE_REF_LOG_DDL = """CREATE TABLE IF NOT EXISTS document_merge_ref_log (
        merged_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
        rule         TEXT   NOT NULL,
        ref          TEXT   NOT NULL,
        ref_id       TEXT   NOT NULL,
        duplicate_id BIGINT NOT NULL,
        canonical_id BIGINT NOT NULL
    )"""


def _lock_key(name: str) -> int:
    import zlib
    return zlib.crc32(name.encode())


def _empty_sql(expr: str) -> str:
    """« `expr` n'a pas de valeur » : NULL, ou un texte blanc. Pur."""
    return f"NULLIF(btrim(CAST({expr} AS text)), '') IS NULL"


def _external_source_groups() -> list[tuple[str, str, str]]:
    """Les clés (projet, identifiant externe, source) que portent deux notices non marquées
    ou plus : exactement ce que l'index refuserait. Une lecture de la table."""
    with engine.begin() as conn:
        conn.execute(text(f"SET LOCAL statement_timeout = '{_MERGE_SCAN_TIMEOUT}'"))
        return [(r[0], r[1], r[2]) for r in conn.execute(text("""
            SELECT project_context, external_id, source FROM literature_document
            WHERE project_context IS NOT NULL AND source IS NOT NULL
              AND external_id IS NOT NULL AND external_id <> ''
              AND (is_duplicate IS NULL OR is_duplicate = FALSE)
            GROUP BY project_context, external_id, source
            HAVING count(*) > 1
            ORDER BY project_context, external_id, source"""))]


def _log_links(conn, rule: str, action: str, rows) -> None:
    if rows:
        conn.execute(text(
            "INSERT INTO document_merge_link_log (rule, action, scenario_id, duplicate_id, canonical_id) "
            "SELECT :rule, :action, s, d, k FROM unnest(CAST(:s AS text[]), CAST(:d AS bigint[]), "
            "CAST(:k AS bigint[])) AS u(s, d, k)"),
            {"rule": rule, "action": action, "s": [r[0] for r in rows],
             "d": [r[1] for r in rows], "k": [r[2] for r in rows]})


def _log_refs(conn, rule: str, ref: str, rows) -> None:
    """`rows` : (ref_id, duplicate_id, canonical_id)."""
    if rows:
        conn.execute(text(
            "INSERT INTO document_merge_ref_log (rule, ref, ref_id, duplicate_id, canonical_id) "
            "SELECT :rule, :ref, r, d, k FROM unnest(CAST(:r AS text[]), CAST(:d AS bigint[]), "
            "CAST(:k AS bigint[])) AS u(r, d, k)"),
            {"rule": rule, "ref": ref, "r": [str(x[0]) for x in rows],
             "d": [x[1] for x in rows], "k": [x[2] for x in rows]})


def _merge_external_source_batch(conn, keys, rule: str, doc_cols: set[str],
                                 link_cols: set[str], out: dict) -> tuple[list[str], dict[int, int]]:
    """Un lot de groupes, dans la transaction de l'appelant. Renvoie les scénarios touchés et
    {doublon marqué: notice gardée}.

    Chaque instruction qui lit une grande table la lit par un index : la notice par son
    identifiant externe ou sa clé primaire, les liens par `document_id`, les morceaux par
    (document_id, chunk_type), les relectures par `document_id`. Les identifiants voyagent en
    tableaux (`= ANY(...)`, `unnest(...)`), jamais par une table temporaire sans statistiques
    que le planificateur pourrait parcourir en hachage contre la table entière."""
    ctxs, eids, srcs = [k[0] for k in keys], [k[1] for k in keys], [k[2] for k in keys]
    key_params = {"ctx": ctxs, "eid": eids, "src": srcs}
    key_join = ("JOIN unnest(CAST(:ctx AS text[]), CAST(:eid AS text[]), CAST(:src AS text[])) "
                "AS k(ctx, eid, src) ON d.project_context = k.ctx AND d.external_id = k.eid "
                "AND d.source = k.src "
                "WHERE d.external_id = ANY(CAST(:eid AS text[])) "
                "AND (d.is_duplicate IS NULL OR d.is_duplicate = FALSE)")
    # Les notices du lot, verrouillées dans l'ordre des id, AVANT d'être lues : une ingestion
    # qui comble un champ ou une étape qui range un texte attend la fin du lot (ou l'inverse,
    # le lot attend au plus `_MERGE_LOCK_TIMEOUT`).
    conn.execute(text(f"SELECT d.id FROM literature_document d {key_join} ORDER BY d.id "
                      "FOR NO KEY UPDATE OF d"), key_params)
    carried = [(c, comp) for c, comp in _CARRIED_COLUMNS
               if c in doc_cols and all(x in doc_cols for x in comp)]
    has_ft = "COALESCE(d.has_fulltext_chunk, FALSE)" if "has_fulltext_chunk" in doc_cols else "FALSE"
    doi = ("NULLIF(btrim(d.doi), '') AS doi, d.doi AS doi_raw" if "doi" in doc_cols
           else "CAST(NULL AS text) AS doi, CAST(NULL AS text) AS doi_raw")
    flags = "".join(f", NOT ({_empty_sql('d.' + c)}) AS has_{c}" for c, _ in carried)
    members = conn.execute(text(f"""
        SELECT d.id, FIRST_VALUE(d.id) OVER w AS keep_id, ROW_NUMBER() OVER w AS rn,
               {has_ft} AS has_ft, {doi}{flags}
        FROM literature_document d {key_join}
        WINDOW w AS (PARTITION BY d.project_context, d.external_id, d.source ORDER BY {_keep_order(doc_cols)})
        ORDER BY keep_id, rn"""), key_params).mappings().all()
    groups: dict[int, list] = {}
    for m in members:
        groups.setdefault(int(m["keep_id"]), []).append(m)
    groups = {k: g for k, g in groups.items() if len(g) > 1}
    if not groups:
        return [], {}
    dup_of ={int(m["id"]): k for k, g in groups.items() for m in g[1:]}
    dups, keeps = list(dup_of), [dup_of[d] for d in dup_of]
    pair = {"dups": dups, "keeps": keeps}
    m_cte = ("m AS (SELECT * FROM unnest(CAST(:dups AS bigint[]), CAST(:keeps AS bigint[])) "
             "AS m(dup_id, keep_id))")
    out["groups"] += len(groups)
    out["kept"] += len(groups)
    out["marked"] += len(dups)

    # Sans DISTINCT : il invite le planificateur à parcourir la clé primaire (scenario_id en
    # tête) pour trier, au lieu de lire l'index sur document_id.
    touched = sorted({r[0] for r in conn.execute(text(
        "SELECT scenario_id FROM article_scenarios WHERE document_id = ANY(CAST(:dups AS bigint[]))"),
        pair)})

    # 1. Les liens de scénario, comme `merge_title_doi_duplicates` : celui d'un doublon vers un
    #    scénario où la notice gardée n'est pas passe sur elle (le jugé d'abord, puis le mieux
    #    noté), et la décision d'un doublon est recopiée sur le lien gardé qui n'en avait pas.
    link_order = ", ".join(
        [c for c, ok in (("(a.screening_status IS NOT NULL) DESC", "screening_status" in link_cols),
                         ("a.similarity_score DESC NULLS LAST", "similarity_score" in link_cols)) if ok]
        + ["a.document_id"])
    moves = [tuple(r) for r in conn.execute(text(f"""
        WITH {m_cte}
        SELECT DISTINCT ON (a.scenario_id, m.keep_id) a.scenario_id, a.document_id, m.keep_id
        FROM article_scenarios a JOIN m ON m.dup_id = a.document_id
        WHERE a.document_id = ANY(CAST(:dups AS bigint[]))
          AND NOT EXISTS (SELECT 1 FROM article_scenarios b
                          WHERE b.scenario_id = a.scenario_id AND b.document_id = m.keep_id)
        ORDER BY a.scenario_id, m.keep_id, {link_order}"""), pair)]
    if moves:
        # Une instruction par lien, par sa clé primaire : aucun plan ne peut lire plus.
        conn.execute(text("UPDATE article_scenarios SET document_id = :k "
                          "WHERE scenario_id = :s AND document_id = :d"),
                     [{"s": s, "d": d, "k": k} for s, d, k in moves])
        out["links_moved"] += len(moves)
        _log_links(conn, rule, "moved", moves)
    decisions = [c for c in _DECISION_COLUMNS if c in link_cols]
    from .scenario_store import decision_origin
    decision_origin(conn, "merge")
    if "screening_status" in decisions:
        newest = "a.screened_at DESC NULLS LAST, " if "screened_at" in link_cols else ""
        copies = [tuple(r) for r in conn.execute(text(f"""
            WITH {m_cte}
            SELECT DISTINCT ON (a.scenario_id, m.keep_id) a.scenario_id, a.document_id, m.keep_id
            FROM article_scenarios a JOIN m ON m.dup_id = a.document_id
            JOIN article_scenarios b ON b.scenario_id = a.scenario_id AND b.document_id = m.keep_id
            WHERE a.document_id = ANY(CAST(:dups AS bigint[]))
              AND a.screening_status IS NOT NULL AND b.screening_status IS NULL
            ORDER BY a.scenario_id, m.keep_id, {newest}a.document_id"""), pair)]
        if copies:
            conn.execute(text(f"""
                UPDATE article_scenarios b SET {", ".join(f"{c} = a.{c}" for c in decisions)}
                FROM article_scenarios a
                WHERE b.scenario_id = :s AND b.document_id = :k
                  AND a.scenario_id = :s AND a.document_id = :d"""),
                [{"s": s, "d": d, "k": k} for s, d, k in copies])
            out["decisions_copied"] += len(copies)
            _log_links(conn, rule, "decision_copied", copies)
    else:
        copies = []
    # Their history follows (api/decision_log.py): the record kept shows how it was decided.
    if (moves or copies) and conn.execute(text("SELECT to_regclass('screening_event') IS NOT NULL")).scalar():
        conn.execute(text("UPDATE screening_event SET document_id = :k WHERE scenario_id = :s AND document_id = :d"),
                     [{"s": s, "d": d, "k": k} for s, d, k in moves + copies])

    # 2. Les autres gestes d'un scénario sur une notice : l'ajout à la main, l'échantillon
    #    d'audit, la suggestion. Celui d'un doublon passe sur la notice gardée qui n'en a pas.
    for table, action in _SCENARIO_ROW_TABLES:
        if not conn.execute(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": table}).scalar():
            continue
        rows = [tuple(r) for r in conn.execute(text(f"""
            WITH {m_cte}
            SELECT DISTINCT ON (t.scenario_id, m.keep_id) t.scenario_id, t.document_id, m.keep_id
            FROM {table} t JOIN m ON m.dup_id = t.document_id
            WHERE t.document_id = ANY(CAST(:dups AS bigint[]))
              AND NOT EXISTS (SELECT 1 FROM {table} b
                              WHERE b.scenario_id = t.scenario_id AND b.document_id = m.keep_id)
            ORDER BY t.scenario_id, m.keep_id, t.document_id"""), pair)]
        if rows:
            conn.execute(text(f"UPDATE {table} SET document_id = :k "
                              "WHERE scenario_id = :s AND document_id = :d"),
                         [{"s": s, "d": d, "k": k} for s, d, k in rows])
            out["rows_moved"] += len(rows)
            _log_links(conn, rule, action, rows)

    # 3. Les relectures d'une extraction (scénario, document, observation, relecteur) : celle
    #    d'un doublon passe sur la notice gardée qui n'a pas la même DANS LE MÊME SCÉNARIO (la
    #    relecture appartient au scénario où elle a été faite). La clé d'une observation tient
    #    à son contenu, la même observation lue dans le même article garde la même clé.
    if conn.execute(text("SELECT to_regclass('extraction_review') IS NOT NULL")).scalar():
        rows = [tuple(r) for r in conn.execute(text(f"""
            WITH {m_cte}
            SELECT DISTINCT ON (r.scenario_id, m.keep_id, r.obs_key, r.reviewer)
                   r.id, r.document_id, m.keep_id
            FROM extraction_review r JOIN m ON m.dup_id = r.document_id
            WHERE r.document_id = ANY(CAST(:dups AS bigint[]))
              AND NOT EXISTS (SELECT 1 FROM extraction_review b WHERE b.document_id = m.keep_id
                              AND b.scenario_id IS NOT DISTINCT FROM r.scenario_id
                              AND b.obs_key = r.obs_key AND b.reviewer = r.reviewer)
            ORDER BY r.scenario_id, m.keep_id, r.obs_key, r.reviewer, r.updated_at DESC, r.id"""), pair)]
        if rows:
            conn.execute(text("UPDATE extraction_review SET document_id = :k WHERE id = :i"),
                         [{"i": i, "k": k} for i, _, k in rows])
            out["rows_moved"] += len(rows)
            _log_refs(conn, rule, "extraction_review", rows)

    # 4. Les doublons marqués, jamais effacés : le contrat que suivent déjà les lectures.
    conn.execute(text(
        "INSERT INTO document_merge_log (rule, duplicate_id, canonical_id) "
        "SELECT :rule, d, k FROM unnest(CAST(:dups AS bigint[]), CAST(:keeps AS bigint[])) AS u(d, k)"),
        {"rule": rule, **pair})
    canonical = ", canonical_id = :k" if "canonical_id" in doc_cols else ""
    conn.execute(text(f"UPDATE literature_document SET is_duplicate = TRUE{canonical} WHERE id = :d"),
                 [{"d": d, "k": k} for d, k in dup_of.items()])

    # 5. Ce que la notice gardée n'a pas : chaque colonne vide prend la valeur du premier
    #    doublon qui en a une, dans l'ordre de `_keep_order`, avec ses colonnes compagnes.
    gifts: dict[tuple[int, int], list] = {}
    for keep, g in groups.items():
        for c, comp in carried:
            if g[0][f"has_{c}"]:
                continue
            donor = next((m for m in g[1:] if m[f"has_{c}"]), None)
            if donor is not None:
                gifts.setdefault((keep, int(donor["id"])), []).append((c, comp))
    for (keep, donor), cols in gifts.items():
        sets = ", ".join(f"{x} = CASE WHEN {_empty_sql('k.' + c)} THEN d.{x} ELSE k.{x} END"
                         for c, comp in cols for x in (c, *comp))
        conn.execute(text(f"UPDATE literature_document k SET {sets} FROM literature_document d "
                          "WHERE k.id = :k AND d.id = :d"), {"k": keep, "d": donor})
        names = [x for c, comp in cols for x in (c, *comp)]
        out["fields_carried"] += len(names)
        _log_refs(conn, rule, "field", [(n, donor, keep) for n in names])

    # 6. Le DOI : son index unique (uq_literature_document_doi) interdit de le copier, il est
    #    DÉPLACÉ du premier doublon qui en a un sur la notice gardée qui n'en a pas. Après le
    #    marquage : le doublon, sorti de l'index du titre, n'y heurte plus la notice gardée.
    #    Un DOI que tient déjà une autre notice reste où il est (point de sauvegarde).
    for keep, g in groups.items():
        if g[0]["doi"]:
            continue
        donor = next((m for m in g[1:] if m["doi"]), None)
        if donor is None:
            continue
        try:
            with conn.begin_nested():
                conn.execute(text("UPDATE literature_document SET doi = NULL WHERE id = :d"),
                             {"d": int(donor["id"])})
                conn.execute(text("UPDATE literature_document SET doi = :doi WHERE id = :k "
                                  "AND NULLIF(btrim(COALESCE(doi, '')), '') IS NULL"),
                             {"k": keep, "doi": donor["doi_raw"]})
        except Exception as e:                                   # noqa: BLE001
            logger.warning(f"{EXTERNAL_SOURCE_INDEX} : DOI de {donor['id']} laissé en place ({e.__class__.__name__})")
            continue
        out["dois_moved"] += 1
        _log_refs(conn, rule, "field", [("doi", int(donor["id"]), keep)])

    # 7. Le texte intégral : les morceaux du premier doublon qui en détient un passent sur la
    #    notice gardée qui n'en a pas (ses embeddings avec eux). Les triggers du drapeau
    #    `has_fulltext_chunk` recomptent les deux notices. Par l'index (document_id, chunk_type),
    #    jamais un parcours de `document_chunk`.
    ft_pairs = {}
    for keep, g in groups.items():
        if not g[0]["has_ft"]:
            donor = next((m for m in g[1:] if m["has_ft"]), None)
            if donor is not None:
                ft_pairs[int(donor["id"])] = keep
    if ft_pairs and conn.execute(text("SELECT to_regclass('document_chunk') IS NOT NULL")).scalar():
        from .scenario_store import FULLTEXT_CHUNK_TYPES
        moved = [tuple(r) for r in conn.execute(text("""
            UPDATE document_chunk c SET document_id = u.k
            FROM unnest(CAST(:d AS bigint[]), CAST(:k AS bigint[])) AS u(d, k)
            WHERE c.document_id = ANY(CAST(:d AS bigint[])) AND c.document_id = u.d
              AND c.chunk_type = ANY(CAST(:types AS text[]))
            RETURNING c.id, u.d, u.k"""),
            {"d": list(ft_pairs), "k": list(ft_pairs.values()), "types": list(FULLTEXT_CHUNK_TYPES)})]
        out["chunks_moved"] += len(moved)
        _log_refs(conn, rule, "document_chunk", moved)
        if moved and conn.execute(text("SELECT to_regclass('document_search') IS NOT NULL")).scalar():
            # Un document_id changé ne réveille pas le trigger de la recherche plein texte
            # (UPDATE OF content) : les deux notices sont marquées à recalculer.
            ids = sorted({r[1] for r in moved} | {r[2] for r in moved})
            conn.execute(text("""
                INSERT INTO document_search (document_id, tsv, stale)
                SELECT i, NULL, TRUE FROM unnest(CAST(:ids AS bigint[])) AS i
                ON CONFLICT (document_id) DO UPDATE SET stale = TRUE"""), {"ids": ids})
    return touched, dup_of


def merge_external_source_duplicates() -> dict:
    """Les notices qui empêchent l'index unique (projet, identifiant externe, source) de
    naître, rendues à la règle de l'ingestion, par lots bornés.

    Les notices d'un groupe sont la même notice d'une même source, entrée deux fois : par
    deux recherches parallèles avant que rien ne ferme la course, ou par l'ancien chemin
    `POST /documents`, qui ne dédoublonnait que par DOI. Comme `merge_title_doi_duplicates`
    (même ordre de choix, `_keep_order`), chaque groupe garde sa notice la plus complète ; les
    autres sont MARQUÉES doublons (`is_duplicate`, `canonical_id`), jamais effacées, et dans
    la même transaction, tout ce qui les désigne et que la notice gardée n'a pas passe sur elle :

    - un lien de scénario (le jugé d'abord, puis le mieux noté), une décision de relecture ;
    - un ajout à la main, un échantillon d'audit, une suggestion du double aveugle ;
    - une relecture d'extraction (même observation, même relecteur : celle de la gardée reste) ;
    - les colonnes vides de la notice gardée (`_CARRIED_COLUMNS`), son DOI s'il manque, son
      texte intégral s'il manque (les morceaux, avec leurs embeddings).

    Les morceaux de résumé (`title_abstract`), la recherche plein texte (`document_search`)
    et le drapeau des paramètres (`document_param_terms`) ne passent pas : ils sont DÉRIVÉS
    de chaque notice et la notice gardée a les siens, recalculés par leurs triggers.

    Une seule à la fois (un verrou consultatif par lot : un second appel s'arrête) ; un lot
    par transaction de `EXTERNAL_SOURCE_MERGE_BATCH` groupes, sous `_MERGE_LOCK_TIMEOUT` et
    `_MERGE_STATEMENT_TIMEOUT`, et plus aucun lot après `EXTERNAL_SOURCE_MERGE_BUDGET_S`.
    `left` dit combien de groupes restent : l'index ne peut naître qu'à zéro. Idempotente :
    sans groupe, une lecture de la table et rien d'autre. Tout est inscrit dans
    `document_merge_log`, `document_merge_link_log` et `document_merge_ref_log`. Ensuite,
    hors transaction et sans jamais lever, les doublons plus anciens qui désignaient une
    notice marquée désignent la gardée, et les scénarios touchés sont recomptés."""
    import time as _time
    rule = "external_source"
    out = {"found": 0, "groups": 0, "kept": 0, "marked": 0, "links_moved": 0, "decisions_copied": 0,
           "rows_moved": 0, "fields_carried": 0, "dois_moved": 0, "chunks_moved": 0,
           "canonical_repointed": 0, "scenarios": 0, "batches": 0, "left": 0, "busy": False}
    keys = _external_source_groups()
    out["found"] = len(keys)
    if not keys:
        return out
    with engine.begin() as conn:
        for ddl in (*_MERGE_LOG_DDL, _MERGE_REF_LOG_DDL):
            conn.execute(text(ddl))
        doc_cols, link_cols = _columns(conn, "literature_document"), _columns(conn, "article_scenarios")
    started, touched, merged = _time.monotonic(), set(), {}
    batch = max(1, int(EXTERNAL_SOURCE_MERGE_BATCH))
    for i in range(0, len(keys), batch):
        if _time.monotonic() - started > EXTERNAL_SOURCE_MERGE_BUDGET_S:
            out["left"] = len(keys) - i
            break
        counts = dict(out)
        try:
            with engine.begin() as conn:
                conn.execute(text(f"SET LOCAL lock_timeout = '{_MERGE_LOCK_TIMEOUT}'"))
                conn.execute(text(f"SET LOCAL statement_timeout = '{_MERGE_STATEMENT_TIMEOUT}'"))
                if not conn.execute(text("SELECT pg_try_advisory_xact_lock(:k)"),
                                    {"k": _lock_key(f"merge:{rule}")}).scalar():
                    out["busy"], out["left"] = True, len(keys) - i
                    break
                sids, dup_of = _merge_external_source_batch(conn, keys[i:i + batch], rule,
                                                            doc_cols, link_cols, out)
            touched.update(sids)
            merged.update(dup_of)
            out["batches"] += 1
        except Exception as e:                                    # noqa: BLE001
            # Le lot est annulé tout entier (un verrou attendu trop longtemps, une instruction
            # trop longue) : rien de lui n'est écrit, ses comptes non plus, et le démarrage
            # suivant le reprend.
            out.update(counts)
            logger.warning(f"{EXTERNAL_SOURCE_INDEX} : lot {out['batches'] + 1} annulé ({e})")
            out["left"] = len(keys) - i
            break
    if merged:
        _repoint_older_duplicates(merged, rule, out)
    out["scenarios"] = len(touched)
    logger.warning(
        f"{EXTERNAL_SOURCE_INDEX} : {out['groups']} groupes (même projet, même identifiant externe, "
        f"même source), {out['marked']} notices marquées doublons de {out['kept']} autres, "
        f"{out['links_moved']} liens de scénario déplacés, {out['decisions_copied']} décisions "
        f"recopiées, {out['rows_moved']} autres gestes déplacés, {out['fields_carried']} champs "
        f"recopiés, {out['dois_moved']} DOI et {out['chunks_moved']} morceaux de texte intégral "
        f"déplacés, {out['canonical_repointed']} doublons plus anciens rattachés, "
        f"{out['scenarios']} scénarios touchés, en {out['batches']} lots ; "
        f"{out['left']} groupes restent" + (" (une autre fusion tourne)" if out["busy"] else "")
        + " ; journal : document_merge_log, document_merge_link_log, document_merge_ref_log")
    _recount_touched_scenarios(sorted(touched), "merge_external_source_duplicates")
    return out


def _repoint_older_duplicates(merged: dict[int, int], rule: str, out: dict) -> None:
    """Les notices déjà marquées doublons d'une notice que la fusion vient de marquer
    désignent désormais la notice gardée : aucune chaîne. Aucun index ne sert `canonical_id`,
    c'est un parcours de la table : une instruction, après les lots, sans jamais lever."""
    try:
        with engine.begin() as conn:
            if "canonical_id" not in _columns(conn, "literature_document"):
                return
            conn.execute(text(f"SET LOCAL statement_timeout = '{_MERGE_SCAN_TIMEOUT}'"))
            conn.execute(text(f"SET LOCAL lock_timeout = '{_MERGE_LOCK_TIMEOUT}'"))
            rows = [tuple(r) for r in conn.execute(text("""
                UPDATE literature_document d SET canonical_id = u.k
                FROM unnest(CAST(:d AS bigint[]), CAST(:k AS bigint[])) AS u(d, k)
                WHERE d.canonical_id = u.d AND d.is_duplicate IS TRUE AND d.id <> u.k
                RETURNING d.id, u.d, u.k"""), {"d": list(merged), "k": list(merged.values())})]
            _log_refs(conn, rule, "canonical_id", rows)
            out["canonical_repointed"] = len(rows)
    except Exception as e:                                        # noqa: BLE001
        logger.warning(f"{EXTERNAL_SOURCE_INDEX} : doublons plus anciens non rattachés ({e})")


def _ensure_external_source_unique_index() -> str:
    """Bâtit uq_litdoc_ctx_external_source au démarrage, puis retire uq_litdoc_external_source.

    Comme `_ensure_title_doi_unique_index` : CONCURRENTLY, hors transaction (AUTOCOMMIT), sans
    bloquer les écritures ; tant que l'index manque, les notices qui l'empêcheraient de naître
    sont d'abord fusionnées (`merge_external_source_duplicates`), et une notice arrivée entre
    la fusion et la construction est rattrapée par une seconde fusion et un second essai.
    L'ancien index n'est retiré qu'une fois le nouveau VALIDE. Un seul processus à la fois
    (verrou consultatif de session) : un second démarrage concurrent passe son tour. Index
    déjà valide : une lecture du catalogue et un DROP IF EXISTS. Renvoie « ok », « busy »
    (un autre processus le bâtit), « deferred » (la fusion n'a pas fini, le démarrage
    suivant reprend), « invalid » ou « failed »."""
    def _state(conn):
        return conn.execute(text("SELECT i.indisvalid FROM pg_index i "
                                 "WHERE i.indexrelid = to_regclass(:n)"),
                            {"n": EXTERNAL_SOURCE_INDEX}).scalar()
    key = _lock_key(f"index:{EXTERNAL_SOURCE_INDEX}")
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            if _state(conn) is not True:
                if not conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": key}).scalar():
                    logger.info(f"{EXTERNAL_SOURCE_INDEX} : un autre processus le bâtit")
                    return "busy"
                try:
                    for attempt in (1, 2):
                        if _state(conn) is False:             # reste d'une construction interrompue
                            conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {EXTERNAL_SOURCE_INDEX}"))
                        if merge_external_source_duplicates()["left"]:
                            return "deferred"
                        try:
                            conn.execute(text(_EXTERNAL_SOURCE_INDEX_SQL))
                            break
                        except Exception as e:                   # noqa: BLE001
                            conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {EXTERNAL_SOURCE_INDEX}"))
                            if attempt == 2:
                                logger.warning(f"{EXTERNAL_SOURCE_INDEX} : construction impossible ({e})")
                                return "failed"
                    if not _state(conn):
                        conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {EXTERNAL_SOURCE_INDEX}"))
                        return "invalid"
                finally:
                    conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
            conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {_OLD_EXTERNAL_SOURCE_INDEX}"))
        return "ok"
    except Exception as e:                               # noqa: BLE001
        logger.warning(f"_ensure_external_source_unique_index : {e}")
        return "failed"


#: La recherche en direct demande « ces notices sont-elles déjà en bibliothèque ? » par
#: leur DOI replié en minuscules : sans index sur l'expression, chaque aperçu balayait la
#: table entière (audit A2-06). Bâti CONCURRENTLY, hors transaction : c'est le seul index
#: de la liste qui NAÎT au premier démarrage qui le connaît, sur le million de lignes de
#: `literature_document`, au moment même où les recherches relancées au démarrage écrivent.
#: Un CREATE INDEX ordinaire tenait un verrou SHARE qui suspendait toutes leurs écritures
#: le temps de la construction.
DOI_LOWER_INDEX = "ix_litdoc_doi_lower"
_DOI_LOWER_INDEX_SQL = (f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {DOI_LOWER_INDEX} "
                        "ON literature_document (LOWER(doi)) WHERE doi IS NOT NULL")


#: The indexes behind the three calls of every page open (WP-14), each built CONCURRENTLY
#: by `_ensure_performance_indexes` for the same reason as DOI_LOWER_INDEX: each is new on
#: the first restart that knows it, over a production table its writers keep busy.
#:  - `ix_litdoc_year`: `/corpus/year-bounds` reads MIN and MAX of the year from the two
#:    ends of the index instead of scanning the library;
#:  - `ix_doc_chunk_doc_type`: `/embedding-status` joins a scenario's documents to their
#:    summary and full-text chunks, by document and type;
#:  - `ix_ars_decided`: the scenario list counts the inclusions and exclusions of every
#:    scenario, and only the decided links are read (a few thousand of the links).
PAGE_OPEN_INDEXES = (
    ("ix_litdoc_year",
     "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_litdoc_year ON literature_document (year)"),
    ("ix_doc_chunk_doc_type",
     "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_doc_chunk_doc_type "
     "ON document_chunk (document_id, chunk_type)"),
    ("ix_ars_decided",
     "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_ars_decided "
     "ON article_scenarios (scenario_id, screening_status) "
     "WHERE screening_status IN ('included', 'excluded')"),
)


# ── The indexes of the background workers and of two reads (WP-17) ────────────────────
# Every 30 s the background worker selects three batches: the notices whose abstract it asks
# Europe PMC for, the chunks it embeds, the relevant articles whose PICO it extracts. None
# had an index in steady state, so each cycle scanned the library and its chunks three times
# to find a handful of rows, or none (audit A4-04). Each selection now has a PARTIAL index
# whose predicate is the selection's own text: the planner uses a partial index only when
# the query's WHERE implies its predicate, and the same text implies itself. An index whose
# predicate is built from a rule (`abstract_backfill_todo_sql`, `enrichment.pico_todo_sql`)
# carries the digest of that text in its name: a rule that changes builds a new index at the
# next start, and the superseded one is dropped, where `IF NOT EXISTS` would have kept the
# old predicate, which the new query no longer implies, and the scan would have come back
# without a word.

def abstract_backfill_todo_sql() -> str:
    """The notices the abstract backfill takes: `literev`, with a DOI or a PMID to ask for,
    without a usable abstract, never answered. One text for the worker's selection
    (`_backfill_abstracts_once`) and for the partial index that serves it. Pure."""
    return ("project_context = 'literev'"
            " AND (NULLIF(btrim(doi), '') IS NOT NULL OR NULLIF(btrim(pmid::text), '') IS NOT NULL)"
            " AND (abstract IS NULL OR length(trim(abstract)) < 30)"
            " AND abstract_backfill_attempted IS NOT TRUE")


def abstract_backfill_sql() -> str:
    """The batch of the abstract backfill (`_backfill_abstracts_once`): its rule is the
    predicate of its partial index (`worker_indexes`), read in the index's order, instead of
    a scan of the library every 30 s (audit A4-04). Pure."""
    return f"""
        SELECT id, doi, pmid::text AS pmid FROM literature_document
        WHERE {abstract_backfill_todo_sql()}
        ORDER BY id LIMIT :lim
    """


def background_embedding_sql() -> str:
    """The chunks the background worker embeds in one cycle: the pending rule of the
    pipeline's embedding step and of the embedding status (`pending_embedding_sql`), the
    summaries first (`chunk_type` descending puts `title_abstract` before
    `fulltext_section`), then by id. The order is the key of `ix_doc_chunk_unembedded`, so
    the planner reads the first 500 from the index without sorting. Pure."""
    from .scenario_store import pending_embedding_sql
    return f"""
        SELECT c.id, c.content
        FROM document_chunk c
        WHERE {pending_embedding_sql('c')}
        ORDER BY c.chunk_type DESC, c.id
        LIMIT :lim
    """


def _predicate_index(prefix: str, table: str, key: str, predicate: str) -> tuple[str, str]:
    """(name, DDL) of a partial index whose name carries the digest of its predicate. Pure."""
    import hashlib
    digest = hashlib.sha1(" ".join(predicate.split()).encode("utf-8")).hexdigest()[:8]
    name = f"{prefix}_{digest}"
    return name, (f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {table} ({key}) "
                  f"WHERE {predicate}")


#: The embedding selection's index: the predicate `embedding IS NULL` is fixed, so its name
#: is too. In steady state it holds the few chunks still waiting, and those given up.
EMBEDDING_PENDING_INDEX = (
    "ix_doc_chunk_unembedded",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_doc_chunk_unembedded "
    "ON document_chunk (chunk_type DESC, id) WHERE embedding IS NULL")
#: The name prefixes of the two indexes whose predicate is a rule (see above).
ABSTRACT_TODO_INDEX_PREFIX = "ix_litdoc_abstract_todo"
PICO_TODO_INDEX_PREFIX = "ix_litdoc_pico_todo"


def worker_indexes() -> list[tuple[str, str, str | None]]:
    """The three indexes of the worker's selections, as (name, DDL, prefix of the versions
    it supersedes or None). Built at startup, when every module is loaded: the PICO rule
    lives in `api.enrichment`, read lazily. The PICO index's key is the selection's order
    (`background_pico_sql`), the never-extracted first."""
    from .enrichment import pico_todo_sql  # lazy: enrichment is loaded after this module
    abstract = _predicate_index(ABSTRACT_TODO_INDEX_PREFIX, "literature_document", "id",
                                abstract_backfill_todo_sql())
    pico = _predicate_index(PICO_TODO_INDEX_PREFIX, "literature_document", "(pico_json IS NULL) DESC, id",
                            f"project_context = 'literev' AND {pico_todo_sql('literature_document')}")
    return [(*EMBEDDING_PENDING_INDEX, None), (*abstract, ABSTRACT_TODO_INDEX_PREFIX),
            (*pico, PICO_TODO_INDEX_PREFIX)]


#: A read that scanned the library:
#:  - `ix_litdoc_external_id_lower`: the live panel asks whether its results are already in
#:    the library by their external id folded to lower case, as the panel compares them
#:    (`sources._federated_live_search`); with `ix_litdoc_doi_lower` both halves of the
#:    check read an index (the index part of audit A2-06).
LIBRARY_INDEXES = (
    ("ix_litdoc_external_id_lower",
     "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_litdoc_external_id_lower "
     "ON literature_document (LOWER(external_id))"),
)

#: Indexes dropped at startup (audit A4-06): `ix_article_scenarios_scenario` repeats the head
#: of the primary key (scenario_id, document_id) and of `ix_article_scenarios_scen_sim`, so
#: it only cost every link written; `ix_litdoc_is_duplicate` indexed a boolean that is false
#: on nearly every row of the most written table, every insert and update paid for it, and
#: the only reads that could use it (`is_duplicate IS TRUE`) are the rare maintenance passes
#: of the deduplication. `ix_litdoc_scenario_type` (16 December 2026, the owner's decision):
#: the alert digests read it to find a scenario's articles by the legacy `scenario_type`
#: (audit A7-29) until they read the links alone (audit A10-36, 4 November 2026); no request
#: has read it since (0 scans in production between 9 and 16 December).
STALE_INDEXES = ("ix_article_scenarios_scenario", "ix_litdoc_is_duplicate", "ix_litdoc_scenario_type")

#: Indexes that repeat another one, as (duplicate, the one kept): the duplicate is dropped at
#: startup only once the one kept exists and is valid, so a table never loses the last copy.
#: `document_chunk_embedding_hnsw` was built once by hand (scripts/archive/_build_hnsw.py) on
#: the same column and operator class as `ix_doc_chunk_embedding_hnsw`, which the startup
#: builds: two HNSW indexes of 33 GB each in production, neither scanned between 9 and 20
#: December 2026, and every embedding written paid for both.
DUPLICATE_INDEXES = (("document_chunk_embedding_hnsw", "ix_doc_chunk_embedding_hnsw"),)


def _drop_index_concurrently(name: str) -> bool:
    """DROP INDEX CONCURRENTLY IF EXISTS, out of any transaction: it waits for the readers
    of the table instead of blocking its writers. Never raises; True when it ran."""
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
        return True
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"DROP INDEX {name} : {e}")
        return False


def _drop_duplicate_index(duplicate: str, keep: str) -> bool:
    """Drops `duplicate` (DROP INDEX CONCURRENTLY, `_drop_index_concurrently`) only when its
    twin `keep` exists and is valid; otherwise leaves both and says so. True when it ran."""
    try:
        with engine.connect() as conn:
            kept = conn.execute(text("SELECT i.indisvalid FROM pg_index i "
                                     "WHERE i.indexrelid = to_regclass(:n)"), {"n": keep}).scalar()
            present = conn.execute(text("SELECT to_regclass(:n) IS NOT NULL"),
                                   {"n": duplicate}).scalar()
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"duplicate index {duplicate} : {e}")
        return False
    if not present:
        return False
    if kept is not True:
        logger.warning(f"{duplicate} kept: its twin {keep} is missing or invalid.")
        return False
    if _drop_index_concurrently(duplicate):
        logger.warning(f"{duplicate} dropped: it repeated {keep}.")
        return True
    return False


def _drop_superseded_indexes(prefix: str, keep: str) -> list[str]:
    """The indexes named `<prefix>_<digest>` other than `keep`: the versions of a rule that
    changed since they were built. Dropped, and returned."""
    try:
        with engine.connect() as conn:
            names = [r[0] for r in conn.execute(text(
                "SELECT indexname FROM pg_indexes WHERE schemaname = current_schema() "
                "AND starts_with(indexname, :p) AND indexname <> :keep"),
                {"p": f"{prefix}_", "keep": keep})]
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"superseded indexes {prefix} : {e}")
        return []
    return [n for n in names if _drop_index_concurrently(n)]


#: The rows whose `title_norm` the boot backfill fills: a title, no key. The ingest writes
#: the key with the row, so in steady state there is none, or the few rows whose title folds
#: to nothing in Python (a title in another script). The partial index holds exactly them,
#: so the check before the backfill reads an empty index instead of the library.
TITLE_NORM_MISSING_SQL = "title_norm IS NULL AND title IS NOT NULL"
TITLE_NORM_MISSING_INDEX = (
    "ix_litdoc_title_norm_missing",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_litdoc_title_norm_missing "
    f"ON literature_document (id) WHERE {TITLE_NORM_MISSING_SQL}")


def _backfill_title_norm() -> int:
    """Fill `title_norm` on the rows that lack it, with the normalisation of
    `sources._normalize_title`, ONLY when there is one (audit A4-06). The UPDATE ran on every
    boot and scanned the library to find, most of the time, nothing. Returns the rows
    filled; never raises."""
    try:
        with engine.connect() as conn:
            if not conn.execute(text(
                    f"SELECT EXISTS (SELECT 1 FROM literature_document WHERE {TITLE_NORM_MISSING_SQL})")).scalar():
                return 0
        with engine.begin() as conn:
            n = conn.execute(text(
                "UPDATE literature_document "
                "SET title_norm = btrim(regexp_replace(lower(title), '[^a-z0-9]+', ' ', 'g')) "
                f"WHERE {TITLE_NORM_MISSING_SQL}")).rowcount or 0
        if n:
            logger.info(f"title_norm : {n} titre(s) normalisé(s) au démarrage.")
        return int(n)
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"_backfill_title_norm : {e}")
        return 0


def _ensure_concurrent_index(name: str, ddl: str) -> str:
    """Un index bâti CONCURRENTLY, donc hors de toute transaction (AUTOCOMMIT), sans
    bloquer les écritures, comme les index trigramme. Une construction interrompue (un
    redémarrage pendant le build) laisse un index INVALIDE, que `IF NOT EXISTS` tiendrait
    pour présent à jamais : il est retiré d'abord, puis rebâti ; un build qui échoue ou
    rend un index invalide est retiré aussitôt, et le démarrage suivant réessaie.
    Renvoie « ok », « invalid » ou « failed »."""
    def _valid(conn):
        return conn.execute(text("SELECT i.indisvalid FROM pg_index i "
                                 "WHERE i.indexrelid = to_regclass(:n)"), {"n": name}).scalar()
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            if _valid(conn) is False:                 # reste d'une construction interrompue
                conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
            try:
                conn.execute(text(ddl))
            except Exception as e:                       # noqa: BLE001
                logger.warning(f"{name} : construction impossible ({e})")
                conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
                return "failed"
            if not _valid(conn):
                conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
                return "invalid"
        return "ok"
    except Exception as e:                               # noqa: BLE001
        logger.warning(f"_ensure_concurrent_index {name} : {e}")
        return "failed"


def _ensure_performance_indexes() -> None:
    """Crée les index manquants sur les colonnes chaudes + un index ANN pgvector.

    Exécuté EN ARRIÈRE-PLAN (hors du chemin de démarrage) : la 1re création de
    l'index vectoriel peut durer plusieurs minutes sur un gros corpus et ne doit
    pas retarder le health check du déploiement. Tout est IF NOT EXISTS (idempotent)
    et chaque instruction est isolée : un échec est journalisé sans rien casser
    (au pire, la requête concernée reste en scan séquentiel, comme aujourd'hui)."""
    # 1) Index B-tree sur les colonnes de filtre / jointure les plus fréquentes.
    btree = [
        # Extension trigramme : permet aux index GIN gin_trgm_ops (créés plus bas)
        # d'assister les LIKE '%terme%' du match booléen. Tolérant : si le rôle DB ne
        # peut pas créer l'extension, les index GIN échouent et on reste en scan.
        "CREATE EXTENSION IF NOT EXISTS pg_trgm",
        # `ix_article_scenarios_scenario` et `ix_litdoc_is_duplicate` ne sont plus ici : cf.
        # STALE_INDEXES, retirés au démarrage.
        "CREATE INDEX IF NOT EXISTS ix_article_scenarios_document ON article_scenarios (document_id)",
        "CREATE INDEX IF NOT EXISTS ix_article_scenarios_scen_sim ON article_scenarios (scenario_id, similarity_score)",
        "CREATE INDEX IF NOT EXISTS ix_litdoc_screening_status ON literature_document (screening_status)",
        "CREATE INDEX IF NOT EXISTS ix_litdoc_source ON literature_document (source)",
        # PMID et external_id : les DEUX clés par lesquelles le populate PubMed demande
        # « ces 1 000 identifiants sont-ils déjà en base ? ». Sans index, chaque lot
        # balayait toute la table, une fois par lot et par recherche ; et comme la
        # requête réunit maintenant deux recherches par UNION au lieu d'un OR sur deux
        # colonnes, il faut un index pour chacune.
        "CREATE INDEX IF NOT EXISTS ix_litdoc_pmid ON literature_document (pmid) "
        "WHERE pmid IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS ix_litdoc_external_id ON literature_document (external_id) "
        "WHERE external_id IS NOT NULL",
        # `ix_litdoc_doi_lower` n'est PAS ici : cf. DOI_LOWER_INDEX, bâti sans bloquer.
        # L'index unique sur l'identifiant externe n'est plus ici non plus : un CREATE
        # UNIQUE INDEX qui échouait à chaque démarrage sur les doublons qu'il aurait
        # refusés (uq_litdoc_external_source, jamais bâti en production). Cf.
        # _ensure_external_source_unique_index, juste après celui du titre.
        "CREATE INDEX IF NOT EXISTS ix_litdoc_project_context ON literature_document (project_context)",
        "CREATE INDEX IF NOT EXISTS ix_doc_chunk_document ON document_chunk (document_id)",
        "CREATE INDEX IF NOT EXISTS ix_doc_chunk_type ON document_chunk (chunk_type)",
        # Dédup par titre : l'index. Le rattrapage des lignes sans `title_norm` n'est plus
        # ici : cf. _backfill_title_norm, qui ne passe que s'il y a une ligne à remplir.
        "CREATE INDEX IF NOT EXISTS ix_litdoc_title_norm ON literature_document (project_context, title_norm)",
        # Index UNIQUES rendant l'INSERT de _ingest_doc_direct atomique (ON CONFLICT
        # DO NOTHING) - ferment la course entre fetchers parallèles. best-effort : le
        # try/except par instruction ci-dessous journalise un échec sans rien casser.
        #  • DOI : présent en prod via un script ad-hoc mais NON versionné (cf.
        #    PIPELINE_AUDIT A1) - (re)créé ici pour garantir une cible à ON CONFLICT,
        #    y compris après une reconstruction depuis les seules migrations.
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_literature_document_doi "
        "ON literature_document (doi) WHERE doi IS NOT NULL",
        #  • Titre normalisé : cf. _ensure_title_doi_unique_index, juste après.
    ]
    for ddl in btree:
        try:
            with engine.begin() as conn:
                conn.execute(text(ddl))
        except Exception as e:
            logger.warning(f"_ensure_performance_indexes (btree) « {ddl[:60]}… » : {e}")
    _ensure_title_doi_unique_index()
    _ensure_external_source_unique_index()
    _ensure_concurrent_index(DOI_LOWER_INDEX, _DOI_LOWER_INDEX_SQL)
    for _name, _ddl in PAGE_OPEN_INDEXES:
        _ensure_concurrent_index(_name, _ddl)
    # WP-17 : les index des sélections du worker et de deux lectures, les versions périmées
    # d'un index de règle, les deux index inutiles, puis le rattrapage de `title_norm`
    # seulement s'il a une ligne à remplir (audit A4-04, A4-06, A7-29, A2-06).
    try:
        _worker = worker_indexes()
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"worker_indexes : {e}")
        _worker = []
    for _name, _ddl, _prefix in _worker:
        if _ensure_concurrent_index(_name, _ddl) == "ok" and _prefix:
            _drop_superseded_indexes(_prefix, _name)
    for _name, _ddl in LIBRARY_INDEXES:
        _ensure_concurrent_index(_name, _ddl)
    for _name in STALE_INDEXES:
        _drop_index_concurrently(_name)
    _ensure_concurrent_index(*TITLE_NORM_MISSING_INDEX)
    _backfill_title_norm()

    # 2) Index ANN pgvector (HNSW, cosinus). CONCURRENTLY → hors transaction, ne
    # bloque pas les écritures. Accélère « ORDER BY embedding <=> q LIMIT k » qui
    # sinon scanne TOUS les embeddings à chaque requête.
    ann_ddl = ("CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_doc_chunk_embedding_hnsw "
               "ON document_chunk USING hnsw (embedding vector_cosine_ops)")
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(ann_ddl))
        logger.info("Index ANN pgvector (HNSW) vérifié/créé.")
    except Exception as e:
        logger.warning(f"Index ANN pgvector indisponible ({e}); recherche vectorielle en scan séquentiel.")
    # Le doublon HNSW bâti à la main ne part qu'après cette vérification de son jumeau.
    for _dup, _keep in DUPLICATE_INDEXES:
        _drop_duplicate_index(_dup, _keep)

    # 3) Index GIN TRIGRAMME (pg_trgm) sur titre / résumé / contenu : rendent les
    # `LOWER(COALESCE(x,'')) LIKE '%terme%'` du match booléen index-assistés. Le
    # wildcard EN TÊTE interdit tout index B-tree → sans ceci, chaque terme scanne
    # séquentiellement 207k docs (× termes × facettes) - cause des recherches à
    # plusieurs minutes. CONCURRENTLY + AUTOCOMMIT : build hors transaction, sans
    # bloquer les écritures ; chaque index isolé/tolérant. L'expression indexée est
    # IDENTIQUE à celle de la requête (sinon le planificateur n'utilise pas l'index).
    trgm_ddl = [
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_litdoc_title_trgm "
        "ON literature_document USING gin (LOWER(COALESCE(title,'')) gin_trgm_ops)",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_litdoc_abstract_trgm "
        "ON literature_document USING gin (LOWER(COALESCE(abstract,'')) gin_trgm_ops)",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_docchunk_content_trgm "
        "ON document_chunk USING gin (LOWER(COALESCE(content,'')) gin_trgm_ops)",
    ]
    for _tddl in trgm_ddl:
        try:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(text(_tddl))
            logger.info(f"Index trigramme vérifié/créé : « {_tddl[:55]}… ».")
        except Exception as e:
            logger.warning(f"Index trigramme indisponible « {_tddl[:55]}… » ({e}); LIKE en scan séquentiel.")


# ─────────────────────────────────────────────────────────────────────────────
# Startup
# ─────────────────────────────────────────────────────────────────────────────
def _warm_clustering_kernels() -> None:
    """Charge HDBSCAN sur un jeu minuscule, une fois par processus. Best-effort : n'échoue
    jamais, ne bloque pas le démarrage.

    UMAP n'est plus préchauffé ici (WP-19) : il tourne dans un processus à part
    (`clustering._umap_2d`, `api.umap_projection`), qui compile ses noyaux lui-même. Le
    préchauffer dans l'API compilait des noyaux que l'API n'exécute plus jamais, environ
    11 s de CPU et 300 Mo de mémoire résidente gardés pour toute la vie du processus
    (mesuré : 377 Mo de pic pour importer umap et projeter 60 points)."""
    import time as _t
    t0 = _t.time()
    try:
        import numpy as _np
        X = _np.random.RandomState(0).rand(60, 2).astype("float32")
        try:
            import hdbscan as _hdb
            _hdb.HDBSCAN(min_cluster_size=5).fit(X)
        except Exception as _e:                              # noqa: BLE001
            logger.info(f"warm-up HDBSCAN: {_e}")
        logger.info(f"Warm-up clustering kernels: {_t.time() - t0:.1f} s")
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"warm-up: {_e}")


def _startup_flag(name: str, default: str = "1") -> bool:
    return os.getenv(name, default).strip().lower() not in ("0", "false", "no", "off")


# ─────────────────────────────────────────────────────────────────────────────
# Backfill des résumés (worker d'arrière-plan)
# ─────────────────────────────────────────────────────────────────────────────
EPMC_REST_SEARCH = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
#: Europe PMC rend au plus 1 000 notices par page. Une page à la taille du lot (20 DOI)
#: poussait hors de la page les notices d'un DOI qui en a plusieurs, et l'absence d'un
#: DOI de la page se lisait « pas de résumé » : la notice était marquée tentée à jamais.
_EPMC_ABSTRACT_PAGE = 1000
_EPMC_ABSTRACT_GROUP = 20          # identifiants par requête


def _clean_epmc_abstract(raw: str | None) -> str | None:
    """Le résumé Europe PMC sans son balisage JATS/HTML, ou None s'il n'en est pas un."""
    if not raw:
        return None
    ab = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw)).strip()
    return ab if len(ab) >= 30 else None


def _epmc_abstract_lookup(kind: str, values: list[str], http_get=None) -> tuple[dict[str, str | None], bool]:
    """Les résumés de `values` (DOI si kind='doi', PMID si kind='pmid') demandés à Europe
    PMC en UNE requête. Renvoie ({valeur: résumé ou None} pour chaque valeur RÉPONDUE, ok).

    Une valeur est répondue quand la requête a abouti et qu'elle figure dans la page, ou
    que la page tient TOUTES les notices trouvées (son absence est alors un vrai « pas de
    notice »). `ok=False` : la requête a échoué (réseau, 5xx, 429) ; rien n'est répondu,
    rien ne sera marqué tenté, le prochain cycle réessaie. Un refus 4xx est propre à la
    requête : un lot est redemandé valeur par valeur, et une valeur seule refusée est
    répondue « sans résumé » (sinon elle bloquerait la file à jamais)."""
    import requests as _rq
    http_get = http_get or _rq.get
    vals = [v for v in dict.fromkeys(values) if v]
    if not vals:
        return {}, True
    if kind == "doi":
        # Ni guillemet ni barre oblique inverse dans la phrase : ils casseraient la requête.
        clauses = ['DOI:"' + re.sub(r'["\\]', "", v) + '"' for v in vals]
    else:
        clauses = [f"(EXT_ID:{v} AND SRC:MED)" for v in vals if v.isdigit()]
        if not clauses:
            return {v: None for v in vals}, True
    try:
        r = http_get(EPMC_REST_SEARCH,
                     params={"query": " OR ".join(clauses), "resultType": "core",
                             "format": "json", "pageSize": _EPMC_ABSTRACT_PAGE},
                     timeout=30)
    except Exception as e:                               # noqa: BLE001 - réseau : réessayé plus tard
        logger.info(f"EuropePMC abstract lookup ({kind}, {len(vals)}): {e}")
        return {}, False
    status = int(getattr(r, "status_code", 200) or 200)
    if 400 <= status < 500 and status != 429:
        if len(vals) == 1:
            return {vals[0]: None}, True
        out: dict[str, str | None] = {}
        ok_all = True
        for v in vals:
            sub, ok = _epmc_abstract_lookup(kind, [v], http_get)
            out.update(sub)
            ok_all = ok_all and ok
        return out, ok_all
    if status >= 400:
        logger.info(f"EuropePMC abstract lookup ({kind}, {len(vals)}): HTTP {status}")
        return {}, False
    try:
        data = r.json() or {}
    except Exception as e:                               # noqa: BLE001
        logger.info(f"EuropePMC abstract lookup ({kind}): {e}")
        return {}, False
    results = (data.get("resultList") or {}).get("result") or []
    found: dict[str, str | None] = {}
    for res in results:
        key = ((res.get("doi") or "").lower().strip() if kind == "doi"
               else str(res.get("pmid") or "").strip())
        if not key:
            continue
        ab = _clean_epmc_abstract(res.get("abstractText"))
        if ab or key not in found:
            found[key] = ab or found.get(key)
    try:
        complete = int(data.get("hitCount") or 0) <= len(results)
    except (TypeError, ValueError):
        complete = False
    answered: dict[str, str | None] = {}
    for v in vals:
        k = v.lower().strip() if kind == "doi" else v
        if k in found:
            answered[v] = found[k]
        elif complete:
            answered[v] = None
    return answered, True


def _backfill_abstracts_once(limit: int = 50, http_get=None) -> dict[str, int]:
    """Un passage du backfill des résumés : les notices `literev` sans résumé qui ont un
    DOI ou, à défaut, un PMID, demandées à Europe PMC.

    Seules les notices dont l'identifiant a été RÉPONDU sont marquées tentées. La version
    d'avant avalait l'erreur d'une requête échouée et marquait quand même les cinquante
    notices du lot : une panne passagère d'Europe PMC les privait de résumé à jamais. Un
    résumé trouvé reconstruit le chunk titre+résumé de la notice (cf.
    sources._refresh_title_abstract_chunks), pour qu'elle soit scorée sur son résumé et
    non sur son titre, et la rend éligible au sous-ensemble pertinent d'elle-même."""
    from .relevance import _backfill_title_abstract_chunks  # lazy: relevance is loaded after this module
    from .sources import _refresh_title_abstract_chunks  # lazy: sources is loaded after this module
    stats = {"candidates": 0, "filled": 0, "marked": 0, "failed_requests": 0}
    with engine.connect() as conn:
        rows = conn.execute(text(abstract_backfill_sql()), {"lim": int(limit)}).mappings().fetchall()
    stats["candidates"] = len(rows)
    if not rows:
        return stats
    by_doi: dict[str, list[int]] = {}
    by_pmid: dict[str, list[int]] = {}
    for r in rows:
        doi = (r["doi"] or "").strip()
        pmid = re.sub(r"\D", "", str(r["pmid"] or ""))
        if doi:
            by_doi.setdefault(doi.lower(), []).append(int(r["id"]))
        elif pmid:
            by_pmid.setdefault(pmid, []).append(int(r["id"]))
    filled_ids: list[int] = []
    marked_ids: list[int] = []
    for kind, groups in (("doi", by_doi), ("pmid", by_pmid)):
        keys = list(groups)
        for k in range(0, len(keys), _EPMC_ABSTRACT_GROUP):
            chunk = keys[k:k + _EPMC_ABSTRACT_GROUP]
            answered, ok = _epmc_abstract_lookup(kind, chunk, http_get)
            if not ok:
                stats["failed_requests"] += 1
            if not answered:
                if not ok:
                    break                                # service en panne : le cycle suivant réessaie
                continue
            chunk_filled: list[int] = []
            with engine.begin() as cu:
                for value, abstract in answered.items():
                    ids = groups.get(value, [])
                    marked_ids.extend(ids)
                    if not abstract:
                        continue
                    for doc_id in ids:
                        n = cu.execute(text("""
                            UPDATE literature_document SET abstract = :ab
                            WHERE id = :id AND (abstract IS NULL OR length(trim(abstract)) < 30)
                        """), {"ab": abstract, "id": doc_id}).rowcount
                        if n:
                            chunk_filled.append(doc_id)
                if chunk_filled:
                    _refresh_title_abstract_chunks(cu, chunk_filled)
            filled_ids.extend(chunk_filled)
            if not ok:
                break
    if marked_ids:
        with engine.begin() as cu:
            cu.execute(text("UPDATE literature_document SET abstract_backfill_attempted = TRUE "
                            "WHERE id = ANY(CAST(:ids AS bigint[]))"), {"ids": marked_ids})
    stats["filled"] = len(filled_ids)
    stats["marked"] = len(marked_ids)
    if filled_ids:
        # Les notices qui n'avaient AUCUN chunk (titre trop court) en reçoivent un.
        _backfill_title_abstract_chunks()
        logger.info(f"BG abstract backfill: {len(filled_ids)} résumés récupérés (EuropePMC).")
    return stats


def background_pico_sql(kind: str = "all") -> str:
    """Le lot du PICO automatique : les articles PERTINENTS d'au moins un scénario.

    `kind` partage ce lot en deux, pour le plafond des relectures
    (PICO_FULLTEXT_REREADS_PER_HOUR) : « cards », les fiches à écrire (sans PICO, ou d'un
    PICO faible), que rien ne retient ; « rereads », les fiches déjà bonnes à relire dans un
    texte intégral arrivé depuis, que le worker prend au rythme du plafond ; « all », les
    deux, le texte d'origine. Les deux moitiés ne se recouvrent pas et refont ensemble
    « all » ; elles gardent son ordre et son index.

    Le worker extrayait le PICO de TOUT article lié à un scénario, pertinent ou non. Sur
    HPAI_last : 15 547 PICO écrits pour 1 075 articles pertinents, soit quatorze appels
    payés pour un qui sert. Le PICO ne sert qu'au sous-ensemble pertinent (digest, brief,
    extraction) ; la porte est celle de tout le reste (`scenario_scope_sql('relevant')`),
    avec le seuil de CHAQUE scénario lu dans la requête. Un article qui devient pertinent
    (seuil abaissé, inclusion à la main) entre au cycle suivant ; un lot explicite
    (POST /pico/extract, portée « all ») reste possible pour tout le corpus.

    Les articles pris sont ceux de LA règle (`enrichment.pico_todo_sql`), celle du lot, de
    l'étape du pipeline et du panneau : sans PICO, d'un PICO faible, ou d'un PICO lu dans le
    résumé alors qu'un texte intégral est rangé depuis (ses morceaux, lus sur la colonne
    `has_fulltext_chunk`, pas le drapeau `has_fulltext`, qu'un lien suffisait à poser). Le
    worker en avait une autre,
    et le panneau annonçait un « à faire » qui n'était pas ce qu'il prenait (audit A1-08).
    Les articles jamais traités passent en premier. Pur : aucune connexion."""
    from .scenario_store import scenario_scope_sql   # lazy: une seule définition de la porte
    from .enrichment import pico_todo_sql, weak_pico_sql   # lazy: une seule définition de l'« à faire »
    gate = scenario_scope_sql("relevant", doc="literature_document", link="ars", sid="ars.scenario_id")
    weak = weak_pico_sql("literature_document")
    split = {"all": "",
             "cards": f"\n          AND (pico_json IS NULL OR {weak})",
             "rereads": f"\n          AND pico_json IS NOT NULL AND NOT {weak}"}[kind]
    return f"""
        SELECT id, title, abstract, has_fulltext
        FROM literature_document
        WHERE project_context = 'literev'
          AND {pico_todo_sql('literature_document')}{split}
          AND EXISTS (
              SELECT 1 FROM article_scenarios ars
              WHERE ars.document_id = literature_document.id
                AND {gate}
          )
        ORDER BY (pico_json IS NULL) DESC, id
        LIMIT :lim
    """


#: How long after the start a pipeline a restart cut resumes: the claims the process before held
#: are released meanwhile (extraction.release_claims_of_this_host), and the server has answered
#: its first requests.
PIPELINE_RESUME_AFTER_RESTART_S = 60


def _start_pipeline_thread(oid: str, query: str, filters: dict, lang: str, resume: dict | None = None,
                           delay_s: float = 0.0) -> None:
    """Le fil d'un pipeline relancé au démarrage : une couture que les tests remplacent.
    `resume` : le passage qu'il reprend (pipeline._run_user_scenario_full_pipeline) ; `delay_s` :
    l'attente avant de le lancer (PIPELINE_RESUME_AFTER_RESTART_S)."""
    import threading as _startup_threading
    import time as _startup_time
    from .pipeline import _run_user_scenario_full_pipeline  # lazy: pipeline is loaded after this module

    def _run() -> None:
        if delay_s > 0:
            _startup_time.sleep(delay_s)
        _run_user_scenario_full_pipeline(oid, query, filters, lang=lang,  # même langue qu'avant l'interruption
                                         **({"resume": resume} if resume else {}))
    _startup_threading.Thread(target=_run, daemon=True, name=f"pipeline-resume-{oid}").start()


def _start_populate_job(*args, **kwargs):
    """La relance d'une recherche au démarrage : la même couture, pour les tests."""
    from .scenarios import _launch_populate_job  # lazy: scenarios is loaded after this module
    return _launch_populate_job(*args, **kwargs)


def _count_restart(scenario_id: str) -> int:
    """Une relance de plus pour ce scénario ; renvoie le compte."""
    with engine.begin() as _c:
        return int(_c.execute(text(
            "UPDATE user_scenarios SET pipeline_restarts = COALESCE(pipeline_restarts, 0) + 1 "
            "WHERE id = :sid RETURNING pipeline_restarts"), {"sid": scenario_id}).scalar() or 0)


# ─── Ce qu'un redémarrage relance : les scénarios NEUFS seulement ────────────────────
# Décision du propriétaire, 29 octobre 2026, après une journée qui a coûté cinq fois la
# moyenne de la semaine : « ne pas relancer les pipelines des scénarios existants, sauf
# s'ils sont neufs ». Chaque déploiement redémarre l'API, et le démarrage relançait tout
# pipeline et toute recherche encore marqués en cours, soit, un jour de déploiements, des
# passes payantes sur des scénarios que personne ne regardait.
#
# Un scénario NEUF n'a jamais fini de pipeline complet (`pipeline_done_at` vide) ET a été
# créé il y a moins de RELAUNCH_NEW_SCENARIO_HOURS heures (48 par défaut) : la borne d'âge
# empêche un scénario resté bloqué depuis septembre de passer pour neuf à jamais. Le reste
# est EXISTANT : son pipeline ou sa recherche interrompus ne sont pas relancés, ils sont
# marqués interrompus (le pipeline par `pipeline_step` = INTERRUPTED_STEP, la recherche par
# `populate_interrupted_at`), sortent de GET /activity, et la carte du scénario dit qu'on
# peut les relancer d'ici (« Tout recalculer »).

#: La valeur de `pipeline_step` d'un pipeline interrompu par un redémarrage et non relancé :
#: la carte du scénario la lit pour le dire. (Une recherche interrompue a sa propre marque,
#: `populate_interrupted_at` : elle laisse l'étape du pipeline telle qu'elle était.)
INTERRUPTED_STEP = "interrupted"


def relaunch_new_scenario_hours() -> int:
    """L'âge, en heures, au-delà duquel un scénario n'est plus neuf (48 par défaut). Le
    panneau d'administration peut le changer (runtime_settings, 0 à 720) : lu à chaque
    décision, il vaut pour le prochain redémarrage et pour les prochains refus du plafond ou
    du frein. Un pipeline qui attend déjà garde la décision écrite à son refus
    (`pipeline_budget_resumes_alone`, cf. `budget_resume_sql`) : changer l'âge ne relance
    rien et ne retire rien de ce que sa carte a promis."""
    return int(_runtime_settings.value("RELAUNCH_NEW_SCENARIO_HOURS"))


def new_scenario_sql(alias: str = "") -> str:
    """La condition SQL « scénario neuf », paramètre `:new_hours`. `created_at` et
    LOCALTIMESTAMP sont tous deux l'heure locale de la session, comme l'écrit DEFAULT NOW()."""
    p = f"{alias}." if alias else ""
    return (f"({p}pipeline_done_at IS NULL AND {p}created_at IS NOT NULL "
            f"AND {p}created_at >= LOCALTIMESTAMP - make_interval(hours => :new_hours))")


def scenario_is_new(scenario_id: str) -> bool:
    """Ce scénario est-il neuf ? Faux s'il est introuvable ou illisible : dans le doute, on
    ne relance pas, ce qui ne coûte rien."""
    try:
        with engine.connect() as _c:
            return bool(_c.execute(text(f"SELECT {new_scenario_sql()} FROM user_scenarios WHERE id = :sid"),
                                   {"sid": scenario_id, "new_hours": relaunch_new_scenario_hours()}).scalar())
    except Exception as _e:                                  # noqa: BLE001 - jamais bloquant
        logger.warning(f"scénario neuf ? {scenario_id}: {_e}")
        return False


def budget_resume_decision_sql(paused_at: str, alias: str = "") -> str:
    """La règle « neuf à l'instant du refus » : aucun pipeline complet fini, et créé moins de
    `:new_hours` heures avant `paused_at` (une expression SQL, l'instant du refus). La même
    règle que `new_scenario_sql`, à cet instant-là. `created_at` est l'heure locale de la
    session (DEFAULT NOW()), l'instant du refus est ramené à la même horloge."""
    p = f"{alias}." if alias else ""
    return (f"({p}pipeline_done_at IS NULL AND {p}created_at IS NOT NULL AND {p}created_at >= "
            f"CAST({paused_at} - make_interval(hours => :new_hours) AS TIMESTAMP))")


def budget_resume_sql(alias: str = "") -> str:
    """La condition SQL « ce pipeline arrêté par le plafond quotidien reprendra seul » :
    le scénario était NEUF À L'INSTANT DU REFUS (`pipeline_budget_paused_at`), paramètre
    `:new_hours`. La même règle que `new_scenario_sql`, décidée au refus et non à la relance.

    Lue à la relance, elle trahissait la promesse faite au refus : un scénario créé 45 heures
    avant le refus était dit « reprendra de lui-même après minuit », et à minuit, 49 heures
    après sa création, la relance le sautait ; il n'était plus jamais relancé. La décision
    est prise une fois, au refus, et la fin du pipeline, la liste des scénarios, le panneau
    d'administration et la relance la lisent tous ici.

    Prise une fois, elle est aussi ÉCRITE une fois : la fin du pipeline l'enregistre avec la
    marque (`pipeline_budget_resumes_alone`, `budget_resume_decision_sql` avec l'âge en
    vigueur à ce refus). Recalculée à chaque lecture avec l'âge du moment, elle suivait le
    panneau : RELAUNCH_NEW_SCENARIO_HOURS porté de 48 à 720 heures, le worker relançait à son
    cycle suivant, chacun avec ses étapes payantes, tous les pipelines arrêtés par le plafond
    depuis trente jours, que leurs cartes disaient « à relancer depuis le scénario » ;
    abaissé, il laissait en plan ceux dont la carte promettait une reprise seule. Une marque
    sans décision écrite (posée avant la colonne, que son ajout rattrape, cf.
    scenarios._ensure_budget_resumes_alone) relit la règle avec l'âge du moment."""
    p = f"{alias}." if alias else ""
    return (f"({p}pipeline_budget_paused_at IS NOT NULL AND {p}pipeline_done_at IS NULL "
            f"AND COALESCE({p}pipeline_budget_resumes_alone, "
            f"{budget_resume_decision_sql(p + 'pipeline_budget_paused_at', alias)}))")


def budget_pause_resumes_alone(scenario_id: str) -> bool:
    """Le pipeline de ce scénario, arrêté par le plafond quotidien, reprendra-t-il seul le
    lendemain (`budget_resume_sql`) ? Faux s'il est introuvable ou illisible : la carte dit
    alors de le relancer, ce qui ne promet rien qu'on ne tiendrait pas."""
    try:
        with engine.connect() as _c:
            return bool(_c.execute(text(f"SELECT {budget_resume_sql()} FROM user_scenarios WHERE id = :sid"),
                                   {"sid": scenario_id, "new_hours": relaunch_new_scenario_hours()}).scalar())
    except Exception as _e:                                  # noqa: BLE001 - jamais bloquant
        logger.warning(f"reprise seule après le plafond ? {scenario_id}: {_e}")
        return False


def interrupted_message(lang: str | None = None) -> str:
    """What a pipeline or a search a restart cut, and that is not relaunched, says: the job
    `_mark_orphan_stopped` leaves in memory, and the status the routes build from the
    columns once that job is gone (`scenarios.pipeline_status_from_row`)."""
    return _msg(lang, "Interrompu par un redémarrage du serveur : relancez-le depuis le scénario.",
                "Interrupted by a restart of the server: relaunch it from the scenario.")


def _mark_orphan_stopped(scenario_id: str, lang: str | None = None) -> None:
    """Un pipeline ou une recherche que le redémarrage a tués et qu'on ne relance pas : en
    base, failed (la recherche error), donc hors de GET /activity ; en mémoire, un job en
    erreur qui le dit, pour /pipeline/status et /populate/status. Mêmes valeurs de statut
    qu'avant : l'interface les connaît.

    Chacun garde sa marque. Le pipeline interrompu : `pipeline_step` à INTERRUPTED_STEP. La
    recherche interrompue : `populate_interrupted_at`, effacée par la recherche ou le
    pipeline suivants (`_launch_populate_job`, `_launch_full_pipeline`). La recherche
    écrivait aussi `pipeline_step` : l'étape « done » d'un pipeline fini était perdue, et
    une fois la recherche relancée et finie sans pipeline derrière (AUTO_PIPELINE_AFTER_SEARCH=0,
    ou un corpus qui ne le déclenche pas), rien ne réécrivait l'étape et la carte disait
    encore « interrompu »."""
    from .scenarios import (_pipeline_jobs_lock, _populate_jobs_lock,  # lazy: scenarios is loaded after this module
                            _user_scenario_pipeline_jobs, _user_scenario_populate_jobs)
    with engine.begin() as _c:
        _before = _c.execute(text("SELECT pipeline_status, populate_status FROM user_scenarios "
                                  "WHERE id = :sid FOR UPDATE"), {"sid": scenario_id}).mappings().first()
        _c.execute(text("""
            UPDATE user_scenarios
            SET pipeline_status = CASE WHEN pipeline_status IN ('running', 'starting') THEN 'failed'
                                       ELSE pipeline_status END,
                populate_status = CASE WHEN populate_status = 'running' THEN 'error'
                                       ELSE populate_status END,
                pipeline_step = CASE WHEN pipeline_status IN ('running', 'starting') THEN :step
                                     ELSE pipeline_step END,
                updated_at = NOW()
            WHERE id = :sid
        """), {"sid": scenario_id, "step": INTERRUPTED_STEP})
    if not _before:
        return
    if _before["populate_status"] == "running":
        # À part : une base sans la colonne garde au moins les statuts ci-dessus.
        try:
            with engine.begin() as _c:
                _c.execute(text("UPDATE user_scenarios SET populate_interrupted_at = NOW() WHERE id = :sid"),
                           {"sid": scenario_id})
        except Exception as _e:                              # noqa: BLE001 - jamais bloquant
            logger.warning(f"populate_interrupted_at {scenario_id}: {_e}")
    _why = interrupted_message(lang)
    if _before["pipeline_status"] in ("running", "starting"):
        with _pipeline_jobs_lock:
            _user_scenario_pipeline_jobs[scenario_id] = {
                "overall_status": "error", "interrupted": True, "error": _why, "message": _why,
                "current_step": INTERRUPTED_STEP, "steps": {}}
    if _before["populate_status"] == "running":
        with _populate_jobs_lock:
            _user_scenario_populate_jobs[scenario_id] = {"status": "error", "interrupted": True, "error": _why}


def _give_up_orphan(scenario_id: str, restarts: int, what: str, lang: str | None = None) -> None:
    """Le budget de relances est épuisé : le scénario est marqué failed (sa recherche
    error) au lieu d'être relancé une fois de plus à chaque déploiement (audit A4-05)."""
    from .scenarios import PIPELINE_RESTART_BUDGET  # lazy: scenarios is loaded after this module
    _mark_orphan_stopped(scenario_id, lang)
    logger.warning(f"Startup: {what} {scenario_id} déjà relancé {restarts} fois (budget "
                   f"{PIPELINE_RESTART_BUDGET}) → marqué failed, plus relancé.")


def _leave_interrupted(scenario_id: str, what: str, lang: str | None = None) -> None:
    """Le pipeline ou la recherche d'un scénario EXISTANT, interrompus par le redémarrage :
    pas relancés (décision du 29 octobre 2026), marqués interrompus, relançables depuis le
    scénario."""
    _mark_orphan_stopped(scenario_id, lang)
    logger.warning(f"Startup: {what} {scenario_id} (scénario existant) interrompu par le redémarrage "
                   f"→ non relancé, marqué interrompu ; à relancer depuis le scénario.")


def _search_cut_under_its_pipeline(scenario_id: str) -> None:
    """The search of a scenario whose pipeline a restart cut at its first step, the search: read
    `error`, without the mark of an interrupted search, since the pipeline that resumes runs it
    again (its first step reads the corpus as not built). Never blocking."""
    try:
        with engine.begin() as _c:
            _c.execute(text("UPDATE user_scenarios SET populate_status = 'error', updated_at = NOW() "
                            "WHERE id = :sid AND populate_status = 'running'"), {"sid": scenario_id})
    except Exception as _e:                                  # noqa: BLE001 - jamais bloquant
        logger.warning(f"Startup: recherche coupée sous son pipeline {scenario_id}: {_e}")


def _relaunch_orphans(only: str | None = None) -> None:
    """Reprend ce que le redémarrage a interrompu.

    Tout pipeline marqué 'running' ou 'starting' au démarrage est forcément mort (le fil a
    disparu avec le processus). Depuis le 2 décembre 2026, il REPREND, quel que soit l'âge du
    scénario, PIPELINE_RESUME_AFTER_RESTART_S secondes plus tard, à la première étape que son
    passage a laissée inachevée (`scenario_store.resume_point`, lu dans le relevé du passage,
    `pipeline_pass`), sans repayer ce que ce passage a fait : les étapes incrémentales ne
    trouvent rien à refaire, les autres sont reprises telles quelles
    (`scenario_store.carried_steps`). La décision du 29 octobre 2026 (« ne pas relancer les
    pipelines des scénarios existants ») tenait au coût d'un pipeline relancé en entier à
    chaque déploiement ; une reprise ne paie que ce qui restait à faire du travail demandé.

    Le budget de relances (PIPELINE_RESTART_BUDGET, audit A4-05) ne compte que les morts que
    l'arrêt de l'API n'a pas marquées (`mark_pipelines_cut_by_shutdown`, `why` = `restart`) :
    un processus tué en route (mémoire, signal) peut mourir à la même étape à chaque fois ; un
    déploiement, non, et une journée de déploiements ne doit pas faire abandonner un pipeline
    qui avance.

    Les recherches orphelines (populate 'running') : quand le pipeline du scénario a été coupé
    lui aussi, quel que soit l'âge du scénario, il reprend, et refait la recherche s'il était à
    elle (sinon la recherche seule est marquée interrompue). Autrement, celles d'un scénario
    NEUF sont relancées (le pipeline complet enchaîne ensuite) ; celles d'un scénario existant
    sont marquées interrompues.
    RESUME_ON_STARTUP=0 : rien ne reprend, les recherches marquées 'error', les pipelines
    interrompus. Une ligne de journal par décision. `only`
    restreint à un scénario (tests)."""
    from .scenarios import (LIVE_MAX_PER_SOURCE, PIPELINE_RESTART_BUDGET, _pipeline_jobs_lock,
                            _user_scenario_pipeline_jobs)  # lazy: scenarios is loaded after this module
    from .scenario_store import pending_steps, resume_point
    import time as _t
    _only_sql = " AND id = :only" if only else ""
    _params: dict = {"new_hours": relaunch_new_scenario_hours(), **({"only": only} if only else {})}
    with engine.connect() as _startup_conn:
        _orphan_rows = _startup_conn.execute(text(f"""
            SELECT id, query, filters, pipeline_lang, COALESCE(pipeline_restarts, 0) AS restarts,
                   {new_scenario_sql()} AS is_new, pipeline_step, pipeline_pass, pipeline_resume
            FROM user_scenarios
            WHERE pipeline_status IN ('running', 'starting'){_only_sql}
        """), _params).mappings().fetchall()
        _pop_orphan_rows = _startup_conn.execute(text(f"""
            SELECT id, query, filters, pipeline_lang, COALESCE(pipeline_restarts, 0) AS restarts,
                   {new_scenario_sql()} AS is_new
            FROM user_scenarios
            WHERE populate_status = 'running'{_only_sql}
        """), _params).mappings().fetchall()

    def _steps_of(row) -> dict | None:
        _pass = row.get("pipeline_pass")
        return _pass.get("steps") if isinstance(_pass, dict) else None

    # Where each cut pipeline resumes: its search step included, it runs the search again.
    _resume_from = {r["id"]: resume_point(_steps_of(r), r.get("pipeline_step")) for r in _orphan_rows}

    # Recherches orphelines (populate 'running' au moment du redémarrage). Celles d'un
    # scénario NEUF sont RELANCÉES, même requête et même langue, plutôt que passées à
    # 'error' - la page de recherche qui les attendait retrouve un job en cours, et le
    # pipeline complet enchaîne ensuite comme après toute recherche. Celles d'un scénario
    # existant sont marquées interrompues. Sous un pipeline coupé lui aussi, quel que soit
    # l'âge : le pipeline reprend, et la refait s'il était à elle.
    _relaunched_pop: set[str] = set()
    if _pop_orphan_rows:
        if _startup_flag("RESUME_ON_STARTUP"):
            for _po in _pop_orphan_rows:
                # Its pipeline was cut too, whatever the scenario's age: the pipeline resumes, and
                # runs the search again when it was cut at its search. A new scenario's search was
                # relaunched alone and its pipeline left out, as though the search would chain
                # one: a search that ended unranked, failed or ran with AUTO_PIPELINE_AFTER_SEARCH=0
                # chained none, and the pipeline read `running` with no thread behind it.
                _age = "scénario neuf" if _po["is_new"] else "scénario existant"
                if _po["id"] in _resume_from and _resume_from[_po["id"]] == "ingest":
                    _search_cut_under_its_pipeline(_po["id"])
                    logger.warning(f"Startup: recherche {_po['id']} ({_age}) coupée sous son "
                                   f"pipeline → refaite par le pipeline qui reprend.")
                    continue
                if _po["id"] in _resume_from:
                    # The pipeline resumes past its search: the search alone is cut.
                    _mark_search_interrupted(_po["id"], _po.get("pipeline_lang"))
                    continue
                if not _po["is_new"]:
                    _leave_interrupted(_po["id"], "recherche", _po.get("pipeline_lang"))
                    _relaunched_pop.add(_po["id"])            # ni relancée, ni reprise en pipeline
                    continue
                if not _po.get("query"):
                    continue
                if int(_po["restarts"]) >= PIPELINE_RESTART_BUDGET:
                    _give_up_orphan(_po["id"], int(_po["restarts"]), "recherche", _po.get("pipeline_lang"))
                    _relaunched_pop.add(_po["id"])            # ni relancée, ni reprise en pipeline
                    continue
                try:
                    _count_restart(_po["id"])
                    _start_populate_job(_po["id"], _po["query"], _po.get("filters") or {},
                                        LIVE_MAX_PER_SOURCE, True, _po.get("pipeline_lang"))
                    _relaunched_pop.add(_po["id"])
                    logger.warning(f"Startup: recherche {_po['id']} (scénario neuf) interrompue par le "
                                   f"redémarrage → relancée.")
                except Exception as _e_po:
                    logger.warning(f"Startup: relance populate {_po['id']}: {_e_po}")
        else:
            with engine.begin() as _c:
                _c.execute(text(f"""
                    UPDATE user_scenarios
                    SET populate_status = 'error', updated_at = NOW()
                    WHERE populate_status = 'running'{_only_sql}
                """), _params)
            logger.warning(f"Startup: {len(_pop_orphan_rows)} populate(s) orphelin(s) reinitialisé(s) à 'error'.")

    # Reprendre les pipelines interrompus (sauf ceux dont la recherche vient d'être relancée,
    # ou marquée interrompue, seule : leur pipeline n'était pas coupé, cf. plus haut).
    _orphan_rows = [r for r in _orphan_rows if r["id"] not in _relaunched_pop]
    if not _orphan_rows:
        return
    logger.warning(f"Startup: {len(_orphan_rows)} pipeline(s) interrompu(s) détecté(s) - reprise en "
                   f"arrière-plan dans {PIPELINE_RESUME_AFTER_RESTART_S} s, à leur première étape inachevée.")
    for _orphan in _orphan_rows:
        _oid = _orphan["id"]
        _oquery = _orphan["query"] or ""
        _ofilters = _orphan["filters"] or {}
        if not _startup_flag("RESUME_ON_STARTUP"):
            # Off (the tests, the smoke test, the demo video): nothing resumes, every cut
            # pipeline is marked interrupted, to relaunch from its card.
            _leave_interrupted(_oid, "pipeline", _orphan.get("pipeline_lang"))
            try:
                with engine.begin() as _c:
                    _c.execute(text("UPDATE user_scenarios SET pipeline_resume = NULL WHERE id = :sid"), {"sid": _oid})
            except Exception as _e_off:                      # noqa: BLE001 - jamais bloquant
                logger.warning(f"Startup: marque de reprise {_oid}: {_e_off}")
            continue
        if not _oquery:
            # Pas de requête → on ne peut pas relancer, marquer failed
            with engine.begin() as _c:
                _c.execute(text("""
                    UPDATE user_scenarios
                    SET pipeline_status = 'failed',
                        pipeline_step   = NULL,
                        pipeline_resume = NULL,
                        updated_at      = NOW()
                    WHERE id = :sid
                """), {"sid": _oid})
            logger.warning(f"Startup: pipeline {_oid} sans requête → marqué 'failed'.")
            continue
        _mark = _orphan.get("pipeline_resume") if isinstance(_orphan.get("pipeline_resume"), dict) else {}
        _graceful = _mark.get("why") == "restart"
        if not _graceful and int(_orphan["restarts"]) >= PIPELINE_RESTART_BUDGET:
            _give_up_orphan(_oid, int(_orphan["restarts"]), "pipeline", _orphan.get("pipeline_lang"))
            continue
        _n = int(_orphan["restarts"]) if _graceful else _count_restart(_oid)
        _from = _resume_from.get(_oid)
        _resume = {"from": _from, "why": "restart" if _graceful else "crash",
                   "pass": _orphan.get("pipeline_pass") if isinstance(_orphan.get("pipeline_pass"), dict) else None,
                   "fruitless": 0}
        # Le marquage de l'arrêt est consommé : la reprise est lancée ici.
        try:
            with engine.begin() as _c:
                _c.execute(text("UPDATE user_scenarios SET pipeline_resume = NULL WHERE id = :sid"), {"sid": _oid})
        except Exception as _e_mark:                         # noqa: BLE001 - jamais bloquant
            logger.warning(f"Startup: marque de reprise {_oid}: {_e_mark}")
        # Initialiser le job en mémoire : il « démarre », et dit qu'il reprend, d'où.
        _olang = (_orphan.get("pipeline_lang") or "fr").lower()
        _now = _t.time()
        with _pipeline_jobs_lock:
            _user_scenario_pipeline_jobs[_oid] = {
                "overall_status": "starting",
                "current_step": _from or "done",
                "auto_restarted": True,
                "restarts": _n,
                "resumed_from": _from or "end",
                "resume_why": _resume["why"],
                "resumes_in_s": PIPELINE_RESUME_AFTER_RESTART_S,
                "started_at": _now, "heartbeat": _now,
                "lang": _olang,
                "steps": pending_steps(),
            }
        _start_pipeline_thread(_oid, _oquery, _ofilters, _olang, resume=_resume,
                               delay_s=PIPELINE_RESUME_AFTER_RESTART_S)
        logger.warning(f"Startup: pipeline {_oid} ({'scénario neuf' if _orphan['is_new'] else 'scénario existant'}) "
                       f"coupé par {'le redémarrage' if _graceful else 'la mort du processus'} → reprise à "
                       f"l'étape {_from or 'de fin'} dans {PIPELINE_RESUME_AFTER_RESTART_S} s "
                       f"({'arrêt propre, hors budget' if _graceful else f'{_n}/{PIPELINE_RESTART_BUDGET}'}, "
                       f"query={_oquery[:60]!r}).")


def _mark_search_interrupted(scenario_id: str, lang: str | None = None) -> None:
    """The search alone of an existing scenario, cut while its pipeline went on past its own
    search step (a search run again from the search page during a pipeline): marked interrupted
    as any search of an existing scenario (`populate_interrupted_at`), the pipeline untouched,
    since it resumes. Never blocking."""
    from .scenarios import _populate_jobs_lock, _user_scenario_populate_jobs  # lazy, as above
    try:
        with engine.begin() as _c:
            _c.execute(text("UPDATE user_scenarios SET populate_status = 'error', populate_interrupted_at = NOW(), "
                            "updated_at = NOW() WHERE id = :sid AND populate_status = 'running'"),
                       {"sid": scenario_id})
    except Exception as _e:                                  # noqa: BLE001 - jamais bloquant
        logger.warning(f"Startup: recherche interrompue {scenario_id}: {_e}")
        return
    _why = interrupted_message(lang)
    with _populate_jobs_lock:
        _user_scenario_populate_jobs[scenario_id] = {"status": "error", "interrupted": True, "error": _why}
    logger.warning(f"Startup: recherche {scenario_id} (scénario existant) interrompue par le redémarrage "
                   f"→ non relancée ; son pipeline reprend.")


#: Why the API stopped, written at its shutdown on the pipelines it cut: `restart`, a stop the
#: process saw coming (a deploy, a restart of the service), which the budget of relaunches does
#: not count (`_relaunch_orphans`).
def mark_pipelines_cut_by_shutdown() -> int:
    """At the API's shutdown (the `lifespan` of api/core.py, after its last request): every
    pipeline still running is marked as cut by a restart (`pipeline_resume`, `why` = `restart`),
    so the next start resumes it without counting it against the budget of relaunches, which is
    there for a process that dies on its own. Its passes' threads may still end in the seconds
    left: an end writes its own mark over this one. Never raises; returns how many."""
    try:
        from datetime import datetime as _dt, timezone as _tz
        with engine.begin() as _c:
            n = _c.execute(text(
                "UPDATE user_scenarios SET pipeline_resume = CAST(:m AS jsonb) "
                "WHERE pipeline_status IN ('running', 'starting')"),
                {"m": json.dumps({"why": "restart", "at": _dt.now(_tz.utc).isoformat()})}).rowcount or 0
        if n:
            logger.warning(f"Shutdown: {n} pipeline(s) en cours marqué(s) pour reprendre au démarrage.")
        return int(n)
    except Exception as _e:                                  # noqa: BLE001 - never blocks the shutdown
        logger.warning(f"Shutdown: pipelines en cours non marqués ({_e}) ; le démarrage les comptera.")
        return 0


# ─── Pipelines arrêtés par le plafond quotidien de dépense ───────────────────────────
def _start_full_pipeline(scenario_id: str, lang: str | None) -> str:
    """Le lanceur de l'application (`_launch_full_pipeline`, un seul pipeline par scénario) :
    une couture que les tests remplacent."""
    from .scenarios import _launch_full_pipeline  # lazy: scenarios is loaded after this module
    return _launch_full_pipeline(scenario_id, lang=lang)


def relaunch_budget_paused_pipelines(now=None, only: str | None = None, same_day: bool = False) -> list[str]:
    """Relance UNE fois, le jour suivant, le pipeline d'un scénario NEUF dont les étapes
    payantes ont été refusées par le plafond quotidien de dépense OpenAI.

    Un tel pipeline finit en enregistrant `pipeline_budget_paused_at` (cf.
    `pipeline._persist_pipeline_end`). Quand la journée de Genève a changé depuis ET que les
    appels sont de nouveau permis (ni plafond, ni interrupteur, ni pause en cours), il est
    relancé par le lanceur de l'application, qui respecte le verrou d'un pipeline par
    scénario ; la marque est effacée AVANT, si bien qu'il ne l'est qu'une fois (un nouveau
    refus le remarquera pour le lendemain, si le scénario est encore neuf à ce refus-là).
    « Neuf » se lit à l'instant du refus (`budget_resume_sql`), comme la fin du pipeline l'a
    dit à sa carte : un scénario neuf au refus et passé 48 heures à minuit est relancé, ce
    que sa carte avait promis. Le pipeline d'un scénario EXISTANT au refus n'est jamais
    relancé ici : sa carte dit qu'il attend le budget, et on le relance depuis le scénario.

    Appelée à chaque cycle du worker de fond. Tant que les appels sont refusés, elle ne lit
    même pas la base. Renvoie les scénarios relancés.

    `same_day` : le plafond vient d'être relevé depuis le panneau d'administration au-dessus
    de la dépense du jour (PUT /admin/limits). Les pipelines arrêtés AUJOURD'HUI par le
    plafond sont alors relancés tout de suite, par la même règle (scénario neuf au refus, une
    fois, par le lanceur de l'application), au lieu d'attendre minuit.

    Un pipeline arrêté par le FREIN d'urgence du panneau (`pipeline_budget_paused_by =
    'brake'`) n'attend pas minuit : il est relancé, par la même règle, dès que les appels sont
    de nouveau permis, c'est-à-dire au premier cycle du worker après que le frein est relâché
    (ou tout de suite, par le panneau qui le relâche). Ce n'est pas le budget qui manquait.

    Sans `same_day`, la coupure n'est pas toujours minuit : quand le panneau a levé le refus
    du plafond AUJOURD'HUI (`ceiling_lifted_at`, un plafond relevé ou le frein relâché, les
    appels permis), un pipeline que le plafond avait refusé AVANT cet instant est relancé au
    cycle suivant. Encore en cours au relèvement (ses étapes gratuites, le rerank Cohere), il
    échappait à la relance du panneau (`pipeline_status` à `running`) et, fini peu après avec
    l'instant du refus, attendait minuit alors que les appels étaient permis."""
    if _openai_pause_reason() is not None or not _llm_usage.calls_allowed():
        return []
    _only_sql = " AND id = :only" if only else ""
    from datetime import datetime as _dt, timezone as _tz
    if same_day:
        _cutoff = _dt.now(_tz.utc)
    else:
        _cutoff = _llm_usage.budget_day_start(now)
        _lifted = ceiling_lifted_at()
        if _lifted > 0:
            _cutoff = max(_cutoff, _dt.fromtimestamp(_lifted, tz=_tz.utc))
    _params: dict = {"day_start": _cutoff,
                     "new_hours": relaunch_new_scenario_hours(), **({"only": only} if only else {})}
    with engine.connect() as _c:
        rows = _c.execute(text(f"""
            SELECT id, pipeline_lang, COALESCE(pipeline_budget_paused_by, 'ceiling') AS paused_by
            FROM user_scenarios
            WHERE pipeline_budget_paused_at IS NOT NULL
              AND (pipeline_budget_paused_at < :day_start
                   OR COALESCE(pipeline_budget_paused_by, 'ceiling') = 'brake')
              AND COALESCE(pipeline_status, '') NOT IN ('running', 'starting')
              AND COALESCE(populate_status, '') <> 'running'
              AND {budget_resume_sql()}{_only_sql}
            ORDER BY pipeline_budget_paused_at
        """), _params).mappings().fetchall()
    started: list[str] = []
    for r in rows:
        with engine.begin() as _c:
            claimed = _c.execute(text(
                "UPDATE user_scenarios SET pipeline_budget_paused_at = NULL, pipeline_budget_paused_by = NULL, "
                "pipeline_budget_resumes_alone = NULL "
                "WHERE id = :sid AND pipeline_budget_paused_at IS NOT NULL RETURNING id"),
                {"sid": r["id"]}).first()
        if not claimed:
            continue
        status = _start_full_pipeline(r["id"], r.get("pipeline_lang"))
        if r.get("paused_by") == "brake":
            logger.warning(f"Budget: pipeline {r['id']} (scénario neuf) arrêté par le frein du panneau "
                           f"d'administration, frein relâché → relancé ({status}).")
        else:
            _why = ("plafond relevé depuis le panneau d'administration" if same_day
                    else "journée de Genève passée")
            logger.warning(f"Budget: pipeline {r['id']} (scénario neuf) arrêté par le plafond quotidien de "
                           f"dépense OpenAI, {_why} → relancé ({status}).")
        started.append(r["id"])
    return started


# ─── Pipelines allés au bout sans un article scoré (embeddings refusés) ──────────────
#: The first wait before a pipeline that found nothing scored is relaunched again, doubled at
#: each relaunch up to `_UNRANKED_RELAUNCH_MAX_S`: never a tight loop on embeddings that keep
#: failing.
UNRANKED_RELAUNCH_FIRST_S = 1800
_UNRANKED_RELAUNCH_MAX_S = 6 * 3600
#: scenario id -> (no relaunch before this epoch second, the next wait). In memory: a restart
#: forgets it, and the next cycle may relaunch once more, which is what a restart is for.
_UNRANKED_RELAUNCHED: dict[str, tuple[float, float]] = {}


def relaunch_unranked_pipelines(now: float | None = None) -> list[str]:
    """Relaunch, once the embeddings work again, the pipeline of a NEW scenario that went to
    its end without a single article scored (`populate_status = 'unranked'`, the search's
    scoring refused; the pipeline's own embeddings refused too). On 30 October 2026, OpenAI's
    credit spent, every search of the day ended so: nothing relevant, so no full text, no PICO,
    no brief, no visualisation, and the card said to set a threshold. The pipeline embeds,
    scores and runs the rest; once it finds scores the search reads `done`
    (`pipeline._mark_ranked`) and is not relaunched again.

    New as for the restart (`relaunch_new_scenario_hours`): an older scenario is relaunched
    from its card. Only a scenario whose pipeline ran: a search saved without one gets its
    scores from the automatic scoring (`relevance._maybe_autorerank`), and no paid step it did
    not ask for. Nothing while the embeddings are paused or calls refused, without reading the
    base. Called at each cycle of the background worker. Returns the scenarios relaunched.

    Only a scenario with not one score: `populate_status` is written by the search, and a later
    pipeline that scored the corpus left it at `unranked` until #436. On its deploy, at 16:30
    UTC on 30 October 2026, the first cycle relaunched the full pipeline of a 100,675-article
    scenario scored that morning. A search left `unranked` that has scores reads `done` here
    instead, and is never relaunched."""
    if (not os.getenv("OPENAI_API_KEY") or _openai_pause_reason("embedding") is not None
            or not _llm_usage.calls_allowed()):
        return []
    import time as _t
    now = _t.time() if now is None else now
    _scored = ("EXISTS (SELECT 1 FROM article_scenarios a WHERE a.scenario_id = us.id "
               "AND a.similarity_score IS NOT NULL)")
    with engine.begin() as _c:
        _c.execute(text(f"UPDATE user_scenarios us SET populate_status = 'done' "
                        f"WHERE us.populate_status = 'unranked' AND {_scored}"))
        rows = _c.execute(text(f"""
            SELECT us.id, us.pipeline_lang FROM user_scenarios us
            WHERE us.populate_status = 'unranked'
              AND us.pipeline_done_at IS NOT NULL
              AND COALESCE(us.pipeline_status, '') NOT IN ('running', 'starting')
              AND us.created_at >= LOCALTIMESTAMP - make_interval(hours => :new_hours)
              AND NOT {_scored}
            ORDER BY us.created_at
        """), {"new_hours": relaunch_new_scenario_hours()}).mappings().fetchall()
    started: list[str] = []
    for r in rows:
        not_before, wait = _UNRANKED_RELAUNCHED.get(r["id"], (0.0, float(UNRANKED_RELAUNCH_FIRST_S)))
        if now < not_before:
            continue
        _UNRANKED_RELAUNCHED[r["id"]] = (now + wait, min(float(_UNRANKED_RELAUNCH_MAX_S), wait * 2))
        status = _start_full_pipeline(r["id"], r.get("pipeline_lang"))
        logger.warning(f"Pipeline {r['id']} (scénario neuf) allé au bout sans un article scoré, "
                       f"embeddings de nouveau permis → relancé ({status}).")
        started.append(r["id"])
    return started


# ─── Pipelines que le fournisseur d'IA a coupés (crédit, quota, panne) ───────────────
#: The wait before a pipeline the provider cut resumes when nothing shows it answers again (no
#: chat call answered since the cut), doubled at each resume it cut again at the same step, up to
#: PIPELINE_RESUME_MAX_WAIT_S. A chat call answered since the cut resumes it at once, at its first
#: cut only: once a resume was cut again, the doubled wait alone decides.
PIPELINE_RESUME_WAIT_S = 1800
PIPELINE_RESUME_MAX_WAIT_S = 6 * 3600
#: How often the background worker looks for them (its cycle is 30 s).
PIPELINE_RESUME_EVERY_S = 60
_resume_looked_at = [0.0]


def _when(value):
    """An ISO date of a mark, aware (UTC when it names no zone), or None. Pure."""
    from datetime import datetime as _dt, timezone as _tz
    if not isinstance(value, str) or not value:
        return None
    try:
        when = _dt.fromisoformat(value)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=_tz.utc)


def provider_resume_due(mark: dict, now, last_answered=None) -> bool:
    """Is the pipeline the provider cut (`mark`, its `pipeline_resume`) due to resume? At its
    first cut, yes once a chat call was answered after the cut (`last_answered`, the latest such
    answer): the provider answers again. Otherwise once PIPELINE_RESUME_WAIT_S has passed since
    the cut, doubled per fruitless resume (`fruitless`) up to PIPELINE_RESUME_MAX_WAIT_S: a
    provider nobody else calls is tried again now and then, and a refused call costs nothing.

    Once a resume was cut again at the same step (`fruitless` > 0), an answer no longer shortens
    the wait: `llm_usage` mixes every provider's answers (OpenAI, Claude, the local server), so
    an answer from another one says nothing of the one that cut the pass, and a pass whose bulk
    role sat on a server that was down came back every minute while the others answered. Pure."""
    from datetime import timedelta as _td
    at = _when((mark or {}).get("at"))
    if at is None:
        return True
    fruitless = max(0, int((mark or {}).get("fruitless") or 0))
    if fruitless == 0 and last_answered is not None and last_answered > at:
        return True
    wait = min(PIPELINE_RESUME_WAIT_S * (2 ** min(fruitless, 16)), PIPELINE_RESUME_MAX_WAIT_S)
    return now >= at + _td(seconds=wait)


def _last_chat_answer():
    """When the provider last answered a chat call (`llm_usage`, the embeddings left out: they
    stay on OpenAI whatever answers the chat roles), or None. Never raises."""
    try:
        with engine.connect() as _c:
            return _c.execute(text(f"SELECT MAX(ts) FROM llm_usage WHERE ts > NOW() - interval '7 days' "
                                   f"AND NOT {_llm_usage.embedding_row_sql()}"),
                              _llm_usage.EMBEDDING_ROW_PARAMS).scalar()
    except Exception as _e:                                  # noqa: BLE001 - then the wait decides
        logger.debug(f"resume_cut_pipelines: last answer unreadable ({type(_e).__name__})")
        return None


def _start_resumed_pipeline(scenario_id: str, lang: str | None, resume: dict) -> str:
    """Le lanceur de l'application pour une reprise (`_launch_full_pipeline(resume=...)`, un
    seul pipeline par scénario) : une couture que les tests remplacent."""
    from .scenarios import _launch_full_pipeline  # lazy: scenarios is loaded after this module
    return _launch_full_pipeline(scenario_id, lang=lang, resume=resume)


def resume_cut_pipelines(now=None, only: str | None = None, force: bool = False) -> list[str]:
    """Resume the pipelines whose paid steps the AI provider refused (its credit or quota spent,
    its key refused, an outage), from the first step it cut, once it answers again
    (`provider_resume_due`), whatever the scenario's age: the pass ends with the mark
    (`pipeline_resume`, `why` = `provider`, pipeline._persist_pipeline_end). On 1 December 2026
    OpenAI's credit ran out at 21:23 UTC: two reviews created that evening ended "done" with
    1,509 papers unread, and nothing but a click on their card would have finished them.

    Nothing while calls are paused or refused (the provider's pause, the switch, the ceiling,
    the brake), without reading the base, and at most once per PIPELINE_RESUME_EVERY_S
    (`force`: the tests). The mark is cleared BEFORE the launch, so a pass is resumed once; a
    resumed pass the provider cuts again marks itself again, with one more fruitless resume when
    it got no further. Called at each cycle of the background worker. Returns the scenarios
    resumed."""
    import time as _t
    from datetime import datetime as _dt, timezone as _tz
    if not force and _t.time() - _resume_looked_at[0] < PIPELINE_RESUME_EVERY_S:
        return []
    _resume_looked_at[0] = _t.time()
    if _openai_pause_reason() is not None or not _llm_usage.calls_allowed():
        return []
    now = now or _dt.now(_tz.utc)
    _only_sql = " AND id = :only" if only else ""
    with engine.connect() as _c:
        rows = _c.execute(text(f"""
            SELECT id, pipeline_lang, pipeline_resume, pipeline_pass
            FROM user_scenarios
            WHERE pipeline_resume IS NOT NULL AND pipeline_resume->>'why' = 'provider'
              AND COALESCE(pipeline_status, '') NOT IN ('running', 'starting')
              AND COALESCE(populate_status, '') <> 'running'{_only_sql}
            ORDER BY pipeline_resume->>'at'
        """), {"only": only} if only else {}).mappings().fetchall()
    if not rows:
        return []
    last = _last_chat_answer()
    started: list[str] = []
    for r in rows:
        mark = r["pipeline_resume"] if isinstance(r["pipeline_resume"], dict) else {}
        if not provider_resume_due(mark, now, last):
            continue
        with engine.begin() as _c:
            claimed = _c.execute(text(
                "UPDATE user_scenarios SET pipeline_resume = NULL "
                "WHERE id = :sid AND pipeline_resume IS NOT NULL RETURNING id"), {"sid": r["id"]}).first()
        if not claimed:
            continue
        resume = {"from": mark.get("from"), "why": "provider", "fruitless": int(mark.get("fruitless") or 0),
                  "pass": r["pipeline_pass"] if isinstance(r["pipeline_pass"], dict) else None}
        status = _start_resumed_pipeline(r["id"], r.get("pipeline_lang"), resume)
        logger.warning(f"Pipeline {r['id']}: cut by the provider at {mark.get('from')}, which answers again "
                       f"→ resumed from that step ({status}).")
        started.append(r["id"])
    return started


def _mark_interrupted_runs() -> int:
    """Les entraînements de modèle que le redémarrage a coupés : leur ligne
    `scenario_model_run` reste à `running` sans fil pour la finir. Marquées `interrupted`,
    pour que le panneau le dise (audit A6-14). Renvoie le nombre de lignes."""
    with engine.begin() as _c:
        if not _c.execute(text("SELECT to_regclass('scenario_model_run')")).scalar():
            return 0
        return int(_c.execute(text(
            "UPDATE scenario_model_run SET status = 'interrupted' WHERE status = 'running'")).rowcount or 0)


# ─── Ce que fait le worker de fond, pour le moniteur d'administration ────────────────
#: L'état du worker d'enrichissement de fond (startup_event), qu'il tient à jour lui-même :
#: sa phase en cours (relaunch, abstract_backfill, embedding, pico, sleeping, no_openai_key),
#: le début du cycle EN COURS (`cycle_started_at`, None entre deux cycles), le début et la fin
#: du dernier cycle FINI (`last_cycle_started_at`, `last_cycle_ended_at`), ce que ce cycle
#: fini a fait (`last_cycle`), et la pause des appels OpenAI à sa fin. Les deux cycles restent
#: à part : mêlés, le panneau lisait pendant un cycle « dernier cycle : 10 h 05 à 10 h 04 »,
#: le début du cycle en cours et la fin du précédent. Lu par GET /admin/monitor ; rien n'est
#: persisté.
_WORKER_STATE_LOCK = threading.Lock()
_WORKER_STATE: dict = {"running": False, "phase": "not_started", "cycle_started_at": None,
                       "last_cycle_started_at": None, "last_cycle_ended_at": None, "cycles": 0,
                       "last_cycle": None, "pause": None}


def _worker_note(**fields) -> None:
    """Le worker de fond dit où il en est. `cycle_ended_at` clôt le cycle en cours : son
    début et cette fin deviennent ceux du dernier cycle fini, il compte un cycle, et aucun
    cycle n'est plus en cours jusqu'au prochain `cycle_started_at`."""
    with _WORKER_STATE_LOCK:
        ended = fields.pop("cycle_ended_at", None)
        _WORKER_STATE.update(fields)
        if ended is not None:
            _WORKER_STATE["cycles"] = int(_WORKER_STATE.get("cycles") or 0) + 1
            _WORKER_STATE["last_cycle_started_at"] = _WORKER_STATE.get("cycle_started_at") or ended
            _WORKER_STATE["last_cycle_ended_at"] = ended
            _WORKER_STATE["cycle_started_at"] = None


def background_worker_state() -> dict:
    """Une copie de l'état du worker de fond (`_worker_note`)."""
    with _WORKER_STATE_LOCK:
        out = dict(_WORKER_STATE)
        if isinstance(out.get("last_cycle"), dict):
            out["last_cycle"] = dict(out["last_cycle"])
        return out


# ── Le worker d'enrichissement automatique (résumés, embedding, PICO) ─────────────────
#: Un cycle toutes les _CYCLE_SLEEP secondes ; ce que chaque étape prend par cycle.
_CYCLE_SLEEP = 30      # secondes entre deux cycles
_PICO_WORKERS = 5      # threads parallèles pour extraction PICO
_PICO_BATCH = 50       # articles PICO par cycle
_EMBED_BATCH = 500     # chunks lus par cycle pour l'embedding
_ABS_BATCH = 50        # notices sans résumé traitées par cycle (backfill)


def pico_rereads_per_hour() -> int:
    """PICO_FULLTEXT_REREADS_PER_HOUR : les fiches déjà bonnes que le worker relit par heure
    dans un texte intégral arrivé depuis. Lu à chaque cycle (panneau, puis fichier, puis 120)."""
    return int(_runtime_settings.value("PICO_FULLTEXT_REREADS_PER_HOUR"))


#: Le seau des relectures : il se remplit au rythme du plafond horaire, jusqu'à une minute
#: de relectures au plus, pour qu'une heure calme ne se vide pas d'un coup à la suivante. Le
#: 11 décembre 2026, le rapatriement des textes intégraux a fait relire 2 545 fiches en un
#: jour, à cinquante par cycle : la récupération des textes garde son pas, leur relecture
#: prend le sien. Un seul processus uvicorn : un état en mémoire suffit.
_reread_bucket: dict = {"tokens": 0.0, "at": None}
_reread_lock = threading.Lock()


def pico_reread_room(now: float | None = None) -> int:
    """Combien de relectures le cycle peut prendre maintenant (0 : elles attendent)."""
    import time as _time
    per_hour = pico_rereads_per_hour()
    now = _time.monotonic() if now is None else now
    with _reread_lock:
        b = _reread_bucket
        if per_hour <= 0:
            b["tokens"], b["at"] = 0.0, now
            return 0
        burst = max(1.0, per_hour / 60.0)
        b["tokens"] = burst if b["at"] is None else min(burst, b["tokens"] + (now - b["at"]) * per_hour / 3600.0)
        b["at"] = now
        return int(b["tokens"])


def spend_reread_room(n: int) -> None:
    """Les relectures que le cycle a prises : elles sortent du seau, payées ou non."""
    with _reread_lock:
        _reread_bucket["tokens"] = max(0.0, _reread_bucket["tokens"] - n)


def _extract_pico_one(row, client):
    """LE rédacteur partagé (api/enrichment.pico_one), le même que l'étape du pipeline et le
    lot : il lit la pause AVANT chaque appel (le worker la lisait une fois pour cinquante
    articles), compte la tentative d'une réponse inutilisable, et pose une pause courte sur un
    refus qui n'est pas un quota au lieu de le réessayer toutes les trente secondes (audit
    A4-03, A1-08)."""
    from .enrichment import pico_one
    try:
        return row["id"] if pico_one(row, client, label="BG PICO") == "done" else None
    except Exception as _pe:                        # noqa: BLE001 - un article n'arrête pas le cycle
        logger.warning(f"BG PICO doc {row['id']}: {_pe}")
        return None


def _new_cycle_record() -> dict:
    """Ce qu'un cycle du worker a fait, pour le moniteur d'administration (GET /admin/monitor) :
    rempli par `_enrichment_cycle` étape par étape, puis noté à la fin du cycle
    (`_worker_note(last_cycle=...)`), une erreur comprise."""
    return {"relaunched": 0, "abstracts_filled": 0, "late_scoring": 0, "embedded": 0, "embed_failed": 0,
            "pico_done": 0, "pico": None, "pico_rereads": 0, "pico_rereads_room": None, "error": None}


def _enrichment_cycle(_did: dict | None = None) -> dict:
    """UN cycle du worker d'enrichissement :
      0. le backfill des résumés (Europe PMC, gratuit), AVEC ou SANS clé OpenAI, puis la
         table des concepts (concept_index_step, gratuite : aucun modèle) ;
      puis, seulement avec la clé :
      1. relance, le lendemain, le pipeline d'un scénario neuf arrêté par le plafond
         quotidien de dépense (relaunch_budget_paused_pipelines), puis redemande les textes
         intégraux en attente sur une erreur (follow_up_fulltext_errors), puis reprend les
         extractions demandées et pas finies (resume_requested_extractions), et les
         annotations de concepts demandées (resume_requested_concept_passes) ;
      2. embède les chunks title_abstract/fulltext_section sans embedding
         (background_embedding_sql) ;
      3. extrait le PICO des articles PERTINENTS d'un scénario (background_pico_sql).
    Plafond atteint : le premier appel de chat refusé pose la pause des rôles de chat jusqu'à
    minuit à Genève (`_pause_after_llm_error`), l'étape 3 attend sans rien demander, et le
    worker la reprend seul le lendemain. L'étape 2 continue : le plafond ne compte ni ne
    refuse les embeddings (décision du 29 octobre 2026), elle ne lit que la pause du rôle
    « embedding ».

    Chaque étape dit sa phase au moniteur d'administration (`_worker_note`) et compte ce
    qu'elle a fait dans `_did` (`_new_cycle_record`), rendu à la fin : le worker le note
    comme le dernier cycle, y compris quand une étape a levé.

    Le backfill attendait la clé OpenAI comme le reste : une installation sans clé ne
    récupérait aucun résumé, alors qu'Europe PMC ne demande rien et que le résumé sert aussi
    à la recherche plein texte et à l'affichage. Il passe désormais en tête, sans elle.

    Les colonnes que ce worker lit (abstract_backfill_attempted, pico_fulltext_attempted,
    pico_attempts, embedding_attempts) sont créées au DÉMARRAGE (_ensure_bibliographic_columns,
    api/scenarios.py), avant que l'application serve : elles naissaient dans ce fil, et toute
    requête qui les lisait courait contre lui."""
    _did = _new_cycle_record() if _did is None else _did
    # ── 0. BACKFILL DES RÉSUMÉS (notices sans abstract, via DOI ou PMID) ──────
    # Beaucoup de notices Crossref/OpenAlex arrivent sans résumé. On tente de le récupérer
    # via EuropePMC (par DOI, sinon par PMID) pour les rendre exploitables (puis embedding
    # + PICO par les étapes suivantes). Cf. _backfill_abstracts_once : seules les notices
    # répondues sont marquées tentées, et le chunk titre+résumé est reconstruit.
    _worker_note(phase="abstract_backfill")
    try:
        _did["abstracts_filled"] = int((_backfill_abstracts_once(_ABS_BATCH) or {}).get("filled") or 0)
    except Exception as _abe:
        logger.warning(f"BG abstract backfill error: {_abe}")

    # ── 0 bis. LA TABLE DES CONCEPTS (gratuite, sans modèle) ──────────────────
    # One row per (article, concept), kept by the triggers of `document_concepts_ddl`: the
    # articles marked stale are read again here, in batches, and the one-time backfill of
    # the articles stored before the table walks the library once (api/concept_table.py).
    _worker_note(phase="concept_index")
    try:
        from .concept_table import concept_index_step  # lazy: concept_table is loaded after this module
        _did["concepts_indexed"] = int(concept_index_step().get("indexed") or 0)
    except Exception as _cie:                     # noqa: BLE001 - jamais bloquant
        logger.warning(f"BG concept table: {_cie}")

    # ── 0 ter. LES TÂCHES DU JOUR (living review, digests, moniteur des modèles) ──
    # Sans modèle de langue, donc avec ou sans clé : chacune à son heure de Genève, une fois
    # par jour, sous le verrou de son jour (scheduled_job_run), dans un fil à part pour que
    # ce cycle continue d'embéder pendant qu'une veille lit PubMed (api/scheduled_jobs.py).
    # Elles tournaient depuis le crontab de root, hors du dépôt, et s'y sont arrêtées sans
    # bruit jusqu'en novembre 2026.
    try:
        from .scheduled_jobs import run_due_jobs  # lazy: scheduled_jobs is loaded after this module
        _sj = run_due_jobs()
        if _sj.get("started"):
            _did["scheduled_started"] = list(_sj.get("due") or [])
    except Exception as _sje:                     # noqa: BLE001 - jamais bloquant
        logger.warning(f"BG tâches du jour: {_sje}")

    # ── 0 quater. CORE, WATCHED ───────────────────────────────────────────────
    # One cheap search an hour (CORE_WATCH_EVERY_S), with or without an OpenAI key: its state in
    # `source_health`, and the owner told by email of an outage that lasts and of its end
    # (api/sources.py, `watch_core`).
    try:
        from .sources import watch_core  # lazy: sources is loaded after this module
        _did["core_watch"] = (watch_core() or {}).get("state")
    except Exception as _cwe:                     # noqa: BLE001 - never blocking
        logger.warning(f"BG CORE watch: {_cwe}")
    # The AI providers' credit, read once a minute without calling them (`watch_providers`).
    try:
        from .sources import watch_providers  # lazy, as above
        watch_providers()
    except Exception as _pwe:                     # noqa: BLE001 - never blocking
        logger.warning(f"BG provider watch: {_pwe}")

    openai_key = os.getenv("OPENAI_API_KEY")
    if not openai_key:
        _did["pico"] = "no_openai_key"
        _worker_note(phase="no_openai_key")
        return _did
    from llm_usage import MeteredOpenAI as _OAI_bg
    from concurrent.futures import ThreadPoolExecutor as _TPE
    _client = _OAI_bg(api_key=openai_key, timeout=90.0, purpose="_enrichment_cycle", background=True)

    # ── 1. PIPELINES ARRÊTÉS PAR LE PLAFOND (scénarios neufs) ─────────────────
    # Une fois la journée de Genève passée et les appels de nouveau permis ; tant qu'ils
    # sont refusés, aucune lecture de la base.
    _worker_note(phase="relaunch")
    try:
        _did["relaunched"] = len(relaunch_budget_paused_pipelines() or [])
    except Exception as _bpe:                     # noqa: BLE001 - jamais bloquant
        logger.warning(f"BG relance des pipelines arrêtés par le plafond: {_bpe}")
    # Et ceux qu'aucun score n'a laissés avancer (embeddings refusés), une fois les
    # embeddings de nouveau permis.
    try:
        _did["relaunched_unranked"] = len(relaunch_unranked_pipelines() or [])
    except Exception as _upe:                     # noqa: BLE001 - jamais bloquant
        logger.warning(f"BG relance des pipelines sans score: {_upe}")
    # Et ceux que le fournisseur d'IA a coupés (crédit, quota, panne), dès qu'il répond de
    # nouveau, à l'étape coupée, sans repayer ce qui est fait.
    try:
        _did["resumed_after_provider"] = len(resume_cut_pipelines() or [])
    except Exception as _rpe:                     # noqa: BLE001 - jamais bloquant
        logger.warning(f"BG reprise des pipelines coupés par le fournisseur: {_rpe}")

    # The records that wait for a score in a review already ranked (an abstract found since):
    # without this they waited for someone to open the corpus page.
    try:
        from .relevance import score_late_records  # lazy: relevance is loaded after this module
        _did["late_scoring"] = len(score_late_records())
    except Exception as _lse:                     # noqa: BLE001 - never blocking
        logger.warning(f"BG late records: {_lse}")

    # ── 1 bis. LES TEXTES INTÉGRAUX EN ATTENTE SUR UNE ERREUR ─────────────────
    # Une erreur ne compte qu'espacée de la précédente : après une panne, l'article
    # pertinent attend son texte. Son délai passé, il est redemandé ici (réseau seulement),
    # puis lu une fois par l'extraction du scénario (au plus une fois par
    # FULLTEXT_FOLLOW_UP_EVERY_S).
    try:
        from .pipeline import follow_up_fulltext_errors  # lazy: pipeline is loaded after this module
        follow_up_fulltext_errors()
    except Exception as _fue:                     # noqa: BLE001 - jamais bloquant
        logger.warning(f"BG relance des textes intégraux en erreur: {_fue}")
    # The relevant papers whose full text no step has looked for (they became relevant after the
    # review's pipeline ran): a few per pass, in a thread of its own (FULLTEXT_BACKFILL_EVERY_S).
    try:
        from .pipeline import backfill_never_looked_fulltexts  # lazy, as above
        _did["fulltext_backfill"] = int(backfill_never_looked_fulltexts().get("started") or 0)
    except Exception as _fbe:                     # noqa: BLE001 - never blocking
        logger.warning(f"BG full texts never looked for: {_fbe}")

    # ── 1 ter. LES EXTRACTIONS DEMANDÉES ET PAS FINIES ────────────────────────
    # Un clic « Extraire » est mené à son terme : un passage arrêté par le plafond, le
    # frein, une panne ou un redémarrage, ou qui a laissé des articles en échec, reprend
    # ici quand sa cause est levée (au plus une fois par EXTRACTION_RESUME_EVERY_S).
    try:
        from .extraction import resume_requested_extractions  # lazy: extraction is loaded after this module
        _did["extractions_resumed"] = int(resume_requested_extractions().get("started") or 0)
    except Exception as _ree:                     # noqa: BLE001 - jamais bloquant
        logger.warning(f"BG reprise des extractions demandées: {_ree}")
    # A review's own extraction template, filled to its end the same way (api/extraction_templates.py).
    try:
        from .extraction_templates import resume_requested_template_runs  # lazy, as above
        _did["template_runs_resumed"] = int(resume_requested_template_runs().get("started") or 0)
    except Exception as _rtr:                     # noqa: BLE001 - jamais bloquant
        logger.warning(f"BG reprise des modèles d'extraction demandés: {_rtr}")
    # The concept annotation someone asked for, carried to its end the same way.
    try:
        from .knowledge_graph import resume_requested_concept_passes  # lazy, as above
        _did["concept_passes_resumed"] = int(resume_requested_concept_passes().get("started") or 0)
    except Exception as _rcp:                     # noqa: BLE001 - jamais bloquant
        logger.warning(f"BG reprise des annotations de concepts demandées: {_rcp}")
    # The study card someone asked for, carried to its end the same way.
    try:
        from .study_card import resume_requested_card_passes  # lazy, as above
        _did["card_passes_resumed"] = int(resume_requested_card_passes().get("started") or 0)
    except Exception as _rsc:                     # noqa: BLE001 - jamais bloquant
        logger.warning(f"BG reprise des fiches d'étude demandées: {_rsc}")

    # The risk-of-bias pass someone asked for, carried to its end the same way.
    try:
        from .risk_of_bias import resume_requested_rob_passes  # lazy, as above
        _did["rob_passes_resumed"] = int(resume_requested_rob_passes().get("started") or 0)
    except Exception as _rrb:                     # noqa: BLE001 - jamais bloquant
        logger.warning(f"BG reprise des évaluations du risque de biais demandées: {_rrb}")

    # ── 2. EMBEDDING ──────────────────────────────────────────────────────────
    # On embède TOUS les chunks standard sans embedding - y compris le title_abstract des
    # docs à texte intégral : le résumé sert de vecteur représentatif CONSTANT au
    # clustering (même base pour chaque document) pour un coût négligeable. Lus par
    # l'index partiel `ix_doc_chunk_unembedded`, dans son ordre.
    _worker_note(phase="embedding")
    with engine.connect() as _conn:
        _chunks = _conn.execute(text(background_embedding_sql()),
                                {"lim": _EMBED_BATCH}).mappings().fetchall()

    # La pause lue est celle de l'embedding : un modèle de chat refusé (403, 404) ne
    # l'arrête pas, et un modèle d'embedding refusé n'arrête pas le PICO.
    if _chunks and _openai_pause_reason("embedding") is None:
        try:
            _emb_done, _failed = _embed_chunks_resilient(_client, list(_chunks))
        except EmbeddingStopped as _stop:
            # Quota, panne, configuration : rien n'est compté aux morceaux ; la pause est
            # celle de la règle commune, et le cycle suivant réessaie.
            _pause_after_llm_error(_stop.cause, role="embedding")
            _emb_done, _failed = _stop.embedded, _stop.failed
        if _failed:
            # Chunks refusés par l'API (hors quota) : incrémenter le compteur pour les
            # sortir de la file après 3 essais (sinon « en attente » éternel + lot
            # ré-échoué à chaque cycle).
            with engine.begin() as _cu:
                _cu.execute(
                    text("UPDATE document_chunk SET embedding_attempts = "
                         "COALESCE(embedding_attempts,0)+1 WHERE id IN :ids")
                    .bindparams(bindparam("ids", expanding=True)),
                    {"ids": _failed},
                )
        _did["embedded"], _did["embed_failed"] = int(_emb_done or 0), len(_failed or [])
        if _emb_done:
            logger.info(f"BG worker: {_emb_done} chunks embedded.")

    # ── 3. PICO ───────────────────────────────────────────────────────────────
    _worker_note(phase="pico")
    # Les fiches à écrire d'abord, sans plafond ; puis les fiches déjà bonnes à relire dans un
    # texte intégral arrivé depuis, au rythme de PICO_FULLTEXT_REREADS_PER_HOUR. Les deux
    # moitiés refont le lot « all » de background_pico_sql, sans se recouvrir.
    _room = pico_reread_room()
    _did["pico_rereads_room"] = _room
    with engine.connect() as _conn:
        _pico_rows = _conn.execute(text(background_pico_sql("cards")), {
            "lim": _PICO_BATCH,
        }).mappings().fetchall()
        _reread_lim = min(_PICO_BATCH - len(_pico_rows), _room)
        _reread_rows = (_conn.execute(text(background_pico_sql("rereads")), {"lim": _reread_lim})
                        .mappings().fetchall() if _reread_lim > 0 else [])
        # Plus rien à écrire, et des relectures qui attendent leur tour : « held », pas
        # « nothing_to_do », pour que le moniteur ne dise pas le travail fini.
        _held = (not _pico_rows and _room <= 0 and bool(
            _conn.execute(text(background_pico_sql("rereads")), {"lim": 1}).fetchall()))

    # Coupe-circuit : PICO_AUTOEXTRACT_ENABLED=0 dans /etc/literev-api.env, ou l'interrupteur
    # du panneau d'administration (runtime_settings, lu à chaque cycle, sans redémarrage), met
    # en pause l'extraction PICO automatique sans toucher au code - utile pour stopper net la
    # dépense OpenAI.
    _reread_ids = {int(r["id"]) for r in _reread_rows}
    _pico_rows = list(_pico_rows) + list(_reread_rows)
    _pico_enabled = bool(_runtime_settings.value("PICO_AUTOEXTRACT_ENABLED"))
    _did["pico"] = ("disabled" if not _pico_enabled else "paused" if _openai_pause_reason("bulk") is not None
                    else "held" if _held else "nothing_to_do" if not _pico_rows else "ran")
    if _pico_rows and _pico_enabled and _openai_pause_reason("bulk") is None:
        # Réservés le temps du cycle : l'étape PICO d'un pipeline qui tourne en même
        # temps laisse ces articles au worker, et réciproquement.
        from .enrichment import claim_pico_rows, release_pico_rows
        _mine = claim_pico_rows(_pico_rows)
        _rereads = sum(1 for r in _mine if int(r["id"]) in _reread_ids)
        spend_reread_room(_rereads)
        _did["pico_rereads"] = _rereads
        _pico_done = 0
        try:
            with _TPE(max_workers=_PICO_WORKERS) as _pool:
                _futs = {_pool.submit(_extract_pico_one, r, _client): r["id"] for r in _mine}
                for _f in _futs:
                    if _f.result() is not None:
                        _pico_done += 1
        finally:
            release_pico_rows(_mine)
        _did["pico_done"] = _pico_done
        if _pico_done:
            logger.info(f"BG worker: {_pico_done} PICO extracted.")
    return _did


def _background_enrichment_worker() -> None:
    """Le worker d'enrichissement : un `_enrichment_cycle` toutes les _CYCLE_SLEEP secondes,
    pour toujours. Une erreur d'un cycle est journalisée, le suivant repart. Il tient son
    état à jour pour le moniteur d'administration (`_worker_note`) : le début du cycle, puis
    à sa fin ce qu'il a fait (`last_cycle`) et la pause de l'un des rôles qu'il appelle."""
    import time as _time
    logger.info("Background enrichment worker started (abstract backfill + embedding + PICO).")
    _worker_note(running=True, phase="starting")
    while True:
        _did = _new_cycle_record()
        _worker_note(phase="cycle", cycle_started_at=_time.time())
        try:
            _enrichment_cycle(_did)
        except Exception as _we:
            logger.error(f"BG enrichment worker error: {_we}")
            _did["error"] = redact_keys(_we)[:200]
        # Sans clé OpenAI, le cycle s'est arrêté après le backfill gratuit : la phase le dit
        # jusqu'au cycle suivant.
        _worker_note(phase="sleeping" if _did.get("pico") != "no_openai_key" else "no_openai_key",
                     cycle_ended_at=_time.time(), last_cycle=_did, pause=openai_pause_summary(_WORKER_ROLES))
        _time.sleep(_CYCLE_SLEEP)


def startup_event() -> None:
    """Le démarrage de l'API, lancé par le `lifespan` de l'application (api/core.py) avant
    la première requête. Il était branché sur `@app.on_event("startup")`, que FastAPI
    déprécie (audit A4-08). Les tables, colonnes et index que lit une requête ne sont PAS
    créés ici : ils le sont à l'import des modules (`ensure_startup_schema`, en bas de ce
    fichier), avant même que le serveur écoute. Ici : le caviardage des clés, la vérification
    de la base, les index de performance et les workers en arrière-plan, la relance de ce
    qu'un redémarrage a coupé."""
    from .model_training import _seed_demo_scenarios  # lazy: model_training is loaded after this module
    # Les handlers du serveur (uvicorn) sont tous posés à cet instant : le caviardage des
    # clés les couvre, traces comprises, et non plus le seul logger de l'API.
    install_log_redaction()
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    logger.info("Database connection OK")

    # Index de performance (B-tree + ANN pgvector) : en arrière-plan pour ne pas
    # retarder le démarrage / le health check ; idempotent et sans effet de bord
    # en cas d'échec (au pire, on reste sur le comportement actuel).
    try:
        import threading as _perf_threading
        _perf_threading.Thread(
            target=_ensure_performance_indexes, daemon=True, name="ensure-perf-indexes"
        ).start()
    except Exception as _e:
        logger.warning(f"spawn _ensure_performance_indexes: {_e}")

    # Préchauffage d'HDBSCAN (en arrière-plan). UMAP n'est plus préchauffé dans l'API : il
    # tourne dans un processus à part, qui compile ses noyaux (WP-19).
    # WARM_ON_STARTUP=0 pour désactiver (tests, CI).
    if _startup_flag("WARM_ON_STARTUP"):
        try:
            import threading as _warm_threading
            _warm_threading.Thread(target=_warm_clustering_kernels, daemon=True, name="warm-umap").start()
        except Exception as _e:
            logger.warning(f"spawn warm-up: {_e}")

    # Recherche plein texte : remplissage initial puis rafraîchissement de
    # document_search en arrière-plan (cf. lexical_search.py). Tant que le remplissage
    # n'est pas COMPLET, la recherche booléenne reste sur le chemin LIKE.
    # LEXICAL_WORKER_ON_STARTUP=0 pour désactiver (tests : un test qui passe par le cycle de
    # vie de l'app laissait tourner le worker pour toute la session, en course avec les tests
    # qui appellent refresh_once eux-mêmes).
    if _startup_flag("LEXICAL_WORKER_ON_STARTUP"):
        try:
            _lex.start_worker()
        except Exception as _e:
            logger.warning(f"spawn document_search worker: {_e}")

    # The "reports a parameter" flag of the documents that have none yet, or one of an
    # older regex (api/param_terms.py): in the background, by batches. Until a document
    # has its flag, the threshold curve and the candidate scan read its text instead.
    try:
        start_param_terms_backfill()
    except Exception as _e:
        logger.warning(f"spawn document_param_terms backfill: {_e}")

    # Scénario de démonstration intégré (dataset RÉEL grippe + modèle entraîné) : rend
    # l'essai « données réelles » visible dans la liste. Idempotent (id stable) et
    # best-effort - en arrière-plan pour ne jamais retarder/casser le démarrage.
    # SEED_DEMO_SCENARIO=0 l'éteint ; supprimé par un utilisateur, il ne revient pas.
    try:
        import threading as _seed_threading
        _seed_threading.Thread(
            target=_seed_demo_scenarios, daemon=True, name="seed-demo"
        ).start()
    except Exception as _e:
        logger.warning(f"spawn _seed_demo_scenarios: {_e}")

    # Les tentatives de texte intégral datées avant que leur issue soit écrite (WP-10) : une
    # issue, UNE fois par base, avant que rien ne lise l'extraction ni ne relance un
    # pipeline. Sans elle, leurs erreurs passaient pour définitives et leurs articles étaient
    # lus depuis le résumé dès le déploiement (cf. pipeline.classify_legacy_fulltext_outcomes).
    try:
        from .pipeline import FULLTEXT_LEGACY_OUTCOME_MIGRATION, classify_legacy_fulltext_outcomes  # lazy
        run_once(FULLTEXT_LEGACY_OUTCOME_MIGRATION, classify_legacy_fulltext_outcomes)
    except Exception as _lfo:                                 # noqa: BLE001 - jamais bloquant
        logger.warning(f"Startup: issues des tentatives de texte intégral: {_lfo}")

    # Pipelines et recherches orphelins : tout ce qui est marqué 'running' ou 'starting' au
    # démarrage est forcément mort (le fil a disparu avec le processus). Ceux des scénarios
    # NEUFS sont relancés en arrière-plan, avec un budget ; ceux des scénarios existants sont
    # marqués interrompus, relançables depuis le scénario : cf. _relaunch_orphans.
    try:
        _relaunch_orphans()
    except Exception as _se:
        logger.error(f"Startup cleanup/relance pipelines orphelins: {_se}")
    # Les entraînements de modèle coupés par le redémarrage : leur ligne reste à `running`
    # sans fil pour la finir ; marquée `interrupted`, pour que le panneau le dise.
    try:
        _n_int = _mark_interrupted_runs()
        if _n_int:
            logger.warning(f"Startup: {_n_int} entraînement(s) de modèle interrompu(s) par le redémarrage.")
    except Exception as _se2:                                 # noqa: BLE001
        logger.warning(f"Startup: marquage des entraînements interrompus: {_se2}")
    # Les articles qu'une extraction de l'ancien processus tenait en cours de lecture : ses
    # appels sont morts avec lui. Rendus en arrière-plan (un parcours de la table), pour que
    # le passage suivant les lise sans attendre que leur prise se périme (un seul worker
    # uvicorn en production : aucun autre processus de cet hôte n'en tient).
    try:
        import threading as _claims_threading
        from .extraction import release_claims_of_this_host  # lazy: extraction is loaded after this module
        _claims_threading.Thread(target=release_claims_of_this_host, daemon=True,
                                 name="release-extraction-claims").start()
    except Exception as _ce:                                  # noqa: BLE001
        logger.warning(f"Startup: claims d'extraction: {_ce}")

    # ── Worker d'enrichissement automatique (résumés + embedding + PICO) ────
    # Tourne en permanence en arrière-plan, un cycle toutes les 30 s : cf. _enrichment_cycle.
    # ENRICHMENT_WORKER_ON_STARTUP=0 le laisse éteint (tests, smoke test, vidéo de démo) : le
    # backfill des résumés, qui n'attend plus de clé OpenAI, interrogerait Europe PMC et
    # réécrirait des résumés derrière leurs assertions.
    if _startup_flag("ENRICHMENT_WORKER_ON_STARTUP"):
        import threading
        threading.Thread(target=_background_enrichment_worker, daemon=True, name="bg-enrichment").start()
        logger.info("Background enrichment worker launched.")


# ─── LE LIEN DOCUMENT ↔ SCÉNARIO ─────────────────────────────────────────────
# Schéma de `article_scenarios` - le lien N-N document ↔ scénario.
#
# Cette table est interrogée PARTOUT (≈100 références) mais AUCUN fichier du dépôt ne la
# créait : ni schema.sql (qui la porte désormais), ni les migrations Alembic (qui se
# contentent de lui AJOUTER des colonnes et se sautent elles-mêmes si la table est absente),
# ni le DDL de démarrage (qui l'ALTER directement). Elle n'existait qu'en production, posée
# historiquement par un script ad hoc. Conséquence : sur une base neuve, l'ALTER échouait et
# faisait annuler la création de `user_scenarios` (cf. _exec_ddl_isolated).
#
# Créée ICI, en tête du DDL de démarrage, avant les colonnes que les blocs suivants lui
# ajoutent (double aveugle, état antérieur, essais de score). Elle l'était par
# api/scenarios.py, qui vient après ce module : sur une base sans schema.sql, ces blocs la
# trouvaient absente, se sautaient en silence, et la table naissait sans leurs colonnes.
#
# Les colonnes sont reconstruites à partir de l'usage RÉEL :
#   • scenario_id / document_id / similarity_score : clé et score de rattachement
#     (confirmés par les deux fixtures de tests d'intégration, qui déclarent explicitement
#     refléter la production, et par les INSERT/UPDATE de l'application) ;
#   • cluster_id / cluster_label / rerank_score : ajoutées par le DDL de démarrage ;
#   • screening_* : migration c8d4e2f1a9b3 ; reviewer_*/kappa_* : migration e2f6a8b3c5d7.
# Les types reprennent ceux de ces migrations, à l'identique.
ARTICLE_SCENARIOS_DDL = """
    CREATE TABLE IF NOT EXISTS article_scenarios (
        scenario_id        TEXT   NOT NULL,
        document_id        BIGINT NOT NULL,
        similarity_score   DOUBLE PRECISION,
        rerank_score       FLOAT,
        cluster_id         INTEGER,
        cluster_label      TEXT,
        screening_status   TEXT,
        screening_reason   TEXT,
        screening_notes    TEXT,
        screened_at        TIMESTAMP,
        reviewer_1_status  VARCHAR(20),
        reviewer_1_reason  TEXT,
        reviewer_2_status  VARCHAR(20),
        reviewer_2_reason  TEXT,
        kappa_resolved     BOOLEAN DEFAULT FALSE,
        kappa_final_status VARCHAR(20),
        assigned_at        TIMESTAMP,
        PRIMARY KEY (scenario_id, document_id)
    )
"""


def _ensure_article_scenarios_table() -> None:
    _exec_ddl_isolated([ARTICLE_SCENARIOS_DDL], "_ensure_article_scenarios_table")


# ─── DOUBLE-AVEUGLE SCREENING + KAPPA DE COHEN ───────────────────────────────

def _ensure_double_blind_columns():
    """Les colonnes du double aveugle : sur la ligne globale (literature_document) et par
    SCÉNARIO (article_scenarios).

    Une instruction par table, CHACUNE dans sa transaction (`_exec_ddl_isolated`) : les deux
    ALTER partageaient un `engine.begin()`, si bien que l'échec du second annulait le premier,
    et ni l'un ni l'autre n'était inscrit dans `schema.ok`, le seul signal qu'un déploiement
    lise. Un échec est désormais isolé ET inscrit."""
    _exec_ddl_isolated([
        """
            ALTER TABLE literature_document
            ADD COLUMN IF NOT EXISTS reviewer_1_status  VARCHAR(20) DEFAULT NULL,
            ADD COLUMN IF NOT EXISTS reviewer_1_reason  TEXT        DEFAULT NULL,
            ADD COLUMN IF NOT EXISTS reviewer_2_status  VARCHAR(20) DEFAULT NULL,
            ADD COLUMN IF NOT EXISTS reviewer_2_reason  TEXT        DEFAULT NULL,
            ADD COLUMN IF NOT EXISTS kappa_resolved     BOOLEAN     DEFAULT FALSE,
            ADD COLUMN IF NOT EXISTS kappa_final_status VARCHAR(20) DEFAULT NULL
        """,
        # Par SCÉNARIO (article_scenarios) : mêmes colonnes, car un document appartenant à
        # plusieurs scénarios doit porter une décision double-aveugle DISTINCTE par scénario
        # (sinon les kappa se contaminent entre scénarios). Miroir de la migration Alembic
        # e2f6a8b3c5d7 (belt-and-suspenders au boot).
        """
            ALTER TABLE article_scenarios
            ADD COLUMN IF NOT EXISTS reviewer_1_status  VARCHAR(20),
            ADD COLUMN IF NOT EXISTS reviewer_1_reason  TEXT,
            ADD COLUMN IF NOT EXISTS reviewer_2_status  VARCHAR(20),
            ADD COLUMN IF NOT EXISTS reviewer_2_reason  TEXT,
            ADD COLUMN IF NOT EXISTS kappa_resolved     BOOLEAN DEFAULT FALSE,
            ADD COLUMN IF NOT EXISTS kappa_final_status VARCHAR(20),
            -- Quand chaque relecteur a voté, et combien de fois il est revenu
            -- dessus : un screening se relit, et une décision se corrige. Sans
            -- l'horodatage, l'historique d'un relecteur n'a pas d'ordre. Lues par le
            -- vote, la correction et l'historique (api/double_blind.py), qui ne les
            -- vérifient plus à chaque appel : elles naissent ici.
            ADD COLUMN IF NOT EXISTS reviewer_1_decided_at TIMESTAMP,
            ADD COLUMN IF NOT EXISTS reviewer_2_decided_at TIMESTAMP,
            ADD COLUMN IF NOT EXISTS reviewer_1_changes INTEGER DEFAULT 0,
            ADD COLUMN IF NOT EXISTS reviewer_2_changes INTEGER DEFAULT 0,
            -- QUI a fait chaque écriture d'un relecteur (WP-39) : l'identifiant de la clé
            -- d'utilisateur (api_users.id), ou 'master' pour la clé maîtresse
            -- (core.actor_of). `screened_by` suit la décision de la revue (le bouton, un
            -- import, un ajout inclus, l'accord des deux relecteurs, un arbitrage) ;
            -- `reviewer_N_by`, le vote de chaque relecteur, derrière son code. NULL : écrit
            -- avant, ou par un travail que personne n'a demandé. Sans valeur par défaut,
            -- l'ajout ne réécrit aucune ligne.
            ADD COLUMN IF NOT EXISTS screened_by   VARCHAR(40),
            ADD COLUMN IF NOT EXISTS reviewer_1_by VARCHAR(40),
            ADD COLUMN IF NOT EXISTS reviewer_2_by VARCHAR(40),
            -- The two votes as they stood when both were first in: the independent judgement
            -- the kappa measures, whatever is corrected once the disagreement is known.
            ADD COLUMN IF NOT EXISTS reviewer_1_first_status VARCHAR(20),
            ADD COLUMN IF NOT EXISTS reviewer_2_first_status VARCHAR(20)
        """,
    ], "_ensure_double_blind_columns")
    logger.info("Colonnes double-aveugle (global + par scénario) vérifiées/créées.")


def _ensure_prior_screening_columns() -> None:
    """De quoi ANNULER un découpage sans détruire ce qu'il a recouvert.

    `undo` réécrivait littéralement 'pending' et NULL. Un article qu'un relecteur avait
    rescapé à la main, puis que le découpage avait exclu, revenait donc « en attente,
    sans motif » : sous le seuil et sans inclusion, il disparaissait du corpus pertinent,
    et le travail du relecteur avec lui. L'état antérieur est maintenant conservé.

    Par `_exec_ddl_isolated` : un échec est inscrit dans `schema.ok` au lieu d'un simple
    avertissement, et la table, créée juste avant (`_ensure_article_scenarios_table`), n'a
    plus à être sondée."""
    _exec_ddl_isolated(["""
        ALTER TABLE article_scenarios
        ADD COLUMN IF NOT EXISTS prior_screening_status VARCHAR(20),
        ADD COLUMN IF NOT EXISTS prior_screening_reason TEXT
    """], "_ensure_prior_screening_columns")
    logger.info("Colonnes d'état antérieur du screening (découpage) vérifiées/créées.")


def _ensure_bulk_screening_column() -> None:
    """The bulk exclusion by a rule that excluded a link (api/bulk_screening.py), so that its
    undo finds exactly its own links. Cleared by any later decision
    (`double_blind._write_ars_screening`), which the undo then leaves alone. Here, before
    every module that writes a decision, and without a default: the ADD rewrites no row."""
    _exec_ddl_isolated(["ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS screening_batch_id BIGINT"],
                       "_ensure_bulk_screening_column")


#: Les migrations de données à passer UNE fois par base, et la date où elles l'ont été.
SCHEMA_MIGRATION_DDL = """CREATE TABLE IF NOT EXISTS schema_migration (
    name       TEXT PRIMARY KEY,
    applied_at TIMESTAMP NOT NULL DEFAULT NOW(),
    detail     TEXT
)"""

#: Le nom sous lequel la recopie des décisions globales est inscrite une fois passée.
ARS_SCREENING_MIGRATION = "ars_screening_from_document"

#: The name under which the drop of the legacy global decision is recorded once done.
LEGACY_SCREENING_DROP = "drop_literature_document_screening_status"

#: Le nom sous lequel la relecture des concepts des articles qui portaient déjà une fiche
#: d'étude est inscrite (`_restale_articles_with_a_card`).
CONCEPTS_READ_THE_CARD_MIGRATION = "document_concepts_read_the_study_card"

#: Ce que le registre inscrit, à sa naissance, pour une migration que l'ancien code passait
#: déjà à chaque démarrage : elle n'y a pas tourné, la base l'avait reçue avant lui.
LEDGER_SEEDED_DETAIL = "déjà passée à chaque démarrage, avant le registre"


def _ensure_migration_ledger() -> bool:
    """Crée le registre `schema_migration` s'il manque. Renvoie s'il vient de naître.

    À sa naissance, il inscrit comme passées, SANS les passer, les migrations que l'ancien
    code passait à CHAQUE démarrage, sur une base qui les a donc déjà reçues. La recopie des
    décisions globales sur les liens (ARS_SCREENING_MIGRATION) a tourné à chaque démarrage
    de toute base qui a des liens : la repasser au premier démarrage du registre la
    recopiait une dernière fois sur les liens créés depuis le démarrage précédent, qui ne
    l'avaient jamais vue, c'est-à-dire le défaut même qu'elle devait clore (audit A4-02).
    Elle ne passe donc que sur une base où `article_scenarios` est vide, où elle ne trouve
    rien à recopier. Création et inscription dans une seule transaction, sous un verrou
    consultatif : deux processus ne créent pas le registre ensemble, et un échec ne laisse
    pas un registre vide, qui passerait la recopie au démarrage suivant."""
    import zlib
    try:
        with engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(:k)"),
                         {"k": zlib.crc32(b"schema_migration")})
            if conn.execute(text("SELECT to_regclass('public.schema_migration')")).scalar():
                return False
            conn.execute(text(SCHEMA_MIGRATION_DDL))
            has_links = bool(
                conn.execute(text("SELECT to_regclass('public.article_scenarios')")).scalar()
                and conn.execute(text("SELECT EXISTS (SELECT 1 FROM article_scenarios)")).scalar())
            if has_links:
                conn.execute(text("INSERT INTO schema_migration (name, detail) VALUES (:n, :d)"),
                             {"n": ARS_SCREENING_MIGRATION, "d": LEDGER_SEEDED_DETAIL})
                logger.info("Registre des migrations créé : la recopie des décisions globales y est "
                            "inscrite sans repasser (elle tournait à chaque démarrage).")
    except Exception:
        # Comme une DDL de `_exec_ddl_isolated` : `schema.ok` le dit, au déploiement.
        _SCHEMA_DDL_FAILURES.append("run_once: registre schema_migration non créé")
        raise
    return True


def run_once(name: str, fn) -> bool:
    """Passe `fn(conn)` UNE fois par base, puis l'inscrit dans `schema_migration`, dans la
    même transaction : une migration qui échoue n'est pas inscrite et repasse au démarrage
    suivant. Un verrou consultatif empêche deux processus de la passer ensemble. Renvoie si
    elle vient de passer. Le registre naît au premier appel (`_ensure_migration_ledger`), qui
    y inscrit d'emblée ce que l'ancien code passait à chaque démarrage."""
    import zlib
    _ensure_migration_ledger()
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(:k)"),
                     {"k": zlib.crc32(f"schema_migration:{name}".encode())})
        if conn.execute(text("SELECT 1 FROM schema_migration WHERE name = :n"), {"n": name}).first():
            return False
        detail = fn(conn)
        conn.execute(text("INSERT INTO schema_migration (name, detail) VALUES (:n, :d)"),
                     {"n": name, "d": None if detail is None else str(detail)[:500]})
    return True


#: Une suppression qui doit rester définitive : un scénario que le démarrage sème (la
#: démonstration) et qu'un utilisateur a supprimé. Gardée dans le même registre que les
#: migrations, sous ce préfixe.
TOMBSTONE_PREFIX = "deleted_seeded_scenario:"


def record_tombstone(conn, scenario_id: str) -> None:
    """Note, dans la transaction de l'appelant, qu'un scénario semé a été supprimé : le
    démarrage ne le sème plus (audit A6-13). Le registre qui manquerait encore naît par
    `_ensure_migration_ledger`, qui y inscrit ce que l'ancien code passait à chaque
    démarrage : né ici d'une simple DDL, il aurait laissé la recopie des décisions globales
    repasser au démarrage suivant sur une base qui a des liens."""
    try:
        _ensure_migration_ledger()
    except Exception as e:                                   # noqa: BLE001 - la DDL ci-dessous en filet
        logger.warning(f"record_tombstone {scenario_id}: registre: {e}")
    conn.execute(text(SCHEMA_MIGRATION_DDL))
    conn.execute(text("INSERT INTO schema_migration (name, detail) VALUES (:n, 'deleted')"
                      " ON CONFLICT (name) DO NOTHING"), {"n": TOMBSTONE_PREFIX + str(scenario_id)})


def has_tombstone(scenario_id: str, conn=None) -> bool:
    """Ce scénario semé a été supprimé par un utilisateur. Sans registre, non."""
    sql = text("SELECT 1 FROM schema_migration WHERE name = :n")
    params = {"n": TOMBSTONE_PREFIX + str(scenario_id)}
    try:
        if conn is not None:
            if not conn.execute(text("SELECT to_regclass('public.schema_migration')")).scalar():
                return False
            return conn.execute(sql, params).first() is not None
        with engine.connect() as c:
            if not c.execute(text("SELECT to_regclass('public.schema_migration')")).scalar():
                return False
            return c.execute(sql, params).first() is not None
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"has_tombstone {scenario_id}: {e}")
        return False


def _backfill_ars_screening_from_document(conn=None) -> int:
    """Recopie UNE FOIS, sur les liens, les décisions qui ne vivaient que globalement.

    Le statut de screening se lisait `COALESCE(ars.screening_status,
    d.screening_status)` : à défaut de décision dans cette revue, la décision prise dans
    une AUTRE. `literature_document` étant partagé, un article exclu dans une revue
    sortait du sous-ensemble pertinent de toutes les autres qui le contiennent, sans
    qu'un seul de leurs écrans ne le dise.

    Les lectures ne regardent plus que le lien. Les décisions antérieures à l'écriture
    par scénario n'existent que sur la ligne globale : sans cette recopie, elles
    seraient silencieusement annulées, et un relecteur verrait ses exclusions revenir.
    On les recopie donc sur les liens EXISTANTS, ce qui ne change rien à ce qui est
    affiché aujourd'hui, et on arrête là : un scénario créé après ce démarrage part de
    liens vierges, donc d'une revue qui n'hérite de rien.

    « On arrête là » n'était pas tenu : la recopie passait à CHAQUE démarrage, et recopiait
    donc les décisions globales, figées depuis, sur les liens des scénarios créés entre deux
    démarrages, qui ne les avaient jamais vues (audit A4-02). Elle passe désormais une fois
    par base, par `run_once` (ARS_SCREENING_MIGRATION), et pas même une fois de plus sur
    une base qui avait déjà des liens à la naissance du registre : elle y est inscrite sans
    passer (`_ensure_migration_ledger`). Sans effet sur une base neuve.
    `conn` : la transaction de `run_once` ; sans elle, une transaction à soi. Renvoie le
    nombre de liens recopiés."""
    if conn is None:
        with engine.begin() as _own:
            return _backfill_ars_screening_from_document(_own)
    if not conn.execute(text("SELECT to_regclass('public.article_scenarios')")).scalar():
        return 0
    # The global column is gone (LEGACY_SCREENING_DROP), or never was on a new database:
    # nothing to copy.
    if not _has_legacy_screening_status(conn):
        return 0
    n = conn.execute(text("""
        UPDATE article_scenarios ars
        SET screening_status = d.screening_status,
            screening_reason = COALESCE(ars.screening_reason, d.screening_reason)
        FROM literature_document d
        WHERE d.id = ars.document_id
          AND ars.screening_status IS NULL
          AND d.screening_status IN ('included', 'excluded')
    """)).rowcount or 0
    if n:
        logger.warning(
            f"Screening par revue : {n} décision(s) recopiée(s) depuis la ligne globale "
            f"du document vers les liens. Les lectures ne regardent plus que le lien, "
            f"donc une décision prise dans une revue ne déplace plus le corpus d'une autre.")
    else:
        logger.info("Screening par revue : aucune décision globale à recopier.")
    return int(n)


def _has_legacy_screening_status(conn) -> bool:
    """Whether `literature_document` still carries the legacy global decision."""
    return bool(conn.execute(text(
        "SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
        "AND table_name = 'literature_document' AND column_name = 'screening_status'")).first())


#: The lock the drop of the legacy column may wait for. `DROP COLUMN` only edits the catalog,
#: but it needs the table to itself: behind a long read it would queue every query of the
#: library behind it. Past this, the drop gives up, is not recorded, and runs at the next start.
LEGACY_SCREENING_DROP_LOCK_TIMEOUT = "5s"


def _drop_legacy_screening_status(conn) -> int:
    """Drops `literature_document.screening_status`, the legacy global screening decision
    (16 December 2026, the owner's decision). A decision lives on the review's link
    (`article_scenarios.screening_status`), the only one any request reads
    (`scenario_store.screening_status_sql`); the global one was copied there once
    (`_backfill_ars_screening_from_document`) and written by nothing since. In production, the
    day of the drop: 7 rows held a decision, each one either already on every link of its
    article that carries one, or on an article in no review. Returns 1 if it dropped the
    column, 0 if there was none (a new database). `conn`: the transaction of `run_once`."""
    if not _has_legacy_screening_status(conn):
        return 0
    conn.execute(text(f"SET LOCAL lock_timeout = '{LEGACY_SCREENING_DROP_LOCK_TIMEOUT}'"))
    conn.execute(text("ALTER TABLE literature_document DROP COLUMN IF EXISTS screening_status"))
    logger.warning("literature_document.screening_status (the legacy global decision) dropped: "
                   "a decision lives on the review's link only.")
    return 1


def _ensure_dedup_columns():
    """Colonne title_norm (titre normalisé) pour la déduplication inter-sources par
    TITRE - en complément du DOI, afin de capter les doublons SANS DOI (préprints,
    essais) ou dont le DOI diffère d'une source à l'autre. L'ALTER est instantané ; le
    rattrapage des lignes existantes (s'il y en a) et l'index se font en arrière-plan
    (_ensure_performance_indexes).

    Une instruction par transaction (`_exec_ddl_isolated`) : les quatre partageaient un
    `engine.begin()`, l'échec de l'une annulait les autres, et rien n'était inscrit dans
    `schema.ok`."""
    _exec_ddl_isolated([
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS title_norm TEXT",
        # Colonnes de déduplication historiquement posées par des scripts ad-hoc
        # (scripts/archive/*.sql) - garanties ici pour que TOUTE base (prod comme base
        # reconstruite/CI) porte : `pmid` (renseignée à l'ingest → dédup PMID), et
        # `is_duplicate`/`canonical_id` (marquage + statut de dédup, filtrés par ~20
        # requêtes existantes). ADD COLUMN IF NOT EXISTS : no-op si déjà présentes.
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS pmid TEXT",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS is_duplicate BOOLEAN DEFAULT FALSE",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS canonical_id BIGINT",
    ], "_ensure_dedup_columns")
    logger.info("Colonnes de déduplication (title_norm, pmid, is_duplicate, canonical_id) vérifiées/créées.")


def _ensure_bibliographic_columns():
    """Colonnes bibliographiques / d'affichage historiquement posées par un script ad-hoc
    (scripts/archive/migrate_add_bibliographic_columns.sql) - donc ABSENTES d'une base
    reconstruite depuis schema.sql seul (CI incluse). On les garantit ici pour que le
    détail document enrichi (auteurs / revue / DOI / pays / devis / type d'article) ET les
    requêtes corpus existantes qui les lisent fonctionnent partout. ADD COLUMN IF NOT
    EXISTS : no-op si déjà présentes."""
    stmts = [
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS authors TEXT",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS journal TEXT",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS doi TEXT",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS country TEXT",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS study_design TEXT",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS publication_type TEXT",
        # ── Colonnes de screening / qualité / enrichissement ────────────────────
        # Même situation que ci-dessus : lues par le code (pico_json ≈24 références) mais
        # absentes de schema.sql, donc introuvables sur toute base neuve. La décision
        # globale `screening_status` n'est plus créée : la décision vit sur le lien
        # (article_scenarios), et la colonne héritée est supprimée au démarrage
        # (`_drop_legacy_screening_status`, LEGACY_SCREENING_DROP).
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS screening_reason TEXT",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS screening_notes TEXT",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS screened_at TIMESTAMP",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS pico_json JSONB",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS metadata_json JSONB",
        # Concepts typés normalisés par le LLM (carte des concepts) - une fois par article.
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS concepts_json JSONB",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS citation_count INTEGER",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS quality_score DOUBLE PRECISION",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS keywords TEXT",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS language TEXT",
        # The language as ISO 639-1 and how it is known (api/languages.py): `source` (given
        # by the bibliographic source), `detected` (read in the title and abstract), `none`
        # (neither says); NULL, not classified yet. `language` keeps the source's own words.
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS language_iso VARCHAR(8)",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS language_source VARCHAR(12)",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS sample_size INTEGER",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS open_access BOOLEAN",
        # Lues par de vraies requêtes SQL (SELECT id, title, abstract, has_fulltext… ;
        # UPDATE … SET pico_extracted_at = :ts) et créées nulle part non plus.
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS has_fulltext BOOLEAN DEFAULT FALSE",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS pico_extracted_at TIMESTAMP",
        # Les trois garde-fous anti-boucle des passes de fond. Ils naissaient dans le fil
        # du worker d'enrichissement, après que l'application se mette à servir : une
        # requête qui les lit courait contre ce fil et, sur une base neuve, perdait. Le
        # panneau de complétude lit `pico_attempts` (un article illisible n'est pas une
        # lacune) et échouait ENTIÈREMENT pour cette seule colonne.
        #   abstract_backfill_attempted : ne pas redemander sans fin à Europe PMC le résumé
        #     d'une notice qui n'en a pas, sinon le même lot bloque la file ;
        #   pico_fulltext_attempted : ne ré-extraire le PICO « texte intégral » qu'une fois,
        #     sinon un article dont les morceaux de texte intégral n'ont pas d'extrait
        #     exploitable repasse à chaque cycle de 30 s. Posé quand des morceaux ont été
        #     lus, jamais sur le seul drapeau has_fulltext (enrichment.pico_one) ;
        #   pico_attempts : borner les échecs DÉTERMINISTES (sortie LLM malformée, à
        #     température 0), qui sans cela étaient repayés à chaque cycle.
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS abstract_backfill_attempted BOOLEAN DEFAULT FALSE",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS pico_fulltext_attempted BOOLEAN DEFAULT FALSE",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS pico_attempts INTEGER DEFAULT 0",
        #   metadata_attempts : la passe de métadonnées n'avait pas de compteur, un échec
        #     déterministe était repayé à chaque passage, pour toujours (audit A5-02).
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS metadata_attempts INTEGER DEFAULT 0",
        #   fulltext_checked_at : la date de la dernière tentative de texte intégral, texte
        #     trouvé ou non, reculée pour une erreur afin qu'elle revienne au bout de
        #     `pipeline.FULLTEXT_ERROR_RETRY_S` ; sans elle, chaque passage redemandait
        #     jusqu'à sept services pour un article sans accès ouvert (audit A1-09,
        #     `pipeline.FULLTEXT_RECHECK_AFTER_S`).
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS fulltext_checked_at TIMESTAMP",
        #   fulltext_outcome : l'issue de cette tentative, `stored` (un texte rangé, une dépose
        #     comprise), `not_found` (aucun texte lisible en accès ouvert), `error` (un service
        #     ou le serveur a failli) ou `refused` (une page qui n'était pas l'article,
        #     api/fulltext_check.py) ; fulltext_errors : les erreurs d'affilée ; et
        #     fulltext_refused_reason : pourquoi un texte a été refusé. L'extraction lit une
        #     fois l'article quand cette issue est DÉFINITIVE (`fulltext_settled_sql`), au lieu
        #     de le lire dans son résumé puis de nouveau quand son texte arrive (Cost PR C).
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS fulltext_outcome TEXT",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS fulltext_errors INTEGER DEFAULT 0",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS fulltext_refused_reason TEXT",
    ]
    # Une instruction par transaction : une seule qui échoue ne doit pas faire annuler
    # les précédentes (cf. _exec_ddl_isolated).
    _exec_ddl_isolated(stmts, "_ensure_bibliographic_columns")
    logger.info("Colonnes bibliographiques, de screening et de qualité vérifiées/créées.")


# ── « On détient le texte intégral » : une colonne que la base tient juste ────
# La question « cet article a-t-il un morceau de texte intégral rangé ? » se posait par un
# EXISTS corrélé sur `document_chunk`, dans le worker du PICO, l'extraction, les panneaux et
# les compteurs. Sondé ligne à ligne, il empêchait PostgreSQL de paralléliser ces requêtes :
# la requête du worker passait de 2 à 10 s, le statut global de 1,3 à 5,2 s. La réponse est
# donc rangée sur l'article (`has_fulltext_chunk`), et tenue VRAIE ou FAUSSE par trois
# triggers d'INSTRUCTION sur `document_chunk` (insertion, suppression, mise à jour), avec
# leurs tables de transition, plus un quatrième pour un TRUNCATE.
#
# PostgreSQL refuse une table de transition sur un trigger à liste de colonnes (UPDATE OF
# chunk_type, document_id) et sur un trigger à plusieurs événements : d'où un trigger par
# événement, et celui de la mise à jour, sans liste de colonnes, sort aussitôt quand ni le
# type ni le document d'aucun morceau n'a changé (une mise à jour d'embedding : +0,024 ms).
#
# Concurrence : la recompte verrouille d'abord les articles, dans l'ordre des id, puis compte
# dans une NOUVELLE instruction (un nouvel instantané en READ COMMITTED, la fonction étant
# VOLATILE) ; l'insertion verrouille aussi. Une insertion et une suppression concurrentes sur
# le même article ne peuvent donc pas laisser un FAUX derrière un morceau validé.
FULLTEXT_FLAG_MIGRATION = "fulltext_chunk_flag_v1"
FULLTEXT_FLAG_BATCH = 5000
FULLTEXT_FLAG_TRIGGERS = ("trg_fulltext_flag_ins", "trg_fulltext_flag_del",
                          "trg_fulltext_flag_upd", "trg_fulltext_flag_trunc")


def _fulltext_flag_ddl() -> list[str]:
    """Les instructions, idempotentes, de la colonne, des fonctions et des triggers. Pur."""
    from .scenario_store import FULLTEXT_CHUNK_TYPES
    types = ", ".join(f"'{t}'" for t in FULLTEXT_CHUNK_TYPES)
    held = (f"EXISTS (SELECT 1 FROM document_chunk _c WHERE _c.document_id = d.id"
            f" AND _c.chunk_type IN ({types}))")
    changed = ("(o.chunk_type IS DISTINCT FROM n.chunk_type OR o.document_id IS DISTINCT FROM n.document_id)"
               f" AND (o.chunk_type IN ({types}) OR n.chunk_type IN ({types}))")

    def trigger(name: str, event: str, ref: str, fn: str) -> str:
        return f"""
        DO $$
        BEGIN
            IF to_regclass('document_chunk') IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM pg_trigger t
                               WHERE t.tgname = '{name}' AND t.tgrelid = to_regclass('document_chunk')) THEN
                CREATE TRIGGER {name} AFTER {event} ON document_chunk
                    {ref} FOR EACH STATEMENT EXECUTE PROCEDURE {fn}();
            END IF;
        END
        $$
        """
    return [
        # Un défaut constant : un changement du seul catalogue (PostgreSQL 11 et suivants).
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS has_fulltext_chunk BOOLEAN NOT NULL DEFAULT FALSE",
        f"""
        CREATE OR REPLACE FUNCTION literev_fulltext_flag_refresh(p_ids BIGINT[]) RETURNS VOID
        LANGUAGE plpgsql VOLATILE AS $$
        BEGIN
            IF p_ids IS NULL OR cardinality(p_ids) = 0 THEN
                RETURN;
            END IF;
            -- D'abord les verrous, dans l'ordre des id ; puis le compte, dans une nouvelle
            -- instruction, qui voit les morceaux validés par qui tenait le verrou.
            PERFORM 1 FROM literature_document WHERE id = ANY(p_ids) ORDER BY id FOR NO KEY UPDATE;
            UPDATE literature_document d SET has_fulltext_chunk = NOT d.has_fulltext_chunk
             WHERE d.id = ANY(p_ids) AND d.has_fulltext_chunk IS DISTINCT FROM {held};
        END
        $$
        """,
        f"""
        CREATE OR REPLACE FUNCTION literev_fulltext_flag_ins() RETURNS TRIGGER
        LANGUAGE plpgsql AS $$
        DECLARE
            v_ids BIGINT[];
        BEGIN
            SELECT array_agg(DISTINCT document_id ORDER BY document_id) INTO v_ids
              FROM new_rows WHERE chunk_type IN ({types});
            IF v_ids IS NULL THEN
                RETURN NULL;                           -- des résumés : rien à tenir
            END IF;
            -- Une insertion ne peut qu'allumer le drapeau ; elle verrouille quand même, pour
            -- qu'une recompte concurrente l'attende et voie ce morceau.
            PERFORM 1 FROM literature_document WHERE id = ANY(v_ids) ORDER BY id FOR NO KEY UPDATE;
            UPDATE literature_document SET has_fulltext_chunk = TRUE
             WHERE id = ANY(v_ids) AND NOT has_fulltext_chunk;
            RETURN NULL;
        END
        $$
        """,
        f"""
        CREATE OR REPLACE FUNCTION literev_fulltext_flag_del() RETURNS TRIGGER
        LANGUAGE plpgsql AS $$
        DECLARE
            v_ids BIGINT[];
        BEGIN
            SELECT array_agg(DISTINCT document_id ORDER BY document_id) INTO v_ids
              FROM old_rows WHERE chunk_type IN ({types});
            IF v_ids IS NOT NULL THEN
                PERFORM literev_fulltext_flag_refresh(v_ids);
            END IF;
            RETURN NULL;
        END
        $$
        """,
        f"""
        CREATE OR REPLACE FUNCTION literev_fulltext_flag_upd() RETURNS TRIGGER
        LANGUAGE plpgsql AS $$
        DECLARE
            v_ids BIGINT[];
        BEGIN
            SELECT array_agg(DISTINCT x ORDER BY x) INTO v_ids FROM (
                SELECT o.document_id AS x FROM old_rows o JOIN new_rows n ON n.id = o.id WHERE {changed}
                UNION
                SELECT n.document_id FROM old_rows o JOIN new_rows n ON n.id = o.id WHERE {changed}
            ) s;
            IF v_ids IS NOT NULL THEN
                PERFORM literev_fulltext_flag_refresh(v_ids);
            END IF;
            RETURN NULL;
        END
        $$
        """,
        """
        CREATE OR REPLACE FUNCTION literev_fulltext_flag_trunc() RETURNS TRIGGER
        LANGUAGE plpgsql AS $$
        BEGIN
            UPDATE literature_document SET has_fulltext_chunk = FALSE WHERE has_fulltext_chunk;
            RETURN NULL;
        END
        $$
        """,
        trigger("trg_fulltext_flag_ins", "INSERT", "REFERENCING NEW TABLE AS new_rows", "literev_fulltext_flag_ins"),
        trigger("trg_fulltext_flag_del", "DELETE", "REFERENCING OLD TABLE AS old_rows", "literev_fulltext_flag_del"),
        trigger("trg_fulltext_flag_upd", "UPDATE", "REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows",
                "literev_fulltext_flag_upd"),
        trigger("trg_fulltext_flag_trunc", "TRUNCATE", "", "literev_fulltext_flag_trunc"),
    ]


def reconcile_fulltext_chunk_flag(full: bool = True, batch: int = FULLTEXT_FLAG_BATCH) -> dict[str, int]:
    """Met le drapeau d'accord avec les morceaux rangés, APRÈS que les triggers existent :
    VRAI pour chaque article qui détient un morceau de texte intégral, par lots de `batch`
    articles chacun dans sa transaction, puis (`full`) FAUX pour chaque article marqué qui
    n'en détient plus. Idempotent : le premier démarrage fait le travail, les suivants ne
    changent aucune ligne ; il répare aussi une dérive (un morceau écrit sans trigger).

    Le passage FAUX parcourt la table des articles : il est fait au premier démarrage (la
    migration `fulltext_chunk_flag_v1` n'est pas inscrite) et par les tests, non à chaque
    démarrage, où les triggers tiennent la colonne depuis le premier. Rend
    {"set_true", "set_false", "documents"}."""
    from .scenario_store import FULLTEXT_CHUNK_TYPES
    types = ", ".join(f"'{t}'" for t in FULLTEXT_CHUNK_TYPES)
    out = {"set_true": 0, "set_false": 0, "documents": 0}
    with engine.connect() as c:
        if not c.execute(text("SELECT to_regclass('document_chunk') IS NOT NULL"
                              " AND to_regclass('literature_document') IS NOT NULL")).scalar():
            return out
        ids = [int(r[0]) for r in c.execute(text(
            f"SELECT DISTINCT document_id FROM document_chunk WHERE chunk_type IN ({types})"))]
    out["documents"] = len(ids)
    held = (f"EXISTS (SELECT 1 FROM document_chunk _c WHERE _c.document_id = d.id"
            f" AND _c.chunk_type IN ({types}))")
    for i in range(0, len(ids), max(1, int(batch))):
        with engine.begin() as c:
            out["set_true"] += int(c.execute(text(
                "UPDATE literature_document d SET has_fulltext_chunk = TRUE"
                f" WHERE d.id = ANY(CAST(:ids AS bigint[])) AND NOT d.has_fulltext_chunk AND {held}"),
                {"ids": ids[i:i + batch]}).rowcount or 0)
    if full:
        # Les candidats d'abord ; puis, par lots, les verrous dans l'ordre des id, et le compte
        # dans une NOUVELLE instruction, comme `literev_fulltext_flag_refresh`. Une seule
        # instruction UPDATE ... AND NOT EXISTS revérifiait, après avoir attendu le verrou d'une
        # insertion concurrente, son sous-select dans son instantané d'avant : le morceau que
        # cette insertion venait de valider n'y était pas, et le drapeau tombait à FAUX derrière
        # un texte rangé.
        with engine.connect() as c:
            stale = [int(r[0]) for r in c.execute(text(
                f"SELECT d.id FROM literature_document d WHERE d.has_fulltext_chunk AND NOT {held}"
                f" ORDER BY d.id"))]
        for i in range(0, len(stale), max(1, int(batch))):
            part = stale[i:i + max(1, int(batch))]
            with engine.begin() as c:
                c.execute(text("SELECT 1 FROM literature_document WHERE id = ANY(CAST(:ids AS bigint[]))"
                               " ORDER BY id FOR NO KEY UPDATE"), {"ids": part})
                out["set_false"] += int(c.execute(text(
                    f"UPDATE literature_document d SET has_fulltext_chunk = FALSE"
                    f" WHERE d.id = ANY(CAST(:ids AS bigint[])) AND d.has_fulltext_chunk AND NOT {held}"),
                    {"ids": part}).rowcount or 0)
    return out


def _reconcile_fulltext_flag_quietly() -> None:
    """The drift repair of `has_fulltext_chunk` (the TRUE pass), in a thread of its own, logged
    and never raised."""
    try:
        done = reconcile_fulltext_chunk_flag(full=False)
        if done["set_true"]:
            logger.info(f"has_fulltext_chunk : {done['set_true']} articles marqués après coup, "
                        f"sur {done['documents']} qui détiennent un texte.")
    except Exception as e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"has_fulltext_chunk : mise d'accord de fond impossible ({e})")


def _ensure_fulltext_chunk_flag(full: bool | None = None) -> dict[str, int] | None:
    """La colonne `has_fulltext_chunk`, ses fonctions et ses triggers, puis la mise d'accord
    (`reconcile_fulltext_chunk_flag`). Idempotent. `full` : None, le passage FAUX seulement
    tant que la migration n'est pas inscrite, et la mise d'accord en arrière-plan une fois
    qu'elle l'est (`_reconcile_fulltext_flag_quietly`) ; True (les tests), toujours, ici.

    Les triggers ne naissent que si `document_chunk` existe (une base neuve de la CI ne l'a
    pas encore) : rien n'est alors inscrit comme échec dans `schema.ok`, bloquant au
    déploiement. Jamais bloquant ; rend le compte de la mise d'accord, ou None."""
    _exec_ddl_isolated(_fulltext_flag_ddl(), "_ensure_fulltext_chunk_flag")
    try:
        with engine.connect() as c:
            ready = c.execute(text("SELECT to_regclass('document_chunk') IS NOT NULL")).scalar()
        if not ready:
            return None
        if full is None:
            _ensure_migration_ledger()
            with engine.connect() as c:
                full = not c.execute(text("SELECT 1 FROM schema_migration WHERE name = :n"),
                                     {"n": FULLTEXT_FLAG_MIGRATION}).first()
            if not full:
                # The first fill is recorded and the triggers keep the column: the repair of a
                # drift runs behind the startup, not before it. Run before it, its DISTINCT
                # over the chunks (10 s warm) and its batches held every restart; the first
                # fill itself (100,809 articles) kept production at 502 for 14 minutes on
                # 30 October 2026, which the deploy's 180-second wait took for a failure.
                threading.Thread(target=_reconcile_fulltext_flag_quietly, daemon=True,
                                 name="fulltext-flag-reconcile").start()
                return None
        done = reconcile_fulltext_chunk_flag(full=bool(full))
        if full:
            with engine.begin() as c:
                c.execute(text(SCHEMA_MIGRATION_DDL))
                c.execute(text("INSERT INTO schema_migration (name, detail) VALUES (:n, :d)"
                               " ON CONFLICT (name) DO NOTHING"),
                          {"n": FULLTEXT_FLAG_MIGRATION, "d": str(done)[:500]})
        if done["set_true"] or done["set_false"]:
            logger.info(f"has_fulltext_chunk : {done['set_true']} articles marqués, "
                        f"{done['set_false']} démarqués, sur {done['documents']} qui détiennent un texte.")
        return done
    except Exception as e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"_ensure_fulltext_chunk_flag : mise d'accord impossible ({e})")
        return None


def _ensure_scoring_tables():
    """Ce que retiennent les deux scores : la table des balayages de score
    (`scenario_score_pass`) et le vecteur de la question qu'elle garde (audit A3-11), puis
    les deux colonnes d'essais du score sémantique sur le lien (`score_attempts`,
    `score_failed_reason`). api/relevance.py les recréait à la demande : la table à chaque
    lecture ou écriture d'un balayage, et les colonnes après une requête au catalogue à
    chaque lot du repli, deux fois par lot, et dans le statut du rerank que l'interface
    interroge (audit A3-08). Elles naissent ici, une fois, et nulle part ailleurs."""
    stmts = [
        """CREATE TABLE IF NOT EXISTS scenario_score_pass (
            scenario_id VARCHAR(64) NOT NULL,
            kind        VARCHAR(16) NOT NULL,
            query_sha   VARCHAR(40) NOT NULL,
            updated_at  TIMESTAMP NOT NULL DEFAULT NOW(),
            PRIMARY KEY (scenario_id, kind)
        )""",
        # Le vecteur de la question, gardé avec l'empreinte du texte plongé (audit A3-11) :
        # chaque passage complet replongeait la question, et un vecteur à peine différent
        # marquait tous les scores « changés » et déplaçait le corpus.
        "ALTER TABLE scenario_score_pass ADD COLUMN IF NOT EXISTS query_vector TEXT",
        # Même borne que `embedding_attempts`, mais pour le score sémantique d'un article
        # DANS UN SCÉNARIO : un article que l'API d'embedding refuse ou omet n'était compté
        # nulle part, donc il était re-sélectionné à chaque passage, et la carte des scores
        # affichait « 5 en cours… » indéfiniment. Au-delà de SCORE_MAX_ATTEMPTS essais il
        # sort de la sélection automatique, et l'écran dit qu'il n'a PAS pu être scoré.
        "ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS score_attempts INTEGER DEFAULT 0",
        "ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS score_failed_reason TEXT",
    ]
    _exec_ddl_isolated(stmts, "_ensure_scoring_tables")


# ─────────────────────────────────────────────────────────────────────────────
# Tables et colonnes des autres modules, créées ICI au démarrage (WP-17)
# ─────────────────────────────────────────────────────────────────────────────
# Elles naissaient dans leur module : à l'import pour la plupart, chacune avec son propre
# `try`, parfois toutes ses instructions dans une seule transaction ; à la première requête
# pour d'autres (les abonnements aux alertes, à leur premier abonnement seulement), ou à
# CHAQUE requête (l'historique des questions faisait un CREATE TABLE et un CREATE INDEX à
# chaque lecture). Audit A7-47, A7-31, A7-32, A1-25, A6-29, A5-32, A3-08. Elles naissent
# désormais toutes ici, une instruction par transaction (`_exec_ddl_isolated`), un échec
# inscrit dans `schema.ok`, et aucune route n'écrit de DDL : `log_statement = ddl` ne montre
# rien sur un GET.

def _ensure_extraction_columns() -> None:
    """Les colonnes de l'extraction par article, lues aussi par l'assistant, le registre
    des variables et le panneau de complétude (audit A5-32) : elles naissaient à l'import
    d'api/extraction.py, l'un des derniers modules."""
    _exec_ddl_isolated([
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS extraction_json JSONB",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS extraction_at TIMESTAMP",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS extraction_attempts INTEGER DEFAULT 0",
        # Paramètres épidémiologiques extraits PAR ARTICLE. La règle de la maison : le
        # travail par article est mis en cache sur sa ligne (comme pico_json et
        # concepts_json), et seule la réduction est refaite. Cette extraction ne cachait
        # rien et renvoyait au modèle les mêmes résumés à chaque régénération.
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS epi_params_json JSONB",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS epi_params_at TIMESTAMP",
        # Le lien d'accès ouvert rendu par Unpaywall. Il était écrit dans `url` en
        # posant `has_fulltext = true`, sans stocker une ligne de texte : le panneau
        # annonçait « texte intégral récupéré » pour une adresse.
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS oa_url TEXT",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS oa_url_found_at TIMESTAMP",
        # Tentatives d'annotation des concepts. Sans ce compteur, un article qu'aucun
        # passage ne sait annoter restait « manquant » et relançait un passage payant à
        # chaque affichage de la carte des concepts, jusqu'à quarante fois par page.
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS concepts_attempts INTEGER DEFAULT 0",
        # L'article est EN COURS de lecture par un passage (Cost PR C) : un seul appel payé à
        # la fois par article, quels que soient le passage et le scénario. Pris et rendu par
        # `_claim_article` et `_release` (api/extraction.py), ignoré passé
        # EXTRACTION_CLAIM_STALE_S. Sans index : la prise reste une mise à jour HOT, et seul le
        # démarrage parcourt la colonne.
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS extraction_claimed_at TIMESTAMP",
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS extraction_claimed_by TEXT",
        # Les appels de cet article qui ont dépassé leur délai, d'affilée. Un délai dépassé est
        # facturé (la réponse a été écrite, en partie au moins) sans compter de tentative, et
        # l'article revenait à chaque passage : au bout de _MAX_TIMEOUTS, ses tentatives sont
        # épuisées d'un coup, et seul `retry_given_up` le rend.
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS extraction_timeouts INTEGER DEFAULT 0",
        # Why the last call of this article failed (`kind: message`, the message redacted),
        # cleared by a success: the extraction panel lists the failed papers with their reason
        # instead of a bare count (api/extraction.py, `failure_kind`).
        "ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS extraction_error TEXT",
    ], "_ensure_extraction_columns")


# ── The concept table (api/concept_table.py) ─────────────────────────────────
#: The columns of `literature_document` that `knowledge_graph._article_concepts` reads, plus
#: `is_duplicate` (a duplicate keeps no row). A write that changes one of them marks the
#: article's concepts stale, whoever writes it.
CONCEPT_SOURCE_COLUMNS = ("concepts_json", "pico_json", "metadata_json", "keywords", "country",
                          "study_design", "is_duplicate")


def document_concepts_ddl() -> list[str]:
    """The concept table, its state table, their functions and the three triggers on
    `literature_document` that keep the state. Idempotent. No foreign key, as for
    `document_param_terms`: the tables are created whatever exists yet (a fresh database of
    the CI has no `literature_document` at this point, and its triggers then wait for the
    next start), and a delete trigger removes the rows of a deleted article. Pure."""
    changed = " OR ".join(f"OLD.{c} IS DISTINCT FROM NEW.{c}" for c in CONCEPT_SOURCE_COLUMNS)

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
        # One row per (article, concept): the key is `knowledge_graph.concept_index_key`'s,
        # the labels the article's own spelling, the source one of CONCEPT_SOURCES.
        """CREATE TABLE IF NOT EXISTS document_concepts (
               document_id BIGINT NOT NULL,
               type        VARCHAR NOT NULL,
               concept_key VARCHAR NOT NULL,
               label_en    TEXT,
               label_fr    TEXT,
               source      VARCHAR,
               PRIMARY KEY (document_id, type, concept_key)
           )""",
        "CREATE INDEX IF NOT EXISTS ix_document_concepts_type_key ON document_concepts (type, concept_key)",
        # One row per article: are its rows above still those of its columns (`stale`), and
        # by which version of the reading (`concept_table.CONCEPT_TABLE_VERSION`).
        """CREATE TABLE IF NOT EXISTS document_concepts_state (
               document_id BIGINT PRIMARY KEY,
               stale       BOOLEAN NOT NULL DEFAULT TRUE,
               version     INTEGER NOT NULL DEFAULT 0,
               indexed_at  TIMESTAMPTZ
           )""",
        "CREATE INDEX IF NOT EXISTS ix_document_concepts_stale ON document_concepts_state (document_id) WHERE stale",
        # An insert, or a change of a column the reading reads: stale. The row is locked
        # even when it is stale already, so that a pass indexing it meanwhile is waited for
        # and its "indexed" is overwritten by this "stale".
        """
        CREATE OR REPLACE FUNCTION literev_concepts_mark() RETURNS TRIGGER
        LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO document_concepts_state (document_id, stale) VALUES (NEW.id, TRUE)
            ON CONFLICT (document_id) DO UPDATE SET stale = TRUE
                WHERE NOT document_concepts_state.stale;
            RETURN NULL;
        END
        $$
        """,
        # The state first: a pass indexing the article holds its row, so the delete waits for
        # it, then removes the rows that pass wrote (a new statement sees them).
        """
        CREATE OR REPLACE FUNCTION literev_concepts_forget() RETURNS TRIGGER
        LANGUAGE plpgsql AS $$
        BEGIN
            DELETE FROM document_concepts_state WHERE document_id = OLD.id;
            DELETE FROM document_concepts WHERE document_id = OLD.id;
            RETURN NULL;
        END
        $$
        """,
        trigger("trg_concepts_doc_ins", "AFTER INSERT ON literature_document FOR EACH ROW",
                "literev_concepts_mark"),
        trigger("trg_concepts_doc_upd",
                f"AFTER UPDATE OF {', '.join(CONCEPT_SOURCE_COLUMNS)} ON literature_document FOR EACH ROW"
                f" WHEN ({changed})",
                "literev_concepts_mark"),
        trigger("trg_concepts_doc_del", "AFTER DELETE ON literature_document FOR EACH ROW",
                "literev_concepts_forget"),
    ]


def _restale_articles_with_a_card(conn) -> str:
    """The concept reading (api/knowledge_graph, `_article_concepts`) reads the study card
    since the card carries the countries and the setting the metadata pass used to say: the
    articles that held a card before are marked stale ONCE, and the worker reads them again.
    Only them, where a new CONCEPT_TABLE_VERSION would have the whole library read again."""
    ready = conn.execute(text("SELECT to_regclass('document_concepts_state') IS NOT NULL"
                              " AND to_regclass('literature_document') IS NOT NULL")).scalar()
    if not ready:
        return "no table yet"
    n = conn.execute(text("""
        UPDATE document_concepts_state s SET stale = TRUE
        FROM literature_document d
        WHERE d.id = s.document_id AND NOT s.stale
          AND jsonb_typeof(d.pico_json->'study_card') = 'object'
    """)).rowcount
    return f"{int(n or 0)} articles marked stale"


def _restale_articles_with_a_card_quietly() -> None:
    try:
        run_once(CONCEPTS_READ_THE_CARD_MIGRATION, _restale_articles_with_a_card)
    except Exception as e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"_restale_articles_with_a_card: {e}")


def _ensure_document_concepts() -> None:
    """The concept table and what keeps it (`document_concepts_ddl`), after every column its
    triggers watch exists (`_ensure_dedup_columns`, `_ensure_bibliographic_columns`)."""
    _exec_ddl_isolated(document_concepts_ddl(), "_ensure_document_concepts")


def scenario_concept_synonyms_ddl() -> list[str]:
    """The synonyms a reviewer merged for ONE scenario (api/concept_table.py): `from_key` of
    `type` is read as `to_key` in every read of that scenario's concepts, nowhere else. Flat:
    a `to_key` is never itself a `from_key` of the same scenario and type (the merge route
    keeps it so), so a read resolves a key in one join, never a chain. No CHECK on
    `from_key <> to_key`: the route refuses it, and the table stays writable by the generic
    fixtures of the tests. Idempotent. Pure."""
    return [
        """CREATE TABLE IF NOT EXISTS scenario_concept_synonyms (
               scenario_id VARCHAR NOT NULL,
               type        VARCHAR NOT NULL,
               from_key    VARCHAR NOT NULL,
               to_key      VARCHAR NOT NULL,
               created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
               created_by  VARCHAR,
               PRIMARY KEY (scenario_id, type, from_key)
           )""",
    ]


def _ensure_scenario_concept_synonyms() -> None:
    """The per-scenario synonyms of the concepts (`scenario_concept_synonyms_ddl`)."""
    _exec_ddl_isolated(scenario_concept_synonyms_ddl(), "_ensure_scenario_concept_synonyms")


def _ensure_scenario_settings_table():
    """Table pour stocker les paramètres par scénario (seuil, etc.). Elle naissait à l'import
    d'api/relevance.py ; elle naît ici, AVANT les colonnes que d'autres modules lui ajoutent
    (`_ensure_spec_proposal_columns`, `_ensure_codebook_column`).

    `similarity_threshold` n'a PLUS de valeur par défaut : la DDL écrivait 0.45 dans toute
    ligne créée pour une autre raison (cache de visualisation, seuil de rerank, découpage),
    si bien que « jamais choisi » se lisait « choisi 0.45 », et qu'un changement du seuil
    de départ n'aurait jamais atteint ces scénarios. Rien n'est stocké tant qu'une personne
    n'a pas réglé le seuil, et `similarity_threshold_set_at` date ce réglage (cf.
    scenario_store.threshold_chosen_sql)."""
    _exec_ddl_isolated([
        """
            CREATE TABLE IF NOT EXISTS scenario_settings (
                scenario_id     VARCHAR(80) PRIMARY KEY,
                similarity_threshold FLOAT,
                rerank_threshold     FLOAT DEFAULT 0,
                evidence_brief_json  JSONB DEFAULT NULL,
                brief_generated_at   TIMESTAMP DEFAULT NULL,
                variables_json       JSONB DEFAULT NULL,
                variables_validated  BOOLEAN DEFAULT FALSE,
                variables_generated_at TIMESTAMP DEFAULT NULL,
                updated_at           TIMESTAMP DEFAULT NOW()
            )
        """,
        # Ajoutée après coup : la table existe déjà en production, donc le CREATE ci-dessus
        # ne la crée pas et la colonne doit être posée séparément. NULL vaut 0, soit la
        # porte d'avant, pour tous les scénarios déjà là.
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS rerank_threshold FLOAT DEFAULT 0",
        # Idempotent : sans défaut, DROP DEFAULT ne fait rien.
        "ALTER TABLE scenario_settings ALTER COLUMN similarity_threshold DROP DEFAULT",
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS similarity_threshold_set_at TIMESTAMP",
        # La date du dernier mouvement du sous-ensemble pertinent. Aucune autre date ne
        # bouge quand une passe de scoring écrit un score, si bien qu'un résultat payé
        # (clustering, carte des concepts, actions) serait servi comme neuf après un
        # mouvement que personne n'a vu passer. Cf. `mark_corpus_moved`.
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS corpus_moved_at TIMESTAMP",
        # La date du dernier constat que le spec actif est TOUJOURS celui de ce corpus (son
        # évidence n'a pas bougé, cf. `variables._confirm_spec_is_current`). À part de
        # `variables_generated_at`, qui reste la date d'écriture ou de validation du spec :
        # l'onglet Variables l'affiche comme « validé par un relecteur humain le », et la
        # réécrire à chaque réutilisation datait une validation que personne n'avait faite.
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS variables_confirmed_at TIMESTAMP",
        # La taille de l'échantillon d'audit du double aveugle, pris sous le seuil (0 = éteint).
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS double_blind_below_sample INTEGER DEFAULT 0",
        # Le dernier passage d'extraction : son départ et sa fin. Un départ sans fin, sans
        # job en mémoire, dit qu'un redémarrage l'a coupé (cf. api/extraction.py).
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS extraction_started_at TIMESTAMP",
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS extraction_finished_at TIMESTAMP",
        # An extraction someone ASKED for and that is not finished: the request, why its last
        # pass stopped and when it resumes by itself (api/extraction.py,
        # `resume_requested_extractions`). The job lives in memory: without this, a restart,
        # the daily cost ceiling or a provider outage left the rest to a second click.
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS extraction_request JSONB",
        # The same for the concept annotation someone asked for (api/knowledge_graph.py,
        # `resume_requested_concept_passes`).
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS concept_request JSONB",
        # And for the study card's catch-up pass (api/study_card.py, `resume_requested_card_passes`).
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS study_card_request JSONB",
        # The analysis settings of the review (api/pooling.py, `analysis_settings`): which
        # rows the pooled estimates rest on and the minimum number of studies. One place, so
        # the panel, the evidence brief, the extraction report and the exports agree.
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS analysis_json JSONB",
        # The risk-of-bias pass someone asked for, carried to its end after a restart, the
        # daily ceiling or a provider outage (api/risk_of_bias.py), as the extraction is.
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS rob_request JSONB",
        # La question de scoring changée sur un corpus déjà scoré : l'empreinte de la NOUVELLE
        # (celle qu'un balayage complet doit enregistrer) et l'heure du changement. Tant
        # qu'aucun balayage ne l'a enregistrée, les scores répondent à l'ancienne, et
        # l'extraction ne paie rien (`scenario_store.scores_stale_sql`, `mark_scoring_question`).
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS scores_question_sha VARCHAR(40)",
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS scores_stale_since TIMESTAMP",
        # When a reviewer declared that the relevance threshold IS the title and abstract
        # screening (api/scenario_store.py, `screening_by_threshold_at`): NULL while the
        # records are to be screened by hand.
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS screening_by_threshold_at TIMESTAMP",
        # Who chose the threshold and who declared it the screening (`actor_of`: a user id or
        # "master"): PRISMA names the automation tool's exclusions with them. NULL for a
        # choice made before these columns, which PRISMA then dates without a name.
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS similarity_threshold_set_by VARCHAR(40)",
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS screening_by_threshold_by VARCHAR(40)",
    ], "_ensure_scenario_settings_table")
    logger.info("Table scenario_settings vérifiée/créée.")


def _ensure_spec_proposal_columns():
    """Les colonnes de `scenario_settings` que posait api/model_spec.py à son import, toutes
    dans UNE transaction (audit A6-29) : le spec en attente de validation, les actions, les
    caches de visualisation, le portrait et le rapport narratif."""
    _exec_ddl_isolated([
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS variables_proposal_json JSONB",
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS proposal_generated_at TIMESTAMP",
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS recommended_actions_json JSONB",
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS actions_generated_at TIMESTAMP",
        # Langue des actions en cache : on régénère quand l'UI change de langue.
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS recommended_actions_lang VARCHAR(8)",
        # Localisation NON destructive des Variables/Modèle : langue de génération +
        # cache des traductions d'affichage par langue (le spec fonctionnel est intact).
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS variables_lang VARCHAR(8)",
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS variables_i18n JSONB",
        # Caches de visualisation persistés en DB (durables, contrairement à /tmp).
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS clustering_json JSONB",
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS clustering_generated_at TIMESTAMP",
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS knowledge_graph_json JSONB",
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS kg_generated_at TIMESTAMP",
        # Carte des concepts (knowledge_graph.py) et projection SEIR par défaut (seir.py) :
        # calculées par le pipeline, servies telles quelles à l'ouverture de l'onglet.
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS concept_graph_json JSONB",
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS concept_graph_generated_at TIMESTAMP",
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS seir_projection_json JSONB",
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS seir_projection_generated_at TIMESTAMP",
        # Série OBSERVÉE (réelle) attachée au modèle SEIR pour superposition + calibration.
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS seir_observed_json JSONB",
        # Le portrait du corpus de l'onglet Preuves : six agrégats sur tout le corpus, dix
        # secondes sur 52 765 articles et quatorze sur 86 716. Il ne change qu'avec le
        # corpus, donc il se calcule une fois (le pipeline le fait) et se sert tel quel.
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS evidence_brief_json JSONB",
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS evidence_brief_at TIMESTAMP",
        # Le brief NARRATIF (écrit par un modèle) a sa propre colonne, parce qu'il n'est
        # pas le portrait ci-dessus. Les deux partageaient `evidence_brief_json`, chacun
        # avec son propre cachet de fraîcheur (`_stamp` pour le portrait,
        # `_corpus_fingerprint` pour le récit), et chaque lecteur jugeait la charge de
        # l'autre invalide : ouvrir l'onglet Preuves recalculait le portrait et ÉCRASAIT
        # le rapport narratif, dont la lecture refuse ensuite de dépenser. Le rapport
        # disparaissait donc à l'ouverture de l'onglet qui devait le montrer.
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS evidence_brief_llm_json JSONB",
        # Qui a tranché le spec en dernier (WP-39) : accepté ou rejeté une proposition, validé
        # ou édité le spec actif ; l'auteur comme `core.actor_of` le dit, la décision et sa date.
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS spec_decided_by VARCHAR(40)",
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS spec_decision VARCHAR(16)",
        "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS spec_decided_at TIMESTAMP",
    ], "_ensure_spec_proposal_columns")
    # Les rapports déjà écrits sont déménagés une fois, AVANT que le premier portrait ne
    # vienne écraser l'ancienne colonne. On les reconnaît à leur cachet
    # (`_corpus_fingerprint`) : un portrait n'en a pas et ne bouge donc pas. Une donnée, pas
    # un objet du schéma : son échec est journalisé sans compter dans `schema.ok`.
    _exec_ddl_isolated(["""
        UPDATE scenario_settings
        SET evidence_brief_llm_json = evidence_brief_json
        WHERE evidence_brief_llm_json IS NULL
          AND jsonb_typeof(evidence_brief_json) = 'object'
          AND evidence_brief_json ? '_corpus_fingerprint'
    """], "_ensure_spec_proposal_columns", record=False)
    logger.info("Colonnes de proposition de spec vérifiées/créées.")


def _ensure_codebook_column() -> None:
    """Le codebook d'un scénario (api/codebook.py)."""
    _exec_ddl_isolated(
        ["ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS codebook_json JSONB",
         # Qui l'a écrit en dernier (WP-39) : une approbation, un import, un modèle chargé,
         # un synonyme, une remise à zéro (`core.actor_of`).
         "ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS codebook_by VARCHAR(40)"],
        "_ensure_codebook_column")


# ── Cache des réponses des sources (par fetcher et par requête), api/pipeline.py ──────
# Une recherche relancée quelques heures après la première redemandait à chaque source
# tout son résultat, jusqu'au plafond par source, pour ne rien insérer (les documents
# étaient déjà en base) : trois minutes de fédération pour rien. On mémorise, par fetcher
# et par requête (requête, filtres, plafond), les documents qu'il a renvoyés quand sa
# pagination est allée au bout sans erreur (cf. pipeline.SOURCE_CACHE_TTL_S). Les deux
# tables naissaient à l'import d'api/pipeline.py, chacune enveloppée deux fois d'un `try`
# (audit A1-25).
def _ensure_source_query_cache() -> None:
    _exec_ddl_isolated([
        """
            CREATE TABLE IF NOT EXISTS source_query_cache (
                fetcher     VARCHAR(40) NOT NULL,
                query_hash  VARCHAR(40) NOT NULL,
                query       TEXT,
                links       JSONB NOT NULL,
                n_records   INTEGER NOT NULL DEFAULT 0,
                fetched_at  TIMESTAMP NOT NULL DEFAULT NOW(),
                PRIMARY KEY (fetcher, query_hash)
            )
        """,
        # Le total que la source avait annoncé, rejoué avec ses liens : sans lui, une
        # recherche servie depuis le cache ne savait plus qu'une source avait été
        # plafonnée, et la carte PRISMA de HPAI_last n'en nommait aucune alors que
        # quatre l'étaient (Europe PMC 1 996 sur 13 810).
        "ALTER TABLE source_query_cache ADD COLUMN IF NOT EXISTS totals JSONB",
        # Ce que la carte doit encore dire d'une réponse rejouée : les tranches d'années
        # de PubMed au-delà de 10 000 notices. Sans elles, la même recherche relancée
        # depuis le cache affichait plus de 10 000 notices PubMed sans dire comment.
        "ALTER TABLE source_query_cache ADD COLUMN IF NOT EXISTS meta JSONB",
    ], "_ensure_source_query_cache")


# ── Où une source COUPÉE par le budget s'était arrêtée de lire ───────────────────────
# Une recherche exhaustive demande à chaque base TOUT ce qu'elle apparie, ce qui ne tient
# pas toujours dans le budget d'une fédération : la source est coupée en route. La position
# de lecture est gardée, par scénario, par source et par requête, et la reprise continue là
# où la précédente s'est arrêtée (cf. pipeline.cursor_action).
# What the databases returned for a scenario's search, round after round of the same
# query (`pipeline._returned_by_databases`): a literature review is made of these records
# (`scenario_store.databases_only`), and a search cut by its budget resumes without losing
# what it had read. One row per record, `native` when a source that applied the real
# boolean returned it (PubMed, Europe PMC).
def _ensure_search_returned_docs() -> None:
    _exec_ddl_isolated(["""
        CREATE TABLE IF NOT EXISTS search_returned_docs (
            scenario_id VARCHAR(64) NOT NULL,
            query_hash  VARCHAR(40) NOT NULL,
            document_id BIGINT NOT NULL,
            native      BOOLEAN NOT NULL DEFAULT FALSE,
            PRIMARY KEY (scenario_id, query_hash, document_id)
        )
    """, "ALTER TABLE search_returned_docs ADD COLUMN IF NOT EXISTS sources TEXT"], "_ensure_search_returned_docs")


def _ensure_source_fetch_cursor() -> None:
    _exec_ddl_isolated(["""
        CREATE TABLE IF NOT EXISTS source_fetch_cursor (
            scenario_id VARCHAR(64) NOT NULL,
            fetcher     VARCHAR(40) NOT NULL,
            query_hash  VARCHAR(40) NOT NULL,
            position    TEXT,
            fetched     BIGINT NOT NULL DEFAULT 0,
            rounds      INTEGER NOT NULL DEFAULT 0,
            updated_at  TIMESTAMP NOT NULL DEFAULT NOW(),
            PRIMARY KEY (scenario_id, fetcher, query_hash)
        )
    """, "ALTER TABLE source_fetch_cursor ADD COLUMN IF NOT EXISTS period VARCHAR(16)"], "_ensure_source_fetch_cursor")


def _ensure_alert_subscriptions_table() -> None:
    """Les abonnements aux alertes email (api/alerts.py). La table n'était créée que par la
    route d'abonnement, à son premier appel : jusque-là la liste des abonnements répondait
    une liste vide en avalant l'erreur, et l'envoi des digests échouait (audit A7-31)."""
    _exec_ddl_isolated(["""
        CREATE TABLE IF NOT EXISTS alert_subscriptions (
            id SERIAL PRIMARY KEY,
            email VARCHAR(255) NOT NULL,
            scenario_id VARCHAR(100) NOT NULL,
            frequency VARCHAR(20) DEFAULT 'weekly',
            created_at TIMESTAMP DEFAULT NOW(),
            last_notified_at TIMESTAMP DEFAULT NULL,
            is_active BOOLEAN DEFAULT TRUE,
            UNIQUE(email, scenario_id)
        )
    """,
        # The subscriber's language ("fr", "en"), sent by the Alerts tab: the digest is written
        # in it, else in the review's (`user_scenarios.pipeline_lang`), else in English. NULL
        # for the subscriptions made before (audit reporting_living-15).
        "ALTER TABLE alert_subscriptions ADD COLUMN IF NOT EXISTS lang VARCHAR(8)",
    ], "_ensure_alert_subscriptions_table")


#: L'historique des questions posées à l'assistant d'un scénario (api/questions.py). Ses
#: quatre routes rejouaient ce CREATE TABLE et ce CREATE INDEX à CHAQUE requête, lecture
#: comprise (audit A7-32).
QUESTION_DDL = (
    """
    CREATE TABLE IF NOT EXISTS scenario_question (
        id            BIGSERIAL PRIMARY KEY,
        scenario_id   VARCHAR(100) NOT NULL,
        question      TEXT NOT NULL,
        answer        TEXT NOT NULL DEFAULT '',
        lang          VARCHAR(8),
        -- La PORTÉE : de quoi la réponse parle. Sans elle, deux réponses au même
        -- libellé ne sont pas comparables, parce qu'elles peuvent porter sur deux
        -- sous-ensembles différents du même scénario.
        threshold     DOUBLE PRECISION,
        scope_json    JSONB,
        -- Les SOURCES réellement citées, et les compteurs affichés sous la réponse.
        sources_json  JSONB,
        papers_used   INTEGER,
        papers_quoted INTEGER,
        digest_complete BOOLEAN DEFAULT FALSE,
        -- Les propositions tirées de la réponse, et leur sort.
        proposals_json JSONB,
        owner_email   VARCHAR(255),
        created_at    TIMESTAMP DEFAULT NOW()
    )
    """,
    "CREATE INDEX IF NOT EXISTS scenario_question_scenario_idx "
    "ON scenario_question (scenario_id, created_at DESC)",
)


def _ensure_question_table() -> None:
    _exec_ddl_isolated(QUESTION_DDL, "_ensure_question_table")


#: Les régions NUTS d'Eurostat, que la géographie de l'extraction résout (api/geography.py).
GEO_NUTS_DDL = ["""CREATE TABLE IF NOT EXISTS geo_nuts (
            code TEXT PRIMARY KEY, level INTEGER NOT NULL, country TEXT NOT NULL, name TEXT NOT NULL,
            alt_name TEXT, source TEXT NOT NULL DEFAULT 'eurostat'
        )"""]


def _ensure_geo_nuts() -> None:
    _exec_ddl_isolated(GEO_NUTS_DDL, "_ensure_geo_nuts")


# ReliefWeb - rapports de situation humanitaires, EN PARALLÈLE des articles
# (api/situation_reports.py). Flux SÉPARÉ, volontairement : table `situation_report`
# distincte, ingestion distincte, budget d'appels distinct. Voir reliefweb_source.py pour le
# pourquoi détaillé.
def _ensure_reliefweb_tables():
    """DDL de démarrage, en doublure de la migration f3a9c1d4e8b2 (convention maison :
    cf. _ensure_dedup_columns). Idempotent. Une instruction par transaction : elles
    partageaient un `engine.begin()`."""
    _exec_ddl_isolated([
        """
            CREATE TABLE IF NOT EXISTS situation_report (
                id SERIAL PRIMARY KEY, rw_id TEXT NOT NULL,
                rw_kind TEXT NOT NULL DEFAULT 'report',
                title TEXT NOT NULL, body TEXT, url TEXT,
                published_at TIMESTAMPTZ, changed_at TIMESTAMPTZ,
                fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                sources JSONB NOT NULL DEFAULT '[]'::jsonb, format TEXT,
                primary_country TEXT, primary_iso3 TEXT,
                countries JSONB NOT NULL DEFAULT '[]'::jsonb, glide TEXT,
                disaster_names JSONB NOT NULL DEFAULT '[]'::jsonb,
                disaster_types JSONB NOT NULL DEFAULT '[]'::jsonb,
                themes JSONB NOT NULL DEFAULT '[]'::jsonb,
                language TEXT, status TEXT,
                credibility DOUBLE PRECISION NOT NULL DEFAULT 0.2,
                title_norm TEXT, series_key TEXT
            )""",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_sitrep_rw ON situation_report (rw_kind, rw_id)",
        "CREATE INDEX IF NOT EXISTS ix_sitrep_published ON situation_report (published_at DESC)",
        "CREATE INDEX IF NOT EXISTS ix_sitrep_iso3 ON situation_report (primary_iso3)",
        "CREATE INDEX IF NOT EXISTS ix_sitrep_glide ON situation_report (glide)",
        "CREATE INDEX IF NOT EXISTS ix_sitrep_series ON situation_report (series_key)",
        """
            CREATE TABLE IF NOT EXISTS situation_report_scenarios (
                id SERIAL PRIMARY KEY,
                report_id INTEGER NOT NULL REFERENCES situation_report(id) ON DELETE CASCADE,
                scenario_id TEXT NOT NULL, relevance DOUBLE PRECISION,
                linked_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )""",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_sitrep_scenario "
        "ON situation_report_scenarios (report_id, scenario_id)",
        "CREATE INDEX IF NOT EXISTS ix_sitrep_scenario_sid ON situation_report_scenarios (scenario_id)",
        """
            CREATE TABLE IF NOT EXISTS reliefweb_quota (
                day DATE PRIMARY KEY, calls_used INTEGER NOT NULL DEFAULT 0
            )""",
    ], "_ensure_reliefweb_tables")
    logger.info("Tables ReliefWeb (situation_report) vérifiées/créées.")


def _ensure_model_dataset_table():
    """Suivi des datasets uploadés par scénario pour l'entraînement du modèle
    (api/model_data.py)."""
    _exec_ddl_isolated([
        """
            CREATE TABLE IF NOT EXISTS scenario_model_dataset (
                id              BIGSERIAL PRIMARY KEY,
                scenario_id     VARCHAR(80) NOT NULL,
                filename        TEXT,
                stored_path     TEXT,
                n_rows          INTEGER,
                n_cols          INTEGER,
                columns_json    JSONB,
                validation_json JSONB,
                is_active       BOOLEAN DEFAULT TRUE,
                created_at      TIMESTAMP DEFAULT NOW()
            )
        """,
        "CREATE INDEX IF NOT EXISTS ix_model_dataset_scenario_active "
        "ON scenario_model_dataset (scenario_id, is_active)",
        # Données SYNTHÉTIQUES de démo (badge « non réel » dans l'UI) vs données réelles.
        "ALTER TABLE scenario_model_dataset ADD COLUMN IF NOT EXISTS is_synthetic BOOLEAN DEFAULT FALSE",
    ], "_ensure_model_dataset_table")
    logger.info("Table scenario_model_dataset vérifiée/créée.")


def _ensure_model_run_table():
    """Les entraînements de modèle d'un scénario (api/model_training.py)."""
    _exec_ddl_isolated([
        """
            CREATE TABLE IF NOT EXISTS scenario_model_run (
                id               BIGSERIAL PRIMARY KEY,
                scenario_id      VARCHAR(80) NOT NULL,
                dataset_id       BIGINT,
                status           VARCHAR(20) DEFAULT 'running',
                family           TEXT,
                task_type        TEXT,
                metric           TEXT,
                metrics_json     JSONB,
                best_params_json JSONB,
                feature_importance_json JSONB,
                summary_json     JSONB,
                artifact_path    TEXT,
                error            TEXT,
                is_active        BOOLEAN DEFAULT FALSE,
                created_at       TIMESTAMP DEFAULT NOW()
            )
        """,
        "CREATE INDEX IF NOT EXISTS ix_model_run_scenario_active "
        "ON scenario_model_run (scenario_id, is_active)",
    ], "_ensure_model_run_table")
    logger.info("Table scenario_model_run vérifiée/créée.")


def _ensure_neighbours_tables() -> None:
    """The nearest neighbours of the articles of a scenario, and the reviewer's word on a pair
    of near-duplicates (api/neighbours.py).

    `article_neighbours`: the `rank`-th nearest article of `document_id` among the articles of
    its scenario, by cosine similarity of their embeddings, computed exactly (no index, no
    sampling) and replaced whole when the article set it was computed on changes. Two graphs
    per scenario (`scope`): over every article of the corpus, and over the relevant subset
    alone (the outliers). `article_neighbours_state` says which set each graph was built on
    (its fingerprint), when, and what it left out. `duplicate_pair_decision`: one row per pair
    a reviewer judged (same record, companion report of the same study, distinct), the pair
    ordered (`document_id` < `other_id`), with what the decision changed so it can be undone."""
    _exec_ddl_isolated([
        """
            CREATE TABLE IF NOT EXISTS article_neighbours (
                scenario_id  VARCHAR(80) NOT NULL,
                scope        VARCHAR(16) NOT NULL,
                document_id  BIGINT NOT NULL,
                neighbour_id BIGINT NOT NULL,
                similarity   DOUBLE PRECISION NOT NULL,
                rank         SMALLINT NOT NULL,
                PRIMARY KEY (scenario_id, scope, document_id, rank)
            )
        """,
        # No second index (by `neighbour_id`): every read reaches a graph by its key, from an
        # article to its neighbours. Offered one, the planner took it, before the statistics
        # of a graph just written existed, for lookups by article, and filtered the whole graph
        # at each one (12 s instead of 10 ms on 3,000 articles).
        """
            CREATE TABLE IF NOT EXISTS article_neighbours_state (
                scenario_id  VARCHAR(80) NOT NULL,
                scope        VARCHAR(16) NOT NULL,
                fingerprint  TEXT NOT NULL,
                k            INTEGER NOT NULL,
                n_articles   INTEGER NOT NULL,
                n_degenerate INTEGER NOT NULL DEFAULT 0,
                built_at     TIMESTAMP NOT NULL DEFAULT NOW(),
                duration_ms  INTEGER,
                PRIMARY KEY (scenario_id, scope)
            )
        """,
        """
            CREATE TABLE IF NOT EXISTS duplicate_pair_decision (
                scenario_id       VARCHAR(80) NOT NULL,
                document_id       BIGINT NOT NULL,
                other_id          BIGINT NOT NULL,
                decision          VARCHAR(16) NOT NULL,
                similarity        DOUBLE PRECISION,
                kept_id           BIGINT,
                prior_status      VARCHAR(20),
                prior_reason      TEXT,
                kept_prior_status VARCHAR(20),
                decided_by        TEXT,
                decided_at        TIMESTAMP NOT NULL DEFAULT NOW(),
                PRIMARY KEY (scenario_id, document_id, other_id)
            )
        """,
    ], "_ensure_neighbours_tables")


def _ensure_risk_of_bias_table() -> None:
    """The appraisal of one study by one review (api/risk_of_bias.py).

    One row per (review, article): the tool chosen for that study, the answer to every
    signalling question with its justification and the sentence of the article that supports
    it, the judgement of each domain, the overall judgement the TOOL'S algorithm gives, and
    the reviewer's override with its reason. The model's proposal and the reviewer's word live
    in the same row, each answer saying who gave it, so nothing a person decided is ever
    rewritten by a later pass (the pass only fills a row that has none)."""
    _exec_ddl_isolated([
        """
            CREATE TABLE IF NOT EXISTS risk_of_bias (
                scenario_id     VARCHAR(80) NOT NULL,
                document_id     BIGINT NOT NULL,
                tool            VARCHAR(32) NOT NULL,
                design          VARCHAR(40),
                question_kind   VARCHAR(16),
                answers         JSONB NOT NULL DEFAULT '{}'::jsonb,
                domains         JSONB NOT NULL DEFAULT '{}'::jsonb,
                overall         VARCHAR(20),
                overall_rule    TEXT,
                override        VARCHAR(20),
                override_reason TEXT,
                status          VARCHAR(16) NOT NULL DEFAULT 'proposed',
                source          VARCHAR(16),
                attempts        SMALLINT NOT NULL DEFAULT 0,
                proposed_by     TEXT,
                proposed_at     TIMESTAMP,
                reviewed_by     TEXT,
                reviewed_at     TIMESTAMP,
                PRIMARY KEY (scenario_id, document_id)
            )
        """,
        # The traffic-light table and the counts read a whole review at once.
        "CREATE INDEX IF NOT EXISTS ix_risk_of_bias_scenario ON risk_of_bias (scenario_id, status)",
    ], "_ensure_risk_of_bias_table")


def _ensure_scheduled_job_tables() -> None:
    """The jobs the API runs once a day by itself, and the daily monitor of a trained model
    (api/scheduled_jobs.py, api/model_training.py).

    `scheduled_job_run`: one row per run of a daily job (the living review of one scenario,
    the alert digests of the server, the monitor of one scenario's model): when it started and
    ended, by whom (`triggered_by`: worker, cron, manual), what it found (`new_papers`, `linked`),
    its error, and its state (running, done, partial, error, interrupted). A run of the
    schedule (`scheduled`) is also the day's lock: the unique partial index lets one row per
    (job, scenario, day in Geneva) exist, so two API processes, a restart or the old crontab
    never run the same day twice. `scenario_id` is '*' for a job of the whole server.

    `model_monitor_runs`: the stored monitor of a scenario's model, once a day by the worker
    and on demand, with the run of the model it scored and the date it was computed."""
    _exec_ddl_isolated([
        """
            CREATE TABLE IF NOT EXISTS scheduled_job_run (
                id           BIGSERIAL PRIMARY KEY,
                job          VARCHAR(40) NOT NULL,
                scenario_id  VARCHAR(80) NOT NULL DEFAULT '*',
                run_day      DATE NOT NULL,
                scheduled    BOOLEAN NOT NULL DEFAULT FALSE,
                triggered_by VARCHAR(16) NOT NULL DEFAULT 'manual',
                state        VARCHAR(16) NOT NULL DEFAULT 'running',
                started_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                finished_at  TIMESTAMPTZ,
                new_papers   INTEGER,
                linked       INTEGER,
                error        TEXT,
                detail       JSONB,
                host         TEXT,
                pid          INTEGER,
                attempts     INTEGER NOT NULL DEFAULT 1
            )
        """,
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_scheduled_job_run_day "
        "ON scheduled_job_run (job, scenario_id, run_day) WHERE scheduled",
        "CREATE INDEX IF NOT EXISTS ix_scheduled_job_run_scenario "
        "ON scheduled_job_run (scenario_id, job, started_at DESC)",
        "CREATE INDEX IF NOT EXISTS ix_scheduled_job_run_running "
        "ON scheduled_job_run (state) WHERE state = 'running'",
        """
            CREATE TABLE IF NOT EXISTS model_monitor_runs (
                id            BIGSERIAL PRIMARY KEY,
                scenario_id   VARCHAR(80) NOT NULL,
                model_run_id  BIGINT,
                computed_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                status        VARCHAR(20) NOT NULL,
                status_color  VARCHAR(20),
                value         DOUBLE PRECISION,
                metrics_json  JSONB,
                triggered_by  VARCHAR(16) NOT NULL DEFAULT 'manual'
            )
        """,
        "CREATE INDEX IF NOT EXISTS ix_model_monitor_runs_scenario "
        "ON model_monitor_runs (scenario_id, computed_at DESC)",
    ], "_ensure_scheduled_job_tables")


def _ensure_forecast_tables() -> None:
    """The forecast workspace (api/forecasts.py).

    `forecasts`: a place, its feeds (connector, parameters, columns kept) and its settings,
    its owner (the key that made it; NULL for the master key) and its status (development,
    shadow, in_service, archived). `forecast_services`: the services a forecast watches, each
    with its series (a feed and a column, or NULL while it waits for its data), its
    predictors, its capacity and its thresholds. `forecast_feed_fetches`: every fetch of a
    feed, at most one usable a day; a fetch whose content changed keeps it, compressed
    (`body`, state `new`), one that repeats it points to the version it repeats
    (`version_id`, state `unchanged`). `forecast_runs`: the run of each forecast and day, kept
    as it was made (one per day, never made again). `forecast_backtests`: the scores of every
    candidate on past seasons, and whether they beat the seasonal baseline (`passed`).
    `forecast_questions` and `forecast_question_versions`: the six questions of the evidence
    (L1 to L6), each tied to a review, and every version of its answer (one in use, at most
    one proposed). `forecast_data_access`: every access to a forecast that holds the services'
    own counts (each request, upload, run that reads them, deletion). `forecast_decisions`: the
    decision log, what was done about an alert (acknowledged, staff,
    beds, escalated, nothing) and by whom, each entry tied to the run it answered and the
    levels that run gave. `forecast_members` and `forecast_invitations`: who shares a forecast
    (viewer or decider) and the links that invite them, each token kept as its SHA-256 only.
    `forecast_subscriptions`: the addresses that asked for an email when a level changes, and
    `forecast_notifications`: each email sent, failed or not sent, one per run and address."""
    _exec_ddl_isolated([
        """
            CREATE TABLE IF NOT EXISTS forecasts (
                id            VARCHAR(40) PRIMARY KEY,
                owner_user_id VARCHAR(40),
                name          VARCHAR(200) NOT NULL,
                place         VARCHAR(120) NOT NULL DEFAULT 'Geneva',
                horizon_days  INTEGER NOT NULL DEFAULT 14,
                status        VARCHAR(16) NOT NULL DEFAULT 'development',
                template      VARCHAR(60),
                feeds         JSONB NOT NULL DEFAULT '[]'::jsonb,
                settings      JSONB NOT NULL DEFAULT '{}'::jsonb,
                created_by    VARCHAR(40),
                created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """,
        "CREATE INDEX IF NOT EXISTS ix_forecasts_owner ON forecasts (owner_user_id)",
        """
            CREATE TABLE IF NOT EXISTS forecast_services (
                forecast_id  VARCHAR(40) NOT NULL,
                key          VARCHAR(60) NOT NULL,
                label        VARCHAR(200) NOT NULL,
                unit         VARCHAR(80),
                position     INTEGER NOT NULL DEFAULT 0,
                target       JSONB,
                predictors   JSONB NOT NULL DEFAULT '[]'::jsonb,
                capacity     DOUBLE PRECISION,
                strained     DOUBLE PRECISION,
                critical     DOUBLE PRECISION,
                note         TEXT,
                updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (forecast_id, key)
            )
        """,
        """
            CREATE TABLE IF NOT EXISTS forecast_feed_fetches (
                id             BIGSERIAL PRIMARY KEY,
                feed_key       CHAR(64) NOT NULL,
                connector      VARCHAR(60) NOT NULL,
                params         JSONB NOT NULL DEFAULT '{}'::jsonb,
                fetched_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                fetch_day      DATE NOT NULL,
                state          VARCHAR(12) NOT NULL,
                content_sha256 CHAR(64),
                version_id     BIGINT,
                rows_count     INTEGER,
                first_date     DATE,
                last_date      DATE,
                columns        JSONB,
                body           BYTEA,
                error          TEXT
            )
        """,
        "CREATE INDEX IF NOT EXISTS ix_forecast_feed_fetches_key "
        "ON forecast_feed_fetches (feed_key, fetched_at DESC)",
        """
            CREATE TABLE IF NOT EXISTS forecast_runs (
                id           BIGSERIAL PRIMARY KEY,
                forecast_id  VARCHAR(40) NOT NULL,
                run_day      DATE NOT NULL,
                made_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                triggered_by VARCHAR(16) NOT NULL,
                state        VARCHAR(12) NOT NULL,
                level        VARCHAR(12),
                inputs       JSONB NOT NULL DEFAULT '{}'::jsonb,
                services     JSONB NOT NULL DEFAULT '{}'::jsonb,
                changes      JSONB,
                UNIQUE (forecast_id, run_day)
            )
        """,
        """
            CREATE TABLE IF NOT EXISTS forecast_backtests (
                id           BIGSERIAL PRIMARY KEY,
                forecast_id  VARCHAR(40) NOT NULL,
                made_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                triggered_by VARCHAR(16) NOT NULL,
                state        VARCHAR(12) NOT NULL,
                inputs       JSONB NOT NULL DEFAULT '{}'::jsonb,
                services     JSONB NOT NULL DEFAULT '{}'::jsonb,
                passed       BOOLEAN
            )
        """,
        "CREATE INDEX IF NOT EXISTS ix_forecast_backtests_forecast "
        "ON forecast_backtests (forecast_id, made_at DESC)",
        """
            CREATE TABLE IF NOT EXISTS forecast_decisions (
                id           BIGSERIAL PRIMARY KEY,
                forecast_id  VARCHAR(40) NOT NULL,
                run_id       BIGINT NOT NULL,
                run_day      DATE NOT NULL,
                service_key  VARCHAR(60) NOT NULL,
                level_now    VARCHAR(12),
                level_high_end VARCHAR(12),
                action       VARCHAR(20) NOT NULL,
                note         TEXT,
                actor        VARCHAR(40),
                created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """,
        "CREATE INDEX IF NOT EXISTS ix_forecast_decisions_forecast "
        "ON forecast_decisions (forecast_id, created_at DESC)",
        """
            CREATE TABLE IF NOT EXISTS forecast_questions (
                forecast_id  VARCHAR(40) NOT NULL,
                question     VARCHAR(4)  NOT NULL,
                scenario_id  VARCHAR(40),
                linked_by    VARCHAR(40),
                linked_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (forecast_id, question)
            )
        """,
        """
            CREATE TABLE IF NOT EXISTS forecast_question_versions (
                id           BIGSERIAL PRIMARY KEY,
                forecast_id  VARCHAR(40) NOT NULL,
                question     VARCHAR(4)  NOT NULL,
                version      INTEGER     NOT NULL,
                state        VARCHAR(12) NOT NULL,
                scenario_id  VARCHAR(40),
                answer       JSONB NOT NULL DEFAULT '{}'::jsonb,
                answer_sha   CHAR(64),
                made_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                made_by      VARCHAR(40),
                decided_at   TIMESTAMPTZ,
                decided_by   VARCHAR(40),
                UNIQUE (forecast_id, question, version)
            )
        """,
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_forecast_question_in_use "
        "ON forecast_question_versions (forecast_id, question) WHERE state = 'in_use'",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_forecast_question_proposed "
        "ON forecast_question_versions (forecast_id, question) WHERE state = 'proposed'",
        """
            CREATE TABLE IF NOT EXISTS forecast_data_access (
                id           BIGSERIAL PRIMARY KEY,
                forecast_id  VARCHAR(40) NOT NULL,
                actor        VARCHAR(40),
                action       VARCHAR(12) NOT NULL,
                service_key  VARCHAR(60),
                route        TEXT,
                ip           VARCHAR(64),
                at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                detail       JSONB
            )
        """,
        "CREATE INDEX IF NOT EXISTS ix_forecast_data_access_forecast "
        "ON forecast_data_access (forecast_id, at DESC)",
        """
            CREATE TABLE IF NOT EXISTS forecast_members (
                forecast_id  VARCHAR(40) NOT NULL,
                user_id      VARCHAR(40) NOT NULL,
                role         VARCHAR(12) NOT NULL,
                added_by     VARCHAR(40),
                created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (forecast_id, user_id)
            )
        """,
        "CREATE INDEX IF NOT EXISTS ix_forecast_members_user ON forecast_members (user_id)",
        """
            CREATE TABLE IF NOT EXISTS forecast_invitations (
                id           BIGSERIAL PRIMARY KEY,
                forecast_id  VARCHAR(40) NOT NULL,
                token_hash   CHAR(64) NOT NULL UNIQUE,
                role         VARCHAR(12) NOT NULL,
                label        VARCHAR(120),
                created_by   VARCHAR(40),
                created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                expires_at   TIMESTAMPTZ NOT NULL,
                accepted_by  VARCHAR(40),
                accepted_at  TIMESTAMPTZ,
                revoked_at   TIMESTAMPTZ
            )
        """,
        "CREATE INDEX IF NOT EXISTS ix_forecast_invitations_forecast ON forecast_invitations (forecast_id)",
        """
            CREATE TABLE IF NOT EXISTS forecast_subscriptions (
                id           SERIAL PRIMARY KEY,
                forecast_id  VARCHAR(40) NOT NULL,
                email        VARCHAR(255) NOT NULL,
                lang         VARCHAR(2) NOT NULL DEFAULT 'en',
                actor        VARCHAR(40),
                is_active    BOOLEAN NOT NULL DEFAULT TRUE,
                created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                last_sent_at TIMESTAMPTZ,
                UNIQUE (forecast_id, email)
            )
        """,
        """
            CREATE TABLE IF NOT EXISTS forecast_notifications (
                id              BIGSERIAL PRIMARY KEY,
                forecast_id     VARCHAR(40) NOT NULL,
                run_id          BIGINT NOT NULL,
                subscription_id INTEGER NOT NULL,
                state           VARCHAR(16) NOT NULL DEFAULT 'sending',
                error           TEXT,
                at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (run_id, subscription_id)
            )
        """,
        "CREATE INDEX IF NOT EXISTS ix_forecast_notifications_forecast "
        "ON forecast_notifications (forecast_id, at DESC)",
    ], "_ensure_forecast_tables")


def _ensure_extraction_template_tables() -> None:
    """A review's own extraction template (api/extraction_templates.py).

    `extraction_templates`: the Excel template a review uploaded (one per review), its file as
    uploaded (`file`, filled again at each download), what was read of it as the reviewer
    corrected it (`spec`) and the fingerprint of what the model is asked (`spec_sha`), and the
    run someone asked for and that the background worker carries to its end
    (`run_requested_at`). `template_extractions`: each relevant paper read with it, its rows per
    sheet with the quote of every value, and with which version of the template it was read
    (`spec_sha`); removed with the template."""
    _exec_ddl_isolated([
        """
            CREATE TABLE IF NOT EXISTS extraction_templates (
                id                SERIAL PRIMARY KEY,
                scenario_id       VARCHAR(100) NOT NULL UNIQUE,
                name              VARCHAR(200) NOT NULL,
                filename          VARCHAR(255),
                file              BYTEA NOT NULL,
                spec              JSONB NOT NULL,
                spec_sha          VARCHAR(32) NOT NULL,
                created_by        VARCHAR(40),
                created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                run_requested_at  TIMESTAMPTZ,
                run_requested_by  VARCHAR(40),
                run_max_articles  INTEGER NOT NULL DEFAULT 0,
                run_include_stale BOOLEAN NOT NULL DEFAULT FALSE,
                run_finished_at   TIMESTAMPTZ
            )
        """,
        """
            CREATE TABLE IF NOT EXISTS template_extractions (
                template_id    INTEGER NOT NULL REFERENCES extraction_templates(id) ON DELETE CASCADE,
                document_id    BIGINT NOT NULL,
                state          VARCHAR(12) NOT NULL,
                spec_sha       VARCHAR(32),
                attempts       INTEGER NOT NULL DEFAULT 0,
                error          TEXT,
                rows           JSONB,
                source         VARCHAR(16),
                chars_read     INTEGER,
                truncated      BOOLEAN,
                model          VARCHAR(80),
                n_values       INTEGER,
                n_quotes_found INTEGER,
                extracted_at   TIMESTAMPTZ,
                PRIMARY KEY (template_id, document_id)
            )
        """,
    ], "_ensure_extraction_template_tables")


def _ensure_source_health_table() -> None:
    """What the background worker last saw of an external source it watches (api/sources.py,
    `watch_core`, `watch_providers`): one row per source, its state (`up`, `limited`, `down`,
    `no_key`, and `no_credit` for an AI provider) and since when, its
    last check and last answer, the source's own words when it refused (CORE: "Azure search
    failed with status code: 503"), and whether the owner was told of the outage under way."""
    _exec_ddl_isolated([
        """
            CREATE TABLE IF NOT EXISTS source_health (
                source          VARCHAR(40) PRIMARY KEY,
                state           VARCHAR(16) NOT NULL,
                since           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                checked_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                last_ok_at      TIMESTAMPTZ,
                last_http       INTEGER,
                last_said       TEXT,
                last_ms         INTEGER,
                alerted_at      TIMESTAMPTZ
            )
        """,
    ], "_ensure_source_health_table")


# ─────────────────────────────────────────────────────────────────────────────
# Le DDL de démarrage, dans l'ordre
# ─────────────────────────────────────────────────────────────────────────────
#: Ce que le démarrage crée, dans l'ordre où il le crée : chaque table avant les colonnes
#: qu'on lui ajoute (article_scenarios avant les blocs qui l'altèrent, scenario_settings
#: avant les colonnes du spec et du codebook). Joué à l'import de ce module, donc avant que
#: `main` ait fini de charger l'application et bien avant la première requête. Les autres
#: modules qui créent encore leurs tables à leur import (api/scenarios.py, learning,
#: additions, review_import, extraction_review, le registre du double aveugle) le font aussi
#: avant toute requête. Le registre des migrations et la recopie unique des décisions
#: globales viennent après, dans `ensure_startup_schema`.
STARTUP_SCHEMA = (
    _ensure_article_scenarios_table,
    _ensure_double_blind_columns,
    _ensure_prior_screening_columns,
    _ensure_bulk_screening_column,
    _ensure_dedup_columns,
    _ensure_bibliographic_columns,
    _ensure_scoring_tables,
    _ensure_extraction_columns,
    _ensure_document_concepts,
    _ensure_scenario_concept_synonyms,
    _ensure_scenario_settings_table,
    _ensure_spec_proposal_columns,
    _ensure_codebook_column,
    _ensure_source_query_cache,
    _ensure_source_fetch_cursor,
    _ensure_search_returned_docs,
    _ensure_alert_subscriptions_table,
    _ensure_question_table,
    _ensure_geo_nuts,
    _ensure_reliefweb_tables,
    _ensure_model_dataset_table,
    _ensure_model_run_table,
    _ensure_neighbours_tables,
    _ensure_risk_of_bias_table,
    _ensure_scheduled_job_tables,
    _ensure_forecast_tables,
    _ensure_extraction_template_tables,
    _ensure_source_health_table,
)


def ensure_startup_schema() -> None:
    """Joue STARTUP_SCHEMA, puis la recopie unique des décisions globales. Chaque étape
    isole ses instructions (`_exec_ddl_isolated`) ; une étape qui lève quand même (l'engine
    injoignable) n'empêche pas les suivantes. Jamais bloquant : un serveur qui refuse de
    démarrer est pire qu'un schéma dégradé, que `schema.ok` dit au déploiement."""
    for step in STARTUP_SCHEMA:
        try:
            step()
        except Exception as e:                               # noqa: BLE001 - jamais bloquant
            logger.warning(f"{step.__name__}: {e}")
    # Après la création de `literature_document.screening_status` : la recopie des décisions
    # qui ne vivaient que sur la ligne globale (cf. sa docstring) a besoin de cette colonne.
    # UNE fois par base (audit A4-02) : elle passait à chaque démarrage.
    try:
        run_once(ARS_SCREENING_MIGRATION, _backfill_ars_screening_from_document)
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"_backfill_ars_screening_from_document: {e}")
    # Then the legacy column goes: after the copy, never before it. A drop that could not take
    # its lock in time is not recorded, and runs at the next start.
    try:
        run_once(LEGACY_SCREENING_DROP, _drop_legacy_screening_status)
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"_drop_legacy_screening_status: {e}")
    # Behind the startup, not before it: its scan of the PICOs must not hold a restart.
    threading.Thread(target=_restale_articles_with_a_card_quietly, daemon=True,
                     name="concepts-read-the-card").start()
    # Le drapeau du texte intégral détenu, ses triggers, puis sa mise d'accord par lots : après
    # le registre des migrations, où son premier passage complet est inscrit
    # (`fulltext_chunk_flag_v1`), et avant que l'application serve, pour que les prédicats qui
    # le lisent (le worker, l'extraction, les panneaux) ne lisent jamais une colonne vide.
    try:
        _ensure_fulltext_chunk_flag()
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"_ensure_fulltext_chunk_flag: {e}")


ensure_startup_schema()
