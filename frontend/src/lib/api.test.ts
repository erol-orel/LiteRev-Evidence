import { afterEach, describe, expect, it, vi } from "vitest";
import {
  ACCESS_KEY_REFUSED_EVENT,
  acceptInvitation,
  replaceCorpusPage,
  askScenarioRagStreamFiltered,
  clearApiKey,
  errorText,
  exportArticleIds,
  exportConceptArticles,
  exportRelevantArticles,
  exportScenarioCorpus,
  fetchScenarioQuestionsUpTo,
  fetchUnmappedLabelsUpTo,
  startEnrichmentBatch,
  fetchConceptGraph,
  fetchExtractionStatus,
  fetchScenarioCorpus,
  fetchScenarioDetail,
  fetchScenarioOutputs,
  fetchSearchLimits,
  fetchThresholdCurve,
  fetchUserScenarios,
  getYearBounds,
  applyScenarioSubset,
  previewScenarioSubset,
  getApiKey,
  hasApiKey,
  httpMessage,
  patchScenarioSettings,
  patchUserScenario,
  populateUserScenario,
  safeFetch,
  setApiKey,
  startUserScenarioPipeline,
  triggerLivingReview,
  extractEpidemicParameters,
  type ScenarioCorpus,
} from "./api";
import { en } from "../i18n/locales/en";

/** A minimal Response stand-in: only what the client reads. */
function reply(status: number, body: unknown = {}, headers: Record<string, string> = {}): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: (name: string) => headers[name] ?? null },
    json: async () => body,
    text: async () => JSON.stringify(body),
  } as unknown as Response;
}

function stubFetch(...responses: Response[]) {
  const fetchMock = vi.fn();
  for (const r of responses) fetchMock.mockResolvedValueOnce(r);
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  vi.useRealTimers();
});

describe("safeFetch", () => {
  it("returns a successful response without retrying", async () => {
    const fetchMock = stubFetch(reply(200, { ok: true }));
    const r = await safeFetch("/api/health");
    expect(r.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("retries a 429 with a back-off, for any method", async () => {
    vi.useFakeTimers();
    const fetchMock = stubFetch(reply(429), reply(200));
    const pending = safeFetch("/api/x", { method: "POST" });
    await vi.runAllTimersAsync();
    expect((await pending).status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("retries a 503 only for idempotent requests", async () => {
    vi.useFakeTimers();
    const getMock = stubFetch(reply(503), reply(200));
    const pendingGet = safeFetch("/api/x");
    await vi.runAllTimersAsync();
    expect((await pendingGet).status).toBe(200);
    expect(getMock).toHaveBeenCalledTimes(2);

    const postMock = stubFetch(reply(503), reply(200));
    const r = await safeFetch("/api/x", { method: "POST" });
    expect(r.status).toBe(503);
    expect(postMock).toHaveBeenCalledTimes(1);
  });

  it("gives up after the configured number of retries", async () => {
    vi.useFakeTimers();
    const fetchMock = stubFetch(reply(502), reply(502), reply(502), reply(200));
    const pending = safeFetch("/api/x", undefined, { retries: 2 });
    await vi.runAllTimersAsync();
    expect((await pending).status).toBe(502);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("does not retry a client error", async () => {
    const fetchMock = stubFetch(reply(404), reply(200));
    expect((await safeFetch("/api/x")).status).toBe(404);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  // The API wrote its refusals in French whatever the toggle said: it now answers in the
  // language each call names (api/messages.py).
  it("names the interface's language on every call to the API, and to no other site", async () => {
    const fetchMock = stubFetch(reply(200), reply(200), reply(200), reply(200));
    localStorage.setItem("literev-lang", "fr");
    await safeFetch("/api/user-scenarios");
    expect((fetchMock.mock.calls[0][1] as RequestInit).headers).toEqual({ "X-LiteRev-Lang": "fr" });
    localStorage.setItem("literev-lang", "en");
    await safeFetch("/api/user-scenarios", { headers: new Headers({ Accept: "text/csv" }) });
    const sent = (fetchMock.mock.calls[1][1] as RequestInit).headers as Headers;
    expect(sent.get("X-LiteRev-Lang")).toBe("en");
    expect(sent.get("Accept")).toBe("text/csv");
    // A call that names its own language keeps it; a third-party URL gets nothing added.
    await safeFetch("/api/x", { headers: { "x-literev-lang": "fr" } });
    expect((fetchMock.mock.calls[2][1] as RequestInit).headers).toEqual({ "x-literev-lang": "fr" });
    await safeFetch("https://example.org/data.json");
    expect((fetchMock.mock.calls[3][1] as RequestInit | undefined)?.headers).toBeUndefined();
    localStorage.removeItem("literev-lang");
  });
});

/** A streamed SSE response, delivered in the pieces given (so a line can straddle two). */
function sseReply(pieces: string[]): Response {
  const encoder = new TextEncoder();
  let i = 0;
  return {
    ok: true,
    status: 200,
    headers: { get: () => null },
    body: {
      getReader: () => ({
        read: async () => (i < pieces.length
          ? { done: false, value: encoder.encode(pieces[i++]) }
          : { done: true, value: undefined }),
      }),
    },
  } as unknown as Response;
}

describe("the assistant stream", () => {
  it("reports a cut answer before it is done, and lets the server choose top_k", async () => {
    const fetchMock = stubFetch(sseReply([
      'event: meta\ndata: {"papers_used": 40, "papers_with_fulltext": 3, "threshold": 0.45}\n\n',
      'data: {"token": "An answer that "}\n\ndata: {"tok',
      'en": "stops mid"}\n\n',
      'event: cut\ndata: {"cut": true, "reason": "length", "max_tokens": 3000}\n\n',
      "event: done\ndata: {}\n\n",
    ]));
    const order: string[] = [];
    let text = "";
    await new Promise<void>((resolve, reject) => {
      askScenarioRagStreamFiltered("usr-abc", "What did the studies find?", {
        onSources: () => order.push("sources"),
        onMeta: () => order.push("meta"),
        onToken: (t) => { text += t; },
        onCut: () => order.push("cut"),
        onDone: () => { order.push("done"); resolve(); },
        onError: (e) => reject(new Error(e)),
      });
    });
    expect(text).toBe("An answer that stops mid");
    expect(order).toEqual(["meta", "cut", "done"]);
    const body = JSON.parse(String((fetchMock.mock.calls[0][1] as RequestInit).body));
    expect(body).not.toHaveProperty("top_k");
    expect(body.scenario_id).toBe("usr-abc");
  });

  it("ends a declined answer on its error, never on done, so the partial is not archived", async () => {
    localStorage.setItem("literev-lang", "en");
    stubFetch(sseReply([
      'data: {"token": "Les mutations "}\n\n',
      'data: {"token": "PB2"}\n\n',
      'event: error\ndata: {"error": "declined"}\n\n',
    ]));
    const order: string[] = [];
    let text = "";
    await new Promise<void>((resolve) => {
      askScenarioRagStreamFiltered("usr-abc", "Q?", {
        onSources: () => {}, onToken: (t) => { text += t; },
        onDone: () => { order.push("done"); resolve(); },
        onError: (e) => { order.push(`error:${e}`); setTimeout(resolve, 20); },
      });
    });
    expect(text).toBe("Les mutations PB2");
    expect(order).toEqual([`error:${en.errors.assistantDeclined}`]);
  });

  it("does not report a cut for a complete answer", async () => {
    stubFetch(sseReply(['data: {"token": "Whole."}\n\n', "event: done\ndata: {}\n\n"]));
    let cut = false;
    await new Promise<void>((resolve, reject) => {
      askScenarioRagStreamFiltered("usr-abc", "Q?", {
        onSources: () => {}, onToken: () => {}, onCut: () => { cut = true; },
        onDone: () => resolve(), onError: (e) => reject(new Error(e)),
      });
    });
    expect(cut).toBe(false);
  });
});

describe("httpMessage", () => {
  it("maps the status to a message in the interface language", () => {
    localStorage.setItem("literev-lang", "en");
    expect(httpMessage(429)).toBe(en.errors.tooManyRequests);
    expect(httpMessage(401)).toBe(en.errors.unauthorized);
    expect(httpMessage(403)).toBe(en.errors.unauthorized);
    expect(httpMessage(404)).toBe(en.errors.notFound);
    expect(httpMessage(503)).toBe(en.errors.serviceUnavailable);
    expect(httpMessage(500)).toBe(en.errors.serverError);
    expect(httpMessage(418)).toBe(`${en.errors.genericPrefix} 418.`);
  });
});

describe("API key storage", () => {
  it("prefers the session key, persists on request and clears both", () => {
    expect(hasApiKey()).toBe(false);
    setApiKey("  persisted  ");
    expect(localStorage.getItem("api_key")).toBe("persisted");
    setApiKey("session-only", false);
    expect(sessionStorage.getItem("api_key")).toBe("session-only");
    expect(getApiKey()).toBe("session-only");
    clearApiKey();
    expect(getApiKey()).toBe("");
    setApiKey("   ");                                              // blank = remove
    expect(hasApiKey()).toBe(false);
  });

  it("a new key replaces the stored one wherever it was kept", () => {
    setApiKey("old-session-key", false);
    setApiKey("new-key");                                           // "remember" ticked
    expect(getApiKey()).toBe("new-key");
    expect(sessionStorage.getItem("api_key")).toBeNull();
    setApiKey("newer-session-key", false);
    expect(localStorage.getItem("api_key")).toBeNull();
    expect(getApiKey()).toBe("newer-session-key");
    clearApiKey();
  });
});

describe("a 401 asks for a key only when one was sent", () => {
  it("says the key was refused on a call that sent one, not on a keyless call", async () => {
    const heard = vi.fn();
    globalThis.addEventListener(ACCESS_KEY_REFUSED_EVENT, heard);
    try {
      clearApiKey();
      stubFetch(reply(401));
      await safeFetch("/api/corpus/year-bounds");
      expect(heard).not.toHaveBeenCalled();
      setApiKey("revoked");
      stubFetch(reply(401));
      await safeFetch("/api/corpus/year-bounds");
      expect(heard).toHaveBeenCalledTimes(1);
    } finally {
      globalThis.removeEventListener(ACCESS_KEY_REFUSED_EVENT, heard);
      clearApiKey();
    }
  });

  it("joining by name sends no key, even with one stored", async () => {
    setApiKey("someone-elses-key");
    const fetchMock = stubFetch(reply(200, { key: "lrk_new" }), reply(200, { key: null }));
    await acceptInvitation("lri_token", { name: "Bea", withKey: false });
    const byName = (fetchMock.mock.calls[0][1] as RequestInit).headers as Record<string, string>;
    expect(Object.keys(byName).map((k) => k.toLowerCase())).not.toContain("x-api-key");
    await acceptInvitation("lri_token", { withKey: true });
    const withKey = (fetchMock.mock.calls[1][1] as RequestInit).headers as Record<string, string>;
    expect(withKey["X-API-Key"]).toBe("someone-elses-key");
    clearApiKey();
  });
});

describe("calls that start server-side work carry the interface language", () => {
  it("passes lang when pinning, starting the pipeline and building the corpus", async () => {
    localStorage.setItem("literev-lang", "en");
    setApiKey("secret");
    const fetchMock = stubFetch(reply(200, {}), reply(200, {}), reply(200, {}));
    await patchUserScenario("usr-abc", { pinned: true });
    await startUserScenarioPipeline("usr-abc", 500);
    await populateUserScenario("usr-abc", { includeLive: true, maxResults: 2000 });
    const urls = fetchMock.mock.calls.map((c) => String(c[0]));
    expect(urls[0]).toBe("/api/user-scenarios/usr-abc?lang=en");
    expect(urls[1]).toBe("/api/user-scenarios/usr-abc/pipeline?max_results=500&lang=en");
    expect(urls[2]).toBe("/api/user-scenarios/usr-abc/populate?max_results=2000&include_live=true&lang=en");
  });

  it("sends no search mode and leaves the per-source cap to the server", async () => {
    localStorage.setItem("literev-lang", "en");
    setApiKey("secret");
    const fetchMock = stubFetch(reply(200, {}), reply(200, {}), reply(200, {}));
    // What the search screen sends: never a cap of its own, and no mode: every search is
    // exhaustive.
    await populateUserScenario("usr-abc", { includeLive: true, excludePreprints: false });
    await populateUserScenario("usr-abc", { includeLive: false });
    // A pipeline started without a cap: the server applies LIVE_MAX_PER_SOURCE, as the
    // search does. The old default sent max_results=100000.
    await startUserScenarioPipeline("usr-abc");
    const urls = fetchMock.mock.calls.map((c) => String(c[0]));
    expect(urls[0]).toBe("/api/user-scenarios/usr-abc/populate?include_live=true&lang=en&exclude_preprints=false");
    expect(urls[1]).toBe("/api/user-scenarios/usr-abc/populate?include_live=false&lang=en");
    expect(urls[2]).toBe("/api/user-scenarios/usr-abc/pipeline?lang=en");
    for (const u of urls) {
      expect(u).not.toContain("max_results");
      expect(u).not.toContain("exhaustive");
    }
  });

  it("reads the server's caps and time budget for the search screen", async () => {
    const fetchMock = stubFetch(reply(200, { per_source: 100000, ranked_per_source: 2000, budget_s: 2700,
                                             cross_encoder_enabled: false }),
                                reply(200, { standard_per_source: 2000, exhaustive_per_source: 20000, ranked_per_source: 2000 }));
    // The cross-encoder's switch comes with them: the search page shows nothing of a rerank
    // while it is off (lib/crossEncoder.ts).
    expect(await fetchSearchLimits()).toEqual({ per_source: 100000, ranked_per_source: 2000, budget_s: 2700,
                                                cross_encoder_enabled: false });
    // An older server's answer: the screen keeps its defaults.
    expect(await fetchSearchLimits()).toBeNull();
    expect(String(fetchMock.mock.calls[0][0])).toBe("/api/search/limits");
  });
});

describe("scenario endpoints", () => {
  it("builds the corpus query string from the options", async () => {
    const fetchMock = stubFetch(reply(200, { articles: [], total: 0 }));
    await fetchScenarioCorpus("usr-abc", { limit: 200, abstractChars: 600, threshold: 0.42, fulltextOnly: true });
    expect(fetchMock.mock.calls[0][0])
      .toBe("/api/user-scenarios/usr-abc/corpus?limit=200&fulltext_only=true&threshold=0.42&abstract_chars=600");
  });

  it("asks for a slim later page only when told to, and never for the first page", async () => {
    // A later page without the flag is answered whole: the server keeps the old answer for
    // a screen loaded before it learned the slim one.
    const fetchMock = stubFetch(reply(200, { articles: [] }), reply(200, { articles: [] }),
                                reply(200, { articles: [] }));
    await fetchScenarioCorpus("usr-abc", { limit: 100, offset: 100, pageOnly: true });
    expect(fetchMock.mock.calls[0][0]).toBe("/api/user-scenarios/usr-abc/corpus?limit=100&offset=100&page_only=true");
    await fetchScenarioCorpus("usr-abc", { limit: 100, offset: 100 });
    expect(fetchMock.mock.calls[1][0]).toBe("/api/user-scenarios/usr-abc/corpus?limit=100&offset=100");
    await fetchScenarioCorpus("usr-abc", { limit: 100, pageOnly: true });
    expect(fetchMock.mock.calls[2][0]).toBe("/api/user-scenarios/usr-abc/corpus?limit=100");
  });

  it("lists the records kept without an abstract on request", async () => {
    const fetchMock = stubFetch(reply(200, { articles: [], total: 0 }), reply(200, { articles: [], total: 0 }));
    await fetchScenarioCorpus("usr-abc", { limit: 100, noAbstract: true });
    expect(fetchMock.mock.calls[0][0]).toBe("/api/user-scenarios/usr-abc/corpus?limit=100&no_abstract=true");
    await fetchScenarioCorpus("usr-abc", { limit: 100, noAbstract: false });
    expect(fetchMock.mock.calls[1][0]).toBe("/api/user-scenarios/usr-abc/corpus?limit=100");
  });

  it("exports the relevant articles as a named file", async () => {
    const body = { ok: true, status: 200, headers: { get: (n: string) => n === "Content-Disposition" ? 'attachment; filename="chik_relevant-articles_12.ris"' : null },
      blob: async () => new Blob(["TY  - JOUR"]), json: async () => ({}), text: async () => "" } as unknown as Response;
    const fetchMock = stubFetch(body);
    const out = await exportRelevantArticles("usr-abc", "ris");
    expect(fetchMock.mock.calls[0][0]).toBe("/api/user-scenarios/usr-abc/relevant/export?format=ris");
    expect(out.filename).toBe("chik_relevant-articles_12.ris");
    expect(await out.blob.text()).toBe("TY  - JOUR");
  });

  it("reads the concept map of a scenario under its prefix", async () => {
    const fetchMock = stubFetch(reply(200, { kind: "concepts", nodes: [] }), reply(200, { kind: "concepts", nodes: [] }));
    await fetchConceptGraph("usr-abc");
    await fetchConceptGraph("influenza-surveillance", true);
    expect(fetchMock.mock.calls[0][0]).toBe("/api/user-scenarios/usr-abc/concept-graph");
    expect(fetchMock.mock.calls[1][0]).toBe("/api/user-scenarios/influenza-surveillance/concept-graph?refresh=true");
  });

  it("routes every scenario to the same base path, whatever its id, with the language", async () => {
    // The built-in scenarios had a /gesica prefix of their own; they were removed on
    // 7 November 2026, and an id without `usr-` is a scenario like any other.
    localStorage.setItem("literev-lang", "en");
    const fetchMock = stubFetch(reply(200, {}), reply(200, {}), reply(200, {}), reply(200, {}));
    await fetchScenarioDetail("usr-abc");
    await fetchScenarioDetail("influenza-surveillance");
    await fetchExtractionStatus("influenza-surveillance");
    await fetchScenarioOutputs("influenza-surveillance", "en");
    expect(fetchMock.mock.calls[0][0]).toBe("/api/user-scenarios/usr-abc/detail?lang=en");
    expect(fetchMock.mock.calls[1][0]).toBe("/api/user-scenarios/influenza-surveillance/detail?lang=en");
    expect(fetchMock.mock.calls[2][0]).toBe("/api/user-scenarios/influenza-surveillance/extraction/status");
    expect(fetchMock.mock.calls[3][0]).toBe("/api/user-scenarios/influenza-surveillance/outputs?lang=en");
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/gesica/"))).toBe(false);
  });

  it("sends the admin key with a mutation and turns a 401 into a readable error", async () => {
    localStorage.setItem("literev-lang", "en");
    setApiKey("secret");
    const fetchMock = stubFetch(reply(200, { status: "ok", scenario_id: "usr-abc", updated: ["similarity_threshold"] }));
    await patchScenarioSettings("usr-abc", { similarity_threshold: 0.5 });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/scenarios/usr-abc/settings");
    expect(init).toEqual({
      method: "PATCH",
      headers: { "X-API-Key": "secret", "Content-Type": "application/json", "X-LiteRev-Lang": "en" },
      body: JSON.stringify({ similarity_threshold: 0.5 }),
    });

    clearApiKey();
    const denied = stubFetch(reply(401));
    await expect(patchScenarioSettings("usr-abc", { similarity_threshold: 0.5 })).rejects.toThrow(en.errors.unauthorized);
    // Without a key the call still names the interface's language: the refusal comes back in it.
    expect((denied.mock.calls[0][1] as RequestInit).headers).toEqual({
      "Content-Type": "application/json", "X-LiteRev-Lang": "en",
    });
  });

  it("asks for a threshold curve, with the target only when there is one", async () => {
    const body = {
      scenario_id: "usr-abc", current_threshold: 0.45, candidates: 2, included: 0,
      unscored: 0, corpus: 2, with_parameter_total: 1, scoring_in_progress: false,
      curve: [], suggestion: null,
    };
    const fetchMock = stubFetch(reply(200, body), reply(200, body), reply(200, body));
    expect(await fetchThresholdCurve("usr-abc", 100)).toEqual(body);
    expect(fetchMock.mock.calls[0][0]).toBe("/api/scenarios/usr-abc/threshold-curve?target=100");
    await fetchThresholdCurve("usr-abc");
    expect(fetchMock.mock.calls[1][0]).toBe("/api/scenarios/usr-abc/threshold-curve");
    // A blank or nonsense box must not travel as `target=NaN`: the API would 422 it.
    await fetchThresholdCurve("usr-abc", Number.NaN);
    expect(fetchMock.mock.calls[2][0]).toBe("/api/scenarios/usr-abc/threshold-curve");
  });

  it("previews a narrowing and applies it, both with the access key", async () => {
    const plan = {
      relevant: 5, keep: 3, exclude: 2, undecided: 1, by_dimension: {}, combine: "all",
      unassigned: "keep", reason: "scope: ...", meta: {}, exclude_sample: [1, 2],
      undecided_sample: [3],
    };
    setApiKey("secret");
    const fetchMock = stubFetch(reply(200, plan), reply(200, { ...plan, applied: 2 }));
    await previewScenarioSubset("usr-abc", { clusters: [0, 1] });
    const [previewUrl, previewInit] = fetchMock.mock.calls[0];
    expect(previewUrl).toBe("/api/user-scenarios/usr-abc/subset/preview");
    // A preview writes nothing, but every route needs a key since 31 October 2026 (one per
    // user, its own scenarios only): it carries it like every call to the API.
    expect((previewInit as RequestInit).headers).toEqual({
      "Content-Type": "application/json", "X-API-Key": "secret", "X-LiteRev-Lang": "en",
    });
    expect((previewInit as RequestInit).body).toBe(JSON.stringify({ clusters: [0, 1] }));

    await applyScenarioSubset("usr-abc", { clusters: [0], unassigned: "exclude" });
    const [applyUrl, applyInit] = fetchMock.mock.calls[1];
    expect(applyUrl).toBe("/api/user-scenarios/usr-abc/subset/apply");
    expect((applyInit as RequestInit).headers).toEqual({
      "X-API-Key": "secret", "Content-Type": "application/json", "X-LiteRev-Lang": "en",
    });
    clearApiKey();
  });

  it("surfaces the API's own reason when a narrowing is refused", async () => {
    stubFetch(reply(404, { detail: "Cluster 42 inconnu (disponibles : [0, 1])." }));
    await expect(previewScenarioSubset("usr-abc", { clusters: [42] }))
      .rejects.toThrow("Cluster 42 inconnu");
  });
});

/** A file the server sends back, with its name in Content-Disposition. */
function fileReply(filename: string, content = "x"): Response {
  return {
    ok: true, status: 200,
    headers: { get: (n: string) => (n === "Content-Disposition" ? `attachment; filename="${filename}"` : null) },
    blob: async () => new Blob([content]), json: async () => ({}), text: async () => content,
  } as unknown as Response;
}

describe("the full set, never the screen's cut", () => {
  it("asks the server to sort the whole corpus by year, and sends nothing for relevance", async () => {
    const fetchMock = stubFetch(reply(200, { articles: [], total: 0 }), reply(200, { articles: [], total: 0 }));
    await fetchScenarioCorpus("usr-abc", { limit: 200, abstractChars: 600, sort: "year_desc" });
    await fetchScenarioCorpus("usr-abc", { limit: 200, sort: "relevance" });
    expect(fetchMock.mock.calls[0][0]).toBe("/api/user-scenarios/usr-abc/corpus?limit=200&sort=year_desc&abstract_chars=600");
    expect(fetchMock.mock.calls[1][0]).toBe("/api/user-scenarios/usr-abc/corpus?limit=200");
  });

  it("exports the whole corpus of a search from its own route", async () => {
    const fetchMock = stubFetch(fileReply("q_whole-corpus_812.xlsx"));
    const out = await exportScenarioCorpus("usr-abc", "xlsx");
    expect(fetchMock.mock.calls[0][0]).toBe("/api/user-scenarios/usr-abc/corpus/export?format=xlsx");
    expect(out.filename).toBe("q_whole-corpus_812.xlsx");
  });

  it("sends a list of ids in the body of a POST, not in the URL", async () => {
    const ids = Array.from({ length: 3000 }, (_, i) => 100000 + i);
    const fetchMock = stubFetch(fileReply("q_filtered-map_3000.csv"));
    await exportArticleIds("usr-abc", ids, "csv", { label: "Filtered map" });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/user-scenarios/usr-abc/articles/export");
    expect((init as RequestInit).method).toBe("POST");
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({ ids, format: "csv", label: "Filtered map" });
  });

  it("exports the concept map as composed, as filters rather than the concepts drawn", async () => {
    const fetchMock = stubFetch(fileReply("q_concept-map_40.ris"));
    await exportConceptArticles("usr-abc", [], "ris", {
      composed: { exclude_types: ["place", "vector"], min_count: 3, exclude: ["pathogen:dengue virus"] },
    });
    const url = new URL(String(fetchMock.mock.calls[0][0]), "http://localhost");
    expect(url.pathname).toBe("/api/user-scenarios/usr-abc/concepts/export");
    expect(url.searchParams.get("composed")).toBe("true");
    expect(url.searchParams.get("exclude_types")).toBe("place,vector");
    expect(url.searchParams.get("min_count")).toBe("3");
    expect(url.searchParams.get("exclude")).toBe("pathogen:dengue virus");
    expect(url.searchParams.has("concepts")).toBe(false);
  });

  it("starts an enrichment batch for every pending article unless a size is given", async () => {
    setApiKey("secret");
    const job = { status: "started", job: { kind: "pico", status: "running", processed: 0, total: 12 } };
    const fetchMock = stubFetch(reply(200, job), reply(200, job));
    await startEnrichmentBatch("pico", "usr-abc");
    await startEnrichmentBatch("fulltext", "usr-abc", 50, "relevant");
    expect(fetchMock.mock.calls[0][0]).toBe("/api/pico/extract?scenario_id=usr-abc");
    expect((fetchMock.mock.calls[0][1] as RequestInit).method).toBe("POST");
    expect(fetchMock.mock.calls[1][0]).toBe("/api/fulltext/fetch?limit=50&scenario_id=usr-abc&scope=relevant");
    clearApiKey();
  });

  it("reaches every unmapped label and every question, page after page", async () => {
    const labels = (from: number, n: number) => Array.from({ length: n }, (_, i) => ({ covariate: `l${from + i}` }));
    const fetchMock = stubFetch(
      reply(200, { n_distinct_unmapped: 650, unmapped: labels(0, 500) }),
      reply(200, { n_distinct_unmapped: 650, unmapped: labels(500, 150) }),
    );
    const out = await fetchUnmappedLabelsUpTo("usr-abc", 700);
    expect(out.unmapped).toHaveLength(650);
    expect(fetchMock.mock.calls[1][0]).toBe("/api/user-scenarios/usr-abc/codebook/unmapped?top=200&offset=500");

    const q = (from: number, n: number) => Array.from({ length: n }, (_, i) => ({ id: from + i }));
    const qMock = stubFetch(reply(200, { total: 120, items: q(0, 100) }), reply(200, { total: 120, items: q(100, 20) }));
    const page = await fetchScenarioQuestionsUpTo("usr-abc", 150);
    expect(page.items).toHaveLength(120);
    expect(qMock.mock.calls[1][0]).toBe("/api/user-scenarios/usr-abc/questions?limit=50&offset=100");
  });
});

describe("the epidemiological extraction runs on the server and is followed", () => {
  // The endpoint ran the whole pass inside the request, with no lock: a second click
  // started a second paid pass, and an HTTP timeout killed the read, not the spend
  // (audit A6-02). It answers `started` now, and the client follows its status.
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("starts the pass, polls its status and resolves with the pass's answer", async () => {
    const result = { status: "ok", parameters: { r0: { value: 1.2 } } };
    const fetchMock = stubFetch(
      reply(200, { status: "started", scenario_id: "usr-abc" }),
      reply(200, { status: "running", phase: "epidemic_parameters", batches_done: 1, batches: 3 }),
      reply(200, { status: "done", result }),
    );
    const out = await extractEpidemicParameters("usr-abc", { intervalMs: 1 });
    expect(out).toEqual(result);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(fetchMock.mock.calls[0][0]).toBe("/api/scenarios/usr-abc/epidemic-parameters/extract");
    expect((fetchMock.mock.calls[0][1] as RequestInit).method).toBe("POST");
    expect(fetchMock.mock.calls[1][0]).toBe("/api/scenarios/usr-abc/epidemic-parameters/extract/status");
  });

  it("a pass that failed on the server is an error for the caller", async () => {
    stubFetch(
      reply(200, { status: "started", scenario_id: "usr-abc" }),
      reply(200, { status: "error", error: "the model refused" }),
    );
    await expect(extractEpidemicParameters("usr-abc", { intervalMs: 1 })).rejects.toThrow("the model refused");
  });
});


// ── The three calls behind every page open (WP-14) ───────────────────────────
describe("the calls of a page open", () => {
  it("reads the year slider's bounds from /corpus/year-bounds, not the seven lists of /filters-options", async () => {
    const fetchMock = stubFetch(reply(200, { year_min: 1845, year_max: 2026 }), reply(200, { year_min: null, year_max: null }));
    expect(await getYearBounds()).toEqual({
      year: [{ value: 1845, label: "1845" }, { value: 2026, label: "2026" }],
    });
    expect(fetchMock.mock.calls[0][0]).toBe("/api/corpus/year-bounds");
    expect(await getYearBounds()).toEqual({ year: [] });           // an empty library
  });

  it("maps a light row of the scenario list into a card", async () => {
    const row = {
      id: "usr-abc", name: "Dengue vaccines", query: "dengue",
      sub_queries: [{ kind: "boolean", text: "dengue", op: null }, { kind: "natural", text: "vaccine efficacy", op: null }],
      combinator: "intersection", mode: "boolean", kind: "review", filters: {}, pinned: true,
      article_count: 12, included_count: 2, excluded_count: 1, model: { has_model: false },
      result_count: 30, folder_id: null, created_at: null, created_ip: null, is_user_scenario: true,
      populate_status: "done", pipeline_status: "done", pipeline_interrupted: false,
      pipeline_budget_paused_at: null, pipeline_budget_resume: null,
    };
    const fetchMock = stubFetch(reply(200, [row]));
    const [card] = await fetchUserScenarios();
    expect(fetchMock.mock.calls[0][0]).toBe("/api/user-scenarios");
    expect(card.title).toBe("Dengue vaccines");
    expect(card.cluster).toBe("user");
    expect(card.description).toBe("(dengue) AND (vaccine efficacy)");
    expect(card.articleCount).toBe(12);
    expect("recommendedActions" in card).toBe(false);            // read from their own route
    expect(card.kind).toBe("review");
    expect(card.is_user_scenario).toBe(true);
  });

  it("keeps the first page's counters and distributions when another page replaces its rows", () => {
    const first = {
      scenario_id: "usr-abc", total: 500, counts: { total: 500 }, filtered_total: null,
      offset: 0, limit: 100, articles: [{ id: 1 }], rerank_running: true,
      year_distribution: [{ year: 2024, count: 500 }], source_distribution: [{ source: "pubmed", count: 500 }],
    } as unknown as ScenarioCorpus;
    const later = {
      scenario_id: "usr-abc", offset: 100, limit: 100, articles: [{ id: 2 }], rerank_running: false,
      page_only: true,
    } as unknown as ScenarioCorpus;
    const both = replaceCorpusPage(first, later);
    expect(both.articles.map((a) => a.id)).toEqual([2]);
    expect(both.total).toBe(500);
    expect(both.counts).toEqual({ total: 500 });
    expect(both.year_distribution).toEqual([{ year: 2024, count: 500 }]);
    expect(both.rerank_running).toBe(false);                      // what the later page says replaces
    expect(both.offset).toBe(100);
  });
});

describe("the model export says when its dataset was cut (audit A6-15)", () => {
  it("reads the counts from the headers and keeps them only when the file is short", async () => {
    const { datasetCut, datasetRowsOf } = await import("./api");
    const cut = datasetRowsOf(new Headers({ "X-Dataset-Rows": "50000", "X-Dataset-Rows-Total": "120000" }));
    expect(cut).toEqual({ rows: 50000, total: 120000 });
    expect(datasetCut(cut)).toEqual(cut);
    const whole = datasetRowsOf(new Headers({ "X-Dataset-Rows": "800", "X-Dataset-Rows-Total": "800" }));
    expect(datasetCut(whole)).toBeNull();
    expect(datasetRowsOf(new Headers())).toBeNull();
    expect(datasetCut(null)).toBeNull();
  });
});

describe("the cluster map says how it was drawn (audit A7-13)", () => {
  it("names the reason a map is a PCA projection, and nothing for UMAP", async () => {
    const { projectionNote } = await import("./api");
    expect(projectionNote(undefined)).toBeNull();
    expect(projectionNote({ method: "umap", umap: { status: "done" } })).toBeNull();
    expect(projectionNote({ method: "pca", umap: { status: "timeout", timeout_s: 60 } }))
      .toEqual({ key: "umapTimedOut", vars: { s: 60 } });
    expect(projectionNote({ method: "pca", umap: { status: "skipped", max_docs: 8000 } }))
      .toEqual({ key: "umapSkipped", vars: { max: 8000 } });
    expect(projectionNote({ method: "pca", umap: { status: "unavailable" } })?.key).toBe("umapUnavailable");
  });
});

// ─── Every call answers with a reason a person can read (WP-21) ─────────────────
// Each function used to build its own error: a status in English ("Terrain geo failed with
// status 502"), the raw body of the answer (a proxy's HTML page, word for word), or the
// bare status where the API had said why. They all go through `fail(r)` now.

/** What a proxy in front of the API answers when it refuses a request: its own HTML. */
function proxyPage(status: number): Response {
  const html = `<html><head><title>${status}</title></head><body><center><h1>${status}</h1></center><hr><center>nginx</center></body></html>`;
  return {
    ok: false, status,
    headers: new Headers({ "Content-Type": "text/html" }),
    json: async () => { throw new SyntaxError("Unexpected token '<'"); },
    text: async () => html,
  } as unknown as Response;
}

describe("fail(r)", () => {
  it("says the API's own reason when it gave one", async () => {
    const { fail, ApiError } = await import("./api");
    const err = await fail(reply(404, { detail: "Article non trouvé dans ce scénario" }));
    expect(err).toBeInstanceOf(ApiError);
    expect(err.message).toBe("Article non trouvé dans ce scénario");
    expect(err.status).toBe(404);
  });

  it("reads the first message of a validation error, and the message of a structured one", async () => {
    const { fail } = await import("./api");
    expect((await fail(reply(422, { detail: [{ loc: ["query", "status"], msg: "Field required" }] }))).message)
      .toBe("Field required");
    expect((await fail(reply(422, { detail: { message: "Aucune donnée assemblée", fetch_errors: [] } }))).message)
      .toBe("Aucune donnée assemblée");
  });

  it("puts the status in words when the body is a proxy's HTML page, never the page", async () => {
    localStorage.setItem("literev-lang", "en");
    const { fail } = await import("./api");
    const err = await fail(proxyPage(502));
    expect(err.message).toBe(en.errors.serviceUnavailable);
    expect(err.message).not.toMatch(/<|nginx/);
    // A detail that is not a sentence is not shown either.
    expect((await fail(reply(500, { detail: { trace: [1, 2] } }))).message).toBe(en.errors.serverError);
  });

  it("is what a failed call throws: a terrain read no longer answers in English whatever the language", async () => {
    localStorage.setItem("literev-lang", "fr");
    const { fetchTerrainGeo } = await import("./api");
    stubFetch(proxyPage(404));
    await expect(fetchTerrainGeo()).rejects.toThrow("Ressource introuvable.");
  });
});

describe("the upload calls never show a proxy's HTML page (WP-21)", () => {
  const file = new File(["title,year\nA,2020\n"], "papers.csv", { type: "text/csv" });
  type Api = typeof import("./api");

  it.each([
    ["uploadScenarioPapers", (api: Api) => api.uploadScenarioPapers("usr-abc", [file], true)],
    ["previewDecisions", (api: Api) => api.previewDecisions("usr-abc", file)],
    ["importDecisions", (api: Api) => api.importDecisions("usr-abc", file)],
    ["uploadModelData", (api: Api) => api.uploadModelData("usr-abc", file)],
  ])("%s says the file was too large, in one sentence of its own", async (_name, call) => {
    localStorage.setItem("literev-lang", "en");
    const api = await import("./api");
    stubFetch(proxyPage(413));
    const err = await call(api).then(() => null, (e: Error) => e);
    expect(err?.message).toBe(en.errors.fileTooLarge);
  });

  it("keeps the API's reason when the upload reached it", async () => {
    const api = await import("./api");
    stubFetch(reply(422, { detail: "No usable paper in papers.csv" }));
    await expect(api.uploadScenarioPapers("usr-abc", [file], true)).rejects.toThrow("No usable paper in papers.csv");
  });
});

describe("a read that hangs gives up and says so (WP-22)", () => {
  it("gives every read a timeout of its own, and leaves writes, streams and files without one", async () => {
    const { READ_TIMEOUT_MS } = await import("./api");
    expect(READ_TIMEOUT_MS).toBe(120_000);
    const fetchMock = stubFetch(reply(200), reply(200), reply(200), reply(200));
    await safeFetch("/api/user-scenarios");
    expect((fetchMock.mock.calls[0][1] as RequestInit | undefined)?.signal).toBeInstanceOf(AbortSignal);
    await safeFetch("/api/user-scenarios/usr-abc", { method: "DELETE" });
    expect((fetchMock.mock.calls[1][1] as RequestInit | undefined)?.signal).toBeUndefined();
    const own = new AbortController();
    await safeFetch("/api/ask/stream/filtered", { signal: own.signal });
    expect((fetchMock.mock.calls[2][1] as RequestInit).signal).toBe(own.signal);
    await safeFetch("/api/scenarios/usr-abc/relevant/export", undefined, { timeoutMs: 0 });
    expect((fetchMock.mock.calls[3][1] as RequestInit | undefined)?.signal).toBeUndefined();
  });

  it("turns the timeout into a sentence in the interface language", async () => {
    localStorage.setItem("literev-lang", "en");
    const timedOut = Object.assign(new Error("The operation was aborted due to timeout"), { name: "TimeoutError" });
    vi.stubGlobal("fetch", vi.fn().mockRejectedValueOnce(timedOut));
    await expect(safeFetch("/api/user-scenarios")).rejects.toThrow(en.errors.timeout);
  });
});

describe("a caught error reads as a sentence (WP-29)", () => {
  it("says the error's message, else the screen's own sentence, else that it is unknown", () => {
    localStorage.setItem("literev-lang", "en");
    expect(errorText(new Error("No usable paper"))).toBe("No usable paper");
    expect(errorText("refused")).toBe("refused");
    expect(errorText(new Error(""), "Could not save the threshold")).toBe("Could not save the threshold");
    expect(errorText({ message: "not an Error" }, "Upload failed")).toBe("Upload failed");
    expect(errorText(undefined)).toBe(en.common.unknownError);
  });
});

describe("a dashboard card is what fetchUserScenarios answers (WP-29)", () => {
  it("carries the flag the list sets and the folder a card is filed in", async () => {
    stubFetch(reply(200, [{ id: "usr-abc", name: "n", query: "q", mode: "boolean", filters: {},
                             result_count: 0, pinned: true, created_at: null, folder_id: "f-1",
                             is_user_scenario: true }]));
    const [u] = await fetchUserScenarios();
    expect(u.is_user_scenario).toBe(true);
    expect(u.cluster).toBe("user");
    expect(u.folder_id).toBe("f-1");
  });

  it("starts the living review under its own name, without the /gesica prefix", async () => {
    const fetchMock = stubFetch(reply(200, { status: "dry_run", message: "", scenarios: [] }));
    await triggerLivingReview("usr-abc", true);
    const url = String(fetchMock.mock.calls[0][0]);
    expect(url.startsWith("/api/living-review/trigger?")).toBe(true);
    expect(url).toContain("scenario_id=usr-abc");
    expect(url).toContain("dry_run=true");
  });
});
