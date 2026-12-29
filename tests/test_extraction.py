"""Structured extraction in the shape of the T2.4 / T4.5 data extraction template
(api/extraction.py).

Pure tests cover the parsing, the quote check, the template's column titles, who is
(re)extracted and the workbook; the integration tests run the whole map step against the
test database with a stubbed LLM: every relevant article is read (above the threshold or
included by hand, never the excluded), the result is cached on the article row, the full
text replaces an abstract-only pass, and a failing article stops being retried."""
import io
import json
import types

import pytest

pytest.importorskip("fastapi")

import main
from api import extraction
from conftest import patch_app, WRITE_HEADERS as HDR

SID = "usr-extraction-test"
OTHER = "usr-extraction-other"
IDS = (9701, 9702, 9703, 9704, 9705, 9706)
PAPER = ("Outbreak of HPAI A(H5N1) in poultry and cats, Germany. Seventeen exposed persons were "
         "identified. Among veterinary authority staff, 7 of 7 were not vaccinated against "
         "seasonal influenza. No antibodies against H5N1 were detected in 11 sera.")


def _raw(**over):
    base = {
        "ref": {"description": "Outbreak investigation in a poultry holding.", "article_type": "outbreak report",
                "location": "Sigmaringen, Germany", "risk_pop": "17", "positive": 0, "math_model": False},
        "coverage": {"sex_gender": False, "ppe": True, "vaccination": True},
        "observations": [{
            "sheet": "human_exp", "transmission_mode": "contact", "disease": "HPAI A(H5N1)",
            "group": "occupation", "covariate": "veterinary authority staff", "value": 7,
            "descr": "number exposed", "n_cases": 0, "pop_risk": "7",
            "original_name": "Table 4", "page_section": "Table 4", "source_kind": "Table",
            "quote": "7 of 7 were not vaccinated against seasonal influenza"}],
    }
    base.update(over)
    return base


# ── The template, verbatim ──────────────────────────────────────────────────
def test_the_columns_are_the_templates_titles_to_the_letter():
    ref = [t for t, _ in extraction.REF_COLUMNS]
    assert len(ref) == 19 and ref[0] == "ID" and ref[-1] == "Exclusion"
    # The workbook spells two titles with a trailing and a doubled space: kept as they are.
    assert "study area NUTS level 1 " in ref and "Number  of positive (cases)" in ref
    names = {k: v[0] for k, v in extraction.SHEET_COLUMNS.items()}
    assert names == {"human_susc": "HUMAN_COV_SUSC", "human_exp": "HUMAN_COV_EXP", "env": "ENV_COV",
                     "animal": "ANIMALorRESERVOIR_COV", "vector": "VECTOR_COV"}
    hum = [t for t, _ in extraction.SHEET_COLUMNS["human_exp"][1]]
    assert hum == ["ID", "TRANSMISSION MODE", "DISEASE", "COV_HUM_GROUP", "COVARIATE_hum", "Value_hum",
                   "descr_hum", "notes_hum", "N_cases_hum", "Pop_risk_Hum", "Variable original name",
                   "Page/section", "Extraction from Table/Figure/text"]
    assert [t for t, _ in extraction.SHEET_COLUMNS["env"][1]][3] == "COVARIATE_env"
    assert [t for t, _ in extraction.SHEET_COLUMNS["animal"][1]][3] == "COV_ANIM_GROUP"
    assert [t for t, _ in extraction.SHEET_COLUMNS["vector"][1]][3] == "COV_VEC_GROUP"


# ── Parsing ─────────────────────────────────────────────────────────────────
def test_parsing_keeps_real_rows_flags_the_unverifiable_and_drops_the_unusable():
    raw = _raw()
    raw["observations"] += [
        {"sheet": "nonsense", "covariate": "x"},                                  # unknown sheet
        {"sheet": "env", "covariate": ""},                                       # no covariate
        {"sheet": "animal", "covariate": "Felis catus", "value": "about half",   # text value
         "descr": "cats", "quote": "an excerpt the paper never contained"},
        "not an object",
    ]
    out = extraction.parse_extraction(raw, PAPER)
    assert [o["covariate"] for o in out["observations"]] == ["veterinary authority staff", "Felis catus"]
    first, second = out["observations"]
    assert first["value"] == 7 and first["pop_risk"] == 7 and first["n_cases"] == 0
    assert first["source_kind"] == "table" and first["quote_verified"] is True
    # A value that is not a number is kept, as text, instead of being lost.
    assert second["value"] is None and second["descr"] == "about half. cats"
    # A quote the text does not contain is KEPT and flagged, not silently filtered.
    assert second["quote_verified"] is False
    assert out["ref"]["risk_pop"] == 17 and out["ref"]["math_model"] is False
    # Coverage: true only when the model said true, false otherwise (never unknown).
    assert out["coverage"]["ppe"] is True and out["coverage"]["sex_gender"] is False
    assert set(out["coverage"]) == set(extraction.COVERAGE_KEYS)


def test_numbers_are_coerced_and_junk_is_not_a_number():
    f = extraction._to_number
    assert f("12,5") == 12.5 and f(" 3 ") == 3 and f(4.0) == 4 and isinstance(f(4.0), int)
    assert f("1 280") == 1280 and f(0) == 0
    assert f(True) is None and f(None) is None and f("n/a") is None and f("<10") is None
    assert f(float("nan")) is None and f(float("inf")) is None


def test_the_quote_check_ignores_line_breaks_and_case_but_not_words_or_figures():
    assert extraction.quote_in_text("7 of 7 were NOT vaccinated\nagainst seasonal influenza", PAPER)
    assert not extraction.quote_in_text("8 of 8 were not vaccinated", PAPER)
    assert not extraction.quote_in_text("", PAPER) and not extraction.quote_in_text(None, PAPER)


def test_the_number_of_observations_is_bounded_and_a_non_object_is_refused():
    many = _raw(observations=[{"sheet": "env", "covariate": f"c{i}"} for i in range(500)])
    assert len(extraction.parse_extraction(many, "")["observations"]) == extraction._MAX_OBSERVATIONS
    with pytest.raises(ValueError):
        extraction.parse_extraction([], "")


def test_the_prompt_forbids_the_em_dash_and_asks_for_quotes():
    p = extraction._EXTRACTION_SYSTEM
    assert chr(0x2014) not in p and "em dash" in p
    assert "verbatim" in p and "quote" in p


# ── Who gets (re)extracted ──────────────────────────────────────────────────
def test_an_article_is_extracted_once_then_again_only_for_a_reason():
    abstract = "x" * 200
    cur = {"v": extraction.EXTRACTION_VERSION, "source": "abstract"}
    # Read once (Cost PR C): an article whose full text has not been settled waits for it,
    # instead of being read from its abstract now and again when its text arrives.
    assert extraction._needs_extraction({"abstract": abstract}) is False
    assert extraction._waiting_for_fulltext({"abstract": abstract})
    settled = {"abstract": abstract, "fulltext_settled": True}
    assert extraction._needs_extraction(settled) is True
    assert extraction._needs_extraction({**settled, "extraction_json": cur}) is False
    # The full text arrived after an abstract-only pass: NOT read again by itself, which was
    # the second paid call per paper; it can be read again on demand, at a stated price.
    # "Arrived" is a stored CHUNK, not the has_fulltext flag, which the enrichment pass sets
    # as soon as Unpaywall returns an open access LINK.
    later = {"abstract": abstract, "has_fulltext_chunk": True, "extraction_json": cur}
    assert extraction._needs_extraction(later) is False and extraction._upgradable(later)
    from_text = {**later, "extraction_json": {**cur, "source": "fulltext"}}
    assert extraction._needs_extraction(from_text) is False and not extraction._upgradable(from_text)
    # The flag alone changes nothing: a link is not a text.
    flagged = {"abstract": abstract, "has_fulltext": True, "extraction_json": cur, "fulltext_settled": True}
    assert extraction._needs_extraction(flagged) is False and not extraction._upgradable(flagged)
    # A newer extraction version makes everything eligible again, once its text is settled.
    assert extraction._needs_extraction({**settled,
                                         "extraction_json": {**cur, "v": extraction.EXTRACTION_VERSION - 1}}) is True
    # Nothing to read, or too many failures: left alone.
    assert extraction._needs_extraction({"abstract": "short", "fulltext_settled": True}) is False
    assert extraction._needs_extraction({**settled, "extraction_attempts": 3}) is False


# ── One LLM call ────────────────────────────────────────────────────────────
def _fake_client(content=None, finish="stop", boom=None, seen=None):
    def create(**kw):
        if seen is not None:
            seen.append(kw)
        if boom:
            raise boom
        if content is None:
            text_ = json.loads(kw["messages"][1]["content"])["text"]
            body = _raw()
            body["observations"][0]["quote"] = text_.split(".")[1].strip()[:60]
        else:
            body = content
        msg = types.SimpleNamespace(content=json.dumps(body))
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason=finish)])
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))


def test_one_article_goes_through_one_call_and_comes_back_stamped():
    seen: list = []
    out = extraction.extract_article(_fake_client(_raw(), seen=seen), {"id": 1}, PAPER, "abstract", False, "HPAI")
    assert len(seen) == 1 and seen[0]["temperature"] == 0 and seen[0]["response_format"] == {"type": "json_object"}
    assert json.loads(seen[0]["messages"][1]["content"])["disease_of_interest"] == "HPAI"
    assert out["v"] == extraction.EXTRACTION_VERSION and out["source"] == "abstract"
    assert out["truncated"] is False and out["n_chars"] == len(PAPER)
    # The reproducibility record: which model, which prompt, when.
    assert out["model"] and out["prompt_sha"] == extraction.PROMPT_SHA and len(out["prompt_sha"]) == 10
    assert out["extracted_at"].endswith("+00:00")
    assert out["observations"][0]["quote_verified"] is True


def _cut_raw() -> str:
    """An answer cut at its ceiling before its coverage: nothing of it can be kept."""
    full = json.dumps(_raw())
    return full[:full.index('"coverage"') + 10]


def test_a_truncated_or_failed_call_raises_instead_of_caching_an_empty_answer():
    seen: list = []
    with pytest.raises(extraction.ExtractionCutTwice):
        extraction.extract_article(_seq_client(["length", "length"], seen, content=_cut_raw()),
                                   {"id": 1}, PAPER, "abstract", False)
    assert len(seen) == 2, "a cut answer gets one condensed retry, and no more"
    with pytest.raises(RuntimeError):
        extraction.extract_article(_fake_client(boom=RuntimeError("down")), {"id": 1}, PAPER, "abstract", False)


# A rich paper (a meta-analysis, a serology table, a KAP survey) asked for up to 120 rows
# with 300-character quotes overflowed the 8,000-token answer: cut mid-JSON, the same cut at
# every attempt, given up after three. On HPAI_last the 8 articles that failed that way were
# among the richest for the review, and no extracted article held more than 72 rows.

def _seq_client(finishes, seen, content=None):
    """A client whose successive answers end with the given finish reasons. A cut answer
    (`length`) carries `content` when given, the text up to the cut."""
    def create(**kw):
        seen.append(kw)
        finish = finishes[min(len(seen), len(finishes)) - 1]
        body = content if (content is not None and finish == "length") else json.dumps(_raw())
        msg = types.SimpleNamespace(content=body)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason=finish)])
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))


def test_a_cut_answer_is_asked_again_condensed_and_says_so():
    """When nothing of the cut answer can be kept (cut before its coverage); one whose
    complete rows can be kept is not asked again (tests/test_fewer_calls_per_paper.py)."""
    seen: list = []
    out = extraction.extract_article(_seq_client(["length", "stop"], seen, content=_cut_raw()),
                                     {"id": 1}, PAPER, "fulltext", False)
    assert len(seen) == 2
    first, second = seen[0]["messages"][0]["content"], seen[1]["messages"][0]["content"]
    assert second == first + extraction._CONDENSED_RULE
    assert "at most 50 observations" in second and chr(0x2014) not in second
    assert seen[0]["max_tokens"] == seen[1]["max_tokens"] == extraction._EXTRACTION_MAX_TOKENS
    assert out["condensed"] is True
    # One prompt, one fingerprint: `condensed` says which papers took the second road. The
    # condensed rule used to change the sha, and one register showed two prompts (audit A5-30).
    assert out["prompt_sha"] == extraction.PROMPT_SHA


def test_an_answer_that_fits_is_not_condensed():
    seen: list = []
    out = extraction.extract_article(_seq_client(["stop"], seen), {"id": 1}, PAPER, "fulltext", False)
    assert len(seen) == 1 and out["condensed"] is False and out["prompt_sha"] == extraction.PROMPT_SHA


# ── The template workbook ───────────────────────────────────────────────────
def _articles():
    ex = extraction.parse_extraction(_raw(), PAPER)
    ex.update({"v": 1, "source": "abstract", "truncated": False})
    ex["observations"].append({**ex["observations"][0], "sheet": "env", "covariate": "free ranging",
                               "page_section": "Table 2"})
    ex["ref"]["math_model"] = True
    return [{"id": 77, "authors": "Dressler A; Wagner-Wiening C", "doi": "10.2807/x", "year": 2026,
             "extraction_json": ex, "screening_status": None},
            {"id": 78, "authors": "", "doi": None, "year": None, "extraction_json": None}]


def test_the_workbook_has_the_templates_sheets_columns_and_the_review_columns_on_the_right():
    openpyxl = pytest.importorskip("openpyxl")
    data = extraction.build_workbook(_articles(), "1 of the 2 relevant articles are extracted.", "AB")
    wb = openpyxl.load_workbook(io.BytesIO(data))
    assert wb.sheetnames == ["README", "REF", "HUMAN_COV_SUSC", "HUMAN_COV_EXP", "ENV_COV",
                             "ANIMALorRESERVOIR_COV", "VECTOR_COV"]
    assert "1 of the 2 relevant" in wb["README"]["A2"].value
    readme_text = " ".join(str(r[0].value) for r in wb["README"].iter_rows())
    assert "Made with: unknown, prompt unknown (1 papers)" in readme_text
    ref = [c.value for c in wb["REF"][1]]
    # The template's columns to the letter, then what was read of each paper on the right.
    assert ref[:len(extraction.REF_COLUMNS)] == [t for t, _ in extraction.REF_COLUMNS]
    assert ref[len(extraction.REF_COLUMNS):] == ["Screening status", "Extracted from", "Characters read", "Text cut at the size limit (Y/N)",
                                                 "Condensed answer (Y/N)", "Answer cut, complete rows kept (Y/N)"]
    row = {h: c.value for h, c in zip(ref, wb["REF"][2], strict=True)}
    assert row["ID"] == "AB77" and row["first author name"] == "Dressler"
    assert row["reference"] == "https://doi.org/10.2807/x" and row["Mathematical model (Y/N)"] == "Y"
    assert row["Number of exposed (population at risk)"] == 17
    assert wb["REF"].max_row == 2                       # the unextracted article is not exported
    exp = wb["HUMAN_COV_EXP"]
    head = [c.value for c in exp[1]]
    assert head[:13] == [t for t, _ in extraction.SHEET_COLUMNS["human_exp"][1]]
    assert head[13:] == ["Outcome (as read)", "Outcome (codebook)", "Codebook label", "Review status", "Reviewed by",
                         "Quote", "Quote found in text", "Extracted from"]
    vals = {h: c.value for h, c in zip(head, exp[2], strict=True)}
    assert vals["COVARIATE_hum"] == "veterinary authority staff" and vals["Value_hum"] == 7
    assert vals["Quote found in text"] == "Y" and vals["Extracted from"] == "abstract"
    # The environment sheet has no page column in the template: it is added on the right.
    env_head = [c.value for c in wb["ENV_COV"][1]]
    assert env_head[-9:] == ["Page/section", "Outcome (as read)", "Outcome (codebook)", "Codebook label", "Review status",
                             "Reviewed by", "Quote", "Quote found in text", "Extracted from"]
    assert wb["ENV_COV"][2][env_head.index("Page/section")].value == "Table 2"
    assert wb["HUMAN_COV_SUSC"].max_row == 1


def test_the_long_csv_has_one_row_per_observation_with_its_sheet():
    import csv
    rows = list(csv.DictReader(io.StringIO(extraction.build_long_csv(_articles(), "AB"))))
    assert [(r["sheet"], r["covariate"]) for r in rows] == [
        ("human_exp", "veterinary authority staff"), ("env", "free ranging")]
    assert rows[0]["ID"] == "AB77" and rows[0]["quote"]
    # The disease as the paper wrote it, and the disease the pooled estimates file the row under:
    # a column added at the end, so a script that reads the columns by position keeps working.
    # Columns are added at the end, so a script that reads the columns by position keeps working.
    assert list(rows[0])[-2:] == ["disease_key", "screening_status"]
    assert [(r["disease"], r["disease_key"]) for r in rows] == [("HPAI A(H5N1)", "A(H5N1)")] * 2
    # Where the review stands on the paper, on each of its rows (audit extraction_rob-11).
    assert {r["screening_status"] for r in rows} == {"not screened (above the similarity threshold)"}


# ── Which studies the extraction holds (audit extraction_rob-11) ─────────────
def test_the_screening_label_says_where_the_review_stands():
    lab = extraction.screening_label
    assert lab({"screening_status": None}) == "not screened (above the similarity threshold)"
    assert lab({"screening_status": "included"}) == "included at title and abstract"
    assert lab({"screening_status": "included", "fulltext_status": "included"}) == "included at full text"
    assert lab({"screening_status": "excluded", "fulltext_status": "excluded"}) == "excluded at full text"
    assert lab({"screening_status": "excluded"}) == "excluded"
    # The included studies: the review's inclusion, and the full text's once that stage has voted.
    inc = extraction._included_final
    assert inc({"screening_status": "included"}, fulltext_started=False)
    assert not inc({"screening_status": "included"}, fulltext_started=True)        # awaiting full text
    assert inc({"screening_status": "included", "fulltext_status": "included"}, fulltext_started=True)
    assert not inc({"screening_status": None}, fulltext_started=False)            # never screened


def test_the_workbook_gives_each_paper_its_screening_status_and_an_exclusion_its_reason():
    openpyxl = pytest.importorskip("openpyxl")
    arts = _articles()
    arts[0]["screening_status"] = "included"
    gone = {**arts[0], "id": 79, "screening_status": "excluded", "fulltext_status": "excluded",
            "screening_reason": "full text: wrong_population"}
    data = extraction.build_workbook(arts, "note", "AB", excluded=[gone])
    wb = openpyxl.load_workbook(io.BytesIO(data))
    ref = [c.value for c in wb["REF"][1]]
    rows = [{h: c.value for h, c in zip(ref, r, strict=True)} for r in wb["REF"].iter_rows(min_row=2)]
    assert [(r["ID"], r["Screening status"], r["Exclusion"]) for r in rows] == [
        ("AB77", "included at title and abstract", None),
        ("AB79", "excluded at full text", "full text: wrong_population")]
    # The excluded paper is in REF only: none of its data rows reach the sheets.
    ids = {c.value for ws in wb.worksheets[2:] for c in ws["A"][1:]}
    assert "AB79" not in ids and "AB77" in ids


def test_the_first_author_is_the_family_name_when_the_stored_form_says_so():
    f = extraction._first_author
    assert f("Dressler A; Wagner-Wiening C") == "Dressler"
    assert f("Dressler, Aparna; Köster, Judith") == "Dressler"
    assert f("Aparna Dressler") == "Aparna Dressler"            # ambiguous: left for the reviewer
    assert f("") == "" and f(None) == ""


# ── Integration: the whole map step, LLM stubbed ────────────────────────────
@pytest.fixture()
def seeded(db_conn, engine):
    with db_conn.cursor() as cur:
        for sid in (SID, OTHER):
            cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (sid,))
            cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (sid,))
            cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(IDS),))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))
        for sid, name in ((SID, "Avian influenza"), (OTHER, "Another scenario")):
            cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned) "
                        "VALUES (%s, %s, 'h5n1', 'boolean', '{}', TRUE)", (sid, name))
        abstract = "Outbreak of avian influenza in a poultry holding. " + PAPER
        for i, t in zip(IDS, ("Above threshold", "Above threshold, full text", "Included by hand",
                              "Below threshold", "Excluded by a reviewer", "Fails"), strict=True):
            cur.execute("INSERT INTO literature_document (id, title, abstract, authors, doi, year, source, "
                        "is_duplicate, project_context) VALUES (%s,%s,%s,'Dressler A',%s,2026,'pubmed',"
                        "false,'literev')", (i, t, abstract, f"10.1/{i}"))
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, screening_status) VALUES "
                    "(%s, 9701, 0.90, NULL), (%s, 9702, 0.85, NULL), (%s, 9703, 0.10, 'included'),"
                    "(%s, 9704, 0.10, NULL), (%s, 9705, 0.95, 'excluded'), (%s, 9706, 0.80, NULL)", (SID,) * 6)
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                    "VALUES (%s, 9704, 0.99)", (OTHER,))
        for sid in (SID, OTHER):
            cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold) VALUES (%s, 0.45) "
                        "ON CONFLICT (scenario_id) DO UPDATE SET similarity_threshold = 0.45", (sid,))
        cur.execute("UPDATE literature_document SET has_fulltext = TRUE WHERE id = 9702")
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) VALUES "
                    "(9702, 1, %s, 'fulltext_section'), (9702, 0, %s, 'fulltext_section')",
                    ("Table 4. Veterinary authority staff, 7, none vaccinated. " + "z" * 600, "Methods. " + PAPER))
        # Read once (Cost PR C): the full-text step has looked for the others and found no
        # open-access text, so they are read from their abstract, once.
        cur.execute("UPDATE literature_document SET fulltext_outcome = 'not_found' "
                    "WHERE id = ANY(%s) AND id <> 9702", (list(IDS),))
    yield db_conn
    with db_conn.cursor() as cur:
        for sid in (SID, OTHER):
            cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (sid,))
            cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (sid,))
            cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(IDS),))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))


def _run(client):
    extraction._jobs[SID] = {"running": True, "total": 0, "done": 0, "failed": 0}
    return extraction._extract_scenario(SID, "Avian influenza")


def _stored(db_conn, i):
    with db_conn.cursor() as cur:
        cur.execute("SELECT extraction_json, extraction_attempts FROM literature_document WHERE id = %s", (i,))
        return cur.fetchone()


def test_every_relevant_article_is_extracted_once_and_never_the_excluded(seeded, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    client = _fake_client()
    boom = _fake_client(boom=RuntimeError("boom"))
    real_create = client.chat.completions.create

    def create(**kw):                                       # article 9706 always fails
        if "Fails" in kw["messages"][1]["content"] or json.loads(kw["messages"][1]["content"])["text"].startswith("Fails"):
            return boom.chat.completions.create(**kw)
        return real_create(**kw)
    client.chat.completions.create = create
    patch_app(monkeypatch, "_llm_client", lambda: client)

    res = _run(client)
    # Relevant: 9701, 9702 (above), 9703 (included by hand), 9706 (above). Not 9704, 9705.
    assert res == {"total": 4, "done": 3, "failed": 1}
    for i in (9701, 9702, 9703):
        ex, attempts = _stored(seeded, i)
        assert ex["v"] == extraction.EXTRACTION_VERSION and ex["observations"] and attempts == 0
    assert _stored(seeded, 9702)[0]["source"] == "fulltext"        # it had a full text
    assert _stored(seeded, 9701)[0]["source"] == "abstract"
    assert _stored(seeded, 9704)[0] is None and _stored(seeded, 9705)[0] is None
    ex6, attempts6 = _stored(seeded, 9706)
    assert ex6 is None and attempts6 == 1

    # The full text is read in chunk order, with the title first.
    st = extraction.extraction_status(SID)
    assert st["n_relevant"] == 4 and st["n_extracted"] == 3 and st["n_from_fulltext"] == 1
    assert st["n_from_abstract"] == 2 and st["n_pending"] == 1 and st["n_observations"] == 3

    # Second run: the three cached ones are NOT read again, only the failing one.
    assert _run(client) == {"total": 1, "done": 0, "failed": 1}
    assert _run(client) == {"total": 1, "done": 0, "failed": 1}
    # Three failures: left alone, and said so.
    assert _run(client) == {"total": 0, "done": 0, "failed": 0}
    assert extraction.extraction_status(SID)["n_given_up"] == 1


def test_a_full_text_that_arrives_later_is_read_again_only_when_asked(seeded, monkeypatch):
    """Read once (Cost PR C): the run that re-read every abstract-read article whose text
    had arrived since was the second paid call per paper. It is a choice now, priced."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    patch_app(monkeypatch, "_llm_client", lambda: _fake_client())
    _run(None)
    assert _stored(seeded, 9703)[0]["source"] == "abstract"
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET has_fulltext = TRUE WHERE id = 9703")
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                    "VALUES (9703, 0, %s, 'fulltext_section')", ("Methods. " + PAPER + " " + "y" * 600,))
    assert _run(None)["total"] == 0, "no automatic re-read"
    assert _stored(seeded, 9703)[0]["source"] == "abstract"
    st = extraction.extraction_status(SID)
    assert st["n_upgradable"] == 1 and st["upgrade_estimate_usd"] > 0 and st["n_pending"] == 0
    extraction._jobs[SID] = {"running": True, "total": 0, "done": 0, "failed": 0}
    assert extraction._extract_scenario(SID, "Avian influenza", reread_fulltext=True) == \
        {"total": 1, "done": 1, "failed": 0}
    assert _stored(seeded, 9703)[0]["source"] == "fulltext"
    assert extraction.extraction_status(SID)["n_upgradable"] == 0


def test_the_article_text_is_capped_per_prompt_and_says_so(seeded, monkeypatch):
    monkeypatch.setattr(extraction, "EXTRACTION_MAX_CHARS", 700)
    with main.engine.connect() as conn:
        text_, source, truncated = extraction._article_text(conn, {"id": 9702, "title": "T", "abstract": "a"})
    assert source == "fulltext" and truncated is True and text_.startswith("T\n\nMethods.")
    assert len(text_) <= 700 + 4


def test_the_endpoints_status_article_export_and_run(seeded, monkeypatch):
    openpyxl = pytest.importorskip("openpyxl")
    from fastapi.testclient import TestClient
    c = TestClient(main.app)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    patch_app(monkeypatch, "_llm_client", lambda: _fake_client())
    _run(None)

    st = c.get(f"/user-scenarios/{SID}/extraction/status").json()
    assert st["n_relevant"] == 4 and st["n_extracted"] == 4 and st["n_pending"] == 0

    art = c.get(f"/user-scenarios/{SID}/articles/9701/extraction").json()
    assert art["extraction"]["observations"][0]["covariate"] == "veterinary authority staff"
    # An article that is not in this scenario is not served through it.
    assert c.get(f"/user-scenarios/{OTHER}/articles/9701/extraction").status_code == 404
    assert c.get("/user-scenarios/nope/extraction/status").status_code == 404

    r = c.get(f"/user-scenarios/{SID}/extraction/export?id_prefix=ISS")
    assert r.status_code == 200 and "spreadsheetml" in r.headers["content-type"]
    assert "4 of the 4 relevant" in r.headers["x-coverage"]
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    assert [row[0].value for row in wb["REF"].iter_rows(min_row=2)] == ["ISS9701", "ISS9702", "ISS9703", "ISS9706"]
    csv_r = c.get(f"/user-scenarios/{SID}/extraction/export?format=csv")
    assert csv_r.status_code == 200 and "human_exp" in csv_r.text
    assert c.get(f"/user-scenarios/{SID}/extraction/export?format=pdf").status_code == 400

    # Starting a run needs the write key, and answers honestly when nothing is left or no LLM.
    assert c.post(f"/user-scenarios/{SID}/extraction/run").status_code in (401, 403)
    monkeypatch.setenv("OPENAI_API_KEY", "")
    assert c.post(f"/user-scenarios/{SID}/extraction/run", headers=HDR).json()["status"] == "no_llm"


# ── The reduce half: counts over every relevant article ─────────────────────
def _ex(source, coverage, observations):
    return json.dumps({"v": 1, "source": source, "truncated": False,
                       "ref": {}, "coverage": {k: True for k in coverage}, "observations": observations})


def _obs(group, covariate, n_cases, pop_risk, verified, sheet="human_susc"):
    return {"sheet": sheet, "group": group, "covariate": covariate, "value": None, "descr": None,
            "n_cases": n_cases, "pop_risk": pop_risk, "quote": "q", "quote_verified": verified}


@pytest.fixture()
def extracted(seeded):
    """9701 and 9702 read from the full text, 9703 from the abstract, 9706 not read at all;
    9704 (below the threshold) and 9705 (excluded) carry extractions that must NOT count."""
    rows = {
        9701: _ex("fulltext", ["sex_gender"], [_obs("sex", "Male", 3, 10, True),
                                               _obs("sex", "female", 2, 20, False)]),
        9702: _ex("fulltext", ["sex_gender", "age"], [_obs("sex", "male ", 5, 50, True),
                                                      _obs("occupation", "farmer", None, None, True, "human_exp")]),
        9703: _ex("abstract", ["ppe"], []),
        9704: _ex("fulltext", ["sex_gender", "age", "ppe"], [_obs("sex", "male", 99, 999, True)]),
        9705: _ex("fulltext", ["sex_gender"], [_obs("sex", "male", 99, 999, True)]),
    }
    with seeded.cursor() as cur:
        for i, j in rows.items():
            cur.execute("UPDATE literature_document SET extraction_json = %s::jsonb WHERE id = %s", (j, i))
    return seeded


def test_the_digest_counts_every_relevant_extracted_article_and_only_those(extracted):
    d = extraction.extraction_digest(SID)
    assert d["complete"] is True
    assert (d["n_relevant"], d["n_extracted"], d["n_unread"]) == (4, 3, 1)
    assert (d["n_fulltext"], d["n_abstract"]) == (2, 1)
    # The below-threshold and the excluded article are out of every count.
    assert d["coverage"]["sex_gender"] == 2 and d["coverage"]["age"] == 1 and d["coverage"]["ppe"] == 1
    assert d["coverage_fulltext"]["sex_gender"] == 2 and d["coverage_fulltext"]["ppe"] == 0
    assert d["coverage"]["vector"] == 0
    by_sheet = {r["sheet"]: r for r in d["by_sheet"]}
    assert by_sheet["human_susc"] == {"sheet": "human_susc", "n_rows": 3, "n_articles": 2, "n_quote_found": 2}
    assert by_sheet["human_exp"]["n_rows"] == 1
    assert {"sheet": "human_susc", "value": "sex_gender", "n": 2} in d["top_groups"]       # "sex" is folded to its codebook key
    # Crude counts: only rows with cases AND population AND a quote found; labels folded.
    assert d["crude_counts"] == [{"sheet": "human_susc", "covariate": "male", "n_studies": 2,
                                  "n_cases": 8.0, "pop_risk": 60.0}]
    assert "Not a pooled estimate" in d["crude_counts_note"]


def test_the_digest_says_why_a_relevant_article_is_not_extracted(extracted, seeded):
    """The tiles read as five numbers that ought to make one sum. They make two, and the
    digest now carries both halves: extracted = full text + abstract, and relevant =
    extracted + nothing to read (a title alone) + waiting its turn."""
    d = extraction.extraction_digest(SID)
    assert d["n_fulltext"] + d["n_abstract"] == d["n_extracted"]
    assert d["n_title_only"] + d["n_waiting"] == d["n_unread"]
    # Everything seeded carries an abstract, so the only unread article is simply waiting.
    assert (d["n_title_only"], d["n_waiting"]) == (0, 1)

    # 9703 is relevant because a reviewer included it, not because of a score: strip its
    # abstract and its extraction and it becomes an article with nothing to read.
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET abstract = '', extraction_json = NULL WHERE id = 9703")
    d2 = extraction.extraction_digest(SID)
    assert d2["n_relevant"] == 4 and d2["n_extracted"] == 2
    assert (d2["n_title_only"], d2["n_waiting"]) == (1, 2 - 1)
    assert d2["n_title_only"] + d2["n_waiting"] == d2["n_unread"]


def test_the_digest_follows_the_threshold_it_is_given(extracted):
    low = extraction.extraction_digest(SID, threshold=0.0)
    assert low["n_relevant"] == 5                       # 9704 (below 0.45) now counts; 9705 never does
    assert low["coverage"]["sex_gender"] == 3


def test_the_prompt_block_states_its_denominator_and_its_source(extracted):
    block = extraction.extraction_to_prompt(extraction.extraction_digest(SID))
    assert block.startswith("EXTRACTION STRUCTUREE: 3 des 4 articles pertinents")
    assert "2 depuis le texte integral, 1 depuis le resume seul" in block
    assert "1 articles pertinents ne sont pas encore extraits" in block
    assert "sexe ou genre 2 (dont 2 en texte integral)" in block
    assert "male [human_susc] 2 etudes, 8 cas sur 60" in block and "pas une estimation poolee" in block
    assert "denominateur (3 articles extraits sur 4)" in block
    assert chr(0x2014) not in block


def test_the_prompt_block_says_nothing_when_there_is_nothing_to_say():
    assert extraction.extraction_to_prompt(None) == ""
    assert extraction.extraction_to_prompt({"complete": True, "n_extracted": 0, "n_relevant": 9}) == ""
    # An aggregation that failed must assert nothing, not a total of zero.
    assert extraction.extraction_to_prompt({"complete": False, "n_extracted": 5, "n_relevant": 9}) == ""
    none_reported = {"complete": True, "n_extracted": 2, "n_relevant": 2, "n_fulltext": 2, "n_abstract": 0,
                     "n_unread": 0, "coverage": {k: 0 for k in extraction.COVERAGE_KEYS},
                     "coverage_fulltext": {k: 0 for k in extraction.COVERAGE_KEYS}}
    assert "aucun des elements suivis" in extraction.extraction_to_prompt(none_reported)


def test_the_coverage_endpoint_serves_the_same_digest(extracted):
    from fastapi.testclient import TestClient
    c = TestClient(main.app)
    body = c.get(f"/user-scenarios/{SID}/extraction/coverage").json()
    assert body["n_extracted"] == 3 and body["coverage"]["sex_gender"] == 2
    assert c.get("/user-scenarios/nope/extraction/coverage").status_code == 404


def test_both_assistant_paths_put_the_extraction_digest_in_their_prompt():
    import inspect

    from api import assistant
    # One prompt for both paths (WP-31): each route calls `prompt_blocks`, which reads the
    # blocks and tells the model to quote the denominator.
    prompt = inspect.getsource(assistant.prompt_blocks)
    assert "_scenario_digest_blocks" in prompt
    shared = inspect.getsource(assistant._scenario_digest_blocks)
    assert "extraction_digest" in shared and "extraction_to_prompt" in shared
    assert "EXTRACTION STRUCTUREE" in assistant._ASSISTANT_SYSTEM, "the model is not told to quote the denominator"
    for fn in (assistant.ask_stream_filtered, assistant.user_scenario_rag_assistant):
        assert "prompt_blocks(" in inspect.getsource(fn), fn.__name__


def test_the_scenario_assistant_really_receives_the_block(extracted, monkeypatch):
    """End to end through the endpoint, LLM stubbed: what the model is sent contains the
    extraction counts and the instruction to quote the denominator."""
    import llm_usage
    from fastapi.testclient import TestClient
    seen: list = []

    class _Fake:
        def __init__(self, *a, **kw):
            def _boom(**_):
                raise RuntimeError("no embeddings here")        # falls back to the lexical branch
            def _chat(**kw):
                seen.append(kw["messages"])
                msg = types.SimpleNamespace(content="ok")
                return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])
            self.embeddings = types.SimpleNamespace(create=_boom)
            self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=_chat))

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", _Fake)
    out = TestClient(main.app).post(f"/user-scenarios/{SID}/rag",
                                    json={"question": "vaccinated veterinary"}).json()
    assert out["answer"] == "ok", out
    system, user = seen[0][0]["content"], seen[0][1]["content"]
    assert "EXTRACTION STRUCTUREE: 3 des 4 articles pertinents" in user
    assert "denominateur" in system and "EXTRACTION STRUCTUREE" in system


def test_the_article_list_has_every_relevant_article_extracted_ones_first(extracted):
    from fastapi.testclient import TestClient
    c = TestClient(main.app)
    body = c.get(f"/user-scenarios/{SID}/extraction/articles").json()
    assert (body["total"], body["extracted"], body["returned"], body["truncated"]) == (4, 3, 4, False)
    ids = [a["id"] for a in body["articles"]]
    assert set(ids) == {9701, 9702, 9703, 9706}                  # the relevant ones, not 9704 or 9705
    assert ids[-1] == 9706 and body["articles"][-1]["has_extraction"] is False
    assert body["articles"][-1]["coverage"] is None and body["articles"][-1]["n_observations"] == 0
    by_id = {a["id"]: a for a in body["articles"]}
    assert by_id[9701]["n_observations"] == 2 and by_id[9701]["n_quote_found"] == 1
    assert by_id[9701]["source"] == "fulltext" and by_id[9703]["source"] == "abstract"
    assert by_id[9702]["coverage"]["age"] is True and by_id[9702]["coverage"]["ppe"] is False
    assert set(by_id[9702]["coverage"]) == set(extraction.COVERAGE_KEYS)


def test_the_list_and_the_status_say_which_articles_were_condensed(extracted):
    from fastapi.testclient import TestClient
    with extracted.cursor() as cur:
        cur.execute("UPDATE literature_document SET extraction_json = extraction_json || "
                    "'{\"condensed\": true}'::jsonb WHERE id = 9701")
    c = TestClient(main.app)
    by_id = {a["id"]: a for a in c.get(f"/user-scenarios/{SID}/extraction/articles").json()["articles"]}
    assert by_id[9701]["condensed"] is True and by_id[9702]["condensed"] is False
    assert extraction.extraction_status(SID)["n_condensed"] == 1


def test_articles_given_up_can_be_tried_again_in_their_scenario_only(extracted):
    """After the cause is fixed: the relevant, unextracted article gets its attempts back;
    the one below the threshold keeps its count."""
    with extracted.cursor() as cur:
        cur.execute("UPDATE literature_document SET extraction_attempts = 3 WHERE id IN (9704, 9706)")
        cur.execute("UPDATE literature_document SET extraction_json = NULL WHERE id = 9704")
    assert extraction.extraction_status(SID)["n_given_up"] == 1
    assert extraction.reset_given_up(SID) == 1
    with extracted.cursor() as cur:
        cur.execute("SELECT id, extraction_attempts FROM literature_document WHERE id IN (9704, 9706) ORDER BY id")
        assert cur.fetchall() == [(9704, 3), (9706, 0)]
    st = extraction.extraction_status(SID)
    assert st["n_given_up"] == 0 and st["n_pending"] >= 1
    assert extraction.reset_given_up(SID) == 0


def test_the_article_list_pages_and_says_whether_more_remain(extracted):
    from fastapi.testclient import TestClient
    c = TestClient(main.app)
    first = c.get(f"/user-scenarios/{SID}/extraction/articles?limit=3").json()
    assert (first["returned"], first["truncated"], first["next_offset"]) == (3, True, 3)
    last = c.get(f"/user-scenarios/{SID}/extraction/articles?limit=3&offset=3").json()
    assert (last["returned"], last["truncated"], last["next_offset"]) == (1, False, None)
    assert c.get(f"/user-scenarios/{SID}/extraction/articles?limit=999999").json()["limit"] == extraction.EXTRACTION_PAGE_MAX
    assert c.get("/user-scenarios/nope/extraction/articles").status_code == 404


def test_a_changed_prompt_changes_its_fingerprint():
    import hashlib
    assert extraction.PROMPT_SHA == hashlib.sha256(extraction._EXTRACTION_SYSTEM.encode()).hexdigest()[:10]
    assert extraction.PROMPT_SHA != hashlib.sha256((extraction._EXTRACTION_SYSTEM + " ").encode()).hexdigest()[:10]


def test_the_digest_says_which_models_made_the_extractions(extracted):
    d = extraction.extraction_digest(SID)
    assert d["by_model"] == [{"model": "unknown", "prompt_sha": "unknown", "n": 3}]


# ── Seeing a quote in the paper ─────────────────────────────────────────────
def test_a_quote_is_located_through_line_breaks_case_and_punctuation():
    text_ = "Methods. Of the 17 exposed persons,\n7 of 7 veterinary-authority staff were NOT vaccinated against seasonal influenza."
    hit = extraction.locate_quote(text_, "7 of 7 veterinary authority staff were not vaccinated")
    assert hit and hit["partial"] is False
    assert text_[hit["start"]:hit["end"]].startswith("7 of 7 veterinary-authority") and text_[hit["start"]:hit["end"]].endswith("vaccinated")
    # Decimals and percentages survive, and the first occurrence is the one returned.
    assert extraction.locate_quote("a 12.5% rate; later a 12.5% rate", "12.5% rate")["start"] == 2


def test_a_quote_that_is_only_partly_there_is_located_as_partial_and_one_that_is_not_there_is_not():
    text_ = "The holding had no biosecurity measures and comprised ca 21 chickens and nine free-roaming cats."
    part = extraction.locate_quote(text_, "The holding had no biosecurity measures, which the inspectors judged very poor indeed")
    assert part and part["partial"] is True and text_[part["start"]:part["end"]].startswith("The holding had no biosecurity measures")
    assert extraction.locate_quote(text_, "completely unrelated words about something else entirely") is None
    assert extraction.locate_quote(text_, "") is None and extraction.locate_quote(text_, None) is None
    assert extraction.locate_quote("", "anything at all here now") is None
    assert extraction.locate_quote(text_, "no biosecurity") is not None and extraction.locate_quote(text_, "no biosecurity")["partial"] is False


def test_the_text_window_endpoint_returns_the_quote_with_its_context(extracted):
    from fastapi.testclient import TestClient
    c = TestClient(main.app)
    r = c.get(f"/user-scenarios/{SID}/articles/9702/text", params={"quote": "7 of 7 were not vaccinated against seasonal influenza", "context": 40}).json()
    assert r["source"] == "fulltext" and r["found"] is True and r["partial"] is False
    assert r["match"].lower().startswith("7 of 7 were not vaccinated") and len(r["before"]) <= 40 and len(r["after"]) <= 40
    assert r["window_start"] <= r["start"] < r["end"] <= r["window_end"] and r["n_chars"] > 600
    # Part of a quote still shows where it probably came from.
    p = c.get(f"/user-scenarios/{SID}/articles/9702/text", params={"quote": "Table 4. Veterinary authority staff, 7, none vaccinated and many other invented words"}).json()
    assert p["found"] is False and p["partial"] is True and p["match"].startswith("Table 4")
    # No quote, or one that is not there: the start of the text, found false.
    n = c.get(f"/user-scenarios/{SID}/articles/9702/text", params={"quote": "nothing like this appears"}).json()
    assert n["found"] is False and n["partial"] is False and n["start"] == 0 and n["match"] == ""
    # An abstract-only article, and the bounds.
    a = c.get(f"/user-scenarios/{SID}/articles/9701/text", params={"quote": "Seventeen exposed persons"}).json()
    assert a["source"] == "abstract" and a["found"] is True
    assert c.get(f"/user-scenarios/{SID}/articles/9702/text", params={"context": 99999}).status_code == 422
    assert c.get(f"/user-scenarios/{SID}/articles/99999/text").status_code == 404
    assert c.get("/user-scenarios/nope/articles/9702/text").status_code == 404


def test_the_place_crossing_reads_the_location_the_extraction_found(extracted, seeded):
    """Le pays d'une étude n'est PAS la colonne `country` : il est RÉSOLU depuis le texte
    de lieu relevé par l'extraction, comme le fait l'onglet Géographie.

    Première version de ce croisement : un `WHERE UPPER(d.country) = ANY(:eu)` en SQL.
    Or `literature_document.country` est vide sur tout le corpus réel, donc le bloc
    annonçait zéro article européen partout, ce qui est pire qu'une absence de réponse.
    Ici les deux articles pertinents lus en entier portent un lieu européen en TEXTE et
    aucun `country` : ils doivent être comptés comme européens."""
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET country = NULL, extraction_json = "
                    "jsonb_set(extraction_json, '{ref}', %s::jsonb) WHERE id = 9701",
                    (json.dumps({"location": "Lombardy, Italy"}),))
        cur.execute("UPDATE literature_document SET country = NULL, extraction_json = "
                    "jsonb_set(extraction_json, '{ref}', %s::jsonb) WHERE id = 9702",
                    (json.dumps({"location": "Brittany, France"}),))
        cur.execute("UPDATE literature_document SET country = NULL, extraction_json = "
                    "jsonb_set(extraction_json, '{ref}', %s::jsonb) WHERE id = 9703",
                    (json.dumps({"location": "Guangdong, China"}),))
    d = extraction.extraction_digest(SID)
    place = d["by_place"]
    assert place["n_europe"] == 2, "deux lieux européens en texte, aucun `country` renseigné"
    assert place["n_elsewhere"] == 1
    assert place["n_no_country"] == 0
    # Et le croisement lui-même : ces deux articles européens rapportent le sexe.
    assert place["coverage_europe"]["sex_gender"] == 2
    assert place["coverage_europe"]["ppe"] == 0, "l'article hors Europe ne compte pas ici"
    # Le total corpus reste ce qu'il était : les deux comptes ne se confondent pas.
    assert d["coverage"]["sex_gender"] == 2


def test_an_article_placed_in_europe_without_a_country_counts_as_european(extracted, seeded):
    """« Europe », « Germany and the Netherlands » : européen, sans pays à donner.

    C'est le libellé le plus fréquent des corpus HPAI après les pays eux-mêmes. Compté
    dans « sans pays », il faisait du compte européen un plancher muet : une trentaine
    d'articles par revue manquaient, et le croisement envoyé au partenaire avec."""
    with seeded.cursor() as cur:
        for doc_id, place in ((9701, "Europe"), (9702, "Germany and the Netherlands"), (9703, "Japan and USA")):
            cur.execute("UPDATE literature_document SET country = NULL, extraction_json = "
                        "jsonb_set(extraction_json, '{ref}', %s::jsonb) WHERE id = %s",
                        (json.dumps({"location": place}), doc_id))
    place = extraction.extraction_digest(SID)["by_place"]
    assert place["n_europe"] == 2, "« Europe » et deux pays européens sont européens"
    assert place["n_europe_without_country"] == 2, "aucun des deux ne nomme un pays unique"
    assert place["n_elsewhere"] == 1, "« Japan and USA » ne nomme aucun pays européen"
    assert place["n_no_country"] == 0
    # Et le croisement suit : les deux articles européens rapportent le sexe.
    assert place["coverage_europe"]["sex_gender"] == 2


def test_a_study_whose_place_is_not_stated_is_counted_apart(extracted, seeded):
    """« Not reported » n'est pas un pays, et ne doit pas tomber dans « ailleurs »."""
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET country = NULL, extraction_json = "
                    "jsonb_set(extraction_json, '{ref}', %s::jsonb) WHERE id IN (9701, 9702, 9703)",
                    (json.dumps({"location": "Not reported"}),))
    place = extraction.extraction_digest(SID)["by_place"]
    assert (place["n_europe"], place["n_elsewhere"]) == (0, 0)
    assert place["n_no_country"] == 3
