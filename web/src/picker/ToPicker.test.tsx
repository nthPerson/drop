import { fireEvent, render, screen, within } from "@testing-library/react";
import type { DeviceInfo } from "../api/types";
import { controls } from "../test/controls";
import { makeDevice } from "../test/factories";
import type { Target } from "./target";
import { ToPicker } from "./ToPicker";

const THINKPAD = makeDevice({ id: "01JF0000000000000000THINKP", name: "thinkpad", online: false });
const LARK_SERVER = makeDevice({ id: "01JF0000000000000000LARKSV", name: "lark-server", online: true });
const MF_PC = makeDevice({
  id: "01JF0000000000000000MFPC00",
  name: "MF-PC",
  online: true,
  agent: {
    version: "0.3.0",
    platform: "win32",
    runs_as: "startup",
    home: "C:\\Users\\o",
    roots: [
      { alias: "inbox", path: "C:\\Users\\o\\Drop", configured: "~/Drop" },
      { alias: "music", path: "C:\\Users\\o\\Music", configured: "~/Music" },
    ],
  },
});
const PHONE = makeDevice({ id: "01JF0000000000000000IPHONE", name: "iPhone", kind: "phone", online: null });
const BROWSER = makeDevice({ id: "01JF0000000000000000BROWSR", name: "mf-pc – Firefox", kind: "browser", online: null });
const DEVICES: DeviceInfo[] = [THINKPAD, PHONE, MF_PC, BROWSER, LARK_SERVER];

type Props = Parameters<typeof ToPicker>[0];
const picker = (over: Partial<Props> = {}) => {
  const props: Props = {
    title: "Send to",
    includeFeed: true,
    devices: DEVICES,
    value: { kind: "feed" },
    wide: true,
    onPick: vi.fn(),
    onClose: vi.fn(),
    ...over,
  };
  render(<ToPicker {...props} />);
  return props;
};
/** Each machine row: its name and the words of its choice buttons. */
const rows = () =>
  screen.getAllByRole("group").map((g) => [g.querySelector(".device-name")?.textContent, controls(g).map((b) => b.textContent)]);
const group = (name: string) => screen.getByRole("group", { name: new RegExp(`^${name}\\b`) });

test("Feed first, then each machine by name with notify and its folders, then the phones; browsers are not listed", () => {
  picker();
  const dialog = screen.getByRole("dialog", { name: "Send to" });
  expect(controls(dialog)[0]).toHaveTextContent("Feed");
  expect(rows()).toEqual([
    ["lark-server", ["notify", "inbox", "downloads"]],
    ["MF-PC", ["notify", "inbox", "music"]],
    ["thinkpad", ["notify", "inbox", "downloads"]],
    ["iPhone", ["notify"]],
  ]);
  expect(screen.queryByText("mf-pc – Firefox")).toBeNull();
});

test("a connector device is never offered as a target", () => {
  const connector = makeDevice({ id: "01JF0000000000000000CNNCTR", kind: "connector", name: "Claude (claude.ai)", online: null });
  const { unmount } = render(
    <ToPicker title="Send to" includeFeed devices={[...DEVICES, connector]} value={{ kind: "feed" }} wide onPick={vi.fn()} onClose={vi.fn()} />,
  );
  expect(rows().map(([name]) => name)).toEqual(["lark-server", "MF-PC", "thinkpad", "iPhone"]);
  expect(screen.queryByText("Claude (claude.ai)")).toBeNull();
  unmount();
  picker({ devices: [connector] });
  expect(screen.getByText("No machines yet. Add one in Settings.")).toBeVisible();
  expect(screen.queryByText("Claude (claude.ai)")).toBeNull();
});

test("the iPhone Shortcut is never offered as a target", () => {
  const shortcut = makeDevice({ id: "01JF0000000000000000SHRTCT", kind: "shortcut", name: "iPhone Shortcut", online: null });
  const { unmount } = render(
    <ToPicker title="Send this item to" includeFeed={false} devices={[...DEVICES, shortcut]} value={{ kind: "feed" }} wide onPick={vi.fn()} onClose={vi.fn()} />,
  );
  expect(rows().map(([name]) => name)).toEqual(["lark-server", "MF-PC", "thinkpad", "iPhone"]);
  expect(screen.queryByText("iPhone Shortcut")).toBeNull();
  unmount();
  picker({ devices: [shortcut] });
  expect(screen.getByText("No machines yet. Add one in Settings.")).toBeVisible();
  expect(screen.queryByText("iPhone Shortcut")).toBeNull();
});

test("an offline machine says so, keeps a hollow dot, and can still be chosen", () => {
  const props = picker();
  const thinkpad = group("thinkpad");
  expect(thinkpad).toHaveAccessibleName("thinkpad offline");
  expect(within(thinkpad).getByText("offline")).toBeVisible();
  expect(thinkpad.querySelector(".dot.dot-offline")).not.toBeNull();
  const online = group("lark-server");
  expect(online).toHaveAccessibleName("lark-server online");
  expect(online.querySelector(".dot.dot-online")).not.toBeNull();

  fireEvent.click(within(thinkpad).getByRole("button", { name: "downloads" }));
  const picked: Target = { kind: "machine", id: THINKPAD.id, name: "thinkpad", mode: "folder", root: "downloads" };
  expect(props.onPick).toHaveBeenCalledWith(picked);
});

test("notify and the feed are choices too", () => {
  const props = picker();
  fireEvent.click(within(group("MF-PC")).getByRole("button", { name: "notify" }));
  expect(props.onPick).toHaveBeenLastCalledWith({ kind: "machine", id: MF_PC.id, name: "MF-PC", mode: "notify" });
  fireEvent.click(screen.getByRole("button", { name: "Feed" }));
  expect(props.onPick).toHaveBeenLastCalledWith({ kind: "feed" });
});

test("the current choice is marked", () => {
  picker({ value: { kind: "machine", id: MF_PC.id, name: "MF-PC", mode: "folder", root: "music" } });
  const current = screen.getAllByRole("button").filter((b) => b.getAttribute("aria-current") === "true");
  expect(current).toEqual([within(group("MF-PC")).getByRole("button", { name: "music" })]);
  expect(screen.getByRole("button", { name: "Feed" })).not.toHaveAttribute("aria-current");
});

test("without the Feed row, titled for an item", () => {
  picker({ title: "Send this item to", includeFeed: false, value: null });
  expect(screen.getByRole("dialog", { name: "Send this item to" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Feed" })).toBeNull();
  expect(rows().map(([name]) => name)).toEqual(["lark-server", "MF-PC", "thinkpad", "iPhone"]);
});

test("loading, and no machines yet", () => {
  const { unmount } = render(
    <ToPicker title="Send this item to" includeFeed={false} devices={null} value={null} wide onPick={vi.fn()} onClose={vi.fn()} />,
  );
  expect(screen.getByText("Loading…")).toBeVisible();
  unmount();
  picker({ devices: [BROWSER] });
  expect(screen.getByText("No machines yet. Add one in Settings.")).toBeVisible();
});

test("Escape closes, and goes no further than the picker", () => {
  // The preview behind the picker closes on Escape too; one press closes one thing.
  const behind = vi.fn();
  document.addEventListener("keydown", behind);
  const props = picker();
  fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
  fireEvent.keyDown(document, { key: "Escape" });
  expect(props.onClose).toHaveBeenCalledTimes(2);
  expect(behind).not.toHaveBeenCalled();
  document.removeEventListener("keydown", behind);
});

test("desktop: a popover that takes focus and closes on a press outside", () => {
  const outside = document.createElement("button");
  document.body.append(outside);
  const props = picker();
  const dialog = screen.getByRole("dialog", { name: "Send to" });
  expect(dialog).toHaveClass("picker-popover");
  expect(dialog).not.toHaveAttribute("aria-modal");
  expect(dialog).toContainElement(document.activeElement as HTMLElement);
  fireEvent.pointerDown(dialog);
  expect(props.onClose).not.toHaveBeenCalled();
  fireEvent.pointerDown(outside);
  expect(props.onClose).toHaveBeenCalledTimes(1);
  outside.remove();
});

test("phone: a bottom sheet with a close button over a dimmed screen; both close it", () => {
  const props = picker({ wide: false });
  const dialog = screen.getByRole("dialog", { name: "Send to" });
  expect(dialog).toHaveClass("bottom-sheet");
  expect(dialog).toHaveAttribute("aria-modal", "true");
  const close = within(dialog).getByRole("button", { name: "Close" });
  expect(close).toHaveFocus();
  fireEvent.click(close);
  fireEvent.click(screen.getByTestId("picker-backdrop"));
  expect(props.onClose).toHaveBeenCalledTimes(2);
});

test("opening and choosing are not history entries", () => {
  window.location.hash = "#/";
  const before = window.history.length;
  const props = picker({ wide: false });
  fireEvent.click(within(group("thinkpad")).getByRole("button", { name: "inbox" }));
  expect(props.onPick).toHaveBeenCalled();
  expect(window.location.hash).toBe("#/");
  expect(window.history.length).toBe(before);
});

// ---- Fix round 1 ----

test("a repeated Enter or Space inside the picker activates nothing; a first press does", () => {
  // A held key repeats keydown; each repeated Enter would click the focused button again.
  picker();
  const inbox = within(group("thinkpad")).getByRole("button", { name: "inbox" });
  // fireEvent returns false when the default action (the button's activation) was prevented.
  expect(fireEvent.keyDown(inbox, { key: "Enter", repeat: true })).toBe(false);
  expect(fireEvent.keyDown(inbox, { key: " ", repeat: true })).toBe(false);
  expect(fireEvent.keyDown(inbox, { key: "Enter" })).toBe(true);
  expect(fireEvent.keyDown(inbox, { key: "ArrowDown", repeat: true })).toBe(true);
});

test("phone: everything behind the sheet is inert while it is open, and only that is restored", () => {
  const already = document.createElement("div");
  already.setAttribute("inert", "");
  document.body.append(already);
  const { container, unmount } = render(
    <ToPicker title="Send to" includeFeed devices={DEVICES} value={null} wide={false} onPick={vi.fn()} onClose={vi.fn()} />,
  );
  const sheet = screen.getByRole("dialog", { name: "Send to" });
  expect(container).toHaveAttribute("inert");
  expect(sheet.closest("[inert]")).toBeNull();
  unmount();
  expect(container).not.toHaveAttribute("inert");
  expect(already).toHaveAttribute("inert");
  already.remove();
});

test("desktop: focus moving out of the popover closes it; moving to its opener does not", () => {
  const outside = document.createElement("button");
  document.body.append(outside);
  const opener = document.createElement("button");
  const props = picker();
  const dialog = screen.getByRole("dialog", { name: "Send to" });
  dialog.parentElement?.prepend(opener); // the element the picker is rendered in holds its opener
  const inbox = within(group("thinkpad")).getByRole("button", { name: "inbox" });
  fireEvent.focusOut(inbox, { relatedTarget: within(group("MF-PC")).getByRole("button", { name: "music" }) });
  fireEvent.focusOut(inbox, { relatedTarget: opener });
  fireEvent.focusOut(inbox, { relatedTarget: null }); // the window lost focus
  expect(props.onClose).not.toHaveBeenCalled();
  fireEvent.focusOut(inbox, { relatedTarget: outside });
  expect(props.onClose).toHaveBeenCalledTimes(1);
  outside.remove();
});

test("a failed first load of the devices says so with Try again, not Loading…", () => {
  const onRetry = vi.fn();
  render(
    <ToPicker title="Send this item to" includeFeed={false} devices={null} error onRetry={onRetry} value={null} wide onPick={vi.fn()} onClose={vi.fn()} />,
  );
  expect(screen.queryByText("Loading…")).toBeNull();
  expect(screen.getByText("Couldn't load your devices.")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(onRetry).toHaveBeenCalledTimes(1);
});

test("a machine whose agent reported no folders offers notify only", () => {
  picker({ devices: [makeDevice({ ...MF_PC, agent: { ...MF_PC.agent!, roots: [] } })] });
  expect(rows()).toEqual([["MF-PC", ["notify"]]]);
});

test("each choice is described by its machine's name, so a list of buttons tells them apart", () => {
  picker();
  expect(within(group("thinkpad")).getByRole("button", { name: "inbox" })).toHaveAccessibleDescription("thinkpad");
  expect(within(group("MF-PC")).getByRole("button", { name: "notify" })).toHaveAccessibleDescription("MF-PC");
});

// ---- M4: phones and tablets ---------------------------------------------------------------------

const PIXEL = makeDevice({ id: "01JF0000000000000000PIXEL7", name: "Pixel", kind: "phone", online: null, push: true });

test("phones_listed_after_machines_notify_only", () => {
  const props = picker({ devices: [PIXEL, ...DEVICES], value: { kind: "phone", id: PHONE.id, name: "iPhone" } });
  const dialog = screen.getByRole("dialog", { name: "Send to" });
  // Under their own heading, after every machine, by name.
  const heading = within(dialog).getByRole("heading", { name: "Phones and tablets" });
  expect(heading.compareDocumentPosition(group("thinkpad")) & Node.DOCUMENT_POSITION_PRECEDING).toBeTruthy();
  expect(rows().slice(-2)).toEqual([
    ["iPhone", ["notify"]],
    ["Pixel", ["notify"]],
  ]);
  // No presence: a phone has no dot and no "offline".
  const pixel = group("Pixel");
  expect(pixel.querySelector(".dot")).toBeNull();
  expect(within(pixel).queryByText("offline")).toBeNull();
  // The current choice is marked; a press picks the phone.
  expect(within(group("iPhone")).getByRole("button", { name: "notify" })).toHaveAttribute("aria-current", "true");
  const notify = within(pixel).getByRole("button", { name: "notify" });
  expect(notify).toHaveAccessibleDescription("Pixel");
  fireEvent.click(notify);
  expect(props.onPick).toHaveBeenCalledWith({ kind: "phone", id: PIXEL.id, name: "Pixel" });
});

test("phones are listed for an item too, and with no machine at all", () => {
  picker({ title: "Send this item to", includeFeed: false, devices: [PIXEL, BROWSER] });
  expect(screen.getByText("No machines yet. Add one in Settings.")).toBeVisible();
  expect(rows()).toEqual([["Pixel", ["notify"]]]);
});

test("phone_without_push_says_notifications_off", () => {
  const props = picker({ devices: [PIXEL, makeDevice({ ...PHONE, push: false })] });
  expect(within(group("iPhone")).getByText("Notifications are off on this device")).toBeVisible();
  expect(group("iPhone")).toHaveAccessibleName("iPhone Notifications are off on this device");
  expect(within(group("Pixel")).queryByText("Notifications are off on this device")).toBeNull();
  // It can still be chosen: the item is marked for it in the feed.
  fireEvent.click(within(group("iPhone")).getByRole("button", { name: "notify" }));
  expect(props.onPick).toHaveBeenCalledWith({ kind: "phone", id: PHONE.id, name: "iPhone" });
});
