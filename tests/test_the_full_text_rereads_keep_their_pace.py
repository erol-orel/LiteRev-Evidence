"""The full texts keep coming; the reading cards they would re-read take their own pace.

On 10 and 11 December 2026 the full-text backfill stored thousands of texts, and the
background worker re-read 2,545 reading cards in a day from them, fifty per cycle, at the
pace the texts arrived. The texts are still fetched at their own pace; a card already good
that a newer full text would improve is now re-read at most PICO_FULLTEXT_REREADS_PER_HOUR
times an hour, spread evenly. A new card and a weak one are never held: they are the ones a
review is waiting for.
"""
import inspect

import pytest

pytest.importorskip("fastapi")

import api.enrichment as E
import api.schema_boot as SB


@pytest.fixture()
def bucket(monkeypatch):
    """A fresh bucket and a cap the test sets: `rate[0]` re-reads per hour."""
    rate = [120]
    monkeypatch.setattr(SB, "pico_rereads_per_hour", lambda: rate[0])
    monkeypatch.setattr(SB, "_reread_bucket", {"tokens": 0.0, "at": None})
    return rate


# ── The statement (pure) ─────────────────────────────────────────────────────

def test_the_batch_is_split_in_two_halves_and_the_whole_is_unchanged():
    whole = SB.background_pico_sql()
    assert whole == SB.background_pico_sql("all")
    weak = E.weak_pico_sql("literature_document")
    assert "AND (pico_json IS NULL OR" not in whole and "pico_json IS NOT NULL AND NOT" not in whole, \
        "the batch every other reader counts on is the same text"
    cards, rereads = SB.background_pico_sql("cards"), SB.background_pico_sql("rereads")
    todo = E.pico_todo_sql("literature_document")
    for half in (cards, rereads):
        assert todo in half and "ORDER BY (pico_json IS NULL) DESC, id" in half and "LIMIT :lim" in half
    assert f"AND (pico_json IS NULL OR {weak})" in cards
    assert f"AND pico_json IS NOT NULL AND NOT {weak}" in rereads
    with pytest.raises(KeyError):
        SB.background_pico_sql("some")


# ── The pace (pure) ──────────────────────────────────────────────────────────

def test_a_minute_of_rereads_at_most_then_the_hourly_pace(bucket):
    assert SB.pico_reread_room(now=0.0) == 2, "120 an hour: two a minute to start with"
    SB.spend_reread_room(2)
    assert SB.pico_reread_room(now=0.0) == 0
    assert SB.pico_reread_room(now=30.0) == 1, "half a minute later, one more"
    assert SB.pico_reread_room(now=3600.0) == 2, "a quiet hour does not pile up into a burst"


def test_over_an_hour_the_cap_holds(bucket):
    taken, t = 0, 0.0
    while t < 3600.0:
        room = SB.pico_reread_room(now=t)
        SB.spend_reread_room(room)
        taken += room
        t += 30.0
    assert 118 <= taken <= 122, taken


def test_zero_holds_every_reread_and_a_new_cap_applies_at_the_next_cycle(bucket):
    bucket[0] = 0
    assert SB.pico_reread_room(now=0.0) == 0
    assert SB.pico_reread_room(now=7200.0) == 0, "nothing builds up while held"
    bucket[0] = 3000
    assert SB.pico_reread_room(now=7230.0) == 25, "3,000 an hour: 25 in half a minute"
    assert SB.pico_reread_room(now=9000.0) == 50, "a minute's worth at most"


def test_spending_more_than_the_room_never_goes_below_zero(bucket):
    SB.pico_reread_room(now=0.0)
    SB.spend_reread_room(10)
    assert SB._reread_bucket["tokens"] == 0.0


def test_the_cap_is_read_from_the_panel_at_each_cycle():
    assert 'value("PICO_FULLTEXT_REREADS_PER_HOUR")' in inspect.getsource(SB.pico_rereads_per_hour)
    cycle = inspect.getsource(SB._enrichment_cycle)
    assert "pico_reread_room()" in cycle and "spend_reread_room(" in cycle
    # The cards come first, uncapped; the re-reads fill what is left, within their room.
    assert cycle.index('background_pico_sql("cards")') < cycle.index('background_pico_sql("rereads")')
    assert "min(_PICO_BATCH - len(_pico_rows), _room)" in cycle


# ── The cycle, with a database ───────────────────────────────────────────────

S1 = "bg-reread-pace"


@pytest.fixture()
def seeded(db_conn, engine, monkeypatch):
    import main
    main._ensure_fulltext_chunk_flag(full=True)
    long = "an abstract long enough for the worker to bother reading it at all"
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (S1,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold, similarity_threshold_set_at) "
                    "VALUES (%s, 0.50, now())", (S1,))
        # 1, 2: no card yet. 3: a weak card. 4 to 9: good cards read from the abstract,
        # whose full text has arrived since.
        cur.execute(
            "INSERT INTO literature_document (id, title, abstract, is_duplicate, has_fulltext, pico_json,"
            " pico_attempts, pico_fulltext_attempted, source, project_context) VALUES "
            "(1, 'new', %(a)s, false, false, NULL, 0, NULL, 'pubmed', 'literev'),"
            "(2, 'new too', %(a)s, false, false, NULL, 0, NULL, 'pubmed', 'literev'),"
            "(3, 'weak', %(a)s, false, false, '{\"pico_source\": \"abstract\", \"pico_confidence\": 0.2}',"
            " 1, NULL, 'pubmed', 'literev')" + "".join(
                f",({i}, 'full text arrived', %(a)s, false, true,"
                " '{\"pico_source\": \"abstract\", \"pico_confidence\": 0.9}', 1, NULL, 'pubmed', 'literev')"
                for i in range(4, 10)),
            {"a": long})
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                    "SELECT g, 0, %s, 'fulltext_section' FROM generate_series(4, 9) g", ("Methods. " + long * 4,))
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, screening_status) "
                    "SELECT %s, g, 0.90, NULL FROM generate_series(1, 9) g", (S1,))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (S1,))


#: Every step of the cycle before its PICO step, a no-op here: (module, name).
_OTHER_STEPS = (
    ("api.schema_boot", "_backfill_abstracts_once"), ("api.schema_boot", "relaunch_budget_paused_pipelines"),
    ("api.schema_boot", "relaunch_unranked_pipelines"), ("api.schema_boot", "resume_cut_pipelines"),
    ("api.concept_table", "concept_index_step"), ("api.scheduled_jobs", "run_due_jobs"),
    ("api.sources", "watch_core"), ("api.sources", "watch_providers"),
    ("api.pipeline", "follow_up_fulltext_errors"), ("api.pipeline", "backfill_never_looked_fulltexts"),
    ("api.extraction", "resume_requested_extractions"),
    ("api.extraction_templates", "resume_requested_template_runs"),
    ("api.knowledge_graph", "resume_requested_concept_passes"),
    ("api.study_card", "resume_requested_card_passes"),
)


def _run_cycle(monkeypatch, rate):
    """One worker cycle, its PICO step alone: every other step a no-op, the writer a stub."""
    import importlib
    import llm_usage
    read = []
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-a-key")
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", lambda *a, **k: object())
    for module, name in _OTHER_STEPS:
        monkeypatch.setattr(importlib.import_module(module), name, lambda *a, **k: {})
    monkeypatch.setattr(SB, "background_embedding_sql", lambda: "SELECT 1 WHERE FALSE")
    monkeypatch.setattr(SB, "_extract_pico_one", lambda row, client: read.append(int(row["id"])) or row["id"])
    monkeypatch.setattr(SB, "pico_rereads_per_hour", lambda: rate)
    monkeypatch.setattr(SB, "_openai_pause_reason", lambda role=None: None)
    did = SB._enrichment_cycle()
    return did, sorted(read)


def test_the_cycle_writes_every_card_and_rereads_within_its_room(seeded, monkeypatch):
    monkeypatch.setattr(SB, "_reread_bucket", {"tokens": 0.0, "at": None})
    did, read = _run_cycle(monkeypatch, 120)
    assert read[:3] == [1, 2, 3], "the new and the weak cards are never held"
    assert len(read) == 5 and set(read[3:]) <= set(range(4, 10)), "two re-reads: a minute at 120 an hour"
    assert did["pico_rereads"] == 2 and did["pico_rereads_room"] == 2 and did["pico"] == "ran"


def test_a_cap_of_zero_holds_the_rereads_and_says_so(seeded, monkeypatch):
    monkeypatch.setattr(SB, "_reread_bucket", {"tokens": 0.0, "at": None})
    did, read = _run_cycle(monkeypatch, 0)
    assert read == [1, 2, 3] and did["pico_rereads"] == 0 and did["pico"] == "ran"
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET pico_json = '{\"pico_confidence\": 0.9}' WHERE id IN (1, 2, 3)")
    did, read = _run_cycle(monkeypatch, 0)
    assert read == [] and did["pico"] == "held", "re-reads wait: the monitor must not say the work is done"
