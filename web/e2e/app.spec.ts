import { test as base, expect, type Page } from "@playwright/test";
import { closeStreams, enrolMachine } from "./agent";

/**
 * Every test fails if the page logs an error (a CSP violation or a failed request included) or
 * throws. The offline test takes back the failures it causes on purpose (`offline`).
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
        if (msg.type() === "error") problems.push(`console: ${msg.text()}`);
      });
      context.on("weberror", (err) => problems.push(`uncaught: ${err.error().message}`));
      await use(problems);
    },
    { auto: true },
  ],
});

test.afterEach(({ problems }) => {
  expect(problems).toEqual([]);
});
test.afterEach(() => closeStreams());

/** A device name no other run of this test has used (`--repeat-each` shares one server). */
const unique = (name: string) => `${name}-${test.info().repeatEachIndex}`;

async function nameDevice(page: Page, name: string): Promise<void> {
  await page.goto("/");
  await page.getByLabel("Name this device").fill(unique(name));
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByRole("button", { name: /^To: / })).toBeVisible();
}

/** Waits for the worker to be active, then reloads once so that it controls the page. */
async function underWorker(page: Page): Promise<void> {
  await page.evaluate(async () => {
    await navigator.serviceWorker.ready;
  });
  await page.reload();
  await expect.poll(() => page.evaluate(() => navigator.serviceWorker.controller?.scriptURL ?? null)).toMatch(/\/sw\.js$/);
}

/** Every URL in every cache of the page's origin. */
function cachedUrls(page: Page): Promise<string[]> {
  return page.evaluate(async () => {
    const urls: string[] = [];
    for (const name of await caches.keys()) {
      for (const request of await (await caches.open(name)).keys()) urls.push(request.url);
    }
    return urls;
  });
}

const pathOf = (url: string) => new URL(url).pathname;

test("the manifest is linked with credentials, and parses with its share target", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator('link[rel="manifest"]')).toHaveAttribute("crossorigin", "use-credentials");
  await expect(page.locator('link[rel="apple-touch-icon"]')).toHaveAttribute("href", /^data:image\/png;base64,/);
  const res = await page.request.get("/manifest.webmanifest");
  expect(res.headers()["content-type"]).toMatch(/^application\/manifest\+json/);
  expect(res.headers()["cache-control"]).toBe("no-cache");
  const manifest = (await res.json()) as {
    id: string;
    start_url: string;
    display: string;
    icons: { src: string; purpose?: string }[];
    share_target: { action: string; method: string; enctype: string; params: { files: { name: string }[] } };
  };
  expect(manifest).toMatchObject({ id: "/", start_url: "/", display: "standalone" });
  expect(manifest.share_target).toMatchObject({ action: "/share-target", method: "POST", enctype: "multipart/form-data" });
  expect(manifest.share_target.params.files[0].name).toBe("files");
  expect(manifest.icons.filter((i) => i.purpose === "maskable")).toHaveLength(1);
  for (const icon of manifest.icons) {
    const png = await page.request.get(icon.src);
    expect(png.status()).toBe(200);
    expect(png.headers()["content-type"]).toBe("image/png");
  }
  const sw = await page.request.get("/sw.js");
  expect(sw.headers()["cache-control"]).toBe("no-cache");
});

test("the worker controls the page after one reload", async ({ page }) => {
  await page.goto("/");
  await underWorker(page);
});

test("an offline reload still shows the app", async ({ page, context, problems }) => {
  await nameDevice(page, "e2e-offline");
  await underWorker(page);
  // The reload under the worker kept the shell and the app's files.
  await expect.poll(async () => (await cachedUrls(page)).map(pathOf).sort()).toEqual(
    expect.arrayContaining(["/", expect.stringMatching(/^\/assets\/.+\.js$/), expect.stringMatching(/^\/assets\/.+\.css$/)]),
  );
  await context.setOffline(true);
  await page.reload();
  // The app ran from the cache and says it cannot reach the server.
  await expect(page.getByText("Can't reach the Drop server.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Try again" })).toBeVisible();
  await context.setOffline(false);
  // What going offline caused, and only that.
  const offline = /ERR_INTERNET_DISCONNECTED|Failed to fetch|ERR_NETWORK_CHANGED/;
  const caused = problems.filter((p) => offline.test(p));
  problems.splice(0, problems.length, ...problems.filter((p) => !offline.test(p)));
  expect(caused.length).toBeGreaterThan(0);
});

test("after browsing and downloading, no cache holds anything under /api/", async ({ page }) => {
  await nameDevice(page, "e2e-sw-cache");
  await underWorker(page);
  await page.getByTestId("file-input").setInputFiles("e2e/fixtures/pixel.png");
  const card = page.getByTestId("item-card").filter({ hasText: "pixel.png" }).last();
  await expect(card).toBeVisible();
  const dl = page.waitForEvent("download");
  await card.getByRole("link", { name: "Download" }).click();
  expect((await dl).suggestedFilename()).toBe("pixel.png");
  // The preview shows the picture inline, from `/api/`.
  await card.getByRole("button", { name: /^pixel/ }).first().click();
  await expect(page.getByRole("img").first()).toBeVisible();
  await page.goBack();
  await page.reload();
  await expect(page.getByTestId("item-card").first()).toBeVisible();
  const urls = await cachedUrls(page);
  expect(urls.map(pathOf)).toContain("/");
  expect(urls.filter((u) => pathOf(u).startsWith("/api"))).toEqual([]);
});

/** Posts what Android sends to the share target: an ordinary multipart form, as a navigation. */
async function share(page: Page, text: string, files: { name: string; body: string }[]): Promise<void> {
  await page.evaluate((text) => {
    const form = document.createElement("form");
    form.method = "post";
    form.action = "/share-target";
    form.enctype = "multipart/form-data";
    form.id = "share-form";
    const field = document.createElement("input");
    field.name = "text";
    field.value = text;
    const input = document.createElement("input");
    input.type = "file";
    input.name = "files";
    input.multiple = true;
    input.id = "share-files";
    form.append(field, input);
    document.body.append(form);
  }, text);
  await page.setInputFiles(
    "#share-files",
    files.map((f) => ({ name: f.name, mimeType: "text/plain", buffer: Buffer.from(f.body) })),
  );
  await page.evaluate(() => (document.getElementById("share-form") as HTMLFormElement).submit());
  await expect(page).toHaveURL(/\/#\/$/);
}

/** How many shares wait in the outbox. */
function waiting(page: Page): Promise<number> {
  return page.evaluate(
    () =>
      new Promise<number>((ok, fail) => {
        const open = indexedDB.open("drop");
        open.onerror = () => fail(open.error);
        open.onsuccess = () => {
          const count = open.result.transaction("outbox").objectStore("outbox").count();
          count.onsuccess = () => {
            ok(count.result);
            open.result.close();
          };
        };
      }),
  );
}

test("a share waits as a card until Add to feed, then lands in the feed once, whatever To: says", async ({ page, request }) => {
  const machine = unique("e2e-share-machine");
  await enrolMachine(request, machine);
  await nameDevice(page, "e2e-share");
  await underWorker(page);

  // "To:" names a machine's inbox; a share still goes to the feed.
  await page.getByRole("button", { name: /^To: / }).click();
  const picker = page.getByRole("dialog", { name: "Send to" });
  await picker.getByRole("group", { name: `${machine} offline` }).getByRole("button", { name: "inbox" }).click();
  await expect(page.getByRole("button", { name: /^To: / })).toHaveText(`To: ${machine} › inbox`);

  const posted: { kind: string; text?: string; entries?: { path: string }[]; deliver?: unknown }[] = [];
  const uploads: string[] = [];
  page.on("request", (r) => {
    const path = pathOf(r.url());
    if (r.method() === "POST" && path === "/api/v1/items") posted.push(r.postDataJSON());
    if (r.method() !== "GET" && (path.startsWith("/api/v1/uploads") || path === "/api/v1/blobs/check")) uploads.push(path);
  });

  const text = `shared from another app ${test.info().repeatEachIndex}`;
  await share(page, text, [
    { name: "one.txt", body: "one" },
    { name: "two.txt", body: "two" },
  ]);

  // It lands as a card; nothing is sent before the tap.
  const card = page.getByRole("region", { name: "Shared to Drop" });
  await expect(card).toHaveCount(1);
  await expect(card.getByText(text)).toBeVisible();
  await expect(card.getByText("one.txt")).toBeVisible();
  await expect(card.getByText("two.txt")).toBeVisible();
  await expect(page.getByTestId("item-card").filter({ hasText: text })).toHaveCount(0);
  expect(await waiting(page)).toBe(1);
  expect(posted).toEqual([]);
  expect(uploads).toEqual([]);

  await card.getByRole("button", { name: "Add to feed" }).click();
  await expect(card).toHaveCount(0);
  await expect(page.getByTestId("item-card").filter({ hasText: text })).toHaveCount(1);
  await expect.poll(() => posted.length).toBe(2);
  expect(posted.find((p) => p.kind === "text")).toEqual({ kind: "text", text });
  expect(posted.find((p) => p.kind === "files")?.entries?.map((e) => e.path)).toEqual(["one.txt", "two.txt"]);
  expect(posted.filter((p) => p.deliver !== undefined)).toEqual([]);
  // The choice is untouched, and the outbox is empty.
  await expect(page.getByRole("button", { name: /^To: / })).toHaveText(`To: ${machine} › inbox`);
  await expect.poll(() => waiting(page)).toBe(0);

  // A second share, discarded: nothing is sent, and nothing is left.
  uploads.length = 0;
  const discarded = `discarded share ${test.info().repeatEachIndex}`;
  await share(page, discarded, [{ name: "three.txt", body: "three" }]);
  await expect(card).toHaveCount(1);
  await expect(card.getByText("three.txt")).toBeVisible();
  await card.getByRole("button", { name: "Discard" }).click();
  await expect(card).toHaveCount(0);
  expect(await waiting(page)).toBe(0);
  await page.reload();
  await expect(page.getByRole("button", { name: /^To: / })).toBeVisible();
  await expect(card).toHaveCount(0);
  await expect(page.getByTestId("item-card").filter({ hasText: discarded })).toHaveCount(0);
  expect(posted).toHaveLength(2);
  expect(uploads).toEqual([]);
});

test("a form posted to /share-target from another site is dropped", async ({ page }) => {
  await nameDevice(page, "e2e-share-foreign");
  await underWorker(page);
  // The same form, with a referrer of another origin (what a hostile page sends unless it blanks it).
  // Plain http like the test server: from https to http a browser sends no referrer at all.
  await page.route("http://elsewhere.example/**", (route) =>
    route.fulfill({
      contentType: "text/html",
      body: `<form id="f" method="post" enctype="multipart/form-data" action="${new URL("/share-target", page.url()).href}"><input name="text" value="planted"></form>`,
    }),
  );
  await page.goto("http://elsewhere.example/page");
  await page.evaluate(() => (document.getElementById("f") as HTMLFormElement).submit());
  await expect(page).toHaveURL(/\/#\/$/);
  await expect(page.getByRole("button", { name: /^To: / })).toBeVisible();
  await expect(page.getByRole("region", { name: "Shared to Drop" })).toHaveCount(0);
  expect(await waiting(page)).toBe(0);
});
