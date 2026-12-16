import { act, renderHook } from "@testing-library/react";
import { useUnreadBadge } from "./useUnreadBadge";

type Badging = { setAppBadge?: unknown; clearAppBadge?: unknown };

/** Gives `navigator` the Badging API's two methods for one test. */
function badging(setAppBadge: unknown, clearAppBadge: unknown) {
  Object.defineProperty(navigator, "setAppBadge", { value: setAppBadge, configurable: true, writable: true });
  Object.defineProperty(navigator, "clearAppBadge", { value: clearAppBadge, configurable: true, writable: true });
}

afterEach(() => {
  delete (navigator as Badging).setAppBadge;
  delete (navigator as Badging).clearAppBadge;
  document.title = "Drop";
});

test("title_counts_unread", () => {
  const { rerender } = renderHook(({ n }) => useUnreadBadge(n), { initialProps: { n: 3 } });
  expect(document.title).toBe("(3) Drop");
  rerender({ n: 1 });
  expect(document.title).toBe("(1) Drop");
  rerender({ n: 0 });
  expect(document.title).toBe("Drop");
});

test("app_badge_set_and_cleared", () => {
  const set = vi.fn(() => Promise.resolve());
  const clear = vi.fn(() => Promise.resolve());
  badging(set, clear);
  const { rerender } = renderHook(({ n }) => useUnreadBadge(n), { initialProps: { n: 2 } });
  expect(set).toHaveBeenLastCalledWith(2);
  expect(clear).not.toHaveBeenCalled();
  rerender({ n: 5 });
  expect(set).toHaveBeenLastCalledWith(5);
  rerender({ n: 0 });
  expect(clear).toHaveBeenCalledTimes(1);
  expect(set).toHaveBeenCalledTimes(2);
});

test("missing_api_and_rejection_are_quiet", async () => {
  // No Badging API: only the title changes.
  const { rerender, unmount } = renderHook(({ n }) => useUnreadBadge(n), { initialProps: { n: 4 } });
  expect(document.title).toBe("(4) Drop");
  rerender({ n: 0 });
  unmount();

  // A refusal (no permission, a browser tab) is swallowed, as is a method that throws.
  const set = vi.fn(() => Promise.reject(new DOMException("No.", "NotAllowedError")));
  const clear = vi.fn(() => {
    throw new Error("No.");
  });
  badging(set, clear);
  const second = renderHook(({ n }) => useUnreadBadge(n), { initialProps: { n: 1 } });
  expect(() => second.rerender({ n: 0 })).not.toThrow();
  // Let the rejection settle: an unhandled one would fail the run.
  await act(async () => {});
  expect(set).toHaveBeenCalledWith(1);
  expect(clear).toHaveBeenCalled();
  expect(document.title).toBe("Drop");
});
