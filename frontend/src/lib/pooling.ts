import type { DiseaseSpelling, PooledComparison, PooledGroup } from "./api";

/** The disease of the rows that state none (api/diseases.py). */
export const DISEASE_NOT_STATED = "(not stated)";

/** A percentage with one decimal, trailing zero dropped: 0.2236 -> "22.4%". */
export function pct(p: number | null | undefined): string {
  if (p == null || !Number.isFinite(p)) return "-";
  return `${(p * 100).toFixed(1).replace(/\.0$/, "")}%`;
}

/** An odds ratio with two decimals, or three significant digits when it is large. */
export function fmtOr(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return "-";
  return v >= 100 ? String(Math.round(v)) : String(Number(v.toPrecision(3)));
}

/** "10% to 35%", or the interface's own words: `template` is `pooled.interval` of the locale
 *  files ("{lo} à {hi}" in French), which the English-only "to" of the panel ignored. */
export function intervalText(lo: number | null | undefined, hi: number | null | undefined,
  f: (n: number | null | undefined) => string, template = "{lo} to {hi}"): string {
  return lo == null || hi == null ? "-" : template.replace("{lo}", f(lo)).replace("{hi}", f(hi));
}

/** The horizontal scale of a forest plot: value -> x in [0, width]. A log scale for odds ratios. */
export function forestScale(lo: number, hi: number, width: number, log: boolean): (v: number) => number {
  const a = log ? Math.log(lo) : lo;
  const b = log ? Math.log(hi) : hi;
  const span = b - a || 1;
  return (v: number) => {
    const t = ((log ? Math.log(Math.max(v, 1e-9)) : v) - a) / span;
    return Math.max(0, Math.min(width, t * width));
  };
}

/** The domain of a proportion plot: 0 up to a rounded-up maximum of everything drawn, never above 1. */
export function proportionDomain(g: PooledGroup): [number, number] {
  const top = Math.max(...g.studies.map((s) => s.ci_high ?? s.p ?? 0), g.pooled?.pi_high ?? 0, g.pooled?.ci_high ?? 0, 0.05);
  return [0, Math.min(1, Math.ceil(top * 10) / 10)];
}

/** The domain of an odds-ratio plot (log scale), with room on both sides and the null value 1 inside. */
export function orDomain(c: PooledComparison): [number, number] {
  const los = [...c.studies.map((s) => s.ci_low ?? 1), c.pooled.pi_low ?? c.pooled.ci_low, 1];
  const his = [...c.studies.map((s) => s.ci_high ?? 1), c.pooled.pi_high ?? c.pooled.ci_high, 1];
  return [Math.max(Math.min(...los) / 1.15, 1e-3), Math.min(Math.max(...his) * 1.15, 1e3)];
}

/** What a reader should be told next to I2, in the order of how worried to be. */
export function bandTone(band: string): string {
  return band === "low" ? "text-brand-300" : band === "moderate" ? "text-sky-300"
    : band === "substantial" ? "text-gold-400" : "text-rose-300";
}

/** A disease name folded as the API folds it, to compare two spellings: lower case, no accents,
 *  punctuation as spaces. */
export function foldDisease(s: string | null | undefined): string {
  return (s ?? "").normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
}

/** The spellings worth showing beside a pool's disease: all of them, unless the pool holds a
 *  single one that already reads as the disease ("COVID-19" under "covid 19"). */
export function mergedSpellings(disease: string | null, spellings: DiseaseSpelling[] | undefined): DiseaseSpelling[] {
  const sp = spellings ?? [];
  return sp.length === 1 && foldDisease(sp[0].spelling) === foldDisease(disease) ? [] : sp;
}

/** "HPAI H5N1 (5) · H5N1 (3)": each spelling with the number of studies that wrote it. A table
 *  cell joins them with "; ", as the server's exports do. */
export function spellingsText(spellings: DiseaseSpelling[], sep = " · "): string {
  return spellings.map((s) => `${s.spelling} (${s.n})`).join(sep);
}

/** The pooled table as CSV. `k_composition` says how many of the k studies give the composition
 *  of their sample: a file read away from the panel must not pass a share of men for a rate.
 *  `disease_as_written`, last, gives the spellings each pool merged under its disease, as the
 *  server's pooled CSV does. */
export function csvOfPooled(groups: PooledGroup[]): string {
  const q = (s: string | null) => `"${(s ?? "").replace(/"/g, '""')}"`;
  const head = ["sheet", "group", "label", "disease", "k", "n_total", "events_total", "pooled_p", "ci_low", "ci_high",
    "pi_low", "pi_high", "I2", "tau2", "heterogeneity", "k_composition", "disease_as_written"];
  const rows = groups.map((g) => [
    g.sheet, g.group, g.label, g.disease ?? "", g.k, g.n_total, g.events_total,
    g.pooled?.p ?? "", g.pooled?.ci_low ?? "", g.pooled?.ci_high ?? "", g.pooled?.pi_low ?? "", g.pooled?.pi_high ?? "",
    g.heterogeneity?.I2 ?? "", g.heterogeneity?.tau2 ?? "", g.heterogeneity?.band ?? "", g.k_composition ?? "",
    spellingsText(g.disease_spellings ?? [], "; "),
  ].map((v) => (typeof v === "string" && v !== "" ? q(v) : v)).join(","));
  return [head.join(","), ...rows].join("\n");
}

/** The first words of a title, to name a study whose record carries no author: it read "? 2013"
 *  in the forest plot, which says nothing a reader can find. As `api/pooling.py`'s `title_label`. */
export function titleLabel(title: string | null | undefined, words = 4): string {
  const w = (title ?? "").split(/\s+/).filter(Boolean);
  if (!w.length) return "";
  return w.slice(0, words).join(" ") + (w.length > words ? "…" : "");
}
