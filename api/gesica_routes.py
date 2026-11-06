"""GESICA-prefixed routes that delegate to the user-scenario implementations, plus aliases.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import parse_qsl, quote, urlencode

from fastapi import Depends, HTTPException, Query, Request
from fastapi import UploadFile, File
from fastapi.responses import RedirectResponse

from .core import _route_path, app, require_api_key, require_api_key_if_forced, require_api_key_if_refresh
from .gesica import _get_db_gesica_scenario_or_404
from .clustering import get_user_scenario_clustering, get_user_scenario_clustering_status
from .knowledge_graph import (_KG_MAX_NODES, KG_DEFAULT_K, KG_DEFAULT_NODES, KG_MAX_K,
                              get_user_scenario_concept_graph_payload, get_user_scenario_knowledge_graph)
from .double_blind import get_user_scenario_conflicts, get_user_scenario_kappa
from .review import (
    extract_user_scenario_article_pico,
    get_user_scenario_article_pico,
    get_user_scenario_pico_bulk,
    get_user_scenario_pico_stats,
    get_user_scenario_prisma,
    get_user_scenario_screening_progress,
    screen_user_scenario_article,
)
from .evidence import get_user_scenario_evidence_brief, get_user_scenario_evidence_brief_pdf
from .assistant import AskIn, user_scenario_rag_assistant
from .model_data import upload_model_dataset

# Un alias appelle le handler de sa jumelle comme une fonction ordinaire : FastAPI ne
# résout alors ni ses `Depends`, ni les bornes de ses `Query`. Chaque alias déclare donc
# lui-même les gardes et les bornes de la route à laquelle il délègue, et
# tests/test_an_alias_carries_the_guards_of_its_twin.py parcourt la table des routes pour
# que le prochain alias ne dérive pas.


@app.get("/gesica/scenarios/{scenario_id}/clustering")
def get_scenario_clustering(scenario_id: str, force_refresh: bool = False, lang: str | None = Query(None),
                            poll: bool = False,
                            # Le recalcul forcé recalcule UMAP/HDBSCAN et paie les résumés :
                            # la jumelle demande la clé, l'alias la demandait à personne.
                            _: None = Depends(require_api_key_if_forced)) -> dict[str, Any]:
    """Delegue a l'implementation user-scenario unifiee (pipeline unique). `poll=true` lit
    l'etat d'un calcul sans jamais en lancer un, comme la jumelle."""
    if poll:
        return get_user_scenario_clustering_status(scenario_id, lang)
    return get_user_scenario_clustering(scenario_id, force_refresh, lang)


@app.post("/gesica/scenarios/{scenario_id}/rag")
def scenario_rag_assistant(scenario_id: str, payload: AskIn) -> dict[str, Any]:
    """Delegue a l'implementation user-scenario unifiee (pipeline unique)."""
    return user_scenario_rag_assistant(scenario_id, payload)


@app.get("/gesica/scenarios/{scenario_id}/prisma")
def get_scenario_prisma(scenario_id: str, threshold: float = Query(None)) -> dict[str, Any]:
    """Delegue a l'implementation user-scenario unifiee (PRISMA modernise)."""
    return get_user_scenario_prisma(scenario_id, threshold)

@app.post("/gesica/scenarios/{scenario_id}/upload-dataset")
async def upload_scenario_dataset(
    scenario_id: str,
    file: UploadFile = File(...),
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """Upload d'un dataset (CSV/XLSX) pour l'entraînement du modèle d'un scénario.

    Délègue au pipeline unifié POST /scenarios/{id}/model/data : valide les en-têtes
    contre le data_template, stocke le dataset comme ACTIF (celui que lit réellement
    l'entraînement) et lance l'entraînement si les données suffisent. Corrige l'ancien
    comportement où le fichier était écrit sur un chemin JAMAIS lu par l'entraînement -
    « stocké » sans jamais alimenter le modèle, alors que la réponse le sous-entendait.
    Nécessite un model_spec validé (sinon 400 : définir d'abord les Variables & Modèle)."""
    _get_db_gesica_scenario_or_404(scenario_id)
    # auto_train=True : upload → validation → dataset ACTIF → entraînement automatique.
    return await upload_model_dataset(scenario_id, file, auto_train=True)


# ─── PICO Extraction Endpoints ───────────────────────────────────────────────

@app.get("/gesica/scenarios/{scenario_id}/articles/{article_id}/pico")
def get_article_pico(scenario_id: str, article_id: int):
    """Delegue a l'implementation user-scenario unifiee (pipeline unique)."""
    return get_user_scenario_article_pico(scenario_id, article_id)


@app.post("/gesica/scenarios/{scenario_id}/articles/{article_id}/pico/extract")
def extract_article_pico(scenario_id: str, article_id: int, _: None = Depends(require_api_key)):
    """Delegue a l'implementation user-scenario unifiee (pipeline unique)."""
    return extract_user_scenario_article_pico(scenario_id, article_id)


@app.get("/gesica/scenarios/{scenario_id}/pico-stats")
def get_scenario_pico_stats(scenario_id: str):
    """Statistiques PICO - delegue a l'implementation user-scenario unifiee."""
    return get_user_scenario_pico_stats(scenario_id)


# ─── Screening PRISMA par article dans un scénario ───────────────────────────

@app.post("/gesica/scenarios/{scenario_id}/articles/{article_id}/screen")
def screen_scenario_article(
    scenario_id: str,
    article_id: int,
    status: str,
    reason: str | None = None,
    notes: str | None = None,
    request: Request = None,
    _: None = Depends(require_api_key),
):
    """Delegue a l'implementation user-scenario unifiee (pipeline unique)."""
    return screen_user_scenario_article(scenario_id, article_id, status, reason, notes, request)


@app.get("/gesica/scenarios/{scenario_id}/screening-progress")
def get_scenario_screening_progress(scenario_id: str) -> dict[str, Any]:
    """Progression du screening PRISMA - delegue a l'implementation user-scenario unifiee."""
    return get_user_scenario_screening_progress(scenario_id)

# ─── PICO Bulk : tous les articles d'un scénario avec PICO ────────────────────────────────────────────
@app.get("/gesica/scenarios/{scenario_id}/pico-bulk")
def get_scenario_pico_bulk(scenario_id: str, limit: int = 100000, offset: int = 0) -> dict[str, Any]:
    """Delegue a l'implementation user-scenario unifiee (pipeline unique)."""
    return get_user_scenario_pico_bulk(scenario_id, limit, offset)

# ─── Evidence Brief PDF ───────────────────────────────────────────────────────
@app.get("/gesica/scenarios/{scenario_id}/evidence-brief")
def get_evidence_brief(scenario_id: str, refresh: bool = False,
                       _: None = Depends(require_api_key_if_refresh)) -> dict[str, Any]:
    """Delegue a l'implementation user-scenario unifiee (pipeline unique). `refresh` passe
    tel quel : le bouton « Recompter » de l'onglet Preuves l'envoie, et l'alias le perdait,
    si bien qu'il resservait le portrait en cache sur un scenario GESICA."""
    return get_user_scenario_evidence_brief(scenario_id, refresh=refresh)


@app.get("/gesica/scenarios/{scenario_id}/double-blind/kappa")
def get_kappa_stats(scenario_id: str) -> dict[str, Any]:
    """Kappa de Cohen - delegue a l'implementation user-scenario unifiee."""
    return get_user_scenario_kappa(scenario_id)


@app.get("/gesica/scenarios/{scenario_id}/double-blind/conflicts")
def get_conflicts(scenario_id: str) -> list[dict[str, Any]]:
    """Conflits double-aveugle - delegue a l'implementation user-scenario unifiee."""
    return get_user_scenario_conflicts(scenario_id)


@app.get("/gesica/scenarios/{scenario_id}/knowledge-graph")
def get_knowledge_graph(
    scenario_id: str,
    # Les mêmes bornes que la jumelle : l'alias appelait `_compute_user_kg` directement,
    # donc sans le cache ni les bornes, et un `max_nodes=20000` recalculait une matrice
    # n x n à chaque appel.
    max_nodes: int = Query(KG_DEFAULT_NODES, ge=10, le=_KG_MAX_NODES),
    min_similarity: float = Query(0.0, ge=0.0, le=1.0),
    k: int = Query(KG_DEFAULT_K, ge=1, le=KG_MAX_K),
) -> dict[str, Any]:
    """Delegue a la route user-scenario, qui sert le cache et borne les parametres."""
    return get_user_scenario_knowledge_graph(scenario_id, max_nodes, min_similarity, k)


@app.get("/gesica/scenarios/{scenario_id}/concept-graph")
def get_concept_graph(scenario_id: str, refresh: bool = False,
                      _: None = Depends(require_api_key_if_refresh)) -> dict[str, Any]:
    """Carte des concepts - delegue a l'implementation user-scenario unifiee."""
    return get_user_scenario_concept_graph_payload(scenario_id, refresh)


# ─── PDF EVIDENCE BRIEF CÔTÉ SERVEUR ─────────────────────────────────────────

@app.get("/gesica/scenarios/{scenario_id}/evidence-brief/pdf")
def get_evidence_brief_pdf(scenario_id: str, lang: str | None = Query(None)):
    """Delegue a l'implementation user-scenario unifiee (pipeline unique)."""
    return get_user_scenario_evidence_brief_pdf(scenario_id, lang)

# ─── Les doublons d'une même réponse : 307 vers la route qui reste ───────────
# `/pico` servait `/pico-bulk` à l'octet près, `/screening` `/screening-progress`, et
# `/clustering/status` le résultat de `/clustering` une fois le calcul fini (audit A0-13).
# Aucun écran ni script du dépôt ne les appelle plus. Pendant UNE version, chacune répond
# 307 vers la route qui reste, avec la même requête, le temps qu'un onglet ouvert sur
# l'ancienne interface se recharge ; la version suivante les supprime.
#: Each path that answers 307: the reference it sends the client to, and the parameters it
#: adds. RELATIVE to the request's own path, never absolute: nginx serves the API under
#: `/api/`, which uvicorn never sees, so `Location: /user-scenarios/...` would land on the
#: single-page app instead of the API.
REDIRECTED_ALIASES: dict[str, tuple[str, dict[str, str]]] = {
    "/gesica/scenarios/{scenario_id}/pico": ("pico-bulk", {}),
    "/user-scenarios/{scenario_id}/pico": ("pico-bulk", {}),
    "/gesica/scenarios/{scenario_id}/screening": ("screening-progress", {}),
    "/user-scenarios/{scenario_id}/screening": ("screening-progress", {}),
    "/gesica/scenarios/{scenario_id}/clustering/status": ("../clustering", {"poll": "true"}),
    "/user-scenarios/{scenario_id}/clustering/status": ("../clustering", {"poll": "true"}),
}


def _redirect_307(request: Request, target: str, extra: dict[str, str]) -> RedirectResponse:
    """307 to `target`, relative to the request's own path, with the request's query
    string (and `extra`, which replaces a parameter of the same name)."""
    params = [(k, v) for k, v in parse_qsl(request.url.query, keep_blank_values=True) if k not in extra]
    params += list(extra.items())
    return RedirectResponse(f"{target}?{urlencode(params)}" if params else target, status_code=307)


def _alias_redirect(target: str, extra: dict[str, str]):
    def redirect_alias(scenario_id: str, request: Request) -> RedirectResponse:
        """307 vers la route qui reste (une version, puis supprimée)."""
        return _redirect_307(request, target, extra)
    return redirect_alias


for _alias_path, (_alias_target, _alias_extra) in REDIRECTED_ALIASES.items():
    app.add_api_route(_alias_path, _alias_redirect(_alias_target, _alias_extra), methods=["GET"],
                      response_class=RedirectResponse, include_in_schema=False)
del _alias_path, _alias_target, _alias_extra

# The root alias `GET /gesica/scenarios/{id}` (the detail under a second name) is gone:
# no caller, the screen reads `/detail` (audit A7-24, WP-16).


# ─── Every other old URL of a built-in: 307 to the same path under /user-scenarios ─────
# The interface reaches every scenario, a built-in one included, through the
# `/user-scenarios/{id}/...` family (frontend `scenarioBase`), whose handlers resolve a built-in
# by id like any scenario, and whose access rule lets every key read it (api/core.py,
# `scenario_refusal`). It used to send a built-in to `/gesica/scenarios/{id}/...`, where about
# twenty of the seventy-odd paths it builds existed: extraction, codebook, geography, pooled
# estimates, the variables register, the readiness strip, the double blind's queue, the corpus
# facets and the bulk exclusions answered 404 there (audit A7-10). The routes above keep
# answering as they did; any other GET under the old prefix answers 307 to its twin, so that a
# link saved from the old family, or a tab still open on the previous interface, opens. This
# route is registered after every other `/gesica/scenarios/...` route (the modules that declare
# them are imported before this one: api/__init__.py), so it never shadows one of them.

def _user_scenarios_location(path: str, scenario_id: str, rest: str) -> str:
    """The twin of `path` under /user-scenarios, RELATIVE to `path` (nginx serves the API
    under `/api/`, which uvicorn never sees): up to the API's root, then down again."""
    up = "../" * (path.count("/") - 1)
    return f"{up}user-scenarios/{quote(scenario_id, safe='')}/{quote(rest, safe='/')}"


@app.get("/gesica/scenarios/{scenario_id}/{rest:path}", response_class=RedirectResponse,
         include_in_schema=False)
def redirect_builtin_to_user_scenarios(scenario_id: str, rest: str, request: Request) -> RedirectResponse:
    """307 to `/user-scenarios/{scenario_id}/{rest}`, with the same query string."""
    if not rest:
        raise HTTPException(status_code=404, detail="Not Found")
    return _redirect_307(request, _user_scenarios_location(_route_path(request), scenario_id, rest), {})
