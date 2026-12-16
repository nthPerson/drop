import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { DEVICE_KEY } from "../api/client";
import type { RegisteredMe } from "../device/DeviceGate";
import { BROWSER_DEVICE_KEY } from "../machines/browserOn";
import { LIMITS, makeDevice, makeMe } from "../test/factories";
import { captureInstallPrompt } from "../lib/standalone";
import { INSTALL_HINT } from "../api/deliveries";
import { pushEnv, stubPush } from "../test/push";
import { Settings } from "./Settings";

const ME: RegisteredMe = {
  ...makeMe({ server: { ...LIMITS, used_bytes: 2_254_857_830 }, counts: { pinned: 2, unread: 0 } }),
  device: { id: "01JF0000000000000000000ME0", name: "mf-pc", kind: "browser" },
};

const LARK_DEV = makeDevice({ id: "01JF00000000000000LARKDEV0", name: "lark-dev", online: true });
const THINKPAD = makeDevice({ id: "01JF0000000000000000THINKP", name: "thinkpad" });
const DEVICES = [
  THINKPAD,
  makeDevice({ id: ME.device.id, name: "mf-pc", kind: "browser", online: null }),
  makeDevice({ id: "01JF0000000000000000IPHONE", name: "iPhone", kind: "phone", online: null }),
  LARK_DEV,
];
const ON_LARK_DEV: RegisteredMe = { ...ME, device: { id: LARK_DEV.id, name: "lark-dev", kind: "machine" } };

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });

function serve(res: () => Response) {
  const f = vi.fn(async (_url: string, _init: RequestInit) => res());
  vi.stubGlobal("fetch", f);
  return f;
}

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

/** The This device section: Share from other apps has a Save of its own. */
const thisDevice = () => screen.getByRole("region", { name: "This device" });

function rename(to: string) {
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: to } });
  fireEvent.click(within(thisDevice()).getByRole("button", { name: "Save" }));
}

test("Save renames this device", async () => {
  const renamed = { ...ME.device, name: "New name" };
  const f = serve(() => json(200, renamed));
  const onRenamed = vi.fn();
  render(<Settings me={ME} devices={DEVICES} onRenamed={onRenamed} onDeviceChanged={vi.fn()} devicesError={false} onRetryDevices={vi.fn()} />);
  expect(screen.getByLabelText("Name")).toHaveValue("mf-pc");

  rename("New name");
  await vi.waitFor(() => expect(onRenamed).toHaveBeenCalledWith(renamed));
  const patch = f.mock.calls.find(([url]) => url === "/api/v1/devices/" + ME.device.id);
  expect(patch).toBeDefined();
  const [url, init] = patch ?? ["", {}];
  expect(url).toBe(`/api/v1/devices/${ME.device.id}`);
  expect(init.method).toBe("PATCH");
  expect(init.body).toBe('{"name":"New name"}');
});

test("a name another device has is refused under the field", async () => {
  serve(() => json(409, { error: { code: "name_taken", message: "Another device already has this name." } }));
  const onRenamed = vi.fn();
  render(<Settings me={ME} devices={DEVICES} onRenamed={onRenamed} onDeviceChanged={vi.fn()} devicesError={false} onRetryDevices={vi.fn()} />);

  rename("iPhone");
  const error = await screen.findByText("Another device already has this name.");
  expect(screen.getByLabelText("Name")).toHaveAttribute("aria-describedby", error.id);
  expect(screen.getByLabelText("Name")).toHaveAttribute("aria-invalid", "true");
  expect(onRenamed).not.toHaveBeenCalled();
});

test("Save is off until the name changes", () => {
  serve(() => json(200, ME.device));
  render(<Settings me={ME} devices={DEVICES} onRenamed={vi.fn()} onDeviceChanged={vi.fn()} devicesError={false} onRetryDevices={vi.fn()} />);
  expect(within(thisDevice()).getByRole("button", { name: "Save" })).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: "  mf-pc " } });
  expect(within(thisDevice()).getByRole("button", { name: "Save" })).toBeDisabled();
});

test("Storage shows the meter, the figures and the expiry rule", () => {
  render(<Settings me={ME} devices={DEVICES} onRenamed={vi.fn()} onDeviceChanged={vi.fn()} devicesError={false} onRetryDevices={vi.fn()} />);
  expect(screen.getByRole("heading", { name: "This device" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "Storage" })).toBeVisible();
  expect(screen.getByRole("meter")).toHaveAttribute("max", "21474836480");
  expect(screen.getByText("2.1 GB of 20 GB used")).toBeVisible();
  expect(screen.getByText("Items expire after 30 days unless pinned.")).toBeVisible();
});

test("each Save has a name of its own: the name's Save, and the Cloudflare values' (same visible word)", () => {
  serve(() => json(404, { error: { code: "not_found", message: "Not found." } }));
  render(<Settings me={ME} devices={DEVICES} onRenamed={vi.fn()} onDeviceChanged={vi.fn()} devicesError={false} onRetryDevices={vi.fn()} />);
  expect(screen.getAllByRole("button", { name: "Save" })).toEqual([within(thisDevice()).getByRole("button", { name: "Save" })]);
  const share = screen.getByRole("region", { name: "Share from other apps" });
  const values = within(share).getByRole("button", { name: "Save Cloudflare values" });
  expect(values).toHaveTextContent(/^Save$/);
});

test("Add a machine, the devices, the Claude connector and Share from other apps sit between This device and Storage", () => {
  render(<Settings me={ME} devices={DEVICES} onRenamed={vi.fn()} onDeviceChanged={vi.fn()} devicesError={false} onRetryDevices={vi.fn()} />);
  const headings = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent);
  expect(headings).toEqual([
    "This device",
    "Add a machine",
    "Phones, tablets and browsers",
    "Claude connector",
    "Share from other apps",
    "Storage",
  ]);
  expect(screen.getByRole("button", { name: "Create a code" })).toBeVisible();
});

describe("This browser is on", () => {
  const select = () => screen.getByRole("combobox", { name: "This browser is on" });

  test("lists Not on a machine and every machine by name, with the helper line", () => {
    render(<Settings me={ME} devices={DEVICES} onRenamed={vi.fn()} onDeviceChanged={vi.fn()} devicesError={false} onRetryDevices={vi.fn()} />);
    expect([...select().querySelectorAll("option")].map((o) => o.textContent)).toEqual([
      "Not on a machine",
      "lark-dev",
      "thinkpad",
    ]);
    expect(select()).toHaveValue("");
    expect(
      screen.getByText("Pick the machine this browser runs on, so items sent to that machine are marked for you here."),
    ).toBeVisible();
  });

  test("picking lark-dev makes this browser lark-dev and keeps its own id", () => {
    localStorage.setItem(DEVICE_KEY, ME.device.id);
    const onDeviceChanged = vi.fn();
    render(<Settings me={ME} devices={DEVICES} onRenamed={vi.fn()} onDeviceChanged={onDeviceChanged} devicesError={false} onRetryDevices={vi.fn()} />);
    fireEvent.change(select(), { target: { value: LARK_DEV.id } });
    expect(localStorage.getItem(DEVICE_KEY)).toBe(LARK_DEV.id);
    expect(localStorage.getItem(BROWSER_DEVICE_KEY)).toBe(ME.device.id);
    expect(onDeviceChanged).toHaveBeenCalledWith({ id: LARK_DEV.id, name: "lark-dev", kind: "machine" });
  });

  test("Not on a machine restores the browser's own device", () => {
    localStorage.setItem(DEVICE_KEY, LARK_DEV.id);
    localStorage.setItem(BROWSER_DEVICE_KEY, ME.device.id);
    const onDeviceChanged = vi.fn();
    render(<Settings me={ON_LARK_DEV} devices={DEVICES} onRenamed={vi.fn()} onDeviceChanged={onDeviceChanged} devicesError={false} onRetryDevices={vi.fn()} />);
    expect(select()).toHaveValue(LARK_DEV.id);
    fireEvent.change(select(), { target: { value: "" } });
    expect(localStorage.getItem(DEVICE_KEY)).toBe(ME.device.id);
    expect(localStorage.getItem(BROWSER_DEVICE_KEY)).toBeNull();
    expect(onDeviceChanged).toHaveBeenCalledWith({ id: ME.device.id, name: "mf-pc", kind: "browser" });
  });

  test("Not on a machine, when the browser's own device is gone, clears the device so a name is asked for", () => {
    localStorage.setItem(DEVICE_KEY, LARK_DEV.id);
    localStorage.setItem(BROWSER_DEVICE_KEY, "01JF00000000000000000GONE0");
    const onDeviceChanged = vi.fn();
    render(<Settings me={ON_LARK_DEV} devices={DEVICES} onRenamed={vi.fn()} onDeviceChanged={onDeviceChanged} devicesError={false} onRetryDevices={vi.fn()} />);
    fireEvent.change(select(), { target: { value: "" } });
    expect(localStorage.getItem(DEVICE_KEY)).toBeNull();
    expect(localStorage.getItem(BROWSER_DEVICE_KEY)).toBeNull();
    expect(onDeviceChanged).toHaveBeenCalledWith(null);
  });

  test("moving from one machine to another keeps the browser's own id", () => {
    localStorage.setItem(DEVICE_KEY, LARK_DEV.id);
    localStorage.setItem(BROWSER_DEVICE_KEY, ME.device.id);
    render(<Settings me={ON_LARK_DEV} devices={DEVICES} onRenamed={vi.fn()} onDeviceChanged={vi.fn()} devicesError={false} onRetryDevices={vi.fn()} />);
    fireEvent.change(select(), { target: { value: THINKPAD.id } });
    expect(localStorage.getItem(DEVICE_KEY)).toBe(THINKPAD.id);
    expect(localStorage.getItem(BROWSER_DEVICE_KEY)).toBe(ME.device.id);
  });

  test("on a machine the name field is replaced by the name and the fixed line", () => {
    render(<Settings me={ON_LARK_DEV} devices={DEVICES} onRenamed={vi.fn()} onDeviceChanged={vi.fn()} devicesError={false} onRetryDevices={vi.fn()} />);
    expect(screen.queryByLabelText("Name")).toBeNull();
    expect(within(thisDevice()).queryByRole("button", { name: "Save" })).toBeNull();
    expect(screen.getByText("lark-dev", { selector: "p, strong, span" })).toBeVisible();
    expect(screen.getByText("A machine keeps the name it was enrolled with.")).toBeVisible();
  });

  test("a phone has no such choice", () => {
    const phone: RegisteredMe = { ...ME, device: { id: "01JF0000000000000000IPHONE", name: "iPhone", kind: "phone" } };
    render(<Settings me={phone} devices={DEVICES} onRenamed={vi.fn()} onDeviceChanged={vi.fn()} devicesError={false} onRetryDevices={vi.fn()} />);
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.getByLabelText("Name")).toHaveValue("iPhone");
  });

  test("while the devices load, a machine this browser is on is still shown as chosen", () => {
    render(<Settings me={ON_LARK_DEV} devices={null} onRenamed={vi.fn()} onDeviceChanged={vi.fn()} devicesError={false} onRetryDevices={vi.fn()} />);
    expect(select()).toHaveValue(LARK_DEV.id);
  });
});

test("a failed first load of the devices is said under the choice, with Try again", () => {
  const onRetry = vi.fn();
  render(
    <Settings me={ME} devices={null} devicesError={true} onRetryDevices={onRetry} onRenamed={vi.fn()} onDeviceChanged={vi.fn()} />,
  );
  expect(screen.getByRole("combobox", { name: "This browser is on" })).toBeDisabled();
  expect(screen.getByText("Couldn't load your devices.")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(onRetry).toHaveBeenCalledOnce();
});

test("This browser is on lists the machines by name ignoring case", () => {
  const devices = [makeDevice({ id: "01JF000000000000000000ZETA", name: "Zeta" }), makeDevice({ id: "01JF00000000000000000ALPHA", name: "alpha" })];
  render(<Settings me={ME} devices={devices} devicesError={false} onRetryDevices={vi.fn()} onRenamed={vi.fn()} onDeviceChanged={vi.fn()} />);
  const options = [...screen.getByRole("combobox", { name: "This browser is on" }).querySelectorAll("option")];
  expect(options.map((o) => o.textContent)).toEqual(["Not on a machine", "alpha", "Zeta"]);
});

test("Settings shows the Claude connector section and BrowserOn never lists the connector", async () => {
  const connector = makeDevice({ id: "01JF0000000000000000CNNCTR", name: "Claude (claude.ai)", kind: "connector", online: null });
  const f = serve(() =>
    json(200, { connector: { id: connector.id, name: "Claude (claude.ai)", enabled: false, token_created_at: null, last_used_at: null } }),
  );
  render(
    <Settings me={ME} devices={[...DEVICES, connector]} devicesError={false} onRetryDevices={vi.fn()} onRenamed={vi.fn()} onDeviceChanged={vi.fn()} />,
  );
  const section = screen.getByRole("region", { name: "Claude connector" });
  expect(
    within(section).getByText("Claude can read the feed, post to it, and deliver to a machine's inbox folder. Nowhere else."),
  ).toBeVisible();
  expect(await within(section).findByRole("button", { name: "Create token" })).toBeVisible();
  expect(f.mock.calls.map(([url]) => url)).toContain("/api/v1/connector");
  const options = [...screen.getByRole("combobox", { name: "This browser is on" }).querySelectorAll("option")];
  expect(options.map((o) => o.textContent)).toEqual(["Not on a machine", "lark-dev", "thinkpad"]);
  expect(options.map((o) => o.value)).not.toContain(connector.id);
});

test("the iPhone Shortcut is never a machine to be on, nor a device to remove", () => {
  const shortcut = makeDevice({ id: "01JF0000000000000000SHRTCT", name: "iPhone Shortcut", kind: "shortcut", online: null });
  serve(() => json(404, { error: { code: "not_found", message: "Not found." } }));
  render(
    <Settings me={ME} devices={[...DEVICES, shortcut]} devicesError={false} onRetryDevices={vi.fn()} onRenamed={vi.fn()} onDeviceChanged={vi.fn()} />,
  );
  const options = [...screen.getByRole("combobox", { name: "This browser is on" }).querySelectorAll("option")];
  expect(options.map((o) => o.value)).not.toContain(shortcut.id);
  const devices = screen.getByRole("region", { name: "Phones, tablets and browsers" });
  expect(within(devices).queryByText("iPhone Shortcut")).toBeNull();
  expect(within(devices).getAllByRole("listitem").map((li) => li.querySelector(".device-name")?.textContent)).toEqual(["iPhone", "mf-pc"]);
});

describe("Install as an app", () => {
  test("says how to install until the browser offers its own dialog, then offers Install Drop once", async () => {
    captureInstallPrompt();
    render(<Settings me={ME} devices={DEVICES} devicesError={false} onRetryDevices={() => {}} onRenamed={() => {}} onDeviceChanged={() => {}} />);
    expect(screen.getByText(INSTALL_HINT)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Install Drop" })).toBeNull();

    const offer = Object.assign(new Event("beforeinstallprompt", { cancelable: true }), { prompt: vi.fn(async () => {}) });
    act(() => {
      window.dispatchEvent(offer);
    });
    expect(offer.defaultPrevented).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Install Drop" }));
    expect(offer.prompt).toHaveBeenCalledTimes(1);
    // The browser's offer is used once.
    expect(screen.queryByRole("button", { name: "Install Drop" })).toBeNull();
    expect(screen.getByText(INSTALL_HINT)).toBeVisible();
  });
});

describe("Notifications on a machine whose agent shows its own", () => {
  const line = /shows a Windows notification for everything sent here/;
  afterEach(() => pushEnv.restore());

  const notifying = (notifies: boolean | null | undefined) =>
    DEVICES.map((d) =>
      d.id === LARK_DEV.id
        ? { ...d, agent: { version: "0.6.0", platform: "windows", runs_as: "startup" as const, home: "C:/o", roots: [], notifies } }
        : d,
    );

  test("adopted_notifying_machine_passes_agentNotifies", async () => {
    stubPush({ permission: "granted", subscribed: false });
    render(<Settings me={ON_LARK_DEV} devices={notifying(true)} onRenamed={vi.fn()} onDeviceChanged={vi.fn()} devicesError={false} onRetryDevices={vi.fn()} />);
    await screen.findByRole("button", { name: "Notifications" });
    expect(screen.getByText(line)).toBeVisible();
  });

  test("no line for an agent that does not say it notifies, nor for a browser of its own", async () => {
    for (const [me, notifies] of [[ON_LARK_DEV, null], [ON_LARK_DEV, false], [ON_LARK_DEV, undefined], [ME, true]] as const) {
      stubPush({ permission: "granted", subscribed: false });
      const { unmount } = render(<Settings me={me} devices={notifying(notifies)} onRenamed={vi.fn()} onDeviceChanged={vi.fn()} devicesError={false} onRetryDevices={vi.fn()} />);
      await screen.findByRole("button", { name: "Notifications" });
      expect(screen.queryByText(line)).toBeNull();
      unmount();
    }
  });
});
