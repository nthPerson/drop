import { readdirSync, readFileSync } from "node:fs";
import { join, relative, resolve, sep } from "node:path";
import { test as base, expect, type Download, type Page } from "@playwright/test";
import { unzipSync } from "fflate";

/**
 * Every test fails if a page in its browser context logs a Content-Security-Policy violation,
 * throws an uncaught exception, or gets a 5xx from `/api/`.
 */
const test = base.extend<{ problems: string[] }>({
  problems: [
    async ({ context }, use) => {
      const problems: string[] = [];
      // Chromium logs CSP violations to the console; the listener reports any it does not.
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

async function nameDevice(page: Page, name: string) {
  await page.goto("/");
  await page.getByLabel("Name this device").fill(name);
  await page.getByRole("button", { name: "Continue" }).click();
  // The device is registered (and remembered for other tabs) once the feed replaces the sheet.
  await expect(composer(page)).toBeVisible();
}
const composer = (page: Page) => page.getByPlaceholder("Type, paste or drop anything…");
const card = (page: Page, text: string) => page.getByTestId("item-card").filter({ hasText: text });

test("post text, upload a file and a folder, pin, delete", async ({ page }) => {
  await nameDevice(page, "e2e-browser");

  await composer(page).fill("hello from e2e");
  await page.keyboard.press("Enter");
  await expect(card(page, "hello from e2e")).toBeVisible();

  await page.getByTestId("file-input").setInputFiles("e2e/fixtures/pixel.png");
  await expect(card(page, "pixel.png")).toBeVisible();
  const dl = page.waitForEvent("download");
  await card(page, "pixel.png").getByRole("link", { name: "Download" }).click();
  expect((await dl).suggestedFilename()).toBe("pixel.png");

  await page.getByTestId("folder-input").setInputFiles("e2e/fixtures/proj");
  await expect(card(page, "proj").getByText("3 files")).toBeVisible();

  await expect(card(page, "hello from e2e").getByText(/expires in/)).toBeVisible();
  await card(page, "hello from e2e").getByRole("button", { name: "Pin" }).click();
  await expect(card(page, "hello from e2e").getByText(/expires/)).toHaveCount(0);

  page.once("dialog", d => d.accept());
  await card(page, "pixel.png").getByRole("button", { name: "Delete" }).click();
  await expect(card(page, "pixel.png")).toHaveCount(0);
});

test("a second tab sees a new item without reloading", async ({ page, context }) => {
  await nameDevice(page, "e2e-live");
  const other = await context.newPage();
  await other.goto("/");
  await composer(page).fill("live update");
  await page.keyboard.press("Enter");
  await expect(card(other, "live update")).toBeVisible({ timeout: 5000 });
});

const FIXTURES = resolve("e2e/fixtures");

/** What a zip of the fixture folder must hold: each file's bytes, and `""` for each empty folder. */
function fixtureTree(name: string): Map<string, string> {
  const tree = new Map<string, string>();
  const walk = (dir: string) => {
    const children = readdirSync(dir, { withFileTypes: true });
    const path = relative(FIXTURES, dir).split(sep).join("/");
    if (children.length === 0) tree.set(`${path}/`, "");
    for (const child of children) {
      const full = join(dir, child.name);
      if (child.isDirectory()) walk(full);
      else tree.set(relative(FIXTURES, full).split(sep).join("/"), readFileSync(full).toString("base64"));
    }
  };
  walk(join(FIXTURES, name));
  return tree;
}

async function zipTree(download: Download): Promise<Map<string, string>> {
  const files = unzipSync(readFileSync(await download.path()));
  return new Map(Object.entries(files).map(([path, bytes]) => [path, Buffer.from(bytes).toString("base64")]));
}

/** Drops a folder from disk onto the page through Chromium's own drag-and-drop input. */
async function dropFromDisk(page: Page, path: string) {
  const cdp = await page.context().newCDPSession(page);
  const data = { items: [], files: [resolve(path)], dragOperationsMask: 1 };
  for (const type of ["dragEnter", "dragOver", "drop"] as const) {
    await cdp.send("Input.dispatchDragEvent", { type, x: 300, y: 200, data });
  }
  await cdp.detach();
}

test("a folder's zip download holds exactly its files and its empty sub-folder", async ({ page }) => {
  await nameDevice(page, "e2e-zip");
  const proj = fixtureTree("proj");
  const files = new Map([...proj].filter(([path]) => !path.endsWith("/")));
  expect(files.size).toBe(3);
  expect([...proj.keys()]).toContain("proj/empty/");

  // A folder input lists files only (browsers never report an empty folder there).
  await page.getByTestId("folder-input").setInputFiles("e2e/fixtures/proj");
  await expect(card(page, "proj").getByText("3 files")).toBeVisible();
  let dl = page.waitForEvent("download");
  await card(page, "proj").getByRole("link", { name: "Download .zip" }).click();
  expect((await dl).suggestedFilename()).toBe("proj.zip");
  expect(await zipTree(await dl)).toEqual(files);

  page.once("dialog", (d) => d.accept());
  await card(page, "proj").getByRole("button", { name: "Delete" }).click();
  await expect(card(page, "proj")).toHaveCount(0);

  // A dropped folder carries its empty sub-folder too.
  await dropFromDisk(page, "e2e/fixtures/proj");
  await expect(card(page, "proj").getByText("3 files")).toBeVisible();
  dl = page.waitForEvent("download");
  await card(page, "proj").getByRole("link", { name: "Download .zip" }).click();
  expect((await dl).suggestedFilename()).toBe("proj.zip");
  expect(await zipTree(await dl)).toEqual(proj);
});

test("loose files picked together are one item, a folder picked next is another", async ({ page }) => {
  await nameDevice(page, "e2e-mixed");
  await page.getByTestId("file-input").setInputFiles(["e2e/fixtures/pixel.png", "e2e/fixtures/proj/README.md"]);
  await expect(card(page, "2 files")).toBeVisible();
  await expect(page.getByTestId("item-card")).toHaveCount(1);

  await page.getByTestId("folder-input").setInputFiles("e2e/fixtures/proj");
  await expect(card(page, "proj").getByText("3 files")).toBeVisible();
  await expect(page.getByTestId("item-card")).toHaveCount(2);
  await expect(card(page, "2 files")).toHaveCount(1);
  await expect(card(page, "2 files").getByText("3 files")).toHaveCount(0);
});

test("a URL becomes a safe link card; markup is shown as text and never runs", async ({ page, context }) => {
  const dialogs: string[] = [];
  page.on("dialog", (d) => {
    dialogs.push(d.message());
    void d.dismiss();
  });
  // The link target is answered here; the test never leaves the machine.
  const url = "https://example.com/drop-e2e?q=1";
  await context.route("https://example.com/**", (route) =>
    route.fulfill({ contentType: "text/plain", body: "link target" }),
  );
  await nameDevice(page, "e2e-link");

  await composer(page).fill(url);
  await page.keyboard.press("Enter");
  const link = card(page, url).getByRole("link", { name: url });
  await expect(link).toBeVisible();
  await expect(link).toHaveAttribute("href", url);
  await expect(link).toHaveAttribute("target", "_blank");
  await expect(link).toHaveAttribute("rel", /(^|\s)noopener(\s|$)/);
  const opened = context.waitForEvent("page");
  await link.click();
  const tab = await opened;
  await tab.waitForLoadState();
  expect(tab.url()).toBe(url);
  expect(await tab.evaluate(() => window.opener)).toBeNull();
  await tab.close();

  const markup = "<img src=x onerror=alert(1)>";
  await composer(page).fill(markup);
  await page.keyboard.press("Enter");
  await expect(card(page, markup).getByText(markup, { exact: true })).toBeVisible();
  await expect(card(page, markup).locator("img")).toHaveCount(0);
  await expect(page.locator('img[src="x"]')).toHaveCount(0);
  expect(dialogs).toEqual([]);
});

test("an uploaded PNG is previewed in its card", async ({ page }) => {
  await nameDevice(page, "e2e-preview");
  await page.getByTestId("file-input").setInputFiles("e2e/fixtures/pixel.png");
  const img = card(page, "pixel.png").locator("img");
  await expect(img).toBeVisible();
  await expect
    .poll(() => img.evaluate((el: HTMLImageElement) => (el.complete ? el.naturalWidth : 0)))
    .toBeGreaterThan(0);
});

test("deleting in one tab removes the item from another open tab", async ({ page, context }) => {
  await nameDevice(page, "e2e-delete");
  await composer(page).fill("delete me everywhere");
  await page.keyboard.press("Enter");
  await expect(card(page, "delete me everywhere")).toBeVisible();

  const other = await context.newPage();
  await other.goto("/");
  await expect(card(other, "delete me everywhere")).toBeVisible();

  page.once("dialog", (d) => d.accept());
  await card(page, "delete me everywhere").getByRole("button", { name: "Delete" }).click();
  await expect(card(page, "delete me everywhere")).toHaveCount(0);
  await expect(card(other, "delete me everywhere")).toHaveCount(0, { timeout: 5000 });
});

test("after a reload the feed keeps its order and the pin", async ({ page }) => {
  await nameDevice(page, "e2e-reload");
  const texts = ["order alpha", "order bravo", "order charlie"];
  for (const text of texts) {
    await composer(page).fill(text);
    await page.keyboard.press("Enter");
    await expect(card(page, text)).toBeVisible();
  }
  await card(page, "order bravo").getByRole("button", { name: "Pin" }).click();
  await expect(card(page, "order bravo").getByRole("button", { name: "Unpin" })).toBeVisible();

  const shown = page.getByTestId("item-card").locator(".card-text");
  await expect(shown).toHaveText(texts); // oldest first, newest at the bottom

  await page.reload();
  await expect(shown).toHaveText(texts);
  const pinned = card(page, "order bravo").getByRole("button", { name: "Unpin" });
  await expect(pinned).toHaveAttribute("aria-pressed", "true");
  await expect(card(page, "order bravo").getByText(/expires/)).toHaveCount(0);
  await expect(card(page, "order alpha").getByText(/expires in/)).toBeVisible();
});
