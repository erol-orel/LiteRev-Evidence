"""L'interface a deux thèmes, et rien ne doit pouvoir en échapper en silence.

Le mode sombre est l'interface d'origine ; le mode clair est obtenu en changeant la valeur
de variables CSS, sans toucher aux ~3 000 classes de couleur déjà écrites. Cela tient à
trois conditions, et chacune se casse par simple distraction :

1. une teinte employée dans `src/` doit être déclarée dans `tailwind.config.js`, sinon elle
   garde la valeur fixe de Tailwind et reste claire sur fond clair ;
2. la même teinte doit avoir ses deux jeux de valeurs dans `src/theme.css` ;
3. une couleur écrite en dur dans une classe (`bg-[#0a1410]`) ne suit aucun thème.

Ces tests lisent les fichiers, sans navigateur : ils disent ce qui manque et où.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend" / "src"
CONFIG = ROOT / "frontend" / "tailwind.config.js"
THEME = SRC / "theme.css"
INDEX_HTML = ROOT / "frontend" / "index.html"

pytestmark = pytest.mark.skipif(not SRC.exists(), reason="pas de frontend dans cette copie")

#: Les préfixes d'utilitaires Tailwind qui portent une couleur.
PREFIX = (r"(?:bg|text|border|from|to|via|ring|fill|stroke|divide|placeholder|accent|"
          r"decoration|outline|shadow|caret)")
#: `text-rose-300`, `bg-brand-500/20`... La teinte est le groupe 1.
HUE_CLASS = re.compile(rf"\b{PREFIX}-([a-z]{{3,12}})-(?:50|[1-9]00|950)\b")
#: Une couleur écrite en dur dans une classe : `bg-[#0a1410]`, `text-[#fff]`.
FIXED_CLASS = re.compile(rf"\b{PREFIX}-\[#[0-9a-fA-F]{{3,8}}\]")

#: Une teinte lue dans sa variable, dans un style en ligne : `rgb(var(--c-teal-400) / 0.2)`.
HUE_VAR = re.compile(r"--c-([a-z]{3,12})-(?:50|[1-9]00|950)\b")

#: Les noms qui ressemblent à une teinte sans en être une (`border-l-2`, `top-1/2`...).
NOT_HUES = {"none", "transparent", "current", "inherit", "auto", "full", "screen"}


def _tsx_files() -> list[Path]:
    return sorted(p for p in SRC.rglob("*.tsx") if ".test." not in p.name)


def _hues_in_use() -> dict[str, set[str]]:
    """Teinte -> fichiers qui l'emploient, en classe ou en variable (`rgb(var(--c-teal-400))`
    dans un style en ligne)."""
    found: dict[str, set[str]] = {}
    for f in _tsx_files():
        text = f.read_text(encoding="utf-8")
        for hue in HUE_CLASS.findall(text) + HUE_VAR.findall(text):
            if hue in NOT_HUES:
                continue
            found.setdefault(hue, set()).add(str(f.relative_to(ROOT)))
    return found


def _declared_hues() -> set[str]:
    text = CONFIG.read_text(encoding="utf-8")
    block = re.search(r"const HUES = \[(.*?)\]", text, re.S)
    assert block, "tailwind.config.js ne déclare plus de liste HUES"
    return set(re.findall(r"'([a-z]+)'", block.group(1)))


def test_every_hue_in_use_follows_the_theme():
    """Une teinte oubliée garde la valeur fixe de Tailwind : claire sur fond clair."""
    missing = {h: sorted(f)[:3] for h, f in _hues_in_use().items() if h not in _declared_hues()}
    assert not missing, (
        "ces teintes sont employées mais absentes de HUES dans tailwind.config.js, "
        f"donc elles ne suivent pas le thème : {missing}")


def test_every_declared_hue_has_both_sets_of_values():
    """Déclarer une teinte sans la générer donnerait une variable vide, donc du noir."""
    css = THEME.read_text(encoding="utf-8")
    dark, light = css.split("[data-theme='light']", 1)
    for hue in sorted(_declared_hues()):
        for shade in (50, 300, 500, 700, 950):
            var = f"--c-{hue}-{shade}:"
            assert var in dark, f"{var} manque au jeu sombre de theme.css"
            assert var in light, f"{var} manque au jeu clair de theme.css"


def test_the_light_set_is_not_a_copy_of_the_dark_one():
    """Garde-fou sur le générateur : un mode clair identique au sombre serait silencieux."""
    css = THEME.read_text(encoding="utf-8")
    dark, light = css.split("[data-theme='light']", 1)
    found = re.search(r"--c-brand-300: ([^;]+);", dark)
    light_found = re.search(r"--c-brand-300: ([^;]+);", light)
    assert found and light_found
    assert found.group(1) != light_found.group(1), "les deux jeux donnent la même couleur"


def test_no_colour_is_written_in_stone_in_a_class():
    """`bg-[#0a1410]` reste sombre sous tous les thèmes : c'est exactement le piège."""
    offenders = {
        str(f.relative_to(ROOT)): sorted(set(FIXED_CLASS.findall(f.read_text(encoding="utf-8"))))
        for f in _tsx_files()
        if FIXED_CLASS.search(f.read_text(encoding="utf-8"))
    }
    assert not offenders, (
        "ces classes portent une couleur fixe ; passer par une variable du thème "
        f"(`bg-[rgb(var(--surface))]`) : {offenders}")


def test_the_page_is_painted_before_react_starts():
    """Sans ce script, une page choisie en clair s'affiche sombre puis saute."""
    html = INDEX_HTML.read_text(encoding="utf-8")
    assert "literev-theme" in html, "index.html ne lit plus le thème choisi"
    assert "data-theme" in html, "index.html ne pose plus le thème avant le rendu"
    provider = (SRC / "theme" / "ThemeProvider.tsx").read_text(encoding="utf-8")
    assert 'STORAGE_KEY = "literev-theme"' in provider, (
        "la clé de stockage a changé dans le provider mais pas dans index.html")


def test_the_selected_pill_reads_in_both_themes():
    """Or sur vert foncé dans les deux thèmes : inversé, ce serait or sur vert pâle."""
    css = THEME.read_text(encoding="utf-8")
    dark, light = css.split("[data-theme='light']", 1)
    for part, name in ((dark, "sombre"), (light, "clair")):
        assert "--pill:" in part and "--on-pill:" in part, f"jeton de pastille absent en {name}"
    for f in _tsx_files():
        text = f.read_text(encoding="utf-8")
        assert "bg-brand-700 text-gold-400" not in text, (
            f"{f.relative_to(ROOT)} utilise encore l'ancienne pastille, illisible en clair")


# ── Ce que la classe ne voit pas : les styles en ligne, le noir, le blanc écrit en rgba ──
# (WP-25, audit A8-07, A8-28, A9-13.) La règle « aucune couleur gravée » ne lisait que les
# classes. La carte de chaleur des Stats peignait ses cellules en `style={{ backgroundColor:
# 'rgba(52, 211, 153, ...)', color: '#d1fae5' }}`, la légende de la prévision en
# `style={{ background: "#fbbf24" }}`, et une douzaine de textes et de traits de SVG en
# `rgba(255,255,255,a)` : blancs sur la surface blanche des graphiques du thème clair.

#: Une couleur écrite en dur : `#d1fae5`, `rgba(52, 211, 153, 0.4)`, `rgb(0 0 0)`. Une
#: variable du thème (`rgb(var(--c-teal-400) / 0.2)`) n'en est pas une.
LITERAL_COLOUR = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(\s*\d")
#: Le blanc du mode sombre écrit en toutes lettres : il ne suit aucun thème.
WHITE_RGBA = re.compile(r"rgba?\(\s*255\s*,\s*255\s*,\s*255")
#: Un attribut SVG blanc : `fill="#fff"`, `stroke="white"`.
WHITE_ATTRIBUTE = re.compile(r"""\b(?:fill|stroke|stopColor)=["'](?:#fff|#ffffff|white)["']""", re.I)
#: Un fond plein de couleur, sans transparence : `bg-brand-600`, pas `bg-brand-600/20`.
SOLID_BG = re.compile(r"(?<![:\w-])bg-([a-z]{3,12})-([1-9]00)(?![/\w])")
#: Un survol qui change de nuance : `hover:bg-brand-400`, pâle ou sombre selon le thème.
HOVER_SHADE = re.compile(r"hover:bg-[a-z]{3,12}-(?!500)[1-9]00(?![/\w])")
#: L'encre du thème (`text-white`, sans transparence) : presque noire en clair.
INK_TEXT = re.compile(r"(?<![:\w-])text-white(?![/\w-])")


def _style_blocks(text: str) -> list[tuple[int, str]]:
    """Chaque `style={{ ... }}` du fichier, accolades équilibrées, avec sa ligne."""
    out = []
    for m in re.finditer(r"style=\{\{", text):
        depth, i = 2, m.end()
        while i < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        out.append((text.count("\n", 0, m.start()) + 1, text[m.start():i]))
    return out


def _class_strings(text: str) -> list[tuple[int, str]]:
    """Le texte de chaque `className=` (chaîne ou gabarit), avec sa ligne."""
    out = []
    for m in re.finditer(r"className=(\"[^\"]*\"|\{`[^`]*`\}|\{[^{}]*\})", text):
        out.append((text.count("\n", 0, m.start()) + 1, m.group(1)))
    return out


def test_no_colour_is_written_in_stone_in_an_inline_style():
    """Un style en ligne échappe à Tailwind, donc au thème : il lit une variable ou rien."""
    offenders = []
    for f in _tsx_files():
        for line, block in _style_blocks(f.read_text(encoding="utf-8")):
            found = LITERAL_COLOUR.findall(block)
            if found:
                offenders.append(f"{f.relative_to(ROOT)}:{line}: {sorted(set(found))}")
    assert not offenders, (
        "ces styles en ligne portent une couleur fixe ; lire une variable du thème "
        "(`rgb(var(--c-emerald-400) / 0.4)`) ou passer par une classe :\n" + "\n".join(offenders))


def test_no_white_is_written_out_for_a_chart():
    """Le blanc d'un SVG vient de `chartColors(useResolvedTheme()).ink`, dosé par
    `fillOpacity` ou `strokeOpacity` : `rgba(255,255,255,a)` restait blanc sur blanc."""
    offenders = []
    for f in sorted(p for p in SRC.rglob("*") if p.suffix in {".ts", ".tsx"} and ".test." not in p.name):
        for n, line in enumerate(f.read_text(encoding="utf-8").split("\n"), 1):
            if WHITE_RGBA.search(line) or WHITE_ATTRIBUTE.search(line):
                offenders.append(f"{f.relative_to(ROOT)}:{n}: {line.strip()[:100]}")
    assert not offenders, "du blanc écrit en dur, invisible en thème clair :\n" + "\n".join(offenders)


#: A colour written out in an SVG colour attribute, or as the fallback of one: `fill="#f472b6"`,
#: `stroke={"#38bdf8"}`, `fill={x ?? "#f472b6"}`, `fill="rgba(52,211,153,0.13)"`.
SVG_LITERAL = re.compile(r"""\b(?:fill|stroke|stopColor|floodColor|observedColor|color)=\{?\s*["'](?:#[0-9a-fA-F]{3,8}|rgba?\()"""
                         r"""|\?\?\s*["']#[0-9a-fA-F]{3,8}["']""")


def test_no_colour_is_written_out_in_an_svg_attribute():
    """An SVG attribute cannot read a CSS variable, so a chart takes its colours from
    `chartColors(useResolvedTheme())`. The SEIR projection drew its series and the date of its
    peak in 400 shades written out (1.7 to 2.1:1 on the white chart of the light theme), and the
    clustering map its hulls in literal rgba: neither followed the theme."""
    offenders = []
    for f in _tsx_files():
        for n, line in enumerate(f.read_text(encoding="utf-8").split("\n"), 1):
            if SVG_LITERAL.search(line):
                offenders.append(f"{f.relative_to(ROOT)}:{n}: {line.strip()[:100]}")
    assert not offenders, "une couleur écrite en dur dans un attribut SVG :\n" + "\n".join(offenders)
    assert SVG_LITERAL.search('fill={observedColor ?? "#f472b6"}')
    assert SVG_LITERAL.search('observedColor="#f472b6" />')
    assert SVG_LITERAL.search('<polygon fill="rgba(52,211,153,0.13)"')
    assert not SVG_LITERAL.search("fill={chart.ink} stroke={color}")


def test_black_only_dims_the_page_behind_a_dialog():
    """`bg-black/20` faisait un creux sombre en mode sombre et une tache grise en clair :
    un panneau prend l'encre du thème (`bg-white/5`). Le noir reste pour le voile derrière
    une boîte de dialogue (`fixed inset-0`), qui assombrit la page dans les deux thèmes, et
    pour le fond d'une vidéo."""
    offenders = []
    for f in _tsx_files():
        lines = f.read_text(encoding="utf-8").split("\n")
        for n, line in enumerate(lines, 1):
            if "bg-black" not in line:
                continue
            scrim = "fixed inset-0" in line
            video = any("<video" in previous for previous in lines[max(0, n - 12):n])
            if not (scrim or video):
                offenders.append(f"{f.relative_to(ROOT)}:{n}: {line.strip()[:100]}")
    assert not offenders, "du noir hors d'un voile ou d'une vidéo :\n" + "\n".join(offenders)


def test_white_stays_white_only_on_the_shade_both_themes_share():
    """Le thème clair donne à la nuance n la nuance 1000 - n : un fond plein `bg-brand-600`
    y devient `brand-400`, pâle. L'encre (`text-white`) y devient presque noire, lisible, mais
    sur un fond `500`, le seul qui ne bouge pas, elle donnait du vert foncé sur vert moyen.
    Donc le blanc qui doit le rester (`text-onsolid`) se pose sur une nuance 500, et un fond
    plein qui change de nuance ne porte pas `text-white` en guise de blanc."""
    offenders = []
    for f in _tsx_files():
        for line, cls in _class_strings(f.read_text(encoding="utf-8")):
            solids = SOLID_BG.findall(cls)
            if "text-onsolid" in cls and not any(shade == "500" for _hue, shade in solids):
                offenders.append(f"{f.relative_to(ROOT)}:{line}: text-onsolid hors d'un fond 500")
            if "text-onsolid" in cls and HOVER_SHADE.search(cls):
                offenders.append(f"{f.relative_to(ROOT)}:{line}: text-onsolid survolé sur une autre "
                                 "nuance (hover:brightness-90 garde la teinte)")
            if INK_TEXT.search(cls) and solids:
                offenders.append(f"{f.relative_to(ROOT)}:{line}: text-white sur bg-{solids[0][0]}-{solids[0][1]}")
    assert not offenders, (
        "un bouton plein écrit en blanc : `bg-<teinte>-500 ... text-onsolid` :\n" + "\n".join(offenders))


def test_the_inline_checks_see_what_they_forbid():
    """Les motifs ci-dessus attrapent bien les formes que l'audit a relevées."""
    assert LITERAL_COLOUR.search("style={{ backgroundColor: bg, color: '#d1fae5' }}")
    assert LITERAL_COLOUR.search("style={{ background: `rgba(52, 211, 153, ${a})` }}")
    assert not LITERAL_COLOUR.search("style={{ backgroundColor: `rgb(var(--c-teal-400) / ${a})` }}")
    assert WHITE_RGBA.search('stroke="rgba(255,255,255,0.12)"')
    assert WHITE_ATTRIBUTE.search('<text fill="#fff">')
    assert SOLID_BG.findall("rounded bg-brand-600 hover:bg-brand-500 text-white") == [("brand", "600")]
    assert not SOLID_BG.findall("bg-brand-500/20 text-white")
    assert INK_TEXT.search("bg-teal-600 text-white font-semibold")
    assert not INK_TEXT.search("bg-teal-600 text-white/70")


#: Tailwind 3's opacity scale, every 5 from 0 to 100: a modifier outside it (`/3`, `/8`)
#: generates no class at all, unless `opacity` in tailwind.config.js names it.
TAILWIND_OPACITY = set(range(0, 101, 5))
#: `bg-white/3`, `border-brand-500/8`, `hover:bg-white/8`... The number is group 1.
ALPHA_MODIFIER = re.compile(rf"\b{PREFIX}-[a-z]+(?:-(?:50|[1-9]00|950))?/(\d+)\b")


def test_every_opacity_modifier_in_use_generates_a_class():
    """`bg-white/3` and `border-white/8` were written about 170 times and generated nothing:
    a panel had no fill, and a line took Tailwind's default grey (#e5e7eb), bright on the dark
    theme. Every integer modifier in use is on Tailwind's scale or named in `opacity`."""
    config = CONFIG.read_text(encoding="utf-8")
    block = re.search(r"opacity:\s*\{(.*?)\}", config, re.S)
    assert block, "tailwind.config.js no longer extends the opacity scale"
    extended = {int(k) for k in re.findall(r"(\d+):\s*'0\.\d+'", block.group(1))}
    missing: dict[int, str] = {}
    for f in _tsx_files():
        for n in ALPHA_MODIFIER.findall(f.read_text(encoding="utf-8")):
            if int(n) not in TAILWIND_OPACITY | extended:
                missing.setdefault(int(n), str(f.relative_to(ROOT)))
    assert not missing, (f"these opacity modifiers generate no class: {missing}; add them to "
                         "`opacity` in tailwind.config.js")
