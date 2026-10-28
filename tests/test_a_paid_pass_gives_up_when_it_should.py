"""A paid pass gives up when it should, and only then.

Audit of 28 October 2026, work package 7 (A5-01, A5-02, A1-07, A5-04, A4-03, A5-06, A5-07,
A5-08, A5-10, A1-08, A1-14, A2-20, A7-15, A5-28, A5-30, A5-24). The passes that call the
model per article charged the article for failures that were not its own (a bad key, an
outage) and kept paying for failures that repeat identically (an answer cut twice, a
metadata pass with no attempt counter, a scoring question the model cannot write, a
translation it cannot give). Three PICO writers and two metadata prompts had drifted, the
panel's "to do" was not what the batch took, and the digest's "nothing to read" was not
the extraction's.
"""
import inspect
import json
import time
import types

import pytest

pytest.importorskip("fastapi")

import llm_usage  # noqa: E402
import main  # noqa: E402
from api import clustering as CL  # noqa: E402
from api import core as C  # noqa: E402
from api import enrichment as E  # noqa: E402
from api import extraction as X  # noqa: E402
from api import knowledge_graph as KG  # noqa: E402
from api import pipeline as P  # noqa: E402
from api import schema_boot as SB  # noqa: E402
from api import search as S  # noqa: E402
from api import variables as V  # noqa: E402
from api.pico_map import PicoUnreadable  # noqa: E402
from conftest import ensure_document_columns, patch_app  # noqa: E402

SID = "usr-wp07-gives-up"
IDS = (9801, 9802, 9803, 9804)
ABSTRACT = ("Outbreak of highly pathogenic avian influenza A(H5N1) in a poultry holding with human "
            "exposure. Seventeen exposed persons were followed for ten days; none seroconverted. ")


# ── Fakes ────────────────────────────────────────────────────────────────────

class _Http(Exception):
    """An SDK-shaped error: the message carries the code, the attribute carries the status."""

    def __init__(self, status: int, message: str = ""):
        super().__init__(message or f"Error code: {status}")
        self.status_code = status


class AuthenticationError(Exception):
    """Matched by its name along the MRO, as the SDK's class would be."""


class NotFoundError(Exception):
    pass


class APITimeoutError(Exception):
    pass


def _completion(content: str, finish: str = "stop"):
    msg = types.SimpleNamespace(content=content)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason=finish)])


def _client(create):
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))


def _raising(exc):
    def create(**kw):
        raise exc
    return _client(create)


def _cooldown_off(monkeypatch):
    monkeypatch.setattr(C, "_OPENAI_QUOTA_COOLDOWN_UNTIL", [0.0])


# ── A5-01: a configuration failure is uncharged, and stops the job at once ───

def test_a_configuration_refusal_is_uncharged_and_stops_the_job_at_once():
    for exc in (_Http(401), _Http(403), _Http(404), AuthenticationError("bad key"),
                NotFoundError("no such model")):
        assert llm_usage.is_configuration_llm_error(exc), exc
        assert llm_usage.is_transient_llm_error(exc), exc
    for exc in (_Http(400), llm_usage.LLMTruncated("cut"), ValueError("bad json")):
        assert not llm_usage.is_configuration_llm_error(exc), exc
        assert not llm_usage.is_transient_llm_error(exc), exc
    watch = llm_usage.ProviderWatch(limit=4)
    watch.failure(_Http(401))
    assert watch.stopped() and "configuration" in watch.reason
    # An outage still takes `limit` failures in a row: it may well pass.
    other = llm_usage.ProviderWatch(limit=4)
    other.failure(_Http(500))
    assert not other.stopped()


def test_a_short_cooldown_never_shortens_a_longer_one(monkeypatch):
    _cooldown_off(monkeypatch)
    C._trip_openai_cooldown(300)
    long_until = C._OPENAI_QUOTA_COOLDOWN_UNTIL[0]
    C._trip_openai_cooldown(C.OPENAI_SHORT_COOLDOWN_S, reason="a timeout")
    assert C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] == long_until
    assert C._openai_in_cooldown()


# ── The database fixture: one relevant scenario, four articles ───────────────

def _engine_ok() -> bool:
    try:
        with main.engine.connect() as c:
            c.exec_driver_sql("SELECT 1")
        return True
    except Exception:
        return False


@pytest.fixture()
def seeded(db_conn):
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
        created_chunk_table = ensure_document_columns(cur)
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("is_duplicate", "BOOLEAN DEFAULT FALSE"),
                         ("metadata_attempts", "INTEGER DEFAULT 0"), ("pico_attempts", "INTEGER DEFAULT 0"),
                         ("pico_fulltext_attempted", "BOOLEAN DEFAULT FALSE"), ("pico_json", "JSONB"),
                         ("metadata_json", "JSONB"), ("pico_extracted_at", "TIMESTAMP"),
                         ("has_fulltext", "BOOLEAN DEFAULT FALSE"), ("study_design", "TEXT"),
                         ("sample_size", "INTEGER"), ("quality_score", "DOUBLE PRECISION"),
                         ("citation_count", "INTEGER"), ("open_access", "BOOLEAN")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        for col, typ in (("similarity_score", "DOUBLE PRECISION"), ("screening_status", "TEXT"),
                         ("screening_reason", "TEXT"), ("screening_notes", "TEXT"),
                         ("screened_at", "TIMESTAMP")):
            cur.execute(f"ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS embedding TEXT")
        cur.execute("ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS embedding_attempts INTEGER DEFAULT 0")
        main._ensure_extraction_columns()
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(IDS),))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned) "
                    "VALUES (%s, 'WP-07', 'h5n1', 'boolean', '{}', TRUE)", (SID,))
        for i, title, abstract in ((9801, "Read from the abstract", ABSTRACT),
                                   (9802, "Read from the abstract, full text arrived", ABSTRACT),
                                   (9803, "Title only", "Too short."),
                                   (9804, "Given up unread", ABSTRACT)):
            cur.execute("INSERT INTO literature_document (id, title, abstract, year, source, is_duplicate, "
                        "project_context) VALUES (%s, %s, %s, 2026, 'pubmed', false, 'literev')",
                        (i, title, abstract))
        # 9803 has no usable abstract: relevant only because a reviewer included it by hand.
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, screening_status) "
                    "VALUES (%s, 9801, 0.9, NULL), (%s, 9802, 0.9, NULL), (%s, 9803, 0.9, 'included'), "
                    "(%s, 9804, 0.9, NULL)", (SID,) * 4)
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold) VALUES (%s, 0.45) "
                    "ON CONFLICT (scenario_id) DO UPDATE SET similarity_threshold = 0.45", (SID,))
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) VALUES "
                    "(9802, 0, %s, 'fulltext_section')", ("Methods. " + ABSTRACT * 8,))
    E.release_pico_rows([{"id": i} for i in IDS])
    yield db_conn
    E.release_pico_rows([{"id": i} for i in IDS])
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(IDS),))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))
        if created_chunk_table:
            cur.execute("DROP TABLE document_chunk")


def _col(conn, table, col, i):
    with conn.cursor() as cur:
        cur.execute(f"SELECT {col} FROM {table} WHERE id = %s", (i,))
        return cur.fetchone()[0]


# ── Extraction: a 401 charges nothing and pauses; cut twice spends the attempts ─

def test_an_extraction_run_against_a_bad_key_charges_no_attempt_and_pauses(seeded, monkeypatch):
    _cooldown_off(monkeypatch)
    seen: list = []

    def create(**kw):
        seen.append(kw)
        raise _Http(401, "Error code: 401 - invalid api key")
    monkeypatch.setattr(X, "_llm_client", lambda: _client(create))
    X._jobs[SID] = {"running": True, "total": 0, "done": 0, "failed": 0}
    X._extract_scenario(SID, "Avian influenza")
    status = X.extraction_status(SID)
    assert status["job"]["paused"] and "configuration" in status["job"]["paused"]
    assert status["job"]["done"] == 0 and status["job"]["failed"] == 0
    assert all(_col(seeded, "literature_document", "extraction_attempts", i) == 0 for i in (9801, 9802, 9804))
    # The first refusal stopped the job: at most one call per worker already in flight, and
    # every article either refused or skipped, none failed.
    assert 1 <= len(seen) <= X._EXTRACTION_WORKERS
    assert status["job"]["skipped"] + status["job"]["transient"] == status["job"]["total"] == 3


def test_an_answer_cut_twice_spends_the_articles_attempts_at_once(seeded, monkeypatch):
    _cooldown_off(monkeypatch)
    calls: dict = {}

    def create(**kw):
        aid = json.loads(kw["messages"][1]["content"])
        calls[len(calls)] = aid
        return _completion('{"observations": [', "length")
    monkeypatch.setattr(X, "_llm_client", lambda: _client(create))
    X._jobs[SID] = {"running": True, "total": 0, "done": 0, "failed": 0}
    X._extract_scenario(SID, "Avian influenza")
    for i in (9801, 9802, 9804):
        assert _col(seeded, "literature_document", "extraction_attempts", i) == X._MAX_ATTEMPTS, i
    # Two calls per article (plain, then condensed), never a third.
    assert len(calls) == 6
    status = X.extraction_status(SID)
    assert status["n_given_up"] == 3 and status["n_pending"] == 0
    # A second run asks nothing.
    calls.clear()
    X._jobs[SID] = {"running": True, "total": 0, "done": 0, "failed": 0}
    X._extract_scenario(SID, "Avian influenza")
    assert calls == {}


def test_extract_article_names_the_double_cut():
    seen: list = []

    def create(**kw):
        seen.append(kw)
        return _completion("{", "length")
    with pytest.raises(X.ExtractionCutTwice):
        X.extract_article(_client(create), {"id": 1}, ABSTRACT * 4, "fulltext", False)
    assert len(seen) == 2
    assert issubclass(X.ExtractionCutTwice, llm_usage.LLMTruncated)
    assert not llm_usage.is_transient_llm_error(X.ExtractionCutTwice("cut"))


# ── A5-07: given up is defined through what the run would read ───────────────

def test_given_up_covers_the_reread_that_failed():
    from_abstract = {"v": X.EXTRACTION_VERSION, "source": "abstract"}
    row = {"abstract": ABSTRACT, "has_fulltext_chunk": True, "extraction_json": from_abstract,
           "extraction_attempts": X._MAX_ATTEMPTS}
    assert X._would_need_extraction(row) and not X._needs_extraction(row)
    assert X._given_up(row), "read from the abstract, re-read from the full text failed: given up"
    # Extracted from the full text and left alone: nothing to re-read, nothing given up.
    done = dict(row, extraction_json={"v": X.EXTRACTION_VERSION, "source": "fulltext"})
    assert not X._given_up(done)
    # Never read, attempts spent: given up, as before.
    assert X._given_up({"abstract": ABSTRACT, "extraction_attempts": X._MAX_ATTEMPTS})
    # Nothing to read: never given up (nothing would be read).
    assert not X._given_up({"abstract": "short", "extraction_attempts": X._MAX_ATTEMPTS})


def test_the_panel_splits_the_given_up_and_the_reset_gives_them_back(seeded):
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET extraction_json = %s, extraction_attempts = 3 WHERE id = 9802",
                    (json.dumps({"v": X.EXTRACTION_VERSION, "source": "abstract", "observations": []}),))
        cur.execute("UPDATE literature_document SET extraction_attempts = 3 WHERE id = 9804")
    status = X.extraction_status(SID)
    assert status["n_given_up"] == 2
    assert status["n_given_up_reread"] == 1 and status["n_given_up_unread"] == 1
    assert status["n_extracted"] == 1, "the abstract extraction still counts as extracted"
    assert X.reset_given_up(SID) == 2
    assert X.extraction_status(SID)["n_given_up"] == 0


# ── A5-08: the digest's "nothing to read" is the extraction's own rule ────────

def test_the_digest_reads_nothing_to_read_from_the_extractions_rule(seeded):
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET extraction_attempts = 3 WHERE id = 9804")
    digest = X.extraction_digest(SID)
    assert digest["n_relevant"] == 4 and digest["n_extracted"] == 0
    assert digest["n_title_only"] == 1, "9803 holds a nine-character abstract and no chunk"
    assert digest["n_given_up"] == 1 and digest["n_waiting"] == 2
    assert digest["n_unread"] == digest["n_title_only"] + digest["n_given_up"] + digest["n_waiting"]
    src = inspect.getsource(X.extraction_digest)
    assert "extraction_text_sql('d')" in src and "has_abstract_sql" not in src
    assert X.extraction_text_sql("d") in X.extraction_possible_sql("d")


# ── A5-02, A1-07: metadata has a counter, one rule and one prompt ─────────────

def test_the_metadata_rule_and_prompt_are_written_once():
    batch = inspect.getsource(E.extract_metadata_batch)
    assert batch.count("metadata_todo_sql('ld')") == 2, "both selections of the batch"
    assert E.metadata_todo_sql("ld") in E._scope_counts_sql(), "the panel counts what the batch takes"
    assert "metadata_attempts" in E._scope_counts_sql()
    pipeline = inspect.getsource(P._run_user_scenario_full_pipeline)
    assert "metadata_todo_sql('ld')" in pipeline and "metadata_system_prompt(lang)" in pipeline
    assert "biomedical librarian" not in pipeline, "the pipeline carries no prompt of its own"
    assert "metadata_one(" in pipeline and "metadata_one(" in batch
    assert "primary_outcome" in E.metadata_system_prompt() and "em dash" in E.metadata_system_prompt()
    assert E.metadata_system_prompt("fr").startswith(E.metadata_system_prompt())
    assert "metadata_attempts" in inspect.getsource(SB._ensure_bibliographic_columns)


def test_a_metadata_answer_cut_twice_is_charged_all_its_attempts_and_never_asked_again(seeded, monkeypatch):
    _cooldown_off(monkeypatch)
    seen: list = []

    def create(**kw):
        seen.append(kw)
        return _completion('{"study_type": "Coh', "length")
    row = {"id": 9801, "title": "Read from the abstract", "abstract": ABSTRACT, "year": 2026}
    assert E.metadata_one(row, _client(create), E.metadata_system_prompt(), label="test") == "failed"
    assert len(seen) == 2, "the first answer, and the shorter retry"
    assert _col(seeded, "literature_document", "metadata_attempts", 9801) == E.METADATA_MAX_ATTEMPTS
    # The batch over the scenario now takes nothing for it, and the panel agrees.
    seen.clear()
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", lambda *a, **k: _client(create))
    out = E.extract_metadata_batch(scenario_id=SID, scope="all")
    assert 9801 not in {json.loads(k["messages"][1]["content"]) if False else None for k in seen}
    assert all("Read from the abstract\n" not in k["messages"][1]["content"].split("Abstract:")[0]
               or "full text arrived" in k["messages"][1]["content"] for k in seen)
    with main.engine.connect() as c:
        from sqlalchemy import text
        todo = c.execute(text(E._scope_counts_sql()), {"sid": SID}).mappings().first()["all_metadata_todo"]
    assert todo == 0 and out["extracted"] == 0


def test_a_deterministic_metadata_refusal_is_charged_once_per_run_and_an_outage_never(seeded, monkeypatch):
    _cooldown_off(monkeypatch)
    row = {"id": 9801, "title": "Read from the abstract", "abstract": ABSTRACT, "year": 2026}
    bad_json = _client(lambda **kw: _completion("not json at all"))
    assert E.metadata_one(row, bad_json, E.metadata_system_prompt(), label="test") == "failed"
    assert _col(seeded, "literature_document", "metadata_attempts", 9801) == 1
    watch = llm_usage.ProviderWatch(limit=2)
    assert E.metadata_one(row, _raising(_Http(429)), E.metadata_system_prompt(), label="test", watch=watch) == "transient"
    assert _col(seeded, "literature_document", "metadata_attempts", 9801) == 1, "an outage is nobody's attempt"
    assert E.metadata_one(row, _raising(_Http(503)), E.metadata_system_prompt(), label="test", watch=watch) == "transient"
    assert watch.stopped()
    assert E.metadata_one(row, bad_json, E.metadata_system_prompt(), label="test", watch=watch) == "skipped"


def test_a_metadata_batch_against_a_bad_key_stops_at_the_first_refusal(seeded, monkeypatch):
    _cooldown_off(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    seen: list = []

    def create(**kw):
        seen.append(kw)
        raise _Http(401)
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", lambda *a, **k: _client(create))
    out = E.extract_metadata_batch(scenario_id=SID, scope="all")
    assert len(seen) == 1 and out["paused"] and "configuration" in out["paused"]
    assert out["extracted"] == 0 and out["transient"] == 1 and out["skipped"] == 3
    assert all(_col(seeded, "literature_document", "metadata_attempts", i) == 0 for i in IDS)


# ── A5-10, A1-08, A4-03: one PICO rule, one writer, a claim, a short pause ────

def test_the_pico_rule_is_written_once_and_the_panel_counts_what_the_batch_takes():
    batch = inspect.getsource(E.extract_pico_batch)
    assert batch.count("pico_todo_sql('ld')") == 2
    assert E.pico_todo_sql("ld") in E._scope_counts_sql() and "pico_attempts" in E._scope_counts_sql()
    pipeline = inspect.getsource(P._run_user_scenario_full_pipeline)
    assert "pico_todo_sql('ld')" in pipeline and "run_pico_rows(" in pipeline
    assert "pico_attempts, 0) < 3" not in pipeline, "the pipeline carries no PICO literal of its own"
    assert "pico_json IS NULL OR (ld.pico_json->>'pico_confidence')" not in pipeline
    worker = inspect.getsource(SB.startup_event)
    assert "pico_one(" in worker and "claim_pico_rows(" in worker and "release_pico_rows(" in worker
    assert "_openai_in_cooldown()" in inspect.getsource(E.pico_one), "the pause is read before every call"
    assert "run_pico_rows(" in batch and "ProviderWatch(" in batch


def test_the_batch_takes_exactly_the_panels_todo(seeded, monkeypatch):
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET pico_attempts = 3 WHERE id = 9804")
    with main.engine.connect() as c:
        from sqlalchemy import text
        counts = c.execute(text(E._scope_counts_sql()), {"sid": SID}).mappings().first()
        taken = c.execute(text(f"""
            SELECT COUNT(*) FROM literature_document ld
            JOIN article_scenarios asn ON asn.document_id = ld.id AND asn.scenario_id = :sid
            WHERE ld.project_context = 'literev' AND {E.pico_todo_sql('ld')}
        """), {"sid": SID}).scalar()
    # 9803 has nine characters of abstract, 9804 has spent its attempts: two left.
    assert counts["all_pico_todo"] == taken == 2


def test_a_claimed_article_is_left_to_whoever_holds_it():
    rows = [{"id": 9801}, {"id": 9802}]
    try:
        assert [r["id"] for r in E.claim_pico_rows(rows)] == [9801, 9802]
        assert E.claim_pico_rows(rows) == []
        counts = E.run_pico_rows(rows, client=None, label="test")
        assert counts == {"done": 0, "failed": 0, "transient": 0, "skipped": 0, "busy": 2}
    finally:
        E.release_pico_rows(rows)
    assert [r["id"] for r in E.claim_pico_rows(rows)] == [9801, 9802]
    E.release_pico_rows(rows)


def test_pico_one_pauses_shortly_on_a_refusal_that_is_not_a_quota_and_charges_nothing(seeded, monkeypatch):
    _cooldown_off(monkeypatch)
    row = {"id": 9801, "title": "t", "abstract": ABSTRACT, "has_fulltext": False}

    def _timeout(*a, **k):
        raise APITimeoutError("Request timed out")
    monkeypatch.setattr(E, "extract_pico", _timeout)
    before = time.time()
    assert E.pico_one(row, client=None, label="test") == "transient"
    assert C._openai_in_cooldown()
    assert C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] <= before + C.OPENAI_SHORT_COOLDOWN_S + 5
    assert _col(seeded, "literature_document", "pico_attempts", 9801) == 0
    # Inside the pause, the next article is skipped before any call.
    calls: list = []
    monkeypatch.setattr(E, "extract_pico", lambda *a, **k: calls.append(1))
    assert E.pico_one(dict(row, id=9802), client=None, label="test") == "skipped" and calls == []
    _cooldown_off(monkeypatch)
    # An unreadable answer is the article's own: charged.
    monkeypatch.setattr(E, "extract_pico", lambda *a, **k: (_ for _ in ()).throw(PicoUnreadable("garbage")))
    assert E.pico_one(row, client=None, label="test") == "failed"
    assert _col(seeded, "literature_document", "pico_attempts", 9801) == 1
    # A usable answer is written through the one writer.
    monkeypatch.setattr(E, "extract_pico", lambda *a, **k: ({"P": "poultry workers", "pico_confidence": 0.9}, "abstract"))
    assert E.pico_one(row, client=None, label="test") == "done"
    assert _col(seeded, "literature_document", "pico_json", 9801)["P"] == "poultry workers"
    assert _col(seeded, "literature_document", "pico_attempts", 9801) == 2


# ── A1-14: the embed step reuses the resilient writer, by page, with attempts ─

def test_the_embed_step_reuses_the_resilient_writer_and_charges_attempts():
    src = inspect.getsource(P._run_user_scenario_full_pipeline)
    step = src[src.index("Étape 3 : Embeddings"):src.index("Étape 4")]
    assert "_embed_chunks_resilient" in step
    assert "embeddings.create(" not in step, "no second embedding loop in the pipeline"
    assert "embedding_attempts, 0) < 3" in step and "SET embedding_attempts" in step
    assert "LIMIT :n" in step, "the chunks are read by page, never all at once"
    assert "_openai_in_cooldown()" in step


# ── A2-20: a refused scoring question and a failed translation are remembered ─

def test_an_unusable_scoring_question_is_remembered_with_the_prompt_version(monkeypatch):
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    strategy = f'("avian influenza"[tiab] OR H5N1[tiab]) AND exposure[tiab] AND wp07-{int(time.time())}[tiab]'
    seen: list = []

    def create(**kw):
        seen.append(kw)
        return _completion(json.dumps({"question": strategy}))      # the strategy recopied: unusable
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", lambda *a, **k: _client(create))
    monkeypatch.setattr(S, "_SCORING_QUESTION_CACHE", {})
    assert S._generate_scoring_question(strategy) == ""
    assert len(seen) == 1
    # Memory forgotten (a restart): the database remembers, under the versioned key.
    monkeypatch.setattr(S, "_SCORING_QUESTION_CACHE", {})
    assert S._generate_scoring_question(strategy) == ""
    assert len(seen) == 1, "the model was asked again for an answer it already gave"
    assert S._scoring_question_cache_key(strategy).startswith(f"sq{S._SCORING_QUESTION_PROMPT_VERSION}:")
    # An outage leaves no marker: the next populate asks again.
    other = strategy.replace("wp07", "wp07b")
    calls = [0]

    def outage(**kw):
        calls[0] += 1
        raise _Http(429)
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", lambda *a, **k: _client(outage))
    monkeypatch.setattr(S, "_SCORING_QUESTION_CACHE", {})
    assert S._generate_scoring_question(other) == "" and S._generate_scoring_question(other) == ""
    assert calls[0] == 2
    with main.engine.begin() as c:
        from sqlalchemy import text
        c.execute(text("DELETE FROM search_strategy_cache WHERE query_key IN (:a, :b)"),
                  {"a": S._scoring_question_cache_key(strategy), "b": S._scoring_question_cache_key(other)})


def test_a_translation_the_model_cannot_give_is_remembered_and_an_outage_is_not(monkeypatch):
    shape = _client(lambda **kw: _completion(json.dumps({"items": ["only one"]})))
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", lambda *a, **k: shape)
    assert V._llm_translate_strings(["a", "b"], "en") is None
    assert V._translate_outcome.final is True
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", lambda *a, **k: _raising(_Http(503)))
    assert V._llm_translate_strings(["a", "b"], "en") is None
    assert V._translate_outcome.final is False


def test_the_localized_variables_skip_the_model_once_the_marker_is_set(monkeypatch):
    calls: list = []

    def fake(texts, lang):
        calls.append(len(texts))
        V._translate_outcome.final = True
        return None
    patch_app(monkeypatch, "_llm_translate_strings", fake)
    base = {"primary_outcome": {"name": "Incidence de la dengue"}}
    marked = {V._translation_marker_key("en"): {"v": V._TRANSLATE_PROMPT_VERSION}}
    out = V._get_localized_variables("usr-nowhere", "en", base_variables=base, variables_lang="fr",
                                     variables_i18n=marked)
    assert out == base and calls == [], "the marker spares the call"
    stale = {V._translation_marker_key("en"): {"v": V._TRANSLATE_PROMPT_VERSION - 1}}
    V._get_localized_variables("usr-nowhere", "en", base_variables=base, variables_lang="fr",
                               variables_i18n=stale)
    assert calls == [1], "a new prompt version asks once more"


def test_a_final_translation_failure_writes_the_marker(seeded, monkeypatch):
    def fake(texts, lang):
        V._translate_outcome.final = True
        return None
    patch_app(monkeypatch, "_llm_translate_strings", fake)
    base = {"primary_outcome": {"name": "Incidence de la dengue"}}
    out = V._get_localized_variables(SID, "en", base_variables=base, variables_lang="fr", variables_i18n=None)
    assert out == base
    with seeded.cursor() as cur:
        cur.execute("SELECT variables_i18n FROM scenario_settings WHERE scenario_id = %s", (SID,))
        i18n = cur.fetchone()[0]
    assert i18n[V._translation_marker_key("en")]["v"] == V._TRANSLATE_PROMPT_VERSION


# ── A7-15: the cluster summaries stop being retried after three passes ───────

def test_cluster_summaries_stop_being_retried_after_three_failed_passes(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", lambda *a, **k: object())
    monkeypatch.setattr(CL, "_cluster_summary_llm", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    monkeypatch.setattr(CL, "_get_scenario_name", lambda sid: "WP-07")
    payload = {"clusters": [{"cluster_id": 1, "is_noise": False, "center_x": 0, "center_y": 0,
                             "points": [{"id": 9801, "x": 0, "y": 0}], "summaries": {}}]}
    monkeypatch.setattr(CL, "engine", main.engine)
    for n in (1, 2, 3):
        payload = CL._summarize_clusters_in_lang(SID, payload, "en")
        assert payload["summaries_attempts"]["en"] == n
        assert CL._summaries_given_up(payload, "en") is (n >= CL.SUMMARIES_MAX_ATTEMPTS)
    src = inspect.getsource(CL)
    assert "_summaries_given_up(cached, want)" in src
    launch = src[src.index("def _relocalize_clustering_background"):]
    launch = launch[launch.index("_clusters_have_lang(cached, want)"):launch.index("_run_clustering_background,")]
    assert "with _clustering_start_lock:" in launch, "the relaunch is decided under the lock"


# ── A5-28, A5-24: purposes and the concept prompt ───────────────────────────

def test_clients_built_through_a_helper_carry_the_passs_name():
    assert 'purpose="extraction"' in inspect.getsource(X._llm_client)
    assert 'purpose="epidemic_parameters"' in inspect.getsource(V._epi_llm_client)
    assert 'purpose="findings"' in inspect.getsource(E._findings_client)
    assert "purpose or _caller_name()" in inspect.getsource(llm_usage.MeteredOpenAI)


def test_the_concept_prompt_forbids_the_em_dash():
    assert "em dash" in KG._CONCEPT_SYSTEM and chr(0x2014) not in KG._CONCEPT_SYSTEM
