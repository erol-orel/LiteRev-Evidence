"""A review already screened elsewhere can be brought into a scenario (api/review_import.py).

The ISS team screened 1,524 records in Rayyan before LiteRev ever saw them. Those
decisions are work: re-doing them by hand was the only way to put them into a scenario.
A screening export now carries them over, with the reason each exclusion gives.

Two rules are what these tests pin. A model never decides a paper's fate: the file is read
by column name, and the only question a model may answer is which column is which. And
nothing is overwritten in silence: a paper this scenario already decided otherwise is
reported as a conflict and left as it was unless the caller asks for the file to win, and
every import can be undone.
"""
import io
import json

import pytest

pytest.importorskip("fastapi")

import main
from conftest import app_client as _client, WRITE_HEADERS as KEY

SID = "import-decisions"
# Their export: one included, one excluded with a reason, one maybe, one they included
# that this corpus does not hold, and one row with nothing to decide.
EXPORT = (
    "Key,Title,Authors,DOI,PMID,Year,Decision,Exclusion Reason\n"
    "r1,Seroprevalence among poultry cullers in Lombardy,Rossi M,10.5555/imp.1,,2019,Included,\n"
    "r2,A recombinant vaccine candidate in mice,Bianchi L,10.5555/imp.2,,2020,Exclude: wrong population,Non-target population\n"
    "r3,Environmental persistence of H5N8 in manure,Weber K,10.5555/imp.3,,2021,Maybe,\n"
    "r4,An Embase-only paper this corpus never had,Verdi A,10.5555/imp.4,,2018,Included,\n"
    "r5,A row with no decision at all,Neri P,10.5555/imp.5,,2017,,\n"
)

# The same decisions under headers no one recognises: only the mapping differs.
ODD_EXPORT = (
    "ref;libelle;identifiant;verdict_du_relecteur;pourquoi\n"
    "1;Seroprevalence among poultry cullers in Lombardy;10.5555/imp.1;Inclus;\n"
    "2;A recombinant vaccine candidate in mice;10.5555/imp.2;Exclu;Mauvaise population\n"
)


# ── Pure: reading a decision ─────────────────────────────────────────────────
def test_a_cell_is_read_the_way_screening_tools_write_it():
    d = main.decision_of
    assert d("Included") == d("include") == d("yes") == d("1") == d("Keep") == "included"
    assert d("Excluded") == d("exclude") == d("no") == d("0") == d("Rejected") == "excluded"
    assert d("Exclude: wrong population") == "excluded"
    assert d("Included (full text)") == "included"
    assert d("excluded - no abstract") == "excluded"
    assert d("Inclus") == "included" and d("Exclu") == "excluded"


def test_a_cell_that_decides_nothing_decides_nothing():
    d = main.decision_of
    for value in ("", None, "maybe", "Unsure", "pending", "conflict", "a sentence about the paper"):
        assert d(value) is None, value


def test_a_rayyan_note_carries_the_decision_and_its_reason():
    """Rayyan's export, the one a team most often arrives with, puts the decision inside
    its notes field, under no column of its own: read as a plain reason column, every row
    of the ISS team's 1,524 came back undecided."""
    r = main.rayyan_decision
    assert r('RAYYAN-INCLUSION: {"Claudia"=>"Excluded"} | RAYYAN-EXCLUSION-REASONS: wrong study design') \
        == ("excluded", "wrong study design")
    assert r('RAYYAN-INCLUSION: {"Claudia"=>"Included"}') == ("included", None)
    assert r('RAYYAN-INCLUSION: {"Claudia"=>"Included"} | RAYYAN-LABELS: persistence') == ("included", None)
    # Several reviewers are read as this project reads its own votes: agreement decides.
    assert r('RAYYAN-INCLUSION: {"A"=>"Included", "B"=>"Included"}') == ("included", None)
    assert r('RAYYAN-INCLUSION: {"A"=>"Included", "B"=>"Excluded"}')[0] is None
    assert r('RAYYAN-INCLUSION: {"A"=>"Maybe"}')[0] is None
    assert r("a plain note") == (None, None) and r(None) == (None, None)


def test_a_rayyan_row_never_carries_a_reviewer_name_into_the_corpus():
    """The note holds who voted. The corpus needs the decision, not the person."""
    row = ("key,title,doi,notes\n"
           'k1,A paper about poultry workers,10.5555/imp.9,"RAYYAN-INCLUSION: {""Claudia""=>""Excluded""}'
           ' | RAYYAN-EXCLUSION-REASONS: Extra EU"\n')
    recs, _header, cols = main.records_with_decisions(row.encode(), "csv", None)
    assert cols.get("reason") == "notes" and "decision" not in cols
    assert len(recs) == 1
    assert recs[0]["decision"] == "excluded"
    assert recs[0]["reason"] == "Extra EU", "the reason Rayyan names, not the whole note"
    assert "Claudia" not in str(recs[0]["reason"]) and "RAYYAN" not in str(recs[0]["reason"])


def test_a_rayyan_reference_file_carries_its_decisions_too():
    """Rayyan exports RIS, BibTeX and CSV, and a team sends whichever its reviewer clicked.
    RIS and BibTeX have no decision field, so the decision rides inside a note: `N1` in
    RIS, `note` in BibTeX. Read without that, the ISS team's own BibTeX of their 73
    inclusions imported as 73 undecided records."""
    ris = ('TY  - JOUR\nTI  - Seroprevalence of avian influenza among poultry cullers\n'
           'DO  - 10.5555/imp.r1\nPY  - 2019\n'
           'N1  - RAYYAN-INCLUSION: {"Claudia"=>"Included"} | RAYYAN-LABELS: EU,occupational exposure\n'
           'ER  - \n\n'
           'TY  - JOUR\nTI  - A study of something else entirely\nDO  - 10.5555/imp.r2\n'
           'N1  - RAYYAN-INCLUSION: {"Claudia"=>"Excluded"} | RAYYAN-EXCLUSION-REASONS: Extra EU\n'
           'ER  - \n')
    recs, _h, _c = main.records_with_decisions(ris.encode(), "ris", None)
    assert [r["decision"] for r in recs] == ["included", "excluded"]
    assert recs[0]["reason"] is None and recs[1]["reason"] == "Extra EU"

    bib = ('@article{key1,\n  title={Protective measures among poultry workers},\n'
           '  doi={10.5555/imp.b1},\n  year={2021},\n'
           '  note={RAYYAN-INCLUSION: {"Claudia"=>"Included"} | RAYYAN-LABELS: EU,occupational exposure},\n}\n')
    recs, _h, _c = main.records_with_decisions(bib.encode(), "bibtex", None)
    assert len(recs) == 1 and recs[0]["decision"] == "included"
    # Whatever the format, the note itself never follows the paper into the corpus.
    assert all("Claudia" not in str(r.get("reason")) and "notes" not in r for r in recs)


def test_a_reference_file_without_a_screening_note_stays_undecided():
    """And a plain RIS, the kind a reference manager exports, still decides nothing."""
    ris = 'TY  - JOUR\nTI  - An ordinary record from a reference manager\nPY  - 2020\nER  - \n'
    recs, _h, _c = main.records_with_decisions(ris.encode(), "ris", None)
    assert len(recs) == 1 and recs[0]["decision"] is None and recs[0]["decision_raw"] is None


def test_the_decision_and_reason_columns_are_found_by_name():
    cols = main.map_decision_columns(["Key", "Title", "Authors", "DOI", "Decision", "Exclusion Reason", "Year"])
    assert cols["decision"] == "Decision" and cols["reason"] == "Exclusion Reason"
    assert cols["title"] == "Title" and cols["doi"] == "DOI"
    assert "decision" not in main.map_decision_columns(["ref", "libelle", "verdict_du_relecteur"])


# ── With a database ──────────────────────────────────────────────────────────


DOCS = [
    (970001, "Seroprevalence among poultry cullers in Lombardy", "10.5555/imp.1"),
    (970002, "A recombinant vaccine candidate in mice", "10.5555/imp.2"),
    (970003, "Environmental persistence of H5N8 in manure", "10.5555/imp.3"),
    (970005, "A row with no decision at all", "10.5555/imp.5"),
]


@pytest.fixture()
def seeded(db_conn, monkeypatch, engine):
    """The scenario, four of their five papers in its corpus, and no background work."""
    from conftest import patch_app
    retrained: list[str] = []
    patch_app(monkeypatch, "schedule_retrain", lambda sid: retrained.append(sid) or True)
    patch_app(monkeypatch, "score_new_links", lambda sid: True)
    # No model is ever asked in these tests: a mapping is given, or absent.
    patch_app(monkeypatch, "suggest_mapping", lambda header, rows, lang=None: {})
    with db_conn.cursor() as cur:
        _clean(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters)"
                    " VALUES (%s, 'Import', 'avian influenza', 'boolean', '{}')", (SID,))
        for doc_id, title, doi in DOCS:
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context,"
                        " doi, title_norm) VALUES (%s, %s, 'An abstract.', 'pubmed', 'literev', %s, %s)",
                        (doc_id, title, doi, main._normalize_title(title)))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
                        " VALUES (%s, %s, 0.7)", (SID, doc_id))
    yield db_conn, retrained
    with db_conn.cursor() as cur:
        _clean(cur)


def _clean(cur) -> None:
    cur.execute("DELETE FROM scenario_decision_import WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM scenario_additions WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM document_chunk WHERE document_id IN (SELECT id FROM literature_document"
                " WHERE source = 'upload' OR doi LIKE '10.5555/imp.%%')")
    cur.execute("DELETE FROM article_scenarios WHERE document_id IN (SELECT id FROM literature_document"
                " WHERE source = 'upload' OR doi LIKE '10.5555/imp.%%')")
    cur.execute("DELETE FROM literature_document WHERE source = 'upload' OR doi LIKE '10.5555/imp.%%'")
    cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))


def _file(content: str, name: str = "rayyan.csv"):
    return {"file": (name, io.BytesIO(content.encode()), "text/csv")}


def _status(conn, doc_id: int):
    with conn.cursor() as cur:
        cur.execute("SELECT screening_status, screening_reason FROM article_scenarios"
                    " WHERE scenario_id = %s AND document_id = %s", (SID, doc_id))
        return cur.fetchone()


def test_the_preview_says_what_would_happen_and_writes_nothing(seeded):
    conn, retrained = seeded
    r = _client().post(f"/user-scenarios/{SID}/decisions/preview", headers=KEY, files=_file(EXPORT))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mapping"]["decision"] == "Decision" and body["mapping"]["reason"] == "Exclusion Reason"
    counts = body["counts"]
    assert counts["records"] == 5
    assert counts["apply"] == 2                    # the included and the excluded, both in the corpus
    assert counts["add_and_include"] == 1          # the one their review has and this corpus does not
    assert counts["no_decision"] == 2              # the maybe, and the empty cell
    by_action = {row["title"][:20]: row["action"] for row in body["plan"]}
    assert by_action["Seroprevalence among"] == "apply"
    assert by_action["Environmental persis"] == "no_decision"
    assert all(_status(conn, d)[0] is None for d, _t, _x in DOCS), "a preview decides nothing"
    assert retrained == []


def test_importing_applies_the_decisions_with_their_reasons(seeded):
    conn, retrained = seeded
    r = _client().post(f"/user-scenarios/{SID}/decisions/import", headers=KEY, files=_file(EXPORT))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["applied"] == 2 and body["added"] == 1
    assert _status(conn, 970001) == ("included", None)
    assert _status(conn, 970002) == ("excluded", "Non-target population"), "the reason comes across"
    assert _status(conn, 970003)[0] is None, "a maybe is not a decision"
    assert _status(conn, 970005)[0] is None
    # Their inclusion the corpus did not hold is now in it, included by hand.
    with conn.cursor() as cur:
        cur.execute("SELECT a.screening_status FROM article_scenarios a JOIN literature_document d"
                    " ON d.id = a.document_id WHERE a.scenario_id = %s AND d.doi = '10.5555/imp.4'", (SID,))
        assert cur.fetchone() == ("included",)
    assert retrained and retrained[0] == SID, "imported decisions teach the queue at once"


def test_a_decision_this_review_already_made_is_never_overwritten_in_silence(seeded):
    conn, _retrained = seeded
    with conn.cursor() as cur:                     # a reviewer here included what their file excludes
        cur.execute("UPDATE article_scenarios SET screening_status = 'included',"
                    " screening_reason = 'our own reading' WHERE scenario_id = %s AND document_id = 970002", (SID,))
    c = _client()
    body = c.post(f"/user-scenarios/{SID}/decisions/import", headers=KEY, files=_file(EXPORT)).json()
    assert body["counts"]["conflict"] == 1
    assert [x["id"] for x in body["conflicts"]] == [970002]
    assert _status(conn, 970002) == ("included", "our own reading"), "left exactly as it was"
    # Asked for, the file wins, and the conflict is counted as such.
    body2 = c.post(f"/user-scenarios/{SID}/decisions/import?overwrite=true", headers=KEY,
                   files=_file(EXPORT)).json()
    assert body2["counts"]["overwrite_conflict"] == 1
    assert _status(conn, 970002) == ("excluded", "Non-target population")


def test_an_import_can_be_undone(seeded):
    conn, _retrained = seeded
    c = _client()
    before = _status(conn, 970001)
    done = c.post(f"/user-scenarios/{SID}/decisions/import", headers=KEY, files=_file(EXPORT)).json()
    assert _status(conn, 970001)[0] == "included"
    listed = c.get(f"/user-scenarios/{SID}/decisions/imports").json()["imports"]
    assert listed[0]["id"] == done["import_id"] and listed[0]["undone_at"] is None
    undone = c.post(f"/user-scenarios/{SID}/decisions/undo", headers=KEY)
    assert undone.status_code == 200, undone.text
    assert _status(conn, 970001) == before, "put back exactly as it was"
    assert _status(conn, 970002)[0] is None
    assert c.post(f"/user-scenarios/{SID}/decisions/undo", headers=KEY).status_code == 404
    assert c.get(f"/user-scenarios/{SID}/decisions/imports").json()["imports"][0]["undone_at"] is not None


def test_unknown_headers_are_imported_with_a_mapping_a_person_confirms(seeded):
    conn, _retrained = seeded
    c = _client()
    # Without a mapping nothing is read at all, and the preview SAYS so, with the header it
    # saw: that is what the screen offers a mapping from, instead of refusing the file.
    plain = c.post(f"/user-scenarios/{SID}/decisions/preview", headers=KEY,
                   files=_file(ODD_EXPORT, "export.csv")).json()
    assert plain["unreadable"] and plain["mapping"] == {} and plain["counts"]["records"] == 0
    assert plain["header"] == ["ref", "libelle", "identifiant", "verdict_du_relecteur", "pourquoi"]
    # With the mapping (what a model proposes, and a person confirms), it reads normally.
    mapping = json.dumps({"title": "libelle", "doi": "identifiant",
                          "decision": "verdict_du_relecteur", "reason": "pourquoi"})
    r = c.post(f"/user-scenarios/{SID}/decisions/import", headers=KEY,
               files=_file(ODD_EXPORT, "export.csv"), data={"mapping": mapping})
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == 2
    assert _status(conn, 970001)[0] == "included"
    assert _status(conn, 970002) == ("excluded", "Mauvaise population")


def test_the_model_is_asked_for_the_mapping_only_when_the_headers_are_unknown(seeded, monkeypatch):
    from conftest import patch_app
    asked: list[list] = []
    patch_app(monkeypatch, "suggest_mapping",
              lambda header, rows, lang=None: asked.append(list(header)) or {"decision": "verdict_du_relecteur"})
    c = _client()
    c.post(f"/user-scenarios/{SID}/decisions/preview", headers=KEY, files=_file(EXPORT))
    assert asked == [], "a header that names its columns needs no model"
    body = c.post(f"/user-scenarios/{SID}/decisions/preview", headers=KEY,
                  files=_file(ODD_EXPORT, "export.csv")).json()
    assert asked and "verdict_du_relecteur" in asked[0]
    assert body["suggested_mapping"] == {"decision": "verdict_du_relecteur"}
    assert body["counts"]["apply"] == 0, "a suggestion is not applied until a person passes it back"


def test_the_import_needs_the_key_and_refuses_what_it_cannot_read(seeded):
    c = _client()
    assert c.post(f"/user-scenarios/{SID}/decisions/import", files=_file(EXPORT)).status_code == 401
    r = c.post(f"/user-scenarios/{SID}/decisions/preview", headers=KEY,
               files={"file": ("paper.pdf", io.BytesIO(b"%PDF-1.4 ..."), "application/pdf")})
    assert r.status_code == 422 and "no decision column" in r.json()["detail"].lower()
    r = c.post(f"/user-scenarios/{SID}/decisions/preview", headers=KEY,
               files={"file": ("notes.txt", io.BytesIO(b"just prose"), "text/plain")})
    assert r.status_code == 422
    assert c.post("/user-scenarios/usr-nope/decisions/import", headers=KEY,
                  files=_file(EXPORT)).status_code == 404


def test_a_table_it_cannot_read_is_a_sentence_not_a_500(seeded):
    """A cell past csv's raised limit made the reader raise its own error, which no caller
    caught: production answered 500, about nothing, on a file the user could have fixed.
    The preview reports it as unreadable and still hands back what it could see; the
    import refuses it with a message."""
    from api.additions import CSV_MAX_FIELD_BYTES
    monstrous = ('Title,DOI,Decision\n"%s",10.5555/imp.huge,Include\n'
                 % ("x" * (CSV_MAX_FIELD_BYTES + 16)))
    c = _client()
    r = c.post(f"/user-scenarios/{SID}/decisions/preview", headers=KEY,
               files=_file(monstrous, "huge.csv"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["unreadable"] and "CSV" in body["unreadable"]
    assert body["counts"]["records"] == 0 and body["plan"] == []
    r = c.post(f"/user-scenarios/{SID}/decisions/import", headers=KEY, files=_file(monstrous, "huge.csv"))
    assert r.status_code == 422 and "CSV" in r.json()["detail"]


# ── A4-34: one mark for the whole import, and the undo puts the dates back ───
# An import of N decisions ran N upserts of the scenario's settings row in its one
# transaction (one `mark_corpus_moved` per decision), and the undo stamped `screened_at`
# with today's date on an article it put back to "never screened".

FOUR_DECISIONS = (
    "Title,DOI,Decision\n"
    "Seroprevalence among poultry cullers in Lombardy,10.5555/imp.1,Included\n"
    "A recombinant vaccine candidate in mice,10.5555/imp.2,Excluded\n"
    "Environmental persistence of H5N8 in manure,10.5555/imp.3,Included\n"
    "A row with no decision at all,10.5555/imp.5,Excluded\n"
)

THREE_ADDITIONS = (
    "Title,DOI,Decision\n"
    "A first paper this corpus never had,10.5555/imp.41,Included\n"
    "A second paper this corpus never had,10.5555/imp.42,Included\n"
    "A third paper this corpus never had,10.5555/imp.43,Included\n"
)


def _count_marks(monkeypatch) -> list[str]:
    from conftest import patch_app
    from api import scenario_store
    real = scenario_store.mark_corpus_moved
    calls: list[str] = []

    def _counting(conn, scenario_id):
        calls.append(scenario_id)
        return real(conn, scenario_id)

    patch_app(monkeypatch, "mark_corpus_moved", _counting)
    return calls


def _screened(conn, doc_id: int):
    with conn.cursor() as cur:
        cur.execute("SELECT screening_status, screened_at FROM article_scenarios"
                    " WHERE scenario_id = %s AND document_id = %s", (SID, doc_id))
        return cur.fetchone()


def test_an_import_of_four_decisions_marks_the_corpus_moved_once(seeded, monkeypatch):
    conn, _retrained = seeded
    calls = _count_marks(monkeypatch)
    body = _client().post(f"/user-scenarios/{SID}/decisions/import", headers=KEY,
                          files=_file(FOUR_DECISIONS)).json()
    assert body["applied"] == 4
    assert calls == [SID], f"one mark for the import, not one per decision: {calls}"
    calls.clear()
    assert _client().post(f"/user-scenarios/{SID}/decisions/undo", headers=KEY).status_code == 200
    assert calls == [SID], f"one mark for the undo too: {calls}"


def test_an_import_that_moves_nothing_marks_nothing(seeded, monkeypatch):
    conn, _retrained = seeded
    with conn.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET screening_status = 'included'"
                    " WHERE scenario_id = %s AND document_id = 970001", (SID,))
    calls = _count_marks(monkeypatch)
    only_one = "Title,DOI,Decision\nSeroprevalence among poultry cullers in Lombardy,10.5555/imp.1,Included\n"
    _client().post(f"/user-scenarios/{SID}/decisions/import?overwrite=true", headers=KEY,
                   files=_file(only_one))
    assert calls == [], "a decision that was already this one moves no article"


def test_three_additions_mark_the_corpus_moved_once(seeded, monkeypatch):
    calls = _count_marks(monkeypatch)
    body = _client().post(f"/user-scenarios/{SID}/decisions/import", headers=KEY,
                          files=_file(THREE_ADDITIONS)).json()
    assert body["added"] == 3
    assert calls == [SID], f"one mark for the additions, not one per paper: {calls}"


def test_the_undo_puts_back_the_date_and_a_never_screened_article_gets_none(seeded):
    conn, _retrained = seeded
    with conn.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET screening_status = 'excluded',"
                    " screened_at = '2024-03-01 10:00:00'"
                    " WHERE scenario_id = %s AND document_id = 970001", (SID,))
    c = _client()
    done = c.post(f"/user-scenarios/{SID}/decisions/import?overwrite=true", headers=KEY,
                  files=_file(FOUR_DECISIONS)).json()
    assert done["applied"] == 4
    assert _screened(conn, 970001)[0] == "included"
    assert _screened(conn, 970002)[1] is not None
    assert c.post(f"/user-scenarios/{SID}/decisions/undo", headers=KEY).status_code == 200
    status, when = _screened(conn, 970001)
    assert status == "excluded" and str(when) == "2024-03-01 10:00:00", "the old date comes back"
    assert _screened(conn, 970002) == (None, None), "never screened again, so no date"


def test_an_undo_entry_written_before_the_date_was_kept_still_undoes(seeded):
    """Imports made before this change stored four fields per entry: they undo as before,
    and a status put back to NULL gets no date."""
    conn, _retrained = seeded
    c = _client()
    done = c.post(f"/user-scenarios/{SID}/decisions/import", headers=KEY,
                  files=_file(FOUR_DECISIONS)).json()
    with conn.cursor() as cur:
        cur.execute("SELECT undo FROM scenario_decision_import WHERE id = %s", (done["import_id"],))
        (undo,) = cur.fetchone()
        undo = undo if isinstance(undo, list) else json.loads(undo)
        assert all(len(e) == 7 for e in undo), "status, reason, notes, date, author (WP-39), what was written"
        cur.execute("UPDATE scenario_decision_import SET undo = %s WHERE id = %s",
                    (json.dumps([e[:4] for e in undo]), done["import_id"]))
    assert c.post(f"/user-scenarios/{SID}/decisions/undo", headers=KEY).status_code == 200
    assert _screened(conn, 970001) == (None, None)


# ── The undo puts back only what still carries the import ────────────────────
# It wrote each article's former decision back whatever had happened since: a decision a
# reviewer made by hand weeks after the import was erased, and undoing an older import under
# a newer one put back a state from before the newer one.

def test_an_undo_keeps_a_decision_made_after_the_import(seeded):
    conn, _retrained = seeded
    c = _client()
    done = c.post(f"/user-scenarios/{SID}/decisions/import", headers=KEY,
                  files=_file(FOUR_DECISIONS)).json()
    assert done["applied"] == 4 and _status(conn, 970001)[0] == "included"
    r = c.post(f"/user-scenarios/{SID}/articles/970001/screen?status=excluded&reason=read%20in%20full",
               headers=KEY)
    assert r.status_code == 200, r.text
    undone = c.post(f"/user-scenarios/{SID}/decisions/undo", headers=KEY)
    assert undone.status_code == 200, undone.text
    assert (undone.json()["restored"], undone.json()["kept"]) == (3, 1)
    assert _status(conn, 970001) == ("excluded", "read in full"), "the later decision was erased"
    assert _status(conn, 970002)[0] is None, "an article left as the import wrote it is put back"


def test_an_older_import_is_not_undone_under_a_later_one(seeded):
    _conn, _retrained = seeded
    c = _client()
    first = c.post(f"/user-scenarios/{SID}/decisions/import", headers=KEY, files=_file(FOUR_DECISIONS)).json()
    second = c.post(f"/user-scenarios/{SID}/decisions/import", headers=KEY, files=_file(EXPORT)).json()
    assert first["import_id"] and second["import_id"] and second["import_id"] > first["import_id"]
    r = c.post(f"/user-scenarios/{SID}/decisions/undo?import_id={first['import_id']}", headers=KEY)
    assert r.status_code == 409, r.text
    assert str(second["import_id"]) in r.json()["detail"]
    assert c.post(f"/user-scenarios/{SID}/decisions/undo", headers=KEY).json()["import_id"] == second["import_id"]
    r = c.post(f"/user-scenarios/{SID}/decisions/undo?import_id={first['import_id']}", headers=KEY)
    assert r.status_code == 200, r.text
