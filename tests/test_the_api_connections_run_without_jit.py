"""The API's connections run without JIT and are renewed every ten minutes (9 December 2026).

That day the database server ran out of memory: the kernel killed an idle backend of the API's
pool holding 6.6 GB of private memory, systemd stopped PostgreSQL, and the site answered 500 for
three hours (docs/ops-runbook.md, section 38). The engine now opens every connection with JIT off
and replaces a backend older than ten minutes at its next checkout, so that what a heavy request
left in its memory goes back to the server."""
from __future__ import annotations

from sqlalchemy import text

from api import core


def test_every_connection_is_opened_without_jit():
    assert "jit=off" in core.DB_SESSION_OPTIONS
    assert core.DB_POOL_RECYCLE_S <= 600
    assert core.engine.pool._recycle == core.DB_POOL_RECYCLE_S


def test_a_pooled_connection_reports_jit_off(engine):
    with engine.connect() as c:
        assert c.execute(text("SHOW jit")).scalar() == "off"


def test_a_query_can_still_ask_for_jit_in_its_own_transaction(engine):
    with engine.connect() as c:
        c.execute(text("SET LOCAL jit = on"))
        assert c.execute(text("SHOW jit")).scalar() == "on"
        c.rollback()
        assert c.execute(text("SHOW jit")).scalar() == "off"
