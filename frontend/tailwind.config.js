/** @type {import('tailwindcss').Config} */

// ── Les couleurs passent par des variables CSS, pour que le thème puisse les changer ──
// L'interface a été écrite en mode sombre : ~3 000 classes de couleur (`text-white/80`,
// `border-white/10`, `text-brand-300`, `bg-rose-500/10`...). Les réécrire une à une avec
// une variante `dark:` serait des milliers de modifications à la main et autant d'oublis.
// Donc chaque nuance pointe vers une variable, et c'est `src/theme.css` (généré par
// `scripts/gen-theme.mjs`) qui donne les deux jeux de valeurs. En clair, la nuance n prend
// la nuance opposée de la même teinte, ce qui convient au style du code : nuances claires
// pour le texte et les filets, fonds en transparence.
const SHADES = [50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950]

/** Les nuances d'une teinte, chacune lue dans sa variable, avec l'alpha de Tailwind. */
const themed = (hue) =>
  Object.fromEntries(SHADES.map(s => [s, `rgb(var(--c-${hue}-${s}) / <alpha-value>)`]))
/** Les mêmes nuances écrites en TEXTE (`text-amber-400`) : leur propre variable, que le thème
 *  fonce ou éclaircit jusqu'à 4,5:1 sur chaque fond (scripts/gen-theme.mjs), sans toucher au
 *  fond ni au filet de la même nuance (`bg-amber-400/20`). */
// Un texte de couleur est un libellé, dont la nuance a été choisie pour se lire à 4,5:1
// (gen-theme.mjs, textHex) : un alpha de 0,5 et plus (`text-gold-400/80`) l'aurait ramené
// sous ce seuil, sur la carte blanche du thème clair surtout. Il est donc rendu plein ; de
// 0,45 à 0,5 il y monte en rampe, et sous 0,45 (un trait ou une icône décorative) il reste.
const LABEL_ALPHA = 'max(<alpha-value>, clamp(0, (<alpha-value> - 0.45) * 20, 1))'
const themedText = (hue) =>
  Object.fromEntries(SHADES.map(s => [s, `rgb(var(--t-${hue}-${s}) / ${LABEL_ALPHA})`]))

// Toute teinte employée dans src/ doit figurer ici ET dans scripts/gen-theme.mjs, sinon
// elle garderait la valeur fixe de Tailwind et ne suivrait pas le thème.
const HUES = ['brand', 'gold', 'forest', 'rose', 'amber', 'emerald', 'violet', 'red',
              'blue', 'teal', 'slate', 'sky', 'cyan', 'pink', 'green', 'orange',
              'fuchsia', 'purple', 'indigo', 'lime', 'yellow', 'stone']

export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        ...Object.fromEntries(HUES.map(h => [h, themed(h)])),
        // Dans ce code, « white » veut dire premier plan et non la couleur blanche :
        // `text-white/70` est du texte, `bg-white/[0.03]` un panneau, `border-white/10`
        // un filet. C'est donc l'encre du thème, blanche en sombre, presque noire en clair.
        white: 'rgb(var(--ink) / <alpha-value>)',
        // Les deux encres secondaires, pour les libellés, les dates, les notes : `text-muted`
        // (ce qui s'écrivait `text-white/40` et `/45`) et `text-faint` (de `/20` à `/35`).
        // Des couleurs pleines tirées de l'encre, à 4,5:1 au moins dans les deux thèmes
        // (scripts/gen-theme.mjs) ; `text-white/40` restait sous ce seuil partout.
        muted: 'rgb(var(--ink-muted) / <alpha-value>)',
        faint: 'rgb(var(--ink-faint) / <alpha-value>)',
        // Le blanc qui doit RESTER blanc : le texte posé sur un bouton plein de couleur,
        // dont le fond ne change pas avec le thème.
        onsolid: '#ffffff',
        // Le fond de page, pour les rares endroits qui le peignent eux-mêmes.
        page: 'rgb(var(--page) / <alpha-value>)',
        // La pastille sélectionnée et son texte, identiques dans les deux thèmes.
        pill: 'rgb(var(--pill) / <alpha-value>)',
        onpill: 'rgb(var(--on-pill) / <alpha-value>)',
      },
      // Les alphas fins que le code écrit (`bg-white/3`, `border-white/8`...) et que l'échelle
      // de Tailwind, de 5 en 5, ne connaît pas : sans eux la classe n'était pas générée, un
      // panneau `bg-white/3` restait sans fond et un filet `border-white/8` prenait le gris
      // par défaut de Tailwind (#e5e7eb), clair sur le thème sombre.
      opacity: { 1: '0.01', 2: '0.02', 3: '0.03', 4: '0.04', 6: '0.06', 8: '0.08', 12: '0.12' },
      // Un texte `text-white/50` et au-delà : l'alpha écrit, plus `--text-lift` (gen-theme.mjs),
      // le plus petit ajout qui le porte à 4,5:1 sur chaque fond ; de 0,45 à 0,5 l'ajout monte
      // en rampe, et sous 0,45 (un trait `text-white/10`) rien ne change.
      textColor: {
        ...Object.fromEntries(HUES.map(h => [h, themedText(h)])),
        white: 'rgb(var(--ink) / calc(<alpha-value> + clamp(0, (<alpha-value> - 0.45) * 20, 1) * var(--text-lift, 0)))',
      },
      // Un filet `border-white/10` : l'encre du thème, à l'alpha écrit multiplié par le gain du
      // thème (1 en sombre, 1,6 en clair, où une carte blanche demande un bord plus marqué).
      // Les séparateurs `divide-white/*` lisent la même couleur.
      borderColor: {
        white: 'rgb(var(--ink) / calc(<alpha-value> * var(--line-gain, 1)))',
      },
      boxShadow: {
        // Définies en entier dans le thème : l'opacité d'une ombre n'est pas la même sur
        // fond sombre et sur fond clair.
        panel: 'var(--shadow-panel)',
        gold: 'var(--shadow-gold)',
        green: 'var(--shadow-green)',
      },
    }
  },
  plugins: []
}
