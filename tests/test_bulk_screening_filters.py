"""The corpus filters and the bulk exclusion by a rule (api/bulk_screening.py, api/languages.py).

The ISS team, screening scenarios of 4,000 to 277,000 records, asked whether every record
without an abstract, or not in English, could be excluded at once, and whether the relevant
articles are full texts only. Pinned here:

- the language of a record is its source's, normalised to ISO 639-1, else what a small
  deterministic detector reads in its title and abstract, else unknown; the ingestion stores
  it, and records stored before are classified by a pass the filters start;
- the filters count each of their values in the corpus' own statement, and the list shows
  exactly the records they count;
- the bulk exclusion writes the number its confirmation stated, with its PRISMA reason and
  its author, never overwrites a reviewer's decision or a double-blind vote, takes its
  records out of both double-blind queues and out of the queue model's labels, refuses a
  read-only key, and is undone exactly, a decision made since kept.
"""
from __future__ import annotations

import hashlib

import pytest

pytest.importorskip("fastapi")

import main
from api import bulk_screening as B
from api import core as C
from api import languages as L
from api import learning as LRN
from api import scenario_store as SS
from api import sources as S
from conftest import WRITE_HEADERS as KEY, app_client as _client, patch_app

SID = "usr-bulk-filters"
EN_ABS = ("We conducted a cross-sectional study of poultry workers in northern Italy between "
          "2019 and 2021. Antibodies against H5 were measured in serum samples, and the "
          "association with exposure was assessed. The prevalence was low.")
FR_ABS = ("Nous avons mené une étude transversale chez les travailleurs de la volaille dans le "
          "nord de l'Italie entre 2019 et 2021. Les anticorps contre H5 ont été mesurés dans les "
          "échantillons de sérum, et l'association avec l'exposition a été évaluée.")
DE_ABS = ("Wir führten eine Querschnittsstudie bei Geflügelarbeitern in Norditalien zwischen 2019 "
          "und 2021 durch. Antikörper gegen H5 wurden in Serumproben gemessen, und der "
          "Zusammenhang mit der Exposition wurde bewertet. Die Prävalenz war niedrig.")


# ── Pure: the language of a record ───────────────────────────────────────────
def test_a_source_language_is_read_as_iso_639_1():
    n = L.normalise_language
    assert n("en") == n("eng") == n("English") == n("en-US") == n("ENG") == "en"
    assert n("fre") == n("fra") == n("fr") == n("Français") == n("French") == "fr"
    assert n("ita") == n("italiano") == n("it") == "it"
    assert n("ger") == n("deu") == "de" and n("pt_BR") == "pt" and n("[spa]") == "es"
    assert n({"code": "en", "name": "English"}) == "en", "CORE's and OpenAIRE's shape"
    # Published in several languages, English among them: it can be read in English.
    assert n("fre; eng") == n(["fre", "eng"]) == "en"
    assert n("fre; ger") == "fr"
    for nothing in (None, "", "und", "mul", "zxx", "xx", "unknown", []):
        assert n(nothing) is None, nothing


def test_the_detector_reads_seven_languages_and_says_nothing_when_unsure():
    d = L.detect_language
    assert d("Seroprevalence of avian influenza among poultry workers", EN_ABS) == "en"
    assert d("Séroprévalence de la grippe aviaire", FR_ABS) == "fr"
    assert d("Seroprävalenz der Vogelgrippe", DE_ABS) == "de"
    assert d("", "Se realizó un estudio transversal en trabajadores avícolas del norte de Italia "
                 "entre 2019 y 2021. Se midieron los anticuerpos contra H5 en muestras de suero, "
                 "y se evaluó la asociación con la exposición.") == "es"
    assert d("", "È stato condotto uno studio trasversale sui lavoratori del pollame nel nord "
                 "Italia tra il 2019 e il 2021. Gli anticorpi contro H5 sono stati misurati nei "
                 "campioni di siero, e l'associazione con l'esposizione è stata valutata.") == "it"
    assert d("", "Foi realizado um estudo transversal com trabalhadores avícolas do norte da "
                 "Itália entre 2019 e 2021. Os anticorpos contra H5 foram medidos em amostras de "
                 "soro, e a associação com a exposição foi avaliada.") == "pt"
    assert d("", "Wij voerden een studie uit bij pluimveewerkers in Noord-Italië tussen 2019 en "
                 "2021. Antistoffen tegen H5 werden gemeten in serummonsters, en het verband met "
                 "blootstelling werd beoordeeld door de onderzoekers van het instituut.") == "nl"
    # A title alone rarely says its language: no answer, never a guess.
    assert d("Avian influenza in poultry workers in Lombardy", None) is None
    assert d(None, None) is None
    # The same answer every time.
    assert {d("", FR_ABS) for _ in range(5)} == {"fr"}


def test_the_source_wins_over_the_text_and_a_legacy_en_proves_nothing():
    c = L.classify_language
    # PubMed indexes a French article with an English abstract: the source says French.
    assert c("fre", "A title", EN_ABS) == ("fr", L.SOURCE_GIVEN)
    assert c(None, "", FR_ABS) == ("fr", L.DETECTED)
    assert c(None, "A short title", None) == (None, L.UNDETERMINED)
    # Before this, an archived backfill wrote "en" when the source said nothing.
    assert c("en", "", FR_ABS, legacy=True) == ("fr", L.DETECTED)
    assert c("en", "A short title", None, legacy=True) == (None, L.UNDETERMINED)
    assert c("eng", "A short title", None, legacy=True) == ("en", L.SOURCE_GIVEN), "PubMed's own word"


def test_the_parsers_keep_the_language_their_source_gives():
    xml = (b"<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>1</PMID><Article>"
           b"<ArticleTitle>Une etude</ArticleTitle><Language>fre</Language></Article>"
           b"</MedlineCitation></PubmedArticle></PubmedArticleSet>")
    assert S.parse_pubmed(xml)[0]["language"] == "fre"
    oa = {"results": [{"id": "https://openalex.org/W1", "title": "T", "language": "en"}]}
    assert S.parse_openalex(oa)[0]["language"] == "en"
    cr = {"message": {"items": [{"DOI": "10.1/x", "title": ["T"], "language": "de"}]}}
    assert S.parse_crossref(cr)[0]["language"] == "de"
    ep = {"resultList": {"result": [{"pmid": "2", "title": "T", "language": "ita"}]}}
    assert S.parse_europepmc(ep)[0]["language"] == "ita"
    core = {"results": [{"id": 3, "title": "T", "language": {"code": "es", "name": "Spanish"}}]}
    assert L.normalise_language(S._parse_core(core)[0]["language"]) == "es"
    one = {"results": [{"id": "d1", "bibjson": {"title": "T", "journal": {"language": ["PT"]}}}]}
    two = {"results": [{"id": "d2", "bibjson": {"title": "T", "journal": {"language": ["EN", "FR"]}}}]}
    assert S._parse_doaj(one)[0]["language"] == "PT"
    assert S._parse_doaj(two)[0]["language"] is None, "a journal's languages are not the article's"


def test_a_rule_is_made_of_what_a_record_lacks():
    assert B.bulk_criteria(False, None, None) == ["no_abstract"]
    assert B.bulk_criteria(None, "other", None) == ["language_other"]
    assert B.bulk_criteria(True, "other", True) == ["language_other"], "has-filters only narrow"
    assert B.bulk_criteria(True, "en", True) == []
    # A full text not held is a report not retrieved (PRISMA 2020), never a reason to exclude
    # on title and abstract: the filter narrows another rule, and makes none.
    assert B.bulk_criteria(None, None, False) == []
    assert B.bulk_criteria(False, None, False) == ["no_abstract"]
    assert B.bulk_reason(["no_abstract"]) == "No abstract"
    assert B.bulk_reason(["no_abstract", "language_other"]) == "No abstract; Language other than English"
    assert SS.corpus_filter_conditions() == []
    assert SS.corpus_filter_conditions(language="unknown") == ["d.language_iso IS NULL"]


# ── With a database ──────────────────────────────────────────────────────────
#: id: (title, abstract, raw language, iso, how known, full text, similarity, status, reason,
#:      reviewer 1's vote)
DOCS = {
    981001: ("English with a full text", EN_ABS, "eng", "en", "source", True, 0.8, None, None, None),
    981002: ("English, detected", EN_ABS, None, "en", "detected", False, 0.7, None, None, None),
    981003: ("Francais, relevant", FR_ABS, "fre", "fr", "source", False, 0.6, None, None, None),
    981004: ("Deutsch, below the threshold", DE_ABS, None, "de", "detected", False, 0.2, None, None, None),
    981005: ("No abstract, language unknown", None, None, None, "none", False, 0.1, None, None, None),
    981006: ("No abstract, included by hand", None, "eng", "en", "source", False, None, "included", None, None),
    981007: ("No abstract, excluded by hand", None, "ita", "it", "source", False, 0.3, "excluded",
             "Wrong population", None),
    981008: ("No abstract, one double-blind vote", None, None, None, "none", False, 0.5, None, None, "included"),
    981009: ("No abstract, pending with a note", None, "spa", "es", "source", True, 0.4, "pending", "maybe", None),
}
DUPLICATE = 981010


@pytest.fixture()
def seeded(db_conn, monkeypatch, engine):
    patch_app(monkeypatch, "_maybe_autorerank", lambda sid: False)
    started: list[str] = []
    patch_app(monkeypatch, "maybe_classify_languages", lambda sid: started.append(sid) or True)
    patch_app(monkeypatch, "schedule_retrain", lambda sid: True)
    with db_conn.cursor() as cur:
        _clean(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters)"
                    " VALUES (%s, 'Bulk', 'avian influenza', 'boolean', '{}')", (SID,))
        for doc_id, (title, abstract, raw, iso, how, ft, sim, status, reason, r1) in DOCS.items():
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context,"
                        " language, language_iso, language_source, has_fulltext_chunk)"
                        " VALUES (%s, %s, %s, 'pubmed', 'literev', %s, %s, %s, %s)",
                        (doc_id, title, abstract, raw, iso, how, ft))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score,"
                        " screening_status, screening_reason, reviewer_1_status)"
                        " VALUES (%s, %s, %s, %s, %s, %s)", (SID, doc_id, sim, status, reason, r1))
        cur.execute("UPDATE article_scenarios SET screening_notes = 'check the PDF',"
                    " screened_at = '2026-01-02 03:04:05', screened_by = 'usk-someone'"
                    " WHERE scenario_id = %s AND document_id = 981009", (SID,))
        cur.execute("INSERT INTO literature_document (id, title, source, project_context, is_duplicate,"
                    " language_source) VALUES (%s, 'A duplicate', 'pubmed', 'literev', TRUE, 'none')",
                    (DUPLICATE,))
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id) VALUES (%s, %s)",
                    (SID, DUPLICATE))
    yield db_conn, started
    with db_conn.cursor() as cur:
        _clean(cur)


def _clean(cur) -> None:
    for table in ("screening_bulk_prior", "screening_bulk_action", "scenario_reviewer",
                  "article_scenarios", "scenario_settings"):
        cur.execute(f"DELETE FROM {table} WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM literature_document WHERE id BETWEEN 981000 AND 981099")
    cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))


def _link(conn, doc_id: int):
    with conn.cursor() as cur:
        cur.execute("SELECT screening_status, screening_reason, screening_notes, screened_at::text,"
                    " screened_by, screening_batch_id FROM article_scenarios"
                    " WHERE scenario_id = %s AND document_id = %s", (SID, doc_id))
        return cur.fetchone()


def test_the_filters_count_each_value_and_say_what_relevant_holds(seeded):
    facets = _client().get(f"/user-scenarios/{SID}/corpus/facets").json()
    assert facets["total"] == 9, "never a duplicate"
    assert facets["abstract"] == {"yes": 4, "no": 5}
    lang = facets["language"]
    assert (lang["en"], lang["other"], lang["unknown"]) == (3, 4, 2)
    assert lang["detected"] == 2 and lang["unclassified"] == 0 and lang["classifying"] is False
    assert facets["fulltext"] == {"yes": 2, "no": 7}
    # Above the threshold or included by hand, never an excluded record; read from a full
    # text when one is held, else from the abstract, else the title: a full text is never
    # required.
    assert facets["relevant"] == {"total": 4, "by_hand": 1, "by_threshold": 3, "fulltext": 1,
                                  "abstract_only": 2, "title_only": 1}
    assert facets["excluded"] == 1 and facets["excluded_by_rule"] == 0
    assert facets["double_blind"] is False
    # Its own statement, on the predicates of the corpus' count: the same numbers.
    counts = SS.scenario_counts(SID)
    raw = SS.corpus_facets(SID)
    for key in ("total", "no_abstract", "with_fulltext", "relevant", "excluded"):
        assert raw[key] == counts[key], key
    assert raw["relevant_by_hand"] == counts["included"] == 1
    # At a threshold being tried, as the slider reads it.
    assert _client().get(f"/user-scenarios/{SID}/corpus/facets?threshold=0.65").json()["relevant"]["total"] == 3


def test_the_list_shows_exactly_the_records_the_filters_count(seeded):
    c = _client()

    def ids(query: str) -> set[int]:
        body = c.get(f"/user-scenarios/{SID}/corpus?{query}").json()
        assert body["filtered_total"] == len(body["articles"])
        return {a["id"] for a in body["articles"]}

    assert ids("language=other") == {981003, 981004, 981007, 981009}
    assert ids("language=unknown") == {981005, 981008}
    assert ids("no_abstract=true") == {981005, 981006, 981007, 981008, 981009}
    assert ids("with_abstract=true&no_fulltext=true") == {981002, 981003, 981004}
    assert ids("fulltext_only=true") == {981001, 981009}
    assert ids("language=en&with_abstract=true") == {981001, 981002}
    row = c.get(f"/user-scenarios/{SID}/corpus?language=other").json()["articles"]
    assert {a["id"]: (a["language_iso"], a["language_source"]) for a in row}[981004] == ("de", "detected")
    assert c.get(f"/user-scenarios/{SID}/corpus?language=xx").status_code == 422
    assert c.get(f"/user-scenarios/{SID}/corpus?no_abstract=true&with_abstract=true").status_code == 422


def test_excluding_every_record_without_an_abstract_keeps_every_decision(seeded):
    conn, _started = seeded
    c = _client()
    preview = c.get(f"/user-scenarios/{SID}/bulk-exclusions/preview?abstract=false").json()
    assert preview["reason"] == "No abstract" and preview["ready"] is True
    assert preview["matching"] == 5
    assert preview["excludable"] == 2                     # the unknown one and the pending one
    assert (preview["kept_included"], preview["already_excluded"], preview["kept_votes"]) == (1, 1, 1)
    assert preview["relevant_now"] == 0
    before = {d: _link(conn, d) for d in (981006, 981007, 981008)}
    r = c.post(f"/user-scenarios/{SID}/bulk-exclusions", headers=KEY,
               json={"abstract": False, "expected": preview["excludable"]})
    assert r.status_code == 200, r.text
    done = r.json()
    assert done["excluded"] == 2 and done["reason"] == "No abstract"
    for doc_id in (981005, 981009):
        status, reason, _notes, _at, by, batch = _link(conn, doc_id)
        assert (status, reason, by, batch) == ("excluded", "No abstract", "master", done["batch_id"])
    assert _link(conn, 981009)[2] == "check the PDF", "a note is never touched"
    assert {d: _link(conn, d) for d in before} == before, "a reviewer's decision or vote is kept"
    # PRISMA records the reason, and counts these as removed before screening by a rule (no
    # abstract: another reason than an automation tool), out of the reviewer's exclusions.
    p = c.get(f"/user-scenarios/{SID}/prisma").json()
    prisma, ta = p["manual_curation"], p["title_abstract"]
    assert {"reason": "No abstract", "articles": 2, "automation": False} in ta["removed_by_rule_reasons"]
    assert (ta["removed_by_other_rules"], ta["removed_by_automation_rules"]) == (2, 0)
    assert all(r["reason"] != "No abstract" for r in prisma["excluded_by_reason"])
    assert prisma["excluded"] == 3 and prisma["excluded_by_rule"] == 2
    assert prisma["excluded_by_reviewer"] == ta["excluded_by_reviewer"] == 1
    assert ta["records_screened"] == ta["records_entering"] - 2
    listed = c.get(f"/user-scenarios/{SID}/bulk-exclusions").json()["actions"]
    assert listed[0]["id"] == done["batch_id"] and listed[0]["still_excluded"] == 2
    assert listed[0]["created_by"] == "master" and listed[0]["criteria"] == ["no_abstract"]


def test_the_number_written_is_the_number_confirmed(seeded):
    conn, _started = seeded
    c = _client()
    preview = c.get(f"/user-scenarios/{SID}/bulk-exclusions/preview?language=other").json()
    assert preview["excludable"] == 3 and preview["relevant_now"] == 1
    assert preview["language_detected"] == 1 and preview["reason"] == "Language other than English"
    r = c.post(f"/user-scenarios/{SID}/bulk-exclusions", headers=KEY,
               json={"language": "other", "expected": 2})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "bulk_count_changed"
    assert r.json()["detail"]["params"]["n"] == 3
    assert _link(conn, 981003)[0] is None, "nothing written"
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM screening_bulk_action WHERE scenario_id = %s", (SID,))
        assert cur.fetchone()[0] == 0
    # A filter that excludes nothing a record lacks is no rule.
    r = c.post(f"/user-scenarios/{SID}/bulk-exclusions", headers=KEY, json={"language": "en"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "bulk_no_criterion"


def test_an_undo_puts_back_exactly_what_it_excluded_and_keeps_a_decision_made_since(seeded):
    conn, _started = seeded
    c = _client()
    before = {d: _link(conn, d) for d in DOCS}
    done = c.post(f"/user-scenarios/{SID}/bulk-exclusions", headers=KEY,
                  json={"abstract": False, "expected": 2}).json()
    # A reviewer includes one of them since, by hand.
    r = c.post(f"/user-scenarios/{SID}/articles/981005/screen?status=included", headers=KEY)
    assert r.status_code == 200
    assert _link(conn, 981005)[5] is None, "a reviewer's decision is no longer the rule's"
    undo = c.post(f"/user-scenarios/{SID}/bulk-exclusions/{done['batch_id']}/undo", headers=KEY)
    assert undo.status_code == 200, undo.text
    assert undo.json()["restored"] == 1 and undo.json()["kept"] == 1
    assert _link(conn, 981009) == before[981009], "status, reason, date and author come back"
    assert _link(conn, 981005)[0] == "included"
    for doc_id in set(DOCS) - {981005}:
        assert _link(conn, doc_id) == before[doc_id], doc_id
    again = c.post(f"/user-scenarios/{SID}/bulk-exclusions/{done['batch_id']}/undo", headers=KEY)
    assert again.status_code == 409 and again.json()["detail"]["code"] == "bulk_already_undone"
    assert c.post(f"/user-scenarios/{SID}/bulk-exclusions/999999/undo", headers=KEY).status_code == 404
    listed = c.get(f"/user-scenarios/{SID}/bulk-exclusions").json()["actions"][0]
    assert listed["undone_at"] and listed["restored"] == 1 and listed["undone_by"] == "master"


def test_in_double_blind_the_rule_is_a_pre_screening_step(seeded):
    conn, _started = seeded
    c = _client()
    for code in ("R-ONE", "R-TWO"):
        assert c.post(f"/user-scenarios/{SID}/double-blind/register?reviewer_code={code}",
                      headers=KEY).status_code == 200
    queue = c.get(f"/user-scenarios/{SID}/double-blind/queue?reviewer_code=R-TWO").json()
    assert 981003 in {a["id"] for a in queue["articles"]}
    preview = c.get(f"/user-scenarios/{SID}/bulk-exclusions/preview?language=other").json()
    assert preview["double_blind"] is True
    done = c.post(f"/user-scenarios/{SID}/bulk-exclusions", headers=KEY,
                  json={"language": "other", "expected": preview["excludable"]}).json()
    assert done["excluded"] == 3 and done["double_blind"] is True
    # Out of both reviewers' queues at once, and no vote written: no kappa reads it.
    for code in ("R-ONE", "R-TWO"):
        queue = c.get(f"/user-scenarios/{SID}/double-blind/queue?reviewer_code={code}").json()
        assert 981003 not in {a["id"] for a in queue["articles"]}
    with conn.cursor() as cur:
        cur.execute("SELECT reviewer_1_status, reviewer_2_status FROM article_scenarios"
                    " WHERE scenario_id = %s AND document_id = 981003", (SID,))
        assert cur.fetchone() == (None, None)
    # The vote already cast is the reviewer's, left alone.
    assert _link(conn, 981008)[0] is None
    # A rule teaches the queue's model nothing; a reviewer's exclusion does.
    with main.engine.connect() as c2:
        labels = {r["id"]: r["screening_status"] for r in LRN._candidates(c2, SID)}
    assert labels[981003] is None and labels[981007] == "excluded"


def test_a_rule_on_the_language_waits_for_the_languages_to_be_known(seeded):
    conn, started = seeded
    with conn.cursor() as cur:
        # Stored before the classification: an archived backfill wrote "en" for any record.
        cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context, language)"
                    " VALUES (981020, 'Un article', %s, 'pubmed', 'literev', 'en'),"
                    " (981021, 'Ein Artikel', NULL, 'pubmed', 'literev', 'ger'),"
                    " (981022, 'A record', NULL, 'pubmed', 'literev', 'en')", (FR_ABS,))
        for d in (981020, 981021, 981022):
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
                        " VALUES (%s, %s, 0.1)", (SID, d))
    c = _client()
    facets = c.get(f"/user-scenarios/{SID}/corpus/facets").json()
    assert facets["language"]["unclassified"] == 3 and started == [SID], "the filters start the pass"
    preview = c.get(f"/user-scenarios/{SID}/bulk-exclusions/preview?language=other").json()
    assert preview["ready"] is False and preview["blocked"] == "languages_pending"
    assert preview["languages_pending"] == 3
    r = c.post(f"/user-scenarios/{SID}/bulk-exclusions", headers=KEY, json={"language": "other"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "bulk_languages_pending"
    # The rule on the abstract does not wait.
    assert c.get(f"/user-scenarios/{SID}/bulk-exclusions/preview?abstract=false").json()["ready"] is True
    assert B.classify_scenario_languages(SID, batch=2) == 3
    with conn.cursor() as cur:
        cur.execute("SELECT id, language_iso, language_source FROM literature_document"
                    " WHERE id IN (981020, 981021, 981022) ORDER BY id")
        assert cur.fetchall() == [(981020, "fr", "detected"), (981021, "de", "source"),
                                  (981022, None, "none")]
    assert B.classify_scenario_languages(SID) == 0, "idempotent"
    preview = c.get(f"/user-scenarios/{SID}/bulk-exclusions/preview?language=other").json()
    assert preview["ready"] is True and preview["excludable"] == 5


def test_a_read_only_key_cannot_exclude_nor_undo(seeded, monkeypatch):
    conn, _started = seeded
    ro_key = "lrk_" + "B" * 43
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", KEY["X-API-Key"])
    C.forget_access_cache()
    with conn.cursor() as cur:
        cur.execute("DELETE FROM api_users WHERE id = 'usk-test-bulk-ro'")
        cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix, read_only)"
                    " VALUES ('usk-test-bulk-ro', 'Tour', %s, %s, TRUE)",
                    (hashlib.sha256(ro_key.encode()).hexdigest(), ro_key[:10]))
        cur.execute("UPDATE user_scenarios SET owner_user_id = 'usk-test-bulk-ro' WHERE id = %s", (SID,))
    try:
        c, ro = _client(), {"X-API-Key": ro_key}
        assert c.get(f"/user-scenarios/{SID}/bulk-exclusions/preview?abstract=false",
                     headers=ro).status_code == 200, "a preview is a read"
        for path, body in ((f"/user-scenarios/{SID}/bulk-exclusions", {"abstract": False}),
                           (f"/user-scenarios/{SID}/bulk-exclusions/1/undo", None)):
            r = c.post(path, json=body, headers=ro)
            assert r.status_code == 403 and r.json()["detail"] == C.READ_ONLY_REFUSAL, path
        assert _link(conn, 981005)[0] is None
        # Nor does its read start the classification pass, which writes.
        with conn.cursor() as cur:
            cur.execute("UPDATE literature_document SET language_source = NULL WHERE id = 981005")
        _started.clear()
        assert c.get(f"/user-scenarios/{SID}/corpus/facets", headers=ro).status_code == 200
        assert _started == []
    finally:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM api_users WHERE id = 'usk-test-bulk-ro'")
        C.forget_access_cache()


def test_the_ingestion_stores_the_source_language_else_the_detected_one(db_conn, engine):
    def clean():
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM document_chunk WHERE document_id IN (SELECT id FROM literature_document"
                        " WHERE external_id LIKE 'langtest:%%')")
            cur.execute("DELETE FROM literature_document WHERE external_id LIKE 'langtest:%%'")

    def lang(doc_id):
        with db_conn.cursor() as cur:
            cur.execute("SELECT language, language_iso, language_source FROM literature_document"
                        " WHERE id = %s", (doc_id,))
            return cur.fetchone()

    clean()
    try:
        given, _ = S._ingest_doc_direct(source="pubmed", title="Une étude de la grippe aviaire",
                                        abstract=EN_ABS, year=2020, url=None,
                                        external_id="langtest:1", doi=None, language="fre")
        assert lang(given) == ("fre", "fr", "source")
        read, _ = S._ingest_doc_direct(source="crossref", title="Une étude transversale des éleveurs",
                                       abstract=FR_ABS, year=2020, url=None,
                                       external_id="langtest:2", doi=None)
        assert lang(read) == (None, "fr", "detected")
        # Found again through a source that names its language: the source's word wins.
        again, new = S._ingest_doc_direct(source="crossref", title="Une étude transversale des éleveurs",
                                          abstract=FR_ABS, year=2020, url=None,
                                          external_id="langtest:2", doi=None, language="it")
        assert again == read and new is False
        assert lang(read) == ("it", "it", "source")
    finally:
        clean()
