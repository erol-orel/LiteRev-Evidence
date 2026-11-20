"""Who shares a forecast, and who hears of its alert levels (forecast phase F5, 20 November 2026).

A forecast has an owner (the key that made it, and the master key), and people join it by
invitation, as a review's members do (api/members.py), with one of two roles:

- viewer: reads everything the forecast shows (Today, Season, Decisions, Evidence, Data,
  Model, Setup) and logs nothing;
- decider: reads the same, and logs the decisions taken on its levels (`POST .../decisions`).

Everything else (a run or scores by hand, the services, the feeds, the evidence links, the
services' counts, the access log, the members and the invitations) stays the owner's
(api/forecasts.py, `fc_load`). An invitation is a link `#invite=lrf_...`, its token shown
once and kept as its SHA-256 only, valid 14 days by default and used once; the two open
routes of the reviews' invitations (`/invitations/preview`, `/invitations/accept`) answer it
by its prefix, and a person without a key receives one of their own (`api_users.guest`),
which opens the forecasts and reviews it was invited to and starts none. The services' front
door (#ops) opens the forecasts a key was invited to.

Anyone who opens a forecast may ask for an email when one of its alert levels changes
(`forecast_subscriptions`): after a run whose levels changed, now or at the high end, one email
per address, naming the services and their levels, never a count (the services' own counts
may be under a data agreement), with a link to #ops and a link that unsubscribes without a key
(api/alerts.py, the digests' signed links, in a domain of their own). Each email is kept in
`forecast_notifications`, sent, failed or not sent for want of SMTP; a member removed, or a
key revoked, receives nothing more.
"""
from __future__ import annotations

import hashlib
import html as _html
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import text

from .alerts import _clean_email, _mask_email, _send_email_smtp, forecast_unsubscribe_url, list_unsubscribe_headers
from .core import (MASTER_ACTOR, actor_name_sql, actor_of, app, caller_of, engine, forget_access_cache, logger,
                   public_base_url, redact_keys, say, user_key_failures)
from .forecasts import FORECAST_MEMBER_ROLES, FORECAST_OWNER, fc_iso, fc_json, fc_load
from .members import (FORECAST_INVITATION_PREFIX, GUEST_NAME_MAX, INVITATION_DAYS_DEFAULT, INVITATION_DAYS_MAX,
                      OPEN_INVITATIONS_MAX, InvitationTokenIn, accepting_caller, invitation_state, make_guest_key,
                      refuse_if_blocked)

#: Addresses one forecast may email when a level changes.
FORECAST_SUBSCRIPTIONS_MAX = 50
FORECAST_EMAIL_LANGS = ("fr", "en")


class ForecastMemberRoleIn(BaseModel):
    role: str


class ForecastInvitationIn(BaseModel):
    role: str
    label: str | None = None
    days: int | None = None


class ForecastSubscriptionIn(BaseModel):
    email: str
    lang: str | None = None


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _check_role(role: str | None) -> str:
    r = (role or "").strip().lower()
    if r not in FORECAST_MEMBER_ROLES:
        raise HTTPException(status_code=422, detail=say(
            f"role must be one of {', '.join(FORECAST_MEMBER_ROLES)}",
            f"le rôle doit être l'un de {', '.join(FORECAST_MEMBER_ROLES)}"))
    return r


def _not_a_member() -> HTTPException:
    return HTTPException(status_code=404, detail=say("Not a member of this forecast",
                                                     "Pas membre de cette prévision"))


def _invitation_out(r: dict[str, Any]) -> dict[str, Any]:
    return {"id": int(r["id"]), "role": r["role"], "label": r.get("label"),
            "created_at": fc_iso(r.get("created_at")), "expires_at": fc_iso(r.get("expires_at")),
            "created_by_name": r.get("created_by_name"), "state": invitation_state(r)}


# ── Members ──────────────────────────────────────────────────────────────────

@app.get("/forecasts/{forecast_id}/members")
def list_forecast_members(forecast_id: str, request: Request = None) -> dict[str, Any]:
    """Who shares this forecast: its owner, its members with their role, and, for its owner,
    the invitations not yet used (never their token). Any member reads it."""
    row = fc_load(forecast_id, request)
    my_role = row["_role"]
    with engine.connect() as c:
        owner_name = (c.execute(text("SELECT name FROM api_users WHERE id = :u"), {"u": row["owner_user_id"]}).scalar()
                      if row.get("owner_user_id") else None)
        members = c.execute(text(f"""
            SELECT m.user_id, u.name, m.role, COALESCE(u.guest, FALSE) AS guest, m.created_at,
                   {actor_name_sql('m.added_by')} AS added_by_name, (u.revoked_at IS NOT NULL) AS revoked
              FROM forecast_members m LEFT JOIN api_users u ON u.id = m.user_id
             WHERE m.forecast_id = :f ORDER BY m.created_at, m.user_id
        """), {"f": forecast_id}).mappings().all()
        invitations = []
        if my_role == FORECAST_OWNER:
            invitations = c.execute(text(f"""
                SELECT id, role, label, created_at, expires_at, accepted_at, revoked_at,
                       {actor_name_sql('created_by')} AS created_by_name
                  FROM forecast_invitations
                 WHERE forecast_id = :f AND accepted_at IS NULL AND revoked_at IS NULL AND expires_at > NOW()
                 ORDER BY created_at DESC
            """), {"f": forecast_id}).mappings().all()
    return {
        "forecast_id": forecast_id,
        "my_role": my_role,
        "owner": {"id": row.get("owner_user_id"), "name": owner_name, "master": row.get("owner_user_id") is None},
        "members": [{"user_id": m["user_id"], "name": m["name"], "role": m["role"], "guest": bool(m["guest"]),
                     "revoked": bool(m["revoked"]), "added_at": fc_iso(m["created_at"]),
                     "added_by_name": m["added_by_name"]} for m in members],
        "invitations": [_invitation_out(dict(i)) for i in invitations],
        "roles": list(FORECAST_MEMBER_ROLES),
    }


def _stop_emails_of(conn, forecast_id: str, user_id: str) -> None:
    """A member who leaves, or is removed, receives no more email about this forecast."""
    conn.execute(text("UPDATE forecast_subscriptions SET is_active = FALSE WHERE forecast_id = :f AND actor = :u"),
                 {"f": forecast_id, "u": user_id})


@app.put("/forecasts/{forecast_id}/members/{user_id}")
def set_forecast_member_role(forecast_id: str, user_id: str, payload: ForecastMemberRoleIn,
                             request: Request = None) -> dict[str, Any]:
    """The owner gives a member the other role. 404 for someone who is not a member."""
    fc_load(forecast_id, request, need="own")
    role = _check_role(payload.role)
    with engine.begin() as c:
        n = c.execute(text("UPDATE forecast_members SET role = :r WHERE forecast_id = :f AND user_id = :u"),
                      {"r": role, "f": forecast_id, "u": user_id}).rowcount
    if not n:
        raise _not_a_member()
    logger.info(f"forecast members: {user_id} is now {role} of {forecast_id}")
    return list_forecast_members(forecast_id, request)


@app.delete("/forecasts/{forecast_id}/members/me")
def leave_forecast(forecast_id: str, request: Request = None) -> dict[str, Any]:
    """A member leaves the forecast; its owner cannot (409)."""
    row = fc_load(forecast_id, request)
    if row["_role"] == FORECAST_OWNER:
        raise HTTPException(status_code=409, detail=say("The owner of a forecast cannot leave it",
                                                        "Le propriétaire d'une prévision ne peut pas la quitter"))
    uid = caller_of(request).user_id
    with engine.begin() as c:
        c.execute(text("DELETE FROM forecast_members WHERE forecast_id = :f AND user_id = :u"),
                  {"f": forecast_id, "u": uid})
        _stop_emails_of(c, forecast_id, uid)
    logger.info(f"forecast members: {uid} left {forecast_id}")
    return {"forecast_id": forecast_id, "left": True}


@app.delete("/forecasts/{forecast_id}/members/{user_id}")
def remove_forecast_member(forecast_id: str, user_id: str, request: Request = None) -> dict[str, Any]:
    """The owner removes a member: the forecast leaves that key's list at once, and its emails
    stop. A key made by an invitation stays (the admin panel revokes keys)."""
    fc_load(forecast_id, request, need="own")
    with engine.begin() as c:
        n = c.execute(text("DELETE FROM forecast_members WHERE forecast_id = :f AND user_id = :u"),
                      {"f": forecast_id, "u": user_id}).rowcount
        if n:
            _stop_emails_of(c, forecast_id, user_id)
    if not n:
        raise _not_a_member()
    logger.info(f"forecast members: {user_id} removed from {forecast_id}")
    return list_forecast_members(forecast_id, request)


# ── Invitations ──────────────────────────────────────────────────────────────

@app.post("/forecasts/{forecast_id}/invitations", status_code=201)
def create_forecast_invitation(forecast_id: str, payload: ForecastInvitationIn,
                               request: Request = None) -> dict[str, Any]:
    """The owner invites someone, as a viewer or a decider: the answer carries the token this
    once, which the interface turns into a link. `label` says for whom (the owner's note);
    `days` how long it waits (14 by default, 60 at most)."""
    fc_load(forecast_id, request, need="own")
    role = _check_role(payload.role)
    days = payload.days if payload.days is not None else INVITATION_DAYS_DEFAULT
    if not isinstance(days, int) or not 1 <= days <= INVITATION_DAYS_MAX:
        raise HTTPException(status_code=422, detail=say(
            f"days must be between 1 and {INVITATION_DAYS_MAX}", f"days doit être entre 1 et {INVITATION_DAYS_MAX}"))
    label = " ".join(str(payload.label or "").split())[:120] or None
    token = FORECAST_INVITATION_PREFIX + secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(days=days)
    with engine.begin() as c:
        n_open = c.execute(text("""
            SELECT count(*) FROM forecast_invitations
             WHERE forecast_id = :f AND accepted_at IS NULL AND revoked_at IS NULL AND expires_at > NOW()
        """), {"f": forecast_id}).scalar() or 0
        if n_open >= OPEN_INVITATIONS_MAX:
            raise HTTPException(status_code=409, detail=say(
                f"This forecast already has {n_open} invitations waiting: revoke some first",
                f"Cette prévision a déjà {n_open} invitations en attente : révoquez-en d'abord"))
        row = c.execute(text(f"""
            INSERT INTO forecast_invitations (forecast_id, token_hash, role, label, created_by, expires_at)
            VALUES (:f, :h, :role, :label, :by, :exp)
            RETURNING id, role, label, created_at, expires_at, accepted_at, revoked_at,
                      {actor_name_sql('created_by')} AS created_by_name
        """), {"f": forecast_id, "h": _token_hash(token), "role": role, "label": label,
               "by": actor_of(request), "exp": expires}).mappings().first()
    logger.info(f"forecast members: invitation {row['id']} ({role}) made for {forecast_id}")
    return {"invitation": _invitation_out(dict(row)), "token": token}


@app.delete("/forecasts/{forecast_id}/invitations/{invitation_id}")
def revoke_forecast_invitation(forecast_id: str, invitation_id: int, request: Request = None) -> dict[str, Any]:
    """The owner revokes an invitation not yet used: its link stops working."""
    fc_load(forecast_id, request, need="own")
    with engine.begin() as c:
        row = c.execute(text(f"""
            UPDATE forecast_invitations SET revoked_at = COALESCE(revoked_at, NOW())
             WHERE id = :id AND forecast_id = :f AND accepted_at IS NULL
            RETURNING id, role, label, created_at, expires_at, accepted_at, revoked_at,
                      {actor_name_sql('created_by')} AS created_by_name
        """), {"id": invitation_id, "f": forecast_id}).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail=say("No such invitation waiting",
                                                        "Aucune invitation de ce numéro en attente"))
    return {"invitation": _invitation_out(dict(row))}


# ── The two open routes, for a forecast's token (api/members.py dispatches) ──

_GONE = {
    "accepted": ("This invitation was already used. Ask the forecast's owner for a new one.",
                 "Cette invitation a déjà servi. Demandez-en une nouvelle au propriétaire de la prévision."),
    "expired": ("This invitation has expired. Ask the forecast's owner for a new one.",
                "Cette invitation a expiré. Demandez-en une nouvelle au propriétaire de la prévision."),
    "revoked": ("This invitation was withdrawn by the forecast's owner.",
                "Cette invitation a été retirée par le propriétaire de la prévision."),
}


def _find(conn, token: str | None, request: Request, *, lock: bool = False) -> dict[str, Any]:
    ip = refuse_if_blocked(request)
    t = (token or "").strip()
    row = None
    if t.startswith(FORECAST_INVITATION_PREFIX) and len(t) <= 120:
        row = conn.execute(text(f"""
            SELECT i.id, i.forecast_id, i.role, i.created_by, i.created_at, i.expires_at, i.accepted_at,
                   i.revoked_at, f.name AS forecast_name, f.owner_user_id, f.status AS forecast_status,
                   {actor_name_sql('i.created_by')} AS created_by_name
              FROM forecast_invitations i LEFT JOIN forecasts f ON f.id = i.forecast_id
             WHERE i.token_hash = :h {'FOR UPDATE OF i' if lock else ''}
        """), {"h": _token_hash(t)}).mappings().first()
    if row is None:
        user_key_failures.record(ip)
        raise HTTPException(status_code=404, detail=say("This invitation does not exist",
                                                        "Cette invitation n'existe pas"))
    return dict(row)


def _state_of(inv: dict[str, Any]) -> str:
    state = invitation_state(inv)
    if state == "open" and (inv.get("forecast_name") is None or inv.get("forecast_status") == "archived"):
        return "revoked"                                     # the forecast is gone, or archived since
    return state


def preview_forecast_invitation(payload: InvitationTokenIn, request: Request) -> dict[str, Any]:
    """What a forecast's invitation opens: its name, the role and who invited."""
    with engine.connect() as c:
        inv = _find(c, payload.token, request)
    state = _state_of(inv)
    if state != "open":
        en, fr = _GONE[state]
        return {"state": state, "kind": "forecast", "message": say(en, fr)}
    return {"state": "open", "kind": "forecast", "forecast_name": inv["forecast_name"],
            "scenario_name": inv["forecast_name"], "role": inv["role"], "invited_by": inv["created_by_name"],
            "expires_at": fc_iso(inv["expires_at"])}


def accept_forecast_invitation(payload: InvitationTokenIn, request: Request) -> dict[str, Any]:
    """Accept a forecast's invitation: with a user key, the forecast joins that key's list;
    without one, `name` is required and the answer carries a new key, this once."""
    caller = accepting_caller(request, master_en="The master key already opens every forecast",
                              master_fr="La clé maîtresse ouvre déjà toutes les prévisions")
    name = " ".join(str(payload.name or "").split())[:GUEST_NAME_MAX]
    if caller is None and not name:
        raise HTTPException(status_code=422, detail=say(
            "Your name is required: it is shown to the forecast's owner and next to your decisions",
            "Votre nom est requis : il est montré au propriétaire de la prévision et à côté de vos décisions"))
    key = None
    with engine.begin() as c:
        inv = _find(c, payload.token, request, lock=True)
        state = _state_of(inv)
        if state != "open":
            en, fr = _GONE[state]
            raise HTTPException(status_code=410, detail=say(en, fr))
        fid = inv["forecast_id"]
        if caller is not None and inv["owner_user_id"] == caller.user_id:
            raise HTTPException(status_code=409, detail=say("You already own this forecast",
                                                            "Vous êtes déjà le propriétaire de cette prévision"))
        if caller is None:
            user_id, key = make_guest_key(c, name, inv["created_by"])
            user_name = name
        else:
            user_id, user_name = caller.user_id, caller.name
        c.execute(text("""
            INSERT INTO forecast_members (forecast_id, user_id, role, added_by) VALUES (:f, :u, :role, :by)
            ON CONFLICT (forecast_id, user_id) DO UPDATE SET role = EXCLUDED.role
        """), {"f": fid, "u": user_id, "role": inv["role"], "by": inv["created_by"]})
        c.execute(text("UPDATE forecast_invitations SET accepted_by = :u, accepted_at = NOW() WHERE id = :id"),
                  {"u": user_id, "id": inv["id"]})
    forget_access_cache()
    logger.info(f"forecast members: invitation {inv['id']} accepted by {user_id} ({inv['role']} of {fid}"
                f"{', new key' if key else ''})")
    return {"kind": "forecast", "forecast_id": fid, "forecast_name": inv["forecast_name"],
            "scenario_name": inv["forecast_name"], "role": inv["role"],
            "user": {"id": user_id, "name": user_name}, "key": key}


# ── The emails of a level that changed ───────────────────────────────────────

def _delivery() -> dict[str, bool]:
    from .alerts import _unsubscribe_secret
    return {"smtp_configured": bool(os.getenv("SMTP_HOST", "")),
            "unsubscribe_link": _unsubscribe_secret() is not None}


def _subscription_out(r: dict[str, Any], *, mine: bool) -> dict[str, Any]:
    return {"id": int(r["id"]), "email": r["email"] if mine else _mask_email(r["email"]),
            "lang": r.get("lang") or "en", "mine": mine, "by": r.get("actor_name"),
            "created_at": fc_iso(r.get("created_at")), "last_sent_at": fc_iso(r.get("last_sent_at"))}


@app.get("/forecasts/{forecast_id}/subscriptions")
def list_forecast_subscriptions(forecast_id: str, request: Request = None) -> dict[str, Any]:
    """The addresses that receive an email when a level of this forecast changes: the
    caller's own in full; for the owner, the others too, masked. Whether email goes out at
    all (`delivery`: SMTP configured, a link that unsubscribes)."""
    row = fc_load(forecast_id, request)
    actor = actor_of(request)
    with engine.connect() as c:
        rows = c.execute(text(f"""
            SELECT id, email, lang, actor, created_at, last_sent_at, {actor_name_sql('actor')} AS actor_name
              FROM forecast_subscriptions WHERE forecast_id = :f AND is_active ORDER BY created_at, id
        """), {"f": forecast_id}).mappings().all()
    mine = [_subscription_out(dict(r), mine=True) for r in rows if r["actor"] == actor]
    others = [_subscription_out(dict(r), mine=False) for r in rows if r["actor"] != actor]
    return {"forecast_id": forecast_id, "mine": mine,
            "others": others if row["_role"] == FORECAST_OWNER else [],
            "others_count": len(others), "delivery": _delivery()}


@app.post("/forecasts/{forecast_id}/subscriptions")
def subscribe_forecast(forecast_id: str, body: ForecastSubscriptionIn, request: Request = None) -> dict[str, Any]:
    """An address receives an email when a level of this forecast changes (any member may
    ask; the email names levels only). `lang` fr or en (en by default)."""
    fc_load(forecast_id, request)
    email = _clean_email(body.email)
    if email is None:
        raise HTTPException(status_code=422, detail=say("Invalid email address", "Adresse email invalide"))
    lang = (body.lang or "en").strip().lower()[:2]
    if lang not in FORECAST_EMAIL_LANGS:
        lang = "en"
    actor = actor_of(request)
    with engine.begin() as c:
        n = c.execute(text("SELECT count(*) FROM forecast_subscriptions WHERE forecast_id = :f AND is_active "
                           "AND email <> :e"), {"f": forecast_id, "e": email}).scalar() or 0
        if n >= FORECAST_SUBSCRIPTIONS_MAX:
            raise HTTPException(status_code=409, detail=say(
                f"This forecast already emails {n} addresses", f"Cette prévision écrit déjà à {n} adresses"))
        c.execute(text("""
            INSERT INTO forecast_subscriptions (forecast_id, email, lang, actor) VALUES (:f, :e, :l, :a)
            ON CONFLICT (forecast_id, email) DO UPDATE SET is_active = TRUE, lang = EXCLUDED.lang,
                actor = EXCLUDED.actor
        """), {"f": forecast_id, "e": email, "l": lang, "a": actor})
    logger.info(f"forecast {forecast_id}: an address subscribed to its levels")
    return list_forecast_subscriptions(forecast_id, request)


@app.delete("/forecasts/{forecast_id}/subscriptions/{subscription_id}")
def unsubscribe_forecast(forecast_id: str, subscription_id: int, request: Request = None) -> dict[str, Any]:
    """An address stops receiving these emails: the key that subscribed it, or the owner."""
    row = fc_load(forecast_id, request)
    with engine.begin() as c:
        sub = c.execute(text("SELECT actor FROM forecast_subscriptions WHERE id = :id AND forecast_id = :f "
                             "AND is_active"), {"id": subscription_id, "f": forecast_id}).mappings().first()
        if sub is None or (row["_role"] != FORECAST_OWNER and sub["actor"] != actor_of(request)):
            raise HTTPException(status_code=404, detail=say("No such subscription", "Aucun abonnement de ce numéro"))
        c.execute(text("UPDATE forecast_subscriptions SET is_active = FALSE WHERE id = :id"), {"id": subscription_id})
    return list_forecast_subscriptions(forecast_id, request)


_LEVEL_WORDS = {
    "en": {"normal": "normal", "strained": "strained", "critical": "critical", None: "no level"},
    "fr": {"normal": "normal", "strained": "tendu", "critical": "critique", None: "sans niveau"},
}
_STATUS_NOTE = {
    "en": {"development": "This forecast is in development: no decision relies on it yet.",
           "shadow": "This forecast is in its shadow season: it is scored every day, and no decision relies on it yet."},
    "fr": {"development": "Cette prévision est en développement : aucune décision ne repose encore sur elle.",
           "shadow": "Cette prévision est en saison d'essai : elle est évaluée chaque jour, et aucune décision "
                     "ne repose encore sur elle."},
}


def fc_level_email(forecast: dict, run_day: str, changes: list[dict], labels: dict[str, str], lang: str,
                   ops_url: str, unsubscribe_url: str | None) -> tuple[str, str, str]:
    """The email of the levels that changed in one run: subject, HTML, text. Levels only, never
    a count. Pure."""
    words = _LEVEL_WORDS["fr" if lang == "fr" else "en"]
    fr = lang == "fr"
    name = forecast.get("name") or forecast.get("id")
    lines = []
    for ch in changes:
        svc = labels.get(ch.get("service") or "", ch.get("service") or "-")
        a, b = words.get(ch.get("from"), words[None]), words.get(ch.get("to"), words[None])
        if ch.get("level") == "level_high_end":
            lines.append(f"{svc} : borne haute, {a} → {b}" if fr else f"{svc}: at the high end, {a} → {b}")
        else:
            lines.append(f"{svc} : niveau actuel, {a} → {b}" if fr else f"{svc}: now, {a} → {b}")
    note = _STATUS_NOTE["fr" if fr else "en"].get(forecast.get("status") or "")
    subject = (f"LiteRev, prévision {name} : un niveau d'alerte a changé ({run_day})" if fr
               else f"LiteRev forecast {name}: an alert level changed ({run_day})")
    intro = (f"Le passage du {run_day} de la prévision « {name} » a changé ces niveaux d'alerte :" if fr
             else f"The run of {run_day} of the forecast \"{name}\" changed these alert levels:")
    open_txt = "Ouvrir la prévision du jour" if fr else "Open today's forecast"
    why = ("Vous recevez cet email parce que cette adresse l'a demandé pour cette prévision." if fr
           else "You receive this email because this address asked for it for this forecast.")
    leave = "Se désabonner" if fr else "Unsubscribe"
    leave_in_app = ("Pour ne plus le recevoir, ouvrez la prévision dans LiteRev, onglet Partage." if fr
                    else "To stop it, open the forecast in LiteRev, tab Sharing.")
    esc = _html.escape
    html_body = (
        '<html><body style="font-family:system-ui,Arial,sans-serif;color:#111">'
        f'<p>{esc(intro)}</p><ul>' + "".join(f"<li>{esc(x)}</li>" for x in lines) + "</ul>"
        + (f'<p style="font-size:13px;color:#92400e">{esc(note)}</p>' if note else "")
        + f'<p><a href="{esc(ops_url)}">{esc(open_txt)}</a></p>'
        + f'<hr><p style="font-size:11px;color:#6b7280">{esc(why)} '
        + (f'<a href="{esc(unsubscribe_url)}" style="color:#6b7280">{esc(leave)}</a>.' if unsubscribe_url
           else esc(leave_in_app))
        + "</p></body></html>")
    text_body = (f"{intro}\n\n" + "\n".join(f"- {x}" for x in lines) + "\n\n"
                 + (f"{note}\n\n" if note else "")
                 + f"{open_txt}: {ops_url}\n\n--\n{why}\n"
                 + (f"{leave}: {unsubscribe_url}\n" if unsubscribe_url else f"{leave_in_app}\n"))
    return subject, html_body, text_body


def _may_still_read(forecast: dict, actor: str | None) -> bool:
    """Whether the key that subscribed an address still opens the forecast: the master key, its
    owner, or a member whose key is not revoked."""
    if actor == MASTER_ACTOR:
        return True
    if not actor:
        return False
    with engine.connect() as c:
        ok = c.execute(text("""
            SELECT 1 FROM api_users u
             WHERE u.id = :u AND u.revoked_at IS NULL
               AND (:u = :owner OR EXISTS (SELECT 1 FROM forecast_members m WHERE m.forecast_id = :f AND m.user_id = :u))
        """), {"u": actor, "owner": forecast.get("owner_user_id") or "", "f": forecast["id"]}).first()
    return ok is not None


def fc_notify_levels(forecast_id: str, run_id: int) -> dict[str, int]:
    """After a run whose levels changed: one email per active address, each kept in
    `forecast_notifications` (once per run and address). Never raises."""
    out = {"sent": 0, "failed": 0, "not_sent": 0, "skipped": 0}
    try:
        with engine.connect() as c:
            forecast = c.execute(text("SELECT id, name, status, owner_user_id FROM forecasts WHERE id = :f"),
                                 {"f": forecast_id}).mappings().first()
            run = c.execute(text("SELECT run_day, changes, services FROM forecast_runs WHERE id = :r"),
                            {"r": run_id}).mappings().first()
            subs = c.execute(text("""
                SELECT id, email, lang, actor FROM forecast_subscriptions
                 WHERE forecast_id = :f AND is_active ORDER BY id
            """), {"f": forecast_id}).mappings().all()
        if forecast is None or run is None:
            return out
        changes = [ch for ch in fc_json(run["changes"]) or [] if ch.get("kind") == "level_changed"]
        if not changes or not subs:
            return out
        forecast = dict(forecast)
        labels = {k: (v or {}).get("label") or k for k, v in (fc_json(run["services"]) or {}).items()}
        run_day = fc_iso(run["run_day"])
        base = public_base_url()
        ops_url = f"{base}/#ops={forecast_id}"
        host, user, pw = os.getenv("SMTP_HOST", ""), os.getenv("SMTP_USER", ""), os.getenv("SMTP_PASS", "")
        for sub in subs:
            if not _may_still_read(forecast, sub["actor"]):
                with engine.begin() as c:
                    c.execute(text("UPDATE forecast_subscriptions SET is_active = FALSE WHERE id = :id"),
                              {"id": sub["id"]})
                out["skipped"] += 1
                continue
            with engine.begin() as c:
                nid = c.execute(text("""
                    INSERT INTO forecast_notifications (forecast_id, run_id, subscription_id, state)
                    VALUES (:f, :r, :s, 'sending') ON CONFLICT (run_id, subscription_id) DO NOTHING RETURNING id
                """), {"f": forecast_id, "r": run_id, "s": sub["id"]}).scalar()
            if nid is None:
                continue                                      # this run's email to this address is done
            if not host:
                state, error = "not_sent", "smtp_not_configured"
            else:
                unsub = forecast_unsubscribe_url(sub["id"], sub["email"], base)
                subject, html_body, text_body = fc_level_email(forecast, run_day, changes, labels,
                                                               sub["lang"] or "en", ops_url, unsub)
                try:
                    _send_email_smtp(host, user, pw, sub["email"], subject, html_body, text_body,
                                     headers=list_unsubscribe_headers(unsub))
                    state, error = "sent", None
                except Exception as e:                       # noqa: BLE001 - recorded, the next goes on
                    state, error = "failed", redact_keys(f"{type(e).__name__}: {e}")[:300]
            with engine.begin() as c:
                c.execute(text("UPDATE forecast_notifications SET state = :s, error = :e, at = NOW() WHERE id = :id"),
                          {"s": state, "e": error, "id": nid})
                if state == "sent":
                    c.execute(text("UPDATE forecast_subscriptions SET last_sent_at = NOW() WHERE id = :id"),
                              {"id": sub["id"]})
            out[state] += 1
        logger.info(f"forecast {forecast_id}: level emails of run {run_id}: {out}")
    except Exception as e:                                   # noqa: BLE001 - the run is kept all the same
        logger.warning(f"forecast {forecast_id}: level emails not sent ({redact_keys(e)})")
    return out


@app.get("/forecasts/{forecast_id}/notifications")
def list_forecast_notifications(forecast_id: str, request: Request = None, limit: int = 50) -> dict[str, Any]:
    """The owner's record of the emails of changed levels: when, for which run, to which
    address (masked), sent, failed or not sent."""
    fc_load(forecast_id, request, need="own")
    with engine.connect() as c:
        rows = c.execute(text("""
            SELECT n.id, n.at, n.state, n.error, r.run_day, s.email
              FROM forecast_notifications n
              LEFT JOIN forecast_runs r ON r.id = n.run_id
              LEFT JOIN forecast_subscriptions s ON s.id = n.subscription_id
             WHERE n.forecast_id = :f ORDER BY n.at DESC, n.id DESC LIMIT :n
        """), {"f": forecast_id, "n": max(1, min(int(limit or 50), 200))}).mappings().all()
    return {"forecast_id": forecast_id,
            "notifications": [{"id": int(r["id"]), "at": fc_iso(r["at"]), "state": r["state"],
                               "error": r["error"], "run_day": fc_iso(r["run_day"]),
                               "email": _mask_email(r["email"])} for r in rows]}
