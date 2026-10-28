"""Il n'y a qu'UN ordre de pertinence, et l'export le partage avec l'écran.

Il y en avait trois, pour la même question :

  - l'onglet Corpus triait par « au-dessus du seuil, puis reranké, puis rerank, puis
    similarité, puis année, puis citations, puis titre » ;
  - l'export relisait « inclus à la main, puis similarité, puis citations, puis id »,
    sous une docstring promettant « le même ensemble et le même ordre que l'onglet
    Corpus » ;
  - l'export par identifiants (un cluster, un concept, une réponse du RAG) en avait un
    troisième, « inclus, puis COALESCE(rerank, similarité) ».

Un relecteur qui compare son écran au fichier qu'il vient de télécharger ne retrouvait
pas ses dix premiers articles, et rien ne lui disait pourquoi.
"""
import pathlib
import re

import pytest

pytest.importorskip("fastapi")

from api import relevance as R  # noqa: E402
from api.scenario_store import relevance_order_sql  # noqa: E402

API = pathlib.Path(__file__).resolve().parent.parent / "api"


@pytest.fixture
def cross_encoder_on(monkeypatch):
    """Le cross-encoder allumé, pour les cas qui portent sur SON rang dans l'ordre.

    Il est éteint par défaut (`tests/test_the_cross_encoder_is_off_and_spends_nothing.py`)
    et l'ordre cesse alors de le lire. L'unicité de l'ordre, elle, ne dépend pas de
    l'interrupteur : c'est ce que ce fichier vérifie, dans les deux états."""
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", True)


def test_the_order_is_a_pure_function_of_its_aliases():
    sql = relevance_order_sql("d", "ars")
    assert "ars.similarity_score DESC NULLS LAST" in sql
    assert "d.citation_count DESC NULLS LAST" in sql
    assert sql.endswith("d.id")
    other = relevance_order_sql("ld", "asn")
    assert "ld." in other and "asn." in other
    assert " d." not in other and "ars." not in other


def test_the_rerank_takes_its_rank_only_while_it_runs(cross_encoder_on):
    """Allumé, le rerank passe avant le cosinus ; éteint, l'ordre ne le lit plus du tout.
    Un classement mené par un score que plus rien ne calcule coupait la file en deux
    blocs, les articles déjà notés avant tous les autres."""
    on = relevance_order_sql("d", "ars")
    assert "ars.rerank_score DESC NULLS LAST" in on
    assert on.index("rerank_score") < on.index("similarity_score")


def test_a_threshold_puts_the_relevant_first_and_nothing_else_changes():
    without = relevance_order_sql("d", "ars")
    with_thr = relevance_order_sql("d", "ars", ":thr")
    assert with_thr.endswith(without)
    assert with_thr.startswith(
        "CASE WHEN COALESCE(ars.similarity_score, 0) >= :thr THEN 0 ELSE 1 END ASC, ")


def test_the_screening_status_read_is_the_per_scenario_one():
    """Un article exclu dans une AUTRE revue ne doit pas remonter en tête de celle-ci."""
    sql = relevance_order_sql("d", "ars")
    # `IS TRUE`: an unscreened article has a NULL status, and a NULL key sorts FIRST in a
    # descending order, ahead of the hand inclusions it was meant to follow.
    assert "(ars.screening_status = 'included') IS TRUE DESC" in sql
    assert "d.screening_status" not in sql


def test_no_module_writes_its_own_relevance_order():
    """Un ORDER BY qui réécrit cette suite est une quatrième vérité.

    On cherche la signature de l'ancien tri : un ORDER BY qui classe par
    `similarity_score DESC` sans passer par la fonction. Les tris qui répondent à une
    AUTRE question (par année, par titre, par date de création) ne sont pas concernés."""
    #: Le seul tri par score qui ne classe PAS un corpus : « dans quels scénarios cet
    #: article se trouve-t-il ? », ordonné par son score dans chacun. Ce ne sont pas des
    #: articles qui sont classés, ce sont des scénarios.
    allowed = {("gesica.py", "ars.scenario_id, ars.similarity_score, ars.assigned_at")}
    offenders = []
    for path in sorted(API.glob("*.py")):
        if path.name == "scenario_store.py":
            continue
        src = path.read_text(encoding="utf-8")
        for m in re.finditer(r"ORDER BY((?:[^\"']|\n){0,400}?)(?:LIMIT|\"\"\"|\n\s*\n)", src):
            block = m.group(1)
            if "relevance_order_sql" in block:
                continue
            if "similarity_score DESC" not in block and "rerank_score DESC" not in block:
                continue
            _ctx = src[max(0, m.start() - 400):m.start()]
            if any(path.name == n and sig in _ctx for n, sig in allowed):
                continue
            line = src[: m.start()].count("\n") + 1
            offenders.append(f"{path.name}:{line}: {' '.join(block.split())[:110]}")
    assert not offenders, (
        "un ordre de pertinence écrit à la main ; utilisez relevance_order_sql() pour "
        "que l'écran et le fichier téléchargé donnent la même liste :\n  "
        + "\n  ".join(offenders))

# ── WP-13 (audit A5-15): every order of relevance, not only the `DESC` ones ──
# The scan above caught `similarity_score DESC`; a hand-written COALESCE of the rerank and
# the cosine escaped it, in the PDF, the double-blind queue and the alert digest. The
# corpus portrait sorted by inclusion then citations, and the concept rows by the cosine
# alone. A reviewer comparing the brief, its PDF and a concept node did not find the same
# first ten articles.
import glob  # noqa: E402
import os  # noqa: E402

import main  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: ORDER BY clauses that mention a score and are NOT an order of relevance, with why.
ALLOWED = {
    "api/search.py": "which duplicate link keeps its data, not an order of relevance",
}


def _order_clauses(src: str):
    for m in re.finditer(r"ORDER BY", src):
        clause = src[m.start():m.start() + 400]
        for stop in ('"""', "LIMIT", "\n\n", ") AS rn", ")\n"):
            i = clause.find(stop)
            if i > 0:
                clause = clause[:i]
        yield src[:m.start()].count("\n") + 1, clause


def test_no_order_of_relevance_is_written_by_hand_outside_the_store():
    offenders = []
    for path in sorted(glob.glob(os.path.join(ROOT, "api", "*.py"))):
        rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
        if rel == "api/scenario_store.py" or rel in ALLOWED:
            continue
        src = open(path, encoding="utf-8").read()
        for line, clause in _order_clauses(src):
            if "rerank_score" in clause:
                offenders.append(f"{rel}:{line}: {' '.join(clause.split())[:120]}")
    assert offenders == [], (
        "an order of relevance written by hand: use relevance_order_sql\n" + "\n".join(offenders))


def test_the_named_orders_call_the_shared_function():
    import inspect

    from api import alerts, double_blind, evidence, knowledge_graph
    assert "relevance_order_sql(" in evidence.pdf_articles_sql.__code__.co_names or \
        "relevance_order_sql" in inspect.getsource(evidence.pdf_articles_sql)
    assert "relevance_order_sql" in inspect.getsource(knowledge_graph._concept_rows_sql)
    assert "relevance_order_sql" in inspect.getsource(evidence._build_evidence_brief)
    assert "relevance_rank" in inspect.getsource(double_blind.get_user_scenario_double_blind_queue)
    assert "relevance_order_sql" in inspect.getsource(alerts._new_relevant_rows)


# ── The brief, the PDF and a concept node list the same first ten articles ───

SID = "usr-one-relevance-order"
IDS = list(range(99601, 99613))


@pytest.fixture()
def seeded(db_conn):
    try:
        with main.engine.connect():
            pass
    except Exception:                                        # noqa: BLE001
        pytest.skip("main.engine cannot reach the database")
    from conftest import ensure_document_columns
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
        created = ensure_document_columns(cur)
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("is_duplicate", "BOOLEAN DEFAULT FALSE"),
                         ("journal", "TEXT"), ("authors", "TEXT"), ("doi", "TEXT"),
                         ("citation_count", "INTEGER")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        for col, typ in (("similarity_score", "DOUBLE PRECISION"), ("rerank_score", "DOUBLE PRECISION")):
            cur.execute(f"ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (IDS,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned)"
                    " VALUES (%s, 'Order', 'avian influenza', 'boolean', '{}', TRUE)", (SID,))
        for k, doc in enumerate(IDS):
            # Similarity falls with k; citations RISE with k and the rerank runs against the
            # similarity: the three old orders all disagreed on this corpus.
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, is_duplicate,"
                        " project_context, year, citation_count)"
                        " VALUES (%s, %s, 'An abstract long enough to be read by every path here.',"
                        " 'pubmed', FALSE, 'literev', %s, %s)",
                        (doc, f"Paper {k}", 2015 + (k % 5), 10 * k))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score,"
                        " rerank_score) VALUES (%s, %s, %s, %s)",
                        (SID, doc, 0.95 - 0.02 * k, 0.1 + 0.05 * k))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (IDS,))
        if created:
            cur.execute("DROP TABLE document_chunk")


def test_the_brief_the_pdf_and_a_concept_node_list_the_same_first_ten(seeded):
    from sqlalchemy import text

    from api import evidence, knowledge_graph
    thr = 0.5
    brief = [a["id"] for a in main._get_above_threshold_articles(SID, thr, full_rows=len(IDS))][:10]
    with main.engine.connect() as c:
        pdf = [r["id"] for r in c.execute(text(evidence.pdf_articles_sql()),
                                          {"sid": SID, "thr": thr}).mappings().all()][:10]
        concepts = [r["id"] for r in c.execute(text(knowledge_graph._concept_rows_sql()),
                                               {"sid": SID, "thr": thr, "cap": len(IDS)}).mappings().all()][:10]
    assert len(brief) == 10
    assert brief == pdf == concepts, (brief, pdf, concepts)
    assert brief[0] == IDS[0], "the most similar paper opens the list"
