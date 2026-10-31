"""The brief's PDF is a summary: fifty articles, a note, the reader's language, UTC (WP-19).

It printed every relevant article, synchronously, in French only (audit A5-16). It now lists
the BRIEF_PDF_MAX_ARTICLES most relevant, says under the list how many the complete list
holds and where it is (the export of the relevant articles), in the language asked
(`lang`), dated in UTC; the counts above the list are still over the whole relevant subset.
"""
from __future__ import annotations

import shutil
import subprocess

import pytest

pytest.importorskip("reportlab")

import main  # noqa: E402
from conftest import ensure_document_columns  # noqa: E402

SID = "usr-brief-pdf-summary"
FROM = 9800


def _text(pdf: bytes, tmp_path) -> str:
    if shutil.which("pdftotext"):
        path = tmp_path / "brief.pdf"
        path.write_bytes(pdf)
        return subprocess.run(["pdftotext", str(path), "-"], capture_output=True, text=True).stdout
    pypdf = pytest.importorskip("pypdf")
    import io
    return "\n".join(p.extract_text() or "" for p in pypdf.PdfReader(io.BytesIO(pdf)).pages)


@pytest.fixture()
def seeded(db_conn):
    ensure_document_columns(db_conn.cursor())
    with db_conn.cursor() as cur:
        _clean(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, created_at, updated_at) "
                    "VALUES (%s, 'Avian <influenza> brief', 'h5n1', NOW(), NOW()) ON CONFLICT (id) DO NOTHING", (SID,))
        for k in range(60):
            cur.execute("INSERT INTO literature_document (id, title, abstract, year, journal, source, "
                        "project_context, study_design) VALUES (%s, %s, %s, 2020, 'Journal', 'pubmed', 'literev', "
                        "'Étude de cohorte')",
                        (FROM + k, f"Brief paper {k:02d}", "An abstract long enough to be a real abstract here."))
            cur.execute("INSERT INTO article_scenarios (document_id, scenario_id, similarity_score) "
                        "VALUES (%s, %s, %s)", (FROM + k, SID, 0.99 - k / 1000))
    yield db_conn
    with db_conn.cursor() as cur:
        _clean(cur)


def _clean(cur):
    cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM literature_document WHERE id >= %s AND id < %s", (FROM, FROM + 100))
    cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))


def test_the_pdf_lists_fifty_and_says_where_the_rest_is(seeded, tmp_path):
    from fastapi.testclient import TestClient

    from api import evidence
    client = TestClient(main.app)
    r = client.get(f"/user-scenarios/{SID}/evidence-brief/pdf?lang=en")
    assert r.status_code == 200, r.text[:300]
    assert r.headers["x-brief-articles"] == str(evidence.BRIEF_PDF_MAX_ARTICLES) == "50"
    assert r.headers["x-brief-articles-total"] == "60"
    txt = " ".join(_text(r.content, tmp_path).split())
    assert "Most relevant articles" in txt and "Brief paper 00" in txt and "Brief paper 49" in txt
    assert "Brief paper 50" not in txt
    assert "The 50 most relevant of 60 articles" in txt and "export of the relevant articles" in txt
    assert "UTC" in txt and "Generated on" in txt and "Avian <influenza> brief" in txt
    assert "Cohort" in txt and "Étude de cohorte" not in txt, "the design in the reader's language"
    assert "Articles pertinents" not in txt

    fr = " ".join(_text(client.get(f"/gesica/scenarios/{SID}/evidence-brief/pdf").content, tmp_path).split())
    assert "Articles les plus pertinents" in fr and "Les 50 articles les plus pertinents sur 60" in fr
    assert "Généré le" in fr and "UTC" in fr


def test_the_relevance_order_is_kept_and_the_limit_is_a_literal():
    from api import evidence
    sql = evidence.pdf_articles_sql()
    assert "LIMIT 50" in sql and "relevance_order_sql" not in sql      # built, not quoted
    assert "LIMIT 7" in evidence.pdf_articles_sql(7)
