import { act, fireEvent, render, screen, within } from "@testing-library/react";
import type { Delivery } from "../api/types";
import type { RegisteredMe } from "../device/DeviceGate";
import { ComposerContext, type ComposerApi } from "../feed/ComposerContext";
import { makeDevice, makeMe } from "../test/factories";
import { MachinePage } from "./MachinePage";

const NOW = new Date("2026-12-15T12:00:00Z");
const ME: RegisteredMe = { ...makeMe(), device: { id: "01JF0000000000000000000ME0", name: "mf-pc", kind: "browser" } };
const INBOX = { alias: "inbox", path: "/home/o/Drop", configured: "~/Drop" };
const DOWNLOADS = { alias: "downloads", path: "/home/o/Downloads", configured: "~/Downloads" };
const THINKPAD = makeDevice({
  id: "01JF0000000000000000THINKP",
  name: "thinkpad",
  online: true,
  last_seen_at: "2026-12-15T10:00:00Z",
  agent: { version: "0.3.0", platform: "linux", runs_as: "systemd", home: "/home/o", roots: [INBOX, DOWNLOADS] },
});

function delivery(over: Partial<Delivery>): Delivery {
  return {
    id: "01JF00000000000000000DLV01",
    item_id: "01JF00000000000000000ITEM1",
    item_label: "build-output",
    target: { id: THINKPAD.id, name: "thinkpad", kind: "machine" },
    mode: "folder",
    root: "inbox",
    sub: "",
    status: "delivered",
    attempt: 1,
    requested_via: "web",
    requested_by: null,
    created_at: "2026-12-15T11:00:00Z",
    updated_at: "2026-12-15T11:00:05Z",
    result: { path: "/home/o/Drop/build-output", placed: ["build-output"], renames: [] },
    error: null,
    dismissed: false,
    ...over,
  };
}

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });

let fetchMock: ReturnType<typeof vi.fn<(url: string, init?: RequestInit) => Promise<Response>>>;
function serve(deliveries: Delivery[] = []) {
  fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.startsWith("/api/v1/deliveries?")) return json(200, { deliveries, next_before: null });
    if (url === `/api/v1/devices/${THINKPAD.id}` && init?.method === "DELETE") return new Response(null, { status: 204 });
    return json(404, { error: { code: "not_found", message: "Not found." } });
  });
  vi.stubGlobal("fetch", fetchMock);
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
  serve();
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function page(over: Partial<Parameters<typeof MachinePage>[0]> = {}) {
  const props = {
    name: "thinkpad",
    me: ME,
    devices: [THINKPAD],
    error: false,
    onRetry: vi.fn(),
    refreshKey: 0,
    onSendHere: vi.fn(),
    onRemoved: vi.fn(),
    ...over,
  };
  render(<MachinePage {...props} />);
  return props;
}

test('an online machine reads "Online now"', () => {
  page();
  expect(screen.getByText("Online now")).toBeVisible();
  expect(screen.queryByText(/Last seen/)).toBeNull();
});

test('an offline one reads "Last seen 2 hours ago"', () => {
  page({ devices: [{ ...THINKPAD, online: false }] });
  expect(screen.getByText("Last seen 2 hours ago")).toBeVisible();
  expect(screen.queryByText("Online now")).toBeNull();
});

test.each([
  ["systemd", "As a systemd user service"],
  ["startup", "Starts when you sign in to Windows"],
  ["foreground", "Started by hand"],
] as const)("how its agent runs: %s", (runs_as, words) => {
  page({ devices: [{ ...THINKPAD, agent: { ...THINKPAD.agent!, runs_as } }] });
  const section = screen.getByRole("region", { name: "How its agent runs" });
  expect(within(section).getByText(words)).toBeVisible();
  expect(within(section).getByText("version 0.3.0")).toBeVisible();
});

test("a machine whose agent has not connected says so, and lists no folders", () => {
  page({ devices: [{ ...THINKPAD, agent: null }] });
  const section = screen.getByRole("region", { name: "How its agent runs" });
  expect(within(section).getByText("No agent has connected yet.")).toBeVisible();
  expect(within(section).queryByText(/version/)).toBeNull();
  expect(screen.queryByText("Folders it accepts")).toBeNull();
});

test("the folders it accepts, read-only, with the note", () => {
  page();
  const section = screen.getByRole("region", { name: "Folders it accepts" });
  expect(within(section).getAllByRole("term").map((t) => t.textContent)).toEqual(["inbox", "downloads"]);
  expect(within(section).getAllByRole("definition").map((t) => t.textContent)).toEqual(["~/Drop", "~/Downloads"]);
  expect(
    within(section).getByText(
      "These are set on the machine itself. Drop can only choose among them, and never overwrites a file that is already there.",
    ),
  ).toBeVisible();
  expect(within(section).queryAllByRole("button")).toHaveLength(0);
  expect(within(section).queryAllByRole("textbox")).toHaveLength(0);
});

test('"Send something here" calls onSendHere with the machine', () => {
  const props = page();
  fireEvent.click(screen.getByRole("button", { name: "Send something here" }));
  expect(props.onSendHere).toHaveBeenCalledWith(THINKPAD);
});

test('"Send something here" points the composer at the machine\'s inbox, else its first folder', () => {
  const composer: ComposerApi = { sendDropped: vi.fn(), setTarget: vi.fn(), sendFiles: vi.fn() };
  const noInbox = makeDevice({ ...THINKPAD, agent: { ...THINKPAD.agent!, roots: [DOWNLOADS] } });
  for (const [machine, root] of [[THINKPAD, "inbox"], [noInbox, "downloads"]] as const) {
    const { unmount } = render(
      <ComposerContext value={composer}>
        <MachinePage {...{ name: "thinkpad", me: ME, devices: [machine], error: false, onRetry: vi.fn(), refreshKey: 0, onSendHere: vi.fn(), onRemoved: vi.fn() }} />
      </ComposerContext>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Send something here" }));
    expect(composer.setTarget).toHaveBeenLastCalledWith({ kind: "machine", id: THINKPAD.id, name: "thinkpad", mode: "folder", root });
    unmount();
  }
});

test("recent deliveries: GET /deliveries for this machine, one receipt line each, item label first", async () => {
  serve([
    delivery({}),
    delivery({
      id: "01JF00000000000000000DLV02",
      item_label: "notes.txt",
      status: "failed",
      result: null,
      error: { code: "denied", message: "Drop never writes there." },
    }),
  ]);
  page();
  const section = screen.getByRole("region", { name: "Recent deliveries" });
  const lines = await within(section).findAllByRole("listitem");
  expect(lines.map((l) => l.textContent)).toEqual([
    "build-outputDelivered to thinkpad:inbox/build-output",
    "notes.txtFailed on thinkpad:inbox — Drop never writes there.",
  ]);
  expect(fetchMock.mock.calls[0][0]).toBe(`/api/v1/deliveries?target=${THINKPAD.id}&limit=20`);
});

test("no deliveries yet says so", async () => {
  page();
  expect(await screen.findByText("Nothing has been sent to thinkpad yet.")).toBeVisible();
});

test("Remove asks in place, then sends DELETE and reports the removal", async () => {
  const props = page();
  fireEvent.click(screen.getByRole("button", { name: "Remove this machine" }));
  const confirm = screen.getByRole("group", {
    name: "Remove thinkpad? Its token stops working and its queued deliveries are cancelled. Enrolling it again under the same name brings it back.",
  });
  expect(within(confirm).getByRole("button", { name: "Cancel" })).toHaveFocus();
  expect(screen.queryByRole("button", { name: "Remove this machine" })).toBeNull();

  fireEvent.click(within(confirm).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("group")).toBeNull();
  expect(screen.getByRole("button", { name: "Remove this machine" })).toHaveFocus();
  expect(fetchMock.mock.calls.filter((c) => c[1]?.method === "DELETE")).toHaveLength(0);

  fireEvent.click(screen.getByRole("button", { name: "Remove this machine" }));
  fireEvent.click(within(screen.getByRole("group")).getByRole("button", { name: "Remove" }));
  await vi.waitFor(() => expect(props.onRemoved).toHaveBeenCalledWith(THINKPAD));
  const removal = fetchMock.mock.calls.find((c) => c[1]?.method === "DELETE");
  expect(removal?.[0]).toBe(`/api/v1/devices/${THINKPAD.id}`);
});

test("a failed removal says why and keeps the machine", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      url.startsWith("/api/v1/deliveries?")
        ? json(200, { deliveries: [], next_before: null })
        : json(404, { error: { code: "not_found", message: "No such device." } }),
    ),
  );
  const props = page();
  fireEvent.click(screen.getByRole("button", { name: "Remove this machine" }));
  fireEvent.click(within(screen.getByRole("group")).getByRole("button", { name: "Remove" }));
  expect(await screen.findByText("Couldn't remove thinkpad: No such device.")).toBeVisible();
  expect(props.onRemoved).not.toHaveBeenCalled();
});

// Final fix wave, C8: the shared in-flight pattern (ref guard, aria-disabled, timeout, focus kept).
test("Remove sends one DELETE however often it is pressed, stays focusable while busy, and gives up after 20 seconds", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
  vi.setSystemTime(NOW);
  fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.startsWith("/api/v1/deliveries?")) return json(200, { deliveries: [], next_before: null });
    // The DELETE never answers; it rejects as a browser's fetch does once its signal aborts.
    return new Promise<Response>((_, reject) =>
      init?.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))),
    );
  });
  vi.stubGlobal("fetch", fetchMock);
  const props = page();
  fireEvent.click(screen.getByRole("button", { name: "Remove this machine" }));
  const confirm = screen.getByRole("group");
  const remove = within(confirm).getByRole("button", { name: "Remove" });
  remove.focus();
  fireEvent.click(remove);
  fireEvent.click(remove);
  expect(fetchMock.mock.calls.filter((c) => c[1]?.method === "DELETE")).toHaveLength(1);
  expect(remove).toHaveAttribute("aria-disabled", "true");
  expect(remove).not.toBeDisabled();
  expect(remove).toHaveFocus();
  fireEvent.click(within(confirm).getByRole("button", { name: "Cancel" })); // ignored while busy
  expect(screen.getByRole("group")).toBe(confirm);

  await act(() => vi.advanceTimersByTimeAsync(20_000));
  expect(screen.getByRole("alert")).toHaveTextContent(
    "Couldn't remove thinkpad: the Drop server took too long to answer. If thinkpad is still listed, try again.",
  );
  expect(screen.getByRole("button", { name: "Remove this machine" })).toHaveFocus();
  expect(props.onRemoved).not.toHaveBeenCalled();
});

test("a machine cannot be renamed here: no name field", () => {
  page();
  expect(screen.queryByRole("textbox")).toBeNull();
});

test("an unknown name says so", () => {
  page({ name: "nope" });
  expect(screen.getByText("No machine is called nope.")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Send something here" })).toBeNull();
});

test("the address's name is matched ignoring case, and the machine's own name is shown", async () => {
  page({ name: "ThinkPad" });
  expect(screen.queryByText(/No machine is called/)).toBeNull();
  expect(screen.getByText("Online now")).toBeVisible();
  expect(await screen.findByText("Nothing has been sent to thinkpad yet.")).toBeVisible();
});

test("a browser or a phone is not a machine page", () => {
  page({ name: "mf-pc", devices: [makeDevice({ name: "mf-pc", kind: "browser", online: null })] });
  expect(screen.getByText("No machine is called mf-pc.")).toBeVisible();
});

test("while the devices load it says Loading…", () => {
  page({ devices: null });
  expect(screen.getByText("Loading…")).toBeVisible();
});

test("a failed first load of the devices offers Try again", () => {
  const props = page({ devices: null, error: true });
  expect(screen.getByText("Couldn't load your devices.")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(props.onRetry).toHaveBeenCalledOnce();
});
