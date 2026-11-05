"""An alert can be left without a key, the subscription list shows only what the key owns,
and a renamed preset keeps its subscribers (WP-33).

What was wrong:
  - a digest had no way out: every route needs a key since 31 October 2026, and the only
    unsubscribe route took the key, an address and a scenario id;
  - GET /alerts/subscriptions had no key of its own and leaned on the access gate: with the
    gate off, anyone read which scenarios an address follows;
  - three presets of the living review carried keys that no scenario bears (audit A7-26).
    Renamed to the catalogue's ids, a subscription stored under an old key is still served,
    and nothing is rewritten.

What this file pins:
  - the token is an HMAC over (subscription id, address) under ALERT_UNSUBSCRIBE_SECRET: it
    round-trips, and an altered, forged or foreign token names no subscription;
  - GET /alerts/unsubscribe?token= answers without a key and asks; POST unsubscribes; a bad
    token answers 400, the same answer whatever was wrong, and too many of them 429; without
    the secret the route answers 404; the page speaks the subscriber's language;
  - the gate opens these two and nothing else;
  - the digest carries the link (and the List-Unsubscribe headers) only when the secret is set,
    and says how to unsubscribe from the app otherwise;
  - the subscription list needs a key and shows only the scenarios the key sees.

No mail leaves (the sender is stubbed); no source and no model is called.
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")

import main
from api import alerts as AL
from api import core as C
from conftest import patch_app

SECRET_ENV = "ALERT_UNSUBSCRIBE_SECRET"
SECRET = "test-unsubscribe-secret-0123456789abcdef"     # 40 characters, a test value


# ── fakes: the subscriptions table, in memory ────────────────────────────────────────
class _Result:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None

    def scalar(self):
        return len(self._rows)


class _FakeEngine:
    """Answers the subscription reads; records every statement, so that a test can say
    what was written."""

    def __init__(self, subs):
        self.subs, self.sql = subs, []

    def connect(self):
        return self

    begin = connect

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        q = str(sql)
        self.sql.append((q, dict(params or {})))
        if "FROM alert_subscriptions WHERE id = :id" in q:
            return _Result([r for r in self.subs if r["id"] == params["id"]])
        if q.lstrip().startswith("SELECT") and "FROM alert_subscriptions" in q:
            return _Result(list(self.subs))
        return _Result([])


def _sub(sid=7, email="ann@example.org", scenario_id="usr-1", active=True):
    return {"id": sid, "email": email, "scenario_id": scenario_id, "is_active": active,
            "frequency": "immediate", "last_notified_at": datetime(2026, 1, 1)}


@pytest.fixture
def secret(monkeypatch):
    monkeypatch.setenv(SECRET_ENV, SECRET)


# ── the token ─────────────────────────────────────────────────────────────────────────
def test_a_token_names_its_subscription_and_never_carries_the_address(monkeypatch, secret):
    patch_app(monkeypatch, "engine", _FakeEngine([_sub(7), _sub(8, "bob@example.org")]))
    tok = main.unsubscribe_token(7, "ann@example.org")
    assert main.subscription_for_token(tok)["id"] == 7
    assert main.subscription_for_token(main.unsubscribe_token(8, "bob@example.org"))["id"] == 8
    assert "ann" not in tok and "example" not in tok, "the address never travels in the link"
    assert main.unsubscribe_url(7, "ann@example.org") == \
        f"https://literev-scenario.com/api/alerts/unsubscribe?token={tok}"


def test_an_altered_or_forged_token_names_no_subscription(monkeypatch, secret):
    patch_app(monkeypatch, "engine", _FakeEngine([_sub(7), _sub(8, "bob@example.org")]))
    tok = main.unsubscribe_token(7, "ann@example.org")
    sid, sig = tok.split(".")
    flipped = sig[:-1] + ("A" if sig[-1] != "A" else "B")
    for bad in (f"8.{sig}",                                  # another subscription's id
                f"{sid}.{flipped}",                          # one character of the signature
                main.unsubscribe_token(7, "bob@example.org"),  # signed for another address
                f"999.{sig}",                                # a subscription that does not exist
                f"07.{sig}", f"99999999999.{sig}",           # not an id
                tok + "x", tok[:-1], sid, f"{sid}.", "", None, "<script>", "7." + "A" * 43):
        assert main.subscription_for_token(bad) is None, bad
    monkeypatch.setenv(SECRET_ENV, "another-secret-of-forty-characters-0000")
    assert main.subscription_for_token(tok) is None, "a token of another secret"


def test_without_a_secret_there_is_no_token(monkeypatch):
    monkeypatch.delenv(SECRET_ENV, raising=False)
    assert main.unsubscribe_token(7, "ann@example.org") is None
    assert main.unsubscribe_url(7, "ann@example.org") is None
    assert main.list_unsubscribe_headers(None) == {}
    monkeypatch.setenv(SECRET_ENV, "x" * (AL.UNSUBSCRIBE_SECRET_MIN_CHARS - 1))
    assert main.unsubscribe_token(7, "ann@example.org") is None, "too short is unset"


def test_the_language_is_the_subscribers():
    def req(accept_language=""):
        return SimpleNamespace(headers={"accept-language": accept_language})

    assert AL._unsubscribe_lang(req("fr-CH,fr;q=0.9,en;q=0.8"), None) == "fr"
    assert AL._unsubscribe_lang(req("de-DE,en;q=0.7,fr;q=0.5"), None) == "en"
    assert AL._unsubscribe_lang(req("en;q=0.4,fr;q=0.6"), None) == "fr"
    assert AL._unsubscribe_lang(req("de"), None) == "en", "the digest's language by default"
    assert AL._unsubscribe_lang(req("fr"), "en") == "en", "?lang= wins"


# ── the digest carries the link only when the secret is set ─────────────────────────
def _drive_digest(monkeypatch, subs, scenario_id=None):
    sent, asked = [], []
    eng = _FakeEngine(subs)
    patch_app(monkeypatch, "engine", eng)
    patch_app(monkeypatch, "_new_articles_for_scenario",
              lambda c, s, since, limit=25: asked.append(s) or [{"id": 1, "title": "A paper", "year": 2026}])
    patch_app(monkeypatch, "_count_new_articles_for_scenario", lambda c, s, since: 1)
    patch_app(monkeypatch, "_count_new_linked_articles", lambda c, s, since: 1)
    patch_app(monkeypatch, "_get_scenario_name", lambda s: "Mass casualty triage")
    patch_app(monkeypatch, "_get_scenario_threshold", lambda s: 0.45)
    patch_app(monkeypatch, "change_signals", lambda s, since, thr: {"new_relevant": 1, "signals": []})
    patch_app(monkeypatch, "_send_email_smtp", lambda *a, **k: sent.append((a, k)))
    from api import scenario_store
    monkeypatch.setattr(scenario_store, "scenario_can", lambda s, cap: True)
    monkeypatch.setenv("SMTP_HOST", "smtp.example.org")
    out = main._process_alert_digests(scenario_id, dry_run=False, respect_frequency=False)
    return out, sent, asked, eng


def test_the_digest_carries_the_link_when_the_secret_is_set(monkeypatch, secret):
    out, sent, _, _ = _drive_digest(monkeypatch, [_sub(7, scenario_id="usr-1")])
    assert out["sent"] == 1 and out["unsubscribe_link"] is True
    (args, kwargs), = sent
    html, body = args[5], args[6]
    url = main.unsubscribe_url(7, "ann@example.org")
    assert url in html and f"Unsubscribe from these alerts: {url}" in body
    assert kwargs["headers"] == {"List-Unsubscribe": f"<{url}>",
                                 "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}
    assert "tab Alerts" not in body


def test_without_the_secret_the_digest_says_how_to_leave_from_the_app(monkeypatch):
    monkeypatch.delenv(SECRET_ENV, raising=False)
    out, sent, _, _ = _drive_digest(monkeypatch, [_sub(7, scenario_id="usr-1")])
    assert out["sent"] == 1 and out["unsubscribe_link"] is False
    (args, kwargs), = sent
    html, body = args[5], args[6]
    assert "/alerts/unsubscribe" not in html and "/alerts/unsubscribe" not in body
    assert kwargs["headers"] == {}
    for part in (html, body):
        assert "open this scenario in LiteRev, tab Alerts, and unsubscribe your address" in part
    _s, html2, text2 = main._render_alert_digest("s1", [{"title": "A"}], 1)
    assert "tab Alerts" in html2 and "tab Alerts" in text2, "the renderer's default"


# ── a subscription stored under an old preset key ───────────────────────────────────
def test_a_subscription_under_an_old_preset_key_is_served_as_its_scenario(monkeypatch, secret):
    """'mass-casualty' became 'mass-casualty-triage'. The row is read as the scenario of today
    (its articles, its name, its link), sent once even when the same address also follows the
    new id, and never rewritten."""
    assert main.canonical_scenario_id("mass-casualty") == "mass-casualty-triage"
    assert main.canonical_scenario_id("usr-1") == "usr-1"
    assert main.scenario_id_aliases("mass-casualty-triage") == ["mass-casualty-triage", "mass-casualty"]
    subs = [_sub(3, "ann@example.org", "mass-casualty"),
            _sub(9, "Ann@Example.org", "mass-casualty-triage")]
    out, sent, asked, eng = _drive_digest(monkeypatch, subs)
    assert asked == ["mass-casualty-triage"], "one digest, on the scenario of today"
    assert out["sent"] == 1 and len(sent) == 1
    assert {"email": "Ann@Example.org", "scenario_id": "mass-casualty-triage",
            "skipped": "duplicate"} in out["results"]
    assert main.unsubscribe_url(3, "ann@example.org") in sent[0][0][5], "the stored row's own link"
    assert not [q for q, _ in eng.sql if "SET scenario_id" in q], "nothing is rewritten"
    # Asked for the scenario of today, the run reads the rows under the old key as well.
    _o, _s, _a, eng2 = _drive_digest(monkeypatch, subs, scenario_id="mass-casualty-triage")
    picked = [p for q, p in eng2.sql if "ANY(:sids)" in q]
    assert picked and picked[0]["sids"] == ["mass-casualty-triage", "mass-casualty"]


# ── the routes, on a real database with the gate on ─────────────────────────────────
MASTER = "test-write-key"
A_KEY, B_KEY = "lrk_" + "P" * 43, "lrk_" + "Q" * 43
A, B = "usk-wp33-aaaa", "usk-wp33-bbbb"
SA, SB_ = "usr-wp33-a", "usr-wp33-b"
ANN, BOB = "ann@wp33.example.org", "bob@wp33.example.org"


@pytest.fixture
def routes(db_conn, monkeypatch):
    """Two users with a scenario each; Ann follows both scenarios, Bob the second; the gate on
    and the secret set."""
    from fastapi.testclient import TestClient

    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL, to_regclass('alert_subscriptions') IS NULL")
        no_scen, no_subs = cur.fetchone()
    if no_scen:
        main._ensure_user_scenarios_table()
    if no_subs:
        main._ensure_alert_subscriptions_table()
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setenv(SECRET_ENV, SECRET)
    monkeypatch.setattr(C, "WRITE_API_KEY", MASTER)
    C.forget_access_cache()
    C.user_key_failures.clear()
    AL.unsubscribe_failures.clear()
    AL._unsubscribe_limiter.history.clear()

    def _clean(cur):
        cur.execute("DELETE FROM alert_subscriptions WHERE email LIKE %s", ("%@wp33.example.org",))
        cur.execute("DELETE FROM user_scenarios WHERE id LIKE 'usr-wp33-%'")
        cur.execute("DELETE FROM api_users WHERE id LIKE 'usk-wp33-%'")

    ids = {}
    with db_conn.cursor() as cur:
        _clean(cur)
        for uid, name, key in ((A, "Alice", A_KEY), (B, "Bob", B_KEY)):
            cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix) VALUES (%s, %s, %s, %s)",
                        (uid, name, hashlib.sha256(key.encode()).hexdigest(), key[:10]))
        for sid, owner in ((SA, A), (SB_, B)):
            cur.execute("INSERT INTO user_scenarios (id, name, query, owner_user_id) "
                        "VALUES (%s, %s, 'measles', %s)", (sid, f"Scenario {sid}", owner))
        for email, sid in ((ANN, SA), (ANN, SB_), (BOB, SB_)):
            cur.execute("INSERT INTO alert_subscriptions (email, scenario_id, frequency) "
                        "VALUES (%s, %s, 'weekly') RETURNING id", (email, sid))
            ids[(email, sid)] = cur.fetchone()[0]
    yield SimpleNamespace(client=TestClient(main.app), ids=ids, db=db_conn)
    with db_conn.cursor() as cur:
        _clean(cur)
    C.forget_access_cache()
    AL.unsubscribe_failures.clear()
    AL._unsubscribe_limiter.history.clear()


def _active(db, sub_id) -> bool:
    with db.cursor() as cur:
        cur.execute("SELECT is_active FROM alert_subscriptions WHERE id = %s", (sub_id,))
        return bool(cur.fetchone()[0])


def test_the_link_asks_then_unsubscribes_without_a_key(routes):
    sub_id = routes.ids[(ANN, SA)]
    tok = main.unsubscribe_token(sub_id, ANN)
    r = routes.client.get(f"/alerts/unsubscribe?token={tok}")
    assert r.status_code == 200 and r.json()["status"] == "confirm"
    assert _active(routes.db, sub_id), "opening the link changes nothing: a mail scanner opens it too"
    assert ANN not in r.text and "a***@wp33.example.org" in r.text
    assert r.json()["scenario"] == f"Scenario {SA}"
    r = routes.client.post(f"/alerts/unsubscribe?token={tok}")
    assert r.status_code == 200 and r.json()["status"] == "unsubscribed"
    assert not _active(routes.db, sub_id)
    assert _active(routes.db, routes.ids[(ANN, SB_)]), "only the subscription the link names"
    assert _active(routes.db, routes.ids[(BOB, SB_)])
    # Used again, or opened after: it says the address is unsubscribed.
    assert routes.client.post(f"/alerts/unsubscribe?token={tok}").json()["status"] == "unsubscribed"
    assert routes.client.get(f"/alerts/unsubscribe?token={tok}").json()["status"] == "unsubscribed"
    # A mail client's one-click POST (RFC 8058) carries a form body: it unsubscribes the same way.
    tok2 = main.unsubscribe_token(routes.ids[(BOB, SB_)], BOB)
    r = routes.client.post(f"/alerts/unsubscribe?token={tok2}", data={"List-Unsubscribe": "One-Click"})
    assert r.status_code == 200 and not _active(routes.db, routes.ids[(BOB, SB_)])


def test_the_page_speaks_the_subscribers_language(routes):
    tok = main.unsubscribe_token(routes.ids[(ANN, SA)], ANN)
    html = {"Accept": "text/html,application/xhtml+xml"}
    r = routes.client.get(f"/alerts/unsubscribe?token={tok}",
                          headers={**html, "Accept-Language": "fr-CH,fr;q=0.9,en;q=0.8"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert '<html lang="fr">' in r.text and "Me désabonner" in r.text
    assert '<form method="post">' in r.text and "<script" not in r.text
    assert r.headers["referrer-policy"] == "no-referrer" and r.headers["cache-control"] == "no-store"
    assert "default-src 'none'" in r.headers["content-security-policy"]
    r = routes.client.get(f"/alerts/unsubscribe?token={tok}&lang=en", headers=html)
    assert '<html lang="en">' in r.text and ">Unsubscribe</button>" in r.text
    r = routes.client.get(f"/alerts/unsubscribe?token={tok}", headers={"Accept-Language": "fr"})
    assert r.json()["lang"] == "fr" and "ne recevra plus" in r.json()["message"]


def test_a_tampered_token_is_refused_without_saying_why(routes):
    sub_id = routes.ids[(ANN, SA)]
    tok = main.unsubscribe_token(sub_id, ANN)
    sid, sig = tok.split(".")
    other = routes.ids[(BOB, SB_)]
    answers = set()
    for bad in (f"{other}.{sig}", f"{sid}.{sig[:-1]}{'A' if sig[-1] != 'A' else 'B'}",
                main.unsubscribe_token(sub_id, BOB), f"2147483000.{sig}", "nonsense", ""):
        for method in ("GET", "POST"):
            r = routes.client.request(method, f"/alerts/unsubscribe?token={bad}")
            assert r.status_code == 400, (bad, method, r.status_code)
            answers.add(r.text)
    assert routes.client.post("/alerts/unsubscribe").status_code == 400, "no token at all"
    assert len(answers) == 1, "one answer, whatever part was wrong"
    assert _active(routes.db, sub_id) and _active(routes.db, other)


def test_refused_tokens_are_counted_per_address(routes):
    for _ in range(AL.unsubscribe_failures.limit):
        assert routes.client.get("/alerts/unsubscribe?token=1.forged").status_code == 400
    r = routes.client.get("/alerts/unsubscribe?token=1.forged")
    assert r.status_code == 429 and r.headers["retry-after"]
    good = main.unsubscribe_token(routes.ids[(ANN, SA)], ANN)
    assert routes.client.post(f"/alerts/unsubscribe?token={good}").status_code == 429, \
        "blocked is blocked, the right token included"
    assert _active(routes.db, routes.ids[(ANN, SA)])


def test_without_the_secret_the_route_does_not_exist(routes, monkeypatch):
    tok = main.unsubscribe_token(routes.ids[(ANN, SA)], ANN)
    monkeypatch.delenv(SECRET_ENV)
    for method in ("GET", "POST"):
        assert routes.client.request(method, f"/alerts/unsubscribe?token={tok}").status_code == 404
    assert _active(routes.db, routes.ids[(ANN, SA)])


def test_the_gate_opens_the_link_and_nothing_else(routes):
    assert C.OPEN_ROUTES == ((None, "/health"), ("GET", "/alerts/unsubscribe"),
                             ("POST", "/alerts/unsubscribe"))
    c = routes.client
    assert c.delete(f"/alerts/unsubscribe?email={ANN}&scenario_id={SA}").status_code == 401
    assert c.get(f"/alerts/subscriptions?email={ANN}").status_code == 401
    assert c.post("/alerts/run-digests?dry_run=true").status_code == 401
    assert c.post("/alerts/send-digest?dry_run=true").status_code == 401
    assert c.put("/alerts/unsubscribe?token=x").status_code == 401
    # The keyed way still works, for the scenario the key owns.
    r = c.delete(f"/alerts/unsubscribe?email={ANN}&scenario_id={SA}&lang=en",
                 headers={"X-API-Key": A_KEY})
    assert r.status_code == 200 and not _active(routes.db, routes.ids[(ANN, SA)])
    r = c.delete(f"/alerts/unsubscribe?email=nobody@wp33.example.org&scenario_id={SA}&lang=en",
                 headers={"X-API-Key": A_KEY})
    assert r.status_code == 404 and r.json()["detail"] == "No subscription found"


def test_the_subscription_list_shows_only_what_the_key_owns(routes, monkeypatch):
    c = routes.client
    r = c.get(f"/alerts/subscriptions?email={ANN}", headers={"X-API-Key": MASTER})
    assert r.status_code == 200 and {s["scenario_id"] for s in r.json()} == {SA, SB_}
    # A user key: a route of the whole server, refused at the gate.
    assert c.get(f"/alerts/subscriptions?email={ANN}", headers={"X-API-Key": A_KEY}).status_code == 403
    # And were it let through, the handler keeps the key's own scenarios.
    def as_user(uid):
        return SimpleNamespace(state=SimpleNamespace(caller=C.Caller("user", uid, "x")))

    assert {s["scenario_id"] for s in main.list_subscriptions(ANN, request=as_user(A), _=None)} == {SA}
    assert {s["scenario_id"] for s in main.list_subscriptions(ANN, request=as_user(B), _=None)} == {SB_}
    assert main.list_subscriptions(BOB, request=as_user(A), _=None) == [], "never another user's subscribers"
    # With the gate off, the route takes the key of its own.
    monkeypatch.setenv("ACCESS_GATE", "0")
    assert c.get(f"/alerts/subscriptions?email={ANN}").status_code == 401
    assert c.get(f"/alerts/subscriptions?email={ANN}", headers={"X-API-Key": MASTER}).status_code == 200
