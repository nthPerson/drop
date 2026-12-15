import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { ACTION_TIMEOUT_MS, AnswerLostError, RequestTimeoutError } from "../api/client";
import { NoTokenError } from "../api/connector";
import { mcpUrl } from "../api/connector";
import {
  CONNECTOR_LOAD_FAILED,
  CONNECTOR_OFF_TEXT,
  CONNECTOR_REPLACE_TEXT,
  connectorErrorText,
  connectorSteps,
} from "../api/deliveries";
import type { ConnectorStatus } from "../api/types";
import { controls } from "../test/controls";
import { formatAgo } from "../lib/format";
import { Connector } from "./Connector";

const TOKEN = "dropc_Q2xhdWRlIGNvbm5lY3RvciB0b2tlbiBmb3IgdGVzdHM";
const NEW_TOKEN = "dropc_U2Vjb25kIHRva2VuIGFmdGVyIGEgcmVwbGFjZW1lbnQ";
const OFF: ConnectorStatus = {
  id: null,
  enabled: false,
  name: "Claude (claude.ai)",
  token_created_at: null,
  last_used_at: null,
};
const ON: ConnectorStatus = {
  id: "01JF0000000000000000CNNCTR",
  enabled: true,
  name: "Claude (claude.ai)",
  token_created_at: "2026-12-14T10:00:00Z",
  last_used_at: null,
};
const TURNED_OFF: ConnectorStatus = { ...ON, enabled: false };

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const GET = "GET /api/v1/connector";
const MINT = "POST /api/v1/connector/token";
const REVOKE = "DELETE /api/v1/connector/token";

type Handler = (init: RequestInit) => Response | Promise<Response>;

/** A server that answers the routes given, by method and path, and 404 for anything else. */
function serve(routes: Record<string, Handler>) {
  const f = vi.fn(async (url: string, init: RequestInit = {}) => {
    const handler = routes[`${init.method ?? "GET"} ${url}`];
    return handler ? handler(init) : json(404, { error: { code: "not_found", message: "Not found." } });
  });
  vi.stubGlobal("fetch", f);
  return f;
}
const callsTo = (f: ReturnType<typeof serve>, route: string) =>
  f.mock.calls.filter(([url, init]) => `${init?.method ?? "GET"} ${url}` === route);

/** A fetch that never answers, but rejects as a browser's does once its signal aborts. */
const hanging = (init: RequestInit) =>
  new Promise<Response>((_, reject) =>
    init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))),
  );

const section = () => screen.getByRole("region", { name: "Claude connector" });
const onSince = (c: ConnectorStatus) =>
  new Date(c.token_created_at ?? "").toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});
afterEach(() => {
  vi.unstubAllGlobals(); // first: a stubbed `jest` goes before the fake timers it drives
  vi.useRealTimers();
});

test("off: says what Claude can do and offers Create token", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ connector: { id: null, enabled: false,
    name: "Claude (claude.ai)", token_created_at: null, last_used_at: null } }), { status: 200 })));
  render(<Connector />);
  expect(await screen.findByText(
    "Claude can read the feed, post to it, and deliver to a machine's inbox folder. Nowhere else.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Create token" })).toBeEnabled();
  expect(screen.getByText("Not set up.")).toBeVisible();
});

test("on: says since when and when it was last used, with Replace token and Turn off", async () => {
  serve({ [GET]: () => json(200, { connector: ON }) });
  const { unmount } = render(<Connector />);
  expect(await screen.findByText(`On since ${onSince(ON)}. Last used never.`)).toBeVisible();
  expect(controls(section()).map((b) => b.textContent)).toEqual(["Replace token", "Turn off"]);
  unmount();

  const used = new Date(Date.now() - 5 * 60_000).toISOString();
  serve({ [GET]: () => json(200, { connector: { ...ON, last_used_at: used } }) });
  render(<Connector />);
  expect(await screen.findByText(`On since ${onSince(ON)}. Last used ${formatAgo(used, new Date())}.`)).toBeVisible();
});

test("a connector that was turned off reads as not set up", async () => {
  serve({ [GET]: () => json(200, { connector: TURNED_OFF }) });
  render(<Connector />);
  expect(await screen.findByText("Not set up.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Create token" })).toBeVisible();
});

test("minting shows the token once with Copy and the steps; Done forgets it", async () => {
  const f = serve({ [GET]: () => json(200, { connector: OFF }), [MINT]: () => json(201, { token: TOKEN, connector: ON }) });
  const writeText = vi.fn(async () => {});
  vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
  render(<Connector />);
  fireEvent.click(await screen.findByRole("button", { name: "Create token" }));

  const field = await screen.findByRole<HTMLInputElement>("textbox", { name: "Token" });
  expect(field).toHaveValue(TOKEN);
  expect(field).toHaveClass("token-field");
  expect(field).toHaveAttribute("readonly");
  expect(field).toHaveAttribute("autocomplete", "off");
  expect(field).toHaveAttribute("spellcheck", "false");
  // Focus goes to Copy, not the field: a screen reader would read the token out unasked.
  expect(field).not.toHaveFocus();
  expect(screen.getByRole("button", { name: "Copy" })).toHaveFocus();
  // What a screen reader hears with that focus: the button, then the "shown once" note.
  expect(screen.getByRole("button", { name: "Copy" })).toHaveAccessibleDescription(
    "This token is shown once. Drop keeps only a fingerprint of it.",
  );
  fireEvent.focus(field);
  expect(field.selectionEnd! - field.selectionStart!).toBe(0);
  const [, init] = callsTo(f, MINT)[0];
  expect(init?.body).toBe("{}");
  expect(new Headers(init?.headers).get("Content-Type")).toBe("application/json");

  const steps = section().querySelector("ol.connector-steps");
  expect([...(steps?.querySelectorAll("li") ?? [])].map((li) => li.textContent)).toEqual(
    connectorSteps(mcpUrl(location.origin)),
  );
  expect(screen.getByText("This token is shown once. Drop keeps only a fingerprint of it.")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Copy" }));
  expect(writeText).toHaveBeenCalledWith(TOKEN);

  // Shown, but kept nowhere but in the page.
  expect(location.href).not.toContain(TOKEN);
  expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain(TOKEN);

  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(document.body.innerHTML).not.toContain(TOKEN);
  expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain(TOKEN);
  expect(screen.getByText(`On since ${onSince(ON)}. Last used never.`)).toBeVisible();
  expect(screen.getByRole("button", { name: "Replace token" })).toHaveFocus();
});

test("leaving the section forgets the token", async () => {
  serve({ [GET]: () => json(200, { connector: OFF }), [MINT]: () => json(201, { token: TOKEN, connector: ON }) });
  const { unmount } = render(<Connector />);
  fireEvent.click(await screen.findByRole("button", { name: "Create token" }));
  await screen.findByRole("textbox", { name: "Token" });
  unmount();
  expect(document.body.innerHTML).not.toContain(TOKEN);

  serve({ [GET]: () => json(200, { connector: ON }) });
  render(<Connector />);
  expect(await screen.findByRole("button", { name: "Replace token" })).toBeVisible();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(document.body.innerHTML).not.toContain(TOKEN);
});

test("replace asks in place in a confirm-row and says queued deliveries are cancelled", async () => {
  const f = serve({ [GET]: () => json(200, { connector: ON }), [MINT]: () => json(201, { token: NEW_TOKEN, connector: ON }) });
  render(<Connector />);
  fireEvent.click(await screen.findByRole("button", { name: "Replace token" }));

  const confirm = screen.getByRole("group", { name: CONNECTOR_REPLACE_TEXT });
  expect(CONNECTOR_REPLACE_TEXT).toMatch(/queued deliveries are cancelled/);
  expect(confirm).toHaveClass("action-row", "confirm-row");
  expect(controls(confirm).map((b) => b.textContent)).toEqual(["Cancel", "Replace"]);
  expect(within(confirm).getByRole("button", { name: "Cancel" })).toHaveFocus();
  expect(screen.queryByRole("button", { name: "Replace token" })).toBeNull();
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(callsTo(f, MINT)).toHaveLength(0);

  fireEvent.click(within(confirm).getByRole("button", { name: "Replace" }));
  expect(await screen.findByRole("textbox", { name: "Token" })).toHaveValue(NEW_TOKEN);
  const copy = screen.getByRole("button", { name: "Copy" });
  expect(copy).toHaveFocus();
  expect(copy).toHaveAccessibleDescription("This token is shown once. Drop keeps only a fingerprint of it.");
  expect(callsTo(f, MINT)).toHaveLength(1);
  expect(screen.queryByRole("group")).toBeNull();
});

test("turn off asks in place; Cancel changes nothing", async () => {
  const f = serve({ [GET]: () => json(200, { connector: ON }), [REVOKE]: () => json(200, { connector: TURNED_OFF }) });
  render(<Connector />);
  fireEvent.click(await screen.findByRole("button", { name: "Turn off" }));

  let confirm = screen.getByRole("group", { name: CONNECTOR_OFF_TEXT });
  expect(CONNECTOR_OFF_TEXT).toMatch(/queued deliveries are cancelled/);
  expect(confirm).toHaveClass("action-row", "confirm-row");
  expect(controls(confirm).map((b) => b.textContent)).toEqual(["Cancel", "Turn off"]);
  fireEvent.click(within(confirm).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("group")).toBeNull();
  expect(screen.getByRole("button", { name: "Turn off" })).toHaveFocus();
  expect(screen.getByText(`On since ${onSince(ON)}. Last used never.`)).toBeVisible();
  expect(callsTo(f, REVOKE)).toHaveLength(0);

  fireEvent.click(screen.getByRole("button", { name: "Turn off" }));
  confirm = screen.getByRole("group", { name: CONNECTOR_OFF_TEXT });
  fireEvent.click(within(confirm).getByRole("button", { name: "Turn off" }));
  expect(await screen.findByText("Not set up.")).toBeVisible();
  expect(callsTo(f, REVOKE)).toHaveLength(1);
  expect(screen.getByRole("button", { name: "Create token" })).toHaveFocus();
});

test("a second press while a request is in flight sends nothing, and a held key presses nothing", async () => {
  const f = serve({ [GET]: () => json(200, { connector: OFF }), [MINT]: () => new Promise<Response>(() => {}) });
  render(<Connector />);
  const create = await screen.findByRole("button", { name: "Create token" });
  create.focus();
  act(() => {
    create.click();
    create.click();
  });
  expect(callsTo(f, MINT)).toHaveLength(1);
  expect(create).toHaveTextContent("Creating…");
  expect(create).toHaveAttribute("aria-disabled", "true");
  expect(create).not.toBeDisabled();
  expect(create).toHaveFocus();
  expect(fireEvent.keyDown(create, { key: "Enter", repeat: true })).toBe(false);
  fireEvent.click(create);
  expect(callsTo(f, MINT)).toHaveLength(1);
});

test("Replace and Turn off in flight: one request, Cancel ignored, the words say what is happening", async () => {
  const f = serve({
    [GET]: () => json(200, { connector: ON }),
    [MINT]: () => new Promise<Response>(() => {}),
    [REVOKE]: () => new Promise<Response>(() => {}),
  });
  const { unmount } = render(<Connector />);
  fireEvent.click(await screen.findByRole("button", { name: "Replace token" }));
  let confirm = screen.getByRole("group");
  const replace = within(confirm).getByRole("button", { name: "Replace" });
  act(() => {
    replace.click();
    replace.click();
  });
  expect(callsTo(f, MINT)).toHaveLength(1);
  expect(replace).toHaveTextContent("Replacing…");
  expect(replace).toHaveAttribute("aria-disabled", "true");
  expect(fireEvent.keyDown(replace, { key: " ", repeat: true })).toBe(false);
  fireEvent.click(within(confirm).getByRole("button", { name: "Cancel" }));
  expect(screen.getByRole("group")).toBe(confirm);
  unmount();

  render(<Connector />);
  fireEvent.click(await screen.findByRole("button", { name: "Turn off" }));
  confirm = screen.getByRole("group");
  const off = within(confirm).getByRole("button", { name: "Turn off" });
  act(() => {
    off.click();
    off.click();
  });
  expect(callsTo(f, REVOKE)).toHaveLength(1);
  expect(off).toHaveTextContent("Turning off…");
  expect(off).toHaveAttribute("aria-disabled", "true");
});

test("a request given up after ACTION_TIMEOUT_MS says so and reloads the status", async () => {
  let reloads = 0;
  const f = serve({
    [GET]: () => json(200, { connector: reloads++ === 0 ? OFF : ON }),
    [MINT]: hanging,
  });
  render(<Connector />);
  const create = await screen.findByRole("button", { name: "Create token" });
  // Fake only the timers, after the first render; Testing Library advances them through `jest`.
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  vi.stubGlobal("jest", { advanceTimersByTime: (ms: number) => vi.advanceTimersByTime(ms) });
  fireEvent.click(create);
  await act(() => vi.advanceTimersByTimeAsync(ACTION_TIMEOUT_MS - 1));
  expect(screen.queryByRole("alert")).toBeNull();
  await act(() => vi.advanceTimersByTimeAsync(1));

  expect(await screen.findByRole("alert")).toHaveTextContent(
    connectorErrorText(new RequestTimeoutError(), "create") ?? "",
  );
  // The server may have acted all the same: the status is asked for again, and shows it did.
  expect(await screen.findByRole("button", { name: "Replace token" })).toBeVisible();
  expect(callsTo(f, GET)).toHaveLength(2);
  expect(screen.queryByRole("textbox")).toBeNull();
});

test("a create whose answer was lost says the server may have acted and reloads the status", async () => {
  let reloads = 0;
  const f = serve({
    [GET]: () => json(200, { connector: reloads++ === 0 ? OFF : ON }),
    [MINT]: () => Promise.reject(new TypeError("Failed to fetch")),
  });
  render(<Connector />);
  fireEvent.click(await screen.findByRole("button", { name: "Create token" }));
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent(connectorErrorText(new AnswerLostError(), "create") ?? "");
  expect(alert).toHaveTextContent(/may have/);
  expect(await screen.findByRole("button", { name: "Replace token" })).toBeVisible();
  expect(callsTo(f, GET)).toHaveLength(2);
});

test("a refusal says why in a sentence and keeps the status", async () => {
  serve({
    [GET]: () => json(200, { connector: ON }),
    [REVOKE]: () => json(500, { error: { code: "internal", message: "Internal error." } }),
  });
  render(<Connector />);
  fireEvent.click(await screen.findByRole("button", { name: "Turn off" }));
  fireEvent.click(within(screen.getByRole("group")).getByRole("button", { name: "Turn off" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("the server had a problem");
  expect(screen.queryByRole("group")).toBeNull();
  expect(screen.getByRole("button", { name: "Turn off" })).toHaveFocus();
});

test("signed out: no sentence of its own (the app-wide banner says so)", async () => {
  serve({ [GET]: () => json(200, { connector: OFF }), [MINT]: () => json(401, {}) });
  render(<Connector />);
  const create = await screen.findByRole("button", { name: "Create token" });
  fireEvent.click(create);
  await vi.waitFor(() => expect(create).not.toHaveAttribute("aria-disabled"));
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a status that cannot be loaded says so, with Try again", async () => {
  let calls = 0;
  serve({ [GET]: () => (calls++ === 0 ? json(500, {}) : json(200, { connector: OFF })) });
  render(<Connector />);
  expect(await screen.findByText(CONNECTOR_LOAD_FAILED)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Create token" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("button", { name: "Create token" })).toBeVisible();
  expect(screen.queryByText(CONNECTOR_LOAD_FAILED)).toBeNull();
});

test("an answer that is not the connector's status counts as a failed load", async () => {
  serve({ [GET]: () => json(200, { id: "01JF0000000000000000000ME0", name: "mf-pc", kind: "browser" }) });
  render(<Connector />);
  expect(await screen.findByText(CONNECTOR_LOAD_FAILED)).toBeVisible();
});

test("mcpUrl adds -mcp to the first label", () => {
  expect(mcpUrl("https://drop.example.com")).toBe("https://drop-mcp.example.com/mcp");
  expect(mcpUrl("https://drop.example.com/")).toBe("https://drop-mcp.example.com/mcp");
  expect(mcpUrl("http://127.0.0.1:8760")).toBeNull();
  expect(mcpUrl("http://localhost:8760")).toBeNull();
  expect(mcpUrl("http://[::1]:8760")).toBeNull();
  expect(mcpUrl("not an origin")).toBeNull();
  expect(connectorSteps(null)[1]).toBe("URL: the connector's own address, ending in /mcp (docs/SETUP.md, Part I)");
  expect(connectorSteps("https://drop-mcp.example.com/mcp")[1]).toBe("URL: https://drop-mcp.example.com/mcp");
});

test("all controls are buttons or inputs", async () => {
  serve({ [GET]: () => json(200, { connector: OFF }), [MINT]: () => json(201, { token: TOKEN, connector: ON }) });
  render(<Connector />);
  const check = () => {
    const el = section();
    expect(controls(el).every((c) => c.tagName === "BUTTON" && c.getAttribute("type") === "button")).toBe(true);
    expect(el.querySelectorAll("a, [onclick], [style]")).toHaveLength(0);
    for (const input of el.querySelectorAll("input")) expect(input).toHaveAttribute("readonly");
  };
  fireEvent.click(await screen.findByRole("button", { name: "Create token" }));
  check();
  await screen.findByRole("textbox", { name: "Token" });
  check();
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  check();
  fireEvent.click(screen.getByRole("button", { name: "Turn off" }));
  check();
});

// Fix round 1 (review of Task 7a).

test("M1: a token whose status beside it is malformed is still shown, and the status is loaded again", async () => {
  let gets = 0;
  const f = serve({
    [GET]: () => json(200, { connector: gets++ === 0 ? OFF : ON }),
    [MINT]: () => json(201, { token: TOKEN, connector: { enabled: "yes" } }),
  });
  render(<Connector />);
  fireEvent.click(await screen.findByRole("button", { name: "Create token" }));
  expect(await screen.findByRole("textbox", { name: "Token" })).toHaveValue(TOKEN);
  expect(screen.queryByRole("alert")).toBeNull();
  await vi.waitFor(() => expect(callsTo(f, GET)).toHaveLength(2));
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(await screen.findByText(`On since ${onSince(ON)}. Last used never.`)).toBeVisible();
});

test("M2: an answer without a token says the server answered without one, and reloads", async () => {
  let gets = 0;
  const f = serve({
    [GET]: () => json(200, { connector: gets++ === 0 ? OFF : ON }),
    [MINT]: () => json(201, { connector: ON }),
  });
  render(<Connector />);
  fireEvent.click(await screen.findByRole("button", { name: "Create token" }));
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent(connectorErrorText(new NoTokenError(), "create") ?? "");
  expect(alert).toHaveTextContent(/answered without/);
  expect(alert).not.toHaveTextContent(/connection dropped/);
  await vi.waitFor(() => expect(callsTo(f, GET)).toHaveLength(2));
});

test("M4: after a lost create, focus follows the reload to Replace token", async () => {
  let gets = 0;
  serve({
    [GET]: () => json(200, { connector: gets++ === 0 ? OFF : ON }),
    [MINT]: () => Promise.reject(new TypeError("Failed to fetch")),
  });
  render(<Connector />);
  const create = await screen.findByRole("button", { name: "Create token" });
  create.focus();
  fireEvent.click(create);
  const replace = await screen.findByRole("button", { name: "Replace token" });
  await vi.waitFor(() => expect(replace).toHaveFocus());
});

test("M4: after a lost replace whose reload fails, focus goes to Try again", async () => {
  let gets = 0;
  serve({
    [GET]: () => (gets++ === 0 ? json(200, { connector: ON }) : json(500, {})),
    [MINT]: () => Promise.reject(new TypeError("Failed to fetch")),
  });
  render(<Connector />);
  fireEvent.click(await screen.findByRole("button", { name: "Replace token" }));
  const replace = within(screen.getByRole("group")).getByRole("button", { name: "Replace" });
  replace.focus();
  fireEvent.click(replace);
  const retry = await screen.findByRole("button", { name: "Try again" });
  await vi.waitFor(() => expect(retry).toHaveFocus());
  expect(screen.getByRole("alert")).toHaveTextContent(connectorErrorText(new AnswerLostError(), "replace") ?? "");
});

test("M4: focus is not taken back when the owner has moved on", async () => {
  let gets = 0;
  serve({
    [GET]: () => json(200, { connector: gets++ === 0 ? OFF : ON }),
    [MINT]: () => Promise.reject(new TypeError("Failed to fetch")),
  });
  render(
    <>
      <button type="button">elsewhere</button>
      <Connector />
    </>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Create token" }));
  screen.getByRole("button", { name: "elsewhere" }).focus();
  await screen.findByRole("button", { name: "Replace token" });
  await vi.waitFor(() => expect(gets).toBe(2));
  expect(screen.getByRole("button", { name: "elsewhere" })).toHaveFocus();
});

test("M5: Try again that succeeds clears the old sentence, and so does Done", async () => {
  let gets = 0;
  serve({
    [GET]: () => (gets++ === 1 ? json(500, {}) : json(200, { connector: OFF })),
    [MINT]: () => (gets < 3 ? Promise.reject(new TypeError("Failed to fetch")) : json(201, { token: TOKEN, connector: ON })),
  });
  render(<Connector />);
  fireEvent.click(await screen.findByRole("button", { name: "Create token" }));
  expect(await screen.findByRole("alert")).toBeVisible();
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("button", { name: "Create token" })).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("M5: Done clears a sentence left from before", async () => {
  serve({
    [GET]: () => json(200, { connector: ON }),
    [MINT]: () => json(201, { token: NEW_TOKEN, connector: ON }),
  });
  const writeText = vi.fn(async () => {
    throw new DOMException("denied", "NotAllowedError");
  });
  vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
  render(<Connector />);
  fireEvent.click(await screen.findByRole("button", { name: "Replace token" }));
  fireEvent.click(within(screen.getByRole("group")).getByRole("button", { name: "Replace" }));
  await screen.findByRole("textbox", { name: "Token" });
  fireEvent.click(screen.getByRole("button", { name: "Copy" }));
  expect(await screen.findByRole("alert")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(screen.queryByRole("alert")).toBeNull();
});

test("M6: a copy the browser refuses says so and points to the field", async () => {
  serve({ [GET]: () => json(200, { connector: OFF }), [MINT]: () => json(201, { token: TOKEN, connector: ON }) });
  const writeText = vi.fn(async () => {
    throw new DOMException("denied", "NotAllowedError");
  });
  vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
  render(<Connector />);
  fireEvent.click(await screen.findByRole("button", { name: "Create token" }));
  fireEvent.click(await screen.findByRole("button", { name: "Copy" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Copying did not work in this browser. Select the token in the field above and copy it from there.",
  );
  expect(screen.getByRole("alert")).not.toHaveTextContent(TOKEN);
  expect(screen.queryByText("Copied")).toBeNull();
});

test("M7: a held key on Replace token or Turn off opens nothing", async () => {
  serve({ [GET]: () => json(200, { connector: ON }) });
  render(<Connector />);
  const replace = await screen.findByRole("button", { name: "Replace token" });
  expect(fireEvent.keyDown(replace, { key: "Enter", repeat: true })).toBe(false);
  expect(fireEvent.keyDown(screen.getByRole("button", { name: "Turn off" }), { key: " ", repeat: true })).toBe(false);
  expect(fireEvent.keyDown(replace, { key: "Enter" })).toBe(true);
});

test("M9: a reload still on its way after an error cannot replace a token made since", async () => {
  let gets = 0;
  let answerReload: (r: Response) => void = () => {};
  let mints = 0;
  serve({
    [GET]: () => (gets++ === 0 ? json(200, { connector: OFF }) : new Promise<Response>((done) => (answerReload = done))),
    [MINT]: () => (mints++ === 0 ? Promise.reject(new TypeError("Failed to fetch")) : json(201, { token: TOKEN, connector: ON })),
  });
  render(<Connector />);
  fireEvent.click(await screen.findByRole("button", { name: "Create token" }));
  await screen.findByRole("alert");
  await vi.waitFor(() => expect(gets).toBe(2));
  fireEvent.click(screen.getByRole("button", { name: "Create token" }));
  expect(await screen.findByRole("textbox", { name: "Token" })).toHaveValue(TOKEN);
  await act(async () => answerReload(json(200, { connector: OFF })));
  expect(screen.getByRole("textbox", { name: "Token" })).toHaveValue(TOKEN);
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(screen.getByText(`On since ${onSince(ON)}. Last used never.`)).toBeVisible();
});

// Fix round 2 (N1): a press that lands after a commit but before that commit's passive effects
// have run. The load's answer commits outside any event, so React runs that commit's effects in a
// later task; a MutationObserver callback runs in a microtask right after the commit's DOM
// changes, which is always before that task. Pressing from there forces the order every time.
test("N1: Replace token pressed before the load's commit has run its effects still focuses Cancel", async () => {
  serve({ [GET]: () => json(200, { connector: ON }) });
  let pressed = false;
  const observer = new MutationObserver(() => {
    const replace = screen.queryByRole("button", { name: "Replace token" });
    if (pressed || replace === null) return;
    pressed = true;
    replace.focus();
    fireEvent.click(replace);
  });
  observer.observe(document.body, { childList: true, subtree: true, characterData: true });
  try {
    render(<Connector />);
    await vi.waitFor(() => expect(pressed).toBe(true));
  } finally {
    observer.disconnect();
  }
  const confirm = await screen.findByRole("group", { name: CONNECTOR_REPLACE_TEXT });
  expect(within(confirm).getByRole("button", { name: "Cancel" })).toHaveFocus();
});

test("N1: Try again pressed before the failed load's commit has run its effects still moves focus on", async () => {
  let gets = 0;
  serve({ [GET]: () => (gets++ === 0 ? json(500, {}) : json(200, { connector: OFF })) });
  let pressed = false;
  const observer = new MutationObserver(() => {
    const retry = screen.queryByRole("button", { name: "Try again" });
    if (pressed || retry === null) return;
    pressed = true;
    retry.focus();
    fireEvent.click(retry);
  });
  observer.observe(document.body, { childList: true, subtree: true, characterData: true });
  try {
    render(<Connector />);
    await vi.waitFor(() => expect(pressed).toBe(true));
  } finally {
    observer.disconnect();
  }
  const create = await screen.findByRole("button", { name: "Create token" });
  await vi.waitFor(() => expect(create).toHaveFocus());
});

test("N2: Done pressed while the status after a malformed one is still loading leaves focus on the section's button", async () => {
  let gets = 0;
  let answerReload: (r: Response) => void = () => {};
  serve({
    [GET]: () => (gets++ === 0 ? json(200, { connector: OFF }) : new Promise<Response>((done) => (answerReload = done))),
    [MINT]: () => json(201, { token: TOKEN, connector: { enabled: "yes" } }),
  });
  render(<Connector />);
  fireEvent.click(await screen.findByRole("button", { name: "Create token" }));
  await screen.findByRole("textbox", { name: "Token" });
  await vi.waitFor(() => expect(gets).toBe(2));
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  await act(async () => answerReload(json(200, { connector: ON })));
  const replace = await screen.findByRole("button", { name: "Replace token" });
  await vi.waitFor(() => expect(replace).toHaveFocus());
});
