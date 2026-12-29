"""The PRISMA 2020 diagram of an updated review (lot 8c): a frozen version against now.

- Record by record, the update counts as the PRISMA card counts, in the three states of a
  review: screening under way, threshold declared the screening, full text under way.
- new = removed by a rule + retained + excluded + not yet screened.
- total = previous - no longer included + new studies + included since, and it is the card's.
- A version frozen before its lists were kept is compared by dates, or refused with why.
"""
from __future__ import annotations

import json
import uuid
from collections import Counter

import pytest
from sqlalchemy import text

pytest.importorskip("fastapi")

import main
from api import prisma_update as U
from api import review_versions as V
from api.bulk_screening import LEARNED_STOP
from api.review import get_user_scenario_prisma, prisma_layout, prisma_svg

ABS = "An abstract long enough to be read by whoever screens it. " * 3


class Review:
    def __init__(self, conn, sid):
        self.c, self.sid = conn, sid

    def add(self, status=None, score=0.9, abstract=ABS, reason=None, batch=None) -> int:
        i = self.c.execute(text("INSERT INTO literature_document (source, title, abstract, project_context) "
                                "VALUES ('pubmed', :t, :a, 'literev') RETURNING id"),
                           {"t": f"Update paper {uuid.uuid4().hex} {self.sid}", "a": abstract}).scalar()
        self.c.execute(text("INSERT INTO article_scenarios (document_id, scenario_id, similarity_score, "
                            "screening_status, screening_reason, screening_batch_id, assigned_at) "
                            "VALUES (:i, :s, :sc, :st, :r, :b, clock_timestamp())"),
                       {"i": i, "s": self.sid, "sc": score, "st": status, "r": reason, "b": batch})
        self.c.commit()
        return i

    def decide(self, i, status, reason=None):
        self.c.execute(text("UPDATE article_scenarios SET screening_status = :st, screening_reason = :r "
                            "WHERE scenario_id = :s AND document_id = :i"), {"st": status, "r": reason, "s": self.sid, "i": i})
        self.c.commit()

    def fulltext(self, i, status, reason=None):
        """One reviewer's full-text decision, written on the link as the stage writes it."""
        self.c.execute(text("INSERT INTO fulltext_screening (scenario_id, document_id, reviewer_1_status, "
                            "reviewer_1_reason, final_status, final_reason) VALUES (:s, :i, :st, :r, :st, :r)"),
                       {"s": self.sid, "i": i, "st": status, "r": reason})
        self.decide(i, status, reason)

    def batch(self, criteria):
        b = self.c.execute(text("INSERT INTO screening_bulk_action (scenario_id, criteria, reason) "
                                "VALUES (:s, CAST(:c AS jsonb), 'The rule') RETURNING id"),
                           {"s": self.sid, "c": json.dumps({"criteria": criteria})}).scalar()
        self.c.commit()
        return b

    def by_threshold(self):
        self.c.execute(text("INSERT INTO scenario_settings (scenario_id, similarity_threshold, "
                            "similarity_threshold_set_at, screening_by_threshold_at) VALUES (:s, 0.45, NOW(), NOW())"),
                       {"s": self.sid})
        self.c.commit()

    def remove(self, i):
        self.c.execute(text("DELETE FROM article_scenarios WHERE scenario_id = :s AND document_id = :i"),
                       {"s": self.sid, "i": i})
        self.c.commit()


@pytest.fixture()
def rv(engine):
    sid = f"usr-up{uuid.uuid4().hex[:10]}"
    with main.engine.connect() as c:
        c.execute(text("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                       "VALUES (:s, 'Updated', 'q', 'boolean', '{}')"), {"s": sid})
        c.commit()
        yield Review(c, sid)
        c.rollback()
        for t in ("fulltext_screening", "article_scenarios", "screening_bulk_action", "scenario_settings", "review_version"):
            c.execute(text(f"DELETE FROM {t} WHERE scenario_id = :s"), {"s": sid})
        c.execute(text("DELETE FROM user_scenarios WHERE id = :s"), {"s": sid})
        c.execute(text("DELETE FROM literature_document WHERE title LIKE :t"), {"t": f"Update paper % {sid}"})
        c.commit()


def _mixed(rv):
    """A record in every place the title and abstract stage knows."""
    auto, plain, stop = rv.batch(["language_other"]), rv.batch(["no_abstract"]), rv.batch([LEARNED_STOP])
    ids = {"inc": rv.add("included"), "inc_low": rv.add("included", 0.1), "exc": rv.add("excluded", reason="wrong population"),
           "exc_none": rv.add("excluded"), "auto": rv.add("excluded", batch=auto), "plain": rv.add("excluded", batch=plain, abstract=None),
           "stop": rv.add("excluded", batch=stop), "queue": rv.add(), "below": rv.add(score=0.1),
           "unscored": rv.add(score=None), "no_abs": rv.add(abstract=None)}
    return ids


def _agrees_with_the_card(rv):
    card = get_user_scenario_prisma(rv.sid, threshold=None)
    ta = card["title_abstract"]
    p = U._params(rv.sid, main._get_scenario_threshold(rv.sid), card)
    with main.engine.connect() as c:
        rows = c.execute(text(f"SELECT ta, study FROM ({U._OUTCOMES}) x"), p).all()
    n = Counter(r[0] for r in rows)
    for k in (*U._EXCLUDED, *U._NOT_YET, "retained"):
        assert n[k] == ta[k], (k, n[k], ta[k])
    assert n["rule"] == ta["removed_by_rule"]
    assert len(rows) == ta["records_entering"]
    assert sum(1 for r in rows if r[1]) == card["included"]["total_included"]
    return card


def _closes(rv, version_id):
    u = U.prisma_update(rv.sid, version_id)
    new, inc, prev = u["new_records"], u["included"], u["previous"]
    assert new["added"] == (new["removed_by_automation_rules"] + new["removed_by_other_rules"] + new["screened"])
    assert new["screened"] == new["retained"] + new["excluded"] + new["not_yet_screened"]
    assert prev["no_longer_included"] == sum(prev["by_reason"].values())
    assert inc["total"] == (prev["studies"] - prev["no_longer_included"] + inc["new_studies"]
                            + inc["since_among_earlier_records"])
    assert inc["total"] == get_user_scenario_prisma(rv.sid, threshold=None)["included"]["total_included"]
    return u


def _freeze(rv):
    return V.freeze_review_version(rv.sid, V.FreezeIn(label="v1"), None)["id"]


def test_each_record_is_where_the_card_puts_it_in_the_three_states(rv):
    ids = _mixed(rv)
    _agrees_with_the_card(rv)                                   # the queue is not finished
    rv.decide(ids["queue"], "included")
    card = _agrees_with_the_card(rv)                            # it is: the tool excludes the rest
    assert card["title_abstract"]["excluded_by_automation_tool"] == 1
    rv.fulltext(ids["queue"], "excluded", "no_full_text")
    rv.fulltext(ids["inc"], "included")
    assert _agrees_with_the_card(rv)["eligibility"]["fulltext_stage"] is True


def test_the_threshold_as_the_screening_counts_as_the_card_does(rv):
    _mixed(rv)
    rv.by_threshold()
    card = _agrees_with_the_card(rv)
    assert card["title_abstract"]["kept_by_threshold"] == 1


def test_nothing_changed_is_an_update_of_nothing(rv):
    _mixed(rv)
    u = _closes(rv, _freeze(rv))
    assert u["new_records"]["added"] == 0 and u["included"]["new_studies"] == 0
    assert u["previous"]["studies"] == u["included"]["total"] == 2


def test_an_update_counts_what_is_new_what_left_and_what_was_decided_since(rv):
    ids = _mixed(rv)
    version = _freeze(rv)
    rv.decide(ids["inc_low"], "excluded", "wrong outcome")      # left on title and abstract
    rv.decide(ids["queue"], "included")                         # held by the version, decided since
    rv.add("included"), rv.add("excluded", reason="wrong design"), rv.add()
    rv.add("excluded", batch=rv.batch(["language_other"]))
    u = _closes(rv, version)
    assert u["previous"] == {"studies": 2, "no_longer_included": 1, "stage": "title_abstract",
                             "by_reason": {"excluded_title_abstract": 1}}
    new = u["new_records"]
    assert (new["added"], new["removed_by_automation_rules"], new["screened"], new["retained"],
            new["excluded_by_reviewer"], new["awaiting_in_queue"]) == (4, 1, 3, 1, 1, 1)
    assert new["excluded_by_reason"] == [{"reason": "wrong design", "automation": False, "articles": 1}]
    assert u["included"] == {"new_studies": 1, "since_among_earlier_records": 1, "from_previous_version": 1,
                             "total": 3, "stage": "title_abstract"}
    rv.remove(ids["inc"])
    assert _closes(rv, version)["previous"]["by_reason"]["left_corpus"] == 1


def test_the_full_text_begun_since_says_where_the_earlier_records_went(rv):
    a, b, c = rv.add("included"), rv.add("included"), rv.add("included")
    version = _freeze(rv)
    d, e = rv.add("included"), rv.add("included")
    rv.fulltext(a, "included")
    rv.fulltext(b, "excluded", "wrong_design")
    rv.fulltext(d, "included")
    rv.fulltext(e, "excluded", "no_full_text")
    u = _closes(rv, version)
    assert u["previous"]["by_reason"] == {"excluded_fulltext": 1, "awaiting_fulltext": 1}
    new = u["new_records"]
    assert (new["retained"], new["reports_not_retrieved"], new["fulltext_assessed"], new["fulltext_excluded"],
            new["fulltext_awaiting"]) == (2, 1, 1, 0, 0)
    assert u["included"]["total"] == 2 and u["included"]["stage"] == "full_text"
    assert U._TEXT["en"]["note_stage"] in U.prisma_update_flow(u)["notes"]
    assert c


def test_a_version_from_before_the_lists_is_compared_by_dates_or_refused(rv):
    ids = _mixed(rv)
    version = _freeze(rv)
    rv.c.execute(text("UPDATE review_version SET corpus_ids = NULL, study_ids = NULL WHERE id = :v"), {"v": version})
    rv.c.commit()
    rv.add("included")
    u = _closes(rv, version)
    assert u["new_records_from"] == "dates" and u["new_records"]["added"] == 1 and u["previous"]["studies"] == 2
    rv.c.execute(text("UPDATE review_version SET included_ids = '[1]' WHERE id = :v"), {"v": version})
    rv.c.commit()
    with pytest.raises(main.HTTPException) as e:
        U.prisma_update(rv.sid, version)
    assert e.value.status_code == 409 and ids


def test_the_searches_since_leave_out_the_earlier_ones_and_what_was_replayed():
    from datetime import datetime, timezone
    rounds = [{"computed_at": "2026-12-01T00:00:00+00:00", "records_identified_databases": 500},
              {"computed_at": "2026-12-20T00:00:00+00:00", "records_identified_databases": 300,
               "records_identified_library": 40, "replayed_not_counted": {"pubmed": 100, "db_cache": 10}},
              {"computed_at": None}]
    assert U._searches_since({"rounds": rounds}, datetime(2026, 12, 10, tzinfo=timezone.utc)) == {
        "n": 1, "databases": 200, "library": 30}


@pytest.mark.parametrize("lang", ["en", "fr"])
def test_every_number_of_the_diagram_names_its_field(rv, lang):
    ids = _mixed(rv)
    version = _freeze(rv)
    for i in range(14):
        rv.add("excluded", reason=f"reason {i:02d}")
    rv.fulltext(ids["inc"], "included")
    u = {**_closes(rv, version), "searches_since": {"n": 2, "databases": 90, "library": 7}}
    flow = U.prisma_update_flow(u, lang)
    shown = [ln for s in flow["stages"] for ln in s["main"] + s["side"]]
    for ln in shown:
        if ln["field"]:
            at = u
            for part in ln["field"].replace("[", ".").replace("]", "").split("."):
                at = at[int(part)] if isinstance(at, list) else at[part]
            assert at == ln["n"], ln
    assert sum(ln["n"] for ln in shown if ln["text"].startswith("reason ") or "(2)" in ln["text"]) == 14
    assert not any("{" in ln["text"] for ln in shown)
    assert flow["title"] in prisma_svg(flow) and prisma_layout(flow)["height"] > 300


def test_the_routes_answer_the_flow_and_the_files(rv):
    from conftest import app_client
    _mixed(rv)
    base = f"/user-scenarios/{rv.sid}/versions/{_freeze(rv)}/prisma-update"
    key = {"X-API-Key": "test-write-key"}
    r = app_client().get(base, params={"lang": "fr"}, headers=key)
    assert r.status_code == 200 and r.json()["flow"]["title"] == U._TEXT["fr"]["title"]
    svg = app_client().get(base + "/export", headers=key)
    assert svg.status_code == 200 and svg.text.startswith("<svg") and "prisma_update_" in svg.headers["content-disposition"]
    assert app_client().get(base + "/export", params={"format": "docx"}, headers=key).content[:2] == b"PK"
    assert app_client().get(base + "/export", params={"format": "gif"}, headers=key).status_code == 422
    assert app_client().get(f"/user-scenarios/{rv.sid}/versions/0/prisma-update", headers=key).status_code == 404
