import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ArticleSimilarityGraph } from "./ArticleSimilarityGraph";
import { LanguageProvider } from "../../../i18n/LanguageProvider";
import { en } from "../../../i18n/locales/en";
import { fr } from "../../../i18n/locales/fr";

// The similarity graph (audit of 5 November 2026): the slider never takes the graph off the
// screen and reads once the hand stops, the counts say what is drawn of what, a node is
// reached with the keyboard and leads to the article and its screening.

const SID = "usr-graph-0001";
const G = en.scenarioDetail.knowledgeGraph;

function answer(body: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300, status, json: async () => body,
    text: async () => JSON.stringify(body), headers: new Headers(),
  } as unknown as Response;
}

function graph(k: number) {
  return {
    version: 2, scenario_id: SID, k, k_max: 15, min_similarity: 0, layout: "force",
    n_nodes: 3, n_edges: k > 1 ? 3 : 2, n_clusters: 1, n_total: 5, n_relevant: 7, n_not_drawable: 2,
    n_included_not_drawable: 1, n_capped: 2, max_nodes: 400, n_ungrouped: 1, hubs: [2, 1, 3],
    groups: { source: "clustering", stale: false, built_at: "2026-11-06T08:00:00" },
    nodes: [
      { id: 1, title: "Aedes larvae in urban drains", year: 2021, journal: "J", design: "cohort", quality: 0.5,
        cluster: 0, degree: 2, strength: 1.4, x: 0.1, y: 0.2, doi: "10.1000/abc", pmid: "31234567",
        screening_status: null },
      { id: 2, title: "Dengue serology in schools", year: null, journal: null, design: "cross_sectional",
        quality: 0, cluster: 0, degree: 2, strength: 1.5, x: 0.5, y: 0.5, doi: null, pmid: null,
        screening_status: "included" },
      { id: 3, title: "Vector control trial", year: 2019, journal: "K", design: "rct", quality: 0.8,
        cluster: -1, degree: k > 1 ? 2 : 1, strength: 0.7, x: 0.9, y: 0.8, doi: null, pmid: null,
        screening_status: null },
    ],
    edges: [
      { source: 1, target: 2, weight: 0.8 },
      { source: 2, target: 3, weight: 0.7 },
      ...(k > 1 ? [{ source: 1, target: 3, weight: 0.6 }] : []),
    ],
    clusters: [{ id: 0, size: 2, name: "Cluster 1", label: "aedes, dengue", years: [2021], designs: ["cohort"], top_articles: [] }],
  };
}

function inLang(lang: "en" | "fr", node: React.ReactNode) {
  localStorage.setItem("literev-lang", lang);
  return <LanguageProvider>{node}</LanguageProvider>;
}

const reads = (fetchMock: ReturnType<typeof vi.fn>) =>
  fetchMock.mock.calls.map((c) => String(c[0])).filter((u) => u.includes("/knowledge-graph"));

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("the article similarity graph", () => {
  it("says what it draws of what, from the server's numbers", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer(graph(5))));
    render(inLang("en", <ArticleSimilarityGraph scenarioId={SID} />));
    await screen.findByText(/3 of the 7 relevant articles drawn/);
    expect(screen.getByText(/2 others are not/)).toBeInTheDocument();
    expect(screen.getByText(/2 relevant articles without an abstract or an embedding are not drawn, 1 of them/)).toBeInTheDocument();
    expect(screen.getByText("3 of 7")).toBeInTheDocument();
    expect(screen.getByText(G.noGroup)).toBeInTheDocument();
  });

  it("keeps the graph on screen while the slider moves, and reads once the hand stops", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const k = Number(new URL(String(input), "http://x").searchParams.get("k") ?? 5);
      return answer(graph(k));
    });
    vi.stubGlobal("fetch", fetchMock);
    const view = render(inLang("en", <ArticleSimilarityGraph scenarioId={SID} />));
    const drawing = () => Array.from(view.container.querySelectorAll("svg"))
      .find((s) => s.getAttribute("viewBox") === "0 0 700 500") ?? null;
    await waitFor(() => expect(drawing()).not.toBeNull());
    expect(reads(fetchMock)).toHaveLength(1);
    const slider = screen.getByRole("slider", { name: new RegExp(G.linksPerArticle) });
    for (const v of ["6", "7", "1"]) fireEvent.change(slider, { target: { value: v } });
    expect(drawing()).not.toBeNull();
    await waitFor(() => expect(reads(fetchMock)).toHaveLength(2), { timeout: 2000 });
    expect(reads(fetchMock)[1]).toContain("k=1");
    expect(drawing()).not.toBeNull();
  });

  it("reaches a node with the keyboard and leads to the article and its screening", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) =>
      String(input).includes("/screen") && init?.method === "POST"
        ? answer({ id: 1, status: "included", updated: true })
        : answer(graph(5)));
    vi.stubGlobal("fetch", fetchMock);
    render(inLang("en", <ArticleSimilarityGraph scenarioId={SID} />));
    const node = await screen.findByRole("button", { name: "Aedes larvae in urban drains (2021)" });
    node.focus();
    fireEvent.keyDown(node, { key: "Enter" });
    const doi = await screen.findByRole("link", { name: G.doi });
    expect(doi).toHaveAttribute("href", "https://doi.org/10.1000/abc");
    expect(screen.getByRole("link", { name: G.pubmed })).toHaveAttribute("href", "https://pubmed.ncbi.nlm.nih.gov/31234567/");
    const neighbours = screen.getByText(G.neighbours).parentElement as HTMLElement;
    expect(within(neighbours).getByText("Dengue serology in schools")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: G.exclude })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: G.include }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([u, i]) =>
      String(u).includes(`/user-scenarios/${SID}/articles/1/screen?status=included`) && i?.method === "POST")).toBe(true));
    await waitFor(() => expect(screen.getByRole("button", { name: G.include })).toHaveAttribute("aria-pressed", "true"));
    fireEvent.keyDown(node, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("link", { name: G.doi })).not.toBeInTheDocument());
  });

  it("writes a missing year in the interface's language", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer(graph(5))));
    render(inLang("fr", <ArticleSimilarityGraph scenarioId={SID} />));
    const node = await screen.findByRole("button", { name: "Dengue serology in schools" });
    fireEvent.click(node);
    const year = await screen.findByText(fr.scenarioDetail.knowledgeGraph.year);
    expect(year.parentElement).toHaveTextContent(fr.scenarioDetail.knowledgeGraph.notAvailable);
    expect(year.parentElement).not.toHaveTextContent("N/A");
  });
});
