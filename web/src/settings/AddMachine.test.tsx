import { act, fireEvent, render, screen } from "@testing-library/react";
import type { EnrollCode } from "../api/types";
import { AddMachine } from "./AddMachine";

const TEN_MIN = 10 * 60 * 1000;
const COMMAND = "drop enroll --server https://host.example.ts.net:8443 7K2QM-X94TD";
const INSTALL = 'uv tool install "nth-drop @ https://host.example.ts.net:8443/client/nth_drop-0.2.0-py3-none-any.whl"';

const code = (over: Partial<EnrollCode> = {}): EnrollCode => ({
  code: "7K2QM-X94TD",
  expires_at: new Date(Date.now() + TEN_MIN).toISOString().replace(/\.\d{3}Z$/, "Z"),
  command: COMMAND,
  server_url: "https://host.example.ts.net:8443",
  install: INSTALL,
  ...over,
});

function serve(body: () => EnrollCode) {
  const f = vi.fn(async (_url: string, _init: RequestInit) => new Response(JSON.stringify(body()), { status: 201 }));
  vi.stubGlobal("fetch", f);
  return f;
}

afterEach(() => {
  vi.unstubAllGlobals(); // first: a stubbed setTimeout restores the fake one it replaced
  vi.useRealTimers();
});

test("nothing is asked of the server until the owner asks for a code", () => {
  const f = serve(() => code());
  render(<AddMachine />);
  expect(
    screen.getByText("Install Drop on the machine, then run the command there. The code works once, for ten minutes."),
  ).toBeVisible();
  expect(screen.getByRole("button", { name: "Create a code" })).toBeVisible();
  expect(f).not.toHaveBeenCalled();
});

test("creates a code and shows the command to run", async () => {
  const f = serve(() => code());
  render(<AddMachine />);
  fireEvent.click(screen.getByRole("button", { name: "Create a code" }));
  expect(await screen.findByText("7K2QM-X94TD")).toBeVisible();
  expect(screen.getByText(COMMAND)).toBeVisible();
  expect(screen.getByText(INSTALL)).toBeVisible();
  expect(screen.getAllByRole("button", { name: "Copy" })).toHaveLength(2);
  expect(screen.getByText("Expires in 10 min")).toBeVisible();

  const [url, init] = f.mock.calls[0];
  expect(url).toBe("/api/v1/enroll-codes");
  expect(init.method).toBe("POST");
  expect(init.body).toBe("{}");
  expect(new Headers(init.headers).get("Content-Type")).toBe("application/json");
});

test("Copy puts the command on the clipboard", async () => {
  serve(() => code({ install: null }));
  const writeText = vi.fn(async () => {});
  vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
  render(<AddMachine />);
  fireEvent.click(screen.getByRole("button", { name: "Create a code" }));
  fireEvent.click(await screen.findByRole("button", { name: "Copy" }));
  expect(writeText).toHaveBeenCalledWith(COMMAND);
  expect(await screen.findByText("Copied")).toBeVisible();
});

/**
 * Fake time, moved only by the test (no `shouldAdvanceTime`). Testing Library advances fake
 * timers through a `jest` global while it waits; this gives it vitest's.
 */
function fakeClock() {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
  vi.stubGlobal("jest", { advanceTimersByTime: (ms: number) => vi.advanceTimersByTime(ms) });
}
const iso = (ms: number) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, "Z");

/** Asks for a code and waits until it is shown and its countdown is running. */
async function receive(button = "Create a code") {
  fireEvent.click(screen.getByRole("button", { name: button }));
  expect(await screen.findByText("Expires in 10 min")).toBeVisible();
  await vi.waitFor(() => expect(vi.getTimerCount()).toBeGreaterThan(0));
}
const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

test("the countdown goes down; an expired code says so, is gone, and another can be made", async () => {
  fakeClock();
  serve(() => code());
  render(<AddMachine />);
  await receive();
  expect(screen.queryByRole("button", { name: /Create/ })).toBeNull();

  await advance(4 * 60 * 1000 + 1000);
  expect(screen.getByText("Expires in 6 min")).toBeVisible();

  await advance(6 * 60 * 1000);
  expect(screen.getByText("This code has expired.")).toBeVisible();
  expect(screen.queryByText("7K2QM-X94TD")).toBeNull();
  expect(screen.queryByText(COMMAND)).toBeNull();
  expect(screen.queryByText(/Expires in/)).toBeNull();
  expect(screen.getByRole("button", { name: "Create another code" })).toBeVisible();

  await receive("Create another code");
  expect(screen.queryByText("This code has expired.")).toBeNull();
});

test.each([
  ["15 minutes fast", 15],
  ["15 minutes slow", -15],
])("a browser clock %s still gives the code the server's ten minutes", async (_name, skew) => {
  fakeClock();
  const server = Date.now();
  vi.setSystemTime(server + skew * 60_000);
  serve(() => code({ expires_at: iso(server + TEN_MIN) }));
  render(<AddMachine />);
  await receive();
  await advance(9 * 60 * 1000 + 1000);
  expect(screen.getByText("Expires in 1 min")).toBeVisible();
  expect(screen.getByText("7K2QM-X94TD")).toBeVisible();
  await advance(60 * 1000);
  expect(screen.getByText("This code has expired.")).toBeVisible();
});

test("an expiry the server gives as sooner than ten minutes is kept", async () => {
  fakeClock();
  serve(() => code({ expires_at: iso(Date.now() + 3 * 60 * 1000) }));
  render(<AddMachine />);
  fireEvent.click(screen.getByRole("button", { name: "Create a code" }));
  expect(await screen.findByText("Expires in 3 min")).toBeVisible();
  await advance(3 * 60 * 1000);
  expect(screen.getByText("This code has expired.")).toBeVisible();
});

test("an expiry that is not a time counts ten minutes and never schedules a NaN delay", async () => {
  fakeClock();
  const delays: unknown[] = [];
  const fakeSetTimeout = globalThis.setTimeout;
  const recording = (f: () => void, ms?: number) => {
    delays.push(ms);
    return fakeSetTimeout(f, ms);
  };
  // `clock` is how Testing Library tells fake timers from real ones.
  vi.stubGlobal("setTimeout", Object.assign(recording, { clock: (fakeSetTimeout as unknown as { clock: unknown }).clock }));
  serve(() => code({ expires_at: "not a time" }));
  render(<AddMachine />);
  await receive();
  expect(screen.queryByText(/NaN/)).toBeNull();
  await advance(10 * 60 * 1000);
  expect(screen.getByText("This code has expired.")).toBeVisible();
  expect(delays.length).toBeGreaterThan(0);
  expect(delays.every((ms) => ms === undefined || Number.isFinite(ms))).toBe(true);
});

test("no install line when the server has none", async () => {
  serve(() => code({ command: "drop enroll 7K2QM-X94TD", server_url: null, install: null }));
  render(<AddMachine />);
  fireEvent.click(screen.getByRole("button", { name: "Create a code" }));
  expect(await screen.findByText("drop enroll 7K2QM-X94TD")).toBeVisible();
  expect(screen.queryByText(/uv tool install/)).toBeNull();
  expect(screen.getAllByRole("button", { name: "Copy" })).toHaveLength(1);
});

test("a refusal shows the server's message and keeps the button", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(JSON.stringify({ error: { code: "busy", message: "Try again in a moment." } }), { status: 503 }),
    ),
  );
  render(<AddMachine />);
  fireEvent.click(screen.getByRole("button", { name: "Create a code" }));
  expect(await screen.findByText("Try again in a moment.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Create a code" })).toBeEnabled();
});

test("the code is not kept anywhere but on screen", async () => {
  serve(() => code());
  const { unmount } = render(<AddMachine />);
  fireEvent.click(screen.getByRole("button", { name: "Create a code" }));
  await screen.findByText("7K2QM-X94TD");
  expect(location.href).not.toContain("7K2QM");
  expect(JSON.stringify({ ...localStorage })).not.toContain("7K2QM");
  expect(JSON.stringify({ ...sessionStorage })).not.toContain("7K2QM");
  unmount();
  render(<AddMachine />);
  expect(screen.queryByText("7K2QM-X94TD")).toBeNull();
  expect(screen.getByRole("button", { name: "Create a code" })).toBeVisible();
});
