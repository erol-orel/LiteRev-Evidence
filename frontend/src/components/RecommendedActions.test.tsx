import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RecommendedActions } from "./RecommendedActions";
import { LanguageProvider } from "../i18n/LanguageProvider";
import type { GesicaScenario } from "../lib/api";

// Switching the interface language regenerated the recommended actions of every
// expanded card, the ones out of the screen included: one paid generation per card
// (audit A9-09). Only the card in view reads; the others read when they scroll in.

const SCENARIO = { id: "usr-abc", recommendedActions: [] } as unknown as GesicaScenario;

/** A controllable IntersectionObserver: the test decides when the card is in view. */
class FakeObserver {
  static instances: FakeObserver[] = [];
  callback: IntersectionObserverCallback;
  observed: Element[] = [];
  constructor(cb: IntersectionObserverCallback) { this.callback = cb; FakeObserver.instances.push(this); }
  observe(el: Element) { this.observed.push(el); }
  disconnect() { this.observed = []; }
  unobserve() {}
  takeRecords() { return []; }
  show(isIntersecting: boolean) {
    this.callback([{ isIntersecting } as IntersectionObserverEntry], this as unknown as IntersectionObserver);
  }
}

function answer(body: unknown) {
  return { ok: true, status: 200, json: async () => body } as unknown as Response;
}

function show() {
  localStorage.setItem("literev-lang", "en");
  return render(
    <LanguageProvider>
      <RecommendedActions scenario={SCENARIO} isUser />
    </LanguageProvider>,
  );
}

beforeEach(() => {
  FakeObserver.instances = [];
  vi.stubGlobal("IntersectionObserver", FakeObserver);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("RecommendedActions", () => {
  it("reads nothing while the card is out of the screen, and reads once it is in view", async () => {
    const fetchMock = vi.fn().mockResolvedValue(answer({ status: "ready", actions: ["Test wastewater weekly"] }));
    vi.stubGlobal("fetch", fetchMock);
    show();
    expect(screen.getByTestId("recommended-actions-anchor")).toBeInTheDocument();
    expect(FakeObserver.instances).toHaveLength(1);
    expect(fetchMock).not.toHaveBeenCalled();                  // out of view: no read, no generation

    act(() => FakeObserver.instances[0].show(true));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(String(fetchMock.mock.calls[0][0])).toBe("/api/scenarios/usr-abc/recommended-actions?lang=en");
    expect(await screen.findByText("Test wastewater weekly")).toBeInTheDocument();
  });

  it("without an IntersectionObserver every card is taken to be in view, as before", async () => {
    vi.stubGlobal("IntersectionObserver", undefined);
    const fetchMock = vi.fn().mockResolvedValue(answer({ status: "ready", actions: ["Report RSV peaks"] }));
    vi.stubGlobal("fetch", fetchMock);
    show();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(await screen.findByText("Report RSV peaks")).toBeInTheDocument();
  });
});
