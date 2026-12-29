"""The full text a reviewer supplies for a record of their review: a PDF, or a link to it.

A key paper with no open-access copy could not be read in LiteRev by someone who held its PDF.
The upload of papers (api/additions.py) finds its record again from what it guesses on the first
pages, and drops the text when another review links the paper or when a text, even a wrong one,
is held; nothing said why the search for a copy had failed (audit fulltext_eligibility-4,
team_trust-6). Here the reviewer names the record:

- a record with no text takes the file, for every review that holds the article: LiteRev keeps
  one text and one extraction per article. The screen says so before sending (`shared`);
- a text already held is replaced only when asked (`replace`), and never when another review
  reads it. The replaced text is kept under the refused type (`REFUSED_CHUNK_TYPE`), which no
  reader takes, and what was extracted from it is read again;
- a file that does not read as the paper of the record (api/fulltext_check.py) is stored only
  once the reviewer confirms it: a preprint, or a version in another language, looks the same;
- a file with no readable text (a scan) is refused, and says so;
- each text supplied is in the review's journal (api/decision_log.py), with the file's name.

No model is called: an article already read from its abstract is offered for a new reading in the
extraction step, at its price, like any text that arrives late.
"""
from __future__ import annotations

import os
from typing import Any

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import text

from .additions import MAX_FILE_BYTES, PdfReaderMissing, _upload_size, detect_kind, pdf_text
from .core import actor_of, app, engine, logger, require_api_key, say
from .decision_log import TEXT_SUPPLIED
from .documents import sanitize_db_text
from .fulltext_check import FT_MIN_CHARS, REFUSED_CHUNK_TYPE, UPLOAD_SOURCE, _columns, fulltext_verdict
from .pipeline import _chunk_text_ft, _extract_pdf_text_ft, _insert_fulltext_chunks_ft, fulltext_url_refused
from .scenario_store import _get_user_scenario_or_404, has_fulltext_chunk_sql
from .sources import linked_to_another_scenario


def _record(conn, scenario_id: str, article_id: int) -> dict[str, Any]:
    """The record of this review, or a 404."""
    row = conn.execute(text(f"""
        SELECT d.id, d.title, d.abstract, d.fulltext_outcome, d.fulltext_refused_reason, d.fulltext_checked_at,
               {has_fulltext_chunk_sql('d')} AS held,
               (SELECT c.metadata_json->>'source' FROM document_chunk c
                WHERE c.document_id = d.id AND c.chunk_type IN ('fulltext_section', 'full_text')
                ORDER BY c.chunk_index LIMIT 1) AS source,
               CASE WHEN jsonb_typeof(d.extraction_json) = 'object' THEN d.extraction_json->>'source' END AS read_from
        FROM literature_document d
        JOIN article_scenarios ars ON ars.document_id = d.id AND ars.scenario_id = :sid
        WHERE d.id = :doc
    """), {"sid": scenario_id, "doc": article_id}).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail=say("This article is not in this review",
                                                        "Cet article n'est pas dans cette revue"))
    return dict(row)


@app.get("/user-scenarios/{scenario_id}/articles/{article_id}/fulltext")
def get_article_fulltext_state(scenario_id: str, article_id: int) -> dict[str, Any]:
    """What LiteRev holds of this record's full text, and why it holds none: `held`, its
    `source`, the outcome of the last search for a copy (`outcome`: `not_found`, `refused` with
    its `refused_reason`, `error`; null when it was never looked for) and its date. `shared`:
    another review holds the article, so a text supplied here is theirs too. `can_supply` and
    `can_replace`: what the POST would accept."""
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        row = _record(conn, scenario_id, article_id)
    shared = linked_to_another_scenario(article_id, scenario_id)
    return {"article_id": article_id, "held": bool(row["held"]), "source": row["source"],
            "outcome": row["fulltext_outcome"], "refused_reason": row["fulltext_refused_reason"],
            "checked_at": row["fulltext_checked_at"], "shared": shared, "can_supply": not row["held"],
            "can_replace": bool(row["held"]) and not shared}


def _set_aside(conn, document_id: int) -> None:
    """The text held becomes a refused one, kept and read by nobody, and what was read from it
    is to read again: the extraction as an older version's (`needs_extraction_sql`), which stays
    shown until then, and the reading card as if it had never seen a full text."""
    cleared = ", embedding = NULL" if "embedding" in _columns(conn, "document_chunk") else ""
    conn.execute(text(f"""
        UPDATE document_chunk
        SET chunk_type = '{REFUSED_CHUNK_TYPE}'{cleared},
            metadata_json = COALESCE(metadata_json, '{{}}'::jsonb)
                || jsonb_build_object('refused_reason', 'replaced', 'chunk_type_before', chunk_type,
                                      'refused_at', now()::text)
        WHERE document_id = :doc AND chunk_type IN ('fulltext_section', 'full_text')
    """), {"doc": document_id})
    conn.execute(text("""
        UPDATE literature_document
        SET extraction_json = CASE WHEN jsonb_typeof(extraction_json) = 'object'
                                        AND extraction_json->>'source' = 'fulltext'
                                   THEN jsonb_set(extraction_json, '{v}', '-1') ELSE extraction_json END,
            extraction_attempts = 0,
            pico_json = CASE WHEN jsonb_typeof(pico_json) = 'object' AND pico_json->>'pico_source' = 'fulltext'
                             THEN jsonb_set(pico_json, '{pico_source}', '"replaced"') ELSE pico_json END,
            pico_fulltext_attempted = FALSE
        WHERE id = :doc
    """), {"doc": document_id})


def supply_fulltext(scenario_id: str, article_id: int, full: str, *, via: str, label: str, replace: bool,
                    confirmed: bool, by: str) -> dict[str, Any]:
    """Stores `full` as the text of this record, or says why it waits for a word of the reviewer
    (`to_confirm`). One reviewer at a time on one article (an advisory lock)."""
    with engine.begin() as lock:
        lock.execute(text("SELECT pg_advisory_xact_lock(hashtext('fulltext_supply'), :doc)"), {"doc": article_id})
        with engine.connect() as conn:
            row = _record(conn, scenario_id, article_id)
        if row["held"]:
            if not replace:
                raise HTTPException(status_code=409, detail=say(
                    "LiteRev already holds a full text for this article: ask to replace it.",
                    "LiteRev détient déjà un texte intégral pour cet article : demandez à le remplacer."))
            if linked_to_another_scenario(article_id, scenario_id):
                raise HTTPException(status_code=409, detail=say(
                    "Another review reads the full text held for this article: it cannot be replaced from here.",
                    "Une autre revue lit le texte intégral détenu pour cet article : il ne peut pas être "
                    "remplacé d'ici."))
        ok, why, signals = fulltext_verdict(full, row["title"], row["abstract"], UPLOAD_SOURCE)
        doubt = why if not ok else "not_the_paper" if signals.get("unconfirmed") else None
        if doubt and not confirmed:
            return {"article_id": article_id, "stored": False, "to_confirm": doubt, "chars": len(full)}
        chunks = _chunk_text_ft(full)
        if not chunks:
            raise HTTPException(status_code=422, detail=_no_text())
        if row["held"]:
            with engine.begin() as conn:
                _set_aside(conn, article_id)
        # A PDF from a library is no open-access copy: the record's own flag is left as it is.
        _insert_fulltext_chunks_ft(article_id, chunks, UPLOAD_SOURCE, open_access=None)
        lock.execute(text(
            "INSERT INTO screening_event (scenario_id, document_id, stage, from_status, to_status, notes, actor, via)"
            " VALUES (:sid, :doc, :stage, :was, 'supplied', :label, :by, :via)"),
            {"sid": scenario_id, "doc": article_id, "stage": TEXT_SUPPLIED, "was": "held" if row["held"] else None,
             "label": label[:300], "by": by, "via": via})
    logger.info(f"fulltext_supply {scenario_id}: {article_id} takes a {via}, {len(full)} characters"
                f"{', replaced' if row['held'] else ''}{f', confirmed although {doubt}' if doubt else ''}")
    # Read from its abstract before: a new reading is offered at its price, never started here.
    return {"article_id": article_id, "stored": True, "to_confirm": None, "chars": len(full),
            "replaced": bool(row["held"]), "reread_offered": row["read_from"] == "abstract"}


def _no_text() -> str:
    return say("No text could be read in this file. A scanned PDF holds only images: run it through a text "
               "recognition (OCR) tool first.",
               "Aucun texte n'a pu être lu dans ce fichier. Un PDF numérisé ne contient que des images : "
               "passez-le d'abord dans un outil de reconnaissance de texte (OCR).")


def _text_of_file(name: str, data: bytes) -> str:
    if detect_kind(name, data[:4096]) != "pdf":
        raise HTTPException(status_code=422, detail=say("Only a PDF can be attached to an article.",
                                                        "Seul un PDF peut être joint à un article."))
    try:
        full = pdf_text(data)
    except PdfReaderMissing as e:
        raise HTTPException(status_code=503, detail=say("PDF reading is not available on this server.",
                                                        "La lecture des PDF n'est pas disponible sur ce serveur.")) from e
    except Exception as e:                                   # noqa: BLE001 - a damaged or locked file, said
        logger.info(f"fulltext_supply: a PDF could not be read ({type(e).__name__})")
        raise HTTPException(status_code=422, detail=say("This PDF could not be read: it may be damaged or locked.",
                                                        "Ce PDF n'a pas pu être lu : il est peut-être abîmé ou "
                                                        "protégé.")) from e
    if len(full.strip()) < FT_MIN_CHARS:
        raise HTTPException(status_code=422, detail=_no_text())
    return full


def _text_of_link(url: str) -> str:
    """The text behind a link, fetched as the full-text step fetches one: public addresses only,
    each redirection checked, within its bounds; a page is taken only if it reads as an article."""
    if fulltext_url_refused(url):
        raise HTTPException(status_code=422, detail=say("This link cannot be followed: give a public web address.",
                                                        "Ce lien ne peut pas être suivi : donnez une adresse web "
                                                        "publique."))
    full = sanitize_db_text(_extract_pdf_text_ft(url) or "") or ""
    if len(full.strip()) < FT_MIN_CHARS:
        raise HTTPException(status_code=422, detail=say(
            "No article could be read at this address: the site may ask to sign in, or show only the abstract. "
            "Download the PDF and attach the file.",
            "Aucun article n'a pu être lu à cette adresse : le site demande peut-être de se connecter, ou ne montre "
            "que le résumé. Téléchargez le PDF et joignez le fichier."))
    return full


@app.post("/user-scenarios/{scenario_id}/articles/{article_id}/fulltext")
async def supply_article_fulltext(
    scenario_id: str,
    article_id: int,
    file: UploadFile | None = File(None),
    url: str | None = Form(None, max_length=2000),
    replace: bool = Form(False),
    confirmed: bool = Form(False),
    request: Request = None,
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """The full text of one record of the review, from a PDF (`file`) or a link (`url`), one of
    the two. The owner and the reviewers may. 409 when a text is held and `replace` is not
    asked, or when another review reads it; `to_confirm` in the answer, and nothing stored, when
    the text does not read as this article: send again with `confirmed`."""
    link = (url or "").strip()
    if (file is None) == (not link):
        raise HTTPException(status_code=422, detail=say("Give a PDF or a link.", "Donnez un PDF ou un lien."))

    def _known() -> None:
        _get_user_scenario_or_404(scenario_id)
        with engine.connect() as conn:
            _record(conn, scenario_id, article_id)
    await run_in_threadpool(_known)                           # before anything is read or fetched
    if file is not None:
        if _upload_size(file) > MAX_FILE_BYTES:
            raise HTTPException(status_code=413, detail=say(f"Larger than {MAX_FILE_BYTES // (1024 * 1024)} MB",
                                                            f"Plus de {MAX_FILE_BYTES // (1024 * 1024)} Mo"))
        label = os.path.basename(file.filename or "upload.pdf")
        full = await run_in_threadpool(_text_of_file, label, await file.read(MAX_FILE_BYTES + 1))
    else:
        # What follows the address (a session, a signature) is not kept in the journal.
        label = link.split("?")[0].split("#")[0]
        full = await run_in_threadpool(_text_of_link, link)
    return await run_in_threadpool(lambda: supply_fulltext(
        scenario_id, article_id, full, via="link" if link else "file", label=label, replace=replace,
        confirmed=confirmed, by=actor_of(request)))
