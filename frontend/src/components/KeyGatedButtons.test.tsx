import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { forgetKeyAccess, primeKeyAccess, type KeyRole } from "../lib/access";
import { predictiveStepsNote } from "../lib/predictiveSteps";
import type { PredictiveSteps } from "../lib/api";
import { AccessKeyButton } from "./AccessKeyButton";
import { AlertsSection } from "./scenario/AlertsSection";
import { EnrichmentSection } from "./scenario/EnrichmentSection";

// The buttons follow what the key can do (lib/access.ts): the master key's actions on the whole
// server show for the master key only, a user key writes on its own scenario, a read-only key
// is shown nothing that writes. They all asked `hasApiKey()`, always true inside the app.

function answer(body: unknown) {
  return { ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body),
    headers: new Headers() } as unknown as Response;
}

function wrap(ui: React.ReactNode) {
  localStorage.setItem("literev-lang", "en");
  return render(<LanguageProvider>{ui}</LanguageProvider>);
}

beforeEach(() => {
  forgetKeyAccess();
  vi.stubGlobal("fetch", vi.fn(async () => answer({})));
});

const A = en.scenarioDetail.alerts;

describe("the header's key button", () => {
  it.each([
    ["master", en.header.masterKey],
    ["user", en.header.adminKeyActive],
    ["read_only", en.header.readOnly],
  ] as [KeyRole, string][])("names a %s key", (role, label) => {
    primeKeyAccess(role);
    wrap(<AccessKeyButton onRemove={() => undefined} />);
    expect(screen.getByRole("button", { name: label })).toBeInTheDocument();
  });

  it("can show its read-only label now: it could never, it meant 'no key'", () => {
    primeKeyAccess("read_only");
    wrap(<AccessKeyButton onRemove={() => undefined} />);
    expect(screen.getByRole("button")).toHaveAttribute("title", en.header.readOnlyTooltip);
  });
});

describe("the alerts tab", () => {
  it("offers the living review's run to the master key only", () => {
    primeKeyAccess("master");
    wrap(<AlertsSection scenarioId="usr-abc" />);
    expect(screen.getByRole("button", { name: A.simulateDryRun })).toBeInTheDocument();
    expect(screen.queryByText(A.dryRunMasterOnly)).toBeNull();
  });

  it("tells a user key the run is the master's, and lets it subscribe to its own scenario", () => {
    primeKeyAccess("user");
    wrap(<AlertsSection scenarioId="usr-abc" />);
    expect(screen.queryByRole("button", { name: A.simulateDryRun })).toBeNull();
    expect(screen.getByText(A.dryRunMasterOnly)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: A.subscribeButton })).toBeInTheDocument();
  });

  it("shows a read-only key nothing that writes", () => {
    primeKeyAccess("read_only");
    wrap(<AlertsSection scenarioId="usr-abc" />);
    expect(screen.queryByRole("button", { name: A.subscribeButton })).toBeNull();
    expect(screen.queryByRole("button", { name: A.unsubscribeButton })).toBeNull();
    expect(screen.queryByRole("button", { name: A.simulateDryRun })).toBeNull();
    expect(screen.getByText(A.readOnlyNote)).toBeInTheDocument();
  });
});

describe("the enrichment batches", () => {
  const E = en.scenarioDetail.enrichment;
  const launch = () => screen.queryAllByRole("button", { name: /^Run \(/ });

  it("are started by the master key", async () => {
    primeKeyAccess("master");
    wrap(<EnrichmentSection scenarioId="usr-abc" />);
    expect(launch().length).toBe(3);
    expect(screen.queryByText(E.masterOnly)).toBeNull();
  });

  it("are the master's: a user key reads the coverage and is told why there is no button", () => {
    primeKeyAccess("user");
    wrap(<EnrichmentSection scenarioId="usr-abc" />);
    expect(launch()).toHaveLength(0);
    expect(screen.getByText(E.masterOnly)).toBeInTheDocument();
  });
});

describe("the switch of a review to predictive", () => {
  const P = en.scenarioDetail.page.predictiveSteps;
  const t = (key: string) => key.split(".").reduce<unknown>(
    (node, part) => (node as Record<string, unknown>)?.[part], en) as string;
  const steps = (status: PredictiveSteps["status"], reason: string | null = null): PredictiveSteps =>
    ({ status, variables: null, actions: null, reason });

  it("says what became of the variables and the actions, never nothing", () => {
    expect(predictiveStepsNote(steps("started"), t)).toBe(P.started);
    expect(predictiveStepsNote(steps("present"), t)).toBe(P.present);
    expect(predictiveStepsNote(steps("in_pipeline"), t)).toBe(P.inPipeline);
    expect(predictiveStepsNote(steps("waiting", "threshold"), t)).toBe(P.waiting);
    expect(predictiveStepsNote(steps("empty"), t)).toBe(P.empty);
    expect(predictiveStepsNote(steps("error", "db down"), t)).toBe(P.notStarted.replace("{reason}", "db down"));
    expect(predictiveStepsNote(steps("not_started"), t)).toBe(P.notStarted.replace("{reason}", "").trim());
    expect(predictiveStepsNote(undefined, t)).toBeNull();
  });
});
