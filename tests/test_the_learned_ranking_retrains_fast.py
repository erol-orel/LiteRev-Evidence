"""The learned ranking retrains in seconds (api/learning.py, WP-20, audit A3-20).

A retraining read every embedding of the scenario as a pgvector literal and parsed it into
Python floats, about 0.5 GB and 11 s on 17,000 articles, 3.6 GB and over a minute on
112,000, after every decision; it read the embeddings before knowing whether it would use
them, and the abstracts when it did. Now the representation is chosen on the ids alone,
only what it needs is read, the vectors in binary into a float32 matrix kept between two
retrainings, and the background worker starts a scenario at most once per interval and
not at all when nothing it reads has changed.

What is pinned here: the float32 parser and the binary decoder read what `parse_vector`
reads, within 1e-6; a recording connection sees no vector read when TF-IDF is chosen, no
abstract read when the embeddings are, and neither with too few decisions; a second
retraining reads no vector, a rewritten one reads that one alone and scores as a cold
read would; the worker skips what changed nothing and retrains what did; the interval
between two starts; the memory budget of the kept matrices.
"""
import struct
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")
np = pytest.importorskip("numpy")

import main
from api import learning

SID = "learns-fast"

EXPOSURE = ("Occupational exposure of poultry workers to avian influenza H5N1: a seroprevalence survey "
            "of farm workers, cullers and veterinarians with protective equipment use and risk factors.")
VACCINE = ("A recombinant vaccine candidate protects mice against lethal influenza challenge: "
           "immunogenicity, antibody titres and survival in a murine model of infection.")


def _docs():
    """Ten articles: three exposure papers included, three vaccine papers excluded, two
    undecided above the threshold and two below, one of each kind."""
    out = []
    for i in range(3):
        out.append((900 + i, f"Poultry worker exposure study {i}", EXPOSURE, 0.9, "included"))
        out.append((903 + i, f"Vaccine mouse study {i}", VACCINE, 0.9, "excluded"))
    out.append((906, "Seroprevalence among cullers of H5N1 poultry", EXPOSURE, 0.85, None))
    out.append((907, "Murine vaccine immunogenicity trial", VACCINE, 0.85, None))
    out.append((908, "Farm workers and avian influenza exposure", EXPOSURE, 0.1, None))
    out.append((909, "Antibody titres after vaccination in mice", VACCINE, 0.1, None))
    return out


def _literal(v) -> str:
    """A vector as pgvector writes it: the shortest decimal of each float4."""
    return "[" + ",".join(str(np.float32(x)) for x in v) + "]"


# ── Pure ─────────────────────────────────────────────────────────────────────
def test_the_float32_parser_reads_what_parse_vector_reads():
    rng = np.random.default_rng(7)
    for scale in (1.0, 1e-3, 1e-6, 40.0):
        v = (rng.normal(size=1536) * scale).astype(np.float32)
        s = _literal(v)
        ref = np.asarray(learning.parse_vector(s))
        got = learning.parse_vector_f32(s)
        assert got.dtype == np.float32 and got.shape == ref.shape
        assert np.max(np.abs(got - ref)) <= 1e-6 * max(1.0, float(np.max(np.abs(ref))))
        assert np.array_equal(got, v), "a float4 literal comes back as the very float4"
    assert np.allclose(learning.parse_vector_f32("[0.5,-1,2e-3]"), learning.parse_vector("[0.5,-1,2e-3]"),
                       rtol=0, atol=1e-6)
    assert learning.parse_vector_f32(" [] ").size == 0
    with pytest.raises(ValueError):
        learning.parse_vector_f32("[0.5,abc,2]")       # never a shorter vector


def test_the_binary_vector_is_decoded_as_pgvector_sends_it():
    """pgvector's binary form: the dimension and an unused field, two big-endian int16,
    then the float4 values, big-endian. The same reading as the literal, within 1e-6."""
    rng = np.random.default_rng(3)
    v = rng.normal(size=1536).astype(np.float32)
    raw = struct.pack(">HH", v.size, 0) + v.astype(">f4").tobytes()
    got = learning.decode_vector(raw)
    assert got.dtype == np.float32 and np.array_equal(got, v)
    assert np.max(np.abs(got - np.asarray(learning.parse_vector(_literal(v))))) <= 1e-6
    assert np.array_equal(learning.decode_vector(memoryview(raw)), v)
    assert np.array_equal(learning.decode_vector(_literal(v)), v), "a text column hands its literal"
    assert np.array_equal(learning.decode_vector(v.tolist()), v), "an adapter hands an array"
    with pytest.raises(ValueError):
        learning.decode_vector(raw[:-4])                # a cut value is an error


def test_kept_matrices_hold_to_their_budget_and_are_forgotten_when_idle(monkeypatch):
    monkeypatch.setattr(learning, "_kept", {})
    monkeypatch.setattr(learning, "_trained", {})
    monkeypatch.setattr(learning, "MATRIX_CACHE_MAX_BYTES", 1000)
    a, b, c = (np.zeros(50, dtype=np.float32) for _ in range(3))       # 200 bytes each
    learning._keep("a", "ka", a, 1.0)
    learning._keep("b", "kb", b, 2.0)
    learning._kept["a"].used = 3.0                                      # a was read again since
    learning._keep("c", "kc", np.zeros(160, dtype=np.float32), 4.0)     # 640 bytes: b must go
    assert set(learning._kept) == {"a", "c"}
    learning._keep("big", "kbig", np.zeros(300, dtype=np.float32), 5.0)
    assert "big" not in learning._kept, "a matrix larger than the whole budget is not kept"
    learning._keep("a", "ka2", c, 6.0)
    assert learning._kept["a"].keys == "ka2", "a scenario keeps one matrix, the last"
    sp = pytest.importorskip("scipy.sparse")
    learning._keep("s", "ks", sp.random(20, 20, density=0.1, format="csr"), 7.0)
    assert learning._kept["s"].nbytes > 0, "a sparse TF-IDF matrix is weighed by its arrays"
    learning._trained["a"] = ("i", "w", 6.0)
    with learning._kept_lock:
        learning._forget_idle(7.0 + learning.MATRIX_CACHE_IDLE_S + 1)
    assert learning._kept == {} and learning._trained == {}


def test_retrains_start_at_most_once_per_interval(monkeypatch):
    """The worker, without a database: the first decision after a quiet spell retrains at
    once; the ones that follow within the interval are taken together by one run when it
    is over; a decision after a quiet interval retrains at once again. The worker asks
    for a retraining that may skip (`force=False`)."""
    interval = 0.4
    starts: list[float] = []
    kinds: list[bool] = []

    def fake_retrain(sid, *, force=True):
        starts.append(time.monotonic())
        kinds.append(force)
        return {}

    monkeypatch.setattr(learning, "retrain", fake_retrain)
    monkeypatch.setattr(learning, "RETRAIN_MIN_INTERVAL_S", interval)
    sid = "debounced"

    def wait_for(n, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if len(starts) >= n and sid not in learning._running:
                return
            time.sleep(0.01)

    t0 = time.monotonic()
    assert learning.schedule_retrain(sid) is True
    wait_for(1)
    assert len(starts) == 1 and starts[0] - t0 < interval / 2, "the first one runs at once"
    for _ in range(5):                                  # a burst of decisions
        learning.schedule_retrain(sid)
        time.sleep(0.01)
    wait_for(2)
    time.sleep(interval * 1.5)                          # nothing else is coming
    assert len(starts) == 2, "the burst is one retraining, not five"
    assert starts[1] - starts[0] >= interval - 0.01, "and it waits for the interval"
    time.sleep(interval)                                # a quiet interval
    t1 = time.monotonic()
    assert learning.schedule_retrain(sid) is True
    wait_for(3)
    assert len(starts) == 3 and starts[2] - t1 < interval / 2
    assert kinds == [False, False, False]
    assert sid not in learning._running and sid not in learning._again


# ── With a database ──────────────────────────────────────────────────────────
def _engine_ok() -> bool:
    try:
        with main.engine.connect():
            return True
    except Exception:                                    # noqa: BLE001 - no database here
        return False


@pytest.fixture()
def seeded(db_conn, monkeypatch):
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    pytest.importorskip("sklearn")
    # Each test starts with nothing kept in memory, and leaves nothing behind.
    monkeypatch.setattr(learning, "_kept", {})
    monkeypatch.setattr(learning, "_trained", {})
    with db_conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS document_search")
        cur.execute("DROP TABLE IF EXISTS document_chunk, article_scenarios, literature_document CASCADE")
        cur.execute(
            "CREATE TABLE literature_document (id bigint PRIMARY KEY, title text NOT NULL, source text NOT NULL,"
            "abstract text, doi text, year int, journal text, is_duplicate boolean DEFAULT false,"
            "screening_status text, project_context text DEFAULT 'literev')")
        cur.execute(
            "CREATE TABLE article_scenarios (scenario_id text, document_id bigint,"
            "similarity_score double precision, rerank_score double precision,"
            "learned_score double precision, screening_status text,"
            "reviewer_1_status varchar(20), reviewer_2_status varchar(20),"
            "kappa_resolved boolean DEFAULT false, kappa_final_status varchar(20),"
            "PRIMARY KEY (scenario_id, document_id))")
        # Text, as in CI, whose Postgres has no pgvector: the binary read hands its literal.
        cur.execute(
            "CREATE TABLE document_chunk (id serial PRIMARY KEY, document_id bigint,"
            "chunk_index int, content text, chunk_type text, embedding text)")
        main._ensure_learning_tables()
        cur.execute("DELETE FROM scenario_learning WHERE scenario_id = %s", (SID,))
        cur.executemany(
            "INSERT INTO literature_document (id, title, source, abstract, year) VALUES (%s, %s, 'pubmed', %s, 2024)",
            [(d, t, a) for d, t, a, _, _ in _docs()])
        cur.executemany(
            "INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, screening_status,"
            " reviewer_1_status, reviewer_2_status, kappa_resolved, kappa_final_status)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            [(SID, d, sim, s, s, s, s is not None, s) for d, _, _, sim, s in _docs()])
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM scenario_learning WHERE scenario_id = %s", (SID,))


def _embed(conn, skip: tuple = ()):
    """A title and abstract embedding for each article, the exposure ones on one axis."""
    with conn.cursor() as cur:
        rows = []
        for i, (d, _, abstract, _, _) in enumerate(_docs()):
            if d in skip:
                continue
            v = [1.0, 0.05 * i, 0.0] if abstract == EXPOSURE else [0.05 * i, 1.0, 0.0]
            rows.append((d, _literal(v)))
        cur.executemany("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type, embedding)"
                        " VALUES (%s, 0, 'x', 'title_abstract', %s)", rows)


@pytest.fixture()
def statements(monkeypatch):
    """A recording connection, at the driver: every statement psycopg sends, SQLAlchemy's
    and the binary cursor's alike, with its parameters."""
    import psycopg
    seen: list[tuple[str, object]] = []
    real = psycopg.Cursor.execute

    def execute(self, query, params=None, *args, **kwargs):
        seen.append((query if isinstance(query, str) else str(query), params))
        return real(self, query, params, *args, **kwargs)

    monkeypatch.setattr(psycopg.Cursor, "execute", execute)
    return seen


def _vector_reads(seen) -> list:
    return [p for q, p in seen if "c.embedding FROM document_chunk" in q]


def _text_reads(seen) -> list:
    return [q for q, _ in seen if "d.abstract" in q]


def _scores(conn) -> dict[int, float | None]:
    with conn.cursor() as cur:
        cur.execute("SELECT document_id, learned_score FROM article_scenarios WHERE scenario_id = %s", (SID,))
        return {int(d): s for d, s in cur.fetchall()}


def test_no_embedding_is_read_when_tfidf_is_chosen(seeded, statements):
    # 900 is decided and has no embedding: TF-IDF, and the others' embeddings stay unread.
    _embed(seeded, skip=(900,))
    status = learning.retrain(SID)
    assert status["trained"] and status["representation"] == "tfidf"
    assert _vector_reads(statements) == [], "the embeddings were read for a TF-IDF model"
    assert _text_reads(statements), "and the titles and abstracts were"


def test_no_abstract_is_read_when_the_embeddings_are(seeded, statements):
    _embed(seeded)
    status = learning.retrain(SID)
    assert status["trained"] and status["representation"] == "embeddings" and status["n_scored"] == 10
    assert len(_vector_reads(statements)) == 1, "the recorder sees the binary read"
    assert _text_reads(statements) == [], "the abstracts were read for an embedding model"
    scores = _scores(seeded)
    assert scores[906] > 0.5 > scores[907]


def test_too_few_decisions_read_neither(seeded, statements):
    _embed(seeded)
    with seeded.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET screening_status = NULL, reviewer_1_status = NULL,"
                    " reviewer_2_status = NULL, kappa_final_status = NULL"
                    " WHERE scenario_id = %s AND document_id IN (902, 905)", (SID,))
    status = learning.retrain(SID)
    assert status["trained"] is False and status["reason"] == "too_few_decisions"
    assert _vector_reads(statements) == [] and _text_reads(statements) == []
    assert not any("c.document_id, c.id" in q for q, _ in statements), "not even the ids of the embeddings"


def test_a_second_retraining_reads_no_vector_and_a_rewritten_one_reads_that_one(seeded, statements):
    _embed(seeded)
    first = learning.retrain(SID)
    assert first["representation"] == "embeddings" and len(_vector_reads(statements)) == 1
    before = _scores(seeded)
    statements.clear()
    learning.retrain(SID)
    assert _vector_reads(statements) == [], "the kept matrix is used, nothing is read again"
    assert _scores(seeded) == before, "and it scores exactly as the cold read did"
    # One vector written again in place, under the same chunk id, as api/sources.py does
    # when a late abstract arrives: that one is read, and only that one.
    with seeded.cursor() as cur:
        cur.execute("UPDATE document_chunk SET embedding = %s WHERE document_id = 909", (_literal([0.9, 0.2, 0.1]),))
        cur.execute("SELECT id FROM document_chunk WHERE document_id = 909")
        chunk_909 = cur.fetchone()[0]
    statements.clear()
    learning.retrain(SID)
    reads = _vector_reads(statements)
    assert len(reads) == 1 and list(reads[0][0]) == [chunk_909]
    warm = _scores(seeded)
    learning._kept.clear()
    learning.retrain(SID)
    assert _scores(seeded) == warm, "the matrix patched in place scores as a cold read"
    # A new article with its embedding: read alone as well, and scored.
    with seeded.cursor() as cur:
        cur.execute("INSERT INTO literature_document (id, title, source, abstract) VALUES (910, 't', 'pubmed', %s)",
                    (EXPOSURE,))
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) VALUES (%s, 910, 0.5)",
                    (SID,))
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type, embedding)"
                    " VALUES (910, 0, 'x', 'title_abstract', %s) RETURNING id", (_literal([1.0, 0.1, 0.0]),))
        chunk_910 = cur.fetchone()[0]
    statements.clear()
    status = learning.retrain(SID)
    assert status["n_scored"] == 11
    assert [list(p[0]) for p in _vector_reads(statements)] == [[chunk_910]]
    assert _scores(seeded)[910] > 0.5


def test_the_worker_skips_what_changed_nothing_and_retrains_what_did(seeded, statements):
    """`force=False`: the second, agreeing vote of a double-blind pair teaches nothing, so
    nothing is fitted or written; a new decision is fitted; scores erased by another write
    are written again even though no decision moved."""
    _embed(seeded)
    with seeded.cursor() as cur:                       # 906: one vote so far, already a label
        cur.execute("UPDATE article_scenarios SET reviewer_1_status = 'included'"
                    " WHERE scenario_id = %s AND document_id = 906", (SID,))
    assert learning.retrain(SID, force=False).get("skipped") is None, "nothing known yet: it trains"
    trained = _scores(seeded)
    with seeded.cursor() as cur:                       # the second reviewer agrees
        cur.execute("UPDATE article_scenarios SET reviewer_2_status = 'included', screening_status = 'included',"
                    " kappa_resolved = TRUE, kappa_final_status = 'included'"
                    " WHERE scenario_id = %s AND document_id = 906", (SID,))
    statements.clear()
    state = learning.retrain(SID, force=False)
    assert state["skipped"] is True and state["trained"] is True
    assert not any(q.lstrip().upper().startswith(("UPDATE", "INSERT")) for q, _ in statements), "nothing written"
    assert _scores(seeded) == trained
    assert learning.retrain(SID).get("skipped") is None, "the endpoint's retraining is never skipped"
    with seeded.cursor() as cur:                       # a new decision
        cur.execute("UPDATE article_scenarios SET screening_status = 'excluded'"
                    " WHERE scenario_id = %s AND document_id = 907", (SID,))
    state = learning.retrain(SID, force=False)
    assert state.get("skipped") is None and state["n_excluded"] == 4
    with seeded.cursor() as cur:                       # scores erased by another write
        cur.execute("UPDATE article_scenarios SET learned_score = NULL WHERE scenario_id = %s", (SID,))
    assert learning.retrain(SID, force=False).get("skipped") is None
    assert all(s is not None for s in _scores(seeded).values()), "written again"
    with seeded.cursor() as cur:                       # and an abstract that changes, under TF-IDF
        cur.execute("DELETE FROM document_chunk WHERE document_id = 900")
    assert learning.retrain(SID, force=False)["representation"] == "tfidf"
    assert learning.retrain(SID, force=False).get("skipped") is True
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET abstract = %s WHERE id = 909", (EXPOSURE,))
    assert learning.retrain(SID, force=False).get("skipped") is None, "a text read by TF-IDF changed"


def test_a_pgvector_column_is_read_in_binary_as_its_literal_reads(seeded):
    """Production's column is a pgvector `vector`, whose binary form the decoder reads. CI's
    Postgres has no pgvector, so this runs only where the extension is installed: the
    binary read and the text literal of the same rows must agree within 1e-6."""
    with seeded.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        if cur.fetchone() is None:
            pytest.skip("pgvector is not installed in this database")
        cur.execute("ALTER TABLE document_chunk ALTER COLUMN embedding TYPE vector(3) USING embedding::vector")
    _embed(seeded)
    from sqlalchemy import text
    with main.engine.connect() as conn:
        literal = dict(conn.execute(text("SELECT id, CAST(embedding AS text) FROM document_chunk")).all())
        got = dict(learning._read_vectors(conn, sorted(literal)))
    assert set(got) == set(literal)
    for cid, s in literal.items():
        assert got[cid].dtype == np.float32
        assert np.max(np.abs(got[cid] - np.asarray(learning.parse_vector(s)))) <= 1e-6
    status = learning.retrain(SID)
    assert status["representation"] == "embeddings" and status["n_scored"] == 10
