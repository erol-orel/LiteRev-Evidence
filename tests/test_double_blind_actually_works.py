"""Le double aveugle n'avait jamais fonctionné, et rien dans tests/ ne le touchait.

Quatre défauts qui tenaient ensemble :

1. `ars_row["reviewer_1_status"]` indexait par NOM un `Row` de SQLAlchemy 2, qui ne
   s'indexe que par position. Le TypeError partait à l'intérieur de `engine.begin()`, la
   transaction était annulée, le vote n'était jamais écrit et l'API répondait 500.
   Aucun kappa ne pouvait exister, puisqu'aucun vote ne pouvait être écrit.

2. Le rôle (relecteur 1 ou 2) était attribué PAR NAVIGATEUR, en lisant un
   `sessionStorage` propre à l'onglet. Deux relecteurs sur deux machines, ce qui est la
   définition du double aveugle, recevaient tous les deux le rôle 1 : le second écrasait
   le premier, `reviewer_2_status` restait NULL, et la requête du kappa (qui exige les
   deux colonnes) ne renvoyait rien. Le code envoyé par le client était ignoré : rien ne
   gardait trace de qui avait voté.

3. Les boutons d'arbitrage appelaient l'endpoint de DÉCISION, parce que la route
   d'arbitrage n'existait que sous `/gesica/scenarios/...`, inatteignable pour un
   scénario réel. L'arbitre réécrivait donc `reviewer_1_status`, `r1 == r2` devenait
   vrai, `kappa_resolved` passait à vrai, et le kappa comptait une concordance que
   personne n'avait exprimée.

4. Il n'existait aucun moyen de voter : les deux seuls boutons du panneau étaient ceux
   d'arbitrage, et la liste des conflits ne se remplit que si les deux relecteurs ont
   voté. Le panneau affichait un kappa qui ne pouvait jamais exister.
"""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

import main  # noqa: E402

SID = "double-blind-works"
R1, R2 = "R-1111", "R-2222"


def _engine_ok() -> bool:
    try:
        with main.engine.connect():
            return True
    except Exception:
        return False


@pytest.fixture()
def seeded(db_conn):
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    with db_conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS document_search")
        cur.execute("DROP TABLE IF EXISTS document_chunk, article_scenarios, "
                    "literature_document CASCADE")
        cur.execute(
            "CREATE TABLE literature_document ("
            "id bigint PRIMARY KEY, title text NOT NULL, source text NOT NULL,"
            "abstract text, doi text, year int, citation_count int, journal text, external_id text,"
            "title_norm text, is_duplicate boolean DEFAULT false, screening_status text,"
            "project_context text DEFAULT 'literev')")
        cur.execute(
            "CREATE TABLE article_scenarios (scenario_id text, document_id bigint,"
            "similarity_score double precision, rerank_score double precision,"
            "learned_score double precision,"
            "screening_status text, screening_reason text, screening_notes text,"
            "screened_at timestamp, reviewer_1_status varchar(20), reviewer_1_reason text,"
            "reviewer_2_status varchar(20), reviewer_2_reason text,"
            "kappa_resolved boolean DEFAULT false, kappa_final_status varchar(20),"
            # When each reviewer voted and how often they changed it: created at startup
            # (schema_boot._ensure_double_blind_columns), no longer added by the vote (WP-17).
            "reviewer_1_decided_at timestamp, reviewer_2_decided_at timestamp,"
            "reviewer_1_changes integer DEFAULT 0, reviewer_2_changes integer DEFAULT 0,"
            # Who made each write (WP-39), created at startup like the columns above.
            "screened_by varchar(40), reviewer_1_by varchar(40), reviewer_2_by varchar(40),"
            "cluster_id integer, cluster_label text,"
            "PRIMARY KEY (scenario_id, document_id))")
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        cur.execute("SELECT to_regclass('scenario_settings') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_scenario_settings_table()
        cur.execute("DELETE FROM scenario_reviewer WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM double_blind_suggested WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters)"
                    " VALUES (%s, 'Double blind', 'avian influenza', 'boolean', '{}')", (SID,))
        cur.executemany(
            "INSERT INTO literature_document (id, title, source, abstract, year)"
            " VALUES (%s, %s, 'pubmed', %s, 2024)",
            [(700 + i, f"Paper {i}", "an abstract long enough to be screened") for i in range(4)])
        cur.executemany(
            "INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
            " VALUES (%s, %s, %s)",
            [(SID, 700 + i, 0.9 - i * 0.05) for i in range(4)])
        db_conn.commit()
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM scenario_reviewer WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM double_blind_suggested WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        db_conn.commit()


def _client():
    from fastapi.testclient import TestClient
    return TestClient(main.app)


KEY = {"X-API-Key": "test-write-key"}


def _vote(c, doc_id: int, status: str, code: str):
    return c.post(f"/user-scenarios/{SID}/double-blind/decision", headers=KEY,
                  json={"article_id": doc_id, "status": status, "reviewer_code": code})


def _register(c, code: str):
    """What the panel does before its first read: a read registers nobody any more."""
    r = c.post(f"/user-scenarios/{SID}/double-blind/register?reviewer_code={code}", headers=KEY)
    assert r.status_code == 200, r.text
    return r.json()


# ── 1. Le 500 ────────────────────────────────────────────────────────────────

def test_a_decision_returns_200_and_is_actually_stored(seeded):
    r = _vote(_client(), 700, "included", R1)
    assert r.status_code == 200, r.text
    assert r.json()["reviewer"] == 1
    with seeded.cursor() as cur:
        cur.execute("SELECT reviewer_1_status FROM article_scenarios"
                    " WHERE scenario_id = %s AND document_id = 700", (SID,))
        assert cur.fetchone()[0] == "included", (
            "le vote n'a pas été écrit : la transaction était annulée par un TypeError")


# ── 2. Le rôle vient du serveur ──────────────────────────────────────────────

def test_two_codes_get_two_different_roles(seeded):
    c = _client()
    assert _vote(c, 700, "included", R1).json()["reviewer"] == 1
    assert _vote(c, 700, "excluded", R2).json()["reviewer"] == 2, (
        "le second relecteur a reçu le rôle 1 : il écrase le premier et le kappa reste "
        "vide après une journée de screening à deux")
    with seeded.cursor() as cur:
        cur.execute("SELECT reviewer_1_status, reviewer_2_status FROM article_scenarios"
                    " WHERE scenario_id = %s AND document_id = 700", (SID,))
        assert cur.fetchone() == ("included", "excluded")


def test_the_role_of_a_code_never_changes(seeded):
    c = _client()
    _vote(c, 700, "included", R1)
    _vote(c, 700, "excluded", R2)
    assert _vote(c, 701, "included", R1).json()["reviewer"] == 1
    assert _vote(c, 701, "included", R2).json()["reviewer"] == 2


def test_a_third_reviewer_is_refused_rather_than_overwriting_one_of_the_two(seeded):
    c = _client()
    _vote(c, 700, "included", R1)
    _vote(c, 700, "excluded", R2)
    r = _vote(c, 701, "included", "R-3333")
    assert r.status_code == 409, r.text
    assert R1 in r.json()["detail"] and R2 in r.json()["detail"]


def test_a_decision_without_a_reviewer_code_is_refused(seeded):
    r = _client().post(f"/user-scenarios/{SID}/double-blind/decision", headers=KEY,
                       json={"article_id": 700, "status": "included"})
    assert r.status_code == 422
    assert "code" in r.json()["detail"].lower()


def test_the_client_cannot_choose_its_own_role(seeded):
    """`reviewer` est encore accepté dans le corps, et doit être IGNORÉ."""
    c = _client()
    _vote(c, 700, "included", R1)                      # R-1111 devient relecteur 1
    r = c.post(f"/user-scenarios/{SID}/double-blind/decision", headers=KEY,
               json={"article_id": 701, "status": "included", "reviewer": 2,
                     "reviewer_code": R1})
    assert r.status_code == 200, r.text
    assert r.json()["reviewer"] == 1, "le client s'est donné le rôle 2 en le demandant"


def test_the_registration_endpoint_returns_the_role_and_both_codes(seeded):
    c = _client()
    a = c.post(f"/user-scenarios/{SID}/double-blind/register?reviewer_code=1111", headers=KEY)
    assert a.status_code == 200, a.text
    assert a.json()["reviewer"] == 1 and a.json()["reviewer_code"] == R1
    b = c.post(f"/user-scenarios/{SID}/double-blind/register?reviewer_code=R-2222", headers=KEY)
    assert b.json()["reviewer"] == 2
    assert b.json()["registered"] == {"1": R1, "2": R2}


# ── 3. L'arbitrage ne fabrique plus la concordance ───────────────────────────

def test_a_vote_is_written_once_and_an_arbitration_cannot_rewrite_it(seeded):
    c = _client()
    _vote(c, 700, "included", R1)
    _vote(c, 700, "excluded", R2)
    again = _vote(c, 700, "excluded", R1)
    assert again.status_code == 409, (
        "un second vote du même relecteur a été accepté : c'est ainsi que l'arbitrage "
        "réécrivait un vote et fabriquait la concordance que comptait le kappa")
    with seeded.cursor() as cur:
        cur.execute("SELECT reviewer_1_status, reviewer_2_status, kappa_resolved"
                    " FROM article_scenarios WHERE scenario_id = %s AND document_id = 700",
                    (SID,))
        r1, r2, resolved = cur.fetchone()
    assert (r1, r2) == ("included", "excluded")
    assert resolved is False, "un désaccord a été marqué résolu"


def test_the_arbitration_route_exists_for_a_real_scenario(seeded):
    c = _client()
    _vote(c, 700, "included", R1)
    _vote(c, 700, "excluded", R2)
    r = c.post(f"/user-scenarios/{SID}/double-blind/resolve"
               f"?article_id=700&final_status=included", headers=KEY)
    assert r.status_code == 200, r.text
    with seeded.cursor() as cur:
        cur.execute("SELECT reviewer_1_status, reviewer_2_status, kappa_final_status,"
                    " screening_status FROM article_scenarios"
                    " WHERE scenario_id = %s AND document_id = 700", (SID,))
        r1, r2, final, screening = cur.fetchone()
    assert (r1, r2) == ("included", "excluded"), "l'arbitrage a modifié un vote"
    assert final == "included" and screening == "included"


def test_the_kappa_counts_the_two_real_votes(seeded):
    c = _client()
    for doc in (700, 701, 702):
        _vote(c, doc, "included", R1)
    _vote(c, 700, "included", R2)
    _vote(c, 701, "excluded", R2)
    _vote(c, 702, "included", R2)
    k = c.get(f"/user-scenarios/{SID}/double-blind/kappa").json()
    assert k["n_evaluated"] == 3
    assert k["conflicts"] == 1
    assert k["kappa"] is not None


def test_a_conflict_names_the_two_reviewers(seeded):
    c = _client()
    _vote(c, 700, "included", R1)
    _vote(c, 700, "excluded", R2)
    rows = c.get(f"/user-scenarios/{SID}/double-blind/conflicts").json()
    assert len(rows) == 1
    assert rows[0]["reviewer_1_code"] == R1 and rows[0]["reviewer_2_code"] == R2, (
        "le panneau affichait ces deux colonnes alors qu'elles n'existaient nulle part : "
        "un conflit ne nommait personne")


# ── 4. Il est possible de voter ──────────────────────────────────────────────

def test_the_queue_offers_the_relevant_articles_this_reviewer_has_not_judged(seeded):
    c = _client()
    _register(c, R1)
    _register(c, R2)
    q = c.get(f"/user-scenarios/{SID}/double-blind/queue?reviewer_code={R1}").json()
    assert q["reviewer"] == 1
    assert q["remaining"] == 4 and len(q["articles"]) == 4
    # Trié par pertinence : on ne fait pas juger n'importe quoi en premier.
    assert [a["id"] for a in q["articles"]] == [700, 701, 702, 703]
    _vote(c, 700, "included", R1)
    q2 = c.get(f"/user-scenarios/{SID}/double-blind/queue?reviewer_code={R1}").json()
    assert q2["remaining"] == 3
    assert 700 not in [a["id"] for a in q2["articles"]]
    # Et le lot de l'AUTRE relecteur est intact : chacun juge en aveugle.
    q3 = c.get(f"/user-scenarios/{SID}/double-blind/queue?reviewer_code={R2}").json()
    assert q3["reviewer"] == 2 and q3["remaining"] == 4


def test_the_queue_leaves_out_what_the_review_did_not_retain(seeded):
    """Le lot est le sous-ensemble pertinent : on ne demande pas de juger un article que
    la revue a écarté."""
    with seeded.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET screening_status = 'excluded'"
                    " WHERE scenario_id = %s AND document_id = 703", (SID,))
        cur.execute("UPDATE literature_document SET is_duplicate = TRUE WHERE id = 702")
        seeded.commit()
    c = _client()
    _register(c, R1)
    q = c.get(f"/user-scenarios/{SID}/double-blind/queue?reviewer_code={R1}").json()
    assert [a["id"] for a in q["articles"]] == [700, 701]
    assert q["remaining"] == 2


# ── 5. Relire ses décisions, et revenir dessus ───────────────────────────────
# Un vote partait et disparaissait : la file ne montre que ce qui reste à juger, donc
# rien ne disait ce qu'on avait déjà décidé, ni ne permettait d'y revenir. Un screening
# se relit, et une décision se corrige. Le chemin est explicite, parce que le vote
# ordinaire s'écrit une fois (cf. le test de l'arbitrage ci-dessus).

def _history(c, code: str):
    r = c.get(f"/user-scenarios/{SID}/double-blind/decisions", params={"reviewer_code": code})
    assert r.status_code == 200, r.text
    return r.json()


def _change(c, doc_id: int, status: str, code: str, reason: str | None = None):
    return c.post(f"/user-scenarios/{SID}/double-blind/decision/change", headers=KEY,
                  json={"article_id": doc_id, "status": status,
                        "reason": reason, "reviewer_code": code})


def test_a_reviewer_can_read_back_what_they_decided(seeded):
    c = _client()
    _vote(c, 700, "included", R1)
    _vote(c, 701, "excluded", R1)
    h = _history(c, R1)
    assert (h["total"], h["included"], h["excluded"]) == (2, 1, 1)
    got = {d["id"]: d for d in h["decisions"]}
    assert got[700]["my_status"] == "included" and got[701]["my_status"] == "excluded"
    assert got[700]["decided_at"], "sans horodatage, un historique n'a pas d'ordre"
    # The other reviewer's history is their own, and starts empty (once registered: a
    # read does not register a code).
    _register(c, R2)
    assert _history(c, R2)["total"] == 0


def test_an_exclusion_carries_its_reason(seeded):
    c = _client()
    r = c.post(f"/user-scenarios/{SID}/double-blind/decision", headers=KEY,
               json={"article_id": 700, "status": "excluded",
                     "reason": "wrong population", "reviewer_code": R1})
    assert r.status_code == 200, r.text
    assert _history(c, R1)["decisions"][0]["my_reason"] == "wrong population"


def test_a_decision_can_be_changed_and_says_what_it_undoes(seeded):
    c = _client()
    _vote(c, 700, "included", R1)
    _vote(c, 700, "included", R2)          # agreement, so the pair is resolved
    r = _change(c, 700, "excluded", R1, reason="wrong outcome")
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["was"], body["now"]) == ("included", "excluded")
    assert body["changes"] == 1 and body["agreement_recomputed"] is True
    with seeded.cursor() as cur:
        cur.execute("SELECT reviewer_1_status, reviewer_1_reason, kappa_resolved,"
                    " kappa_final_status FROM article_scenarios"
                    " WHERE scenario_id = %s AND document_id = 700", (SID,))
        status, reason, resolved, final = cur.fetchone()
    assert (status, reason) == ("excluded", "wrong outcome")
    # L'accord portait sur l'ancien vote : il ne tient plus, et la paire est réglée de
    # nouveau aussitôt, « exclu » contre « inclus », un conflit à arbitrer (audit A3-21).
    assert resolved is False and final == "conflict", (
        "l'accord portait sur l'ancien vote : la paire doit être réglée de nouveau")
    assert body["final_status"] == "conflict" and body["screening_status"] == "pending"
    assert _history(c, R1)["decisions"][0]["changes"] == 1


def test_undoing_a_decision_puts_the_article_back_in_the_queue(seeded):
    c = _client()
    _vote(c, 700, "excluded", R1)
    assert _history(c, R1)["total"] == 1
    assert _change(c, 700, "undecided", R1).status_code == 200
    assert _history(c, R1)["total"] == 0, "la décision est retirée"
    q = c.get(f"/user-scenarios/{SID}/double-blind/queue",
              params={"reviewer_code": R1, "limit": 50}).json()
    assert 700 in [a["id"] for a in q["articles"]], "l'article revient à juger"


def test_changing_a_decision_nobody_made_is_refused(seeded):
    assert _change(_client(), 701, "excluded", R1).status_code == 409


# ── 6. Un vote changé règle la paire de nouveau (audit A3-21) ────────────────
# Le vote réglait la paire, le changement de vote non : après « inclus, inclus », un
# relecteur qui passait à « exclu » laissait la revue sur « inclus », sans conflit à
# arbitrer, et le modèle de la file n'apprenait pas le nouveau vote.

def _pair(conn, doc_id: int):
    with conn.cursor() as cur:
        cur.execute("SELECT screening_status, kappa_resolved, kappa_final_status FROM article_scenarios"
                    " WHERE scenario_id = %s AND document_id = %s", (SID, doc_id))
        return cur.fetchone()


def test_include_include_then_one_change_gives_pending_and_one_conflict(seeded, monkeypatch):
    from conftest import patch_app
    retrained: list[str] = []
    patch_app(monkeypatch, "schedule_retrain", lambda sid: retrained.append(sid) or True)
    c = _client()
    _vote(c, 701, "included", R1)
    _vote(c, 701, "included", R2)
    assert _pair(seeded, 701) == ("included", True, "included")
    retrained.clear()
    r = _change(c, 701, "excluded", R2, reason="wrong outcome")
    assert r.status_code == 200, r.text
    assert (r.json()["agreement"], r.json()["final_status"]) == (False, "conflict")
    assert _pair(seeded, 701) == ("pending", False, "conflict"), (
        "la revue restait sur « inclus » après un désaccord")
    conflicts = c.get(f"/user-scenarios/{SID}/double-blind/conflicts").json()
    assert [x["id"] for x in conflicts] == [701], "exactement un conflit, à arbitrer"
    assert retrained == [SID], "un vote changé enseigne la file comme un vote nouveau"


def test_a_change_that_restores_agreement_settles_the_pair_again(seeded, monkeypatch):
    from conftest import patch_app
    patch_app(monkeypatch, "schedule_retrain", lambda sid: True)
    c = _client()
    _vote(c, 702, "included", R1)
    _vote(c, 702, "excluded", R2)
    assert _pair(seeded, 702) == ("pending", False, "conflict")
    body = _change(c, 702, "excluded", R1).json()
    assert (body["agreement"], body["final_status"], body["screening_status"]) == (True, "excluded", "excluded")
    assert _pair(seeded, 702) == ("excluded", True, "excluded")
    assert c.get(f"/user-scenarios/{SID}/double-blind/conflicts").json() == []


def test_withdrawing_one_vote_of_a_settled_pair_unsettles_the_review(seeded, monkeypatch):
    from conftest import patch_app
    patch_app(monkeypatch, "schedule_retrain", lambda sid: True)
    c = _client()
    _vote(c, 703, "excluded", R1)
    _vote(c, 703, "excluded", R2)
    assert _pair(seeded, 703) == ("excluded", True, "excluded")
    body = _change(c, 703, "undecided", R1).json()
    assert (body["agreement"], body["final_status"]) == (None, None)
    assert _pair(seeded, 703) == ("pending", False, None), (
        "une seule voix ne décide rien : l'exclusion de la paire ne tient plus")


def test_a_change_of_a_lone_vote_decides_nothing(seeded, monkeypatch):
    from conftest import patch_app
    patch_app(monkeypatch, "schedule_retrain", lambda sid: True)
    c = _client()
    _vote(c, 700, "included", R1)
    assert _pair(seeded, 700) == (None, False, None)
    assert _change(c, 700, "excluded", R1).status_code == 200
    assert _pair(seeded, 700) == (None, False, None), "un vote seul ne touche pas la revue"
