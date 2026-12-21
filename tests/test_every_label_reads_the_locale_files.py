"""Every word of the interface comes from the locale files, and every date from one function.

Audit of 28 October 2026, A9-18, A8-31 (WP-25). The interface wrote some of its words inline,
`lang === "fr" ? "personnes/j" : "people/day"`, and some in English only: the SEIR parameter
table ("Infectious (d)", "Vaccination rate"), its units, its axis, the "e.g." of its fields,
the "to" of a pooled interval, the aria label "SEIR projection". The French page showed
English rows. Its dates were written fourteen ways: eight copies of the locale switch, four
calls with no locale at all (the browser's language, so English dates on a French page), two
raw ISO slices ("2026-10-28T14:03").

Words now live in `frontend/src/i18n/locales/{fr,en}.ts`, whose parity the vitest suite checks
(`i18n.test.tsx`), and dates go through `formatDate(iso, lang, opts)` (`lib/formatDate.ts`).
These tests read the sources, no browser, and say where a word or a date escaped.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend" / "src"

pytestmark = pytest.mark.skipif(not SRC.exists(), reason="pas de frontend dans cette copie")

#: `lang === "fr" ?`, the inline switch: the French and English words belong to the locales.
LANG_SWITCH = re.compile(r"""\blang\s*===?\s*["']fr["']\s*\?""")
#: `lang === "en" ? "..."`: the same switch the other way round, choosing a written word.
LANG_LITERAL = re.compile(r"""\blang\s*===?\s*["'](?:fr|en)["']\s*\?\s*["'`]""")
#: A date written by hand instead of through `formatDate`.
HAND_DATE = re.compile(r"toLocaleDateString\(|toLocaleTimeString\(|new Date\([^()]*\)\.toLocaleString\(")
#: A raw ISO slice of a timestamp: `created_at.slice(0, 16)`, `(x.extracted_at ?? "").slice(0, 10)`.
ISO_SLICE = re.compile(r"""_at\b[^;\n]{0,12}\)?\.slice\(0,\s*1[06]\)""")
#: An English name written in a component for a screen reader or a tooltip.
LITERAL_LABEL = re.compile(r"""\b(?:aria-label|title|placeholder)=["'][A-Za-z][A-Za-z]+ [a-z]+""")

#: What may keep a hand-written date, and why.
ALLOWED_DATES = {
    "frontend/src/lib/adminMonitor.ts":
        "the owner's monitor writes its times in a chosen time zone (`timeZone`), tested apart",
    "frontend/src/lib/formatDate.ts": "the one function itself",
}
#: A raw slice kept as the fallback of `formatDate`, for a value it cannot read.
ALLOWED_SLICES = {
    ("frontend/src/components/scenario/SituationReportsSection.tsx", "formatDate(r.published_at, lang, undefined, r.published_at.slice(0, 10))"),
}


def _sources(suffixes=(".ts", ".tsx")) -> list[Path]:
    return sorted(p for p in SRC.rglob("*") if p.suffix in suffixes and ".test." not in p.name)


def _lines(pattern: re.Pattern[str], allowed=lambda rel, line: False, suffixes=(".ts", ".tsx")) -> list[str]:
    out = []
    for f in _sources(suffixes):
        rel = str(f.relative_to(ROOT))
        for n, line in enumerate(f.read_text(encoding="utf-8").split("\n"), 1):
            stripped = line.strip()
            if stripped.startswith(("//", "*", "/*")):
                continue
            if pattern.search(line) and not allowed(rel, line):
                out.append(f"{rel}:{n}: {stripped[:110]}")
    return out


def test_no_component_switches_language_inline():
    """`lang === "fr" ? "..." : "..."` puts the words outside the locale files, where the
    parity test cannot see that one language lacks them. The components (`.tsx`): the owner's
    monitor (`lib/adminMonitor.ts`) picks a locale for its time zone by itself, and
    `lib/formatDate.ts` is the one switch."""
    offenders = _lines(LANG_SWITCH, suffixes=(".tsx",)) + _lines(LANG_LITERAL, suffixes=(".tsx",))
    assert not offenders, (
        "a word chosen inline by language; put both in fr.ts and en.ts and read t(...):\n"
        + "\n".join(sorted(set(offenders))))


def test_every_date_goes_through_format_date():
    offenders = _lines(HAND_DATE, lambda rel, line: rel in ALLOWED_DATES)
    offenders += _lines(ISO_SLICE, lambda rel, line: any(rel == p and s in line for p, s in ALLOWED_SLICES))
    assert not offenders, (
        "a date written by hand; use formatDate(iso, lang, opts) from lib/formatDate.ts:\n"
        + "\n".join(offenders))


def test_no_english_label_is_written_in_a_component():
    """An aria label, a tooltip or a placeholder in English words reads English to the French
    interface's screen reader: `aria-label="SEIR projection"` was one."""
    offenders = _lines(LITERAL_LABEL)
    assert not offenders, "a label written in a component; read it from the locales:\n" + "\n".join(offenders)


def test_the_locale_switch_lives_in_one_place():
    """`"fr-FR"` and `"en-US"` are named once, by `localeOf`."""
    offenders = _lines(re.compile(r"""["']fr-FR["']"""),
                       lambda rel, line: rel in ALLOWED_DATES)
    assert not offenders, "a locale named outside lib/formatDate.ts:\n" + "\n".join(offenders)


def test_every_allowed_exception_still_exists():
    for path, snippet in ALLOWED_SLICES:
        assert snippet in (ROOT / path).read_text(encoding="utf-8"), path
    for path in ALLOWED_DATES:
        assert (ROOT / path).exists(), path


def test_the_patterns_catch_what_the_audit_found():
    assert LANG_SWITCH.search('const perDay = lang === "fr" ? "personnes/j" : "people/day";')
    assert LANG_LITERAL.search('lang === "en" ? "Date" : "Date"')
    assert not LANG_LITERAL.search("lang === \"en\" ? n.label.en : n.label.fr")
    assert HAND_DATE.search("new Date(d.decided_at).toLocaleString()")
    assert HAND_DATE.search('d.toLocaleDateString(lang === "fr" ? "fr-FR" : "en-US")')
    assert not HAND_DATE.search("monitor.n_scored.toLocaleString(locale)")
    assert ISO_SLICE.search('{(q.created_at ?? "").slice(0, 16).replace("T", " ")}')
    assert ISO_SLICE.search("{r.published_at.slice(0, 10)}")
    assert LITERAL_LABEL.search('role="img" aria-label="SEIR projection"')
    assert not LITERAL_LABEL.search('title="NUTS 0"')


#: A link whose only child is an icon (`<a href=...><ExternalLink size={10} /></a>`): a lucide
#: icon is aria-hidden, so the link has no name unless its opening tag gives one.
ICON_ONLY_LINK = re.compile(r"<a\b((?:[^>{}]|\{[^{}]*\})*)>\s*<([A-Z]\w*)\b[^<>]*/>\s*</a>", re.S)


def test_a_link_drawn_as_an_icon_only_has_a_name():
    """The concept map's article links and the query hits' links were an ExternalLink icon
    alone: a screen reader announced "link", or the raw URL. Each takes `aria-label` from the
    locales (`common.openArticleNewTab`)."""
    offenders = []
    for f in _sources((".tsx",)):
        text = f.read_text(encoding="utf-8")
        for m in ICON_ONLY_LINK.finditer(text):
            if "aria-label" not in m.group(1):
                offenders.append(f"{f.relative_to(ROOT)}:{text.count(chr(10), 0, m.start()) + 1}: {m.group(0)[:90]}")
    assert not offenders, "an icon-only link without a name:\n" + "\n".join(offenders)
    assert ICON_ONLY_LINK.search('<a href={href} target="_blank" className="x"><ExternalLink size={10} /></a>')
