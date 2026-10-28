import type { EvidenceBriefData, LlmEvidenceBrief, ScenarioDetail } from "./api";

/** The HTML document the "Export PDF" button opens and prints.
 *
 *  It is a template string, and everything it interpolates is DATA: the scenario title
 *  and the design, source and level labels come from the database, the brief's prose
 *  comes from the model, written from abstracts fetched from public sources. The
 *  document is opened as a blob of this page's origin, where the admin key lives in the
 *  browser storage: a tag inside any of those strings ran here (audit A8-08). Every
 *  value therefore goes through `esc()`, and the document carries a
 *  Content-Security-Policy that refuses scripts as a second barrier. Only the interface
 *  strings (`t(...)`) and the numbers the page computes are written as they are. */

export function esc(value: unknown): string {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/** No script, no frame, no network: the document is self-contained text and inline style. */
export const BRIEF_PDF_CSP =
  `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">`;

/** Mirror of `DEFAULT_SIMILARITY_THRESHOLD` in ScenarioDetailPage and of the server's. */
const DEFAULT_THRESHOLD = 0.45;

type Tr = (key: string) => string;

export function buildBriefHtml(args: {
  detail: ScenarioDetail;
  brief: EvidenceBriefData;
  llm: LlmEvidenceBrief | null;
  t: Tr;
  lang: string;
  now?: Date;
}): string {
  const { detail, brief: b, llm, t, lang } = args;
  const now = args.now ?? new Date();
  const dups_pdf = b.corpus_stats.duplicates ?? 0;
  // `total` returned by the backend ALREADY excludes the duplicates (COUNT FILTER
  // is_duplicate IS NOT TRUE): shown as is. Subtracting `dups` here de-duplicated a
  // second time, a figure lower than the scenario card.
  const uniqueTotal_pdf = b.corpus_stats.total;
  // The PDF carries exactly the figures of the Evidences panel on screen: key stats AND
  // distributions bear on the RELEVANT subset (at or above the threshold), not the corpus.
  const relevant_pdf = b.corpus_stats.relevant ?? uniqueTotal_pdf;
  const rTotal_pdf = relevant_pdf || 1;
  const thr_pdf = b.corpus_stats.threshold ?? DEFAULT_THRESHOLD;
  const picoRel_pdf = b.corpus_stats.relevant_with_pico ?? b.corpus_stats.with_pico ?? 0;
  const ftRel_pdf = b.corpus_stats.relevant_with_fulltext ?? b.corpus_stats.with_fulltext ?? 0;
  const pct = (n: number) => Math.round((n / rTotal_pdf) * 100);
  const bars = (rows: Array<{ label: string; count: number }>, fill: string) =>
    rows.map(d => `<div class="bar-row"><span class="bar-label">${esc(d.label)}</span><div class="bar-track"><div class="${fill}" style="width:${pct(d.count)}%"></div></div><span class="bar-count">${esc(d.count)}</span></div>`).join("");
  const withOther = <T extends { count: number }>(top: T[], other: (rem: number) => T): T[] => {
    const rem = relevant_pdf - top.reduce((s, d) => s + d.count, 0);
    return rem > 0 ? [...top, other(rem)] : top;
  };
  const list = (items: string[] | undefined) => (items ?? []).map(x => `<li>${esc(x)}</li>`).join("");
  const levelClass = (level: string) => {
    const l = level.toLowerCase();
    return /fort|strong|élev|elev|high/.test(l) ? "forte" : /mod/.test(l) ? "mod" : "faible";
  };

  const designs = withOther(
    b.study_design_distribution.map(d => ({ label: (lang === "en" && d.design_en) || d.design, count: d.count })),
    rem => ({ label: t("scenarioDetail.evidences.pdf.other"), count: rem }));
  const sources = withOther(
    (b.source_distribution ?? []).map(d => ({ label: d.source, count: d.count })),
    rem => ({ label: t("scenarioDetail.evidences.pdf.other"), count: rem }));
  const levels = (b.evidence_level_distribution ?? []).map(d => ({ label: (lang === "en" && d.level_en) || d.level, count: d.count }));

  const llmBlock = llm && (llm.executive_summary || (llm.key_findings?.length ?? 0) > 0) ? `
<hr class="section-divider">
<h2>${t("scenarioDetail.evidences.pdf.narrativeBrief")}</h2>
${llm._meta ? `<p class="meta">${esc(llm._meta.articles_used)} ${t("scenarioDetail.evidences.pdf.articlesAnalyzed")} ${esc(llm._meta.threshold?.toFixed(2))} · ${esc(llm._meta.human_validated)} ${t("scenarioDetail.evidences.pdf.humanValidated")} · ${esc(llm._meta.year_range)}</p>` : ""}
${(llm.evidence_level || llm.grade_recommendation) ? `<p>${llm.evidence_level ? `<span class="level-badge-${levelClass(llm.evidence_level)}">${t("scenarioDetail.evidences.pdf.level")} ${esc(llm.evidence_level)}</span>` : ""} ${llm.grade_recommendation ? `<span class="grade-badge">${t("scenarioDetail.evidences.pdf.grade")} ${esc(llm.grade_recommendation)}</span>` : ""}</p>` : ""}
${llm.executive_summary ? `<div class="llm-box"><div class="llm-label">${t("scenarioDetail.evidences.pdf.executiveSummary")}</div><div class="llm-text">${esc(llm.executive_summary)}</div></div>` : ""}
${llm.clinical_context ? `<h3>${t("scenarioDetail.evidences.pdf.clinicalContext")}</h3><p class="llm-text">${esc(llm.clinical_context)}</p>` : ""}
${(llm.key_findings?.length ?? 0) > 0 ? `<h3>${t("scenarioDetail.evidences.pdf.keyFindings")}</h3><ul class="llm-list">${list(llm.key_findings)}</ul>` : ""}
${llm.evidence_synthesis ? `<h3>${t("scenarioDetail.evidences.pdf.evidenceSynthesis")}</h3><p class="llm-text">${esc(llm.evidence_synthesis)}</p>` : ""}
${(llm.population_summary || llm.intervention_summary || llm.outcome_summary) ? `<div class="pico-summary-grid">${llm.population_summary ? `<div class="pico-summary-cell"><div class="pico-label">${t("scenarioDetail.evidences.pdf.population")}</div><div class="llm-text">${esc(llm.population_summary)}</div></div>` : ""} ${llm.intervention_summary ? `<div class="pico-summary-cell"><div class="pico-label">${t("scenarioDetail.evidences.pdf.intervention")}</div><div class="llm-text">${esc(llm.intervention_summary)}</div></div>` : ""} ${llm.outcome_summary ? `<div class="pico-summary-cell"><div class="pico-label">${t("scenarioDetail.evidences.pdf.outcome")}</div><div class="llm-text">${esc(llm.outcome_summary)}</div></div>` : ""}</div>` : ""}
${(llm.recommended_actions?.length ?? 0) > 0 ? `<div class="llm-gold"><div class="llm-gold-label">${t("scenarioDetail.evidences.pdf.recommendedActions")}</div><ul class="llm-list">${list(llm.recommended_actions)}</ul></div>` : ""}
${llm.clinical_implications ? `<h3>${t("scenarioDetail.evidences.pdf.clinicalImplications")}</h3><p class="llm-text">${esc(llm.clinical_implications)}</p>` : ""}
${(llm.implementation_recommendations?.length ?? 0) > 0 ? `<h3>${t("scenarioDetail.evidences.pdf.implementationRecommendations")}</h3><ul class="llm-list">${list(llm.implementation_recommendations)}</ul>` : ""}
${((llm.limitations?.length ?? 0) > 0 || (llm.research_gaps?.length ?? 0) > 0) ? `<div style="display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-top:12px">${(llm.limitations?.length ?? 0) > 0 ? `<div><h3>${t("scenarioDetail.evidences.pdf.limitations")}</h3><ul class="llm-list">${list(llm.limitations)}</ul></div>` : ""} ${(llm.research_gaps?.length ?? 0) > 0 ? `<div><h3>${t("scenarioDetail.evidences.pdf.researchGaps")}</h3><ul class="llm-list">${list(llm.research_gaps)}</ul></div>` : ""}</div>` : ""}
${llm.future_research ? `<h3>${t("scenarioDetail.evidences.pdf.futureResearch")}</h3><p class="llm-text">${esc(llm.future_research)}</p>` : ""}

` : "";

  const screening = (b.corpus_stats.included || b.corpus_stats.excluded || (b.corpus_stats.pending ?? 0))
    ? `<p class="meta">${t("scenarioDetail.evidences.pdf.screeningPrefix")} <strong>${esc(b.corpus_stats.included)}</strong> ${t("scenarioDetail.evidences.pdf.screeningIncluded")} · <strong>${esc(b.corpus_stats.excluded)}</strong> ${t("scenarioDetail.evidences.pdf.screeningExcluded")} · <strong>${esc(b.corpus_stats.pending ?? Math.max(0, uniqueTotal_pdf - b.corpus_stats.included - b.corpus_stats.excluded))}</strong> ${t("scenarioDetail.evidences.pdf.screeningPending")}</p>`
    : "";
  const coverage = b.corpus_stats.year_min && b.corpus_stats.year_max
    ? `<p class="meta">${t("scenarioDetail.evidences.pdf.coveragePrefix")} <strong>${esc(b.corpus_stats.year_min)} – ${esc(b.corpus_stats.year_max)}</strong>${b.corpus_stats.avg_citations != null ? ` · ${t("scenarioDetail.evidences.pdf.avgCitations")} <strong>${esc(b.corpus_stats.avg_citations.toFixed(1))}</strong>${b.corpus_stats.citations_known != null ? ` ${t("scenarioDetail.evidences.citationsOver").replace("{n}", String(b.corpus_stats.citations_known))}` : ""}` : ""}</p>`
    : "";

  return `<!DOCTYPE html><html><head><meta charset="utf-8">
${BRIEF_PDF_CSP}
<title>${t("scenarioDetail.evidences.pdf.docTitlePrefix")} ${esc(detail.title)}</title>
<style>
  body{font-family:Georgia,serif;max-width:820px;margin:40px auto;color:#1a1a1a;line-height:1.65;font-size:13px}
  h1{color:#0A3621;border-bottom:3px solid #E3AC3B;padding-bottom:8px;font-size:1.6em}
  h2{color:#0A3621;margin-top:32px;font-size:1.05em;text-transform:uppercase;letter-spacing:.06em;border-bottom:1px solid #d0e8d8;padding-bottom:4px}
  h3{color:#2d7a52;font-size:.95em;margin-top:16px}
  .meta{color:#666;font-size:.82em;margin-bottom:24px}
  .stat-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin:14px 0}
  .stat{background:#f0f7f3;border:1px solid #aed4bc;border-radius:8px;padding:10px;text-align:center}
  .stat-val{font-size:1.6em;font-weight:700;color:#0A3621}
  .stat-sub{font-size:.7em;color:#888;font-family:monospace}
  .stat-label{font-size:.7em;color:#4d7461;margin-top:3px}
  .dist-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin:12px 0}
  .dist-box{background:#f9fafb;border:1px solid #e0e8e3;border-radius:8px;padding:12px}
  .dist-title{font-size:.72em;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:#666;margin-bottom:8px}
  .bar-row{display:flex;align-items:center;gap:6px;margin-bottom:4px;font-size:.75em}
  .bar-label{width:110px;color:#555;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .bar-track{flex:1;background:#e0e8e3;border-radius:4px;height:6px}
  .bar-fill-green{background:#2d7a52;border-radius:4px;height:6px}
  .bar-fill-blue{background:#3b82f6;border-radius:4px;height:6px}
  .bar-fill-gold{background:#d97706;border-radius:4px;height:6px}
  .bar-count{width:28px;text-align:right;color:#888;font-family:monospace}
  .section-divider{border:none;border-top:2px solid #e3ac3b;margin:28px 0}
  .llm-box{background:#f0f7f3;border:1px solid #aed4bc;border-radius:10px;padding:16px;margin-bottom:16px}
  .llm-label{font-size:.72em;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:#2d7a52;margin-bottom:6px}
  .llm-text{font-size:.85em;color:#1a1a1a;line-height:1.6}
  .llm-gold{background:#fffbeb;border:1px solid #fde68a;border-radius:10px;padding:14px;margin-bottom:14px}
  .llm-gold-label{font-size:.72em;font-weight:700;text-transform:uppercase;color:#92400e;margin-bottom:6px}
  ul.llm-list{margin:0;padding-left:18px}
  ul.llm-list li{font-size:.85em;color:#1a1a1a;line-height:1.6;margin-bottom:4px}
  .pico-summary-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-top:10px}
  .pico-summary-cell{background:#f9fafb;border:1px solid #e0e8e3;border-radius:6px;padding:10px}
  .pico-label{font-size:.65em;font-weight:700;text-transform:uppercase;color:#888;margin-bottom:3px}
  footer{margin-top:40px;padding-top:14px;border-top:1px solid #e0e8e3;font-size:.72em;color:#999;text-align:center}
  .level-badge-forte{background:#d6eade;color:#0A3621;border-radius:6px;padding:3px 10px;font-weight:700;font-size:.85em;display:inline-block}
  .level-badge-mod{background:#fef3c7;color:#92400e;border-radius:6px;padding:3px 10px;font-weight:700;font-size:.85em;display:inline-block}
  .level-badge-faible{background:#f3f4f6;color:#555;border-radius:6px;padding:3px 10px;font-weight:700;font-size:.85em;display:inline-block}
  .grade-badge{background:#0A3621;color:#E3AC3B;border-radius:6px;padding:3px 10px;font-weight:700;font-size:.85em;display:inline-block;margin-left:6px}
  @media print{.no-print{display:none}}
</style></head><body>
<h1>${t("scenarioDetail.evidences.pdf.heading")}</h1>
<div class="meta">
  <strong>${esc(detail.title)}</strong> · LiteRev Evidence<br>
  ${t("scenarioDetail.evidences.pdf.subheadingGeneratedOn")} ${esc(now.toLocaleDateString(lang === "fr" ? "fr-FR" : "en-US", { year: "numeric", month: "long", day: "numeric" }))}
  ${llm?._meta ? ` · ${esc(llm._meta.articles_used)} ${t("scenarioDetail.evidences.pdf.subheadingArticles")} ${esc(llm._meta.threshold?.toFixed(2))}` : ""}
</div>

<h2>${t("scenarioDetail.evidences.pdf.corpusStats")}</h2>
<div class="stat-grid">
  <div class="stat"><div class="stat-val">${esc(uniqueTotal_pdf)}</div><div class="stat-sub">${dups_pdf > 0 ? `${t("scenarioDetail.evidences.pdf.statDuplicatesPrefix")} ${esc(dups_pdf)} ${t("scenarioDetail.evidences.pdf.statDuplicatesSuffix")}` : t("scenarioDetail.evidences.pdf.statUnique")}</div><div class="stat-label">${t("scenarioDetail.evidences.pdf.articlesCorpus")}</div></div>
  <div class="stat"><div class="stat-val" style="color:#2d7a52">${esc(relevant_pdf)}</div><div class="stat-sub">${t("scenarioDetail.evidences.pdf.thresholdPrefix")} ${esc(thr_pdf.toFixed(2))} · ${Math.round((relevant_pdf / (uniqueTotal_pdf || 1)) * 100)}% ${t("scenarioDetail.evidences.pdf.ofCorpus")}</div><div class="stat-label">${t("scenarioDetail.evidences.pdf.relevantUsed")}</div></div>
  <div class="stat"><div class="stat-val" style="color:#d97706">${esc(picoRel_pdf)}</div><div class="stat-sub">${pct(picoRel_pdf)}% ${t("scenarioDetail.evidences.pdf.ofRelevant")}</div><div class="stat-label">${t("scenarioDetail.evidences.pdf.picoExtracted")}</div></div>
  <div class="stat"><div class="stat-val" style="color:#3b82f6">${esc(ftRel_pdf)}</div><div class="stat-sub">${pct(ftRel_pdf)}% ${t("scenarioDetail.evidences.pdf.ofRelevant")}</div><div class="stat-label">${t("scenarioDetail.evidences.pdf.fulltext")}</div></div>
</div>
${screening}
${coverage}

<div class="dist-grid">
  <div class="dist-box">
    <div class="dist-title">${t("scenarioDetail.evidences.pdf.studyTypes")}</div>
    ${bars(designs, "bar-fill-green")}
  </div>
  <div class="dist-box">
    <div class="dist-title">${t("scenarioDetail.evidences.pdf.sources")}</div>
    ${bars(sources, "bar-fill-blue")}
  </div>
  <div class="dist-box">
    <div class="dist-title">${t("scenarioDetail.evidences.pdf.evidenceLevels")}</div>
    ${bars(levels, "bar-fill-gold")}
  </div>
</div>
${llmBlock}
<footer>
  LiteRev Evidence · ${now.getFullYear()} · ${t("scenarioDetail.evidences.pdf.footer")}
</footer>
</body></html>`;
}
