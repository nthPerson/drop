import { pushEnv, stubPush } from "../test/push";
import { state, turnOff, turnOn } from "./push";

afterEach(() => pushEnv.restore());

test("permission_requested_before_any_await", async () => {
  const env = stubPush({ permission: "granted" });
  const on = turnOn();
  // iOS allows the prompt only inside the tap: it was asked for before turnOn yielded once.
  expect(env.order).toEqual(["permission"]);
  await expect(on).resolves.toBe("on");
  expect(env.order).toEqual(["permission", "GET /push", "ready", "subscribe", "PUT /push/subscription"]);
  expect(env.subscribeOptions).toEqual({ userVisibleOnly: true, applicationServerKey: expect.any(Uint8Array) });
  // The server's base64url key, decoded: an uncompressed P-256 point is 65 bytes starting with 4.
  const key = env.subscribeOptions!.applicationServerKey as Uint8Array;
  expect(key.length).toBe(65);
  expect(key[0]).toBe(4);
  expect(env.bodies["PUT /push/subscription"]).toEqual({
    endpoint: "https://push.invalid/sub-1",
    keys: { p256dh: "BPd", auth: "au" },
  });
});

test("denied_permission_subscribes_nothing", async () => {
  const env = stubPush({ permission: "denied" });
  await expect(turnOn()).resolves.toBe("denied");
  expect(env.order).toEqual(["permission"]);
  // Dismissed without a choice: still off, nothing subscribed either.
  const again = stubPush({ permission: "default" });
  await expect(turnOn()).resolves.toBe("off");
  expect(again.order).toEqual(["permission"]);
});

test("a subscription the server refuses is undone in the browser, and the refusal is passed on", async () => {
  const env = stubPush({ permission: "granted", putStatus: 422 });
  await expect(turnOn()).rejects.toMatchObject({ code: "not_push_service" });
  expect(env.order).toEqual(["permission", "GET /push", "ready", "subscribe", "PUT /push/subscription", "unsubscribe"]);
});

test("turnOff_unsubscribes_then_tells_server", async () => {
  const env = stubPush({ permission: "granted", subscribed: true });
  await turnOff();
  expect(env.order).toEqual(["ready", "getSubscription", "unsubscribe", "POST /push/unsubscribe"]);
  expect(env.bodies["POST /push/unsubscribe"]).toEqual({ endpoint: "https://push.invalid/sub-1" });
});

test("state_needs_home_screen_on_ios_safari_tab", async () => {
  // iPhone Safari in a tab: no PushManager until Drop is on the Home Screen.
  const env = stubPush({
    ua: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1",
    pushManager: false,
  });
  await expect(state()).resolves.toBe("needs-home-screen");
  expect(env.order).toEqual([]);
  // Another browser without PushManager simply cannot.
  stubPush({ pushManager: false });
  await expect(state()).resolves.toBe("unsupported");
});

test("state: denied before the server is asked, else what the server says", async () => {
  stubPush({ permission: "denied", subscribed: true });
  await expect(state()).resolves.toBe("denied");
  const env = stubPush({ permission: "granted", subscribed: true });
  await expect(state()).resolves.toBe("on");
  expect(env.order).toEqual(["GET /push", "getSubscription"]);
  stubPush({ permission: "default", subscribed: false });
  await expect(state()).resolves.toBe("off");
  // The server still has one, but this browser lost its own: off, so the switch subscribes again.
  stubPush({ permission: "granted", subscribed: true, lost: true });
  await expect(state()).resolves.toBe("off");
});
