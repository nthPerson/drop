import { act, renderHook } from "@testing-library/react";
import { hrefFor, parseHash, type Route, useRoute } from "./route";

const ID = "01JF8Z3Q4X5Y6Z7A8B9C0D1E2F";
test.each([["", "feed"], ["#/", "feed"], ["#/settings", "settings"], ["#/pinned", "pinned"], [`#/item/${ID}`, "item"],
  ["#/item/nope", "feed"], ["#/item/../x", "feed"], ["#/machine/thinkpad", "feed"]])("%s", (h, view) => {
  expect(parseHash(h).view).toBe(view);
});
test("hrefFor round-trips", () => {
  for (const r of [{ view: "feed" }, { view: "pinned" }, { view: "settings" }, { view: "item", id: ID }] as Route[])
    expect(parseHash(hrefFor(r))).toEqual(r);
  expect(hrefFor({ view: "pinned" })).toBe("#/pinned");
});

describe("useRoute", () => {
  beforeEach(() => history.replaceState(null, "", "/"));

  test("an empty hash is written as #/ without a new history entry", () => {
    const before = history.length;
    const { result } = renderHook(() => useRoute());
    expect(result.current.route).toEqual({ view: "feed" });
    expect(location.hash).toBe("#/");
    expect(history.length).toBe(before);
  });

  test("follows hashchange; the last list view is the base under an item", () => {
    const { result } = renderHook(() => useRoute());
    act(() => {
      location.hash = `#/item/${ID}`;
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(result.current.route).toEqual({ view: "item", id: ID });
    expect(result.current.base).toEqual({ view: "feed" });
  });

  test("Pinned is a list view: an item opened from it keeps Pinned as the base", () => {
    history.replaceState(null, "", "/#/pinned");
    const { result } = renderHook(() => useRoute());
    expect(location.hash).toBe("#/pinned");
    expect(result.current.base).toEqual({ view: "pinned" });
    act(() => result.current.navigate({ view: "item", id: ID }));
    expect(result.current.base).toEqual({ view: "pinned" });
  });

  test("back() on a page loaded directly replaces it with the base view", () => {
    history.replaceState(null, "", "/#/settings");
    const before = history.length;
    const goBack = vi.spyOn(history, "back");
    const { result } = renderHook(() => useRoute());
    expect(result.current.route).toEqual({ view: "settings" });
    act(() => result.current.back());
    expect(goBack).not.toHaveBeenCalled();
    expect(location.hash).toBe("#/");
    expect(result.current.route).toEqual({ view: "feed" });
    expect(history.length).toBe(before);
    goBack.mockRestore();
  });

  test("back() from a directly loaded Pinned goes to the feed; from an item over Pinned, to Pinned", () => {
    history.replaceState(null, "", "/#/pinned");
    const { result } = renderHook(() => useRoute());
    act(() => result.current.back());
    expect(location.hash).toBe("#/");

    history.replaceState(null, "", `/#/pinned`);
    const second = renderHook(() => useRoute()).result;
    act(() => second.current.navigate({ view: "item", id: ID }, { replace: true }));
    act(() => second.current.back());
    expect(location.hash).toBe("#/pinned");
  });

  test("back() after navigate() goes back in history", () => {
    const goBack = vi.spyOn(history, "back").mockImplementation(() => {});
    const { result } = renderHook(() => useRoute());
    act(() => result.current.navigate({ view: "settings" }));
    expect(location.hash).toBe("#/settings");
    expect(result.current.route).toEqual({ view: "settings" });
    act(() => result.current.back());
    expect(goBack).toHaveBeenCalledOnce();
    goBack.mockRestore();
  });
});
