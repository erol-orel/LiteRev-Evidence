"""A lowercase "and" is read as PubMed reads it: a word, not an operator.

PubMed takes AND as an operator only in capitals (its query translations, 7 November 2026):

- `Sexual and Gender Minorities[Mesh]` is the heading "sexual and gender minorities";
- `mpox OR covid and vaccine` is mpox OR (covid AND vaccine): the "and" is ignored and the
  words around it stay joined, as two words side by side are;
- `mpox or monkeypox` and `cats not dogs`: "or" and "not" are operators in any case.

LiteRev read every "and" as a left-to-right AND, so the ISS strategy e4ef, whose blocks hold
`Sexual and Gender Minorities[Mesh] OR ... OR Ethnic and Racial Minorities[Mesh] OR
Transients and Migrants[Mesh]`, was searched as ((Sexual) AND (Gender Minorities OR Ethnic))
AND (Racial Minorities ...) by every database but PubMed, and by the local re-match. A heading
keeps its "and" where it is written as a phrase: CORE finds 1,859 records for "sexual and
gender minorities" and 55 for "sexual gender minorities".
"""
import pytest

pytest.importorskip("sqlalchemy")

from api import search as S


def _shape(node):
    if not isinstance(node, tuple):
        return node
    if node[0] in ("and", "or"):
        return (node[0], [_shape(k) for k in node[1]])
    if node[0] == "not":
        return ("not", _shape(node[1]))
    return node[1]


def _parse(query):
    return _shape(S._parse_boolean_ast(S._tokenize_boolean(query)))


@pytest.mark.parametrize("query, expected", [
    # PubMed: "sexual and gender minorities"[MeSH Terms] OR "refugees"[Title/Abstract]
    ("Sexual and Gender Minorities[Mesh] OR refugees[tiab]",
     ("or", [("and", ["sexual", "gender", "minorities"]), "refugees"])),
    # PubMed: "mpox"[All Fields] OR (COVID AND VACCINE), whichever side the OR is on
    ("mpox OR covid and vaccine", ("or", ["mpox", ("and", ["covid", "vaccine"])])),
    ("covid and vaccine OR mpox", ("or", [("and", ["covid", "vaccine"]), "mpox"])),
    ("mpox OR covid And vaccine", ("or", ["mpox", ("and", ["covid", "vaccine"])])),
    # PubMed: ("mpox"[All Fields] OR "sexual and gender minorities"[MeSH Terms]) AND COVID
    ("mpox OR Sexual and Gender Minorities[Mesh] AND covid",
     ("and", [("or", ["mpox", ("and", ["sexual", "gender", "minorities"])]), "covid"])),
    # "or" and "not" stay operators in lower case, as in PubMed
    ("mpox or monkeypox", ("or", ["mpox", "monkeypox"])),
    ("cats not dogs", ("and", ["cats", ("not", "dogs")])),
    # A capital AND is still read left to right
    ("a OR b AND c", ("and", [("or", ["a", "b"]), "c"])),
])
def test_only_a_capital_and_is_an_operator(query, expected):
    assert _parse(query) == expected


def test_the_e4ef_headings_stay_whole_for_every_database():
    q = ("(Sexual and Gender Minorities[Mesh] OR Ethnic and Racial Minorities[Mesh] OR "
         "Transients and Migrants[Mesh] OR refugees[tiab]) AND (COVID-19[Mesh] OR \"SARS-CoV-2\"[tiab])")
    blocks = _parse(q)
    assert blocks[0] == "and"
    assert blocks[1][0] == ("or", [("and", ["sexual", "gender", "minorities"]),
                                   ("and", ["ethnic", "racial", "minorities"]),
                                   ("and", ["transients", "migrants"]), "refugees"])
    # CORE gets each heading as its phrase, "and" included, in one query.
    sent = S.core_source_query(q)
    for phrase in ('"sexual and gender minorities"', '"ethnic and racial minorities"', '"transients and migrants"'):
        assert phrase in sent, sent
    assert S.core_source_parts(q) == []
    # The databases that take a nested boolean get each heading as one group of words.
    plan = {r["source"]: r["sent"][0] for r in S.source_query_plan(q) if r.get("sent")}
    assert "(sexual AND gender AND minorities)" in plan["openalex"]
    assert "(ethnic AND racial AND minorities)" in plan["openalex"]
    # PubMed receives the strategy exactly as written.
    assert plan["pubmed"] == q


def test_a_lowercase_and_is_never_a_dangling_operator():
    # A non-content unit removed next to a lowercase "and" leaves the word where it was:
    # only a capital AND, or an OR or a NOT in any case, is dropped as dangling.
    assert S._strip_field_tags("(x OR letter[pt]) AND y").split() == ["(x", ")", "AND", "y"]
    assert "and" in S._strip_field_tags("Sexual and Gender Minorities[Mesh] OR letter[pt]").split()
