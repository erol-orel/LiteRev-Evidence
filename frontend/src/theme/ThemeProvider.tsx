import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";

/** Le choix de l'utilisateur. « system » suit le réglage du système d'exploitation. */
export type ThemeChoice = "system" | "dark" | "light";
/** Le thème réellement appliqué, une fois « system » résolu. */
export type ResolvedTheme = "dark" | "light";

const STORAGE_KEY = "literev-theme";
const QUERY = "(prefers-color-scheme: light)";

/**
 * Le choix persisté, lisible HORS de React (comme `currentLang`), pour que le thème
 * puisse être posé sur `<html>` avant le premier rendu.
 */
export function currentThemeChoice(): ThemeChoice {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    if (saved === "dark" || saved === "light" || saved === "system") return saved;
  } catch {
    /* mode privé, stockage refusé : on retombe sur le système */
  }
  return "system";
}

/** Ce que le système demande. Sombre par défaut : c'est l'interface d'origine. */
export function systemTheme(): ResolvedTheme {
  try {
    return window.matchMedia?.(QUERY).matches ? "light" : "dark";
  } catch {
    return "dark";
  }
}

export function resolveTheme(choice: ThemeChoice): ResolvedTheme {
  return choice === "system" ? systemTheme() : choice;
}

/**
 * Pose le thème sur l'élément racine. `data-theme` est l'interrupteur que lit
 * `theme.css` : sans attribut, ce sont les couleurs sombres, celles d'avant le mode clair.
 * L'attribut est écrit dans les deux cas, pour qu'une capture d'écran ou un test puisse
 * lire ce qui est appliqué au lieu de le déduire d'une absence.
 */
export function applyTheme(resolved: ResolvedTheme): void {
  try {
    const root = document.documentElement;
    root.setAttribute("data-theme", resolved);
    // La couleur de la barre du navigateur sur mobile suit le fond de page.
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", resolved === "light" ? "#f7faf8" : "#0A3621");
  } catch {
    /* pas de DOM (tests hors navigateur) : rien à poser */
  }
}

type ThemeContextValue = {
  /** Ce que l'utilisateur a choisi, « system » compris. */
  choice: ThemeChoice;
  /** Le thème appliqué, « system » déjà résolu : à lire pour dessiner un graphique. */
  theme: ResolvedTheme;
  setChoice: (c: ThemeChoice) => void;
  /** Passe de l'un à l'autre, en partant de ce qui est affiché. */
  toggle: () => void;
};

const ThemeContext = createContext<ThemeContextValue | null>(null);

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  const [choice, setChoiceState] = useState<ThemeChoice>(currentThemeChoice);
  const [resolved, setResolved] = useState<ResolvedTheme>(() => resolveTheme(currentThemeChoice()));

  // Un seul endroit applique le thème, pour que l'attribut ne puisse pas mentir.
  useEffect(() => {
    applyTheme(resolved);
  }, [resolved]);

  // Tant que le choix est « system », un changement de réglage du système est suivi en
  // direct : l'utilisateur n'a pas à recharger la page à la tombée de la nuit.
  useEffect(() => {
    if (choice !== "system") return;
    let mql: MediaQueryList;
    try {
      mql = window.matchMedia(QUERY);
    } catch {
      return;
    }
    const onChange = () => setResolved(systemTheme());
    onChange();
    mql.addEventListener?.("change", onChange);
    return () => mql.removeEventListener?.("change", onChange);
  }, [choice]);

  const setChoice = useCallback((c: ThemeChoice) => {
    setChoiceState(c);
    setResolved(resolveTheme(c));
    try {
      localStorage.setItem(STORAGE_KEY, c);
    } catch {
      /* le thème s'applique quand même, il ne survivra pas au rechargement */
    }
  }, []);

  // Le bouton part de ce qui est AFFICHÉ, pas du choix : depuis « system » résolu en
  // sombre, un clic donne clair, ce que l'utilisateur attend.
  const toggle = useCallback(() => {
    setChoice(resolved === "dark" ? "light" : "dark");
  }, [resolved, setChoice]);

  const value = useMemo<ThemeContextValue>(
    () => ({ choice, theme: resolved, setChoice, toggle }),
    [choice, resolved, setChoice, toggle],
  );

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

/**
 * Le thème appliqué. Hors d'un ThemeProvider, répond « dark » au lieu de lever : un
 * graphique isolé dans un test doit pouvoir se dessiner.
 */
export function useTheme(): ThemeContextValue {
  const ctx = useContext(ThemeContext);
  if (ctx) return ctx;
  return {
    choice: "system",
    theme: "dark",
    setChoice: () => {},
    toggle: () => {},
  };
}

/** Pratique quand seul le thème appliqué compte (couleurs d'un graphique). */
export function useResolvedTheme(): ResolvedTheme {
  return useTheme().theme;
}

/**
 * Les couleurs que le SVG ne peut pas lire dans une variable CSS : un attribut de
 * présentation (`stroke="..."`) n'accepte pas `var()`, donc les graphiques choisissent
 * leur valeur en JavaScript, à partir du thème appliqué.
 *
 * `ink` est le premier plan d'un graphique : le liseré d'une sélection, le texte, les
 * graduations et la série observée, à doser par `fillOpacity` ou `strokeOpacity` comme
 * l'était le blanc écrit en dur dans les attributs, resté blanc sur le fond blanc du thème clair.
 * `surface` est le fond d'une infobulle dessinée dans le SVG, `edge` un lien entre deux
 * noeuds, `noise` le groupe des restes.
 *
 * `forecast` et `holdout` sont les deux traits pointillés de la prévision : le bleu ciel et
 * l'ambre 400, à peine 2:1 sur fond blanc, passent à la nuance 600 en clair, celle que
 * `bg-sky-400` et `bg-amber-400` y prennent aussi, donc la légende reste la même couleur que
 * le trait. `highlight` est l'anneau ambre de « nouveau cette année ». `critical` est le trait
 * du seuil critique d'une prévision (rose 600 en clair, 400 en sombre), `holdout` celui du seuil
 * de tension.
 *
 * Les couleurs des séries catégorielles (clusters, types de concepts) ne changent pas : des
 * nuances moyennes pleines, lisibles sur les deux fonds, et les changer casserait la
 * correspondance avec les légendes déjà publiées.
 *
 * `seir` est la série unique de la projection SEIR (une à la fois, sans légende à garder) :
 * ses nuances 400 tombaient entre 1.7 et 2.1:1 sur le blanc du thème clair, où elles passent
 * à la nuance 600 (au moins 3:1, celle d'un trait). `observed` est le point des données
 * réelles posées dessus. Un TEXTE du graphique (la date du pic) prend `ink`, jamais la
 * couleur de la série.
 */
export function chartColors(theme: ResolvedTheme) {
  return theme === "light"
    ? { ink: "#0b1a12", surface: "#ffffff", edge: "#2d7a52", noise: "#64748b",
        forecast: "#0284c7", holdout: "#d97706", highlight: "#d97706", critical: "#e11d48",
        seir: { incidence: "#0284c7", prevalence: "#7c3aed", cumulative: "#059669", deaths: "#dc2626",
                vaccinated: "#0d9488", quarantined: "#d97706", r_eff: "#c026d3" },
        observed: "#db2777" }
    : { ink: "#ffffff", surface: "#070f0a", edge: "#9be7c4", noise: "#94a3b8",
        forecast: "#38bdf8", holdout: "#fbbf24", highlight: "#fbbf24", critical: "#fb7185",
        seir: { incidence: "#38bdf8", prevalence: "#a78bfa", cumulative: "#34d399", deaths: "#f87171",
                vaccinated: "#2dd4bf", quarantined: "#fbbf24", r_eff: "#f0abfc" },
        observed: "#f472b6" };
}

/** The type of what `chartColors` returns, for a helper that takes it. */
export type ChartColors = ReturnType<typeof chartColors>;
