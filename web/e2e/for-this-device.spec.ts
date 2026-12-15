import { test as base, expect, type APIRequestContext, type Page } from "@playwright/test";
import type { Item } from "../src/api/types";
import { closeStreams, enrolMachine } from "./agent";

/** Every test fails if the page logs an error (a CSP violation or a failed request included) or throws. */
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
// Nothing here opens a stream, but a failed test must never leave a machine online for the next.
test.afterEach(() => closeStreams());

// One machine per test: a failed test restarts the worker, and a name cannot be enrolled twice.
const MACHINE = "e2e-for-me";
const PREVIEW_MACHINE = "e2e-for-me-preview";
const sidebar = (page: Page) => page.getByRole("complementary");
const feedRow = (page: Page) => sidebar(page).getByRole("link", { name: /^Feed/ });

/**
 * Enrols `machine` (before the page loads: enrolment appends no event for an open tab to follow),
 * names this page's browser and puts it on that machine (Settings, "This browser is on"). Settings
 * stays shown. Returns the machine's id.
 */
async function onMachine(page: Page, request: APIRequestContext, machine: string): Promise<string> {
  const { id } = await enrolMachine(request, machine);
  await page.goto("/");
  await page.getByLabel("Name this device").fill(`e2e-browser-${machine}`);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByPlaceholder("Type, paste or drop anything…")).toBeVisible();
  await sidebar(page).getByRole("link", { name: "Settings" }).click();
  await page.getByLabel("This browser is on").selectOption({ label: machine });
  await expect(sidebar(page).getByText(/this device:/)).toHaveText(`this device: ${machine}`);
  return id;
}

/** Another device sends a text to the machine as a notification. */
async function sendToMachine(request: APIRequestContext, origin: string, machine: string, text: string): Promise<Item> {
  const sender = await request.post("/api/v1/devices", {
    headers: { Origin: origin },
    data: { name: `e2e-sender-for-me-${Date.now()}`, kind: "browser", platform: "Linux" },
  });
  expect(sender.status()).toBe(201);
  const sent = await request.post("/api/v1/items", {
    headers: { Origin: origin, "X-Drop-Device": ((await sender.json()) as { id: string }).id },
    data: { kind: "text", text, deliver: { to: machine, mode: "notify" } },
  });
  expect(sent.status()).toBe(201);
  return (await sent.json()) as Item;
}

/** Whether the server has it seen for the machine. */
async function seenOnServer(request: APIRequestContext, machine: string, item: Item): Promise<boolean> {
  const res = await request.get(`/api/v1/items/${item.id}`, { headers: { "X-Drop-Device": machine } });
  const fresh = (await res.json()) as Item;
  expect(fresh.for_this_device).toBe(true);
  return fresh.seen;
}

test("an item for the machine this browser is on: not seen while the feed is hidden, seen after two seconds on screen", async ({
  page,
  request,
  baseURL,
}) => {
  const machine = await onMachine(page, request, MACHINE);
  // Sent while this page shows Settings: the feed is mounted but hidden.
  const text = `seen rule e2e ${Date.now()}`;
  const item = await sendToMachine(request, baseURL as string, machine, text);
  await expect(feedRow(page)).toHaveAccessibleName("Feed 1 unread for this device");
  await expect(feedRow(page).getByRole("img", { name: "1 unread for this device" })).toHaveText("1");

  // More than two seconds with the card in the hidden feed, the page focused: still unread. (Had the
  // hidden card counted, the server would say seen and the count would have gone by now.)
  expect(await page.evaluate(() => document.hasFocus() && document.visibilityState === "visible")).toBe(true);
  await page.waitForTimeout(2500);
  expect(await seenOnServer(request, machine, item)).toBe(false);
  await expect(feedRow(page)).toHaveAccessibleName("Feed 1 unread for this device");

  // Back to the feed: the card is marked for this device and unread.
  await feedRow(page).click();
  const card = page.getByTestId("item-card").filter({ hasText: text });
  await expect(card).toHaveClass(/card-for-me/);
  await expect(card.getByText("for this device")).toBeVisible();
  await expect(card.getByRole("img", { name: "Unread" })).toBeVisible();

  // On screen for 2.5 seconds (the rule is two): seen.
  await page.waitForTimeout(2500);
  await expect(card.getByRole("img", { name: "Unread" })).toHaveCount(0);
  await expect(card).not.toHaveClass(/card-unread/);
  await expect(card.getByText("for this device")).toBeVisible();
  await expect(feedRow(page)).toHaveAccessibleName("Feed");
  expect(await seenOnServer(request, machine, item)).toBe(true);

  // After a reload it is still seen, and the count stays away.
  await page.reload();
  const again = page.getByTestId("item-card").filter({ hasText: text });
  await expect(again.getByText("for this device")).toBeVisible();
  await expect(again.getByRole("img", { name: "Unread" })).toHaveCount(0);
  await expect(feedRow(page)).toHaveAccessibleName("Feed");
});

test("its preview opened by its address marks it seen at once", async ({ page, request, baseURL }) => {
  const machine = await onMachine(page, request, PREVIEW_MACHINE);
  const item = await sendToMachine(request, baseURL as string, machine, `preview e2e ${Date.now()}`);
  await expect(feedRow(page)).toHaveAccessibleName("Feed 1 unread for this device");
  expect(await seenOnServer(request, machine, item)).toBe(false);

  await page.goto(`/#/item/${item.id}`);
  await expect(page.getByTestId("preview-actions")).toBeVisible();
  await expect.poll(() => seenOnServer(request, machine, item)).toBe(true);
  await expect(feedRow(page)).toHaveAccessibleName("Feed");
});
