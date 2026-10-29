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


# Real papers the first verdict refused, a refusal being final (review of Cost PR C).
CASE_TITLE = "Highly pathogenic avian influenza A(H5N1) in a backyard duck flock, Spain, 2025"
CASE_ABSTRACT = ("We describe an outbreak of highly pathogenic avian influenza A(H5N1) clade 2.3.4.4b in a "
                 "backyard flock of 40 Muscovy ducks in Spain in January 2025. Mortality reached 35% within "
                 "six days. Neurological signs predominated. Whole genome sequencing showed close relation to "
                 "viruses circulating in wild gulls. No human infection was detected among the five exposed "
                 "household members.")
CASE_REPORT = (f"{CASE_TITLE}\n\nAbstract\n{CASE_ABSTRACT}\n\nIntroduction\n" + _prose(12)
               + "\n\nCase description\nThe first clinical sign in the flock was lethargy. " + _prose(10)
               + " Corneal opacity was the most frequent sign in adult ducks, while no clinical sign in the "
                 "two geese kept with them was observed.\n\nResults\n" + _prose(12)
               + "\n\nDiscussion\n" + _prose(12) + "\n\nReferences\n"
               + "1. Author A, Author B. Avian influenza in Europe. Euro Surveill. 2024;29:1-10.\n" * 10)
HANTA_TITLE = "Hantavirus pulmonary syndrome in a rural worker from Neuquen, Argentina"
HANTA_ABSTRACT = ("We report a case of hantavirus pulmonary syndrome caused by Andes virus in a 34-year-old "
                  "rural worker from Neuquen province, Argentina. The patient had cleaned a storage shed with "
                  "rodent droppings two weeks before symptom onset. Serology and RT-PCR confirmed infection. "
                  "The patient recovered after intensive care. Contact tracing identified no secondary cases.")
SPANISH = ("Síndrome pulmonar por hantavirus en un trabajador rural de Neuquén, Argentina\n\nResumen\n"
           + "Presentamos un caso de síndrome pulmonar por hantavirus causado por virus Andes. " * 3
           + "\n\nAbstract\n" + HANTA_ABSTRACT + "\n\nIntroducción\n"
           + "El hantavirus Andes es endémico en la Patagonia y se transmite por roedores silvestres. " * 12
           + "\n\nCaso clínico\n" + "El paciente consultó por fiebre, mialgias y disnea progresiva. " * 20
           + "\n\nDiscusión\n" + "La exposición ocupacional a roedores sigue siendo el principal riesgo. " * 15
           + "\n\nBibliografía\n" + "1. Martínez VP. Hantavirus en Argentina. Medicina. 2020;80:1-8.\n" * 8)
FOX_TITLE = "Avian influenza H5N1 in a red fox in Lower Saxony"
FOX_ABSTRACT = ("We describe the detection of highly pathogenic avian influenza virus H5N1 in a red fox found "
                "with neurological signs near a wild bird mass mortality site in Lower Saxony in 2023. The "
                "virus belonged to clade 2.3.4.4b and carried a PB2 mutation associated with mammalian "
                "adaptation.")
GERMAN = ("Aviäre Influenza H5N1 bei einem Rotfuchs in Niedersachsen\n\nZusammenfassung\n"
          + "Wir beschreiben den Nachweis des hochpathogenen aviären Influenzavirus H5N1. " * 3
          + "\n\nSummary\n" + FOX_ABSTRACT + "\n\nEinleitung\n" + "Seit 2021 zirkuliert das Virus in Wildvögeln. " * 25
          + "\n\nMaterial und Methoden\n" + "Gehirnproben wurden mittels RT-qPCR untersucht. " * 20
          + "\n\nErgebnisse\n" + "Alle Proben waren positiv mit Ct-Werten unter 25. " * 20
          + "\n\nDiskussion\n" + "Füchse können sich durch das Fressen infizierter Vögel anstecken. " * 20
          + "\n\nLiteratur\n" + "1. Autor A. Titel. Zeitschrift 2023;1:1-2.\n" * 10)


def test_real_papers_in_any_shape_are_kept():
    """A case report that writes "clinical sign in" three times, a Spanish short communication
    holding its English abstract, a German report with English summary, and a short paper on
    a publisher's HTML page with its cookie banner and sign-in link: all the paper."""
    for body, title, abstract in ((CASE_REPORT, CASE_TITLE, CASE_ABSTRACT), (SPANISH, HANTA_TITLE, HANTA_ABSTRACT),
                                  (GERMAN, FOX_TITLE, FOX_ABSTRACT)):
        assert len(body) < F.SECTIONS_SHORT_CHARS
        ok, why, signals = F.fulltext_verdict(body, title, abstract, "unpaywall")
        assert (ok, why) == (True, None), signals
    # "sign in" in clinical prose is no marker; next to account words it is one.
    assert F.fulltext_verdict(CASE_REPORT, CASE_TITLE, CASE_ABSTRACT, "unpaywall")[2]["markers"] == 0
    assert len(F._BOILERPLATE.findall("Sign in to your account. Sign in or register. Forgot your password?")) == 3
    # The headings of the corpus's languages, accents and case folded.
    for heading in ("Métodos", "Resultados", "Discusión", "Ergebnisse", "Diskussion", "Résultats",
                    "Risultati", "Conclusões", "Результаты", "结果"):
        assert F._SECTION.search(F.fold_words(heading)), heading
    for heading in ("Referencias", "Bibliografía", "Literatur", "Referências", "Bibliographie", "参考文献"):
        assert F._REFERENCES.search(F.fold_words(heading)), heading
    # A short open-access article whose HTML page carries its publisher's chrome: kept.
    chrome = ("We use cookies to improve your experience. Accept all cookies. Sign in to your account. "
              + _article(n=25))
    assert len(chrome) < F.LANDING_SHORT_CHARS
    ok, why, signals = F.fulltext_verdict(chrome, TITLE, ABSTRACT, "openalex_oa")
    assert (ok, why) == (True, None) and signals["markers"] >= 3 and signals["plainly_the_paper"], signals
    # And the pages that are not the paper are still refused.
    assert F.fulltext_verdict(LANDING, TITLE, ABSTRACT, "unpaywall")[:2] == (False, "landing_page")
    wall = (f"{TITLE}. Sign in to your account to read this article. Forgot your password? Create an account. "
            "Access through your institution. " + _prose(25))
    assert F.fulltext_verdict(wall, TITLE, ABSTRACT, "unpaywall")[:2] == (False, "landing_page")


def test_the_cleanup_does_not_count_these_real_papers():
    """The dry run applies the same verdict: it no longer counts them as junk to relabel."""
    for body, title, abstract in ((CASE_REPORT, CASE_TITLE, CASE_ABSTRACT), (SPANISH, HANTA_TITLE, HANTA_ABSTRACT),
                                  (GERMAN, FOX_TITLE, FOX_ABSTRACT)):
        assert F.fulltext_verdict(body, title, abstract, "unknown")[0] is True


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
    monkeypatch.setattr(P, "_fulltext_of", lambda row, accept=None: (LANDING, "unpaywall", []))
    assert P._fetch_and_store_fulltext({"id": a, "title": TITLE, "abstract": ABSTRACT}) == (False, "refused")
    (outcome, reason, held, settled), chunks = _state(docs, a)
    assert (outcome, reason, held, settled) == ("refused", "landing_page", False, True) and chunks == {}
    # A row that does not carry its title and abstract is judged on the stored ones.
    monkeypatch.setattr(P, "_fulltext_of", lambda row, accept=None: (ABSTRACT_PAGE, "openalex_oa", []))
    assert P._fetch_and_store_fulltext({"id": b}) == (False, "refused")
    assert _state(docs, b)[0][:2] == ("refused", "abstract_only")
    # The paper itself is stored, and its outcome says so.
    monkeypatch.setattr(P, "_fulltext_of", lambda row, accept=None: (_article(), "unpaywall", []))
    assert P._fetch_and_store_fulltext({"id": b, "title": TITLE, "abstract": ABSTRACT}) == (True, None)
    (outcome, reason, held, settled), chunks = _state(docs, b)
    assert (outcome, reason, held, settled) == ("stored", None, True, True) and chunks["fulltext_section"] > 1
    # The batch counts a refusal among the texts not found, never as an error.
    assert "refused" in P.FULLTEXT_NOT_FOUND_REASONS


class _Answer:
    def __init__(self, status, body=None):
        self.status_code, self._body, self.text = status, body or {}, ""

    def json(self):
        return self._body

    def __bool__(self):
        return self.status_code < 400


def _cascade(monkeypatch, links: dict, answers=None) -> list:
    """The real cascade, its transport stubbed: Unpaywall's best location and Semantic
    Scholar's open-access PDF are the links of `links` (`url -> text`, None for nothing
    readable); every other service knows nothing. Returns the links read."""
    read: list = []
    answers = answers or {}

    def _get(url, params=None, timeout=20, headers=None):
        for key, ans in answers.items():
            if key in str(url):
                return ans
        if "unpaywall" in str(url):
            return _Answer(200, {"best_oa_location": {"url": "https://publisher.example/landing"}})
        if "semanticscholar" in str(url):
            return _Answer(200, {"openAccessPdf": {"url": "https://repository.example/paper.pdf"}})
        return _Answer(404)

    def _link(url, source):
        read.append(source)
        got = links.get(url)
        return (got, None) if got else (None, f"{source}:pdf_empty")
    monkeypatch.setattr(P, "_ft_get", _get)
    monkeypatch.setattr(P, "_ft_ncbi_get", lambda url, params, timeout=20, use_key=True: _Answer(404))
    monkeypatch.setattr(P, "s2_headers_paced", lambda: {})
    monkeypatch.setattr(P, "_link_text_ft", _link)
    monkeypatch.delenv("CORE_API_KEY", raising=False)
    return read


def test_a_refused_page_lets_the_next_source_give_the_paper(docs, monkeypatch):
    """Unpaywall's best location is a landing page; Semantic Scholar holds the paper. The
    first text refused ended the cascade, and the paper lost its full text for good."""
    a = IDS[0]
    read = _cascade(monkeypatch, {"https://publisher.example/landing": LANDING,
                                  "https://repository.example/paper.pdf": _article()})
    row = {"id": a, "external_id": "crossref:x", "doi": "10.5555/landing.one", "pmid": None,
           "title": TITLE, "abstract": ABSTRACT}
    assert P._fetch_and_store_fulltext(row) == (True, None)
    assert read == ["unpaywall", "semanticscholar"], "the next source was asked"
    (outcome, reason, held, settled), chunks = _state(docs, a)
    assert (outcome, reason, held, settled) == ("stored", None, True, True) and chunks["fulltext_section"] > 1
    with docs.cursor() as cur:
        cur.execute("SELECT DISTINCT metadata_json->>'source' FROM document_chunk WHERE document_id = %s", (a,))
        assert [r[0] for r in cur.fetchall()] == ["semanticscholar"]
    # The refusal is named among the reasons the cascade gives.
    _t, _s, fails = P._fulltext_of(row, accept=lambda txt, src: P._refusal_of(row, txt, src)[0])
    assert "unpaywall:refused:landing_page" in fails and _s == "semanticscholar"


def test_refused_everywhere_is_refused_and_a_silent_service_is_an_error(docs, monkeypatch):
    b, c = IDS[1], IDS[2]
    _cascade(monkeypatch, {"https://publisher.example/landing": LANDING,
                           "https://repository.example/paper.pdf": ABSTRACT_PAGE})
    row = {"id": b, "external_id": "crossref:y", "doi": "10.5555/landing.two", "pmid": None,
           "title": TITLE, "abstract": ABSTRACT}
    assert P._fetch_and_store_fulltext(row) == (False, "refused")
    assert _state(docs, b)[0] == ("refused", "landing_page", False, True), "the first refusal is the reason"
    # One page refused, and a service that did not answer: it may hold the paper, so the
    # article is an error, asked again, never settled as refused.
    _cascade(monkeypatch, {"https://publisher.example/landing": LANDING},
             answers={"semanticscholar": _Answer(429)})
    row = {**row, "id": c, "doi": "10.5555/landing.three"}
    assert P._fetch_and_store_fulltext(row) == (False, P.FULLTEXT_UNANSWERED)
    assert _state(docs, c)[0][:3] == ("error", None, False)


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
