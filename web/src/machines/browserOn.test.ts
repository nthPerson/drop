import { DEVICE_KEY } from "../api/client";
import type { Device } from "../api/types";
import { BROWSER_DEVICE_KEY, fallBackToBrowser, leaveMachine } from "./browserOn";

const BROWSER: Device = { id: "01JF0000000000000000BROWSER", name: "mf-pc – Firefox", kind: "browser" };
const MACHINE = "01JF0000000000000000MACHINE";

/** Every write to localStorage, in order: `["set", key]` or `["remove", key]`. */
function recordWrites(): string[][] {
  const writes: string[][] = [];
  const set = Storage.prototype.setItem;
  const remove = Storage.prototype.removeItem;
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key: string, value: string) {
    writes.push(["set", key]);
    set.call(this, key, value);
  });
  vi.spyOn(Storage.prototype, "removeItem").mockImplementation(function (this: Storage, key: string) {
    writes.push(["remove", key]);
    remove.call(this, key);
  });
  return writes;
}

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem(DEVICE_KEY, MACHINE);
  localStorage.setItem(BROWSER_DEVICE_KEY, BROWSER.id);
});
afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

test("leaving a machine writes the device key before it forgets the kept browser id", () => {
  // Another tab reading between the two writes must never find the browser's id missing while
  // the device key still names the machine: it would ask for a name and make a second browser.
  const writes = recordWrites();
  expect(leaveMachine([BROWSER])).toEqual(BROWSER);
  expect(writes).toEqual([["set", DEVICE_KEY], ["remove", BROWSER_DEVICE_KEY]]);
  expect(localStorage.getItem(DEVICE_KEY)).toBe(BROWSER.id);
  expect(localStorage.getItem(BROWSER_DEVICE_KEY)).toBeNull();
});

test("a kept id that names the Claude connector never becomes this browser's device", () => {
  const connector: Device = { id: "01JF0000000000000000CNNCTR", name: "Claude (claude.ai)", kind: "connector" };
  localStorage.setItem(BROWSER_DEVICE_KEY, connector.id);
  expect(leaveMachine([connector])).toBeNull();
  expect(localStorage.getItem(DEVICE_KEY)).toBeNull();
  expect(localStorage.getItem(BROWSER_DEVICE_KEY)).toBeNull();
});

test("a kept id that names the iPhone Shortcut never becomes this browser's device", () => {
  const shortcut: Device = { id: "01JF0000000000000000SHRTCT", name: "iPhone Shortcut", kind: "shortcut" };
  localStorage.setItem(BROWSER_DEVICE_KEY, shortcut.id);
  expect(leaveMachine([shortcut])).toBeNull();
  expect(localStorage.getItem(DEVICE_KEY)).toBeNull();
  expect(localStorage.getItem(BROWSER_DEVICE_KEY)).toBeNull();
});

test("when the kept browser is gone too, the device key goes first and then the kept id", () => {
  const writes = recordWrites();
  expect(leaveMachine([])).toBeNull();
  expect(writes).toEqual([["remove", DEVICE_KEY], ["remove", BROWSER_DEVICE_KEY]]);
  expect(localStorage.getItem(DEVICE_KEY)).toBeNull();
});

// Final fix wave, C4: storage is not the server; a kept id becomes the device key only as a ULID.
test.each([
  ["a newline in it", "01JF0000000000000000BROWSR\nX"],
  ["not an id at all", "anything"],
  ["an empty string", ""],
])("falling back ignores a kept browser id with %s", (_what, kept) => {
  localStorage.setItem(DEVICE_KEY, "01JF00000000000000000LARK0");
  localStorage.setItem(BROWSER_DEVICE_KEY, kept);
  expect(fallBackToBrowser()).toBe(false);
  expect(localStorage.getItem(DEVICE_KEY)).toBe("01JF00000000000000000LARK0");
  expect(localStorage.getItem(BROWSER_DEVICE_KEY)).toBeNull();
});

test("falling back uses a kept browser id that is a ULID", () => {
  localStorage.setItem(DEVICE_KEY, "01JF00000000000000000LARK0");
  localStorage.setItem(BROWSER_DEVICE_KEY, "01JF0000000000000000BRWSR0");
  expect(fallBackToBrowser()).toBe(true);
  expect(localStorage.getItem(DEVICE_KEY)).toBe("01JF0000000000000000BRWSR0");
});
