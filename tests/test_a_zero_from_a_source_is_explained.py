"""A source that returns nothing either found nothing, or says why it did not answer.

Production showed three kinds of zero that were not the literature's (5 November 2026):

- Europe PMC and its preprint facet at 0 on the long pasted strategies (MPOX, Ebola). Its
  engine gives up on a query it cannot finish in about ten seconds and answers 503 "Search
  service is temporarily unavailable", in a URL as in a body; and the body never reached
  it anyway, because `/search` takes GET only (a POST there answers 405, the call fell back
  to the URL). Wildcards inside phrases make it worse and are ignored by Europe PMC
  ("household contact*" finds exactly "household contact"). A long strategy now goes in
  parts whose union is the strategy, a part it cannot finish is halved, the body goes to
  `/searchPOST`, and what still fails is said, never counted as 0.
- PubMed at 0 on a natural-language question (Geneva). eutils answers HTTP 200 with
  `{"esearchresult": {"ERROR": "Search Backend failed ..."}}` and no count when its engine
  is down (seen live): read with a default of 0, PubMed passed for a source that found
  nothing. And one double quote the model left open in its PubMed variant makes PubMed
  answer 0 to the WHOLE query, the OR with the general strategy included ("Unmatched double
  quote ignored. No items found."; 7,835 for the general strategy alone).
- The count beside a source that received a reduced form, or another strategy, read as the
  strategy's own (the card now says it on the chip).

No network here: every answer is faked at the HTTP layer, as the other source tests do.
"""
import json
import time

import pytest

pytest.importorskip("fastapi")

import requests

from api import pipeline as P
from api import search as S
from api import sources as SRC

SID = "usr-zero-explained"

#: A strategy shaped like the partners' (ISS) pasted strategies: MeSH with and without
#: explosion, major topics, title/abstract tags, publication types, truncations inside and
#: outside phrases, nested groups and two exclusions.
ISS = (
    '("Mpox (Monkeypox)"[Mesh] OR "Monkeypox virus"[mh:noexp] OR mpox[tiab] OR monkeypox[tiab] '
    'OR "monkey pox"[tiab] OR MPXV[tiab] OR "Orthopoxvirus"[Majr] OR "clade Ib"[tiab] OR "clade IIb"[tiab]) '
    'AND ("Disease Transmission, Infectious"[Mesh] OR transmiss*[tiab] OR "household contact*"[tiab] '
    'OR "close contact*"[tiab] OR "secondary attack rate*"[tiab] OR "serial interval*"[tiab] '
    'OR "incubation period*"[tiab] OR "reproduction number*"[tiab] OR "viral shedding"[tiab] '
    'OR epidemiolog*[tiab] OR outbreak*[tiab] OR "contact tracing"[tiab] OR surveillance[tiab]) '
    'AND ("Vaccination"[Mesh] OR vaccin*[tiab] OR "Smallpox Vaccine"[Mesh] OR "MVA-BN"[tiab] OR Jynneos[tiab] '
    'OR "post-exposure prophylaxis"[tiab] OR "ring vaccination"[tiab] OR tecovirimat[tiab] OR immuni*[tiab] '
    'OR quarantin*[tiab] OR "Patient Isolation"[Mesh]) '
    'AND ("Humans"[Mesh] OR "men who have sex with men"[tiab] OR "health care worker*"[tiab] '
    'OR pregnan*[tiab] OR "HIV Infections"[Mesh] OR "Democratic Republic of the Congo"[Mesh] OR Africa*[tiab] '
    'OR Nigeria[tiab] OR Europe*[tiab] OR "United States"[tiab]) '
    'AND (' + " OR ".join(f'"{t}"[tiab]' for t in (
        "incidence", "prevalence", "attack rate*", "case fatality", "mortality", "hospitali*",
        "severity", "complication*", "seroprevalence", "neutralizing antibod*", "immunogenicity",
        "vaccine effectiveness", "vaccine efficacy", "adverse event*", "vaccine uptake",
        "vaccine hesitancy", "vaccine acceptance", "vaccination coverage", "stigma",
        "sexual network*", "partner notification", "diagnostic testing", "PCR", "genomic surveillance",
        "phylogenetic analys*", "whole genome sequencing", "APOBEC3", "lineage*", "mathematical model*",
        "transmission model*", "forecast*", "cost-effectiveness", "health care utilization",
        "contact investigation", "infection prevention and control", "personal protective equipment",
        "risk communication", "community engagement", "public health response", "travel restriction*",
        "case definition", "clinical presentation", "skin lesion*", "viral load", "cycle threshold",
        "time to recovery", "duration of isolation")) + ') '
    'NOT ("Animals"[Mesh] NOT "Humans"[Mesh]) '
    'NOT ("Editorial"[Publication Type] OR "Letter"[Publication Type] OR "Comment"[pt])'
)


def _terms(query: str) -> set[str]:
    """The leaf terms of a query, read through the parser every renderer shares."""
    out: set[str] = set()

    def walk(node):
        if not isinstance(node, tuple):
            return
        if node[0] == "term":
            out.add(str(node[1]).rstrip("*"))
        elif node[0] == "not":
            walk(node[1])
        else:
            for child in node[1]:
                walk(child)
    walk(S._parse_boolean_ast(S._tokenize_boolean(query)))
    return out


def _well_formed(query: str) -> None:
    assert "[" not in query and "]" not in query, f"a PubMed field tag reaches Europe PMC: {query[:120]}"
    assert query.count('"') % 2 == 0, f"unbalanced quote: {query[:120]}"
    assert S.pubmed_variant_problem(query) == "", query[:120]
    for phrase in query.split('"')[1::2]:
        assert "*" not in phrase, f"a wildcard inside a phrase, which Europe PMC ignores: {phrase}"


# ── Europe PMC: what it receives ─────────────────────────────────────────────

def test_the_whole_query_keeps_no_tag_and_no_wildcard_inside_a_phrase():
    q = SRC.epmc_query(ISS)
    _well_formed(q)
    assert '"household contact"' in q and "transmiss*" in q, "a word keeps its truncation"


def test_a_long_strategy_reaches_europe_pmc_in_parts_it_can_finish():
    whole = SRC.epmc_query(ISS)
    assert len(whole) > S.EPMC_MAX_QUERY_CHARS, "the fixture is as long as a partner strategy"
    parts = S.europepmc_source_parts(ISS)
    assert 1 < len(parts) <= S.EPMC_SPLIT_MAX_PARTS
    for part in parts:
        assert len(part) <= S.EPMC_MAX_QUERY_CHARS
        _well_formed(part)
        # The exclusions travel with every part: the union is the strategy, not more.
        assert "NOT" in part and "editorial" not in part.lower(), part
    # And nothing is dropped: every term of the strategy is in some part.
    assert set().union(*(_terms(p) for p in parts)) == _terms(whole)


def test_the_plan_shows_the_parts_and_the_panel_previews_one_query_it_can_finish():
    row = {r["source"]: r for r in S.source_query_plan(ISS, pubmed=ISS)}["europepmc"]
    assert row["how"] == "parts" and row["sent"] == [S.epmc_wrap(p) for p in S.europepmc_source_parts(ISS)]
    assert row["limit_value"] == S.EPMC_MAX_QUERY_CHARS
    live = S.live_source_queries(ISS, ISS, {"exclude_preprints": True})["EuropePMC"]
    assert live["how"] == "parts" and "parts" in live["note"]
    assert live["query"].endswith("NOT SRC:PPR")
    assert len(live["query"]) <= S.EPMC_MAX_QUERY_CHARS + len("(TITLE_ABS:()) NOT SRC:PPR")


def test_a_short_strategy_is_sent_whole_as_before():
    short = '("avian influenza"[tiab] OR h5n1[tiab]) AND "poultry worker*"[tiab]'
    assert S.europepmc_source_parts(short) == []
    assert SRC.epmc_query(short) == '("avian influenza" OR h5n1 ) AND "poultry worker"'


def test_a_long_query_goes_to_the_endpoint_that_takes_a_body(monkeypatch):
    """`/search` answers 405 to a POST: the body goes to `/searchPOST`."""
    calls = []

    class _Req:
        def post(self, url, data=None, timeout=None, headers=None):
            calls.append(url)
            return type("R", (), {"status_code": 200})()

        def get(self, url, params=None, timeout=None, headers=None):
            calls.append(url)
            return type("R", (), {"status_code": 200})()
    SRC.epmc_send(_Req(), {"query": " OR ".join(f'"term {i}"' for i in range(300))})
    assert calls == [SRC.EPMC_SEARCH_URL + "POST"]


# ── Europe PMC: what the search does with a refusal ──────────────────────────

class _Answer:
    def __init__(self, payload, status=200):
        self._payload, self.status_code, self.headers = payload, status, {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Server Error", response=self)


def _epmc_page(query: str, n: int = 3) -> dict:
    slug = "".join(c for c in query if c.isalnum())[:40]
    return {"hitCount": n, "nextCursorMark": "*", "resultList": {"result": [
        {"pmid": f"{slug}{i}", "id": f"PPR{slug}{i}", "source": "PPR",
         "title": f"Mpox transmission and vaccination, record {slug} {i}",
         "abstractText": "An abstract long enough to be kept by the populate.", "pubYear": "2023"}
        for i in range(n)]}}


@pytest.fixture()
def europepmc(monkeypatch):
    """A fake Europe PMC that cannot finish a query naming both `heavy1` and `heavy2` (503),
    or any query at all once `down` is set. Records every query it is sent."""
    sent: list[str] = []
    state = {"down": False, "unfinished": ("heavy1", "heavy2")}

    def _answer(params):
        q = str(params.get("query"))
        sent.append(q)
        if state["down"] or all(w in q for w in state["unfinished"]):
            return _Answer({"errCode": 503, "errMsg": "Search service is temporarily unavailable."}, 503)
        return _Answer(_epmc_page(q))

    monkeypatch.setattr(requests, "get", lambda url, params=None, **_k: _answer(params or {}))
    monkeypatch.setattr(requests, "post", lambda url, data=None, **_k: _answer(data or {}))
    ids = iter(range(1, 100_000))
    monkeypatch.setattr(P, "_ingest_doc_direct", lambda **_kw: (next(ids), True))
    monkeypatch.setattr(P, "FETCH_RETRY_BACKOFF_S", (0.0, 0.0, 0.0))
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    return sent, state


def _run(**queries) -> P.FederationRun:
    run = P.FederationRun(SID, max_results=5000, cap_strategy=5000, cap_ranked=5000,
                          pipeline_callback=lambda *_a: None, queries=P.SourceQueries(**queries))
    run.deadline = time.time() + 60
    return run


def test_a_part_europe_pmc_cannot_finish_is_halved_and_read(europepmc):
    sent, _state = europepmc
    parts = ["(light1 OR light2) AND mpox", "(heavy1 OR heavy2) AND mpox"]
    run = _run(epmc_parts=parts, epmc_base="unused")
    source, _new = run.run_fetcher(P._fetch_europepmc)
    assert source == "europepmc"
    assert not run.fetcher_errors, run.fetcher_errors
    # The refused part, then its two halves, each read: three records per answered query.
    assert run.ident_records == {"europepmc": 9}
    halves = run.split_queries["europepmc"]
    assert len(halves) == 3 and S.epmc_wrap(parts[0]) in halves and S.epmc_wrap(parts[1]) not in halves
    assert any("heavy1" in h and "heavy2" not in h for h in halves)
    assert any("heavy2" in h and "heavy1" not in h for h in halves)


def test_a_query_that_still_fails_is_a_failure_with_its_reason_never_a_zero(europepmc, monkeypatch):
    sent, state = europepmc
    monkeypatch.setattr(P, "EPMC_BISECT_DEPTH", 0)          # no halving left
    run = _run(epmc_parts=["(light1 OR light2) AND mpox", "(heavy1 OR heavy2) AND mpox"],
               epmc_base="unused")
    run.run_fetcher(P._fetch_europepmc)
    reason = run.fetcher_errors.get("_fetch_europepmc") or ""
    assert "503" in reason and "Europe PMC" in reason, run.fetcher_errors
    # What the other part found is kept, and counted: a partial answer, said as such.
    assert run.ident_records == {"europepmc": 3}


def test_a_whole_query_that_fails_is_halved_too(europepmc):
    _sent, _state = europepmc
    run = _run(epmc_parts=[], epmc_base="(heavy1 OR heavy2) AND mpox")
    run.run_fetcher(P._fetch_preprints)
    assert not run.fetcher_errors, run.fetcher_errors
    assert run.ident_records == {"preprint": 6}
    assert all(q.endswith("AND (SRC:PPR)") for q in _sent), "the facet keeps its restriction"


def test_an_outage_stops_the_source_quickly_and_says_so(europepmc):
    sent, state = europepmc
    state["down"] = True
    parts = [f"(t{i}a OR t{i}b) AND mpox" for i in range(8)]
    run = _run(epmc_parts=parts, epmc_base="unused")
    run.run_fetcher(P._fetch_europepmc)
    assert "503" in (run.fetcher_errors.get("_fetch_europepmc") or "")
    assert run.ident_records == {}
    # A few queries in a row, each with its retries, then the source stops: it does not
    # halve its way through eight parts of an outage for the whole budget.
    assert len(sent) <= P.EPMC_FAILURES_IN_A_ROW * P.FETCH_RETRY_ATTEMPTS


def test_a_resumed_whole_query_accepts_the_cursor_saved_before_the_parts(europepmc, monkeypatch):
    """A position saved before this change is the cursor alone, of the whole query."""
    run = _run(epmc_parts=[], epmc_base="(light1 OR light2) AND mpox")
    run.resume_state["_fetch_europepmc"] = {"position": "AoIIcursor=", "fetched": 2000, "rounds": 1}
    seen = []
    orig = P.fetch_europepmc

    def _spy(query, cursor="*", size=25, **kw):
        seen.append(cursor)
        return orig(query, cursor, size, **kw)
    monkeypatch.setattr(P, "fetch_europepmc", _spy)
    run.run_fetcher(P._fetch_europepmc)
    assert seen == ["AoIIcursor="]


# ── PubMed: an error said in a 200, and a model's variant that breaks the query ──

class _EsearchWire:
    """A fake eutils: `answers[term]` is the esearchresult of a term, else `default`."""

    def __init__(self, default=None):
        self.answers: dict[str, dict] = {}
        self.default = default or {"count": "0", "idlist": []}
        self.terms: list[tuple[str, int]] = []

    def __call__(self, url, params, timeout=30, use_key=True):
        self.terms.append((params["term"], int(params["retmax"])))
        return _Answer({"esearchresult": self.answers.get(params["term"], self.default)})


def test_an_esearch_that_did_not_search_raises_instead_of_counting_zero():
    wire = _EsearchWire({"ERROR": "Search Backend failed: Cannot connect to SOLR"})
    with pytest.raises(requests.HTTPError, match="did not search"):
        SRC.pubmed_esearch("mpox", 0, 0, ncbi_get=wire)


def test_pubmed_down_is_a_failed_source_with_its_reason(monkeypatch):
    wire = _EsearchWire({"ERROR": "Search Backend failed: Cannot connect to SOLR"})
    monkeypatch.setattr(P, "_ncbi_get", wire)
    monkeypatch.setattr(P, "FETCH_RETRY_BACKOFF_S", (0.0, 0.0, 0.0))
    run = _run(pubmed_q="mpox", pubmed_base="mpox", pubmed_years=(None, None))
    run.run_fetcher(P._fetch_pubmed)
    assert "Cannot connect to SOLR" in (run.fetcher_errors.get("_fetch_pubmed") or ""), run.fetcher_errors
    assert "pubmed" not in run.source_totals, "no count was announced, none is invented"
    assert len(wire.terms) == P.FETCH_RETRY_ATTEMPTS, "asked again before failing the source"


BROKEN = '(("Respiratory Tract Infections"[MeSH Terms] OR "influenza[tiab]) AND geneva[tiab]) OR ((influenza) AND geneva)'
GENERAL = "(influenza OR rsv) AND geneva"


def _fallback_run(found_by_union: str, found_by_general: str) -> tuple[P.FederationRun, _EsearchWire]:
    wire = _EsearchWire()
    wire.answers[BROKEN] = {"count": found_by_union, "idlist": [],
                            "warninglist": {"outputmessages": ["Unmatched double quote ignored.",
                                                               "No items found."]}}
    wire.answers[GENERAL] = {"count": found_by_general, "idlist": []}
    run = _run(pubmed_q=BROKEN, pubmed_base=BROKEN, pubmed_years=(None, None),
               pubmed_fallback={"base": GENERAL, "term": GENERAL, "problem": "unbalanced double quote"})
    return run, wire


def test_a_model_variant_that_breaks_the_query_gives_way_to_the_general_strategy(monkeypatch):
    run, wire = _fallback_run("0", "7835")
    monkeypatch.setattr(P, "_ncbi_get", wire)
    run.run_fetcher(P._fetch_pubmed)
    assert not run.fetcher_errors
    fb = run.query_fallbacks["pubmed"]
    assert fb["why"] == "no_results" and fb["first_found"] == 0 and fb["found"] == 7835
    assert fb["sent"] == GENERAL and fb["first"] == BROKEN
    assert "unbalanced double quote" in fb["detail"] and "Unmatched double quote" in fb["detail"]
    assert "No items found" not in fb["detail"]
    assert run.source_totals["pubmed"] == 7835, "the total is the strategy actually read"
    # The general strategy's count, then its page: the variant's answer is not read further.
    assert [t for t, _n in wire.terms] == [BROKEN, GENERAL, GENERAL]


def test_a_variant_that_finds_much_less_than_the_general_strategy_gives_way_too(monkeypatch):
    run, wire = _fallback_run("134", "9000")
    monkeypatch.setattr(P, "_ncbi_get", wire)
    run.run_fetcher(P._fetch_pubmed)
    assert run.query_fallbacks["pubmed"]["why"] == "narrower_than_general"
    assert run.source_totals["pubmed"] == 9000


def test_a_sound_variant_is_kept(monkeypatch):
    """The union can only add to the general strategy: when it does, it is what PubMed reads."""
    run, wire = _fallback_run("9100", "9000")
    monkeypatch.setattr(P, "_ncbi_get", wire)
    run.run_fetcher(P._fetch_pubmed)
    assert not run.query_fallbacks and run.source_totals["pubmed"] == 9100
    assert [t for t, _n in wire.terms] == [BROKEN, GENERAL], "one count, nothing more"


def test_a_reviewer_strategy_is_never_replaced(monkeypatch):
    wire = _EsearchWire()
    monkeypatch.setattr(P, "_ncbi_get", wire)
    run = _run(pubmed_q=BROKEN, pubmed_base=BROKEN, pubmed_years=(None, None), pubmed_fallback=None)
    run.run_fetcher(P._fetch_pubmed)
    assert not run.query_fallbacks and [t for t, _n in wire.terms] == [BROKEN]


def test_only_a_variant_the_model_wrote_may_give_way():
    natural = {"input_kind": "natural", "general": GENERAL, "pubmed": BROKEN}
    pasted = {"input_kind": "boolean", "general": ISS, "pubmed": ISS}
    older = {"general": GENERAL, "pubmed": BROKEN}            # stored before input_kind
    assert P._pubmed_written_by_model(natural) and P._pubmed_written_by_model(older)
    assert not P._pubmed_written_by_model(pasted)
    assert not P._pubmed_written_by_model({"general": ISS, "pubmed": ISS})
    assert not P._pubmed_written_by_model(None)


def test_what_makes_a_pubmed_query_unreadable_is_named():
    assert S.pubmed_variant_problem('"a" OR "b"') == ""
    assert S.pubmed_variant_problem('("Mpox (Monkeypox)"[Mesh] OR x)') == "", "a parenthesis in a phrase"
    assert S.pubmed_variant_problem('"influenza[tiab] OR flu') == "unbalanced double quote"
    assert S.pubmed_variant_problem("((flu OR rsv) AND geneva") == "unbalanced parentheses"
    assert S.pubmed_variant_problem("flu) AND (geneva") == "unbalanced parentheses"
    assert S.pubmed_variant_problem("“influenza” AND geneva") == "typographic quotes"


def test_the_fallback_is_the_general_strategy_rendered_well_formed():
    fb = S.pubmed_fallback_query('("respiratory infection*" OR influenza OR "RSV) AND (Geneva OR Swiss)')
    assert fb and S.pubmed_variant_problem(fb) == ""
    assert fb.count("[tiab]") == 5 == fb.count("["), "every term on titles and abstracts, no other tag"
    assert S.pubmed_fallback_query("burden of influenza in geneva") == "", "not a boolean"
    assert "transmiss*" in S.pubmed_fallback_query("(transmiss*[tiab] OR spread) AND mpox[tiab]")


def test_the_plan_warns_of_a_variant_pubmed_cannot_read():
    row = {r["source"]: r for r in S.source_query_plan(GENERAL, pubmed=BROKEN)}["pubmed"]
    assert "unbalanced double quote" in (row.get("note") or "")
    sound = {r["source"]: r for r in S.source_query_plan(GENERAL, pubmed='"influenza"[tiab] AND geneva[tiab]')}
    assert not sound["pubmed"].get("note")


def test_the_card_carries_the_fallback_under_the_source_name():
    figures = S._prisma_identification_figures(
        {"pubmed": 7835}, 7835, 0, 7835, source_outcomes={"_fetch_pubmed": "ok"},
        query_fallbacks={"_fetch_pubmed": {"why": "no_results", "detail": "unbalanced double quote",
                                           "first": BROKEN, "first_found": 0, "sent": GENERAL,
                                           "found": 7835}})
    assert figures["query_fallbacks"] == {"pubmed": {
        "why": "no_results", "detail": "unbalanced double quote", "first": BROKEN, "first_found": 0,
        "sent": GENERAL, "found": 7835}}
    assert S._prisma_identification_figures({}, 0, 0, 0)["query_fallbacks"] == {}


def test_pubmed_says_what_it_did_not_understand():
    said = SRC.pubmed_zero_reason({"count": "0", "warninglist": {
        "phrasesignored": [], "quotedphrasesnotfound": ['"zzqx phrase"[tiab]'],
        "outputmessages": ["Unmatched double quote ignored.", "No items found."]}})
    assert "zzqx phrase" in said and "Unmatched double quote ignored." in said
    assert "No items found" not in said
    assert SRC.pubmed_zero_reason({"count": "12"}) == ""


def test_the_resume_position_of_a_split_europe_pmc_names_its_part(europepmc):
    _sent, _state = europepmc
    parts = ["(light1 OR light2) AND mpox", "(light3 OR light4) AND mpox"]
    run = _run(epmc_parts=parts, epmc_base="unused")
    run.resume_state["_fetch_europepmc"] = {
        "position": json.dumps({"q": parts[1], "pos": "AoIIx=", "fetched_part": 100}),
        "fetched": 600, "rounds": 1}
    run.run_fetcher(P._fetch_europepmc)
    # Part one was read in an earlier round: only part two is asked, from its cursor.
    assert [q for q in _sent] == [S.epmc_wrap(parts[1])]


def test_brackets_inside_a_phrase_are_part_of_the_name_not_a_field_tag():
    """"benzo[a]pyrene" became "benzo pyrene": 20 records on PubMed against 15,454, and a
    phrase the local match could not find in a text that writes benzo[a]pyrene."""
    q = '("benzo[a]pyrene"[tiab] OR BaP[tiab]) AND exposure[tiab] NOT "news"[pt]'
    stripped = S._strip_field_tags(q)
    assert '"benzo[a]pyrene"' in stripped and "[tiab]" not in stripped and "news" not in stripped
    assert ("TERM", "benzo a pyrene") in S._tokenize_boolean(q), "the separators' rule, both sides"
    assert '"benzo a pyrene"' in S.pubmed_fallback_query(q)
    assert '"benzo[a]pyrene"' in SRC.epmc_query(q)
    # A tag after a phrase still goes, and a phrase of tags only still yields nothing.
    assert S._strip_field_tags('"Influenza in Birds"[mh]').strip() == '"Influenza in Birds"'
    assert SRC.epmc_query("[mh]") == ""
