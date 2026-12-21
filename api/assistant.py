"""AI assistant: question answering over a scenario's relevant corpus, streamed or whole.

One retrieval and one prompt (WP-31, audit A7-02): `retrieve` finds the passages, one per
paper, behind the gate every count of the app uses, and `prompt_blocks` writes the prompt
over them and over the whole-corpus digest. `/ask/stream/filtered` (the assistant tab)
streams the answer; `/user-scenarios/{id}/rag` returns it whole.
The global `/ask` and `/ask/stream`, which no screen called and whose copies of the
pipeline had drifted, are gone.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from .core import RAG_MIN_SIMILARITY, _msg, app, caller_of, engine, logger, require_scenario_access, say
from .documents import _llm_lang_directive
from .pico_map import ARTICLES_ARE_DATA, delimited
from .scenario_store import (
    DEFAULT_SIMILARITY_THRESHOLD,
    _get_scenario_threshold,
    _get_user_scenario_or_404,
    has_abstract_sql,
    has_fulltext_chunk_sql,
    relevant_gate_sql,
    screening_status_sql,
)
from llm_usage import model_for as _model

#: Le plafond d'une réponse de l'assistant de scénario. 1 500 (1 200 sans flux) coupait les
#: réponses structurées qui citent une vingtaine d'articles, et rien ne le disait : le flux
#: envoyait `done` et l'interface archivait la réponse coupée comme complète.
_ANSWER_MAX_TOKENS = 3000


def _nearest_per_paper_sql(*, select: str, join: str, where: str, included_first: bool,
                           screen: str = "NULL") -> str:
    """The `top_k` papers nearest to a question, ONE passage each (the closest), as one
    statement. `select` names the columns to return from `c` (the passage) and `d` (the
    paper); the statement adds `screening_status`, `similarity` and `distance`.

    The scan was `DISTINCT ON (d.id)` over every passage of every relevant paper carrying its
    text, so the sort that keeps one passage per paper moved the content of every passage
    (audit A7-05). The passages are now ranked on their id and distance alone, a paper whose
    closest passage is below the floor of `RAG_MIN_SIMILARITY` (the floor the deleted
    `/ask/stream` already applied) is left out, and the text is read for the `top_k` winners
    only. Same passage per paper, same papers, same order."""
    order = ("CASE WHEN {t}screening_status = 'included' THEN 0 ELSE 1 END, {t}distance"
             if included_first else "{t}distance")
    return f"""
        WITH best AS (
            SELECT DISTINCT ON (d.id)
                   c.id AS chunk_id, d.id AS doc_id, {screen} AS screening_status,
                   (c.embedding <=> CAST(:emb AS vector)) AS distance
            FROM document_chunk c
            JOIN literature_document d ON d.id = c.document_id
            {join}
            WHERE c.embedding IS NOT NULL
              {where}
            ORDER BY d.id, c.embedding <=> CAST(:emb AS vector)
        ), top AS (
            -- The floor applies to each paper's closest passage: a paper whose closest one
            -- is below it has no passage above it. Written here and not in the scan, where
            -- the planner would compute the distance of every passage of the library before
            -- the join that keeps the relevant ones.
            SELECT * FROM best WHERE distance <= :max_dist ORDER BY {order.format(t='')} LIMIT :top_k
        )
        SELECT {select}, top.screening_status,
               1 - top.distance AS similarity, top.distance
        FROM top
        JOIN document_chunk c ON c.id = top.chunk_id
        JOIN literature_document d ON d.id = top.doc_id
        ORDER BY {order.format(t='top.')}
    """


def _scenario_digest_blocks(scenario_id: str, threshold: float) -> tuple[dict, str]:
    """The corpus digest of a scenario and the block the assistant's prompt carries: the
    digest, the structured extraction, the thematic groups.

    The two digests are kept per state of the corpus (`digest.memo_digest`): every question
    recomputed a dozen aggregates over the whole relevant subset before its first token
    (audit A7-05). Returns (corpus digest, block)."""
    from .clustering import clusters_to_prompt
    from .digest import corpus_digest, corpus_state, digest_to_prompt, memo_digest, state_profile
    from .extraction import extraction_digest, extraction_to_prompt
    from .scenario_store import PROFILE_ONE_HEALTH
    state = corpus_state(scenario_id)
    digest = memo_digest("corpus", scenario_id, threshold, state,
                         lambda: corpus_digest(scenario_id, threshold))
    block = digest_to_prompt(digest)
    # Ce que l'extraction structuree a trouve (sexe, age, CAP, EPI...), compte sur TOUS
    # les articles pertinents deja extraits, avec son denominateur.
    # Not for a generic review (scenario_store, PROFILES): the One Health template is not its own.
    # Its profile comes with the state, read in the same statement.
    extraction = (extraction_to_prompt(memo_digest("extraction", scenario_id, threshold, state,
                                                   lambda: extraction_digest(scenario_id, threshold)))
                  if state_profile(scenario_id, state) == PROFILE_ONE_HEALTH else "")
    if extraction:
        block = f"{block}\n\n{extraction}" if block else extraction
    # Les groupes thematiques, par leur nom et leur taille : sans eux une question sur un
    # groupe n'avait rien sur quoi s'appuyer et etait declinee, ce qui se lit comme un refus
    # alors que c'est un contexte absent.
    clusters = clusters_to_prompt(scenario_id)
    if clusters:
        block = f"{block}\n\n{clusters}" if block else clusters
    return digest, block


def _cut_event(max_tokens: int) -> str:
    """L'événement SSE qui précède `done` quand la réponse a atteint son plafond : distinct
    d'une erreur (la réponse est là, elle est incomplète) et de `done` (qui la dit finie)."""
    import json as _json
    return ("event: cut\ndata: "
            + _json.dumps({"cut": True, "reason": "length", "max_tokens": max_tokens}) + "\n\n")


async def _answer_events(stream, max_tokens: int, label: str = ""):
    """Les événements SSE d'une réponse en flux : un `data` par morceau de texte, puis
    `cut` si le flux s'est arrêté sur son plafond. Le dernier morceau dit pourquoi il
    s'arrête (`finish_reason`) ; il n'était jamais lu, et une réponse coupée se terminait
    par `done` comme une autre."""
    import json as _json
    finish_reason = None
    async for chunk in stream:
        if not getattr(chunk, "choices", None):
            continue
        choice = chunk.choices[0]
        finish_reason = getattr(choice, "finish_reason", None) or finish_reason
        delta = getattr(choice, "delta", None)
        if delta is not None and getattr(delta, "content", None):
            yield f"data: {_json.dumps({'token': delta.content})}\n\n"
    if finish_reason == "length":
        logger.warning(f"{label or 'RAG stream'}: réponse coupée à {max_tokens} jetons.")
        yield _cut_event(max_tokens)


class AskIn(BaseModel):
    """Le corps de la réponse non diffusée (`/rag`). Ses `filters` ne servaient qu'à la
    route globale `/ask`, supprimée (WP-31) : un client qui en envoie encore les voit ignorés."""
    question: str = Field(..., min_length=3, max_length=2000)  # Limite d'entrée RAG (H-5)
    project_context: str | None = None
    lang: str | None = None


class StreamAskIn(AskIn):
    """Le corps de la route en flux : la question bornée d'`AskIn`, le scénario, et un
    `top_k` borné.

    Les routes en flux prenaient un `dict` nu et ne coupaient que l'entrée de l'embedding à
    2 000 caractères : la question entière partait dans le prompt du chat en jetons
    d'entrée, et chaque route bornait `top_k` à la main. Un seul contrat, dit une fois,
    refusé par un 422 avant tout appel de modèle."""
    scenario_id: str | None = Field(None, max_length=80)
    top_k: int | None = Field(None, ge=1, le=40)


_ERROR_TEXT = {
    "budget_exhausted": ("Le budget quotidien de l'assistant est atteint : réessayez demain.",
                         "The assistant's daily budget is spent: try again tomorrow."),
    "llm_disabled": ("L'assistant est désactivé sur ce serveur.",
                     "The assistant is switched off on this server."),
    "model_unavailable": ("Le modèle est momentanément indisponible : réessayez dans un instant.",
                          "The model is temporarily unavailable: try again in a moment."),
    "declined": ("Le modèle a décliné cette question (filtre de sécurité du fournisseur) : "
                 "reformulez-la.",
                 "The model declined this question (the provider's safety filter): rephrase it."),
}


def _error_payload(e: BaseException) -> dict[str, str]:
    """Ce qu'un client apprend d'un appel de modèle en échec : un code fixe, jamais le texte
    du fournisseur.

    Ses erreurs portent l'organisation, le modèle, des identifiants de requête et le libellé
    de sa page de quota ; `LLMCallBlocked` porte les chiffres du budget. Tout cela partait à
    n'importe quel client, dans la réponse ou dans l'événement SSE d'erreur. Le détail va
    dans le journal, où il a sa place.

    Une réponse que le modèle a déclinée (Claude, `stop_reason` « refusal ») a son code :
    « indisponible, réessayez » n'aurait pas été vrai, la même question serait déclinée de même.
    En flux, l'erreur arrive après les morceaux déjà envoyés : `event: error` au lieu de `done`,
    et le client n'archive pas ce début de réponse comme une réponse finie."""
    from llm_usage import LLMCallBlocked, LLMProviderDeclined
    if isinstance(e, LLMCallBlocked):
        return {"error": "budget_exhausted" if "budget" in str(e).lower() else "llm_disabled"}
    if isinstance(e, LLMProviderDeclined):
        return {"error": "declined"}
    return {"error": "model_unavailable"}


def _error_text(e: BaseException, lang: str | None) -> str:
    """Le même échec en une phrase, pour les réponses sans flux, dans la langue de l'interface."""
    fr, en = _ERROR_TEXT[_error_payload(e)["error"]]
    return _msg(lang, fr, en)

# ─────────────────────────────────────────────────────────────────────────────
# One retrieval, one prompt (WP-31, audit A7-02)
# ─────────────────────────────────────────────────────────────────────────────
#: Les articles que la réponse non diffusée reproduit : autant que le défaut du flux.
_RAG_TOP_K = 24

#: Ce qu'une question rapatrie de chaque article : le passage le plus proche, et ce que la
#: liste des sources montre de l'article.
_RETRIEVED_COLUMNS = ("c.content, d.title, d.year, d.doi, d.authors, d.id AS doc_id, "
                      "d.url, d.source, d.journal")


@dataclass
class Retrieval:
    """What `retrieve` found for a question: one passage per paper (`rows`), the papers a
    reviewer included first and then the nearest, and what the client is shown of each
    (`sources`), in the same order. `embedded` is False when the question could not be
    embedded: the stream then says the search is unavailable, not that nothing is relevant."""
    rows: list[dict[str, Any]] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    embedded: bool = False


def _embedding_literal(question: str, purpose: str) -> str | None:
    """The question as a pgvector literal, or None when the embedding failed (no key, an
    outage, a quota). `purpose` keeps the line of the usage table each route had."""
    from llm_usage import MeteredOpenAI
    try:
        client = MeteredOpenAI(timeout=90.0, purpose=purpose)
        vector = client.embeddings.create(model=_model("embedding"), input=question[:2000]).data[0].embedding
    except Exception as e:
        logger.error(f"Embedding error in {purpose}: {e}")
        return None
    return "[" + ",".join(str(x) for x in vector) + "]"


def _scope_sql(scenario_id: str | None, project_context: str | None) -> tuple[str, str, str]:
    """(join, where, screening status) of the papers a question may draw on.

    With a scenario, the gate of the whole app (`relevant_gate_sql`: not a duplicate, not
    excluded by a reviewer of THIS scenario, at or above its threshold or included by hand),
    never a copy of it: the copies had drifted, and the assistant quoted articles a reviewer
    had excluded under a counter computed on the right subset.

    Without one, the shared library, which is nobody's review: no reviewer's decision applies
    (a decision made in one review moves no other, `scenario_store.screening_status_sql`), only
    the duplicates are left out. It read the legacy global `literature_document.screening_status`,
    which nothing has written since Migration 2: an exclusion made in a review never reached it,
    and a decision older than the migration still did. Nothing reads that column now."""
    where = " AND d.project_context = :project_context" if project_context else ""
    if scenario_id:
        join = " JOIN article_scenarios asn ON asn.document_id = d.id AND asn.scenario_id = :scenario_id "
        return (join, where + " AND " + relevant_gate_sql(doc="d", link="asn", thr=":threshold"),
                screening_status_sql("d", "asn"))
    return "", where + " AND d.is_duplicate IS NOT TRUE", "CAST(NULL AS text)"


def _lexical_per_paper_sql(*, terms: int, join: str, where: str, screen: str) -> str:
    """The papers whose title or one passage holds a word of the question, ONE passage each,
    the most recent first: the answer of the non-streamed route when the question cannot be
    embedded. `terms` parameters `:t0`, `:t1`... carry the words."""
    like = " OR ".join(f"(LOWER(COALESCE(d.title,'')) LIKE :t{i} OR LOWER(COALESCE(c.content,'')) LIKE :t{i})"
                       for i in range(terms))
    return f"""
        SELECT * FROM (
            SELECT DISTINCT ON (d.id) {_RETRIEVED_COLUMNS}, {screen} AS screening_status,
                   1.0 AS similarity, 0.0 AS distance
            FROM document_chunk c
            JOIN literature_document d ON d.id = c.document_id
            {join}
            WHERE ({like}) {where}
            ORDER BY d.id
        ) best
        ORDER BY best.year DESC NULLS LAST
        LIMIT :top_k
    """


def _source(r: dict[str, Any]) -> dict[str, Any]:
    """What the client is shown of a retrieved paper. The canonical fields the interface reads
    (`document_id`, `score`, `authors`: it showed "Pertinence: NaN%" and "undefined" when they
    were `id` and `similarity`), and whether a reviewer included it."""
    return {"document_id": r["doc_id"], "title": r["title"], "year": r["year"], "doi": r["doi"],
            "authors": r["authors"], "journal": r.get("journal"), "url": r.get("url"),
            "source": r.get("source"), "score": round(float(r["similarity"]), 3),
            "validated": r["screening_status"] == "included"}


def retrieve(scenario_id: str | None, question: str, top_k: int, *, threshold: float | None = None,
             project_context: str | None = "literev", lexical_fallback: bool = False,
             purpose: str = "assistant") -> Retrieval:
    """The `top_k` papers nearest to `question`, ONE passage each, behind the scenario's gate:
    the one retrieval of every assistant route.

    One passage per paper (`_nearest_per_paper_sql`): the context budget widens the number of
    papers an answer stands on instead of cutting three papers twelve ways. A passage below
    `RAG_MIN_SIMILARITY` does not enter, and the papers a reviewer included come first. When
    the question cannot be embedded, `lexical_fallback` (the non-streamed route) reads the
    papers whose words match it; otherwise nothing is retrieved and `embedded` says why."""
    if scenario_id and threshold is None:
        threshold = _get_scenario_threshold(scenario_id)
    join, where, screen = _scope_sql(scenario_id, project_context)
    params: dict[str, Any] = {"top_k": top_k}
    if project_context:
        params["project_context"] = project_context
    if scenario_id:
        params.update(scenario_id=scenario_id, threshold=threshold)
    emb = _embedding_literal(question, purpose)
    if emb:
        sql = _nearest_per_paper_sql(select=_RETRIEVED_COLUMNS, join=join, where=where,
                                     included_first=True, screen=screen)
        params.update(emb=emb, max_dist=1.0 - RAG_MIN_SIMILARITY)
    elif lexical_fallback:
        terms = [t for t in re.split(r"\s+", question.lower()) if t]
        if not terms:
            return Retrieval()
        sql = _lexical_per_paper_sql(terms=len(terms), join=join, where=where, screen=screen)
        params.update({f"t{i}": f"%{t}%" for i, t in enumerate(terms)})
    else:
        return Retrieval()
    with engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(text(sql), params).mappings().all()]
    return Retrieval(rows=rows, sources=[_source(r) for r in rows], embedded=bool(emb))


#: Le prompt système de l'assistant, diffusé ou non. Le même pour les deux routes : la
#: copie non diffusée avait dérivé (ses citations [SOURCE n], sa section PAR LIEU que le
#: flux n'avait pas), audit A7-02.
_ASSISTANT_SYSTEM = (
    "Tu es un assistant expert en sciences de la santé et en revue systématique de la "
    "littérature scientifique.\n"
    "Tu réponds de manière précise, factuelle et structurée.\n"
    "Base-toi exclusivement sur le contexte fourni. Si l'information n'est pas dans le "
    "contexte, dis-le clairement.\n"
    "Cite les articles pertinents par leur titre quand tu les mentionnes.\n"
    "Toute affirmation de volume ou de proportion (combien d'etudes, quelles annees, quels "
    "pays, quels devis) doit venir du bloc CORPUS COMPLET, jamais d'un comptage des extraits "
    "reproduits.\n"
    "Le bloc EXTRACTION STRUCTUREE compte les articles qui rapportent sexe, age, profession, "
    "CAP, EPI, vaccination : cite toujours son denominateur (articles extraits sur articles "
    "pertinents) et ne generalise pas aux articles non extraits. Sa section PAR LIEU croise "
    "la couverture et le lieu : une question du type \"combien d'articles europeens "
    "rapportent par sexe\" se repond avec ce chiffre, pas en comptant les extraits, et en "
    "disant \"pays NUTS\" plutot que \"UE\".\n"
    "Le bloc GROUPES THEMATIQUES donne le nom, la taille et le resume de chaque groupe : une "
    "question sur un groupe se repond avec lui, jamais par sa position dans la liste, et les "
    "articles d'un groupe ne sont pas dans le contexte.\n"
    "Chaque extrait d'article est entre <source n=\"...\"> et </source>. " + ARTICLES_ARE_DATA + "\n"
    "Ne pas utiliser de tiret cadratin (em dash)."
)


@dataclass
class PromptBlocks:
    """The two messages of an assistant call, and whether the whole-corpus digest is in them."""
    system: str
    user: str
    digest_complete: bool


def _source_block(n: int, r: dict[str, Any]) -> str:
    """One retrieved passage, delimited: its title and year (the prompt asks to cite by
    title, so the model must see them), then its text."""
    return delimited("source", f"[{n}] {r['title'] or 'Sans titre'} ({r['year'] or 'année inconnue'})\n"
                               f"{r['content']}", n=n)


def prompt_blocks(scenario_id: str | None, threshold: float, question: str, retrieval: Retrieval,
                  lang: str | None) -> PromptBlocks:
    """The prompt of every assistant route: reduce over the WHOLE relevant corpus, quote
    the retrieved passages.

    The house rule: an extraction reads all the relevant articles, never a sample. A vector
    search can reproduce only a handful, so the assistant has the shape of the brief, the
    variables and the actions: the digest (aggregated in SQL over the entire relevant
    subset, no LLM) carries the figures, with the structured extraction and the thematic
    groups (`_scenario_digest_blocks`), and the passages carry the quotations, each between
    its own tags. Without the digest it answered "most studies show..." on twelve excerpts."""
    digest_block = coverage_note = ""
    if scenario_id:
        from .digest import VERBATIM_BY_QUESTION, digest_coverage_note
        digest, digest_block = _scenario_digest_blocks(scenario_id, threshold)
        coverage_note = digest_coverage_note(digest, len(retrieval.rows), chosen_by=VERBATIM_BY_QUESTION)
    context = ("\n\n".join(_source_block(i, r) for i, r in enumerate(retrieval.rows, 1))
               or "Aucun contexte disponible.")
    user = ((f"{digest_block}\n\n" if digest_block else "")
            + "Contexte scientifique (extraits d'articles selectionnes par pertinence semantique, "
              f"un par article) :\n{context}\n\n{coverage_note}\n\nQuestion : {question}\n\n"
              "Reponds de maniere structuree et cite les sources pertinentes du contexte.")
    return PromptBlocks(system=_ASSISTANT_SYSTEM + _llm_lang_directive(lang), user=user,
                        digest_complete=bool(digest_block))


@app.post("/user-scenarios/{scenario_id}/rag")
def user_scenario_rag_assistant(scenario_id: str, payload: AskIn) -> dict[str, Any]:
    """The assistant's answer, whole: the stream's retrieval and prompt (`retrieve`,
    `prompt_blocks`), one model call, one JSON answer. Over the RELEVANT subset of the
    scenario only (at or above its threshold, or included by hand), never its whole corpus.

    When the question cannot be embedded, the papers whose words match it answer instead;
    without a model key, the sources found are listed (degraded mode)."""
    row = _get_user_scenario_or_404(scenario_id)
    lang = payload.lang
    question = payload.question.strip()
    if not question:
        return {"answer": _msg(lang, "Question vide.", "Empty question."), "sources": [],
                "scenario_id": scenario_id}
    threshold = _get_scenario_threshold(scenario_id)
    retrieval = retrieve(scenario_id, question, _RAG_TOP_K, threshold=threshold,
                         project_context=payload.project_context or "literev",
                         lexical_fallback=True, purpose="user_scenario_rag_assistant")
    sources = retrieval.sources
    if not sources:
        return {
            "answer": _msg(lang,
                           f"Aucun article trouvé dans le corpus du scénario '{row['name']}' pour cette question.",
                           f"No article of the scenario '{row['name']}' was found for this question."),
            "sources": [], "scenario_id": scenario_id,
        }

    openai_key = os.getenv("OPENAI_API_KEY")
    if not openai_key:
        return {
            "answer": _msg(lang, "[Mode dégradé]\n\nSources :\n", "[Degraded mode]\n\nSources:\n")
                      + "\n".join(f"- {s['title']} ({s['year']})" for s in sources),
            "sources": sources, "scenario_id": scenario_id,
        }

    try:
        from llm_usage import MeteredOpenAI as OpenAI
        client = OpenAI(api_key=openai_key, timeout=90.0)
        # The digest (the whole relevant corpus, in SQL) carries the figures, the passages
        # carry the quotations: the same blocks as the stream, kept per state of the corpus.
        prompt = prompt_blocks(scenario_id, threshold, question, retrieval, lang)
        response = client.chat.completions.create(
            model=_model("chat"),
            messages=[
                {"role": "system", "content": prompt.system},
                {"role": "user", "content": prompt.user},
            ],
            temperature=0.2,
            max_tokens=_ANSWER_MAX_TOKENS,
        )
        # Une réponse coupée au plafond est DITE coupée : elle se lisait comme complète.
        _cut = getattr(response.choices[0], "finish_reason", None) == "length"
        if _cut:
            logger.warning(f"RAG user_scenario {scenario_id}: réponse coupée à {_ANSWER_MAX_TOKENS} jetons.")
        return {
            "answer": response.choices[0].message.content,
            "sources": sources, "scenario_id": scenario_id, "model": "Assistant IA",
            "cut": _cut,
        }
    except Exception as e:
        logger.error(f"Erreur OpenAI RAG user_scenario {scenario_id}: {e}")
        return {"answer": _error_text(e, lang), **_error_payload(e),
                "sources": sources, "scenario_id": scenario_id}


# ─── ASSISTANT IA FILTRÉ PAR SEUIL ───────────────────────────────────────────

@app.post("/ask/stream/filtered")
async def ask_stream_filtered(payload: StreamAskIn, request: Request = None):
    """The assistant tab's answer, streamed (SSE): `meta` (what was searched and read),
    `sources`, then the tokens, then `cut` when the answer reached its ceiling, and `done`,
    or `error` instead of `done`. The retrieval and the prompt are the shared ones
    (`retrieve`, `prompt_blocks`): the papers a reviewer included come first."""
    from llm_usage import MeteredAsyncOpenAI as AsyncOpenAI

    question = payload.question.strip()
    scenario_id = payload.scenario_id or None
    # Borné par le modèle du corps (1 à 40). Depuis que la requête renvoie UN extrait par
    # article, top_k est un nombre d'ARTICLES cités, pas de morceaux : 24 par défaut au
    # lieu de 12. L'interface ne l'envoie plus (elle envoyait 12) : c'est ce défaut qui
    # s'applique.
    top_k = payload.top_k or 24
    project_context = payload.project_context or "literev"
    lang = payload.lang

    if not question:
        raise HTTPException(status_code=422, detail=_msg(lang, "question est requis", "a question is required"))

    def _before_the_stream():
        """Everything the answer needs before its first token: the access check, the counts over
        the relevant subset, the embedding call and the retrieval, the digest. All of it blocks
        (the database, a synchronous HTTP call of up to 90 s), so the route runs it in the
        thread pool: on the event loop it would freeze every other request, /health included,
        and the streams of the other answers."""
        # Le scénario du corps : une clé d'utilisateur ne lit que les siens (api/core.py).
        require_scenario_access(request, payload.scenario_id, need="review")
        # Une clé reçue par invitation interroge l'assistant DANS une revue où elle est
        # relectrice, jamais sur toute la bibliothèque : sans scénario nommé, rien ne bornait
        # ce qu'elle dépense, un lecteur compris.
        if not payload.scenario_id and caller_of(request).guest:
            raise HTTPException(status_code=403, detail=say(
                "A key made by an invitation asks the assistant inside a review it was invited to "
                "as a reviewer: name that review.",
                "Une clé reçue par invitation interroge l'assistant dans une revue où elle a été "
                "invitée en relecture : nommez cette revue."))
        # Le scénario est vérifié AVANT l'appel d'embedding : une faute de frappe dans son
        # identifiant payait l'embedding et répondait « abaissez le seuil ».
        if scenario_id:
            _get_user_scenario_or_404(scenario_id)

        threshold = _get_scenario_threshold(scenario_id) if scenario_id else DEFAULT_SIMILARITY_THRESHOLD

        # Compteurs « articles utilisés / avec texte intégral » à afficher sous la
        # réponse IA - MÊMES définitions que la vue Preuves (sous-ensemble PERTINENT du
        # scénario : ≥ seuil OU inclus). Volontairement PAS dérivés de `sources`, qui
        # sont des chunks plafonnés à top_k et ne refléteraient pas le nb d'articles.
        # Ce qu'un relecteur veut savoir sous une réponse : sur combien d'articles elle porte,
        # ce que la machine a LU de chacun (texte intégral, résumé, titre seul), combien de
        # passages ces articles représentent et combien la réponse en a pris. Les trois états
        # de lecture sont exclusifs et leur somme est le nombre d'articles pertinents : un
        # texte intégral contient déjà le titre et le résumé, il ne se compte pas deux fois.
        papers_used = 0
        papers_with_fulltext = 0
        papers_abstract_only = 0
        papers_title_only = 0
        chunks_total = 0
        if scenario_id:
            try:
                _gate = relevant_gate_sql('d', 'ars', ':thr')
                # A full text held: the stored flag the database keeps (`has_fulltext_chunk`), as
                # the readiness panel and the extraction read it, legacy `full_text` chunks
                # included; a per-row probe of document_chunk here killed parallel plans.
                _has_ft = has_fulltext_chunk_sql("d")
                _has_abs = has_abstract_sql("d")
                with engine.connect() as _cc:
                    _cnt = _cc.execute(text(f"""
                        SELECT
                            COUNT(*) FILTER (WHERE {_gate}) AS relevant,
                            COUNT(*) FILTER (WHERE {_gate} AND {_has_ft}) AS relevant_with_fulltext,
                            COUNT(*) FILTER (WHERE {_gate} AND NOT {_has_ft}
                                             AND {_has_abs}) AS relevant_abstract_only,
                            COUNT(*) FILTER (WHERE {_gate} AND NOT {_has_ft}
                                             AND NOT {_has_abs}) AS relevant_title_only
                        FROM article_scenarios ars
                        JOIN literature_document d ON d.id = ars.document_id
                        WHERE ars.scenario_id = :sid
                    """), {"sid": scenario_id, "thr": threshold}).mappings().fetchone()
                    if _cnt:
                        papers_used = int(_cnt["relevant"] or 0)
                        papers_with_fulltext = int(_cnt["relevant_with_fulltext"] or 0)
                        papers_abstract_only = int(_cnt["relevant_abstract_only"] or 0)
                        papers_title_only = int(_cnt["relevant_title_only"] or 0)
                    # Le vivier réel de la recherche vectorielle : les passages PORTEURS D'UN
                    # VECTEUR des articles pertinents. Un passage sans vecteur n'est jamais
                    # candidat, le dire autrement gonflerait le dénominateur.
                    chunks_total = int(_cc.execute(text(f"""
                        SELECT COUNT(*)
                        FROM document_chunk c
                        JOIN literature_document d ON d.id = c.document_id
                        JOIN article_scenarios ars ON ars.document_id = d.id
                                                  AND ars.scenario_id = :sid
                        WHERE c.embedding IS NOT NULL AND {_gate}
                    """), {"sid": scenario_id, "thr": threshold}).scalar() or 0)
            except Exception as _e_cnt:
                logger.warning(f"ask_stream_filtered counts {scenario_id}: {_e_cnt}")

        # La recherche et le prompt de toutes les routes de l'assistant. UN extrait par article,
        # le plus proche de la question : sans lui, les `top_k` meilleurs passages pouvaient tous
        # venir de deux ou trois articles très découpés, et la réponse reposait sur trois papiers
        # tout en s'affichant sous « 2 170 articles pertinents ». Le digest (tout le sous-ensemble
        # pertinent, en SQL) porte les chiffres, les extraits portent les citations.
        retrieval = retrieve(scenario_id, question, top_k, threshold=threshold,
                             project_context=project_context, purpose="ask_stream_filtered")
        prompt = prompt_blocks(scenario_id, threshold, question, retrieval, lang)
        counts = {"papers_used": papers_used, "papers_with_fulltext": papers_with_fulltext,
                  "papers_abstract_only": papers_abstract_only, "papers_title_only": papers_title_only,
                  "chunks_total": chunks_total}
        return threshold, counts, retrieval, prompt

    threshold, counts, retrieval, prompt = await run_in_threadpool(_before_the_stream)
    sources = retrieval.sources

    async def event_generator():
        import json as _json2
        # Méta d'abord : le sous-ensemble pertinent interrogé, et combien d'articles la
        # réponse cite RÉELLEMENT. Les deux nombres étaient confondus : l'interface
        # annonçait « 2 170 articles » sous une réponse écrite sur douze extraits.
        meta_event = ("event: meta\ndata: "
                      + _json2.dumps({"papers_used": counts["papers_used"],
                                      "papers_with_fulltext": counts["papers_with_fulltext"],
                                      # Les deux autres états de lecture, exclusifs du
                                      # premier : résumé seul, puis titre seul. Les trois
                                      # font le nombre d'articles pertinents.
                                      "papers_abstract_only": counts["papers_abstract_only"],
                                      "papers_title_only": counts["papers_title_only"],
                                      # Le nombre d'articles RAPATRIÉS pour composer la
                                      # réponse, qui n'est pas le nombre d'articles
                                      # qu'elle cite. Ce compte s'appelait
                                      # `papers_quoted` et l'interface, l'historique et
                                      # le document exporté le présentaient tous trois
                                      # comme « cités ».
                                      "papers_retrieved": len({s["document_id"] for s in sources}),
                                      # Les passages : ceux que les articles pertinents
                                      # offrent, et ceux que cette réponse a pris. La
                                      # requête en prend UN par article, donc le second
                                      # est aussi le nombre d'articles rapatriés.
                                      "chunks_total": counts["chunks_total"],
                                      "chunks_used": len(retrieval.rows),
                                      "digest_complete": prompt.digest_complete,
                                      "threshold": round(float(threshold), 2)})
                      + "\n\n")
        yield meta_event
        sources_event = f"event: sources\ndata: {_json2.dumps(sources)}\n\n"
        yield sources_event

        # Échec d'embedding (panne/quota OpenAI) → erreur honnête, ne PAS prétendre
        # que rien n'est pertinent.
        if not retrieval.embedded:
            err = _msg(lang, "Le service de recherche est momentanément indisponible "
                             "(erreur d'embedding). Merci de réessayer dans un instant.",
                       "The search service is temporarily unavailable (embedding error). "
                       "Please try again in a moment.")
            yield f"data: {_json2.dumps({'token': err})}\n\n"
            yield "event: error\ndata: {\"error\": \"embedding_unavailable\"}\n\n"
            return
        # Pas de contexte pertinent → ne pas générer de réponse non étayée.
        if not retrieval.rows:
            msg = _msg(lang, "Aucun passage pertinent (au-dessus du seuil) n'a été trouvé pour "
                             "cette question dans ce scénario. Reformulez ou abaissez le seuil.",
                       "No relevant passage (above the threshold) was found for this question "
                       "in this scenario. Rephrase it or lower the threshold.")
            yield f"data: {_json2.dumps({'token': msg})}\n\n"
            yield "event: done\ndata: {}\n\n"
            return

        try:
            async_client = AsyncOpenAI(timeout=90.0)
            stream = await async_client.chat.completions.create(
                model=_model("chat"),
                messages=[
                    {"role": "system", "content": prompt.system},
                    {"role": "user", "content": prompt.user},
                ],
                stream=True,
                temperature=0.2,
                max_tokens=_ANSWER_MAX_TOKENS,
            )
            # Une réponse coupée à son plafond est DITE coupée (`event: cut`), AVANT
            # `done` : l'interface l'affiche et l'archive avec cet avertissement.
            async for event in _answer_events(stream, _ANSWER_MAX_TOKENS,
                                              f"RAG stream (filtered) {scenario_id}"):
                yield event
        except Exception as e:
            # Même raison : une erreur n'est pas suivie de `done`, sans quoi le client
            # archive l'échec comme une réponse complète. Un code fixe pour le client,
            # le détail dans le journal (cf. _error_payload).
            logger.error(f"RAG stream (filtered): {e}", exc_info=True)
            yield f"event: error\ndata: {_json2.dumps(_error_payload(e))}\n\n"
            return

        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
