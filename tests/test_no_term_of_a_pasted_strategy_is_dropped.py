"""No term of a pasted strategy is dropped, and the whole search is what is asked.

The ISS team's MPOX review, pasted in one box, carried four closing parentheses too many
before its MPOX block and Embase's single-quoted phrases ('Monkey Pox*'[tiab]). The reader
stopped at the first orphan ")" and everything from the MPOX block on was ignored, in the
local match and in what every database received; a single-quoted phrase was read as two
words anywhere in the text, and an orphan quote (Monkeypox') could pair with the next one.

Pinned here, on a shortened copy of the real string:
  1. the MPOX terms survive tokenizing, parsing and the rendering of every source;
  2. an orphan ")" closes a group opened at the head of the query, so the MPOX block still
     constrains everything before it, and the proposed fix reads as the search reads;
  3. single-quoted phrases are phrases, apostrophes inside words stay letters, and the
     check on the search screen says so in both languages;
  4. a well-formed query is sent character for character, as before;
  5. a multi-facet scenario's scoring question is asked of all its facets, and a
     reviewer's own question is never overwritten.
"""
import pytest

pytest.importorskip("fastapi")

from api import relevance as R
from api import search as S
from conftest import app_client as _client, patch_app, WRITE_HEADERS

#: The real string, shortened: its parentheses (eight opened, four closed too many over
#: the whole), its single-quoted phrases, its orphan quote and its publication-type NOT.
MPOX = (
    "((((((((\"risk perception\" [tiab] OR 'Sex Behavior' [tiab] OR 'Sexual Partner*'[tiab])))))) "
    "AND (((\"knowledge, attitudes, practice\"[tiab]))) OR ((\"contact tracing\"[tiab]))) "
    "OR ((\"sexual network*\"[tiab])))) "
    "OR (((\"Disease Transmission, Infectious\"[MH])) AND (\"Transmission of Infectious Disease\" [TIAB] "
    "OR Disease Superspreading* [TIAB]))))) "
    "AND ((Mpox, Monkeypox' [mh] OR 'Monkey Pox*'[tiab] OR 'Monkeypox*'[tiab] OR 'Mpox' [tiab] "
    "OR 'Monkeypox virus' [mh] OR 'MPXV Virus*' [tiab]) "
    "NOT (\"news\"[Publication Type] OR \"letter\"[Publication Type]))"
)
MPOX_TERMS = {"monkey pox*", "monkeypox*", "mpox", "monkeypox virus", "mpxv virus*"}


def _terms(node) -> set:
    if node[0] == "term":
        return {str(node[1])}
    if node[0] == "not":
        return _terms(node[1])
    return set().union(*(_terms(c) for c in node[1]))


def _balanced(s: str) -> bool:
    return S._parentheses_balanced(s.replace('"(', '"').replace(')"', '"'))


# ── 1. The reader keeps every term ───────────────────────────────────────────

def test_the_mpox_terms_survive_the_tokenizer():
    terms = {v for kind, v in S._tokenize_boolean(MPOX) if kind == "TERM"}
    assert MPOX_TERMS <= terms, MPOX_TERMS - terms
    # A single-quoted phrase is one term, and no quote is left glued to a word.
    assert "sex behavior" in terms and "sexual partner*" in terms
    assert not any("'" in t for t in terms)


def test_the_mpox_block_constrains_the_whole_query():
    """The orphan ")" closes a group opened at the head of the query: the MPOX block is
    the second conjunct of the root, as the team meant, and not of its last OR branch,
    which is what skipping the orphans alone would read."""
    ast = S._parse_boolean_ast(S._tokenize_boolean(MPOX))
    assert ast[0] == "and" and len(ast[1]) == 2
    head, mpox = ast[1]
    assert MPOX_TERMS <= _terms(mpox) and not (MPOX_TERMS & _terms(head))
    assert {"risk perception", "contact tracing", "transmission of infectious disease"} <= _terms(head)


@pytest.mark.parametrize("query,expected", [
    ("(a OR b)) AND c", ("and", [("or", [("term", "a"), ("term", "b")]), ("term", "c")])),
    ("a OR b) AND c", ("and", [("or", [("term", "a"), ("term", "b")]), ("term", "c")])),
    ("((a OR b) AND (c", ("and", [("or", [("term", "a"), ("term", "b")]), ("term", "c")])),
    ("a) b) OR c", ("or", [("and", [("term", "a"), ("term", "b")]), ("term", "c")])),
])
def test_an_unbalanced_query_loses_no_term(query, expected):
    assert S._parse_boolean_ast(S._tokenize_boolean(query)) == expected


# ── 2. What each source receives ─────────────────────────────────────────────

def test_pubmed_receives_the_reading_with_its_tags():
    sent = S.pubmed_source_query(MPOX, MPOX)
    low = sent.lower()
    assert "mpox" in low and '"Monkey Pox*"[tiab]' in sent and '"Monkeypox virus" [mh]' in sent
    assert "'" not in sent and _balanced(sent)
    # Read back, it is the search's reading of the typed string.
    assert S._parse_boolean_ast(S._tokenize_boolean(S._boolean_as_read(MPOX))) == \
        S._parse_boolean_ast(S._tokenize_boolean(MPOX))


def test_europe_pmc_receives_the_reading_without_tags():
    sent = S.europepmc_source_query(MPOX)
    # The single-quoted phrase arrives as a phrase; Europe PMC ignores a star inside a phrase
    # (measured 5 November 2026), so it leaves without it, and a lone quoted word keeps its
    # truncation unquoted (tests/test_a_zero_from_a_source_is_explained.py).
    assert '"monkey pox"' in sent.lower() and "monkeypox*" in sent.lower()
    assert "[" not in sent and "'" not in sent and _balanced(sent)


def test_every_planned_query_carries_the_mpox_block():
    """The plan is written by the functions the populate sends with: every database, whole,
    split, reduced or keywords, receives MPOX terms."""
    for row in S.source_query_plan(MPOX, pubmed=MPOX):
        assert row["sent"], row
        for sent in row["sent"]:
            assert "mpox" in sent.lower() or "monkey" in sent.lower(), (row["source"], sent)
    clean = S._clean_boolean(S._portable_boolean(MPOX))
    assert "mpox" in clean and "news" not in clean       # a publication type is not a word
    ast = S._parse_boolean_ast(S._tokenize_boolean(S._portable_boolean(MPOX)))
    assert "mpox" in (S._boolean_to_s2(S._positive_boolean(ast)) or "")
    assert "mpox" in (S._boolean_to_arxiv(S._positive_boolean(ast)) or "")


@pytest.mark.parametrize("query", [
    '("avian influenza"[tiab] OR h5n1[tiab]) AND ("poultry worker*"[tiab] OR farmer*[tiab])',
    "Men's health AND women's health",
    "influenza A(H5N1) AND poultry",
])
def test_a_well_formed_query_is_sent_character_for_character(query):
    assert S._boolean_as_read(query) == query
    # A pasted strategy is the reviewer's: PubMed receives it as written, never widened.
    assert S.pubmed_source_query(query, query) == query
    assert S.pubmed_source_query(query, query, widen=False) == query


def test_a_malformed_string_is_asked_again_and_a_well_formed_one_keeps_its_cache():
    """The source cache is keyed on the boolean as read: the answers to the old, truncated
    reading of a malformed string are not replayed, and a well-formed one keeps its key."""
    import inspect

    from api import pipeline as P
    assert "boolean=_boolean_as_read(_boolean)" in inspect.getsource(P._run_user_scenario_populate)
    ok = '("avian influenza"[tiab] OR h5n1[tiab]) AND poultry[tiab]'

    def key(q, b):
        return P._source_query_hash(q, {}, 10, "exhaustive", boolean=b)
    assert key(ok, S._boolean_as_read(ok)) == key(ok, ok)
    assert key(MPOX, S._boolean_as_read(MPOX)) != key(MPOX, MPOX)


# ── 3. Single quotes, and what the search screen says ────────────────────────

@pytest.mark.parametrize("raw,read,phrases,orphans", [
    ("'Monkey Pox*'[tiab]", '"Monkey Pox*"[tiab]', 1, 0),
    ("('Sex Behavior' [tiab] OR 'Sexual Partner*'[tiab])",
     '("Sex Behavior" [tiab] OR "Sexual Partner*"[tiab])', 2, 0),
    ("Mpox, Monkeypox' [mh]", "Mpox, Monkeypox [mh]", 0, 1),
    ("Men's health OR Women's health", "Men's health OR Women's health", 0, 0),
    ("'Women's Health'[tiab]", '"Women\'s Health"[tiab]', 1, 0),
    ("parents' perception", "parents perception", 0, 1),
    ("'influenza A(H5N1)' AND poultry", '"influenza A(H5N1)" AND poultry', 1, 0),
    # A quote forgotten across an operator is not a phrase: both quotes are orphans.
    ("'Sex Behavior OR Sexual Partner*'", "Sex Behavior OR Sexual Partner*", 0, 2),
    # A double-quoted phrase is left alone.
    ('"the \'new\' normal" AND x', '"the \'new\' normal" AND x', 0, 0),
])
def test_single_quotes_are_read_as_phrases(raw, read, phrases, orphans):
    assert S._read_single_quotes(raw) == (read, phrases, orphans)


def test_the_check_names_every_problem_of_the_mpox_string_in_both_languages():
    check = S._boolean_syntax_check(MPOX)
    kinds = {i["kind"]: i["count"] for i in check["issues"]}
    assert kinds == {"single_quotes": 7, "unpaired_single_quote": 1, "unmatched_closing_parenthesis": 4}
    fixed = check["fixed"]
    assert fixed and "'" not in fixed and _balanced(fixed)
    # The proposal reads exactly as the search reads the string as typed.
    assert S._parse_boolean_ast(S._tokenize_boolean(fixed)) == S._parse_boolean_ast(S._tokenize_boolean(MPOX))
    reasons = S._syntax_reasons(check["issues"])
    assert "single quotes" in reasons["en"] and "Monkeypox'" in reasons["en"]
    assert "apostrophes" in reasons["fr"].lower() and "Monkeypox'" in reasons["fr"]
    for kind in ("single_quotes", "unpaired_single_quote", "unmatched_closing_parenthesis"):
        assert set(S._SYNTAX_REASONS[kind]) == {"en", "fr"}
    assert "stops reading" not in reasons["en"], "the search no longer stops at an orphan"


def test_the_search_screen_proposes_the_fix_of_a_pasted_mpox_string(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setattr(S, "_STRATEGY_CACHE", {})
    out = S._strategy_in_lang(S._generate_search_strategy(MPOX), "en")
    assert out["general"] == MPOX, "a pasted strategy is used as typed"
    assert out["proposed_query"] == S._boolean_syntax_check(MPOX)["fixed"]
    assert "single quotes" in out["proposal_reason"]


# ── 4. A multi-facet scenario's question is asked of all its facets ──────────

SID = "usr-query-fidelity-question"
FACETS = [
    {"kind": "boolean", "text": '"risk perception"[tiab] OR "sexual behavior"[tiab]'},
    {"kind": "boolean", "text": '"disease transmission"[mh] OR superspreading[tiab]', "op": "and"},
    {"kind": "boolean", "text": "'Monkey Pox*'[tiab] OR Mpox[tiab]", "op": "and"},
]
COMBINED = S._combined_query_text(FACETS[0]["text"], FACETS, "union")
QUESTION = ("Studies of mpox transmission among people at risk, their risk perception and sexual "
            "behaviour, and the routes and settings of transmission.")


@pytest.fixture()
def facets_scenario(db_conn, engine):
    import json

    def _clean():
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
    _clean()
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned, sub_queries, combinator) "
                    "VALUES (%s, 'MPOX facets', %s, 'boolean', '{}', TRUE, %s::jsonb, 'union')",
                    (SID, FACETS[0]["text"], json.dumps(FACETS)))
    yield db_conn
    _clean()


def _stored(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT scoring_question, scoring_question_by FROM user_scenarios WHERE id = %s", (SID,))
        return cur.fetchone()


def test_the_combined_expression_names_every_facet():
    assert COMBINED == ("((\"risk perception\"[tiab] OR \"sexual behavior\"[tiab]) AND "
                        "(\"disease transmission\"[mh] OR superspreading[tiab])) AND "
                        "('Monkey Pox*'[tiab] OR Mpox[tiab])")


def test_asking_the_model_again_reads_every_facet(facets_scenario, monkeypatch):
    asked: list[str] = []
    patch_app(monkeypatch, "_generate_scoring_question", lambda q: asked.append(q) or QUESTION)
    r = _client().put(f"/user-scenarios/{SID}/scoring-question", json={}, headers=WRITE_HEADERS)
    assert r.status_code == 200, r.text
    assert asked == [COMBINED] and "Mpox" in asked[0] and "transmission" in asked[0]
    assert _stored(facets_scenario) == (QUESTION, "model")


def test_a_reviewer_question_is_never_overwritten(facets_scenario, monkeypatch):
    patch_app(monkeypatch, "_generate_scoring_question",
              lambda q: pytest.fail("the model was asked over a reviewer's question"))
    r = _client().put(f"/user-scenarios/{SID}/scoring-question", json={"question": QUESTION},
                      headers=WRITE_HEADERS)
    assert r.status_code == 200, r.text
    assert R.ensure_scoring_question(SID, COMBINED) is None
    assert _stored(facets_scenario) == (QUESTION, "reviewer")


def test_the_search_screen_may_ask_the_question_of_a_long_combined_expression(monkeypatch):
    """The search page now asks for the question of the whole expression of a multi-facet
    search, which can exceed one strategy's 8,000 characters."""
    asked: list[str] = []
    patch_app(monkeypatch, "_generate_scoring_question", lambda q: asked.append(q) or QUESTION)
    long = " AND ".join(f'("facet {i} term"[tiab] OR ' + " OR ".join(f'"syn {i} {j}"[tiab]' for j in range(150)) + ")"
                        for i in range(4))
    assert S.SEARCH_STRATEGY_MAX_CHARS < len(long) <= S.SCORING_QUESTION_INPUT_MAX_CHARS
    r = _client().post("/scoring-question", json={"query": long}, headers=WRITE_HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["question"] == QUESTION and asked == [long]


def test_an_operator_glued_to_a_quote_keeps_the_phrase():
    # « OR" Close Contact Transmission*" », no space after OR, as typed in two ISS strategies
    # (Ebola, MPOX): the word swallowed the quote, the phrase fell apart into loose words and
    # « or » became a term, a reading CORE refused with HTTP 500 (5 November 2026).
    q = '"Community Spread" [TIAB] OR" Close Contact Transmission*" [TIAB]'
    assert S._tokenize_boolean(q) == [("TERM", "community spread"), ("OR", None),
                                      ("TERM", "close contact transmission*")]
    assert S._clean_boolean(S._portable_boolean(q)) == '"community spread" OR "close contact transmission"'
    assert S._clean_boolean(S._portable_boolean('"a b" AND"c d"')) == '"a b" AND "c d"'


def test_no_api_receives_a_bare_operator_word_as_a_term():
    # A term spelled and/or/not reaches the APIs quoted: a Lucene parser (CORE's) reads it
    # as an operator otherwise.
    ast = ("and", [("term", "close"), ("term", "or"), ("term", "contact")])
    assert S._boolean_to_generic(ast) == 'close AND "or" AND contact'
