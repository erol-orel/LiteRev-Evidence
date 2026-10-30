"""Fewer calls per paper, and fewer tokens per call (Cost PR C, items E, F and G).

F. No hidden retries. The openai SDK retries a timeout, a lost connection, a 408, 409, 429
and every 5xx by itself, twice by default (`DEFAULT_MAX_RETRIES = 2`), out of sight of the
meter. With a 600 s timeout, one extraction call recorded in llm_usage could hide three
generations of a 24,000-token answer, each billed. The extraction client has no SDK retry;
a timeout or a 5xx is counted once by the run's ProviderWatch; only a rate-limit 429, refused
before any generation and so free to ask again, is retried, explicitly and boundedly.

G. One codebook block. The system prompt carried the codebook twice in overlapping forms
(the vocabulary, `PREFERRED GROUP NAMES`, and the asked variables): 1,006 + 1,913 of the
6,067 characters of the one_health system prompt, sent with every call. One block now holds
both, with nothing lost, and a large codebook still names every group.
"""
from __future__ import annotations

import json
import re
import types

import pytest

pytest.importorskip("fastapi")

import llm_usage  # noqa: E402
import main  # noqa: E402,F401
from api import codebook  # noqa: E402
from api import extraction  # noqa: E402

PAPER = ("Outbreak of HPAI A(H5N1) in poultry. Among veterinary staff, 7 of 7 were not vaccinated "
         "against seasonal influenza. No antibodies against H5N1 were detected in 11 sera.")


def _answer(finish="stop", body=None):
    body = body or {"ref": {"description": "d"}, "coverage": {}, "observations": [
        {"sheet": "human_exp", "group": "occupation", "covariate": "veterinary staff", "value": 7,
         "quote": "7 of 7 were not vaccinated"}]}
    msg = types.SimpleNamespace(content=json.dumps(body))
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason=finish)])


def _client(script):
    """A client whose successive create() calls raise or answer as `script` says."""
    seen: list = []

    def create(**kw):
        seen.append(kw)
        step = script[min(len(seen), len(script)) - 1]
        if isinstance(step, BaseException):
            raise step
        return step
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create))), seen


# ── F. No hidden retries ─────────────────────────────────────────────────────

def test_the_extraction_client_has_no_sdk_retry(monkeypatch):
    """Built with max_retries=0 (the SDK's default is 2) and the long answer's timeout. No
    real client is built: CI has no openai SDK."""
    got: dict = {}
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", lambda *a, **k: got.update(k) or object())
    extraction._llm_client()
    assert got["max_retries"] == 0 and extraction._SDK_MAX_RETRIES == 0
    assert got["timeout"] == 600.0 and got["purpose"] == "extraction"


class APITimeoutError(Exception):
    """Named like the SDK's: `is_transient_llm_error` matches classes by name."""


class RateLimitError(Exception):
    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.status_code = 429
        self.response = types.SimpleNamespace(headers={"retry-after": retry_after} if retry_after else {})


def test_a_timeout_is_one_call_and_a_transient_failure():
    client, seen = _client([APITimeoutError("Request timed out.")])
    with pytest.raises(APITimeoutError) as err:
        extraction.extract_article(client, {"id": 1}, PAPER, "fulltext", False)
    assert len(seen) == 1, "nothing asks a timed-out long answer again"
    assert llm_usage.is_transient_llm_error(err.value), "the run counts it, and charges no attempt"


def test_a_rate_limit_is_asked_again_and_a_quota_is_not(monkeypatch):
    waits: list = []
    monkeypatch.setattr(extraction, "_sleep", waits.append)
    answers: list = []
    client, seen = _client([RateLimitError("Rate limit reached for requests", "3"), _answer()])
    out = extraction.extract_article(client, {"id": 1}, PAPER, "fulltext", False,
                                     on_answer=lambda: answers.append(1))
    assert len(seen) == 2 and out["observations"] and waits == [3.0]
    assert answers == [1], "one answer paid: the 429 was refused before any generation"

    # The wait is bounded, and the retries too.
    waits.clear()
    client, seen = _client([RateLimitError("Rate limit reached", "600")] * 5)
    with pytest.raises(RateLimitError):
        extraction.extract_article(client, {"id": 1}, PAPER, "fulltext", False)
    assert len(seen) == 1 + extraction._RATE_LIMIT_RETRIES
    assert waits == [extraction._RATE_LIMIT_WAIT_CAP_S] * extraction._RATE_LIMIT_RETRIES

    # A quota is a 429 too, and asking again would be refused the same way: it pauses the run.
    waits.clear()
    quota = RateLimitError("You exceeded your current quota, please check your plan (insufficient_quota)")
    client, seen = _client([quota, _answer()])
    with pytest.raises(RateLimitError):
        extraction.extract_article(client, {"id": 1}, PAPER, "fulltext", False)
    assert len(seen) == 1 and waits == []


# ── G. One codebook block ────────────────────────────────────────────────────

def _old_vocabulary_prompt(nodes):
    """The vocabulary block as it was (frozen copy, for the comparison)."""
    by: dict = {}
    for n in nodes:
        by.setdefault(n["sheet"], {}).setdefault(n["l1"], [])
        if n.get("l2") and n["l2"] not in by[n["sheet"]][n["l1"]]:
            by[n["sheet"]][n["l1"]].append(n["l2"])
    lines = []
    for sheet in codebook.CODEBOOK_SHEETS:
        if sheet in by:
            items = "; ".join(f"{l1}" + (f" ({', '.join(v[:8])})" if v else "") for l1, v in by[sheet].items())
            lines.append(f"{sheet}: {items}")
    return ("\n\nPREFERRED GROUP NAMES. For 'group', use one of these exact names when it fits, "
            "and keep the paper's own wording in 'covariate'. Otherwise write your own group.\n"
            + "\n".join(lines))


def _old_asked_prompt(nodes):
    """The asked-variables block as it was (frozen copy): its lines and its values."""
    by: dict = {}
    names: dict = {}
    for n in nodes:
        key = f"{n['sheet']}.{n['l1']}"
        by.setdefault(key, [])
        if not n.get("l2"):
            names.setdefault(key, n.get("label_en") or n["l1"].replace("_", " "))
        elif len(by[key]) < 10:
            by[key].append(n.get("label_en") or n["l2"].replace("_", " "))
    lines = []
    cut = 0
    for key in sorted(by):
        sheet, _, group = key.partition(".")
        line = f"- {names.get(key) or group.replace('_', ' ')} (sheet {sheet}, group {group})"
        if by[key]:
            line += ": " + ", ".join(by[key])
        if sum(len(x) for x in lines) + len(line) > 3500:
            cut += 1
            continue
        lines.append(line)
    tail = (f"\n{cut} more variables are not listed here for length; report them too if the "
            "paper names them." if cut else "")
    return ("\n\nVARIABLES THIS REVIEW ASKS FOR. Report each of these when the paper gives "
            "data on it, one observation per value, with 'group' spelled exactly as the "
            "group name in brackets and 'covariate' in the paper's own words. A variable the "
            "paper says nothing about is simply left out: never infer it.\n"
            + "\n".join(lines) + tail), by


def _norm(s: str) -> str:
    return s.replace("_", " ").casefold()


@pytest.mark.parametrize("which", ["default", "one_health", "generic_epi", "healthcare_capacity",
                                   "env_persistence"])
def test_one_block_says_everything_the_two_said_in_fewer_characters(which):
    nodes = codebook.DEFAULT_NODES if which == "default" else codebook.codebook_template(which)
    merged = codebook.codebook_prompt(nodes)
    vocab = _old_vocabulary_prompt(nodes)
    asked, asked_values = _old_asked_prompt(nodes)
    folded = _norm(merged)
    for n in nodes:
        assert f"(sheet {n['sheet']}, group {n['l1']})" in merged, (n["sheet"], n["l1"])
    for key, values in asked_values.items():
        for v in values:
            assert _norm(v) in folded, (key, v)
    # Every value key the vocabulary named is there, as its label or as its key.
    for n in nodes:
        if n.get("l2") and n["l2"] in vocab:
            label = n.get("label_en") or ""
            assert _norm(n["l2"]) in folded or (label and _norm(label) in folded), n["l2"]
    assert len(merged) < len(vocab) + len(asked), (len(merged), len(vocab) + len(asked))
    assert chr(0x2014) not in merged
    # Both rules, in one instruction.
    assert "group name in brackets" in merged and "never infer" in merged
    assert "use a listed group name when one fits, otherwise write your own group" in merged


def test_a_large_codebook_still_names_every_group():
    """The asked block dropped the groups past its bound: a large custom codebook lost them."""
    big = codebook.validate_nodes([{"sheet": "env", "l1": f"group_{i:03d}", "label_en": f"Group {i}"}
                                   for i in range(120)])
    block = codebook.codebook_prompt(big)
    for i in range(120):
        assert f"group_{i:03d}" in block, i
    assert "more variables are not listed here in full" in block
    assert len(block) < 6000


def test_a_large_custom_codebook_loses_no_group_and_no_value_the_vocabulary_named():
    """150 groups of 10 values over the five sheets: the vocabulary named every group with up
    to eight value keys, with no size cap. The merged block capped its tail too, and left 10
    groups unnamed ("and N more") and 130 without their values (review of Cost PR C)."""
    nodes = []
    for sheet in codebook.CODEBOOK_SHEETS:
        for g in range(30):
            nodes.append({"sheet": sheet, "l1": f"{sheet}_grp_{g:02d}", "label_en": f"{sheet} group {g}"})
            nodes += [{"sheet": sheet, "l1": f"{sheet}_grp_{g:02d}", "l2": f"val_{g:02d}_{v}",
                       "label_en": f"value {v} of {g}"} for v in range(10)]
    big = codebook.validate_nodes(nodes)
    block = codebook.codebook_prompt(big)
    vocab = _old_vocabulary_prompt(big)
    folded = _norm(block)
    keys = codebook.asked_variable_keys(big)
    assert len(keys) == 150
    for key in keys:
        sheet, _, group = key.partition(".")
        assert group in block, key
    for n in big:
        if n.get("l2") and n["l2"] in vocab:
            assert n["l2"] in block or _norm(n.get("label_en") or "") in folded, n["l2"]
    assert "more variables are not listed here in full" in block
    assert not re.search(r"and \d+ more", block), "every group is named, never counted away"


def test_the_old_names_still_import():
    assert codebook.asked_variables_prompt(codebook.DEFAULT_NODES) == codebook.codebook_prompt(codebook.DEFAULT_NODES)
    assert not hasattr(codebook, "vocabulary_prompt"), "its only caller is the merged block now"


# ── E. One call for a cut answer ─────────────────────────────────────────────
# The second call per paper also came from an answer cut at the 24,000-token ceiling, then a
# condensed retry. A size rule (condensed first for the longest texts) does not fit the
# production data: the 40 condensed answers of 7,089 full texts were not the longest (median
# 52k characters against 36k), and the rule would cost 122 to 887 rows of uncut papers. The
# cut answer's complete rows, written before the cut and already paid for, are kept instead.

def _rows(n, start=0):
    return [{"sheet": "human_exp", "group": "occupation", "covariate": f"worker {k}", "value": k,
             "quote": "7 of 7 were not vaccinated"} for k in range(start, start + n)]


def _cut(body: dict, keep_chars_of_last: int = 25) -> str:
    """`body` as JSON, cut inside its last observation (or anywhere: an int offset)."""
    full = json.dumps(body)
    last = json.dumps(body["observations"][-1]) if body.get("observations") else ""
    at = full.rindex(last) + keep_chars_of_last if last else len(full) // 2
    return full[:at]


def _text_answer(content: str, finish: str):
    msg = types.SimpleNamespace(content=content)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason=finish)])


REF = {"description": "A serosurvey of poultry workers.", "location": "Egypt"}
COVERAGE = {"occupation": True, "ppe": True}


def test_a_cut_answer_keeps_its_complete_rows_in_one_call():
    content = _cut({"ref": REF, "coverage": COVERAGE, "observations": _rows(38)})
    client, seen = _client([_text_answer(content, "length"), _answer()])
    answers: list = []
    out = extraction.extract_article(client, {"id": 1}, PAPER, "fulltext", False, on_answer=lambda: answers.append(1))
    assert len(seen) == 1 and answers == [1], "one call: the cut answer is kept"
    assert len(out["observations"]) == 37 and out["observations"][-1]["covariate"] == "worker 36"
    assert out["salvaged"] is True and out["cut_answer"] is True and out["condensed"] is False
    assert out["ref"]["location"] == "Egypt" and out["coverage"]["ppe"] is True
    assert extraction._CONDENSED_RULE not in seen[0]["messages"][0]["content"]


def test_an_answer_cut_before_its_coverage_is_asked_again_condensed():
    full = json.dumps({"ref": REF, "coverage": COVERAGE, "observations": _rows(3)})
    content = full[:full.index('"coverage"') + 14]
    client, seen = _client([_text_answer(content, "length"),
                            _answer(body={"ref": REF, "coverage": COVERAGE, "observations": _rows(5)})])
    out = extraction.extract_article(client, {"id": 1}, PAPER, "fulltext", False)
    assert len(seen) == 2 and out["condensed"] is True and out["salvaged"] is False and out["cut_answer"] is True
    assert seen[1]["messages"][0]["content"].endswith(extraction._CONDENSED_RULE)
    assert len(out["observations"]) == 5


def test_a_looping_answer_is_not_kept():
    looping = _rows(8) + [_rows(1, start=99)[0]] * 30
    content = _cut({"ref": REF, "coverage": COVERAGE, "observations": looping + _rows(1, start=200)})
    assert extraction.salvage_cut_answer(content) is None
    client, seen = _client([_text_answer(content, "length"), _answer()])
    out = extraction.extract_article(client, {"id": 1}, PAPER, "fulltext", False)
    assert len(seen) == 2 and out["condensed"] is True and out["salvaged"] is False


def test_cut_twice_still_spends_the_attempts_at_once():
    client, seen = _client([_text_answer('{"ref": {"description": "d"', "length")] * 2)
    with pytest.raises(extraction.ExtractionCutTwice):
        extraction.extract_article(client, {"id": 1}, PAPER, "fulltext", False)
    assert len(seen) == 2
    assert issubclass(extraction.ExtractionCutTwice, llm_usage.LLMTruncated)
    assert not llm_usage.is_transient_llm_error(extraction.ExtractionCutTwice("cut"))


def test_the_salvage_reads_json_and_nothing_else():
    s = extraction.salvage_cut_answer
    assert s(None) is None and s("") is None and s("{") is None and s("not json") is None
    assert s('{"coverage": {}, "observations": [{"sheet": "env", "covariate": "x"}]') is None, "no ref"
    tricky = [{"sheet": "env", "covariate": 'a "quoted" ] , } value', "descr": "[1, 2] {x}"}]
    content = json.dumps({"ref": REF, "coverage": COVERAGE, "observations": tricky + _rows(1)})[:-30]
    got = s(content)
    assert got is not None and got["observations"] == tricky and got["n_duplicates"] == 0
    # A whole answer (a model that said "length" at its last character) is kept whole.
    whole = json.dumps({"ref": REF, "coverage": COVERAGE, "observations": _rows(2)})
    assert len(s(whole)["observations"]) == 2


def test_a_cut_answer_in_a_code_fence_keeps_its_rows_in_one_call_too():
    """Claude is asked for no fence, and claude_provider removes one only around a whole
    answer: a fenced answer cut at its ceiling still opens with its fence line, and the salvage
    found no '{' there, so the paper paid the condensed call (third review of Cost PR C)."""
    s = extraction.salvage_cut_answer
    cut = _cut({"ref": REF, "coverage": COVERAGE, "observations": _rows(38)})
    for fence in ("```json\n", "```\n", "  ```JSON  \n\n"):
        got = s(fence + cut)
        assert got is not None and len(got["observations"]) == 37, fence
    whole = json.dumps({"ref": REF, "coverage": COVERAGE, "observations": _rows(2)})
    assert len(s("```json\n" + whole + "\n```")["observations"]) == 2
    assert s("```json") is None and s("```json\n") is None and s("```json\nnot json") is None
    client, seen = _client([_text_answer("```json\n" + cut, "length"), _answer()])
    out = extraction.extract_article(client, {"id": 1}, PAPER, "fulltext", False)
    assert len(seen) == 1 and out["salvaged"] is True and len(out["observations"]) == 37


def test_the_size_rule_is_off_unless_asked(monkeypatch):
    """Kept as a knob for the owner, off: measured, it would save 1 call for 122 rows lost."""
    assert extraction.EXTRACTION_CONDENSED_FIRST_CHARS == 0
    client, seen = _client([_answer()])
    extraction.extract_article(client, {"id": 1}, PAPER * 40, "fulltext", False)
    assert extraction._CONDENSED_RULE not in seen[0]["messages"][0]["content"]
    monkeypatch.setattr(extraction, "EXTRACTION_CONDENSED_FIRST_CHARS", 1000)
    client, seen = _client([_answer()])
    out = extraction.extract_article(client, {"id": 1}, PAPER * 40, "fulltext", False)
    assert seen[0]["messages"][0]["content"].endswith(extraction._CONDENSED_RULE) and out["condensed"] is True
