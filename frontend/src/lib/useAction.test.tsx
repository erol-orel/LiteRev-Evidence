import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { useAction } from "./useAction";
import { ActionError } from "../components/ActionError";

// The hook every write of the screen goes through (WP-21): busy while it runs, the reason
// when it fails, one write for two clicks.

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

describe("useAction", () => {
  it("is busy while the write runs, and resolves with its result", async () => {
    const d = deferred<number>();
    const { result } = renderHook(() => useAction(() => d.promise));
    let out: Promise<number | undefined>;
    act(() => { out = result.current.run(); });
    expect(result.current.busy).toBe(true);
    expect(result.current.error).toBeNull();
    await act(async () => { d.resolve(7); await out; });
    expect(await out!).toBe(7);
    expect(result.current.busy).toBe(false);
  });

  it("keeps the reason of a failure for the button to show, and clears it on the next run", async () => {
    const fn = vi.fn()
      .mockRejectedValueOnce(new Error("Accès non autorisé."))
      .mockResolvedValueOnce("ok");
    const { result } = renderHook(() => useAction(fn));
    let out: unknown;
    await act(async () => { out = await result.current.run(); });
    expect(out).toBeUndefined();
    expect(result.current.error).toBe("Accès non autorisé.");
    expect(result.current.busy).toBe(false);
    await act(async () => { out = await result.current.run(); });
    expect(out).toBe("ok");
    expect(result.current.error).toBeNull();
  });

  it("says something even when the error has no message", async () => {
    const { result } = renderHook(() => useAction(() => Promise.reject(new Error(""))));
    await act(async () => { await result.current.run(); });
    expect(result.current.error).toBeTruthy();
  });

  it("runs once for two clicks while the first is pending", async () => {
    const d = deferred<void>();
    const fn = vi.fn(() => d.promise);
    const { result } = renderHook(() => useAction(fn));
    act(() => { void result.current.run(); void result.current.run(); });
    expect(fn).toHaveBeenCalledTimes(1);
    await act(async () => { d.resolve(); await d.promise; });
    await act(async () => { await result.current.run(); });
    expect(fn).toHaveBeenCalledTimes(2);
  });

  it("keeps each row of a list apart: its own error, and no row held back by another", async () => {
    const pending = deferred<void>();
    const fn = vi.fn((row: string) => (row === "row-1" ? pending.promise : Promise.reject(new Error("refused"))));
    const { result } = renderHook(() => useAction(fn));
    act(() => { void result.current.runOn("row-1", "row-1"); });
    expect(result.current.busyOn("row-1")).toBe(true);
    await act(async () => { await result.current.runOn("row-2", "row-2"); });
    expect(fn).toHaveBeenCalledTimes(2);
    expect(result.current.errorOn("row-2")).toBe("refused");
    expect(result.current.errorOn("row-1")).toBeNull();
    expect(result.current.busyOn("row-2")).toBe(false);
    expect(result.current.busyOn("row-1")).toBe(true);
    // A second click on the row still running does nothing.
    act(() => { void result.current.runOn("row-1", "row-1"); });
    expect(fn).toHaveBeenCalledTimes(2);
    await act(async () => { pending.resolve(); await pending.promise; });
    expect(result.current.busyOn("row-1")).toBe(false);
    // `run` has its own state, apart from the rows.
    expect(result.current.error).toBeNull();
    act(() => result.current.clear("row-2"));
    expect(result.current.errorOn("row-2")).toBeNull();
  });

  it("writes nothing to a component that is gone", async () => {
    const d = deferred<void>();
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    const { result, unmount } = renderHook(() => useAction(() => d.promise));
    act(() => { void result.current.run(); });
    unmount();
    await act(async () => { d.reject(new Error("late")); await d.promise.catch(() => {}); });
    expect(spy).not.toHaveBeenCalled();
  });
});

function SaveButton({ save }: { save: () => Promise<void> }) {
  const a = useAction(save);
  return (
    <div>
      <button type="button" disabled={a.busy} onClick={() => void a.run()}>Save</button>
      <ActionError error={a.error} />
    </div>
  );
}

describe("the error next to the button", () => {
  it("renders the reason of the failure as an alert beside the button", async () => {
    render(<SaveButton save={() => Promise.reject(new Error("Clé refusée"))} />);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Clé refusée"));
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });
});
