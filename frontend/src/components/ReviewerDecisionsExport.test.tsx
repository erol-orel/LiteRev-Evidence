import type { ReactNode } from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { RelevantExportMenu } from "./scenario/review/CorpusSection";
import { ReviewerDecisionsExport } from "./scenario/review/DoubleBlindSection";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";

// Each reviewer's decisions leave as one file for the review's public deposit
// (api/screening_export.py): from the corpus "Export…" menu and from the Double-blind sub-tab,
// with the line that says the reviewers are coded and the abstracts left out.

const SID = "usr-decisions-0001";
const ROUTE = `/user-scenarios/${SID}/screening-decisions/export`;

function fileAnswer() {
  return {
    ok: true, status: 200, blob: async () => new Blob(["id"]),
    headers: new Headers({ "Content-Disposition": 'attachment; filename="d_screening-decisions_1.csv"' }),
  } as unknown as Response;
}

/** The object URL a download makes, which jsdom does not implement. */
class FileURL extends URL {
  static createObjectURL = () => "blob:decisions";
  static revokeObjectURL = () => {};
}

function renderIn(lang: "en" | "fr", node: ReactNode) {
  localStorage.setItem("literev-lang", lang);
  const fetchMock = vi.fn(async () => fileAnswer());
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("URL", FileURL);
  render(<LanguageProvider>{node}</LanguageProvider>);
  return fetchMock;
}

describe("the corpus Export menu", () => {
  it("offers each reviewer's decisions under the line that says what the file is", () => {
    renderIn("en", <RelevantExportMenu scenarioId={SID} />);
    const D = en.scenarioDetail.decisionsExport;
    const group = screen.getByRole("group", { name: D.note });
    expect(within(group).getByRole("option", { name: D.csv })).toBeInTheDocument();
    expect(within(group).getByRole("option", { name: D.xlsx })).toBeInTheDocument();
  });

  it("downloads the coded file from the decisions route, with the key", async () => {
    const fetchMock = renderIn("en", <RelevantExportMenu scenarioId={SID} />);
    fireEvent.change(screen.getByRole("combobox", { name: en.scenarioDetail.corpus.exportRelevant }),
      { target: { value: "extra:screening-decisions-xlsx" } });
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const url = String((fetchMock.mock.calls[0] as unknown[])[0]);
    expect(url).toContain(`${ROUTE}?format=xlsx`);
    expect(url).not.toContain("reviewers=names");
  });

  it("speaks French on a French page", () => {
    renderIn("fr", <RelevantExportMenu scenarioId={SID} />);
    const group = screen.getByRole("group", { name: fr.scenarioDetail.decisionsExport.note });
    expect(within(group).getByRole("option", { name: fr.scenarioDetail.decisionsExport.csv })).toBeInTheDocument();
  });
});

describe("the Double-blind sub-tab", () => {
  it("links both formats to the decisions route and says the reviewers are coded", () => {
    renderIn("en", <ReviewerDecisionsExport scenarioId={SID} />);
    expect(screen.getByText(en.scenarioDetail.decisionsExport.title)).toBeInTheDocument();
    expect(screen.getByText(en.scenarioDetail.decisionsExport.note)).toBeInTheDocument();
    for (const f of ["csv", "xlsx"] as const) {
      const link = screen.getByRole("link", { name: en.scenarioDetail.corpus.exportFormats[f] });
      expect(link.getAttribute("href")).toContain(`${ROUTE}?format=${f}`);
    }
  });
});
