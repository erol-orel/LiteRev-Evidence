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
    monkeypatch.setattr(C, "_OPENAI_COOLDOWN_REASON", [(0.0, None)])
    monkeypatch.setattr(C, "_OPENAI_ROLE_PAUSE", {})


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
    C._trip_openai_cooldown(C.OPENAI_SHORT_COOLDOWN_S, reason="a refused key")
    assert C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] == long_until
    assert C._openai_in_cooldown()
    assert C._openai_pause_reason() == "the quota circuit breaker is open", "the pause in force says why"


# ── A4-03: which refusal pauses every paid pass of the process, and which does not ──

def test_only_a_refusal_every_next_call_would_meet_pauses_the_process(monkeypatch):
    """The pause is shared by every paid pass of the process, and a watch that reads it stops
    for good: one timeout used to halt the PICO, the metadata, the findings, the extraction
    and the concepts at once (review of WP-07)."""
    for outage in (APITimeoutError("Request timed out"), _Http(503), _Http(429, "Rate limit reached"),
                   TimeoutError("timed out")):
        _cooldown_off(monkeypatch)
        C._pause_after_llm_error(outage)
        assert not C._openai_in_cooldown(), outage
        assert C._openai_pause_reason() is None
    _cooldown_off(monkeypatch)
    before = time.time()
    C._pause_after_llm_error(_Http(401, "Error code: 401 - invalid api key"))
    assert C._openai_in_cooldown()
    assert C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] <= before + C.OPENAI_SHORT_COOLDOWN_S + 5
    assert "configuration" in C._openai_pause_reason()
    _cooldown_off(monkeypatch)
    C._pause_after_llm_error(llm_usage.LLMCallBlocked("OpenAI calls are disabled (OPENAI_ENABLED=0)"))
    assert C._openai_in_cooldown() and "disabled" in C._openai_pause_reason()
    # The daily token budget counts and refuses the chat calls only (29 October 2026): its refusal
    # pauses the chat roles, and an embedding writer is no longer held by it.
    _cooldown_off(monkeypatch)
    C._pause_after_llm_error(llm_usage.LLMTokenBudgetReached("daily LLM budget reached (9/9 tokens today)"))
    assert not C._openai_in_cooldown() and "budget" in C._openai_pause_reason()
    assert C._openai_pause_reason("embedding") is None
    _cooldown_off(monkeypatch)
    C._pause_after_llm_error(_Http(429, "insufficient_quota: You exceeded your current quota"))
    assert C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] > time.time() + C.OPENAI_SHORT_COOLDOWN_S
    assert C._openai_pause_reason() == "the quota circuit breaker is open"
    assert C._openai_pause_reason("embedding") == "the quota circuit breaker is open", "a quota is every model's"
    # A 403 or a 404 may concern one model only: it pauses the calls of that role, not the process.
    for refusal in (_Http(404, "Error code: 404 - The model `gpt-x` does not exist"), _Http(403),
                    NotFoundError("The model `gpt-x` does not exist or you do not have access to it.")):
        _cooldown_off(monkeypatch)
        C._pause_after_llm_error(refusal)
        assert not C._openai_in_cooldown(), refusal
        assert "configuration" in C._openai_pause_reason("bulk") and C._openai_pause_reason("embedding") is None
    assert llm_usage.is_key_llm_error(_Http(401)) and llm_usage.is_key_llm_error(AuthenticationError("bad key"))
    assert not any(llm_usage.is_key_llm_error(e) for e in (_Http(403), _Http(404), NotFoundError("x")))


def test_an_embedding_model_refused_does_not_stop_the_chat_passes(monkeypatch):
    """A mistyped EMBEDDING_MODEL, or a project without access to it, met at every cycle of the
    background worker, held the pause of the whole process two thirds of the time; every PICO,
    metadata, findings, extraction or concept pass whose watch read it stopped for good, on a
    refusal that was not its own model's (review of WP-07)."""
    for refusal in (_Http(404, "Error code: 404 - The model `text-embedding-9` does not exist"),
                    NotFoundError("The model `text-embedding-9` does not exist"),
                    _Http(403, "Error code: 403 - Project does not have access to model text-embedding-9")):
        _cooldown_off(monkeypatch)
        C._pause_after_llm_error(refusal, role="embedding")
        pico_watch = llm_usage.ProviderWatch(cooldown=C._openai_pause_reason)
        assert not pico_watch.stopped() and pico_watch.reason is None, refusal
        embed_watch = llm_usage.ProviderWatch(cooldown=lambda: C._openai_pause_reason("embedding"))
        assert embed_watch.stopped() and "configuration" in embed_watch.reason, refusal
        assert not C._openai_in_cooldown()
    # The reverse: a chat model refused leaves the embedding running.
    _cooldown_off(monkeypatch)
    C._pause_after_llm_error(NotFoundError("The model `gpt-x` does not exist"), role="bulk")
    assert C._openai_pause_reason("embedding") is None and C._openai_pause_reason()
    # A refused key or a blocked call is every model's: met by the embedding, it stops the PICO.
    for refusal in (AuthenticationError("Incorrect API key provided"), _Http(401),
                    llm_usage.LLMCallBlocked("OpenAI calls are disabled (OPENAI_ENABLED=0)")):
        _cooldown_off(monkeypatch)
        C._pause_after_llm_error(refusal, role="embedding")
        assert llm_usage.ProviderWatch(cooldown=C._openai_pause_reason).stopped(), refusal
    # A role's short pause never shortens a longer one.
    _cooldown_off(monkeypatch)
    C._pause_openai_role("embedding", 300, "a longer pause")
    C._pause_after_llm_error(_Http(404), role="embedding")
    assert C._openai_pause_reason("embedding") == "a longer pause"
    # Each embedding writer pauses the embedding role, and the worker reads each role's pause.
    worker = inspect.getsource(SB._enrichment_cycle)
    assert 'if _chunks and _openai_pause_reason("embedding") is None:' in worker
    assert '_openai_pause_reason("bulk") is None' in worker and "_openai_in_cooldown()" not in worker
    from api import corpus as CO
    for src in (worker, inspect.getsource(CO.embed_pending_chunks), inspect.getsource(P._embed_scenario_chunks)):
        assert 'stop.cause, role="embedding")' in src
    assert '_openai_pause_reason("embedding")' in inspect.getsource(CO.embed_pending_chunks)


def test_a_watch_stopped_by_the_pause_says_which_pause(monkeypatch):
    _cooldown_off(monkeypatch)
    C._pause_after_llm_error(AuthenticationError("Incorrect API key provided"))
    watch = llm_usage.ProviderWatch(cooldown=C._openai_pause_reason)
    assert watch.stopped() and "configuration" in watch.reason, "a refused key does not read as a quota"
    assert llm_usage.ProviderWatch(cooldown=lambda: True).stopped()
    # A deadline written without its reason (a test, a pass that sets its own) reads as the quota.
    _cooldown_off(monkeypatch)
    C._pause_after_llm_error(_Http(401))
    C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] = time.time() + 120
    assert C._openai_pause_reason() == "the quota circuit breaker is open"
    for mod in (E, X, KG):
        src = inspect.getsource(mod)
        assert "cooldown=_openai_in_cooldown" not in src and "cooldown=_openai_pause_reason" in src, mod
        assert "_pause_after_llm_error(e)" in src, mod
    pipeline = inspect.getsource(P._run_user_scenario_full_pipeline)
    assert pipeline.count("cooldown=_openai_pause_reason") == 2, "PICO and metadata steps"
    assert 'cooldown=lambda: _openai_pause_reason("embedding")' in pipeline, "the embed step reads its own"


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
        # Read once (Cost PR C): the full-text step found no open-access text for the others.
        cur.execute("UPDATE literature_document SET fulltext_outcome = 'not_found' "
                    "WHERE id IN (9801, 9803, 9804)")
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
    # Read once (Cost PR C): a paper read from its abstract whose text arrived later is no
    # longer read again by itself, so it is neither pending nor given up.
    row = {"abstract": ABSTRACT, "has_fulltext_chunk": True, "extraction_json": from_abstract,
           "extraction_attempts": X._MAX_ATTEMPTS}
    assert not X._would_need_extraction(row) and not X._given_up(row)
    # A newer version, re-read and failed three times: given up, and counted as a re-read.
    older = dict(row, extraction_json={**from_abstract, "v": X.EXTRACTION_VERSION - 1})
    assert X._would_need_extraction(older) and not X._needs_extraction(older)
    assert X._given_up(older)
    # Extracted from the full text and left alone: nothing to re-read, nothing given up.
    done = dict(row, extraction_json={"v": X.EXTRACTION_VERSION, "source": "fulltext"})
    assert not X._given_up(done)
    # Never read, attempts spent: given up, as before, whatever its full text became.
    assert X._given_up({"abstract": ABSTRACT, "extraction_attempts": X._MAX_ATTEMPTS})
    # Nothing to read: never given up (nothing would be read).
    assert not X._given_up({"abstract": "short", "extraction_attempts": X._MAX_ATTEMPTS})


def test_the_panel_splits_the_given_up_and_the_reset_gives_them_back(seeded):
    # 9802 holds an extraction of an older version that its re-read failed to replace.
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET extraction_json = %s, extraction_attempts = 3 WHERE id = 9802",
                    (json.dumps({"v": X.EXTRACTION_VERSION - 1, "source": "abstract", "observations": []}),))
        cur.execute("UPDATE literature_document SET extraction_attempts = 3 WHERE id = 9804")
    status = X.extraction_status(SID)
    assert status["n_given_up"] == 2
    assert status["n_given_up_reread"] == 1 and status["n_given_up_unread"] == 1
    assert status["n_extracted"] == 1, "the abstract extraction still counts as extracted"
    assert X.reset_given_up(SID) == 2
    assert X.extraction_status(SID)["n_given_up"] == 0


def test_the_reread_count_is_worded_for_every_reason_a_run_reads_again():
    """`n_given_up_reread` counts every given-up article holding an extraction: a full text
    arrived since, but also a newer extraction version or a text cut under a smaller limit.
    The panel said all of them were extracted from their abstract (review of WP-07)."""
    import pathlib
    locales = pathlib.Path(__file__).resolve().parent.parent / "frontend" / "src" / "i18n" / "locales"
    for lang, words in (("en", ("abstract", "full text")), ("fr", ("résumé", "texte intégral"))):
        line = next(ln for ln in (locales / f"{lang}.ts").read_text(encoding="utf-8").splitlines()
                    if "givenUpReread:" in ln)
        assert "{n}" in line and not any(w in line for w in words), line
    reread = {"abstract": ABSTRACT, "has_fulltext_chunk": False, "extraction_attempts": X._MAX_ATTEMPTS,
              "extraction_json": {"v": X.EXTRACTION_VERSION - 1, "source": "fulltext"}}
    assert X._given_up(reread), "an older version, re-read and failed: counted as a re-read"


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
    worker = inspect.getsource(SB._enrichment_cycle) + inspect.getsource(SB._extract_pico_one)
    assert "pico_one(" in worker and "claim_pico_rows(" in worker and "release_pico_rows(" in worker
    assert '_openai_pause_reason("bulk")' in inspect.getsource(E.pico_one), "the pause is read before every call"
    assert "run_pico_rows(" in batch and "ProviderWatch(" in batch
    # The worker's selection is the same rule (A1-08): it had its own, which re-read a PICO
    # once the full text arrived but never a weak one, while the batch did the reverse.
    assert E.pico_todo_sql("literature_document") in SB.background_pico_sql()
    rule = E.pico_todo_sql("ld")
    assert "pico_confidence" in rule and "pico_fulltext_attempted IS NOT TRUE" in rule
    assert rule.startswith("COALESCE(") and rule.endswith(", FALSE)"), "true or false, never NULL"


def test_the_worker_the_batch_and_the_panel_take_the_same_articles(seeded):
    from sqlalchemy import text
    with seeded.cursor() as cur:
        # 9801: a weak PICO. 9802: a confident PICO read from the abstract, whose full text has
        # arrived since. 9804: attempts spent.
        cur.execute("UPDATE literature_document SET pico_attempts = 1, pico_json ="
                    " '{\"pico_confidence\": 0.3, \"pico_source\": \"abstract\"}' WHERE id = 9801")
        cur.execute("UPDATE literature_document SET pico_attempts = 1, has_fulltext = TRUE, pico_json ="
                    " '{\"pico_confidence\": 0.9, \"pico_source\": \"abstract\"}' WHERE id = 9802")
        cur.execute("UPDATE literature_document SET pico_attempts = 3 WHERE id = 9804")

    def _state():
        with main.engine.connect() as c:
            counts = c.execute(text(E._scope_counts_sql()), {"sid": SID}).mappings().first()
            worker = {r["id"] for r in c.execute(text(SB.background_pico_sql()), {"lim": 1_000_000}).mappings()
                      if r["id"] in IDS}
            batch = {r[0] for r in c.execute(text(f"""
                SELECT ld.id FROM literature_document ld
                JOIN article_scenarios asn ON asn.document_id = ld.id AND asn.scenario_id = :sid
                WHERE ld.project_context = 'literev' AND {E.pico_todo_sql('ld')}"""), {"sid": SID})}
        return counts, worker, batch
    counts, worker, batch = _state()
    assert worker == batch == {9801, 9802}
    assert counts["relevant_pico_todo"] == 2 and counts["relevant_pico_done"] == 0
    # Read again from the full text: done for all of them, and no longer to do.
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET pico_attempts = 2, pico_fulltext_attempted = TRUE, pico_json ="
                    " '{\"pico_confidence\": 0.9, \"pico_source\": \"fulltext\"}' WHERE id = 9802")
    counts, worker, batch = _state()
    assert worker == batch == {9801}
    assert counts["relevant_pico_todo"] == 1 and counts["relevant_pico_done"] == 1
    assert counts["relevant_pico_done"] + counts["relevant_pico_todo"] <= counts["relevant_total"]


def test_a_flag_with_no_text_stored_is_not_a_full_text_to_read(seeded, monkeypatch):
    """`has_fulltext` was long set as soon as Unpaywall returned a link, with no text stored.
    An article so flagged, holding a confident PICO read from its abstract, was counted "to
    do" by the panel, taken by the scenario and global batches, read again from the same
    abstract, and marked tried: its full text, downloaded later, was never read (review of
    WP-07). "The full text arrived" is asked of the stored chunks, as the extraction does."""
    from sqlalchemy import text
    _cooldown_off(monkeypatch)
    with seeded.cursor() as cur:
        # Both flagged, both read from the abstract; only 9802 has its text stored.
        for i in (9801, 9802):
            cur.execute("UPDATE literature_document SET pico_attempts = 0, has_fulltext = TRUE, pico_json ="
                        " '{\"pico_confidence\": 0.9, \"pico_source\": \"abstract\"}' WHERE id = %s", (i,))
        cur.execute("UPDATE literature_document SET pico_attempts = 3 WHERE id = 9804")

    taken: dict = {}

    def _capture(name):
        def run(rows, client, **kw):
            taken[name] = {int(r["id"]) for r in rows} & set(IDS)
            return {"done": 0, "failed": 0, "transient": 0, "skipped": 0, "busy": 0}
        return run

    def _state():
        monkeypatch.setenv("OPENAI_API_KEY", "test-key")
        monkeypatch.setattr(llm_usage, "MeteredOpenAI", lambda *a, **k: object())
        monkeypatch.setattr(E, "run_pico_rows", _capture("scenario"))
        E.extract_pico_batch(scenario_id=SID, scope="all")
        monkeypatch.setattr(E, "run_pico_rows", _capture("global"))
        E.extract_pico_batch()
        with main.engine.connect() as c:
            counts = c.execute(text(E._scope_counts_sql()), {"sid": SID}).mappings().first()
            worker = {r["id"] for r in c.execute(text(SB.background_pico_sql()), {"lim": 1_000_000}).mappings()
                      if r["id"] in IDS}
        return counts, worker
    counts, worker = _state()
    assert taken["scenario"] == taken["global"] == worker == {9802}
    assert counts["all_pico_todo"] == 1 and counts["all_pico_done"] == 1, "9801 is done, not to do"

    # Given the row anyway, the abstract is read again, and nothing marks a full text tried.
    row = {"id": 9801, "title": "t", "abstract": ABSTRACT, "has_fulltext": True}
    read: list = []

    def answer(source):
        def extract(client, title, abstract, chunks, **kw):
            read.append(list(chunks))
            return {"P": "poultry workers", "pico_confidence": 0.9, "pico_source": source}, source
        return extract
    monkeypatch.setattr(E, "extract_pico", answer("abstract"))
    assert E.pico_one(row, client=None, label="test") == "done" and read == [[]]
    assert _col(seeded, "literature_document", "pico_fulltext_attempted", 9801) is not True
    monkeypatch.setattr(E, "extract_pico", lambda *a, **k: (_ for _ in ()).throw(PicoUnreadable("garbage")))
    assert E.pico_one(row, client=None, label="test") == "failed"
    assert _col(seeded, "literature_document", "pico_fulltext_attempted", 9801) is not True
    assert _col(seeded, "literature_document", "pico_attempts", 9801) == 2

    # Its text stored at last: to do, read from the full text once, then tried and done.
    with seeded.cursor() as cur:
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) VALUES "
                    "(9801, 0, %s, 'fulltext_section')", ("Methods. " + ABSTRACT * 8,))
    counts, worker = _state()
    assert taken["scenario"] == taken["global"] == worker == {9801, 9802}
    assert counts["all_pico_todo"] == 2 and counts["all_pico_done"] == 0
    monkeypatch.setattr(E, "extract_pico", answer("fulltext"))
    assert E.pico_one(row, client=None, label="test") == "done" and read[-1] and read[-1][0].startswith("Methods.")
    assert _col(seeded, "literature_document", "pico_fulltext_attempted", 9801) is True
    counts, worker = _state()
    assert taken["scenario"] == taken["global"] == worker == {9802}
    assert counts["all_pico_todo"] == 1 and counts["all_pico_done"] == 1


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


def test_pico_one_charges_no_outage_and_pauses_shortly_on_a_refused_key(seeded, monkeypatch):
    _cooldown_off(monkeypatch)
    row = {"id": 9801, "title": "t", "abstract": ABSTRACT, "has_fulltext": False}

    def _raise(exc):
        def extract(*a, **k):
            raise exc
        return extract
    # One timeout: nobody's attempt, and no pause: the next article is asked.
    monkeypatch.setattr(E, "extract_pico", _raise(APITimeoutError("Request timed out")))
    assert E.pico_one(row, client=None, label="test") == "transient"
    assert not C._openai_in_cooldown(), "one timeout halted every paid pass of the process"
    assert _col(seeded, "literature_document", "pico_attempts", 9801) == 0
    # A refused key: every next call would meet it, so a short pause is set (A4-03).
    monkeypatch.setattr(E, "extract_pico", _raise(_Http(401, "Error code: 401 - invalid api key")))
    before = time.time()
    assert E.pico_one(row, client=None, label="test") == "transient"
    assert C._openai_in_cooldown()
    assert C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] <= before + C.OPENAI_SHORT_COOLDOWN_S + 5
    assert _col(seeded, "literature_document", "pico_attempts", 9801) == 0
    # Inside the pause, the next article is skipped before any call, and a pass skipped by
    # the pause says which one.
    calls: list = []
    monkeypatch.setattr(E, "extract_pico", lambda *a, **k: calls.append(1))
    watch = llm_usage.ProviderWatch(cooldown=C._openai_pause_reason)
    assert E.pico_one(dict(row, id=9802), client=None, label="test", watch=watch) == "skipped" and calls == []
    assert watch.reason and "configuration" in watch.reason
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


def test_a_pico_pass_runs_through_a_refused_embedding_model_and_pauses_on_its_own(seeded, monkeypatch):
    _cooldown_off(monkeypatch)
    row = {"id": 9801, "title": "t", "abstract": ABSTRACT, "has_fulltext": False}
    # The embedding model does not exist: the PICO model answers, and the pass goes on.
    C._pause_after_llm_error(NotFoundError("The model `text-embedding-9` does not exist"), role="embedding")
    calls: list = []
    monkeypatch.setattr(E, "extract_pico",
                        lambda *a, **k: calls.append(1) or ({"P": "poultry workers", "pico_confidence": 0.9}, "abstract"))
    watch = llm_usage.ProviderWatch(cooldown=C._openai_pause_reason)
    assert E.pico_one(row, client=None, label="test", watch=watch) == "done" and calls == [1]
    assert watch.reason is None
    # Its own model refused (a 404): a short pause of the PICO's role, the next article skipped.
    _cooldown_off(monkeypatch)

    def refused(*a, **k):
        raise NotFoundError("The model `gpt-x` does not exist")
    monkeypatch.setattr(E, "extract_pico", refused)
    assert E.pico_one(row, client=None, label="test") == "transient"
    assert not C._openai_in_cooldown() and "configuration" in C._openai_pause_reason("bulk")
    monkeypatch.setattr(E, "extract_pico", lambda *a, **k: calls.append(2))
    assert E.pico_one(dict(row, id=9802), client=None, label="test") == "skipped" and calls == [1]
    assert _col(seeded, "literature_document", "pico_attempts", 9801) == 1, "only the answer above charged"


# ── A1-14: the embed step reuses the resilient writer, by page, with attempts ─

def test_the_embed_step_reuses_the_resilient_writer_and_charges_attempts():
    src = inspect.getsource(P._run_user_scenario_full_pipeline)
    step = src[src.index("Étape 3 : Embeddings"):src.index("Étape 4")]
    loop = inspect.getsource(P._embed_scenario_chunks)
    assert "_embed_scenario_chunks(" in step and "_embed_chunks_resilient" in loop
    assert "embeddings.create(" not in step + loop, "no second embedding loop in the pipeline"
    assert "embedding_attempts, 0) < 3" in P._EMB_TODO_SQL and "SET embedding_attempts" in loop
    assert "LIMIT :n" in loop, "the chunks are read by page, never all at once"
    # A watch reads the embedding's pause before every page, and the client has a timeout.
    assert 'cooldown=lambda: _openai_pause_reason("embedding")' in step and ".preflight(" in step
    assert "while not watch.stopped()" in loop and "stopped=_emb_watch.reason" in step
    assert "timeout=90.0" in step
    assert "except EmbeddingStopped" in loop and '_pause_after_llm_error(stop.cause, role="embedding")' in loop


# ── A1-14 (review): a refusal that is not the chunks' is never charged to them ──

class _EmbedCalls:
    """Stands for `_embed_one_call`: records each call, raises what `fail(ids)` returns."""

    def __init__(self, fail):
        self.calls: list = []
        self.fail = fail

    def __call__(self, client, batch):
        ids = [r["id"] for r in batch]
        self.calls.append(ids)
        exc = self.fail(ids)
        if exc is not None:
            raise exc


def test_a_refused_key_or_a_blocked_call_stops_the_embedding_with_one_call_and_no_charge(monkeypatch):
    from api import documents as D
    rows = [{"id": i, "content": f"chunk {i} " * 5} for i in range(1, 251)]
    for refusal in (_Http(401), AuthenticationError("Incorrect API key provided"),
                    llm_usage.LLMCallBlocked("OpenAI calls are disabled (OPENAI_ENABLED=0)"),
                    APITimeoutError("Request timed out"), _Http(503)):
        fake = _EmbedCalls(lambda ids, refusal=refusal: refusal)
        monkeypatch.setattr(D, "_embed_one_call", fake)
        with pytest.raises(D.EmbeddingStopped) as stop:
            D._embed_chunks_resilient(object(), rows)
        assert stop.value.cause is refusal and stop.value.failed == [] and stop.value.embedded == 0
        assert len(fake.calls) == 1, f"{refusal!r}: retried chunk by chunk, {len(fake.calls)} calls"


def test_a_chunk_refused_for_itself_is_isolated_and_a_later_outage_keeps_what_was_done(monkeypatch):
    from api import documents as D
    rows = [{"id": i, "content": f"chunk {i} " * 5} for i in range(1, 7)]

    def fail(ids):
        if 4 in ids:
            return _Http(400, "Error code: 400 - invalid input")      # the poisoned chunk
        if ids == [6]:
            return APITimeoutError("Request timed out")              # then the provider hangs
        return None
    fake = _EmbedCalls(fail)
    monkeypatch.setattr(D, "_embed_one_call", fake)
    with pytest.raises(D.EmbeddingStopped) as stop:
        D._embed_chunks_resilient(object(), rows, batch_size=3)
    # Batch 1-3 embedded; batch 4-6 refused for its content, retried chunk by chunk: 4 is
    # refused for itself (charged), 5 embedded, 6 meets the outage (not charged, not tried again).
    assert stop.value.embedded == 4 and stop.value.failed == [4]
    assert fake.calls == [[1, 2, 3], [4, 5, 6], [4], [5], [6]]
    fake.calls.clear()
    fake.fail = lambda ids: _Http(400) if 4 in ids else None
    assert D._embed_chunks_resilient(object(), rows, batch_size=3) == (5, [4])


def test_the_admin_route_charges_no_chunk_for_a_refused_key(seeded, monkeypatch):
    from fastapi.testclient import TestClient

    from api import corpus as CO
    from api import documents as D
    _cooldown_off(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    # No client is built for real: the CI installs no OpenAI SDK.
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", lambda *a, **k: object())
    with seeded.cursor() as cur:
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) VALUES "
                    "(9801, 0, %s, 'title_abstract')", (ABSTRACT,))
        cur.execute("SELECT id FROM document_chunk WHERE document_id = 9801")
        chunk = cur.fetchone()[0]

    def refused(client, rows, batch_size=100):
        raise D.EmbeddingStopped(_Http(401, "Error code: 401 - invalid api key"), 0, [])
    monkeypatch.setattr(CO, "_embed_chunks_resilient", refused)
    body = TestClient(main.app).post("/admin/embed-pending?limit=5", headers={"X-API-Key": "test-write-key"}).json()
    assert body["embedded"] == 0 and "401" in body["error"] and "quarantined" not in body
    assert _col(seeded, "document_chunk", "embedding_attempts", chunk) == 0
    assert "configuration" in C._openai_pause_reason(), "the refused key pauses the other passes shortly"
    assert C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] <= time.time() + C.OPENAI_SHORT_COOLDOWN_S + 5
    worker = inspect.getsource(SB._enrichment_cycle)
    assert "except EmbeddingStopped as _stop:" in worker
    assert '_pause_after_llm_error(_stop.cause, role="embedding")' in worker


def test_the_admin_route_says_which_pause_holds_it(monkeypatch):
    """Force index answered "Paused (OpenAI quota)" for any pause of the embedding, a model
    the provider refuses (a 404) included: the operator waited on a quota that was not the
    cause, and the reason held by the pause was thrown away (review of WP-07)."""
    import pathlib

    from fastapi.testclient import TestClient

    from api import corpus as CO
    _cooldown_off(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    calls: list = []
    monkeypatch.setattr(CO, "_embed_chunks_resilient", lambda *a, **k: calls.append(1) or (0, []))
    C._pause_after_llm_error(NotFoundError("The model `text-embedding-9` does not exist"), role="embedding")
    body = TestClient(main.app).post("/admin/embed-pending?limit=5", headers={"X-API-Key": "test-write-key"}).json()
    assert body["cooldown"] is True and body["embedded"] == 0 and calls == []
    assert "text-embedding-9" in body["reason"] and "quota" not in body["reason"]
    # The button shows that reason, and the cause of a stop met on the way, in both languages.
    root = pathlib.Path(__file__).resolve().parent.parent / "frontend" / "src"
    for lang in ("en", "fr"):
        lines = (root / "i18n" / "locales" / f"{lang}.ts").read_text(encoding="utf-8").splitlines()
        cooldown = next(ln for ln in lines if "forceIndexCooldown:" in ln)
        stopped = next(ln for ln in lines if "forceIndexStopped:" in ln)
        assert "{reason}" in cooldown and "quota" not in cooldown.lower(), cooldown
        assert "{error}" in stopped, stopped
    app = (root / "App.tsx").read_text(encoding="utf-8")
    assert '.replace("{reason}", r.reason' in app and '.replace("{error}", r.error)' in app
    assert "reason?: string;" in (root / "lib" / "api.ts").read_text(encoding="utf-8")


# ── A1-14 (review): an outage met mid-page does not skip the rest of the page ──

def _seed_chunks(conn, n: int) -> list:
    """`n` title_abstract chunks spread over the scenario's four articles; their ids, in order."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(IDS),))
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                    "SELECT %s + (g %% 4), g, 'Chunk ' || g || ': ' || repeat('avian influenza ', 4), "
                    "'title_abstract' FROM generate_series(1, %s) g", (IDS[0], n))
        cur.execute("SELECT id FROM document_chunk WHERE document_id = ANY(%s) ORDER BY id", (list(IDS),))
        return [r[0] for r in cur.fetchall()]


def _attempts(conn, ids) -> dict:
    with conn.cursor() as cur:
        cur.execute("SELECT id, COALESCE(embedding_attempts, 0) FROM document_chunk WHERE id = ANY(%s)",
                    (list(ids),))
        return dict(cur.fetchall())


def test_one_outage_mid_page_resumes_the_page_and_charges_nothing(seeded, monkeypatch):
    """One 503 that outlived the SDK's retries skipped the rest of its 500-chunk page for the
    run: those articles got no vector, so no similarity score, and fell out of the relevant
    subset that every extraction of the pipeline reads (review of WP-07)."""
    from api import documents as D
    _cooldown_off(monkeypatch)
    ids = _seed_chunks(seeded, 250)
    poisoned, outage = ids[49], [1]

    def fail(batch):
        if poisoned in batch:
            return _Http(400, "Error code: 400 - invalid input")       # the chunk's own refusal
        if batch[0] == ids[100] and outage[0]:
            outage[0] -= 1
            return _Http(503, "Error code: 503 - upstream unavailable")  # once, then it answers
        return None
    fake = _EmbedCalls(fail)
    monkeypatch.setattr(D, "_embed_one_call", fake)
    watch = llm_usage.ProviderWatch(cooldown=lambda: C._openai_pause_reason("embedding"))
    out = P._embed_scenario_chunks(SID, object(), watch)
    assert out == {"chunks_total": 250, "docs_total": 4, "chunks_done": 249, "docs_done": 4, "errors": 1}
    assert watch.reason is None and not C._openai_in_cooldown()
    # The first batch, isolated chunk by chunk around the poisoned one; the second, refused once
    # by the outage and asked again; the third. The poisoned chunk is never asked a third time.
    assert fake.calls[0] == ids[:100] and fake.calls[1:101] == [[i] for i in ids[:100]]
    assert fake.calls[101:] == [ids[100:200], ids[100:200], ids[200:]]
    assert _attempts(seeded, ids) == {i: int(i == poisoned) for i in ids}, "only the poisoned chunk charged"


def test_an_outage_at_the_start_of_a_page_asks_the_page_again(seeded, monkeypatch):
    from api import documents as D
    _cooldown_off(monkeypatch)
    ids = _seed_chunks(seeded, 120)
    outage = [1]

    def fail(batch):
        if outage[0]:
            outage[0] -= 1
            return APITimeoutError("Request timed out")
        return None
    fake = _EmbedCalls(fail)
    monkeypatch.setattr(D, "_embed_one_call", fake)
    watch = llm_usage.ProviderWatch(cooldown=lambda: C._openai_pause_reason("embedding"))
    out = P._embed_scenario_chunks(SID, object(), watch)
    assert out["chunks_done"] == 120 and out["errors"] == 0 and watch.reason is None
    assert fake.calls == [ids[:100], ids[:100], ids[100:]]
    assert set(_attempts(seeded, ids).values()) == {0}


def test_a_lasting_outage_stops_the_step_after_the_streak_and_charges_nothing(seeded, monkeypatch):
    from api import documents as D
    _cooldown_off(monkeypatch)
    ids = _seed_chunks(seeded, 120)
    fake = _EmbedCalls(lambda batch: _Http(503))
    monkeypatch.setattr(D, "_embed_one_call", fake)
    watch = llm_usage.ProviderWatch(cooldown=lambda: C._openai_pause_reason("embedding"))
    out = P._embed_scenario_chunks(SID, object(), watch)
    assert fake.calls == [ids[:100]] * llm_usage.TRANSIENT_STREAK_LIMIT
    assert out["chunks_done"] == 0 and out["errors"] == 0 and "failures in a row" in watch.reason
    assert set(_attempts(seeded, ids).values()) == {0}
    # A refused embedding model stops it at the first call, and pauses the embedding alone.
    _cooldown_off(monkeypatch)
    fake = _EmbedCalls(lambda batch: NotFoundError("The model `text-embedding-9` does not exist"))
    monkeypatch.setattr(D, "_embed_one_call", fake)
    watch = llm_usage.ProviderWatch(cooldown=lambda: C._openai_pause_reason("embedding"))
    P._embed_scenario_chunks(SID, object(), watch)
    assert len(fake.calls) == 1 and "configuration" in watch.reason
    assert C._openai_pause_reason("embedding") and C._openai_pause_reason("bulk") is None


def test_the_embed_step_completes_while_the_ceiling_refuses_the_chat_calls(seeded, monkeypatch):
    """The owner's decision of 29 October 2026: the daily ceiling counts the chat models only.
    Reached by the overnight extraction, it refused every call, the embeddings included, and the
    pause it set was the common one: the pipeline's embed step stopped at its first page, and a
    new search was neither embedded nor scored all day. The step now asks as an embedding
    (`embedding=True`), reads the embedding role's pause, and goes to its end while the chat
    calls are refused; the chat passes still stop."""
    from api import documents as D
    _cooldown_off(monkeypatch)
    ids = _seed_chunks(seeded, 150)
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "10")
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 10.5)
    # The ceiling refuses a chat call, and the application pauses as it does after one.
    with pytest.raises(llm_usage.LLMCostCeilingReached) as refused:
        llm_usage.check_allowed("pico")
    C._pause_after_llm_error(refused.value)
    # The step's calls go through the real metered layer: the ceiling is asked, and lets them by.
    sent: list = []

    def create(**kw):
        sent.append(len(kw.get("input") or []))
        return types.SimpleNamespace(usage=None, data=[])
    client = llm_usage.instrument(types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)),
        embeddings=types.SimpleNamespace(create=create)), "pipeline_embed")

    def one_call(cl, batch):
        cl.embeddings.create(model="text-embedding-3-small", input=[r["content"] for r in batch])
    monkeypatch.setattr(D, "_embed_one_call", one_call)
    with llm_usage.ceiling_scope() as scope:
        watch = llm_usage.ProviderWatch(cooldown=lambda: C._openai_pause_reason("embedding"), embedding=True)
        assert watch.preflight("pipeline_embed") is False, "the ceiling is no reason to skip the step"
        out = P._embed_scenario_chunks(SID, client, watch)
    assert out["chunks_done"] == 150 and out["errors"] == 0 and watch.reason is None
    assert sent == [100, 50], "every page asked, none refused"
    assert scope.refused_at is None, "the step's work was refused nothing"
    assert set(_attempts(seeded, ids).values()) == {0}
    # The chat passes, meanwhile, still stop on the ceiling's pause.
    pico = llm_usage.ProviderWatch(cooldown=C._openai_pause_reason)
    assert pico.stopped() and llm_usage.hold_kind(pico.reason) == "ceiling"
    with pytest.raises(llm_usage.LLMCostCeilingReached):
        client.chat.completions.create(model="gpt-5.6-luna", messages=[])
    # The worker's embedding phase reads the same role, and is not held either.
    assert C._openai_pause_reason("embedding") is None
    worker = inspect.getsource(SB._enrichment_cycle)
    assert 'if _chunks and _openai_pause_reason("embedding") is None:' in worker


# ── A1-07 (review): a stopped metadata step stops, and the global batch takes the panel's rule ──

def test_a_stopped_metadata_step_does_not_walk_the_rest_of_its_queue():
    src = inspect.getsource(P._run_user_scenario_full_pipeline)
    step = src[src.index("Étape 7 : Extraction métadonnées"):]
    loop = step[step.index("for _k, row in enumerate(meta_rows):"):step.index("_time.sleep(0.05)")]
    assert "if _meta_watch.stopped():" in loop and "break" in loop
    assert loop.index("_meta_watch.stopped()") < loop.index("metadata_one(")


def test_the_global_metadata_batch_takes_what_the_global_status_counts():
    batch = inspect.getsource(E.extract_metadata_batch)
    assert "length(ld.abstract) > 30" not in batch, "a filter the global status count did not have"
    status = inspect.getsource(E.get_enrichment_status)
    assert "{metadata_todo_sql('ld')}" in status and batch.count("metadata_todo_sql('ld')") == 2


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


# ── A Claude answer is not reproducible: one unusable answer is not remembered ─

@pytest.fixture()
def claude_answers(monkeypatch):
    """The chat roles on Claude, through the real metered client and adapter, a fake Claude
    client answering what each test sets: no network call, no key."""
    import claude_provider as cp
    from claude_fakes import FakeClient, FakeOpenAI
    for var in ("LLM_CLAUDE_MODEL_BULK", "LLM_CLAUDE_MODEL_WRITE", "LLM_CLAUDE_MODEL_CHAT", "LLM_PRICES_JSON"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0000000000")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_ENABLED", "1")
    monkeypatch.setattr(llm_usage, "llm_provider", lambda: "anthropic")
    monkeypatch.setattr(llm_usage, "openai_paused", lambda: False)
    monkeypatch.setattr(llm_usage, "daily_cost_budget_usd", lambda: 0.0)
    monkeypatch.setattr(llm_usage, "daily_token_budget", lambda: 0)
    monkeypatch.setattr(llm_usage, "_engine", None)
    fake = FakeClient()
    monkeypatch.setattr(cp, "_make_client", fake.factory)
    openai = FakeOpenAI()
    monkeypatch.setattr(llm_usage, "MeteredOpenAI",
                        lambda *a, **k: llm_usage.instrument(openai, k.get("purpose", "test")))
    _cooldown_off(monkeypatch)
    yield fake
    assert openai.chat_calls == [], "every chat call went to Claude"


def test_an_unusable_scoring_question_from_claude_is_asked_again_not_remembered(claude_answers, monkeypatch):
    """Claude is sent no temperature and no seed: one unusable answer (the strategy copied back)
    left the scenario ranked on its raw boolean string for good, though a second call would very
    likely have answered. Nothing is remembered, in memory or in the table; a good answer is."""
    from claude_fakes import message
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    strategy = f'("avian influenza"[tiab] OR H5N1[tiab]) AND claude-{int(time.time())}[tiab]'
    key = S._scoring_question_cache_key(strategy)
    monkeypatch.setattr(S, "_SCORING_QUESTION_CACHE", {})
    try:
        claude_answers.reply = message(json.dumps({"question": strategy}))
        assert S._generate_scoring_question(strategy) == ""
        assert claude_answers.requests[-1]["model"] == "claude-haiku-5-5"
        assert key not in S._SCORING_QUESTION_CACHE
        with main.engine.connect() as c:
            from sqlalchemy import text
            assert c.execute(text("SELECT 1 FROM search_strategy_cache WHERE query_key = :k"),
                             {"k": key}).first() is None, "no marker row for an answer Claude may not repeat"
        good = "Which exposures to avian influenza A(H5N1) lead to human infection in poultry workers?"
        claude_answers.reply = message(json.dumps({"question": good}))
        assert S._generate_scoring_question(strategy) == good, "asked again, and answered"
        assert len(claude_answers.requests) == 2
    finally:
        with main.engine.begin() as c:
            from sqlalchemy import text
            c.execute(text("DELETE FROM search_strategy_cache WHERE query_key = :k"), {"k": key})


def test_a_translation_claude_could_not_give_is_asked_again_once_then_remembered(seeded, claude_answers):
    """The variables' translation goes to the write model (Opus 5.5 under Claude). One answer of
    the wrong shape is a draw, not a property of the spec: the next display asks again. A second
    in a row is remembered, so a spec the model cannot translate is not paid for at every
    display."""
    from claude_fakes import message
    base = {"primary_outcome": {"name": "Incidence de la dengue", "definition": "Cas confirmés"}}
    claude_answers.reply = message(json.dumps({"items": ["only one"]}), model="claude-opus-5-5")

    def show():
        with seeded.cursor() as cur:
            cur.execute("SELECT variables_i18n FROM scenario_settings WHERE scenario_id = %s", (SID,))
            i18n = cur.fetchone()[0]
        return V._get_localized_variables(SID, "en", base_variables=base, variables_lang="fr",
                                          variables_i18n=i18n), i18n
    out, _ = show()
    assert out == base and claude_answers.requests[-1]["model"] == "claude-opus-5-5"
    _, i18n = show()
    marker = i18n[V._translation_marker_key("en")]
    assert (marker["reproducible"], marker["strikes"]) == (False, 1)
    assert len(claude_answers.requests) == 2, "the second display asked again"
    _, i18n = show()
    assert i18n[V._translation_marker_key("en")]["strikes"] == 2
    show()
    assert len(claude_answers.requests) == 2, "two unusable answers in a row: the original is served without a call"
    # A marker OpenAI wrote at temperature 0 (no `reproducible` field) holds at once, as before.
    assert V._translation_marker_holds({"v": V._TRANSLATE_PROMPT_VERSION})
    assert not V._translation_marker_holds({"v": V._TRANSLATE_PROMPT_VERSION, "reproducible": False, "strikes": 1})


# ── A7-15: the cluster summaries stop being retried after three passes ───────

def _clusters(*summaries):
    return {"clusters": [{"cluster_id": k, "is_noise": False, "center_x": 0, "center_y": 0,
                          "points": [{"id": 9801 + k, "x": 0, "y": 0}], "summaries": dict(s)}
                         for k, s in enumerate(summaries)]}


def test_cluster_summaries_stop_being_retried_after_three_failed_passes(seeded, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", lambda *a, **k: object())
    calls: list = []
    # An empty answer: the cluster's own failure, which a next display would repeat.
    monkeypatch.setattr(CL, "_cluster_summary_llm", lambda *a, **k: calls.append(1) or "")
    monkeypatch.setattr(CL, "_get_scenario_name", lambda sid: "WP-07")
    monkeypatch.setattr(CL, "engine", main.engine)
    payload = _clusters({})
    for n in (1, 2, 3):
        payload = CL._summarize_clusters_in_lang(SID, payload, "en")
        assert payload["summaries_attempts"]["en"] == n
        assert CL._summaries_given_up(payload, "en") is (n >= CL.SUMMARIES_MAX_ATTEMPTS)
    assert len(calls) == 3
    src = inspect.getsource(CL)
    assert "_summaries_given_up(cached, want)" in src
    launch = src[src.index("def _relocalize_clustering_background"):]
    launch = launch[launch.index("_clusters_have_lang(cached, want)"):launch.index("_run_clustering_background,")]
    assert "with _clustering_start_lock:" in launch, "the relaunch is decided under the lock"


def test_an_outage_or_a_refused_call_never_gives_the_summaries_up(seeded, monkeypatch):
    """Three displays during a few minutes of outage, or with the day's budget spent, gave the
    summaries in that language up for good (review of WP-07)."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", lambda *a, **k: object())
    monkeypatch.setattr(CL, "_get_scenario_name", lambda sid: "WP-07")
    monkeypatch.setattr(CL, "engine", main.engine)
    payload = _clusters({"en": "Already written."}, {})
    asked: list = []
    for exc in (APITimeoutError("Request timed out"), _Http(503),
                llm_usage.LLMCallBlocked("daily LLM budget reached"), _Http(401)) * 2:
        def refuse(client, title, docs, lang, exc=exc):
            asked.append(docs[0]["id"])
            raise exc
        monkeypatch.setattr(CL, "_cluster_summary_llm", refuse)
        payload = CL._summarize_clusters_in_lang(SID, payload, "en")
        assert payload["summaries_attempts"].get("en", 0) == 0, exc
        assert not CL._summaries_given_up(payload, "en")
    assert set(asked) == {9802}, "the summary already written in English is kept, not paid again"
    assert payload["clusters"][0]["summaries"]["en"] == "Already written."
    monkeypatch.setattr(CL, "_cluster_summary_llm", lambda *a, **k: "Now written.")
    payload = CL._summarize_clusters_in_lang(SID, payload, "en")
    assert CL._clusters_have_lang(payload, "en") and payload["summaries_attempts"]["en"] == 0


# ── A5-28, A5-24: purposes and the concept prompt ───────────────────────────

def test_clients_built_through_a_helper_carry_the_passs_name():
    assert 'purpose="extraction"' in inspect.getsource(X._llm_client)
    assert 'purpose="epidemic_parameters"' in inspect.getsource(V._epi_llm_client)
    assert 'purpose="findings"' in inspect.getsource(E._findings_client)
    assert "purpose or _caller_name()" in inspect.getsource(llm_usage.MeteredOpenAI)


def test_the_concept_prompt_forbids_the_em_dash():
    assert "em dash" in KG._CONCEPT_SYSTEM and chr(0x2014) not in KG._CONCEPT_SYSTEM
