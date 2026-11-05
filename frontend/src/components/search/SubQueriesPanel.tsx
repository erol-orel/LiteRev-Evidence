// The sub-queries of an advanced search, joined to the main query by union or intersection.
// Cut from App.tsx (WP-37), the JSX verbatim; the state stays in App and comes in as props.
import { type Dispatch, type SetStateAction } from "react";
import { useI18n } from "../../i18n/LanguageProvider";
import type { FacetPreviewResponse, SubQuery } from "../../lib/api";
import { effectiveKind } from "../../lib/searchText";

export interface SubQueriesPanelProps {
  extraQueries: SubQuery[];
  setExtraQueries: Dispatch<SetStateAction<SubQuery[]>>;
  combinator: "union" | "intersection";
  setCombinator: Dispatch<SetStateAction<"union" | "intersection">>;
  facetPreview: FacetPreviewResponse | null;
  handleSearch: () => Promise<void>;
}

export function SubQueriesPanel(props: SubQueriesPanelProps) {
  const { t } = useI18n();
  const {
    extraQueries, setExtraQueries, combinator, setCombinator, facetPreview, handleSearch,
  } = props;
  return (
                <div className="mt-3">
                  {extraQueries.length === 0 ? (
                    <button
                      type="button"
                      onClick={() => setExtraQueries([{ kind: "auto", text: "" }])}
                      className="text-xs text-brand-300 hover:text-brand-200 transition"
                    >
                      + {t("search.addSubQuery")}
                    </button>
                  ) : (
                    <div className="rounded-2xl border border-white/10 bg-forest-950/40 p-3 space-y-2.5">
                      <p className="text-xs text-forest-300">{t("search.combineHint")}</p>
                      <div className="flex items-center gap-1.5 text-[11px]">
                        <span className="text-forest-500">{t("search.combinator")}</span>
                        {(["union", "intersection"] as const).map((c) => (
                          <button
                            key={c}
                            type="button"
                            onClick={() => setCombinator(c)}
                            aria-pressed={combinator === c}
                            className={`rounded-full border px-2 py-0.5 transition ${
                              combinator === c
                                ? "border-brand-400/60 bg-brand-500/20 text-brand-300"
                                : "border-white/10 bg-white/5 text-forest-400 hover:text-white"
                            }`}
                          >
                            {c === "union" ? t("search.combinatorUnion") : t("search.combinatorIntersection")}
                          </button>
                        ))}
                      </div>
                      {extraQueries.map((sq, i) => {
                        const eff = effectiveKind(sq);
                        const isAuto = sq.kind !== "boolean" && sq.kind !== "natural";
                        // Apparier par TEXTE, pas par index : les facettes vides sont filtrées
                        // côté requête, donc extraQueries[i] ≠ facets[i+1] s'il y a un trou.
                        const fp = facetPreview?.facets?.find((f) => f.text === sq.text.trim());
                        return (
                          <div key={i} className="space-y-1">
                            <div className="flex items-center gap-2">
                              {/* Opérateur de CETTE facette vs le résultat courant (fold gauche→droite) :
                                  OU (union) / ET (intersection). Défaut = combinateur global ; clic = bascule. */}
                              <button
                                type="button"
                                onClick={() =>
                                  setExtraQueries((prev) =>
                                    prev.map((r, j) =>
                                      j === i
                                        ? { ...r, op: ((r.op ?? (combinator === "intersection" ? "and" : "or")) === "and" ? "or" : "and") }
                                        : r,
                                    ),
                                  )
                                }
                                title={t("search.combinator")}
                                className={`shrink-0 rounded-lg border px-2 py-1.5 text-[10px] font-semibold uppercase tracking-wide transition ${
                                  (sq.op ?? (combinator === "intersection" ? "and" : "or")) === "and"
                                    ? "border-gold-400/40 bg-gold-500/15 text-gold-300"
                                    : "border-brand-400/40 bg-brand-500/15 text-brand-300"
                                }`}
                              >
                                {(sq.op ?? (combinator === "intersection" ? "and" : "or")) === "and" ? t("search.interShort") : t("search.unionShort")}
                              </button>
                              {/* Type détecté automatiquement ; clic = auto → Booléen → Naturel → auto */}
                              <button
                                type="button"
                                onClick={() =>
                                  setExtraQueries((prev) =>
                                    prev.map((r, j) =>
                                      j === i
                                        ? { ...r, kind: r.kind === "auto" ? "boolean" : r.kind === "boolean" ? "natural" : "auto" }
                                        : r,
                                    ),
                                  )
                                }
                                title={t("search.subQueryKindHint")}
                                className={`shrink-0 rounded-lg border px-2 py-1.5 text-[10px] transition ${
                                  eff === "boolean"
                                    ? "border-brand-400/40 bg-brand-500/15 text-brand-300"
                                    : "border-white/10 bg-white/5 text-forest-300 hover:text-white"
                                }`}
                              >
                                {eff === "boolean" ? t("search.subQueryKindBoolean") : t("search.subQueryKindNatural")}
                                <span className="ml-1 opacity-50">{isAuto ? t("search.subQueryAuto") : "✎"}</span>
                              </button>
                              <input
                                value={sq.text}
                                onChange={(e) =>
                                  setExtraQueries((prev) =>
                                    prev.map((r, j) => (j === i ? { ...r, text: e.target.value } : r)),
                                  )
                                }
                                onKeyDown={(e) => e.key === "Enter" && handleSearch()}
                                placeholder={t("search.subQueryPlaceholder")}
                                aria-label={t("search.subQueryPlaceholder")}
                                className="min-w-0 flex-1 rounded-xl border border-white/10 bg-forest-950/80 px-3 py-2 text-sm text-white outline-none placeholder:text-forest-500 focus:border-brand-400"
                              />
                              <button
                                type="button"
                                onClick={() =>
                                  setExtraQueries((prev) => prev.filter((_, j) => j !== i))
                                }
                                title={t("search.subQueryRemove")}
                                aria-label={t("search.subQueryRemove")}
                                className="shrink-0 px-1 text-sm text-forest-500 hover:text-rose-300 transition"
                              >
                                ✕
                              </button>
                            </div>
                            {/* Traduction booléenne (si naturel) + compte lexical local */}
                            {(eff === "natural" && fp?.boolean) || fp ? (
                              <div className="pl-1 text-[10px] text-forest-400">
                                {eff === "natural" && fp?.boolean && (
                                  <span className="break-words">
                                    <span className="opacity-60">{t("search.translatedTo")} </span>
                                    <code className="font-mono text-brand-300/80">{fp.boolean}</code>
                                    {fp ? "  ·  " : ""}
                                  </span>
                                )}
                                {fp && <span className="opacity-70">{fp.count} {t("search.matchesInLibrary")}</span>}
                              </div>
                            ) : null}
                          </div>
                        );
                      })}
                      <button
                        type="button"
                        onClick={() =>
                          setExtraQueries((prev) => [...prev, { kind: "auto", text: "" }])
                        }
                        className="text-xs text-brand-300 hover:text-brand-200 transition"
                      >
                        + {t("search.addSubQuery")}
                      </button>
                    </div>
                  )}
                </div>
  );
}
