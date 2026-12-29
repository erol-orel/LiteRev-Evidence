"""The PRISMA 2020 flow of an updated review: a frozen version against the review as it is.

PRISMA 2020 has a second diagram for the update of a review: the studies of the previous
version on one side, the flow of what is new on the other, and the total. A living review had
its frozen versions (api/review_versions.py) and one diagram, of its whole corpus (lot 8c).

Every record is counted once, by the rules of the PRISMA card (`review._title_abstract_flow`,
`fulltext_stage.fulltext_counts`), written here record by record (`_OUTCOMES`), because the
update needs to know WHICH records are new and which studies left:

  - the new records are those the version did not hold (`review_version.corpus_ids`; for a
    version frozen before that list was kept, the links made after it), and
    new = removed by a bulk rule + retained + excluded + not yet screened;
  - total = studies of the previous version - those no longer included
            + new studies among the new records
            + studies included since among the records the version already held.

The total is the card's own number, and `tests/test_the_prisma_of_an_update.py` holds both
equalities and the agreement with the card.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import text

from .core import actor_name_sql, app, engine, require_api_key, say
from .fulltext_stage import FULLTEXT_REASONS, fulltext_join_sql, fulltext_population_sql
from .review import (_BY_RULE, _PRISMA_TEXT, AUTOMATION_RULE_CRITERIA, _actor_text, get_user_scenario_prisma, prisma_file)
from .scenario_store import (_get_scenario_threshold, _get_user_scenario_or_404, has_abstract_sql,
                             not_duplicate_sql, relevant_gate_sql, screening_status_sql,
                             to_screen_sql)

_ST = screening_status_sql("d", "ars")
_ABS = has_abstract_sql("d")

#: Where each record of the review stands, one row per record outside the duplicates.
#: `ta`: its place in the title and abstract stage, the terms of `_title_abstract_flow`;
#: `ft`: its full-text decision; `study`: counted among the studies included. Reads `:sid`,
#: `:thr`, and what the PRISMA answer says of the review: `:by_thr` (the threshold is the
#: screening), `:done` (the screening is complete), `:ft` (the full-text stage has a vote).
_OUTCOMES = f"""
    SELECT o.*, CASE WHEN CAST(:ft AS boolean) THEN COALESCE(o.ft = 'included', FALSE)
                     ELSE o.ta = 'retained' END AS study
    FROM (
        SELECT d.id, ars.assigned_at, ars.screening_reason AS reason, ars.screening_batch_id AS batch_id,
               split_part(COALESCE(ft.final_reason, ''), ':', 1) AS ft_reason,
               CASE WHEN CAST(:ft AS boolean) AND {fulltext_population_sql()} THEN ft.final_status END AS ft,
               CASE
                 WHEN {_ST} = 'included' THEN 'retained'
                 WHEN {_ST} = 'excluded' THEN CASE
                   WHEN CAST(:ft AS boolean) AND ft.final_status = 'excluded' THEN 'retained'
                   WHEN {_BY_RULE} THEN 'rule'
                   WHEN ars.screening_batch_id IS NOT NULL THEN 'excluded_by_learned_ranking'
                   ELSE 'excluded_by_reviewer' END
                 WHEN {to_screen_sql('d', 'ars', ':thr')} THEN CASE
                   WHEN NOT CAST(:by_thr AS boolean) THEN 'awaiting_in_queue'
                   WHEN {relevant_gate_sql('d', 'ars', ':thr')} THEN 'retained'
                   ELSE 'excluded_below_rerank' END
                 WHEN NOT {_ABS} THEN
                   CASE WHEN CAST(:done AS boolean) THEN 'no_abstract_not_screened' ELSE 'no_abstract_not_yet_screened' END
                 WHEN ars.similarity_score IS NULL THEN 'not_scored'
                 ELSE CASE WHEN CAST(:done AS boolean) THEN 'excluded_by_automation_tool'
                           ELSE 'below_threshold_not_yet_screened' END
               END AS ta
        FROM article_scenarios ars
        JOIN literature_document d ON d.id = ars.document_id
        {fulltext_join_sql()}
        WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')}
    ) o
"""

_EXCLUDED = ("excluded_by_reviewer", "excluded_by_automation_tool", "excluded_below_rerank",
             "excluded_by_learned_ranking", "no_abstract_not_screened")
_NOT_YET = ("awaiting_in_queue", "below_threshold_not_yet_screened", "no_abstract_not_yet_screened", "not_scored")


def _params(scenario_id: str, thr: float, prisma: dict[str, Any]) -> dict[str, Any]:
    return {"sid": scenario_id, "thr": thr,
            "by_thr": bool((prisma.get("manual_curation") or {}).get("screening_by_threshold")),
            "done": bool((prisma.get("title_abstract") or {}).get("complete")),
            "ft": bool((prisma.get("eligibility") or {}).get("fulltext_stage"))}


def corpus_and_studies(conn, scenario_id: str, thr: float, prisma: dict[str, Any]) -> tuple[list[int], list[int]]:
    """The records of the review and, among them, the studies the PRISMA answer counts as
    included: what a frozen version keeps to be compared later."""
    rows = conn.execute(text(f"SELECT id, study FROM ({_OUTCOMES}) x ORDER BY id"),
                        _params(scenario_id, thr, prisma)).all()
    return [int(r[0]) for r in rows], [int(r[0]) for r in rows if r[1]]


def version_study_ids(v: dict[str, Any]) -> list[int] | None:
    """The studies of a frozen version. A version frozen before the list was kept has the
    records a person included and the relevant ones: one of the two is that list when it has
    the number the version's own diagram gave. None when neither is: nothing is guessed. PURE."""
    if v.get("study_ids") is not None:
        return [int(i) for i in v["study_ids"]]
    prisma = v.get("prisma") or {}
    n = (prisma.get("included") or {}).get("total_included")
    if len(v.get("included_ids") or []) == n:
        return [int(i) for i in v["included_ids"]]
    if (prisma.get("manual_curation") or {}).get("screening_by_threshold") and len(v.get("relevant_ids") or []) == n:
        return [int(i) for i in v["relevant_ids"]]
    return None


def update_counts(rows: list[dict[str, Any]], previous: list[int], fulltext: bool) -> dict[str, Any]:
    """The figures of the update from the records that matter to it: the new ones, the studies
    of the previous version, the studies of now. PURE.

    Each row: id, is_new, ta, ft, ft_reason, study, reason, rule_reason, automation."""
    was = set(previous)
    new = [r for r in rows if r["is_new"]]
    ta = Counter(r["ta"] for r in new)

    def reasons(of: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
        c = Counter(((r.get(key) or "").strip(), bool(r.get("automation"))) for r in of)
        return [{"reason": k, "automation": auto, "articles": n}
                for (k, auto), n in sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))]

    ruled = [r for r in new if r["ta"] == "rule"]
    sought = [r for r in new if r["ta"] == "retained"]
    ft_out = [r for r in new if r["ft"] == "excluded"]
    not_retrieved = sum(1 for r in ft_out if r["ft_reason"] == "no_full_text")
    ft_in = sum(1 for r in new if r["ft"] == "included")
    order = {c: i for i, c in enumerate(FULLTEXT_REASONS)}
    ft_reasons = Counter(r["ft_reason"] or "other" for r in ft_out if r["ft_reason"] != "no_full_text")
    here = {r["id"]: r for r in rows}
    lost: Counter = Counter()
    for i in was:
        r = here.get(i)
        if r is None:
            lost["left_corpus"] += 1
        elif not r["study"]:
            lost["excluded_fulltext" if r["ft"] == "excluded"
                 else "awaiting_fulltext" if fulltext and r["ta"] == "retained"
                 else "excluded_title_abstract" if r["ta"] in ("excluded_by_reviewer", "excluded_by_learned_ranking", "rule")
                 else "undecided"] += 1
    new_studies = sum(1 for r in new if r["study"] and r["id"] not in was)
    since = sum(1 for r in rows if r["study"] and not r["is_new"] and r["id"] not in was)
    n_lost = sum(lost.values())
    return {
        "previous": {"studies": len(was), "no_longer_included": n_lost, "by_reason": dict(lost)},
        "new_records": {
            "added": len(new),
            "removed_by_automation_rules": sum(1 for r in ruled if r["automation"]),
            "removed_by_other_rules": sum(1 for r in ruled if not r["automation"]),
            "removed_by_rule_reasons": reasons(ruled, "rule_reason"),
            "screened": len(new) - len(ruled),
            "excluded": sum(ta[k] for k in _EXCLUDED), **{k: ta[k] for k in _EXCLUDED},
            "excluded_by_reason": reasons([r for r in new if r["ta"] == "excluded_by_reviewer"], "reason"),
            "not_yet_screened": sum(ta[k] for k in _NOT_YET), **{k: ta[k] for k in _NOT_YET},
            "retained": len(sought),
            **({"reports_not_retrieved": not_retrieved, "fulltext_assessed": len(ft_out) - not_retrieved + ft_in,
                "fulltext_excluded": len(ft_out) - not_retrieved,
                "fulltext_excluded_by_reason": [{"reason": k, "articles": n} for k, n in
                                                sorted(ft_reasons.items(), key=lambda kv: order.get(kv[0], len(order)))],
                "fulltext_awaiting": max(0, len(sought) - len(ft_out) - ft_in)} if fulltext else {}),
        },
        "included": {"new_studies": new_studies, "since_among_earlier_records": since,
                     "from_previous_version": len(was) - n_lost,
                     "total": len(was) - n_lost + new_studies + since},
    }


def _searches_since(ident: dict[str, Any], frozen_at: datetime) -> dict[str, int]:
    """What the searches relaunched since the version found, each as the card shows it: a source
    replayed from its cache and already counted by an earlier search is not counted again. PURE."""
    out = {"n": 0, "databases": 0, "library": 0}
    for r in ident.get("rounds") or []:
        try:
            at = datetime.fromisoformat(str(r.get("computed_at")))
        except ValueError:
            continue
        if (at if at.tzinfo else at.replace(tzinfo=timezone.utc)) <= frozen_at:
            continue
        skipped = {k: int(n or 0) for k, n in (r.get("replayed_not_counted") or {}).items()}
        lib = skipped.pop("db_cache", 0)
        out["n"] += 1
        out["databases"] += max(0, int(r.get("records_identified_databases") or 0) - sum(skipped.values()))
        out["library"] += max(0, int(r.get("records_identified_library") or 0) - lib)
    return out


def _version_or_404(conn, scenario_id: str, version_id: int) -> dict[str, Any]:
    row = conn.execute(text(f"""
        SELECT id, label, created_at, created_at AT TIME ZONE current_setting('TimeZone') AS frozen_at,
               {actor_name_sql('created_by')} AS created_by_name, threshold, prisma, included_ids,
               relevant_ids, study_ids, corpus_ids IS NOT NULL AS has_corpus
        FROM review_version WHERE scenario_id = :sid AND id = :id"""),
        {"sid": scenario_id, "id": int(version_id)}).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail=say("Version not found", "Version introuvable"))
    return dict(row)


def prisma_update(scenario_id: str, version_id: int) -> dict[str, Any]:
    """The figures of the review's update since the frozen version `version_id`."""
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        v = _version_or_404(conn, scenario_id, version_id)
    previous = version_study_ids(v)
    if previous is None:
        raise HTTPException(status_code=409, detail=say(
            "This version was frozen before LiteRev kept the list of its studies, so what changed since "
            "cannot be told. Freeze a new version: the next update will be compared with it.",
            "Cette version a été figée avant que LiteRev ne garde la liste de ses études : ce qui a changé "
            "depuis ne peut pas être dit. Figez une nouvelle version : la prochaine mise à jour lui sera comparée."))
    thr = float(_get_scenario_threshold(scenario_id))
    now = get_user_scenario_prisma(scenario_id, threshold=None)
    params = _params(scenario_id, thr, now)
    with engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(text(f"""
            SELECT x.id, x.is_new, x.ta, x.ft, x.ft_reason, x.study, x.reason,
                   COALESCE(NULLIF(TRIM(x.reason), ''), b.reason, '') AS rule_reason,
                   x.ta = 'rule' AND COALESCE(jsonb_exists_any(b.criteria -> 'criteria', CAST(:auto AS text[])), FALSE)
                     AS automation
            FROM (SELECT o.*, p.id IS NOT NULL AS was_study,
                         CASE WHEN CAST(:has_corpus AS boolean) THEN w.id IS NULL
                              ELSE COALESCE(o.assigned_at > v.created_at, FALSE) END AS is_new
                  FROM ({_OUTCOMES}) o
                  JOIN review_version v ON v.id = :vid
                  LEFT JOIN (SELECT DISTINCT CAST(jsonb_array_elements_text(corpus_ids) AS bigint) AS id
                             FROM review_version WHERE id = :vid AND corpus_ids IS NOT NULL) w ON w.id = o.id
                  LEFT JOIN (SELECT DISTINCT unnest(CAST(:prev AS bigint[])) AS id) p ON p.id = o.id) x
            LEFT JOIN screening_bulk_action b ON b.id = x.batch_id
            WHERE x.is_new OR x.study OR x.was_study
        """), {**params, "vid": int(version_id), "prev": previous, "has_corpus": v["has_corpus"],
               "auto": list(AUTOMATION_RULE_CRITERIA)}).mappings()]
    frozen = v["prisma"] or {}
    counts = update_counts(rows, previous, params["ft"])
    counts["previous"]["stage"] = (frozen.get("included") or {}).get("stage") or "title_abstract"
    counts["included"]["stage"] = "full_text" if params["ft"] else "title_abstract"
    return {
        "scenario_id": scenario_id, "scenario_title": now.get("scenario_title"),
        "version": {"id": int(v["id"]), "label": v["label"], "created_by_name": v["created_by_name"],
                    "created_at": v["created_at"].isoformat() if v["created_at"] else None,
                    "threshold": v["threshold"]},
        "threshold": thr,
        "searches_since": _searches_since(now.get("identification") or {}, v["frozen_at"]),
        # How the new records are told: the version's own list, or the date of their link.
        "new_records_from": "list" if v["has_corpus"] else "dates",
        **counts,
    }


_TEXT = {
    "en": {
        "title": "PRISMA 2020 flow diagram for the updated review",
        "s_previous": "Previous", "s_new": "New", "s_total": "Total",
        "frozen": "Version of {date}{label}{by}", "by": ", by {name}",
        "prev_full_text": "Studies included in the previous version of the review",
        "prev_title_abstract": "Records retained at title and abstract in the previous version",
        "lost": "No longer included",
        "left_corpus": "No longer in the corpus, or merged with another record",
        "excluded_fulltext": "Excluded since on the full text",
        "awaiting_fulltext": "Awaiting a full-text decision",
        "excluded_title_abstract": "Excluded since on title and abstract",
        "undecided": "Below the threshold, or without a decision now",
        "added": "New records added to the review since that version",
        "searches": "Found in the databases by the {n} searches relaunched since",
        "searches_1": "Found in the databases by the search relaunched since",
        "searches_library": "Found in the local library by the same searches",
        "new_screened": "New records screened",
        "tool_similarity": "By an automation tool: similarity below {thr}",
        "tool_rerank": "By an automation tool: rerank score below its threshold",
        "new_studies_full_text": "New studies included, from the new records",
        "new_studies_title_abstract": "New records retained at title and abstract",
        "since": "Included since, from records the previous version already held",
        "since_title_abstract": "Retained since, from records the previous version already held",
        "kept": "From the previous version",
        "total_full_text": "Total studies included in the updated review",
        "total_title_abstract": "Total records retained at title and abstract in the updated review",
        "note_added": "The searches find again the records the review already holds: only those it did not hold are new.",
        "note_threshold": "The relevance threshold went from {old} to {new} since that version.",
        "note_dates": "That version kept no list of its records: the new ones are told by the date they joined the review.",
        "note_stage": "The previous version had no full-text decision: its number is the records retained at title and abstract.",
    },
    "fr": {
        "title": "Diagramme de flux PRISMA 2020 de la revue mise à jour",
        "s_previous": "Avant", "s_new": "Ajouts", "s_total": "Total",
        "frozen": "Version du {date}{label}{by}", "by": ", par {name}",
        "prev_full_text": "Études incluses dans la version précédente de la revue",
        "prev_title_abstract": "Enregistrements retenus sur titre et résumé dans la version précédente",
        "lost": "Ne sont plus inclus",
        "left_corpus": "Sortis du corpus, ou fusionnés avec une autre notice",
        "excluded_fulltext": "Exclus depuis sur texte intégral",
        "awaiting_fulltext": "En attente d'une décision sur texte intégral",
        "excluded_title_abstract": "Exclus depuis sur titre et résumé",
        "undecided": "Sous le seuil, ou sans décision désormais",
        "added": "Nouveaux enregistrements ajoutés à la revue depuis cette version",
        "searches": "Trouvés dans les bases par les {n} recherches relancées depuis",
        "searches_1": "Trouvés dans les bases par la recherche relancée depuis",
        "searches_library": "Trouvés dans la bibliothèque locale par les mêmes recherches",
        "new_screened": "Nouveaux enregistrements passés à la sélection",
        "tool_similarity": "Par un outil automatique : similarité sous {thr}",
        "tool_rerank": "Par un outil automatique : score de rerank sous son seuil",
        "new_studies_full_text": "Nouvelles études incluses, parmi les nouveaux enregistrements",
        "new_studies_title_abstract": "Nouveaux enregistrements retenus sur titre et résumé",
        "since": "Incluses depuis, parmi les enregistrements que la version précédente avait déjà",
        "since_title_abstract": "Retenus depuis, parmi les enregistrements que la version précédente avait déjà",
        "kept": "De la version précédente",
        "total_full_text": "Total des études incluses dans la revue mise à jour",
        "total_title_abstract": "Total des enregistrements retenus sur titre et résumé dans la revue mise à jour",
        "note_added": "Les recherches retrouvent les notices que la revue a déjà : seules celles qu'elle n'avait pas sont nouvelles.",
        "note_threshold": "Le seuil de pertinence est passé de {old} à {new} depuis cette version.",
        "note_dates": "Cette version n'a pas gardé la liste de ses notices : les nouvelles sont celles entrées dans la revue après elle.",
        "note_stage": "La version précédente n'avait aucune décision sur texte intégral : son nombre est celui des enregistrements retenus sur titre et résumé.",
    },
}


def prisma_update_flow(u: dict[str, Any], lang: str = "en") -> dict[str, Any]:
    """The update's figures as the stages of boxes the PRISMA files are drawn from
    (`review.prisma_layout`): each number names its field in `u`. PURE."""
    lang = "fr" if lang == "fr" else "en"
    T = {**_PRISMA_TEXT[lang], **_TEXT[lang]}
    prev, new, inc, since = u["previous"], u["new_records"], u["included"], u["searches_since"]
    version = u["version"]

    def line(label: str, section: dict, key: str, path: str, level: int = 0, bold: bool = False,
             zero: bool = True) -> list[dict]:
        n = section.get(key)
        return [] if n is None or (n == 0 and not zero) else [
            {"text": label, "n": n, "field": f"{path}.{key}", "level": level, "bold": bold}]

    def said(s: str) -> dict:
        return {"text": s, "n": None, "field": None, "level": 0, "bold": False}

    def listed(rows: list[dict], path: str, level: int, words: dict | None = None) -> list[dict]:
        # Every reason counts and the list is short enough to print: twelve, then the rest as one.
        out = [{"text": (words or {}).get(r["reason"], r["reason"]) or T["no_reason"], "n": r["articles"],
                "field": f"{path}[{i}].articles", "level": level, "bold": False} for i, r in enumerate(rows[:12])]
        rest = rows[12:]
        if rest:
            out.append({"text": T["reason_other"].format(n=len(rest)), "n": sum(r["articles"] for r in rest),
                        "field": None, "level": level, "bold": False})
        return out

    frozen = T["frozen"].format(
        date=str(version.get("created_at") or "-")[:10], label=f" ({version['label']})" if version.get("label") else "",
        by=T["by"].format(name=_actor_text(version["created_by_name"], T)) if version.get("created_by_name") else "")
    rules = new["removed_by_rule_reasons"]
    N = "new_records"
    removed = [
        *line(T["rule_automation"], new, "removed_by_automation_rules", N, 1, zero=False),
        *[ln for ln, r in zip(listed(rules, f"{N}.removed_by_rule_reasons", 2), rules, strict=False) if r["automation"]],
        *line(T["rule_other"], new, "removed_by_other_rules", N, 1, zero=False),
        *[ln for ln, r in zip(listed(rules, f"{N}.removed_by_rule_reasons", 2), rules, strict=False) if not r["automation"]],
    ]
    thr = f"{u['threshold'] * 100:.0f}%"
    stages = [
        {"label": T["s_previous"],
         "main": [*line(T[f"prev_{prev['stage']}"], prev, "studies", "previous", bold=True), said(frozen)],
         "side": [*line(T["lost"], prev, "no_longer_included", "previous", bold=True),
                  *[ln for k in ("excluded_title_abstract", "excluded_fulltext", "awaiting_fulltext", "undecided",
                                 "left_corpus")
                    for ln in line(T[k], prev["by_reason"], k, "previous.by_reason", 1, zero=False)]]},
        {"label": T["s_new"],
         "main": [*line(T["added"], new, "added", N, bold=True),
                  *(line(T["searches_1"] if since["n"] == 1 else T["searches"].format(n=since["n"]),
                         since, "databases", "searches_since")
                    + line(T["searches_library"], since, "library", "searches_since", zero=False) if since["n"] else [])],
         "side": [{**said(T["removed"]), "bold": True}, *removed] if removed else []},
        {"label": T["screening"],
         "main": line(T["new_screened"], new, "screened", N, bold=True),
         "side": [*line(T["excluded"], new, "excluded", N, bold=True),
                  *line(T["excluded_reviewer"], new, "excluded_by_reviewer", N, 1, zero=False),
                  *listed(new["excluded_by_reason"], f"{N}.excluded_by_reason", 2),
                  *line(T["tool_similarity"].format(thr=thr), new, "excluded_by_automation_tool", N, 1, zero=False),
                  *line(T["tool_rerank"], new, "excluded_below_rerank", N, 1, zero=False),
                  *line(T["excluded_learned"], new, "excluded_by_learned_ranking", N, 1, zero=False),
                  *line(T["no_abstract_out"], new, "no_abstract_not_screened", N, 1, zero=False),
                  *line(T["not_yet"], new, "not_yet_screened", N, bold=True, zero=False),
                  *line(T["awaiting_queue"], new, "awaiting_in_queue", N, 1, zero=False),
                  *line(T["below_not_yet"], new, "below_threshold_not_yet_screened", N, 1, zero=False),
                  *line(T["no_abstract_not_yet"], new, "no_abstract_not_yet_screened", N, 1, zero=False),
                  *line(T["not_scored"], new, "not_scored", N, 1, zero=False)]},
    ]
    full = inc["stage"] == "full_text"
    if full:
        stages += [
            {"label": T["retrieval"], "main": line(T["sought"], new, "retained", N, bold=True),
             "side": [*line(T["not_retrieved"], new, "reports_not_retrieved", N, bold=True),
                      *line(T["ft_awaiting"], new, "fulltext_awaiting", N, bold=True)]},
            {"label": T["eligibility"], "main": line(T["assessed"], new, "fulltext_assessed", N, bold=True),
             "side": [*line(T["ft_excluded"], new, "fulltext_excluded", N, bold=True),
                      *listed(new["fulltext_excluded_by_reason"], f"{N}.fulltext_excluded_by_reason", 1, T)]}]
    stages += [
        {"label": T["included_stage"] if full else T["retained_stage"],
         "main": [*line(T[f"new_studies_{inc['stage']}"], inc, "new_studies", "included", bold=True),
                  *line(T["since" if full else "since_title_abstract"], inc, "since_among_earlier_records",
                        "included", bold=True, zero=False)], "side": []},
        {"label": T["s_total"],
         "main": [*line(T[f"total_{inc['stage']}"], inc, "total", "included", bold=True),
                  *line(T["kept"], inc, "from_previous_version", "included", 1)], "side": []},
    ]
    old = version.get("threshold")
    notes = [n for n, on in (
        (T["note_added"], since["n"] > 0),
        (T["note_stage"], full and prev["stage"] != "full_text"),
        (T["note_threshold"].format(old=f"{old * 100:.0f}%" if old is not None else "-", new=thr),
         old is not None and abs(old - u["threshold"]) > 1e-9),
        (T["note_dates"], u["new_records_from"] == "dates")) if on]
    return {"lang": lang, "title": T["title"], "scenario": str(u.get("scenario_title") or u["scenario_id"]),
            "scenario_id": u["scenario_id"], "stages": stages, "notes": notes, "text": T}


def _lang(lang: str) -> str:
    return "fr" if str(lang or "").lower().startswith("fr") else "en"


@app.get("/user-scenarios/{scenario_id}/versions/{version_id}/prisma-update")
def get_prisma_update(scenario_id: str, version_id: int, lang: str = Query("en"),
                      _: None = Depends(require_api_key)) -> dict[str, Any]:
    """The review's update since a frozen version: its figures, and the diagram as the boxes
    and lines the exported file draws (`flow`), in `lang`."""
    u = prisma_update(scenario_id, version_id)
    flow = prisma_update_flow(u, _lang(lang))
    return {**u, "flow": {k: flow[k] for k in ("title", "stages", "notes")}}


@app.get("/user-scenarios/{scenario_id}/versions/{version_id}/prisma-update/export")
def export_prisma_update(scenario_id: str, version_id: int, format: str = Query("svg"),
                         lang: str = Query("en")) -> Response:
    """The same diagram as a file: `svg`, `png` or `docx`."""
    return prisma_file(lambda: prisma_update_flow(prisma_update(scenario_id, version_id), _lang(lang)),
                       format, f"prisma_update_{scenario_id}_{version_id}")
