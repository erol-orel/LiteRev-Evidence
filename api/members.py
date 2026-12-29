"""A review's members and its invitations (delivery 2, 13 November 2026).

A review has an owner, reviewers and viewers (api/core.py, `scenario_role`), and people join
by invitation:

- its owner (or the master key) makes an invitation for a role, reviewer or viewer: a link
  with a token, shown once, kept as its SHA-256 only, valid 14 days by default and used once;
- whoever opens the link sees which review, which role and who invited them
  (`POST /invitations/preview`), then accepts it (`POST /invitations/accept`): with the key
  they already have, the review joins their list; without one, they give their name and
  receive a key of their own, shown once. A key made this way (`api_users.guest`) works
  inside the reviews it was invited to, and starts none of its own (api/core.py,
  `_GUEST_REFUSED`); the admin panel lists it, with who invited it, and revokes it;
- the owner changes a member's role, removes a member or revokes an invitation not yet used;
  a member leaves (`DELETE .../members/me`).

The two invitation routes answer without a key (api/core.py, `OPEN_ROUTES`): the token is the
credential, a wrong one counts against the address like a wrong key, and the routes resolve
the key themselves when one is sent (an open route never reads `caller_of`).
"""
from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import text

from .core import (MASTER_ACTOR, MEMBER_ROLES, SCENARIO_OWNER, actor_name_sql, actor_of, app,
                   caller_of, caller_owns, client_ip, engine, forget_access_cache, hash_user_key,
                   logger, new_user_key, read_only_refusal, require_api_key, resolve_caller,
                   role_refusal, say, scenario_role, user_key_failures)
from .double_blind import release_seats_of
from .scenario_store import _get_user_scenario_or_404

INVITATION_PREFIX = "lri_"
#: An invitation to a forecast (api/forecast_sharing.py): the same link and the same two open
#: routes, told apart by the prefix of their token.
FORECAST_INVITATION_PREFIX = "lrf_"
#: How long an invitation waits by default, and at most, in days.
INVITATION_DAYS_DEFAULT, INVITATION_DAYS_MAX = 14, 60
#: Invitations not yet used that one review may hold at once.
OPEN_INVITATIONS_MAX = 50
#: The longest name a person who joins without a key may give.
GUEST_NAME_MAX = 80


class MemberRoleIn(BaseModel):
    role: str


class InvitationIn(BaseModel):
    role: str
    label: str | None = None
    days: int | None = None


class InvitationTokenIn(BaseModel):
    token: str
    name: str | None = None


def _iso(v) -> str | None:
    return v.isoformat() if v else None


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _check_role(role: str | None) -> str:
    r = (role or "").strip().lower()
    if r not in MEMBER_ROLES:
        raise HTTPException(status_code=422, detail=say(
            f"role must be one of {', '.join(MEMBER_ROLES)}",
            f"le rôle doit être l'un de {', '.join(MEMBER_ROLES)}"))
    return r


def _require_owner(request: Request | None, scenario_id: str) -> None:
    """The members and the invitations are the owner's (the gate refuses them to a member
    already; this holds for a caller it would let through)."""
    caller = caller_of(request)
    if not caller_owns(caller, scenario_id):
        raise HTTPException(status_code=403, detail=role_refusal(scenario_role(caller, scenario_id)))


def invitation_state(row: dict[str, Any], now: datetime | None = None) -> str:
    """open, accepted, revoked or expired. Pure."""
    now = now or datetime.now(timezone.utc)
    if row.get("revoked_at"):
        return "revoked"
    if row.get("accepted_at"):
        return "accepted"
    exp = row.get("expires_at")
    if exp is not None and exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if exp is None or exp <= now:
        return "expired"
    return "open"


def _invitation_out(r: dict[str, Any]) -> dict[str, Any]:
    return {"id": int(r["id"]), "role": r["role"], "label": r.get("label"),
            "created_at": _iso(r.get("created_at")), "expires_at": _iso(r.get("expires_at")),
            "created_by_name": r.get("created_by_name"), "state": invitation_state(r)}


@app.get("/user-scenarios/{scenario_id}/members")
def list_scenario_members(scenario_id: str, request: Request = None) -> dict[str, Any]:
    """Who works on this review: its owner, its members with their role, and, for its owner,
    the invitations not yet used (never their token). Any member reads it."""
    _get_user_scenario_or_404(scenario_id)
    caller = caller_of(request)
    my_role = scenario_role(caller, scenario_id) or SCENARIO_OWNER
    with engine.connect() as conn:
        owner = conn.execute(text("""
            SELECT us.owner_user_id AS id, u.name FROM user_scenarios us
            LEFT JOIN api_users u ON u.id = us.owner_user_id WHERE us.id = :sid
        """), {"sid": scenario_id}).mappings().first()
        members = conn.execute(text(f"""
            SELECT m.user_id, u.name, m.role, COALESCE(u.guest, FALSE) AS guest, m.created_at,
                   {actor_name_sql('m.added_by')} AS added_by_name,
                   (u.revoked_at IS NOT NULL) AS revoked
            FROM scenario_members m LEFT JOIN api_users u ON u.id = m.user_id
            WHERE m.scenario_id = :sid ORDER BY m.created_at, m.user_id
        """), {"sid": scenario_id}).mappings().all()
        invitations = []
        if my_role == SCENARIO_OWNER:
            invitations = conn.execute(text(f"""
                SELECT id, role, label, created_at, expires_at, accepted_at, revoked_at,
                       {actor_name_sql('created_by')} AS created_by_name
                FROM scenario_invitations
                WHERE scenario_id = :sid AND accepted_at IS NULL AND revoked_at IS NULL
                  AND expires_at > NOW()
                ORDER BY created_at DESC
            """), {"sid": scenario_id}).mappings().all()
    return {
        "scenario_id": scenario_id,
        "my_role": my_role,
        "owner": {"id": (owner or {}).get("id"), "name": (owner or {}).get("name")},
        "members": [{"user_id": r["user_id"], "name": r["name"], "role": r["role"],
                     "guest": bool(r["guest"]), "revoked": bool(r["revoked"]),
                     "added_at": _iso(r["created_at"]), "added_by_name": r["added_by_name"]}
                    for r in members],
        "invitations": [_invitation_out(dict(r)) for r in invitations],
        "roles": list(MEMBER_ROLES),
    }


@app.put("/user-scenarios/{scenario_id}/members/{user_id}")
def set_scenario_member_role(scenario_id: str, user_id: str, payload: MemberRoleIn,
                             request: Request = None, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """The owner gives a member another role. 404 for someone who is not a member."""
    _get_user_scenario_or_404(scenario_id)
    _require_owner(request, scenario_id)
    role = _check_role(payload.role)
    with engine.begin() as conn:
        n = conn.execute(text("UPDATE scenario_members SET role = :r WHERE scenario_id = :sid AND user_id = :uid"),
                         {"r": role, "sid": scenario_id, "uid": user_id}).rowcount
    if not n:
        raise HTTPException(status_code=404, detail=say("Not a member of this review", "Pas membre de cette revue"))
    forget_access_cache()
    logger.info(f"members: {user_id} is now {role} of {scenario_id}")
    return list_scenario_members(scenario_id, request)


@app.delete("/user-scenarios/{scenario_id}/members/me")
def leave_scenario(scenario_id: str, request: Request = None,
                   _: None = Depends(require_api_key)) -> dict[str, Any]:
    """A member leaves the review; the owner cannot (409: hand it over first)."""
    _get_user_scenario_or_404(scenario_id)
    caller = caller_of(request)
    if scenario_role(caller, scenario_id) == SCENARIO_OWNER:
        raise HTTPException(status_code=409, detail=say("The owner of a review cannot leave it",
                                                        "Le propriétaire d'une revue ne peut pas la quitter"))
    with engine.begin() as conn:
        n = conn.execute(text("DELETE FROM scenario_members WHERE scenario_id = :sid AND user_id = :uid"),
                         {"sid": scenario_id, "uid": caller.user_id}).rowcount
        if n:
            # Their double-blind seat is freed for the next reviewer; their votes stay.
            release_seats_of(conn, scenario_id, str(caller.user_id), actor_of(request))
    if not n:
        raise HTTPException(status_code=404, detail=say("Not a member of this review", "Pas membre de cette revue"))
    forget_access_cache()
    logger.info(f"members: {caller.user_id} left {scenario_id}")
    return {"scenario_id": scenario_id, "left": True}


@app.delete("/user-scenarios/{scenario_id}/members/{user_id}")
def remove_scenario_member(scenario_id: str, user_id: str, request: Request = None,
                           _: None = Depends(require_api_key)) -> dict[str, Any]:
    """The owner removes a member: the review leaves that key's list at its next request. A key
    made by an invitation stays (the admin panel revokes keys), with nothing left to open. Their
    double-blind seat is freed for the next reviewer, and their votes stay."""
    _get_user_scenario_or_404(scenario_id)
    _require_owner(request, scenario_id)
    with engine.begin() as conn:
        n = conn.execute(text("DELETE FROM scenario_members WHERE scenario_id = :sid AND user_id = :uid"),
                         {"sid": scenario_id, "uid": user_id}).rowcount
        if n:
            release_seats_of(conn, scenario_id, user_id, actor_of(request))
    if not n:
        raise HTTPException(status_code=404, detail=say("Not a member of this review", "Pas membre de cette revue"))
    forget_access_cache()
    logger.info(f"members: {user_id} removed from {scenario_id}")
    return list_scenario_members(scenario_id, request)


@app.post("/user-scenarios/{scenario_id}/invitations", status_code=201)
def create_scenario_invitation(scenario_id: str, payload: InvitationIn, request: Request = None,
                               _: None = Depends(require_api_key)) -> dict[str, Any]:
    """The owner invites someone, for a role: the answer carries the token this once, which
    the interface turns into a link. `label` says for whom (the owner's note, never sent);
    `days` how long it waits (14 by default, 60 at most)."""
    _get_user_scenario_or_404(scenario_id)
    _require_owner(request, scenario_id)
    role = _check_role(payload.role)
    days = payload.days if payload.days is not None else INVITATION_DAYS_DEFAULT
    if not isinstance(days, int) or not 1 <= days <= INVITATION_DAYS_MAX:
        raise HTTPException(status_code=422, detail=say(
            f"days must be between 1 and {INVITATION_DAYS_MAX}",
            f"days doit être entre 1 et {INVITATION_DAYS_MAX}"))
    label = " ".join(str(payload.label or "").split())[:120] or None
    token = INVITATION_PREFIX + secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(days=days)
    with engine.begin() as conn:
        n_open = conn.execute(text("""
            SELECT count(*) FROM scenario_invitations
            WHERE scenario_id = :sid AND accepted_at IS NULL AND revoked_at IS NULL AND expires_at > NOW()
        """), {"sid": scenario_id}).scalar() or 0
        if n_open >= OPEN_INVITATIONS_MAX:
            raise HTTPException(status_code=409, detail=say(
                f"This review already has {n_open} invitations waiting: revoke some first",
                f"Cette revue a déjà {n_open} invitations en attente : révoquez-en d'abord"))
        row = conn.execute(text(f"""
            INSERT INTO scenario_invitations (scenario_id, token_hash, role, label, created_by, expires_at)
            VALUES (:sid, :h, :role, :label, :by, :exp)
            RETURNING id, role, label, created_at, expires_at, accepted_at, revoked_at,
                      {actor_name_sql('created_by')} AS created_by_name
        """), {"sid": scenario_id, "h": _token_hash(token), "role": role, "label": label,
               "by": actor_of(request), "exp": expires}).mappings().first()
    logger.info(f"members: invitation {row['id']} ({role}) made for {scenario_id}")
    return {"invitation": _invitation_out(dict(row)), "token": token}


@app.delete("/user-scenarios/{scenario_id}/invitations/{invitation_id}")
def revoke_scenario_invitation(scenario_id: str, invitation_id: int, request: Request = None,
                               _: None = Depends(require_api_key)) -> dict[str, Any]:
    """The owner revokes an invitation: its link stops working. One already used stays used
    (remove the member instead)."""
    _get_user_scenario_or_404(scenario_id)
    _require_owner(request, scenario_id)
    with engine.begin() as conn:
        row = conn.execute(text(f"""
            UPDATE scenario_invitations SET revoked_at = COALESCE(revoked_at, NOW())
            WHERE id = :id AND scenario_id = :sid AND accepted_at IS NULL
            RETURNING id, role, label, created_at, expires_at, accepted_at, revoked_at,
                      {actor_name_sql('created_by')} AS created_by_name
        """), {"id": invitation_id, "sid": scenario_id}).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail=say("No such invitation waiting",
                                                        "Aucune invitation de ce numéro en attente"))
    return {"invitation": _invitation_out(dict(row))}


# ─── The two routes that answer without a key ────────────────────────────────────────────

def refuse_if_blocked(request: Request) -> str:
    """429 for an address that sent too many wrong keys or tokens; its address otherwise."""
    ip = client_ip(request)
    if user_key_failures.blocked(ip):
        raise HTTPException(status_code=429, detail=say("Too many refused keys; try again later.",
                                                        "Trop de clés refusées ; réessayez plus tard."))
    return ip


def accepting_caller(request: Request, *, master_en: str, master_fr: str):
    """The key sent with an invitation being accepted, or None without one: 401 (counted) for
    a key that does not open, 409 for the master key (it opens everything already), 403 for a
    key that may only look."""
    sent = request.headers.get("x-api-key")
    if not sent:
        return None
    caller = resolve_caller(sent)
    if caller is None:
        user_key_failures.record(client_ip(request))
        raise HTTPException(status_code=401, detail=say("This key does not open", "Cette clé n'ouvre pas"))
    if caller.kind == "master":
        raise HTTPException(status_code=409, detail=say(master_en, master_fr))
    if caller.read_only:
        raise HTTPException(status_code=403, detail=read_only_refusal())
    return caller


def make_guest_key(conn, name: str, invited_by: str | None) -> tuple[str, str]:
    """A key of its own for a person who accepts an invitation without one (`api_users.guest`):
    its id and the key, shown once."""
    key = new_user_key()
    user_id = "usk-" + uuid.uuid4().hex[:12]
    conn.execute(text("""
        INSERT INTO api_users (id, name, key_hash, key_prefix, guest, invited_by)
        VALUES (:id, :name, :h, :p, TRUE, :by)
    """), {"id": user_id, "name": name, "h": hash_user_key(key), "p": key[:10],
           "by": invited_by if invited_by != MASTER_ACTOR else None})
    return user_id, key


def _find_invitation(conn, token: str | None, request: Request, *, lock: bool = False) -> dict[str, Any]:
    """The invitation a token names, with its review's name and owner; 429 for an address
    that sent too many wrong keys or tokens, 404 (counted) for a token that names none."""
    ip = refuse_if_blocked(request)
    t = (token or "").strip()
    row = None
    if t.startswith(INVITATION_PREFIX) and len(t) <= 120:
        row = conn.execute(text(f"""
            SELECT i.id, i.scenario_id, i.role, i.created_by, i.created_at, i.expires_at,
                   i.accepted_at, i.revoked_at, us.name AS scenario_name, us.owner_user_id,
                   {actor_name_sql('i.created_by')} AS created_by_name
            FROM scenario_invitations i LEFT JOIN user_scenarios us ON us.id = i.scenario_id
            WHERE i.token_hash = :h {'FOR UPDATE OF i' if lock else ''}
        """), {"h": _token_hash(t)}).mappings().first()
    if row is None:
        user_key_failures.record(ip)
        raise HTTPException(status_code=404, detail=say("This invitation does not exist",
                                                        "Cette invitation n'existe pas"))
    return dict(row)


_GONE = {
    "accepted": ("This invitation was already used. Ask the review's owner for a new one.",
                 "Cette invitation a déjà servi. Demandez-en une nouvelle au propriétaire de la revue."),
    "expired": ("This invitation has expired. Ask the review's owner for a new one.",
                "Cette invitation a expiré. Demandez-en une nouvelle au propriétaire de la revue."),
    "revoked": ("This invitation was withdrawn by the review's owner.",
                "Cette invitation a été retirée par le propriétaire de la revue."),
}


def _state_of(inv: dict[str, Any]) -> str:
    state = invitation_state(inv)
    if state == "open" and inv.get("scenario_name") is None:
        return "revoked"                                     # the review was deleted since
    return state


@app.post("/invitations/preview")
def preview_invitation(payload: InvitationTokenIn, request: Request) -> dict[str, Any]:
    """What an invitation opens, before it is accepted: the review's name, the role and who
    invited. A used, expired or withdrawn one says only that. A forecast's invitation
    (`lrf_`) is answered by api/forecast_sharing.py."""
    if str(payload.token or "").strip().startswith(FORECAST_INVITATION_PREFIX):
        from .forecast_sharing import preview_forecast_invitation
        return preview_forecast_invitation(payload, request)
    with engine.connect() as conn:
        inv = _find_invitation(conn, payload.token, request)
    state = _state_of(inv)
    if state != "open":
        en, fr = _GONE[state]
        return {"state": state, "message": say(en, fr)}
    return {"state": "open", "kind": "review", "scenario_name": inv["scenario_name"], "role": inv["role"],
            "invited_by": inv["created_by_name"], "expires_at": _iso(inv["expires_at"])}


@app.post("/invitations/accept")
def accept_invitation(payload: InvitationTokenIn, request: Request) -> dict[str, Any]:
    """Accept an invitation. With a user key in `X-API-Key`, the review joins that key's list;
    without a key, `name` is required, and the answer carries a new key, this once, that works
    inside the reviews it is invited to. 401 for a key sent that does not open; 409 for the
    master key (it opens every review already) and for the review's own owner; 410 for an
    invitation used, expired or withdrawn. A forecast's invitation (`lrf_`) is answered by
    api/forecast_sharing.py."""
    if str(payload.token or "").strip().startswith(FORECAST_INVITATION_PREFIX):
        from .forecast_sharing import accept_forecast_invitation
        return accept_forecast_invitation(payload, request)
    caller = accepting_caller(request, master_en="The master key already opens every review",
                              master_fr="La clé maîtresse ouvre déjà toutes les revues")
    name = " ".join(str(payload.name or "").split())[:GUEST_NAME_MAX]
    if caller is None and not name:
        raise HTTPException(status_code=422, detail=say(
            "Your name is required: it is shown to the review's owner and next to your decisions",
            "Votre nom est requis : il est montré au propriétaire de la revue et à côté de vos décisions"))
    key = None
    with engine.begin() as conn:
        inv = _find_invitation(conn, payload.token, request, lock=True)
        state = _state_of(inv)
        if state != "open":
            en, fr = _GONE[state]
            raise HTTPException(status_code=410, detail=say(en, fr))
        sid = inv["scenario_id"]
        if caller is not None and inv["owner_user_id"] == caller.user_id:
            raise HTTPException(status_code=409, detail=say("You already own this review",
                                                            "Vous êtes déjà le propriétaire de cette revue"))
        if caller is None:
            user_id, key = make_guest_key(conn, name, inv["created_by"])
            user_name = name
        else:
            user_id, user_name = caller.user_id, caller.name
        conn.execute(text("""
            INSERT INTO scenario_members (scenario_id, user_id, role, added_by)
            VALUES (:sid, :uid, :role, :by)
            ON CONFLICT (scenario_id, user_id) DO UPDATE SET role = EXCLUDED.role
        """), {"sid": sid, "uid": user_id, "role": inv["role"], "by": inv["created_by"]})
        conn.execute(text("UPDATE scenario_invitations SET accepted_by = :uid, accepted_at = NOW() WHERE id = :id"),
                     {"uid": user_id, "id": inv["id"]})
    forget_access_cache()
    logger.info(f"members: invitation {inv['id']} accepted by {user_id} ({inv['role']} of {sid}"
                f"{', new key' if key else ''})")
    return {"kind": "review", "scenario_id": sid, "scenario_name": inv["scenario_name"], "role": inv["role"],
            "user": {"id": user_id, "name": user_name}, "key": key}
