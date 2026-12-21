"""Recommended actions generated from the evidence.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import os
from typing import Any

from fastapi import Query
from sqlalchemy import text

from .core import _norm_lang, app, engine, logger, may_spend, register_job_registry, _msg
from .documents import _llm_lang_directive
from .scenario_store import _get_scenario_name
from .relevance import _evidence_fingerprint, _get_above_threshold_articles, _get_scenario_threshold
from .pico_map import json_completion
from .digest import map_state
from llm_usage import model_for as _model
from llm_usage import writing_effort as _writing_effort

# ─── ACTIONS RECOMMANDÉES (carte tableau de bord, généralisé aux user scenarios) ─
_ACTIONS_JOBS: dict[str, dict] = {}
register_job_registry("actions", _ACTIONS_JOBS)
#: Tentatives automatiques avant d'arrêter de relancer de soi-même. La carte est
#: interrogée à chaque affichage : sans borne, un modèle en panne coûterait un appel par
#: ouverture d'onglet.
_ACTIONS_MAX_ATTEMPTS = int(os.getenv("ACTIONS_MAX_ATTEMPTS", "3") or 3)
#: Version du contexte des actions, dans leur empreinte : la changer régénère une fois.
ACTIONS_CONTEXT_VERSION = "actions-v1-digest-and-twenty"


def _actions_fingerprint(doc_ids: list, threshold: float | None, lang: str | None,
                         pico_ids: list | None = None, map_now: dict | None = None) -> str:
    """L'empreinte de ce que les actions lisent : TOUS les articles pertinents (le digest
    du prompt les agrège tous), ceux d'entre eux qui portent un PICO (les lignes
    reproduites et les résultats du digest en viennent), le seuil, la langue. Inchangée,
    le modèle réécrirait la même chose : les actions en cache sont servies sans appel
    (audit A1-06), et datées de ce constat. Pure.

    Elle ne couvrait que les articles AVEC PICO : un article pertinent sans PICO (inclus à
    la main, ou arrivé pendant que son PICO était encore en file) changeait le digest sans
    changer l'empreinte, et des actions qui ne l'avaient jamais lu se disaient à jour
    (revue de WP-08)."""
    _ids = [str(i) for i in doc_ids] + [f"pico:{i}" for i in (pico_ids or [])]
    # Ce que le digest lit d'autre que le PICO (concepts, fiches, textes intégraux) : un
    # compte de plus change le digest sans changer aucun identifiant (`digest.map_state`).
    _ids += [f"map:{k}={v}" for k, v in sorted((map_now or {}).items())]
    return _evidence_fingerprint(_ids, threshold, lang, ACTIONS_CONTEXT_VERSION)[:16]


def _actions_fingerprints(stored) -> dict[str, str]:
    """Les empreintes par langue rangées avec les actions (`_fingerprints`), ou rien."""
    if isinstance(stored, dict) and isinstance(stored.get("_fingerprints"), dict):
        return {str(k): str(v) for k, v in stored["_fingerprints"].items() if isinstance(v, str)}
    return {}


def _confirm_actions_are_current(scenario_id: str) -> bool:
    """Date les actions d'aujourd'hui sans les réécrire : leur contexte n'a pas bougé.

    La même règle que le rapport (`evidence._confirm_brief_is_current`). Une passe de
    scoring qui note des articles sous le seuil date le corpus (`corpus_moved_at`) sans
    rien changer au contexte des actions : servies du cache sans être datées, elles se
    lisaient « plus vieilles que le corpus » pour toujours, sur la carte comme dans le
    panneau de complétude, et le rebuild du panneau, servi par ce même cache, ne changeait
    rien. Ne lève pas : une date qui ne s'écrit pas ne doit pas faire échouer la réponse."""
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                UPDATE scenario_settings SET actions_generated_at = NOW(), updated_at = NOW()
                WHERE scenario_id = :sid
            """), {"sid": scenario_id})
        return True
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"Actions {scenario_id}: date non confirmée ({_e})")
        return False


def _action_context_line(a: dict) -> str:
    """Un article reproduit, en une ligne : titre, année, devis, outcome, résultat
    principal. Rien n'y est coupé ; les retours à la ligne sont repliés. PUR."""
    def _flat(v) -> str:
        return " ".join(str(v or "").split())

    pj = a.get("pico_json") or {}
    design = _flat(a.get("study_design") or pj.get("study_design"))
    head = f"- [{a.get('id')}] {_flat(a.get('title')) or 'Sans titre'} ({a.get('year') or 'année inconnue'}"
    head += f"; {design})" if design else ")"
    parts = [head]
    outcome = _flat(pj.get("outcome", pj.get("O", "")))
    if outcome:
        parts.append(f"outcome: {outcome}")
    finding = _flat(pj.get("key_finding", pj.get("conclusion", "")))
    if finding:
        direction = _flat(pj.get("finding_direction"))
        parts.append(f"résultat: {finding}" + (f" [{direction}]" if direction else ""))
    return " | ".join(parts)


def _generate_recommended_actions(scenario_id: str, lang: str | None = None,
                                  force: bool = False) -> list[str]:
    """
    Génère 4-5 actions opérationnelles/cliniques concrètes à partir de l'évidence
    du scénario (PICO des articles au-dessus du seuil). Cache dans scenario_settings.

    Les actions en cache sont rendues SANS appel quand l'empreinte de leur contexte
    (articles pertinents, ceux qui portent un PICO, seuil, langue) n'a pas changé (audit
    A1-06), et DATÉES de ce constat (`_confirm_actions_are_current`) ; `force` régénère
    quand même.
    """
    import json as _json
    from llm_usage import MeteredOpenAI as _OAI

    # L'empreinte D'ABORD, sur les lignes légères de TOUS les articles pertinents (ids et
    # `has_pico`), comme le brief et les variables : le digest les agrège tous, et une
    # empreinte prise sur les seuls articles avec PICO laissait passer ceux qui n'en ont pas.
    _thr = _get_scenario_threshold(scenario_id)
    relevant = _get_above_threshold_articles(scenario_id, _thr, full_rows=0)
    if not relevant:
        logger.warning(f"Génération actions {scenario_id}: aucun article pertinent ; "
                       f"rien à générer (ce n'est pas un échec du modèle).")
        return []

    _lang_norm = _norm_lang(lang) or "fr"
    _fp = _actions_fingerprint([a["id"] for a in relevant if a.get("id") is not None], _thr, _lang_norm,
                               pico_ids=[a["id"] for a in relevant
                                         if a.get("has_pico") and a.get("id") is not None],
                               map_now=map_state(scenario_id, _thr))
    if not force:
        with engine.connect() as conn:
            _prev = conn.execute(text(
                "SELECT recommended_actions_json AS j, recommended_actions_lang AS l "
                "FROM scenario_settings WHERE scenario_id = :sid"
            ), {"sid": scenario_id}).mappings().first()
        _cached = _actions_by_lang(_prev["j"] if _prev else None, _prev["l"] if _prev else None)
        if _cached.get(_lang_norm) and _actions_fingerprints(_prev["j"] if _prev else None).get(_lang_norm) == _fp:
            logger.info(f"Actions {scenario_id} ({_lang_norm}): contexte inchangé (empreinte {_fp}), "
                        f"servies depuis le cache sans appel.")
            _confirm_actions_are_current(scenario_id)
            return _cached[_lang_norm]

    # Articles AVEC PICO d'abord (contexte pour 20 d'entre eux), sinon tous les
    # pertinents ; seuls les 20 premiers portent leur résumé/PICO.
    pico_articles = _get_above_threshold_articles(scenario_id, _thr, full_rows=20, require_pico=True)
    base = pico_articles or _get_above_threshold_articles(scenario_id, _thr, full_rows=20)

    scenario_name = _get_scenario_name(scenario_id)
    # Une ligne par article, entière. Le contexte était un JSON coupé à 6 000 caractères :
    # les trois derniers des « 20 » articles annoncés arrivaient tronqués au milieu d'une
    # chaîne, ou pas du tout, et chacun portait un `key_finding` toujours vide.
    ctx = [_action_context_line(a) for a in base[:20]]

    # Les actions engagent le corpus ENTIER, pas les 20 articles reproduits : le digest
    # (agrégats sur TOUS les articles pertinents, résultats compris) précède, le verbatim
    # illustre. Taille par défaut : coupé à 1 800 caractères, il perdait ses derniers types
    # de concepts.
    from .digest import corpus_digest, digest_coverage_note, digest_to_prompt
    _digest = corpus_digest(scenario_id)
    _digest_block = digest_to_prompt(_digest)
    _coverage = digest_coverage_note(_digest, len(ctx))
    _n_total = _digest.get("n_articles") or len(relevant)

    system = ("Tu es un expert en aide à la décision en santé et en santé publique. "
              "À partir d'une revue de littérature, tu proposes des ACTIONS opérationnelles "
              "concrètes, spécifiques et actionnables (pas de généralités). Pas de tiret cadratin (em dash)."
              ) + _llm_lang_directive(lang)
    user = (f"Scénario : \"{scenario_name}\"\n\n"
            # `_coverage` est porté DANS LES DEUX CAS : complet il garantit l'exhaustivité,
            # incomplet il interdit de généraliser au-delà des articles reproduits.
            + (f"{_digest_block}\n\n{_coverage}\n\n" if _digest_block
               else f"Basé sur {_n_total} articles.\n\n{_coverage}\n\n")
            + f"Articles reproduits ({len(ctx)} les plus proches de la question du scénario ; "
              f"titre, année, devis, outcome, résultat principal) :\n"
            + "\n".join(ctx) + "\n\n"
            "Génère un JSON {\"recommended_actions\": [\"action 1\", ...]} avec 4 à 5 actions "
            "concrètes déduites de l'évidence du corpus complet. Retourne UNIQUEMENT le JSON.")
    try:
        client = _OAI(timeout=90.0)

        def _ask(messages):
            return client.chat.completions.create(
                model=_model("write"), reasoning_effort=_writing_effort(), temperature=0.2, max_tokens=700,
                response_format={"type": "json_object"},
                messages=messages,
            )

        data = _json.loads(json_completion(
            _ask, [{"role": "system", "content": system}, {"role": "user", "content": user}],
            f"recommended actions {scenario_id}"))
        actions = [str(x) for x in (data.get("recommended_actions") or []) if str(x).strip()][:6]
    except Exception as e:
        logger.error(f"Génération actions {scenario_id}: {e}", exc_info=True)
        return []

    # ── Un emplacement PAR LANGUE, pas un seul avec une étiquette ───────────
    # Le cache avait un emplacement unique plus une colonne de langue : générer en
    # anglais ÉCRASAIT les actions françaises, et comme le verrou du job était par langue
    # et disait « fait », la carte française restait vide pour toute la durée de vie du
    # processus. Un aller-retour entre les deux langues effaçait donc les deux.
    # `recommended_actions_json` porte maintenant {"fr": [...], "en": [...]}, et une
    # valeur LEGACY (une liste) est reclassée sous sa langue enregistrée. Les empreintes
    # du contexte de chaque langue voyagent avec, sous `_fingerprints`.
    with engine.begin() as conn:
        _row = conn.execute(text(
            "SELECT recommended_actions_json AS j, recommended_actions_lang AS l "
            "FROM scenario_settings WHERE scenario_id = :sid"
        ), {"sid": scenario_id}).mappings().first()
        _by_lang = _actions_by_lang(_row["j"] if _row else None,
                                    _row["l"] if _row else None)
        _fps = _actions_fingerprints(_row["j"] if _row else None)
        _by_lang[_lang_norm] = actions
        _fps[_lang_norm] = _fp
        conn.execute(text("""
            INSERT INTO scenario_settings (scenario_id, recommended_actions_json, recommended_actions_lang, actions_generated_at, updated_at)
            VALUES (:sid, CAST(:a AS jsonb), :lng, NOW(), NOW())
            ON CONFLICT (scenario_id) DO UPDATE
            SET recommended_actions_json = CAST(:a AS jsonb), recommended_actions_lang = :lng,
                actions_generated_at = NOW(), updated_at = NOW()
        """), {"sid": scenario_id, "a": _json.dumps({**_by_lang, "_fingerprints": _fps}), "lng": _lang_norm})
    return actions


def _actions_by_lang(stored, legacy_lang: str | None) -> dict[str, list]:
    """Les actions en cache, PAR LANGUE, quelle que soit la forme stockée.

    Forme actuelle : {"fr": [...], "en": [...]}. Forme LEGACY : une liste, dont la
    langue est dans `recommended_actions_lang`. Les deux se lisent, une seule s'écrit."""
    if isinstance(stored, dict):
        return {str(k): list(v) for k, v in stored.items() if isinstance(v, list)}
    if isinstance(stored, list) and stored:
        return {(_norm_lang(legacy_lang) or "fr"): list(stored)}
    return {}


def _maybe_generate_actions(scenario_id: str, lang: str | None = None) -> bool:
    """Lance la génération des actions en arrière-plan, une fois par (scénario, langue).
    La clé de job inclut la langue : un changement de langue relance la génération
    (au lieu du garde-fou « une seule fois » qui figeait la 1re langue)."""
    import threading
    if not may_spend():
        # A read-only key reads what is stored: the card says "empty", nothing is paid.
        return False
    _job_key = f"{scenario_id}:{_norm_lang(lang) or 'fr'}"
    # ── Le verrou ne retient que ce qui TOURNE ───────────────────────────────
    # Il retenait aussi « fait », et « fait » était écrit même quand la génération
    # n'avait rien produit. Deux conséquences, toutes deux vues en production :
    #   - un appel au modèle qui échoue une fois (quota, délai, JSON malformé) laissait
    #     la carte vide, sans erreur, pour toute la durée de vie du processus ;
    #   - bouger le seuil vidait `recommended_actions_json` alors que le verrou restait
    #     « fait » : la carte restait blanche jusqu'au prochain redémarrage de l'API, et
    #     un changement de langue l'effaçait définitivement pour l'autre langue. Le seuil
    #     ne vide plus rien ici (il DATE, cf. `mark_corpus_moved`), mais le verrou doit
    #     rester un verrou : la colonne est la vérité.
    # La colonne est la vérité ; le verrou n'empêche qu'une génération concurrente.
    _prev = _ACTIONS_JOBS.get(_job_key, {})
    if _prev.get("status") == "running":
        return False
    # Une génération qui échoue n'est pas relancée indéfiniment : la carte est
    # interrogée à chaque affichage, et réessayer sans borne sur un modèle en panne
    # serait un appel payant par ouverture d'onglet. Trois tentatives, puis l'erreur
    # reste affichée jusqu'à un rafraîchissement explicite.
    _attempts = int(_prev.get("attempts") or 0)
    if _prev.get("status") == "error" and _attempts >= _ACTIONS_MAX_ATTEMPTS:
        return False
    _ACTIONS_JOBS[_job_key] = {"status": "running", "attempts": _attempts + 1}

    def _run():
        try:
            n = _generate_recommended_actions(scenario_id, lang=lang)
            if n:
                _ACTIONS_JOBS[_job_key] = {"status": "done", "count": len(n),
                                           "attempts": _attempts + 1}
            else:
                # Rien produit n'est pas un succès : le dire, pour que l'endpoint
                # réponde « erreur » et que le prochain appel réessaie.
                _ACTIONS_JOBS[_job_key] = {
                    "status": "error", "attempts": _attempts + 1,
                    # The job has no request: the language is the one it was asked in.
                    "error": _msg(lang, "La génération n'a produit aucune action (appel au modèle "
                                        "en échec, ou corpus sans article pertinent).",
                                  "The generation produced no action (a failed call to the "
                                  "model, or a corpus without a relevant article)."),
                }
        except Exception as e:
            _ACTIONS_JOBS[_job_key] = {"status": "error", "error": str(e),
                                       "attempts": _attempts + 1}
            logger.warning(f"Actions job {scenario_id}: {e}")

    threading.Thread(target=_run, daemon=True).start()
    return True


@app.get("/scenarios/{scenario_id}/recommended-actions")
def get_recommended_actions(scenario_id: str, lang: str | None = Query(None)) -> dict[str, Any]:
    """Actions recommandées (cache) ; génère en arrière-plan au 1er appel si absentes."""
    # `_norm_lang` ne rend que 'fr' ou 'en'. La normalisation précédente,
    # `(lang or "fr")[:2].lower()`, acceptait n'importe quelles deux lettres : 1 296
    # clés de cache possibles par scénario, et autant de générations payantes
    # déclenchables par un simple GET.
    _lang_norm = _norm_lang(lang) or "fr"
    with engine.connect() as conn:
        row = conn.execute(text(
            "SELECT recommended_actions_json, recommended_actions_lang, actions_generated_at, "
            "corpus_moved_at FROM scenario_settings WHERE scenario_id = :sid"
        ), {"sid": scenario_id}).mappings().first()
    _cached = _actions_by_lang(row["recommended_actions_json"] if row else None,
                               row["recommended_actions_lang"] if row else None)
    if _cached.get(_lang_norm):
        # Les actions ne sont plus effacées quand le corpus bouge : elles coûtent un
        # appel. Elles sont servies DATÉES, et la carte dit quand le corpus a bougé
        # depuis, sinon elle présenterait le corpus précédent comme l'actuel.
        from .scenario_store import is_stale
        return {"status": "ready", "actions": _cached[_lang_norm],
                "generated_at": row["actions_generated_at"].isoformat() if row["actions_generated_at"] else None,
                "stale": is_stale(row["actions_generated_at"], row["corpus_moved_at"]),
                "corpus_moved_at": row["corpus_moved_at"].isoformat() if row["corpus_moved_at"] else None}
    # A literature review has no recommended actions to make: they serve the forecast, and a
    # read must not pay for them where its pipeline skipped them. Said in the shape the
    # variables use (`not_applicable`); those a predictive past produced are served above.
    from .scenario_store import CAP_MODEL, capability_refusal, scenario_can
    if not scenario_can(scenario_id, CAP_MODEL):
        return {"status": "not_applicable", "actions": [], **capability_refusal(scenario_id, CAP_MODEL)}
    started = _maybe_generate_actions(scenario_id, lang=lang)
    job = _ACTIONS_JOBS.get(f"{scenario_id}:{_lang_norm}", {})
    if job.get("status") == "error":
        return {"status": "error", "actions": [], "error": job.get("error")}
    return {"status": "generating" if (started or job.get("status") == "running") else "empty", "actions": []}
