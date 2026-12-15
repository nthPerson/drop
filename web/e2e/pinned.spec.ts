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

// Each test starts from an empty feed (the server and its data live for the whole run).
test.beforeEach(async ({ request, baseURL }) => {
  const headers = { Origin: baseURL as string };
  for (;;) {
    const res = await request.get("/api/v1/items?limit=50");
    expect(res.ok()).toBe(true);
    const { items } = (await res.json()) as { items: { id: string }[] };
    if (items.length === 0) return;
    for (const item of items) {
      expect((await request.delete(`/api/v1/items/${item.id}`, { headers })).ok()).toBe(true);
    }
  }
});

test.afterEach(({ problems }) => {
  expect(problems).toEqual([]);
});

/** The list on screen: the hidden feed under another view is out of the accessibility tree. */
const shown = (page: Page) => page.getByRole("main");
const card = (page: Page, text: string) => shown(page).getByTestId("item-card").filter({ hasText: text });
const sidebar = (page: Page) => page.getByRole("complementary");
const pinnedRow = (page: Page) => sidebar(page).getByRole("link", { name: /^Pinned/ });

/** Registers a browser device through the API and makes it this page's device. */
async function registerDevice(page: Page, request: APIRequestContext, origin: string, name: string): Promise<string> {
  const res = await request.post("/api/v1/devices", {
    headers: { Origin: origin },
    data: { name, kind: "browser", platform: "Linux" },
  });
  expect(res.status()).toBe(201);
  const { id } = (await res.json()) as { id: string };
  await page.addInitScript((device) => localStorage.setItem("drop.device", device), id);
  return id;
}

test("Pinned asks the server: a pinned item older than the loaded pages shows, and Unpin takes it away", async ({
  page,
  request,
  baseURL,
}) => {
  const origin = baseURL as string;
  const device = await registerDevice(page, request, origin, "e2e-pinned");
  const headers = { Origin: origin, "X-Drop-Device": device };
  const ids: string[] = [];
  for (let i = 0; i < 55; i += 1) {
    const res = await request.post("/api/v1/items", { headers, data: { kind: "text", text: `pin-test ${i}` } });
    expect(res.status()).toBe(201);
    ids.push(((await res.json()) as { id: string }).id);
  }
  expect((await request.put(`/api/v1/items/${ids[0]}/pin`, { headers, data: {} })).ok()).toBe(true);

  // The feed's first page (50) does not reach the oldest item.
  await page.goto("/");
  await expect(card(page, "pin-test 54")).toBeVisible();
  await expect(card(page, "pin-test 0")).toHaveCount(0);

  await pinnedRow(page).click();
  await expect(page).toHaveURL(/#\/pinned$/);
  await expect(page.getByRole("heading", { level: 1, name: "Pinned" })).toBeVisible();
  await expect(shown(page).getByTestId("item-card")).toHaveCount(1);
  await expect(shown(page).getByTestId("item-card")).toContainText("pin-test 0");
  await expect(pinnedRow(page)).toHaveAccessibleName("Pinned, 1 item");
  await expect(pinnedRow(page)).toHaveText("Pinned1");
  await expect(page.getByPlaceholder("Type, paste or drop anything…")).toBeHidden();

  await card(page, "pin-test 0").getByRole("button", { name: "Unpin", exact: true }).click();
  await expect(shown(page).getByTestId("item-card")).toHaveCount(0);
  await expect(page.getByText("Nothing is pinned. Pin an item to keep it past 30 days.")).toBeVisible();
  await expect(pinnedRow(page)).toHaveAccessibleName("Pinned");
});

test("a pin in the feed shows in Pinned, and an unpin there shows in the feed", async ({ page, request, baseURL }) => {
  const origin = baseURL as string;
  const device = await registerDevice(page, request, origin, "e2e-pinned-both");
  const headers = { Origin: origin, "X-Drop-Device": device };
  for (const text of ["both-views older", "both-views newer"]) {
    expect((await request.post("/api/v1/items", { headers, data: { kind: "text", text } })).status()).toBe(201);
  }

  await page.goto("/");
  await card(page, "both-views newer").getByRole("button", { name: "Pin", exact: true }).click();
  await expect(card(page, "both-views newer").getByRole("button", { name: "Unpin", exact: true })).toBeVisible();
  await expect(pinnedRow(page)).toHaveAccessibleName("Pinned, 1 item");

  await pinnedRow(page).click();
  await expect(shown(page).getByTestId("item-card")).toHaveCount(1);
  await card(page, "both-views newer").getByRole("button", { name: "Unpin", exact: true }).click();
  await expect(page.getByText("Nothing is pinned. Pin an item to keep it past 30 days.")).toBeVisible();

  await page.goBack();
  await expect(page).toHaveURL(/#\/$/);
  await expect(card(page, "both-views newer").getByRole("button", { name: "Pin", exact: true })).toBeVisible();
  await expect(card(page, "both-views older").getByRole("button", { name: "Pin", exact: true })).toBeVisible();
  await expect(pinnedRow(page)).toHaveAccessibleName("Pinned");
});
