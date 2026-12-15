import { test as base, expect, type Page, type Request } from "@playwright/test";

/**
 * Every test fails if the page logs a Content-Security-Policy violation, throws, gets a 5xx from
 * `/api/`, or opens a dialog.
 */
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
      context.on("dialog", (d) => {
        problems.push(`dialog: ${d.type()} ${d.message()}`);
        void d.dismiss();
      });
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

const composer = (page: Page) => page.getByPlaceholder("Type, paste or drop anything…");
const card = (page: Page, text: string) => page.getByTestId("item-card").filter({ hasText: text });
const apiPath = (r: Request) => new URL(r.url()).pathname;

async function nameDevice(page: Page, name: string) {
  await page.goto("/");
  await page.getByLabel("Name this device").fill(name);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(composer(page)).toBeVisible();
}

/** The id of the next item `page` creates. */
async function nextCreatedId(page: Page, create: () => Promise<void>): Promise<string> {
  const created = page.waitForResponse((r) => r.request().method() === "POST" && apiPath(r.request()) === "/api/v1/items");
  await create();
  const res = await created;
  expect(res.status()).toBe(201);
  return ((await res.json()) as { id: string }).id;
}

test("the name opens the preview; Back closes it with the feed where it was; the address opens it directly", async ({
  page,
  request,
  baseURL,
}) => {
  await page.setViewportSize({ width: 1280, height: 600 });
  await nameDevice(page, "e2e-preview-open");
  const id = await nextCreatedId(page, () => page.getByTestId("file-input").setInputFiles("e2e/fixtures/pixel.png"));
  await expect(card(page, "pixel.png")).toBeVisible();
  // Enough newer items that the feed scrolls, sent as this browser's device.
  const device = await page.evaluate(() => localStorage.getItem("drop.device"));
  const headers = { Origin: baseURL as string, "X-Drop-Device": device as string };
  for (let i = 0; i < 12; i += 1) {
    const res = await request.post("/api/v1/items", { headers, data: { kind: "text", text: `filler ${i}` } });
    expect(res.status()).toBe(201);
  }
  await expect(card(page, "filler 11")).toBeVisible();

  // Scroll up from the newest item until the picture's name shows.
  const feed = page.locator("main.feed");
  const name = card(page, "pixel.png").getByRole("button", { name: "pixel.png" });
  await name.scrollIntoViewIfNeeded();
  const before = await feed.evaluate((el) => el.scrollTop);
  expect(before).toBeLessThan(await feed.evaluate((el) => el.scrollHeight - el.clientHeight - 100));

  await name.click();
  await expect(page).toHaveURL(new RegExp(`#/item/${id}$`));
  const preview = page.getByRole("dialog", { name: "pixel.png" });
  const image = preview.getByRole("img", { name: "pixel.png" });
  await expect(image).toBeVisible();
  await expect
    .poll(() => image.evaluate((el: HTMLImageElement) => (el.complete ? el.naturalWidth : 0)))
    .toBeGreaterThan(0);
  await expect(preview.getByText("In the feed for every device. Not sent to a folder.")).toBeVisible();

  await page.goBack();
  await expect(page).toHaveURL(/#\/$/);
  await expect(preview).toHaveCount(0);
  expect(Math.abs((await feed.evaluate((el) => el.scrollTop)) - before)).toBeLessThanOrEqual(2);
  await expect(name).toBeFocused();

  // A fresh load of the item's address opens the preview over the feed; Escape closes it.
  await page.goto("about:blank");
  await page.goto(`/#/item/${id}`);
  await expect(preview.getByRole("img", { name: "pixel.png" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(preview).toHaveCount(0);
  await expect(page).toHaveURL(/#\/$/);
  await expect(card(page, "pixel.png")).toBeVisible();
});

test("on a phone-sized screen More actions opens a full-screen preview that can delete the item", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  await nameDevice(page, "e2e-preview-phone");
  const id = await nextCreatedId(page, async () => {
    await composer(page).fill("delete me from the preview");
    await page.keyboard.press("Enter");
  });
  const target = card(page, "delete me from the preview");
  await expect(target.getByRole("button", { name: "Delete" })).toHaveCount(0);
  await target.getByRole("button", { name: "More actions" }).click();
  await expect(page).toHaveURL(new RegExp(`#/item/${id}$`));

  const preview = page.getByRole("dialog", { name: "Text" });
  await expect(preview.getByText("delete me from the preview")).toBeVisible();
  await preview.getByRole("button", { name: "Back" }).click();
  await expect(preview).toHaveCount(0);
  await expect(page).toHaveURL(/#\/$/);

  await target.getByRole("button", { name: "More actions" }).click();
  await preview.getByRole("button", { name: "Delete" }).click();
  await expect(preview.getByText("Delete this item for every device?")).toBeVisible();
  await preview.getByRole("button", { name: "Delete" }).click();
  await expect(preview).toHaveCount(0);
  await expect(page).toHaveURL(/#\/$/);
  await expect(target).toHaveCount(0);
  // The feed is empty now: focus is on its title ("Drop" on the phone), not lost to the page,
  // even when the server's item.deleted has already taken the card away.
  await expect(page.getByRole("heading", { level: 1, name: "Drop" })).toBeFocused();
});
