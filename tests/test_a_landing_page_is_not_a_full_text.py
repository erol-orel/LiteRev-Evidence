"""A landing page is not a full text (Cost PR C, item H).

The full-text fetch stored pages that were not the paper (a publisher's landing page, a login
or cookie wall, an abstract page, another paper) as full-text chunks, and the extraction then
paid full-text price to read them. Each downloaded text is now checked before it is stored
(api/fulltext_check.py, cheap signals that must agree), a refused one is not stored and its
outcome says why (it is settled: the abstract is read once), and a one-off cleanup flags the
ones stored before: a dry run that counts, then a relabel that deletes nothing.
"""
from __future__ import annotations

import random

import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from api import fulltext_check as F  # noqa: E402
from api import pipeline as P  # noqa: E402
from conftest import ensure_document_columns  # noqa: E402

TITLE = "Seroprevalence of avian influenza A(H5N1) antibodies among poultry workers in the Nile Delta"
ABSTRACT = (
    "Background: Highly pathogenic avian influenza A(H5N1) remains endemic in Egyptian poultry, "
    "and backyard flocks bring people into daily contact with infected birds. Methods: We conducted "
    "a cross-sectional serosurvey of 1,240 poultry workers in four governorates of the Nile Delta "
    "between March 2019 and February 2020, testing sera by microneutralisation and confirming "
    "positives by haemagglutination inhibition. Results: Nineteen workers were seropositive, a "
    "seroprevalence of 1.5 percent; slaughtering birds at home and handling sick birds without "
    "gloves were associated with seropositivity. Conclusions: Mild or subclinical infections occur "
    "among exposed workers, and protective equipment should be promoted.")

_rng = random.Random(7)
_WORDS = ("cohort sample serum titre exposure flock market village season farmer handler bird duck "
          "chicken assay protocol interview questionnaire consent laboratory district household "
          "vaccination surveillance outbreak mortality incidence ratio interval regression model "
          "variable covariate adjusted crude analysis estimate prevalence infection antibody").split()


def _prose(n_sentences: int, rng: random.Random = _rng) -> str:
    return " ".join(" ".join(rng.choice(_WORDS) for _ in range(rng.randint(9, 16))).capitalize() + "."
                    for _ in range(n_sentences))


def _article(title=TITLE, abstract=ABSTRACT, n=60) -> str:
    return (f"{title}\nAbstract\n{abstract}\nIntroduction\n{_prose(n)}\nMethods\n{_prose(n)}\n"
            f"Results\n{_prose(n)}\nDiscussion\n{_prose(n)}\nReferences\n"
            + " ".join(f"{k}. Author A, Author B. A study of birds. J Virol. 20{10 + k % 9}." for k in range(1, 40)))


LANDING = (f"{TITLE} | Journal of Zoonoses. We use cookies to improve your experience on our website. "
           "Accept all cookies. Cookie settings. Sign in or register. Access through your institution. "
           "Purchase this article for 39.95 USD. Rent this article. Subscribe to this journal. "
           f"{ABSTRACT[:400]} ... Related articles. " + _prose(15))
ABSTRACT_PAGE = (f"{TITLE}\nAuthors: A. Hassan, B. Saleh, C. Mostafa, D. Ibrahim. Affiliations: Faculty of "
                 "Veterinary Medicine, Cairo University, Giza, Egypt; National Research Centre, Dokki. "
                 f"Abstract\n{ABSTRACT}\nKeywords: avian influenza; H5N1; poultry workers; serosurvey; Egypt. "
                 "Received 12 March 2021; accepted 3 June 2021. Copyright the authors. Cite this article. "
                 "Download citation. Share this article on social media.")
OTHER_TITLE = "Ticks and tick-borne pathogens in cattle of the Ethiopian highlands"
OTHER_ABSTRACT = ("Ticks were collected from cattle in five districts and screened by PCR for Anaplasma, "
                  "Babesia and Theileria species; prevalence varied with altitude and season, and "
                  "acaricide use was irregular across the surveyed herds and their owners.")
OTHER_PAPER = _article(OTHER_TITLE, OTHER_ABSTRACT, n=40)
LETTER = (f"{TITLE}\nTo the Editor: {ABSTRACT}\n" + _prose(65)
          + "\nReferences\n1. Author A. A study of birds. Emerg Infect Dis. 2018.\n"
            "2. Author B. Markets and birds. Lancet. 2019.\n3. Author C. Gloves. Vaccine. 2020.")


# ── The verdict ──────────────────────────────────────────────────────────────

def test_pages_that_are_not_the_paper_are_refused_with_their_reason():
    assert F.fulltext_verdict(LANDING, TITLE, ABSTRACT, "unpaywall")[:2] == (False, "landing_page")
    assert F.fulltext_verdict(ABSTRACT_PAGE, TITLE, ABSTRACT, "openalex_oa")[:2] == (False, "abstract_only")
    assert F.fulltext_verdict(OTHER_PAPER, TITLE, ABSTRACT, "semanticscholar")[:2] == (False, "not_the_paper")
    assert F.fulltext_verdict("Page not found. " * 20, TITLE, ABSTRACT, "core")[:2] == (False, "too_short")
    short_no_sections = TITLE + " " + _prose(40)
    assert 2000 < len(short_no_sections) < F.SECTIONS_SHORT_CHARS
    assert F.fulltext_verdict(short_no_sections, TITLE, None, "unpaywall")[:2] == (False, "no_article_sections")


def test_a_real_paper_and_a_short_research_letter_are_kept():
    paper = _article()
    ok, why, signals = F.fulltext_verdict(paper, TITLE, ABSTRACT, "unpaywall")
    assert ok and why is None and signals["abstract_share"] > 0.9 and signals["title_found"]
    assert 6000 < len(LETTER) < 9000
    assert F.fulltext_verdict(LETTER, TITLE, ABSTRACT, "biorxiv")[:2] == (True, None)
    # A PMC copy is the paper by construction: only refused when it is the abstract alone.
    assert F.fulltext_verdict(OTHER_PAPER, TITLE, ABSTRACT, "europepmc:PMC123")[:2] == (True, None)
    assert F.fulltext_verdict(ABSTRACT_PAGE, TITLE, ABSTRACT, "pmc:PMC123")[:2] == (False, "abstract_only")
    # A paper whose stored abstract is missing is judged on the rest.
    assert F.fulltext_verdict(paper, TITLE, None, "unpaywall")[:2] == (True, None)


# ── At storage ───────────────────────────────────────────────────────────────

IDS = list(range(98301, 98307))


@pytest.fixture()
def docs(db_conn):
    try:
        with main.engine.connect():
            pass
    except Exception:                                        # noqa: BLE001
        pytest.skip("main.engine cannot reach the database")
    with db_conn.cursor() as cur:
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
        created = ensure_document_columns(cur)
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("is_duplicate", "BOOLEAN DEFAULT FALSE"),
                         ("external_id", "TEXT"), ("doi", "TEXT")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        for col, typ in (("embedding", "TEXT"), ("metadata_json", "JSONB"), ("chunk_weight", "FLOAT DEFAULT 1.0")):
            cur.execute(f"ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS {col} {typ}")
        main._ensure_extraction_columns()
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (IDS,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (IDS,))
        for i in IDS:
            cur.execute("INSERT INTO literature_document (id, title, abstract, project_context, source) "
                        "VALUES (%s, %s, %s, 'literev', 'pubmed')", (i, TITLE, ABSTRACT))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (IDS,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (IDS,))
        if created:
            cur.execute("DROP TABLE document_chunk")


def _state(conn, i):
    with conn.cursor() as cur:
        cur.execute(f"SELECT fulltext_outcome, fulltext_refused_reason, has_fulltext_chunk, "
                    f"{main.fulltext_settled_sql('d')} FROM literature_document d WHERE id = %s", (i,))
        out = cur.fetchone()
        cur.execute("SELECT chunk_type, COUNT(*) FROM document_chunk WHERE document_id = %s GROUP BY 1", (i,))
        return out, dict(cur.fetchall())


def test_a_landing_page_fetched_is_not_stored_and_settles_the_article(docs, monkeypatch):
    a, b = IDS[0], IDS[1]
    monkeypatch.setattr(P, "_fulltext_of", lambda row: (LANDING, "unpaywall", []))
    assert P._fetch_and_store_fulltext({"id": a, "title": TITLE, "abstract": ABSTRACT}) == (False, "refused")
    (outcome, reason, held, settled), chunks = _state(docs, a)
    assert (outcome, reason, held, settled) == ("refused", "landing_page", False, True) and chunks == {}
    # A row that does not carry its title and abstract is judged on the stored ones.
    monkeypatch.setattr(P, "_fulltext_of", lambda row: (ABSTRACT_PAGE, "openalex_oa", []))
    assert P._fetch_and_store_fulltext({"id": b}) == (False, "refused")
    assert _state(docs, b)[0][:2] == ("refused", "abstract_only")
    # The paper itself is stored, and its outcome says so.
    monkeypatch.setattr(P, "_fulltext_of", lambda row: (_article(), "unpaywall", []))
    assert P._fetch_and_store_fulltext({"id": b, "title": TITLE, "abstract": ABSTRACT}) == (True, None)
    (outcome, reason, held, settled), chunks = _state(docs, b)
    assert (outcome, reason, held, settled) == ("stored", None, True, True) and chunks["fulltext_section"] > 1
    # The batch counts a refusal among the texts not found, never as an error.
    assert "refused" in P.FULLTEXT_NOT_FOUND_REASONS


# ── The one-off cleanup ──────────────────────────────────────────────────────

def _store(cur, doc, body, source):
    import json
    cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type, metadata_json, embedding) "
                "VALUES (%s, 0, %s, 'fulltext_section', %s::jsonb, '[0.1]')",
                (doc, body, json.dumps({"source": source, "chunk_index": 0})))


def test_the_cleanup_counts_first_then_flags_only_the_junk_and_deletes_nothing(docs):
    landing, abstract_page, paper, upload = IDS[2], IDS[3], IDS[4], IDS[5]
    with docs.cursor() as cur:
        _store(cur, landing, LANDING, "unpaywall")
        _store(cur, abstract_page, ABSTRACT_PAGE, "openalex_oa")
        _store(cur, paper, _article(), "europepmc:PMC1")
        _store(cur, upload, LANDING, "upload")
        cur.execute("UPDATE literature_document SET extraction_json = '{\"source\": \"fulltext\"}' WHERE id = %s",
                    (landing,))
        cur.execute("SELECT COUNT(*) FROM document_chunk WHERE document_id = ANY(%s)", (IDS,))
        n_chunks = cur.fetchone()[0]

    def ours(out):
        return {s["id"]: s["reason"] for s in out["samples"] if s["id"] in IDS}

    dry = F.flag_refused_fulltexts(dry_run=True, after_id=min(IDS) - 1, limit=5000)
    assert ours(dry) == {landing: "landing_page", abstract_page: "abstract_only"}
    assert dry["by_source"]["unpaywall"]["landing_page"] >= 1 and dry["refused_extracted_from_text"] >= 1
    assert dry["applied"] == 0
    for i in (landing, abstract_page, paper, upload):
        assert _state(docs, i)[1] == {"fulltext_section": 1}, "a dry run changes nothing"

    done = F.flag_refused_fulltexts(dry_run=False, after_id=min(IDS) - 1, limit=5000)
    assert ours(done) == ours(dry) and done["applied"] >= 2
    for i, why in ((landing, "landing_page"), (abstract_page, "abstract_only")):
        (outcome, reason, held, settled), chunks = _state(docs, i)
        assert (outcome, reason, held, settled) == ("refused", why, False, True)
        assert chunks == {F.REFUSED_CHUNK_TYPE: 1}, "relabelled, not deleted"
    with docs.cursor() as cur:
        cur.execute("SELECT embedding, metadata_json->>'chunk_type_before', metadata_json->>'refused_reason' "
                    "FROM document_chunk WHERE document_id = %s", (landing,))
        assert cur.fetchone() == (None, "fulltext_section", "landing_page")
        cur.execute("SELECT COUNT(*) FROM document_chunk WHERE document_id = ANY(%s)", (IDS,))
        assert cur.fetchone()[0] == n_chunks
    assert _state(docs, paper)[0][2] is True and _state(docs, upload)[0][2] is True, "the paper and the upload stay"

    again = F.flag_refused_fulltexts(dry_run=False, after_id=min(IDS) - 1, limit=5000)
    assert ours(again) == {} and not any(i in IDS for i in [s["id"] for s in again["samples"]])

    # The corpus maintenance never takes a refused chunk for a legacy one to reclassify.
    from api.corpus import NONSTD_CHUNKS_SQL
    with docs.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) FROM document_chunk WHERE {NONSTD_CHUNKS_SQL} AND document_id = ANY(%s)", (IDS,))
        assert cur.fetchone()[0] == 0
    # And the extraction reads none of it.
    from api import extraction as X
    with main.engine.connect() as conn:
        info = X._article_text_info(conn, {"id": landing, "title": TITLE, "abstract": ABSTRACT})
    assert info["source"] == "abstract"


def test_the_route_is_a_dry_run_by_default_and_needs_the_key(docs):
    from fastapi.testclient import TestClient
    c = TestClient(main.app)
    assert c.post("/admin/fulltext/flag-refused").status_code in (401, 403)
    body = c.post("/admin/fulltext/flag-refused", headers={"X-API-Key": "test-write-key"}).json()
    assert body["dry_run"] is True and body["applied"] == 0
