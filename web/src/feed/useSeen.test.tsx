import { act, fireEvent, render, screen } from "@testing-library/react";
import { useRef } from "react";
import { DEVICE_KEY } from "../api/client";
import { onSeenRecorded, SEEN_AFTER_MS, useSeen } from "./useSeen";

const ID = "01JF0000000000000000SEEN01";
const SEEN_URL = (id: string) => `/api/v1/items/${id}/seen`;

/** What an `IntersectionObserver` callback gets, from the few figures these tests set. */
interface Sighting {
  isIntersecting: boolean;
  intersectionRatio: number;
  /** How much of the viewport the visible part of the card covers, in px. */
  height?: number;
  viewport?: number;
}

/** A controllable `IntersectionObserver`: `observers` holds every one made, `show` reports on each. */
let observers: FakeObserver[];
class FakeObserver {
  readonly targets: Element[] = [];
  disconnected = false;
  constructor(
    readonly callback: IntersectionObserverCallback,
    readonly options?: IntersectionObserverInit,
  ) {
    observers.push(this);
  }
  observe(el: Element) {
    this.targets.push(el);
  }
  unobserve() {}
  disconnect() {
    this.disconnected = true;
  }
  takeRecords() {
    return [];
  }
  report(s: Sighting) {
    const viewport = s.viewport ?? 800;
    const entry = {
      isIntersecting: s.isIntersecting,
      intersectionRatio: s.intersectionRatio,
      intersectionRect: { height: s.height ?? 0 },
      rootBounds: { height: viewport },
      target: this.targets[0],
    } as unknown as IntersectionObserverEntry;
    act(() => this.callback([entry], this as unknown as IntersectionObserver));
  }
}

/** Reports `s` on every live observer (one per card). */
function show(s: Sighting, which = observers.filter((o) => !o.disconnected)) {
  for (const o of which) o.report(s);
}
const ON = { isIntersecting: true, intersectionRatio: 0.6 };
const OFF = { isIntersecting: false, intersectionRatio: 0 };

let focused: boolean;
let visibility: DocumentVisibilityState;
let fetchMock: ReturnType<typeof vi.fn<(url: string, init?: RequestInit) => Promise<Response>>>;
let answer: () => Response;
const seenCalls = (id = ID) =>
  fetchMock.mock.calls.filter((c) => c[0] === SEEN_URL(id) && c[1]?.method === "PUT");

function Card({ itemId = ID, active = true, onSeen = () => {} }: { itemId?: string; active?: boolean; onSeen?: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  const markSeen = useSeen(ref, { itemId, active, onSeen });
  return (
    <div ref={ref} data-testid={`card-${itemId}`}>
      <button type="button" onClick={markSeen}>
        Act {itemId}
      </button>
    </div>
  );
}

/** Lets the PUT's answer reach the hook. */
async function answered() {
  await act(async () => {});
}
function advance(ms: number) {
  act(() => vi.advanceTimersByTime(ms));
}
function blur() {
  focused = false;
  fireEvent.blur(window);
}
function focus() {
  focused = true;
  fireEvent.focus(window);
}
function setVisibility(v: DocumentVisibilityState) {
  visibility = v;
  fireEvent(document, new Event("visibilitychange"));
}

beforeEach(() => {
  observers = [];
  focused = true;
  visibility = "visible";
  answer = () => new Response(JSON.stringify({ item_id: ID, seen_at: "2026-12-14T10:43:00Z" }), { status: 200 });
  fetchMock = vi.fn(async () => answer());
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("IntersectionObserver", FakeObserver);
  vi.spyOn(document, "hasFocus").mockImplementation(() => focused);
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility });
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
  vi.restoreAllMocks();
  delete (document as { visibilityState?: unknown }).visibilityState;
});

test("two seconds on screen in a focused, visible window marks it seen once", async () => {
  const onSeen = vi.fn();
  render(<Card onSeen={onSeen} />);
  show(ON);
  advance(SEEN_AFTER_MS - 1);
  expect(seenCalls()).toHaveLength(0);
  advance(1);
  expect(seenCalls()).toHaveLength(1);
  expect(seenCalls()[0][1]?.body).toBe("{}");
  await answered();
  expect(onSeen).toHaveBeenCalledTimes(1);
  // Still on screen, still the same card: nothing more is sent.
  advance(10_000);
  show(OFF);
  show(ON);
  advance(10_000);
  expect(seenCalls()).toHaveLength(1);
});

test("a blur or a hidden tab restarts the clock", () => {
  render(<Card />);
  show(ON);
  advance(1500);
  blur();
  advance(1000);
  focus();
  advance(SEEN_AFTER_MS - 1);
  expect(seenCalls()).toHaveLength(0);
  advance(1);
  expect(seenCalls()).toHaveLength(1);
});

test("a tab in the background restarts the clock too", () => {
  render(<Card />);
  show(ON);
  advance(1500);
  setVisibility("hidden");
  advance(5000);
  expect(seenCalls()).toHaveLength(0);
  setVisibility("visible");
  advance(SEEN_AFTER_MS - 1);
  expect(seenCalls()).toHaveLength(0);
  advance(1);
  expect(seenCalls()).toHaveLength(1);
});

test("a window without focus never starts the clock", () => {
  focused = false;
  render(<Card />);
  show(ON);
  advance(10_000);
  expect(seenCalls()).toHaveLength(0);
  focus();
  advance(SEEN_AFTER_MS);
  expect(seenCalls()).toHaveLength(1);
});

test("scrolling away before two seconds does nothing", () => {
  render(<Card />);
  show(ON);
  advance(1500);
  show(OFF);
  advance(10_000);
  expect(seenCalls()).toHaveLength(0);
  // Less than half of it in view is not on screen either.
  show({ isIntersecting: true, intersectionRatio: 0.4, height: 120 });
  advance(10_000);
  expect(seenCalls()).toHaveLength(0);
});

test("a tall card covering half the viewport counts as on screen", () => {
  render(<Card />);
  show({ isIntersecting: true, intersectionRatio: 0.3, height: 400, viewport: 800 });
  advance(SEEN_AFTER_MS);
  expect(seenCalls()).toHaveLength(1);
  // The observer is told to report small steps, so a tall card's coverage is followed as it scrolls.
  expect(observers[0].options?.threshold).toEqual(expect.arrayContaining([0, 0.5, 1]));
});

test("inactive (already seen or not for this device) never observes", () => {
  render(<Card active={false} />);
  expect(observers).toHaveLength(0);
  advance(10_000);
  fireEvent.click(screen.getByRole("button"));
  expect(seenCalls()).toHaveLength(0);
});

test("turning inactive or unmounting stops the clock and the observer", () => {
  const { rerender, unmount } = render(<Card />);
  show(ON);
  advance(1500);
  rerender(<Card active={false} />);
  expect(observers[0].disconnected).toBe(true);
  advance(10_000);
  expect(seenCalls()).toHaveLength(0);

  rerender(<Card />);
  show(ON);
  advance(1500);
  unmount();
  advance(10_000);
  expect(seenCalls()).toHaveLength(0);
  expect(observers.every((o) => o.disconnected)).toBe(true);
});

test("several cards on screen each run their own clock and each send one PUT", () => {
  const A = "01JF0000000000000000SEEN0A";
  const B = "01JF0000000000000000SEEN0B";
  render(
    <>
      <Card itemId={A} />
      <Card itemId={B} />
    </>,
  );
  const [a, b] = observers;
  show(ON, [a]);
  advance(1000);
  show(ON, [b]);
  advance(1000);
  expect(seenCalls(A)).toHaveLength(1);
  expect(seenCalls(B)).toHaveLength(0);
  advance(1000);
  expect(seenCalls(A)).toHaveLength(1);
  expect(seenCalls(B)).toHaveLength(1);
});

test("a card in a hidden view or under an inert layer is not on screen, whatever the observer says", async () => {
  const { container } = render(<Card />);
  const card = screen.getByTestId(`card-${ID}`);
  const layer = container; // stands in for the shell (inert under a dialog) or the hidden feed view

  layer.setAttribute("hidden", "");
  show(ON);
  advance(10_000);
  expect(seenCalls()).toHaveLength(0);

  layer.removeAttribute("hidden");
  await act(async () => {}); // the attribute change is noticed
  advance(1500);
  layer.setAttribute("inert", ""); // a dialog opens over it mid-clock
  await act(async () => {});
  advance(10_000);
  expect(seenCalls()).toHaveLength(0);

  layer.removeAttribute("inert");
  await act(async () => {});
  advance(SEEN_AFTER_MS);
  expect(seenCalls()).toHaveLength(1);
  expect(card).toBeInTheDocument();
});

test("a PUT that fails is tried again at the next qualifying moment, not in a loop", async () => {
  const onSeen = vi.fn();
  answer = () => new Response(JSON.stringify({ error: { code: "internal", message: "No." } }), { status: 500 });
  render(<Card onSeen={onSeen} />);
  show(ON);
  advance(SEEN_AFTER_MS);
  await answered();
  expect(seenCalls()).toHaveLength(1);
  advance(60_000); // still on screen: no retry by itself
  expect(seenCalls()).toHaveLength(1);
  expect(onSeen).not.toHaveBeenCalled();

  answer = () => new Response(JSON.stringify({ item_id: ID, seen_at: "2026-12-14T10:43:00Z" }), { status: 200 });
  show(OFF);
  show(ON);
  advance(SEEN_AFTER_MS);
  await answered();
  expect(seenCalls()).toHaveLength(2);
  expect(onSeen).toHaveBeenCalledTimes(1);
});

test("markSeen sends at once, once, and the clock sends nothing more", async () => {
  const onSeen = vi.fn();
  render(<Card onSeen={onSeen} />);
  show(ON);
  fireEvent.click(screen.getByRole("button"));
  fireEvent.click(screen.getByRole("button"));
  expect(seenCalls()).toHaveLength(1);
  advance(SEEN_AFTER_MS);
  expect(seenCalls()).toHaveLength(1);
  await answered();
  expect(onSeen).toHaveBeenCalledTimes(1);
});

test("after a failed markSeen, the next use sends again", async () => {
  answer = () => new Response(null, { status: 503 });
  render(<Card />);
  fireEvent.click(screen.getByRole("button"));
  await answered();
  answer = () => new Response(JSON.stringify({ item_id: ID, seen_at: null }), { status: 200 });
  fireEvent.click(screen.getByRole("button"));
  expect(seenCalls()).toHaveLength(2);
});

test("without IntersectionObserver a card is never seen by the clock, but using it still marks it", () => {
  vi.stubGlobal("IntersectionObserver", undefined);
  render(<Card />);
  advance(10_000);
  expect(seenCalls()).toHaveLength(0);
  fireEvent.click(screen.getByRole("button"));
  expect(seenCalls()).toHaveLength(1);
});

// ---- Fix round 1 -----------------------------------------------------------------------------

test("an answer with seen_at null leaves it unread, and nothing more is sent for it", async () => {
  const onSeen = vi.fn();
  answer = () => new Response(JSON.stringify({ item_id: ID, seen_at: null }), { status: 200 });
  render(<Card onSeen={onSeen} />);
  show(ON);
  advance(SEEN_AFTER_MS);
  await answered();
  expect(onSeen).not.toHaveBeenCalled();
  show(OFF);
  show(ON);
  advance(10_000);
  fireEvent.click(screen.getByRole("button"));
  expect(seenCalls()).toHaveLength(1);
});

test("a recorded answer is announced with the device it was sent for; an unrecorded one is not", async () => {
  const heard = vi.fn();
  const stop = onSeenRecorded(heard);
  localStorage.setItem(DEVICE_KEY, "01JF00000000000000000LARK0");
  try {
    render(<Card />);
    fireEvent.click(screen.getByRole("button"));
    await answered();
    expect(heard).toHaveBeenCalledWith({ itemId: ID, device: "01JF00000000000000000LARK0" });

    const B = "01JF0000000000000000SEEN0B";
    answer = () => new Response(JSON.stringify({ item_id: B, seen_at: null }), { status: 200 });
    render(<Card itemId={B} />);
    fireEvent.click(screen.getByRole("button", { name: `Act ${B}` }));
    await answered();
    expect(heard).toHaveBeenCalledTimes(1);
  } finally {
    stop();
    localStorage.removeItem(DEVICE_KEY);
  }
});

describe("a card in a scrolling feed", () => {
  /** The feed: a scroll container 600 px tall in a 1000 px window. */
  function inFeed() {
    const result = render(
      <div data-testid="feed" style={{ overflowY: "auto" }}>
        <Card />
      </div>,
    );
    const feed = screen.getByTestId("feed");
    const card = screen.getByTestId(`card-${ID}`);
    vi.spyOn(feed, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 800, 600));
    vi.stubGlobal("innerHeight", 1000);
    return { ...result, feed, card };
  }
  /** Scrolls the feed so the card's box is `top`..`top + height`. */
  function scrollCard(feed: HTMLElement, card: HTMLElement, top: number, height: number) {
    vi.spyOn(card, "getBoundingClientRect").mockReturnValue(new DOMRect(0, top, 800, height));
    fireEvent.scroll(feed);
  }

  test("is observed against the feed's own scroll area, not the window", () => {
    const { feed } = inFeed();
    expect(observers[0].options?.root).toBe(feed);
  });

  test("a card several viewports tall becomes seen once it covers half the feed, scrolled slowly", () => {
    const { feed, card } = inFeed();
    const tall = 6 * 600;
    // It comes in at the bottom: the observer's last word is a small fraction of the card.
    scrollCard(feed, card, 560, tall);
    show({ isIntersecting: true, intersectionRatio: 0.05, height: 40, viewport: 600 });
    advance(10_000);
    expect(seenCalls()).toHaveLength(0);
    // Scrolled on with no threshold crossed: 280 px visible, under half the feed.
    scrollCard(feed, card, 320, tall);
    advance(10_000);
    expect(seenCalls()).toHaveLength(0);
    // 350 px: over half of the 600 px feed (under half of the 1000 px window).
    scrollCard(feed, card, 250, tall);
    advance(SEEN_AFTER_MS - 1);
    expect(seenCalls()).toHaveLength(0);
    advance(1);
    expect(seenCalls()).toHaveLength(1);
  });

  test("scrolled back below half before two seconds: the clock stops", () => {
    const { feed, card } = inFeed();
    const tall = 6 * 600;
    show({ isIntersecting: true, intersectionRatio: 0.05, height: 40, viewport: 600 });
    scrollCard(feed, card, 250, tall);
    advance(1500);
    scrollCard(feed, card, 400, tall);
    advance(10_000);
    expect(seenCalls()).toHaveLength(0);
  });
});

test("after a seen_at null answer, a card that stops and starts being for this device sends again", async () => {
  answer = () => new Response(JSON.stringify({ item_id: ID, seen_at: null }), { status: 200 });
  const { rerender } = render(<Card />);
  show(ON);
  advance(SEEN_AFTER_MS);
  await answered();
  expect(seenCalls()).toHaveLength(1);
  rerender(<Card active={false} />); // its delivery to this device was cancelled
  answer = () => new Response(JSON.stringify({ item_id: ID, seen_at: "2026-12-14T10:43:00Z" }), { status: 200 });
  rerender(<Card />); // and it was delivered to this device later
  show(ON);
  advance(SEEN_AFTER_MS);
  await answered();
  expect(seenCalls()).toHaveLength(2);
});
