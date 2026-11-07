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

La route qui déléguait est partie avec les scénarios intégrés (7 novembre 2026) ; reste la
protection de l'implémentation, pour tout appelant direct, et la route elle-même.
"""
import pytest

pytest.importorskip("fastapi")

import main
from conftest import app_client as _client

SID = "usr-delegate-test"
DOC = 9961


@pytest.fixture()
def seeded(db_conn):
    with db_conn.cursor() as cur:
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


def test_the_corpus_route_answers_with_the_whole_abstract(seeded):
    r = _client().get(f"/user-scenarios/{SID}/corpus?limit=5")
    assert r.status_code == 200, r.text
    body = r.json()
    assert [a["id"] for a in body["articles"]] == [DOC]
    # Le résumé n'est pas tronqué quand la troncature n'est pas demandée.
    assert body["articles"][0]["abstract"] == "An abstract long enough to be served whole."
    assert body.get("abstract_truncated") is False
    assert _client().get(f"/gesica/scenarios/{SID}/corpus?limit=5").status_code == 404


def test_a_direct_call_without_the_parameter_truncates_nothing(seeded):
    """La même protection du côté de l'implémentation : ce qui n'est pas un entier ne
    tronque rien, pour n'importe quel appelant direct, pas seulement cette route."""
    out = main.get_user_scenario_corpus(SID, limit=5)
    assert out["abstract_truncated"] is False
    assert out["articles"][0]["abstract"].endswith("served whole.")
