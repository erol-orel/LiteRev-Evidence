"""The risk of bias of every included study: one tool per study, the model's proposal domain
by domain with a quote, and the reviewer's judgement, which is the one that counts.

WHY. The only appraisal the app had was one label the model wrote in the reading card
(`bias_risk`), from an abstract and an excerpt, with no domain, no justification, no quote and
no way to correct it (audit extraction_rob-1, analysis_synthesis-6). A systematic review cannot
rest on that: the tools say what to look at, the reviewer says what the paper did.

THE WORKFLOW (owner's decision, 29 December 2026), the same for every tool:

1. the article is read, with its full text when the review holds one;
2. the tool is chosen from the design of the study and what the review asks of its studies
   (an intervention, an exposure, a prevalence): ONE tool, never several (api/rob_tools.py);
3. the model answers each signalling question of that tool, with a justification and the
   sentence of the article that supports it, checked against the text (`quote_verified`), and
   proposes a judgement per domain;
4. nothing of that is a judgement yet: every answer says it comes from the model, and the row
   stays `proposed` until a person goes through it;
5. the reviewer validates or changes any answer, any domain, and the row becomes `validated`,
   carrying who and when;
6. the overall judgement is computed by the tool's own algorithm (`rob_tools.overall_judgement`),
   never by this module and never by the model; a reviewer may override it, and the override is
   kept with its reason beside the computed one, never in its place.

HOUSE RULE (CLAUDE.md): a pass reads ALL the studies of the review that await an appraisal (no
sample, no top 20), in the order of relevance of the corpus. A request someone made is kept on
the scenario (`scenario_settings.rob_request`) and carried to its end by the background worker
after a restart, the daily ceiling or a provider outage, as the extraction and the study card
are. ROB_MAX_ARTICLES > 0 is an operational fallback, zero by default: no cap.

WHAT A PASS NEVER DOES: write over a row a person has touched. The pass fills rows that have
none, and nothing else; a reviewer who wants the model to read a study again says so for that
study (`PUT ... {"reset": true}`).
"""
from __future__ import annotations

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, HTTPException, Query, Request
from sqlalchemy import text

from .core import (_env_int, _openai_pause_reason, _pause_after_llm_error, TwoLanguageError, actor_of,
                   app, engine, logger, register_job_registry, require_api_key)
from .messages import request_lang
from .pico_map import PicoUnreadable, delimited, json_completion, pico_fulltext_chunks, pico_source_text
from .rob_tools import (ANSWERS, JUDGEMENTS, QUESTION_KINDS, TOOLS, choose_tool, domain_keys,
                        overall_judgement, question_keys, tool, tool_view, valid_answer, valid_judgement)
from .scenario_store import (_get_scenario_threshold, _get_user_scenario_or_404, has_fulltext_chunk_sql,
                             relevance_order_sql, relevant_gate_sql)
from llm_usage import LLMTruncated, ProviderWatch, is_transient_llm_error
from llm_usage import model_for as _model

#: No cap by default, as for every reading of the corpus.
ROB_MAX_ARTICLES = _env_int("ROB_MAX_ARTICLES", 0, 0)
_ROB_WORKERS = 3
#: Unusable answers after which a study is not asked again until someone clicks for it.
ROB_MAX_ATTEMPTS = 3
ROB_RESUME_EVERY_S = 60
_ROB_MAX_TOKENS = 2600
#: A justification and a quote are text a person reads: long enough to be useful, bounded so a
#: verbose answer cannot fill the row.
JUSTIFICATION_CHARS = 600
QUOTE_CHARS = 400

_rob_lock = threading.Lock()
_rob_jobs: dict[str, dict[str, Any]] = {}
register_job_registry("risk_of_bias", _rob_jobs, lock=_rob_lock)
_rob_resume_last = [time.time()]


def _rob_now() -> datetime:
    return datetime.now(timezone.utc)


def _clean(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


# ─────────────────────────────────────────────────────────────────────────────
# What the review asks of its studies
# ─────────────────────────────────────────────────────────────────────────────
def rob_settings(scenario_id: str) -> dict[str, Any]:
    """What the review asks of its studies, which decides the tool: the kind of question
    (intervention, exposure, prevalence) and whether it reports Newcastle-Ottawa. Kept with
    the analysis settings (api/pooling.py), one place for the methodological choices. Never
    raises: the defaults serve."""
    from .pooling import analysis_settings                    # lazy: pooling is loaded after this module
    s = analysis_settings(scenario_id)
    kind = str(s.get("rob_question_kind") or "exposure")
    return {"question_kind": kind if kind in QUESTION_KINDS else "exposure",
            "prefer_nos": bool(s.get("rob_prefer_nos"))}


def tool_for_article(row: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    """The ONE tool for this article, with the reason. `row` carries its design and its PICO
    framing. PURE."""
    return choose_tool(row.get("design"), settings.get("question_kind") or "exposure",
                       row.get("framing"), bool(settings.get("prefer_nos")))


# ─────────────────────────────────────────────────────────────────────────────
# The prompt
# ─────────────────────────────────────────────────────────────────────────────
def rob_prompt(tool_key: str) -> str:
    """The system prompt for one tool: its questions, its answers, and the rules of an answer
    that a person can check. PURE, so a test reads it without a model."""
    t = tool(tool_key)
    if not t:
        return ""
    answers = " | ".join(a for a, _, _ in ANSWERS[t["answers"]])
    judgements = " | ".join(j for j, _, _ in JUDGEMENTS[t["scale"]])
    lines = []
    for d in t["domains"]:
        lines.append(f'  "{d["key"]}" ({d["en"]}):')
        lines.extend(f'    - "{q["key"]}": {q["en"]}' for q in d["questions"])
    return (
        f"You appraise ONE study with {t['en']}. {t['source_en']}\n"
        "You answer only from the text given to you, and you never guess what a paper does not say.\n\n"
        "The domains and their signalling questions:\n" + "\n".join(lines) + "\n\n"
        "Answer with ONE JSON object and nothing else:\n"
        '{"domains":{"<domain key>":{"questions":{"<question key>":{'
        f'"answer":"ONE of: {answers}",'
        '"justification":"one sentence, at most 300 characters, saying what the article reports",'
        '"quote":"the sentence of the article that supports this answer, copied exactly, at most '
        '300 characters; an empty string when the article says nothing about it"}},'
        f'"judgement":"ONE of: {judgements}",'
        '"justification":"one sentence for the domain as a whole"}}}\n\n'
        "RULES. Answer every question of every domain. A quote is copied from the text word for "
        "word, never rewritten, never translated, never invented; where the article is silent, "
        "leave the quote empty and answer that there is no information rather than assuming the "
        "study did it well. Silence is not reassurance. Judge what the article reports of its "
        "conduct, not whether its results please you, and never judge the study as a whole: that "
        "judgement is computed from the domains by the tool itself. Do not use the em dash "
        "character; a comma or a colon instead."
    )


def parse_rob(obj: Any, tool_key: str, source_text: str = "") -> dict[str, Any]:
    """The model's answer as the row keeps it: every question of the tool, each with its
    answer, its justification, the quote and whether that quote is really in the text; and the
    judgement proposed for each domain. An answer the tool does not know is dropped (the
    question stays unanswered). PURE, no call, no database.

    Raises PicoUnreadable when nothing usable was answered: the attempt is counted and the
    study is read again later, rather than stored as an appraisal nobody can trust."""
    from .extraction import quote_in_text                     # lazy: extraction is loaded after this module
    if not isinstance(obj, dict):
        raise PicoUnreadable("the appraisal is not an object", "l'évaluation n'est pas un objet")
    src = obj.get("domains") if isinstance(obj.get("domains"), dict) else obj
    answers: dict[str, dict[str, Any]] = {}
    domains: dict[str, dict[str, Any]] = {}
    n_answered = 0
    for dkey in domain_keys(tool_key):
        d = src.get(dkey) if isinstance(src, dict) else None
        d = d if isinstance(d, dict) else {}
        qsrc = d.get("questions") if isinstance(d.get("questions"), dict) else d
        kept: dict[str, Any] = {}
        for _, qkey in [(dk, qk) for dk, qk in question_keys(tool_key) if dk == dkey]:
            q = qsrc.get(qkey) if isinstance(qsrc, dict) else None
            q = q if isinstance(q, dict) else ({"answer": q} if isinstance(q, str) else {})
            answer = str(q.get("answer") or "").strip().lower()
            if not valid_answer(tool_key, answer):
                continue
            quote = _clean(q.get("quote"), QUOTE_CHARS)
            kept[qkey] = {"answer": answer, "justification": _clean(q.get("justification"), JUSTIFICATION_CHARS),
                          "quote": quote, "quote_verified": bool(quote) and quote_in_text(quote, source_text),
                          "by": "model"}
            n_answered += 1
        if kept:
            answers[dkey] = kept
        judgement = str(d.get("judgement") or "").strip().lower()
        if valid_judgement(tool_key, judgement):
            domains[dkey] = {"judgement": judgement,
                             "justification": _clean(d.get("justification"), JUSTIFICATION_CHARS),
                             "by": "model", "validated": False}
    if not n_answered:
        raise PicoUnreadable("no signalling question was answered with a value the tool knows",
                             "aucune question de l'outil n'a reçu une réponse qu'il connaît")
    return {"answers": answers, "domains": domains}


def assess_one(client, tool_key: str, title: str | None, abstract: str | None,
               chunks: list[str] | None = None, label: str = "") -> tuple[dict[str, Any], str]:
    """Read ONE study with ONE tool: ({answers, domains}, the source read). Raises
    PicoUnreadable on an answer that cannot be used; anything else comes from the call."""
    user, source = pico_source_text(title, abstract, chunks)

    def _ask(msgs: list[dict]):
        return client.chat.completions.create(
            model=_model("bulk"), messages=msgs, temperature=0, seed=42,
            max_tokens=_ROB_MAX_TOKENS, response_format={"type": "json_object"})

    messages = [{"role": "system", "content": rob_prompt(tool_key)},
                {"role": "user", "content": delimited("article", user)}]
    try:
        content = json_completion(_ask, messages, label or f"risk of bias {tool_key}")
    except LLMTruncated as e:
        raise PicoUnreadable(str(e)) from None
    try:
        obj = json.loads(content)
    except Exception:                                        # noqa: BLE001
        raise PicoUnreadable("the appraisal is not JSON", "l'évaluation n'est pas du JSON") from None
    return parse_rob(obj, tool_key, user), source


# ─────────────────────────────────────────────────────────────────────────────
# The rows of a review
# ─────────────────────────────────────────────────────────────────────────────
#: The studies a review appraises: the ones it INCLUDED at its last screening stage when it
#: screened, else its whole relevant subset. A risk of bias is appraised on the studies of the
#: review, not on everything the search returned.
_INCLUDED_SQL = "COALESCE(ars.screening_status, '') NOT IN ('excluded', 'duplicate')"


def _candidate_rows(scenario_id: str) -> list[dict[str, Any]]:
    """Every study of the review that an appraisal can be asked for, in order of relevance,
    with what the tool is chosen from. ALL of them: no cap here (the pass applies one only
    when ROB_MAX_ARTICLES says so)."""
    thr = _get_scenario_threshold(scenario_id)
    with engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(text(f"""
            SELECT d.id, d.title, d.abstract, {has_fulltext_chunk_sql('d')} AS has_chunk,
                   d.publication_type, d.pico_json->>'study_design' AS pico_design,
                   d.pico_json->>'framing' AS framing,
                   r.tool AS stored_tool, r.status AS stored_status, r.attempts AS attempts
            FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id
            LEFT JOIN risk_of_bias r ON r.scenario_id = ars.scenario_id AND r.document_id = d.id
            WHERE ars.scenario_id = :sid AND {relevant_gate_sql('d', 'ars', ':thr')} AND {_INCLUDED_SQL}
            ORDER BY {relevance_order_sql('d', 'ars', ':thr')}
        """), {"sid": scenario_id, "thr": thr}).mappings().all()]
    from .study_design import raw_design                      # lazy: same package, no cycle at import
    for r in rows:
        r["design"] = raw_design(r.get("publication_type"), r.get("pico_design"), None)
    return rows


def rob_counts(scenario_id: str) -> dict[str, Any]:
    """Where the appraisals stand over ALL the studies of the review: how many a tool covers,
    how many were read, how many a person validated, how many no tool covers. Raises on a
    database error."""
    settings = rob_settings(scenario_id)
    rows = _candidate_rows(scenario_id)
    out = {"n_studies": len(rows), "n_with_tool": 0, "n_no_tool": 0, "n_proposed": 0,
           "n_validated": 0, "n_pending": 0, "n_given_up": 0, "by_tool": {}}
    for r in rows:
        chosen = (r.get("stored_tool") or tool_for_article(r, settings)["tool"])
        if not chosen:
            out["n_no_tool"] += 1
            continue
        out["n_with_tool"] += 1
        out["by_tool"][chosen] = out["by_tool"].get(chosen, 0) + 1
        status = r.get("stored_status")
        if status == "validated":
            out["n_validated"] += 1
        elif status == "proposed":
            out["n_proposed"] += 1
        elif int(r.get("attempts") or 0) >= ROB_MAX_ATTEMPTS:
            out["n_given_up"] += 1
        else:
            out["n_pending"] += 1
    return out


def _pending_rows(scenario_id: str) -> list[dict[str, Any]]:
    """The studies a pass has to read: a tool covers them, nothing is stored yet, and their
    attempts are not spent. A row a person touched is never in this list."""
    settings = rob_settings(scenario_id)
    out = []
    for r in _candidate_rows(scenario_id):
        if r.get("stored_status") or int(r.get("attempts") or 0) >= ROB_MAX_ATTEMPTS:
            continue
        chosen = tool_for_article(r, settings)
        if not chosen["tool"]:
            continue
        out.append(r | {"tool": chosen["tool"], "design_key": chosen["design"],
                        "question_kind": chosen["question_kind"]})
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Reading and writing one appraisal
# ─────────────────────────────────────────────────────────────────────────────
def load_assessment(scenario_id: str, document_id: int) -> dict[str, Any] | None:
    with engine.connect() as conn:
        row = conn.execute(text("SELECT * FROM risk_of_bias WHERE scenario_id = :s AND document_id = :d"),
                           {"s": scenario_id, "d": int(document_id)}).mappings().first()
    return dict(row) if row else None


def _count_attempt(scenario_id: str, document_id: int, tool_key: str, design: str, kind: str) -> None:
    """An unusable answer is counted on the row, so three of them stop the study being asked
    again until someone clicks for it. Never raises."""
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO risk_of_bias (scenario_id, document_id, tool, design, question_kind,
                                          status, attempts)
                VALUES (:s, :d, :t, :g, :k, 'unread', 1)
                ON CONFLICT (scenario_id, document_id) DO UPDATE
                SET attempts = risk_of_bias.attempts + 1
                WHERE risk_of_bias.status NOT IN ('proposed', 'validated')
            """), {"s": scenario_id, "d": int(document_id), "t": tool_key, "g": design, "k": kind})
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"risk of bias attempt {scenario_id}/{document_id}: {e}")


def store_proposal(scenario_id: str, document_id: int, tool_key: str, design: str, kind: str,
                   parsed: dict[str, Any], source: str) -> None:
    """Write what the model proposed, and ONLY where no person has touched the row: a pass
    never rewrites a judgement. The overall judgement is computed from the domains."""
    computed = overall_judgement(tool_key, {k: v.get("judgement") for k, v in parsed["domains"].items()},
                                 parsed["answers"])
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO risk_of_bias (scenario_id, document_id, tool, design, question_kind, answers,
                                      domains, overall, overall_rule, status, source, attempts,
                                      proposed_by, proposed_at)
            VALUES (:s, :d, :t, :g, :k, CAST(:a AS jsonb), CAST(:dm AS jsonb), :o, :rule, 'proposed',
                    :src, 0, 'model', NOW())
            ON CONFLICT (scenario_id, document_id) DO UPDATE
            SET tool = EXCLUDED.tool, design = EXCLUDED.design, question_kind = EXCLUDED.question_kind,
                answers = EXCLUDED.answers, domains = EXCLUDED.domains, overall = EXCLUDED.overall,
                overall_rule = EXCLUDED.overall_rule, status = 'proposed', source = EXCLUDED.source,
                proposed_by = 'model', proposed_at = NOW()
            WHERE risk_of_bias.status <> 'validated'
        """), {"s": scenario_id, "d": int(document_id), "t": tool_key, "g": design, "k": kind,
               "a": json.dumps(parsed["answers"], ensure_ascii=False),
               "dm": json.dumps(parsed["domains"], ensure_ascii=False),
               "o": computed.get("overall"), "rule": computed.get("rule_en"), "src": source})


def assessment_view(row: dict[str, Any] | None, lang: str = "en") -> dict[str, Any] | None:
    """One appraisal as the panel reads it: the stored answers and domains, the judgement the
    tool's algorithm gives for them NOW (so a reviewer's change is reflected at once), the rule
    it applied, and the human override beside it, never in its place. PURE."""
    if not row:
        return None
    tool_key = str(row.get("tool") or "")
    answers = row.get("answers") if isinstance(row.get("answers"), dict) else {}
    domains = row.get("domains") if isinstance(row.get("domains"), dict) else {}
    computed = overall_judgement(tool_key, {k: (v or {}).get("judgement") for k, v in domains.items()}, answers)
    fr = str(lang).lower().startswith("fr")
    return {
        "article_id": row.get("document_id"), "tool": tool_key, "design": row.get("design"),
        "question_kind": row.get("question_kind"), "status": row.get("status"),
        "source": row.get("source"), "answers": answers, "domains": domains,
        "computed": {k: v for k, v in computed.items() if not k.startswith("rule_")}
        | {"rule": computed.get("rule_fr") if fr else computed.get("rule_en")},
        "override": row.get("override"), "override_reason": row.get("override_reason"),
        "overall": row.get("override") or computed.get("overall"),
        "overall_is_override": bool(row.get("override")),
        "proposed_by": row.get("proposed_by"), "proposed_at": row.get("proposed_at"),
        "reviewed_by": row.get("reviewed_by"), "reviewed_at": row.get("reviewed_at"),
    }


def apply_review(row: dict[str, Any] | None, tool_key: str, payload: dict[str, Any],
                 by: str) -> dict[str, Any]:
    """What a reviewer's edit makes of a row: the answers and the domain judgements they
    changed (each marked as theirs), their override of the overall judgement with its reason,
    and the overall judgement recomputed from the domains. PURE: no database.

    Raises TwoLanguageError on an answer, a judgement or an override the tool does not know:
    a judgement outside the tool's own scale is not a judgement."""
    if not tool(tool_key):
        raise TwoLanguageError(f"{tool_key} is not a tool of this app", f"{tool_key} n'est pas un outil de cette application")
    answers = dict((row or {}).get("answers") or {})
    domains = dict((row or {}).get("domains") or {})
    known_q = set(question_keys(tool_key))
    for dkey, qs in (payload.get("answers") or {}).items():
        if not isinstance(qs, dict):
            continue
        kept = dict(answers.get(dkey) or {})
        for qkey, value in qs.items():
            if (dkey, qkey) not in known_q:
                raise TwoLanguageError(f"{dkey}.{qkey} is not a question of {tool_key}",
                                       f"{dkey}.{qkey} n'est pas une question de {tool_key}")
            value = value if isinstance(value, dict) else {"answer": value}
            answer = str(value.get("answer") or "").strip().lower()
            if not valid_answer(tool_key, answer):
                raise TwoLanguageError(f"{answer or 'an empty answer'} is not an answer of {tool_key}",
                                       f"{answer or 'une réponse vide'} n'est pas une réponse de {tool_key}")
            before = dict(kept.get(qkey) or {})
            quote = _clean(value.get("quote", before.get("quote")), QUOTE_CHARS)
            kept[qkey] = {
                "answer": answer,
                "justification": _clean(value.get("justification", before.get("justification")), JUSTIFICATION_CHARS),
                "quote": quote,
                # A quote the reviewer wrote or kept is theirs: the check belonged to the model's
                # reading, and is carried only while the quote itself has not changed.
                "quote_verified": bool(before.get("quote_verified")) if quote == before.get("quote") else None,
                "by": by, "was": before.get("answer") if before.get("answer") != answer else before.get("was"),
            }
        answers[dkey] = kept
    for dkey, value in (payload.get("domains") or {}).items():
        if dkey not in domain_keys(tool_key):
            raise TwoLanguageError(f"{dkey} is not a domain of {tool_key}", f"{dkey} n'est pas un domaine de {tool_key}")
        value = value if isinstance(value, dict) else {"judgement": value}
        judgement = str(value.get("judgement") or "").strip().lower()
        if not valid_judgement(tool_key, judgement):
            raise TwoLanguageError(f"{judgement or 'an empty judgement'} is not a judgement of {tool_key}",
                                   f"{judgement or 'un jugement vide'} n'est pas un jugement de {tool_key}")
        before = dict(domains.get(dkey) or {})
        domains[dkey] = {"judgement": judgement,
                         "justification": _clean(value.get("justification", before.get("justification")),
                                                 JUSTIFICATION_CHARS),
                         "by": by, "validated": True,
                         "was": before.get("judgement") if before.get("judgement") != judgement else before.get("was")}
    computed = overall_judgement(tool_key, {k: (v or {}).get("judgement") for k, v in domains.items()}, answers)
    override = payload.get("override", (row or {}).get("override"))
    override = str(override).strip().lower() if override not in (None, "") else None
    if override is not None and not valid_judgement(tool_key, override):
        raise TwoLanguageError(f"{override} is not a judgement of {tool_key}",
                               f"{override} n'est pas un jugement de {tool_key}")
    reason = _clean(payload.get("override_reason", (row or {}).get("override_reason")), JUSTIFICATION_CHARS)
    if override and not reason:
        raise TwoLanguageError("an overall judgement that differs from the tool's needs its reason",
                               "un jugement global qui diffère de celui de l'outil doit dire pourquoi")
    return {"answers": answers, "domains": domains, "overall": computed.get("overall"),
            "overall_rule": computed.get("rule_en"), "override": override,
            "override_reason": reason or None, "status": "validated", "reviewed_by": by}


def save_review(scenario_id: str, document_id: int, tool_key: str, payload: dict[str, Any],
                by: str) -> dict[str, Any]:
    """Store a reviewer's judgement. The row is created when the reviewer judges a study the
    model has not read."""
    row = load_assessment(scenario_id, document_id)
    out = apply_review(row, tool_key, payload, by)
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO risk_of_bias (scenario_id, document_id, tool, design, question_kind, answers,
                                      domains, overall, overall_rule, override, override_reason,
                                      status, reviewed_by, reviewed_at)
            VALUES (:s, :d, :t, :g, :k, CAST(:a AS jsonb), CAST(:dm AS jsonb), :o, :rule, :ov, :ovr,
                    'validated', :by, NOW())
            ON CONFLICT (scenario_id, document_id) DO UPDATE
            SET tool = EXCLUDED.tool, answers = EXCLUDED.answers, domains = EXCLUDED.domains,
                overall = EXCLUDED.overall, overall_rule = EXCLUDED.overall_rule,
                override = EXCLUDED.override, override_reason = EXCLUDED.override_reason,
                status = 'validated', reviewed_by = EXCLUDED.reviewed_by, reviewed_at = NOW()
        """), {"s": scenario_id, "d": int(document_id), "t": tool_key,
               "g": (row or {}).get("design") or payload.get("design"),
               "k": (row or {}).get("question_kind") or payload.get("question_kind"),
               "a": json.dumps(out["answers"], ensure_ascii=False),
               "dm": json.dumps(out["domains"], ensure_ascii=False),
               "o": out["overall"], "rule": out["overall_rule"], "ov": out["override"],
               "ovr": out["override_reason"], "by": by})
    return assessment_view(load_assessment(scenario_id, document_id), request_lang())


def reset_assessment(scenario_id: str, document_id: int) -> None:
    """Forget an appraisal so the study can be read again. Only a person asks for this."""
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM risk_of_bias WHERE scenario_id = :s AND document_id = :d"),
                     {"s": scenario_id, "d": int(document_id)})


# ─────────────────────────────────────────────────────────────────────────────
# The pass
# ─────────────────────────────────────────────────────────────────────────────
def _job_view(scenario_id: str) -> dict[str, Any]:
    with _rob_lock:
        job = dict(_rob_jobs.get(scenario_id) or {})
    return {"running": bool(job.get("running")),
            "job": ({k: job.get(k, 0) for k in ("total", "done", "failed", "transient", "skipped")}
                    | {"paused": job.get("paused")}) if job else None,
            "error": job.get("error")}


def _rob_client():
    from llm_usage import MeteredOpenAI as _OAI
    return _OAI(timeout=120.0, purpose="risk_of_bias", background=True)


def _claim_rob(scenario_id: str) -> bool:
    with _rob_lock:
        if _rob_jobs.get(scenario_id, {}).get("running"):
            return False
        _rob_jobs[scenario_id] = {"running": True, "started_at": time.time(), "total": 0, "done": 0,
                                  "failed": 0, "transient": 0, "skipped": 0, "paused": None}
        return True


def _release_rob(scenario_id: str, error: str | None = None) -> None:
    with _rob_lock:
        job = _rob_jobs.setdefault(scenario_id, {})
        job["running"] = False
        if error:
            job["error"] = error[:300]


def _read_studies(scenario_id: str, max_articles: int = 0) -> dict[str, Any]:
    """The pass itself, the scenario already claimed. Reads EVERY study awaiting an appraisal."""
    rows = _pending_rows(scenario_id)
    cap = int(max_articles or ROB_MAX_ARTICLES or 0)
    if cap > 0:
        rows = rows[:cap]
    with _rob_lock:
        _rob_jobs[scenario_id].update({"total": len(rows), "done": 0, "failed": 0, "transient": 0,
                                       "skipped": 0, "paused": None})
    if not rows:
        return {"total": 0, "done": 0, "failed": 0, "paused": None}
    watch = ProviderWatch(cooldown=_openai_pause_reason)
    if watch.preflight("risk_of_bias"):
        with _rob_lock:
            _rob_jobs[scenario_id]["paused"] = watch.reason
            _rob_jobs[scenario_id]["skipped"] = len(rows)
        logger.warning(f"risk of bias {scenario_id}: no call made, {watch.reason}")
        return {"total": len(rows), "done": 0, "failed": 0, "paused": watch.reason}
    client = _rob_client()

    def _work(row: dict[str, Any]) -> str:
        aid = int(row["id"])
        if watch.stopped():
            return "skipped"
        try:
            chunks = None
            if row.get("has_chunk"):
                with engine.connect() as conn:
                    chunks = pico_fulltext_chunks(conn, aid)
            if len((row.get("abstract") or "").strip()) < 50 and not chunks:
                raise PicoUnreadable("neither an abstract nor a full text to read",
                                     "ni résumé ni texte intégral à lire")
            parsed, source = assess_one(client, row["tool"], row.get("title"), row.get("abstract"),
                                        chunks, label=f"risk of bias {aid}")
        except PicoUnreadable as e:
            watch.success()
            logger.warning(f"risk of bias article {aid}: {e}")
            _count_attempt(scenario_id, aid, row["tool"], row.get("design_key") or "", row.get("question_kind") or "")
            return "failed"
        except Exception as e:                               # noqa: BLE001
            if is_transient_llm_error(e):
                watch.failure(e)
                _pause_after_llm_error(e)
                logger.warning(f"risk of bias article {aid}: {e} (transient: no attempt charged)")
                return "transient"
            watch.success()
            logger.warning(f"risk of bias article {aid}: {e}")
            _count_attempt(scenario_id, aid, row["tool"], row.get("design_key") or "", row.get("question_kind") or "")
            return "failed"
        watch.success()
        try:
            store_proposal(scenario_id, aid, row["tool"], row.get("design_key") or "",
                           row.get("question_kind") or "", parsed, source)
        except Exception as e:                               # noqa: BLE001
            logger.warning(f"risk of bias article {aid}: not stored ({e})")
            return "failed"
        return "done"

    with ThreadPoolExecutor(max_workers=_ROB_WORKERS) as ex:
        for outcome in ex.map(_work, rows):
            with _rob_lock:
                _rob_jobs[scenario_id][outcome] += 1
    with _rob_lock:
        if watch.reason:
            _rob_jobs[scenario_id]["paused"] = watch.reason
            logger.warning(f"risk of bias {scenario_id} paused, provider unavailable: {watch.reason}")
        job = _rob_jobs[scenario_id]
        return {k: job[k] for k in ("total", "done", "failed")} | {"paused": job.get("paused")}


def _pass(scenario_id: str, max_articles: int, persist: str | None) -> dict[str, Any]:
    try:
        out = _read_studies(scenario_id, max_articles)
    except Exception as e:
        _release_rob(scenario_id, str(e))
        if persist:
            _settle_rob_request(scenario_id, {"done": 0, "paused": None, "error": str(e)})
        raise
    _release_rob(scenario_id)
    if persist:
        _settle_rob_request(scenario_id, out)
    return out


def start_rob_pass(scenario_id: str, max_articles: int = 0, persist: str | None = None) -> dict[str, Any]:
    """The pass in the background, one at a time per scenario. `persist` keeps the request on
    the scenario and carries it to its end, as the extraction and the study card do."""
    persist = persist if persist in ("new", "resume") and not (max_articles or ROB_MAX_ARTICLES) else None
    if not os.getenv("OPENAI_API_KEY"):
        return {"status": "no_llm"}
    if persist == "new":
        _record_rob_request(scenario_id)
    if not _claim_rob(scenario_id):
        return {"status": "running"}

    def _run():
        try:
            _pass(scenario_id, max_articles, persist)
        except Exception as e:                               # noqa: BLE001
            logger.warning(f"risk of bias {scenario_id}: {e}")

    threading.Thread(target=_run, daemon=True, name=f"risk-of-bias-{scenario_id}").start()
    return {"status": "started"}


# ── The request, carried to its end ───────────────────────────────────────────
def _load_rob_request(scenario_id: str) -> dict | None:
    try:
        with engine.connect() as conn:
            rec = conn.execute(text("SELECT rob_request FROM scenario_settings WHERE scenario_id = :sid"),
                               {"sid": scenario_id}).scalar()
        return rec if isinstance(rec, dict) else None
    except Exception as e:                                   # noqa: BLE001 - read as none
        logger.warning(f"risk of bias request {scenario_id}: unreadable ({e})")
        return None


def _store_rob_request(scenario_id: str, rec: dict | None) -> None:
    try:
        with engine.begin() as conn:
            if rec is None:
                conn.execute(text("UPDATE scenario_settings SET rob_request = NULL WHERE scenario_id = :sid"),
                             {"sid": scenario_id})
            else:
                conn.execute(text(
                    "INSERT INTO scenario_settings (scenario_id, rob_request) VALUES (:sid, CAST(:j AS jsonb)) "
                    "ON CONFLICT (scenario_id) DO UPDATE SET rob_request = EXCLUDED.rob_request"),
                    {"sid": scenario_id, "j": json.dumps(rec, ensure_ascii=False, default=str)})
    except Exception as e:                                   # noqa: BLE001 - never blocking
        logger.warning(f"risk of bias request {scenario_id}: not written ({e})")


def _record_rob_request(scenario_id: str) -> None:
    _store_rob_request(scenario_id, {"requested_at": _rob_now().isoformat(), "resumes": 0, "stop": None,
                                 "reason": None, "gave_up": False, "resume_at": None})


def _settle_rob_request(scenario_id: str, out: dict[str, Any]) -> None:
    """Cleared when every study has been read; otherwise kept, with why the pass stopped, what
    is left and when it resumes. Never raises."""
    try:
        rec = _load_rob_request(scenario_id)
        if rec is None:
            return
        remaining = rob_counts(scenario_id)["n_pending"]
        if remaining <= 0:
            _store_rob_request(scenario_id, None)
            logger.info(f"risk of bias {scenario_id}: request complete, every study read")
            return
        from .extraction import _STOPS_THAT_LIFT, EXTRACTION_MAX_RESUMES, _resume_at, _stop_of
        done = int(out.get("done") or 0)
        stop = _stop_of(out.get("paused"), None, out.get("error"))
        resumes = 0 if done > 0 else int(rec.get("resumes") or 0)
        gave_up = done <= 0 and resumes >= EXTRACTION_MAX_RESUMES and stop not in _STOPS_THAT_LIFT
        rec.update({"stop": stop, "reason": str(out.get("paused") or out.get("error") or "")[:300] or None,
                    "remaining": remaining, "resumes": resumes, "gave_up": gave_up,
                    "resume_at": None if gave_up else _resume_at(stop, resumes),
                    "stopped_at": _rob_now().isoformat()})
        _store_rob_request(scenario_id, rec)
        logger.info(f"risk of bias {scenario_id}: {remaining} studies left ({stop}); "
                    + ("gave up resuming by itself" if gave_up else f"resumes at {rec['resume_at'] or 'the next look'}"))
    except Exception as e:                                   # noqa: BLE001 - the pass is over
        logger.warning(f"risk of bias {scenario_id}: request not settled ({e})")


def rob_request_view(rec: dict | None) -> dict | None:
    if not isinstance(rec, dict):
        return None
    return {"requested_at": rec.get("requested_at"), "stop": rec.get("stop"), "reason": rec.get("reason"),
            "resume_at": rec.get("resume_at"), "remaining": rec.get("remaining"),
            "resumes": int(rec.get("resumes") or 0), "gave_up": bool(rec.get("gave_up"))}


def resume_requested_rob_passes(force: bool = False) -> dict[str, int]:
    """Start again the requests a pass left unfinished, as the study card does. Never raises."""
    out = {"requests": 0, "started": 0, "waiting": 0, "cleared": 0}
    if not force and time.time() - _rob_resume_last[0] < ROB_RESUME_EVERY_S:
        return out
    _rob_resume_last[0] = time.time()
    if not os.getenv("OPENAI_API_KEY"):
        return out
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT scenario_id, rob_request FROM scenario_settings "
                                     "WHERE rob_request IS NOT NULL")).all()
    except Exception as e:                                   # noqa: BLE001 - the next look
        logger.warning(f"resume_requested_rob_passes: {e}")
        return out
    from .extraction import _request_when, _resume_at, _stop_of
    now = _rob_now()
    for sid, rec in rows:
        sid = str(sid)
        if not isinstance(rec, dict) or rec.get("gave_up"):
            continue
        out["requests"] += 1
        if _job_view(sid)["running"]:
            continue
        due = _request_when(rec.get("resume_at"))
        if due is not None and due > now:
            out["waiting"] += 1
            continue
        try:
            _get_user_scenario_or_404(sid)
        except HTTPException:
            _store_rob_request(sid, None)
            out["cleared"] += 1
            continue
        except Exception as e:                               # noqa: BLE001 - the next look
            logger.warning(f"resume_requested_rob_passes {sid}: {e}")
            continue
        try:
            probe = ProviderWatch(cooldown=_openai_pause_reason)
            if probe.preflight("risk_of_bias"):
                rec.update({"stop": _stop_of(probe.reason), "reason": str(probe.reason)[:300]})
                rec["resume_at"] = _resume_at(rec["stop"], int(rec.get("resumes") or 0))
                _store_rob_request(sid, rec)
                out["waiting"] += 1
                continue
            rec["resumes"] = int(rec.get("resumes") or 0) + 1
            _store_rob_request(sid, rec)
            if start_rob_pass(sid, persist="resume").get("status") == "started":
                out["started"] += 1
                logger.info(f"risk of bias {sid}: request resumed ({rec.get('remaining')} left)")
            else:
                out["waiting"] += 1
        except Exception as e:                               # noqa: BLE001 - one scenario never stops the others
            logger.warning(f"resume_requested_rob_passes {sid}: {e}")
    return out


# ─────────────────────────────────────────────────────────────────────────────
# What the page reads
# ─────────────────────────────────────────────────────────────────────────────
def rob_view(scenario_id: str, lang: str = "en") -> dict[str, Any]:
    """The traffic-light table of the review: one line per study, with its tool, the judgement
    that stands and who gave it, plus the counts, the pass and the request."""
    settings = rob_settings(scenario_id)
    rows = _candidate_rows(scenario_id)
    with engine.connect() as conn:
        stored = {int(r["document_id"]): dict(r) for r in conn.execute(
            text("SELECT * FROM risk_of_bias WHERE scenario_id = :s"), {"s": scenario_id}).mappings().all()}
    studies = []
    for r in rows:
        aid = int(r["id"])
        row = stored.get(aid)
        chosen = tool_for_article(r, settings)
        view = assessment_view(row, lang) if row else None
        studies.append({
            "article_id": aid, "title": r.get("title"), "design": chosen["design"],
            "tool": (row or {}).get("tool") or chosen["tool"],
            "why": chosen["why_fr"] if str(lang).lower().startswith("fr") else chosen["why_en"],
            "status": (row or {}).get("status") or ("no_tool" if not chosen["tool"] else "pending"),
            "attempts": int((row or {}).get("attempts") or 0),
            "assessment": view,
        })
    out: dict[str, Any] = {"scenario_id": scenario_id, "settings": settings, "studies": studies}
    try:
        out |= rob_counts(scenario_id)
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"risk of bias counts {scenario_id}: {e}")
    out |= _job_view(scenario_id)
    out["request"] = rob_request_view(_load_rob_request(scenario_id))
    out["max_articles"] = ROB_MAX_ARTICLES
    out["tools"] = [tool_view(k, lang) for k in TOOLS]
    return out


def rob_summary(scenario_id: str) -> dict[str, Any]:
    """How the review's studies stand, by judgement: what the brief, the report and a
    sensitivity analysis read. Only the judgements a person validated count as judged; a
    proposal nobody has read is counted apart and never presented as an appraisal."""
    with engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(
            text("SELECT document_id, tool, status, overall, override FROM risk_of_bias WHERE scenario_id = :s"),
            {"s": scenario_id}).mappings().all()]
    out = {"n_rows": len(rows), "validated": {}, "proposed": {}, "by_tool": {},
           "article_judgement": {}, "n_validated": 0, "n_proposed": 0}
    for r in rows:
        judgement = r.get("override") or r.get("overall")
        bucket = "validated" if r.get("status") == "validated" else "proposed"
        if r.get("status") not in ("validated", "proposed"):
            continue
        out[f"n_{bucket}"] += 1
        if judgement:
            out[bucket][judgement] = out[bucket].get(judgement, 0) + 1
        out["by_tool"][r.get("tool")] = out["by_tool"].get(r.get("tool"), 0) + 1
        if bucket == "validated" and judgement:
            out["article_judgement"][int(r["document_id"])] = judgement
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Routes
# ─────────────────────────────────────────────────────────────────────────────
@app.get("/risk-of-bias/tools")
def get_rob_tools(lang: str | None = Query(None)) -> dict[str, Any]:
    """The tools, their domains and their questions: what the panel draws and what a protocol
    quotes. No scenario, no cost."""
    language = lang or request_lang()
    return {"tools": [tool_view(k, language) for k in TOOLS], "question_kinds": list(QUESTION_KINDS)}


@app.get("/user-scenarios/{scenario_id}/risk-of-bias")
def get_scenario_rob(scenario_id: str) -> dict[str, Any]:
    """The appraisal of every study of the review: the tool chosen for each, what the model
    proposed, what a reviewer judged. A read never starts the paid pass."""
    _get_user_scenario_or_404(scenario_id)
    return rob_view(scenario_id, request_lang())


@app.post("/user-scenarios/{scenario_id}/risk-of-bias/run")
def run_scenario_rob(scenario_id: str, max_articles: int = 0,
                     _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Read, in the background, EVERY study of the review a tool covers and that has no
    appraisal yet. A row a person validated is never read again by a pass."""
    _get_user_scenario_or_404(scenario_id)
    out = start_rob_pass(scenario_id, max(0, int(max_articles or 0)), persist="new")
    counts = rob_counts(scenario_id)
    return {**out, "n_studies": counts["n_studies"], "n_pending": counts["n_pending"],
            "n_no_tool": counts["n_no_tool"]}


@app.put("/user-scenarios/{scenario_id}/risk-of-bias/{article_id}")
def put_scenario_rob(scenario_id: str, article_id: int, payload: dict[str, Any], request: Request,
                     _: None = Depends(require_api_key)) -> dict[str, Any]:
    """The reviewer's judgement on one study: answers, domain judgements, and an override of
    the overall judgement with its reason. `{"reset": true}` forgets the appraisal so the study
    can be read again. `{"tool": "..."}` changes the tool, which starts the appraisal afresh."""
    _get_user_scenario_or_404(scenario_id)
    row = load_assessment(scenario_id, article_id)
    if payload.get("reset"):
        reset_assessment(scenario_id, article_id)
        return {"article_id": article_id, "assessment": None}
    wanted = str(payload.get("tool") or (row or {}).get("tool") or "").strip().lower()
    if not wanted:
        raise HTTPException(status_code=422, detail="name the tool this study is appraised with")
    if row and wanted != row.get("tool"):
        # Another tool is another set of questions: the answers of the old one do not carry.
        reset_assessment(scenario_id, article_id)
        row = None
    try:
        return {"article_id": article_id,
                "assessment": save_review(scenario_id, article_id, wanted, payload, actor_of(request))}
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None


ROB_CSV_HEADER = ("article_id", "title", "tool", "design", "status", "overall", "overall_source",
                  "override_reason", "domain", "judgement", "judged_by", "justification",
                  "question", "answer", "answer_by", "quote", "quote_found_in_text")


def rob_csv(view: dict[str, Any]) -> str:
    """The traffic-light table, one line per domain and per question, so a methods section can
    publish it. PURE."""
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(ROB_CSV_HEADER)
    for s in view.get("studies") or []:
        a = s.get("assessment") or {}
        base = [s.get("article_id"), s.get("title"), s.get("tool") or "", s.get("design") or "",
                s.get("status"), a.get("overall") or "",
                "reviewer override" if a.get("overall_is_override") else "tool algorithm",
                a.get("override_reason") or ""]
        domains = a.get("domains") or {}
        answers = a.get("answers") or {}
        if not domains and not answers:
            w.writerow([*base, "", "", "", "", "", "", "", "", ""])
            continue
        for dkey in domain_keys(str(s.get("tool") or "")):
            d = domains.get(dkey) or {}
            qs = answers.get(dkey) or {}
            if not qs:
                w.writerow([*base, dkey, d.get("judgement") or "", d.get("by") or "",
                            d.get("justification") or "", "", "", "", "", ""])
                continue
            for qkey, q in qs.items():
                w.writerow([*base, dkey, d.get("judgement") or "", d.get("by") or "",
                            d.get("justification") or "", qkey, q.get("answer") or "", q.get("by") or "",
                            q.get("quote") or "",
                            "" if q.get("quote_verified") is None else ("Y" if q.get("quote_verified") else "N")])
    return buf.getvalue()


@app.get("/user-scenarios/{scenario_id}/risk-of-bias/export")
def export_scenario_rob(scenario_id: str):
    """The whole appraisal of the review as one CSV: every study, every domain, every answer,
    its justification and its quote."""
    import re

    from fastapi.responses import Response
    _get_user_scenario_or_404(scenario_id)
    body = rob_csv(rob_view(scenario_id, request_lang()))
    return Response(content=body.encode("utf-8-sig"), media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="risk_of_bias_{re.sub(r"[^A-Za-z0-9_-]", "_", scenario_id)}.csv"',
        "Cache-Control": "no-store"})
