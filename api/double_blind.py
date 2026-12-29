"""Double-blind screening decisions, conflicts and Cohen's kappa.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

from typing import Any

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import text

from .core import (MASTER_ACTOR, actor_name_sql, actor_of, app, caller_may_review, caller_of, caller_owns,
                   engine, require_api_key, say)
from .notices import with_notices
from .scenario_store import (CORPUS_KEPT, _get_scenario_threshold, _get_user_scenario_or_404,
                             corpus_change, decision_origin, has_abstract_sql, in_gate_sql, mark_corpus_change,
                             relevance_order_sql, relevant_gate_sql, screening_status_sql)

def _learning():
    """api.learning, later in the import order (it reads the link table this module
    writes): imported when needed, as every module does for the ones after it."""
    from . import learning
    return learning


class DoubleBlindDecisionIn(BaseModel):
    """A vote. No `reviewer` field: the role is derived from the reviewer's code, server
    side (`_reviewer_index_for_code`); letting the client choose it was the cause of the
    one-reviewer double blind. The field stayed for compatibility, ignored, after the
    interface stopped sending it; a body that still carries one is read without it."""
    article_id: int
    status: str    # 'included' | 'excluded' | 'pending'
    reason: str | None = None
    reviewer_code: str | None = None  # Code reviewer (ex: R-2847)


# ── Qui est relecteur 1, qui est relecteur 2 ─────────────────────────────────
# Le rôle était attribué PAR NAVIGATEUR : le client regardait un `sessionStorage`
# propre à son onglet et se donnait le rôle 1 s'il le trouvait libre. Deux relecteurs
# sur deux machines, ce qui est exactement la situation que le double aveugle décrit,
# recevaient donc tous les deux le rôle 1 : les décisions du second écrasaient celles
# du premier dans `reviewer_1_status`, `reviewer_2_status` restait NULL, et la requête
# du kappa (qui exige les deux colonnes non NULL) ne renvoyait aucune ligne. Le panneau
# annonçait « aucune évaluation double-aveugle disponible » après une journée entière de
# screening à deux. Le code envoyé par le client était par ailleurs ignoré : rien, nulle
# part, ne gardait trace de QUI avait voté.
#
# Le rôle est désormais attribué et conservé par le serveur, par scénario.
def _ensure_reviewer_registry() -> None:
    with engine.begin() as conn:
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS scenario_reviewer (
                scenario_id    TEXT NOT NULL,
                reviewer_code  TEXT NOT NULL,
                reviewer_index SMALLINT NOT NULL CHECK (reviewer_index IN (1, 2)),
                registered_at  TIMESTAMP NOT NULL DEFAULT NOW(),
                PRIMARY KEY (scenario_id, reviewer_code)
            )
        """))
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_scenario_reviewer_index "
                          "ON scenario_reviewer (scenario_id, reviewer_index)"))
        # La clé d'utilisateur qui tient la place (`core.actor_of`, l'id de `api_users`) : un
        # code n'est plus qu'une étiquette, la place est à cette clé. NULL : une place que la
        # clé maîtresse a prise (elle agit pour qui elle veut et ne tient aucune place), ou
        # d'avant cette colonne ; la première clé d'utilisateur qui y vote la prend.
        conn.execute(text("ALTER TABLE scenario_reviewer ADD COLUMN IF NOT EXISTS registered_by VARCHAR(40)"))
        # A seat its reviewer left (`release_seat`): the row stays, so that the review keeps its
        # two seats and never falls back to one reviewer by itself, and the next new code takes it.
        conn.execute(text("ALTER TABLE scenario_reviewer ADD COLUMN IF NOT EXISTS released_at TIMESTAMP"))
        # Les articles servis comme ÉCHANTILLON D'AUDIT (sous le seuil), notés quand la
        # file les sert. C'est ce qui permet au kappa de séparer les populations même après
        # coup : un article de l'échantillon que les deux relecteurs incluent passe dans
        # le sous-ensemble pertinent, et ne doit pas pour autant changer de strate. Une
        # table à part, comme le registre : rien à ajouter à `article_scenarios`.
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS double_blind_audit (
                scenario_id  TEXT      NOT NULL,
                document_id  BIGINT    NOT NULL,
                recorded_at  TIMESTAMP NOT NULL DEFAULT NOW(),
                PRIMARY KEY (scenario_id, document_id)
            )
        """))
        # Les SUGGESTIONS du modèle (sous le seuil, choisies par `learned_score`), notées
        # elles aussi quand la file les sert : leur kappa est une strate à part. Sans
        # elles, leurs votes tombaient dans le sous-ensemble pertinent, dont le libellé dit
        # « au-dessus du seuil, ou inclus à la main » (audit A3-24, suite).
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS double_blind_suggested (
                scenario_id  TEXT      NOT NULL,
                document_id  BIGINT    NOT NULL,
                recorded_at  TIMESTAMP NOT NULL DEFAULT NOW(),
                PRIMARY KEY (scenario_id, document_id)
            )
        """))


def _bind_registered_seats() -> None:
    """Les places enregistrées avant `registered_by` : chacune va à la clé d'utilisateur qui
    a rendu ses votes, quand une seule clé les a rendus (`reviewer_N_by`) et que ce n'est pas
    la clé maîtresse. Une place sans vote, ou aux votes de plusieurs clés, reste libre et va à
    la première clé d'utilisateur qui y vote. Relancé, ne trouve plus rien à lier."""
    with engine.begin() as conn:
        for idx in (1, 2):
            conn.execute(text(f"""
                UPDATE scenario_reviewer sr SET registered_by = v.by
                FROM (SELECT ars.scenario_id, MIN(ars.reviewer_{idx}_by) AS by
                      FROM article_scenarios ars
                      WHERE ars.reviewer_{idx}_by IS NOT NULL
                        AND ars.scenario_id IN (SELECT scenario_id FROM scenario_reviewer
                                                WHERE registered_by IS NULL AND released_at IS NULL
                                                  AND reviewer_index = {idx})
                      GROUP BY ars.scenario_id
                      HAVING COUNT(DISTINCT ars.reviewer_{idx}_by) = 1
                         AND MIN(ars.reviewer_{idx}_by) <> '{MASTER_ACTOR}') v
                WHERE sr.registered_by IS NULL AND sr.released_at IS NULL AND sr.reviewer_index = {idx}
                  AND sr.scenario_id = v.scenario_id
            """))


try:
    _ensure_reviewer_registry()
except Exception as _e:                                   # noqa: BLE001 - jamais bloquant
    from .core import logger as _boot_logger
    _boot_logger.warning(f"_ensure_reviewer_registry: {_e}")
try:
    _bind_registered_seats()
except Exception as _e:                                   # noqa: BLE001 - jamais bloquant
    from .core import logger as _boot_logger
    _boot_logger.warning(f"_bind_registered_seats: {_e}")


def _normalise_reviewer_code(code: str | None) -> str:
    c = (code or "").strip().upper()
    if not c:
        raise HTTPException(status_code=422,
                            detail=say("A reviewer code is required: the role (1 or 2) depends on it.",
                                       "Code relecteur requis : le rôle (1 ou 2) en dépend."))
    if not c.startswith("R-"):
        c = f"R-{c}"
    return c[:32]


# Les colonnes d'horodatage et de compte de changements des votes (reviewer_N_decided_at,
# reviewer_N_changes) naissent au démarrage (schema_boot._ensure_double_blind_columns) :
# le vote, la correction et l'historique les cherchaient au catalogue à chaque appel.


def _seat_taken(index: int, code: str) -> HTTPException:
    """403 : cette place est celle d'une autre clé."""
    return HTTPException(
        status_code=403,
        detail=say(f"The code {code} (reviewer {index}) belongs to another member of this review: "
                   "each reviewer votes and reads under their own code.",
                   f"Le code {code} (relecteur {index}) appartient à un autre membre de cette revue : "
                   "chaque relecteur vote et lit sous son propre code."))


def _one_seat_per_key(index: int) -> HTTPException:
    """409 : cette clé tient déjà l'autre place."""
    return HTTPException(
        status_code=409,
        detail=say(f"Your key already holds reviewer {index}'s seat on this scenario: a double "
                   "blind needs two different people.",
                   f"Votre clé tient déjà la place du relecteur {index} sur ce scénario : un double "
                   "aveugle demande deux personnes différentes."))


def _reviewer_index_for_code(conn, scenario_id: str, code: str, actor: str = MASTER_ACTOR) -> int:
    """Le rôle de ce code DANS CE SCÉNARIO, attribué une fois pour toutes.

    Premier code enregistré : relecteur 1. Deuxième : relecteur 2. Un TROISIÈME est
    refusé, parce qu'un double aveugle à trois n'existe pas et qu'accepter le troisième
    revenait à écraser le vote de l'un des deux.

    La place est à la clé d'utilisateur qui l'a prise (`registered_by`, `actor` comme
    `core.actor_of` le dit) : une autre clé d'utilisateur qui envoie ce code est refusée
    (403), et une clé d'utilisateur ne tient pas les deux places (409). La clé maîtresse agit
    pour qui elle veut, et la place qu'elle enregistre reste libre : la première clé
    d'utilisateur qui y vote la prend.

    Hors du cas de chaque vote (une place déjà à cette clé), le registre de CE scénario est
    lu sous un verrou de transaction : deux premières inscriptions simultanées visaient
    toutes deux la place 1, et la seconde tombait sur l'index unique, en 500."""
    master = actor == MASTER_ACTOR
    # Le cas de chaque vote, sans verrou : une place déjà enregistrée, à cette clé.
    held = conn.execute(text("SELECT reviewer_index, registered_by FROM scenario_reviewer "
                             "WHERE scenario_id = :sid AND reviewer_code = :code"),
                        {"sid": scenario_id, "code": code}).first()
    if held is not None and (master or held[1] == actor):
        return int(held[0])
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('scenario_reviewer:' || :sid))"),
                 {"sid": scenario_id})
    existing = conn.execute(text("""
        SELECT reviewer_code, reviewer_index, registered_by, released_at FROM scenario_reviewer
        WHERE scenario_id = :sid ORDER BY reviewer_index
    """), {"sid": scenario_id}).mappings().all()
    for row in existing:
        if row["reviewer_code"] != code:
            continue
        index = int(row["reviewer_index"])
        if master or row["registered_by"] == actor:
            return index
        if row["registered_by"] is not None:
            raise _seat_taken(index, code)
        # Une place libre (prise par la clé maîtresse, ou d'avant `registered_by`) : à
        # cette clé, sauf si elle tient déjà l'autre.
        if any(r["registered_by"] == actor for r in existing):
            raise _one_seat_per_key(3 - index)
        conn.execute(text("UPDATE scenario_reviewer SET registered_by = :by "
                          "WHERE scenario_id = :sid AND reviewer_code = :code AND registered_by IS NULL"),
                     {"by": actor, "sid": scenario_id, "code": code})
        return index
    released = next((int(r["reviewer_index"]) for r in existing if r["released_at"] is not None), None)
    if len(existing) >= 2 and released is None:
        # Les codes des autres ne sont dits qu'à la clé maîtresse.
        codes = f" ({', '.join(r['reviewer_code'] for r in existing)})" if master else ""
        raise HTTPException(
            status_code=409,
            detail=say(f"Two reviewers are already registered on this scenario{codes}. "
                       "A double blind has two.",
                       f"Deux relecteurs sont déjà enregistrés sur ce scénario{codes}. "
                       "Un double aveugle en compte deux."))
    if not master:
        for r in existing:
            if r["registered_by"] == actor:
                raise _one_seat_per_key(int(r["reviewer_index"]))
    from .decision_log import log_seat
    if released is not None:
        # The seat its reviewer left, taken by the next one: the votes already cast in it keep
        # their author (`reviewer_N_by`), and the queue serves what is left to vote on.
        conn.execute(text("""
            UPDATE scenario_reviewer SET reviewer_code = :code, registered_by = :by, registered_at = NOW(),
                   released_at = NULL
            WHERE scenario_id = :sid AND reviewer_index = :idx
        """), {"sid": scenario_id, "code": code, "idx": released, "by": None if master else actor})
        log_seat(conn, scenario_id, released, None, code, actor)
        return released
    index = 2 if existing else 1
    log_seat(conn, scenario_id, index, None, code, actor)
    conn.execute(text("""
        INSERT INTO scenario_reviewer (scenario_id, reviewer_code, reviewer_index, registered_by)
        VALUES (:sid, :code, :idx, :by)
        ON CONFLICT (scenario_id, reviewer_code) DO NOTHING
    """), {"sid": scenario_id, "code": code, "idx": index, "by": None if master else actor})
    return index


#: The code of a seat its reviewer left: no code a person types reads like it
#: (`_normalise_reviewer_code` puts R- in front).
def _released_code(index: int) -> str:
    return f"free:{index}"


def release_seat(conn, scenario_id: str, index: int, by: str | None) -> bool:
    """Frees the seat of a reviewer who left, in the caller's transaction; False when there was
    none to free. Their votes stay, under their name; the next new code takes the seat."""
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('scenario_reviewer:' || :sid))"), {"sid": scenario_id})
    was = conn.execute(text("SELECT reviewer_code FROM scenario_reviewer WHERE scenario_id = :sid "
                            "AND reviewer_index = :idx AND released_at IS NULL FOR UPDATE"),
                       {"sid": scenario_id, "idx": index}).scalar()
    if was is None:
        return False
    conn.execute(text("UPDATE scenario_reviewer SET reviewer_code = :free, registered_by = NULL, released_at = NOW() "
                      "WHERE scenario_id = :sid AND reviewer_index = :idx"),
                 {"sid": scenario_id, "idx": index, "free": _released_code(index)})
    from .decision_log import log_seat
    log_seat(conn, scenario_id, index, was, None, by)
    return True


def release_seats_of(conn, scenario_id: str, user_id: str, by: str | None) -> list[int]:
    """The seats this user key held in the review, freed as it leaves it (api/members.py)."""
    held = conn.execute(text("SELECT reviewer_index FROM scenario_reviewer "
                             "WHERE scenario_id = :sid AND registered_by = :uid"),
                        {"sid": scenario_id, "uid": user_id}).scalars().all()
    return [int(i) for i in held if release_seat(conn, scenario_id, int(i), by)]


def _reviewer_index_lookup(conn, scenario_id: str, code: str, actor: str = MASTER_ACTOR) -> int:
    """Le rôle de ce code dans ce scénario, EN LECTURE : 404 s'il n'a jamais été enregistré,
    403 quand la place est celle d'une autre clé d'utilisateur (la clé maîtresse lit tout).

    Une lecture n'inscrit personne. La file et l'historique passaient par
    `_reviewer_index_for_code`, qui enregistre un code inconnu : le premier GET avec un
    code mal tapé prenait pour de bon la place du second relecteur, et le vrai second
    était refusé. L'inscription reste au POST .../double-blind/register, qui porte la clé,
    et au premier vote."""
    row = conn.execute(text("""
        SELECT reviewer_index, registered_by FROM scenario_reviewer
        WHERE scenario_id = :sid AND reviewer_code = :code
    """), {"sid": scenario_id, "code": code}).first()
    if row is None:
        raise HTTPException(
            status_code=404,
            detail=say(f"The code {code} is not registered on this scenario: register it "
                       "first (POST .../double-blind/register, with the key).",
                       f"Le code {code} n'est pas enregistré sur ce scénario : enregistrez-le "
                       "d'abord (POST .../double-blind/register, avec la clé)."))
    if actor != MASTER_ACTOR and row[1] is not None and row[1] != actor:
        raise _seat_taken(int(row[0]), code)
    return int(row[0])


def visible_reviewer_codes(conn, scenario_id: str, request: Request | None) -> dict[int, str | None]:
    """Les codes des deux places tels que CET appelant peut les voir : tous pour le
    propriétaire de la revue (et la clé maîtresse), le sien seul pour un autre membre. Le
    code d'un autre relecteur n'est pas montré aux membres."""
    caller = caller_of(request)
    owner = caller_owns(caller, scenario_id)
    actor = actor_of(request)
    seats = conn.execute(text("SELECT reviewer_index, reviewer_code, registered_by FROM scenario_reviewer "
                              "WHERE scenario_id = :sid AND released_at IS NULL"), {"sid": scenario_id}).mappings().all()
    return {int(s["reviewer_index"]): (s["reviewer_code"] if owner or s["registered_by"] == actor else None)
            for s in seats}


#: `screened_at` par défaut : maintenant pour une décision, NULL pour un statut effacé.
_STAMP = object()


def _write_ars_screening(
    conn,
    scenario_id: str,
    document_id: int,
    status: str | None,
    reason: str | None = None,
    notes: str | None = None,
    *,
    mark_moved: bool = True,
    screened_at: Any = _STAMP,
    by: str | None = None,
) -> int:
    """La décision de screening de CETTE revue, écrite sur son lien (scenario_id,
    document_id) et nulle part ailleurs. Sans effet sur un article qui n'est pas dans le
    scénario (l'UPDATE ne touche rien).

    Toutes les décisions de screening passent par ici (le bouton d'un article, l'accord
    de deux relecteurs, un arbitrage, un import). Quand l'article CHANGE de côté de la
    porte (`in_gate_sql`, lu avant et après l'écriture), le sous-ensemble pertinent a
    bougé : les cartes calculées dessus sont périmées dans la même transaction
    (`mark_corpus_moved`). Elles ne l'étaient pas, et une inclusion à la main restait
    absente des thèmes, du graphe et de la carte des concepts pendant 30 jours. Le côté
    est celui de la PORTE, et non du seul statut : l'exclusion d'un article sous le seuil,
    ou l'inclusion d'un article déjà au-dessus, ne déplace aucun article et ne date rien
    (audit A3-18). Mais l'inclusion d'un article déjà au-dessus, ou son retour à « en
    attente », le déplace dans l'ORDRE de pertinence, où le graphe de similarité tire ses
    400 nœuds : les caches gratuits sont alors effacés, sans rien dater
    (`mark_corpus_reordered`, revue de WP-13).

    `mark_moved=False` : l'appelant écrit plusieurs décisions dans une boucle et marque le
    mouvement UNE fois après elle, s'il y en a eu un ; un import de N décisions faisait N
    écritures de `scenario_settings` dans sa transaction (audit A4-34). `screened_at` : la
    date à écrire telle quelle (un retour en arrière remet celle d'avant) ; par défaut
    maintenant, et NULL quand le statut est effacé, au lieu de dater « jugé » un article
    qu'un retour en arrière rend à « jamais jugé ». Renvoie ce que l'écriture a fait au
    sous-ensemble pertinent (`corpus_change`), pour la marque d'après la boucle.

    `by` : qui écrit (WP-39), comme `core.actor_of` le dit, posé sur `screened_by` avec la
    décision ; None quand personne ne l'a demandé (un travail de fond), ou quand un retour
    en arrière remet un statut d'avant qui n'avait pas d'auteur."""
    before = conn.execute(text(f"""
        SELECT ars.screening_status, {in_gate_sql('ars')} AS inside
        FROM article_scenarios ars
        WHERE ars.scenario_id = :sid AND ars.document_id = :doc_id
        FOR UPDATE
    """), {"sid": scenario_id, "doc_id": document_id}).first()
    if screened_at is _STAMP:
        when_sql, when = "CASE WHEN CAST(:status AS text) IS NULL THEN NULL ELSE NOW() END", {}
    else:
        when_sql, when = ":screened_at", {"screened_at": screened_at}
    after = conn.execute(text(f"""
        UPDATE article_scenarios ars
        SET screening_status = :status,
            screening_reason = :reason,
            screening_notes  = :notes,
            screened_at      = {when_sql},
            screened_by      = :by,
            -- A decision written here is a reviewer's, no longer a bulk rule's: the undo of
            -- that rule (api/bulk_screening.py) leaves this link as it now is.
            screening_batch_id = NULL
        WHERE ars.scenario_id = :sid AND ars.document_id = :doc_id
        RETURNING {in_gate_sql('ars')} AS inside
    """), {"status": status, "reason": reason, "notes": notes, "by": by,
           "sid": scenario_id, "doc_id": document_id, **when}).first()
    # Le côté de la PORTE avant et après : « en attente » et « jamais jugé » s'y lisent
    # pareil, et un statut qui change sans faire entrer ni sortir l'article ne déplace
    # rien. Resté dedans, il change de place quand son inclusion change : l'ordre de
    # pertinence met les inclusions en tête (`relevance_order_sql`).
    change = CORPUS_KEPT
    if before is not None and after is not None:
        inside_before, inside_after = bool(before[1]), bool(after[0])
        change = corpus_change(inside_before != inside_after,
                               inside_before and inside_after
                               and (before[0] == "included") != (status == "included"))
    if mark_moved:
        mark_corpus_change(conn, scenario_id, change)
    return change


def _keep_first_votes(conn, scenario_id: str, article_id: int) -> None:
    """The pair as it stands, kept as the reviewers' independent judgement when both have voted
    and none is kept yet. Called when a vote completes a pair, and before a vote of a pair is
    corrected: a correction made once the disagreement is known is no longer independent, and
    the kappa keeps reading the first pair (`kappa_pairs`)."""
    conn.execute(text("""
        UPDATE article_scenarios
        SET reviewer_1_first_status = reviewer_1_status, reviewer_2_first_status = reviewer_2_status
        WHERE scenario_id = :sid AND document_id = :article_id
          AND reviewer_1_status IS NOT NULL AND reviewer_2_status IS NOT NULL
          AND reviewer_1_first_status IS NULL
    """), {"sid": scenario_id, "article_id": article_id})


def _settle_pair(conn, scenario_id: str, article_id: int, r1: str | None, r2: str | None,
                 was_settled: bool = False, by: str | None = None) -> tuple[bool | None, str | None]:
    """Ce que les deux votes d'un article décident, écrit dans la transaction de l'appelant.

    Deux votes : leur accord (le statut commun) ou leur désaccord (`conflict`), et le
    statut de screening de la revue, le statut commun ou `pending` tant qu'un arbitre n'a
    pas tranché. Un vote ou aucun : rien n'est décidé, et une décision que la paire avait
    prise (`was_settled`) ne tient plus, l'article revient `pending`.

    Le vote l'écrivait, le changement de vote non : après « inclus, inclus », un relecteur
    qui passait à « exclu » laissait la revue sur « inclus », sans conflit à arbitrer (audit
    A3-21). Les deux routes passent par ici. Renvoie (accord, statut final). `by` : le
    relecteur dont le vote règle (ou dérègle) la paire, auteur du statut de la revue."""
    params = {"sid": scenario_id, "article_id": article_id}
    if r1 and r2:
        # Two « maybe » agree on nothing: the record left both queues and the conflicts, still
        # pending, and nobody was ever asked to decide it.
        agreement = r1 == r2 and r1 != "pending"
        final_status = r1 if agreement else "conflict"
        _keep_first_votes(conn, scenario_id, article_id)
        conn.execute(text("""
            UPDATE article_scenarios
            SET kappa_resolved = :resolved,
                kappa_final_status = :final
            WHERE scenario_id = :sid AND document_id = :article_id
        """), {**params, "resolved": agreement, "final": final_status})
        # Le statut final d'un désaccord arbitré dans CETTE revue n'a pas à décider du sort
        # de l'article dans les autres : il s'écrit sur le lien, par scénario.
        # An agreed exclusion keeps the reviewers' reason: PRISMA counts the exclusions by it.
        reason = _pair_reason(conn, scenario_id, article_id) if final_status == "excluded" else None
        decision_origin(conn, "agreement" if agreement else "conflict")
        _write_ars_screening(conn, scenario_id, article_id, final_status if agreement else "pending",
                             reason, by=by)
        return agreement, final_status
    conn.execute(text("""
        UPDATE article_scenarios
        SET kappa_resolved = FALSE, kappa_final_status = NULL
        WHERE scenario_id = :sid AND document_id = :article_id
    """), params)
    if was_settled:
        decision_origin(conn, "vote_changed")
        _write_ars_screening(conn, scenario_id, article_id, "pending", by=by)
    return None, None


def _pair_reason(conn, scenario_id: str, article_id: int) -> str | None:
    """The reason of an excluded record, from the votes that excluded it: reviewer 1's, else
    reviewer 2's. None when no vote excludes, or none gave a reason."""
    return conn.execute(text("""
        SELECT COALESCE(CASE WHEN reviewer_1_status = 'excluded' THEN NULLIF(btrim(reviewer_1_reason), '') END,
                        CASE WHEN reviewer_2_status = 'excluded' THEN NULLIF(btrim(reviewer_2_reason), '') END)
        FROM article_scenarios WHERE scenario_id = :sid AND document_id = :article_id
    """), {"sid": scenario_id, "article_id": article_id}).scalar()


#: The pairs waiting for an arbitration: two votes that differ or that a « maybe » leaves open,
#: not settled yet. The pairs two « maybe » settled as pending before 29 December 2026 are open too.
OPEN_PAIR_SQL = ("(ars.reviewer_1_status IS NOT NULL AND ars.reviewer_2_status IS NOT NULL"
                 " AND ((ars.reviewer_1_status <> ars.reviewer_2_status AND ars.kappa_resolved IS NOT TRUE)"
                 " OR ('pending' IN (ars.reviewer_1_status, ars.reviewer_2_status)"
                 " AND ars.kappa_final_status IS DISTINCT FROM 'included'"
                 " AND ars.kappa_final_status IS DISTINCT FROM 'excluded')))")


def refuse_a_single_decision(conn, scenario_id: str, article_id: int, owner: bool) -> None:
    """409 when one person's decision on a title and abstract would go around the review's own
    rules: a record already read in full is decided at that stage; with two reviewers seated, a
    reviewer votes, and the owner decides alone neither a record that waits for a vote nor one
    whose votes are to be arbitrated. The owner may still correct what a settled pair decided."""
    from .fulltext_stage import has_fulltext_votes, one_reviewer
    if has_fulltext_votes(conn, scenario_id, article_id):
        raise HTTPException(status_code=409, detail=say(
            "This record has been read in full: correct its decision at the full-text stage.",
            "Cet article a été lu en texte intégral : corrigez sa décision à l'étape du texte intégral."))
    if one_reviewer(conn, scenario_id):
        return
    if not owner:
        raise HTTPException(status_code=409, detail=say(
            "Two reviewers screen this review: vote in Double-blind screening, each record takes two votes.",
            "Deux relecteurs trient cette revue : votez dans le screening double-aveugle, chaque article "
            "prend deux votes."))
    pair = conn.execute(text("SELECT reviewer_1_status, reviewer_2_status, kappa_final_status FROM article_scenarios "
                             "WHERE scenario_id = :sid AND document_id = :doc"),
                        {"sid": scenario_id, "doc": article_id}).first()
    if pair and (pair[0] or pair[1]) and pair[2] not in ("included", "excluded"):
        raise HTTPException(status_code=409, detail=say(
            "This record already carries a reviewer's vote: it waits for the other vote, or for your "
            "arbitration in Double-blind screening.",
            "Cet article porte déjà le vote d'un relecteur : il attend l'autre vote, ou votre arbitrage "
            "dans le screening double-aveugle."))


# ── L'échantillon d'audit : ce que la machine a écarté, jugé lui aussi ───────
# La file ne proposait QUE le sous-ensemble pertinent. Les articles sous le seuil n'étaient
# donc jamais montrés aux deux relecteurs : l'exclusion automatique n'était jamais
# contrôlée, et le kappa ne couvrait que la sélection de la machine, sans que le panneau le
# dise. Une option du scénario (`scenario_settings.double_blind_below_sample`, 0 = éteinte)
# ajoute N articles tirés au hasard SOUS le seuil, avec un résumé, les mêmes pour les deux
# relecteurs : l'ordre est un hachage de (scénario, article), stable d'un appel à l'autre.
#
# Le tirage ne bouge pas sous les votes. Un article de l'échantillon reste dans le vivier
# une fois servi (`double_blind_audit`, noté quand la file le sert), même quand l'accord
# des deux relecteurs l'a inclus ou exclu : sans cela, chaque article tranché sortait du
# vivier et le hachage en faisait entrer un autre, et l'échantillon ne finissait jamais.
#
# Trois strates de kappa, une par façon dont l'article a été présenté : l'échantillon
# d'audit, les suggestions du modèle (`double_blind_suggested`), et le reste, ce que la
# porte de pertinence a retenu. L'échantillon d'audit l'emporte sur la suggestion.

#: La taille proposée quand on allume l'option, et le plafond accepté.
AUDIT_SAMPLE_DEFAULT = 100
AUDIT_SAMPLE_MAX = 1000

#: Le libellé de chaque strate, renvoyé avec ses chiffres : un kappa doit dire sur quoi il
#: porte. `{n}` est la taille de l'échantillon.
_STRATUM_COVERS = {
    "relevant": ("Articles retenus par la revue (au-dessus du seuil, ou inclus à la main), "
                 "tels que présentés aux relecteurs : ce kappa mesure l'accord sur la "
                 "sélection de la machine, pas sur ce qu'elle a écarté."),
    "suggested": ("Articles SOUS le seuil que le modèle appris des décisions a suggérés, "
                  "présentés aux relecteurs comme tels : ce kappa mesure l'accord sur les "
                  "choix du modèle, ni sur la sélection au seuil ni sur un tirage au hasard."),
    "audit_sample": ("Échantillon aléatoire d'articles SOUS le seuil (au plus {n}), "
                     "présentés aux relecteurs pour contrôler l'exclusion automatique."),
}


def _audit_sample_size(scenario_id: str) -> int:
    """La taille d'échantillon d'audit réglée pour ce scénario, 0 si l'option est éteinte
    ou illisible (une base antérieure à la colonne n'a pas d'échantillon)."""
    try:
        with engine.connect() as conn:
            n = conn.execute(text(
                "SELECT double_blind_below_sample FROM scenario_settings WHERE scenario_id = :sid"
            ), {"sid": scenario_id}).scalar()
    except Exception:                                        # noqa: BLE001
        return 0
    return max(0, min(int(n or 0), AUDIT_SAMPLE_MAX))


def _audit_recorded_sql(link: str = "ars") -> str:
    """L'article fait partie de l'échantillon d'audit de ce scénario : la file l'a servi
    comme tel (ou, avant cette règle, il a été jugé comme tel)."""
    return (f"EXISTS (SELECT 1 FROM double_blind_audit dba"
            f" WHERE dba.scenario_id = {link}.scenario_id AND dba.document_id = {link}.document_id)")


def _suggested_recorded_sql(link: str = "ars") -> str:
    """L'article a été servi par la file comme suggestion du modèle, sous le seuil."""
    return (f"EXISTS (SELECT 1 FROM double_blind_suggested dbs"
            f" WHERE dbs.scenario_id = {link}.scenario_id AND dbs.document_id = {link}.document_id)")


def _audit_pool_sql() -> str:
    """Les `:n_audit` articles de l'échantillon d'audit de `:sid`, au seuil `:thr`.

    Le vivier : les articles déjà servis comme échantillon d'abord (`double_blind_audit`),
    puis, tirés au hasard (un hachage stable de scénario et article), ceux avec un résumé
    (`has_abstract_sql`, la règle de la porte et du compte des suggestions) que la machine a
    écartés et que personne n'a encore tranchés ni jugés. Un article servi
    reste dans l'échantillon quoi que les votes ou un relecteur en fassent ensuite : sans
    cela, chaque article tranché sortait du vivier, le hachage en faisait entrer un autre,
    et l'échantillon ne finissait jamais. `IS NOT TRUE`, et non `NOT` : la porte vaut NULL
    pour un article sous le seuil jamais jugé (`NULL = 'included' OR faux`), et `NOT NULL`
    l'aurait laissé dehors."""
    status = screening_status_sql("d", "ars")
    return f"""
        SELECT ars.document_id
        FROM article_scenarios ars
        JOIN literature_document d ON d.id = ars.document_id
        WHERE ars.scenario_id = :sid
          AND d.is_duplicate IS NOT TRUE
          AND {has_abstract_sql('d')}
          AND ({_audit_recorded_sql('ars')}
               OR (({status} IS NULL OR {status} = 'pending')
                   AND ars.reviewer_1_status IS NULL AND ars.reviewer_2_status IS NULL
                   AND ({relevant_gate_sql('d', 'ars', ':thr')}) IS NOT TRUE))
        -- Ceux déjà servis d'abord : un article lié plus tard ne doit pas chasser de
        -- l'échantillon un article qu'un relecteur a déjà sous les yeux.
        ORDER BY {_audit_recorded_sql('ars')} DESC,
                 md5(ars.scenario_id || ':' || ars.document_id::text)
        LIMIT :n_audit
    """


def submit_double_blind_decision(
    scenario_id: str,
    payload: DoubleBlindDecisionIn,
    request: Request = None,
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """
    Soumet la décision d'un reviewer (1 ou 2) pour le screening double-aveugle.
    Si les deux reviewers ont statué, calcule automatiquement la concordance.
    Le vote garde la clé qui l'a rendu (`reviewer_N_by`, WP-39), derrière le code.
    """
    if payload.status not in ("included", "excluded", "pending"):
        raise HTTPException(status_code=422, detail=say("Invalid status", "status invalide"))
    code = _normalise_reviewer_code(payload.reviewer_code)
    by = actor_of(request)

    with engine.begin() as conn:
        # Vérifier que l'article appartient bien au scénario (via article_scenarios)
        exists = conn.execute(text("""
            SELECT 1 FROM article_scenarios
            WHERE document_id = :article_id AND scenario_id = :scenario_id
        """), {"article_id": payload.article_id, "scenario_id": scenario_id}).first()

        if not exists:
            raise HTTPException(status_code=404, detail=say("Article not found in this scenario",
                                                            "Article non trouvé dans ce scénario"))

        decision_origin(conn, "vote")
        # Le rôle vient du REGISTRE du serveur, jamais du client. Un client qui se donne
        # son propre rôle finit par se le donner deux fois, et le deuxième relecteur
        # écrase le premier. Et la place est à la clé qui l'a prise.
        reviewer = _reviewer_index_for_code(conn, scenario_id, code, by)
        col_status = f"reviewer_{reviewer}_status"
        col_reason = f"reviewer_{reviewer}_reason"

        # L'appartenance à l'échantillon d'audit n'est PLUS décidée ici. Tout premier vote
        # sous la porte l'y inscrivait, une suggestion du modèle comprise, si bien que la
        # strate « tirée au hasard » mêlait ce que le modèle avait choisi de montrer (audit
        # A3-24). Elle est notée quand la file SERT l'article comme échantillon d'audit
        # (cf. la file), c'est-à-dire tel que les relecteurs l'ont vu.

        # Décision reviewer PAR SCÉNARIO (article_scenarios) - autoritative pour le
        # kappa : un document partagé entre scénarios porte des votes distincts. On
        # RÉCUPÈRE les deux statuts de CE scénario pour décider de la concordance.
        #
        # ÉCRITURE UNIQUE par relecteur : le `WHERE ... IS NULL` empêche un arbitrage,
        # ou un second passage, de modifier un vote déjà rendu. Les boutons d'arbitrage
        # du panneau de conflits appelaient cet endpoint : l'arbitre réécrivait
        # `reviewer_1_status`, puis `r1 == r2` devenait vrai, `kappa_resolved` passait à
        # vrai, et le kappa comptait une concordance que personne n'avait exprimée.
        ars_row = conn.execute(text(f"""
            UPDATE article_scenarios
            SET {col_status} = :status,
                {col_reason} = :reason,
                {col_status.replace('_status', '_decided_at')} = NOW(),
                {col_status.replace('_status', '_by')} = :by
            WHERE scenario_id = :sid AND document_id = :article_id
              AND {col_status} IS NULL
            RETURNING reviewer_1_status, reviewer_2_status
        """), {
            "status": payload.status,
            "reason": payload.reason,
            "by": by,
            "sid": scenario_id,
            "article_id": payload.article_id,
        # `.mappings()` : la ligne était lue par son NOM sur un Row de SQLAlchemy 2, qui
        # ne s'indexe que par position. Le TypeError partait à l'intérieur de
        # `engine.begin()`, la transaction était annulée, le vote n'était jamais écrit et
        # l'API répondait 500. Aucun kappa ne pouvait donc exister, et la fonctionnalité
        # n'avait jamais marché depuis la découpe du paquet api.
        }).mappings().first()
        # Le dual-write global a été RETIRÉ. `literature_document` est partagé entre
        # tous les scénarios : écrire le vote d'un relecteur sur la ligne du document
        # faisait sortir l'article du sous-ensemble pertinent des AUTRES revues qui le
        # contiennent, de leur brief, de leurs extractions et de leurs exports, sans
        # qu'un seul écran de ces revues le dise. Une décision appartient à la revue où
        # elle est prise : `article_scenarios` la porte, et elle seule.

        if not ars_row:
            # L'article est bien dans le scénario (vérifié ci-dessus) : si rien n'a été
            # mis à jour, c'est que ce relecteur avait déjà voté.
            raise HTTPException(
                status_code=409,
                detail=say(f"Reviewer {reviewer} ({code}) has already decided on this article. "
                           "A double-blind vote is not rewritten; a disagreement is settled "
                           "by the arbitration.",
                           f"Le relecteur {reviewer} ({code}) a déjà statué sur cet article. "
                           "Un vote de double aveugle ne se réécrit pas ; un désaccord se "
                           "tranche par l'arbitrage."))

        r1 = ars_row["reviewer_1_status"]
        r2 = ars_row["reviewer_2_status"]
        # Les deux relecteurs ont statué DANS CE SCÉNARIO : concordance et statut de la
        # revue, par la règle que le changement de vote partage (`_settle_pair`).
        agreement, final_status = (_settle_pair(conn, scenario_id, payload.article_id, r1, r2, by=by)
                                   if (r1 and r2) else (None, None))

    # Every decision teaches the queue (api/learning.py), once it is committed.
    _learning().schedule_retrain(scenario_id)
    return {
        "id": payload.article_id,
        "reviewer": reviewer,
        "reviewer_code": code,
        "status": payload.status,
        "reviewer_1_status": r1,
        "reviewer_2_status": r2,
        "agreement": agreement,
        "final_status": final_status,
    }


def resolve_conflict(
    scenario_id: str,
    article_id: int,
    final_status: str,
    arbitrator_notes: str | None = None,
    request: Request = None,
    _: None = Depends(require_api_key),
    reason: str | None = None,
) -> dict[str, Any]:
    """Résout un conflit entre reviewers (arbitrage par un tiers). L'arbitre est l'auteur du
    statut de la revue (`screened_by`, WP-39). Une exclusion garde le motif du relecteur qui
    excluait, sauf si l'arbitre donne le sien (`reason`)."""
    if final_status not in ("included", "excluded"):
        raise HTTPException(status_code=422, detail=say("final_status must be 'included' or 'excluded'",
                                                        "final_status doit être 'included' ou 'excluded'"))

    with engine.begin() as conn:
        # Résolution PAR SCÉNARIO (autoritative). La paire est lue verrouillée : il faut un
        # désaccord à arbitrer, et un article lu depuis en texte intégral ne se règle plus
        # ici, comme au changement de vote : l'arbitrage réécrivait la décision du texte
        # intégral sur le lien, et un conflit déjà arbitré, resté dans la liste, se faisait
        # arbitrer de nouveau.
        pair = conn.execute(text("""
            SELECT reviewer_1_status, reviewer_2_status FROM article_scenarios
            WHERE scenario_id = :scenario_id AND document_id = :article_id
            FOR UPDATE
        """), {"scenario_id": scenario_id, "article_id": article_id}).first()
        if not pair:
            raise HTTPException(status_code=404, detail=say("Article not found", "Article non trouvé"))
        if not (pair[0] and pair[1] and (pair[0] != pair[1] or "pending" in pair)):
            raise HTTPException(status_code=409, detail=say(
                "No disagreement to arbitrate on this article: both reviewers must have voted, differently "
                "or with a maybe.",
                "Aucun désaccord à arbitrer sur cet article : les deux relecteurs doivent avoir voté, "
                "différemment ou avec un « peut-être »."))
        from .fulltext_stage import has_fulltext_votes
        if has_fulltext_votes(conn, scenario_id, article_id):
            raise HTTPException(status_code=409, detail=say(
                "This record has full-text votes: its title-and-abstract arbitration no longer changes.",
                "Cet article a des votes en texte intégral : son arbitrage sur titre et résumé ne "
                "change plus."))
        conn.execute(text("""
            UPDATE article_scenarios
            SET kappa_final_status = :final,
                kappa_resolved = TRUE
            WHERE scenario_id = :scenario_id AND document_id = :article_id
        """), {
            "final": final_status,
            "scenario_id": scenario_id,
            "article_id": article_id,
        })
        # Le dual-write global a été retiré ici aussi : un arbitrage rendu dans CETTE
        # revue décidait du sort de l'article dans toutes les autres.
        # Statut de screening de cette revue
        said = ((reason or "").strip() or _pair_reason(conn, scenario_id, article_id)
                if final_status == "excluded" else None)
        decision_origin(conn, "arbitration")
        _write_ars_screening(conn, scenario_id, article_id, final_status, said,
                             (arbitrator_notes or "").strip() or None, by=actor_of(request))
    _learning().schedule_retrain(scenario_id)
    return {"id": article_id, "final_status": final_status, "resolved": True}


@app.get("/user-scenarios/{scenario_id}/double-blind/kappa")
def get_user_scenario_kappa(scenario_id: str, request: Request = None) -> dict[str, Any]:
    """Kappa de Cohen pour un scénario utilisateur, PAR STRATE.

    Des populations que les relecteurs jugent pour des raisons différentes, et qu'un seul
    kappa mélangeait : le sous-ensemble pertinent (la sélection de la machine, plus les
    inclusions à la main), les suggestions du modèle prises sous le seuil, et l'échantillon
    d'audit tiré au hasard sous le seuil. Chaque paire va à la strate sous laquelle la file
    l'a servie (`double_blind_audit`, puis `double_blind_suggested`, sinon pertinent). Les
    champs de tête restent ceux du sous-ensemble pertinent, la seule strate qui existait ;
    `strata` les porte toutes, chacune avec ce qu'elle couvre (`covers`).

    `open_conflicts` : ce qui reste à arbitrer, toutes strates confondues. `arbitrated` et
    `arbitrated_by_a_voter` : les arbitrages rendus, et ceux qu'a rendus l'un des deux
    relecteurs de la paire, ce qu'une équipe de deux ne peut éviter et que la méthode doit dire.
    `seats` : les deux places, pour le propriétaire (`release` en libère une)."""
    _get_user_scenario_or_404(scenario_id)
    owner = caller_owns(caller_of(request), scenario_id)
    with engine.connect() as conn:
        rows = kappa_pairs(conn, scenario_id)
        told = conn.execute(text(f"""
            SELECT COUNT(*) FILTER (WHERE {OPEN_PAIR_SQL}) AS open_conflicts,
                   COUNT(*) FILTER (WHERE {_ARBITRATED_SQL}) AS arbitrated,
                   COUNT(*) FILTER (WHERE {_ARBITRATED_SQL} AND ars.screened_by <> '{MASTER_ACTOR}'
                                      AND ars.screened_by IN (ars.reviewer_1_by, ars.reviewer_2_by))
                       AS arbitrated_by_a_voter
            FROM article_scenarios ars
            WHERE ars.scenario_id = :sid AND ars.reviewer_1_status IS NOT NULL
              AND ars.reviewer_2_status IS NOT NULL
        """), {"sid": scenario_id}).mappings().one()
        seats = [dict(r) for r in conn.execute(text(f"""
            SELECT reviewer_index AS reviewer, CASE WHEN released_at IS NULL THEN reviewer_code END AS reviewer_code,
                   released_at IS NOT NULL AS released, {actor_name_sql('registered_by')} AS held_by_name
            FROM scenario_reviewer WHERE scenario_id = :sid ORDER BY reviewer_index
        """), {"sid": scenario_id}).mappings()] if owner else []
    size = _audit_sample_size(scenario_id)
    strata = kappa_strata(rows, size)
    return {"scenario_id": scenario_id, **strata["relevant"], "stratum": "relevant",
            "strata": strata, "audit_sample_size": size, "seats": seats,
            **{k: int(v or 0) for k, v in told.items()}}


#: A pair an arbitration settled, and the review's decision still that arbitration's.
_ARBITRATED_SQL = ("(ars.kappa_resolved IS TRUE AND ars.kappa_final_status IN ('included', 'excluded')"
                   " AND ars.screening_status = ars.kappa_final_status"
                   " AND (ars.reviewer_1_status <> ars.reviewer_2_status OR ars.reviewer_1_status = 'pending'))")


def kappa_pairs(conn, scenario_id: str) -> list:
    """Every pair of votes of the scenario (both reviewers voted), as first cast, with the two
    flags that place it in a stratum (`kappa_stratum`). First cast: a vote corrected once both
    were in is no longer an independent judgement, and correcting it raised the kappa up to a
    perfect agreement nobody had reached. A pair corrected before the first votes were kept
    counts as it stands. Read on the caller's connection: the export of
    the reviewers' decisions (api/screening_export.py) reads it in its own snapshot, so that
    its agreement sheet counts the pairs its other sheets list."""
    return conn.execute(text(f"""
        SELECT COALESCE(ars.reviewer_1_first_status, ars.reviewer_1_status) AS reviewer_1_status,
               COALESCE(ars.reviewer_2_first_status, ars.reviewer_2_status) AS reviewer_2_status,
               {_audit_recorded_sql('ars')} AS audit,
               {_suggested_recorded_sql('ars')} AS suggested
        FROM article_scenarios ars
        WHERE ars.scenario_id = :sid
          AND ars.reviewer_1_status IS NOT NULL
          AND ars.reviewer_2_status IS NOT NULL
    """), {"sid": scenario_id}).mappings().all()


def kappa_stratum(row) -> str:
    """The stratum a pair of votes counts in, from its two flags: the audit sample wins over
    the model's suggestions, and the rest is the relevant subset. PUR."""
    if row["audit"]:
        return "audit_sample"
    return "suggested" if row["suggested"] else "relevant"


def kappa_strata(rows, audit_size: int) -> dict[str, dict[str, Any]]:
    """The kappa of each stratum over the pairs `rows` (`kappa_pairs`), with what each one
    covers. `covers_code` nomme la strate pour l'interface, qui dit ce qu'elle couvre dans sa
    langue ; `covers` garde la phrase française une version (WP-25, audit A3-31). PUR."""
    covers = {**_STRATUM_COVERS,
              "audit_sample": _STRATUM_COVERS["audit_sample"].format(n=audit_size or AUDIT_SAMPLE_DEFAULT)}
    return {name: {**_kappa_stats([r for r in rows if kappa_stratum(r) == name]),
                   "covers_code": name, "covers": covers[name]}
            for name in ("relevant", "suggested", "audit_sample")}


#: Les bandes de Landis et Koch, en code pour l'interface (`interpretation_code`, traduit dans
#: les fichiers de langue) ; la phrase française reste dans `interpretation` une version, pour
#: un onglet resté ouvert sur l'ancienne interface (WP-25, audit A3-31).
KAPPA_BANDS = (
    (0.81, "almost_perfect", "Quasi-parfait (≥ 0.81)"),
    (0.61, "substantial", "Substantiel (0.61–0.80)"),
    (0.41, "moderate", "Modéré (0.41–0.60)"),
    (0.21, "fair", "Faible (0.21–0.40)"),
)


def kappa_band(kappa: float) -> tuple[str, str]:
    """Le code et la phrase française de la bande d'un kappa. PUR."""
    for floor, code, sentence in KAPPA_BANDS:
        if kappa >= floor:
            return code, sentence
    return "slight", "Médiocre (< 0.21)"


def _both_decided(r) -> bool:
    return all(r[f"reviewer_{k}_status"] in ("included", "excluded") for k in (1, 2))


def _kappa_stats(rows) -> dict[str, Any]:
    """Accord observé, accord attendu et kappa de Cohen sur des paires de votes. PUR.

    Two categories, included and excluded. A pair with a « maybe » is left out and counted
    apart (`maybes`): a maybe is no judgement, two of them counted as an agreement, and the
    record goes to the arbitration either way."""
    maybes = sum(1 for r in rows if not _both_decided(r))
    rows = [r for r in rows if _both_decided(r)]
    if not rows:
        return {
            "n_evaluated": 0, "kappa": None, "maybes": maybes,
            "interpretation_code": "none",
            "interpretation": "Aucune évaluation double-aveugle disponible",
            "agreements": {}, "conflicts": 0,
        }
    n = len(rows)
    categories = ["included", "excluded"]
    matrix = {c1: {c2: 0 for c2 in categories} for c1 in categories}
    for r in rows:
        matrix[r["reviewer_1_status"]][r["reviewer_2_status"]] += 1
    po = sum(matrix[c][c] for c in categories) / n
    pe = sum((sum(matrix[c][c2] for c2 in categories) / n) * (sum(matrix[c1][c] for c1 in categories) / n) for c in categories)
    kappa = (po - pe) / (1 - pe) if pe < 1.0 else 1.0
    band, interpretation = kappa_band(kappa)
    conflicts = sum(matrix[r1][r2] for r1 in categories for r2 in categories if r1 != r2)
    return {
        "n_evaluated": n, "maybes": maybes, "kappa": round(kappa, 4),
        "po_observed": round(po, 4), "pe_expected": round(pe, 4),
        "interpretation_code": band,
        "interpretation": interpretation, "conflicts": conflicts,
        "agreements": {c: matrix[c][c] for c in categories}, "matrix": matrix,
    }


def _owner_reads_conflicts(request: Request | None, scenario_id: str) -> None:
    if not caller_owns(caller_of(request), scenario_id):
        raise HTTPException(status_code=403, detail=say(
            "The disagreements are for the review's owner, who arbitrates: a reviewer does not read the "
            "other's vote.",
            "Les désaccords sont pour le propriétaire de la revue, qui arbitre : un relecteur ne lit pas "
            "le vote de l'autre."))


@app.get("/user-scenarios/{scenario_id}/double-blind/conflicts")
def get_user_scenario_conflicts(scenario_id: str, request: Request = None) -> list[dict[str, Any]]:
    """Les conflits double-aveugle À ARBITRER d'un scénario utilisateur. `audit_sample` dit
    si l'article a été jugé comme échantillon d'audit, pris sous le seuil.

    Un désaccord arbitré (`kappa_resolved`) n'y est plus : la liste les gardait tous, le
    compte « à résoudre » ne tombait jamais à zéro, et un conflit réglé se faisait arbitrer
    de nouveau. Une paire dont un vote est « peut-être » y est aussi (`OPEN_PAIR_SQL`).

    Réservée au propriétaire de la revue, qui arbitre : un relecteur y lisait le vote de l'autre,
    pouvait corriger le sien, et l'accord remplaçait l'arbitrage."""
    _get_user_scenario_or_404(scenario_id)
    _owner_reads_conflicts(request, scenario_id)
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT d.id, d.title, d.abstract, d.year, d.journal,
                   ars.reviewer_1_status, ars.reviewer_1_reason,
                   ars.reviewer_2_status, ars.reviewer_2_reason, ars.kappa_final_status,
                   {_audit_recorded_sql('ars')} AS audit_sample,
                   -- Qui a voté : les codes viennent après (`visible_reviewer_codes`),
                   -- la clé derrière chaque vote (WP-39) : le nom de l'utilisateur, ou
                   -- 'master' ; NULL pour un vote rendu avant que la clé soit notée.
                   {actor_name_sql('ars.reviewer_1_by')} AS reviewer_1_by_name,
                   {actor_name_sql('ars.reviewer_2_by')} AS reviewer_2_by_name
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid
              AND {OPEN_PAIR_SQL}
            ORDER BY d.id
        """), {"sid": scenario_id}).mappings().all()
        codes = visible_reviewer_codes(conn, scenario_id, request)
    return [{**dict(r), "reviewer_1_code": codes.get(1), "reviewer_2_code": codes.get(2)} for r in rows]


@app.get("/user-scenarios/{scenario_id}/double-blind/queue")
def get_user_scenario_double_blind_queue(
    scenario_id: str,
    reviewer_code: str,
    limit: int = 25,
    request: Request = None,
) -> dict[str, Any]:
    """Les articles sur lesquels CE relecteur n'a pas encore voté.

    Il n'existait aucun moyen de voter. Les deux seuls boutons du panneau de double
    aveugle étaient ceux d'arbitrage, et ils appelaient l'endpoint de décision : la liste
    des conflits ne peut se remplir que si les deux relecteurs ont voté, et rien dans
    l'interface ne permettait de le faire. La fonctionnalité affichait un kappa qui ne
    pouvait jamais exister.

    Le lot est le sous-ensemble pertinent, trié par pertinence : on ne demande pas à un
    relecteur de juger un article que la revue n'a pas retenu. Dès que les décisions
    prises ont entraîné un modèle (api/learning.py, `learned_score`), c'est lui qui
    ordonne le lot, ce que `ordering` dit, et `learning` porte son état : la liste met en
    premier ce que les décisions rendent probable. Quand l'échantillon
    d'audit est allumé, ses articles s'y ajoutent, marqués `audit_sample`, et sont
    intercalés à proportion (chaque partie avance au même rythme : un article d'audit
    tous les dix, pour mille pertinents et cent d'audit), pour que les deux kappas se
    remplissent ensemble au lieu que l'audit attende la fin du sous-ensemble pertinent.

    Only a caller that may change the scenario records what the queue served (below): for the
    read-only key, this GET writes nothing."""
    _get_user_scenario_or_404(scenario_id)
    code = _normalise_reviewer_code(reviewer_code)
    # Served, not recorded, to a caller that may not change the scenario: the read-only key, and
    # a viewer of the review (`caller_may_review`: its owner or one of its reviewers records). The recording below only freezes the stratum each served article
    # was seen under, so that the vote cast on it is ranked there in the kappa; such a caller
    # cannot vote here (its POSTs are refused, 403), so there is nothing to freeze, and its read
    # must not write into a scenario it may not change. The page is the same either way: the
    # pool is read before anything is recorded.
    caller = caller_of(request)
    records_what_it_serves = caller_may_review(caller, scenario_id)
    thr = _get_scenario_threshold(scenario_id)
    n_audit = _audit_sample_size(scenario_id)
    with engine.begin() as conn:
        reviewer = _reviewer_index_lookup(conn, scenario_id, code, actor_of(request))  # n'inscrit pas
        col = f"reviewer_{reviewer}_status"
        # Ce que CE relecteur n'a pas encore jugé : le sous-ensemble pertinent, plus
        # l'échantillon d'audit (le même pour les deux relecteurs).
        # Les suggestions du modèle, sous le seuil, entrent DANS le lot : la carte en
        # nommait cinq et renvoyait l'utilisateur chercher les autres dans le corpus, où
        # rien ne les trie, donc elles étaient comptées et jamais lues. Elles n'écrasent
        # pas l'échantillon d'audit, tiré du même vivier : son tirage doit rester aveugle
        # pour que son kappa vérifie le seuil, donc un article d'audit n'est jamais marqué
        # comme suggéré, et les suggestions l'excluent.
        suggested = f"""
            SELECT ars.document_id
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid
              AND d.is_duplicate IS NOT TRUE
              AND {has_abstract_sql('d')}
              AND ars.learned_score >= :smin
              AND ({relevant_gate_sql('d', 'ars', ':thr')}) IS NOT TRUE
              AND ars.screening_batch_id IS NULL
              AND ars.document_id NOT IN (SELECT document_id FROM audit)
            ORDER BY ars.learned_score DESC, ars.document_id
            LIMIT :n_suggest
        """
        pending = f"""
            WITH audit AS ({_audit_pool_sql()}),
            sugg AS ({suggested}),
            q AS (
                SELECT d.id, d.title, d.abstract, d.year, d.journal, d.doi,
                       ars.similarity_score, ars.rerank_score, ars.learned_score,
                       ars.reviewer_1_status, ars.reviewer_2_status,
                       (au.document_id IS NOT NULL) AS audit_sample,
                       (sg.document_id IS NOT NULL) AS below_threshold,
                       -- L'ordre de pertinence de l'application, porté jusqu'à la
                       -- fenêtre : elle triait par son propre COALESCE (audit A5-15).
                       ROW_NUMBER() OVER (ORDER BY {relevance_order_sql('d', 'ars', ':thr')})
                           AS relevance_rank,
                       CASE WHEN au.document_id IS NOT NULL
                            THEN md5(ars.scenario_id || ':' || ars.document_id::text) END AS audit_key
                FROM article_scenarios ars
                JOIN literature_document d ON d.id = ars.document_id
                LEFT JOIN audit au ON au.document_id = ars.document_id
                LEFT JOIN sugg sg ON sg.document_id = ars.document_id
                WHERE ars.scenario_id = :sid
                  AND ars.{col} IS NULL
                  -- Excluded by a bulk rule before screening (api/bulk_screening.py): out
                  -- of both reviewers' queues at once, never voted on, never in a kappa.
                  AND ars.screening_batch_id IS NULL
                  AND (au.document_id IS NOT NULL OR sg.document_id IS NOT NULL
                       OR {relevant_gate_sql('d', 'ars', ':thr')})
            )
        """
        params = {"sid": scenario_id, "thr": thr, "n_audit": n_audit,
                  "smin": _learning().SUGGEST_MIN_SCORE, "n_suggest": _learning().SUGGESTED_IN_QUEUE}
        # The counts of what is left come with the rows, as window counts over the same
        # `q`: they were a second statement recomputing the audit pool, the suggestions and
        # `q` from scratch (audit A3-23). On every row of the page, and none when nothing is
        # left, which is what they are then.
        page = conn.execute(text(f"""
            {pending}
            SELECT id, title, abstract, year, journal, doi, similarity_score, rerank_score,
                   learned_score, reviewer_1_status, reviewer_2_status, audit_sample,
                   below_threshold, n_relevant_left, n_audit_left, n_suggested_left
            FROM (
                SELECT q.*,
                       ROW_NUMBER() OVER (PARTITION BY audit_sample
                           ORDER BY audit_key,
                                    learned_score DESC NULLS LAST,
                                    relevance_rank) AS rn,
                       COUNT(*) OVER (PARTITION BY audit_sample) AS n_part,
                       COUNT(*) FILTER (WHERE NOT audit_sample AND NOT below_threshold) OVER () AS n_relevant_left,
                       COUNT(*) FILTER (WHERE audit_sample) OVER () AS n_audit_left,
                       COUNT(*) FILTER (WHERE below_threshold) OVER () AS n_suggested_left
                FROM q
            ) ranked
            ORDER BY (rn - 0.5) / n_part, audit_sample, id
            LIMIT :lim
        """), {**params, "lim": max(1, min(int(limit), 200))}).mappings().all()
        _counts = ("n_relevant_left", "n_audit_left", "n_suggested_left")
        counts = ({"relevant": page[0]["n_relevant_left"], "audit": page[0]["n_audit_left"],
                   "suggested": page[0]["n_suggested_left"]} if page else {})
        # Le vote de l'AUTRE relecteur n'est pas montré : c'est le double aveugle.
        _hidden = (*_counts, f"reviewer_{3 - reviewer}_status")
        rows = [{**{k: v for k, v in r.items() if k not in _hidden}, f"reviewer_{3 - reviewer}_status": None}
                for r in page]
        # L'échantillon d'audit est ce que la file SERT comme tel : les articles d'audit de
        # cette page y sont notés, une fois (idempotent), et les suggestions du modèle de
        # cette page dans leur propre table, pour que le kappa range chaque paire sous la
        # strate où les relecteurs l'ont vue. Ce sont les seules écritures de cette
        # lecture, et elles ne font que figer ce qui a été servi ; elles ne valent que pour
        # un code enregistré (un code inconnu a reçu 404 plus haut). Le vote, lui,
        # n'inscrit plus personne : il faisait entrer les suggestions du modèle dans
        # l'échantillon d'audit (audit A3-24).
        for _table, _flag in (("double_blind_audit", "audit_sample"),
                              ("double_blind_suggested", "below_threshold")):
            _served = [int(r["id"]) for r in rows if r[_flag]]
            if _served and records_what_it_serves:
                conn.execute(text(f"""
                    INSERT INTO {_table} (scenario_id, document_id)
                    SELECT :sid, unnest(CAST(:ids AS bigint[]))
                    ON CONFLICT DO NOTHING
                """), {"sid": scenario_id, "ids": _served})
    n_rel, n_aud = int(counts.get("relevant") or 0), int(counts.get("audit") or 0)
    n_sug = int(counts.get("suggested") or 0)
    learning = _learning().learning_summary(scenario_id)
    # Combien de suggestions le lot porte, et combien le modèle en compte : la carte doit
    # pouvoir dire "les 97" ou "les 200 premières des 1 442", sans quoi un reviewer croit
    # avoir tout vu.
    learning["suggested_in_queue"] = n_sug
    return {
        "scenario_id": scenario_id, "reviewer": reviewer, "reviewer_code": code,
        "remaining": n_rel + n_aud + n_sug, "remaining_relevant": n_rel, "remaining_audit": n_aud,
        "remaining_suggested": n_sug,
        "audit_sample_size": n_audit, "returned": len(rows),
        "ordering": "learned" if learning.get("trained") else "relevance",
        "learning": learning,
        "articles": with_notices(rows),
    }


@app.post("/user-scenarios/{scenario_id}/double-blind/register")
def register_user_scenario_reviewer(
    scenario_id: str,
    reviewer_code: str,
    request: Request = None,
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """Enregistre un code relecteur sur ce scénario et renvoie SON rôle.

    C'est le serveur qui décide, une fois pour toutes : le premier code enregistré est
    relecteur 1, le second relecteur 2, un troisième est refusé. Le client s'attribuait
    son rôle lui-même en lisant un `sessionStorage` propre à son onglet, donc deux
    relecteurs sur deux machines recevaient tous deux le rôle 1.

    La place est à la clé qui l'enregistre (`registered_by`). `registered` ne nomme le code
    de l'autre relecteur qu'au propriétaire de la revue."""
    _get_user_scenario_or_404(scenario_id)
    code = _normalise_reviewer_code(reviewer_code)
    with engine.begin() as conn:
        index = _reviewer_index_for_code(conn, scenario_id, code, actor_of(request))
        codes = visible_reviewer_codes(conn, scenario_id, request)
    return {
        "scenario_id": scenario_id, "reviewer": index, "reviewer_code": code,
        "registered": {i: c for i, c in sorted(codes.items()) if c is not None},
    }


@app.post("/user-scenarios/{scenario_id}/double-blind/seats/{reviewer}/release")
def release_user_scenario_seat(scenario_id: str, reviewer: int, request: Request = None,
                               _: None = Depends(require_api_key)) -> dict[str, Any]:
    """The owner frees the seat of a reviewer who no longer screens: the votes stay, under their
    author, and the next reviewer who registers a code takes the seat and votes on what is left.
    The review keeps its two seats. Done by itself when the member leaves or is removed."""
    _get_user_scenario_or_404(scenario_id)
    with engine.begin() as conn:
        if not release_seat(conn, scenario_id, reviewer, actor_of(request)):
            raise HTTPException(status_code=404, detail=say(
                f"Nobody holds reviewer {reviewer}'s seat on this review.",
                f"Personne ne tient la place du relecteur {reviewer} sur cette revue."))
    return {"scenario_id": scenario_id, "reviewer": reviewer, "released": True}


@app.post("/user-scenarios/{scenario_id}/double-blind/decision/change")
def change_user_scenario_double_blind_decision(
    scenario_id: str,
    payload: DoubleBlindDecisionIn,
    request: Request = None,
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """Revenir sur SA propre décision, et dire ce que cela annule.

    Le vote ordinaire s'écrit UNE FOIS (`WHERE ... IS NULL`), et c'est volontaire : sans
    cette garde, un arbitrage réécrivait le vote d'un relecteur et le kappa comptait une
    concordance que personne n'avait exprimée. Mais un relecteur doit pouvoir se
    corriger, sinon la première erreur est définitive. Le changement passe donc par ici,
    explicitement, et il remet en cause ce qui avait été déduit de l'ancien vote : un
    arbitrage rendu sur l'ancienne paire est annulé, puisqu'il portait sur des votes qui
    n'existent plus, et l'accord est recalculé AUSSITÔT, par la règle du vote
    (`_settle_pair`) : après « inclus, inclus », un relecteur qui passe à « exclu » met la
    revue en `pending` et ouvre un conflit à arbitrer. La revue restait sur « inclus », sans
    conflit, et le modèle de la file n'était pas réentraîné (audit A3-21). Le compteur de
    changements reste sur la ligne : un historique de screening doit dire qu'une décision a
    bougé."""
    _get_user_scenario_or_404(scenario_id)
    if payload.status not in ("included", "excluded", "pending", "undecided"):
        raise HTTPException(status_code=422,
                            detail=say("status must be included, excluded, pending or undecided",
                                       "status doit être included, excluded, pending ou undecided"))
    code = _normalise_reviewer_code(payload.reviewer_code or "")
    by = actor_of(request)
    with engine.begin() as conn:
        # SA décision : la place de ce code doit être celle de la clé qui la change.
        reviewer = _reviewer_index_for_code(conn, scenario_id, code, by)
        col = f"reviewer_{reviewer}"
        before = conn.execute(text(f"""
            SELECT {col}_status AS my_status, {col}_by AS cast_by, kappa_final_status, kappa_resolved
            FROM article_scenarios
            WHERE scenario_id = :sid AND document_id = :article_id
            FOR UPDATE
        """), {"sid": scenario_id, "article_id": payload.article_id}).mappings().first()
        if before is None:
            raise HTTPException(status_code=404, detail=say("Article not found in this scenario",
                                                            "Article non trouvé dans ce scénario"))
        if before["my_status"] is None:
            raise HTTPException(status_code=409,
                                detail=say("No decision of this reviewer on this article: vote first.",
                                           "Aucune décision de ce relecteur sur cet article : votez d'abord."))
        # A seat passes from a reviewer who left to the next (`release_seat`); the votes do not.
        if by != MASTER_ACTOR and before["cast_by"] not in (None, by, MASTER_ACTOR):
            raise HTTPException(status_code=409, detail=say(
                "This vote is the reviewer's who held this seat before you: it stays theirs.",
                "Ce vote est celui du relecteur qui tenait cette place avant vous : il reste le sien."))
        # Read in full since (api/fulltext_stage.py): the title-and-abstract pair it was
        # retained on can no longer be settled again, or it would write over the full-text
        # decision on the link.
        from .fulltext_stage import has_fulltext_votes
        if has_fulltext_votes(conn, scenario_id, payload.article_id):
            raise HTTPException(status_code=409, detail=say(
                "This record has full-text votes: its title-and-abstract votes no longer change.",
                "Cet article a des votes en texte intégral : ses votes sur titre et résumé ne "
                "changent plus."))
        # `undecided` efface le vote : l'article revient dans la file de ce relecteur.
        # `pending` est un vote à part entière (le « peut-être » d'un screening), qui sort
        # l'article de la file sans le trancher.
        new_status = None if payload.status == "undecided" else payload.status
        _keep_first_votes(conn, scenario_id, payload.article_id)
        decision_origin(conn, "vote_changed", by)
        row = conn.execute(text(f"""
            UPDATE article_scenarios
            SET {col}_status = :status,
                {col}_reason = :reason,
                {col}_decided_at = NOW(),
                {col}_changes = COALESCE({col}_changes, 0) + 1,
                {col}_by = :by,
                kappa_resolved = FALSE,
                kappa_final_status = NULL
            WHERE scenario_id = :sid AND document_id = :article_id
            RETURNING reviewer_1_status, reviewer_2_status, {col}_changes AS changes
        """), {"status": new_status, "reason": payload.reason, "by": by,
               "sid": scenario_id, "article_id": payload.article_id}).mappings().first()
        # Dans la MÊME transaction : la paire est réglée de nouveau, et le statut de la revue
        # avec elle ; quand il change de côté, `_write_ars_screening` périme ce que le
        # sous-ensemble pertinent avait produit (cartes, clustering).
        agreement, final_status = _settle_pair(
            conn, scenario_id, payload.article_id, row["reviewer_1_status"], row["reviewer_2_status"],
            was_settled=bool(before["kappa_final_status"]), by=by)
        status_now = conn.execute(text(
            "SELECT screening_status FROM article_scenarios WHERE scenario_id = :sid AND document_id = :aid"),
            {"sid": scenario_id, "aid": payload.article_id}).scalar()
    # Un vote changé enseigne la file comme un vote nouveau (api/learning.py).
    _learning().schedule_retrain(scenario_id)
    return {
        "scenario_id": scenario_id, "article_id": payload.article_id, "reviewer": reviewer,
        "was": before["my_status"], "now": row["reviewer_1_status"] if reviewer == 1 else row["reviewer_2_status"],
        "changes": int(row["changes"] or 0),
        # Ce que ce changement a annulé, dit plutôt que fait en silence.
        "arbitration_cleared": bool(before["kappa_final_status"]),
        "agreement_recomputed": bool(before["kappa_resolved"]) or agreement is not None,
        # Et ce que la paire décide maintenant.
        "agreement": agreement, "final_status": final_status, "screening_status": status_now,
    }


@app.get("/user-scenarios/{scenario_id}/double-blind/decisions")
def get_user_scenario_my_decisions(
    scenario_id: str,
    reviewer_code: str,
    limit: int = 200,
    offset: int = 0,
    request: Request = None,
) -> dict[str, Any]:
    """Ce que CE relecteur a décidé, du plus récent au plus ancien, pour le relire et le
    changer.

    Un vote partait et disparaissait : la file ne montre que ce qui reste à juger, et
    rien ne disait ce qu'on avait déjà décidé, ni ne permettait de revenir dessus. Un
    screening se relit, et une décision se corrige : c'est une exigence de la méthode,
    pas un confort. Le changement passe par l'endpoint de décision habituel, qui réécrit
    la colonne de ce relecteur."""
    _get_user_scenario_or_404(scenario_id)
    code = _normalise_reviewer_code(reviewer_code)
    thr = _get_scenario_threshold(scenario_id)
    gate = relevant_gate_sql("d", "ars", ":thr")
    with engine.begin() as conn:
        # Lecture, n'inscrit pas ; les votes d'une place ne sont lus que par sa clé.
        reviewer = _reviewer_index_lookup(conn, scenario_id, code, actor_of(request))
        col, col_reason = f"reviewer_{reviewer}_status", f"reviewer_{reviewer}_reason"
        col_prefix = f"reviewer_{reviewer}"
        # Not those of a reviewer who left this seat: they stay theirs. The master key reads all.
        by = actor_of(request)
        mine = (f"(:by = '{MASTER_ACTOR}' OR ars.{col_prefix}_by IS NULL"
                f" OR ars.{col_prefix}_by IN (:by, '{MASTER_ACTOR}'))")
        rows = conn.execute(text(f"""
            SELECT ars.document_id AS id, d.title, d.year, d.journal, d.doi,
                   ars.similarity_score, ars.rerank_score, ars.learned_score,
                   ars.{col} AS my_status, ars.{col_reason} AS my_reason,
                   ars.kappa_final_status,
                   ars.{col_prefix}_decided_at AS decided_at,
                   COALESCE(ars.{col_prefix}_changes, 0) AS changes,
                   ({gate}) AS above_threshold
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND ars.{col} IS NOT NULL AND {mine}
            ORDER BY ars.{col_prefix}_decided_at DESC NULLS LAST, ars.document_id DESC
            LIMIT :lim OFFSET :off
        """), {"sid": scenario_id, "thr": thr, "by": by,
               "lim": max(1, min(int(limit), 500)), "off": max(0, int(offset))}).mappings().all()
        counts = conn.execute(text(f"""
            SELECT COUNT(*) FILTER (WHERE ars.{col} = 'included')  AS included,
                   COUNT(*) FILTER (WHERE ars.{col} = 'excluded')  AS excluded,
                   COUNT(*) FILTER (WHERE ars.{col} IS NOT NULL)   AS total
            FROM article_scenarios ars WHERE ars.scenario_id = :sid AND {mine}
        """), {"sid": scenario_id, "by": by}).mappings().first() or {}
    return {
        "scenario_id": scenario_id, "reviewer": reviewer, "reviewer_code": code,
        "included": int(counts.get("included") or 0),
        "excluded": int(counts.get("excluded") or 0),
        "total": int(counts.get("total") or 0),
        "decisions": [dict(r) for r in rows],
    }


@app.post("/user-scenarios/{scenario_id}/double-blind/resolve")
def resolve_user_scenario_conflict(
    scenario_id: str,
    article_id: int,
    final_status: str,
    arbitrator_notes: str | None = None,
    reason: str | None = None,
    request: Request = None,
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """Arbitrage d'un désaccord, pour un scénario utilisateur. `reason` : le motif d'une
    exclusion, celui du relecteur qui excluait à défaut.

    La route n'existait que sous l'ancien préfixe des scénarios intégrés, donc inatteignable
    pour tout scénario réel. Les boutons d'arbitrage du panneau appelaient faute de mieux
    l'endpoint de DÉCISION, qui réécrivait le vote d'un relecteur : `r1 == r2` devenait
    alors vrai, `kappa_resolved` passait à vrai, et le kappa comptait une concordance
    que personne n'avait exprimée."""
    _get_user_scenario_or_404(scenario_id)
    return resolve_conflict(scenario_id, article_id, final_status, arbitrator_notes, reason=reason, request=request)


@app.post("/user-scenarios/{scenario_id}/double-blind/decision")
def submit_user_scenario_double_blind_decision(
    scenario_id: str,
    payload: DoubleBlindDecisionIn,
    request: Request = None,
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """Décision double-aveugle pour un article d'un scénario utilisateur."""
    _get_user_scenario_or_404(scenario_id)
    # Vérifier que l'article appartient au scénario
    with engine.connect() as conn:
        exists = conn.execute(text("""
            SELECT 1 FROM article_scenarios WHERE document_id = :doc_id AND scenario_id = :sid
        """), {"doc_id": payload.article_id, "sid": scenario_id}).first()
    if not exists:
        raise HTTPException(status_code=404, detail=say("Article not found in this user scenario",
                                                        "Article non trouvé dans ce scénario utilisateur"))
    # Déléguer à l'implémentation existante
    return submit_double_blind_decision(scenario_id, payload, request)
