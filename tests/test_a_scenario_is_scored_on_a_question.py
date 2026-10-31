"""Les deux scores de pertinence jugent sur une QUESTION, pas sur une stratégie.

Le cosinus d'un plongement et le cross-encoder de Cohere comparent chaque article à un
texte. Ce texte était la requête du scénario, donc sur une revue de partenaire une
stratégie booléenne de 3 211 caractères de termes MeSH, de synonymes et de parenthèses,
une fois les tags de champ retirés. Or ces deux modèles sont entraînés sur des questions
en langue naturelle : mesurés par la sonde `/relevance-probe` sur les 1 467 décisions de
l'équipe de l'ISS, les deux classaient au hasard (AUC 0,538 et 0,512), et la même question
écrite en une phrase les relève tous les deux.

Un scénario peut donc porter sa question. Ce fichier pine ce qui la rend sûre :

  1. la phrase ne touche à RIEN de ce qui définit le corpus : la stratégie dit quels
     articles entrent, la question dit seulement comment ils sont ordonnés ;
  2. une revue qui porte déjà des scores n'en gagne JAMAIS une toute seule, parce que ses
     scores répondraient alors à une question et son ordre à une autre, et qu'il faudrait
     tout repayer pour les réconcilier. Les quatre revues des partenaires restent où elles
     sont ;
  3. un scénario neuf la reçoit une fois, au premier populate, et le modèle n'est pas
     redemandé au passage suivant ;
  4. les DEUX scores reçoivent le même texte, sinon l'ordre et la porte divergeraient ;
  5. réécrire la question rend le prochain balayage COMPLET : sinon des scores répondant à
     l'ancienne question resteraient en base pour toujours ;
  6. ce que le modèle rend n'est accepté que si c'est une phrase : une stratégie recopiée
     est exactement le texte qu'on cherche à quitter.
"""
import json
import types

import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from api import relevance as R  # noqa: E402
from api import search as S  # noqa: E402
from conftest import ensure_document_columns, patch_app  # noqa: E402

SID = "usr-question-test"
IDS = (9981, 9982)

#: Une stratégie booléenne : c'est ce qu'un relecteur colle, et ce que les deux scores
#: recevaient. Courte ici, mais de la même forme que les 3 211 caractères de production.
BOOLEAN = ('("avian influenza"[tiab] OR "H5N1"[tiab]) AND ("poultry workers"[tiab] '
           'OR cullers[tiab]) AND (seroprevalence[tiab] OR exposure[tiab])')

#: La phrase mesurée sur les décisions de l'ISS, raccourcie : une question, pas une liste.
QUESTION = ("Studies of human exposure and transmission risk for highly pathogenic avian "
            "influenza in occupationally exposed groups such as poultry workers and "
            "cullers, their seroprevalence and risk factors.")


class _Completions:
    def __init__(self, answer, seen: list):
        self.answer, self.seen = answer, seen

    def create(self, **kw):
        self.seen.append(kw)
        content = self.answer(kw) if callable(self.answer) else self.answer
        msg = types.SimpleNamespace(
            content=content if isinstance(content, str) else json.dumps(content))
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg,
                                                                    finish_reason="stop")])


class _NoDb:
    """Toute connexion échoue : le cache persistant est sauté, dans les deux sens."""

    def connect(self):
        raise RuntimeError("no database in this test")

    def begin(self):
        raise RuntimeError("no database in this test")


@pytest.fixture
def model(monkeypatch):
    """Installe un modèle qui répond `answer` ; renvoie la liste de ses requêtes."""
    import llm_usage

    seen: list = []

    def install(answer):
        class _Client:
            def __init__(self, *a, **k):
                self.chat = types.SimpleNamespace(completions=_Completions(answer, seen))

        monkeypatch.setattr(llm_usage, "MeteredOpenAI", _Client)
        return seen

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(S, "_SCORING_QUESTION_CACHE", {})
    monkeypatch.setattr(S, "engine", _NoDb())
    return install


# ── Ce que le modèle écrit, et ce qui est refusé ──────────────────────────────

def test_the_prompt_asks_for_prose_and_forbids_the_em_dash():
    """La règle de la maison : un prompt qui produit du texte redemande toujours de ne pas
    écrire le tiret cadratin. Et il doit interdire les opérateurs, faute de quoi le modèle
    rend la stratégie de départ."""
    prompt = S._SCORING_QUESTION_SYSTEM_PROMPT
    assert "Never write the em dash character" in prompt
    for forbidden in ("no Boolean operators", "no field tags", "One or two sentences"):
        assert forbidden in prompt, forbidden
    assert '{"question"' in prompt


def test_the_question_is_written_from_the_strategy(model):
    seen = model({"question": QUESTION})
    assert S._generate_scoring_question(BOOLEAN) == QUESTION
    assert len(seen) == 1
    # DÉTERMINISTE, comme la stratégie : la même stratégie donne toujours la même phrase,
    # sans quoi deux scénarios de la même revue n'auraient pas le même ordre.
    assert seen[0]["temperature"] == 0 and seen[0]["seed"] == 42
    assert BOOLEAN in seen[0]["messages"][1]["content"]


def test_a_strategy_recopied_is_not_a_question(model):
    """LE refus qui compte. Un modèle qui renvoie la stratégie rendrait exactement le texte
    dont on part : mieux vaut pas de question du tout, et la requête reste."""
    model({"question": BOOLEAN})
    assert S._generate_scoring_question(BOOLEAN) == ""


def test_a_question_too_short_is_refused(model):
    model({"question": "Avian influenza."})
    assert S._generate_scoring_question(BOOLEAN) == ""


def test_nothing_from_the_model_means_no_question(model):
    model({"question": ""})
    assert S._generate_scoring_question(BOOLEAN) == ""


def test_without_a_key_the_model_is_not_called(model, monkeypatch):
    seen = model({"question": QUESTION})
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert S._generate_scoring_question(BOOLEAN) == ""
    assert seen == []


def test_the_question_is_bounded_and_folded_to_one_line(model):
    long = "Studies of human exposure to avian influenza " + ("and of its subtypes " * 400)
    model({"question": "  " + long.replace("and of", "and\nof", 1) + "  "})
    got = S._generate_scoring_question(BOOLEAN)
    assert len(got) == S.SCORING_QUESTION_MAX_CHARS
    assert "\n" not in got and "  " not in got


def test_the_memory_cache_spares_the_second_call(model):
    seen = model({"question": QUESTION})
    assert S._generate_scoring_question(BOOLEAN) == QUESTION
    assert S._generate_scoring_question(BOOLEAN) == QUESTION
    assert len(seen) == 1, "la question a été repayée"
    # Et une AUTRE stratégie ne lit pas la question de la première.
    assert S._scoring_question_cache_key(BOOLEAN) != S._scoring_question_cache_key("other")


# ── En base : qui en gagne une, qui n'en gagne jamais ─────────────────────────

def _engine_ok() -> bool:
    try:
        with main.engine.connect():
            return True
    except Exception:                                        # noqa: BLE001
        return False


@pytest.fixture()
def seeded(db_conn):
    """Un scénario dont la requête est la stratégie booléenne, et deux articles."""
    if not _engine_ok():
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
        main._ensure_scoring_tables()                 # created at startup by the app, needed below
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"),
                         ("is_duplicate", "BOOLEAN DEFAULT FALSE")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        for col, typ in (("similarity_score", "DOUBLE PRECISION"),
                         ("rerank_score", "DOUBLE PRECISION")):
            cur.execute(f"ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS {col} {typ}")
        for col, typ in (("scoring_question", "TEXT"), ("scoring_question_by", "VARCHAR(16)")):
            cur.execute(f"ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))
        cur.execute("DELETE FROM scenario_score_pass WHERE scenario_id = %s", (SID,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned, kind) "
                    "VALUES (%s, 'Question', %s, 'boolean', '{}', TRUE, 'review')",
                    (SID, BOOLEAN))
        cur.execute("""
            INSERT INTO literature_document (id, title, abstract, source, is_duplicate, project_context)
            VALUES (9981, 'Cullers', 'A cross-sectional study of exposure among poultry cullers.', 'pubmed', FALSE, 'literev'),
                   (9982, 'Markets', 'A cohort study of exposure at live bird markets.', 'pubmed', FALSE, 'literev')
        """)
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id) "
                    "VALUES (%s, 9981), (%s, 9982)", (SID, SID))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))
        cur.execute("DELETE FROM scenario_score_pass WHERE scenario_id = %s", (SID,))
        if created:
            cur.execute("DROP TABLE document_chunk")


def _stored_question(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT scoring_question, scoring_question_by FROM user_scenarios "
                    "WHERE id = %s", (SID,))
        return cur.fetchone()


def _score(conn, doc_id: int, value: float) -> None:
    with conn.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET similarity_score = %s "
                    "WHERE scenario_id = %s AND document_id = %s", (value, SID, doc_id))


def test_a_review_that_already_carries_scores_never_gains_a_question(seeded, monkeypatch):
    """LA borne. Les quatre revues des partenaires portent des centaines de milliers de
    scores : une question écrite sous elles leur donnerait des scores qui répondent à un
    texte et un ordre qui en répond à un autre, et il faudrait tout repayer."""
    _score(seeded, 9981, 0.42)
    patch_app(monkeypatch, "_generate_scoring_question",
              lambda q: pytest.fail("le modèle a été appelé sur une revue déjà scorée"))
    assert R.ensure_scoring_question(SID, BOOLEAN) is None
    assert _stored_question(seeded) == (None, None)
    # Et les deux scores lisent toujours la stratégie, au caractère près.
    assert R.scoring_query_text(SID, BOOLEAN) == BOOLEAN


def test_a_new_scenario_gains_its_question_once(seeded, monkeypatch):
    calls: list[str] = []
    patch_app(monkeypatch, "_generate_scoring_question",
              lambda q: calls.append(q) or QUESTION)
    assert R.ensure_scoring_question(SID, BOOLEAN) == QUESTION
    assert _stored_question(seeded) == (QUESTION, "model")
    # Le passage suivant ne redemande rien : la colonne est posée.
    assert R.ensure_scoring_question(SID, BOOLEAN) is None
    assert len(calls) == 1
    assert R.scoring_query_text(SID, BOOLEAN) == QUESTION


def test_a_query_that_is_already_a_sentence_costs_no_model_call(seeded, monkeypatch):
    """Une requête en langage naturel EST la question. On enregistre "" pour ne plus
    reposer la question, et les deux scores lisent la requête."""
    patch_app(monkeypatch, "_generate_scoring_question",
              lambda q: pytest.fail("le modèle a été appelé sur une phrase"))
    sentence = "How are poultry workers exposed to avian influenza?"
    assert R.ensure_scoring_question(SID, sentence) == ""
    assert _stored_question(seeded) == ("", "query")
    assert R.scoring_query_text(SID, sentence) == sentence
    assert R.ensure_scoring_question(SID, sentence) is None


def test_a_model_that_answers_nothing_leaves_the_question_open(seeded, monkeypatch):
    """Rien n'est enregistré : les scores lisent la stratégie, et le prochain populate
    reposera la question. Un repli bricolé déplacerait le sous-ensemble pertinent."""
    patch_app(monkeypatch, "_generate_scoring_question", lambda q: "")
    assert R.ensure_scoring_question(SID, BOOLEAN) is None
    assert _stored_question(seeded) == (None, None)


def test_an_unknown_scenario_is_scored_on_the_query(seeded):
    """Jamais bloquante : sans ligne, sans colonne, ou sur une base en panne, la question
    est vide et les deux scores retrouvent exactement leur ancien comportement."""
    assert R.scenario_scoring_question("usr-does-not-exist") == ""
    assert R.scoring_query_text("usr-does-not-exist", BOOLEAN) == BOOLEAN


# ── Les deux scores reçoivent la même question ────────────────────────────────

def test_the_semantic_score_compares_articles_to_the_question(seeded, monkeypatch):
    import llm_usage

    embedded: list[str] = []

    class _Client:
        def __init__(self, *a, **k):
            self.embeddings = types.SimpleNamespace(create=self._create)

        def _create(self, model, input):                     # noqa: A002 - l'API d'OpenAI
            embedded.append(input)
            return types.SimpleNamespace(data=[types.SimpleNamespace(embedding=[0.0] * 1536)])

    monkeypatch.setattr(llm_usage, "MeteredOpenAI", _Client)
    R.store_scoring_question(SID, QUESTION, by="reviewer")
    R._run_semantic_rerank_inline(SID, BOOLEAN)
    assert embedded and embedded[0] == QUESTION, "le plongement lit encore la stratégie"


def test_the_cross_encoder_compares_articles_to_the_question(seeded, monkeypatch):
    seen: list[str] = []
    # Le cross-encoder est ÉTEINT par défaut (il classe moins bien que le cosinus, cf.
    # tests/test_the_cross_encoder_is_off_and_spends_nothing.py). Ce qui est pinné ici
    # reste vrai quand on le rallume : les deux scores reçoivent LE MÊME texte.
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", True)
    monkeypatch.setenv("COHERE_API_KEY", "co-test")
    patch_app(monkeypatch, "_cohere_rerank",
              lambda q, docs, failure=None: seen.append(q) or [0.5] * len(docs))
    R.store_scoring_question(SID, QUESTION, by="reviewer")
    R._run_cross_encoder_rerank(SID, BOOLEAN)
    assert seen and seen[0] == QUESTION, "le cross-encoder lit encore la stratégie"


def test_without_a_question_the_cross_encoder_reads_the_strategy_as_before(seeded, monkeypatch):
    """L'ancien comportement, au caractère près, pour tout scénario qui n'a pas de
    question : les tags de champ retirés par le balayage, et rien d'autre."""
    seen: list[str] = []
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", True)
    monkeypatch.setenv("COHERE_API_KEY", "co-test")
    patch_app(monkeypatch, "_cohere_rerank",
              lambda q, docs, failure=None: seen.append(q) or [0.5] * len(docs))
    R._run_cross_encoder_rerank(SID, BOOLEAN)
    assert seen and seen[0] == R.rerank_query_text(BOOLEAN)
    assert "[tiab]" not in seen[0] and "avian influenza" in seen[0]


# ── Réécrire la question refait les scores ────────────────────────────────────

def test_rewriting_the_question_makes_the_next_pass_a_full_one(seeded):
    """L'empreinte du dernier balayage porte sur le texte RÉELLEMENT comparé. Sinon un
    relecteur qui réécrit la phrase garderait pour toujours des scores qui répondent à
    l'ancienne, puisque l'empreinte de la stratégie, elle, n'a pas bougé."""
    R.store_scoring_question(SID, QUESTION, by="reviewer")
    R.note_full_score_pass(SID, BOOLEAN, "semantic")
    assert R.needs_full_score_pass(SID, BOOLEAN, "semantic") is False
    R.store_scoring_question(SID, QUESTION + " Also environmental persistence.", by="reviewer")
    assert R.needs_full_score_pass(SID, BOOLEAN, "semantic") is True


# ── L'écran : lire la question, l'écrire, la retirer ──────────────────────────

def _client():
    from fastapi.testclient import TestClient
    return TestClient(main.app)


def test_the_endpoint_needs_the_key(seeded):
    r = _client().put(f"/user-scenarios/{SID}/scoring-question", json={"question": QUESTION})
    assert r.status_code in (401, 403), r.text


def test_a_scored_review_refuses_the_first_call_and_says_what_it_would_cost(seeded, monkeypatch):
    """La seule protection des revues en cours, puisque refaire leurs scores se paie : le
    premier appel est refusé, avec le nombre de scores concernés, et rien n'est écrit. Pas
    même un appel au modèle, qui serait dépensé pour un refus."""
    _score(seeded, 9981, 0.42)
    patch_app(monkeypatch, "_generate_scoring_question",
              lambda q: pytest.fail("le modèle a été appelé avant le refus"))
    r = _client().put(f"/user-scenarios/{SID}/scoring-question", json={},
                      headers={"X-API-Key": "test-write-key"})
    assert r.status_code == 409, r.text
    assert "1 article scoré" in r.json()["detail"], r.text
    assert _stored_question(seeded) == (None, None)
    assert R.scoring_query_text(SID, BOOLEAN) == BOOLEAN


def test_a_reviewer_writes_the_question_and_is_told_what_it_costs(seeded):
    _score(seeded, 9981, 0.42)
    R.note_full_score_pass(SID, BOOLEAN, "semantic")
    R.note_full_score_pass(SID, BOOLEAN, "rerank")
    r = _client().put(f"/user-scenarios/{SID}/scoring-question",
                      json={"question": QUESTION, "confirm": True},
                      headers={"X-API-Key": "test-write-key"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["question"] == QUESTION and body["scoring_question_by"] == "reviewer"
    assert body["scored_articles"] == 1
    # Les scores en base répondent encore à la stratégie : l'écran le dit, et c'est le
    # prochain passage qui les refait. Enregistrer n'a RIEN rescoré ni déplacé.
    assert body["scores_stale"] is True
    assert _stored_question(seeded) == (QUESTION, "reviewer")
    with seeded.cursor() as cur:
        cur.execute("SELECT similarity_score FROM article_scenarios WHERE scenario_id = %s "
                    "AND document_id = 9981", (SID,))
        assert cur.fetchone()[0] == 0.42


def test_an_empty_question_puts_the_strategy_back(seeded):
    R.store_scoring_question(SID, QUESTION, by="reviewer")
    body = _client().put(f"/user-scenarios/{SID}/scoring-question", json={"question": ""},
                         headers={"X-API-Key": "test-write-key"}).json()
    assert body["question"] is None and body["scoring_question_by"] == "query"
    assert R.scoring_query_text(SID, BOOLEAN) == BOOLEAN


def test_asking_the_model_for_one_writes_it(seeded, monkeypatch):
    patch_app(monkeypatch, "_generate_scoring_question", lambda q: QUESTION)
    body = _client().put(f"/user-scenarios/{SID}/scoring-question", json={},
                         headers={"X-API-Key": "test-write-key"}).json()
    assert body["question"] == QUESTION and body["scoring_question_by"] == "model"
    # Aucun score en base : rien n'est périmé, et le premier passage utilisera la phrase.
    assert body["scored_articles"] == 0 and body["scores_stale"] is False


def test_a_model_that_answers_nothing_is_said_not_guessed(seeded, monkeypatch):
    patch_app(monkeypatch, "_generate_scoring_question", lambda q: "")
    r = _client().put(f"/user-scenarios/{SID}/scoring-question", json={},
                      headers={"X-API-Key": "test-write-key"})
    assert r.status_code == 503
    assert _stored_question(seeded) == (None, None)


# ── Proposée AVANT la recherche, et portée par le scénario neuf ───────────────

def test_a_strategy_can_be_asked_its_question_before_a_scenario_exists(seeded, monkeypatch):
    """L'écran de recherche la propose pendant que la stratégie est encore modifiable.
    Rien n'est écrit : c'est une proposition, pas une décision."""
    patch_app(monkeypatch, "_generate_scoring_question", lambda q: QUESTION)
    body = _client().post("/scoring-question", json={"query": BOOLEAN}).json()
    assert body == {"question": QUESTION, "chars": len(QUESTION),
                    "strategy_chars": len(BOOLEAN), "input_kind": "boolean"}
    assert _stored_question(seeded) == (None, None)


def test_a_sentence_has_no_question_to_propose(monkeypatch):
    """Une requête qui est déjà une phrase EST la question : rien à proposer, et pas un
    appel au modèle pour l'apprendre."""
    patch_app(monkeypatch, "_generate_scoring_question",
              lambda q: pytest.fail("le modèle a été appelé sur une phrase"))
    body = _client().post("/scoring-question",
                          json={"query": "How are poultry workers exposed to avian influenza?"}).json()
    assert body["question"] is None and body["input_kind"] == "natural"


def test_the_question_read_at_the_search_travels_with_the_new_scenario(db_conn, monkeypatch):
    """Ce sur quoi les scores jugeront est ce que l'utilisateur a vu, et a pu réécrire,
    avant de chercher : le premier populate n'a donc plus de question à poser."""
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    patch_app(monkeypatch, "_generate_scoring_question",
              lambda q: pytest.fail("le modèle a été appelé alors que la phrase était fournie"))
    patch_app(monkeypatch, "_launch_full_pipeline", lambda *a, **kw: None)
    made = _client().post("/user-scenarios", headers={"X-API-Key": "test-write-key"},
                          json={"name": "Question portée", "query": BOOLEAN, "mode": "boolean",
                                "filters": {}, "pinned": False,
                                "scoring_question": QUESTION, "scoring_question_by": "reviewer"})
    assert made.status_code in (200, 201), made.text
    sid = made.json()["id"]
    try:
        with db_conn.cursor() as cur:
            cur.execute("SELECT scoring_question, scoring_question_by FROM user_scenarios "
                        "WHERE id = %s", (sid,))
            assert cur.fetchone() == (QUESTION, "reviewer")
        assert R.scoring_query_text(sid, BOOLEAN) == QUESTION
        # La colonne est posée : le populate ne repose pas la question (le modèle plus haut
        # échouerait le test s'il était appelé).
        assert R.ensure_scoring_question(sid, BOOLEAN) is None
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))


def test_a_better_prompt_reaches_the_strategies_already_seen(monkeypatch):
    """LE piège du cache. La question est mise en cache sous le texte de la stratégie :
    sans la version du prompt dans la clé, une phrase déjà écrite serait resservie pour
    toujours, et améliorer le prompt n'aurait atteint que les stratégies jamais vues."""
    key_now = S._scoring_question_cache_key(BOOLEAN)
    assert key_now.startswith(f"sq{S._SCORING_QUESTION_PROMPT_VERSION}:")
    monkeypatch.setattr(S, "_SCORING_QUESTION_PROMPT_VERSION",
                        S._SCORING_QUESTION_PROMPT_VERSION + 1)
    assert S._scoring_question_cache_key(BOOLEAN) != key_now
    # Y compris pour une stratégie assez longue pour être réduite à son empreinte.
    long = BOOLEAN + " AND (" + " OR ".join(f'"term {i}"[tiab]' for i in range(400)) + ")"
    assert len(long) > 2000
    assert S._scoring_question_cache_key(long).startswith(
        f"sq{S._SCORING_QUESTION_PROMPT_VERSION}:sha256:")


def test_the_prompt_says_to_open_on_the_population(monkeypatch):
    """Une stratégie liste ses groupes de termes dans l'ordre où elle a été écrite ; la
    phrase ne doit pas en hériter. Mesuré sur la stratégie T2.4 HPAI exposition, la
    première version ouvrait sur la supertransmission et le genre."""
    prompt = S._SCORING_QUESTION_SYSTEM_PROMPT
    assert "OPEN with the population" in prompt
    assert "must not inherit that order" in prompt


def test_changing_the_strategy_says_the_question_answers_the_old_one(seeded):
    R.store_scoring_question(SID, QUESTION, by="reviewer")
    body = _client().put(f"/user-scenarios/{SID}/search-strategy",
                         json={"general": '"avian influenza"[tiab] AND poultry[tiab]'},
                         headers={"X-API-Key": "test-write-key"}).json()
    assert body["scoring_question_stale"] is True
    # Et la phrase n'a pas été réécrite dans le dos du relecteur.
    assert R.scenario_scoring_question(SID) == QUESTION


def test_a_scenario_without_a_question_implies_nothing_when_the_strategy_changes(seeded):
    body = _client().put(f"/user-scenarios/{SID}/search-strategy",
                         json={"general": '"avian influenza"[tiab] AND poultry[tiab]'},
                         headers={"X-API-Key": "test-write-key"}).json()
    assert body["scoring_question_stale"] is False


def test_the_refusal_says_the_threshold_has_to_be_chosen_again(seeded):
    """Un autre texte donne une autre échelle de scores : le seuil ne découpe plus le même
    sous-ensemble. Mesuré sur les décisions de l'ISS, à seuil inchangé, le nombre
    d'articles retenus qui le passent change du simple au quintuple."""
    _score(seeded, 9981, 0.42)
    r = _client().put(f"/user-scenarios/{SID}/scoring-question", json={"question": QUESTION},
                      headers={"X-API-Key": "test-write-key"})
    assert r.status_code == 409
    assert "seuil" in r.json()["detail"]


def test_the_strategy_tab_reads_the_question_beside_the_strategy(seeded):
    R.store_scoring_question(SID, QUESTION, by="reviewer")
    body = _client().get(f"/user-scenarios/{SID}/search-strategy").json()
    assert body["scoring_question"] == QUESTION
    assert body["scoring_question_by"] == "reviewer"
