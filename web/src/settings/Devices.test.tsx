import { fireEvent, render, screen, within } from "@testing-library/react";
import { DEVICE_KEY } from "../api/client";
import { removeDeviceQuestion } from "../api/deliveries";
import type { RegisteredMe } from "../device/DeviceGate";
import { makeDevice, makeMe } from "../test/factories";
import { Devices } from "./Devices";

const ME: RegisteredMe = { ...makeMe(), device: { id: "01JF0000000000000000000ME0", name: "Linux – Chrome", kind: "browser" } };
const IPHONE = makeDevice({ id: "01JF0000000000000000IPHONE", name: "iPhone", kind: "phone", online: null });
const PIXEL = makeDevice({ id: "01JF00000000000000000PIXEL", name: "Android phone", kind: "phone", online: null });
const SELF = makeDevice({ id: ME.device.id, name: "Linux – Chrome", kind: "browser", online: null });
const MACHINE = makeDevice({ id: "01JF0000000000000000THINKP", name: "thinkpad" });
const CONNECTOR = makeDevice({ id: "01JF0000000000000000CNNCTR", name: "Claude (claude.ai)", kind: "connector", online: null });
const SHORTCUT = makeDevice({ id: "01JF0000000000000000SHRTCT", name: "iPhone Shortcut", kind: "shortcut", online: null });
const DEVICES = [MACHINE, IPHONE, SELF, CONNECTOR, SHORTCUT, PIXEL];

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });

function serve(answer: () => Response | Promise<Response>) {
  const f = vi.fn(async (_url: string, _init: RequestInit = {}) => answer());
  vi.stubGlobal("fetch", f);
  return f;
}

function show(over: Partial<Parameters<typeof Devices>[0]> = {}) {
  const props = { me: ME, devices: DEVICES, onChanged: vi.fn(), onDeviceChanged: vi.fn(), ...over };
  render(<Devices {...props} />);
  return props;
}

const section = () => screen.getByRole("region", { name: "Phones, tablets and browsers" });
const names = (list: string) =>
  within(within(section()).getByRole("list", { name: list }))
    .getAllByRole("listitem")
    .map((li) => li.querySelector(".device-name")?.textContent);

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

test("lists phones and browsers, never a machine, the connector or the Shortcut", () => {
  show();
  expect(names("Phones and tablets")).toEqual(["Android phone", "iPhone"]);
  expect(names("Browsers")).toEqual(["Linux – Chrome"]);
  for (const name of ["thinkpad", "Claude (claude.ai)", "iPhone Shortcut"]) expect(within(section()).queryByText(name)).toBeNull();
  expect(within(section()).getByText("this device")).toBeVisible();
});

test("removing a phone asks first, calls the route once, and the row goes", async () => {
  const f = serve(() => new Response(null, { status: 204 }));
  const props = show();
  fireEvent.click(screen.getByRole("button", { name: "Remove iPhone" }));
  const question = screen.getByRole("group", { name: removeDeviceQuestion("iPhone", false) });
  expect(within(question).getByRole("button", { name: "Cancel" })).toHaveFocus();
  expect(f).not.toHaveBeenCalled();

  // Cancel changes nothing and gives focus back.
  fireEvent.click(within(question).getByRole("button", { name: "Cancel" }));
  expect(screen.getByRole("button", { name: "Remove iPhone" })).toHaveFocus();
  expect(f).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "Remove iPhone" }));
  const confirm = within(screen.getByRole("group", { name: removeDeviceQuestion("iPhone", false) })).getByRole("button", { name: "Remove" });
  fireEvent.click(confirm);
  fireEvent.click(confirm);
  await vi.waitFor(() => expect(names("Phones and tablets")).toEqual(["Android phone"]));
  expect(f).toHaveBeenCalledTimes(1);
  const [url, init] = f.mock.calls[0];
  expect(url).toBe(`/api/v1/devices/${IPHONE.id}`);
  expect(init?.method).toBe("DELETE");
  expect(props.onChanged).toHaveBeenCalledTimes(1);
  expect(props.onDeviceChanged).not.toHaveBeenCalled();
  expect(screen.getByRole("heading", { name: "Phones, tablets and browsers" })).toHaveFocus();
});

test("removing this device leaves this browser without one, so the name is asked for again", async () => {
  localStorage.setItem(DEVICE_KEY, SELF.id);
  serve(() => new Response(null, { status: 204 }));
  const props = show();
  fireEvent.click(screen.getByRole("button", { name: "Remove Linux – Chrome" }));
  fireEvent.click(
    within(screen.getByRole("group", { name: removeDeviceQuestion("Linux – Chrome", true) })).getByRole("button", { name: "Remove" }),
  );
  await vi.waitFor(() => expect(props.onDeviceChanged).toHaveBeenCalledWith(null));
  expect(localStorage.getItem(DEVICE_KEY)).toBeNull();
  expect(props.onChanged).toHaveBeenCalledTimes(1);
});

test("the question says what happens to a phone or browser: no cancelled deliveries, and the name may be kept", () => {
  for (const self of [false, true]) {
    const question = removeDeviceQuestion("iPhone – app", self);
    expect(question).not.toMatch(/cancel/i);
    expect(question).toMatch(/^Remove iPhone – app\? It gets no more notifications\./);
    expect(question).toContain("asks for a name");
    expect(question).toContain("the same name");
  }
});

test("a refusal says why, keeps the row and gives focus back to Remove", async () => {
  serve(() => json(409, { error: { code: "not_removable", message: "This device cannot be removed this way." } }));
  const props = show();
  fireEvent.click(screen.getByRole("button", { name: "Remove iPhone" }));
  fireEvent.click(within(screen.getByRole("group")).getByRole("button", { name: "Remove" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't remove iPhone: This device cannot be removed this way.");
  expect(names("Phones and tablets")).toEqual(["Android phone", "iPhone"]);
  expect(screen.getByRole("button", { name: "Remove iPhone" })).toHaveFocus();
  expect(props.onChanged).not.toHaveBeenCalled();
});

test("a device already removed elsewhere (404) counts as removed", async () => {
  serve(() => json(404, { error: { code: "not_found", message: "Not found." } }));
  show();
  fireEvent.click(screen.getByRole("button", { name: "Remove Android phone" }));
  fireEvent.click(within(screen.getByRole("group")).getByRole("button", { name: "Remove" }));
  await vi.waitFor(() => expect(names("Phones and tablets")).toEqual(["iPhone"]));
  expect(screen.queryByRole("alert")).toBeNull();
});
