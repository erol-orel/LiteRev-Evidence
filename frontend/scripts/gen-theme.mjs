/**
 * Génère src/theme.css : une variable CSS par teinte et par nuance, en deux jeux.
 *
 * Pourquoi : l'interface a été écrite en mode sombre, avec ~3 000 classes de couleur
 * (`text-white/80`, `border-white/10`, `text-brand-300`, `bg-rose-500/10`...). Réécrire
 * chacune avec une variante `dark:` serait des milliers de modifications à la main, donc
 * à la place les couleurs de Tailwind deviennent des variables, et c'est le thème qui
 * change leur valeur. Aucune classe de composant ne bouge.
 *
 * La règle du mode clair : la nuance n devient la nuance 1000 - n de la MÊME teinte
 * (300 ↔ 700, 400 ↔ 600, 500 inchangé). Le code utilise les nuances claires pour le
 * texte et les bordures sur fond sombre, et des fonds en transparence ; inverser l'échelle
 * donne donc du texte foncé et des teintes pâles sur fond clair, ce qui est exactement ce
 * qu'il faut, sans toucher aux composants.
 *
 * `white` est traité comme une couleur sémantique : dans ce code il veut dire « premier
 * plan » (`text-white/70` = texte, `bg-white/[0.03]` = panneau, `border-white/10` = filet).
 * Il devient donc `--ink`, blanc en sombre et presque noir en clair. Le blanc qui doit
 * RESTER blanc, sur un bouton plein, s'écrit `text-onsolid`.
 *
 * Lancer : node scripts/gen-theme.mjs  (depuis frontend/)
 */
import { writeFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'
import colors from 'tailwindcss/colors.js'

const SHADES = [50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950]

/** Les échelles de la marque, telles qu'elles sont dans tailwind.config.js. */
const BRAND = {
  brand: { 50: '#f0f7f3', 100: '#d6eade', 200: '#aed4bc', 300: '#7db897', 400: '#4d9c72',
           500: '#2d7a52', 600: '#1f5c3c', 700: '#0A3621', 800: '#082a1a', 900: '#051d12',
           950: '#030f09' },
  gold:  { 50: '#fdf8ec', 100: '#faefd0', 200: '#f5dea0', 300: '#efc96a', 400: '#E3AC3B',
           500: '#d4941a', 600: '#b07612', 700: '#8a5a0e', 800: '#6b4410', 900: '#573711',
           950: '#311d05' },
  forest: { 50: '#f2f5f3', 100: '#e0e8e3', 200: '#c1d1c7', 300: '#9ab4a4', 400: '#6e9280',
            500: '#4d7461', 600: '#3a5c4c', 700: '#2c4739', 800: '#1e3028', 900: '#121e19',
            950: '#0a1410' },
}

/** Les teintes de Tailwind réellement employées dans src/ (voir le commentaire du fichier). */
const BUILT_IN = ['rose', 'amber', 'emerald', 'violet', 'red', 'blue', 'teal', 'slate',
                  'sky', 'cyan', 'pink', 'green', 'orange', 'fuchsia', 'purple', 'indigo',
                  'lime', 'yellow', 'stone']

const hexToRgb = (hex) => {
  const h = hex.replace('#', '').trim()
  const full = h.length === 3 ? h.split('').map(c => c + c).join('') : h
  const n = parseInt(full, 16)
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}

/** `oklch(...)` et `color(...)`, que Tailwind 4 emploie, ne se découpent pas en RGB ici. */
const toTriplet = (value) => {
  if (typeof value !== 'string' || !value.startsWith('#')) return null
  return hexToRgb(value).join(' ')
}

const scales = { ...BRAND }
for (const hue of BUILT_IN) {
  const scale = colors[hue]
  if (!scale || typeof scale !== 'object') continue
  const kept = {}
  for (const s of SHADES) {
    const t = toTriplet(scale[s])
    if (t) kept[s] = scale[s]
  }
  if (Object.keys(kept).length) scales[hue] = kept
}

/** L'encre et le fond de page de chaque thème, une seule fois : le gabarit plus bas les
 *  écrit, et les encres secondaires en sont tirées. */
//  Sombre : un gris vert et non un quasi-noir (#0a1410 auparavant), comme le gris #121212 que
//  recommande Material, pour que les surfaces se détachent par leur clarté ; et une encre
//  légèrement en dessous du blanc pur, qui scintille moins sur fond sombre.
//  Clair : une toile vert-de-gris et non un blanc qui éblouit, sur laquelle les panneaux sont
//  des cartes blanches (index.css), le schéma de GitHub, Linear ou Radix.
const INK = { dark: [232, 239, 235], light: [9, 24, 17] }
const PAGE = { dark: [18, 28, 24], light: [238, 242, 239] }
/** Les deux bouts du dégradé de la coque, et les surfaces opaques. */
const SHELL = { dark: ['#131e19', '#1a2520'], light: ['#eef2ef', '#e6ebe7'] }
const SURFACE = { dark: [22, 33, 28], light: [255, 255, 255] }
const SURFACE_DEEP = { dark: [15, 24, 20], light: [248, 250, 249] }
/** Le gain des filets (`border-white/10`) : leurs alphas sont réglés pour le sombre, où
 *  10 % d'encre se voit ; sur une carte blanche il en faut davantage pour tracer un bord. */
const LINE_GAIN = { dark: 1, light: 1.6 }

/** L'encre posée à `alpha` sur le fond de page, en couleur pleine : ce que donnait
 *  `text-white/<alpha>` sur la page, sans la transparence, donc un contraste qui se calcule. */
const inkOver = (mode, alpha) =>
  INK[mode].map((c, i) => Math.round(alpha * c + (1 - alpha) * PAGE[mode][i])).join(' ')

/** Les deux encres secondaires (WP-24), lues par `text-muted` et `text-faint`.
 *  `text-white/20` à `/45` donnaient du texte à 1,3:1 à 3,5:1 : sous le seuil WCAG de 4,5:1,
 *  dans les deux thèmes. Chaque encre est la plus discrète qui tienne 4,5:1 sur tous les fonds
 *  où se pose un libellé : la page, les deux bouts du dégradé de l'application, les surfaces,
 *  et un panneau dans un panneau (8 % d'encre sur le bas du dégradé). Le mode clair demande
 *  plus d'encre que le sombre pour le même contraste. Le calcul est refait par
 *  tests/test_secondary_ink_reads_in_both_themes.py, qui échoue si une valeur passe sous 4,5:1. */
const SECONDARY = {
  dark: { muted: 0.66, faint: 0.62 },
  light: { muted: 0.72, faint: 0.68 },
}

const mirror = (shade) => {
  const m = { 50: 950, 100: 900, 200: 800, 300: 700, 400: 600, 500: 500,
              600: 400, 700: 300, 800: 200, 900: 100, 950: 50 }
  return m[shade]
}

const hexOf = (shade, scale) => scale[shade]
const rgbOf = (hex) => hexToRgb(hex)
const lin = (c) => { const v = c / 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4 }
const luminance = ([r, g, b]) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
const contrast = (a, b) => {
  const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p)
  return (x + 0.05) / (y + 0.05)
}
const over = (fg, bg, alpha) => fg.map((c, i) => Math.round(alpha * c + (1 - alpha) * bg[i]))

/** Les fonds sur lesquels se pose un libellé de couleur : la page, les deux bouts du
 *  dégradé, les surfaces, et une ligne survolée (10 % d'encre sur une surface). Le test
 *  tests/test_secondary_ink_reads_in_both_themes.py refait ce calcul depuis theme.css. */
const textBackgrounds = (mode) => [
  PAGE[mode], ...SHELL[mode].map(rgbOf), SURFACE[mode], SURFACE_DEEP[mode],
  over(INK[mode], SURFACE[mode], 0.10),
]

/** La couleur d'un TEXTE de teinte (`text-amber-400`), qui peut différer du fond et du filet
 *  de la même nuance (`bg-amber-400/20`). Le code écrit ses libellés de couleur dans les
 *  nuances 50 à 500 ; reprises telles quelles (sombre) ou en miroir (clair), un ambre, un
 *  émeraude ou un ciel 600 restaient à 2:1 à 3:1 sur la toile claire : ternes et sous le seuil
 *  WCAG. Donc, pour ces nuances : en sombre, la nuance elle-même, éclaircie d'un cran tant
 *  qu'elle n'atteint pas 4,5:1 sur chaque fond ; en clair, la 500 de la teinte, foncée d'un
 *  cran tant qu'elle n'y arrive pas, la plus vive qui se lise. Au-delà de 500, rien ne change :
 *  ces textes se posent sur des aplats, pas sur la page. */
const TEXT_MIN = 4.5
const textHex = (mode, hue, shade) => {
  const scale = scales[hue]
  const base = mode === 'light' ? mirror(shade) : shade
  if (shade > 500) return scale[base] ?? scale[shade]
  const bgs = textBackgrounds(mode)
  const reads = (hex) => bgs.every(bg => contrast(rgbOf(hex), bg) >= TEXT_MIN)
  const order = mode === 'light'
    ? SHADES.filter(s => s >= 500)
    : SHADES.filter(s => s <= base).reverse()
  const steps = order.filter(s => scale[s])
  for (const s of steps) if (reads(scale[s])) return scale[s]
  return scale[steps[steps.length - 1]] ?? scale[shade]
}

/** `text-white/50` et au-delà : l'encre du thème à 50 % se lisait à 3,4:1 sur une carte
 *  blanche et à 4,2:1 sur la page sombre, sous le seuil WCAG ; axe ne le voyait pas tant que
 *  ces libellés se posaient sur un dégradé, qu'il ne sait pas mesurer. La classe
 *  (tailwind.config.js) ajoute donc aux alphas de 0,5 et plus ce `--text-lift`, le plus petit
 *  qui porte l'encre à 0,5 au-dessus de 4,5:1 sur chaque fond d'un libellé ; l'ordre des
 *  alphas est gardé, et ceux sous 0,45 (un trait décoratif `text-white/10`) ne bougent pas.
 *  Refait par tests/test_secondary_ink_reads_in_both_themes.py. */
const TEXT_ALPHA_FLOOR = 0.5
const CARD_IN_CARD_INK = 0.08
const textLift = (mode) => {
  const ends = SHELL[mode].map(rgbOf)
  const closest = ends.reduce((a, b) => (contrast(INK[mode], a) <= contrast(INK[mode], b) ? a : b))
  const bgs = [...textBackgrounds(mode), over(INK[mode], closest, CARD_IN_CARD_INK)]
  for (let lift = 0; lift <= 0.5; lift = Math.round((lift + 0.01) * 100) / 100) {
    const alpha = TEXT_ALPHA_FLOOR + lift
    if (bgs.every(bg => contrast(over(INK[mode], bg, alpha), bg) >= TEXT_MIN)) return lift
  }
  return 0.5
}

const textBlock = (mode) => {
  const out = []
  for (const [hue, scale] of Object.entries(scales)) {
    const line = []
    for (const s of SHADES) {
      if (!scale[s] && !scale[mirror(s)]) continue
      line.push(`  --t-${hue}-${s}: ${toTriplet(textHex(mode, hue, s))};`)
    }
    if (line.length) out.push(`  /* ${hue}, texte */\n${line.join('\n')}`)
  }
  return out.join('\n')
}

const block = (mode) => {
  const out = []
  for (const [hue, scale] of Object.entries(scales)) {
    const line = []
    for (const s of SHADES) {
      const from = mode === 'light' ? mirror(s) : s
      const hex = scale[from] ?? scale[s]
      if (!hex) continue
      line.push(`  --c-${hue}-${s}: ${toTriplet(hex)};`)
    }
    if (line.length) out.push(`  /* ${hue} */\n${line.join('\n')}`)
  }
  return out.join('\n')
}

/** Thème clair : un panneau TEINTÉ (`bg-gold-500/5`, la carte d'un article inclus en
 *  `bg-brand-500/3`) est, comme un panneau neutre (index.css), une carte blanche, ici à peine
 *  teintée de sa couleur. Posé tel quel, son voile de 3 à 5 % sur la toile vert-de-gris
 *  donnait un gris sale. La teinte est précalculée : le voile de la nuance, un peu renforcé,
 *  sur le blanc de la carte. Les survols (`hover:bg-…`) ne sont pas touchés. theme.css est lu
 *  AVANT les utilitaires de Tailwind : la règle porte donc la spécificité d'une classe et d'un
 *  attribut, qui bat la classe de base, et les survols, de même poids mais écrits après, gardent
 *  la main. */
const TINT_SHADES = [400, 500]
const TINT_ALPHAS = { 3: 0.03, 5: 0.05 }
const TINT_GAIN = 1.4
const tintedCards = () => {
  const out = []
  for (const [hue, scale] of Object.entries(scales)) {
    for (const s of TINT_SHADES) {
      const hex = scale[mirror(s)] ?? scale[s]
      if (!hex) continue
      for (const [name, alpha] of Object.entries(TINT_ALPHAS)) {
        const rgb = over(rgbOf(hex), SURFACE.light, alpha * TINT_GAIN)
        out.push(`:where(:root)[data-theme='light'] .bg-${hue}-${s}\\/${name} { background-color: rgb(${rgb.join(' ')}); }`)
      }
    }
  }
  return out.join('\n')
}

const header = `/* Fichier GÉNÉRÉ par scripts/gen-theme.mjs. Ne pas modifier à la main :
   relancer "node scripts/gen-theme.mjs" depuis frontend/.

   Une variable par teinte et par nuance (--c-…) pour les fonds et les filets, et une pour
   le TEXTE de la même nuance (--t-…), réglée à 4,5:1 au moins sur chaque fond. Le jeu clair
   prend, pour chaque nuance, la nuance opposée de la même teinte. */
`

const text = `${header}
:root {
  /* « white » dans ce code veut dire premier plan, pas la couleur blanche. */
  --ink: ${INK.dark.join(' ')};
  /* Les encres secondaires, à 4,5:1 au moins sur chaque fond (text-muted, text-faint). */
  --ink-muted: ${inkOver('dark', SECONDARY.dark.muted)};
  --ink-faint: ${inkOver('dark', SECONDARY.dark.faint)};
  /* Le fond de page et les surfaces, pour ce que le CSS pose hors de Tailwind. */
  --page: ${PAGE.dark.join(' ')};
  /* La carte d'un panneau : seul le thème clair la peint (index.css), le sombre éclaire
     les panneaux d'un voile d'encre. */
  --card: ${SURFACE.dark.join(' ')};
  --line-gain: ${LINE_GAIN.dark};
  --text-lift: ${textLift('dark')};
  --chart-surface: ${SURFACE_DEEP.dark.join(' ')};
  --chart-ink: 255 255 255;
  --chart-edge: 155 231 196;
  --chart-noise: 148 163 184;
  /* Les ombres portées en entier, parce que leur opacité n'est pas la même dans les deux
     thèmes : une ombre verte marquée sur fond sombre, un filet gris discret sur fond clair. */
  --shadow-panel: 0 10px 40px rgba(10, 54, 33, 0.35);
  --shadow-gold: 0 4px 20px rgba(227, 172, 59, 0.25);
  --shadow-green: 0 4px 20px rgba(10, 54, 33, 0.40);
  /* Le fond de l'application, posé une fois sur la coque. */
  --app-shell: radial-gradient(circle at top, rgba(45, 122, 82, 0.16), transparent 38%),
               linear-gradient(180deg, ${SHELL.dark[0]} 0%, ${SHELL.dark[1]} 100%);
  /* Les surfaces opaques : barre du haut, boîtes de dialogue, fond des graphiques. */
  --surface: ${SURFACE.dark.join(' ')};
  --surface-deep: ${SURFACE_DEEP.dark.join(' ')};
  /* La pastille sélectionnée (onglet actif, langue, thème) : vert foncé et or dans les
     DEUX thèmes. Inversée, elle donnerait de l'or moyen sur vert pâle, illisible. */
  --pill: 10 54 33;
  --on-pill: 227 172 59;
${block('dark')}
${textBlock('dark')}
}

:root[data-theme='light'] {
  color-scheme: light;
  /* Pas un noir pur : l'encre des textes reprend le vert très foncé du logo. */
  --ink: ${INK.light.join(' ')};
  --ink-muted: ${inkOver('light', SECONDARY.light.muted)};
  --ink-faint: ${inkOver('light', SECONDARY.light.faint)};
  --page: ${PAGE.light.join(' ')};
  --card: 255 255 255;
  --line-gain: ${LINE_GAIN.light};
  --text-lift: ${textLift('light')};
  --chart-surface: 255 255 255;
  --chart-ink: 9 24 17;
  --chart-edge: 45 122 82;
  --chart-noise: 100 116 139;
  /* Une ombre courte et nette plus un halo large et léger : la carte se pose sur la toile
     sans la salir de gris. */
  --shadow-panel: 0 1px 2px rgba(9, 24, 17, 0.06), 0 6px 20px rgba(9, 24, 17, 0.06);
  --shadow-gold: 0 4px 16px rgba(138, 90, 14, 0.16);
  --shadow-green: 0 1px 2px rgba(9, 24, 17, 0.08), 0 4px 14px rgba(31, 92, 60, 0.12);
  --app-shell: radial-gradient(circle at top, rgba(45, 122, 82, 0.08), transparent 40%),
               linear-gradient(180deg, ${SHELL.light[0]} 0%, ${SHELL.light[1]} 100%);
  --surface: ${SURFACE.light.join(' ')};
  --surface-deep: ${SURFACE_DEEP.light.join(' ')};
  --pill: 10 54 33;
  --on-pill: 239 201 106;
${block('light')}
${textBlock('light')}
}

/* Les panneaux teintés du thème clair : des cartes blanches à peine teintées (voir
   tintedCards dans scripts/gen-theme.mjs). */
${tintedCards()}
`

const here = dirname(fileURLToPath(import.meta.url))
const target = join(here, '..', 'src', 'theme.css')
writeFileSync(target, text, 'utf8')
console.log(`wrote ${target} (${Object.keys(scales).length} hues, ${SHADES.length} shades)`)
