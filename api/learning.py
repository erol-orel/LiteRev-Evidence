"""The screening queue learns from the reviewers' decisions.

A relevance score measures how close an article is to the question. It knows nothing of
the review's own criteria: a European setting, a kind of study, a topic the question
does not name. On the ISS team's HPAI review, LiteRev's ranking needed 66% of their
1,518 records screened to meet 90% of the 73 papers they included; a classifier trained
on their own decisions needed 35%, and 28% to meet 80%.

So every decision teaches the queue. Once a scenario holds MIN_PER_CLASS included and
MIN_PER_CLASS excluded decisions, a model is trained on them and every article of the
scenario receives a `learned_score`, its score of inclusion (fitted with balanced class
weights, so it ranks well but is no calibrated probability). The double-blind queue then
follows that score (api/double_blind.py), the panel estimates how many relevant articles
are left (the scores corrected for those weights, `prior_corrected`), and the articles
the relevance score left below the threshold are listed when the model would include
them: that is how a paper the question's wording missed gets back in front of a reviewer.

What the model reads: the stored title and abstract embedding of each article
(document_chunk, `title_abstract`) when the decided articles all have one and nearly
every candidate does, else TF-IDF of the title and abstract. The model is a logistic
regression with balanced classes (scikit-learn). What decides (the label of a row, the
training, the choice of representation) is pure and tested without a database; nothing
here samples, and every article of the scenario is scored.

What it costs. A retraining used to read every embedding of the scenario as a pgvector
literal and parse it into Python floats: about 0.5 GB and 11 s on 17,000 articles, 3.6 GB
and over a minute on 112,000, after every decision (audit A3-20). Now the decisions and
the ids are read first, the representation is chosen on them, and only then is the one
it needs read: the embeddings, in binary, into a float32 matrix (`_embedding_matrix`),
or the titles and abstracts for TF-IDF, never both; either matrix is kept in memory
between two retrainings. In the background a scenario retrains at most once every
RETRAIN_MIN_INTERVAL_S, and not at all when nothing it reads has changed since the
scores it wrote.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, HTTPException, Response
from sqlalchemy import text

from .core import app, engine, logger, public_base_url, require_api_key
from .exports import ARTICLE_ID_COLUMN, article_ref
from .scenario_store import (_get_scenario_threshold, _get_user_scenario_or_404,
                             has_abstract_sql, relevant_gate_sql, screening_status_sql)

#: Decisions of each kind before the first model is trained. Below that, the queue keeps
#: the relevance order and the panel says what it waits for.
MIN_PER_CLASS = 3
#: Share of the candidates that must carry an embedding for the model to read embeddings
#: rather than TF-IDF: an article without one would receive no score and sink to the end.
EMBED_COVERAGE_MIN = 0.95
#: TF-IDF vocabulary cap: unigrams and bigrams of titles and abstracts.
TFIDF_MAX_FEATURES = 60_000
#: Below-threshold articles the model would include: listed to the reviewers, this many.
#: The card on screen shows five of them and the count said ninety-seven, so there was no
#: way to see the rest: a caller asks for more with `limit`, and the export takes them all.
SUGGESTED_LIMIT = 10
SUGGESTED_LIMIT_MAX = 2000
#: A below-threshold article is a suggestion from this score up. One number, used by the
#: list that counts them and by the screening queue that now carries them.
SUGGEST_MIN_SCORE = 0.5
#: How many suggestions the screening queue admits beside the relevant subset. A margin on
#: the review, not a second review: the model offers 97 suggestions on one HPAI corpus and
#: 1,442 on another, and a queue of 1,442 articles the search did not retain is a different
#: piece of work, which a reviewer must choose rather than inherit. The rest stay in the
#: export, which takes them all.
SUGGESTED_IN_QUEUE = 200
#: Cross-validated AUC is reported from this many decisions of each kind: fewer folds
#: would say little.
CV_MIN_PER_CLASS = 10
#: A scenario retrains in the background at most once in this many seconds. Two reviewers
#: deciding every few seconds each asked for a full retraining; the decisions that land
#: within the interval are taken together by the run that starts when it ends.
RETRAIN_MIN_INTERVAL_S = 30.0
#: Matrices kept between two retrainings (embeddings, or TF-IDF), all scenarios together:
#: the embeddings of 17,000 articles are 104 MB of float32, so two such scenarios fit. A
#: matrix larger than the whole budget (112,000 articles: 690 MB) is not kept, and is read
#: again at each retraining.
MATRIX_CACHE_MAX_BYTES = 256 * 1024 * 1024
#: A kept matrix, and what a scenario was last trained on, are forgotten after this long
#: without a retraining: a review left for the day does not hold memory until the restart.
MATRIX_CACHE_IDLE_S = 30 * 60
#: Vectors read per query when they are not kept: one query per thousand, so what the
#: driver returns for a large scenario (700 MB on 112,000 articles) never sits in memory
#: beside the matrix, only one batch of it.
VECTOR_BATCH = 1000
#: Rows scored per call to the model: its coefficients are float64, so each float32 batch
#: it scores is copied to float64 first, which for the whole matrix of a large scenario
#: would be a second copy twice its size.
PREDICT_BATCH = 4096

DECIDED = ("included", "excluded")


def _ensure_learning_tables() -> None:
    """The learned score lives on the link (article_scenarios), next to the two scores the
    queue already reads; the model's state in a small table of its own."""
    from .schema_boot import _exec_ddl_isolated
    _exec_ddl_isolated([
        "ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS learned_score DOUBLE PRECISION",
        """CREATE TABLE IF NOT EXISTS scenario_learning (
               scenario_id VARCHAR(80) PRIMARY KEY,
               status      JSONB NOT NULL,
               updated_at  TIMESTAMP DEFAULT NOW()
           )""",
    ], "_ensure_learning_tables")


try:
    _ensure_learning_tables()
except Exception as _e:  # pragma: no cover - a database without the base tables
    logger.warning(f"_ensure_learning_tables: {_e}")


# ── Pure: what a row teaches, which representation, the training ─────────────
def decision_label(screening_status: str | None, reviewer_1_status: str | None,
                   reviewer_2_status: str | None, kappa_final_status: str | None) -> int | None:
    """1 for an article the review includes, 0 for one it excludes, None when nothing has
    been decided. The review's own status wins (a decision by hand, an agreement, an
    arbitration); failing that a single reviewer's vote counts, since a vote is a
    decision in progress; two votes that disagree teach nothing until arbitrated."""
    for s in (screening_status, kappa_final_status):
        if s in DECIDED:
            return 1 if s == "included" else 0
    votes = [v for v in (reviewer_1_status, reviewer_2_status) if v in DECIDED]
    if not votes or len(set(votes)) > 1:
        return None
    return 1 if votes[0] == "included" else 0


def choose_representation(n_labelled: int, n_labelled_embedded: int,
                          n_candidates: int, n_candidates_embedded: int) -> str:
    """"embeddings" when every decided article has one and at least EMBED_COVERAGE_MIN of
    the candidates do, else "tfidf"."""
    if n_labelled and n_labelled_embedded == n_labelled and n_candidates \
            and n_candidates_embedded >= EMBED_COVERAGE_MIN * n_candidates:
        return "embeddings"
    return "tfidf"


def prior_ratio(n_included: int, n_excluded: int) -> float:
    """The odds factor that takes a balanced-weight score back to the decisions' own rate of
    inclusion: n_included / n_excluded (1.0 when either is zero)."""
    return n_included / n_excluded if n_included > 0 and n_excluded > 0 else 1.0


def prior_corrected(p: float, n_included: int, n_excluded: int) -> float:
    """A `learned_score` corrected for the balanced class weights it was fitted with.

    `class_weight="balanced"` fits as if included and excluded decisions were equally many,
    which multiplies the odds of inclusion by n_excluded / n_included: the ranking is the
    same, but a score is no probability, and their sum over hundreds of undecided articles
    overstated, several-fold on a review with few inclusions, how many relevant ones are
    left. Multiplying the odds back by n_included / n_excluded is the usual prior correction.
    It assumes the decided articles include at the rate the undecided ones would, which a
    queue that serves the likeliest first does not quite keep: the sum it gives
    (`expected_relevant_left`) is an estimate, and is said as one. `learning_summary` does
    the same sum in SQL."""
    r = prior_ratio(n_included, n_excluded)
    return p * r / (p * r + 1.0 - p)


def enough_to_train(n_included: int, n_excluded: int) -> bool:
    return n_included >= MIN_PER_CLASS and n_excluded >= MIN_PER_CLASS


def train_scores(x_labelled, y, x_all, *, sparse: bool) -> tuple[list[float], float | None]:
    """The probability of inclusion of every row of `x_all`, from a logistic regression
    fitted on the labelled rows, and the cross-validated AUC when there are enough
    decisions of each kind to measure it (else None). Regularisation differs by
    representation: a sparse TF-IDF needs less of it than a dense embedding."""
    import numpy as np
    from sklearn.linear_model import LogisticRegression

    y = np.asarray(y, dtype=int)
    model = LogisticRegression(class_weight="balanced", C=4.0 if sparse else 1.0, max_iter=3000)
    auc = None
    n_min = int(min((y == 1).sum(), (y == 0).sum()))
    if n_min >= CV_MIN_PER_CLASS:
        from sklearn.model_selection import StratifiedKFold, cross_val_score
        folds = StratifiedKFold(n_splits=min(5, n_min), shuffle=True, random_state=0)
        try:
            auc = float(np.mean(cross_val_score(model, x_labelled, y, cv=folds, scoring="roc_auc")))
        except Exception as e:  # pragma: no cover - a degenerate fold
            logger.warning(f"learned ranking: cross-validation skipped ({e})")
    model.fit(x_labelled, y)
    n = x_all.shape[0] if hasattr(x_all, "shape") else len(x_all)
    scores: list[float] = []
    for i in range(0, n, PREDICT_BATCH):
        scores.extend(float(p) for p in model.predict_proba(x_all[i:i + PREDICT_BATCH])[:, 1])
    return scores, auc


def parse_vector(s: str) -> list[float]:
    """A pgvector literal, "[0.1,0.2,...]", as floats."""
    return [float(v) for v in s.strip()[1:-1].split(",") if v]


def parse_vector_f32(s: str):
    """The same literal as a float32 array, parsed in C. `parse_vector` builds a Python float
    per value, about 32 bytes each and 1,536 per article: on 17,000 articles that list was
    most of the memory and the time of a retraining (audit A3-20). A stored embedding is a
    float4, so float32 holds it exactly; a literal it cannot read to the end is an error,
    never a shorter vector."""
    import numpy as np
    body = s.strip()[1:-1]
    if not body.strip():
        return np.empty(0, dtype=np.float32)
    v = np.fromstring(body, sep=",", dtype=np.float32)
    if v.size != body.count(",") + 1:
        raise ValueError(f"unreadable vector literal ({v.size} of {body.count(',') + 1} values)")
    return v


def decode_vector(v):
    """A stored embedding as the driver returns it in binary, as a float32 array:
    pgvector's own form (bytes: the dimension and an unused field, two big-endian int16,
    then the values, big-endian float4), the literal of a text column, or an array when a
    pgvector adapter is registered on the connection."""
    import numpy as np
    if isinstance(v, str):
        return parse_vector_f32(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        dim = int.from_bytes(bytes(v[:2]), "big")
        if len(v) != 4 + 4 * dim:
            raise ValueError(f"unreadable binary vector ({len(v)} bytes for {dim} values)")
        return np.frombuffer(v, dtype=">f4", count=dim, offset=4).astype(np.float32)
    return np.asarray(v, dtype=np.float32)


# ── Reading the scenario ─────────────────────────────────────────────────────
def _candidates(conn, scenario_id: str) -> list[dict]:
    """Every article of the scenario, with what decides its label and the score it holds
    now. No title and no abstract: only the TF-IDF branch reads them (`_texts`).

    An exclusion by a bulk rule (no abstract, a language: api/bulk_screening.py) teaches
    nothing: it says what a record lacks, not whether a reviewer judged it relevant, and a
    hundred thousand of them would drown the decisions the model learns from."""
    return [dict(r) for r in conn.execute(text("""
        SELECT ars.document_id AS id,
               CASE WHEN ars.screening_batch_id IS NULL THEN ars.screening_status END
                   AS screening_status, ars.reviewer_1_status, ars.reviewer_2_status,
               ars.kappa_final_status, ars.learned_score
        FROM article_scenarios ars
        JOIN literature_document d ON d.id = ars.document_id
        WHERE ars.scenario_id = :sid AND d.is_duplicate IS NOT TRUE
        ORDER BY ars.document_id
    """), {"sid": scenario_id}).mappings().all()]


def _texts(conn, scenario_id: str) -> dict[int, tuple[str, str]]:
    """Title and abstract of every article of the scenario, for TF-IDF and nothing else."""
    return {int(i): (t or "", a or "") for i, t, a in conn.execute(text("""
        SELECT d.id, d.title, d.abstract
        FROM article_scenarios ars
        JOIN literature_document d ON d.id = ars.document_id
        WHERE ars.scenario_id = :sid AND d.is_duplicate IS NOT TRUE
    """), {"sid": scenario_id}).all()}


def _embedded(conn, scenario_id: str):
    """(document, chunk, row version) of the title and abstract embedding of each article
    of the scenario that has one, by document: ids only, under a megabyte where the
    vectors are a hundred, and enough to choose the representation. The row version
    (`xmin`) changes with every write of the row: a chunk whose abstract arrives late has
    its embedding emptied and written again under the same id (api/sources.py), and a
    kept vector must not outlive that."""
    import numpy as np
    rows = conn.execute(text("""
        SELECT DISTINCT ON (c.document_id) c.document_id, c.id, CAST(CAST(c.xmin AS text) AS bigint)
        FROM document_chunk c
        JOIN article_scenarios ars ON ars.document_id = c.document_id AND ars.scenario_id = :sid
        JOIN literature_document d ON d.id = c.document_id
        WHERE c.chunk_type = 'title_abstract' AND c.embedding IS NOT NULL
          AND d.is_duplicate IS NOT TRUE
        ORDER BY c.document_id, c.id
    """), {"sid": scenario_id}).all()
    # Plain tuples: numpy walks SQLAlchemy's Row objects fifty times slower.
    return np.asarray([tuple(r) for r in rows], dtype=np.int64).reshape(-1, 3)


def _read_vectors(conn, chunk_ids: list[int]):
    """(chunk, float32 vector) for these chunks, VECTOR_BATCH per query. A chunk whose
    embedding was emptied since its id was read is not returned.

    Read in binary, on the driver's own cursor (SQLAlchemy's text() has no binary mode):
    pgvector sends its four bytes per value as they are stored, where the text literal
    cost the server a decimal formatting of every value and the client a parsing of it,
    about 19 bytes a value. On 17,000 articles: 105 MB in 0.5 s, against 330 MB in 3.5 s.
    The same query reads a text column (CI's Postgres has no pgvector) as its literal."""
    cur = conn.connection.driver_connection.cursor(binary=True)
    try:
        for i in range(0, len(chunk_ids), VECTOR_BATCH):
            cur.execute("SELECT c.id, c.embedding FROM document_chunk c"
                        " WHERE c.id = ANY(CAST(%s AS bigint[])) AND c.embedding IS NOT NULL",
                        ([int(c) for c in chunk_ids[i:i + VECTOR_BATCH]],))
            for cid, emb in cur.fetchall():
                yield int(cid), decode_vector(emb)
    finally:
        cur.close()


# What a scenario's retraining keeps in memory: the matrix it last read or built (`_kept`:
# its embeddings, or the TF-IDF of its titles and abstracts), and the fingerprints of what
# it was last trained on and of the scores it wrote (`_trained`). Both are forgotten after
# MATRIX_CACHE_IDLE_S without a retraining.
class _Kept:
    __slots__ = ("keys", "nbytes", "used", "x")

    def __init__(self, keys, x, used: float) -> None:
        self.keys, self.x, self.used = keys, x, used
        # A TF-IDF matrix is sparse: its size is that of its three arrays.
        self.nbytes = (x.nbytes if hasattr(x, "nbytes")
                       else sum(a.nbytes for a in (x.data, x.indices, x.indptr)))


_kept: dict[str, _Kept] = {}
_trained: dict[str, tuple[str, str, float]] = {}
_kept_lock = threading.Lock()


def _forget_idle(now: float) -> None:
    """Under `_kept_lock`."""
    for sid in [s for s, k in _kept.items() if now - k.used > MATRIX_CACHE_IDLE_S]:
        del _kept[sid]
    for sid in [s for s, t in _trained.items() if now - t[2] > MATRIX_CACHE_IDLE_S]:
        del _trained[sid]


def _kept_matrix(scenario_id: str, now: float) -> _Kept | None:
    with _kept_lock:
        _forget_idle(now)
        return _kept.get(scenario_id)


def _keep(scenario_id: str, keys, x, now: float) -> None:
    """Keep this matrix for the scenario in place of the one it had, then forget the least
    recently used of the others until they all fit in MATRIX_CACHE_MAX_BYTES. A matrix
    that does not fit alone is not kept."""
    entry = _Kept(keys, x, now)
    with _kept_lock:
        _kept.pop(scenario_id, None)
        if entry.nbytes > MATRIX_CACHE_MAX_BYTES:
            return
        _kept[scenario_id] = entry
        total = sum(k.nbytes for k in _kept.values())
        for sid in sorted(_kept, key=lambda s: _kept[s].used):
            if total <= MATRIX_CACHE_MAX_BYTES:
                break
            if sid != scenario_id:
                total -= _kept.pop(sid).nbytes


def _embedding_matrix(conn, scenario_id: str, keys):
    """The float32 matrix of the embeddings named by `keys` (from `_embedded`), one row per
    key in their order, and the keys of the rows it holds (a vector emptied in the
    meantime has none).

    Kept per scenario between two retrainings, and checked against the keys at each one:
    a kept row whose chunk and row version are unchanged is copied, and only the others
    are read. A decision reads no vector; a search that adds two hundred articles reads
    two hundred. The keys decide, not `corpus_moved_at`, which the plan named: that date
    moves when an article crosses the relevance gate, so with nearly every exclusion, and
    not when an article arrives below the gate or a vector is written again, while the
    model scores the articles on both sides of the gate."""
    import numpy as np
    now = time.monotonic()
    kept = _kept_matrix(scenario_id, now)
    if kept is not None and not isinstance(kept.keys, np.ndarray):
        kept = None                                     # a TF-IDF matrix: nothing to reuse
    if kept is not None and np.array_equal(kept.keys, keys):
        kept.used = now
        return kept.keys, kept.x
    n = len(keys)
    x = None
    filled = np.zeros(n, dtype=bool)
    missing = list(range(n))
    if kept is not None and len(kept.keys):
        held = {(c, v): i for i, (c, v) in enumerate(kept.keys[:, 1:].tolist())}
        old, new, missing = [], [], []
        for j, (c, v) in enumerate(keys[:, 1:].tolist()):
            i = held.get((c, v))
            if i is None:
                missing.append(j)
            else:
                old.append(i)
                new.append(j)
        if new:
            x = np.empty((n, kept.x.shape[1]), dtype=np.float32)
            x[new] = kept.x[old]
            filled[new] = True
    row_of = {int(keys[j, 1]): j for j in missing}
    for cid, vec in _read_vectors(conn, list(row_of)):
        if x is None:
            x = np.empty((n, vec.size), dtype=np.float32)
        # A vector of another width fails here, as the ragged list of lists did before.
        x[row_of[cid]] = vec
        filled[row_of[cid]] = True
    if x is None:
        x = np.empty((0, 0), dtype=np.float32)
        keys = keys[:0]
    elif not filled.all():
        keys, x = keys[filled], x[filled]
    x.flags.writeable = False
    _keep(scenario_id, keys, x, now)
    return keys, x


def _tfidf_matrix(scenario_id: str, key: str, docs: list[str]):
    """The TF-IDF of these texts, kept like the embedding matrix under `key`, the
    fingerprint of the ids and the texts it is built from. The vectorizer reads the texts
    and nothing else, so a decision changes nothing of it, and on 17,000 abstracts it was
    18 s of a 30 s retraining."""
    now = time.monotonic()
    kept = _kept_matrix(scenario_id, now)
    if kept is not None and isinstance(kept.keys, str) and kept.keys == key:
        kept.used = now
        return kept.x
    from sklearn.feature_extraction.text import TfidfVectorizer
    vec = TfidfVectorizer(ngram_range=(1, 2), min_df=2, sublinear_tf=True, stop_words="english",
                          max_features=TFIDF_MAX_FEATURES)
    x = vec.fit_transform(docs)
    _keep(scenario_id, key, x, now)
    return x


def _digest(*parts) -> str:
    h = hashlib.sha1()
    for p in parts:
        h.update(p if isinstance(p, bytes) else str(p).encode("utf-8", "surrogatepass"))
        h.update(b"\x00")
    return h.hexdigest()


def _scores_digest(ids: list[int], scores: list) -> str:
    """The learned scores of these articles as they stand (None for no score). Compared with
    the ones this process wrote, so a skipped retraining never leaves scores another write
    erased (a link rebuilt carries none)."""
    import numpy as np
    return _digest(np.asarray(ids, dtype=np.int64).tobytes(),
                   np.asarray([np.nan if s is None else float(s) for s in scores], dtype=np.float64).tobytes())


def _write_scores(conn, scenario_id: str, ids: list[int], scores: list[float]) -> None:
    conn.execute(text("UPDATE article_scenarios SET learned_score = NULL WHERE scenario_id = :sid"),
                 {"sid": scenario_id})
    if ids:
        conn.execute(text("""
            UPDATE article_scenarios a
            SET learned_score = s.score
            FROM unnest(CAST(:ids AS bigint[]), CAST(:scores AS double precision[])) AS s(document_id, score)
            WHERE a.scenario_id = :sid AND a.document_id = s.document_id
        """), {"sid": scenario_id, "ids": list(ids), "scores": list(scores)})


def _write_status(conn, scenario_id: str, status: dict) -> None:
    conn.execute(text("""
        INSERT INTO scenario_learning (scenario_id, status, updated_at)
        VALUES (:sid, CAST(:status AS jsonb), NOW())
        ON CONFLICT (scenario_id) DO UPDATE SET status = EXCLUDED.status, updated_at = NOW()
    """), {"sid": scenario_id, "status": json.dumps(status)})


def status_row(scenario_id: str, conn=None) -> dict | None:
    """The model's state as last written, or None when nothing was ever trained."""
    sql = text("SELECT status FROM scenario_learning WHERE scenario_id = :sid")
    if conn is not None:
        row = conn.execute(sql, {"sid": scenario_id}).first()
    else:
        with engine.connect() as c:
            row = c.execute(sql, {"sid": scenario_id}).first()
    return dict(row[0]) if row and row[0] else None


# ── Training ─────────────────────────────────────────────────────────────────
def retrain(scenario_id: str, *, force: bool = True) -> dict[str, Any]:
    """Train on the scenario's decisions and score every article of it. Returns the
    state written, which the panel reads. Too few decisions: the scores are cleared, so
    the queue falls back to the relevance order, and the state says what it waits for.

    The decisions and the ids are read first; then the representation is chosen, and only
    what it reads is read: the embeddings (`_embedding_matrix`) or the titles and
    abstracts, never both, and neither with too few decisions.

    `force=False`, the background worker: nothing is trained or written when the
    decisions, the articles, what the model reads of them and the scores in place are all
    as this process last left them (the second, agreeing vote of a double-blind pair
    teaches nothing new). The state then comes back with `skipped`."""
    import numpy as np
    t0 = time.perf_counter()
    with engine.connect() as conn:
        cands = _candidates(conn, scenario_id)
        labels = {c["id"]: decision_label(c["screening_status"], c["reviewer_1_status"],
                                          c["reviewer_2_status"], c["kappa_final_status"]) for c in cands}
        labelled = [c for c in cands if labels[c["id"]] is not None]
        n_inc = sum(1 for c in labelled if labels[c["id"]] == 1)
        n_exc = len(labelled) - n_inc
        ids = [c["id"] for c in cands]
        rep, keys, texts, text_key = None, None, None, ""
        if enough_to_train(n_inc, n_exc):
            keys = _embedded(conn, scenario_id)
            embedded = set(keys[:, 0].tolist())
            rep = choose_representation(len(labelled), sum(1 for c in labelled if c["id"] in embedded),
                                        len(cands), sum(1 for c in cands if c["id"] in embedded))
            if rep == "tfidf":
                texts = _texts(conn, scenario_id)
                text_key = _digest(np.asarray(ids, dtype=np.int64).tobytes(),
                                   "\x01".join(f"{t}\x00{a}" for t, a in (texts.get(i, ("", "")) for i in ids)))
        inputs = _digest(np.asarray(ids, dtype=np.int64).tobytes(),
                         np.asarray([-1 if labels[i] is None else labels[i] for i in ids], dtype=np.int8).tobytes(),
                         rep or "", keys.tobytes() if rep == "embeddings" else b"", text_key)
        if not force:
            held = _scores_digest(ids, [c["learned_score"] for c in cands])
            with _kept_lock:
                _forget_idle(time.monotonic())
                last = _trained.get(scenario_id)
            if last is not None and last[:2] == (inputs, held):
                return {**(status_row(scenario_id, conn) or {}), "skipped": True}
        if rep == "embeddings":
            keys, x = _embedding_matrix(conn, scenario_id, keys)
    status: dict[str, Any] = {"trained": False, "n_included": n_inc, "n_excluded": n_exc,
                              "n_candidates": len(cands), "min_per_class": MIN_PER_CLASS,
                              "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if rep is None:
        status["reason"] = "too_few_decisions"
        with engine.begin() as conn:
            _write_scores(conn, scenario_id, [], [])
            _write_status(conn, scenario_id, status)
        with _kept_lock:
            _trained[scenario_id] = (inputs, _scores_digest(ids, [None] * len(ids)), time.monotonic())
        return status

    if rep == "embeddings":
        row_of = {d: i for i, d in enumerate(keys[:, 0].tolist())}
        scored = [c for c in cands if c["id"] in row_of]
        # The rows are the scored articles, in their order, so the kept matrix is scored as
        # it is, without a copy; only a link removed between the two reads makes it pick.
        x_all = x if len(scored) == len(keys) else x[[row_of[c["id"]] for c in scored]]
        labelled = [c for c in labelled if c["id"] in row_of]
        # The decided rows in float64, as they were fitted before: scikit-learn fits float32
        # in float32. A few thousand rows; the matrix itself stays float32.
        x_lab = np.asarray(x[[row_of[c["id"]] for c in labelled]], dtype=np.float64)
        sparse = False
    else:
        txt = {c["id"]: texts.get(c["id"], ("", "")) for c in cands}
        scored = [c for c in cands if (txt[c["id"]][0] + txt[c["id"]][1]).strip()]
        x_all = _tfidf_matrix(scenario_id, text_key,
                              [f"{txt[c['id']][0]}. {txt[c['id']][1]}" for c in scored])
        pos = {c["id"]: i for i, c in enumerate(scored)}
        labelled = [c for c in labelled if c["id"] in pos]
        x_lab = x_all[[pos[c["id"]] for c in labelled]]
        sparse = True
    y = [labels[c["id"]] for c in labelled]
    scores, auc = train_scores(x_lab, y, x_all, sparse=sparse)
    status.update({"trained": True, "representation": rep, "n_scored": len(scored),
                   "cv_auc": None if auc is None else round(auc, 3),
                   "fit_seconds": round(time.perf_counter() - t0, 2)})
    scored_ids = [c["id"] for c in scored]
    with engine.begin() as conn:
        _write_scores(conn, scenario_id, scored_ids, scores)
        _write_status(conn, scenario_id, status)
    by_id = dict(zip(scored_ids, scores, strict=True))
    with _kept_lock:
        _trained[scenario_id] = (inputs, _scores_digest(ids, [by_id.get(i) for i in ids]), time.monotonic())
    logger.info(f"learned ranking {scenario_id}: {n_inc} included, {n_exc} excluded, {len(scored)} scored "
                f"({rep}) in {status['fit_seconds']} s")
    return status


# One retraining in flight per scenario, at most one start per RETRAIN_MIN_INTERVAL_S: a
# decision that lands while one runs, or sooner than that after the last start, makes it
# run once more when the interval is over, never N times.
_lock = threading.Lock()
_running: set[str] = set()
_again: set[str] = set()
_last_start: dict[str, float] = {}


def _worker(scenario_id: str) -> None:
    while True:
        with _lock:
            wait = _last_start.get(scenario_id, float("-inf")) + RETRAIN_MIN_INTERVAL_S - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        with _lock:
            # Every decision written so far is read by the run that starts now.
            _again.discard(scenario_id)
            _last_start[scenario_id] = time.monotonic()
        try:
            retrain(scenario_id, force=False)
        except Exception as e:
            logger.warning(f"learned ranking {scenario_id}: {e}")
        with _lock:
            if scenario_id in _again:
                continue
            _running.discard(scenario_id)
            return


def schedule_retrain(scenario_id: str) -> bool:
    """Retrain in the background once the caller's transaction is committed: at once when
    the scenario's last retraining started RETRAIN_MIN_INTERVAL_S ago or more, else when
    that interval is over. Returns whether a thread was started (False: one is running or
    waiting, and will run again)."""
    with _lock:
        now = time.monotonic()
        for sid in [s for s, t in _last_start.items() if now - t >= RETRAIN_MIN_INTERVAL_S and s not in _running]:
            del _last_start[sid]
        if scenario_id in _running:
            _again.add(scenario_id)
            return False
        _running.add(scenario_id)
    threading.Thread(target=_worker, args=(scenario_id,), daemon=True).start()
    return True


# ── What the panel reads ─────────────────────────────────────────────────────
def learning_summary(scenario_id: str, conn=None, suggested_limit: int | None = None) -> dict[str, Any]:
    """The model's state plus what it says of the work left: the undecided articles of
    the relevant set, an estimate of how many of them would be included (the sum of their
    scores corrected for the balanced class weights, `prior_corrected`), and the undecided
    articles below the threshold the model would include, listed first."""
    own = conn is None
    conn = conn or engine.connect()
    try:
        status = status_row(scenario_id, conn) or {"trained": False, "n_included": 0, "n_excluded": 0,
                                                     "min_per_class": MIN_PER_CLASS}
        thr = _get_scenario_threshold(scenario_id)
        ratio = prior_ratio(int(status.get("n_included") or 0), int(status.get("n_excluded") or 0))
        undecided = (f"({screening_status_sql('d', 'ars')} IS DISTINCT FROM 'included'"
                     f" AND {screening_status_sql('d', 'ars')} IS DISTINCT FROM 'excluded'"
                     " AND ars.reviewer_1_status IS NULL AND ars.reviewer_2_status IS NULL"
                     " AND ars.kappa_final_status IS NULL)")
        gate = relevant_gate_sql("d", "ars", ":thr")
        # `IS NOT TRUE`, never `NOT (...)`: the gate reads the screening status, NULL for
        # an article nobody judged, and NOT of a NULL counts nothing.
        row = conn.execute(text(f"""
            SELECT COUNT(*) FILTER (WHERE {undecided} AND {gate}) AS remaining_relevant,
                   -- prior_corrected(), summed: a balanced-weight score is no probability.
                   SUM(ars.learned_score * :ratio
                       / (ars.learned_score * :ratio + 1.0 - ars.learned_score))
                       FILTER (WHERE {undecided} AND {gate}) AS expected_left,
                   -- Les deux côtés du seuil comptés de la même manière, ce qui manquait :
                   -- on savait combien d'articles SOUS le seuil le modèle garderait, et
                   -- rien de ce qu'il pense des articles AU-DESSUS, où se fait le travail.
                   COUNT(*) FILTER (WHERE {undecided} AND {gate}
                                      AND ars.learned_score >= :smin) AS above_suggested,
                   COUNT(*) FILTER (WHERE {undecided} AND {gate}
                                      AND ars.learned_score < :smin) AS above_rejected,
                   COUNT(*) FILTER (WHERE {undecided} AND ({gate}) IS NOT TRUE AND {has_abstract_sql('d')}
                                      AND ars.learned_score >= :smin) AS below_suggested
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND d.is_duplicate IS NOT TRUE
        """), {"sid": scenario_id, "thr": thr, "smin": SUGGEST_MIN_SCORE,
               "ratio": ratio}).mappings().first() or {}
        suggested = []
        if status.get("trained"):
            suggested = [dict(r) for r in conn.execute(text(f"""
                SELECT ars.document_id AS id, d.title, d.year, ars.learned_score, ars.similarity_score
                FROM article_scenarios ars
                JOIN literature_document d ON d.id = ars.document_id
                WHERE ars.scenario_id = :sid AND d.is_duplicate IS NOT TRUE
                  AND {undecided} AND ({gate}) IS NOT TRUE AND {has_abstract_sql('d')}
                  AND ars.learned_score >= :smin
                ORDER BY ars.learned_score DESC, ars.document_id
                LIMIT :lim
            """), {"sid": scenario_id, "thr": thr, "smin": SUGGEST_MIN_SCORE,
                   "lim": max(1, min(int(suggested_limit or SUGGESTED_LIMIT), SUGGESTED_LIMIT_MAX))}
            ).mappings().all()]
    finally:
        if own:
            conn.close()
    expected = row.get("expected_left")
    return {
        **status,
        "scenario_id": scenario_id,
        "remaining_relevant": int(row.get("remaining_relevant") or 0),
        "expected_relevant_left": None if expected is None else round(float(expected), 1),
        # An estimate: the scores corrected for the balanced class weights, summed.
        "expected_relevant_left_basis": "estimate_prior_corrected",
        # Au-dessus du seuil, ce que le modèle garderait et ce qu'il écarterait : un
        # relecteur qui a déjà jugé quelques centaines d'articles veut savoir ce qui
        # l'attend dans la file, pas seulement ce que le seuil a laissé dehors.
        "above_threshold_suggested": int(row.get("above_suggested") or 0),
        "above_threshold_rejected": int(row.get("above_rejected") or 0),
        "below_threshold_suggested": int(row.get("below_suggested") or 0),
        "suggested": suggested,
    }


@app.get("/user-scenarios/{scenario_id}/learned-ranking")
def get_learned_ranking(scenario_id: str, limit: int | None = None) -> dict[str, Any]:
    """The state of the model trained on this scenario's decisions, and what it expects.

    `limit` asks for more of the below-threshold suggestions than the card shows. The
    count has always been there; the list stopped at ten, so the other suggestions could
    be counted and never read."""
    _get_user_scenario_or_404(scenario_id)
    return learning_summary(scenario_id, suggested_limit=limit)


def learned_ranking_rows(scenario_id: str, conn: Any = None) -> list[dict[str, Any]]:
    """Every article left to screen, in the model's order, both sides of the threshold.

    The export used to carry the below-threshold suggestions alone, which is the smaller
    half of the question: a reviewer works through the articles above the threshold too,
    and the model has an opinion on each of them. One ranking, with the side of the
    threshold written on every row, so the file answers "what should I read next" without
    the reader having to join two lists."""
    own = conn is None
    conn = conn or engine.connect()
    try:
        thr = _get_scenario_threshold(scenario_id)
        undecided = (f"({screening_status_sql('d', 'ars')} IS DISTINCT FROM 'included'"
                     f" AND {screening_status_sql('d', 'ars')} IS DISTINCT FROM 'excluded'"
                     " AND ars.reviewer_1_status IS NULL AND ars.reviewer_2_status IS NULL"
                     " AND ars.kappa_final_status IS NULL)")
        gate = relevant_gate_sql("d", "ars", ":thr")
        return [dict(r) for r in conn.execute(text(f"""
            SELECT ars.document_id AS id, d.title, d.year, d.journal, d.doi,
                   ars.learned_score, ars.similarity_score, ars.rerank_score,
                   ({gate}) AS above_threshold
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND d.is_duplicate IS NOT TRUE
              AND {undecided} AND ars.learned_score IS NOT NULL
            ORDER BY ars.learned_score DESC, ars.document_id
        """), {"sid": scenario_id, "thr": thr}).mappings().all()]
    finally:
        if own:
            conn.close()


@app.get("/user-scenarios/{scenario_id}/learned-ranking/export")
def export_learned_suggestions(scenario_id: str) -> Response:
    """Everything left to screen, in the model's order, as a CSV.

    Ordered as the model ranks them, with the two scores beside each other so a reviewer
    sees what the similarity order missed, and the side of the threshold on every row.
    Opened in Excel, hence the BOM, as the other exports of this project."""
    import csv
    import io
    row = _get_user_scenario_or_404(scenario_id)
    state = learning_summary(scenario_id, suggested_limit=1)
    rows = learned_ranking_rows(scenario_id)
    site = public_base_url()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([f"# Scenario: {row['name']} ({scenario_id})"])
    w.writerow([f"# The {len(rows)} articles left to screen, in the order of a model trained on"
                f" {state.get('n_included', 0)} included and {state.get('n_excluded', 0)}"
                f" excluded decisions. Cross-validated AUC {state.get('cv_auc')}."
                f" learned_score is the probability that this review would include the article;"
                f" above_threshold says which side of the relevance threshold it sits on."])
    # The ID column of every LiteRev export, first: the screen shows it beside each article.
    w.writerow([ARTICLE_ID_COLUMN, "rank", "title", "year", "journal", "doi", "learned_score",
                "similarity_score", "rerank_score", "above_threshold", "url"])
    for i, s in enumerate(rows, start=1):
        w.writerow([article_ref(s.get("id")), i, s.get("title"), s.get("year"), s.get("journal"), s.get("doi"),
                    f"{float(s['learned_score']):.4f}" if s.get("learned_score") is not None else "",
                    f"{float(s['similarity_score']):.4f}" if s.get("similarity_score") is not None else "",
                    f"{float(s['rerank_score']):.4f}" if s.get("rerank_score") is not None else "",
                    "yes" if s.get("above_threshold") else "no",
                    f"{site}/scenarios/{scenario_id}?article={s.get('id')}"])
    return Response(content=buf.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition":
                             f'attachment; filename="learned_ranking_{scenario_id}.csv"'})


@app.post("/user-scenarios/{scenario_id}/learned-ranking/retrain")
def retrain_learned_ranking(scenario_id: str, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Train now, in the request, and return the state: for a review whose decisions
    were made before this feature existed, or imported."""
    _get_user_scenario_or_404(scenario_id)
    try:
        retrain(scenario_id)
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"learned ranking: {e}") from e
    return learning_summary(scenario_id)
