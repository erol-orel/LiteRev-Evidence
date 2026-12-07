// Pure helpers of the search page: query text, facet kinds, display names. They live
// outside App.tsx so they can be unit-tested without rendering the application.
import type { SubQuery } from "./api";

// Bornes du filtre Années : du plus ancien article réellement en base (en
// ignorant les années aberrantes < 1000) jusqu'à l'année courante (aujourd'hui).
export function yearSliderBounds(yearOpts?: Array<{ value: string | number }> | null): { min: number; max: number } {
  const yrs = (yearOpts ?? []).map(y => Number(y.value)).filter(y => Number.isFinite(y) && y > 1000);
  return { min: yrs.length ? Math.min(...yrs) : 1990, max: new Date().getFullYear() };
}

// Les bornes d'années qui partent avec la recherche, dans les filtres du scénario : celles
// que le curseur a resserrées, et elles seules. Le curseur était affiché sans être envoyé
// nulle part. Le curseur laissé à ses extrémités ne borne rien. (Une borne garde les
// articles sans année depuis #347 : `d.year IS NULL OR d.year >= x`, api/search.py.)
export function yearBoundsFilter(
  range: [number, number],
  yearOpts?: Array<{ value: string | number }> | null,
): { year_min?: number; year_max?: number } {
  const b = yearSliderBounds(yearOpts);
  return {
    ...(range[0] > b.min ? { year_min: range[0] } : {}),
    ...(range[1] < b.max ? { year_max: range[1] } : {}),
  };
}

// Le curseur d'une recherche rejouée : ses bornes enregistrées, ramenées dans celles du
// curseur ; une borne absente le laisse à son extrémité.
export function yearRangeOf(
  filters: Record<string, unknown> | null | undefined,
  yearOpts?: Array<{ value: string | number }> | null,
): [number, number] {
  const b = yearSliderBounds(yearOpts);
  const at = (v: unknown, fallback: number) => {
    const n = typeof v === "number" ? v : typeof v === "string" && v.trim() ? Number(v) : NaN;
    return Number.isFinite(n) ? Math.min(Math.max(Math.round(n), b.min), b.max) : fallback;
  };
  const lo = at(filters?.year_min, b.min);
  const hi = at(filters?.year_max, b.max);
  return lo <= hi ? [lo, hi] : [hi, lo];
}

// Libellé court et lisible pour un scénario créé depuis une requête. Une requête
// booléenne (ou multi-sous-requêtes) dépasse souvent la colonne `name` VARCHAR(255) ;
// le nom n'est qu'un AFFICHAGE - la requête complète reste dans `query`. On tronque
// sur une frontière de mot quand c'est possible, avec « … ».
export function scenarioDisplayName(q: string, limit = 140): string {
  const s = (q ?? "").trim();
  if (s.length <= limit) return s;
  const cut = s.slice(0, limit);
  const lastSpace = cut.lastIndexOf(" ");
  return (lastSpace > limit * 0.6 ? cut.slice(0, lastSpace) : cut).trimEnd() + "…";
}

// Miroir CLIENT de main.py:_combined_query_text - expression COMPLÈTE d'une recherche
// multi-facettes, parenthésée selon le fold gauche→droite réellement appliqué :
// « (A) AND (B) », « ((A) OR (B)) AND (C) ». Sert de nom par défaut au scénario :
// avant, seul le texte de la requête principale était utilisé et le ET/OU entre
// les facettes n'apparaissait nulle part.
export function combinedQueryText(sub: SubQuery[], combinator: "union" | "intersection"): string {
  const facets = sub.map((q) => ({ ...q, text: q.text.trim() })).filter((q) => q.text);
  if (facets.length < 2) return facets[0]?.text ?? "";
  const defaultOp = combinator === "intersection" ? "and" : "or";
  let expr = facets[0].text;
  for (const f of facets.slice(1)) {
    expr = `(${expr}) ${(f.op ?? defaultOp).toUpperCase()} (${f.text})`;
  }
  return expr;
}

// Le texte d'une recherche enregistrée tel que la carte le montre : l'expression complète
// d'une recherche multi-facettes, sinon sa requête. La liste des scénarios l'envoyait tout
// fait (`combined_query`, puis encore dans `description`), en plus de `query` : la même
// stratégie booléenne de plusieurs milliers de caractères voyageait trois fois par ligne
// (audit A0-04). Il est composé ici, depuis `query`, `sub_queries` et `combinator`, que
// chaque ligne porte déjà, comme le serveur le compose (api/search.py:_combined_query_text).
export function scenarioQueryText(s: {
  query?: string | null;
  sub_queries?: SubQuery[] | null;
  combinator?: string | null;
}): string {
  const sub = Array.isArray(s.sub_queries) ? s.sub_queries : null;
  if (sub && sub.filter((q) => (q?.text ?? "").trim()).length >= 2) {
    return combinedQueryText(sub, s.combinator === "intersection" ? "intersection" : "union");
  }
  return (s.query ?? "").trim();
}

// One facet cut to `max` characters for a compact expression: whitespace folded, and, once
// it has to be cut, its opening parentheses (and as many closing ones at its end) dropped,
// so the characters go to its words rather than to "((((((((".
function shortFacet(text: string, max: number): string {
  const t = text.replace(/\s+/g, " ").trim();
  if (t.length <= max) return t;
  const lead = t.match(/^[(\s]*/)?.[0] ?? "";
  let body = t.slice(lead.length);
  for (let i = (lead.match(/\(/g) ?? []).length; i > 0 && body.endsWith(")"); i--) {
    body = body.slice(0, -1).trimEnd();
  }
  return scenarioDisplayName(body, Math.max(8, max - 1));
}

// The full expression of a multi-facet search in about `limit` characters, every facet cut
// alike so that each facet and each AND/OR between them stays in view: the card's "Saved
// search" line and the default name of a scenario. Both used the whole expression and let
// the line clamp or the name cut it, and a pasted first facet of thousands of characters
// filled them: the ISS team's MPOX search, four facets joined by AND, read "Saved search:
// ((((((((("risk perception"..." with no MPOX in sight. A single query is cut as before.
export function compactQueryText(s: {
  query?: string | null;
  sub_queries?: SubQuery[] | null;
  combinator?: string | null;
}, limit = 140): string {
  const facets = (Array.isArray(s.sub_queries) ? s.sub_queries : [])
    .map((q) => ({ ...q, text: (q?.text ?? "").replace(/\s+/g, " ").trim() }))
    .filter((q) => q.text);
  const combinator = s.combinator === "intersection" ? "intersection" : "union";
  if (facets.length < 2) return scenarioDisplayName(scenarioQueryText(s), limit);
  const defaultOp = combinator === "intersection" ? "AND" : "OR";
  // What the fold adds per facet after the first: "(", ") ", the operator, " (", ")".
  const overhead = facets.slice(1).reduce((n, f) => n + 6 + (f.op ?? defaultOp).length, 0);
  let budget = Math.max(16, Math.floor((limit - overhead) / facets.length));
  // A facet shorter than its share hands the rest to the long ones.
  const long = facets.filter((f) => f.text.length > budget);
  if (long.length) {
    const spare = facets.reduce((n, f) => n + Math.max(0, budget - f.text.length), 0);
    budget += Math.floor(spare / long.length);
  }
  return combinedQueryText(facets.map((f) => ({ ...f, text: shortFacet(f.text, budget) })), combinator);
}

// The text whose scoring question the search page asks: the full expression of the facets
// on screen, else the query. The question used to be asked of the first facet alone, and a
// review in four facets joined by AND was ranked on its first one.
export function searchQuestionText(
  main: string,
  extra: SubQuery[],
  combinator: "union" | "intersection",
): string {
  const facets = extra.filter((q) => (q?.text ?? "").trim());
  if (!facets.length || !main.trim()) return main.trim();
  return combinedQueryText([{ kind: "auto", text: main }, ...facets], combinator);
}

// Miroir CLIENT de main.py:_looks_boolean - détecte une SYNTAXE booléenne (opérateurs
// AND/OR/NOT en majuscules, tags [dp]/[tiab]…, guillemets doubles, parenthèses) pour
// afficher le type détecté sans que l'utilisateur ait à le taguer. Le backend refait
// la même détection (source de vérité) ; ceci n'est que l'indicateur d'UI.
export function looksBoolean(text: string): boolean {
  const t = (text ?? "").trim();
  if (!t) return false;
  if (/\[(dp|tiab|ti|ab|mesh|majr|au|tw|la|pt)\]/i.test(t)) return true;
  if (/\b(AND|OR|NOT)\b/.test(t)) return true;
  if ((t.match(/"/g)?.length ?? 0) >= 2) return true;
  if (t.includes("(") && t.includes(")")) return true;
  return false;
}

// Type EFFECTIF d'une facette : override explicite (boolean|natural) sinon détecté.
export function effectiveKind(sq: SubQuery): "boolean" | "natural" {
  if (sq.kind === "boolean" || sq.kind === "natural") return sq.kind;
  return looksBoolean(sq.text) ? "boolean" : "natural";
}
