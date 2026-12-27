import type { ReactNode } from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { FullTextStage } from "./scenario/review/FullTextStage";
import { DoubleBlindSection } from "./scenario/review/DoubleBlindSection";
import { PrismaFullTextCard } from "./scenario/review/PrismaSection";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";

// The double blind's full-text stage (api/fulltext_stage.py): the records retained at title and
// abstract, read in full by the same two reviewers. The panel shows how to read each one, asks a
// reason for every exclusion, arbitrates the conflicts with a reason, and PRISMA reports it.

const SID = "usr-fulltext-ui-0001";
const FT = en.scenarioDetail.fullText;
const ITEM = {
  id: 77, title: "Poultry workers and H5N1", abstract: "A cohort.", year: 2024, journal: "J Inf",
  doi: "10.1/abc", pmid: "123", url: null, oa_url: "https://oa.example/77.pdf", pmcid: "PMC765",
  fulltext_held: true,
};
const KAPPA = {
  scenario_id: SID, n_evaluated: 1, kappa: 0, po_observed: 0, pe_expected: 0.5, interpretation: "",
  conflicts: 1, agreements: {}, matrix: {}, started: true,
  counts: { assessed: 3, included: 1, excluded: 0, awaiting: 2, conflicts_open: 1, excluded_by_reason: [] },
};
const CONFLICT = {
  id: 88, title: "A conflicting paper", reviewer_1_status: "included", reviewer_1_reason: null,
  reviewer_1_code: "R-1", reviewer_1_by_name: null, reviewer_2_status: "excluded",
  reviewer_2_reason: "wrong_outcome", reviewer_2_code: "R-2", reviewer_2_by_name: null,
  final_status: null, final_reason: null,
};

function json(body: unknown) {
  return { ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body),
           headers: new Headers() } as unknown as Response;
}

/** Answers each route of the panel; records every call. */
function api() {
  return vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes("/fulltext/queue")) return json({ reviewer: 1, remaining: 1, articles: [ITEM] });
    if (url.includes("/fulltext/kappa")) return json(KAPPA);
    if (url.includes("/fulltext/conflicts")) return json([CONFLICT]);
    if (url.includes("/fulltext/")) return json({ agreement: null, final_status: null, reason: null });
    if (url.includes("/documents/77")) return json({
      document: { id: 77, title: ITEM.title }, chunks: [
        { chunk_index: 0, content: "Title and abstract", chunk_type: "title_abstract" },
        { chunk_index: 1, content: "Methods. We enrolled poultry workers.", chunk_type: "fulltext_section" }] });
    if (url.includes("/double-blind/kappa")) return json({ ...KAPPA, strata: {}, audit_sample_size: 0 });
    if (url.includes("/double-blind/queue")) return json({ reviewer: 1, remaining: 0, remaining_audit: 0, articles: [] });
    if (url.includes("/double-blind/decisions")) return json({ total: 0, included: 0, excluded: 0, decisions: [] });
    return json([]);
  });
}

function renderIn(lang: "en" | "fr", node: ReactNode) {
  localStorage.setItem("literev-lang", lang);
  const fetchMock = api();
  vi.stubGlobal("fetch", fetchMock);
  render(<LanguageProvider>{node}</LanguageProvider>);
  return fetchMock;
}

/** The POSTs the panel sent: their address and their JSON body. */
const posts = (m: ReturnType<typeof api>) => m.mock.calls
  .map(c => ({ url: String((c as unknown[])[0]), init: (c as unknown[])[1] as RequestInit | undefined }))
  .filter(c => c.init?.method === "POST")
  .map(c => ({ url: c.url, body: c.init?.body ? JSON.parse(String(c.init.body)) : null }));

describe("the full-text queue", () => {
  it("says how to read each record: the text LiteRev holds, open access, DOI, PMC, PubMed", async () => {
    renderIn("en", <FullTextStage scenarioId={SID} reviewerCode="R-1" />);
    await screen.findByText(ITEM.title);
    expect(screen.getByRole("link", { name: FT.openAccess })).toHaveAttribute("href", ITEM.oa_url);
    expect(screen.getByRole("link", { name: FT.doi })).toHaveAttribute("href", "https://doi.org/10.1/abc");
    expect(screen.getByRole("link", { name: FT.pmc })).toHaveAttribute("href", "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC765/");
    expect(screen.getByRole("link", { name: FT.pubmed })).toHaveAttribute("href", "https://pubmed.ncbi.nlm.nih.gov/123/");
    fireEvent.click(screen.getByRole("button", { name: FT.readHeld }));
    expect(await screen.findByText("Methods. We enrolled poultry workers.")).toBeInTheDocument();
    expect(screen.queryByText("Title and abstract")).not.toBeInTheDocument();
  });

  it("includes in one click, and excludes only with a reason ('other' with its text)", async () => {
    const m = renderIn("en", <FullTextStage scenarioId={SID} reviewerCode="R-1" />);
    await screen.findByText(ITEM.title);
    fireEvent.click(screen.getByRole("button", { name: FT.include }));
    await waitFor(() => expect(posts(m)).toHaveLength(1));
    expect(posts(m)[0]).toEqual({ url: expect.stringContaining(`/user-scenarios/${SID}/double-blind/fulltext/decision`),
                                  body: expect.objectContaining({ article_id: 77, status: "included", reviewer_code: "R-1" }) });
    fireEvent.click(await screen.findByRole("button", { name: FT.exclude }));
    const confirm = screen.getByRole("button", { name: FT.confirmExclude });
    expect(confirm).toBeDisabled();
    fireEvent.change(screen.getByRole("combobox", { name: FT.reasonLabel }), { target: { value: "other" } });
    expect(confirm).toBeDisabled();
    fireEvent.change(screen.getByRole("textbox", { name: FT.otherText }), { target: { value: "a letter" } });
    fireEvent.click(confirm);
    await waitFor(() => expect(posts(m)).toHaveLength(2));
    expect(posts(m)[1].body).toEqual(expect.objectContaining({
      article_id: 77, status: "excluded", reason: "other", reason_text: "a letter" }));
  });

  it("arbitrates a conflict, an exclusion with its reason", async () => {
    const m = renderIn("en", <FullTextStage scenarioId={SID} reviewerCode="R-1" />);
    await screen.findByText(CONFLICT.title);
    expect(screen.getByText(FT.conflictsTitle.replace("{n}", "1"))).toBeInTheDocument();
    expect(screen.getByText(/Wrong outcome/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: FT.excludeArbitration }));
    fireEvent.change(screen.getByRole("combobox", { name: FT.reasonLabel }), { target: { value: "wrong_design" } });
    fireEvent.click(screen.getByRole("button", { name: FT.confirmExclude }));
    await waitFor(() => expect(posts(m)).toHaveLength(1));
    const url = posts(m)[0].url;
    expect(url).toContain("/double-blind/fulltext/resolve?");
    expect(url).toContain("article_id=88");
    expect(url).toContain("final_status=excluded");
    expect(url).toContain("reason=wrong_design");
  });

  it("asks for a reviewer code before it shows a queue", async () => {
    renderIn("en", <FullTextStage scenarioId={SID} reviewerCode="" />);
    expect(await screen.findByText(FT.enterCodeFirst)).toBeInTheDocument();
  });
});

describe("a review screened by one reviewer", () => {
  const DECIDED = { id: 90, title: "A paper already read", year: 2023, final_status: "excluded",
                    final_reason: "wrong_design", final_notes: "A letter", final_at: null, final_by_name: null };
  const renderAlone = () => {
    localStorage.setItem("literev-lang", "en");
    const base = api();
    const m = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/fulltext/queue")) {
        return json({ reviewer: null, remaining: 1, articles: [ITEM], one_reviewer: true, decided: [DECIDED] });
      }
      if (url.includes("/fulltext/kappa")) return json({ ...KAPPA, conflicts: 0, one_reviewer: true });
      if (url.includes("/fulltext/conflicts")) return json([]);
      return base(input);
    });
    vi.stubGlobal("fetch", m);
    const onDecided = vi.fn();
    render(<LanguageProvider><FullTextStage scenarioId={SID} reviewerCode="" onDecided={onDecided} /></LanguageProvider>);
    return { m, onDecided };
  };

  it("needs no code: the decision and its note are sent, and the page is told", async () => {
    const { m, onDecided } = renderAlone();
    await screen.findByText(ITEM.title);
    expect(screen.queryByText(FT.enterCodeFirst)).not.toBeInTheDocument();
    expect(screen.queryByText(FT.kappaTitle)).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole("textbox", { name: FT.note }), { target: { value: "Good cohort" } });
    fireEvent.click(screen.getByRole("button", { name: FT.include }));
    await waitFor(() => expect(posts(m)).toHaveLength(1));
    expect(posts(m)[0].body).toEqual({ article_id: 77, status: "included", notes: "Good cohort" });
    await waitFor(() => expect(onDecided).toHaveBeenCalled());
  });

  it("lists the decisions taken, to withdraw or to correct", async () => {
    const { m } = renderAlone();
    const list = within(await screen.findByTestId("fulltext-decided"));
    expect(list.getByText(DECIDED.title)).toBeInTheDocument();
    fireEvent.click(list.getByRole("button", { name: FT.undo }));
    await waitFor(() => expect(posts(m)).toHaveLength(1));
    expect(posts(m)[0].body).toEqual({ article_id: 90, status: "undecided" });
    fireEvent.click(list.getByRole("button", { name: FT.correct }));
    fireEvent.click(list.getByRole("button", { name: FT.include }));
    await waitFor(() => expect(posts(m)).toHaveLength(2));
    expect(posts(m)[1].body).toEqual({ article_id: 90, status: "included", notes: "A letter" });
  });
});

describe("the Double-blind sub-tab", () => {
  it("switches between the title-and-abstract stage and the full-text stage", async () => {
    localStorage.setItem(`literev_reviewer_code:${SID}`, "R-1");
    localStorage.setItem(`literev_reviewer_role:${SID}`, "1");
    renderIn("fr", <DoubleBlindSection scenarioId={SID} />);
    const stages = await screen.findByRole("group", { name: fr.scenarioDetail.fullText.stageSwitch });
    const full = within(stages).getByRole("button", { name: fr.scenarioDetail.fullText.stageFullText });
    expect(full).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(full);
    expect(full).toHaveAttribute("aria-pressed", "true");
    expect(await screen.findByText(fr.scenarioDetail.fullText.intro)).toBeInTheDocument();
  });
});

describe("the PRISMA card of the full-text stage", () => {
  it("is absent until the stage has a vote", () => {
    renderIn("en", <PrismaFullTextCard eligibility={{ fulltext_stage: false, eligibility_assessed: false }} />);
    expect(screen.queryByText(en.scenarioDetail.prisma.fullTextStage)).not.toBeInTheDocument();
  });

  it("reports sought, not retrieved, assessed, excluded with reasons, included and awaiting, in the page's language", () => {
    renderIn("fr", <PrismaFullTextCard eligibility={{ fulltext_stage: true, reports_sought: 5,
      reports_not_retrieved: 1, fulltext_assessed: 3, fulltext_excluded: 2, fulltext_included: 1,
      fulltext_awaiting: 1, fulltext_excluded_by_reason: [{ reason: "wrong_population", articles: 1 },
                                                         { reason: "other", articles: 1 }] }} />);
    const P = fr.scenarioDetail.prisma;
    expect(screen.getByText(P.fullTextStage)).toBeInTheDocument();
    // "Full text not available" is a report not retrieved, on its own line, never an exclusion.
    expect(screen.getByText(P.fullTextNotRetrieved)).toBeInTheDocument();
    expect(screen.getByText(P.fullTextAssessed)).toBeInTheDocument();
    expect(screen.getByText(P.fullTextReasons)).toBeInTheDocument();
    expect(screen.getByText(fr.scenarioDetail.fullText.reasons.wrong_population)).toBeInTheDocument();
    expect(screen.getByText(fr.scenarioDetail.fullText.reasons.other)).toBeInTheDocument();
    expect(screen.getByText(P.fullTextAwaiting)).toBeInTheDocument();
  });
});
