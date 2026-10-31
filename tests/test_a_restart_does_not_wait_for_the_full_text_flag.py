"""A restart does not wait for the repair of the full-text flag.

The first fill of `has_fulltext_chunk` (100,809 articles) ran before the API served, and kept
production at 502 for 14 minutes on 30 October 2026. It is recorded now
(`fulltext_chunk_flag_v1`), and the triggers keep the column: a later startup only repairs a
drift, and does it behind the startup, in a thread of its own.
"""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")


@pytest.fixture()
def chunks(db_conn):
    """The two tables the flag lives on, as the suite builds them."""
    from conftest import ensure_document_columns
    from search_tables import ensure_search_tables
    with db_conn.cursor() as cur:
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        ensure_document_columns(cur)
        ensure_search_tables(cur)
    return db_conn


def test_a_recorded_flag_is_repaired_behind_the_startup(chunks, monkeypatch):
    import main
    from api import schema_boot as SB
    main._ensure_fulltext_chunk_flag(full=True)                 # the first fill, recorded
    started, ran = [], []

    class _Thread:
        def __init__(self, target=None, daemon=None, name=None, **kw):
            self.target, self.name = target, name

        def start(self):
            started.append(self.name)

    monkeypatch.setattr(SB.threading, "Thread", _Thread)
    monkeypatch.setattr(SB, "reconcile_fulltext_chunk_flag", lambda full=False: ran.append(full) or
                        {"set_true": 0, "set_false": 0, "documents": 0})
    assert SB._ensure_fulltext_chunk_flag() is None, "nothing waited for"
    assert started == ["fulltext-flag-reconcile"] and ran == []
    SB._reconcile_fulltext_flag_quietly()
    assert ran == [False], "the TRUE pass only, in the background"


def test_an_unrecorded_flag_is_filled_before_the_startup_serves(chunks, monkeypatch):
    import main
    from api import schema_boot as SB
    main._ensure_fulltext_chunk_flag(full=True)
    with chunks.cursor() as cur:
        cur.execute("DELETE FROM schema_migration WHERE name = %s", (SB.FULLTEXT_FLAG_MIGRATION,))
    started, ran = [], []
    monkeypatch.setattr(SB.threading, "Thread", lambda *a, **k: started.append(k.get("name")))
    monkeypatch.setattr(SB, "reconcile_fulltext_chunk_flag", lambda full=False: ran.append(full) or
                        {"set_true": 0, "set_false": 0, "documents": 0})
    assert SB._ensure_fulltext_chunk_flag() == {"set_true": 0, "set_false": 0, "documents": 0}
    assert ran == [True] and started == [], "the first fill: before serving, and recorded"
