"""The language of a record, as ISO 639-1: what its source says, normalised, and failing
that what a small deterministic detector reads in its title and abstract.

The corpus filters and the bulk exclusion "not in English" (api/bulk_screening.py) read the
two columns this module fills on `literature_document`: `language_iso` (the ISO 639-1 code,
NULL when unknown) and `language_source` (`source`: given by the bibliographic source,
`detected`: read in the title and abstract here, `none`: neither says, NULL: not classified
yet). The raw value of the source stays in `language`, as the RIS export reads it.

Why both. The ingestion stored no language at all until now, and an archived backfill wrote
"en" whenever a source gave none, so a stored "en" proves nothing. PubMed's `eng`, Europe
PMC's `eng`, OpenAlex's and Crossref's `en` are the sources' own words: they win, because a
French article indexed by PubMed often carries an English title and an English abstract,
and only the source knows the language it was published in. The detector is the fallback
for a record whose source said nothing: stop-word frequencies of seven languages, no model,
no dependency, the same answer every time, and no answer at all (None) when the text is too
short or two languages are too close to call. Unknown stays unknown, and a bulk exclusion
"not in English" never touches it.

Pure: no connection, no I/O.
"""
from __future__ import annotations

import re
from typing import Any

#: English, the language the corpus filter and the bulk exclusion compare with.
ENGLISH = "en"

#: What `language_source` holds once a record is classified.
SOURCE_GIVEN, DETECTED, UNDETERMINED = "source", "detected", "none"
LANGUAGE_SOURCES = (SOURCE_GIVEN, DETECTED, UNDETERMINED)

#: Every ISO 639-1 code.
ISO_639_1 = frozenset("""
aa ab ae af ak am an ar as av ay az ba be bg bi bm bn bo br bs ca ce ch co cr cs cu cv cy da
de dv dz ee el en eo es et eu fa ff fi fj fo fr fy ga gd gl gn gu gv ha he hi ho hr ht hu hy
hz ia id ie ig ii ik io is it iu ja jv ka kg ki kj kk kl km kn ko kr ks ku kv kw ky la lb lg
li ln lo lt lu lv mg mh mi mk ml mn mr ms mt my na nb nd ne ng nl nn no nr nv ny oc oj om or
os pa pi pl ps pt qu rm rn ro ru rw sa sc sd se sg si sk sl sm sn so sq sr ss st su sv sw ta
te tg th ti tk tl tn to tr ts tt tw ty ug uk ur uz ve vi vo wa wo xh yi yo za zh zu
""".split())

#: The other names a source gives a language: ISO 639-2 (bibliographic and terminology
#: codes, PubMed's and Europe PMC's), and the names in English, French, Italian and the
#: language itself. One line per language: its ISO 639-1 code, then its names.
_NAMES = """
af afr afrikaans
sq alb sqi albanian albanais albanese shqip
am amh amharic
ar ara arabic arabe araba
hy arm hye armenian
az aze azerbaijani
eu baq eus basque euskara
be bel belarusian
bn ben bengali
bs bos bosnian
bg bul bulgarian bulgare bulgaro
my bur mya burmese
ca cat catalan català catalano
zh chi zho chinese chinois cinese 中文
hr hrv scr croatian croate croato hrvatski
cs cze ces czech tchèque ceco čeština
da dan danish danois danese dansk
nl dut nld dutch flemish néerlandais olandese nederlands
en eng english anglais inglese
eo epo esperanto
et est estonian
fi fin finnish finnois finlandese suomi
fr fre fra french français francais francese
ka geo kat georgian
de ger deu german allemand tedesco deutsch
gl glg galician galego
el gre ell greek grec greco
he heb hebrew hébreu ebraico
hi hin hindi
hu hun hungarian hongrois ungherese magyar
is ice isl icelandic
id ind indonesian
ga gle irish
it ita italian italien italiano
ja jpn japanese japonais giapponese 日本語
kk kaz kazakh
ko kor korean coréen coreano 한국어
ku kur kurdish
la lat latin latino
lv lav latvian
lt lit lithuanian
lb ltz luxembourgish
mk mac mkd macedonian
ms may msa malay
ml mal malayalam
mt mlt maltese
mi mao mri maori
mn mon mongolian
ne nep nepali
no nor norwegian norvégien norvegese norsk
nb nob bokmål
nn nno nynorsk
fa per fas persian farsi
pl pol polish polonais polacco polski
pt por portuguese portugais portoghese português portugues
pa pan punjabi
ps pus pashto
ro rum ron mol romanian roumain rumeno română
ru rus russian russe russo русский
sa san sanskrit
sr srp scc serbian serbe serbo
sk slo slk slovak slovaque slovacco
sl slv slovenian slovene
so som somali
es spa spanish castilian espagnol spagnolo español espanol
sw swa swahili
sv swe swedish suédois svedese svenska
tl tgl tagalog filipino
ta tam tamil
te tel telugu
th tha thai
bo tib bod tibetan
tr tur turkish turc turco türkçe
uk ukr ukrainian ukrainien ucraino українська
ur urd urdu
uz uzb uzbek
vi vie vietnamese vietnamien vietnamita
cy wel cym welsh gallois
yi yid yiddish
rw kin kinyarwanda
gd gla gaelic
km khm khmer
lo lao lao
si sin sinhala
kn kan kannada
mr mar marathi
gu guj gujarati
ha hau hausa
yo yor yoruba
zu zul zulu
xh xho xhosa
fo fao faroese
fy fry frisian
br bre breton
oc oci occitan
co cos corsican
ht hat haitian
"""

#: name -> ISO 639-1. The codes that say nothing (`und` undetermined, `mul` several, `zxx`
#: no linguistic content, `mis`) are absent: they read as unknown.
LANGUAGE_ALIASES: dict[str, str] = {}
for _line in _NAMES.strip().splitlines():
    _code, *_names = _line.split()
    for _n in (_code, *_names):
        LANGUAGE_ALIASES.setdefault(_n, _code)
del _line, _code, _names, _n

#: The separators between the languages of a value that lists several ("eng; fre").
_ITEM_SEP = re.compile(r"[,;|/]+")
#: A language's name or code: the first run of letters of an item, so that a tag's region
#: ("en-US", "pt_BR") and a bracket ("English (US)", "[eng]") are left out.
_TOKEN = re.compile(r"[^\s()\[\]{}\-_.:0-9'\"]+")


def _items(value: Any) -> list[str]:
    """The language items a source's value carries: a string ("eng; fre"), a list of them,
    or a mapping such as CORE's and OpenAIRE's ({"code": "en", "name": "English"})."""
    if value is None:
        return []
    if isinstance(value, dict):
        return _items(value.get("code") or value.get("name") or value.get("label"))
    if isinstance(value, (list, tuple, set)):
        out: list[str] = []
        for v in value:
            out.extend(_items(v))
        return out
    return [p for p in _ITEM_SEP.split(str(value)) if p.strip()]


def normalise_language(value: Any) -> str | None:
    """The ISO 639-1 code of what a source stores as a record's language, or None.

    Reads ISO 639-1 ("en", "fr"), ISO 639-2 ("eng", "fre", "fra", "ita"), a tag with its
    region ("en-US", "pt_BR"), a name ("English", "Français", "italiano") and a list of
    several ("eng; fre", ["eng", "fre"]). A record published in several languages, one of
    them English, is English: it can be read in English. Otherwise the first language the
    value names. An unknown word, and the codes that say nothing ("und", "mul"), are None.
    Pure."""
    found: list[str] = []
    for item in _items(value):
        m = _TOKEN.search(item.strip().lower())
        if not m:
            continue
        word = m.group(0)
        iso = LANGUAGE_ALIASES.get(word) or (word if word in ISO_639_1 else None)
        if iso and iso not in found:
            found.append(iso)
    if not found:
        return None
    return ENGLISH if ENGLISH in found else found[0]


def source_language_text(value: Any) -> str | None:
    """What a source said of a record's language, as the text `literature_document.language`
    keeps (the RIS export writes it as given): its items joined by "; ", at most 100
    characters. None when it said nothing. Pure."""
    items = [i.strip() for i in _items(value) if i.strip()]
    return "; ".join(items)[:100] or None


# ── The detector ─────────────────────────────────────────────────────────────
#: The frequent function words of each language the detector knows, as they appear in
#: scientific prose. A word several languages share counts for each, divided between them.
_STOPWORDS = {
    "en": """the of and to in is was were are with for that this these by on from as at be
             been an or which between we our not than have has after during among more both
             their it its but also all there other into may can who those such however while
             whether about most when were each only within""",
    "fr": """le la les des du de et est une un dans pour par sur avec au aux qui que ces cette
             sont ont été chez plus entre ou nous notre leur leurs pas ne mais aussi lors selon
             après dont était être cet ainsi sans sous sa son ses elle il en à l d qu ce""",
    "de": """der die das und ist zu den dem des mit von im ein eine einer eines einem auf für
             nicht sich bei als auch wurde wurden werden sind war nach wie oder aus zur zum
             durch über unter wird kann zwischen sowie diese dieser bzw es an in""",
    "es": """el la los las de del y en que un una por para con se es al lo como más fue son
             entre sobre este esta estos estas sin también han ha su sus mediante cuando muy
             desde hasta ser fueron pero hay según""",
    "it": """il lo la gli le di del della delle dei degli e è che in per con un una uno non
             sono nel nella nei negli al alla ai dal dalla da si come più anche stato stati
             essere tra fra questo questa ed ad sulla sul ha hanno l dell all nell""",
    "pt": """o os a as de do da dos das e em no na nos nas um uma que para com por se é foi
             foram ao aos mais como entre são ser pelo pela pelos pelas também não sua seu
             seus suas sobre este esta através após quando""",
    "nl": """de het een en van in is op te dat die met voor zijn niet aan bij ook als door werd
             werden worden wordt er naar om tot uit of deze dit over kan heeft hebben tussen
             onder meer na nog""",
}
#: The languages the detector knows.
DETECTED_LANGUAGES = tuple(_STOPWORDS)
_WORD_LANGS: dict[str, tuple[str, ...]] = {}
for _lang, _words in _STOPWORDS.items():
    for _w in set(_words.split()):
        _WORD_LANGS[_w] = _WORD_LANGS.get(_w, ()) + (_lang,)
del _lang, _words, _w

#: The words of a text: runs of letters, accents included.
_WORD_RUN = re.compile(r"[^\W\d_]+", re.UNICODE)
#: The detector reads this much of the title and abstract: the language is settled long
#: before, and an abstract of 20,000 characters would only cost time.
DETECT_MAX_CHARS = 2000
#: Below this many words, no answer: a title alone rarely says its language.
DETECT_MIN_WORDS = 12
#: The best language's weighted stop words, at least this many and this share of the words.
DETECT_MIN_HITS = 4.0
DETECT_MIN_SHARE = 0.12
#: And at least this many times the second's: two languages too close to call are no answer.
DETECT_MARGIN = 1.6


def detect_language(title: str | None, abstract: str | None) -> str | None:
    """The ISO 639-1 code of the language of a title and abstract, among
    `DETECTED_LANGUAGES`, or None when the text does not say clearly enough.

    Counts the function words of each language (`_STOPWORDS`), a word shared by several
    counting for each in equal parts. None below DETECT_MIN_WORDS words, when the best
    language has fewer than DETECT_MIN_HITS of its words or under DETECT_MIN_SHARE of the
    text, or when it does not lead the second by DETECT_MARGIN. Deterministic and pure: no
    model, no dependency, the same answer every time."""
    text = f"{title or ''} {abstract or ''}"[:DETECT_MAX_CHARS].lower()
    words = _WORD_RUN.findall(text)
    if len(words) < DETECT_MIN_WORDS:
        return None
    scores = dict.fromkeys(DETECTED_LANGUAGES, 0.0)
    for w in words:
        langs = _WORD_LANGS.get(w)
        if langs:
            share = 1.0 / len(langs)
            for lang in langs:
                scores[lang] += share
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    (best, s1), (_second, s2) = ranked[0], ranked[1]
    if s1 < DETECT_MIN_HITS or s1 / len(words) < DETECT_MIN_SHARE or s1 < DETECT_MARGIN * s2:
        return None
    return best


#: The value an archived backfill wrote for a record whose source gave no language: a stored
#: "en" written before this module proves nothing (`classify_language`, `legacy=True`).
_LEGACY_DEFAULT = "en"


def classify_language(raw: Any, title: str | None, abstract: str | None,
                      *, legacy: bool = False) -> tuple[str | None, str]:
    """(ISO 639-1 code or None, how it is known) for a record: what its source says
    (`normalise_language`, SOURCE_GIVEN), else what its title and abstract say
    (`detect_language`, DETECTED), else (None, UNDETERMINED).

    `legacy`: `raw` was stored before this module, when an archived backfill wrote "en"
    for every record whose source said nothing. A bare "en" is then no evidence, and the
    detector decides; any other value ("eng", "fre", "it") was the source's. Pure."""
    if not (legacy and str(raw or "").strip().lower() == _LEGACY_DEFAULT):
        iso = normalise_language(raw)
        if iso:
            return iso, SOURCE_GIVEN
    detected = detect_language(title, abstract)
    return (detected, DETECTED) if detected else (None, UNDETERMINED)
