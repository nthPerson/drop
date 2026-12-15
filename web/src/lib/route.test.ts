import { act, renderHook } from "@testing-library/react";
import { hrefFor, parseHash, type Route, useRoute } from "./route";

const ID = "01JF8Z3Q4X5Y6Z7A8B9C0D1E2F";
test.each([["", "feed"], ["#/", "feed"], ["#/settings", "settings"], ["#/pinned", "pinned"], [`#/item/${ID}`, "item"],
  ["#/item/nope", "feed"], ["#/item/../x", "feed"], ["#/machine/thinkpad", "machine"], ["#/machine/Bad_Name", "feed"],
  ["#/machine/", "feed"], ["#/machine/-x", "feed"], ["#/machine/x-", "feed"], [`#/machine/${"a".repeat(64)}`, "feed"],
  ["#/machine/a/b", "feed"]])("%s", (h, view) => {
  expect(parseHash(h).view).toBe(view);
});
test("a machine address in capitals names the machine in its one spelling (names are lowercase)", () => {
  expect(parseHash("#/machine/ThinkPad")).toEqual({ view: "machine", name: "thinkpad" });
  expect(parseHash("#/machine/LARK-SERVER")).toEqual({ view: "machine", name: "lark-server" });
});
test("a machine address names the machine", () => {
  expect(parseHash("#/machine/thinkpad")).toEqual({ view: "machine", name: "thinkpad" });
  expect(parseHash(`#/machine/${"a".repeat(63)}`)).toEqual({ view: "machine", name: "a".repeat(63) });
  expect(parseHash("#/machine/a")).toEqual({ view: "machine", name: "a" });
});
test("hrefFor round-trips", () => {
  const routes: Route[] = [
    { view: "feed" },
    { view: "pinned" },
    { view: "settings" },
    { view: "item", id: ID },
    { view: "machine", name: "lark-server" },
  ];
  for (const r of routes) expect(parseHash(hrefFor(r))).toEqual(r);
  expect(hrefFor({ view: "pinned" })).toBe("#/pinned");
  expect(hrefFor({ view: "machine", name: "thinkpad" })).toBe("#/machine/thinkpad");
});

describe("useRoute", () => {
  beforeEach(() => history.replaceState(null, "", "/"));
  afterEach(() => vi.restoreAllMocks()); // a failed test must not leave history.back stubbed for the next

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

  test("a second back() before the hashchange does nothing: Back never steps twice", () => {
    const goBack = vi.spyOn(history, "back").mockImplementation(() => {});
    const { result } = renderHook(() => useRoute());
    act(() => result.current.navigate({ view: "pinned" }));
    act(() => result.current.navigate({ view: "item", id: ID }));
    act(() => result.current.back());
    act(() => result.current.back()); // a double tap, or Escape and a delete finishing
    expect(goBack).toHaveBeenCalledOnce();
    act(() => {
      history.replaceState({ dropIndex: 1 }, "", "#/pinned"); // where history.back() lands
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(result.current.route).toEqual({ view: "pinned" });
    act(() => result.current.back()); // arrived: Back works again
    expect(goBack).toHaveBeenCalledTimes(2);
    goBack.mockRestore();
  });

  test("a back() that lands on an entry with the same address is done at popstate", () => {
    const goBack = vi.spyOn(history, "back").mockImplementation(() => {});
    const { result } = renderHook(() => useRoute());
    act(() => result.current.navigate({ view: "settings" }));
    act(() => result.current.navigate({ view: "settings" }));
    act(() => result.current.back());
    act(() => {
      history.replaceState({ dropIndex: 1 }, "", "#/settings"); // no hashchange follows
      window.dispatchEvent(new PopStateEvent("popstate", { state: history.state }));
    });
    act(() => result.current.back());
    expect(goBack).toHaveBeenCalledTimes(2);
    goBack.mockRestore();
  });

  test("an unknown address typed later is rewritten to #/ in place", () => {
    const { result } = renderHook(() => useRoute());
    history.pushState(null, "", "#/machine/Bad_Name");
    const length = history.length;
    act(() => {
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(location.hash).toBe("#/");
    expect(result.current.route).toEqual({ view: "feed" });
    expect(history.length).toBe(length);
    expect((history.state as { dropIndex: number }).dropIndex).toBe(1);
  });
  test("a machine address typed later is kept as it is", () => {
    const { result } = renderHook(() => useRoute());
    history.pushState(null, "", "#/machine/thinkpad");
    const length = history.length;
    const replace = vi.spyOn(history, "replaceState");
    act(() => {
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(location.hash).toBe("#/machine/thinkpad");
    expect(result.current.route).toEqual({ view: "machine", name: "thinkpad" });
    expect(result.current.base).toEqual({ view: "feed" });
    expect(history.length).toBe(length);
    // Only numbered in place, never rewritten to another address.
    for (const call of replace.mock.calls) expect(call[2]).toBe("#/machine/thinkpad");
    replace.mockRestore();
  });

  test("back() from a directly loaded machine page goes to the feed, as from Settings", () => {
    history.replaceState(null, "", "/#/machine/thinkpad");
    const goBack = vi.spyOn(history, "back");
    const { result } = renderHook(() => useRoute());
    expect(result.current.route).toEqual({ view: "machine", name: "thinkpad" });
    act(() => result.current.back());
    expect(goBack).not.toHaveBeenCalled();
    expect(location.hash).toBe("#/");
    expect(result.current.route).toEqual({ view: "feed" });
    goBack.mockRestore();
  });

  test("an item opened from a machine page keeps the last list as its base", () => {
    history.replaceState(null, "", "/#/pinned");
    const { result } = renderHook(() => useRoute());
    act(() => result.current.navigate({ view: "machine", name: "thinkpad" }));
    expect(result.current.base).toEqual({ view: "pinned" });
    act(() => result.current.navigate({ view: "item", id: ID }));
    expect(result.current.base).toEqual({ view: "pinned" });
  });

  test("back() works again after a history.back() that did nothing", () => {
    const goBack = vi.spyOn(history, "back").mockImplementation(() => {}); // the browser drops it
    const { result } = renderHook(() => useRoute());
    act(() => result.current.navigate({ view: "pinned" }));
    act(() => result.current.back());
    expect(goBack).toHaveBeenCalledTimes(1);
    act(() => result.current.navigate({ view: "settings" }));
    act(() => result.current.back());
    expect(goBack).toHaveBeenCalledTimes(2);
    goBack.mockRestore();
  });

  test("back() works again after a pageshow, when a history.back() did nothing", () => {
    const goBack = vi.spyOn(history, "back").mockImplementation(() => {});
    const { result } = renderHook(() => useRoute());
    act(() => result.current.navigate({ view: "pinned" }));
    act(() => result.current.back());
    expect(goBack).toHaveBeenCalledTimes(1);
    act(() => {
      window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true }));
    });
    act(() => result.current.back());
    expect(goBack).toHaveBeenCalledTimes(2);
    goBack.mockRestore();
  });

  test("the pageshow listener is removed with the others", () => {
    const remove = vi.spyOn(window, "removeEventListener");
    const { unmount } = renderHook(() => useRoute());
    unmount();
    expect(remove.mock.calls.map((c) => c[0])).toEqual(expect.arrayContaining(["hashchange", "popstate", "pageshow"]));
    remove.mockRestore();
  });

  test("origin says whether the app or the address bar made the last change", () => {
    const goBack = vi.spyOn(history, "back").mockImplementation(() => {});
    const { result } = renderHook(() => useRoute());
    expect(result.current.origin).toBe("address");
    act(() => result.current.navigate({ view: "settings" }));
    expect(result.current.origin).toBe("app");
    act(() => {
      history.pushState(null, "", "#/pinned");
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(result.current.origin).toBe("address");
    act(() => result.current.navigate({ view: "machine", name: "thinkpad" }));
    act(() => {
      history.replaceState({ dropIndex: 1 }, "", "#/pinned"); // the browser's Back button
      window.dispatchEvent(new PopStateEvent("popstate", { state: history.state }));
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(result.current.origin).toBe("address");
    goBack.mockRestore();
  });
  test("after a back() that did nothing, a link or a typed address counts as the address's", () => {
    const goBack = vi.spyOn(history, "back").mockImplementation(() => {}); // the browser drops it
    const { result } = renderHook(() => useRoute());
    act(() => result.current.navigate({ view: "settings" }));
    act(() => result.current.back());
    act(() => {
      history.pushState(null, "", "#/pinned"); // a fresh entry: a link or the address bar
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(result.current.route).toEqual({ view: "pinned" });
    expect(result.current.origin).toBe("address");
    // The pending back() is over: Back works again.
    act(() => result.current.back());
    expect(goBack).toHaveBeenCalledTimes(2);
  });
  test("a change that back() asked for counts as the app's", () => {
    const goBack = vi.spyOn(history, "back").mockImplementation(() => {});
    const { result } = renderHook(() => useRoute());
    act(() => result.current.navigate({ view: "settings" }));
    act(() => result.current.back());
    act(() => {
      history.replaceState({ dropIndex: 0 }, "", "#/"); // where history.back() lands
      window.dispatchEvent(new PopStateEvent("popstate", { state: history.state }));
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(result.current.route).toEqual({ view: "feed" });
    expect(result.current.origin).toBe("app");
    goBack.mockRestore();
  });
});
