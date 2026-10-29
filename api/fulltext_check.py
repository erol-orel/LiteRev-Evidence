"""Is a downloaded "full text" the paper, or a page that is not (Cost PR C, item H)?

The full-text fetch stored, as `fulltext_section` chunks, pages that are not the paper: a
publisher's landing page, a login or cookie wall, an abstract page, sometimes another paper.
The extraction then read that junk at full-text price, up to 300,000 characters of it, and
the readiness panel counted it as a text held. WP-10 added a first filter for HTML pages
(`pipeline.looks_like_article_text`); this one runs on EVERY text before it is stored, PDF
and repository copies included, with cheap signals that must agree:

- `too_short`: under FT_MIN_CHARS characters, no paper;
- `abstract_only`: the stored abstract is (almost all) there, and little else;
- `landing_page`: boilerplate markers (cookies, enable JavaScript, "sign in to your
  account", access through your institution, purchase or rent, captcha, page not found),
  several of them on a short page, or dense on a long one. A bare "sign in" is not one: a
  case report writes "the first clinical sign in the flock". A text that is plainly the
  paper (its abstract, its title, its sections, its references and thousands of characters
  more) is only refused when the markers are dense, as on a long page: an open-access HTML
  article carries its publisher's cookie banner and sign-in link;
- `no_article_sections`: a short text with no methods, results or discussion heading and
  no references, in any of the languages the corpus holds (Spanish, Portuguese, French,
  German, Italian, Dutch, Russian, Chinese and Japanese headings are known), and in which
  the abstract is not found either: a text that holds the abstract and much more is the
  paper whatever its headings;
- `not_the_paper`: a long abstract of which almost nothing is in the text, and the title is
  not there either, in a text that does not read as a paper (no article sections, no
  references, or under SECTIONS_SHORT_CHARS). A text that reads as one is KEPT whatever its
  abstract and title: the open-access copy is often the same paper in another language than
  the record (a Brazilian record in Portuguese and its English PDF, a PubMed record that
  carries the English translation of a Spanish paper) or in another version (the preprint of
  a published record whose title and abstract were revised), and a refusal is definitive.
  It is only a signal then (`unconfirmed`), logged and counted by the cleanup's dry run.

A refused text is not stored. The full-text step checks each source's text as it comes and
goes on to the next source when one is refused (`pipeline._fulltext_of`): a landing page
from one source never costs the paper the copy another source holds. Only when no source
gave an accepted text and one was refused is the article's outcome `refused`, with the
reason; it is settled (`scenario_store.fulltext_settled_sql`), so the extraction reads it
once, from its abstract. A copy from PMC or Europe PMC (structured XML, the paper by
construction) is only refused when it is the abstract alone; a reviewer's upload is never
refused (the verdict is only logged).

`flag_refused_fulltexts` is the one-off cleanup of the texts already stored: a dry run that
counts by source and reason, with samples, then an apply that RELABELS the chunks
(`fulltext_refused`, the reason in their metadata, the embedding cleared since the
assistant's retrieval does not filter by chunk type). Nothing is deleted: relabelling back
restores a text. Pure functions, plus that cleanup and its admin route.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

from fastapi import Depends, Query
from sqlalchemy import text

from .core import app, engine, logger, require_api_key

#: Under this, a "full text" is not a paper (an abstract runs to about 1,500 characters).
FT_MIN_CHARS = 2000
#: An abstract-only page: the abstract is there (this share of its 6-word shingles), and the
#: rest of the text is under max(ABSTRACT_ONLY_REST_CHARS, ABSTRACT_ONLY_REST_RATIO x abstract).
ABSTRACT_ONLY_SHARE = 0.6
ABSTRACT_ONLY_REST_CHARS = 1500
ABSTRACT_ONLY_REST_RATIO = 0.5
#: Boilerplate markers: this many on a page shorter than LANDING_SHORT_CHARS, or this many
#: per LANDING_DENSITY_CHARS characters on a longer one.
LANDING_MARKERS = 3
LANDING_SHORT_CHARS = 20000
LANDING_DENSITY_CHARS = 5000
#: A text that is plainly the paper (`_plainly_the_paper`: its abstract, its title, its
#: sections and its references, and at least this many characters besides its abstract) is
#: only refused for markers that are dense, never for three on a short page: an open-access
#: HTML article carries its publisher's cookie banner and sign-in link.
PAPER_REST_CHARS = 5000
#: A text shorter than this with no methods, results or discussion heading and no references.
SECTIONS_SHORT_CHARS = 12000
#: Another paper's text: the stored abstract is at least this long, under this share of its
#: shingles is in the text, and the title is not found, in a text that does not read as a
#: paper (`reads_as_paper`: its sections, its references, and SECTIONS_SHORT_CHARS long).
#: Cheap signals cannot tell another paper from the same paper translated or revised, so a
#: text that reads as a paper is never refused for this alone.
NOT_THE_PAPER_MIN_ABSTRACT = 300
NOT_THE_PAPER_SHARE = 0.15
#: The checks that compare texts read this much of the start of the text, where a paper's
#: title and abstract sit: a 300,000-character text is checked in milliseconds.
COMPARE_CHARS = 100000
SHINGLE_WORDS = 6

#: The chunk type a refused text is relabelled to by the cleanup. Read by no reader of the
#: full text (`scenario_store.FULLTEXT_CHUNK_TYPES`), left alone by the corpus maintenance.
REFUSED_CHUNK_TYPE = "fulltext_refused"
#: The sources whose text is the paper by construction (structured XML from PMC).
_XML_SOURCES = ("europepmc:", "pmc:")
#: A reviewer's own file: never refused, only logged.
UPLOAD_SOURCE = "upload"

#: The markers of a page that is not the paper. "sign in" counts only next to account words
#: ("sign in to your account", "sign in or register"): bare, it is clinical prose ("the first
#: clinical sign in the flock", "no clinical sign in the two geese"), and three of them
#: refused a real case report.
_BOILERPLATE = re.compile(
    r"\b(?:we use cookies|cookies? (?:policy|settings|preferences|consent|notice)|accept (?:all )?cookies"
    r"|enable javascript|javascript (?:is )?(?:disabled|required|must be enabled)"
    r"|sign in (?:to (?:your|my|the site|access|view|read|continue|download)|or (?:register|create|sign up)"
    r"|with (?:your|google|orcid|facebook|apple|institutional)|via|through)"
    r"|log in to|forgot (?:your )?password|create (?:an |a free )?account"
    r"|access through your institution|institutional (?:access|login|sign in)"
    r"|purchase (?:this )?(?:article|access|pdf)|buy (?:this )?article|rent (?:this )?article"
    r"|subscribe (?:now|to (?:this|the) journal)|captcha|are you a robot|not a robot"
    r"|page not found|404 not found|access denied)\b", re.I)
#: The headings of a paper, read on the FOLDED text (`fold_words`: accents off, case folded,
#: one space between words), in the languages of the corpus: a Spanish short communication
#: (Metodos, Resultados, Discusion, Bibliografia) or a German report (Methoden, Ergebnisse,
#: Diskussion, Literatur) knew none of the English words and was refused for it. Chinese and
#: Japanese headings have no word boundaries.
_SECTION = re.compile(
    r"\b(?:materials? and methods|methods?|methodology|results?|discussion|conclusions?"
    r"|metodos|metodologia|materiale?s? y metodos|materiais e metodos|resultados|discusion|discussao"
    r"|conclusion(?:es)?|conclusoes|conclusao"
    r"|methodes|methodologie|resultats"
    r"|methoden|methodik|material und methoden|ergebnisse|diskussion|schlussfolgerung(?:en)?|fazit"
    r"|metodi|risultati|discussione|conclusioni"
    r"|resultaten|discussie|conclusies?"
    r"|методы|материалы и методы|результаты|обсуждение|выводы|заключение)\b"
    r"|方法|结果|結果|讨论|討論|考察|结论|結論")
_REFERENCES = re.compile(
    r"\b(?:references|bibliography|literature cited|works cited"
    r"|referencias|referencias bibliograficas|bibliografia|bibliographie"
    r"|literatur|literaturverzeichnis|riferimenti bibliografici|literatuur"
    r"|литература|список литературы)\b"
    r"|参考文献|引用文献")
_NON_WORD = re.compile(r"[^\w]+|_")
_ACCENTS = re.compile("[\u0300-\u036f]")


def fold_words(s: str | None) -> str:
    """Words only: NFKC (a PDF's ligatures as letters), accents off, case folded, every run
    of non-word characters one space. Pure."""
    t = unicodedata.normalize("NFKC", s or "")
    t = _ACCENTS.sub("", unicodedata.normalize("NFD", t)).casefold()
    return " ".join(_NON_WORD.sub(" ", t).split())


def _shingles(words: list[str], n: int = SHINGLE_WORDS) -> set[tuple[str, ...]]:
    return {tuple(words[i:i + n]) for i in range(max(0, len(words) - n + 1))}


def _is_xml_source(source: str | None) -> bool:
    return str(source or "").lower().startswith(_XML_SOURCES)


def fulltext_verdict(text_: str | None, title: str | None, abstract: str | None,
                     source: str | None) -> tuple[bool, str | None, dict[str, Any]]:
    """(keep, reason, signals): whether a downloaded text is the paper. PURE.

    `reason` is None when kept, else one of `too_short`, `abstract_only`, `landing_page`,
    `no_article_sections`, `not_the_paper`. `signals` holds what was measured, for the log
    and the cleanup's counts; `unconfirmed` is True on a text kept although neither its
    title nor its abstract was found in it, because it reads as a paper (another language
    or another version of the record, or, rarely, another paper: logged, never refused). A PMC or Europe PMC XML copy is only refused as the abstract
    alone; an upload is never refused here (the caller logs its verdict).

    The evidence that the text IS the paper is weighed before the rules that refuse: a text
    that holds the stored abstract and much more is never refused for its headings (a paper
    in another language), and one that holds its abstract, its title, its sections and its
    references, with PAPER_REST_CHARS characters besides (`plainly_the_paper`), only for
    markers that are dense."""
    t = text_ or ""
    n = len(t)
    xml = _is_xml_source(source)
    head = t[:COMPARE_CHARS]
    folded_head = fold_words(head)
    words_t = folded_head.split()
    abs_words = fold_words(abstract).split()
    abs_sh = _shingles(abs_words)
    share = (len(abs_sh & _shingles(words_t)) / len(abs_sh)) if abs_sh else None
    title_f = fold_words(title)
    title_found = bool(title_f) and len(title_f) >= 20 and title_f in folded_head
    markers = len(_BOILERPLATE.findall(t))
    sections = bool(_SECTION.search(folded_head))
    references = bool(_REFERENCES.search(folded_head if n <= COMPARE_CHARS else fold_words(t)))
    signals: dict[str, Any] = {"chars": n, "abstract_share": None if share is None else round(share, 3),
                               "title_found": title_found, "markers": markers, "sections": sections,
                               "references": references, "xml": xml}

    abs_chars = len(" ".join(abs_words))
    holds_abstract = share is not None and share >= ABSTRACT_ONLY_SHARE
    rest = 0
    if holds_abstract:
        rest = max(0, len(" ".join(fold_words(t).split())) - abs_chars)
        signals["rest_chars"] = rest
        if rest < max(ABSTRACT_ONLY_REST_CHARS, ABSTRACT_ONLY_REST_RATIO * abs_chars):
            return False, "abstract_only", signals
    # Its abstract, its title, its sections and its references, and thousands of characters
    # more: the paper, whatever chrome its page carries.
    plainly = holds_abstract and title_found and sections and references and rest >= PAPER_REST_CHARS
    signals["plainly_the_paper"] = plainly
    if xml:
        return True, None, signals
    if n < FT_MIN_CHARS:
        return False, "too_short", signals
    dense = markers >= LANDING_MARKERS * max(1.0, n / LANDING_DENSITY_CHARS)
    if dense or (markers >= LANDING_MARKERS and n < LANDING_SHORT_CHARS and not plainly):
        return False, "landing_page", signals
    if n < SECTIONS_SHORT_CHARS and not sections and not references and not holds_abstract:
        return False, "no_article_sections", signals
    mismatch = (len(abstract or "") >= NOT_THE_PAPER_MIN_ABSTRACT and share is not None
                and share < NOT_THE_PAPER_SHARE and not title_found)
    # Its sections and its references, at a paper's length: the paper, in another language
    # or another version than the record, or (rarely) another paper. These signals cannot
    # tell them apart, and a refusal is definitive (the text is never fetched again and the
    # extraction reads the abstract alone), so the mismatch is only logged.
    reads_as_paper = sections and references and n >= SECTIONS_SHORT_CHARS
    signals["reads_as_paper"] = reads_as_paper
    if mismatch and not reads_as_paper:
        return False, "not_the_paper", signals
    signals["unconfirmed"] = mismatch
    return True, None, signals


# ─────────────────────────────────────────────────────────────────────────────
# The one-off cleanup of the texts already stored
# ─────────────────────────────────────────────────────────────────────────────
_SAMPLES = 20


def _columns(conn, table: str) -> set[str]:
    return {r[0] for r in conn.execute(text(
        "SELECT column_name FROM information_schema.columns WHERE table_name = :t"), {"t": table})}


def flag_refused_fulltexts(dry_run: bool = True, after_id: int = 0, limit: int = 500) -> dict[str, Any]:
    """Check the full texts already stored, one page of articles at a time (`after_id`,
    `limit`), with `fulltext_verdict`, and say what would be refused: counts by source and
    reason, up to 20 sample ids, and how many of them were already extracted from that text;
    `unconfirmed`, with samples: the texts kept although neither their title nor their
    abstract is in them (they read as a paper: another language or version of the record).

    `dry_run` (the default) changes nothing. Otherwise the chunks of each refused text are
    RELABELLED `fulltext_refused` (their former type and the reason in `metadata_json`, the
    embedding cleared, the content kept), the article's outcome becomes `refused` with its
    reason, the trigger clears `has_fulltext_chunk`, and its lexical vector is marked stale.
    Nothing is deleted: relabelling the chunks back restores the text. A second apply finds
    nothing more. Uploads are never refused. Returns `next_after_id`, None at the end."""
    from .extraction import _join_fulltext_chunks          # lazy: extraction loads after this module
    limit = max(1, min(int(limit or 500), 5000))
    out: dict[str, Any] = {"dry_run": bool(dry_run), "checked": 0, "refused": 0, "refused_extracted_from_text": 0,
                           "by_source": {}, "by_reason": {}, "samples": [], "applied": 0, "next_after_id": None,
                           "unconfirmed": 0, "unconfirmed_samples": []}
    with engine.connect() as conn:
        docs = conn.execute(text("""
            SELECT d.id, d.title, d.abstract, d.extraction_json->>'source' AS ex_source
            FROM literature_document d
            WHERE d.has_fulltext_chunk AND d.id > :after
            ORDER BY d.id LIMIT :lim
        """), {"after": int(after_id or 0), "lim": limit}).mappings().all()
        if not docs:
            return out
        chunk_cols = _columns(conn, "document_chunk")
        meta = "metadata_json->>'source'" if "metadata_json" in chunk_cols else "NULL"
        chunks = conn.execute(text(f"""
            SELECT document_id, content, {meta} AS src
            FROM document_chunk
            WHERE document_id = ANY(CAST(:ids AS bigint[])) AND chunk_type IN ('fulltext_section', 'full_text')
            ORDER BY document_id, chunk_index, id
        """), {"ids": [int(d["id"]) for d in docs]}).mappings().all()
    by_doc: dict[int, list] = {}
    for c in chunks:
        by_doc.setdefault(int(c["document_id"]), []).append(c)
    refused: list[tuple[int, str]] = []
    for d in docs:
        parts = by_doc.get(int(d["id"])) or []
        if not parts:
            continue
        source = next((p["src"] for p in parts if p["src"]), None) or "unknown"
        out["checked"] += 1
        if source == UPLOAD_SOURCE:
            continue
        ok, why, _signals = fulltext_verdict(_join_fulltext_chunks([p["content"] for p in parts]),
                                             d["title"], d["abstract"], source)
        if ok:
            # Kept, although neither its title nor its abstract is in it: counted for a
            # reviewer to look at, never relabelled (`fulltext_verdict`, `unconfirmed`).
            if _signals.get("unconfirmed"):
                out["unconfirmed"] += 1
                if len(out["unconfirmed_samples"]) < _SAMPLES:
                    out["unconfirmed_samples"].append({"id": int(d["id"]), "source": source})
            continue
        key = source.split(":")[0]
        out["refused"] += 1
        out["by_reason"][why] = out["by_reason"].get(why, 0) + 1
        out["by_source"].setdefault(key, {})
        out["by_source"][key][why] = out["by_source"][key].get(why, 0) + 1
        out["refused_extracted_from_text"] += int(d["ex_source"] == "fulltext")
        if len(out["samples"]) < _SAMPLES:
            out["samples"].append({"id": int(d["id"]), "source": source, "reason": why})
        refused.append((int(d["id"]), why))
    out["next_after_id"] = int(docs[-1]["id"]) if len(docs) == limit else None
    if dry_run or not refused:
        return out
    with engine.begin() as conn:
        chunk_cols = _columns(conn, "document_chunk")
        sets = [f"chunk_type = '{REFUSED_CHUNK_TYPE}'"]
        if "embedding" in chunk_cols:
            sets.append("embedding = NULL")
        if "metadata_json" in chunk_cols:
            sets.append("metadata_json = COALESCE(metadata_json, '{}'::jsonb) || jsonb_build_object("
                        "'refused_reason', CAST(:why AS TEXT), 'chunk_type_before', chunk_type, "
                        "'refused_at', now()::text)")
        for doc_id, why in refused:
            n = conn.execute(text(f"UPDATE document_chunk SET {', '.join(sets)} WHERE document_id = :id"
                                  " AND chunk_type IN ('fulltext_section', 'full_text')"),
                             {"id": doc_id, "why": why}).rowcount
            conn.execute(text("UPDATE literature_document SET fulltext_outcome = 'refused',"
                              " fulltext_refused_reason = :why, fulltext_errors = 0 WHERE id = :id"),
                         {"id": doc_id, "why": why})
            out["applied"] += int(bool(n))
        if conn.execute(text("SELECT to_regclass('document_search') IS NOT NULL")).scalar():
            conn.execute(text("UPDATE document_search SET stale = TRUE WHERE document_id = ANY(CAST(:ids AS bigint[]))"),
                         {"ids": [i for i, _w in refused]})
    logger.warning(f"flag_refused_fulltexts: {out['applied']} full texts relabelled {REFUSED_CHUNK_TYPE} "
                   f"({out['by_reason']})")
    return out


@app.post("/admin/fulltext/flag-refused")
def flag_refused_fulltexts_route(dry_run: bool = Query(True), after_id: int = Query(0, ge=0),
                                 limit: int = Query(500, ge=1, le=5000),
                                 _: None = Depends(require_api_key)) -> dict[str, Any]:
    """The cleanup of the landing pages stored as full texts (`flag_refused_fulltexts`), one
    page of articles per call: a dry run by default, which changes nothing; `dry_run=false`
    relabels the refused ones. Page with `next_after_id` until it is null. The script
    scripts/flag_landing_page_fulltexts.py loops over the pages and adds them up."""
    return flag_refused_fulltexts(dry_run=dry_run, after_id=after_id, limit=limit)
