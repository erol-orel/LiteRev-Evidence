"""A row a reviewer uploaded takes the record of the real source that later finds it.

An uploaded record is nobody's check: its abstract, authors or year come from a file. The
usual merge of `_ingest_doc_direct` only fills EMPTY fields, so the file's text stayed on a
row that every review a later search links then reads. Now a real source that finds such a
row by its DOI or its title replaces what the file said with what it gives, and the row
takes the source's name and identifier. A row a source holds is never rewritten this way,
and a field the source leaves empty keeps the file's value.
"""
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

import main


@pytest.fixture
def tag(db_conn):
    t = str(int(time.time() * 1000))[-8:]
    yield t
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM document_chunk WHERE document_id IN (SELECT id FROM literature_document "
                    "WHERE title LIKE %s)", (f"%{t}%",))
        cur.execute("DELETE FROM literature_document WHERE title LIKE %s", (f"%{t}%",))


def _row(db_conn, doc_id):
    with db_conn.cursor() as cur:
        cur.execute("SELECT source, external_id, abstract, authors, year, journal FROM literature_document "
                    "WHERE id = %s", (doc_id,))
        return cur.fetchone()


def _chunk(db_conn, doc_id):
    with db_conn.cursor() as cur:
        cur.execute("SELECT content FROM document_chunk WHERE document_id = %s "
                    "AND chunk_type = 'title_abstract'", (doc_id,))
        return cur.fetchone()[0]


def test_a_source_replaces_what_the_file_said(tag, db_conn):
    title = f"Brucella seroprevalence in pastoral cattle herds of the Sahel {tag}"
    doi = f"10.5555/upl.{tag}"
    up, new = main._ingest_doc_direct(
        source="upload", title=title, abstract="What the uploaded file said about it.", year=1999,
        url=None, external_id=doi, doi=doi, authors="File A", journal="From a file",
        insert_external_id=f"upload:abc:{tag}")
    assert new is True
    doc, new = main._ingest_doc_direct(
        source="pubmed", title=title, abstract="The abstract PubMed gives for this paper.", year=2021,
        url=None, external_id=f"pmid:9{tag}", doi=doi, authors="Real B", journal=None)
    assert doc == up and new is False
    source, eid, abstract, authors, year, journal = _row(db_conn, doc)
    assert (source, eid) == ("pubmed", f"pmid:9{tag}")
    assert abstract == "The abstract PubMed gives for this paper."
    assert (authors, year) == ("Real B", 2021)
    assert journal == "From a file", "a field the source leaves empty keeps the file's value"
    assert "PubMed gives" in _chunk(db_conn, doc), "the scored chunk is rebuilt on the new abstract"


def test_a_row_a_source_holds_is_only_completed(tag, db_conn):
    title = f"Rift Valley fever vaccination coverage in small ruminants {tag}"
    doi = f"10.5555/src.{tag}"
    doc, _ = main._ingest_doc_direct(
        source="crossref", title=title, abstract="The abstract Crossref gives.", year=2020,
        url=None, external_id=doi, doi=doi, authors="Real C")
    again, new = main._ingest_doc_direct(
        source="openalex", title=title, abstract="Another abstract.", year=2019,
        url=None, external_id=f"W{tag}", doi=doi, authors="Other D")
    assert again == doc and new is False
    source, eid, abstract, authors, year, _ = _row(db_conn, doc)
    assert (source, eid, abstract, authors, year) == ("crossref", doi, "The abstract Crossref gives.",
                                                      "Real C", 2020)


def test_a_second_upload_does_not_take_over_the_first(tag, db_conn):
    title = f"Leptospirosis among rice farmers after seasonal flooding {tag}"
    doi = f"10.5555/up2.{tag}"
    doc, _ = main._ingest_doc_direct(
        source="upload", title=title, abstract="First file.", year=2010, url=None,
        external_id=doi, doi=doi, insert_external_id=f"upload:one:{tag}")
    again, _ = main._ingest_doc_direct(
        source="upload", title=title, abstract="Second file.", year=2011, url=None,
        external_id=doi, doi=doi, insert_external_id=f"upload:two:{tag}")
    assert again == doc
    source, eid, abstract, _, year, _ = _row(db_conn, doc)
    assert (source, eid, abstract, year) == ("upload", f"upload:one:{tag}", "First file.", 2010)
