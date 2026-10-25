"""Essayer une formulation de requête sans rien écrire ni rien repayer.

Les deux scores qui décident de la pertinence reçoivent la stratégie booléenne comme
requête : sur les revues des partenaires, 3 211 caractères de termes MeSH et de synonymes
entre parenthèses une fois les tags de champ retirés. Un cross-encoder est entraîné sur des
questions en langue naturelle. Savoir si une phrase ferait mieux demandait jusqu'ici de
relancer le scoring d'un corpus entier : payer, écrire, et déplacer le sous-ensemble
pertinent de la revue pour une expérience.

La sonde répond sans rien de cela, et ces tests pinent ce qui la rend sûre :

  1. elle demande la clé, comme tout ce qui peut dépenser ;
  2. elle n'écrit RIEN : les scores stockés sont les mêmes après qu'avant ;
  3. elle n'appelle le cross-encoder que si on le lui demande, et dit combien de lots il a
     coûté ;
  4. elle refuse au-delà de PROBE_MAX_DOCS : c'est une mesure sur un jeu étiqueté, pas un
     rerank de corpus par la bande ;
  5. à défaut de liste, elle prend les articles qu'un relecteur a tranchés, qui sont les
     seuls à porter une vérité terrain.
"""
import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from api import relevance as R  # noqa: E402
from conftest import ensure_document_columns, patch_app  # noqa: E402

SID = "usr-probe-test"
IDS = (9971, 9972, 9973)


def _engine_ok() -> bool:
    try:
        with main.engine.connect():
            return True
    except Exception:                                        # noqa: BLE001
        return False


def _client():
    from fastapi.testclient import TestClient
    return TestClient(main.app)


@pytest.fixture()
def seeded(db_conn):
    """Trois articles : deux tranchés par un relecteur, un non tranché."""
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
        created = ensure_document_columns(cur)
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"),
                         ("is_duplicate", "BOOLEAN DEFAULT FALSE")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS "
                    "similarity_score DOUBLE PRECISION")
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned, kind) "
                    "VALUES (%s, 'Probe', 'avian influenza exposure', 'boolean', '{}', TRUE, 'review')",
                    (SID,))
        cur.execute("""
            INSERT INTO literature_document (id, title, abstract, source, is_duplicate, project_context)
            VALUES (9971, 'Cullers', 'A cross-sectional study of exposure among poultry cullers, with counts by sex.', 'pubmed', FALSE, 'literev'),
                   (9972, 'Markets', 'A cohort study of exposure at live bird markets, with seropositivity by stall.', 'pubmed', FALSE, 'literev'),
                   (9973, 'Undecided', 'An unrelated paper about something else entirely, long enough to be scored.', 'pubmed', FALSE, 'literev')
        """)
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, "
                    "rerank_score, screening_status) VALUES "
                    "(%s, 9971, 0.90, 0.80, 'included'), (%s, 9972, 0.80, 0.70, 'excluded'), "
                    "(%s, 9973, 0.10, 0.10, NULL)", (SID, SID, SID))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))
        if created:
            cur.execute("DROP TABLE document_chunk")


def _stored(db_conn):
    with db_conn.cursor() as cur:
        cur.execute("SELECT document_id, similarity_score, rerank_score FROM article_scenarios "
                    "WHERE scenario_id = %s ORDER BY document_id", (SID,))
        return cur.fetchall()


def test_the_probe_needs_the_key(seeded):
    r = _client().post(f"/scenarios/{SID}/relevance-probe", json={"query": "poultry exposure"})
    assert r.status_code in (401, 403), r.text


def test_the_probe_writes_nothing(seeded, monkeypatch):
    """LA garantie. Une mesure qui déplace les scores stockés déplacerait le sous-ensemble
    pertinent de la revue, et une expérience n'a pas à faire cela."""
    before = _stored(seeded)
    patch_app(monkeypatch, "_embed_query_vector", lambda q: "[" + ",".join(["0.01"] * 1536) + "]")
    r = _client().post(f"/scenarios/{SID}/relevance-probe",
                       json={"query": "human exposure to avian influenza"},
                       headers={"X-API-Key": "test-write-key"})
    assert r.status_code == 200, r.text
    assert _stored(seeded) == before, "la sonde a écrit en base"
    # Sans pgvector (le cas de l'intégration continue), la moitié cosinus manque et se
    # DIT ; le reste de la réponse tient debout. C'est la règle de la maison : une lecture
    # qui échoue coûte ses propres chiffres, jamais la réponse.
    body = r.json()
    assert body["n"] == 2 and len(body["articles"]) == 2
    assert body["n_cosine"] == 2 or body["cosine_error"]


def test_without_asking_for_it_the_cross_encoder_is_never_called(seeded, monkeypatch):
    def _explode(*a, **kw):                                  # noqa: ANN002, ANN003
        raise AssertionError("le cross-encoder a été appelé sans qu'on le demande")

    patch_app(monkeypatch, "_cohere_rerank", _explode)
    patch_app(monkeypatch, "_embed_query_vector", lambda q: None)
    body = _client().post(f"/scenarios/{SID}/relevance-probe", json={"query": "exposure"},
                          headers={"X-API-Key": "test-write-key"}).json()
    assert body["cross_encoder"]["asked"] is False
    assert body["cross_encoder"]["calls"] == 0


def test_the_decided_articles_are_the_default_set_and_carry_their_decision(seeded, monkeypatch):
    patch_app(monkeypatch, "_embed_query_vector", lambda q: None)
    body = _client().post(f"/scenarios/{SID}/relevance-probe", json={"query": "exposure"},
                          headers={"X-API-Key": "test-write-key"}).json()
    assert body["n"] == 2, "l'article non tranché n'a pas de vérité terrain, il est hors du lot"
    got = {a["id"]: a["status"] for a in body["articles"]}
    assert got == {9971: "included", 9972: "excluded"}
    # Et le score stocké vient avec, pour comparer l'ancien et le nouveau sans second appel.
    assert {a["id"]: a["stored_cosine"] for a in body["articles"]} == {9971: 0.90, 9972: 0.80}


def test_when_it_is_asked_the_cross_encoder_is_counted_in_batches(seeded, monkeypatch):
    calls = []

    def _fake(query, docs, failure=None):                    # noqa: ANN001
        calls.append((query, len(docs)))
        return [0.42] * len(docs)

    patch_app(monkeypatch, "_cohere_rerank", _fake)
    patch_app(monkeypatch, "_embed_query_vector", lambda q: None)
    body = _client().post(f"/scenarios/{SID}/relevance-probe",
                          json={"query": "human exposure to avian influenza", "cross_encoder": True},
                          headers={"X-API-Key": "test-write-key"}).json()
    assert body["cross_encoder"] == {"asked": True, "scored": 2, "calls": 1,
                                     "failed": 0, "last_error": None}
    assert len(calls) == 1 and calls[0][1] == 2
    assert all(a["rerank"] == 0.42 for a in body["articles"])
    assert _stored(seeded)[0][2] == 0.80, "le score stocké n'a pas bougé"


def test_too_many_articles_is_refused_by_number(seeded):
    r = _client().post(f"/scenarios/{SID}/relevance-probe",
                       json={"query": "x", "ids": list(range(R.PROBE_MAX_DOCS + 2))},
                       headers={"X-API-Key": "test-write-key"})
    assert r.status_code == 400 and str(R.PROBE_MAX_DOCS) in r.text


def test_an_empty_query_is_refused(seeded):
    r = _client().post(f"/scenarios/{SID}/relevance-probe", json={"query": "   "},
                       headers={"X-API-Key": "test-write-key"})
    assert r.status_code == 400


def test_the_boolean_reaches_the_cross_encoder_as_the_scan_sends_it(seeded, monkeypatch):
    """Sinon la version booléenne mesurée ici ne serait pas celle qui tourne : le balayage
    retire les tags de champ PubMed avant d'envoyer."""
    seen = []
    patch_app(monkeypatch, "_cohere_rerank",
              lambda q, docs, failure=None: seen.append(q) or [0.1] * len(docs))
    patch_app(monkeypatch, "_embed_query_vector", lambda q: None)
    _client().post(f"/scenarios/{SID}/relevance-probe",
                   json={"query": '"avian influenza"[tiab] OR "H5N1"[mh]', "cross_encoder": True},
                   headers={"X-API-Key": "test-write-key"})
    assert seen and "[tiab]" not in seen[0] and "[mh]" not in seen[0]
    assert "avian influenza" in seen[0]
