"""Tests for the email-alert digest pure logic (main.py).

The digest sender itself needs SMTP + a DB, but its decision/rendering helpers are
pure and testable: email normalization, the frequency "is-due" rule, and the digest
content (which must list the REAL new articles, escape HTML, and note overflow).
"""
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("pandas")   # main is import-only (env from conftest)

import main


# ── email normalization ──────────────────────────────────────────────────────
def test_clean_email():
    assert main._clean_email("  Erol.Orel@UNIGE.ch ") == "erol.orel@unige.ch"
    assert main._clean_email("not-an-email") is None
    assert main._clean_email("") is None
    assert main._clean_email(None) is None
    assert main._clean_email("a@b.co") == "a@b.co"


# ── SMTP port/mode inference (GoDaddy Pro Email 465 SSL vs M365 587 STARTTLS) ─
def test_smtp_mode_inference():
    assert main._smtp_mode_for(465, None) == "ssl"
    assert main._smtp_mode_for(587, None) == "starttls"
    assert main._smtp_mode_for(25, None) == "starttls"
    assert main._smtp_mode_for(465, "starttls") == "starttls"   # explicit override wins
    assert main._smtp_mode_for(587, "ssl") == "ssl"
    assert main._smtp_mode_for(None, None) == "ssl"             # default when unset
    assert main._smtp_mode_for("nonsense", None) == "ssl"       # bad port → safe default


# ── frequency "is due" ───────────────────────────────────────────────────────
def test_digest_is_due():
    now = datetime(2026, 7, 5, tzinfo=timezone.utc)
    # never notified → always due
    assert main._digest_is_due("weekly", None, now) is True
    # immediate → due even right after
    assert main._digest_is_due("immediate", now - timedelta(minutes=1), now) is True
    # daily: due after >= 1 day, not before
    assert main._digest_is_due("daily", now - timedelta(hours=23), now) is False
    assert main._digest_is_due("daily", now - timedelta(days=1, minutes=1), now) is True
    # weekly: due after >= 7 days, not before
    assert main._digest_is_due("weekly", now - timedelta(days=6), now) is False
    assert main._digest_is_due("weekly", now - timedelta(days=7, minutes=1), now) is True
    # unknown frequency falls back to weekly behaviour
    assert main._digest_is_due(None, now - timedelta(days=8), now) is True


# ── digest rendering ─────────────────────────────────────────────────────────
def _articles(n):
    return [{"id": i, "title": f"Article {i}", "year": 2025, "doi": f"10.x/{i}", "url": None}
            for i in range(n)]


def test_render_digest_uses_name_and_deeplink():
    name = "Prevision des hausses ARI"
    subj, html, text = main._render_alert_digest(
        "usr-095d26e192ae", _articles(3), 3, scenario_name=name)
    # subject + body show the human NAME, not the raw id
    assert name in subj
    assert "usr-095d26e192ae" not in subj
    assert name in html
    for i in range(3):
        assert f"Article {i}" in html
        assert f"Article {i}" in text
    # DOI link built when no url is present
    assert "doi.org/10.x/0" in html
    # deep link to the scenario PAGE (?scenario=<id>), not the old /#scenario search route
    assert "/?scenario=usr-095d26e192ae" in html
    assert "/#scenario/" not in html


def test_render_digest_falls_back_to_id_without_name():
    subj, _h, _t = main._render_alert_digest("s1", _articles(1), 1)
    assert "s1" in subj                                  # no name → id is used


def test_render_digest_escapes_html():
    arts = [{"title": "T&D <script>alert(1)</script>", "year": None, "url": None, "doi": None}]
    _subj, html, _text = main._render_alert_digest("s1", arts, 1)
    assert "<script>" not in html                       # escaped
    assert "&lt;script&gt;" in html


def test_render_digest_overflow_note():
    # 30 new but only 25 listed → the HTML notes the remainder
    _subj, html, text = main._render_alert_digest("s1", _articles(25), 30)
    assert "5 more" in html
    assert "5 more" in text


def test_render_digest_singular_plural_french_agreement():
    subj1, _h, _t = main._render_alert_digest("s", _articles(1), 1)
    subj2, _h2, _t2 = main._render_alert_digest("s", _articles(2), 2)
    assert "1 new article" in subj1                 # singular
    assert "2 new articles" in subj2                # plural
    assert "2 new article " not in subj2


# ── what the RUNNER feeds the renderer, and what the preview reveals ─────────
class _FakeResult:
    def __init__(self, rows): self._rows = rows
    def mappings(self): return self
    def all(self): return self._rows
    def scalar(self):
        """Le digest compte aussi la population LIÉE au scénario, à part du total : les
        deux se confondaient dans la même phrase, et l'email écrivait « 0 of 12 clear
        the relevance threshold » pour exactement les articles qu'une ancienne veille
        apportait (elle ingérait en posant `scenario_type`, sans créer de lien)."""
        return len(self._rows)


class _FakeConn:
    """Answers the only raw SQL the runner still issues: the subscription list."""
    def __init__(self, subs): self._subs = subs
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def execute(self, *_a, **_k): return _FakeResult(self._subs)


class _FakeEngine:
    def __init__(self, subs): self._subs = subs
    def connect(self): return _FakeConn(self._subs)
    def begin(self): return _FakeConn(self._subs)


def _drive(monkeypatch, *, listed, total, smtp, dry_run, last_notified="set"):
    """Run the real digest loop with the two article helpers stubbed.

    `last_notified="set"` gives the subscription a real timestamp (the normal case);
    None makes it a never-notified row, which is the first-digest path."""
    from datetime import datetime
    from conftest import patch_app

    captured = {}

    def _fake_render(sid, articles, total_new, scenario_name=None, first_digest=False,
                     n_relevant=None, n_linked=None, signals=None, can_model=True):
        captured["listed"], captured["total"] = len(articles), total_new
        captured["first_digest"] = first_digest
        captured["n_relevant"], captured["signals"] = n_relevant, signals
        # La population sur laquelle le compte des pertinents porte réellement : les
        # articles LIÉS au scénario. Le total annoncé compte aussi ceux qu'une veille a
        # ingérés sans créer de lien, et les confondre faisait écrire « 0 of 12 ».
        captured["n_linked"] = n_linked
        captured["can_model"] = can_model
        return ("subject", "<html></html>", "text")

    _ln = datetime(2026, 1, 1) if last_notified == "set" else last_notified
    subs = [{"id": 1, "email": "a@b.c", "scenario_id": "usr-1",
             "frequency": "immediate", "last_notified_at": _ln}]
    patch_app(monkeypatch, "engine", _FakeEngine(subs))
    patch_app(monkeypatch, "_render_alert_digest", _fake_render)
    patch_app(monkeypatch, "_new_articles_for_scenario",
              lambda c, s, since, limit=25: _articles(listed))
    patch_app(monkeypatch, "_count_new_articles_for_scenario", lambda c, s, since: total)
    patch_app(monkeypatch, "_get_scenario_name", lambda s: "Chikungunya")
    patch_app(monkeypatch, "_send_email_smtp", lambda *a, **k: None)
    # The signals have their own tests; here they must simply not interfere.
    patch_app(monkeypatch, "_get_scenario_threshold", lambda sid: 0.45)
    patch_app(monkeypatch, "change_signals",
              lambda sid, since, thr: {"new_relevant": 2, "signals": []})
    monkeypatch.setenv("SMTP_HOST", smtp)

    out = main._process_alert_digests(None, dry_run=dry_run, respect_frequency=False)
    return out, captured


def test_the_digest_announces_the_real_total_not_the_number_of_lines(monkeypatch):
    """The renderer takes (articles, total_new) and is tested above with 25 of 30. The
    runner passed `len(arts)` as the total, and the query already caps `arts` at 25, so
    the total ALWAYS equalled the number of lines. A subscriber whose scenario had gained
    300 articles was emailed "25 nouveaux articles", and the tested "et N de plus" line
    could never fire in production. The runner counts the total separately now."""
    out, captured = _drive(monkeypatch, listed=25, total=300,
                           smtp="smtp.example.org", dry_run=False)
    assert captured["listed"] == 25
    assert captured["total"] == 300, "the email must announce the real total"
    row = out["results"][0]
    assert row["sent"] is True
    assert row["new"] == 300 and row["listed"] == 25


def test_the_preview_says_whether_anything_would_actually_be_sent(monkeypatch):
    """dry_run short-circuited BEFORE the SMTP check, so the preview answered "dry_run"
    identically on a server that would send and on one that can never send. The single
    prerequisite you run a preview to verify was the one it hid."""
    out, _ = _drive(monkeypatch, listed=3, total=3, smtp="", dry_run=True)
    assert out["smtp_configured"] is False
    assert out["results"][0]["would_send"] is False

    out2, _ = _drive(monkeypatch, listed=3, total=3,
                     smtp="smtp.example.org", dry_run=True)
    assert out2["smtp_configured"] is True
    assert out2["results"][0]["would_send"] is True
    # A preview still sends nothing and reports nothing as sent.
    assert out2["sent"] == 0 and out2["results"][0]["sent"] is False


# ── the FIRST digest of a never-notified subscription ────────────────────────
def test_a_never_notified_subscription_does_not_call_the_whole_corpus_new(monkeypatch):
    """With `last_notified_at` NULL there is no lower bound, so nothing is "new since
    last time": the count matched the ENTIRE corpus and the email announced "2170
    nouveaux articles" for a scenario that had gained none since the subscription. A
    first digest is an introduction, so its total is what it shows."""
    out, captured = _drive(monkeypatch, listed=25, total=2170,
                           smtp="smtp.example.org", dry_run=False, last_notified=None)
    assert captured["first_digest"] is True
    assert captured["total"] == 25, "a first digest counts what it shows"
    assert captured["listed"] == 25
    assert out["results"][0]["new"] == 25
    assert out["results"][0]["first_digest"] is True


def test_a_normal_digest_still_reports_the_real_total(monkeypatch):
    """The first-digest rule must not swallow the fix above it: once there IS a lower
    bound, the real total is what the email announces."""
    out, captured = _drive(monkeypatch, listed=25, total=300,
                           smtp="smtp.example.org", dry_run=False)
    assert captured["first_digest"] is False
    assert captured["total"] == 300
    assert out["results"][0]["new"] == 300 and out["results"][0]["listed"] == 25


def test_the_first_digest_says_recent_not_new():
    """The wording has to match the arithmetic: "les plus récents", not "nouveaux"."""
    subj, html, text = main._render_alert_digest(
        "usr-1", _articles(25), 25, scenario_name="Chikungunya", first_digest=True)
    assert "new articles" not in subj
    assert "25 recent articles" in subj and "Chikungunya" in subj
    for body in (html, text):
        assert "first notification for this scenario" in body
        assert "25 25" not in body          # the count is not printed twice
    # Singular stays grammatical.
    subj1, _h, _t = main._render_alert_digest("usr-1", _articles(1), 1, first_digest=True)
    assert "1 recent article" in subj1


def test_a_normal_digest_keeps_its_wording_and_overflow_note():
    """The ordinary path is unchanged, intro included: it must stay absent."""
    subj, html, text = main._render_alert_digest(
        "usr-1", _articles(25), 300, scenario_name="Chikungunya")
    assert "300 new articles" in subj
    assert "300 300" not in html and "300 300" not in text
    assert "275 more" in html and "275 more" in text
    for body in (html, text):
        assert "first notification for this scenario" not in body


# ── How many of the new papers are RELEVANT, and what is worth rereading ─────
def test_the_digest_says_how_many_of_the_new_papers_clear_the_threshold():
    """"300 new articles" does not say whether three of them matter or none. The relevant
    count is the number a reviewer decides on."""
    _s, html, text = main._render_alert_digest(
        "s1", _articles(3), 300, scenario_name="Chik", n_relevant=12)
    for body in (html, text):
        assert "12 of 300 clear the relevance threshold" in body
    # When every new article is relevant, say that rather than "300 of 300".
    _s, _h, text_all = main._render_alert_digest("s1", _articles(3), 3, n_relevant=3)
    assert "All 3 clear the relevance threshold" in text_all
    # Without the count the sentence is simply absent, never a guess.
    _s, _h, text_none = main._render_alert_digest("s1", _articles(3), 3, n_relevant=None)
    assert "clear the relevance threshold" not in text_none


def test_the_signals_invite_a_review_and_never_claim_the_model_changed():
    """These are computed from cached per-article facts with no LLM, so they cannot
    establish that a conclusion moved. The caveat travels with them, always."""
    _s, html, text = main._render_alert_digest(
        "s1", _articles(2), 10, n_relevant=10,
        signals=[{"code": "epidemic_parameters", "n": 3, "detail": "r0"},
                 {"code": "new_concepts", "n": 2, "detail": "Wolbachia"},
                 {"code": "strong_designs", "n": 1, "detail": "Systematic review"}])
    for body in (html, text):
        assert "3 articles reporting an epidemiological parameter" in body
        assert "2 concepts absent from the concept map" in body
        assert "1 study design that raises" in body   # singular agreement, no "(s)"
        assert "leads to review, not findings" in body
        assert "only regenerating" in body
    # No signals, no block and no caveat dangling on its own.
    _s, _h, quiet = main._render_alert_digest("s1", _articles(2), 10, n_relevant=10, signals=[])
    assert "leads to review" not in quiet and "Worth rereading" not in quiet


def test_signals_agree_in_the_plural_as_well_as_the_singular():
    _s, _h, one = main._render_alert_digest(
        "s1", _articles(1), 1, signals=[{"code": "new_concepts", "n": 1, "detail": "x"}])
    _s2, _h2, many = main._render_alert_digest(
        "s1", _articles(1), 1, signals=[{"code": "new_concepts", "n": 4, "detail": "x"}])
    assert "1 concept absent from the concept map" in one
    assert "4 concepts absent from the concept map" in many
    assert "(s)" not in one and "(s)" not in many


def test_change_signals_never_break_the_digest(monkeypatch):
    """A failed signal computation must not stop an email going out: the articles are the
    point, the signals are an extra."""
    from conftest import patch_app

    class _Boom:
        def connect(self): raise RuntimeError("no database")

    patch_app(monkeypatch, "engine", _Boom())
    out = main.change_signals("usr-x", None, 0.45)
    assert out == {"new_relevant": 0, "signals": []}


def test_the_digest_is_in_english_and_leads_back_to_the_scenario():
    """The email exists to get the reader back into the scenario. The link is a button
    before the list AND a reminder after it, so it stays reachable without scrolling
    past twenty-five titles on a phone, and the plain-text part names it rather than
    leaving a bare URL at the bottom."""
    subj, html, text = main._render_alert_digest(
        "usr-abc", _articles(3), 3, scenario_name="Chikungunya Europe", n_relevant=3)
    url = "https://literev-scenario.com/?scenario=usr-abc"
    assert html.count(url) == 2, "a button above the list and a reminder below it"
    assert "Open this scenario in LiteRev" in html
    assert f"Open this scenario in LiteRev: {url}" in text
    # English throughout: no leftover French in what a subscriber reads.
    for fr in ("Scénario", "nouveaux articles", "Ouvrir le scénario", "de plus",
               "Vous recevez cet email", "À relire", "seuil de pertinence"):
        assert fr not in subj and fr not in html and fr not in text, fr
    assert "You are receiving this because you subscribed" in html


def test_the_deep_link_uses_the_scenario_id_the_app_reads():
    """`?scenario=<id>` is the parameter the interface reads on load. An id needing
    escaping must survive it."""
    _s, html, text = main._render_alert_digest("usr-a b/c", _articles(1), 1)
    assert "?scenario=usr-a%20b%2Fc" in html
    assert "?scenario=usr-a%20b%2Fc" in text


def test_the_digest_sends_a_review_to_its_pooled_parameters_not_to_a_model_spec():
    """A literature review has no model specification: naming it in the one sentence
    that tells the reader what to do pointed at the half its nature withholds."""
    import main
    _, _, text_review = main._render_alert_digest(
        "s1", [{"title": "A", "year": 2026}], 1, scenario_name="Review",
        signals=[{"code": "epidemic_parameters", "n": 2, "detail": "R0"}],
        can_model=False)
    assert "pooled parameters are worth rereading" in text_review
    assert "model specification" not in text_review
    assert "SEIR" not in text_review

    _, _, text_pred = main._render_alert_digest(
        "s1", [{"title": "A", "year": 2026}], 1, scenario_name="Predictive",
        signals=[{"code": "epidemic_parameters", "n": 2, "detail": "R0"}],
        can_model=True)
    assert "model specification is worth rereading" in text_pred


def test_the_digest_keeps_its_old_wording_when_the_kind_is_not_known():
    """Every caller that never heard of the kind keeps the email it had."""
    import main
    _, _, body = main._render_alert_digest(
        "s1", [{"title": "A", "year": 2026}], 1,
        signals=[{"code": "epidemic_parameters", "n": 1, "detail": "R0"}])
    assert "model specification is worth rereading" in body


# ── What is NEW: the date the article joined the scenario, not the library ────
# "New" meant `d.created_at > last_notified_at`: created in the LIBRARY since the last
# digest. An article already in the library that a later search or living review links to
# the scenario, the most common arrival in a library of half a million documents, was never
# reported. The link carries its date now (`assigned_at`, defaulted at insertion).
SID_LINK = "usr-alerts-linktime"
IDS_LINK = (9701, 9702, 9703, 9704, 9705)


@pytest.fixture
def linked_corpus(db_conn):
    from conftest import ensure_document_columns

    try:
        with main.engine.connect():
            pass
    except Exception:                                    # noqa: BLE001
        pytest.skip("main.engine cannot reach the database")
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
        created_chunk_table = ensure_document_columns(cur)
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("doi", "TEXT"),
                         ("scenario_type", "VARCHAR(128)"), ("is_duplicate", "BOOLEAN DEFAULT FALSE")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS "
                    "similarity_score DOUBLE PRECISION")
        cur.execute("SELECT to_regclass('scenario_settings') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_scenario_settings_table()
    # The boot DDL that gives the link its date (idempotent, safe to run again).
    main._ensure_user_scenarios_table()

    def _clean(cur):
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID_LINK,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS_LINK),))

    with db_conn.cursor() as cur:
        _clean(cur)
        # (id, created in the library, scenario_type, linked at; None = no link, "legacy" =
        # a link made before the column had a default)
        rows = (
            (9701, "2025-01-01", None, "2026-10-01"),     # old paper, linked after: NEW
            (9702, "2026-09-20", None, "legacy"),         # new paper, legacy link: NEW
            (9703, "2025-01-01", None, "2026-08-01"),     # linked before: not new
            (9704, "2025-01-01", SID_LINK, "2026-10-01"),  # typed in 2025, linked after: NEW
            (9705, "2026-09-25", SID_LINK, None),         # typed, never linked: not in the corpus
        )
        for doc_id, created, stype, linked in rows:
            cur.execute("INSERT INTO literature_document (id, title, abstract, year, source, "
                        "project_context, created_at, scenario_type) VALUES (%s, %s, %s, 2025, "
                        "'pubmed', 'literev', %s, %s)",
                        (doc_id, f"Article {doc_id}", "an abstract long enough to be read",
                         created, stype))
            if linked == "legacy":
                cur.execute("INSERT INTO article_scenarios (document_id, scenario_id, "
                            "similarity_score, assigned_at) VALUES (%s, %s, 0.9, NULL)",
                            (doc_id, SID_LINK))
            elif linked:
                cur.execute("INSERT INTO article_scenarios (document_id, scenario_id, "
                            "similarity_score, assigned_at) VALUES (%s, %s, 0.9, %s)",
                            (doc_id, SID_LINK, linked))
    yield db_conn
    with db_conn.cursor() as cur:
        _clean(cur)
        if created_chunk_table:
            cur.execute("DROP TABLE IF EXISTS document_chunk")


def test_an_article_linked_after_the_last_digest_is_new(linked_corpus):
    from datetime import datetime
    since = datetime(2026, 9, 1)
    with main.engine.connect() as conn:
        listed = main._new_articles_for_scenario(conn, SID_LINK, since)
        total = main._count_new_articles_for_scenario(conn, SID_LINK, since)
        n_linked = main._count_new_linked_articles(conn, SID_LINK, since)
        relevant = main._new_relevant_rows(conn, SID_LINK, since, 0.45)
    # Ordered by the date each one joined the scenario, newest first (the id breaks a tie).
    assert [a["id"] for a in listed] == [9704, 9701, 9702]
    assert total == 3
    assert n_linked == total, "every article announced is one the corpus holds"
    assert sorted(r["id"] for r in relevant) == [9701, 9702, 9704]


def test_a_first_digest_still_lists_everything_by_arrival(linked_corpus):
    with main.engine.connect() as conn:
        listed = main._new_articles_for_scenario(conn, SID_LINK, None)
        assert main._count_new_articles_for_scenario(conn, SID_LINK, None) == 4
    assert [a["id"] for a in listed] == [9704, 9701, 9702, 9703]


def test_the_legacy_column_announces_nothing(linked_corpus):
    """The corpus of a scenario is its links (Migration 1, docs/archive/
    scenario-type-migration.md). The digest read a second membership, the legacy
    `scenario_type` stamped at ingestion, and so announced as new for a scenario an article
    its corpus, its counters and its threshold never show (9705), and dated a linked article
    by its ingestion instead of the day it joined the corpus (9704). It was the last reader
    of that column (audit A10-36)."""
    from datetime import datetime
    with main.engine.connect() as conn:
        for since in (None, datetime(2026, 9, 1)):
            listed = [a["id"] for a in main._new_articles_for_scenario(conn, SID_LINK, since)]
            assert 9705 not in listed, "an article with no link is not in the scenario"
            total = main._count_new_articles_for_scenario(conn, SID_LINK, since)
            assert total == main._count_new_linked_articles(conn, SID_LINK, since) == len(listed)
    assert "scenario_type" not in main._ARRIVALS_CTE


def test_a_new_link_is_dated_by_default(linked_corpus):
    from datetime import datetime
    with linked_corpus.cursor() as cur:
        cur.execute("UPDATE literature_document SET created_at = '2024-01-01' WHERE id = 9703")
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s AND document_id = 9703",
                    (SID_LINK,))
        # The insert every search and the living review use: no assigned_at in it.
        cur.execute("INSERT INTO article_scenarios (document_id, scenario_id, similarity_score) "
                    "VALUES (9703, %s, NULL)", (SID_LINK,))
        cur.execute("SELECT assigned_at FROM article_scenarios WHERE scenario_id = %s "
                    "AND document_id = 9703", (SID_LINK,))
        assigned = cur.fetchone()[0]
    assert assigned is not None
    with main.engine.connect() as conn:
        listed = main._new_articles_for_scenario(conn, SID_LINK, datetime(2026, 9, 1))
    assert 9703 in [a["id"] for a in listed], "an old paper linked today is news"
