import { DEVICE_KEY } from "../api/client";
import type { Device } from "../api/types";
import { BROWSER_DEVICE_KEY, leaveMachine } from "./browserOn";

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

test("when the kept browser is gone too, the device key goes first and then the kept id", () => {
  const writes = recordWrites();
  expect(leaveMachine([])).toBeNull();
  expect(writes).toEqual([["remove", DEVICE_KEY], ["remove", BROWSER_DEVICE_KEY]]);
  expect(localStorage.getItem(DEVICE_KEY)).toBeNull();
});
