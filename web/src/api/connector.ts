import { ACTION_TIMEOUT_MS, api, lostAnswer } from "./client";
import type { ConnectorStatus } from "./types";

/**
 * The server answered a request for a new token, but without a token. It may have made one all
 * the same, which can never be shown.
 */
export class NoTokenError extends Error {
  constructor() {
    super("No token in the Drop server's answer.");
    this.name = "NoTokenError";
  }
}

/** The answer is the connector's status as C3 describes it; anything else is not trusted. */
function isStatus(v: unknown): v is ConnectorStatus {
  if (typeof v !== "object" || v === null) return false;
  const c = v as Record<string, unknown>;
  const timeOrNull = (t: unknown) => t === null || typeof t === "string";
  return typeof c.enabled === "boolean" && timeOrNull(c.token_created_at) && timeOrNull(c.last_used_at);
}

function statusOf(body: unknown): ConnectorStatus {
  const connector = (body as { connector?: unknown } | undefined)?.connector;
  if (!isStatus(connector)) throw new Error("Unexpected answer from the Drop server.");
  return connector;
}

/** `GET /connector`: whether the connector is on, since when, and when it was last used. */
export async function getConnector(): Promise<ConnectorStatus> {
  return statusOf(await api<unknown>("/connector"));
}

/**
 * `POST /connector/token`: a new token, shown once; it replaces any token there was, and cancels
 * the connector's queued deliveries. It cannot be repeated safely, so an answer that never came
 * back is an `AnswerLostError` (`lostAnswer`), one given up after `ACTION_TIMEOUT_MS` a
 * `RequestTimeoutError`, and one without a token a `NoTokenError`. A token is returned even when
 * the status beside it is not one (`connector: null`): the token is live and can be shown only now.
 */
export async function mintConnectorToken(): Promise<{ token: string; connector: ConnectorStatus | null }> {
  let body: unknown;
  try {
    body = await api<unknown>("/connector/token", { method: "POST", body: {}, timeoutMs: ACTION_TIMEOUT_MS });
  } catch (e) {
    throw lostAnswer(e);
  }
  const token = (body as { token?: unknown } | undefined)?.token;
  if (typeof token !== "string" || token === "") throw new NoTokenError();
  const connector = (body as { connector?: unknown }).connector;
  return { token, connector: isStatus(connector) ? connector : null };
}

/** `DELETE /connector/token`: the token stops working and the connector's queued deliveries are cancelled. */
export async function turnOffConnector(): Promise<ConnectorStatus> {
  return statusOf(await api<unknown>("/connector/token", { method: "DELETE", timeoutMs: ACTION_TIMEOUT_MS }));
}

/** A dotted-quad IPv4 address, as the URL parser normalises one. */
const IPV4 = /^\d{1,3}(\.\d{1,3}){3}$/;

/**
 * The connector's address, from the address the web app is served from: `-mcp` added to the
 * first label of the host (spec decision 22), path `/mcp`. `https://drop.example.com` gives
 * `https://drop-mcp.example.com/mcp`. A host that is an IP address or has no dot (a local run)
 * has no such name: `null`.
 */
export function mcpUrl(origin: string): string | null {
  let url: URL;
  try {
    url = new URL(origin);
  } catch {
    return null;
  }
  const host = url.hostname;
  if (host.startsWith("[") || !host.includes(".") || IPV4.test(host)) return null;
  const dot = host.indexOf(".");
  if (dot === 0) return null;
  url.hostname = `${host.slice(0, dot)}-mcp${host.slice(dot)}`;
  return `${url.origin}/mcp`;
}
