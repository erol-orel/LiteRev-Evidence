// The evidence gap map of a scenario (api/concept_gaps.py), read for the screen: what each
// cell of the grid is (papers, a gap, an empty cell the texts name together, or an empty cell
// that the rule does not call a gap), and the hue of each study design.
import type { GapMapData } from "./api";

/** Concepts drawn per axis at first, the step of "show more", and the server's ceiling. */
export const GAP_AXIS_STEP = 12;
export const GAP_AXIS_MAX = 60;

export type GapCellKind = "papers" | "gap" | "artefact" | "empty";

export interface GapCellView {
  kind: GapCellKind;
  n: number;
  designs: { key: string; n: number }[];
  /** For a gap: the papers independence would put in the cell. */
  expected: number | null;
  /** For an artefact: the relevant papers whose title or abstract names both concepts. */
  mentioned: number;
}

const EMPTY: GapCellView = { kind: "empty", n: 0, designs: [], expected: null, mentioned: 0 };

/** Every cell of the grid drawn, by `"r:c"`: the server sends the cells with papers, the gaps
 *  and the artefacts; any other cell is empty. Pure. */
export function gapCells(data: GapMapData): (r: number, c: number) => GapCellView {
  const map = new Map<string, GapCellView>();
  for (const cell of data.cells) {
    map.set(`${cell.r}:${cell.c}`, { kind: "papers", n: cell.n, designs: cell.designs ?? [], expected: null, mentioned: 0 });
  }
  for (const g of data.gaps) map.set(`${g.r}:${g.c}`, { ...EMPTY, kind: "gap", expected: g.expected });
  for (const a of data.index_artefacts ?? []) map.set(`${a.r}:${a.c}`, { ...EMPTY, kind: "artefact", mentioned: a.mentioned });
  return (r, c) => map.get(`${r}:${c}`) ?? EMPTY;
}

/** The theme hue of a study design (`design` concept key): one per family, slate for the
 *  papers whose design is not known (""). */
export function designHue(key: string): string {
  const k = key.toLowerCase();
  if (!k) return "slate";
  if (k.includes("systematic")) return "violet";
  if (k.includes("randomi")) return "blue";
  if (k.includes("cohort")) return "emerald";
  if (k.includes("case-control")) return "teal";
  if (k.includes("cross-sectional")) return "sky";
  if (k.includes("case report")) return "pink";
  if (k.includes("modelling")) return "fuchsia";
  if (k.includes("surveillance")) return "orange";
  if (k.includes("laboratory")) return "indigo";
  if (k.includes("qualitative")) return "purple";
  if (k.includes("review")) return "lime";
  return "stone";
}

/** The years a concept's trend draws at most: the latest ones of the relevant papers. */
export const TREND_YEARS = 15;

/** The years a trend spans: the last TREND_YEARS of the relevant papers' years, every year
 *  between them included (a year without a paper is a bar of zero). Pure. */
export function trendYears(byYear: Record<string, number> | undefined): number[] {
  const years = Object.keys(byYear ?? {}).map(Number).filter(Number.isFinite);
  if (!years.length) return [];
  const last = Math.max(...years);
  const first = Math.max(Math.min(...years), last - TREND_YEARS + 1);
  return Array.from({ length: last - first + 1 }, (_, i) => first + i);
}

/** The next number of concepts to draw on an axis: one step more, never beyond the axis nor
 *  the server's ceiling. Pure. */
export function moreOnAxis(shown: number, total: number): number {
  return Math.min(total, GAP_AXIS_MAX, shown + GAP_AXIS_STEP);
}
