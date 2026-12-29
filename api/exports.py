"""Exports of a scenario's relevant articles: CSV, Excel, RIS, BibTeX, JSON, Markdown.

The relevant articles are the same set every tab uses (`_get_above_threshold_articles`:
included by a reviewer, or scored above the scenario threshold, never the excluded).
The formatters are pure generators over plain dicts, tested offline; the endpoint reads
the rows with every bibliographic field the file needs (PMID, source, URL, keywords) in
one statement.

Nothing is held whole in memory (WP-19, audit A7-18): the article count is read first,
for the `X-Article-Count` header, the JSON `meta` and the Markdown heading, then the rows
come over a server-side cursor in the same snapshot, a few hundred at a time, and each
text format leaves row by row. The workbook is written in openpyxl's write-only mode to a
spooled file (memory up to `XLSX_SPOOL_BYTES`, then disk) and sent from there.
"""
from __future__ import annotations

import csv
import io
import json
import re
import tempfile
from typing import Any, Iterable, Iterator

from fastapi import HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import text
from starlette.background import BackgroundTask

from .core import app, engine, logger, say
from .notices import notice_sql
from .search import _combined_query_text
from .sources import split_author_name
from .scenario_store import (CORPUS_IDS_MAX, _get_scenario_rerank_threshold, _get_scenario_threshold,
                             _get_user_scenario_or_404, relevance_order_sql,
                             relevant_gate_sql, screening_status_sql, threshold_provenance)
from .study_design import raw_design_sql

EXPORT_FORMATS = ("csv", "xlsx", "ris", "bibtex", "json", "md")
_CONTENT_TYPES = {
    "csv": "text/csv; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "ris": "application/x-research-info-systems; charset=utf-8",
    "bibtex": "application/x-bibtex; charset=utf-8",
    "json": "application/json; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
}
_EXTENSIONS = {"csv": "csv", "xlsx": "xlsx", "ris": "ris", "bibtex": "bib", "json": "json", "md": "md"}

#: Rows read from the server-side cursor per round trip.
EXPORT_FETCH_ROWS = 500
#: Characters of a text file gathered before a chunk leaves for the client.
EXPORT_CHUNK_CHARS = 64 * 1024
#: Bytes of a workbook kept in memory before its spooled file moves to disk.
XLSX_SPOOL_BYTES = 8 * 1024 * 1024
#: Bytes of a workbook read from its file per chunk sent.
XLSX_SEND_BYTES = 256 * 1024
#: Seconds an export's snapshot may wait, idle in its transaction, between two reads of its
#: rows before the server ends it. A response never read to its end (a client gone, an
#: object kept alive by an error) otherwise held its connection and its locks until the
#: garbage collector came, and a schema change on the table waited behind it.
EXPORT_IDLE_IN_TRANSACTION_S = 600

#: The article's LiteRev ID, as every screen shows it (the chip beside each article) and as
#: every file that lists articles writes it, in a column of this name: `LR` and the article's
#: id, the same in the corpus, cluster, concept, selection, screening and extraction files.
#: A reviewer finds a row of the cluster workbook from the screen, and the other way round,
#: by this one value. The extraction workbook takes the same prefix by default.
ARTICLE_ID_PREFIX = "LR"
ARTICLE_ID_COLUMN = "ID"


def article_ref(doc_id: Any, prefix: str = ARTICLE_ID_PREFIX) -> str:
    """`LR12345` for the article 12345, "" without an id. Pure."""
    if doc_id is None or str(doc_id).strip() == "":
        return ""
    return f"{prefix}{int(doc_id)}"


# One row per article, the same columns in every tabular format. `rerank_score` sits next
# to the cosine because a file that carries a score the screen shows can be checked
# against it. It no longer drives the order: with the cross-encoder off the rows follow the
# cosine (relevance_order_sql), and the column is then the record of what was once paid for.
# The ID comes first, the key a lookup between two files (VLOOKUP, a join) needs.
EXPORT_COLUMNS = (
    ARTICLE_ID_COLUMN, "rank", "title", "authors", "year", "journal", "doi", "pmid", "url", "source",
    "study_design", "similarity_score", "rerank_score", "quality_score", "citation_count",
    "screening_status", "notice", "keywords", "pico_population", "pico_intervention", "pico_comparator",
    "pico_outcome", "abstract",
)


def _pico(a: dict, key: str) -> str:
    pj = a.get("pico_json")
    if isinstance(pj, str):
        try:
            pj = json.loads(pj)
        except Exception:
            pj = None
    return str((pj or {}).get(key) or "") if isinstance(pj, dict) else ""


def _ris_value(value: Any) -> str:
    """Une étiquette RIS tient sur UNE ligne : un retour à la ligne dans un titre ou un
    résumé coupait l'enregistrement en deux et l'import s'arrêtait là."""
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _ris_doi(doi: str) -> str:
    """Le DOI nu : Zotero attend « 10.xxxx/yyy », pas une URL ni un préfixe « doi: »."""
    d = _ris_value(doi)
    d = re.sub(r"(?i)^\s*(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", d)
    return d


def _article_url(a: dict) -> str:
    # `url` n'est pas toujours une URL : un cinquième à un tiers des notices y portent un
    # DOI nu (« 10.1016/… »), hérité d'une source qui n'a pas d'autre adresse. La colonne
    # `url` de l'export, le tag UR du RIS et les liens Markdown étaient alors des chaînes
    # sur lesquelles rien ne clique. Ce qui ne commence pas par http est traité pour ce
    # que c'est.
    _u = str(a.get("url") or "").strip()
    if _u.lower().startswith(("http://", "https://")):
        return _u
    if _u:
        _d = _ris_doi(_u)
        if _d.startswith("10."):
            return f"https://doi.org/{_d}"
        if _u.isdigit():                      # un PMID écrit dans la colonne url
            return f"https://pubmed.ncbi.nlm.nih.gov/{_u}/"
    if a.get("doi"):
        # Le DOI est parfois stocké déjà sous forme d'URL : le préfixer sans le
        # normaliser donnait « https://doi.org/https://doi.org/10.… », un lien mort.
        return f"https://doi.org/{_ris_doi(a['doi'])}"
    if a.get("pmid"):
        return f"https://pubmed.ncbi.nlm.nih.gov/{a['pmid']}/"
    return ""


def export_rows(articles: Iterable[dict], include_abstract: bool = True) -> list[dict]:
    """Plain export rows (strings and numbers only), in relevance order. Pure."""
    return list(iter_export_rows(articles, include_abstract))


def iter_export_rows(articles: Iterable[dict], include_abstract: bool = True) -> Iterator[dict]:
    """`export_rows` one row at a time: the routes hand it the rows of a server-side cursor,
    so that no list of the subset is ever built. Pure."""
    for i, a in enumerate(articles, 1):
        yield _export_row(i, a, include_abstract)


def _export_row(i: int, a: dict, include_abstract: bool) -> dict:
    """The export row of article `a`, ranked `i`. Pure."""
    return {
        ARTICLE_ID_COLUMN: article_ref(a.get("id")),
        "rank": i,
        # The database integer, kept for the JSON and the BibTeX key; the files show the ID.
        "id": a.get("id"),
        "title": (a.get("title") or "").strip(),
        "authors": (a.get("authors") or "").strip(),
        "year": a.get("year"),
        "journal": (a.get("journal") or "").strip(),
        "doi": (a.get("doi") or "").strip(),
        "pmid": str(a.get("pmid") or "").strip(),
        "url": _article_url(a),
        "source": (a.get("source") or "").strip(),
        "study_design": (a.get("study_design") or _pico(a, "study_design") or "").strip(),
        "similarity_score": (round(float(a["similarity_score"]), 4)
                             if a.get("similarity_score") is not None else None),
        "rerank_score": (round(float(a["rerank_score"]), 4)
                         if a.get("rerank_score") is not None else None),
        "language": (a.get("language") or "").strip(),
        "quality_score": (round(float(a["quality_score"]), 3)
                          if a.get("quality_score") is not None else None),
        "citation_count": a.get("citation_count"),
        "screening_status": a.get("screening_status") or "",
        # Retracted, under an expression of concern or corrected, with the date of the notice.
        "notice": " ".join(str(v) for v in ((a.get("notice") or {}).get("kind"),
                                            (a.get("notice") or {}).get("date")) if v),
        "keywords": (a.get("keywords") or "").strip() if isinstance(a.get("keywords"), str)
                    else "; ".join(str(k) for k in (a.get("keywords") or [])),
        "pico_population": _pico(a, "P"),
        "pico_intervention": _pico(a, "I"),
        "pico_comparator": _pico(a, "C"),
        "pico_outcome": _pico(a, "O"),
        "abstract": (a.get("abstract") or "").strip() if include_abstract else "",
    }


#: Ce qu'un tableur lit comme une formule en tête de cellule : `=`, `+`, `-`, `@`, ou une
#: tabulation ou un retour chariot devant l'un d'eux. Un titre ou un champ PICO est un
#: texte importé (sources publiques, modèle) : celui qui commençait ainsi s'exécutait à
#: l'ouverture du fichier (audit A8-34). La cellule garde son texte, précédé d'une
#: apostrophe, la convention des tableurs pour « ceci est du texte ».
_FORMULA_LEAD = ("=", "+", "-", "@", "\t", "\r")


def _formula_safe(value: Any) -> Any:
    """`value` telle qu'une cellule CSV peut la porter sans devenir une formule : une
    chaîne qui commence par un caractère de `_FORMULA_LEAD` reçoit une apostrophe devant ;
    les nombres et le reste passent inchangés."""
    if isinstance(value, str) and value.startswith(_FORMULA_LEAD):
        return "'" + value
    return value


def to_csv(rows: Iterable[dict]) -> str:
    return "\ufeff" + "".join(iter_csv(rows))      # BOM: Excel opens UTF-8 accents correctly


def iter_csv(rows: Iterable[dict]) -> Iterator[str]:
    """The CSV body (header, then one line per row), a chunk of about EXPORT_CHUNK_CHARS
    characters at a time; the BOM is the caller's, at the first byte. Pure."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(EXPORT_COLUMNS), extrasaction="ignore", lineterminator="\r\n")
    w.writeheader()
    for r in rows:
        w.writerow({k: ("" if r.get(k) is None else _formula_safe(r.get(k))) for k in EXPORT_COLUMNS})
        if buf.tell() >= EXPORT_CHUNK_CHARS:
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate()
    yield buf.getvalue()


def to_json(rows: Iterable[dict], meta: dict | None = None) -> str:
    return "".join(iter_json(rows, meta))


def iter_json(rows: Iterable[dict], meta: dict | None = None) -> Iterator[str]:
    """`json.dumps({"meta": meta, "articles": rows}, ensure_ascii=False, indent=2)` written
    one article at a time, to the same characters: each article is dumped alone and
    indented to its depth (a JSON string holds no raw line break, so indenting by line is
    exact). Pure."""
    def _dump(obj: Any) -> str:
        return json.dumps(obj, ensure_ascii=False, indent=2, default=str)

    yield "{\n  \"meta\": " + _dump(meta or {}).replace("\n", "\n  ") + ",\n  \"articles\": ["
    first = True
    for r in rows:
        yield ("\n" if first else ",\n") + "    " + _dump(r).replace("\n", "\n    ")
        first = False
    yield "]\n}" if first else "\n  ]\n}"


def _author_names(authors: str) -> list[str]:
    """Each author of a stored list, as stored. Pure.

    The library joins its names by « ; » (`stored_authors`), the new ones written "Family,
    Given". A list with no « ; » (one author, or a comma-joined list from an older upload)
    is cut at its commas, a part made of one word being the family name of the part after
    it ("Smith, John"): "Li X, Müller T, Wang Y" is three authors. The old split cut only
    before "Capitalised Capital" and merged "Li X, Müller T" or "Smith J, de Souza M"."""
    text_ = (authors or "").strip()
    if not text_:
        return []
    if re.search(r"[;\n]", text_):
        return [p.strip() for p in re.split(r"[;\n]", text_) if p.strip()]
    out: list[str] = []
    for part in (p.strip() for p in text_.split(",")):
        if not part:
            continue
        if out and len(out[-1].split()) == 1 and "," not in out[-1]:
            out[-1] = f"{out[-1]}, {part}"
        else:
            out.append(part)
    return out


def _authors_list(authors: str) -> list[str]:
    """Each author of a stored list, family name first, without the comma ("Smith John"):
    the form a numbered reference prints (report.format_reference). Pure."""
    return [" ".join(p for p in split_author_name(n) if p) for n in _author_names(authors)]


#: Sources whose names were stored given name first, before the ingestion wrote "Family,
#: Given" ("John Smith"): OpenAlex, Semantic Scholar, CORE.
_GIVEN_FIRST_SOURCES = ("openalex", "semantic", "core")


def ris_authors(r: dict) -> list[str]:
    """The row's authors as "Family, Given", the form RIS (`AU`) and BibTeX (`author`) read
    without guessing: a name stored before that form is split in its source's order
    (`split_author_name`). Pure."""
    src = (r.get("source") or "").strip().lower()
    given_first = any(k in src for k in _GIVEN_FIRST_SOURCES)
    out = []
    for n in _author_names(r.get("authors") or ""):
        family, given = split_author_name(n, given_first=given_first)
        out.append(f"{family}, {given}" if given else family)
    return out


# Le type RIS d'un enregistrement. Zotero crée un objet par type et n'affiche pas les
# mêmes champs pour chacun : tout exporter en JOUR rangeait les préprints et les
# recommandations parmi les articles de revue, avec un « journal » qui n'existe pas.
_RIS_PREPRINT = ("biorxiv", "medrxiv", "arxiv", "preprint", "ssrn", "research square", "osf")
_RIS_TYPE_BY_DESIGN = (
    ("guideline", "RPRT"), ("recommandation", "RPRT"), ("report", "RPRT"),
    ("rapport", "RPRT"), ("thesis", "THES"), ("thèse", "THES"),
    ("clinical trial registration", "DATA"), ("registre", "DATA"),
)


def _ris_type(r: dict) -> str:
    """JOUR par défaut ; UNPB pour un préprint, RPRT pour une recommandation ou un
    rapport. Lu sur la source puis sur le type d'étude, tous deux en minuscules."""
    src = (r.get("source") or "").strip().lower()
    if any(p in src for p in _RIS_PREPRINT):
        return "UNPB"
    design = (r.get("study_design") or "").strip().lower()
    if any(p in design for p in _RIS_PREPRINT):
        return "UNPB"
    for needle, ty in _RIS_TYPE_BY_DESIGN:
        if needle in design:
            return ty
    return "JOUR"


def to_ris(rows: Iterable[dict]) -> str:
    return "".join(iter_ris(rows))


def iter_ris(rows: Iterable[dict]) -> Iterator[str]:
    """RIS importable tel quel par Zotero, EndNote et Mendeley.

    Les écarts qui empêchaient Zotero de lire ces fichiers correctement :

    - le journal était écrit en `JO`, que Zotero range dans « Abrév. de revue » ; les
      références arrivaient donc SANS publication, le champ qui sert à les citer. Le
      titre de publication est `T2` (et `JF` pour les logiciels qui ne lisent que lui) ;
    - les enregistrements se suivaient sans ligne vide. `ER  - ` suivi immédiatement du
      `TY` du suivant n'est pas conforme et EndNote comme Mendeley s'y arrêtent ;
    - tout sortait en `TY  - JOUR`, y compris les préprints et les recommandations ;
    - un retour à la ligne resté dans un titre ou un résumé coupait l'enregistrement ;
    - le DOI pouvait partir sous forme d'URL, que Zotero ne reconnaît pas comme un DOI.

    Le PMID suit la convention de l'export RIS de PubMed lui-même (`DB  - PubMed`,
    `AN  - <pmid>`), que Zotero range dans Archive et Loc. dans l'archive.

    Un enregistrement à la fois (WP-19) : le fichier sort au fil des lignes lues.
    """
    first = True
    for r in rows:
        # Ligne vide entre deux enregistrements, et fin de fichier après le dernier.
        yield ("" if first else "\r\n\r\n") + _ris_record(r)
        first = False
    if not first:
        yield "\r\n"


def _ris_record(r: dict) -> str:
    """Les lignes RIS d'UN enregistrement, de `TY` à `ER`. Pur."""
    ty = _ris_type(r)
    lines = [f"TY  - {ty}"]
    # `ID` is RIS's own reference identifier; the note below repeats it, since Zotero keeps
    # the notes and not that tag.
    if r.get(ARTICLE_ID_COLUMN):
        lines.append(f"ID  - {r[ARTICLE_ID_COLUMN]}")
    title = _ris_value(r.get("title"))
    if title:
        lines.append(f"TI  - {title}")
    for au in ris_authors(r):
        lines.append(f"AU  - {_ris_value(au)}")
    if r.get("year"):
        lines.append(f"PY  - {r['year']}")
    journal = _ris_value(r.get("journal"))
    if journal and ty == "JOUR":
        # T2 pour Zotero (publicationTitle), JF pour les importeurs qui ne lisent
        # que lui. JO est réservé à l'ABRÉVIATION et n'est donc plus écrit.
        lines.append(f"T2  - {journal}")
        lines.append(f"JF  - {journal}")
    elif journal:
        # Préprint ou rapport : le « journal » est le dépôt ou l'organisme.
        lines.append(f"PB  - {journal}")
    doi = _ris_doi(r.get("doi") or "")
    if doi:
        lines.append(f"DO  - {doi}")
    if r.get("pmid"):
        lines.append("DB  - PubMed")
        lines.append(f"AN  - {_ris_value(r['pmid'])}")
    if r.get("url"):
        lines.append(f"UR  - {_ris_value(r['url'])}")
    if r.get("language"):
        lines.append(f"LA  - {_ris_value(r['language'])}")
    # TOUS les mots-clés : le CSV, l'XLSX et le BibTeX les gardaient tous, le RIS
    # s'arrêtait au vingtième sans le dire.
    for kw in [k.strip() for k in (r.get("keywords") or "").split(";") if k.strip()]:
        lines.append(f"KW  - {_ris_value(kw)}")
    if r.get("abstract"):
        lines.append(f"AB  - {_ris_value(r['abstract'])}")
    notes = [f"ID {r[ARTICLE_ID_COLUMN]}"] if r.get(ARTICLE_ID_COLUMN) else []
    # Le cosinus est une similarité, pas « la pertinence » : l'ordre du fichier est
    # celui du reclassement quand il existe, qui part avec lui.
    if _score_note(r):
        notes.append(_score_note(r))
    if r.get("study_design"):
        notes.append(f"design {_ris_value(r['study_design'])}")
    if notes:
        lines.append(f"N1  - LiteRev: {', '.join(notes)}")
    lines.append("ER  - ")
    return "\r\n".join(lines)


def _bib_escape(s: str) -> str:
    return (s or "").replace("\\", "\\textbackslash{}").replace("{", "\\{").replace("}", "\\}")


def _bib_key(r: dict) -> str:
    first = (ris_authors(r) or ["anon"])[0].split(",")[0]
    first = re.sub(r"[^A-Za-z]", "", first) or "anon"
    return f"{first.lower()}{r.get('year') or 'nd'}_{r.get('id')}"


def _score_note(r: dict) -> str:
    """Les deux scores, chacun sous son nom : « relevance » désignait le cosinus."""
    bits = []
    if r.get("similarity_score") is not None:
        bits.append(f"cosine similarity {r['similarity_score']}")
    if r.get("rerank_score") is not None:
        bits.append(f"rerank score {r['rerank_score']}")
    return ", ".join(bits)


def _bib_note(r: dict) -> str:
    """`LiteRev ID LR7, cosine similarity 0.81`: the ID a reference manager keeps in its note."""
    bits = [f"ID {r[ARTICLE_ID_COLUMN]}"] if r.get(ARTICLE_ID_COLUMN) else []
    if _score_note(r):
        bits.append(_score_note(r))
    return f"LiteRev {', '.join(bits)}" if bits else ""


def to_bibtex(rows: Iterable[dict]) -> str:
    return "".join(iter_bibtex(rows))


def iter_bibtex(rows: Iterable[dict]) -> Iterator[str]:
    """One `@article` per row, a blank line between two, a line break after the last. Pure."""
    first = True
    for r in rows:
        fields = [("title", r["title"]), ("author", " and ".join(ris_authors(r))),
                  ("year", str(r.get("year") or "")), ("journal", r.get("journal") or ""),
                  ("doi", r.get("doi") or ""), ("url", r.get("url") or ""),
                  ("keywords", r.get("keywords") or ""), ("abstract", r.get("abstract") or ""),
                  ("language", r.get("language") or ""),
                  ("note", _bib_note(r))]
        body = ",\n".join(f"  {k} = {{{_bib_escape(v)}}}" for k, v in fields if v)
        yield ("" if first else "\n\n") + f"@article{{{_bib_key(r)},\n{body}\n}}"
        first = False
    if not first:
        yield "\n"


def to_markdown(rows: Iterable[dict], title: str = "", provenance: list[str] | None = None) -> str:
    rows = list(rows)
    return "".join(iter_markdown(rows, title, provenance, len(rows)))


def iter_markdown(rows: Iterable[dict], title: str = "", provenance: list[str] | None = None,
                  n: int = 0) -> Iterator[str]:
    """The Markdown list, an article at a time. `n` is the number of rows, counted before
    them: the heading states it. Pure."""
    lines = [f"# {title}".rstrip(), ""] if title else []
    # « relevant articles » quel que soit le sous-ensemble : un export fait à seuil zéro
    # s'annonçait ainsi, et un export par cluster aussi.
    lines.append(f"{int(n)} articles, most relevant first.")
    lines.append("")
    if provenance:
        lines += [f"> {ln}" for ln in provenance] + [""]
    yield "\n".join(lines)
    for r in rows:
        head = f"{r['rank']}. **{r['title']}**"
        meta = ", ".join(x for x in (r.get("authors"), str(r.get("year") or ""), r.get("journal")) if x)
        link = f" [{r['doi'] or 'link'}]({r['url']})" if r.get("url") else ""
        lines = [f"{head}{link}"]
        ref = f"`{r[ARTICLE_ID_COLUMN]}`" if r.get(ARTICLE_ID_COLUMN) else ""
        if meta or ref:
            lines.append("   " + " · ".join(x for x in (ref, meta) if x))
        extras = []
        if _score_note(r):
            extras.append(_score_note(r))
        if r.get("study_design"):
            extras.append(r["study_design"])
        if extras:
            lines.append(f"   _{' · '.join(extras)}_")
        lines.append("")
        yield "\n" + "\n".join(lines)


#: Les caractères de contrôle qu'un classeur XML ne peut pas porter. openpyxl lève
#: IllegalCharacterError au premier d'entre eux : UN titre ou UN résumé importé avec un
#: \x0b ou un \x1f faisait échouer l'export entier. Même classe que celle d'openpyxl.
_XLSX_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _xlsx_safe(value: Any) -> Any:
    """La valeur telle qu'une cellule peut la porter : les chaînes perdent leurs
    caractères de contrôle interdits, le reste passe inchangé."""
    return _XLSX_ILLEGAL.sub("", value) if isinstance(value, str) else value


def to_xlsx(rows: Iterable[dict], sheet_title: str = "Relevant articles",
            provenance: list[str] | None = None) -> bytes:
    buf = io.BytesIO()
    write_xlsx(rows, buf, sheet_title, provenance)
    return buf.getvalue()


#: Column widths of the workbook; 12 for the others.
_XLSX_WIDTHS = {"title": 60, "authors": 40, "journal": 28, "abstract": 80, "url": 36, "doi": 24,
                "pico_population": 30, "pico_intervention": 30, "pico_comparator": 24,
                "pico_outcome": 30}


def xlsx_cell(ws, value: Any) -> Any:
    """`value` as a cell of the write-only sheet `ws` can hold it: forbidden control characters
    dropped (`_xlsx_safe`), and a string that starts with "=" kept as text. openpyxl records
    such a string as a FORMULA: the cell stays text, shown as is and never evaluated (audit
    A8-34)."""
    value = _xlsx_safe(value)
    if isinstance(value, str) and value.startswith("="):
        from openpyxl.cell import WriteOnlyCell
        cell = WriteOnlyCell(ws, value=value)
        cell.data_type = "s"
        return cell
    return value


def write_xlsx(rows: Iterable[dict], out, sheet_title: str = "Relevant articles",
               provenance: list[str] | None = None) -> int:
    """The workbook of `rows`, written to the file object `out` in openpyxl's write-only
    mode: each row goes to the sheet's own temporary file as it comes, and strings are
    written inline, so the memory held does not grow with the rows (WP-19, audit A7-18).
    Returns the number of rows written. Pure but for the temporary files."""
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter
    wb = Workbook(write_only=True)
    # Un titre de feuille refuse aussi []:*?/\ ; le nom du scénario peut en porter.
    ws = wb.create_sheet(re.sub(r"[\[\]:*?/\\]", " ", _xlsx_safe(sheet_title))[:31].strip() or "Articles")
    # En écriture seule, les largeurs et le volet figé se posent AVANT la première ligne.
    for i, col in enumerate(EXPORT_COLUMNS, 1):
        ws.column_dimensions[get_column_letter(i)].width = _XLSX_WIDTHS.get(col, 12)
    ws.freeze_panes = "A2"
    ws.append(list(EXPORT_COLUMNS))

    n = 0
    for r in rows:
        ws.append([xlsx_cell(ws, r.get(k)) for k in EXPORT_COLUMNS])
        n += 1
    ws.auto_filter.ref = f"A1:{get_column_letter(len(EXPORT_COLUMNS))}{n + 1}"
    # La provenance sur sa propre FEUILLE : en l'écrivant au-dessus du tableau, on
    # casserait le filtre automatique et la première ligne d'en-têtes.
    if provenance:
        _ps = wb.create_sheet("Provenance")
        _ps.column_dimensions["A"].width = 120
        _ps.append(["LiteRev export"])
        for _ln in provenance:
            _ps.append([_xlsx_safe(_ln)])
    wb.save(out)
    return n


def provenance_lines(meta: dict | None) -> list[str]:
    """Ce qu'un fichier doit porter pour se lire SEUL : quel scénario, quelle requête,
    quel sous-ensemble, quels seuils, et la phrase de couverture.

    Seul le JSON recevait `meta`. Les cinq autres formats partaient sans une ligne de
    provenance, si bien qu'un CSV de 190 lignes et un CSV de 640 lignes du même scénario
    étaient indistinguables, et que le Markdown appelait « relevant articles » n'importe
    quel sous-ensemble, y compris un export fait à seuil zéro."""
    m = meta or {}
    out: list[str] = []
    if m.get("scenario"):
        out.append(f"Scenario: {m['scenario']}" + (f" ({m['scenario_id']})" if m.get("scenario_id") else ""))
    if m.get("query"):
        out.append(f"Query: {m['query']}")
    if m.get("subset_label"):
        out.append(f"Subset: {m['subset_label']} ({m.get('n_articles', 0)} articles)")
    _thr, _rthr = m.get("similarity_threshold"), m.get("rerank_threshold")
    if _thr is not None:
        # Un seuil que personne n'a réglé est le point de départ de l'outil, pas une
        # décision de la revue : le fichier le dit.
        out.append(f"Similarity threshold: {_thr}"
                   + (" (default, not chosen)" if m.get("threshold_chosen") is False else "")
                   + (f" | rerank threshold: {_rthr}" if _rthr else "")
                   + (" | WARNING: threshold 0 means the WHOLE corpus, not a relevant subset"
                      if (_thr == 0 and not _rthr) else ""))
    if m.get("unscored") is not None:
        out.append(f"Unscored: {m['unscored']} articles without a similarity score "
                   f"(outside the relevant set until scored, unless included by hand)")
    if m.get("include_abstract") is False:
        out.append("Abstracts: not included in this file")
    if m.get("coverage"):
        out.append(f"Coverage: {m['coverage']}")
    if m.get("generated_at"):
        out.append(f"Generated: {m['generated_at']}")
    if out:
        out.append(f"{ARTICLE_ID_COLUMN}: {ARTICLE_ID_PREFIX} and the article's LiteRev id, as the app shows it "
                   "beside each article and as every LiteRev export writes it.")
    return out


def render_export(fmt: str, rows: Iterable[dict], title: str, meta: dict | None = None) -> bytes:
    """Bytes of the export in `fmt`, whole. Pure (openpyxl for xlsx). The routes do not use
    it: they stream (`stream_export`, `write_xlsx`); it is the same file in one piece."""
    if fmt == "xlsx":
        return to_xlsx(rows, title, provenance_lines(meta))
    rows = list(rows)
    return b"".join(stream_export(fmt, rows, title, meta, len(rows)))


def stream_export(fmt: str, rows: Iterable[dict], title: str, meta: dict | None, n: int) -> Iterator[bytes]:
    """The file in `fmt` (any but xlsx), in UTF-8 chunks of about EXPORT_CHUNK_CHARS
    characters, as `rows` arrive. `n` is the number of rows, counted before them (the
    Markdown heading states it; the JSON reads it in `meta`). Pure.

    The provenance block goes where the format has room for it without a reader taking it
    for data: the JSON `meta`, a BibTeX comment, a Markdown quote (the workbook's own sheet,
    `write_xlsx`). A CSV keeps its header on line 1 and a RIS file holds references only:
    "# Scenario: ..." lines before the header broke pandas, R and the screening tools
    (Rayyan, Covidence), and a `TY  - GEN` provenance record was imported as one more
    reference (audit reporting_living-9). Their name says the scenario, the subset and the
    count; the same export as JSON, XLSX or Markdown carries the rest."""
    return _chunked(_text_parts(fmt, rows, title, meta, n))


def _text_parts(fmt: str, rows: Iterable[dict], title: str, meta: dict | None, n: int) -> Iterator[str]:
    prov = provenance_lines(meta)
    if fmt == "csv":
        # Le BOM reste au PREMIER octet : Excel ne détecte l'UTF-8 que là. L'en-tête suit
        # aussitôt, en ligne 1 : aucun lecteur de CSV ne saute des lignes de commentaire.
        yield "\ufeff"
        yield from iter_csv(rows)
    elif fmt == "json":
        yield from iter_json(rows, meta)
    elif fmt == "ris":
        # Des références, et rien d'autre : RIS n'a pas de commentaire, et une notice de
        # provenance s'importait comme une référence de plus.
        yield from iter_ris(rows)
    elif fmt == "bibtex":
        yield "".join(f"% {ln}\n" for ln in prov) + ("\n" if prov else "")
        yield from iter_bibtex(rows)
    elif fmt == "md":
        yield from iter_markdown(rows, title, prov, n)
    else:
        raise ValueError(fmt)


def _chunked(parts: Iterable[str]) -> Iterator[bytes]:
    """`parts` gathered into chunks of about EXPORT_CHUNK_CHARS characters, in UTF-8: a
    chunk per article would be thousands of tiny writes. Pure."""
    pending: list[str] = []
    size = 0
    for part in parts:
        if not part:
            continue
        pending.append(part)
        size += len(part)
        if size >= EXPORT_CHUNK_CHARS:
            yield "".join(pending).encode("utf-8")
            pending, size = [], 0
    if pending:
        yield "".join(pending).encode("utf-8")


def _export_extra_fields(ids: list[int]) -> dict[int, dict]:
    """PMID, source, URL, keywords and language of the articles, for rows handed in without
    them (`_complete_rows`): the routes' own statements carry them (without the language,
    the RIS `LA` tag was never written)."""
    if not ids:
        return {}
    out: dict[int, dict] = {}
    try:
        with engine.connect() as conn:
            for r in conn.execute(text(
                "SELECT id, pmid, source, url, keywords, language FROM literature_document "
                "WHERE id = ANY(:ids)"
            ), {"ids": [int(i) for i in ids]}).mappings():
                out[int(r["id"])] = dict(r)
    except Exception as _e:                                  # a database without `url`, say
        logger.warning(f"export extra fields: {_e}")
    return out


def _export_link_fields(scenario_id: str, ids: list[int]) -> dict[int, dict]:
    """The scenario's own scores of the articles that a row does not already carry: the
    relevance query reads the cosine but not the rerank score that orders it."""
    if not ids:
        return {}
    out: dict[int, dict] = {}
    try:
        with engine.connect() as conn:
            for r in conn.execute(text(
                "SELECT document_id AS id, rerank_score FROM article_scenarios "
                "WHERE scenario_id = :sid AND document_id = ANY(:ids)"
            ), {"sid": scenario_id, "ids": [int(i) for i in ids]}).mappings():
                out[int(r["id"])] = {"rerank_score": r["rerank_score"]}
    except Exception as _e:                                  # noqa: BLE001 - a detail, never the export
        logger.warning(f"export link fields: {_e}")
    return out


#: What a row needs beyond the relevance query's columns.
_EXTRA_FIELDS = ("pmid", "source", "url", "keywords", "language")


def _complete_rows(scenario_id: str, articles: Iterable[dict]) -> Iterator[dict]:
    """The rows as `export_rows` reads them, in their order. The routes' statements carry
    every field; a list handed in by another module may lack the bibliographic fields or
    the rerank score, and gets them here, EXPORT_FETCH_ROWS rows at a time, never the whole
    subset at once."""
    batch: list[dict] = []
    for a in articles:
        batch.append(a)
        if len(batch) >= EXPORT_FETCH_ROWS:
            yield from _complete_batch(scenario_id, batch)
            batch = []
    if batch:
        yield from _complete_batch(scenario_id, batch)


def _complete_batch(scenario_id: str, batch: list[dict]) -> list[dict]:
    lacking = [a["id"] for a in batch if any(k not in a for k in _EXTRA_FIELDS)]
    if lacking:
        extra = _export_extra_fields(lacking)
        for a in batch:
            a.update({k: v for k, v in (extra.get(int(a["id"])) or {}).items() if k != "id"})
    _without_rerank = [a["id"] for a in batch if "rerank_score" not in a]
    if _without_rerank:
        links = _export_link_fields(scenario_id, _without_rerank)
        for a in batch:
            a.setdefault("rerank_score", (links.get(int(a["id"])) or {}).get("rerank_score"))
    return batch


def _slug(s: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", (s or "").strip()).strip("-").lower()
    return s[:60] or "scenario"


def _normalize_format(fmt: str) -> str:
    """Le format demandé, ou 400. `bib` est un alias courant de `bibtex`."""
    fmt = (fmt or "csv").lower()
    if fmt == "bib":
        fmt = "bibtex"
    if fmt not in EXPORT_FORMATS:
        raise HTTPException(status_code=400,
                            detail=f"format must be one of {', '.join(EXPORT_FORMATS)}")
    return fmt


# ── The rows of a file: counted, then read, in ONE snapshot ──────────────────
# Every column an export row reads, in one statement: the names of
# `_get_above_threshold_articles`, so that `export_rows` sees no difference between a
# subset and the relevant corpus, plus the bibliographic fields and the rerank score that a
# second query used to fetch by identifiers. Built at the call: the order reads the
# cross-encoder switch, and a module constant would have frozen it at import, so an export
# could have ranked otherwise than the screen that asked for it.
_EXPORT_FROM = """
    FROM literature_document d
    JOIN article_scenarios ars ON ars.document_id = d.id AND ars.scenario_id = :sid"""


#: The databases that returned the record to THIS review's search, when it kept them; else the
#: one that first brought it to the library, whichever review that was for.
_FOUND_IN = """COALESCE((SELECT replace(srd.sources, ' ', '; ') FROM search_returned_docs srd
                         WHERE srd.scenario_id = ars.scenario_id AND srd.document_id = d.id
                           AND srd.sources IS NOT NULL LIMIT 1), d.source)"""


def _export_columns_sql(design: str = "d.study_design", include_abstract: bool = True) -> str:
    abstract = "d.abstract" if include_abstract else "CAST(NULL AS TEXT) AS abstract"
    return (f"d.id, d.title, d.year, d.journal, d.authors, d.doi, {design} AS study_design,"
            f" d.citation_count, d.quality_score, {abstract}, d.pico_json,"
            f" {screening_status_sql('d', 'ars')} AS screening_status,"
            f" ars.similarity_score, ars.rerank_score,"
            f" d.pmid, {_FOUND_IN} AS source, d.url, d.keywords, d.language, {notice_sql('d')} AS notice")


def open_snapshot():
    """A connection whose reads all see ONE snapshot (REPEATABLE READ), ended by the server
    after EXPORT_IDLE_IN_TRANSACTION_S idle in its transaction. The caller closes it."""
    conn = engine.connect().execution_options(isolation_level="REPEATABLE READ")
    try:
        conn.execute(text(f"SET LOCAL idle_in_transaction_session_timeout = "
                          f"'{int(EXPORT_IDLE_IN_TRANSACTION_S)}s'"))
    except BaseException:
        conn.close()
        raise
    return conn


class SnapshotRows:
    """The rows of one file, and their number, read in ONE snapshot (REPEATABLE READ): the
    count goes in the `X-Article-Count` header, the JSON `meta` and the Markdown heading
    before the first row leaves, and an article scored in between cannot make the file
    disagree with its own heading. `counts` holds any further count asked (`extra_counts`,
    named FILTER predicates over the same rows' FROM) and `ids` the identifiers of the rows
    when asked (`want_ids`).

    Iterating reads the rows over a server-side cursor, EXPORT_FETCH_ROWS at a time, and
    gives the connection back at the end; `close()` gives it back at any point (the
    response's background task calls it, in case the client left before the end)."""

    def __init__(self, where: str, params: dict[str, Any], *, order: str,
                 design: str = "d.study_design", include_abstract: bool = True,
                 extra_counts: dict[str, str] | None = None, want_ids: bool = False):
        self._sql = f"""
            SELECT {_export_columns_sql(design, include_abstract)}
            {_EXPORT_FROM}
            WHERE {where}
            ORDER BY {order}
        """
        counts = ", ".join(["COUNT(*) AS n"] + [f"COUNT(*) FILTER (WHERE {pred}) AS {name}"
                                                 for name, pred in (extra_counts or {}).items()])
        self._params = params
        self._conn = open_snapshot()
        try:
            got = self._conn.execute(text(f"SELECT {counts} {_EXPORT_FROM} WHERE {where}"),
                                     params).mappings().first() or {}
            self.counts = {k: int(v or 0) for k, v in dict(got).items()}
            self.count = self.counts.pop("n", 0)
            self.ids: list[int] = ([int(i) for i in self._conn.execute(
                text(f"SELECT d.id {_EXPORT_FROM} WHERE {where}"), params).scalars()]
                if want_ids else [])
        except BaseException:
            self.close()
            raise

    def __iter__(self) -> Iterator[dict]:
        conn = self._conn
        if conn is None:
            return
        try:
            result = conn.execute(text(self._sql), self._params,
                                  execution_options={"stream_results": True,
                                                     "max_row_buffer": EXPORT_FETCH_ROWS})
            for part in result.mappings().partitions(EXPORT_FETCH_ROWS):
                for r in part:
                    yield dict(r)
        finally:
            self.close()

    def close(self) -> None:
        conn, self._conn = getattr(self, "_conn", None), None
        if conn is not None:
            try:
                conn.close()                                  # rolls the read back
            except Exception as e:                            # noqa: BLE001 - nothing was written
                logger.debug(f"export snapshot close: {e}")

    def __del__(self) -> None:
        self.close()


def open_relevant_rows(scenario_id: str, threshold: float, include_abstract: bool = True) -> SnapshotRows:
    """The relevant articles of a scenario at `threshold`: the gate and the order of
    `_get_above_threshold_articles` (and so of the Corpus tab), the resolved design."""
    return SnapshotRows(relevant_gate_sql("d", "ars", ":thr"), {"sid": scenario_id, "thr": threshold},
                        order=relevance_order_sql("d", "ars", ":thr"),
                        design=f"NULLIF({raw_design_sql('d')}, '')", include_abstract=include_abstract)


def included_final_sql(doc: str = "d", link: str = "ars") -> str:
    """The studies included at the LAST screening stage the scenario reached, a WHERE
    predicate over `doc` and `link` (article_scenarios). Pure.

    Before any full-text vote: the records whose review decision is `included` (a reviewer's,
    the two reviewers' agreement, an arbitration). Once the full-text stage has a vote
    (`fulltext_stage.fulltext_started`): only those the full text included, never a record
    still awaiting its full-text decision (it keeps `included` on its link until then). The
    relevant set is something else: everything above the similarity threshold not excluded,
    judged or not, which the analyses read."""
    started = ("EXISTS (SELECT 1 FROM fulltext_screening fts WHERE fts.scenario_id = :sid"
               " AND (fts.reviewer_1_status IS NOT NULL OR fts.reviewer_2_status IS NOT NULL))")
    included_ft = (f"EXISTS (SELECT 1 FROM fulltext_screening fti WHERE fti.scenario_id = {link}.scenario_id"
                   f" AND fti.document_id = {link}.document_id AND fti.final_status = 'included')")
    return (f"{doc}.is_duplicate IS NOT TRUE AND {screening_status_sql(doc, link)} = 'included'"
            f" AND (NOT {started} OR {included_ft})")


def open_included_rows(scenario_id: str, threshold: float, include_abstract: bool = True) -> SnapshotRows:
    """The studies included at the last screening stage reached (`included_final_sql`), in
    the order of the relevant set, and how many records of the relevant set are not among
    them (`counts["n_relevant"]`)."""
    return SnapshotRows(included_final_sql("d", "ars"), {"sid": scenario_id, "thr": threshold},
                        order=relevance_order_sql("d", "ars", ":thr"),
                        design=f"NULLIF({raw_design_sql('d')}, '')", include_abstract=include_abstract)


def open_corpus_rows(scenario_id: str, threshold: float, include_abstract: bool = True) -> SnapshotRows:
    """Every article of a scenario's corpus but the duplicates, relevant or not, and how many
    are relevant at `threshold` (`counts["n_relevant"]`)."""
    return SnapshotRows("d.is_duplicate IS NOT TRUE", {"sid": scenario_id, "thr": threshold},
                        order=relevance_order_sql("d", "ars"), include_abstract=include_abstract,
                        extra_counts={"n_relevant": relevant_gate_sql("d", "ars", ":thr")})


def open_rows_by_ids(scenario_id: str, ids: list[int], include_abstract: bool = True,
                     want_ids: bool = False) -> SnapshotRows:
    """Les articles de CE scénario parmi `ids`, dans l'ordre de pertinence de l'app.

    Bornée au scénario par le JOIN : un identifiant qui ne lui appartient pas est
    simplement absent du résultat, jamais exporté. C'est ce qui permet d'ouvrir un
    export générique par identifiants sans en faire une fuite du corpus entier."""
    return SnapshotRows("d.id = ANY(:ids) AND d.is_duplicate IS NOT TRUE",
                        {"sid": scenario_id, "ids": [int(i) for i in ids]},
                        order=relevance_order_sql("d", "ars"), include_abstract=include_abstract,
                        want_ids=want_ids)


def articles_export_response(scenario_id: str, fmt: str, articles: Iterable[dict],
                             include_abstract: bool, *, subset: str, subset_label: str,
                             coverage: str = "", extra_meta: dict | None = None,
                             threshold: float | None = None, n_articles: int | None = None,
                             on_close=None) -> Response:
    """Rend N'IMPORTE QUEL sous-ensemble d'articles dans les six formats.

    Les formateurs étaient déjà purs ; seule la SÉLECTION des lignes était câblée sur le
    corpus pertinent. Ce noyau la prend en paramètre, de sorte qu'un cluster, un concept,
    une réponse du RAG ou une sélection à la main produisent exactement le même fichier,
    avec les mêmes colonnes.

    `coverage` : ce que le sous-ensemble couvre ET ce qu'il ne couvre pas (un cluster est
    tiré d'une projection plafonnée, pas du corpus entier). Il part dans les métadonnées
    du fichier, pas seulement dans l'interface : un export qui circule seul doit porter
    ses propres limites.

    `articles` may be a list, or the rows of a `SnapshotRows` with their number in
    `n_articles` (counted first) and its `close` in `on_close`: the file then leaves as
    the rows are read (WP-19). A list is a whole subset in memory; the routes of this
    module never pass one."""
    fmt = _normalize_format(fmt)
    row = _get_user_scenario_or_404(scenario_id)
    if n_articles is None:
        articles = list(articles)
        n_articles = len(articles)
    title = str(row.get("name") or scenario_id)
    from datetime import datetime as _dt, timezone as _tz
    # Les SEUILS qui ont défini ce sous-ensemble. Sans eux, `?threshold=0` rendait le
    # corpus entier sous l'étiquette « tous les articles pertinents du scénario », et
    # rien dans le fichier ne permettait de s'en apercevoir.
    _thr = _get_scenario_threshold(scenario_id) if threshold is None else float(threshold)
    _rthr = _get_scenario_rerank_threshold(scenario_id)
    # Choisi : posé par une personne, ou donné explicitement à cet export. Et combien
    # d'articles restent hors du sous-ensemble faute de score.
    _prov = threshold_provenance(scenario_id)
    if threshold is not None:
        _prov["threshold_chosen"] = True
    # La recherche ENTIÈRE, toutes facettes : `query` ne porte que la première.
    meta = {"scenario_id": scenario_id, "scenario": title,
            "query": _combined_query_text(row.get("query"), row.get("sub_queries"), row.get("combinator")),
            "n_articles": int(n_articles), "format": fmt,
            "subset": subset, "subset_label": subset_label,
            "similarity_threshold": _thr, "rerank_threshold": _rthr,
            "threshold_chosen": _prov["threshold_chosen"], "unscored": _prov["unscored"],
            "include_abstract": bool(include_abstract),
            "generated_at": _dt.now(_tz.utc).isoformat(timespec="seconds")}
    if coverage:
        meta["coverage"] = coverage
    meta.update(extra_meta or {})
    doc_title = title if subset == "relevant" else f"{title} - {subset_label}"
    rows = iter_export_rows(_complete_rows(scenario_id, articles), include_abstract=include_abstract)
    filename = f"{_slug(title)}_{_slug(subset_label)}_{int(n_articles)}.{_EXTENSIONS[fmt]}"
    headers = {"Content-Disposition": f'attachment; filename="{filename}"',
               "X-Article-Count": str(int(n_articles)),
               "X-Export-Subset": subset}
    if fmt == "xlsx":
        return _xlsx_response(rows, doc_title, provenance_lines(meta), headers, on_close)
    return StreamingResponse(stream_export(fmt, rows, doc_title, meta, int(n_articles)),
                             media_type=_CONTENT_TYPES[fmt], headers=headers,
                             background=BackgroundTask(on_close) if on_close else None)


def _xlsx_response(rows: Iterable[dict], title: str, provenance: list[str], headers: dict,
                   on_close=None) -> Response:
    """The workbook written to a spooled file (in memory up to XLSX_SPOOL_BYTES, then on
    disk), the rows read to their end and the snapshot given back, then the file sent in
    chunks of XLSX_SEND_BYTES. A zip cannot be streamed while it is being written: its
    directory comes last."""
    return send_spooled_xlsx(lambda out: write_xlsx(rows, out, title, provenance), headers, on_close)


def send_spooled_xlsx(write, headers: dict, on_close=None) -> Response:
    """The workbook `write(file)` writes, sent from a spooled file (memory up to
    XLSX_SPOOL_BYTES, then disk) in chunks of XLSX_SEND_BYTES; `on_close` runs once it is
    written, or failed (the snapshot given back)."""
    spool = tempfile.SpooledTemporaryFile(max_size=XLSX_SPOOL_BYTES)
    try:
        write(spool)
        spool.seek(0, io.SEEK_END)
        size = spool.tell()
        spool.seek(0)
    except BaseException:
        spool.close()
        raise
    finally:
        if on_close:
            on_close()

    def _send() -> Iterator[bytes]:
        try:
            while True:
                chunk = spool.read(XLSX_SEND_BYTES)
                if not chunk:
                    break
                yield chunk
        finally:
            spool.close()

    return StreamingResponse(_send(), media_type=_CONTENT_TYPES["xlsx"],
                             headers={**headers, "Content-Length": str(size)},
                             background=BackgroundTask(spool.close))


def _snapshot_response(snap: SnapshotRows, build) -> Response:
    """`build()`, with the snapshot given back if it raises before a response holds it."""
    try:
        return build()
    except BaseException:
        snap.close()
        raise


def relevant_articles_export(scenario_id: str, fmt: str, threshold: float | None,
                             include_abstract: bool) -> Response:
    fmt = _normalize_format(fmt)
    _get_user_scenario_or_404(scenario_id)
    thr = _get_scenario_threshold(scenario_id) if threshold is None else float(threshold)
    # Le second seuil, dans la phrase de couverture aussi : elle définissait « pertinent »
    # par la seule similarité alors qu'un seuil de rerank posé retire des articles.
    _rthr = float(_get_scenario_rerank_threshold(scenario_id) or 0.0)
    _rerank = (f" et, quand il a été calculé, au-dessus du seuil de reclassement "
               f"(cross-encoder) {_rthr:.2f}" if _rthr > 0 else "")
    _rerank_en = (f" and, where computed, above the rerank (cross-encoder) threshold "
                  f"{_rthr:.2f}" if _rthr > 0 else "")
    snap = open_relevant_rows(scenario_id, thr, include_abstract)
    # Ce que l'ensemble EST, et ce qu'il n'est pas : les articles que lisent les analyses,
    # jugés ou non, pas les études finalement incluses (audit reporting_living-13), qui ont
    # leur propre export (`/included/export`). Dans la langue de l'interface.
    return _snapshot_response(snap, lambda: articles_export_response(
        scenario_id, fmt, snap, include_abstract, threshold=threshold,
        n_articles=snap.count, on_close=snap.close,
        subset="relevant", subset_label="relevant-articles",
        coverage=say(
            f"Evidence set of the scenario (the articles the analyses read): above the "
            f"similarity threshold{_rerank_en}, or included by a reviewer, never the excluded. "
            f"Records not yet screened are in it: these are NOT the final included studies "
            f"(see the export of the included studies).",
            f"Ensemble de preuves du scénario (les articles que lisent les analyses) : "
            f"au-dessus du seuil de similarité{_rerank}, ou inclus par un relecteur, jamais "
            f"les exclus. Les notices pas encore triées y sont : ce ne sont PAS les études "
            f"finalement incluses (voir l'export des études incluses).")))


@app.get("/user-scenarios/{scenario_id}/relevant/export")
def export_user_scenario_relevant(
    scenario_id: str,
    format: str = Query("csv"),
    threshold: float | None = None,
    include_abstract: bool = True,
) -> Response:
    """The relevant articles of a scenario as a file: csv, xlsx, ris (Zotero, EndNote,
    Mendeley), bibtex, json or md. Same set and same order as the Corpus tab."""
    return relevant_articles_export(scenario_id, format, threshold, include_abstract)


def included_articles_export(scenario_id: str, fmt: str, include_abstract: bool) -> Response:
    """The studies included at the last screening stage reached (`included_final_sql`): the
    table of included studies a review reports, beside the relevant set the analyses read.
    The coverage says which stage decided, and how many records still wait for it."""
    fmt = _normalize_format(fmt)
    _get_user_scenario_or_404(scenario_id)
    thr = float(_get_scenario_threshold(scenario_id) or 0.0)
    from .fulltext_stage import fulltext_prisma
    ft = fulltext_prisma(scenario_id, thr)
    snap = open_included_rows(scenario_id, thr, include_abstract)
    if ft:
        stage = "full_text"
        awaiting = int(ft.get("awaiting") or 0)
        coverage = say(
            f"Studies included in the review: those the full-text stage included "
            f"({snap.count}). {int(ft.get('assessed') or 0)} records were assessed at full text, "
            f"{int(ft.get('excluded') or 0)} excluded"
            + (f", and {awaiting} still await their full-text decision: they are not in this "
               f"file until it is taken." if awaiting else "."),
            f"Études incluses dans la revue : celles que l'étape du texte intégral a incluses "
            f"({snap.count}). {int(ft.get('assessed') or 0)} notices ont été évaluées en texte "
            f"intégral, {int(ft.get('excluded') or 0)} exclues"
            + (f", et {awaiting} attendent encore leur décision en texte intégral : elles ne "
               f"sont pas dans ce fichier tant qu'elle n'est pas prise." if awaiting else "."))
    else:
        stage = "title_abstract"
        coverage = say(
            f"Studies included in the review: those a reviewer included at title and abstract "
            f"({snap.count}); the full-text stage has no decision yet. Records above the "
            f"similarity threshold that nobody screened are not in this file (they are in the "
            f"export of the relevant articles).",
            f"Études incluses dans la revue : celles qu'un relecteur a incluses sur titre et "
            f"résumé ({snap.count}) ; l'étape du texte intégral n'a encore aucune décision. "
            f"Les notices au-dessus du seuil de similarité que personne n'a triées ne sont pas "
            f"dans ce fichier (elles sont dans l'export des articles pertinents).")
    return _snapshot_response(snap, lambda: articles_export_response(
        scenario_id, fmt, snap, include_abstract, n_articles=snap.count, on_close=snap.close,
        subset="included", subset_label="included-studies", coverage=coverage,
        extra_meta={"screening_stage": stage,
                    "fulltext_awaiting": int(ft.get("awaiting") or 0) if ft else None}))


@app.get("/user-scenarios/{scenario_id}/included/export")
def export_user_scenario_included(scenario_id: str, format: str = Query("csv"),
                                  include_abstract: bool = True) -> Response:
    """The studies included in the review, at the last screening stage reached (full text once
    it has a vote, else title and abstract), as a file in the six formats: the table of
    included studies, which the relevant set (`/relevant/export`) is not."""
    return included_articles_export(scenario_id, format, include_abstract)


# ── Le corpus ENTIER d'une recherche ─────────────────────────────────────────
# La page de recherche exportait les 200 lignes de son aperçu, avec des colonnes
# héritées que le corpus construit en direct ne porte pas (toutes vides). Elle passe
# désormais par le serveur : les pertinents (ci-dessus), ou tout ce que la recherche a
# trouvé, pertinent ou non (ici). `?threshold=0` sur l'export des pertinents n'en tient
# pas lieu : il garde la porte, donc écarte les exclus et ce que le seuil de rerank retire.

def corpus_articles_export(scenario_id: str, fmt: str, include_abstract: bool) -> Response:
    fmt = _normalize_format(fmt)
    _get_user_scenario_or_404(scenario_id)
    thr = float(_get_scenario_threshold(scenario_id) or 0.0)
    snap = open_corpus_rows(scenario_id, thr, include_abstract)
    n_relevant = snap.counts.get("n_relevant", 0)
    return _snapshot_response(snap, lambda: articles_export_response(
        scenario_id, fmt, snap, include_abstract, n_articles=snap.count, on_close=snap.close,
        subset="corpus", subset_label="whole-corpus",
        coverage=say(f"The WHOLE corpus of the search ({snap.count} articles, duplicates "
                     f"removed): above the threshold or not, screening exclusions included "
                     f"(column screening_status). {n_relevant} are relevant (similarity "
                     f"threshold {thr:.2f}, or included by hand): those are what the analyses read.",
                     f"Le corpus ENTIER de la recherche ({snap.count} articles, doublons "
                     f"retirés) : au-dessus du seuil ou non, exclus au screening compris "
                     f"(colonne screening_status). {n_relevant} sont pertinents (seuil de "
                     f"similarité {thr:.2f}, ou inclus à la main) : ce sont eux que lisent "
                     f"les analyses."),
        extra_meta={"n_relevant": n_relevant}))


@app.get("/user-scenarios/{scenario_id}/corpus/export")
def export_user_scenario_corpus(scenario_id: str, format: str = Query("csv"),
                                include_abstract: bool = True) -> Response:
    """Every article a search found, relevant or not, in the six formats, in the
    relevance order of the app. The relevant subset is `/relevant/export`."""
    return corpus_articles_export(scenario_id, format, include_abstract)


# ─── Exports de SOUS-ENSEMBLES du corpus ─────────────────────────────────────
# Partout où l'application découpe le corpus (clusters, carte des concepts, réponse du
# RAG, sélection à la main), on doit pouvoir sortir la liste des articles correspondante,
# dans les mêmes six formats et avec les mêmes colonnes que l'export des pertinents. Les
# formateurs ne changent pas : seule la sélection des lignes diffère.

@app.get("/user-scenarios/{scenario_id}/clusters/{cluster_id}/export")
def export_scenario_cluster(
    scenario_id: str,
    cluster_id: int,
    format: str = Query("csv"),
    lang: str | None = Query(None),
    include_abstract: bool = True,
) -> Response:
    """Les articles d'UN cluster, dans le format demandé.

    Le cache de clustering conserve TOUS les points avec leur identifiant de document
    (seule la charge utile servie est sous-échantillonnée pour l'affichage), donc
    l'export d'un cluster est complet POUR CE CLUSTER.

    En revanche le clustering lui-même ne porte que sur les `CLUSTER_MAX_DOCS` articles
    les plus pertinents : c'est une projection bornée par la mémoire, pas une extraction.
    Le fichier le dit dans ses métadonnées, pour qu'un export qui circule seul ne se lise
    pas comme « tous les articles de ce thème »."""
    from .clustering import CLUSTER_MAX_DOCS, _load_viz_cache

    fmt = _normalize_format(format)
    _get_user_scenario_or_404(scenario_id)
    # `_load_viz_cache` prend la CLÉ du cache ("clustering"), pas le nom de colonne :
    # lui passer "clustering_json" levait un KeyError et l'export échouait toujours.
    cache = _load_viz_cache(scenario_id, "clustering")
    if not cache or not cache.get("clusters"):
        raise HTTPException(status_code=404,
                            detail=say("No clustering yet for this scenario: open the Clusters "
                                       "tab to compute it, then try again.",
                                       "Aucun clustering en cache pour ce scénario : ouvrez "
                                       "l'onglet Clusters pour le calculer, puis réessayez."))
    match = next((c for c in cache["clusters"]
                  if isinstance(c, dict) and int(c.get("cluster_id", -99)) == int(cluster_id)), None)
    if match is None:
        _known = sorted(int(c.get("cluster_id")) for c in cache["clusters"]
                        if isinstance(c, dict) and c.get("cluster_id") is not None)
        raise HTTPException(status_code=404,
                            detail=say(f"Unknown cluster {cluster_id} (available: {_known}).",
                                       f"Cluster {cluster_id} inconnu (disponibles : {_known})."))
    ids = [int(p["id"]) for p in (match.get("points") or [])
           if isinstance(p, dict) and p.get("id") is not None]
    snap = open_rows_by_ids(scenario_id, ids, include_abstract)
    _name = str(match.get("cluster_name") or f"cluster-{cluster_id}")
    _n_clustered = int(cache.get("n_docs") or 0)
    _n_eligible = int(cache.get("n_docs_total") or _n_clustered)
    # Le total du cache est le sous-ensemble pertinent ENTIER, articles sans résumé
    # compris : ceux-là ne peuvent pas être placés sur la carte, et le fichier le dit.
    _no_abs = int(cache.get("n_docs_no_abstract") or 0)
    coverage = say(
        f"Articles of the cluster \"{_name}\" ({snap.count}). The clustering covers "
        f"{_n_clustered} of {_n_eligible} relevant articles: a projection capped at "
        f"CLUSTER_MAX_DOCS={CLUSTER_MAX_DOCS} (the most relevant), not the whole corpus"
        + (f", and {_no_abs} article(s) without an abstract are not in it" if _no_abs else "")
        + ". For the full list of relevant articles, use the corpus export.",
        f"Articles du cluster « {_name} » ({snap.count}). Le clustering porte sur "
        f"{_n_clustered} articles sur {_n_eligible} pertinents : c'est une projection "
        f"plafonnée à CLUSTER_MAX_DOCS={CLUSTER_MAX_DOCS} (les plus pertinents), pas le "
        f"corpus entier"
        + (f", et {_no_abs} article(s) sans résumé n'y figurent pas" if _no_abs else "")
        + ". Pour la liste complète des articles pertinents, utilisez l'export du corpus."
    )
    # Un clustering calculé AVANT le dernier mouvement du corpus décrit le corpus d'avant :
    # il est refusé pour un découpage (`subsets._cluster_membership`), et il était exporté
    # sans un mot (audit A7-17). Le fichier le dit, avec les deux dates.
    _stale = bool(cache.get("stale"))
    if _stale:
        _built, _moved = str(cache.get('built_at'))[:10], str(cache.get('corpus_moved_at'))[:10]
        coverage += say(f" WARNING: this clustering was computed on {_built}, before the corpus "
                        f"last moved ({_moved}): this group describes the corpus of before, not the "
                        "current relevant subset. Recompute the clustering for an up-to-date group.",
                        f" ATTENTION : ce clustering a été calculé le {_built}, "
                        f"avant le dernier mouvement du corpus ({_moved}) : "
                        "ce groupe décrit le corpus d'avant, pas le sous-ensemble pertinent actuel. "
                        "Recalculez le clustering pour un groupe à jour.")
    return _snapshot_response(snap, lambda: articles_export_response(
        scenario_id, fmt, snap, include_abstract, n_articles=snap.count, on_close=snap.close,
        subset="cluster", subset_label=_slug(_name) or f"cluster-{cluster_id}",
        coverage=coverage,
        extra_meta={"cluster_id": int(cluster_id), "cluster_name": _name,
                    "clustering_lang": cache.get("lang") or lang,
                    "n_docs_clustered": _n_clustered, "n_docs_eligible": _n_eligible,
                    "top_words": match.get("top_words") or [],
                    "cluster_summary": match.get("summary") or "",
                    "clustering_stale": _stale,
                    "clustering_built_at": cache.get("built_at"),
                    "corpus_moved_at": cache.get("corpus_moved_at")}))


def _csv_set(value: str | None) -> set[str]:
    return {p.strip().lower() for p in (value or "").split(",") if p.strip()}


@app.get("/user-scenarios/{scenario_id}/concepts/export")
def export_scenario_concept_subset(
    scenario_id: str,
    concepts: str | None = Query(None, description="type:label, séparés par « | ». Ex: pathogen:dengue virus|vector:Aedes albopictus"),
    mode: str = Query("any", pattern="^(any|all)$"),
    format: str = Query("csv"),
    include_abstract: bool = True,
    composed: bool = Query(False, description="La carte telle que composée : tous les concepts de l'index, moins les filtres ci-dessous."),
    exclude_types: str | None = Query(None, description="Types masqués, séparés par des virgules (avec composed)."),
    min_count: int = Query(1, ge=1, description="Nombre minimal d'articles d'un concept (avec composed)."),
    exclude: str | None = Query(None, description="Concepts retirés à la main, type:label séparés par « | » (avec composed)."),
) -> Response:
    """Les articles derrière un concept, une SÉLECTION de concepts, ou la carte COMPOSÉE.

    `concepts` + `mode=any` : les articles citant AU MOINS UN des concepts (l'union).
    `mode=all` : ceux qui les citent TOUS (l'intersection, ce qu'on veut pour « les
    articles où ce pathogène ET ce vecteur apparaissent ensemble »).
    `composed=true` (sans `concepts`) : la carte telle que l'utilisateur l'a composée,
    c'est-à-dire tous les concepts moins les types masqués, ceux de moins de `min_count`
    articles et ceux retirés à la main. Toujours l'union.

    Tout se résout sur l'index COMPLET des concepts des articles pertinents, jamais sur
    la carte servie : ses soixante noeuds, ses quatorze concepts par type à l'écran et
    ses quarante articles par noeud sont des coupes d'affichage, et en hériter ici
    produisait un fichier amputé sans le dire (ou un 404 pour un concept bien présent
    dans le corpus). Les concepts sont désignés par `type:label` (le libellé canonique
    anglais, ou toute graphie qui s'y ramène) et non par leur identifiant de noeud, qui
    n'est qu'une position dans un calcul donné."""
    from .concept_table import scenario_synonyms  # lazy, as the other concept readings
    from .knowledge_graph import _concept_rows, parse_concept_refs, select_concepts

    fmt = _normalize_format(format)
    _get_user_scenario_or_404(scenario_id)
    try:
        wanted = parse_concept_refs((concepts or "").split("|"))
        removed = parse_concept_refs((exclude or "").split("|"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if not wanted and not composed:
        raise HTTPException(status_code=400, detail=say("No concept was asked for.", "Aucun concept demandé."))

    rows, n_total = _concept_rows(scenario_id)
    sel = select_concepts(rows, concepts=wanted or None, mode=mode,
                          exclude_types=_csv_set(exclude_types), min_count=min_count,
                          exclude=removed, synonyms=scenario_synonyms(scenario_id))
    if sel["missing"]:
        raise HTTPException(
            status_code=404,
            detail=say(f"Concept(s) not found in the relevant articles: {', '.join(sel['missing'])}. "
                       "The labels are the map's (canonical English).",
                       f"Concept(s) absent(s) des articles pertinents : {', '.join(sel['missing'])}. "
                       "Les libellés sont ceux de la carte (anglais canonique)."))
    snap = open_rows_by_ids(scenario_id, sorted(sel["ids"]), include_abstract)
    _basis = say(f"Computed on the FULL concept index of the {sel['n_with_concepts']} relevant "
                 f"articles that carry concepts (of {n_total}), without the map's display cuts "
                 f"(nodes drawn, concepts per type, articles per node).",
                 f"Calculé sur l'index COMPLET des concepts des {sel['n_with_concepts']} articles "
                 f"pertinents porteurs de concepts (sur {n_total}), sans les coupes d'affichage "
                 f"de la carte (noeuds dessinés, concepts par type, articles par noeud).")
    _desc = say(sel.get("description_en") or sel["description"], sel["description"])
    if wanted:
        labels = sel["labels"]
        coverage = say(f"Articles citing {_desc} ({snap.count}). {_basis}",
                       f"Articles citant {_desc} ({snap.count}). {_basis}")
        subset_label = _slug("-".join(labels)) or "concepts"
    else:
        labels = []
        coverage = say(f"Articles of the concept map as composed ({snap.count}): "
                       f"{_desc}, that is {sel['n_concepts']} concepts. {_basis}",
                       f"Articles de la carte des concepts telle que composée ({snap.count}) : "
                       f"{_desc}, soit {sel['n_concepts']} concepts. {_basis}")
        subset_label = "concept-map"
    return _snapshot_response(snap, lambda: articles_export_response(
        scenario_id, fmt, snap, include_abstract, n_articles=snap.count, on_close=snap.close,
        subset="concepts", subset_label=subset_label,
        coverage=coverage,
        extra_meta={"concepts": labels, "mode": mode if wanted else "any",
                    "composed": not wanted,
                    "concept_filter": (None if wanted else
                                       {"exclude_types": sorted(_csv_set(exclude_types)),
                                        "min_count": int(min_count),
                                        "exclude": [f"{t}:{lab}" for t, lab in removed]}),
                    "n_concepts": sel["n_concepts"],
                    "n_with_concepts": sel["n_with_concepts"],
                    "n_total": n_total}))


@app.get("/user-scenarios/{scenario_id}/articles/export")
def export_scenario_article_ids(
    scenario_id: str,
    ids: str = Query(..., description="Identifiants d'articles séparés par des virgules."),
    format: str = Query("csv"),
    label: str = Query("selection", description="Nom du sous-ensemble, pour le fichier."),
    include_abstract: bool = True,
) -> Response:
    """Export d'une LISTE EXPLICITE d'articles de ce scénario.

    C'est l'export générique : il sert les sources d'une réponse du RAG (qui portent leur
    `document_id`), une carte des concepts filtrée à l'écran, une sélection faite à la
    main, et tout découpage à venir, sans qu'il faille un endpoint de plus à chaque fois.

    Borné au scénario : un identifiant qui ne lui appartient pas n'est pas exporté, il est
    signalé dans `X-Missing-Ids`. La réponse ne peut donc pas servir à extraire le corpus
    d'un autre scénario en devinant des identifiants.

    Au-delà d'un millier d'identifiants, la ligne de requête dépasse ce que nginx accepte
    (414) : la variante POST ci-dessous prend la même liste dans le corps."""
    try:
        wanted = [int(x) for x in (ids or "").replace(" ", "").split(",") if x]
    except ValueError:
        raise HTTPException(status_code=400, detail=say("`ids` must be a list of integers separated by commas.",
                                                        "`ids` doit être une liste d'entiers séparés par des virgules.")) from None
    return _article_ids_export(scenario_id, wanted, format, label, include_abstract)


@app.post("/user-scenarios/{scenario_id}/articles/export")
def export_scenario_article_ids_post(scenario_id: str, payload: dict[str, Any]) -> Response:
    """La même sélection explicite, la liste dans le CORPS : `{"ids": [...], "format":
    "csv", "label": "selection", "include_abstract": true}`. Une lecture comme le GET,
    donc sans clé ; elle existe parce qu'une carte filtrée ou une grosse sélection
    dépasse la longueur d'URL qu'accepte le proxy."""
    raw = payload.get("ids")
    if isinstance(raw, str):
        raw = raw.replace(" ", "").split(",")
    try:
        wanted = [int(x) for x in (raw or []) if str(x).strip()]
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=say("`ids` must be a list of integers.",
                                                        "`ids` doit être une liste d'entiers.")) from None
    return _article_ids_export(scenario_id, wanted, str(payload.get("format") or "csv"),
                               str(payload.get("label") or "selection"),
                               payload.get("include_abstract") is not False)


def _article_ids_export(scenario_id: str, wanted: list[int], format: str, label: str,
                        include_abstract: bool) -> Response:
    """Le coeur partagé des deux variantes de l'export par identifiants."""
    if not wanted:
        raise HTTPException(status_code=400, detail=say("No identifier was given.", "Aucun identifiant fourni."))
    if len(wanted) > CORPUS_IDS_MAX:
        raise HTTPException(status_code=400, detail=say(f"Too many identifiers (at most {CORPUS_IDS_MAX}).",
                                                        f"Trop d'identifiants (maximum {CORPUS_IDS_MAX})."))
    fmt = _normalize_format(format)
    _get_user_scenario_or_404(scenario_id)
    # Les identifiants trouvés, lus dans le même instantané que les lignes : la liste des
    # écartés part dans l'en-tête, avant la première ligne.
    snap = open_rows_by_ids(scenario_id, wanted, include_abstract, want_ids=True)
    _found = set(snap.ids)
    _missing = [i for i in wanted if i not in _found]
    coverage = say(
        f"Explicit selection of {snap.count} article(s) of {len(wanted)} asked for."
        + (f" {len(_missing)} identifier(s) do not belong to this scenario and were left out."
           if _missing else ""),
        f"Sélection explicite de {snap.count} article(s) sur {len(wanted)} demandé(s)."
        + (f" {len(_missing)} identifiant(s) n'appartiennent pas à ce scénario et ont été "
           f"écartés." if _missing else "")
    )
    resp = _snapshot_response(snap, lambda: articles_export_response(
        scenario_id, fmt, snap, include_abstract, n_articles=snap.count, on_close=snap.close,
        subset="selection", subset_label=_slug(label) or "selection",
        coverage=coverage,
        extra_meta={"requested": len(wanted), "returned": snap.count,
                    "missing_ids": _missing[:100]}))
    if _missing:
        resp.headers["X-Missing-Ids"] = str(len(_missing))
    return resp
