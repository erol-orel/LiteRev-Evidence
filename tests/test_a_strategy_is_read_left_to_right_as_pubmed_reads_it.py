"""A strategy is read left to right, as PubMed reads it.

PubMed processes a search "in a left-to-right sequence": at one level of parentheses,
"A OR B AND C" is (A OR B) AND C. LiteRev's parser gave AND precedence over OR and read
A OR (B AND C). The ISS HANTA strategy is written "((exposures) OR (risk perception AND
gender) AND (hantavirus))": PubMed finds 361 records for it as written, 361 for the left to
right reading written out with parentheses, and 1,366,463 for the AND-first reading (PubMed
counts of 6 November 2026). Every query LiteRev derives from its parse tree lost the
hantavirus condition: the parts sent to Europe PMC, OpenAlex, ClinicalTrials.gov, Semantic
Scholar, DOAJ and arXiv, the reduced queries of OpenAIRE and Crossref, and the local match.
The review held 270,494 records where PubMed returns 265 for the same years.
"""
import pytest

pytest.importorskip("sqlalchemy")

from api import search as S

HANTA = '(((((("Environmental Exposure"[mh] OR "Exposure, Environmental" [tiab] OR "Environmental Exposures" [tiab] OR "Exposures, Environmental" [tiab] OR "Exposure, Environmental" [tiab]) OR ("Occupational Exposure"[mh] OR "Exposure, Occupational"[tiab] OR "Occupational Exposures"[tiab] OR "Occupational Diseases"[mh] OR "Disease, Occupational" [tiab] OR "Occupational Disease*" [tiab] OR "Diseases, Occupational" [tiab] OR "Occupational Illnesse*" [tiab] OR "Illnesses, Occupational" [tiab] ) OR ("Workplace"[mh] OR "Workplaces"[tiab] OR " Job Site"[tiab] OR "Job Sites"[tiab] OR "Work Location"[tiab] OR "Location, Work"[tiab] OR "Work Locations"[tiab] OR "Worksite"[tiab] OR "Worksites"[tiab] OR "Work Place*"[tiab] OR "Work Site*"[tiab] OR "Workplace Conditions"[tiab] OR "Working Condition*"[tiab] OR "Workplace Condition"[tiab] OR "Workplace Environment*"[tiab] OR "Environment, Workplace"[tiab] OR "Working Environment*"[tiab] OR "Environment, Working"[tiab] ))) OR (("Disease Transmission, Infectious"[MH] AND "Transmission of Infectious Disease" [TIAB] OR "Infectious Disease Transmission " [TIAB] OR " Pathogen Transmission " [TIAB] OR " Infection Transmission" [TIAB] OR " Communicable Disease Transmission" [TIAB] OR " Autochthonous Transmission*" [TIAB] OR " Community Transmission*" [TIAB] OR "Community Spread" [TIAB] OR" Close Contact Transmission*" [TIAB] OR "Close Contact Infectious Disease Transmission" [TIAB] OR " Droplet Transmission of Infectious Disease" [TIAB] OR "Infectious Disease Droplet Transmission" [TIAB] OR "Person to Person Transmission" [TIAB] OR "Pathogen Transmission, Horizontal" [TIAB] OR "horizontal Transmission of Infection" [TIAB] OR "Infection Horizontal Transmission" [TIAB] OR "horizontal transmission of infectious disease" [TIAB] OR "Disease Superspreader Events" [TIAB] OR Disease Superspreading* [TIAB]))) OR ((("Fomites" [mh] AND "Fomite"[tiab]) OR ("Fluids and Secretions" [mh] OR "Fluids and Secretions"[tiab]) OR ( "Respiratory Aerosols and Droplets" [mh] OR "Expiratory Aerosol*" [tiab] OR "Expiratory Droplet*" [tiab] OR " Respiratory Aerosol*" [tiab] OR "Respiratory Droplet*" [tiab] OR " Expiratory Droplet Nuclei " [tiab] OR " Exhaled Bio Aerosol* " [tiab] OR " Infectious Aerosol*" [tiab] OR "Infectious Respiratory Particle*" [tiab])))) OR ((("risk perception" [tiab] OR "perceived risk" [tiab] OR "risk awareness" [tiab] OR "risk cognition" [tiab] OR "Attitude to Health" [mh:noexp] OR " Health, Attitude to " [tiab] OR "Health Attitude*" [tiab] OR "Health Knowledge, Attitudes, Practice" [mh] OR "Knowledge, Attitudes, Practice" [tiab] OR "Health Risk Behaviors" [mh] OR "Behavior, Health Risk" [tiab] OR" Behaviors, Health Risk " [tiab] OR "Health Risk Behavior " [tiab] OR " Risk Behavior, Health " [tiab] OR " Risk Behaviors, Health " [tiab] OR" Risky Health Behavior*" [tiab] OR " Health Behavior*, Risky " [tiab] OR " Behavioral Risk Factors " [tiab] OR "Lifestyle Risk Factors" [tiab]) AND (("Gender Role*" [tiab] OR " Sex Role*" [tiab] OR "Woman\'s Role*" [tiab] OR "Man\'s Role*" [tiab] OR " Woman\'s Role*" [tiab] OR " Women\'s Role* " [tiab] OR "Gender Role" [mh] OR "Sex Factor" [tiab] OR "Sex Factors" [mh]) OR (male [mh] OR male* [tiab] OR man [mh] OR boy [tiab] OR " female* " [mh] OR " female* " [tiab] OR " women " [mh] OR " woman " [tiab] OR " girl* " [tiab]) OR ("Age Factors" [mh:noexp] OR "Age factor*" [tiab] OR "Age reporting" [tiab])))) AND ("Hantavirus Infections"[mh] OR "Hantavirus Infection*"[tiab] OR "Orthohantavirus Infection*"[tiab] OR "Orthohantavirus"[mh] OR "Orthohantavirus*" [tiab] OR "Hantavirus*" [tiab] OR "Dobrava Belgrade Virus" [tiab] OR "Andes Virus"[tiab] OR "Andes Hantavirus*"[tiab])) NOT ("news"[Publication Type] OR "letter"[Publication Type] OR "comment"[Publication Type] OR "editorial"[Publication Type])'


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
    ("a OR b AND c", ("and", [("or", ["a", "b"]), "c"])),
    ("a AND b OR c", ("or", [("and", ["a", "b"]), "c"])),
    ("a OR b NOT c", ("and", [("or", ["a", "b"]), ("not", "c")])),
    ("a OR b AND c OR d", ("or", [("and", [("or", ["a", "b"]), "c"]), "d"])),
    # Parentheses still group, and words side by side still bind first.
    ("a OR (b AND c)", ("or", ["a", ("and", ["b", "c"])])),
    ("a b OR c", ("or", [("and", ["a", "b"]), "c"])),
    ("x AND (y OR z) AND w", ("and", ["x", ("or", ["y", "z"]), "w"])),
])
def test_operators_of_one_level_are_read_left_to_right(query, expected):
    assert _parse(query) == expected


def test_the_hantavirus_condition_applies_to_every_block():
    ast = S._positive_boolean(S._parse_boolean_ast(S._tokenize_boolean(S._portable_boolean(HANTA))),
                              keep_not=True)
    assert ast[0] == "and", "the strategy is (blocks) AND (hantavirus), not a list of OR terms"
    last = ast[1][-1]
    assert last[0] == "or" and any("hantavirus" in str(t[1]) for t in last[1])
    assert not any(isinstance(t, tuple) and t[0] == "term" and "hantavirus" in str(t[1]) for t in ast[1][0][1])


def test_every_part_sent_to_a_database_keeps_the_hantavirus_condition():
    for row in S.source_query_plan(HANTA, HANTA, False):
        sent = row.get("sent") or []
        assert sent, row["source"]
        for part in sent:
            assert "hantavirus" in part.lower(), (row["source"], part[:200])


def test_the_cache_key_says_how_the_strategy_is_read():
    # A database's answer cached for a query built from the old reading, or its records kept
    # as returned in `search_returned_docs`, must never be replayed for the new reading: the
    # key carries the reading, so every search reads its databases again once.
    import inspect

    from api import pipeline as P
    assert '_p["rd"] = 2' in inspect.getsource(P._source_query_hash)
