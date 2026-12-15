import { act, renderHook } from "@testing-library/react";
import type { Device, DeviceInfo } from "../api/types";
import { LIMITS, makeMe } from "../test/factories";
import { REFRESH_DEBOUNCE_MS, useDevices, useFigures } from "./useDevices";

const THINKPAD: DeviceInfo = {
  id: "01JF0000000000000000THINKP",
  name: "thinkpad",
  kind: "machine",
  platform: "linux",
  created_at: "2026-12-14T10:00:00Z",
  last_seen_at: "2026-12-14T10:40:00Z",
  aliases: [],
  online: true,
  agent: null,
  push: false,
};

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const failure = () => json(500, { error: { code: "internal", message: "Something went wrong." } });

let fetchMock: ReturnType<typeof vi.fn<(url: string) => Promise<Response>>>;
function serve(handler: (url: string) => Response) {
  fetchMock = vi.fn(async (url: string) => handler(url));
  vi.stubGlobal("fetch", fetchMock);
}
const calls = (url: string) => fetchMock.mock.calls.filter((c) => c[0] === url).length;

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

test("the debounce is half a second", () => {
  expect(REFRESH_DEBOUNCE_MS).toBe(500);
});

test("a failing /devices gives error and no list, and reload() fetches again", async () => {
  let fail = true;
  serve(() => (fail ? failure() : json(200, { devices: [THINKPAD] })));
  const { result } = renderHook(() => useDevices(0));
  await vi.waitFor(() => expect(result.current.error).toBe(true));
  expect(result.current.devices).toBeNull();

  fail = false;
  act(() => result.current.reload());
  await vi.waitFor(() => expect(result.current.devices).toEqual([THINKPAD]));
  expect(result.current.error).toBe(false);
  expect(calls("/api/v1/devices")).toBe(2);
});

test("a refresh that fails keeps the last list and reports the error", async () => {
  let fail = false;
  serve(() => (fail ? failure() : json(200, { devices: [THINKPAD] })));
  const { result } = renderHook(() => useDevices(0));
  await vi.waitFor(() => expect(result.current.devices).toEqual([THINKPAD]));
  fail = true;
  act(() => result.current.reload());
  await vi.waitFor(() => expect(result.current.error).toBe(true));
  expect(result.current.devices).toEqual([THINKPAD]);
});

test("ten bumps within 500 ms make one /devices request, 500 ms after the last; the first load is immediate", async () => {
  vi.useFakeTimers();
  serve(() => json(200, { devices: [THINKPAD] }));
  const { result, rerender } = renderHook(({ k }) => useDevices(k), { initialProps: { k: 0 } });
  await act(() => vi.advanceTimersByTimeAsync(0));
  expect(calls("/api/v1/devices")).toBe(1);
  expect(result.current.devices).toEqual([THINKPAD]);

  for (let k = 1; k <= 10; k++) {
    rerender({ k });
    await act(() => vi.advanceTimersByTimeAsync(40));
  }
  // The last bump was 40 ms ago.
  await act(() => vi.advanceTimersByTimeAsync(REFRESH_DEBOUNCE_MS - 41));
  expect(calls("/api/v1/devices")).toBe(1);
  await act(() => vi.advanceTimersByTimeAsync(1));
  expect(calls("/api/v1/devices")).toBe(2);
  await act(() => vi.advanceTimersByTimeAsync(5000));
  expect(calls("/api/v1/devices")).toBe(2);
});

test("reload() is not debounced", async () => {
  vi.useFakeTimers();
  serve(() => json(200, { devices: [THINKPAD] }));
  const { result } = renderHook(() => useDevices(0));
  await act(() => vi.advanceTimersByTimeAsync(0));
  act(() => result.current.reload());
  await act(() => vi.advanceTimersByTimeAsync(0));
  expect(calls("/api/v1/devices")).toBe(2);
});

test("unmounting while a debounced refetch is pending makes no request", async () => {
  vi.useFakeTimers();
  serve(() => json(200, { devices: [THINKPAD] }));
  const { rerender, unmount } = renderHook(({ k }) => useDevices(k), { initialProps: { k: 0 } });
  await act(() => vi.advanceTimersByTimeAsync(0));
  expect(calls("/api/v1/devices")).toBe(1);
  rerender({ k: 1 });
  await act(() => vi.advanceTimersByTimeAsync(REFRESH_DEBOUNCE_MS - 100));
  unmount();
  await act(() => vi.advanceTimersByTimeAsync(5000));
  expect(calls("/api/v1/devices")).toBe(1);
});

test("an answer that arrives after a newer one does not replace it", async () => {
  const answers: ((r: Response) => void)[] = [];
  fetchMock = vi.fn(() => new Promise<Response>((resolve) => answers.push(resolve)));
  vi.stubGlobal("fetch", fetchMock);
  const { result } = renderHook(() => useDevices(0));
  act(() => result.current.reload());
  expect(answers).toHaveLength(2);
  await act(async () => answers[1](json(200, { devices: [THINKPAD] })));
  await act(async () => answers[0](json(200, { devices: [] })));
  expect(result.current.devices).toEqual([THINKPAD]);
});

test("useFigures follows the same rule: one /me for a burst, the first load immediate", async () => {
  vi.useFakeTimers();
  let pinned = 2;
  serve(() => json(200, makeMe({ server: { ...LIMITS, used_bytes: 1024 }, counts: { pinned, unread: 0 } })));
  const me = makeMe({ counts: { pinned: 1, unread: 0 } });
  const { result, rerender } = renderHook(({ k }) => useFigures(me, k), { initialProps: { k: 0 } });
  expect(result.current).toMatchObject({ server: LIMITS, pinned: 1, unread: 0 });
  await act(() => vi.advanceTimersByTimeAsync(0));
  expect(calls("/api/v1/me")).toBe(1);
  expect(result.current).toMatchObject({ server: { ...LIMITS, used_bytes: 1024 }, pinned: 2, unread: 0 });

  pinned = 0;
  for (let k = 1; k <= 10; k++) {
    rerender({ k });
    await act(() => vi.advanceTimersByTimeAsync(40));
  }
  expect(calls("/api/v1/me")).toBe(1);
  await act(() => vi.advanceTimersByTimeAsync(REFRESH_DEBOUNCE_MS));
  expect(calls("/api/v1/me")).toBe(2);
  expect(result.current.pinned).toBe(0);
});

test("useFigures keeps the last figures when /me fails", async () => {
  serve(() => failure());
  const me = makeMe({ counts: { pinned: 3, unread: 0 } });
  const { result } = renderHook(() => useFigures(me, 0));
  await vi.waitFor(() => expect(calls("/api/v1/me")).toBe(1));
  await act(async () => {});
  expect(result.current).toMatchObject({ server: LIMITS, pinned: 3, unread: 0 });
});

test("useFigures: the unread count is the device's own; a new device fetches /me at once and shows 0 until it answers", async () => {
  vi.useFakeTimers();
  const LARK: Device = { id: "01JF00000000000000000LARK0", name: "lark-server", kind: "machine" };
  const PC: Device = { id: "01JF0000000000000000000ME0", name: "mf-pc", kind: "browser" };
  const unread: Record<string, number> = { [LARK.id]: 4, [PC.id]: 0 };
  let device = LARK;
  let answer: (() => void) | null = null;
  fetchMock = vi.fn(async () => {
    const asked = device;
    if (asked === PC) await new Promise<void>((done) => (answer = done)); // held until released
    return json(200, makeMe({ device: asked, counts: { pinned: 0, unread: unread[asked.id] } }));
  });
  vi.stubGlobal("fetch", fetchMock);
  const opened = makeMe({ device: LARK, counts: { pinned: 0, unread: 3 } });
  const { result, rerender } = renderHook(({ me }) => useFigures(me, 0), { initialProps: { me: opened } });
  expect(result.current.unread).toBe(3); // the copy the app was opened with, for lark-server
  await act(() => vi.advanceTimersByTimeAsync(0));
  expect(result.current.unread).toBe(4);

  // "Not on a machine": the shown device changes, its counts are not lark-server's.
  device = PC;
  rerender({ me: { ...opened, device: PC } });
  await act(() => vi.advanceTimersByTimeAsync(0));
  expect(calls("/api/v1/me")).toBe(2); // at once, not after the debounce
  expect(result.current.unread).toBe(0);
  unread[PC.id] = 2;
  await act(async () => answer?.());
  await act(() => vi.advanceTimersByTimeAsync(0));
  expect(result.current.unread).toBe(2);
});
