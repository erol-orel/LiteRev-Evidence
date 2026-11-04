"""Le rerank ne notait qu'une partie du corpus, et rien ne le disait.

Mesuré sur l'installation : 22 562 des 35 363 lignes pertinentes n'avaient aucun score
de rerank, soit 63,8 %, et 5 scénarios sur 31 seulement étaient complets. Trois causes,
chacune épinglée ici :

1. UN PLAFOND DE 1000 en dur dans la signature, qu'aucun appelant ne surchargeait.
   10 480 lignes de 7 scénarios tombaient au-delà du millième rang.
2. LA SÉLECTION LISAIT LE SEUIL au moment du lancement, donc tout ce qui passait sous le
   curseur n'était jamais envoyé. La preuve était une partition parfaite : sur HPAI, plus
   bas score noté 0.303309, plus haut non noté 0.299115, rien entre les deux. Une
   variable continue ne se partitionne pas toute seule. Et c'est précisément l'article
   sous le seuil dont on a besoin du score pour décider de le faire entrer.
3. UN SEUL APPEL pour tout le lot : un scénario de 3 424 candidats les envoyait ensemble,
   et la moindre erreur rendait 0, perdant le travail entier.

Le quatrième défaut n'est pas dans la fonction mais autour : le cross-encoder était
INATTEIGNABLE depuis le chemin automatique normal, parce que son appel était gardé par
`if _pipeline_callback is None` alors que le pipeline complet passe un callback. Huit
scénarios n'avaient aucun score pour cette seule raison.
"""
import os

import pytest

pytest.importorskip("fastapi")

import main
from api import relevance as R

SID = "rerank-cov"


# ─── Ce qui se lit sans base ─────────────────────────────────────────────────

def test_there_is_no_default_cap_any_more():
    assert R.RERANK_MAX_ARTICLES == 0, "un plafond par défaut est revenu"


def test_a_cap_is_still_available_as_an_operational_fallback():
    assert "RERANK_MAX_ARTICLES" in R.__dict__
    from api.core import _env_int
    assert _env_int("RERANK_MAX_ARTICLES", 0, 0) == 0


def test_the_batch_size_is_small_enough_for_one_request():
    assert 1 <= R._RERANK_BATCH <= 1000


def test_the_pipeline_no_longer_hides_the_cross_encoder_behind_the_callback_guard():
    """La cause des 8 scénarios à zéro : le garde était vrai seulement sur /populate."""
    import inspect

    from api import pipeline as P
    # Le travail d'après-recherche vit dans `_post_search_background` ; le populate le lance
    # sans condition sur le chemin (pipeline ou /populate).
    populate = inspect.getsource(P._run_user_scenario_populate)
    i = populate.index("_post_search_background")
    before = populate[max(0, i - 1200):i]
    assert "if _pipeline_callback is None:" not in before, (
        "le garde qui rendait le cross-encoder inatteignable est revenu")
    assert "_run_cross_encoder_rerank(" in inspect.getsource(P._post_search_background)


# ─── Contre une vraie base, avec un Cohere simulé ────────────────────────────

@pytest.fixture(autouse=True)
def _cross_encoder_on(monkeypatch):
    """Le cross-encoder est ÉTEINT en production depuis qu'on l'a mesuré : sur les
    décisions de l'ISS il classe moins bien que le cosinus, qui est gratuit (cf.
    tests/test_the_cross_encoder_is_off_and_spends_nothing.py, qui pine l'extinction).

    Ce fichier-ci pine le BALAYAGE et l'appel : comment il sélectionne, comment il
    découpe en lots, ce qu'il réessaie et ce qu'il refuse de réessayer. Tout cela reste
    vrai quand on le rallume, et c'est justement ce qu'on veut garder testé pour le jour
    où on le rallumerait. Il est donc allumé pour ce fichier, et pour lui seul."""
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", True)


@pytest.fixture()
def seeded(db_conn, monkeypatch, engine):
    monkeypatch.setenv("COHERE_API_KEY", "test-key")
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute(
            "INSERT INTO user_scenarios (id, name, query, mode, filters) "
            "VALUES (%s, 'Cov', 'hpai', 'boolean', '{}')", (SID,))
        # Un seuil haut : sous l'ancien code, rien sous 0.80 n'était jamais envoyé.
        cur.execute(
            "INSERT INTO scenario_settings (scenario_id, similarity_threshold) VALUES (%s, 0.80)",
            (SID,))
        rows = []
        for i in range(1, 26):
            sim = 0.95 - (i - 1) * 0.03          # de 0.95 à 0.23 : la plupart sous 0.80
            rows.append((i, f"Article {i}", "abstract long enough to be scorable " * 3, sim))
        cur.executemany(
            "INSERT INTO literature_document (id, title, abstract, source, project_context) VALUES (%s, %s, %s, 'pubmed', 'literev')",
            [(r[0], r[1], r[2]) for r in rows])
        cur.executemany(
            "INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
            " VALUES (%s, %s, %s)", [(SID, r[0], r[3]) for r in rows])
        # Un article sans résumé utilisable : il ne peut PAS être noté, jamais.
        cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context)"
                    " VALUES (99, 'No abstract', 'tiny', 'pubmed', 'literev')")
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
                    " VALUES (%s, 99, 0.90)", (SID,))
        # Un doublon : hors corpus par la porte, donc hors du rerank aussi.
        cur.execute("INSERT INTO literature_document (id, title, abstract, is_duplicate, source, project_context)"
                    " VALUES (98, 'Dup', 'abstract long enough to be scorable here', true, 'pubmed', 'literev')")
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
                    " VALUES (%s, 98, 0.90)", (SID,))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))


def _fake_cohere(calls):
    def _f(query, docs, model="rerank-v3.5", **_kw):
        calls.append(len(docs))
        return [0.5] * len(docs)
    return _f


def _scored(db_conn) -> int:
    with db_conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM article_scenarios"
                    " WHERE scenario_id = %s AND rerank_score IS NOT NULL", (SID,))
        return cur.fetchone()[0]


def test_every_scorable_article_is_scored_whatever_the_threshold(seeded, db_conn, monkeypatch):
    """Le coeur : 25 articles, seuil à 0.80, et les 25 sont notés."""
    monkeypatch.setattr(R, "_cohere_rerank", _fake_cohere([]))
    out = R._run_cross_encoder_rerank(SID, "hpai")
    assert out["candidates"] == 25, "la sélection suit encore le seuil"
    assert out["scored"] == 25
    assert _scored(db_conn) == 25


def test_an_article_below_the_threshold_gets_a_score(seeded, db_conn, monkeypatch):
    """Sans quoi on ne peut jamais décider de le faire entrer : c'est le score qui
    manque précisément là où la décision se prend."""
    monkeypatch.setattr(R, "_cohere_rerank", _fake_cohere([]))
    R._run_cross_encoder_rerank(SID, "hpai")
    with db_conn.cursor() as cur:
        cur.execute("SELECT rerank_score FROM article_scenarios"
                    " WHERE scenario_id = %s AND document_id = 25", (SID,))   # sim ~0.23
        assert cur.fetchone()[0] is not None


def test_the_call_is_batched(seeded, monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(R, "_cohere_rerank", _fake_cohere(calls))
    monkeypatch.setattr(R, "_RERANK_BATCH", 10)
    R._run_cross_encoder_rerank(SID, "hpai")
    assert calls == [10, 10, 5], f"un seul envoi, ou un découpage inattendu : {calls}"


def test_a_failing_batch_does_not_lose_the_others(seeded, db_conn, monkeypatch):
    """Avant : une erreur rendait 0 et rien n'était écrit, pour tout le corpus."""
    seen = {"n": 0}

    def _flaky(query, docs, model="rerank-v3.5", **_kw):
        seen["n"] += 1
        if seen["n"] == 2:
            return None                    # le deuxième lot échoue
        return [0.5] * len(docs)

    monkeypatch.setattr(R, "_cohere_rerank", _flaky)
    monkeypatch.setattr(R, "_RERANK_BATCH", 10)
    out = R._run_cross_encoder_rerank(SID, "hpai")
    assert out["batches_failed"] == 1
    assert out["batches_ok"] == 2
    assert _scored(db_conn) == 15          # 10 + 5, le lot du milieu manque
    assert out["scored"] == 15


def test_only_missing_does_not_pay_twice(seeded, db_conn, monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(R, "_cohere_rerank", _fake_cohere(calls))
    R._run_cross_encoder_rerank(SID, "hpai")
    calls.clear()
    with db_conn.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET rerank_score = NULL"
                    " WHERE scenario_id = %s AND document_id IN (3, 7)", (SID,))
    out = R._run_cross_encoder_rerank(SID, "hpai", only_missing=True)
    assert out["candidates"] == 2 and out["scored"] == 2
    assert calls == [2], "le rattrapage a renvoyé des articles déjà notés"


def test_an_article_without_a_usable_abstract_is_never_a_candidate(seeded, monkeypatch):
    monkeypatch.setattr(R, "_cohere_rerank", _fake_cohere([]))
    out = R._run_cross_encoder_rerank(SID, "hpai")
    assert out["candidates"] == 25          # ni le 99 sans résumé, ni le 98 doublon


def test_a_cap_still_works_when_someone_sets_one(seeded, monkeypatch):
    monkeypatch.setattr(R, "_cohere_rerank", _fake_cohere([]))
    out = R._run_cross_encoder_rerank(SID, "hpai", top_k=5)
    assert out["candidates"] == 5


def test_no_key_says_so_rather_than_looking_like_success(seeded, monkeypatch):
    monkeypatch.delenv("COHERE_API_KEY", raising=False)
    out = R._run_cross_encoder_rerank(SID, "hpai")
    assert out["skipped_no_key"] == 1 and out["scored"] == 0


# ─── Ce que le statut raconte ────────────────────────────────────────────────

def test_the_status_reports_real_coverage_not_just_the_in_memory_job(seeded, monkeypatch):
    """« idle » voulait dire « je ne me souviens de rien », pas « à jour » : le job vit en
    mémoire et chaque déploiement le vide."""
    st = main.get_rerank_status(SID)
    assert st["scorable"] == 25
    assert st["missing"] == 25
    assert st["unscorable"] == 1            # l'article sans résumé, dit plutôt que caché
    monkeypatch.setattr(R, "_cohere_rerank", _fake_cohere([]))
    R._run_cross_encoder_rerank(SID, "hpai")
    st2 = main.get_rerank_status(SID)
    assert st2["missing"] == 0 and st2["scorable"] == 25


# ─── La reprise sur limite de débit ──────────────────────────────────────────
# Mesuré en production pendant le rattrapage : sur 119 lots, 99 ont échoué d'affilée
# après une vingtaine de succès, et sur un autre scénario 80 sur 109. Le fournisseur
# limite le débit, et sans reprise un rattrapage ne finit jamais. Le lot par lot avait
# déjà transformé « rien n'est écrit » en « 2 000 lignes écrites », ce qui est ce qui a
# rendu la panne visible ; la reprise la rend survivable.

class _Resp:
    def __init__(self, status: int, payload=None, headers=None):
        self.status_code = status
        self._payload = payload or {}
        self.headers = headers or {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def _ok_payload(n: int):
    return {"results": [{"index": i, "relevance_score": 0.5} for i in range(n)]}


def test_a_rate_limit_is_retried_and_then_succeeds(monkeypatch):
    import api.relevance as RR
    monkeypatch.setenv("COHERE_API_KEY", "k")
    monkeypatch.setattr(RR, "_RERANK_BACKOFF_S", 0.0)
    calls = {"n": 0}

    def _post(url, headers=None, json=None, timeout=None):
        calls["n"] += 1
        if calls["n"] < 3:
            return _Resp(429, headers={"Retry-After": "0"})
        return _Resp(200, _ok_payload(len(json["documents"])))

    import requests as _rq
    monkeypatch.setattr(_rq, "post", _post)
    out = RR._cohere_rerank("q", ["a", "b"])
    assert out == [0.5, 0.5]
    assert calls["n"] == 3, "la reprise n'a pas eu lieu"


def test_a_server_error_is_retried_too(monkeypatch):
    import api.relevance as RR
    monkeypatch.setenv("COHERE_API_KEY", "k")
    monkeypatch.setattr(RR, "_RERANK_BACKOFF_S", 0.0)
    calls = {"n": 0}

    def _post(url, headers=None, json=None, timeout=None):
        calls["n"] += 1
        return _Resp(503) if calls["n"] == 1 else _Resp(200, _ok_payload(len(json["documents"])))

    import requests as _rq
    monkeypatch.setattr(_rq, "post", _post)
    assert RR._cohere_rerank("q", ["a"]) == [0.5]
    assert calls["n"] == 2


def test_a_bad_request_is_not_retried(monkeypatch):
    """Réessayer un 400 donne le même 400 : c'est du temps et des appels pour rien."""
    import api.relevance as RR
    monkeypatch.setenv("COHERE_API_KEY", "k")
    monkeypatch.setattr(RR, "_RERANK_BACKOFF_S", 0.0)
    calls = {"n": 0}

    def _post(url, headers=None, json=None, timeout=None):
        calls["n"] += 1
        return _Resp(400)

    import requests as _rq
    monkeypatch.setattr(_rq, "post", _post)
    assert RR._cohere_rerank("q", ["a"]) is None
    assert calls["n"] == 1


def test_retries_are_bounded(monkeypatch):
    import api.relevance as RR
    monkeypatch.setenv("COHERE_API_KEY", "k")
    monkeypatch.setattr(RR, "_RERANK_BACKOFF_S", 0.0)
    monkeypatch.setattr(RR, "_RERANK_RETRIES", 3)
    calls = {"n": 0}

    def _post(url, headers=None, json=None, timeout=None):
        calls["n"] += 1
        return _Resp(429, headers={"Retry-After": "0"})

    import requests as _rq
    monkeypatch.setattr(_rq, "post", _post)
    assert RR._cohere_rerank("q", ["a"]) is None
    assert calls["n"] == 4, "une tentative initiale plus trois reprises"


# ─── Un balayage qui ne finit pas doit le dire, et s'arrêter ────────────────
# Vu en production sur HPAI_last : « Noter les 15 560 manquants » affichait « Lancement du
# scoring... » pendant des heures, le compte restait à 100 articles rerankés sur 15 660, et
# un second clic, trois minutes plus tard, lançait un second balayage en parallèle du
# premier. Chaque lot refusé coûtait deux minutes de reprises : 157 lots, plus de cinq
# heures, sans un mot à l'écran.

class _HttpResp(_Resp):
    """Comme `requests.Response` : son raise_for_status lève une RequestException."""

    def raise_for_status(self):
        import requests as _rq
        if self.status_code >= 400:
            raise _rq.exceptions.HTTPError(f"HTTP {self.status_code}")


def _post_returning(resp, calls):
    def _post(url, headers=None, json=None, timeout=None):
        calls["n"] += 1
        return resp
    return _post


def test_a_refused_key_is_not_retried_and_says_why(monkeypatch):
    """Le 401 passait par raise_for_status, dont l'exception est une RequestException,
    attrapée par la branche « panne réseau » : il était réessayé cinq fois."""
    import api.relevance as RR
    import requests as _rq
    monkeypatch.setenv("COHERE_API_KEY", "k")
    monkeypatch.setattr(RR, "_RERANK_BACKOFF_S", 0.0)
    calls = {"n": 0}
    monkeypatch.setattr(_rq, "post", _post_returning(
        _HttpResp(401, {"message": "invalid api token"}), calls))
    failure: dict = {}
    assert RR._cohere_rerank("q", ["a"], failure=failure) is None
    assert calls["n"] == 1, "une clé refusée a été réessayée"
    assert failure == {"status": 401, "message": "invalid api token", "permanent": True}


def test_an_exhausted_monthly_quota_is_not_retried(monkeypatch):
    import api.relevance as RR
    import requests as _rq
    monkeypatch.setenv("COHERE_API_KEY", "k")
    monkeypatch.setattr(RR, "_RERANK_BACKOFF_S", 0.0)
    calls = {"n": 0}
    msg = "You are using a Trial key, which is limited to 1000 API calls / month."
    monkeypatch.setattr(_rq, "post", _post_returning(_HttpResp(429, {"message": msg}), calls))
    failure: dict = {}
    assert RR._cohere_rerank("q", ["a"], failure=failure) is None
    assert calls["n"] == 1
    assert failure["status"] == 429 and failure["permanent"] is True and "month" in failure["message"]


def test_a_per_minute_limit_is_still_retried(monkeypatch):
    import api.relevance as RR
    import requests as _rq
    monkeypatch.setenv("COHERE_API_KEY", "k")
    monkeypatch.setattr(RR, "_RERANK_BACKOFF_S", 0.0)
    monkeypatch.setattr(RR, "_RERANK_RETRIES", 2)
    calls = {"n": 0}
    msg = "You are using a Trial key, which is limited to 10 API calls / minute."
    monkeypatch.setattr(_rq, "post", _post_returning(
        _HttpResp(429, {"message": msg}, headers={"Retry-After": "0"}), calls))
    failure: dict = {}
    assert RR._cohere_rerank("q", ["a"], failure=failure) is None
    assert calls["n"] == 3, "une limite par minute doit être réessayée"
    assert failure["permanent"] is False and failure["status"] == 429


def _refusing(calls, permanent):
    def _f(query, docs, model="rerank-v3.5", failure=None, **_kw):
        calls.append(len(docs))
        if failure is not None:
            failure.update({"status": 401 if permanent else 503, "message": "no", "permanent": permanent})
        return None
    return _f


def test_a_permanent_refusal_stops_the_sweep_at_once(seeded, db_conn, monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(R, "_cohere_rerank", _refusing(calls, permanent=True))
    monkeypatch.setattr(R, "_RERANK_BATCH", 5)
    monkeypatch.setattr(R, "_RERANK_PAUSE_S", 0.0)
    out = R._run_cross_encoder_rerank(SID, "hpai")
    assert calls == [5], f"le balayage a continué après un refus définitif : {calls}"
    assert out["batches_failed"] == 1 and out["scored"] == 0
    assert out["stopped"] == "Cohere 401: no" == out["last_error"]
    assert _scored(db_conn) == 0


def test_repeated_transient_refusals_stop_the_sweep(seeded, monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(R, "_cohere_rerank", _refusing(calls, permanent=False))
    monkeypatch.setattr(R, "_RERANK_BATCH", 5)
    monkeypatch.setattr(R, "_RERANK_PAUSE_S", 0.0)
    out = R._run_cross_encoder_rerank(SID, "hpai")
    assert len(calls) == R._RERANK_MAX_CONSECUTIVE_FAILURES == 3
    assert out["stopped"] and out["batches_failed"] == 3


def test_a_success_resets_the_count_of_refusals(seeded, db_conn, monkeypatch):
    """Échec, échec, succès, échec, échec : cinq lots tentés, aucun arrêt."""
    seen = {"n": 0}

    def _f(query, docs, model="rerank-v3.5", failure=None, **_kw):
        seen["n"] += 1
        if seen["n"] == 3:
            return [0.5] * len(docs)
        if failure is not None:
            failure.update({"status": 503, "message": "busy", "permanent": False})
        return None

    monkeypatch.setattr(R, "_cohere_rerank", _f)
    monkeypatch.setattr(R, "_RERANK_BATCH", 5)
    monkeypatch.setattr(R, "_RERANK_PAUSE_S", 0.0)
    out = R._run_cross_encoder_rerank(SID, "hpai")
    assert seen["n"] == 5 and out["stopped"] is None
    assert out["batches_ok"] == 1 and out["batches_failed"] == 4 and _scored(db_conn) == 5


def test_the_sweep_reports_its_progress_after_each_batch(seeded, monkeypatch):
    seen: list[dict] = []
    monkeypatch.setattr(R, "_cohere_rerank", _fake_cohere([]))
    monkeypatch.setattr(R, "_RERANK_BATCH", 10)
    monkeypatch.setattr(R, "_RERANK_PAUSE_S", 0.0)
    R._run_cross_encoder_rerank(SID, "hpai", progress=seen.append)
    assert [p["scored"] for p in seen] == [0, 10, 20, 25]
    assert all(p["candidates"] == 25 for p in seen)


# ─── Un seul balayage à la fois, et un statut qui dit où il en est ───────────

def test_a_second_launch_is_refused_while_the_first_is_alive(monkeypatch):
    monkeypatch.setattr(R, "_RERANK_JOBS", {})
    first = R._claim_rerank_job("x")
    assert first is not None
    assert R._claim_rerank_job("x") is None, "un second balayage a pu démarrer"


def test_a_long_job_that_reports_progress_is_not_stale(monkeypatch):
    """Les 180 secondes communes comptaient depuis le départ : au bout de trois minutes,
    un balayage vivant était « mort » et le clic suivant en lançait un autre."""
    import time
    monkeypatch.setattr(R, "_RERANK_JOBS", {})
    job = R._claim_rerank_job("x")
    R._RERANK_JOBS["x"]["started_at"] = time.time() - 3 * 3600   # parti il y a 3 heures
    R._rerank_job_update("x", job, reranked=500)                 # mais vivant
    assert R._rerank_job_active("x")
    assert R._claim_rerank_job("x") is None


def test_a_silent_job_reads_stalled_and_can_be_replaced(monkeypatch):
    import time
    monkeypatch.setattr(R, "_RERANK_JOBS", {})
    old = R._claim_rerank_job("x")
    R._RERANK_JOBS["x"]["heartbeat"] = time.time() - R._RERANK_STALE_S - 5
    monkeypatch.setattr(R, "_rerank_coverage", lambda sid, conn=None: {})
    assert R.get_rerank_status("x")["status"] == "stalled"
    new = R._claim_rerank_job("x")
    assert new is not None and new != old
    # L'ancien fil, s'il se réveille, n'écrit pas dans l'entrée du nouveau job.
    R._rerank_job_update("x", old, reranked=999)
    R._rerank_job_finish("x", old, {"status": "done"})
    assert R._RERANK_JOBS["x"]["job"] == new
    assert R._RERANK_JOBS["x"]["status"] == "running"
    assert "reranked" not in R._RERANK_JOBS["x"]


def test_a_sweep_stopped_by_a_refusal_ends_as_an_error_not_as_done():
    """« done » avec 100 articles sur 15 660 se lisait comme un succès."""
    entry = R._rerank_final_entry(0, {"scored": 100, "candidates": 15560, "batches_ok": 1,
                                      "batches_failed": 3, "stopped": "Cohere 429: quota"})
    assert entry["status"] == "error" and entry["error"] == "Cohere 429: quota"
    assert entry["reranked"] == 100 and entry["rerank_candidates"] == 15560
    assert R._rerank_final_entry(5, {"scored": 10, "candidates": 10})["status"] == "done"


def test_a_click_during_a_sweep_gets_its_progress(seeded, monkeypatch):
    monkeypatch.setattr(R, "_RERANK_JOBS", {})
    # SID ne commence pas par « usr- » : la route le lit comme un scénario GESICA.
    monkeypatch.setattr(R, "_get_db_gesica_scenario_or_404", lambda sid: {"nl_queries": ["hpai"]})
    job = R._claim_rerank_job(SID)
    R._rerank_job_update(SID, job, phase="rerank", reranked=300, rerank_candidates=15560)
    got = R.trigger_rerank(SID, missing_only=True)
    assert got["status"] == "already_running"
    assert got["job"]["reranked"] == 300 and got["job"]["rerank_candidates"] == 15560


# ── A pass that fails says what the provider answered ───────────────────────
def test_a_failed_query_embedding_says_what_the_provider_answered():
    """Measured on the COVID exposure review: a rescore left all 23,532 unscored articles
    unscored, the relevant subset stayed the one of the smaller corpus, and the status said
    only `query_embedding`. A quota, a timeout, a refused key and an unknown model all read
    the same, so nobody could act: the server log was the one place that said which, and it
    is not reachable from the interface.

    The report already carried the text (`rep["error"]`); the status threw it away."""
    from api.relevance import _cosine_entry

    out = _cosine_entry({"unscored": 23532, "retryable": 23532, "partial": True,
                         "partial_reason": "query_embedding",
                         "error": "RateLimitError: 429 insufficient_quota"})
    assert out["cosine_partial_reason"] == "query_embedding"
    assert out["cosine_error"] == "RateLimitError: 429 insufficient_quota"
    assert "insufficient_quota" in out["message"], "and the sentence a reviewer reads says it"


def test_a_pass_that_succeeded_carries_no_error():
    """The field must not cry wolf: a complete pass says nothing about a provider."""
    from api.relevance import _cosine_entry

    out = _cosine_entry({"unscored": 0, "retryable": 0, "partial": False,
                         "newly_scored": 1200})
    assert out["cosine_error"] is None
    assert "message" not in out


def test_a_provider_error_that_carries_a_key_is_redacted_before_it_is_served():
    """A provider's error text can quote the URL it called, and an URL can carry a key. The
    repository's rule is that no key value is ever printed, stored or served."""

    from api.core import URL_KEY_SETTINGS
    from api.relevance import _cosine_entry

    name = URL_KEY_SETTINGS[0]
    before = os.environ.get(name)
    os.environ[name] = "s3cr3t-value-long-enough"
    try:
        out = _cosine_entry({"unscored": 1, "retryable": 1, "partial": True,
                             "partial_reason": "query_embedding",
                             "error": "BadRequest: GET https://x/y?api_key=s3cr3t-value-long-enough"})
        assert "s3cr3t-value-long-enough" not in out["cosine_error"]
        assert "s3cr3t-value-long-enough" not in out["message"]
    finally:
        if before is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = before


def test_the_served_error_is_bounded():
    """A provider can answer with a wall of HTML; the status is read by a screen."""
    from api.relevance import _cosine_entry

    out = _cosine_entry({"unscored": 1, "retryable": 1, "partial": True,
                         "partial_reason": "query_embedding", "error": "x" * 5000})
    assert len(out["cosine_error"]) <= 300
