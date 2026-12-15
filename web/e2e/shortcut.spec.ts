import { createHash, randomBytes } from "node:crypto";
import http from "node:http";
import { test as base, expect, type APIRequestContext, type Page } from "@playwright/test";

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

test.use({ permissions: ["clipboard-read", "clipboard-write"] });

/** The Shortcut off and the Cloudflare values forgotten, as Settings does it. */
async function reset(request: APIRequestContext, origin: string): Promise<void> {
  const headers = { Origin: origin };
  expect((await request.delete("/api/v1/shortcut/token", { headers })).ok()).toBe(true);
  expect((await request.delete("/api/v1/shortcut/cloudflare", { headers })).ok()).toBe(true);
}

test.beforeEach(({ request, baseURL }) => reset(request, baseURL as string));
test.afterEach(({ problems }) => {
  expect(problems).toEqual([]);
});
// A test that fails with the Shortcut on must not leave it on: other specs read the devices.
test.afterEach(({ request, baseURL }) => reset(request, baseURL as string));

const port = Number(process.env.DROP_E2E_PORT ?? 8760);
const SHORTCUT_TOKEN = /^drops_[A-Za-z0-9_-]{43}$/;
const ANSWER_TIMEOUT_MS = 10_000;

/**
 * `POST /api/v1/ingest?name=…` on W, as the Shortcuts app sends it: no `Origin`, the token as the
 * bearer. Through Node's `http`, never Playwright's request context, whose error messages list the
 * request's headers and so would print the token. Answers the status and the JSON body; a failure
 * to connect names W, never the token.
 */
function ingest(token: string, name: string, body: Buffer, type: string): Promise<{ status: number; body: { item?: { id?: string } } | null }> {
  return new Promise((resolve, reject) => {
    const req = http.request(
      {
        host: "127.0.0.1",
        port,
        method: "POST",
        path: `/api/v1/ingest?name=${encodeURIComponent(name)}`,
        headers: { Authorization: `Bearer ${token}`, "Content-Type": type, "Content-Length": body.length },
      },
      (res) => {
        const chunks: Buffer[] = [];
        res.on("data", (chunk: Buffer) => chunks.push(chunk));
        res.on("error", () => reject(new Error("ingest: W's answer broke off")));
        res.on("end", () => {
          const text = Buffer.concat(chunks).toString("utf8");
          try {
            resolve({ status: res.statusCode ?? 0, body: text ? (JSON.parse(text) as { item?: { id?: string } }) : null });
          } catch {
            reject(new Error(`ingest: W answered ${res.statusCode} with a body that is not JSON`));
          }
        });
      },
    );
    const timer = setTimeout(() => req.destroy(new Error(`ingest: W (127.0.0.1:${port}) did not answer`)), ANSWER_TIMEOUT_MS);
    req.once("response", () => clearTimeout(timer));
    req.once("close", () => clearTimeout(timer));
    req.on("error", (e) => reject(new Error(`ingest: ${e.message}`)));
    req.end(body);
  });
}

async function nameDevice(page: Page, name: string): Promise<void> {
  await page.goto("/");
  await page.getByLabel("Name this device").fill(name);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByPlaceholder("Type, paste or drop anything…")).toBeVisible();
}

/** True when the page's markup or text holds `secret` anywhere; never prints it. */
async function onScreen(page: Page, secret: string): Promise<boolean> {
  const html = await page.content();
  const text = await page.locator("body").innerText();
  return html.includes(secret) || text.includes(secret);
}

test("the Shortcut's values are saved, its token is copied and works for ingest, and Turn off stops it", async ({ page, request }) => {
  await nameDevice(page, `e2e-shortcut-${Date.now() % 1_000_000}`);
  await page.getByRole("complementary").getByRole("link", { name: "Settings" }).click();
  const section = page.getByRole("region", { name: "Share from other apps" });
  await expect(section.getByText("Not set.")).toBeVisible();

  // 1. The Cloudflare values, through the UI; the fields are empty again once saved.
  const clientId = `${randomBytes(16).toString("hex")}.access`;
  const clientSecret = randomBytes(32).toString("hex");
  await section.getByLabel("Client ID").fill(clientId);
  await section.getByLabel("Client Secret").fill(clientSecret);
  await section.getByRole("button", { name: "Save Cloudflare values" }).click();
  await expect(section.getByText(/^Saved on /)).toBeVisible();
  await expect(section.getByLabel("Client ID")).toHaveValue("");
  await expect(section.getByLabel("Client Secret")).toHaveValue("");

  // The token: created, never shown, copied with the button and read from the clipboard.
  await section.getByRole("button", { name: "Create token" }).click();
  const copy = section.getByRole("button", { name: "Copy Drop token" });
  await expect(copy).toBeFocused();
  await copy.click();
  await expect(section.getByText("Copied")).toBeVisible();
  const token = await page.evaluate(() => navigator.clipboard.readText());
  expect(SHORTCUT_TOKEN.test(token), "the clipboard holds a Shortcut token").toBe(true);
  // 5. Never on screen, and neither is the secret.
  expect(await onScreen(page, token), "the token is on screen").toBe(false);
  expect(await onScreen(page, clientSecret), "the secret is on screen").toBe(false);
  await section.getByRole("button", { name: "Done" }).click();
  await expect(section.getByText(/^On since .*\. Last used never\.$/)).toBeVisible();

  // 2. An image, as the Shortcut posts it.
  const image = randomBytes(4096);
  const sha256 = createHash("sha256").update(image).digest("hex");
  const sent = await ingest(token, "IMG_0001.HEIC", image, "image/heic");
  expect(sent.status).toBe(201);
  const id = sent.body?.item?.id;
  expect(typeof id).toBe("string");

  // 3. The feed shows it from "iPhone Shortcut", and it holds the very bytes posted.
  await page.getByRole("complementary").getByRole("link", { name: "Feed" }).click();
  const card = page.getByTestId("item-card").filter({ hasText: "IMG_0001.HEIC" });
  await expect(card.locator(".card-sender")).toHaveText("iPhone Shortcut");
  const item = (await (await request.get(`/api/v1/items/${id}`)).json()) as { entries: { path: string; sha256: string }[] };
  expect(item.entries.map((e) => [e.path, e.sha256])).toEqual([["IMG_0001.HEIC", sha256]]);

  // 4. Turned off in Settings: the same POST is refused.
  await page.getByRole("complementary").getByRole("link", { name: "Settings" }).click();
  await expect(section.getByText(/^On since .*\. Last used /)).toBeVisible();
  await section.getByRole("button", { name: "Turn off" }).click();
  await section.getByRole("group").getByRole("button", { name: "Turn off" }).click();
  await expect(section.getByText("Not set up.")).toBeVisible();
  expect((await ingest(token, "IMG_0001.HEIC", image, "image/heic")).status).toBe(401);
  expect(await onScreen(page, token), "the token is on screen").toBe(false);

  expect((await request.delete(`/api/v1/items/${id}`, { headers: { Origin: new URL(page.url()).origin } })).ok()).toBe(true);
});
