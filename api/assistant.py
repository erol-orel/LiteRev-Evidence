"""AI assistant: question answering over the corpus, streaming, scenario RAG.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import os
import re
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from .core import RAG_MIN_SIMILARITY, _msg, app, engine, logger, require_scenario_access
from .documents import _llm_lang_directive
from .scenario_store import (
    DEFAULT_SIMILARITY_THRESHOLD,
    _get_scenario_threshold,
    _get_user_scenario_or_404,
    has_abstract_sql,
    has_fulltext_chunk_sql,
    relevant_gate_sql,
    screening_status_sql,
)
from .search import _build_where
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
    closest passage is below the floor of `RAG_MIN_SIMILARITY` (the floor `/ask/stream`
    already applied) is left out, and the text is read for the `top_k` winners only. Same
    passage per paper, same papers, same order."""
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
    from .digest import corpus_digest, corpus_state, digest_to_prompt, memo_digest
    from .extraction import extraction_digest, extraction_to_prompt
    state = corpus_state(scenario_id)
    digest = memo_digest("corpus", scenario_id, threshold, state,
                         lambda: corpus_digest(scenario_id, threshold))
    block = digest_to_prompt(digest)
    # Ce que l'extraction structuree a trouve (sexe, age, CAP, EPI...), compte sur TOUS
    # les articles pertinents deja extraits, avec son denominateur.
    extraction = extraction_to_prompt(memo_digest("extraction", scenario_id, threshold, state,
                                                  lambda: extraction_digest(scenario_id, threshold)))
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
    question: str = Field(..., min_length=3, max_length=2000)  # Limite d'entrée RAG (H-5)
    project_context: str | None = None
    filters: dict[str, Any] | None = None
    lang: str | None = None


class StreamAskIn(AskIn):
    """Le corps des deux routes en flux : la question bornée d'`AskIn`, le scénario, et un
    `top_k` borné.

    Les deux routes prenaient un `dict` nu et ne coupaient que l'entrée de l'embedding à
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
# RAG Assistant /ask
# ─────────────────────────────────────────────────────────────────────────────
@app.post("/ask")
def ask_assistant(payload: AskIn, request: Request = None) -> dict[str, Any]:
    # A scenario named in the filters (`scenario_type`, its articles only): a user key reads
    # its own scenarios' membership, never another user's (api/core.py).
    require_scenario_access(request, (payload.filters or {}).get("scenario_type"))
    # 1. Rechercher les chunks pertinents dans la DB
    # On réutilise la logique de recherche textuelle mais avec un filtre projet si spécifié
    filters = payload.filters or {}
    if payload.project_context:
        filters["project_context"] = payload.project_context
    
    where_sql, where_params = _build_where(filters)
    query_terms = [t.strip() for t in re.split(r"\s+", payload.question.lower()) if t.strip()]
    
    if not query_terms:
        raise HTTPException(status_code=422, detail="Empty question")
        
    like_clauses = []
    score_clauses = []
    params = {"limit": 6, "offset": 0, **where_params}
    
    for i, term in enumerate(query_terms):
        key = f"term_{i}"
        params[key] = f"%{term}%"
        like_clauses.append(
            f"(LOWER(COALESCE(d.title, '')) LIKE :{key} OR LOWER(COALESCE(d.abstract, '')) LIKE :{key} OR LOWER(COALESCE(c.content, '')) LIKE :{key})"
        )
        score_clauses.append(
            f"((CASE WHEN LOWER(COALESCE(d.title, '')) LIKE :{key} THEN 3 ELSE 0 END) + (CASE WHEN LOWER(COALESCE(d.abstract, '')) LIKE :{key} THEN 2 ELSE 0 END) + (CASE WHEN LOWER(COALESCE(c.content, '')) LIKE :{key} THEN 1 ELSE 0 END))"
        )
        
    any_match_sql = " OR ".join(like_clauses)
    score_sql = " + ".join(score_clauses)
    
    # On utilise la recherche sémantique pgvector si la clé OpenAI est présente
    openai_key = os.getenv("OPENAI_API_KEY")
    has_vector = False
    
    if openai_key:
        try:
            from llm_usage import MeteredOpenAI as OpenAI
            client = OpenAI(api_key=openai_key, timeout=90.0)
            # Générer l'embedding de la question
            response = client.embeddings.create(
                input=[payload.question.replace("\n", " ").strip()],
                model=_model("embedding")
            )
            query_embedding = response.data[0].embedding
            has_vector = True
        except Exception as e:
            logger.error(f"Erreur lors de la génération de l'embedding pour /ask: {e}")
            
    if has_vector:
        # Recherche vectorielle pure pour le RAG. On exclut les doublons et les
        # articles écartés au screening, et on impose un plancher de similarité
        # pour ne pas répondre à partir de chunks hors-sujet (corpus mince).
        params = {"query_embedding": str(query_embedding), "limit": 6,
                  "max_dist": 1.0 - RAG_MIN_SIMILARITY, **where_params}
        sql = text(f"""
            SELECT
                d.id AS document_id,
                d.title,
                d.year,
                d.url,
                d.source,
                d.project_context,
                c.content,
                c.metadata_json,
                (1 - (c.embedding <=> CAST(:query_embedding AS vector))) AS score
            FROM document_chunk c
            JOIN literature_document d ON d.id = c.document_id
            WHERE c.embedding IS NOT NULL
              AND (d.is_duplicate IS NULL OR d.is_duplicate = FALSE)
              AND d.screening_status IS DISTINCT FROM 'excluded'
              AND (c.embedding <=> CAST(:query_embedding AS vector)) <= :max_dist
            {where_sql}
            ORDER BY c.embedding <=> CAST(:query_embedding AS vector)
            LIMIT :limit
        """)
    else:
        # Fallback textuel classique
        params = {"limit": 6, "offset": 0, **where_params}
        for i, term in enumerate(query_terms):
            key = f"term_{i}"
            params[key] = f"%{term}%"
        sql = text(f"""
            SELECT 
                d.id AS document_id,
                d.title,
                d.year,
                d.url,
                d.source,
                d.project_context,
                c.content,
                c.metadata_json,
                ({score_sql}) AS score
            FROM document_chunk c
            JOIN literature_document d ON d.id = c.document_id
            WHERE ({any_match_sql})
              AND (d.is_duplicate IS NULL OR d.is_duplicate = FALSE)
              AND d.screening_status IS DISTINCT FROM 'excluded'
            {where_sql}
            ORDER BY score DESC, d.year DESC NULLS LAST
            LIMIT :limit
        """)
    
    with engine.connect() as conn:
        rows = conn.execute(sql, params).mappings().all()
        
    if not rows:
        return {
            "answer": "Je n'ai pas trouvé d'articles ou d'évidences scientifiques dans le corpus actuel pour répondre à votre question. Veuillez élargir vos termes de recherche ou ingérer de nouveaux articles.",
            "sources": []
        }
        
    # 2. Construire le contexte pour l'API OpenAI
    context_blocks = []
    sources = []
    seen_docs = set()
    
    for i, r in enumerate(rows):
        doc_id = r["document_id"]
        # Récupérer la force des preuves si présente dans metadata_json
        meta = r["metadata_json"] or {}
        evidence_strength = meta.get("evidence_strength", "non spécifiée")
        
        context_blocks.append(
            f"--- SOURCE {i+1} ---\n"
            f"Titre: {r['title']}\n"
            f"Année: {r['year'] or 'Inconnue'}\n"
            f"Source: {r['source']}\n"
            f"Projet: {r['project_context']}\n"
            f"Force des preuves: {evidence_strength}\n"
            f"Contenu: {r['content']}\n"
        )
        
        if doc_id not in seen_docs:
            seen_docs.add(doc_id)
            sources.append({
                "document_id": doc_id,
                "title": r["title"],
                "year": r["year"],
                "url": r["url"],
                "source": r["source"],
                "project_context": r["project_context"],
                "evidence_strength": evidence_strength
            })
            
    context_str = "\n\n".join(context_blocks)
    
    # 3. Appeler l'API OpenAI (GPT-4o-mini)
    openai_key = os.getenv("OPENAI_API_KEY")
    if not openai_key:
        # Fallback si pas de clé API configurée
        lines = []
        for s in sources:
            url_str = s['url'] if s['url'] else "Pas d'URL"
            year_str = str(s['year']) if s['year'] else "N/A"
            lines.append(f"- **{s['title']}** ({year_str}) - {url_str}")
        return {
            "answer": "[Mode dégradé - Clé OpenAI manquante]\n\nVoici les sources trouvées pour répondre à votre question :\n\n" + "\n".join(lines),
            "sources": sources
        }
        
    try:
        from llm_usage import MeteredOpenAI as OpenAI
        client = OpenAI(api_key=openai_key, timeout=90.0)
        
        system_prompt = (
            "Vous êtes l'assistant scientifique expert de LiteRev-Evidence, spécialisé dans la synthèse d'évidences "
            "scientifiques (recherche clinique et santé publique).\n\n"
            "Votre tâche est de répondre à la question de l'utilisateur en vous basant STRICTEMENT sur le contexte fourni. "
            "Ne faites pas d'affirmations qui ne sont pas étayées par les sources fournies.\n\n"
            "Règles de rédaction :\n"
            "1. Soyez précis, structuré et professionnel.\n"
            "2. Citez toujours vos sources dans le texte en utilisant le format [SOURCE 1], [SOURCE 2] etc. correspondant aux blocs du contexte.\n"
            "3. Mentionnez la force des preuves (forte, modérée, faible) quand elle est pertinente pour appuyer vos conclusions.\n"
            "4. Si le contexte ne contient pas assez d'informations pour répondre, dites-le honnêtement."
        ) + _llm_lang_directive(payload.lang)

        user_prompt = (
            f"CONTEXTE :\n{context_str}\n\n"
            f"QUESTION : {payload.question}"
        )
        
        response = client.chat.completions.create(
            model=_model("chat"),
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ],
            temperature=0.2,
            max_tokens=1000
        )
        
        answer = response.choices[0].message.content
        return {
            "answer": answer,
            "sources": sources
        }
    except Exception as e:
        logger.error(f"Erreur OpenAI API: {e}")
        return {
            "answer": (f"{_error_text(e, payload.lang)}\n\n"
                       "Néanmoins, voici les sources scientifiques trouvées dans la base :"),
            **_error_payload(e),
            "sources": sources
        }

@app.post("/ask/stream")
async def ask_stream(payload: StreamAskIn, request: Request = None) -> StreamingResponse:
    """
    Version streaming (SSE) de l'endpoint /ask.
    Retourne les tokens au fur et à mesure via Server-Sent Events.
    """
    # Le scénario du corps : une clé d'utilisateur ne lit que les siens (api/core.py).
    require_scenario_access(request, payload.scenario_id)
    from llm_usage import MeteredAsyncOpenAI as AsyncOpenAI

    question = payload.question.strip()
    project_context = payload.project_context or "literev"
    scenario_id = payload.scenario_id or None
    # Borné par le modèle du corps (1 à 40) : un LIMIT géant débordait le contexte, un
    # LIMIT négatif plantait Postgres. 8 par défaut sur cette route.
    top_k = payload.top_k or 8
    lang = payload.lang

    if not question:
        raise HTTPException(status_code=422, detail="question est requis")
    # Le scénario est vérifié AVANT l'appel d'embedding : une faute de frappe dans son
    # identifiant payait l'embedding et répondait « abaissez le seuil ».
    if scenario_id:
        _get_user_scenario_or_404(scenario_id)

    # Récupérer le contexte RAG (chunks pertinents)
    try:
        from llm_usage import MeteredOpenAI as SyncOpenAI
        sync_client = SyncOpenAI(timeout=90.0)
        emb_resp = sync_client.embeddings.create(
            model=_model("embedding"),
            input=question[:2000],
        )
        q_emb = emb_resp.data[0].embedding
        emb_str = "[" + ",".join(str(x) for x in q_emb) + "]"
    except Exception as e:
        logger.error(f"Embedding error in /ask/stream: {e}")
        emb_str = None

    context_chunks = []
    sources = []
    if emb_str:
        where_extra = ""
        join_extra = ""
        # Migration 2 : quand un scénario est fourni, on JOINT article_scenarios
        # pour lire le screening PROPRE au scénario (COALESCE), comme
        # /ask/stream/filtered. Sans scénario, colonne globale.
        screen_expr = "d.screening_status"
        params_extra: dict[str, Any] = {
            "top_k": top_k, "emb": emb_str, "max_dist": 1.0 - RAG_MIN_SIMILARITY,
        }
        if project_context:
            where_extra += " AND d.project_context = :project_context"
            params_extra["project_context"] = project_context
        if scenario_id:
            # Avec un scénario, la porte est celle de toute l'app : le SEUIL comptait
            # aussi, et il était le seul ingrédient oublié ici. Sans lui, cet endpoint
            # répondait sur tout le corpus du scénario, y compris les articles que le
            # seuil met de côté, en se présentant comme filtré par scénario.
            join_extra = " JOIN article_scenarios ars ON ars.document_id = d.id AND ars.scenario_id = :scenario_id "
            screen_expr = f"{screening_status_sql('d', 'ars')}"
            where_extra += " AND " + relevant_gate_sql(doc="d", link="ars", thr=":threshold")
            params_extra["scenario_id"] = scenario_id
            params_extra["threshold"] = _get_scenario_threshold(scenario_id)
        else:
            where_extra += (" AND d.is_duplicate IS NOT TRUE"
                            f" AND {screen_expr} IS DISTINCT FROM 'excluded'")

        with engine.connect() as conn:
            # UN extrait par article (DISTINCT ON) : le budget de contexte sert à citer
            # plus d'articles, pas à découper trois fois le même.
            rows = conn.execute(text(f"""
                SELECT * FROM (
                    SELECT DISTINCT ON (d.id)
                           c.content, d.title, d.year, d.doi, d.authors, d.id AS doc_id,
                           1 - (c.embedding <=> CAST(:emb AS vector)) AS similarity,
                           (c.embedding <=> CAST(:emb AS vector)) AS distance
                    FROM document_chunk c
                    JOIN literature_document d ON d.id = c.document_id
                    {join_extra}
                    WHERE c.embedding IS NOT NULL
                      AND (c.embedding <=> CAST(:emb AS vector)) <= :max_dist
                      {where_extra}
                    ORDER BY d.id, c.embedding <=> CAST(:emb AS vector)
                ) best
                ORDER BY best.distance
                LIMIT :top_k
            """), params_extra).mappings().all()

        for i, r in enumerate(rows):
            # Inclure titre + année DANS le contexte : le prompt demande de citer
            # les articles par leur titre, donc le modèle doit les voir.
            context_chunks.append(
                f"[{i + 1}] {r['title'] or 'Sans titre'} ({r['year'] or 'année inconnue'})\n{r['content']}"
            )
            # Champs canoniques (document_id/score/authors) attendus par le front.
            sources.append({
                "document_id": r["doc_id"],
                "title": r["title"],
                "year": r["year"],
                "doi": r["doi"],
                "authors": r["authors"],
                "score": round(float(r["similarity"]), 3),
            })

    context_text = "\n\n---\n\n".join(context_chunks[:top_k]) if context_chunks else "Aucun contexte disponible."

    system_prompt = """Tu es un assistant expert en sciences de la santé et en revue systématique de la littérature scientifique.
Tu réponds de manière précise, factuelle et synthétique.
Base-toi exclusivement sur le contexte fourni. Si l'information n'est pas dans le contexte, dis-le clairement.
Cite les articles pertinents par leur titre quand tu les mentionnes.""" + _llm_lang_directive(lang)

    user_prompt = f"""Contexte scientifique (extraits d'articles) :
{context_text}

Question : {question}

Réponds de manière structurée et cite les sources pertinentes du contexte."""

    async def event_generator():
        # D'abord envoyer les sources
        import json as _json
        sources_event = f"event: sources\ndata: {_json.dumps(sources)}\n\n"
        yield sources_event

        # Échec d'embedding (panne/quota OpenAI) → NE PAS prétendre que le corpus est
        # vide (réponse trompeuse). On signale une erreur transitoire honnête.
        if emb_str is None:
            err = ("Le service de recherche est momentanément indisponible "
                   "(erreur d'embedding). Merci de réessayer dans un instant.")
            yield f"data: {_json.dumps({'token': err})}\n\n"
            yield "event: error\ndata: {\"error\": \"embedding_unavailable\"}\n\n"
            return
        # Pas de contexte récupéré → ne PAS interroger le LLM (réponse non étayée).
        if not context_chunks:
            msg = ("Aucun passage pertinent n'a été trouvé dans le corpus pour cette "
                   "question. Reformulez la question ou élargissez le corpus.")
            yield f"data: {_json.dumps({'token': msg})}\n\n"
            yield "event: done\ndata: {}\n\n"
            return

        # Puis streamer la réponse LLM
        try:
            async_client = AsyncOpenAI(timeout=90.0)
            stream = await async_client.chat.completions.create(
                model=_model("chat"),
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                stream=True,
                temperature=0.2,
                max_tokens=1200,
            )
            # Le dernier morceau d'un flux dont on demande l'usage (llm_usage) n'a pas de
            # `choices` : `_answer_events` le saute, et dit `cut` quand la réponse a
            # atteint son plafond.
            async for event in _answer_events(stream, 1200, "RAG stream"):
                yield event
        except Exception as e:
            # `return`, PAS une continuation : `event: done` suivait l'erreur, et le
            # client archive sur `done`. Une réponse en échec était donc enregistrée
            # dans l'historique comme une réponse terminée, avec les compteurs du corpus
            # attachés, et se relisait comme une réponse établie sur N articles.
            logger.error(f"RAG stream {scenario_id or ''}: {e}", exc_info=True)
            # Un code fixe pour le client, le détail dans le journal (cf. _error_payload).
            yield f"event: error\ndata: {_json.dumps(_error_payload(e))}\n\n"
            return

        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/user-scenarios/{scenario_id}/rag")
def user_scenario_rag_assistant(scenario_id: str, payload: AskIn) -> dict[str, Any]:
    """Assistant RAG pour un scénario utilisateur (délègue au RAG générique filtré)."""
    row = _get_user_scenario_or_404(scenario_id)
    # L'Assistant n'interroge que le SOUS-ENSEMBLE PERTINENT (≥ seuil sémantique
    # ou inclus manuellement), pas tout le corpus du scénario.
    eff_thr = _get_scenario_threshold(scenario_id)
    payload.filters = payload.filters or {}
    payload.filters["project_context"] = "literev"

    openai_key = os.getenv("OPENAI_API_KEY")
    query_embedding = None
    if openai_key:
        try:
            from llm_usage import MeteredOpenAI as OpenAI
            client = OpenAI(api_key=openai_key, timeout=90.0)
            response = client.embeddings.create(
                input=[payload.question.replace("\n", " ").strip()],
                model=_model("embedding")
            )
            query_embedding = response.data[0].embedding
        except Exception as e:
            logger.error(f"Erreur embedding RAG user_scenario {scenario_id}: {e}")

    gate = relevant_gate_sql(doc="d", link="ars", thr=":thr")
    with engine.connect() as conn:
        if query_embedding:
            # UN extrait par article, et 24 articles plutôt que 8 : le contexte servait
            # à découper quelques articles en profondeur au lieu d'en couvrir beaucoup.
            rows = conn.execute(text(_nearest_per_paper_sql(
                select=("d.id AS document_id, d.title, d.year, d.url, d.source, d.authors, d.journal, "
                        "d.doi, c.content, c.metadata_json, (1 - top.distance) AS score"),
                join="JOIN article_scenarios ars ON ars.document_id = d.id AND ars.scenario_id = :sid",
                where=f"AND {gate}", included_first=False)),
                {"emb": str(query_embedding), "sid": scenario_id, "thr": eff_thr, "top_k": 24,
                 "max_dist": 1.0 - RAG_MIN_SIMILARITY}).mappings().all()
        else:
            terms = [t.strip() for t in re.split(r"\s+", payload.question.lower()) if t.strip()]
            if not terms:
                return {"answer": "Question vide.", "sources": []}
            like_clauses = " OR ".join(
                f"(LOWER(COALESCE(d.title,'')) LIKE :t{i} OR LOWER(COALESCE(c.content,'')) LIKE :t{i})"
                for i in range(len(terms))
            )
            params: dict[str, Any] = {"sid": scenario_id, "thr": eff_thr}
            for i, t in enumerate(terms):
                params[f"t{i}"] = f"%{t}%"
            rows = conn.execute(text(f"""
                SELECT * FROM (
                    SELECT DISTINCT ON (d.id)
                           d.id AS document_id, d.title, d.year, d.url, d.source,
                           d.authors, d.journal, d.doi,
                           c.content, c.metadata_json, 1.0 AS score
                    FROM document_chunk c
                    JOIN literature_document d ON d.id = c.document_id
                    JOIN article_scenarios ars ON ars.document_id = d.id AND ars.scenario_id = :sid
                    WHERE ({like_clauses}) AND {gate}
                    ORDER BY d.id
                ) best
                ORDER BY best.year DESC NULLS LAST
                LIMIT 24
            """), params).mappings().all()

    if not rows:
        return {
            "answer": f"Aucun article trouvé dans le corpus du scénario '{row['name']}' pour cette question.",
            "sources": [], "scenario_id": scenario_id,
        }

    context_blocks = []
    sources = []
    seen: set = set()
    for i, r in enumerate(rows):
        doc_id = r["document_id"]
        context_blocks.append(
            f"--- SOURCE {i+1} ---\nTitre: {r['title']}\n"
            f"Auteurs: {r.get('authors','') or 'N/A'}\n"
            f"Journal: {r.get('journal','') or 'N/A'} ({r['year'] or 'N/A'})\n"
            f"DOI: {r.get('doi','') or 'N/A'}\nContenu: {r['content']}\n"
        )
        if doc_id not in seen:
            seen.add(doc_id)
            sources.append({
                "document_id": doc_id, "title": r["title"], "year": r["year"],
                "url": r["url"], "source": r["source"], "authors": r.get("authors"),
                "journal": r.get("journal"), "doi": r.get("doi"),
                "score": float(r.get("score", 0)),
            })

    context_str = "\n\n".join(context_blocks)
    if not openai_key:
        return {
            "answer": "[Mode dégradé]\n\nSources :\n" + "\n".join(f"- {s['title']} ({s['year']})" for s in sources),
            "sources": sources, "scenario_id": scenario_id,
        }

    try:
        from llm_usage import MeteredOpenAI as OpenAI
        client = OpenAI(api_key=openai_key, timeout=90.0)
        system_prompt = (
            f"Vous êtes l'assistant scientifique expert de LiteRev-Evidence pour la recherche : "
            f"**{row['name']}**.\n\n"
            "Règles de rédaction :\n"
            "1. Basez-vous STRICTEMENT sur les sources fournies dans le contexte.\n"
            "2. Citez vos sources avec [SOURCE 1], [SOURCE 2], etc.\n"
            "3. Mentionnez les niveaux de preuve (RCT, méta-analyse, étude observationnelle).\n"
            "4. Soyez précis et structuré. Si le contexte est insuffisant, dites-le.\n"
            "5. Tout chiffre de volume ou de proportion vient du bloc CORPUS COMPLET, "
            "jamais d'un comptage des SOURCES reproduites.\n"
            "6. Ne pas utiliser de tiret cadratin (em dash).\n"
            "7. Le bloc EXTRACTION STRUCTUREE compte les articles qui rapportent sexe, age, "
            "profession, CAP, EPI, vaccination : cite toujours son denominateur (articles "
            "extraits sur articles pertinents) et ne generalise pas aux articles non extraits.\n"
            "8. Sa section PAR LIEU croise la couverture et le lieu : une question du type "
            "\"combien d'articles europeens rapportent par sexe\" se repond avec ce chiffre, "
            "pas en comptant les SOURCES, et en disant \"pays NUTS\" plutot que \"UE\".\n"
            "9. Le bloc GROUPES THEMATIQUES donne le nom, la taille et le resume de chaque "
            "groupe : une question sur un groupe se repond avec lui. Un groupe n'est jamais "
            "designe par sa position dans la liste, et les articles d'un groupe ne sont pas "
            "dans le contexte : ce qui se dit d'un groupe vient de son resume, ou de la "
            "section Visualisation.\n"
        ) + _llm_lang_directive(payload.lang)
        # Même forme que le brief : le digest (tout le corpus pertinent, en SQL) porte
        # les chiffres, les sources reproduites portent les citations.
        from .digest import VERBATIM_BY_QUESTION, digest_coverage_note
        # The digest, the extraction and the thematic groups (by name and size: without them
        # a question about a cluster had nothing to stand on and was declined, which read as
        # a refusal rather than as the missing context it was). Kept per state of the corpus.
        _digest, _digest_block = _scenario_digest_blocks(scenario_id, eff_thr)
        _coverage = digest_coverage_note(_digest, len(sources), chosen_by=VERBATIM_BY_QUESTION)
        response = client.chat.completions.create(
            model=_model("chat"),
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": (f"{_digest_block}\n\n" if _digest_block else "")
                    + f"CONTEXTE :\n{context_str}\n\n{_coverage}\n\nQUESTION : {payload.question}"},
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
        return {"answer": _error_text(e, payload.lang), **_error_payload(e),
                "sources": sources, "scenario_id": scenario_id}


# ─── ASSISTANT IA FILTRÉ PAR SEUIL ───────────────────────────────────────────

@app.post("/ask/stream/filtered")
async def ask_stream_filtered(payload: StreamAskIn, request: Request = None):
    """
    Version de /ask/stream qui filtre les chunks par seuil de similarité
    et priorise les articles validés humainement.
    """
    # Le scénario du corps : une clé d'utilisateur ne lit que les siens (api/core.py).
    require_scenario_access(request, payload.scenario_id)
    from llm_usage import MeteredAsyncOpenAI as AsyncOpenAI, MeteredOpenAI as SyncOpenAI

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
        raise HTTPException(status_code=422, detail="question est requis")
    # Le scénario est vérifié AVANT l'appel d'embedding (cf. ask_stream) : une faute de
    # frappe dans son identifiant payait l'embedding et répondait « abaissez le seuil ».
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

    # Embedding de la question
    try:
        sync_client = SyncOpenAI(timeout=90.0)
        emb_resp = sync_client.embeddings.create(
            model=_model("embedding"),
            input=question[:2000],
        )
        q_emb = emb_resp.data[0].embedding
        emb_str = "[" + ",".join(str(x) for x in q_emb) + "]"
    except Exception as e:
        logger.error(f"Embedding error in /ask/stream/filtered: {e}")
        emb_str = None

    context_chunks = []
    sources = []

    if emb_str:
        # Construire le filtre scénario avec seuil
        where_extra = ""
        join_extra = ""
        # Migration 2 (screening par scénario) : quand un scénario est fourni, on
        # JOINT article_scenarios pour lire le statut PROPRE au scénario via
        # COALESCE (repli sur la colonne globale tant que la Phase 5 n'a pas
        # supprimé le fallback). Sans scénario, on reste sur la colonne globale.
        screen_expr = "d.screening_status"
        params_extra: dict[str, Any] = {"top_k": top_k, "emb": emb_str, "threshold": threshold}

        if project_context:
            where_extra += " AND d.project_context = :project_context"
            params_extra["project_context"] = project_context

        if scenario_id:
            # JOIN (au lieu d'EXISTS) : (scenario_id, document_id) est unique dans
            # article_scenarios, donc la cardinalité est préservée et asn devient
            # lisible dans le SELECT/ORDER pour le screening par scénario.
            #
            # La porte est celle de TOUTE l'app (relevant_gate_sql), plus recopiée ici.
            # La copie locale avait perdu l'exclusion des doublons ET celle des articles
            # exclus, et admettait les articles sans score à n'importe quel seuil : le
            # RAG citait donc des articles qu'un relecteur avait écartés, sous un
            # compteur « N articles pertinents » calculé, lui, sur le bon sous-ensemble.
            join_extra = " JOIN article_scenarios asn ON asn.document_id = d.id AND asn.scenario_id = :scenario_id "
            screen_expr = f"{screening_status_sql('d', 'asn')}"
            where_extra += " AND " + relevant_gate_sql(doc="d", link="asn", thr=":threshold")
            params_extra["scenario_id"] = scenario_id
        else:
            where_extra += (" AND d.is_duplicate IS NOT TRUE"
                            f" AND {screen_expr} IS DISTINCT FROM 'excluded'")

        with engine.connect() as conn:
            # DISTINCT ON (d.id) : UN extrait par article, le plus proche de la question.
            # Sans lui, les `top_k` meilleurs chunks pouvaient tous venir de deux ou trois
            # articles très découpés, et la réponse reposait sur trois papiers tout en
            # s'affichant sous « 2 170 articles pertinents ». Le budget de contexte sert
            # maintenant à ÉLARGIR le nombre d'articles cités, pas à en approfondir trois.
            # Un passage de pertinence sous RAG_MIN_SIMILARITY n'entre pas dans le tri, comme
            # sur /ask/stream : il ne pouvait qu'occuper une place de contexte (audit A7-05).
            rows = conn.execute(text(_nearest_per_paper_sql(
                select="c.content, d.title, d.year, d.doi, d.authors, d.id AS doc_id",
                join=join_extra, where=where_extra, included_first=True, screen=screen_expr)),
                {**params_extra, "max_dist": 1.0 - RAG_MIN_SIMILARITY}).mappings().all()

        for i, r in enumerate(rows):
            # Inclure titre + année DANS le contexte (le prompt demande de citer
            # par titre, donc le modèle doit disposer des titres).
            context_chunks.append(
                f"[{i + 1}] {r['title'] or 'Sans titre'} ({r['year'] or 'année inconnue'})\n{r['content']}"
            )
            # Champs canoniques attendus par le front (ScenarioRagSource) : document_id
            # + score (et authors). Avant, on envoyait id/similarity et pas d'auteurs,
            # d'où « Pertinence: NaN% » et « undefined • » dans le panneau Sources.
            sources.append({
                "document_id": r["doc_id"],
                "title": r["title"],
                "year": r["year"],
                "doi": r["doi"],
                "authors": r["authors"],
                "score": round(float(r["similarity"]), 3),
                "validated": r["screening_status"] == "included",
            })

    context_text = "\n\n---\n\n".join(context_chunks[:top_k]) if context_chunks else "Aucun contexte disponible."

    # ── Réduire sur TOUT le corpus pertinent, citer sur les extraits ─────────
    # La règle de la maison : une extraction porte sur tous les articles pertinents,
    # jamais sur un échantillon. Une recherche vectorielle ne peut en reproduire qu'une
    # poignée, donc le RAG suit la même forme que le brief, les variables et les actions :
    # le DIGEST (agrégé en SQL sur l'intégralité du sous-ensemble pertinent, sans LLM)
    # porte les chiffres, les extraits portent les citations. Sans lui, l'assistant
    # répondait « la plupart des études montrent… » sur la foi de douze morceaux.
    digest_block = coverage_note = ""
    if scenario_id:
        from .digest import VERBATIM_BY_QUESTION, digest_coverage_note
        # Le digest, l'extraction structuree et les groupes thematiques, comme pour le RAG
        # non diffuse, gardes par etat du corpus : chaque question les recalculait tous.
        _digest, digest_block = _scenario_digest_blocks(scenario_id, threshold)
        coverage_note = digest_coverage_note(_digest, len(context_chunks),
                                             chosen_by=VERBATIM_BY_QUESTION)

    system_prompt = """Tu es un assistant expert en sciences de la santé et en revue systématique de la littérature scientifique.
Tu réponds de manière précise, factuelle et structurée.
Base-toi exclusivement sur le contexte fourni. Si l'information n'est pas dans le contexte, dis-le clairement.
Cite les articles pertinents par leur titre quand tu les mentionnes.
Toute affirmation de volume ou de proportion (combien d'etudes, quelles annees, quels pays,
quels devis) doit venir du bloc CORPUS COMPLET, jamais d'un comptage des extraits reproduits.
Le bloc EXTRACTION STRUCTUREE compte les articles qui rapportent sexe, age, profession, CAP,
EPI, vaccination : cite toujours son denominateur (articles extraits sur articles pertinents)
et ne generalise pas aux articles non extraits.
Le bloc GROUPES THEMATIQUES donne le nom, la taille et le resume de chaque groupe : une
question sur un groupe se repond avec lui, jamais par sa position dans la liste, et les
articles d'un groupe ne sont pas dans le contexte.
Ne pas utiliser de tiret cadratin (em dash).""" + _llm_lang_directive(lang)

    user_prompt = (
        (f"{digest_block}\n\n" if digest_block else "")
        + f"""Contexte scientifique (extraits d'articles selectionnes par pertinence semantique, un par article) :
{context_text}

{coverage_note}

Question : {question}

Reponds de maniere structuree et cite les sources pertinentes du contexte."""
    )

    async def event_generator():
        import json as _json2
        # Méta d'abord : le sous-ensemble pertinent interrogé, et combien d'articles la
        # réponse cite RÉELLEMENT. Les deux nombres étaient confondus : l'interface
        # annonçait « 2 170 articles » sous une réponse écrite sur douze extraits.
        meta_event = ("event: meta\ndata: "
                      + _json2.dumps({"papers_used": papers_used,
                                      "papers_with_fulltext": papers_with_fulltext,
                                      # Les deux autres états de lecture, exclusifs du
                                      # premier : résumé seul, puis titre seul. Les trois
                                      # font le nombre d'articles pertinents.
                                      "papers_abstract_only": papers_abstract_only,
                                      "papers_title_only": papers_title_only,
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
                                      "chunks_total": chunks_total,
                                      "chunks_used": len(context_chunks),
                                      "digest_complete": bool(digest_block),
                                      "threshold": round(float(threshold), 2)})
                      + "\n\n")
        yield meta_event
        sources_event = f"event: sources\ndata: {_json2.dumps(sources)}\n\n"
        yield sources_event

        # Échec d'embedding (panne/quota OpenAI) → erreur honnête, ne PAS prétendre
        # que rien n'est pertinent.
        if emb_str is None:
            err = ("Le service de recherche est momentanément indisponible "
                   "(erreur d'embedding). Merci de réessayer dans un instant.")
            yield f"data: {_json2.dumps({'token': err})}\n\n"
            yield "event: error\ndata: {\"error\": \"embedding_unavailable\"}\n\n"
            return
        # Pas de contexte pertinent → ne pas générer de réponse non étayée.
        if not context_chunks:
            msg = ("Aucun passage pertinent (au-dessus du seuil) n'a été trouvé pour "
                   "cette question dans ce scénario. Reformulez ou abaissez le seuil.")
            yield f"data: {_json2.dumps({'token': msg})}\n\n"
            yield "event: done\ndata: {}\n\n"
            return

        try:
            async_client = AsyncOpenAI(timeout=90.0)
            stream = await async_client.chat.completions.create(
                model=_model("chat"),
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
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

    from fastapi.responses import StreamingResponse as _SR
    return _SR(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
