// The colours of the scenario page, one place for all: the SEIR series, the clusters, the
// concept types, the levels of evidence and the model's alert status.
import type { ConceptType } from "../../lib/api";

// ── SEIR projection (modèle compartimental paramétré par la littérature) ─────
// `r_eff` est renvoyé par le backend et typé depuis toujours, mais ne figurait dans
// aucune liste sélectionnable : la série la plus parlante (R passant sous 1) était
// transportée puis jetée. C'est un RATIO, pas un effectif - d'où son unité propre.
export const _SEIR_SERIES = ["incidence", "prevalence", "cumulative", "deaths", "r_eff"] as const;
// Séries optionnelles n'apparaissant que si le modèle a le compartiment (V / Q).
export const _SEIR_SERIES_OPT = ["vaccinated", "quarantined"] as const;
export type SeirSeriesKey = typeof _SEIR_SERIES[number] | typeof _SEIR_SERIES_OPT[number];
export const _SEIR_COLOR: Record<SeirSeriesKey, string> = {
  incidence: "#38bdf8", prevalence: "#a78bfa", cumulative: "#34d399", deaths: "#f87171",
  vaccinated: "#2dd4bf", quarantined: "#fbbf24", r_eff: "#f0abfc",
};

// Palette de couleurs pour les clusters
const CLUSTER_VIVID = [
  "#34d399","#38bdf8","#a78bfa","#fbbf24","#f472b6","#60a5fa","#2dd4bf","#c084fc","#fb7185",
];

export function getClusterColor(clusterId: number, isNoise: boolean, noise = "#94a3b8"): string {
  if (isNoise) return noise;
  return CLUSTER_VIVID[clusterId % CLUSTER_VIVID.length];
}
export const CONCEPT_TYPE_COLORS: Record<ConceptType, string> = {
  pathogen: "#f472b6", vector: "#fb923c", host: "#fbbf24", population: "#34d399",
  exposure: "#a78bfa", intervention: "#60a5fa", outcome: "#22c55e", method: "#e879f9",
  place: "#38bdf8", setting: "#c084fc", design: "#94a3b8", topic: "#4ade80",
};
/** The theme hue of each type, the same colours as above as Tailwind names them. The node
 *  and its legend dot keep the fixed mid tone (a series colour, legible on both surfaces);
 *  the type's badge is text on a tint of it, so it reads the theme's variables: its 400 tint
 *  was 1.7:1 on the white surface of the light theme (audit A8-07). */
export const CONCEPT_TYPE_HUE: Record<ConceptType, string> = {
  pathogen: "pink", vector: "orange", host: "amber", population: "emerald",
  exposure: "violet", intervention: "blue", outcome: "green", method: "fuchsia",
  place: "sky", setting: "purple", design: "slate", topic: "green",
};
/** A shade of a theme hue as a CSS colour: the light theme gives it the opposite shade. */
export function themedHue(hue: string, shade: number, alpha = 1): string {
  return `rgb(var(--c-${hue}-${shade}) / ${alpha})`;
}

/** La teinte d'un niveau, par sa VALEUR serveur (qui reste en français). */
export const LEVEL_TONE: Record<string, string> = {
  "Élevée": "text-forest-300",
  "Modérée": "text-brand-300",
  "Faible": "text-gold-300",
  "Très faible": "text-gold-400/80",
  "Non applicable": "text-muted",
  "Non évaluée": "text-muted",
};

// ─── Tableau de bord du modèle (vue clinicien) ────────────────────────────────
// Statut clair (pastille + libellé + couleur - jamais la couleur seule, accessibilité).
/** The model's alert status, one table for every card that shows it. The model tab had
 *  its own table, which read an unknown status as green, while the dashboard read it as
 *  unavailable (audit A8-20). `modelStatus` is the only way in: what is not a known
 *  status is "unavailable", never green. */
export const MODEL_STATUS = {
  green:  { dot: "bg-emerald-400", text: "text-emerald-300", bg: "bg-emerald-500/10", border: "border-emerald-500/30", ring: "ring-emerald-400/40" },
  orange: { dot: "bg-amber-400",   text: "text-amber-300",   bg: "bg-amber-500/10",   border: "border-amber-500/30",   ring: "ring-amber-400/40" },
  red:    { dot: "bg-rose-400",    text: "text-rose-300",     bg: "bg-rose-500/10",    border: "border-rose-500/30",    ring: "ring-rose-400/40" },
  unavailable: { dot: "bg-white/30", text: "text-white/60", bg: "bg-white/5", border: "border-white/10", ring: "ring-white/20" },
} as const;
export type ModelStatus = keyof typeof MODEL_STATUS;
export function modelStatus(color: unknown): ModelStatus {
  return typeof color === "string" && Object.prototype.hasOwnProperty.call(MODEL_STATUS, color)
    ? (color as ModelStatus) : "unavailable";
}
