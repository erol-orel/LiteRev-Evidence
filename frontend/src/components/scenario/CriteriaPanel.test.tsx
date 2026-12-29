import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { LanguageProvider } from "../../i18n/LanguageProvider";
import { en } from "../../i18n/locales/en";
import type { Eligibility } from "../../lib/eligibility";

// The criteria the wizard asked are shown at step 1, and corrected there.
const api = vi.hoisted(() => ({ patchUserScenario: vi.fn() }));
const access = vi.hoisted(() => ({ write: true }));
vi.mock("../../lib/api", async (importOriginal) => ({ ...(await importOriginal<typeof import("../../lib/api")>()), ...api }));
vi.mock("../../lib/access", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../lib/access")>()), useCanWrite: () => access.write,
}));
import { CriteriaPanel } from "./CriteriaPanel";

const C = en.scenarioDetail.criteria;
const SAVED: Eligibility = { year_min: 2015, year_max: null, languages: ["en"], study_designs: ["rct"] };
const show = (saved: Eligibility | null = SAVED) =>
  render(<LanguageProvider><CriteriaPanel scenarioId="usr-1" saved={saved} /></LanguageProvider>);

beforeEach(() => { localStorage.setItem("literev.lang", "en"); access.write = true; api.patchUserScenario.mockReset().mockResolvedValue({}); });
afterEach(() => localStorage.clear());

it("shows the criteria, saves a correction, and says what it changes", async () => {
  show();
  expect(screen.getByText("since 2015")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: C.edit }));
  fireEvent.click(screen.getByLabelText(en.newReview.designs.cohort));
  fireEvent.click(screen.getByRole("button", { name: C.save }));
  expect(await screen.findByText(C.saved)).toBeInTheDocument();
  expect(api.patchUserScenario).toHaveBeenCalledWith("usr-1", { eligibility: { ...SAVED, study_designs: ["rct", "cohort"] } });
  // Another period also moves the next search.
  fireEvent.click(screen.getByRole("button", { name: C.edit }));
  fireEvent.change(screen.getByLabelText(en.newReview.yearTo), { target: { value: "2020" } });
  fireEvent.click(screen.getByRole("button", { name: C.save }));
  expect(await screen.findByText(C.savedPeriod)).toBeInTheDocument();
  expect(screen.getByText("from 2015 to 2020")).toBeInTheDocument();
});

it("keeps what was typed and says why when the server refuses", async () => {
  api.patchUserScenario.mockRejectedValue(new Error("no room"));
  show(null);
  fireEvent.click(screen.getByRole("button", { name: C.edit }));
  fireEvent.click(screen.getByLabelText(en.newReview.languages.fr));
  fireEvent.click(screen.getByRole("button", { name: C.save }));
  expect(await screen.findByRole("alert")).toHaveTextContent("no room");
  expect(screen.getByLabelText(en.newReview.languages.fr)).toBeChecked();
});

it("only shows them to a key that reads", async () => {
  access.write = false;
  show(null);
  await waitFor(() => expect(screen.getByText(en.newReview.anyDesign)).toBeInTheDocument());
  expect(screen.queryByRole("button", { name: C.edit })).not.toBeInTheDocument();
});
