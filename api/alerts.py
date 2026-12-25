"""Email alert subscriptions and digests.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import base64 as _base64
import hashlib as _hashlib
import hmac as _hmac
import html as _html_mod
import os
import re
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text

from .core import (InMemoryRateLimiter, _FailedAttempts, _msg, app, caller_of, client_ip, engine, logger,
                   public_base_url, require_api_key, require_scenario_access, visible_scenarios_sql, TwoLanguageError,
                   say)
from .scenario_store import (_get_scenario_name, _get_scenario_threshold, relevance_order_sql,
                             relevant_gate_tail_sql)

# ─── ALERTES EMAIL ────────────────────────────────────────────────────────────

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _clean_email(v) -> str | None:
    """Normalise (trim + minuscules) et valide une adresse email ; None si vide/invalide."""
    if not isinstance(v, str):
        return None
    v = v.strip().lower()
    return v if (v and _EMAIL_RE.match(v)) else None


def _ensure_alert_subscription(conn, email: str, scenario_id: str, frequency: str = "weekly",
                               lang: str | None = None) -> None:
    """(Ré)active l'abonnement email↔scénario (idempotent). La table naît au démarrage
    (schema_boot._ensure_alert_subscriptions_table) : elle n'était créée qu'ici, au premier
    abonnement, et la liste des abonnements comme l'envoi des digests échouaient jusque-là
    (audit A7-31)."""
    # `last_notified_at = NOW()` DÈS l'abonnement : le premier digest porte alors sur ce
    # qui est arrivé APRÈS l'inscription, ce que l'abonné attend. Laissé à NULL, « depuis
    # la dernière notification » n'avait pas de borne basse et le premier envoi comptait
    # le corpus ENTIER comme nouveau (2170 articles annoncés « nouveaux » sur un scénario
    # qui n'en avait pas gagné un seul depuis l'inscription).
    # COALESCE sur le conflit : on ne REMET PAS la pendule à zéro pour un abonnement déjà
    # actif (changer la fréquence sauterait tout ce qui est arrivé depuis son dernier
    # digest) ; on ne la pose que si elle manque.
    # `lang` : la langue de l'abonné, quand le client la dit ; un nouvel abonnement sans
    # langue garde celle qu'il avait.
    conn.execute(text("""
        INSERT INTO alert_subscriptions (email, scenario_id, frequency, last_notified_at, lang)
        VALUES (:email, :scenario_id, :frequency, NOW(), :lang)
        ON CONFLICT (email, scenario_id) DO UPDATE SET
            frequency = :frequency,
            is_active = TRUE,
            last_notified_at = COALESCE(alert_subscriptions.last_notified_at, NOW()),
            lang = COALESCE(:lang, alert_subscriptions.lang)
    """), {"email": email, "scenario_id": scenario_id, "frequency": frequency,
           "lang": digest_lang(lang) if lang else None})


def _key_email(user_id: str | None) -> str | None:
    """The address recorded on a user key (`api_users.email`, written when the key was issued
    from #admin), normalised, or None."""
    if not user_id:
        return None
    try:
        with engine.connect() as conn:
            row = conn.execute(text("SELECT email FROM api_users WHERE id = :id"), {"id": user_id}).first()
    except Exception as e:                                   # noqa: BLE001 - no address known
        logger.debug(f"_key_email: {e}")
        return None
    return _clean_email(row[0]) if row else None


def alert_address_refusal(request: Request | None, email: str | None) -> str | None:
    """Why this key may not send LiteRev's digests to `email`, or None when it may.

    The master key subscribes any address. A user key subscribes only the address recorded
    on it (`api_users.email`): the digests go out from the project's mailbox, and an address
    nobody confirmed would receive mail it never asked for. A key with no address recorded
    asks the owner to record one in #admin."""
    caller = caller_of(request)
    if caller.kind != "user":
        return None
    own = _key_email(caller.user_id)
    if own and own == _clean_email(email):
        return None
    if not own:
        return say("No email address is recorded on this key: ask the owner to record yours "
                   "on it, then subscribe that address.",
                   "Aucune adresse email n'est enregistrée sur cette clé : demandez au "
                   "propriétaire d'y enregistrer la vôtre, puis abonnez cette adresse.")
    return say("This key subscribes only the email address recorded on it.",
               "Cette clé n'abonne que l'adresse email enregistrée sur elle.")


class AlertSubscriptionIn(BaseModel):
    email: str = Field(..., max_length=255)
    scenario_id: str = Field(..., min_length=1, max_length=100)
    frequency: str = "weekly"  # "daily" | "weekly" | "immediate"
    # The subscriber's language, the digest's ("fr" or "en"); anything else is English.
    lang: str | None = Field(None, max_length=8)

    @field_validator("email")
    @classmethod
    def _validate_email(cls, v: str) -> str:
        v = v.strip()
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", v):
            raise TwoLanguageError("Invalid email address", "Adresse email invalide")
        return v

    @field_validator("frequency")
    @classmethod
    def _validate_frequency(cls, v: str) -> str:
        if v not in ("daily", "weekly", "immediate"):
            raise TwoLanguageError("frequency must be 'daily', 'weekly' or 'immediate'",
                                   "frequency doit être 'daily', 'weekly' ou 'immediate'")
        return v


@app.post("/alerts/subscribe")
def subscribe_alerts(payload: AlertSubscriptionIn, request: Request = None,
                     _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Enregistre une alerte email pour un scénario.

    ATTENTION, ce que cet endpoint fait vraiment : il ENREGISTRE l'abonnement, il
    n'envoie rien. L'envoi est fait par le traitement de `/alerts/run-digests`, que le
    worker de l'API lance chaque jour à ALERT_DIGESTS_SCHEDULE_AT (api/scheduled_jobs.py)
    et qu'un cron peut encore appeler. Sans ce planning (worker éteint, heure « off »), ou
    sans `SMTP_HOST`, l'abonnement est bien stocké mais aucun email ne partira jamais. La
    réponse porte donc `delivery`, qui dit lequel des prérequis manque, plutôt que de
    promettre un envoi.
    """
    scenario_id = payload.scenario_id
    # Une clé d'utilisateur : ses scénarios seulement (un autre n'existe pas pour elle, 404).
    require_scenario_access(request, scenario_id)
    email = _clean_email(payload.email) or payload.email
    refused = alert_address_refusal(request, email)
    if refused:
        raise HTTPException(status_code=403, detail=refused)
    with engine.begin() as conn:
        _ensure_alert_subscription(conn, email, scenario_id, payload.frequency, payload.lang)
        # S'abonner à SON scénario = en devenir propriétaire (si aucun), pour que la living
        # review le crawle (run_user_scenarios filtre sur owner_email).
        res = conn.execute(text(
            "UPDATE user_scenarios SET owner_email = :e, updated_at = NOW() "
            "WHERE id = :id AND (owner_email IS NULL OR owner_email = '')"
        ), {"e": email, "id": scenario_id})
        owner_set = (res.rowcount or 0) > 0

    smtp_ok = bool(os.getenv("SMTP_HOST", ""))
    from .scheduled_jobs import JOB_ALERT_DIGESTS, job_schedule
    schedule = job_schedule(JOB_ALERT_DIGESTS)
    return {
        "status": "subscribed",
        "email": email,
        "scenario_id": scenario_id,
        "frequency": payload.frequency,
        "owner_set": owner_set,
        # État RÉEL de la distribution, pas une promesse : l'abonnement est stocké dans
        # tous les cas, mais l'email ne part que si SMTP est configuré ET si le traitement
        # de /alerts/run-digests tourne chaque jour (le worker de l'API, ou un cron).
        "delivery": {
            "smtp_configured": smtp_ok,
            "requires_scheduled_runner": True,
            "runner_endpoint": "POST /alerts/run-digests",
            "scheduled_by_api": schedule["enabled"],
            "schedule": schedule,
        },
        "message": say(
            f"{payload.frequency} subscription saved for the scenario '{scenario_id}'. "
            + (f"The digests go out every day at {schedule['at']} (Geneva time)"
               if schedule["enabled"] else
               "Sending depends on a periodic call of /alerts/run-digests")
            + ("" if smtp_ok else ", if SMTP_HOST is configured, which it is not here")
            + ".",
            f"Abonnement {payload.frequency} enregistré pour le scénario '{scenario_id}'. "
            + (f"Les digests partent chaque jour à {schedule['at']} (heure de Genève)"
               if schedule["enabled"] else
               "L'envoi dépend de l'appel périodique de /alerts/run-digests")
            + ("" if smtp_ok else ", si SMTP_HOST est configuré, ce qui n'est pas le cas ici")
            + "."
        ),
    }


@app.delete("/alerts/unsubscribe")
def unsubscribe_alerts(email: str, scenario_id: str, lang: str | None = None, request: Request = None,
                       _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Désabonnement des alertes email, avec une clé : l'onglet Alertes d'un scénario. Les
    abonnements d'une revue sont ceux de son propriétaire, comme l'abonnement lui-même : un
    relecteur ou un lecteur est refusé (403), une clé qui ne voit pas la revue aussi (404).
    Sans clé, le lien signé du digest (`unsubscribe_by_token`, plus bas)."""
    require_scenario_access(request, scenario_id)
    # subscribe stocke l'email NORMALISÉ (_clean_email : trim + minuscule). Comparer
    # l'email brut échouait silencieusement (0 ligne) tout en renvoyant "unsubscribed"
    # → l'utilisateur continuait de recevoir les digests.
    email = _clean_email(email)
    with engine.begin() as conn:
        res = conn.execute(text("""
            UPDATE alert_subscriptions
            SET is_active = FALSE
            WHERE email = :email AND scenario_id = :scenario_id
        """), {"email": email, "scenario_id": scenario_id})
        if res.rowcount == 0:
            raise HTTPException(status_code=404, detail=_msg(lang, "Abonnement non trouvé",
                                                             "No subscription found"))
    return {"status": "unsubscribed", "email": email, "scenario_id": scenario_id}


@app.get("/alerts/subscriptions")
def list_subscriptions(email: str, request: Request = None,
                       _: None = Depends(require_api_key)) -> list[dict[str, Any]]:
    """Les abonnements actifs d'une adresse, sur les scénarios que la clé voit.

    Ce que la route laissait voir : elle n'avait aucune clé à elle et s'en remettait au
    contrôle d'accès, donc sans lui (ACCESS_GATE=0) n'importe qui lisait à quels scénarios
    une adresse est abonnée. Elle demande la clé, et ne rend que les abonnements des
    scénarios que cette clé voit (`visible_scenarios_sql`) : la clé maître tous, une clé
    d'utilisateur ceux de ses scénarios, jamais les abonnés d'un autre. Le contrôle d'accès
    la refuse d'ailleurs à une clé d'utilisateur (403, une route de tout le serveur) ; la
    règle tient ici aussi pour le jour où cela changerait."""
    email = _clean_email(email)   # même normalisation qu'à l'abonnement (sinon 0 résultat)
    cond, vparams = visible_scenarios_sql(request, scenario_id="scenario_id")
    try:
        with engine.connect() as conn:
            rows = conn.execute(text(f"""
                SELECT scenario_id, frequency, created_at, last_notified_at, is_active
                FROM alert_subscriptions
                WHERE email = :email AND is_active = TRUE AND {cond}
                ORDER BY created_at DESC
            """), {"email": email, **vparams}).mappings().all()
        return [dict(r) for r in rows]
    except Exception:
        return []


# ── Ce qui est NOUVEAU pour un scénario : la date de son arrivée dans le corpus ─
# « Nouveau » voulait dire `d.created_at > last_notified_at` : créé dans la BIBLIOTHÈQUE
# depuis le dernier digest. Un article déjà en bibliothèque, qu'une recherche ou une veille
# lie ensuite au scénario, n'était donc jamais signalé, alors que c'est l'arrivée la plus
# courante sur une bibliothèque de près d'un demi-million de documents. La date qui compte
# est celle du LIEN (`article_scenarios.assigned_at`, désormais posée par défaut à
# l'insertion) ; à défaut, pour un lien antérieur à ce défaut, celle de la création du
# document, comme avant.
#
# Le corpus d'un scénario est l'ensemble de ses liens, et rien d'autre (la migration 1,
# docs/archive/scenario-type-migration.md). Le digest lisait encore une seconde voie, la
# colonne héritée `literature_document.scenario_type` posée à l'ingestion : il annonçait
# donc comme nouveaux des articles que le corpus, les compteurs et le seuil ignorent, et il
# était le dernier lecteur de cette colonne (audit A10-36). Il lit les liens seuls.
_ARRIVALS_CTE = """
    WITH arrivals AS (
        SELECT a.document_id AS id, COALESCE(a.assigned_at, d.created_at) AS arrived_at
          FROM article_scenarios a
          JOIN literature_document d ON d.id = a.document_id
         WHERE a.scenario_id = :sid
    ), first_arrival AS (
        SELECT id, MIN(arrived_at) AS arrived_at FROM arrivals GROUP BY id
    )
"""
_IS_NEW = "(CAST(:since AS timestamp) IS NULL OR f.arrived_at > CAST(:since AS timestamp))"


def _new_articles_for_scenario(conn, scenario_id: str, since, limit: int = 25) -> list[dict]:
    """Articles ARRIVÉS dans le corpus d'un scénario après `since` (cf. _ARRIVALS_CTE) :
    ses liens `article_scenarios`, la seule appartenance que l'application lit.
    since=None (1re notification) → les plus récents (bornés)."""
    rows = conn.execute(text(f"""
        {_ARRIVALS_CTE}
        SELECT d.id, d.title, d.year, d.doi, d.url, d.created_at, f.arrived_at
        FROM first_arrival f
        JOIN literature_document d ON d.id = f.id
        WHERE {_IS_NEW}
        ORDER BY f.arrived_at DESC NULLS LAST, d.id DESC
        LIMIT :lim
    """), {"sid": scenario_id, "since": since, "lim": int(limit)}).mappings().all()
    return [dict(r) for r in rows]


def _count_new_linked_articles(conn, scenario_id: str, since) -> int:
    """Combien de ces articles nouveaux sont LIÉS au scénario.

    Deux populations se mélangeaient dans la même phrase. Le total annoncé comptait les
    articles rattachés PAR L'UNE OU L'AUTRE voie : un lien `article_scenarios`, ou un
    `scenario_type` posé à l'ingestion. Le compte des pertinents, lui, JOINT
    `article_scenarios` : il ne pouvait voir que les premiers. Les articles qu'un ancien
    passage de la living review a rangés par `scenario_type`, sans lien, comptaient
    dans le total et jamais dans les pertinents : l'email annonçait « 0 of 12 clear the
    relevance threshold » pour exactement les articles qu'une veille apporte.
    Le total ne lit plus que les liens (_ARRIVALS_CTE) : les deux comptes portent sur la
    même population, et celui-ci le vérifie encore, pour que l'un reste une partie de
    l'autre si une seconde voie revenait."""
    return int(conn.execute(text(f"""
        {_ARRIVALS_CTE}
        SELECT COUNT(*)
        FROM first_arrival f
        WHERE {_IS_NEW}
          AND EXISTS (SELECT 1 FROM article_scenarios a
                      WHERE a.document_id = f.id AND a.scenario_id = :sid)
    """), {"sid": scenario_id, "since": since}).scalar() or 0)


def _count_new_unscored_articles(conn, scenario_id: str, since) -> int:
    """Combien de ces articles nouveaux et liés attendent encore leur score (`unscored_sql` :
    sans score, avec un résumé), hors doublons et hors décisions d'un relecteur. Le digest
    les comptait sous le seuil (audit reporting_living-5) ; il les dit à part."""
    from .scenario_store import unscored_sql
    return int(conn.execute(text(f"""
        {_ARRIVALS_CTE}
        SELECT COUNT(*)
        FROM first_arrival f
        JOIN literature_document d ON d.id = f.id
        JOIN article_scenarios a ON a.document_id = d.id AND a.scenario_id = :sid
        WHERE {_IS_NEW}
          AND d.is_duplicate IS NOT TRUE
          AND a.screening_status IS DISTINCT FROM 'included'
          AND a.screening_status IS DISTINCT FROM 'excluded'
          AND {unscored_sql('d', 'a')}
    """), {"sid": scenario_id, "since": since}).scalar() or 0)


def _count_new_articles_for_scenario(conn, scenario_id: str, since) -> int:
    """Combien d'articles nouveaux AU TOTAL, sans la borne d'affichage.

    `_new_articles_for_scenario` en renvoie au plus 25, pour ne pas mettre 300 lignes
    dans un email. Ce total-ci est ce que l'email ANNONCE. Les confondre faisait écrire
    « 25 nouveaux articles » à un abonné dont le scénario en avait gagné 300, et rendait
    inatteignable la mention « et N de plus » du gabarit (elle compare le total au nombre
    de lignes affichées : si le total EST le nombre de lignes, elle ne s'affiche jamais).
    Mêmes conditions exactement que la requête ci-dessus."""
    return int(conn.execute(text(f"""
        {_ARRIVALS_CTE}
        SELECT COUNT(*)
        FROM first_arrival f
        WHERE {_IS_NEW}
    """), {"sid": scenario_id, "since": since}).scalar() or 0)


# ── Ce que les nouveaux articles CHANGENT (signaux, sans LLM) ─────────────────
# Le digest disait combien d'articles étaient arrivés. Un relecteur veut savoir deux
# choses de plus, et ces deux-là décident s'il ouvre l'application ou non : combien de
# ces articles sont PERTINENTS (le compte brut inclut ce que le seuil écarte), et
# lesquels valent une relecture du modèle.
#
# Ces signaux sont calculés en SQL sur les faits DÉJÀ extraits par article (pico_json,
# concepts_json, study_design) : aucun LLM, aucun coût par envoi. Ils SIGNALENT, ils
# n'affirment jamais que le modèle a changé : seule une régénération peut le dire, et
# elle se demande explicitement. Un email quotidien qui annoncerait « votre SEIR a
# changé » sur la foi d'une expression régulière serait exactement le genre d'affirmation
# non tenue que ce projet retire partout ailleurs.

# Gate de pertinence : le MÊME prédicat que partout (jamais les exclus, inclus par un
# relecteur ou au-dessus du seuil). Construit à l'appel : la porte lit l'interrupteur du
# cross-encoder, et une constante de module l'aurait figé à l'import.
def _relevant_gate() -> str:
    return f"""
      AND {relevant_gate_tail_sql('d', 'a', ':thr')}
"""

# Devis qui déplacent le niveau de preuve d'une revue : s'ils arrivent, le brief mérite
# une relecture même si tout le reste est inchangé.
_STRONG_DESIGNS = ("systematic review", "meta-analysis", "meta analysis",
                   "randomized controlled trial", "randomised controlled trial", "rct")


def _new_relevant_rows(conn, scenario_id: str, since, threshold: float) -> list[dict]:
    """Les articles NOUVEAUX ET PERTINENTS, avec les faits déjà extraits sur chacun.
    Nouveaux au sens du total (_ARRIVALS_CTE) : arrivés dans le corpus après `since`."""
    return [dict(r) for r in conn.execute(text(f"""
        {_ARRIVALS_CTE}
        SELECT d.id, d.title, d.abstract, d.year, d.study_design, d.concepts_json
        FROM first_arrival f
        JOIN literature_document d ON d.id = f.id
        JOIN article_scenarios a ON a.document_id = d.id AND a.scenario_id = :sid
        WHERE d.is_duplicate IS NOT TRUE
          AND {_IS_NEW}
          {_relevant_gate()}
        -- L'ordre de pertinence de l'application, et non un quatrième écrit ici (A5-15).
        ORDER BY {relevance_order_sql('d', 'a', ':thr')}
    """), {"sid": scenario_id, "since": since, "thr": float(threshold)}).mappings().all()]


def change_signals(scenario_id: str, since, threshold: float) -> dict[str, Any]:
    """Ce qui, parmi les nouveaux articles pertinents, mérite une relecture.

    Renvoie `{"new_relevant": n, "signals": [{code, n, detail, tab}, ...]}`. Chaque signal
    est une INVITATION À VÉRIFIER, jamais un constat de changement. Jamais bloquant : une
    panne de calcul rend une liste vide, le digest part quand même."""
    out: dict[str, Any] = {"new_relevant": 0, "signals": []}
    try:
        with engine.connect() as conn:
            rows = _new_relevant_rows(conn, scenario_id, since, threshold)
    except Exception as _e:                                   # noqa: BLE001
        logger.warning(f"alert signals {scenario_id}: {_e}")
        return out
    out["new_relevant"] = len(rows)
    if not rows:
        return out

    # 1. Paramètres épidémiologiques : un terme de MESURE dans le titre ou le résumé.
    #    Même détecteur que l'onglet des paramètres, donc les deux disent la même chose.
    try:
        from .variables import params_mentioned          # lazy: variables charge après alerts
        _params: dict[str, int] = {}
        _n_param_articles = 0
        for r in rows:
            found = params_mentioned(f"{r.get('title') or ''} {r.get('abstract') or ''}")
            if found:
                _n_param_articles += 1
                for p in found:
                    _params[p] = _params.get(p, 0) + 1
        if _n_param_articles:
            _top = ", ".join(k for k, _ in sorted(_params.items(), key=lambda kv: -kv[1])[:4])
            out["signals"].append({
                "code": "epidemic_parameters", "n": _n_param_articles, "tab": "variables",
                "detail": _top,
            })
    except Exception as _e:                                   # noqa: BLE001
        logger.warning(f"alert signals, parameters {scenario_id}: {_e}")

    # 2. A gap the new papers fill: a pair of the gap map's default axes that was a gap by
    #    the one rule of the application (concept_gaps.is_gap) among the relevant papers
    #    before them, and that a new one now studies. It replaced "concepts absent from the
    #    concept map", which compared the new papers with the sixty concepts the map drew,
    #    so nearly every new paper carried one and the signal fired on nearly every run
    #    (audit of 5 November 2026, defect 10).
    try:
        from .concept_gaps import gaps_filled            # lazy: concept_gaps charge après alerts
        filled = gaps_filled(scenario_id, [int(r["id"]) for r in rows], threshold)
        if filled["papers"]:
            _top = ", ".join(f"{p['row']} × {p['col']}" for p in filled["pairs"][:3])
            out["signals"].append({
                "code": "gaps_filled", "n": filled["papers"], "tab": "concepts", "detail": _top,
            })
    except Exception as _e:                                   # noqa: BLE001
        logger.warning(f"alert signals, gaps {scenario_id}: {_e}")

    # 3. Devis qui relèvent le niveau de preuve.
    try:
        _strong: dict[str, int] = {}
        for r in rows:
            d = str(r.get("study_design") or "").strip()
            if d and d.lower() in _STRONG_DESIGNS:
                _strong[d] = _strong.get(d, 0) + 1
        if _strong:
            _top = ", ".join(f"{v} {k}" for k, v in sorted(_strong.items(), key=lambda kv: -kv[1])[:3])
            out["signals"].append({
                "code": "strong_designs", "n": sum(_strong.values()), "tab": "brief",
                "detail": _top,
            })
    except Exception as _e:                                   # noqa: BLE001
        logger.warning(f"alert signals, designs {scenario_id}: {_e}")
    return out


#: How much sooner than its full period a digest is due again. The digests run at the same
#: hour every day (ALERT_DIGESTS_SCHEDULE_AT), and `last_notified_at` is the moment the last
#: email went: the next day's run comes a few seconds short of one full day after it, and a
#: daily digest compared with exactly one day was not due, so it went every OTHER day (and a
#: weekly one every eighth day). Due after 20 hours for a daily digest, 6 days 20 hours for a
#: weekly one: still never twice in a day.
DIGEST_DUE_SLACK_HOURS = 4


def _digest_is_due(frequency: str | None, last_notified, now) -> bool:
    """Un abonnement est-il dû ? immediate = toujours ; daily/weekly selon le délai
    depuis la dernière notification, moins DIGEST_DUE_SLACK_HOURS ; jamais notifié = dû."""
    from datetime import timedelta
    if last_notified is None:
        return True
    if (frequency or "weekly") == "immediate":
        return True
    period = timedelta(days=1) if frequency == "daily" else timedelta(days=7)
    return now - last_notified >= period - timedelta(hours=DIGEST_DUE_SLACK_HOURS)


def digest_lang(value) -> str:
    """The language of a digest: "fr" or "en", English for anything else. PURE."""
    v = str(value or "").strip().lower()[:2]
    return v if v in ("fr", "en") else "en"


def _render_alert_digest(scenario_id: str, articles: list[dict], total_new: int,
                         base_url: str | None = None,
                         scenario_name: str | None = None,
                         first_digest: bool = False,
                         n_relevant: int | None = None,
                         n_linked: int | None = None,
                         signals: list[dict] | None = None,
                         can_model: bool = True,
                         unsubscribe_url: str | None = None,
                         n_unscored: int | None = None,
                         lang: str | None = None) -> tuple[str, str, str]:
    """(subject, html, text) d'un digest - liste les VRAIS nouveaux articles. Pur/testable.
    Utilise le NOM lisible du scénario (pas l'ID) et un lien PROFOND vers sa page
    (?scenario=<id>, ouvert directement par le front).

    `first_digest=True` : l'abonnement n'a JAMAIS été notifié, il n'y a donc pas de borne
    basse et rien n'est « nouveau » au sens de « depuis la dernière fois ». L'email dit
    alors ce qu'il est vraiment, un aperçu des articles les plus récents du scénario, au
    lieu d'annoncer le corpus entier comme une arrivée du jour.

    `n_relevant` : combien de ces articles passent le seuil de pertinence. Le total brut
    seul ne dit pas si trois d'entre eux comptent ou aucun.

    `n_unscored` : combien de ces articles liés n'ont PAS ENCORE de score. Comptés dans le
    dénominateur sans être dits, ils se lisaient « sous le seuil » : « 0 of 12 clear the
    relevance threshold » pour douze articles que personne n'avait scorés (audit
    reporting_living-5). Ils sont dits à part.

    `signals` : ce qui mérite une relecture (paramètres épidémiologiques rapportés,
    lacunes que les nouveaux articles comblent, devis qui relèvent le niveau de preuve). Formulés comme
    des INVITATIONS À VÉRIFIER : l'email ne peut pas savoir si le modèle a changé, seule
    une régénération le peut, et il le dit.

    `unsubscribe_url` : le lien signé qui désabonne sans clé (`unsubscribe_url`, plus bas),
    quand le serveur a son secret. Sans lui, le pied de l'email dit comment se désabonner
    depuis l'application : un abonné n'avait aucun moyen de le faire depuis l'email.

    `lang` : "fr" ou "en" (`digest_lang`), la langue de l'abonné, sinon celle de la revue
    (`_digest_lang_for`). Le digest partait en anglais seul (audit reporting_living-15)."""
    import html as _html
    from urllib.parse import quote as _q
    fr = digest_lang(lang) == "fr"

    def _t(en: str, fr_: str) -> str:
        return fr_ if fr else en

    label = (scenario_name or scenario_id).strip() or scenario_id
    if first_digest:
        noun = (_t("1 recent article", "1 article récent") if total_new == 1
                else _t(f"{total_new} recent articles", f"{total_new} articles récents"))
        subj = _t(f"[LiteRev] Alerts enabled - {label}: {noun}",
                  f"[LiteRev] Alertes activées - {label} : {noun}")
        intro = _t("This is the first notification for this scenario, so it shows its most "
                   "recent articles. Later ones will carry only what is new.",
                   "Ceci est la première notification de ce scénario : elle montre ses articles "
                   "les plus récents. Les suivantes ne porteront que ce qui est nouveau.")
    else:
        _n = (_t("new article", "nouvel article") if total_new == 1
              else _t("new articles", "nouveaux articles"))
        noun = f"{total_new} {_n}"
        subj = f"[LiteRev] {noun} - {label}"
        intro = ""
    scen_url = f"{(base_url or public_base_url()).rstrip('/')}/?scenario={_q(scenario_id, safe='')}"

    def _row(a):
        title = _html.escape(str(a.get("title") or "Article"))
        yr = f" ({a['year']})" if a.get("year") else ""
        href = a.get("url") or (f"https://doi.org/{a['doi']}" if a.get("doi") else scen_url)
        return f'<li style="margin:4px 0"><a href="{_html.escape(str(href))}" style="color:#16a34a">{title}</a>{yr}</li>'

    # Combien passent le seuil, et ce qui mérite une relecture.
    # Le dénominateur est la population qui PEUT être scorée (les articles liés au
    # scénario), pas le total annoncé, qui compte aussi ceux qu'une veille a ingérés sans
    # créer de lien. Les deux se confondaient, et l'email écrivait « 0 of 12 » pour
    # exactement les articles qu'une veille apporte. Ceux qui attendent encore leur score
    # sortent aussi du dénominateur : ils ne sont pas sous le seuil, ils ne sont pas lus.
    _rel_txt = ""
    _linked = n_linked if n_linked is not None else total_new
    _unscored = max(0, min(int(n_unscored or 0), int(_linked or 0)))
    _den = int(_linked or 0) - _unscored
    if n_relevant is not None and _den:
        _rel_txt = (_t(f"{n_relevant} of {_den} clear the relevance threshold.",
                       f"{n_relevant} sur {_den} passent le seuil de pertinence.")
                    if n_relevant != _den else
                    (_t(f"All {_den} clear the relevance threshold.",
                        f"Les {_den} passent le seuil de pertinence.")
                     if _den > 1 else _t("It clears the relevance threshold.",
                                         "Il passe le seuil de pertinence.")))
    if _unscored:
        _rel_txt += (" " if _rel_txt else "") + (
            _t("1 is not scored yet: it is neither above nor below the threshold until it is.",
               "1 n'est pas encore scoré : il n'est ni au-dessus ni en dessous du seuil tant qu'il ne l'est pas.")
            if _unscored == 1 else
            _t(f"{_unscored} are not scored yet: they are neither above nor below the threshold until they are.",
               f"{_unscored} ne sont pas encore scorés : ils ne sont ni au-dessus ni en dessous du seuil "
               "tant qu'ils ne le sont pas."))
    _unlinked = max(0, int(total_new or 0) - int(_linked or 0))
    if _unlinked:
        _rel_txt += _t(f" {_unlinked} more are in the library but not yet in this "
                       "scenario's corpus: they are scored by the next search.",
                       f" {_unlinked} de plus sont dans la bibliothèque mais pas encore dans le "
                       "corpus de ce scénario : la prochaine recherche les score.")
    _rel_txt = _rel_txt.strip()
    # Singular and plural written out, no "(s)": colleagues read these lines.
    # Ce qu'il faut relire dépend de ce que le scénario POSSÈDE. Une revue de
    # littérature n'a pas de spécification de modèle : l'envoyer la relire nommait la
    # seule chose que sa nature lui retire. Ses paramètres se relisent dans la
    # synthèse, où ils sont mis en commun.
    _param_tail = (_t(": the model specification is worth rereading",
                      " : la spécification du modèle mérite une relecture") if can_model
                   else _t(": the pooled parameters are worth rereading",
                           " : les paramètres mis en commun méritent une relecture"))
    _SIGNAL_LABELS = {
        "epidemic_parameters": (
            _t("article reporting an epidemiological parameter ({detail})",
               "article qui rapporte un paramètre épidémiologique ({detail})")
            + _param_tail,
            _t("articles reporting an epidemiological parameter ({detail})",
               "articles qui rapportent un paramètre épidémiologique ({detail})")
            + _param_tail),
        "gaps_filled": (
            _t("article that studies a pair the corpus had left as a gap ({detail})"
               ": the evidence gap map is worth rereading",
               "article qui étudie une paire que le corpus laissait comme lacune ({detail})"
               " : la carte des lacunes mérite une relecture"),
            _t("articles that study a pair the corpus had left as a gap ({detail})"
               ": the evidence gap map is worth rereading",
               "articles qui étudient une paire que le corpus laissait comme lacune ({detail})"
               " : la carte des lacunes mérite une relecture")),
        "strong_designs": (
            _t("study design that raises the level of evidence ({detail})"
               ": the evidence brief is worth rereading",
               "devis qui relève le niveau de preuve ({detail})"
               " : la synthèse des preuves mérite une relecture"),
            _t("study designs that raise the level of evidence ({detail})"
               ": the evidence brief is worth rereading",
               "devis qui relèvent le niveau de preuve ({detail})"
               " : la synthèse des preuves mérite une relecture")),
    }
    _sig_lines = []
    for sg in (signals or []):
        _tpl = _SIGNAL_LABELS.get(sg.get("code"))
        _n = sg.get("n")
        if not _tpl or not _n:
            continue
        _sig_lines.append(f"{_n} " + _tpl[0 if _n == 1 else 1]
                          .replace("{detail}", str(sg.get("detail") or "")))
    # La phrase qui empêche l'email de se lire comme un constat. Elle accompagne TOUJOURS
    # les signaux : ils sont calculés sans LLM, sur des faits déjà extraits, et ne peuvent
    # pas établir qu'une conclusion a changé.
    _sig_caveat = _t("These are leads to review, not findings: only regenerating the brief, "
                     + ("the variables or the SEIR projection " if can_model else "")
                     + "can tell you whether a conclusion actually changes.",
                     "Ce sont des pistes à vérifier, pas des constats : seule une régénération de la synthèse"
                     + (", des variables ou de la projection SEIR" if can_model else "")
                     + " peut dire si une conclusion change vraiment.")
    _open = _t("Open this scenario in LiteRev", "Ouvrir ce scénario dans LiteRev")
    _in_app = _UNSUBSCRIBE_IN_APP_FR if fr else _UNSUBSCRIBE_IN_APP
    _why = _t("You are receiving this because you subscribed to LiteRev alerts for this scenario.",
              "Vous recevez ce message parce que vous êtes abonné aux alertes LiteRev de ce scénario.")
    _unsub = _t("Unsubscribe from these alerts", "Se désabonner de ces alertes")

    shown = articles[:25]
    _more = _t(f"and {total_new - len(shown)} more.", f"et {total_new - len(shown)} de plus.")
    # `noun` porte DÉJÀ le nombre : le répéter donnait « 30 30 nouveaux articles ».
    more = (f'<p style="font-size:12px;color:#6b7280">{_more}</p>'
            if total_new > len(shown) else "")
    _intro_html = (f'<p style="font-size:13px;color:#4b5563">{_html.escape(intro)}</p>'
                   if intro else "")
    _button_html = (
        f'<p style="margin:14px 0"><a href="{_html.escape(scen_url)}" '
        'style="display:inline-block;background:#16a34a;color:#fff;text-decoration:none;'
        'font-weight:600;font-size:13px;padding:9px 16px;border-radius:8px">'
        f'{_html.escape(_open)}</a></p>'
    )
    html_body = (
        f'<html lang="{"fr" if fr else "en"}"><body style="font-family:system-ui,Arial,sans-serif;color:#111">'
        f'<h2 style="color:#14532d">LiteRev - {noun}</h2>'
        f'<p>{_t("Scenario", "Scénario")} <strong>{_html.escape(label)}</strong>{_t(":", " :")}</p>'
        f'{_intro_html}'
        + (f'<p style="font-size:13px;color:#166534;font-weight:600">{_html.escape(_rel_txt)}</p>'
           if _rel_txt else "")
        + (('<div style="margin:10px 0;padding:10px 12px;border-left:3px solid #f59e0b;'
            'background:#fffbeb">'
            '<p style="margin:0 0 6px;font-size:12px;font-weight:700;color:#92400e">'
            f'{_t("Worth rereading", "À relire")}</p><ul style="margin:0;padding-left:18px">'
            + "".join(f'<li style="font-size:12px;color:#78350f">{_html.escape(x)}</li>'
                      for x in _sig_lines)
            + f'</ul><p style="margin:6px 0 0;font-size:11px;color:#a16207">'
              f'{_html.escape(_sig_caveat)}</p></div>')
           if _sig_lines else "")
        # Le lien EST l'objet de l'email : bouton avant la liste, et rappel après, pour
        # qu'il reste atteignable sans dérouler vingt-cinq titres sur un téléphone.
        + _button_html
        + f'<ul>{"".join(_row(a) for a in shown)}</ul>{more}'
        + _button_html
        + f'<hr><p style="font-size:11px;color:#6b7280">{_html.escape(_why)} '
        + (f'<a href="{_html.escape(unsubscribe_url)}" style="color:#6b7280">'
           f'{_html.escape(_unsub)}</a>.'
           if unsubscribe_url else _html.escape(_in_app))
        + '</p></body></html>'
    )
    text_body = (_t(f"LiteRev - {noun} for the scenario \"{label}\":\n\n",
                    f"LiteRev - {noun} pour le scénario « {label} » :\n\n")
                 + (f"{intro}\n\n" if intro else "")
                 + (f"{_rel_txt}\n\n" if _rel_txt else "")
                 + ((_t("WORTH REREADING:", "À RELIRE :") + "\n" + "\n".join(f"- {x}" for x in _sig_lines)
                     + f"\n{_sig_caveat}\n\n") if _sig_lines else "")
                 + f"{_open}{_t(':', ' :')} {scen_url}\n\n"
                 + "\n".join(f"- {a.get('title', '')}" + (f" ({a['year']})" if a.get("year") else "") for a in shown)
                 + (f"\n{_more}" if total_new > len(shown) else "")
                 + f"\n\n{scen_url}\n"
                 + f"\n--\n{_why}\n"
                 + (f"{_unsub}{_t(':', ' :')} {unsubscribe_url}\n" if unsubscribe_url
                    else f"{_in_app}\n"))
    return subj, html_body, text_body


#: What the footer of a digest says when the server has no unsubscribe secret: the way out
#: that needs no link. The Alerts tab of a scenario unsubscribes an address (DELETE
#: /alerts/unsubscribe, with the key), and a subscriber without a key asks whoever gave
#: them access.
_UNSUBSCRIBE_IN_APP = ("To stop these emails, open this scenario in LiteRev, tab Alerts, and "
                       "unsubscribe your address there, or ask the person who gave you access "
                       "to LiteRev.")
_UNSUBSCRIBE_IN_APP_FR = ("Pour ne plus recevoir ces messages, ouvrez ce scénario dans LiteRev, onglet "
                          "Alertes, et désabonnez-y votre adresse, ou demandez-le à la personne qui "
                          "vous a donné accès à LiteRev.")


def _smtp_mode_for(port, security: str | None) -> str:
    """Mode de connexion SMTP : 'ssl' | 'starttls' | 'none'. Un SMTP_SECURITY
    explicite l'emporte ; sinon on l'infère du port (587/25 → STARTTLS, sinon SSL).
    Couvre GoDaddy Professional Email (smtpout.secureserver.net:465 SSL) ET
    Microsoft 365 (smtp.office365.com:587 STARTTLS)."""
    mode = (security or "").strip().lower()
    if mode in ("ssl", "starttls", "none"):
        return mode
    try:
        p = int(port)
    except (TypeError, ValueError):
        p = 465
    return "starttls" if p in (587, 25) else "ssl"


def _send_email_smtp(host: str, user: str, pw: str, to: str, subject: str, html_body: str, text_body: str,
                     port=None, security: str | None = None,
                     headers: dict[str, str] | None = None) -> None:
    """Envoi SMTP, port/mode configurables (env SMTP_PORT / SMTP_SECURITY ; défaut
    465 SSL). Lève en cas d'échec (l'appelant journalise). `headers` : des en-têtes de
    plus (List-Unsubscribe d'un digest)."""
    import smtplib
    from email.mime.text import MIMEText
    from email.mime.multipart import MIMEMultipart
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    for _k, _v in (headers or {}).items():
        msg[_k] = _v
    msg.attach(MIMEText(text_body, "plain"))
    msg.attach(MIMEText(html_body, "html"))
    port = int(port or os.getenv("SMTP_PORT") or 465)
    mode = _smtp_mode_for(port, security if security is not None else os.getenv("SMTP_SECURITY"))
    if mode == "ssl":
        with smtplib.SMTP_SSL(host, port, timeout=30) as server:
            if user:
                server.login(user, pw)
            server.sendmail(user, to, msg.as_string())
    else:
        with smtplib.SMTP(host, port, timeout=30) as server:
            server.ehlo()
            if mode == "starttls":
                server.starttls()
                server.ehlo()
            if user:
                server.login(user, pw)
            server.sendmail(user, to, msg.as_string())


def _process_alert_digests(scenario_id: str | None, dry_run: bool, respect_frequency: bool) -> dict[str, Any]:
    """Cœur commun de l'envoi des digests : pour chaque abonnement actif (et dû si
    respect_frequency), calcule les NOUVEAUX articles depuis last_notified_at, envoie
    l'email (sauf dry_run) et met à jour last_notified_at. Ne notifie pas si 0 nouveauté."""
    from datetime import datetime
    smtp_host, smtp_user, smtp_pass = os.getenv("SMTP_HOST", ""), os.getenv("SMTP_USER", ""), os.getenv("SMTP_PASS", "")
    # NAÏF (pas tz-aware) : `last_notified_at` est une colonne TIMESTAMP (sans fuseau)
    # → SQLAlchemy renvoie un datetime naïf ; soustraire un `now` aware levait
    # TypeError dans _digest_is_due dès le 2e passage (tous les digests daily/weekly
    # cessaient d'être envoyés). Cohérent avec les timestamps naïfs de la base.
    now = datetime.utcnow()
    try:
        with engine.connect() as conn:
            q = ("SELECT s.id, s.email, s.scenario_id, s.frequency, s.last_notified_at, "
                 # The digest's language: the subscriber's, else the review's, else English.
                 "COALESCE(s.lang, (SELECT us.pipeline_lang FROM user_scenarios us WHERE us.id = s.scenario_id)) "
                 "AS lang FROM alert_subscriptions s WHERE s.is_active = TRUE")
            params: dict[str, Any] = {}
            if scenario_id:
                q += " AND s.scenario_id = :sid"
                params["sid"] = scenario_id
            # Dans l'ordre des lignes : sur deux abonnements d'une même adresse au même
            # scénario (l'adresse écrite avec d'autres majuscules), c'est toujours le même
            # qui part.
            q += " ORDER BY s.id"
            subs = [dict(r) for r in conn.execute(text(q), params).mappings().all()]
    except Exception as e:
        return {"status": "error", "error": str(e), "processed": 0, "sent": 0}

    results, sent = [], 0
    seen: set[tuple[str, str]] = set()
    for sub in subs:
        _pair = (str(sub["email"] or "").strip().lower(), sub["scenario_id"])
        if _pair in seen:
            results.append({"email": sub["email"], "scenario_id": sub["scenario_id"],
                            "skipped": "duplicate"})
            continue
        seen.add(_pair)
        if respect_frequency and not _digest_is_due(sub.get("frequency"), sub.get("last_notified_at"), now):
            results.append({"email": sub["email"], "scenario_id": sub["scenario_id"], "skipped": "not_due"})
            continue
        # Jamais notifié : pas de borne basse, donc RIEN n'est « nouveau depuis la
        # dernière fois ». Le digest est un aperçu des articles les plus récents, et son
        # total est ce qu'il montre. Compter le corpus entier faisait annoncer « 2170
        # nouveaux articles » sur un scénario qui n'en avait pas gagné un seul depuis
        # l'inscription. Les abonnements créés à partir de maintenant partent avec
        # last_notified_at = NOW(), donc ce cas ne concerne que les lignes héritées.
        _since = sub.get("last_notified_at")
        _first = _since is None
        _n_linked = None
        _n_unscored = None
        try:
            with engine.connect() as conn:
                arts = _new_articles_for_scenario(conn, sub["scenario_id"], _since)
                # Le TOTAL, pas le nombre de lignes affichées : c'est lui que l'email annonce.
                total_new = (len(arts) if _first else
                             _count_new_articles_for_scenario(conn, sub["scenario_id"], _since))
                # Et la population qui peut être SCORÉE, qui est celle sur laquelle le
                # compte des pertinents porte réellement.
                _n_linked = _count_new_linked_articles(conn, sub["scenario_id"], _since)
                # Ceux d'entre eux qui attendent encore leur score : dits à part.
                _n_unscored = _count_new_unscored_articles(conn, sub["scenario_id"], _since)
        except Exception as e:
            logger.warning(f"digest new-articles {sub['scenario_id']}: {e}")
            arts, total_new = [], 0
        # Combien de ces articles PASSENT le seuil, et ce qui mérite une relecture.
        # « 300 nouveaux articles » sans cette ligne ne dit pas si trois d'entre eux
        # comptent ou aucun : c'est le seul chiffre sur lequel un relecteur décide
        # d'ouvrir l'application un matin chargé.
        try:
            _thr = _get_scenario_threshold(sub["scenario_id"])
            _sig = change_signals(sub["scenario_id"], _since, _thr)
        except Exception as e:                                # noqa: BLE001 - jamais bloquant
            logger.warning(f"digest signals {sub['scenario_id']}: {e}")
            _sig = {"new_relevant": None, "signals": []}
        if not arts:
            results.append({"email": sub["email"], "scenario_id": sub["scenario_id"], "new": 0, "sent": False})
            continue
        if dry_run:
            # `would_send` : la question que l'aperçu doit trancher. Sans elle, le dry run
            # court-circuitait AVANT le contrôle SMTP et répondait « dry_run » aussi bien
            # sur un serveur qui enverra que sur un serveur qui n'enverra jamais rien : le
            # seul prérequis qu'on venait vérifier était le seul qu'il taisait.
            results.append({"email": sub["email"], "scenario_id": sub["scenario_id"],
                            "new": total_new, "listed": len(arts), "sent": False,
                            "reason": "dry_run", "would_send": bool(smtp_host),
                            "first_digest": _first,
                            "new_relevant": _sig.get("new_relevant"),
                            "new_unscored": _n_unscored,
                            "lang": digest_lang(sub.get("lang")),
                            "signals": _sig.get("signals") or []})
            continue
        if not smtp_host:
            results.append({"email": sub["email"], "scenario_id": sub["scenario_id"],
                            "new": total_new, "listed": len(arts), "sent": False,
                            "reason": "smtp_not_configured"})
            continue
        try:
            _scen_name = _get_scenario_name(sub["scenario_id"])
        except Exception:
            _scen_name = None
        # `total_new` et NON len(arts) : le gabarit compare le total au nombre de lignes
        # pour écrire « et N de plus ». Lui passer le nombre de lignes comme total rendait
        # cette branche morte (N valait toujours 0) et faisait annoncer 25 au lieu de 300.
        # La nature du scénario, pour que le digest ne renvoie pas vers une moitié de
        # l'application que ce scénario n'a pas. Illisible : on suppose tout, comme
        # partout ailleurs, un email ne doit pas être le premier à retirer quelque chose.
        try:
            from .scenario_store import CAP_MODEL, scenario_can
            _can_model = scenario_can(sub["scenario_id"], CAP_MODEL)
        except Exception:                                             # noqa: BLE001
            _can_model = True
        # Le lien qui désabonne sans clé, signé pour CETTE ligne et CETTE adresse ; None
        # sans secret, et le pied de l'email dit alors comment le faire depuis l'application.
        _lang = digest_lang(sub.get("lang"))
        _unsub = unsubscribe_url(sub["id"], sub["email"])
        subj, html_body, text_body = _render_alert_digest(
            sub["scenario_id"], arts, total_new, scenario_name=_scen_name,
            first_digest=_first, n_relevant=_sig.get("new_relevant"),
            n_linked=_n_linked,
            signals=_sig.get("signals") or [], can_model=_can_model,
            unsubscribe_url=_unsub, n_unscored=_n_unscored, lang=_lang)
        try:
            _send_email_smtp(smtp_host, smtp_user, smtp_pass, sub["email"], subj, html_body, text_body,
                             headers=list_unsubscribe_headers(_unsub))
            with engine.begin() as conn:
                conn.execute(text("UPDATE alert_subscriptions SET last_notified_at = NOW() WHERE id = :id"), {"id": sub["id"]})
            sent += 1
            results.append({"email": sub["email"], "scenario_id": sub["scenario_id"],
                            "new": total_new, "listed": len(arts), "sent": True,
                            "first_digest": _first,
                            "new_relevant": _sig.get("new_relevant")})
        except Exception as e:
            logger.error(f"digest email {sub['email']}: {e}")
            results.append({"email": sub["email"], "scenario_id": sub["scenario_id"],
                            "new": total_new, "listed": len(arts), "sent": False,
                            "reason": f"error: {e}"})

    status = "sent" if (not dry_run and sent) else ("dry_run" if dry_run else ("not_configured" if not smtp_host else "no_new_articles"))
    return {"status": status, "subscriptions": len(subs), "processed": len(results), "sent": sent,
            "dry_run": dry_run,
            # Au niveau de la réponse aussi : un aperçu qui ne dit pas si SMTP est
            # configuré ne permet pas de décider s'il est sûr d'activer le cron.
            "smtp_configured": bool(smtp_host),
            # Et si l'email portera son lien de désabonnement (ALERT_UNSUBSCRIBE_SECRET).
            "unsubscribe_link": _unsubscribe_secret() is not None,
            "results": results}


@app.post("/alerts/send-digest")
def send_alert_digest(scenario_id: str | None = None, dry_run: bool = True,
                      _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Envoie (ou simule en dry_run) les digests aux abonnés d'un scénario (ou de tous) :
    liste les VRAIS nouveaux articles depuis la dernière notification et met à jour
    last_notified_at. Ignore les abonnements sans nouveauté. Ignore la fréquence
    (envoi forcé) - pour la cadence automatique, voir /alerts/run-digests."""
    return _process_alert_digests(scenario_id, dry_run=dry_run, respect_frequency=False)


@app.post("/alerts/run-digests")
def run_due_alert_digests(dry_run: bool = False, force: bool = False,
                          _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Traite tous les abonnements DUS selon leur fréquence (daily/weekly/immediate), pour
    notifier les utilisateurs des nouveaux articles de LEURS scénarios.

    Le worker de l'API le fait chaque jour à ALERT_DIGESTS_SCHEDULE_AT (07:10 à Genève,
    api/scheduled_jobs.py). L'ancien cron (`/etc/cron.d/literev-alerts`) appelle encore cette
    route tant qu'il n'est pas retiré : un appel qui n'est pas un essai à blanc prend le
    verrou du jour (`scheduled_job_run`), si bien que les digests ne partent qu'une fois par
    jour, quel que soit le premier des deux. `force=true` les relance quand même, inscrit
    comme une exécution à la main ; `dry_run=true` n'écrit rien."""
    if dry_run:
        return _process_alert_digests(None, dry_run=True, respect_frequency=True)
    from .scheduled_jobs import JOB_ALERT_DIGESTS, SERVER_WIDE, digest_outcome, run_recorded
    status, result = run_recorded(
        JOB_ALERT_DIGESTS, SERVER_WIDE,
        lambda: _process_alert_digests(None, dry_run=False, respect_frequency=True),
        triggered_by="manual" if force else "cron", outcome=digest_outcome)
    if status == "skipped":
        return {"status": "already_ran_today", "subscriptions": None, "processed": 0, "sent": 0,
                "dry_run": False, "results": [],
                "message": "The digests already went out today (the API's schedule or this route); "
                           "force=true sends the due ones again."}
    if status == "unlocked":
        # The record cannot be read: the digests go as before, unrecorded (each subscription's
        # `last_notified_at` still keeps a digest from carrying the same articles twice).
        return _process_alert_digests(None, dry_run=False, respect_frequency=True)
    if status == "failed":
        return {"status": "error", "error": str(result), "processed": 0, "sent": 0}
    return result


# ─── The unsubscribe link of a digest, which needs no key (WP-33) ────────────────────
# A subscriber had no way out of the digests from the email: every route needs a key since
# 31 October 2026, and the keyed DELETE takes an address and a scenario a subscriber does not
# type. Each digest now carries a link signed for its subscription: an HMAC-SHA256, under a
# server secret, over (the subscription's id, its address). The link names the id alone; the
# address stays in the database, and the signature binds the two. It works without a key
# (core.OPEN_ROUTES), and it is the only thing that route accepts.
#
# The link leads to a page that asks, and the button on it unsubscribes (a POST to the same
# address). A GET that unsubscribed at once would be clicked by the link scanners of mail
# services (Microsoft's Safe Links among them) before the subscriber ever opened the email,
# and the subscription would vanish unseen. Mail clients that offer their own button use the
# List-Unsubscribe headers (RFC 2369, RFC 8058: a POST to the same address).

#: The secret is ALERT_UNSUBSCRIBE_SECRET, at least UNSUBSCRIBE_SECRET_MIN_CHARS long
#: (`openssl rand -hex 32`, docs/ops-runbook.md, section 10). Unset or shorter, a digest
#: carries no link and says how to unsubscribe from the app, and the route answers 404.
#: Changing it voids every link already sent: they answer 400, and the app's way remains.
UNSUBSCRIBE_SECRET_MIN_CHARS = 32
#: An id, a dot, and the 43 characters of an unpadded base64url SHA-256.
_TOKEN_RE = re.compile(r"^([1-9][0-9]{0,9})\.([A-Za-z0-9_-]{43})$")
#: The same for an email of a forecast's alert levels (api/forecast_sharing.py): an `f`, then
#: the id of its `forecast_subscriptions` row, signed in a domain of its own.
_FORECAST_TOKEN_RE = re.compile(r"^f([1-9][0-9]{0,9})\.([A-Za-z0-9_-]{43})$")
#: `alert_subscriptions.id` is a SERIAL: a larger number names no row and would not bind.
_MAX_SUBSCRIPTION_ID = 2**31 - 1
#: Per client address: the route's own ceiling, and the refused tokens after which every
#: attempt is refused for a while (the admin key's rule, `core._FailedAttempts`).
_unsubscribe_limiter = InMemoryRateLimiter(requests_limit=30, window_seconds=60)
unsubscribe_failures = _FailedAttempts(20, 600)


def _unsubscribe_secret() -> bytes | None:
    """The secret, read at each call (never kept, never logged), or None when unset or too short."""
    value = (os.getenv("ALERT_UNSUBSCRIBE_SECRET") or "").strip()
    return value.encode("utf-8") if len(value) >= UNSUBSCRIBE_SECRET_MIN_CHARS else None


def _token_signature(secret: bytes, sub_id: int, email: str, domain: str = "alert") -> str:
    message = f"literev-{domain}-unsubscribe:v1:{int(sub_id)}:{email}".encode("utf-8")
    mac = _hmac.new(secret, message, _hashlib.sha256).digest()
    return _base64.urlsafe_b64encode(mac).rstrip(b"=").decode("ascii")


def unsubscribe_token(sub_id, email) -> str | None:
    """The token of one subscription, over its id and its address as stored; None without
    the secret."""
    secret = _unsubscribe_secret()
    if secret is None or sub_id is None or not email:
        return None
    return f"{int(sub_id)}.{_token_signature(secret, int(sub_id), str(email))}"


def forecast_unsubscribe_token(sub_id, email) -> str | None:
    """The token of one forecast subscription (`forecast_subscriptions`); None without the secret."""
    secret = _unsubscribe_secret()
    if secret is None or sub_id is None or not email:
        return None
    return f"f{int(sub_id)}.{_token_signature(secret, int(sub_id), str(email), 'forecast')}"


def forecast_unsubscribe_url(sub_id, email, base_url: str) -> str | None:
    token = forecast_unsubscribe_token(sub_id, email)
    return f"{base_url}/api/alerts/unsubscribe?token={token}" if token else None


def unsubscribe_url(sub_id, email, base_url: str = "https://literev-scenario.com") -> str | None:
    """The link a digest carries: the site's /api/, which nginx relays to the API."""
    token = unsubscribe_token(sub_id, email)
    return f"{base_url}/api/alerts/unsubscribe?token={token}" if token else None


def list_unsubscribe_headers(url: str | None) -> dict[str, str]:
    """The headers that let a mail client offer its own unsubscribe button (RFC 2369), which
    sends one POST to the link (RFC 8058); none without a link."""
    if not url:
        return {}
    return {"List-Unsubscribe": f"<{url}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}


def subscription_for_token(token) -> dict | None:
    """The subscription a token names, or None for anything that does not verify: no
    secret, a malformed token, an unknown id, a signature that does not match. An unknown id
    is checked against an empty address all the same, so that it takes the path of a wrong
    signature; the caller answers every None the same way."""
    secret = _unsubscribe_secret()
    if secret is not None and isinstance(token, str) and token.startswith("f"):
        return _forecast_subscription_for_token(secret, token)
    m = _TOKEN_RE.match(token) if (secret is not None and isinstance(token, str)) else None
    if m is None or int(m.group(1)) > _MAX_SUBSCRIPTION_ID:
        return None
    sub_id = int(m.group(1))
    with engine.connect() as conn:
        row = conn.execute(text(
            "SELECT id, email, scenario_id, is_active FROM alert_subscriptions WHERE id = :id"
        ), {"id": sub_id}).mappings().first()
    expected = _token_signature(secret, sub_id, str(row["email"]) if row else "")
    if not _hmac.compare_digest(expected.encode("ascii"), m.group(2).encode("ascii")) or row is None:
        return None
    return dict(row)


def _forecast_subscription_for_token(secret: bytes, token: str) -> dict | None:
    """A forecast's subscription, as `subscription_for_token` reads a review's: `kind`
    forecast, and the forecast's name for the page."""
    m = _FORECAST_TOKEN_RE.match(token)
    if m is None or int(m.group(1)) > _MAX_SUBSCRIPTION_ID:
        return None
    sub_id = int(m.group(1))
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT s.id, s.email, s.forecast_id, s.is_active, f.name AS forecast_name
              FROM forecast_subscriptions s LEFT JOIN forecasts f ON f.id = s.forecast_id WHERE s.id = :id
        """), {"id": sub_id}).mappings().first()
    expected = _token_signature(secret, sub_id, str(row["email"]) if row else "", "forecast")
    if not _hmac.compare_digest(expected.encode("ascii"), m.group(2).encode("ascii")) or row is None:
        return None
    return {**dict(row), "kind": "forecast"}


def _unsubscribe_lang(request: Request, lang: str | None) -> str:
    """The subscriber's language: `?lang=` when it names one, else the first of French or
    English their browser prefers (Accept-Language), else English, the digest's language."""
    if isinstance(lang, str) and lang.strip().lower()[:2] in ("fr", "en"):
        return lang.strip().lower()[:2]
    best, best_q = "en", -1.0
    for part in (request.headers.get("accept-language") or "").split(",")[:20]:
        tag, _, params = part.strip().partition(";")
        q = 1.0
        if params.strip().startswith("q="):
            try:
                q = float(params.strip()[2:])
            except ValueError:
                q = 0.0
        primary = tag.strip().lower().split("-")[0]
        if primary in ("fr", "en") and q > best_q:
            best, best_q = primary, q
    return best


def _mask_email(email) -> str:
    """The address as the page shows it: a forwarded link does not spell it out."""
    local, _, domain = str(email or "").partition("@")
    return f"{local[:1]}***@{domain}" if domain else "***"


_UNSUBSCRIBE_TEXT = {
    "fr": {
        "title": "Alertes LiteRev",
        "confirm": ("Se désabonner de ces alertes ?",
                    "L'adresse {email} ne recevra plus les alertes du scénario « {scenario} »."),
        "button": "Me désabonner",
        "unsubscribed": ("Désabonnement enregistré",
                         "L'adresse {email} ne reçoit plus les alertes du scénario « {scenario} ». "
                         "Pour vous réabonner, ouvrez ce scénario dans LiteRev, onglet Alertes."),
        "invalid": ("Lien non valable",
                    "Ce lien de désabonnement n'est pas valable. Pour vous désabonner, ouvrez le "
                    "scénario dans LiteRev, onglet Alertes, ou demandez-le à la personne qui vous "
                    "a donné accès à LiteRev."),
        "confirm_forecast": ("Se désabonner de ces emails ?",
                             "L'adresse {email} ne recevra plus d'email quand un niveau d'alerte de la "
                             "prévision « {scenario} » change."),
        "unsubscribed_forecast": ("Désabonnement enregistré",
                                  "L'adresse {email} ne reçoit plus d'email quand un niveau d'alerte de la "
                                  "prévision « {scenario} » change. Pour vous réabonner, ouvrez cette "
                                  "prévision dans LiteRev, onglet Partage."),
        "busy": ("Trop de tentatives",
                 "Trop de tentatives depuis cette adresse : réessayez dans quelques minutes."),
        "error": ("Désabonnement impossible pour l'instant",
                  "Le désabonnement n'a pas pu être enregistré : réessayez dans quelques minutes."),
    },
    "en": {
        "title": "LiteRev alerts",
        "confirm": ("Unsubscribe from these alerts?",
                    "The address {email} will no longer receive the alerts of the scenario "
                    "\"{scenario}\"."),
        "button": "Unsubscribe",
        "unsubscribed": ("You are unsubscribed",
                         "The address {email} no longer receives the alerts of the scenario "
                         "\"{scenario}\". To subscribe again, open this scenario in LiteRev, tab Alerts."),
        "invalid": ("This link is not valid",
                    "This unsubscribe link is not valid. To unsubscribe, open the scenario in "
                    "LiteRev, tab Alerts, or ask the person who gave you access to LiteRev."),
        "confirm_forecast": ("Unsubscribe from these emails?",
                             "The address {email} will no longer receive an email when an alert level "
                             "of the forecast \"{scenario}\" changes."),
        "unsubscribed_forecast": ("You are unsubscribed",
                                  "The address {email} no longer receives an email when an alert level of "
                                  "the forecast \"{scenario}\" changes. To subscribe again, open this "
                                  "forecast in LiteRev, tab Sharing."),
        "busy": ("Too many attempts",
                 "Too many attempts from this address: try again in a few minutes."),
        "error": ("Unsubscribing is not possible right now",
                  "The unsubscription could not be saved: try again in a few minutes."),
    },
}

#: The page asks nothing of another site: no script, no image, its own style, a form that
#: posts back to itself; never cached, never indexed, and its address (which carries the
#: token) never sent along as a referrer.
_PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex",
    "Content-Security-Policy": ("default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                                "base-uri 'none'; frame-ancestors 'none'"),
}


def _unsubscribe_answer(request: Request, lang: str, state: str, *, status: int = 200,
                        email: str | None = None, scenario: str | None = None,
                        headers: dict[str, str] | None = None, forecast: bool = False):
    """A small page for a browser, JSON for anything else, in `lang`; `forecast` for the
    emails of a forecast's alert levels."""
    texts = _UNSUBSCRIBE_TEXT[lang]
    heading, para = texts.get(f"{state}_forecast" if forecast else state) or texts[state]
    para = para.format(email=email or "", scenario=scenario or "")
    all_headers = {**_PAGE_HEADERS, **(headers or {})}
    if "text/html" not in (request.headers.get("accept") or "").lower():
        body: dict[str, Any] = {"status": state, "lang": lang}
        body["detail" if status >= 400 else "message"] = para
        if email:
            body["email"] = email
        if scenario:
            body["scenario"] = scenario
        if state == "confirm":
            body["confirm"] = {"method": "POST"}       # to this same address
        return JSONResponse(body, status_code=status, headers=all_headers)
    esc = _html_mod.escape
    form = (f'<form method="post"><button type="submit">{esc(texts["button"])}</button></form>'
            if state == "confirm" else "")
    page = (
        f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{esc(texts["title"])}</title>'
        '<style>:root{color-scheme:light dark}'
        'body{font-family:system-ui,Arial,sans-serif;max-width:32rem;margin:3rem auto;'
        'padding:0 1rem;line-height:1.5}h1{font-size:1.25rem}'
        'button{font:inherit;font-weight:600;padding:.5rem 1rem;border-radius:.5rem;cursor:pointer}'
        '</style></head><body>'
        f'<p>{esc(texts["title"])}</p><h1>{esc(heading)}</h1><p>{esc(para)}</p>{form}'
        '</body></html>'
    )
    return HTMLResponse(page, status_code=status, headers=all_headers)


def _unsubscribe_by_token(request: Request, token: str | None, lang: str | None, *, confirm: bool):
    if _unsubscribe_secret() is None:
        # No secret, no link was ever sent: the route does not exist on this server.
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    lang = _unsubscribe_lang(request, lang)
    ip = client_ip(request)
    if unsubscribe_failures.blocked(ip):
        return _unsubscribe_answer(request, lang, "busy", status=429,
                                   headers={"Retry-After": str(unsubscribe_failures.window_s)})
    if not _unsubscribe_limiter.is_allowed(ip):
        return _unsubscribe_answer(request, lang, "busy", status=429,
                                   headers={"Retry-After": str(_unsubscribe_limiter.window_seconds)})
    try:
        sub = subscription_for_token(token)
    except Exception as e:                                    # noqa: BLE001 - the database
        logger.warning(f"alerts: an unsubscribe link could not be checked ({type(e).__name__})")
        return _unsubscribe_answer(request, lang, "error", status=503)
    if sub is None:
        # One answer for every token that does not verify: which part was wrong is not said.
        unsubscribe_failures.record(ip)
        logger.info("alerts: an unsubscribe link that does not verify was refused")
        return _unsubscribe_answer(request, lang, "invalid", status=400)
    forecast = sub.get("kind") == "forecast"
    if forecast:
        scenario = sub.get("forecast_name") or sub["forecast_id"]
    else:
        sid = sub["scenario_id"]
        try:
            scenario = _get_scenario_name(sid) or sid
        except Exception:                                     # noqa: BLE001 - a name, not a refusal
            scenario = sid
    masked = _mask_email(sub["email"])
    if confirm and sub.get("is_active"):
        table = "forecast_subscriptions" if forecast else "alert_subscriptions"
        try:
            with engine.begin() as conn:
                conn.execute(text(f"UPDATE {table} SET is_active = FALSE WHERE id = :id AND email = :email"),
                             {"id": sub["id"], "email": sub["email"]})
        except Exception as e:                                # noqa: BLE001
            logger.warning(f"alerts: subscription {sub['id']} could not be left ({type(e).__name__})")
            return _unsubscribe_answer(request, lang, "error", status=503)
        logger.info(f"alerts: {'forecast ' if forecast else ''}subscription {sub['id']} left by its unsubscribe link")
    state = "unsubscribed" if (confirm or not sub.get("is_active")) else "confirm"
    return _unsubscribe_answer(request, lang, state, email=masked, scenario=scenario, forecast=forecast)


@app.get("/alerts/unsubscribe")
def unsubscribe_by_token_page(request: Request, token: str | None = None,
                              lang: str | None = None):
    """The link of a digest, without a key: asks, and its button unsubscribes (POST). A link
    already used says the address is unsubscribed. 400 for any token that does not verify,
    404 when the server has no ALERT_UNSUBSCRIBE_SECRET."""
    return _unsubscribe_by_token(request, token, lang, confirm=False)


@app.post("/alerts/unsubscribe")
def unsubscribe_by_token(request: Request, token: str | None = None, lang: str | None = None):
    """The unsubscription itself, without a key: the button of the page above, and the
    one-click POST of a mail client (RFC 8058). Idempotent."""
    return _unsubscribe_by_token(request, token, lang, confirm=True)
