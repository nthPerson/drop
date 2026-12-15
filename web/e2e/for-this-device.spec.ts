import { test as base, expect, type Page } from "@playwright/test";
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

const MACHINE = "e2e-for-me";
const sidebar = (page: Page) => page.getByRole("complementary");

test("an item delivered to the machine this browser is on is marked for it, and seen after two seconds on screen", async ({
  page,
  request,
  baseURL,
}) => {
  const origin = baseURL as string;
  // Enrolled before the page loads: enrolment appends no event for an open tab to follow.
  const { id } = await enrolMachine(request, MACHINE);
  await page.goto("/");
  await page.getByLabel("Name this device").fill("e2e-browser-for-me");
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByPlaceholder("Type, paste or drop anything…")).toBeVisible();

  // Settings: This browser is on e2e-for-me.
  await sidebar(page).getByRole("link", { name: "Settings" }).click();
  await page.getByLabel("This browser is on").selectOption({ label: MACHINE });
  await expect(sidebar(page).getByText(/this device:/)).toHaveText(`this device: ${MACHINE}`);

  // Another device sends a text to e2e-for-me as a notification, while this page shows Settings.
  const sender = await request.post("/api/v1/devices", {
    headers: { Origin: origin },
    data: { name: "e2e-sender-for-me", kind: "browser", platform: "Linux" },
  });
  expect(sender.status()).toBe(201);
  const text = `seen rule e2e ${Date.now()}`;
  const sent = await request.post("/api/v1/items", {
    headers: { Origin: origin, "X-Drop-Device": ((await sender.json()) as { id: string }).id },
    data: { kind: "text", text, deliver: { to: id, mode: "notify" } },
  });
  expect(sent.status()).toBe(201);
  const item = (await sent.json()) as Item;

  // The Feed row counts it; the hidden feed has not seen it.
  const feedRow = sidebar(page).getByRole("link", { name: /^Feed/ });
  await expect(feedRow).toHaveAccessibleName("Feed 1 unread for this device");
  await expect(feedRow.getByRole("img", { name: "1 unread for this device" })).toHaveText("1");

  // Back to the feed: the card is marked for this device and unread.
  await feedRow.click();
  const card = page.getByTestId("item-card").filter({ hasText: text });
  await expect(card).toHaveClass(/card-for-me/);
  await expect(card.getByText("for this device")).toBeVisible();
  await expect(card.getByRole("img", { name: "Unread" })).toBeVisible();

  // On screen, the page focused, for 2.5 seconds (the rule is two): seen.
  expect(await page.evaluate(() => document.hasFocus() && document.visibilityState === "visible")).toBe(true);
  await page.waitForTimeout(2500);
  await expect(card.getByRole("img", { name: "Unread" })).toHaveCount(0);
  await expect(card).not.toHaveClass(/card-unread/);
  await expect(card.getByText("for this device")).toBeVisible();
  await expect(feedRow).toHaveAccessibleName("Feed");

  // The server keeps it: after a reload it is still seen, and the count stays away.
  const viewed = await request.get(`/api/v1/items/${item.id}`, { headers: { "X-Drop-Device": id } });
  expect((await viewed.json()) as Item).toMatchObject({ for_this_device: true, seen: true });
  await page.reload();
  const again = page.getByTestId("item-card").filter({ hasText: text });
  await expect(again.getByText("for this device")).toBeVisible();
  await expect(again.getByRole("img", { name: "Unread" })).toHaveCount(0);
  await expect(sidebar(page).getByRole("link", { name: /^Feed/ })).toHaveAccessibleName("Feed");
});
