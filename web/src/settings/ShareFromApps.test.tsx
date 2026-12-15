import { act, fireEvent, render, screen, within } from "@testing-library/react";
import {
  ANDROID_SHARE,
  CLOUDFLARE_FORGET_TEXT,
  SHORTCUT_INTRO,
  SHORTCUT_OFF_TEXT,
  SHORTCUT_TOKEN_HINT,
} from "../api/deliveries";
import type { ShortcutStatus } from "../api/types";
import { ShareFromApps } from "./ShareFromApps";

const TOKEN = "drops_U2hvcnRjdXQgdG9rZW4gZm9yIHRoZSB0ZXN0cyBvbmx5";
const CLIENT_ID = "0123456789abcdef0123456789abcdef.access";
const CLIENT_SECRET = "cfsecret-7d1f0a2b9c8e4f6a1b3d5c7e9f0a2b4c";
const OFF: ShortcutStatus = { id: null, name: "iPhone Shortcut", enabled: false, token_created_at: null, last_used_at: null };
const ON: ShortcutStatus = {
  id: "01JF0000000000000000SHRTCT",
  name: "iPhone Shortcut",
  enabled: true,
  token_created_at: "2026-12-15T10:00:00Z",
  last_used_at: null,
};
const NOT_SET = { client_id_set: false, updated_at: null };
const SET = { client_id_set: true, updated_at: "2026-12-15T09:00:00Z" };

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const GET = "GET /api/v1/shortcut";
const VALUES = "GET /api/v1/shortcut/cloudflare";
const SAVE = "PUT /api/v1/shortcut/cloudflare";
const FORGET = "DELETE /api/v1/shortcut/cloudflare";
const MINT = "POST /api/v1/shortcut/token";
const REVOKE = "DELETE /api/v1/shortcut/token";

type Handler = (init: RequestInit) => Response | Promise<Response>;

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

const section = () => screen.getByRole("region", { name: "Share from other apps" });

/** The phone layout: under 900 px, as `useWide` asks `matchMedia`. */
function phoneLayout() {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: false,
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
  }));
}

function clipboard(writeText = vi.fn(async (_text: string) => {})) {
  vi.stubGlobal("navigator", { ...navigator, userAgent: navigator.userAgent, clipboard: { writeText } });
  return writeText;
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});
afterEach(() => {
  vi.unstubAllGlobals();
});

test("secret_never_in_the_dom", async () => {
  phoneLayout();
  clipboard();
  serve({
    [GET]: () => json(200, { shortcut: OFF, cloudflare: SET }),
    [VALUES]: () => json(200, { client_id: CLIENT_ID, client_secret: CLIENT_SECRET }),
    [MINT]: () => json(201, { token: TOKEN, shortcut: ON }),
  });
  render(<ShareFromApps />);
  await screen.findByRole("button", { name: "Copy Client Secret" });
  fireEvent.click(await screen.findByRole("button", { name: "Create token" }));
  await screen.findByRole("button", { name: "Copy Drop token" });
  const html = document.body.innerHTML;
  expect(html).not.toContain(CLIENT_SECRET);
  expect(html).not.toContain(CLIENT_ID);
  expect(html).not.toContain(TOKEN);
  expect(location.href).not.toContain(TOKEN);
  expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toMatch(new RegExp(`${TOKEN}|${CLIENT_SECRET}`));
  // The fields are never filled back in with what was saved.
  for (const field of within(section()).getAllByLabelText(/^Client (ID|Secret)$/)) {
    expect(field).toHaveAttribute("type", "password");
    expect(field).toHaveValue("");
  }
});

test("copy_token_after_create_only", async () => {
  const writeText = clipboard();
  serve({
    [GET]: () => json(200, { shortcut: OFF, cloudflare: NOT_SET }),
    [MINT]: () => json(201, { token: TOKEN, shortcut: ON }),
  });
  render(<ShareFromApps />);
  expect(await within(section()).findByText(SHORTCUT_TOKEN_HINT)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Copy Drop token" })).toBeNull();
  fireEvent.click(await screen.findByRole("button", { name: "Create token" }));

  const copy = await screen.findByRole("button", { name: "Copy Drop token" });
  // Focus goes to the button, never to anything holding the token.
  expect(copy).toHaveFocus();
  fireEvent.click(copy);
  expect(writeText).toHaveBeenCalledWith(TOKEN);

  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(screen.queryByRole("button", { name: "Copy Drop token" })).toBeNull();
  expect(screen.getByRole("button", { name: "Replace token" })).toHaveFocus();
  expect(screen.getByText(/^On since .*\. Last used never\.$/)).toBeVisible();
});

test("leaving the section forgets the token", async () => {
  clipboard();
  let on = false;
  serve({
    [GET]: () => json(200, { shortcut: on ? ON : OFF, cloudflare: NOT_SET }),
    [MINT]: () => {
      on = true;
      return json(201, { token: TOKEN, shortcut: ON });
    },
  });
  const { unmount } = render(<ShareFromApps />);
  fireEvent.click(await screen.findByRole("button", { name: "Create token" }));
  await screen.findByRole("button", { name: "Copy Drop token" });
  unmount();
  render(<ShareFromApps />);
  expect(await screen.findByRole("button", { name: "Replace token" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Copy Drop token" })).toBeNull();
});

test("phone_copy_buttons_copy_inside_the_tap", async () => {
  phoneLayout();
  const writeText = clipboard();
  const f = serve({
    [GET]: () => json(200, { shortcut: ON, cloudflare: SET }),
    [VALUES]: () => json(200, { client_id: CLIENT_ID, client_secret: CLIENT_SECRET }),
  });
  render(<ShareFromApps />);
  const copyId = await screen.findByRole("button", { name: "Copy Client ID" });
  expect(callsTo(f, VALUES)).toHaveLength(1);
  // No await between the tap and the write: the browser allows a copy only inside the tap.
  fireEvent.click(copyId);
  expect(writeText).toHaveBeenLastCalledWith(CLIENT_ID);
  fireEvent.click(screen.getByRole("button", { name: "Copy Client Secret" }));
  expect(writeText).toHaveBeenLastCalledWith(CLIENT_SECRET);
  // Read once, when the section opened.
  expect(callsTo(f, VALUES)).toHaveLength(1);
});

test("the desktop layout neither reads the values nor offers to copy them", async () => {
  const f = serve({ [GET]: () => json(200, { shortcut: ON, cloudflare: SET }) });
  render(<ShareFromApps />);
  expect(await screen.findByText(/^Saved on /)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Copy Client ID" })).toBeNull();
  expect(callsTo(f, VALUES)).toHaveLength(0);
});

test("android_shows_one_line", () => {
  const f = serve({});
  vi.stubGlobal("navigator", {
    ...navigator,
    userAgent: "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36",
  });
  render(<ShareFromApps />);
  expect(within(section()).getByText(ANDROID_SHARE)).toBeVisible();
  expect(section().querySelectorAll("p")).toHaveLength(1);
  expect(within(section()).queryAllByRole("button")).toHaveLength(0);
  expect(f).not.toHaveBeenCalled();
});

test("an Android tablet asking for the desktop site shows the one line too", () => {
  const f = serve({});
  vi.stubGlobal("navigator", {
    ...navigator,
    userAgent: "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    maxTouchPoints: 10,
  });
  render(<ShareFromApps />);
  expect(within(section()).getByText(ANDROID_SHARE)).toBeVisible();
  expect(within(section()).queryAllByRole("button")).toHaveLength(0);
  expect(f).not.toHaveBeenCalled();
});

test("a Linux desktop without touch gets the Shortcut's form", () => {
  serve({ [GET]: () => json(200, { shortcut: OFF, cloudflare: NOT_SET }) });
  vi.stubGlobal("navigator", {
    ...navigator,
    userAgent: "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    maxTouchPoints: 0,
  });
  render(<ShareFromApps />);
  expect(within(section()).queryByText(ANDROID_SHARE)).toBeNull();
  expect(within(section()).getByText(SHORTCUT_INTRO)).toBeVisible();
});

test("bad_client_id_message_shown", async () => {
  const message = "A Client ID is 8 to 64 letters and digits followed by .access.";
  const f = serve({
    [GET]: () => json(200, { shortcut: OFF, cloudflare: NOT_SET }),
    [SAVE]: () => json(422, { error: { code: "bad_client_id", message } }),
  });
  render(<ShareFromApps />);
  expect(await screen.findByText("Not set.")).toBeVisible();
  const id = screen.getByLabelText("Client ID");
  fireEvent.change(id, { target: { value: "not-an-id" } });
  fireEvent.change(screen.getByLabelText("Client Secret"), { target: { value: CLIENT_SECRET } });
  fireEvent.click(screen.getByRole("button", { name: "Save Cloudflare values" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(message);
  expect(id).toHaveAttribute("aria-invalid", "true");
  expect(JSON.parse(callsTo(f, SAVE)[0][1]?.body as string)).toEqual({ client_id: "not-an-id", client_secret: CLIENT_SECRET });
});

test("saving clears the fields and says when; Forget asks first", async () => {
  let saved = false;
  const f = serve({
    [GET]: () => json(200, { shortcut: OFF, cloudflare: saved ? SET : NOT_SET }),
    [SAVE]: () => {
      saved = true;
      return json(200, SET);
    },
    [FORGET]: () => {
      saved = false;
      return json(200, NOT_SET);
    },
  });
  render(<ShareFromApps />);
  expect(await screen.findByText("Not set.")).toBeVisible();
  // Nothing is sent without both values.
  fireEvent.click(screen.getByRole("button", { name: "Save Cloudflare values" }));
  expect(screen.getByRole("alert")).toHaveTextContent("Paste both the Client ID and the Client Secret.");
  expect(callsTo(f, SAVE)).toHaveLength(0);

  fireEvent.change(screen.getByLabelText("Client ID"), { target: { value: CLIENT_ID } });
  fireEvent.change(screen.getByLabelText("Client Secret"), { target: { value: CLIENT_SECRET } });
  fireEvent.click(screen.getByRole("button", { name: "Save Cloudflare values" }));
  expect(await screen.findByText(/^Saved on /)).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByLabelText("Client ID")).toHaveValue("");
  expect(screen.getByLabelText("Client Secret")).toHaveValue("");

  fireEvent.click(screen.getByRole("button", { name: "Forget" }));
  const question = screen.getByRole("group", { name: CLOUDFLARE_FORGET_TEXT });
  expect(within(question).getByRole("button", { name: "Cancel" })).toHaveFocus();
  expect(callsTo(f, FORGET)).toHaveLength(0);
  fireEvent.click(within(question).getByRole("button", { name: "Forget" }));
  expect(await screen.findByText("Not set.")).toBeVisible();
  expect(callsTo(f, FORGET)).toHaveLength(1);
});

test("Turn off asks in place, sends one request, and the section reads as not set up", async () => {
  const f = serve({
    [GET]: () => json(200, { shortcut: ON, cloudflare: NOT_SET }),
    [REVOKE]: () => json(200, { shortcut: { ...ON, enabled: false } }),
  });
  render(<ShareFromApps />);
  fireEvent.click(await screen.findByRole("button", { name: "Turn off" }));
  const question = screen.getByRole("group", { name: SHORTCUT_OFF_TEXT });
  expect(within(question).getByRole("button", { name: "Cancel" })).toHaveFocus();
  const confirm = within(question).getByRole("button", { name: "Turn off" });
  fireEvent.click(confirm);
  fireEvent.click(confirm);
  expect(await screen.findByText("Not set up.")).toBeVisible();
  expect(callsTo(f, REVOKE)).toHaveLength(1);
  expect(screen.getByRole("button", { name: "Create token" })).toHaveFocus();
});

test("a copy the browser refuses says so, and never names the token", async () => {
  clipboard(
    vi.fn(async () => {
      throw new DOMException("denied", "NotAllowedError");
    }),
  );
  serve({ [GET]: () => json(200, { shortcut: OFF, cloudflare: NOT_SET }), [MINT]: () => json(201, { token: TOKEN, shortcut: ON }) });
  render(<ShareFromApps />);
  fireEvent.click(await screen.findByRole("button", { name: "Create token" }));
  const copy = await screen.findByRole("button", { name: "Copy Drop token" });
  await act(async () => {
    fireEvent.click(copy);
  });
  expect(screen.getByRole("alert")).toHaveTextContent(/^Copying did not work/);
  expect(document.body.innerHTML).not.toContain(TOKEN);
});

test("a create whose answer has no token says so and reloads", async () => {
  const f = serve({ [GET]: () => json(200, { shortcut: OFF, cloudflare: NOT_SET }), [MINT]: () => json(201, { shortcut: ON }) });
  render(<ShareFromApps />);
  const create = await screen.findByRole("button", { name: "Create token" });
  const loads = callsTo(f, GET).length;
  fireEvent.click(create);
  expect(await screen.findByRole("alert")).toHaveTextContent(/answered without one/);
  await vi.waitFor(() => expect(callsTo(f, GET).length).toBe(loads + 1));
});
