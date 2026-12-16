import { vi } from "vitest";

/** A server key as `GET /push` sends it: an uncompressed P-256 point (65 bytes, first 4), base64url. */
export const SERVER_KEY = btoa(String.fromCharCode(4, ...Array.from({ length: 64 }, (_, i) => i + 1)))
  .replace(/\+/g, "-")
  .replace(/\//g, "_")
  .replace(/=+$/, "");

export const ENDPOINT = "https://push.invalid/sub-1";

interface Options {
  /** What `Notification.permission` is and `requestPermission()` answers. */
  permission?: NotificationPermission;
  /** The server's `subscribed`, and whether the browser holds a subscription (unless `lost`). */
  subscribed?: boolean;
  /** The browser lost its subscription while the server still has one. */
  lost?: boolean;
  ua?: string;
  /** `false`: no `PushManager` (Safari in a tab on iOS, an old browser). */
  pushManager?: boolean;
  /** `PUT /push/subscription` answers this error status instead of 200. */
  putStatus?: number;
  /** What `POST /push/test` answers. */
  testCounts?: { sent: number; failed: number; removed: number };
  /** This device's notification choices as `GET /push` reports them (both on by default). */
  prefs?: { arrivals: boolean; problems: boolean };
  /** `PUT /push/prefs` answers this error status instead of 200. */
  prefsStatus?: number;
}

export interface PushEnv {
  /** Every step, in order: "permission", "ready", "subscribe", "getSubscription", "unsubscribe", "<METHOD> <path>". */
  order: string[];
  bodies: Record<string, unknown>;
  subscribeOptions: PushSubscriptionOptionsInit | null;
}

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });

/** The browser's push machinery and the server's push routes, stubbed; `pushEnv.restore()` undoes it. */
export function stubPush(o: Options = {}): PushEnv {
  pushEnv.restore();
  const env: PushEnv = { order: [], bodies: {}, subscribeOptions: null };
  const permission = o.permission ?? "default";
  const sub = {
    endpoint: ENDPOINT,
    toJSON: () => ({ endpoint: ENDPOINT, keys: { p256dh: "BPd", auth: "au" } }),
    unsubscribe: vi.fn(async () => {
      env.order.push("unsubscribe");
      return true;
    }),
  };
  let current = o.subscribed && !o.lost ? sub : null;
  let prefs = { arrivals: true, problems: true, ...o.prefs };
  const registration = {
    pushManager: {
      subscribe: vi.fn(async (opts: PushSubscriptionOptionsInit) => {
        env.order.push("subscribe");
        env.subscribeOptions = opts;
        current = sub;
        return sub;
      }),
      getSubscription: vi.fn(async () => {
        env.order.push("getSubscription");
        return current;
      }),
    },
  };
  Object.defineProperty(navigator, "serviceWorker", {
    configurable: true,
    value: {
      getRegistration: async () => registration,
      get ready() {
        env.order.push("ready");
        return Promise.resolve(registration);
      },
    },
  });
  if (o.ua) Object.defineProperty(navigator, "userAgent", { configurable: true, value: o.ua });
  if (o.pushManager !== false) vi.stubGlobal("PushManager", class {});
  vi.stubGlobal("Notification", {
    permission,
    requestPermission: vi.fn(() => {
      env.order.push("permission");
      return Promise.resolve(permission);
    }),
  });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const key = `${init?.method ?? "GET"} ${url.replace(/^\/api\/v1/, "")}`;
      env.order.push(key);
      if (typeof init?.body === "string") env.bodies[key] = JSON.parse(init.body);
      switch (key) {
        case "GET /push":
          return json(200, { public_key: SERVER_KEY, subscribed: !!o.subscribed, ...prefs });
        case "PUT /push/subscription":
          return o.putStatus
            ? json(o.putStatus, { error: { code: "not_push_service", message: "Notifications go only through a known push service." } })
            : json(200, { subscription: { id: "01JF0000000000000000SUB001", device_id: "01JF0000000000000000000ME0", created_at: "2026-12-15T10:00:00Z" } });
        case "POST /push/unsubscribe":
          return json(200, { removed: 1 });
        case "PUT /push/prefs":
          if (o.prefsStatus) return json(o.prefsStatus, { error: { code: "bad_prefs", message: "Send arrivals, problems or both, each true or false." } });
          prefs = { ...prefs, ...(env.bodies[key] as Partial<typeof prefs>) };
          return json(200, prefs);
        case "POST /push/test":
          return json(200, o.testCounts ?? { sent: 0, failed: 1, removed: 0 });
      }
      return json(404, { error: { code: "not_found", message: "Not found." } });
    }),
  );
  return env;
}

export const pushEnv = {
  restore(): void {
    vi.unstubAllGlobals();
    delete (navigator as { serviceWorker?: unknown }).serviceWorker;
    delete (navigator as { userAgent?: unknown }).userAgent;
  },
};
