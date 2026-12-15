import { fireEvent, render, screen, within } from "@testing-library/react";
import type { RegisteredMe } from "../device/DeviceGate";
import { makeDevice, makeMe } from "../test/factories";
import { PhoneIcon } from "../ui/icons";
import { MachineList } from "./MachineList";

const MF_PC = makeDevice({ id: "01JF00000000000000000MFPC0", name: "mf-pc", online: true });
const THINKPAD = makeDevice({ id: "01JF0000000000000000THINKP", name: "thinkpad", online: false });
const LARK = makeDevice({ id: "01JF00000000000000000LARK0", name: "lark-server", online: true });
const IPHONE = makeDevice({ id: "01JF0000000000000000IPHONE", name: "iPhone", kind: "phone", online: null });
const CHROME = makeDevice({ id: "01JF0000000000000000CHROME", name: "Linux – Chrome", kind: "browser", online: null });
const DEVICES = [THINKPAD, MF_PC, IPHONE, LARK, CHROME];

/** This browser is on mf-pc. */
const ME: RegisteredMe = { ...makeMe(), device: { id: MF_PC.id, name: "mf-pc", kind: "machine" } };

beforeEach(() => history.replaceState(null, "", "/"));

function list(over: Partial<Parameters<typeof MachineList>[0]> = {}) {
  const props = {
    id: "test",
    me: ME,
    devices: DEVICES,
    error: false,
    onRetry: vi.fn(),
    onNavigate: vi.fn(),
    ...over,
  };
  render(<MachineList {...props} />);
  return props;
}

test("machines are listed by name, each a link to its page with a presence dot", () => {
  list();
  const machines = screen.getByRole("list", { name: "Machines" });
  const rows = within(machines).getAllByRole("link");
  expect(rows.map((r) => r.getAttribute("href"))).toEqual([
    "#/machine/lark-server",
    "#/machine/mf-pc",
    "#/machine/thinkpad",
  ]);
  // Filled for online, hollow for offline; the word "offline" follows the name of an offline one.
  expect(rows.map((r) => r.querySelector(".dot")?.className)).toEqual([
    "dot dot-online",
    "dot dot-online",
    "dot dot-offline",
  ]);
  expect(rows[0]).not.toHaveTextContent("offline");
  expect(rows[2]).toHaveTextContent(/^thinkpad offline$/);
  // The dot has a text alternative; "offline" is already said in words.
  expect(within(machines).getByRole("link", { name: "lark-server online" })).toBe(rows[0]);
  expect(within(machines).getByRole("link", { name: "thinkpad offline" })).toBe(rows[2]);
  expect(rows[0].querySelector(".dot")).toHaveAttribute("aria-hidden", "true");
});

test('"this device" marks the machine this browser is on', () => {
  list();
  const row = screen.getByRole("link", { name: /^mf-pc/ });
  expect(row).toHaveTextContent(/^mf-pc this device online$/);
  expect(screen.getAllByText("this device")).toHaveLength(1);
});

test("a phone is listed under Phones and tablets with the phone icon and no link; a browser is not listed", () => {
  list();
  const phones = screen.getByRole("list", { name: "Phones and tablets" });
  expect(within(phones).getAllByRole("listitem").map((r) => r.textContent)).toEqual(["iPhone"]);
  expect(within(phones).queryAllByRole("link")).toHaveLength(0);
  const icon = render(<PhoneIcon />).container.innerHTML;
  expect(within(phones).getByRole("listitem").querySelector("svg")?.outerHTML).toBe(icon);
  expect(screen.queryByText("Linux – Chrome")).toBeNull();
});

test("Phones and tablets is left out when there are none", () => {
  list({ devices: [THINKPAD] });
  expect(screen.getByRole("list", { name: "Machines" })).toBeVisible();
  expect(screen.queryByText("Phones and tablets")).toBeNull();
});

test("no machines yet says so", () => {
  list({ devices: [IPHONE] });
  expect(screen.getByText("No machines yet.")).toBeVisible();
});

test("the machine shown now is the current row", () => {
  list({ current: "thinkpad" });
  expect(screen.getByRole("link", { name: "thinkpad offline" })).toHaveAttribute("aria-current", "page");
  expect(screen.getByRole("link", { name: "lark-server online" })).not.toHaveAttribute("aria-current");
});

test("following a row navigates in the app (and tells the caller); a modified click is left to the browser", () => {
  const onOpen = vi.fn();
  const props = list({ onOpen });
  const row = screen.getByRole("link", { name: "thinkpad offline" });
  expect(fireEvent.click(row)).toBe(false); // default prevented
  expect(props.onNavigate).toHaveBeenCalledWith({ view: "machine", name: "thinkpad" });
  expect(onOpen).toHaveBeenCalledOnce();

  expect(fireEvent.click(row, { ctrlKey: true })).toBe(true);
  expect(props.onNavigate).toHaveBeenCalledOnce();
});

test("while the first load runs it says Loading…", () => {
  list({ devices: null });
  expect(screen.getByText("Loading…")).toBeVisible();
});

test("a failing /devices shows Could not load devices. and Try again refetches", () => {
  const props = list({ devices: null, error: true });
  expect(screen.queryByText("Loading…")).toBeNull();
  expect(screen.getByText("Could not load devices.")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(props.onRetry).toHaveBeenCalledOnce();
});

test("a failed refresh keeps the last list and offers Try again under it", () => {
  list({ error: true });
  expect(screen.getByRole("list", { name: "Machines" })).toBeVisible();
  expect(screen.getByText("Could not load devices.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Try again" })).toBeVisible();
});

test("devices are sorted by name ignoring case (phones may have capitals)", () => {
  list({
    devices: [
      makeDevice({ id: "01JF00000000000000000TAB00", name: "Tab S10", kind: "phone", online: null }),
      makeDevice({ id: "01JF0000000000000000IPHONE", name: "iPhone", kind: "phone", online: null }),
    ],
  });
  const rows = within(screen.getByRole("list", { name: "Phones and tablets" })).getAllByRole("listitem");
  expect(rows.map((r) => r.textContent)).toEqual(["iPhone", "Tab S10"]);
});
