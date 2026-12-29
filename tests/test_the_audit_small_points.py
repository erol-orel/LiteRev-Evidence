"""Five small points of the audit of 26 December 2026, a review followed from its question to its
report: titles in another script whose copies were never joined, records of one title shown as if
nothing linked them, a starting threshold asked for as if nothing had begun, a French sentence in
an English review, and a clustering that ended with no group and did not say so.
"""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from api.documents import doi_kind, same_work_survivors, title_key

RU = "Применение эмицизумаба у ребенка с ингибиторной формой гемофилии А"


def _rec(i, title, doi=None, ext=None, abstract_key=None, norm=None):
    return {"id": i, "doi": doi, "title_norm": title_key(title, norm), "external_id": ext, "abstract_key": abstract_key}


def test_a_title_in_another_script_keeps_its_letters():
    assert title_key(RU, "") == RU.lower()
    assert title_key("\u51cf\u4f4e\u5242\u91cf A \u60a3\u8005", "a") == "\u51cf\u4f4e\u5242\u91cf a \u60a3\u8005"
    # A Latin title keeps the stored form, accents and Greek letters included.
    assert title_key("\u00c9tude de l'h\u00e9mophilie", "tude de l h mophilie") == "tude de l h mophilie"
    assert title_key("TNF-\u03b1 in sepsis", "tnf in sepsis") == "tnf in sepsis"
    assert title_key(None) == ""


def test_the_copies_of_a_russian_article_are_one_work_and_two_articles_stay_two():
    recs = [_rec(1, RU, "10.24412/2686-7338-2023-192-85-88", norm=""), _rec(2, RU.upper(), ext="core:9", norm="")]
    assert same_work_survivors(recs) == {2: 1}
    assert same_work_survivors([recs[0], _rec(3, "Нерешенные вопросы оказания медицинской помощи", norm="")]) == {}


@pytest.mark.parametrize("doi", ["10.48350/149971", "10.5167/uzh-194498", "10.25384/sage.c.5592083",
                                 "10.25405/ncl.34432038.v1", "10.24451/dspace/11707", "10.17615/gevz-7e29"])
def test_a_university_copy_joins_the_published_article(doi):
    title = "management of bleeding events and invasive procedures"
    assert doi_kind(doi) == "data"
    assert same_work_survivors([_rec(1, title, doi), _rec(2, title, "10.4414/smw.2020.20422")]) == {1: 2}


def test_a_congress_abstract_and_its_article_stay_two():
    title = "comparison of bypassing agents in patients on emicizumab"
    assert same_work_survivors([_rec(1, title, "10.1111/hae.14213"), _rec(2, title, "10.1182/blood-2019-132050")]) == {}


def test_two_records_without_doi_join_on_a_short_title_and_the_same_abstract():
    recs = [_rec(1, "Emicizumab", ext="W1", abstract_key="x"), _rec(2, "Emicizumab", ext="NBK1", abstract_key="x"),
            _rec(3, "Emicizumab", ext="W2", abstract_key="y"), _rec(4, "Emicizumab", ext="nbk1", abstract_key="z"),
            _rec(5, "Emicizumab", ext="W5"), _rec(6, "Emicizumab", "10.1/a", abstract_key="x")]
    # 4 has the identifier of 2, in another case; 6 has a DOI, which speaks first.
    assert same_work_survivors(recs) == {2: 1, 4: 1}


def test_a_clustering_without_a_group_says_so_in_the_readers_language():
    from api.clustering import _localize_clusters_payload
    noise = {"n_clusters": 0, "clusters": [{"cluster_id": -1, "is_noise": True, "points": []}]}
    assert _localize_clusters_payload(noise, "en")["message"].startswith("No thematic group")
    assert _localize_clusters_payload(noise, "fr")["message"].startswith("Aucun groupe")
    groups = {"n_clusters": 1, "clusters": noise["clusters"] + [{"cluster_id": 0, "is_noise": False, "points": []}]}
    assert "message" not in _localize_clusters_payload(groups, "en")


def test_the_parameters_say_they_found_nothing_in_the_readers_language(monkeypatch):
    from api import variables as V
    from api.messages import answering
    monkeypatch.setattr(V, "_get_scenario_name", lambda sid: "x")
    monkeypatch.setattr(V, "extract_epidemic_observations", lambda *a, **k: {"params": {}, "n_candidates": 0})
    monkeypatch.setitem(V._EPI_EXTRACT_JOBS, "usr-said", {"status": "done",
                                                          "result": V._run_epidemic_parameter_extraction("usr-said")})
    for lang, start in (("en", "No article of the corpus"), ("fr", "Aucun article du corpus")):
        with answering(lang):
            result = V._epi_extract_job_view("usr-said")["result"]
        assert result["message"].startswith(start) and "message_i18n" not in result


# ── On the database ──────────────────────────────────────────────────────────

SID = "usr-small-points"
IDS = (9871, 9872, 9873, 9874, 9875)
KEY = {"X-API-Key": "test-write-key"}


@pytest.fixture()
def review(db_conn):
    def clean(cur):
        for table in ("article_scenarios", "scenario_settings"):
            cur.execute(f"DELETE FROM {table} WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))
    with db_conn.cursor() as cur:
        clean(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                    "VALUES (%s, 'Small points', 'emicizumab', 'boolean', '{}')", (SID,))
        for i, title, norm, doi, dup in (
                (9871, "Hemophilia A", "hemophilia a", "10.1/a", False), (9872, "Hemophilia A", "hemophilia a", "10.1/b", False),
                (9873, RU, "", "10.1/c", False), (9874, "Нерешенные вопросы", "", "10.1/d", False),
                (9875, "Hemophilia A", "hemophilia a", "10.1/e", True)):
            cur.execute("INSERT INTO literature_document (id, title, title_norm, abstract, doi, source, project_context, "
                        "is_duplicate) VALUES (%s, %s, %s, repeat('An abstract long enough to be read. ', 4), %s, 'pubmed', 'literev', %s)",
                        (i, title, norm, doi, dup))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, screening_status) "
                        "VALUES (%s, %s, 0.6, %s)", (SID, i, "excluded" if i == 9872 else None))
    db_conn.commit()
    yield db_conn
    with db_conn.cursor() as cur:
        clean(cur)
    db_conn.commit()


def test_the_queue_hears_of_the_records_with_the_same_title(review):
    from conftest import app_client
    get = lambda i: app_client().get(f"/user-scenarios/{SID}/articles/{i}/same-title", headers=KEY)
    out = get(9871).json()
    assert out["total"] == 1 and [(r["id"], r["ref"], r["status"]) for r in out["records"]] == [(9872, "LR9872", "excluded")]
    assert get(9873).json()["total"] == 0, "two titles with an empty stored form are not one title"
    assert get(1).status_code == 404


def test_keeping_the_starting_threshold_redoes_nothing(review, monkeypatch):
    from conftest import app_client, patch_app
    asked = []
    patch_app(monkeypatch, "_corpus_already_ingested", lambda sid: True)
    patch_app(monkeypatch, "_launch_full_pipeline", lambda sid, **k: asked.append(k) or "up_to_date")

    def moved():
        with review.cursor() as cur:
            cur.execute("SELECT corpus_moved_at FROM scenario_settings WHERE scenario_id = %s", (SID,))
            return cur.fetchone()[0]

    def put(v):
        r = app_client().patch(f"/scenarios/{SID}/settings", json={"similarity_threshold": v}, headers=KEY)
        assert r.status_code == 200, r.text
        return r.json()
    assert put(0.45)["threshold_chosen"] is True
    assert moved() is None and asked[-1]["only_if_changed"] is True
    put(0.5)
    assert moved() is not None and asked[-1]["only_if_changed"] is False


def test_keeping_the_starting_threshold_launches_the_reading_that_waited_for_it(review, monkeypatch):
    """Too many relevant articles to read without a choice: the last pass ended without reading,
    under the print this choice leaves unchanged, and "up to date" would never read them."""
    from conftest import app_client, patch_app
    asked = []
    patch_app(monkeypatch, "_corpus_already_ingested", lambda sid: True)
    patch_app(monkeypatch, "_launch_full_pipeline", lambda sid, **k: asked.append(k["only_if_changed"]) or "started")
    patch_app(monkeypatch, "pipeline_auto_enrich_max", lambda: 1)
    for _ in range(2):
        r = app_client().patch(f"/scenarios/{SID}/settings", json={"similarity_threshold": 0.45}, headers=KEY)
        assert r.status_code == 200, r.text
    assert asked == [False, True], "the first choice launches the reading, the same one again does not"
