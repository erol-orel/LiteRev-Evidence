import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import { fr, type Translations } from "./locales/fr";
import { en } from "./locales/en";

export type Lang = "fr" | "en";

const RESOURCES: Record<Lang, Translations> = { fr, en };
const STORAGE_KEY = "literev-lang";

/**
 * Single source of truth for the active language, usable OUTSIDE React
 * (e.g. in lib/api.ts). Reads the persisted choice from localStorage, then
 * the browser language: French for a French browser, English for every other
 * (an Italian or German reader read French messages before 5 November 2026).
 */
export function currentLang(): Lang {
  let saved: string | null = null;
  try {
    saved = localStorage.getItem(STORAGE_KEY);
  } catch {
    /* storage blocked (private mode, etc.): the browser language decides */
  }
  if (saved === "fr" || saved === "en") return saved;
  const nav = (globalThis.navigator?.language || "en").toLowerCase();
  return nav.startsWith("fr") ? "fr" : "en";
}

function detectInitial(): Lang {
  return currentLang();
}

// Dotted-path lookup, e.g. lookup(fr, "nav.search").
function lookup(res: Translations, path: string): unknown {
  return path
    .split(".")
    .reduce<unknown>(
      (o, k) =>
        o && typeof o === "object" ? (o as Record<string, unknown>)[k] : undefined,
      res,
    );
}

type I18nContextValue = {
  lang: Lang;
  setLang: (l: Lang) => void;
  /** Translate a dotted key. Falls back to French, then the key itself. */
  t: (path: string) => string;
};

const I18nContext = createContext<I18nContextValue | null>(null);

export function LanguageProvider({ children }: { children: React.ReactNode }) {
  const [lang, setLangState] = useState<Lang>(detectInitial);

  const setLang = useCallback((l: Lang) => {
    setLangState(l);
    try {
      localStorage.setItem(STORAGE_KEY, l);
    } catch {
      /* ignore persistence errors (private mode, etc.) */
    }
  }, []);

  // The page's language is the interface's from the first render: it was set only when the
  // language was switched, so a visitor who chose English kept `lang="fr"` on every visit
  // after (screen readers read the English text with French rules, the browser offered to
  // translate it from French).
  useEffect(() => {
    try {
      document.documentElement.lang = lang;
    } catch {
      /* ignore */
    }
  }, [lang]);

  const t = useCallback(
    (path: string) => {
      const val = lookup(RESOURCES[lang], path) ?? lookup(fr, path);
      return typeof val === "string" ? val : path;
    },
    [lang],
  );

  const value = useMemo<I18nContextValue>(
    () => ({ lang, setLang, t }),
    [lang, setLang, t],
  );

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

/**
 * The language its children were last shown in, held while `hold` is true (WP-26). A tab the
 * scenario page keeps mounted but hidden does not read everything again for a change of
 * language nobody sees: some of those reads pay a model to write summaries in the new
 * language. Shown again, it takes the page's language, and reads then, as it did when it
 * was mounted again on each visit.
 */
export function HoldLanguage({ hold, children }: { hold: boolean; children: React.ReactNode }) {
  const live = useContext(I18nContext);
  const [held, setHeld] = useState(live);
  if (!hold && held !== live) setHeld(live);
  return <I18nContext.Provider value={hold ? held : live}>{children}</I18nContext.Provider>;
}

/**
 * Its children in one language whatever the page's. The key screen is read before anyone could
 * choose a language, by visitors from anywhere: it is written in English.
 */
export function FixedLanguage({ lang, children }: { lang: Lang; children: React.ReactNode }) {
  const live = useContext(I18nContext);
  const t = useCallback(
    (path: string) => {
      const val = lookup(RESOURCES[lang], path) ?? lookup(fr, path);
      return typeof val === "string" ? val : path;
    },
    [lang],
  );
  const setLang = live?.setLang;
  const value = useMemo<I18nContextValue>(
    () => ({ lang, setLang: setLang ?? (() => {}), t }),
    [lang, setLang, t],
  );
  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

/**
 * Standalone translator usable OUTSIDE React (e.g. in lib/api.ts or class
 * components). Reads the persisted language directly from localStorage and
 * falls back to French, then the key itself - mirroring the hook's `t`.
 */
export function tStandalone(path: string): string {
  const lang = currentLang();
  const val = lookup(RESOURCES[lang], path) ?? lookup(fr, path);
  return typeof val === "string" ? val : path;
}

export function useI18n(): I18nContextValue {
  const ctx = useContext(I18nContext);
  if (!ctx) {
    throw new Error("useI18n must be used within a LanguageProvider");
  }
  return ctx;
}

/** Convenience hook when only the translate function is needed. */
export function useT(): (path: string) => string {
  return useI18n().t;
}
