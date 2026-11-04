"""Integration test for the corpus-maintenance admin endpoint.

Seeds duplicates + legacy chunks (junk / redundant / unique) + article_scenarios
via raw psycopg, then drives `main.corpus_maintenance` (which uses `main.engine`)
through dry-run → apply → idempotent re-run, asserting:
  - duplicate purge (chunk CASCADE + explicit article_scenarios delete, no FK)
  - junk deletion (nonstandard + < 20 chars)
  - redundant deletion (fragment text already inside the doc's title_abstract → safe)
  - reclassification of unique fragments (real content) to 'fulltext_section'
  - restore-point backup tables are created; re-run is a no-op.

Skips when no Postgres is reachable (see conftest.db_conn) or when this
SQLAlchemy/psycopg build can't probe the server version - a known sandbox-only
quirk; CI and production run it for real.
"""
import pytest
from sqlalchemy import text

import main
from conftest import vector_literal

# title_abstract text for doc 1; the 'title'/'abstract_section' fragments below are
# literal substrings of it → classified REDUNDANT (already indexed here) → deleted.
TA1 = "Cancer immunotherapy outcomes in elderly patients with comorbidities and survival"
TA2 = "A short but sufficiently long abstract about topic X for testing"
UNIQUE_TXT = "Totally separate content absent from the abstract entirely here"  # not in TA2
# An embedding of the column's own dimensions: what the maintenance reads is whether there is one.
EMB = vector_literal(0.1)


@pytest.fixture(autouse=True)
def _backups_dropped(test_database):
    """The restore points an applied maintenance copies its deletions into (`_maint_bak_*`)
    are kept in production; here they go with the test, which leaves the schema as it found
    it."""
    yield
    if test_database is None:
        return
    with main.engine.begin() as c:
        for (t,) in c.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                                   "AND tablename LIKE '\\_maint\\_bak\\_%'")).fetchall():
            c.execute(text(f'DROP TABLE IF EXISTS "{t}"'))


def _seed(conn):
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO literature_document (id,title,source,abstract,is_duplicate, project_context) VALUES "
            "(1,'D1','pubmed','a',false, 'literev'),(2,'D2','pmc','b',false, 'literev'),"
            "(3,'D3','pubmed','c',true, 'literev'),(4,'D4','pmc','d',true, 'literev')"
        )
        rows = [
            # doc1 (canonical): title_abstract + 2 fulltext + 2 REDUNDANT legacy fragments
            (1, TA1, "title_abstract", EMB),
            (1, "full body one section here", "fulltext_section", EMB),
            (1, "full body two section here", "fulltext_section", EMB),
            (1, "Cancer immunotherapy outcomes", "title", None),            # ⊂ TA1 → redundant
            (1, "elderly patients with comorbidities", "abstract_section", None),  # ⊂ TA1 → redundant
            # doc2 (canonical): title_abstract + 1 UNIQUE (reclassify) + 1 JUNK (delete)
            (2, TA2, "title_abstract", EMB),
            (2, UNIQUE_TXT, None, None),   # not in TA2, >=20 chars → reclassify to fulltext_section
            (2, "x", None, None),          # < 20 chars → junk → delete
            # duplicate docs: chunks cascade-delete with the docs
            (3, "ta3", "title_abstract", EMB),
            (3, "full3", "fulltext_section", EMB),
            (4, "ta4", "title_abstract", None),
        ]
        for i, (did, content, ct, emb) in enumerate(rows):
            cur.execute(
                "INSERT INTO document_chunk (document_id,chunk_index,content,chunk_type,embedding) "
                "VALUES (%s,%s,%s,%s,%s)",
                (did, i, content, ct, emb),
            )
        cur.execute(
            "INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
            "VALUES ('sc-a',1,0.9),('sc-a',3,0.8),('sc-b',4,0.7)"
        )


def _count(conn, sql: str) -> int:
    with conn.cursor() as cur:
        cur.execute(sql)
        return cur.fetchone()[0]


def test_corpus_maintenance_end_to_end(db_conn):
    _seed(db_conn)

    # ── DRY RUN: reports the three-way partition, writes nothing ─────────────
    r = main.corpus_maintenance(main.CorpusMaintenanceIn(dry_run=True), None)
    assert r["dry_run"] is True
    assert r["duplicates"]["documents"] == 2
    assert r["duplicates"]["chunks_cascade"] == 3
    assert r["duplicates"]["article_scenarios"] == 2
    assert r["legacy_chunks"]["junk_to_delete"] == 1
    assert r["legacy_chunks"]["redundant_to_delete"] == 2
    assert r["legacy_chunks"]["unique_to_reclassify"] == 1
    assert _count(db_conn, "SELECT count(*) FROM literature_document") == 4  # untouched
    assert r["backups"] == []

    # ── APPLY ───────────────────────────────────────────────────────────────
    r2 = main.corpus_maintenance(main.CorpusMaintenanceIn(dry_run=False), None)
    assert r2["duplicates"]["deleted_documents"] == 2
    assert r2["legacy_chunks"]["deleted_junk"] == 1
    assert r2["legacy_chunks"]["deleted_redundant"] == 2
    assert r2["legacy_chunks"]["reclassified"] == 1
    assert len(r2["backups"]) == 5  # dup: docs+chunks+ars ; legacy: junk+redundant
    assert _count(db_conn, "SELECT count(*) FROM literature_document") == 2
    # doc1: {title_abstract, 2x fulltext} = 3 (2 redundant fragments deleted)
    # doc2: {title_abstract, unique->fulltext_section} = 2 (junk deleted)
    assert _count(db_conn, "SELECT count(*) FROM document_chunk") == 5
    # no non-standard chunks remain
    assert _count(
        db_conn,
        "SELECT count(*) FROM document_chunk WHERE chunk_type IS NULL "
        "OR chunk_type NOT IN ('title_abstract','fulltext_section')",
    ) == 0
    assert _count(db_conn, "SELECT count(*) FROM document_chunk WHERE chunk_type='fulltext_section'") == 3
    # the unique fragment's content survived (now a fulltext_section)
    assert _count(db_conn, f"SELECT count(*) FROM document_chunk WHERE content = '{UNIQUE_TXT}'") == 1
    assert _count(db_conn, "SELECT count(*) FROM article_scenarios") == 1  # only sc-a/doc1

    # ── IDEMPOTENT re-run ───────────────────────────────────────────────────
    r3 = main.corpus_maintenance(main.CorpusMaintenanceIn(dry_run=False), None)
    assert r3["duplicates"]["documents"] == 0
    assert r3["legacy_chunks"]["junk_to_delete"] == 0
    assert r3["legacy_chunks"]["redundant_to_delete"] == 0
    assert r3["legacy_chunks"]["unique_to_reclassify"] == 0


def test_corpus_maintenance_detects_content_duplicates(db_conn):
    """Détection de doublons SANS flag is_duplicate pré-posé : deux lignes du MÊME article
    PubMed sans DOI, ingérées via deux chemins → external_id divergent ('pmid:5' vs '5'),
    sont réunies par la clé de contenu, marquées puis purgées en gardant le plus petit id
    (canonique). Prouve le « self-heal » : la maintenance ne dépend plus d'un script."""
    with db_conn.cursor() as cur:
        # Même article (external_id 'pmid:5' vs '5' → clé 'ext:5' commune), AUCUN flag posé ;
        # + un article distinct (pmid:99) qui ne doit PAS être touché.
        cur.execute(
            "INSERT INTO literature_document (id,title,source,external_id,is_duplicate, project_context) VALUES "
            "(10,'Paper A','pubmed','pmid:5',false, 'literev'),(11,'Paper A','pmc','5',false, 'literev'),"
            "(12,'Unrelated paper B','pubmed','pmid:99',false, 'literev')"
        )

    # DRY RUN : 1 doublon détecté (id=11, non canonique - garde le plus petit id=10).
    r = main.corpus_maintenance(main.CorpusMaintenanceIn(dry_run=True), None)
    assert r["duplicates"]["documents"] == 1
    assert _count(db_conn, "SELECT count(*) FROM literature_document") == 3  # rien supprimé

    # APPLY : marque + purge le doublon ; conserve le canonique (10) et l'article distinct (12).
    r2 = main.corpus_maintenance(main.CorpusMaintenanceIn(dry_run=False), None)
    assert r2["duplicates"]["deleted_documents"] == 1
    assert _count(db_conn, "SELECT count(*) FROM literature_document") == 2
    assert _count(db_conn, "SELECT count(*) FROM literature_document WHERE id IN (10,12)") == 2

    # IDEMPOTENT : plus aucun doublon.
    r3 = main.corpus_maintenance(main.CorpusMaintenanceIn(dry_run=True), None)
    assert r3["duplicates"]["documents"] == 0
