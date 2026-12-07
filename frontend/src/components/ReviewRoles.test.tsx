import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactNode } from "react";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { ScenarioRoleContext, forgetKeyAccess, primeKeyAccess, useCanWrite, useIsScenarioOwner } from "../lib/access";
import { invitationLink, invitationTokenFromHash, type UserScenario } from "../lib/api";
import { InvitePage } from "./InvitePage";
import { MembersPanel } from "./scenario/MembersPanel";
import { ScenariosView } from "./ScenariosView";

// A review has an owner, reviewers and viewers, and people join by invitation (delivery 2,
// 13 November 2026; api/members.py). The owner makes a link for a role and sees who works on
// the review; a member sees its role and may leave; the link's page accepts with the key in
// the browser, or with a name, which shows a new key once; a viewer's page writes nothing.

vi.mock("./ScenarioDetailPage", () => ({
  ScenarioDetailPage: ({ scenarioId }: { scenarioId: string }) => <div data-testid="detail-page">{scenarioId}</div>,
}));

const M = en.members;
const I = en.invite;

function answer(body: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300, status, json: async () => body,
    text: async () => JSON.stringify(body), headers: new Headers(),
  } as unknown as Response;
}

function wrap(ui: ReactNode) {
  localStorage.setItem("literev-lang", "en");
  return render(<LanguageProvider>{ui}</LanguageProvider>);
}

const MEMBERS_OWNER = {
  scenario_id: "usr-1", my_role: "owner", owner: { id: "usk-o", name: "Olga" },
  members: [{ user_id: "usk-r", name: "Rita", role: "reviewer", guest: true, revoked: false,
              added_at: "2026-11-13T08:00:00Z", added_by_name: "Olga" }],
  invitations: [{ id: 7, role: "viewer", label: "for Paolo", created_at: "2026-11-13T08:00:00Z",
                  expires_at: "2026-11-27T08:00:00Z", created_by_name: "Olga", state: "open" }],
  roles: ["reviewer", "viewer"],
};

beforeEach(() => {
  forgetKeyAccess();
  localStorage.clear();
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("the invitation link", () => {
  it("carries its token in the fragment, which no server receives, and reads it back", () => {
    const link = invitationLink("lri_abc-DEF_1", "https://literev.example/app/");
    expect(link).toBe("https://literev.example/app/#invite=lri_abc-DEF_1");
    expect(invitationTokenFromHash("#invite=lri_abc-DEF_1")).toBe("lri_abc-DEF_1");
    expect(invitationTokenFromHash("#admin")).toBeNull();
    expect(invitationTokenFromHash("#invite=nope")).toBeNull();
    expect(invitationTokenFromHash("")).toBeNull();
  });
});

describe("MembersPanel", () => {
  it("lets the owner make a link for a role, shown once, and see who works on the review", async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
      calls.push({ url: String(url), init });
      if (String(url).endsWith("/invitations") && init?.method === "POST") {
        return answer({ token: "lri_tok", invitation: { ...MEMBERS_OWNER.invitations[0], id: 8, role: "reviewer", label: "Paola" } }, 201);
      }
      return answer(MEMBERS_OWNER);
    }));
    wrap(<MembersPanel scenarioId="usr-1" scenarioName="Measles review" onClose={() => {}} />);
    await screen.findByText("Rita");
    expect(screen.getByText(M.guest)).toBeTruthy();
    expect(screen.getByTestId("invitation-row").textContent).toContain("for Paolo");
    fireEvent.change(screen.getByPlaceholderText(M.inviteLabelPlaceholder), { target: { value: "Paola" } });
    fireEvent.click(screen.getByRole("button", { name: M.inviteSubmit }));
    const box = await screen.findByTestId("invitation-link");
    expect((box.querySelector("input") as HTMLInputElement).value).toMatch(/#invite=lri_tok$/);
    const post = calls.find((c) => c.init?.method === "POST");
    expect(JSON.parse(String(post?.init?.body))).toEqual({ role: "reviewer", label: "Paola" });
  });

  it("shows a member its role and lets it leave, never the invitations nor the role menus", async () => {
    const onLeft = vi.fn();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const fetchMock = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) =>
      init?.method === "DELETE" ? answer({ left: true }) : answer({ ...MEMBERS_OWNER, my_role: "reviewer", invitations: [] }));
    vi.stubGlobal("fetch", fetchMock);
    wrap(<MembersPanel scenarioId="usr-1" scenarioName="Measles review" onClose={() => {}} onLeft={onLeft} />);
    await screen.findByText(M.yourRole.replace("{role}", M.role.reviewer));
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.queryByText(M.inviteTitle)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: new RegExp(M.leave) }));
    await waitFor(() => expect(onLeft).toHaveBeenCalled());
    expect(String(fetchMock.mock.calls.at(-1)?.[0])).toMatch(/\/members\/me$/);
  });
});

describe("InvitePage", () => {
  const OPEN = { state: "open", scenario_name: "Measles review", role: "reviewer", invited_by: "Olga",
                 expires_at: "2026-11-27T08:00:00Z" };

  it("joins without a key: a name, then the new key shown once before the review opens", async () => {
    const sent: RequestInit[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
      if (String(url).endsWith("/invitations/preview")) return answer(OPEN);
      sent.push(init ?? {});
      return answer({ scenario_id: "usr-1", scenario_name: "Measles review", role: "reviewer",
                      user: { id: "usk-n", name: "Rita" }, key: "lrk_new" });
    }));
    const replace = vi.fn();
    vi.stubGlobal("location", { ...window.location, pathname: "/", hash: "", replace });
    wrap(<InvitePage token="lri_tok" hasKey={false} />);
    await screen.findByText(I.body.replace("{who}", "Olga").replace("{name}", "Measles review").replace("{role}", M.role.reviewer));
    fireEvent.change(screen.getByRole("textbox", { name: I.nameLabel }), { target: { value: "Rita" } });
    fireEvent.click(screen.getByRole("button", { name: I.accept }));
    const box = await screen.findByTestId("invite-key");
    expect((box.querySelector("input") as HTMLInputElement).value).toBe("lrk_new");
    // Sent without a key, with the name.
    expect((sent[0].headers as Record<string, string>)["X-API-Key"]).toBeUndefined();
    expect(JSON.parse(String(sent[0].body))).toEqual({ token: "lri_tok", name: "Rita" });
    expect(replace).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: I.open }));
    expect(localStorage.getItem("api_key")).toBe("lrk_new");
    expect(replace).toHaveBeenCalledWith("/?scenario=usr-1");
  });

  it("joins with the key in this browser, and opens the review at once", async () => {
    localStorage.setItem("api_key", "lrk_mine");
    const sent: RequestInit[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
      if (String(url).endsWith("/invitations/preview")) return answer(OPEN);
      sent.push(init ?? {});
      return answer({ scenario_id: "usr-1", scenario_name: "Measles review", role: "reviewer",
                      user: { id: "usk-v", name: "Vera" }, key: null });
    }));
    const replace = vi.fn();
    vi.stubGlobal("location", { ...window.location, pathname: "/", hash: "", replace });
    wrap(<InvitePage token="lri_tok" hasKey />);
    await screen.findByText(I.withKey);
    fireEvent.click(screen.getByRole("button", { name: I.accept }));
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/?scenario=usr-1"));
    expect((sent[0].headers as Record<string, string>)["X-API-Key"]).toBe("lrk_mine");
  });

  it("says when the invitation was used, expired or withdrawn, and offers the app", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer({ state: "expired", message: "This invitation has expired." })));
    wrap(<InvitePage token="lri_tok" hasKey={false} />);
    expect((await screen.findByRole("alert")).textContent).toContain("expired");
    expect(screen.getByRole("button", { name: I.toApp })).toBeTruthy();
    expect(screen.queryByRole("button", { name: I.accept })).toBeNull();
  });
});

describe("a role in a review", () => {
  const roleWrap = (role: "owner" | "reviewer" | "viewer" | null) =>
    ({ children }: { children: ReactNode }) => <ScenarioRoleContext.Provider value={role}>{children}</ScenarioRoleContext.Provider>;

  it("writes nothing for a viewer, the review's work for a reviewer, and leaves the review's own to its owner", () => {
    act(() => primeKeyAccess("user"));
    expect(renderHook(() => useCanWrite(), { wrapper: roleWrap("viewer") }).result.current).toBe(false);
    expect(renderHook(() => useCanWrite(), { wrapper: roleWrap("reviewer") }).result.current).toBe(true);
    expect(renderHook(() => useIsScenarioOwner(), { wrapper: roleWrap("reviewer") }).result.current).toBe(false);
    expect(renderHook(() => useIsScenarioOwner(), { wrapper: roleWrap("owner") }).result.current).toBe(true);
    // Outside a review, nothing changes.
    expect(renderHook(() => useCanWrite(), { wrapper: roleWrap(null) }).result.current).toBe(true);
    expect(renderHook(() => useIsScenarioOwner(), { wrapper: roleWrap(null) }).result.current).toBe(true);
  });

  it("marks a review shared with the key on its card, with no owner's action on it", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer({ kind: "user", read_only: false, name: "Rita" })));
    const shared = {
      id: "usr-1", title: "Measles review", name: "Measles review", cluster: "user", description: "",
      articleCount: 12, query: "measles", mode: "boolean", filters: {}, result_count: 12, resultCount: 12,
      pinned: false, created_at: "2026-11-01T10:00:00", is_user_scenario: true, kind: "review",
      folder_id: null, my_role: "reviewer", owner_name: "Olga", members: 1,
    } as unknown as UserScenario;
    wrap(<ScenariosView userScenarios={[shared]} onDeleteSearch={vi.fn()} onTogglePin={vi.fn()} />);
    expect((await screen.findByTestId("shared-with-me")).textContent)
      .toBe(M.sharedBy.replace("{owner}", "Olga").replace("{role}", M.role.reviewer));
    expect(screen.queryByRole("button", { name: en.scenarios.deleteTooltip })).toBeNull();
    expect(screen.queryByRole("button", { name: en.scenarios.pinTooltip })).toBeNull();
  });
});
