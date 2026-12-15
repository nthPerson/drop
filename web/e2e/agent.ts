import http from "node:http";
import type { APIRequestContext } from "@playwright/test";
import type { Delivery, DeliveryResult } from "../src/api/types";

/**
 * A machine's side of Drop for the browser tests: enrolment and the agent protocol (contract C5) on
 * listener T, which the test server runs on its web port + 1 (`playwright.config.ts`). T refuses
 * browsers, so these requests go through Node's `http` module, never the page or Playwright's
 * request context, and carry no `Origin` or `Sec-Fetch-Site`.
 *
 * One Playwright run shares one server: each spec enrols a machine name of its own.
 */

const port = Number(process.env.DROP_E2E_PORT ?? 8760);
/** Listener W's origin, which its mutation guard compares `Origin` with. */
const WEB_ORIGIN = `http://127.0.0.1:${port}`;
const TAILNET = { host: "127.0.0.1", port: port + 1 };
/**
 * How long T has to start answering. On some machines (WSL) a connection to a port nobody listens
 * on hangs instead of being refused; this turns that into a clear failure instead of a test timeout.
 */
const ANSWER_TIMEOUT_MS = 10_000;

/** Fails `req` unless its response starts within `ANSWER_TIMEOUT_MS`. */
function answerWithin(req: http.ClientRequest, what: string): void {
  const timer = setTimeout(() => {
    req.destroy(new Error(`${what}: listener T (${TAILNET.host}:${TAILNET.port}) did not answer`));
  }, ANSWER_TIMEOUT_MS);
  req.once("response", () => clearTimeout(timer));
  req.once("close", () => clearTimeout(timer));
}

export interface Root {
  alias: string;
  path: string;
  configured: string;
}

interface Answer {
  status: number;
  body: unknown;
}

function headersFor(token: string | null, payload?: string): http.OutgoingHttpHeaders {
  const headers: http.OutgoingHttpHeaders = {};
  if (token !== null) headers.Authorization = `Bearer ${token}`;
  if (payload !== undefined) {
    headers["Content-Type"] = "application/json";
    headers["Content-Length"] = Buffer.byteLength(payload);
  }
  return headers;
}

/** One JSON request to T under `/api/v1`; any status is answered, not thrown. */
function call(method: string, path: string, token: string | null, body?: unknown): Promise<Answer> {
  const payload = body === undefined ? undefined : JSON.stringify(body);
  return new Promise((resolve, reject) => {
    const req = http.request(
      { ...TAILNET, method, path: `/api/v1${path}`, headers: headersFor(token, payload) },
      (res) => {
        const chunks: Buffer[] = [];
        res.on("data", (chunk: Buffer) => chunks.push(chunk));
        res.on("error", reject);
        res.on("end", () => {
          const text = Buffer.concat(chunks).toString("utf8");
          try {
            resolve({ status: res.statusCode ?? 0, body: text ? JSON.parse(text) : null });
          } catch (e) {
            reject(e instanceof Error ? e : new Error(String(e)));
          }
        });
      },
    );
    answerWithin(req, `${method} ${path}`);
    req.on("error", reject);
    req.end(payload);
  });
}

/** The body of a 2xx answer; anything else fails the test with the status and the server's error. */
function ok<T>(answer: Answer, what: string): T {
  if (answer.status < 200 || answer.status >= 300) {
    throw new Error(`${what} answered ${answer.status}: ${JSON.stringify(answer.body)}`);
  }
  return answer.body as T;
}

/**
 * Enrols a machine as `drop enroll` does: a one-time code from W (`POST /enroll-codes`, with the
 * `Origin` every W mutation needs), redeemed on T. The name must be one no other spec uses.
 */
export async function enrolMachine(request: APIRequestContext, name: string): Promise<{ id: string; token: string }> {
  const res = await request.post(`${WEB_ORIGIN}/api/v1/enroll-codes`, { headers: { Origin: WEB_ORIGIN }, data: {} });
  if (!res.ok()) throw new Error(`enroll-codes answered ${res.status()}: ${await res.text()}`);
  const { code } = (await res.json()) as { code: string };
  const enrolled = ok<{ device: { id: string }; token: string }>(
    await call("POST", "/enroll", null, { code, name, platform: "linux" }),
    "enroll",
  );
  return { id: enrolled.device.id, token: enrolled.token };
}

/** The `close()` of every stream `holdStream` opened that is still open. */
const openStreams = new Set<() => Promise<void>>();

/**
 * Closes every stream still open. A spec that calls `holdStream` runs this in `test.afterEach`, so
 * a test that fails before its own `close()` leaves no machine online for the tests after it.
 */
export async function closeStreams(): Promise<void> {
  await Promise.all([...openStreams].map((close) => close()));
}

/**
 * Opens the machine's agent stream (`GET /agent/events`) and leaves it open: while it is, the
 * machine is online. Resolves once the server has answered; `close()` ends the stream and resolves
 * when the connection is closed (calling it again is harmless). The machine reads as offline 15
 * seconds later (the presence grace). See `closeStreams`.
 */
export function holdStream(token: string): Promise<() => Promise<void>> {
  return new Promise((resolve, reject) => {
    const req = http.request(
      // Its own connection, so closing it cannot touch a pooled one.
      { ...TAILNET, method: "GET", path: "/api/v1/agent/events", headers: headersFor(token), agent: false },
      (res) => {
        if (res.statusCode !== 200) {
          res.resume();
          reject(new Error(`agent/events answered ${res.statusCode}`));
          return;
        }
        res.resume(); // the frames themselves are not needed
        res.on("error", () => {}); // destroying the request aborts the response
        const closed = new Promise<void>((done) => res.once("close", () => done()));
        const close = () => {
          openStreams.delete(close);
          req.destroy();
          return closed;
        };
        openStreams.add(close);
        resolve(close);
      },
    );
    answerWithin(req, "agent/events");
    req.on("error", reject); // after `close()` this is a no-op: the promise has settled
    req.end();
  });
}

/** Reports the agent's state (`PUT /agent/state`), as an agent run by hand would. */
export async function reportState(token: string, roots: Root[]): Promise<{ aliases_refused: string[] }> {
  const state = { version: "0.3.0", platform: "linux", runs_as: "foreground", home: "/home/o", roots, aliases: [] };
  return ok(await call("PUT", "/agent/state", token, state), "agent/state");
}

/** Claims a delivery and completes it with `result` (`null` for notify); answers the delivered delivery. */
export async function claimAndComplete(
  token: string,
  deliveryId: string,
  result: DeliveryResult | null,
): Promise<Delivery> {
  const { claim } = ok<{ claim: string }>(await call("POST", `/deliveries/${deliveryId}/claim`, token, {}), "claim");
  return ok(await call("POST", `/deliveries/${deliveryId}/complete`, token, { claim, result }), "complete");
}

/** Claims a delivery and fails it with `code` and `message`; answers the failed delivery. */
export async function claimAndFail(token: string, deliveryId: string, code: string, message: string): Promise<Delivery> {
  const { claim } = ok<{ claim: string }>(await call("POST", `/deliveries/${deliveryId}/claim`, token, {}), "claim");
  return ok(await call("POST", `/deliveries/${deliveryId}/fail`, token, { claim, code, message }), "fail");
}
