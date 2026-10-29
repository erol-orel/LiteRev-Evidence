"""A paper is read once (Cost PR C, item A).

The owner's bill of 29 October: the extraction made about 2.6 calls per relevant article over
36 hours. An article was read from its abstract as soon as it had one, then AGAIN once its
full text arrived (`_needs_extraction` re-read any abstract-read article holding a chunk),
and the pipeline's full-text step kept retrying texts that had failed for a passing reason,
so the second read kept coming.

Now an article is extracted when the outcome of its full text is DEFINITIVE
(`fulltext_settled_sql`): a text is stored, or the full-text step has tried and settled that
none will come (`not_found`, a refused page, or FULLTEXT_SETTLE_ERRORS errors in a row).
Until then it waits, and the panel says so. Once read from a definitive outcome it is not
read again by itself when a text appears later; a manual re-read stays possible and says
what it will pay. The button fetches the waiting texts before it reads.
"""
from __future__ import annotations

import itertools
import json
import pathlib
import re
import time
import types

import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from api import extraction as X  # noqa: E402
from api import pipeline as P  # noqa: E402
from conftest import ensure_document_columns, patch_app  # noqa: E402

SID = "usr-read-once-test"
IDS = list(range(9601, 9607))
MATRIX_FROM = 96000
HDR = {"X-API-Key": "test-write-key"}
ABSTRACT = ("Outbreak of avian influenza A(H5N1) in a poultry holding. Seventeen exposed persons were "
            "identified; none seroconverted. Among the staff, 7 of 7 were not vaccinated.")
FULL = "Methods. We followed 17 exposed persons. Results. 7 of 7 were not vaccinated. " + "z" * 900


def _engine_ok() -> bool:
    try:
        with main.engine.connect():
            return True
    except Exception:                                        # noqa: BLE001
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
        created = ensure_document_columns(cur)
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("is_duplicate", "BOOLEAN DEFAULT FALSE"),
                         ("authors", "TEXT"), ("doi", "TEXT"), ("external_id", "TEXT")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        for col, typ in (("similarity_score", "DOUBLE PRECISION"), ("screening_reason", "TEXT"),
                         ("screening_notes", "TEXT"), ("screened_at", "TIMESTAMP")):
            cur.execute(f"ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS embedding TEXT")
        cur.execute("ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS metadata_json JSONB")
        main._ensure_extraction_columns()
        _clean(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned) "
                    "VALUES (%s, 'Avian influenza', 'h5n1', 'boolean', '{}', TRUE)", (SID,))
        for i in IDS:
            cur.execute("INSERT INTO literature_document (id, title, abstract, authors, doi, year, source, "
                        "is_duplicate, project_context) VALUES (%s, %s, %s, 'Dressler A', %s, 2026, 'pubmed', "
                        "false, 'literev')", (i, f"Paper {i}", ABSTRACT, f"10.1/{i}"))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                        "VALUES (%s, %s, 0.9)", (SID, i))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold) VALUES (%s, 0.45) "
                    "ON CONFLICT (scenario_id) DO UPDATE SET similarity_threshold = 0.45", (SID,))
    X._jobs.pop(SID, None)
    yield db_conn
    X._jobs.pop(SID, None)
    with db_conn.cursor() as cur:
        _clean(cur)
        if created:
            cur.execute("DROP TABLE document_chunk")


def _clean(cur):
    cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
    cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s) OR document_id >= %s",
                (IDS, MATRIX_FROM))
    cur.execute("DELETE FROM literature_document WHERE id = ANY(%s) OR id >= %s", (IDS, MATRIX_FROM))


def _store_text(cur, doc_id, text_=FULL):
    cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                "VALUES (%s, 0, %s, 'fulltext_section')", (doc_id, f"Paper {doc_id}. " + text_))
    cur.execute("UPDATE literature_document SET fulltext_outcome = 'stored', fulltext_checked_at = now() "
                "WHERE id = %s", (doc_id,))


def _fake_client(calls: list):
    """Answers every call with one row; records which paper and which text each call read."""
    def create(**kw):
        body = json.loads(kw["messages"][1]["content"])
        calls.append((int(body["text"].split()[1].rstrip(".")), body["text_is"]))
        raw = {"ref": {"description": "d"}, "coverage": {}, "observations": [
            {"sheet": "human_exp", "group": "occupation", "covariate": "staff", "value": 7,
             "quote": "7 of 7 were not vaccinated"}]}
        msg = types.SimpleNamespace(content=json.dumps(raw))
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason="stop")])
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))


def _run(**kw):
    X._jobs[SID] = {"running": True, "total": 0, "done": 0, "failed": 0}
    try:
        return X._extract_scenario(SID, "Avian influenza", **kw)
    finally:
        X._jobs[SID]["running"] = False


def _wait_for_the_run(timeout: float = 20.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        with X._jobs_lock:
            if not (X._jobs.get(SID) or {}).get("running"):
                return
        time.sleep(0.05)
    raise AssertionError("the extraction run did not end")


# ── The gate ─────────────────────────────────────────────────────────────────

def test_an_article_waits_until_the_outcome_of_its_full_text_is_definitive(seeded, monkeypatch):
    a, b, c, d = IDS[:4]
    by_id = lambda: {r["id"]: r for r in X._relevant_rows(SID)}   # noqa: E731
    rows = by_id()
    assert all(X._waiting_for_fulltext(rows[i]) and not X._needs_extraction(rows[i]) for i in (a, b, c, d)), \
        "never looked for: waiting, not pending"

    P._stamp_fulltext_check(a, error=True)                   # one error: it may come next time
    P._stamp_fulltext_check(b, outcome="not_found")         # looked for, none in open access
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET fulltext_checked_at = now() WHERE id = %s", (c,))
        _store_text(cur, d)
    rows = by_id()
    assert X._waiting_for_fulltext(rows[a]) and not X._needs_extraction(rows[a])
    assert X._needs_extraction(rows[b]), "settled: no open-access text"
    assert X._needs_extraction(rows[c]), "a WP-10 attempt recorded before its outcome was"
    assert X._needs_extraction(rows[d]) and rows[d]["has_fulltext_chunk"]

    P._stamp_fulltext_check(a, error=True)                   # FULLTEXT_SETTLE_ERRORS errors in a row
    assert X._needs_extraction(by_id()[a]), "settled after the errors in a row"
    st = X.extraction_status(SID)
    assert st["n_pending"] == 4 and st["n_waiting_fulltext"] == 2       # IDS[4], IDS[5] never looked for

    # A text found later resets the count; one error after it does not settle anything back.
    with seeded.cursor() as cur:
        cur.execute("SELECT fulltext_outcome, fulltext_errors FROM literature_document WHERE id = %s", (a,))
        assert cur.fetchone() == ("error", 2)


def test_an_article_read_once_from_a_settled_abstract_is_not_read_again_by_itself(seeded, monkeypatch):
    calls: list = []
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    patch_app(monkeypatch, "_llm_client", lambda: _fake_client(calls))
    a = IDS[0]
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET fulltext_outcome = 'not_found' WHERE id = %s", (a,))
    assert _run() == {"total": 1, "done": 1, "failed": 0}
    assert calls == [(a, "abstract")]
    with seeded.cursor() as cur:
        _store_text(cur, a)                                   # its text arrives later
    assert _run()["total"] == 0, "no automatic second read"
    st = X.extraction_status(SID)
    assert st["n_pending"] == 0 and st["n_upgradable"] == 1
    assert st["upgrade_estimate_usd"] == round(X.fulltext_call_cost_usd(), 2)

    # Asked for, and priced: the answer says how many and about how much, and it reads
    # exactly the upgradable one, once, from its text.
    from fastapi.testclient import TestClient
    r = TestClient(main.app).post(f"/user-scenarios/{SID}/extraction/run?reread_fulltext=true", headers=HDR)
    assert r.status_code == 200 and r.json()["n_reread"] == 1 and r.json()["estimate_usd"] > 0
    _wait_for_the_run()
    assert calls == [(a, "abstract"), (a, "fulltext")]
    assert X.extraction_status(SID)["n_upgradable"] == 0
    assert _run(reread_fulltext=True)["total"] == 0


def test_a_stored_text_too_short_to_be_read_is_never_offered_nor_paid_again(seeded, monkeypatch):
    """A 380-character stored text is not read as the full text (`_article_text_info` reads
    the abstract): it counted as "has a full text now", priced at full-text cost, and every
    click of the re-read paid for the same abstract again (review of Cost PR C)."""
    calls: list = []
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    patch_app(monkeypatch, "_llm_client", lambda: _fake_client(calls))
    short, long_ = IDS[0], IDS[1]
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET fulltext_outcome = 'not_found' WHERE id = ANY(%s)",
                    ([short, long_],))
    _run()
    assert sorted(calls) == [(short, "abstract"), (long_, "abstract")]
    with seeded.cursor() as cur:
        _store_text(cur, short, "x" * 380)                    # an upload of 380 characters
        _store_text(cur, long_)                               # a real full text
    with main.engine.connect() as conn:
        assert X._article_text_info(conn, {"id": short, "title": "t", "abstract": ABSTRACT})["source"] == "abstract"
    rows = {r["id"]: r for r in X._relevant_rows(SID)}
    assert rows[short]["has_fulltext_chunk"] and not rows[short]["fulltext_readable"]
    assert rows[long_]["fulltext_readable"]
    st = X.extraction_status(SID)
    assert st["n_upgradable"] == 1, "only the text the extraction would read is offered"
    assert st["upgrade_estimate_usd"] == round(X.fulltext_call_cost_usd(), 2)
    calls.clear()
    for _click in range(2):
        _run(reread_fulltext=True)
    assert calls == [(long_, "fulltext")], "the short one is never paid for, at any click"
    assert X.extraction_status(SID)["n_upgradable"] == 0


def test_the_readable_rule_is_the_same_in_sql_and_in_the_reader(seeded):
    """`fulltext_readable_sql` (what is offered) and `_article_text_info` (what is read) say the
    same thing, for one chunk or several, at the bound and around it."""
    from sqlalchemy import text
    bodies = {IDS[0]: ["a" * 380], IDS[1]: ["b" * 500], IDS[2]: ["c" * 501], IDS[3]: ["d" * 300, "e" * 300],
              IDS[4]: ["f" * 4000]}
    with seeded.cursor() as cur:
        for doc, parts in bodies.items():
            for k, body in enumerate(parts):
                cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                            "VALUES (%s, %s, %s, 'fulltext_section')", (doc, k, body))
    with main.engine.connect() as conn:
        got = dict(conn.execute(text(f"SELECT d.id, {X.fulltext_readable_sql('d')} FROM literature_document d "
                                     "WHERE d.id = ANY(:ids)"), {"ids": IDS}).all())
        for doc in IDS:
            read = X._article_text_info(conn, {"id": doc, "title": "t", "abstract": ABSTRACT})["source"]
            assert got[doc] is (read == "fulltext"), (doc, got[doc], read)
    assert [got[i] for i in IDS] == [False, False, True, True, True, False]


def test_the_button_fetches_the_waiting_texts_before_it_reads(seeded, monkeypatch):
    events: list = []
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    def download(rows, progress=None, retry_recent=False):
        events.append(("download", sorted(int(r["id"]) for r in rows)))
        assert all("title" in r and "abstract" in r for r in rows), "the landing-page check needs them"
        with seeded.cursor() as cur:
            for r in rows:
                if int(r["id"]) % 2:
                    _store_text(cur, int(r["id"]))
                else:
                    cur.execute("UPDATE literature_document SET fulltext_outcome = 'not_found', "
                                "fulltext_checked_at = now() WHERE id = %s", (int(r["id"]),))
        if progress:
            progress(len(rows), len(rows), 0)
        return {"total": len(rows), "fetched": 0, "failed": 0, "errors": 0, "skipped_recent": 0}
    monkeypatch.setattr(P, "download_fulltext", download)
    calls: list = []
    client = _fake_client(calls)
    create = client.chat.completions.create

    def recording(**kw):
        events.append(("create", None))
        return create(**kw)
    client.chat.completions.create = recording
    patch_app(monkeypatch, "_llm_client", lambda: client)

    from fastapi.testclient import TestClient
    r = TestClient(main.app).post(f"/user-scenarios/{SID}/extraction/run", headers=HDR)
    assert r.status_code == 200 and r.json()["status"] == "started"
    _wait_for_the_run()
    assert events[0] == ("download", IDS), "the waiting texts are fetched before any call"
    assert all(e[0] == "create" for e in events[1:]) and len(events) == 1 + len(IDS)
    assert sorted(calls) == sorted((i, "fulltext" if i % 2 else "abstract") for i in IDS), \
        "each article read once, from its text when one came"


# ── An error is settled by the pass that made it ─────────────────────────────

def _unanswered(asked: list):
    def _fulltext_of(row, accept=None):
        asked.append(int(row["id"]))
        return None, None, ["semanticscholar:http_429"]      # a service that did not answer
    return _fulltext_of


def test_one_error_in_the_pipeline_step_is_settled_before_its_extraction_step(seeded, monkeypatch):
    """The full-text step met a 429 for A: one error, not settled, and backdated so no batch
    takes it for six hours. The extraction step read `n_pending`, which left A out, and said
    done; nothing came back for A, and an unattended scenario never became complete (review
    of Cost PR C). The step now settles what it erred on (network only), so the extraction
    step reads A, once, from its abstract."""
    import inspect
    asked: list = []
    monkeypatch.setattr(P, "_fulltext_of", _unanswered(asked))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    a = IDS[0]
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET fulltext_outcome = 'not_found', fulltext_checked_at = now() "
                    "WHERE id = ANY(%s)", (IDS[1:],))
    # The step's batch: A errs once, and is then out of every batch for six hours.
    P.download_fulltext(P.rows_without_fulltext(SID, "relevant"))
    assert asked == [a] and P.rows_without_fulltext(SID, "relevant") == []
    st = X.extraction_status(SID)
    assert st["n_waiting_fulltext"] == 1 and st["n_pending"] == len(IDS) - 1
    assert [r["id"] for r in P.rows_waiting_for_fulltext(SID)] == [a], "waiting, whatever the delay"
    # The step's end: the errors are asked again until settled.
    out = P.settle_waiting_fulltexts(SID)
    assert out["total"] == 1 and asked == [a, a]
    st = X.extraction_status(SID)
    assert st["n_waiting_fulltext"] == 0 and st["n_pending"] == len(IDS), "A is read by this pipeline"
    # Where the pipeline does it: right after its batch, before the PICO and the extraction.
    src = inspect.getsource(P._run_user_scenario_full_pipeline)
    batch = src.index("rows_without_fulltext(scenario_id, _enrich_scope)")
    assert batch < src.index("settle_waiting_fulltexts(scenario_id)") < src.index('update_step("pico", "running")')
    # And the extraction reads A once, from its abstract, with no other human action.
    calls: list = []
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    patch_app(monkeypatch, "_llm_client", lambda: _fake_client(calls))
    _run()
    assert sorted(calls) == sorted((i, "abstract") for i in IDS)


def test_the_button_fetches_an_error_inside_its_delay_and_reads_it_once(seeded, monkeypatch):
    """The button said "Fetch the 1 waiting full texts, then extract" and fetched nothing for
    six hours: its fetch applied the error's delay. It now fetches exactly what it counts,
    errors included, until each is settled, then reads them."""
    asked: list = []
    monkeypatch.setattr(P, "_fulltext_of", _unanswered(asked))
    a = IDS[0]
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET fulltext_outcome = 'not_found', fulltext_checked_at = now() "
                    "WHERE id = ANY(%s)", (IDS[1:],))
    P._stamp_fulltext_check(a, error=True)                   # one error, a minute ago
    assert P.rows_without_fulltext(SID, "relevant") == [], "inside the error's delay"
    assert X.extraction_status(SID)["n_waiting_fulltext"] == 1
    seen: list = []
    real = P.download_fulltext

    def download(rows, progress=None, retry_recent=False):
        seen.append(([int(r["id"]) for r in rows], retry_recent))
        return real(rows, progress=progress, retry_recent=retry_recent)
    monkeypatch.setattr(P, "download_fulltext", download)
    calls: list = []
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    patch_app(monkeypatch, "_llm_client", lambda: _fake_client(calls))
    from fastapi.testclient import TestClient
    r = TestClient(main.app).post(f"/user-scenarios/{SID}/extraction/run", headers=HDR)
    assert r.status_code == 200 and r.json()["status"] == "started"
    _wait_for_the_run()
    assert seen == [([a], True)] and asked == [a], "the counted article was fetched, once more, and settled"
    assert sorted(calls) == sorted((i, "abstract") for i in IDS), "each read once, A from its abstract"
    assert X.extraction_status(SID)["n_waiting_fulltext"] == 0


def test_the_enrichment_batch_settles_the_relevant_errors_it_finds(seeded, monkeypatch):
    """The readiness panel counts an unsettled error as full text to do, and its action is
    this batch: it now takes them, inside their delay, until settled."""
    asked: list = []
    monkeypatch.setattr(P, "_fulltext_of", _unanswered(asked))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET fulltext_outcome = 'not_found', fulltext_checked_at = now() "
                    "WHERE id = ANY(%s)", (IDS[1:],))
    P._stamp_fulltext_check(IDS[0], error=True)
    rep = main.fetch_fulltext_batch(scenario_id=SID, limit=None, scope="relevant", progress=None)
    assert rep["total"] == 0 and rep["retried_errors"] == 1 and asked == [IDS[0]]
    assert X.extraction_status(SID)["n_waiting_fulltext"] == 0


def test_the_pipeline_step_starts_no_run_while_every_article_waits(seeded):
    """The pipeline reads `n_pending`, which a waiting article is not in: with only waiting
    articles, the step is done without starting a run. It passes no `fetch_first`: its own
    full-text step has just run."""
    import inspect
    st = X.extraction_status(SID)
    assert st["n_pending"] == 0 and st["n_waiting_fulltext"] == len(IDS)
    src = inspect.getsource(P._run_user_scenario_full_pipeline)
    step = src[src.index('update_step("extraction", "running")'):src.index('update_step("clustering"')]
    assert 'elif not _ex0.get("n_pending"):' in step
    assert "start_extraction(scenario_id, _ex_hint, 0)" in step and "fetch_first" not in step


# ── The SQL twin, checked right before each paid call ────────────────────────

def test_the_sql_twin_says_what_the_rule_says_for_every_state(seeded):
    from sqlalchemy import text
    v = X.EXTRACTION_VERSION
    extractions = [None, {"v": v, "source": "abstract"}, {"v": v, "source": "fulltext"},
                   {"v": v, "source": "fulltext", "truncated": True, "max_chars": 60000},
                   {"v": v, "source": "fulltext", "truncated": True},
                   {"v": v, "source": "fulltext", "truncated": True, "max_chars": X.EXTRACTION_MAX_CHARS},
                   {"v": v - 1, "source": "abstract"}, {"v": str(v), "source": "abstract"}]
    states = list(itertools.product((0, 3), ("short", ABSTRACT), (False, True),
                                    (None, "not_found", "error1", "error2", "legacy"), extractions))
    with seeded.cursor() as cur:
        for k, (attempts, abstract, chunk, outcome, ex) in enumerate(states):
            i = MATRIX_FROM + k
            out = {"error1": "error", "error2": "error", "legacy": None}.get(outcome, outcome)
            errors = {"error1": 1, "error2": 2}.get(outcome, 0)
            cur.execute("INSERT INTO literature_document (id, title, abstract, is_duplicate, project_context, source, "
                        "extraction_attempts, extraction_json, fulltext_outcome, fulltext_errors, fulltext_checked_at) "
                        "VALUES (%s, 't', %s, false, 'literev', 'pubmed', %s, %s::jsonb, %s, %s, "
                        "CASE WHEN %s THEN now() END)",
                        (i, abstract, attempts, json.dumps(ex) if ex is not None else None, out, errors,
                         outcome is not None))
            if chunk:
                cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                            "VALUES (%s, 0, 'Methods.', 'fulltext_section')", (i,))
    with main.engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT d.id, d.abstract, d.extraction_json, COALESCE(d.extraction_attempts, 0) AS extraction_attempts,
                   d.has_fulltext_chunk, {X.fulltext_settled_sql('d')} AS fulltext_settled,
                   {X.needs_extraction_sql('d')} AS needs
            FROM literature_document d WHERE d.id >= :lo ORDER BY d.id
        """), {"lo": MATRIX_FROM}).mappings().all()
    assert len(rows) == len(states)
    for r in rows:
        assert r["needs"] is X._needs_extraction(dict(r)), dict(r)
    assert sum(r["needs"] for r in rows) > 0 and sum(not r["needs"] for r in rows) > 0


# ── The panel says why an article waits ──────────────────────────────────────

def test_the_panel_says_why_an_article_waits_and_what_a_re_read_costs():
    root = pathlib.Path(__file__).resolve().parent.parent / "frontend" / "src"
    keys = {"waitingFulltext": {"{n}"}, "runWaiting": {"{n}"}, "fetchingFulltext": {"{done}", "{total}"},
            "upgradeFulltext": {"{n}"}, "upgradeFulltextRun": {"{cost}"}, "rereadCount": {"{n}"},
            "confirmRunUpTo": {"{waiting}", "{n}"}, "runPendingAndWaiting": {"{total}", "{waiting}"}}
    for lang in ("en", "fr"):
        lines = (root / "i18n" / "locales" / f"{lang}.ts").read_text(encoding="utf-8").splitlines()
        for key, holders in keys.items():
            line = next(ln for ln in lines if ln.strip().startswith(f"{key}:"))
            assert set(re.findall(r"\{\w+\}", line)) == holders, (lang, key, line)
        reread = next(ln for ln in lines if ln.strip().startswith("rereadCount:"))
        assert "full text arrived" not in reread and "texte intégral est arrivé" not in reread
    panel = (root / "components" / "ExtractionSection.tsx").read_text(encoding="utf-8")
    for key in keys:
        assert f'T("{key}")' in panel, key
    assert "run(false, true)" in panel, "the re-read is the button's, at its stated price"
    # A run started by the button fetches the waiting texts and reads them too: the number it
    # confirms bounds every call it can make (it said "Extract 0 articles?" and read the waiting).
    assert "status.n_pending + waiting" in panel
    assert "status.n_pending + (status.n_waiting_fulltext ?? 0)" in panel
    assert "reread_fulltext=true" in (root / "lib" / "api.ts").read_text(encoding="utf-8")
