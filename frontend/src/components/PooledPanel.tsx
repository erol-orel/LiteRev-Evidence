import React from "react";
import { AlertTriangle, ChevronDown, ChevronUp, Download, Info } from "lucide-react";
import { useI18n } from "../i18n/LanguageProvider";
import { fetchAnalysisSettings, fetchPooled, pooledExportUrl, saveAnalysisSettings } from "../lib/api";
import { useCanWrite } from "../lib/access";
import { articleRef } from "../lib/articleId";
import type { DiseaseSpelling, PooledComparison, PooledGroup, PooledResponse, PooledStudy } from "../lib/api";
import {
  DISEASE_NOT_STATED, bandTone, titleLabel, fmtOr, forestScale, intervalText, mergedSpellings, orDomain, pct, proportionDomain, spellingsText,
} from "../lib/pooling";

const W = 360;            // width of the plotting area
const ROW = 20;

function studyLabel(s: PooledStudy): string {
  const name = s.first_author || titleLabel(s.title) || (s.article_id != null ? articleRef(s.article_id) : "?");
  return `${name} ${s.year ?? ""}`.trim();
}

/** A study in a written list, with the ID that finds it in the app and in the exports
 *  (`Smith 2021 [LR123]`, as the POOLED sheet writes it). The forest plot keeps the short label. */
function studyRef(s: PooledStudy): string {
  return s.article_id != null ? `${studyLabel(s)} [${articleRef(s.article_id)}]` : studyLabel(s);
}

/** A forest plot: one row per study (square sized by weight, line = its 95% interval), then the
 *  pooled value (diamond) with the prediction interval below it. `log` for odds ratios. */
function Forest({ studies, pooled, domain, log, nullLine, T }: {
  studies: { label: string; est: number; lo: number; hi: number; w: number; n: string }[];
  pooled: { est: number; lo: number; hi: number; pLo: number | null; pHi: number | null };
  domain: [number, number]; log: boolean; nullLine: number | null; T: (k: string) => string;
}) {
  const x = forestScale(domain[0], domain[1], W, log);
  const rows = studies.length;
  const H = (rows + 3) * ROW + 24;
  const fmt = (v: number) => (log ? fmtOr(v) : pct(v));
  const span = (lo: number | null, hi: number | null) => intervalText(lo, hi, (v) => (v == null ? "-" : fmt(v)), T("interval"));
  const ticks = log ? [0.25, 0.5, 1, 2, 4].filter((t) => t > domain[0] && t < domain[1]) : [0, 0.25, 0.5, 0.75, 1].filter((t) => t <= domain[1] + 1e-9);
  const wmax = Math.max(...studies.map((s) => s.w), 1);
  return (
    <svg viewBox={`0 0 ${W + 250} ${H}`} className="w-full max-w-[640px]" role="img" aria-label={T("forest")}>
      <g transform="translate(130,6)">
        {ticks.map((t) => (
          <g key={t}>
            {t !== nullLine && <line x1={x(t)} x2={x(t)} y1={0} y2={(rows + 2) * ROW} stroke="currentColor" className="text-white/10" />}
            <text x={x(t)} y={(rows + 2) * ROW + 12} textAnchor="middle" className="fill-white/35" fontSize="8">{fmt(t)}</text>
          </g>
        ))}
        {nullLine != null && <line x1={x(nullLine)} x2={x(nullLine)} y1={0} y2={(rows + 2) * ROW} stroke="currentColor" className="text-muted" strokeDasharray="3 3" />}
        {studies.map((s, i) => {
          const y = i * ROW + ROW / 2;
          const side = 3 + (s.w / wmax) * 4;
          return (
            <g key={i}>
              <text x={-6} y={y + 3} textAnchor="end" className="fill-white/60" fontSize="9">{s.label}</text>
              <line x1={x(s.lo)} x2={x(s.hi)} y1={y} y2={y} stroke="currentColor" className="text-muted" />
              <rect x={x(s.est) - side} y={y - side} width={side * 2} height={side * 2} className="fill-brand-400" />
              <text x={W + 8} y={y + 3} className="fill-white/50" fontSize="8.5">{fmt(s.est)} ({span(s.lo, s.hi)})</text>
              <text x={W + 140} y={y + 3} className="fill-white/35" fontSize="8.5">{s.n}</text>
            </g>
          );
        })}
        {(() => {
          const y = rows * ROW + ROW / 2 + 4;
          return (
            <g>
              <text x={-6} y={y + 3} textAnchor="end" className="fill-white font-semibold" fontSize="9">{T("pooledLabel")}</text>
              <polygon points={`${x(pooled.lo)},${y} ${x(pooled.est)},${y - 6} ${x(pooled.hi)},${y} ${x(pooled.est)},${y + 6}`} className="fill-gold-400" />
              <text x={W + 8} y={y + 3} className="fill-white" fontSize="8.5" fontWeight="600">{fmt(pooled.est)} ({span(pooled.lo, pooled.hi)})</text>
              {pooled.pLo != null && pooled.pHi != null && (
                <g>
                  <text x={-6} y={y + ROW + 3} textAnchor="end" className="fill-white/50" fontSize="9">{T("predictionLabel")}</text>
                  <line x1={x(pooled.pLo)} x2={x(pooled.pHi)} y1={y + ROW} y2={y + ROW} stroke="currentColor" className="text-gold-400/70" strokeWidth="2" strokeLinecap="round" />
                  <text x={W + 8} y={y + ROW + 3} className="fill-white/50" fontSize="8.5">{span(pooled.pLo, pooled.pHi)}</text>
                </g>
              )}
            </g>
          );
        })()}
      </g>
    </svg>
  );
}

/** WHAT a pool counts, and whether it is a rate or the make-up of the samples: the two keys
 *  that decide whether its number means anything. */
function Outcome({ g, T }: { g: PooledGroup; T: (k: string) => string }) {
  const written = (g.outcome_as_written ?? []).join(" · ");
  return (
    <span title={g.outcome ? (written ? T("outcomeAsWritten").replace("{list}", written) : undefined) : T("outcomeNoneHint")}>
      {g.outcome ? (g.outcome_display ?? g.outcome) : <span className="text-gold-400/70">{T("outcomeNone")}</span>}
      {/* A rate needs no word: only the make-up of the samples is said, and only where the
          outcome itself does not already say it. */}
      {g.composition && g.outcome !== "composition" && (
        <span className="block text-[9px] leading-3 text-faint" title={T("kindCompositionHint")}>
          {T("kindComposition")}
        </span>
      )}
    </span>
  );
}

/** "As written: HPAI H5N1 (5) · H5N1 (3)", or nothing when the pool merged no other spelling. */
function writtenText(disease: string | null, spellings: DiseaseSpelling[] | undefined, T: (k: string) => string): string | undefined {
  const sp = mergedSpellings(disease, spellings);
  return sp.length ? T("asWritten").replace("{list}", () => spellingsText(sp)) : undefined;
}

/** The disease a pool is about, one name however the papers spell it. The spellings it merged
 *  show on hover and, with `line`, in a small line below (cut to the cell; all of them on hover). */
function DiseaseName({ disease, spellings, T, line = false }: {
  disease: string | null; spellings?: DiseaseSpelling[]; T: (k: string) => string; line?: boolean;
}) {
  const written = writtenText(disease, spellings, T);
  const name = disease == null ? T("allDiseases") : disease === DISEASE_NOT_STATED ? T("diseaseNotStated") : disease;
  return (
    <span title={written}>
      {name}
      {line && written && <span className="block max-w-[240px] truncate text-[9px] leading-3 text-faint">{written}</span>}
    </span>
  );
}

function HetChip({ g, T }: { g: { I2: number; band: string; tau2: number }; T: (k: string) => string }) {
  return (
    <span className={`font-mono ${bandTone(g.band)}`} title={`τ² = ${g.tau2}`}>
      I2 {Math.round(g.I2)}% <span className="font-sans text-[9px]">({T(`band.${g.band}`)})</span>
    </span>
  );
}

/** What the studies say together, with the working shown. Counted over ALL the relevant rows. */
export function PooledPanel({ scenarioId, tick }: { scenarioId: string; tick: number }) {
  const { t } = useI18n();
  const T = (k: string) => t(`scenarioDetail.extraction.pooled.${k}`);
  // The review's OWN settings, read once and written back when they change: the evidence
  // brief, the extraction report and the exports read the same ones, so what is on screen
  // is what the review publishes (audit analysis-3).
  const canWrite = useCanWrite();
  const [opts, setOpts] = React.useState({ reviewedOnly: false, verifiedOnly: true, splitDisease: true, minStudies: 3 });
  const [loaded, setLoaded] = React.useState(false);
  const [saveError, setSaveError] = React.useState<string | null>(null);
  const [data, setData] = React.useState<PooledResponse | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [open, setOpen] = React.useState<string | null>(null);
  const [showSmall, setShowSmall] = React.useState(false);
  const [allSmall, setAllSmall] = React.useState(false);   // past the first 40 of that list

  React.useEffect(() => {
    let alive = true;
    setLoaded(false);
    fetchAnalysisSettings(scenarioId)
      .then(({ settings }) => {
        if (!alive) return;
        setOpts({
          reviewedOnly: settings.reviewed_only, verifiedOnly: settings.verified_only,
          splitDisease: settings.split_disease, minStudies: settings.min_studies,
        });
      })
      .catch(() => undefined)
      .finally(() => { if (alive) setLoaded(true); });
    return () => { alive = false; };
  }, [scenarioId]);

  /** A change is the review's: stored, so every reader computes with it. */
  const change = (next: typeof opts) => {
    setOpts(next);
    setSaveError(null);
    if (canWrite) saveAnalysisSettings(scenarioId, next).catch((e: Error) => setSaveError(e.message));
  };

  React.useEffect(() => {
    if (!loaded) return undefined;
    let alive = true;
    fetchPooled(scenarioId, opts)
      .then((d) => { if (alive) { setData(d); setError(null); } })
      .catch((e: Error) => { if (alive) setError(e.message); });
    return () => { alive = false; };
  }, [scenarioId, opts, tick, loaded]);

  // The file comes from the server, whole: every label (those with too few studies too) and
  // every comparison. Built from the page in hand, it carried 120 labels and no comparison.
  const download = () => {
    const a = document.createElement("a");
    a.href = pooledExportUrl(scenarioId, opts);
    a.download = `pooled_${scenarioId}.csv`;
    a.click();
  };

  const big = (data?.pooled ?? []).filter((g) => g.pooled);
  const small = (data?.pooled ?? []).filter((g) => !g.pooled);
  // The codebook's own name ("Sex or gender > Male"), not the key it groups by
  // ("sex_gender > male"). The key stays the key; only the reading changes.
  const name = (g: { label: string; label_path?: string | null; label_display?: string | null }) =>
    g.label_display ?? (g.label_path ?? g.label).replace(/_/g, " ");
  const excluded = data ? Object.entries(data.excluded).filter(([, n]) => n > 0) : [];

  type Toggle = "reviewedOnly" | "verifiedOnly" | "splitDisease";
  const toggles: { k: Toggle; label: string; hint?: string }[] = [
    { k: "verifiedOnly", label: T("optVerified") }, { k: "reviewedOnly", label: T("optReviewed") },
    { k: "splitDisease", label: T("optDisease"), hint: T("optDiseaseHint") },
  ];

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h4 className="text-xs font-semibold text-white/80 uppercase tracking-wider">{T("title")}</h4>
          <p className="text-[10px] text-muted mt-0.5 max-w-[680px] leading-4">{T("subtitle")}</p>
        </div>
        {big.length > 0 && (
          <button onClick={download} className="flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/5 px-2.5 py-1 text-[10px] text-white/70 hover:bg-white/10 transition">
            <Download size={10} />{T("download")}
          </button>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
        {toggles.map((o) => (
          <label key={o.k} title={o.hint} className="flex items-center gap-1.5 text-[10px] text-white/55 cursor-pointer">
            <input type="checkbox" checked={opts[o.k]} disabled={!loaded}
              onChange={(e) => change({ ...opts, [o.k]: e.target.checked })} className="accent-brand-500" />
            {o.label}
          </label>
        ))}
        <label className="flex items-center gap-1.5 text-[10px] text-white/55">
          {T("minStudies")}
          <select value={opts.minStudies} disabled={!loaded}
            onChange={(e) => change({ ...opts, minStudies: Number(e.target.value) })}
            className="rounded-md border border-white/10 bg-white/5 px-1.5 py-0.5 text-[10px] text-white/80">
            {[2, 3, 4, 5, 6, 8, 10].map((n) => <option key={n} value={n}>{n}</option>)}
          </select>
        </label>
      </div>
      <p className="text-[10px] text-faint">{canWrite ? T("settingsShared") : T("settingsReadOnly")}</p>
      {saveError && <p className="text-[11px] text-rose-300">{T("settingsFailed").replace("{error}", saveError)}</p>}

      <div className="flex items-start gap-2 rounded-xl border border-gold-400/20 bg-gold-400/5 px-3 py-2 text-[11px] text-gold-400/90">
        <Info size={13} className="mt-0.5 shrink-0" />
        <span>
          {T("oneOutcome")} {T("caution")}
          {(data?.companion_rows_dropped ?? 0) > 0 && (
            <span className="block mt-1">{T("companionFolded").replace("{n}", String(data!.companion_rows_dropped))}</span>
          )}
        </span>
      </div>

      {error && <p className="text-[11px] text-rose-300"><AlertTriangle size={11} className="inline mr-1" />{error}</p>}

      {data && big.length === 0 && <p className="text-[11px] text-muted">{T("none").replace("{n}", String(data.filters.min_studies))}</p>}

      {big.length > 0 && (
        <div className="overflow-x-auto rounded-2xl border border-white/5">
          <table className="w-full text-[10px] border-collapse">
            <thead>
              <tr className="border-b border-white/5 bg-white/3">
                {["colLabel", "colOutcome", "colDisease", "colStudies", "colPeople", "colPooled", "colPrediction", "colHet"].map((h) => (
                  <th key={h} className="text-left px-3 py-2 text-muted font-semibold uppercase tracking-wider whitespace-nowrap">{T(h)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {big.map((g: PooledGroup) => {
                const id = `${g.sheet}|${g.group}|${g.label}|${g.disease}|${g.outcome ?? ""}|${g.composition ? "c" : "r"}`;
                const isOpen = open === id;
                const written = writtenText(g.disease, g.disease_spellings, T);
                return (
                  <React.Fragment key={id}>
                    <tr onClick={() => setOpen(isOpen ? null : id)} className="border-b border-white/5 cursor-pointer hover:bg-white/4">
                      <td className="px-3 py-2 text-white/80">
                        {/* The row opens on a click anywhere; this is the button a keyboard and
                            a screen reader use, and it says whether the row is open. */}
                        <button type="button" aria-expanded={isOpen}
                          onClick={(e) => { e.stopPropagation(); setOpen(isOpen ? null : id); }}
                          className="inline-flex items-center gap-1.5 text-left">
                          {isOpen ? <ChevronUp size={11} className="text-brand-300" /> : <ChevronDown size={11} className="text-muted" />}
                          {name(g)}{!g.mapped && <span className="text-gold-400/70"> ({t("scenarioDetail.extraction.unmapped")})</span>}
                          {(g.k_composition ?? 0) > 0 && !g.composition && (
                            <span className="text-gold-400/70">
                              {" "}({T("compositionMark").replace("{n}", String(g.k_composition)).replace("{k}", String(g.k))})
                            </span>
                          )}
                        </button>
                      </td>
                      <td className="px-3 py-2 text-white/60"><Outcome g={g} T={T} /></td>
                      <td className="px-3 py-2 text-white/50"><DiseaseName disease={g.disease} spellings={g.disease_spellings} T={T} line /></td>
                      <td className="px-3 py-2 font-mono text-white/65">{g.k}</td>
                      <td className="px-3 py-2 font-mono text-white/55">{g.events_total}/{g.n_total}</td>
                      <td className="px-3 py-2 font-mono text-white whitespace-nowrap">{pct(g.pooled!.p)} <span className="text-muted">({intervalText(g.pooled!.ci_low, g.pooled!.ci_high, pct, T("interval"))})</span></td>
                      <td className="px-3 py-2 font-mono text-muted whitespace-nowrap">{intervalText(g.pooled!.pi_low, g.pooled!.pi_high, pct, T("interval"))}</td>
                      <td className="px-3 py-2 whitespace-nowrap">{g.heterogeneity && <HetChip g={g.heterogeneity} T={T} />}</td>
                    </tr>
                    {isOpen && (
                      <tr className="border-b border-white/5 bg-white/2">
                        <td colSpan={8} className="px-4 py-3">
                          <Forest T={T} log={false} nullLine={null} domain={proportionDomain(g)}
                            studies={g.studies.map((s) => ({ label: studyLabel(s), est: s.p ?? 0, lo: s.ci_low ?? 0, hi: s.ci_high ?? 0, w: s.weight_pct ?? 1, n: `${s.x}/${s.n}` }))}
                            pooled={{ est: g.pooled!.p, lo: g.pooled!.ci_low, hi: g.pooled!.ci_high, pLo: g.pooled!.pi_low, pHi: g.pooled!.pi_high }} />
                          {(["retracted", "concern"] as const).map((kind) => g.studies.some((s) => s.notice === kind) && (
                            <p key={kind} className="mt-1 text-[10px] text-rose-300">
                              {t(`scenarioDetail.notices.pooled.${kind}`).replace("{list}", g.studies.filter((s) => s.notice === kind).map(studyRef).join(", "))}
                            </p>
                          ))}
                          {g.studies.some((s) => s.composition) && (
                            <p className="mt-1 text-[10px] text-gold-400/80">
                              {T("compositionStudies").replace("{list}", g.studies.filter((s) => s.composition).map(studyRef).join(", "))}
                            </p>
                          )}
                          {g.heterogeneity && (
                            <p className="mt-1 text-[10px] text-muted">
                              {T("hetDetail").replace("{q}", String(g.heterogeneity.Q)).replace("{df}", String(g.heterogeneity.df))
                                .replace("{p}", String(g.heterogeneity.p)).replace("{tau}", String(g.heterogeneity.tau2))}
                            </p>
                          )}
                          {written && <p className="mt-1 text-[10px] text-muted">{written}</p>}
                        </td>
                      </tr>
                    )}
                  </React.Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {(data?.comparisons.length ?? 0) > 0 && (
        <div className="space-y-2">
          <h5 className="text-[10px] font-semibold text-white/60 uppercase tracking-wider">{T("comparisonsTitle")}</h5>
          <p className="text-[10px] text-faint">{T("comparisonsHint")}</p>
          <div className="space-y-2">
            {data!.comparisons.map((c: PooledComparison) => {
              const id = `cmp|${c.sheet}|${c.group}|${c.a}|${c.b}|${c.disease}`;
              const isOpen = open === id;
              const written = writtenText(c.disease, c.disease_spellings, T);
              return (
                <div key={id} className="rounded-xl border border-white/5">
                  <button onClick={() => setOpen(isOpen ? null : id)} className="flex w-full flex-wrap items-center justify-between gap-2 px-3 py-2 text-left text-[11px]">
                    <span className="text-white/80">{c.a_display ?? c.a.replace(/_/g, " ")} <span className="text-faint">{T("versus")}</span> {c.b_display ?? c.b.replace(/_/g, " ")}
                      <span className="ml-2 text-muted">
                        {c.outcome ? (c.outcome_display ?? c.outcome) : <span className="text-gold-400/70">{T("outcomeNone")}</span>}
                        {", "}<DiseaseName disease={c.disease} spellings={c.disease_spellings} T={T} />, {T("papers").replace("{n}", String(c.k))}
                        {(c.excluded_composition ?? 0) > 0 && `, ${T("papersLeftOut").replace("{n}", String(c.excluded_composition))}`}</span></span>
                    <span className="font-mono text-white">OR {fmtOr(c.pooled.or)} <span className="text-muted">({intervalText(c.pooled.ci_low, c.pooled.ci_high, fmtOr, T("interval"))})</span>
                      {" "}<HetChip g={c.heterogeneity} T={T} /></span>
                  </button>
                  {isOpen && (
                    <div className="border-t border-white/5 px-3 py-3">
                      <Forest T={T} log nullLine={1} domain={orDomain(c)}
                        studies={c.studies.map((s) => ({ label: studyLabel(s), est: s.or ?? 1, lo: s.ci_low ?? 1, hi: s.ci_high ?? 1, w: s.weight_pct ?? 1, n: `${s.x1}/${s.n1} vs ${s.x2}/${s.n2}` }))}
                        pooled={{ est: c.pooled.or, lo: c.pooled.ci_low, hi: c.pooled.ci_high, pLo: c.pooled.pi_low, pHi: c.pooled.pi_high }} />
                      {written && <p className="mt-1 text-[10px] text-muted">{written}</p>}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
          {/* La coupe des comparaisons, dite : 40 au plus ici, toutes dans le fichier. */}
          {data!.comparisons_truncated && (
            <p className="text-[10px] text-amber-300/70">
              {T("comparisonsTruncated")
                .replace("{shown}", String(data!.comparisons_returned ?? data!.comparisons.length))
                .replace("{total}", String(data!.comparisons_total ?? data!.comparisons.length))}
            </p>
          )}
        </div>
      )}

      {small.length > 0 && (
        <div>
          <button onClick={() => setShowSmall((v) => !v)} className="text-[10px] text-muted underline hover:text-white">
            {/* Compté sur TOUT ce qui existe : ce bouton annonçait 120 pour 306,
                parce qu'il comptait la liste déjà coupée par un plafond constant. */}
            {T("tooFew")
              .replace("{n}", String(data?.groups_too_few_studies ?? small.length))
              .replace("{min}", String(data?.filters.min_studies ?? 3))}
          </button>
          {showSmall && (
            <ul className="mt-2 space-y-1 text-[10px] text-white/50">
              {(allSmall ? small : small.slice(0, 40)).map((g) => (
                <li key={`${g.sheet}|${g.group}|${g.label}|${g.disease}`}>
                  <span className="text-white/70">{name(g)}</span> (<DiseaseName disease={g.disease} spellings={g.disease_spellings} T={T} />):{" "}
                  {g.studies.map((s) => `${studyRef(s)} ${s.x}/${s.n} (${pct(s.p)})`).join("; ")}
                </li>
              ))}
              {small.length > 40 && (
                <li className="text-muted">
                  {T("tooFewShown").replace("{shown}", String(allSmall ? small.length : 40)).replace("{total}", String(small.length))}{" "}
                  <button onClick={() => setAllSmall((v) => !v)} className="text-brand-300/80 underline hover:text-brand-300">
                    {allSmall ? t("lists.showLess") : t("lists.showAll").replace("{n}", String(small.length))}
                  </button>
                </li>
              )}
            </ul>
          )}
        </div>
      )}

      {data && (
        <p className="text-[10px] text-faint">
          {T("rowsUsed").replace("{n}", String(data.n_rows_used))}
          {/* La coupe, dite. Le CSV téléchargé ne portait que la page servie. */}
          {data.groups_truncated && (
            <span className="text-amber-300/70">
              {" · "}
              {T("truncated")
                .replace("{shown}", String(data.groups_returned ?? data.pooled.length))
                .replace("{total}", String(data.groups_total ?? data.pooled.length))}
            </span>
          )}
          {data.n_duplicate_rows_dropped > 0 && ` ${T("duplicates").replace("{n}", String(data.n_duplicate_rows_dropped))}`}
          {excluded.length > 0 && ` ${T("leftOut")} ${excluded.map(([k, n]) => `${T(`excl.${k}`)} ${n}`).join(", ")}.`}
        </p>
      )}
    </div>
  );
}
