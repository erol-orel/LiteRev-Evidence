"""A strategy written from a question that finds almost nothing is sent back to its writer once.

Measured on 25 December 2026: for a published review on patients going back from a biosimilar to
the originator, the strategy required « biosimilar TNF-alpha inhibitor » and found no record at
all, when « biosimilar* AND (switch* OR transition*) » finds the 35 articles PubMed holds.
"""
import json
import types

import pytest

pytest.importorskip("fastapi")

import main  # noqa: F401 - the package is loaded through its entry point
from api import search as S
from conftest import patch_app

NARROW = {"general": '"biosimilar TNF inhibitor" AND (retransition OR "back switch")',
          "pubmed": "x[tiab]", "explanation": "e", "synonyms": [], "input_kind": "natural"}
WIDE = {"general": "biosimilar* AND (switch* OR transition* OR retransition*)",
        "pubmed": "y[tiab]", "explanation": "f", "synonyms": [], "input_kind": "natural"}


def _count(wide: int = 1256):
    return lambda term: wide if "switch*" in term else 0 if "tnf" in term else 416


def test_the_writer_is_told_what_each_group_finds():
    asked: list[str] = []
    out = S._rewrite_narrow_strategy(dict(NARROW), lambda m: asked.append(m) or dict(WIDE), _count())
    assert out["general"] == WIDE["general"] and out["broadened"] == {"before": 0, "after": 1256}
    assert len(asked) == 1
    assert '0 records for "biosimilar tnf inhibitor"[tiab]' in asked[0]
    assert "416 records for (" in asked[0]


@pytest.mark.parametrize("second", [
    {"general": "", "pubmed": ""}, {"general": "no operator here"}, "text", None, dict(NARROW)])
def test_a_rewriting_that_is_no_better_is_not_kept(second):
    assert S._rewrite_narrow_strategy(dict(NARROW), lambda m: second, _count()) == NARROW


def test_a_strategy_that_finds_enough_is_not_sent_back():
    def never(_m):
        raise AssertionError("asked again")
    enough = lambda term: S.STRATEGY_NARROW_BELOW
    assert S._rewrite_narrow_strategy(dict(NARROW), never, enough) == NARROW
    assert S._rewrite_narrow_strategy({**NARROW, "general": "a OR b"}, never, lambda t: 0)["general"] == "a OR b"


def test_pubmed_not_answering_keeps_the_first_strategy():
    def down(_term):
        raise OSError("eutils")
    assert S._rewrite_narrow_strategy(dict(NARROW), lambda m: dict(WIDE), down) == NARROW


def _writer(monkeypatch, answers: list[dict]) -> list[dict]:
    import llm_usage
    seen: list[dict] = []

    def create(**kw):
        seen.append({**kw, "messages": list(kw["messages"])})
        msg = types.SimpleNamespace(content=json.dumps(answers[len(seen) - 1]))
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason="stop")])

    class Client:
        def __init__(self, *a, **k):
            self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=create))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", Client)
    monkeypatch.setattr(S, "_STRATEGY_CACHE", {})
    patch_app(monkeypatch, "pubmed_esearch", lambda term, *a, **k: {"count": str(_count()(term))})
    return seen


def test_the_search_strategy_comes_out_rewritten(monkeypatch):
    seen = _writer(monkeypatch, [NARROW, WIDE])
    out = S._generate_search_strategy("how many patients go back to the originator, narrow test 5b1c")
    assert out["general"] == WIDE["general"] and out["broadened"]["after"] == 1256
    assert [m["role"] for m in seen[1]["messages"]] == ["system", "user", "assistant", "user"]


def test_a_strategy_a_reviewer_wrote_is_never_rewritten(monkeypatch):
    seen = _writer(monkeypatch, [{"input_kind": "boolean", "general": "", "pubmed": ""}])
    entered = '"biosimilar TNF inhibitor" AND retransition5b1c'
    out = S._generate_search_strategy(entered)
    assert out["general"] == entered and "broadened" not in out and len(seen) == 1


def test_a_rewriting_that_leaves_the_question_is_not_kept():
    out = S._rewrite_narrow_strategy(dict(NARROW), lambda m: dict(WIDE), _count(S.STRATEGY_REWRITE_MAX + 1))
    assert out == NARROW


@pytest.mark.parametrize("written, served", [
    ('"white matter hyperintensit*" OR leukoaraiosis', '("white matter" AND hyperintensit*) OR leukoaraiosis'),
    ('"behavior therap*" AND "forecast*"', "(behavior AND therap*) AND forecast*"),
    ('"heart failure" AND dement*', '"heart failure" AND dement*')])
def test_a_truncated_phrase_is_written_as_its_words(written, served):
    assert S._open_truncated_phrases(written) == served


def test_the_truncated_phrases_of_a_reviewer_stay_as_written(monkeypatch):
    _writer(monkeypatch, [{"input_kind": "boolean"}, ])
    entered = '"farm worker*" AND h5n1x5b1c'
    assert S._generate_search_strategy(entered)["general"] == entered
