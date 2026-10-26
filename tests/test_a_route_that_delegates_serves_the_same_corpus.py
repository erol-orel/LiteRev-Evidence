"""Une route qui délègue à une autre sert le même corpus, et non une erreur 500.

`GET /gesica/scenarios/{id}/corpus` délègue à l'implémentation des scénarios utilisateur.
Elle l'appelait POSITIONNELLEMENT, donc les paramètres qu'elle n'expose pas gardaient leur
valeur par défaut. Or la valeur par défaut d'`abstract_chars` est l'objet
`Query(None, ge=0, le=20000)` : FastAPI le résout quand il sert la route lui-même, et
personne ne le résout pour un appel direct. L'objet n'étant pas None, la requête partait
en `LEFT(d.abstract, :abstract_chars)` et `int(Query(...))` levait.

Résultat : 500 sur cette route pour TOUS les scénarios, depuis la découpe de main.py en
modules (#271, 15 septembre), pendant que la même lecture servie par
`/user-scenarios/{id}/corpus` répondait 200. Un défaut qu'aucun test ne voyait parce que
les tests appelaient la route qui marche.
"""
import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from conftest import ensure_document_columns  # noqa: E402

SID = "usr-delegate-test"
DOC = 9961


def _client():
    from fastapi.testclient import TestClient
    return TestClient(main.app)


@pytest.fixture()
def seeded(db_conn):
    try:
        with main.engine.connect():
            pass
    except Exception:                                        # noqa: BLE001
        pytest.skip("main.engine cannot reach the database")
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, "
                    "PRIMARY KEY (scenario_id, document_id))")
        created = ensure_document_columns(cur)
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"),
                         ("is_duplicate", "BOOLEAN DEFAULT FALSE")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS "
                    "similarity_score DOUBLE PRECISION")
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = %s", (DOC,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned, kind) "
                    "VALUES (%s, 'Delegate', 'avian influenza', 'boolean', '{}', TRUE, 'review')",
                    (SID,))
        cur.execute("INSERT INTO literature_document (id, title, abstract, source, is_duplicate, project_context) "
                    "VALUES (%s, 'A paper', 'An abstract long enough to be served whole.', "
                    "'pubmed', FALSE, 'literev')", (DOC,))
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                    "VALUES (%s, %s, 0.90)", (SID, DOC))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = %s", (DOC,))
        if created:
            cur.execute("DROP TABLE document_chunk")


def test_both_corpus_routes_answer(seeded):
    """LE défaut : l'une répondait 200 et l'autre 500, pour la même lecture."""
    own = _client().get(f"/user-scenarios/{SID}/corpus?limit=5")
    delegated = _client().get(f"/gesica/scenarios/{SID}/corpus?limit=5")
    assert own.status_code == 200, own.text
    assert delegated.status_code == 200, delegated.text


def test_the_delegated_route_serves_the_same_articles(seeded):
    own = _client().get(f"/user-scenarios/{SID}/corpus?limit=5").json()
    delegated = _client().get(f"/gesica/scenarios/{SID}/corpus?limit=5").json()
    assert [a["id"] for a in own["articles"]] == [a["id"] for a in delegated["articles"]]
    # Et le résumé n'est pas tronqué : une route qui n'expose pas la troncature ne doit
    # pas en appliquer une par accident.
    assert delegated["articles"][0]["abstract"] == "An abstract long enough to be served whole."
    assert delegated.get("abstract_truncated") is False


def test_a_direct_call_without_the_parameter_truncates_nothing(seeded):
    """La même protection du côté de l'implémentation : ce qui n'est pas un entier ne
    tronque rien, pour n'importe quel appelant direct, pas seulement cette route."""
    out = main.get_user_scenario_corpus(SID, limit=5)
    assert out["abstract_truncated"] is False
    assert out["articles"][0]["abstract"].endswith("served whole.")
