import http from "node:http";
import { test as base, expect, type APIRequestContext, type Locator, type Page } from "@playwright/test";

/** Every test fails if the page logs a Content-Security-Policy violation, throws, or gets a 5xx from `/api/`. */
const test = base.extend<{ problems: string[] }>({
  problems: [
    async ({ context }, use) => {
      const problems: string[] = [];
      await context.addInitScript(() => {
        document.addEventListener("securitypolicyviolation", (e) => {
          console.error(`Content Security Policy violation: ${e.violatedDirective} ${e.blockedURI}`);
        });
      });
      context.on("console", (msg) => {
        if (/Content[- ]Security[- ]Policy/i.test(msg.text())) problems.push(`CSP: ${msg.text()}`);
      });
      context.on("weberror", (err) => problems.push(`uncaught: ${err.error().message}`));
      context.on("response", (res) => {
        if (new URL(res.url()).pathname.startsWith("/api/") && res.status() >= 500) {
          problems.push(`${res.status()} from ${res.request().method()} ${res.url()}`);
        }
      });
      await use(problems);
    },
    { auto: true },
  ],
});

/** Turns the connector off through W, as Settings does; turning off what is off changes nothing. */
async function turnOff(request: APIRequestContext, origin: string): Promise<void> {
  expect((await request.delete("/api/v1/connector/token", { headers: { Origin: origin } })).ok()).toBe(true);
}

// Each test starts from an empty feed and a connector that is off (the server lives for the whole run).
test.beforeEach(async ({ request, baseURL }) => {
  const headers = { Origin: baseURL as string };
  for (;;) {
    const res = await request.get("/api/v1/items?limit=50");
    expect(res.ok()).toBe(true);
    const { items } = (await res.json()) as { items: { id: string }[] };
    if (items.length === 0) break;
    for (const item of items) {
      expect((await request.delete(`/api/v1/items/${item.id}`, { headers })).ok()).toBe(true);
    }
  }
  await turnOff(request, baseURL as string);
});

test.afterEach(({ problems }) => {
  expect(problems).toEqual([]);
});
// A test that fails with the connector on must not leave it on: other specs read the devices and the feed.
test.afterEach(({ request, baseURL }) => turnOff(request, baseURL as string));

/**
 * Listener M, the connector's MCP endpoint, which the test server runs on its web port + 2
 * (`playwright.config.ts`). Its requests go through Node's `http` module, as Claude's do, with no
 * `Origin` (M refuses a browser's). Not Playwright's request context: its error messages list the
 * request's headers, and so would print the token.
 */
const port = Number(process.env.DROP_E2E_PORT ?? 8760);
const MCP = { host: "127.0.0.1", port: port + 2 };
/** How long M has to answer (on WSL a port nobody listens on can hang instead of refusing). */
const ANSWER_TIMEOUT_MS = 10_000;
const CONNECTOR_TOKEN = /^dropc_[A-Za-z0-9_-]{43}$/;

interface McpAnswer {
  status: number;
  body: { result?: { isError?: boolean; protocolVersion?: unknown }; error?: { code?: unknown } } | null;
}

let nextId = 1;

/**
 * One JSON-RPC message POSTed to M with `token` as its bearer token, in the `initialize` era (no
 * `MCP-Protocol-Version` header). Any status is answered, not thrown; a failure to connect names
 * M, never the token.
 */
function mcp(token: string, method: string, params: Record<string, unknown> = {}, notification = false): Promise<McpAnswer> {
  const message = notification ? { jsonrpc: "2.0", method, params } : { jsonrpc: "2.0", id: nextId++, method, params };
  const payload = JSON.stringify(message);
  return new Promise((resolve, reject) => {
    const req = http.request(
      {
        ...MCP,
        method: "POST",
        path: "/mcp",
        headers: {
          Authorization: `Bearer ${token}`,
          Accept: "application/json, text/event-stream",
          "Content-Type": "application/json",
          "Content-Length": Buffer.byteLength(payload),
        },
      },
      (res) => {
        const chunks: Buffer[] = [];
        res.on("data", (chunk: Buffer) => chunks.push(chunk));
        res.on("error", () => reject(new Error(`${method}: listener M's answer broke off`)));
        res.on("end", () => {
          const text = Buffer.concat(chunks).toString("utf8");
          try {
            resolve({ status: res.statusCode ?? 0, body: text ? (JSON.parse(text) as McpAnswer["body"]) : null });
          } catch {
            reject(new Error(`${method}: listener M answered ${res.statusCode} with a body that is not JSON`));
          }
        });
      },
    );
    const timer = setTimeout(() => {
      req.destroy(new Error(`${method}: listener M (${MCP.host}:${MCP.port}) did not answer`));
    }, ANSWER_TIMEOUT_MS);
    req.once("response", () => clearTimeout(timer));
    req.once("close", () => clearTimeout(timer));
    // The error's own message (ECONNREFUSED, the timeout above) carries no header.
    req.on("error", (e) => reject(new Error(`${method}: ${e.message}`)));
    req.end(payload);
  });
}

/** The client's side of the `initialize` handshake; answers the HTTP status of `initialize`. */
async function initialize(token: string): Promise<number> {
  const answer = await mcp(token, "initialize", {
    protocolVersion: "2025-06-18",
    capabilities: {},
    clientInfo: { name: "drop-e2e", version: "0" },
  });
  if (answer.status !== 200) return answer.status;
  expect(typeof answer.body?.result?.protocolVersion).toBe("string");
  expect((await mcp(token, "notifications/initialized", {}, true)).status).toBe(202);
  return answer.status;
}

/** The token shown in the section, checked for its shape without ever printing it. */
async function shownToken(section: Locator): Promise<string> {
  const field = section.getByRole("textbox", { name: "Token" });
  await expect(field).toBeVisible();
  await expect(field).not.toBeEditable();
  const token = await field.inputValue();
  expect(CONNECTOR_TOKEN.test(token), "the token field holds a connector token").toBe(true);
  return token;
}

const sidebar = (page: Page) => page.getByRole("complementary");

test("the connector's token: created in Settings, used on M, replaced, and turned off", async ({ page }) => {
  // Device names are unique and the server lives for the whole run: each repeat names its own.
  await page.goto("/");
  await page.getByLabel("Name this device").fill(`e2e-connector-${test.info().repeatEachIndex}`);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByPlaceholder("Type, paste or drop anything…")).toBeVisible();
  await sidebar(page).getByRole("link", { name: "Settings" }).click();

  // Off: Create token makes one, shown once in a read-only field, with focus on Copy beside it.
  const section = page.getByRole("region", { name: "Claude connector" });
  await expect(section.getByText("Not set up.", { exact: true })).toBeVisible();
  await section.getByRole("button", { name: "Create token" }).click();
  const first = await shownToken(section);
  await expect(section.getByRole("button", { name: "Copy" })).toBeFocused();

  // Claude's side: the handshake, then a post to the feed.
  expect(await initialize(first)).toBe(200);
  const posted = await mcp(first, "tools/call", { name: "drop_post", arguments: { text: "from e2e" } });
  expect(posted.status).toBe(200);
  expect(posted.body?.error).toBeUndefined();
  expect(posted.body?.result?.isError ?? false).toBe(false);

  // Done hides the token for good; the section says the connector is on.
  await section.getByRole("button", { name: "Done" }).click();
  await expect(section.getByRole("textbox", { name: "Token" })).toHaveCount(0);
  await expect(section.getByText(/^On since /)).toBeVisible();

  // The feed shows the post, from the connector.
  await sidebar(page).getByRole("link", { name: "Feed" }).click();
  const card = page.getByRole("main").getByTestId("item-card").filter({ hasText: "from e2e" });
  await expect(card).toHaveCount(1);
  await expect(card.getByText("Claude (claude.ai)", { exact: true })).toBeVisible();

  // Replace asks in place; once confirmed the old token is refused and the new one let in.
  await sidebar(page).getByRole("link", { name: "Settings" }).click();
  await section.getByRole("button", { name: "Replace token" }).click();
  const replaceQuestion = section.getByRole("group", { name: /queued deliveries are cancelled/ });
  await expect(replaceQuestion).toBeVisible();
  await replaceQuestion.getByRole("button", { name: "Replace", exact: true }).click();
  const second = await shownToken(section);
  expect(second === first, "the new token differs from the old").toBe(false);
  const refused = await mcp(first, "ping");
  expect(refused.status).toBe(401);
  expect(refused.body?.error?.code).toBe("bad_token");
  expect(await initialize(second)).toBe(200);
  await section.getByRole("button", { name: "Done" }).click();

  // Turn off asks in place; once confirmed the new token is refused too and the section says so.
  await section.getByRole("button", { name: "Turn off" }).click();
  const offQuestion = section.getByRole("group", { name: /Claude loses access at once/ });
  await expect(offQuestion).toBeVisible();
  await offQuestion.getByRole("button", { name: "Turn off" }).click();
  await expect(section.getByText("Not set up.", { exact: true })).toBeVisible();
  await expect(section.getByRole("button", { name: "Create token" })).toBeFocused();
  const off = await mcp(second, "ping");
  expect(off.status).toBe(401);
  expect(off.body?.error?.code).toBe("bad_token");
});
