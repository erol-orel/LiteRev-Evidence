/* eslint-disable @typescript-eslint/no-explicit-any -- the fixtures are partial payloads, cast on purpose */
import { describe, expect, it } from "vitest";

import { BRIEF_PDF_CSP, buildBriefHtml, esc } from "./briefPdf";

const brief = {
  scenario_id: "usr-x",
  generated_at: "2026-10-28T00:00:00Z",
  corpus_stats: {
    total: 10, duplicates: 1, with_pico: 4, with_fulltext: 2, relevant: 6, threshold: 0.45,
    included: 2, excluded: 1, pending: 7, year_min: 2019, year_max: 2026,
    avg_citations: 3.5, max_citations: 20, citations_known: 5, pico_coverage_pct: 40,
  },
  double_blind_stats: { reviewer_1_done: 0, reviewer_2_done: 0, both_done: 0, agreements: 0, conflicts: 0 },
  top_articles: [],
  study_design_distribution: [{ design: "<i>cohorte</i>", design_en: "<i>cohort</i>", count: 3 }],
  source_distribution: [{ source: "pubmed\" onmouseover=\"x", count: 4 }],
  evidence_level_distribution: [{ level: "<b>fort</b>", level_en: "<b>strong</b>", count: 2 }],
} as any;

const llm = {
  executive_summary: '<img src=x onerror="alert(1)">A summary.',
  key_findings: ["<script>alert(2)</script>", "A plain finding"],
  evidence_level: "strong <svg/onload=1>",
  _meta: { articles_used: 6, threshold: 0.45, human_validated: 2, year_range: "2019 <b>to</b> 2026" },
} as any;

const detail = { id: "usr-x", title: '<script>alert("title")</script> flu' } as any;
const t = (key: string) => key;

describe("the brief export escapes what it interpolates", () => {
  it("escapes every value of the model, the database and the scenario", () => {
    const html = buildBriefHtml({ detail, brief, llm, t, lang: "en", now: new Date("2026-10-28T10:00:00Z") });
    expect(html).toContain("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;A summary.");
    expect(html).not.toContain("<img src=x");
    expect(html).toContain("&lt;script&gt;alert(2)&lt;/script&gt;");
    expect(html).not.toContain("<script>");
    expect(html).toContain("&lt;script&gt;alert(&quot;title&quot;)&lt;/script&gt; flu");
    expect(html).toContain("&lt;i&gt;cohort&lt;/i&gt;");
    expect(html).toContain("pubmed&quot; onmouseover=&quot;x");
    expect(html).toContain("&lt;b&gt;strong&lt;/b&gt;");
    expect(html).toContain("2019 &lt;b&gt;to&lt;/b&gt; 2026");
    expect(html).toContain("strong &lt;svg/onload=1&gt;");
  });

  it("carries a policy that refuses scripts, and keeps the figures and the labels", () => {
    const html = buildBriefHtml({ detail, brief, llm, t, lang: "fr" });
    expect(html).toContain(BRIEF_PDF_CSP);
    expect(BRIEF_PDF_CSP).toContain("default-src 'none'");
    expect(html).toContain("scenarioDetail.evidences.pdf.heading");
    expect(html).toContain('<div class="stat-val">10</div>');
    expect(html).toContain("&lt;i&gt;cohorte&lt;/i&gt;");        // the French label in French
    expect(html).toContain("A plain finding");
  });

  it("escapes the five characters HTML cares about and nothing else", () => {
    expect(esc(`<a href="x">Tom & Jerry's</a>`)).toBe("&lt;a href=&quot;x&quot;&gt;Tom &amp; Jerry&#39;s&lt;/a&gt;");
    expect(esc(null)).toBe("");
    expect(esc(12)).toBe("12");
  });

  it("writes the narrative only when the brief has one", () => {
    const html = buildBriefHtml({ detail, brief, llm: null, t, lang: "en" });
    expect(html).not.toContain("scenarioDetail.evidences.pdf.narrativeBrief");
  });
});
