import { mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, relative, resolve, sep } from "node:path";
import { test as base, expect, type BrowserContext, type Download, type Page, type Request } from "@playwright/test";
import { unzipSync } from "fflate";

/**
 * Every test fails if a page in its browser context logs a Content-Security-Policy violation,
 * throws an uncaught exception, gets a 5xx from `/api/`, or opens a dialog (`alert`, `confirm`).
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

async function nameDevice(page: Page, name: string) {
  await page.goto("/");
  await page.getByLabel("Name this device").fill(name);
  await page.getByRole("button", { name: "Continue" }).click();
  // The device is registered (and remembered for other tabs) once the feed replaces the sheet.
  await expect(composer(page)).toBeVisible();
}
const composer = (page: Page) => page.getByPlaceholder("Type, paste or drop anything…");
const card = (page: Page, text: string) => page.getByTestId("item-card").filter({ hasText: text });

/** Delete asks in place: the card's Delete, then the Delete beside the question. */
async function deleteCard(page: Page, text: string) {
  const target = card(page, text);
  await target.getByRole("button", { name: "Delete" }).click();
  await expect(target.getByText("Delete this item for every device?")).toBeVisible();
  await target.getByRole("button", { name: "Delete" }).click();
}

const apiPath = (r: Request) => new URL(r.url()).pathname;
/** `GET /api/v1/items?limit=…`: the newest page (first load or the catch-up refresh), not an older one. */
const isNewestPage = (r: Request) => {
  const url = new URL(r.url());
  return url.pathname === "/api/v1/items" && url.searchParams.has("limit") && !url.searchParams.has("before");
};

/**
 * Opens another tab and returns once its `/api/v1/events` stream is open and the catch-up refresh
 * that follows the opening has answered. From then on, a change made elsewhere can only reach this
 * tab as a live event. `requests` lists the tab's API requests (path and query) in order.
 */
async function openLiveTab(context: BrowserContext): Promise<{ tab: Page; requests: string[] }> {
  const tab = await context.newPage();
  const requests: string[] = [];
  let streamOpen = false;
  let refreshIssued!: (r: Request) => void;
  const refresh = new Promise<Request>((resolve) => (refreshIssued = resolve));
  tab.on("request", (r) => {
    const url = new URL(r.url());
    if (url.pathname.startsWith("/api/")) requests.push(url.pathname + url.search);
    if (streamOpen && isNewestPage(r)) refreshIssued(r);
  });
  const opened = tab.waitForResponse((r) => apiPath(r.request()) === "/api/v1/events");
  tab.on("response", (r) => {
    if (apiPath(r.request()) === "/api/v1/events") streamOpen = true;
  });
  await tab.goto("/");
  expect((await opened).status()).toBe(200);
  await expect(composer(tab)).toBeVisible();
  const refreshed = await (await refresh).response();
  expect(refreshed?.ok()).toBe(true);
  await refreshed?.finished();
  return { tab, requests };
}

/** The id of the next item `page` creates. */
async function nextCreatedId(page: Page, create: () => Promise<void>): Promise<string> {
  const created = page.waitForResponse((r) => r.request().method() === "POST" && apiPath(r.request()) === "/api/v1/items");
  await create();
  const res = await created;
  expect(res.status()).toBe(201);
  return ((await res.json()) as { id: string }).id;
}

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

  await deleteCard(page, "pixel.png");
  await expect(card(page, "pixel.png")).toHaveCount(0);
});

test("a second tab sees a new item without reloading", async ({ page, context }) => {
  await nameDevice(page, "e2e-live");
  const { tab: other, requests } = await openLiveTab(context);
  const id = await nextCreatedId(page, async () => {
    await composer(page).fill("live update");
    await page.keyboard.press("Enter");
  });
  await expect(card(other, "live update")).toBeVisible({ timeout: 5000 });
  // It arrived as an `item.created` event, which the tab follows by fetching that one item.
  expect(requests).toContain(`/api/v1/items/${id}`);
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

  await deleteCard(page, "proj");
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
  // The link target is answered here; the test never leaves the machine.
  const url = "https://example.com/drop-e2e?q=1";
  await context.route("https://example.com/**", (route) =>
    route.fulfill({ contentType: "text/plain", body: "link target" }),
  );
  await nameDevice(page, "e2e-link");

  await composer(page).fill(url);
  await page.keyboard.press("Enter");
  // The URL is the card's name, which opens the preview; the site opens only through "Open link".
  await expect(card(page, url).getByRole("button", { name: url })).toBeVisible();
  const link = card(page, url).getByRole("link", { name: "Open link" });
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
  // An alert from the markup would fail the test through the fixture.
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

  const { tab: other, requests } = await openLiveTab(context);
  await expect(card(other, "delete me everywhere")).toBeVisible();

  const deleted = page.waitForResponse((r) => r.request().method() === "DELETE");
  const seenBeforeDelete = requests.length;
  await deleteCard(page, "delete me everywhere");
  expect((await deleted).status()).toBe(204);
  await expect(card(page, "delete me everywhere")).toHaveCount(0);
  await expect(card(other, "delete me everywhere")).toHaveCount(0, { timeout: 5000 });
  // It left as an `item.deleted` event: the tab did not reload its newest page to find out.
  const newestPage = (path: string) => /^\/api\/v1\/items\?(?!.*before=).*limit=/.test(path);
  expect(requests.slice(seenBeforeDelete).filter(newestPage)).toEqual([]);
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

test("a folder's node_modules and .DS_Store are left out of the item and its zip, and the send says so", async ({ page }) => {
  await nameDevice(page, "e2e-skip");
  // Built here rather than committed: git ignores node_modules, so a fixture could not hold one.
  const parent = mkdtempSync(join(tmpdir(), "drop-e2e-"));
  const root = join(parent, "skipping");
  const put = (path: string, text: string) => {
    mkdirSync(join(root, path, ".."), { recursive: true });
    writeFileSync(join(root, path), text);
  };
  put("a.txt", "kept a");
  put("src/b.txt", "kept b");
  put("node_modules/dep/index.js", "skipped");
  put(".DS_Store", "skipped");
  const kept = new Map([
    ["skipping/a.txt", Buffer.from("kept a").toString("base64")],
    ["skipping/src/b.txt", Buffer.from("kept b").toString("base64")],
  ]);
  try {
    for (const send of [
      () => page.getByTestId("folder-input").setInputFiles(root),
      () => dropFromDisk(page, root),
    ]) {
      const created = page.waitForResponse((r) => r.request().method() === "POST" && apiPath(r.request()) === "/api/v1/items");
      await send();
      const res = await created;
      expect(res.status()).toBe(201);
      const item = (await res.json()) as { entries: { path: string }[] };
      expect(item.entries.map((x) => x.path).sort()).toEqual(["skipping/a.txt", "skipping/src/b.txt"]);

      const notice = page.getByRole("status").filter({ hasText: "Sent skipping" });
      await expect(notice).toContainText("2 skipped");
      await notice.getByText("2 skipped").click();
      await expect(notice.getByRole("listitem")).toHaveCount(2);
      // in the order the folder was read, which the file system decides
      expect((await notice.getByRole("listitem").allInnerTexts()).sort()).toEqual(["skipping/.DS_Store", "skipping/node_modules"]);

      const dl = page.waitForEvent("download");
      await card(page, "skipping").getByRole("link", { name: "Download .zip" }).click();
      expect(await zipTree(await dl)).toEqual(kept);

      await notice.getByRole("button", { name: "Dismiss" }).click();
      await expect(notice).toHaveCount(0);
      await deleteCard(page, "skipping");
      await expect(card(page, "skipping")).toHaveCount(0);
    }
  } finally {
    rmSync(parent, { recursive: true, force: true });
  }
});
