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

/** A device name no earlier test, repeat or run has used (names are unique). */
const unique = (what: string) => `e2e-search-${what}-${test.info().repeatEachIndex}-${Date.now() % 1_000_000}`;

/** The list on screen: a hidden list (the feed under a search) is out of the accessibility tree. */
const shown = (page: Page) => page.getByRole("main");
const cards = (page: Page) => shown(page).getByTestId("item-card");
const card = (page: Page, text: string) => cards(page).filter({ hasText: text });
const field = (page: Page) => page.getByRole("searchbox", { name: "Search" });
const count = (page: Page) => page.locator(".result-count");
const composer = (page: Page) => page.getByPlaceholder("Type, paste or drop anything…");

/** Registers a browser device through the API; with `page`, it becomes that page's device. */
async function registerDevice(request: APIRequestContext, origin: string, name: string, page?: Page): Promise<string> {
  const res = await request.post("/api/v1/devices", {
    headers: { Origin: origin },
    data: { name, kind: "browser", platform: "Linux" },
  });
  expect(res.status()).toBe(201);
  const { id } = (await res.json()) as { id: string };
  if (page) await page.addInitScript((device) => localStorage.setItem("drop.device", device), id);
  return id;
}

/** Posts a text item as `device`; answers its id. */
async function postText(request: APIRequestContext, origin: string, device: string, text: string): Promise<string> {
  const res = await request.post("/api/v1/items", {
    headers: { Origin: origin, "X-Drop-Device": device },
    data: { kind: "text", text },
  });
  expect(res.status()).toBe(201);
  return ((await res.json()) as { id: string }).id;
}

/** Types a search and applies it at once. */
async function search(page: Page, text: string) {
  await field(page).fill(text);
  await field(page).press("Enter");
}

test("search finds an item older than the loaded pages", async ({ page, request, baseURL }) => {
  const origin = baseURL as string;
  const device = await registerDevice(request, origin, unique("old"), page);
  await postText(request, origin, device, "zebra-quartz, the oldest");
  for (let i = 1; i < 60; i += 1) await postText(request, origin, device, `filler ${i}`);

  // The feed's first page (50) does not reach it.
  await page.goto("/");
  await expect(card(page, "filler 59")).toBeVisible();
  await expect(card(page, "zebra-quartz")).toHaveCount(0);

  const asked = page.waitForRequest((r) => r.url().includes("q=zebra-quartz") && r.url().includes("count=true"));
  await search(page, "zebra-quartz");
  await asked;
  await expect(cards(page)).toHaveCount(1);
  await expect(card(page, "zebra-quartz, the oldest")).toBeVisible();
  await expect(count(page)).toHaveText("1 item");
  // The search is not in the address.
  await expect(page).toHaveURL(/#\/$|\/$/);
});

test("a folder's file name is found", async ({ page, request, baseURL }) => {
  const origin = baseURL as string;
  const device = await registerDevice(request, origin, unique("folder"), page);
  await postText(request, origin, device, "nothing about python here");
  await page.goto("/");
  await page.getByTestId("folder-input").setInputFiles("e2e/fixtures/proj");
  await expect(card(page, "proj").getByText("3 files")).toBeVisible();

  await search(page, "util.py");
  await expect(cards(page)).toHaveCount(1);
  await expect(card(page, "proj")).toBeVisible();
  await expect(count(page)).toHaveText("1 item");
});

test("type chips and the sender select ask the server", async ({ page, request, baseURL }) => {
  const origin = baseURL as string;
  const device = await registerDevice(request, origin, unique("chips"), page);
  const otherName = unique("other");
  const other = await registerDevice(request, origin, otherName);
  await postText(request, origin, device, "a note from here");
  await postText(request, origin, other, "a note from the other device");
  await page.goto("/");
  await page.getByTestId("file-input").setInputFiles("e2e/fixtures/pixel.png");
  await expect(card(page, "pixel.png")).toBeVisible();
  await page.getByTestId("folder-input").setInputFiles("e2e/fixtures/proj");
  await expect(card(page, "proj").getByText("3 files")).toBeVisible();
  await expect(cards(page)).toHaveCount(4);

  const types = page.getByRole("group", { name: "Type" });
  let asked = page.waitForRequest((r) => r.url().includes("kind=image"));
  await types.getByRole("button", { name: "Images" }).click();
  await asked;
  await expect(types.getByRole("button", { name: "Images" })).toHaveAttribute("aria-pressed", "true");
  await expect(cards(page)).toHaveCount(1);
  await expect(card(page, "pixel.png")).toBeVisible();
  await expect(count(page)).toHaveText("1 item");

  asked = page.waitForRequest((r) => r.url().includes("kind=dir"));
  await types.getByRole("button", { name: "Folders" }).click();
  await asked;
  await expect(cards(page)).toHaveCount(1);
  await expect(card(page, "proj")).toBeVisible();

  await types.getByRole("button", { name: "All" }).click();
  asked = page.waitForRequest((r) => r.url().includes(`from=${other}`));
  await page.getByRole("combobox", { name: "Sender" }).selectOption({ label: otherName });
  await asked;
  await expect(cards(page)).toHaveCount(1);
  await expect(card(page, "a note from the other device")).toBeVisible();
  await expect(count(page)).toHaveText("1 item");
});

test("an item sent while searching joins only if it matches, and the count follows", async ({
  page,
  request,
  baseURL,
}) => {
  const origin = baseURL as string;
  const device = await registerDevice(request, origin, unique("live"), page);
  const other = await registerDevice(request, origin, unique("live-other"));
  await postText(request, origin, device, "kiwi one");
  await postText(request, origin, device, "plain banana");
  await page.goto("/");
  await expect(cards(page)).toHaveCount(2);

  await search(page, "kiwi");
  await expect(cards(page)).toHaveCount(1);
  await expect(count(page)).toHaveText("1 item");

  // From another device: a match joins and is counted.
  await postText(request, origin, other, "kiwi two");
  await expect(card(page, "kiwi two")).toBeVisible();
  await expect(count(page)).toHaveText("2 items");

  // A miss does not join; the match sent after it proves its event was handled first.
  await postText(request, origin, other, "more banana");
  const third = await postText(request, origin, other, "kiwi three");
  await expect(card(page, "kiwi three")).toBeVisible();
  await expect(count(page)).toHaveText("3 items");
  await expect(card(page, "banana")).toHaveCount(0);

  // From this page's composer, shown under the results.
  await composer(page).fill("kiwi four");
  await composer(page).press("Enter");
  await expect(card(page, "kiwi four")).toBeVisible();
  await expect(count(page)).toHaveText("4 items");
  await composer(page).fill("only bananas");
  await composer(page).press("Enter");
  await expect(cards(page)).toHaveCount(4);

  // A deletion elsewhere leaves, and the count follows.
  expect((await request.delete(`/api/v1/items/${third}`, { headers: { Origin: origin } })).ok()).toBe(true);
  await expect(card(page, "kiwi three")).toHaveCount(0);
  await expect(count(page)).toHaveText("3 items");
});

test("Clear brings back the feed, and the composer still sends", async ({ page, request, baseURL }) => {
  const origin = baseURL as string;
  const device = await registerDevice(request, origin, unique("clear"), page);
  await postText(request, origin, device, "alpha one");
  await postText(request, origin, device, "beta two");
  await page.goto("/");
  await expect(cards(page)).toHaveCount(2);

  await search(page, "alpha");
  await expect(cards(page)).toHaveCount(1);
  await page.getByRole("button", { name: "Clear" }).click();
  await expect(cards(page)).toHaveCount(2);
  await expect(field(page)).toHaveValue("");
  await expect(field(page)).toBeFocused();
  await expect(count(page)).toHaveCount(0);

  await composer(page).fill("gamma three");
  await composer(page).press("Enter");
  await expect(card(page, "gamma three")).toBeVisible();
  await expect(cards(page)).toHaveCount(3);

  // `/` comes back to the field from anywhere but a field.
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  await page.keyboard.press("/");
  await expect(field(page)).toBeFocused();
  await expect(field(page)).toHaveValue("");
});

test.describe("phone", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("phone: Search opens the panel; closing it clears", async ({ page, request, baseURL }) => {
    const origin = baseURL as string;
    const device = await registerDevice(request, origin, unique("phone"), page);
    await postText(request, origin, device, "zz-phone match");
    await postText(request, origin, device, "something else");
    await page.goto("/");
    await expect(cards(page)).toHaveCount(2);
    await expect(field(page)).toHaveCount(0);

    const open = page.getByRole("button", { name: "Search", exact: true });
    await open.click();
    await expect(field(page)).toBeVisible();
    await expect(field(page)).toBeFocused();
    await field(page).fill("zz-phone");
    await expect(cards(page)).toHaveCount(1);
    await expect(count(page)).toHaveText("1 item");

    await page.getByRole("button", { name: "Close search" }).click();
    await expect(field(page)).toHaveCount(0);
    await expect(cards(page)).toHaveCount(2);
    await page.getByRole("button", { name: "Search", exact: true }).click();
    await expect(field(page)).toHaveValue("");
  });
});

test("Pinned filters too", async ({ page, request, baseURL }) => {
  const origin = baseURL as string;
  const device = await registerDevice(request, origin, unique("pinned"), page);
  const headers = { Origin: origin, "X-Drop-Device": device };
  for (const text of ["pinned apple", "pinned banana"]) {
    const id = await postText(request, origin, device, text);
    expect((await request.put(`/api/v1/items/${id}/pin`, { headers, data: {} })).ok()).toBe(true);
  }
  await postText(request, origin, device, "loose apple");

  await page.goto("/#/pinned");
  await expect(page.getByRole("heading", { level: 1, name: "Pinned" })).toBeVisible();
  await expect(cards(page)).toHaveCount(2);
  await search(page, "apple");
  await expect(cards(page)).toHaveCount(1);
  await expect(card(page, "pinned apple")).toBeVisible();
  await expect(count(page)).toHaveText("1 item");

  // Unpinned here, it leaves the result, and the count follows.
  await card(page, "pinned apple").getByRole("button", { name: "Unpin", exact: true }).click();
  await expect(cards(page)).toHaveCount(0);
  await expect(page.getByText("Nothing matches. Clear the search or the filters to see everything.")).toBeVisible();
  await expect(count(page)).toHaveText("0 items");

  await page.getByRole("button", { name: "Clear" }).click();
  await expect(cards(page)).toHaveCount(1);
  await expect(card(page, "pinned banana")).toBeVisible();
});
