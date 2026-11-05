// What a running search is doing, step by step, as the server reports its phase. Cut from
// App.tsx (WP-37), the JSX verbatim; the state stays in App and comes in as props.
import { useI18n } from "../../i18n/LanguageProvider";
import type { SearchStrategy } from "../../lib/api";
import { scoringSteps } from "../../lib/crossEncoder";

export interface SearchProgressProps {
  includeLive: boolean;
  excludePreprints: boolean;
  crossEncoderOn: boolean;
  pendingProposal: SearchStrategy | null;
  searchPhase: "translating" | "searching";
  searchElapsed: number;
  searchBackendPhase: "local" | "federation" | "scoring" | "done" | null;
  searchSourceProgress: Record<string, number> | null;
  searchCachedSources: string[] | null;
  searchFinalizing: boolean;
}

export function SearchProgress(props: SearchProgressProps) {
  const { t } = useI18n();
  const {
    includeLive, excludePreprints, crossEncoderOn, pendingProposal, searchPhase, searchElapsed,
    searchBackendPhase, searchSourceProgress, searchCachedSources, searchFinalizing,
  } = props;
                // Étapes de la recherche pilotées par la PHASE RÉELLE du backend
                // (/populate/status), pas par un minuteur : le libellé affiché
                // correspond donc à ce que fait réellement le serveur.
                const liveSources = ["PubMed", "OpenAlex", "Crossref", "EuropePMC",
                  ...(excludePreprints ? [] : ["Preprints (Europe PMC)"]),
                  "Semantic Scholar", "DOAJ", "ClinicalTrials.gov", "CORE",
                  ...(excludePreprints ? [] : ["arXiv"]), "OpenAIRE"];
                const translating = searchPhase === 'translating';
                const rankOf: Record<string, number> = { local: 1, federation: 2, scoring: 3, done: 4 };
                const rank = searchBackendPhase ? rankOf[searchBackendPhase] : 0;
                // Compteurs live par source (depuis /populate/status) pour rendre
                // l'attente concrète : on voit les références arriver source par source.
                const srcEntries = Object.entries(searchSourceProgress ?? {})
                  .filter(([, n]) => (n as number) > 0)
                  .sort((a, b) => (b[1] as number) - (a[1] as number));
                const fetchedSoFar = srcEntries.reduce((a, [, n]) => a + (n as number), 0);
                const steps: { label: string; done: boolean; active: boolean; hint?: string }[] = [
                  { label: t("search.stepTranslate"), done: !translating, active: translating,
                    hint: pendingProposal ? t("search.proposal.waiting") : undefined },
                  { label: t("search.stepLocal"), done: !translating && rank > 1, active: !translating && rank <= 1 },
                  ...(includeLive ? [{
                    label: t("search.stepLive"),
                    done: rank > 2,
                    active: rank === 2,
                    hint: rank === 2
                      ? (fetchedSoFar > 0 ? `${fetchedSoFar} ${t("search.referencesFetched")}` : liveSources[searchElapsed % liveSources.length])
                      : undefined,
                  }] : []),
                  // Le scoring, puis l'affinage par le cross-encoder : une étape tant qu'il est
                  // allumé, aucune sinon, et le scoring garde alors sa coche (scoringSteps).
                  ...scoringSteps(crossEncoderOn, rank, searchFinalizing, {
                    scoring: t("search.stepScoring"), refine: () => t("search.stepRerank"),
                  }),
                ];
                return (
                  <div className="rounded-3xl border border-brand-400/20 bg-white/5 p-6">
                    <div className="flex items-center justify-between">
                      <p className="text-sm font-semibold text-white">{t("search.buildingCorpus")}</p>
                      <span className="font-mono text-xs text-muted">{searchElapsed}s</span>
                    </div>
                    <ul className="mt-4 space-y-2.5">
                      {steps.map((s, i) => (
                        <li key={i} className="flex items-center gap-3 text-sm">
                          <span className="flex h-5 w-5 shrink-0 items-center justify-center">
                            {s.done ? (
                              <span className="text-brand-300">✓</span>
                            ) : s.active ? (
                              <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-brand-300/30 border-t-brand-300" />
                            ) : (
                              <span className="h-1.5 w-1.5 rounded-full bg-white/20" />
                            )}
                          </span>
                          <span className={s.done ? "text-muted line-through decoration-white/20" : s.active ? "text-white" : "text-muted"}>
                            {s.label}
                            {s.hint && <span className="ml-1.5 text-emerald-300/70 tabular-nums">· {s.hint}</span>}
                          </span>
                        </li>
                      ))}
                    </ul>
                    {/* Sources rejouées depuis le cache : dit pourquoi c'est rapide. */}
                    {includeLive && (searchCachedSources?.length ?? 0) > 0 && (
                      <p className="mt-3 text-[11px] text-brand-300/80">
                        {t("search.sourcesFromCache").replace("{n}", String(searchCachedSources!.length))}
                        <span className="text-faint"> · {searchCachedSources!.join(", ")}</span>
                      </p>
                    )}
                    {/* Détail live par source pendant la fédération */}
                    {includeLive && rank === 2 && srcEntries.length > 0 && (
                      <div className="mt-3 flex flex-wrap gap-1.5">
                        {srcEntries.map(([src, n]) => (
                          <span key={src} className="rounded-lg border border-emerald-500/20 bg-emerald-500/5 px-2 py-0.5 text-[10px] text-emerald-300/80">
                            {/* Figures of one width: the counts climb while the sources answer,
                                and proportional digits made every chip jitter. */}
                            {src}: <span className="font-semibold tabular-nums">{n as number}</span>
                          </span>
                        ))}
                      </div>
                    )}
                    <p className="mt-4 text-[11px] leading-snug text-faint">
                      {t("search.resultsWillAppear")}
                    </p>
                  </div>
                );
}
