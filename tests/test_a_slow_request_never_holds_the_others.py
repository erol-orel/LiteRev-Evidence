"""A slow request never holds the others, and an upload never holds the server's memory.

Audit of December 2026, group B. The API is one process with one event loop: a route written
`async def` that then blocks (a synchronous model call, a workbook parse, a query over every
relevant article) freezes every other request while it runs, `/health` and the other answers'
streams included. Four routes did:

  - the codebook annex reader, whose model call may last 240 s;
  - the assistant's streamed answer, whose counts, embedding call (up to 90 s) and digest ran
    before the first token;
  - the extraction template upload, which parsed two workbooks and moved every paper already
    read with one UPDATE each;
  - the model dataset upload, which read up to 25 MB with pandas.

Each now does its blocking work in the thread pool. The tests below run each route through the
real app and look at WHERE the blocking function ran: a function called on the event loop's
thread sees a running loop, one called in the thread pool does not.

And memory: every reader of an uploaded .xlsx or .docx refuses a file built to expand into
gigabytes before reading it (`check_office_archive`, the guard the extraction template had
alone), the template status cache keeps counts, one entry per review, and the Terrain cache
keeps at most `TERRAIN_CACHE_MAX_ENTRIES` coordinates.
"""
from __future__ import annotations

import ast
import asyncio
import io
import pathlib
import re
import time
import zipfile

import pytest

pytest.importorskip("fastapi")

from fastapi import HTTPException

from api import additions, assistant, codebook_reader, extraction_templates, model_data, review_import, terrain
from conftest import WRITE_HEADERS, app_client

API = pathlib.Path(__file__).resolve().parent.parent / "api"


def _on_the_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


class _Seen(Exception):
    """Raised by a fake once it has recorded where it ran: the route stops there."""


# ── The blocking work runs in the thread pool ────────────────────────────────

def test_the_codebook_annex_is_read_off_the_event_loop(monkeypatch):
    where: dict[str, bool] = {}

    def scenario(_sid):
        where["scenario"] = _on_the_event_loop()
        return {"id": _sid}

    def read(*_a, **_k):
        where["read"] = _on_the_event_loop()
        return {"nodes": [], "stored": False}

    monkeypatch.setattr(codebook_reader, "_get_user_scenario_or_404", scenario)
    monkeypatch.setattr(codebook_reader, "get_codebook", lambda _sid: None)
    monkeypatch.setattr(codebook_reader, "read_annex", read)
    r = app_client().post("/user-scenarios/usr-loop/codebook/read?filename=a.csv", headers=WRITE_HEADERS,
                          content=b"sheet,l1\n")
    assert r.status_code == 200, r.text[:300]
    assert where == {"scenario": False, "read": False}


def test_the_streamed_answer_prepares_off_the_event_loop_and_still_streams(monkeypatch):
    where: dict[str, bool] = {}

    def retrieve(*_a, **_k):
        where["retrieve"] = _on_the_event_loop()
        return assistant.Retrieval(rows=[], sources=[], embedded=False)

    def prompt(*_a, **_k):
        where["prompt"] = _on_the_event_loop()
        return assistant.PromptBlocks(system="s", user="u", digest_complete=True)

    monkeypatch.setattr(assistant, "retrieve", retrieve)
    monkeypatch.setattr(assistant, "prompt_blocks", prompt)
    body = app_client().post("/ask/stream/filtered", headers=WRITE_HEADERS,
                             json={"question": "avian influenza in cats"}).text
    assert where == {"retrieve": False, "prompt": False}
    # The answer still streams its events in order.
    assert body.index("event: meta") < body.index("event: sources") < body.index("event: error")


def test_the_streamed_route_keeps_every_query_inside_the_pooled_function():
    """Source pin: the access check, the counts, the retrieval and the prompt sit in the
    function the route hands to the thread pool, never on the route's own path."""
    import inspect
    src = inspect.getsource(assistant.ask_stream_filtered)
    head, rest = src.split("def _before_the_stream():", 1)
    pooled, after = rest.split("await run_in_threadpool(_before_the_stream)", 1)
    for call in ("require_scenario_access(", "engine.connect()", "retrieve(", "prompt_blocks(",
                 "_get_user_scenario_or_404(", "_get_scenario_threshold("):
        assert call in pooled, call
        assert call not in head and call not in after.split("async def event_generator")[0], call


def test_a_template_upload_is_parsed_and_stored_off_the_event_loop(monkeypatch):
    where: dict[str, bool] = {}

    def parse(*_a, **_k):
        where["parse"] = _on_the_event_loop()
        raise _Seen()

    monkeypatch.setattr(extraction_templates, "_get_user_scenario_or_404", lambda _sid: {"id": _sid})
    monkeypatch.setattr(extraction_templates, "_refuse_while_running", lambda _sid: None)
    monkeypatch.setattr(extraction_templates, "parse_template", parse)
    with pytest.raises(_Seen):
        app_client().post("/user-scenarios/usr-loop/extraction-template", headers=WRITE_HEADERS,
                          files={"file": ("t.xlsx", b"PK", "application/octet-stream")})
    assert where == {"parse": False}


def test_a_template_upload_moves_the_papers_read_in_one_statement():
    """The papers kept by a new version are written with one executemany, not a round trip each."""
    import inspect
    src = inspect.getsource(extraction_templates._store_uploaded_template)
    loop = src.split("for r in done:", 1)[1].split("if moved:", 1)[0]
    assert "c.execute(" not in loop
    assert "UPDATE template_extractions" in src.split("if moved:", 1)[1]


def test_a_model_dataset_is_read_and_stored_off_the_event_loop(monkeypatch):
    where: dict[str, bool] = {}

    def spec(_sid):
        where["spec"] = _on_the_event_loop()
        return {"data_template": {"columns": [{"name": "date"}]}}

    def store(*_a, **_k):
        where["store"] = _on_the_event_loop()
        return {"status": "stored"}

    monkeypatch.setattr(model_data, "_get_model_spec", spec)
    monkeypatch.setattr(model_data, "_store_model_dataset", store)
    r = app_client().post("/scenarios/usr-loop/model/data?auto_train=false", headers=WRITE_HEADERS,
                          files={"file": ("d.csv", b"date\n2026-01-01\n", "text/csv")})
    assert r.status_code == 200, r.text[:300]
    assert where == {"spec": False, "store": False}


# ── Every .xlsx and .docx upload is refused when built to expand ─────────────

def _workbook(cells: int) -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    for i in range(cells):
        ws.cell(row=i + 1, column=1, value=1)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _docx(paragraphs: int) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml",
                   "<w:document><w:body>" + "<w:p><w:r><w:t>x</w:t></w:r></w:p>" * paragraphs
                   + "</w:body></w:document>")
    return buf.getvalue()


def _with_doctype() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", '<!DOCTYPE x [<!ENTITY a "aaaa">]><w:document>&a;</w:document>')
    return buf.getvalue()


@pytest.fixture()
def small_bound(monkeypatch):
    """Every bound at 20 kB unzipped: a workbook of a few thousand cells stands for a bomb."""
    monkeypatch.setattr(additions, "OFFICE_MAX_UNZIPPED", 20_000)
    monkeypatch.setattr(codebook_reader, "ANNEX_MAX_UNZIPPED", 20_000)
    monkeypatch.setattr(extraction_templates, "_ARCHIVE_MAX_UNZIPPED", 20_000)


def test_the_guard_refuses_a_large_archive_a_doctype_and_what_is_no_zip():
    small = _workbook(3)
    additions.check_office_archive(small, ValueError("refused"))           # passes
    for bad, kw in ((small, {"max_unzipped": 100}), (small, {"max_parts": 1}),
                    (_with_doctype(), {}), (b"not a zip at all", {})):
        with pytest.raises(ValueError, match="refused"):
            additions.check_office_archive(bad, ValueError("refused"), **kw)


@pytest.mark.usefixtures("small_bound")
def test_every_reader_of_an_uploaded_workbook_refuses_one_too_large_once_unzipped(as_a_script):
    big = _workbook(3000)
    assert sum(i.file_size for i in zipfile.ZipFile(io.BytesIO(big)).infolist()) > 20_000
    with pytest.raises(ValueError, match="unzipped"):
        additions.parse_xlsx(big)
    with pytest.raises(ValueError, match="unzipped"):
        review_import.rows_from_table(big, "xlsx")
    with pytest.raises(ValueError, match="save it again as .xlsx"):
        codebook_reader._xlsx_text(big)
    with pytest.raises(ValueError, match="save it again from Word"):
        codebook_reader._docx_text(_docx(2000))
    with pytest.raises(HTTPException) as e:
        extraction_templates._check_archive(big)
    assert e.value.status_code == 422
    with pytest.raises(HTTPException) as e:
        model_data._store_model_dataset("usr-loop", "d.xlsx", "xlsx", big,
                                        {"data_template": {"columns": [{"name": "a"}]}}, False, "en")
    assert e.value.status_code == 400 and "unzipped" in str(e.value.detail)


def test_a_workbook_of_normal_size_is_still_read():
    small = _workbook(3)
    assert "1" in codebook_reader._xlsx_text(small)
    rows, _header = review_import.rows_from_table(small, "xlsx")
    assert isinstance(rows, list)
    assert "x" in codebook_reader._docx_text(_docx(3))


def _functions(path: pathlib.Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    src = path.read_text(encoding="utf-8")
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node.name, ast.get_source_segment(src, node) or ""


#: Readers of a workbook that was NOT just uploaded: the filled template is built from the file
#: stored at its upload, which `_check_archive` passed then.
_READS_A_STORED_FILE = {("extraction_templates", "build_filled_workbook")}


def test_no_reader_of_an_uploaded_office_file_skips_the_guard():
    reader = re.compile(r'\bread_excel\(|\bload_workbook\(|z\.read\("word/document\.xml"\)')
    seen = []
    for path in sorted(API.glob("*.py")):
        for name, src in _functions(path):
            if reader.search(src) and (path.stem, name) not in _READS_A_STORED_FILE:
                seen.append((path.stem, name))
                assert "check_office_archive(" in src or "_check_archive(" in src, (path.stem, name)
    assert ("additions", "parse_xlsx") in seen and ("codebook_reader", "_docx_text") in seen


# ── The caches are bounded ───────────────────────────────────────────────────

def test_the_template_status_cache_keeps_counts_one_entry_per_review(monkeypatch):
    versions = {"a": {"id": 1, "spec_sha": "v1"}, "b": {"id": 2, "spec_sha": "v1"}}
    reads: list[str] = []

    def papers(sid, _t):
        reads.append(sid)
        return [{"_state": "done", "abstract": "x" * 1000}]

    monkeypatch.setattr(extraction_templates, "active_template", lambda sid, **_k: versions.get(sid))
    monkeypatch.setattr(extraction_templates, "_papers", papers)
    monkeypatch.setattr(extraction_templates, "_template_view", lambda t: t)
    monkeypatch.setattr(extraction_templates, "_template_job_view", lambda _sid: None)
    monkeypatch.setattr(extraction_templates, "_status_cache", {})
    cache = extraction_templates._status_cache

    first = extraction_templates.status("a")
    assert extraction_templates.status("a")["counts"] == first["counts"] and reads == ["a"]
    # Counts only, never the papers and their abstracts.
    assert all(isinstance(v, int) for v in cache["a"][2].values())
    # A new version of the template replaces the entry instead of adding one beside it.
    versions["a"] = {"id": 1, "spec_sha": "v2"}
    extraction_templates.status("a")
    assert list(cache) == ["a"] and reads == ["a", "a"]
    # An entry past its TTL is swept at the next write, whichever review writes.
    cache["a"] = (time.monotonic() - extraction_templates._STATUS_TTL_S - 1, *cache["a"][1:])
    extraction_templates.status("b")
    assert list(cache) == ["b"]
    # A review without a template leaves nothing behind.
    versions.pop("b")
    extraction_templates.status("b")
    assert cache == {}


def test_deleting_a_template_forgets_its_status():
    import inspect
    assert "_forget_status(scenario_id)" in inspect.getsource(extraction_templates.delete_extraction_template)


def test_the_terrain_cache_keeps_at_most_its_bound_expired_entries_first(monkeypatch):
    monkeypatch.setattr(terrain, "TERRAIN_CACHE_MAX_ENTRIES", 4)
    monkeypatch.setattr(terrain, "_TERRAIN_CACHE", {})
    cache = terrain._TERRAIN_CACHE
    for i in range(10):
        terrain._cached(("meteo", i), lambda i=i: {"v": i})
    assert len(cache) == 4 and list(cache) == [("meteo", i) for i in range(6, 10)]
    # An expired entry goes before the oldest live one.
    cache[("meteo", 8)] = (time.monotonic() - 1, {"v": 8})
    terrain._cached(("meteo", 10), lambda: {"v": 10})
    assert ("meteo", 8) not in cache and ("meteo", 6) in cache and len(cache) == 4


def test_a_coordinate_off_the_earth_is_refused_before_any_call(monkeypatch):
    def refuse(*_a, **_k):
        raise AssertionError("a coordinate off the earth reached a third-party service")
    monkeypatch.setattr(terrain, "_get_json", refuse)
    monkeypatch.setattr(terrain, "_post_json", refuse)
    c = app_client()
    for url in ("/terrain/meteo?lat=91&lon=0", "/terrain/meteo?lat=0&lon=181",
                "/terrain/pharmacies?lat=-91&lon=0", "/terrain/geo?dest_lon=-200",
                "/terrain/climate?lat=1000"):
        assert c.get(url, headers=WRITE_HEADERS).status_code == 422, url
