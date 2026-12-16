import { test as base, expect, type Locator, type Page } from "@playwright/test";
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
test.afterEach(() => closeStreams());

/** An Android phone in Chrome: the page registers itself as a `phone`. */
const ANDROID =
  "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36";
test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, userAgent: ANDROID });

/** A name no earlier run or repeat has used (device names are unique). */
const unique = (what: string) => `e2e-${what}-${test.info().repeatEachIndex}-${Date.now() % 1_000_000}`;

async function nameDevice(page: Page, name: string): Promise<void> {
  await page.goto("/");
  await page.getByLabel("Name this device").fill(name);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByPlaceholder("Type, paste or drop anything…")).toBeVisible();
}

async function openSettings(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Menu" }).click();
  await page.getByRole("dialog", { name: "Menu" }).getByRole("link", { name: "Settings" }).click();
  await expect(page).toHaveURL(/#\/settings$/);
}

/**
 * Every visible control inside `scope` shorter than 44 px, as "<tag> "<name>" <height>px". Hidden
 * ones (no box, or the 1 px visually-hidden file input) and anything made inert behind a sheet are
 * left out.
 */
async function tooSmall(scope: Locator): Promise<string[]> {
  const { checked, found } = await scope.evaluate((root) => {
    const found: string[] = [];
    let checked = 0;
    for (const el of root.querySelectorAll<HTMLElement>("button, a[href], input:not([type=hidden]), select, textarea, summary")) {
      const r = el.getBoundingClientRect();
      if (r.width <= 1 || r.height <= 1 || el.closest("[inert]")) continue;
      if (getComputedStyle(el).visibility === "hidden") continue;
      checked++;
      if (r.height < 43.5) {
        const name = (el.getAttribute("aria-label") ?? el.textContent ?? "").trim().slice(0, 40);
        found.push(`${el.tagName.toLowerCase()} "${name}" ${Math.round(r.height * 10) / 10}px`);
      }
    }
    return { checked, found };
  });
  // A scope with nothing measured would pass for the wrong reason.
  expect(checked).toBeGreaterThan(1);
  return found;
}

test("every visible control is at least 44 px tall: the feed, the menu sheet, the picker sheet, the preview and Settings", async ({
  page,
  request,
}) => {
  await enrolMachine(request, unique("phone-sizes-machine"));
  await nameDevice(page, unique("phone-sizes"));

  // A text card and a file card, so the feed has both kinds of action row.
  const field = page.getByPlaceholder("Type, paste or drop anything…");
  await field.fill("e2e phone sizes");
  await field.press("Enter");
  await page.getByTestId("file-input").setInputFiles("e2e/fixtures/pixel.png");
  const fileCard = page.getByTestId("item-card").filter({ has: page.getByRole("button", { name: /^pixel/ }) }).first();
  await expect(fileCard.getByRole("button", { name: "Save" }).or(fileCard.getByRole("link", { name: "Save" }))).toBeVisible();
  const body = page.locator("body");
  expect(await tooSmall(body), "feed").toEqual([]);

  await page.getByRole("button", { name: "Menu" }).click();
  const menu = page.getByRole("dialog", { name: "Menu" });
  await expect(menu).toBeVisible();
  expect(await tooSmall(menu), "menu sheet").toEqual([]);
  await menu.getByRole("button", { name: "Close" }).click();

  await page.getByRole("button", { name: /^To: / }).click();
  const picker = page.getByRole("dialog", { name: "Send to" });
  await expect(picker.getByRole("heading", { name: "Phones and tablets" })).toBeVisible();
  expect(await tooSmall(picker), "picker sheet").toEqual([]);
  await picker.getByRole("button", { name: "Close" }).click();

  await fileCard.getByRole("button", { name: /^pixel/ }).click();
  const preview = page.getByRole("dialog", { name: /pixel/ });
  await expect(preview).toBeVisible();
  expect(await tooSmall(preview), "preview").toEqual([]);
  await preview.getByRole("button", { name: /^(Back|Close)$/ }).first().click();

  await openSettings(page);
  await expect(page.getByRole("heading", { name: "This device" })).toBeVisible();
  expect(await tooSmall(body), "Settings").toEqual([]);
});

test("a text sent To: a registered phone says it was sent as a notification, and the phone shows it for this device", async ({
  page,
  browser,
  baseURL,
}) => {
  const phone = unique("phone-target");
  await nameDevice(page, phone);

  const desk = await browser.newContext({ baseURL, viewport: { width: 1280, height: 800 } });
  try {
    const sender = await desk.newPage();
    await nameDevice(sender, unique("phone-sender"));
    await sender.getByRole("button", { name: /^To: / }).click();
    const picker = sender.getByRole("dialog", { name: "Send to" });
    const row = picker.getByRole("group", { name: new RegExp(`^${phone}\\b`) });
    // No push subscription on that phone yet: the picker says so, and it can still be chosen.
    await expect(row.getByText("Notifications are off on this device")).toBeVisible();
    await row.getByRole("button", { name: "notify" }).click();
    await expect(sender.getByRole("button", { name: /^To: / })).toHaveText(`To: ${phone}`);

    const text = `for the phone ${phone}`;
    const field = sender.getByPlaceholder("Type, paste or drop anything…");
    await field.fill(text);
    await field.press("Enter");
    const sent = sender.getByTestId("item-card").filter({ has: sender.locator(".card-text").getByText(text, { exact: true }) });
    await expect(sent.locator(".receipt-text")).toHaveText([`Sent to ${phone} as a notification.`]);
  } finally {
    await desk.close();
  }

  const card = page.getByTestId("item-card").filter({ has: page.locator(".card-text").getByText(`for the phone ${phone}`, { exact: true }) });
  await expect(card.getByText("for this device", { exact: true })).toBeVisible();
});

test("a registered phone removed from another device's Settings leaves the picker and asks for a name; so does a browser removing itself", async ({
  page,
  browser,
  baseURL,
}) => {
  const phone = unique("phone-removed");
  await nameDevice(page, phone);

  const desk = await browser.newContext({ baseURL, viewport: { width: 1280, height: 800 } });
  try {
    const other = await desk.newPage();
    const deskName = unique("desk-remover");
    await nameDevice(other, deskName);
    const picker = other.getByRole("dialog", { name: "Send to" });
    const phoneRow = picker.getByRole("group", { name: new RegExp(`^${phone}\\b`) });
    await other.getByRole("button", { name: /^To: / }).click();
    await expect(phoneRow).toBeVisible();
    await other.keyboard.press("Escape");
    await expect(picker).toHaveCount(0);

    await other.getByRole("complementary").getByRole("link", { name: "Settings" }).click();
    const section = other.getByRole("region", { name: "Phones, tablets and browsers" });
    await section.getByRole("button", { name: `Remove ${phone}` }).click();
    await section.getByRole("group").getByRole("button", { name: "Remove" }).click();
    await expect(section.getByRole("button", { name: `Remove ${phone}` })).toHaveCount(0);

    // Gone from the picker.
    await other.getByRole("complementary").getByRole("link", { name: "Feed" }).click();
    await other.getByRole("button", { name: /^To: / }).click();
    await expect(picker).toBeVisible();
    await expect(phoneRow).toHaveCount(0);
    await expect(picker.getByText(phone)).toHaveCount(0);
    await other.keyboard.press("Escape");
    await expect(picker).toHaveCount(0);

    // The device in use removes itself: it has none left, and the name sheet appears. Removing it
    // freed its name, so it can take the same one again.
    await other.getByRole("complementary").getByRole("link", { name: "Settings" }).click();
    const removing = section.getByRole("button", { name: `Remove ${deskName}` });
    await removing.click();
    await expect(section.getByRole("group")).not.toContainText("cancelled");
    await section.getByRole("group").getByRole("button", { name: "Remove" }).click();
    await expect(other.getByLabel("Name this device")).toBeVisible();
    await other.getByLabel("Name this device").fill(deskName);
    await other.getByRole("button", { name: "Continue" }).click();
    await expect(other.getByText("That name is taken")).toHaveCount(0);
    await expect(removing).toHaveCount(1);
  } finally {
    await desk.close();
  }

  // The phone itself, opened again, is asked for a name, and its old one is free.
  await page.reload();
  await expect(page.getByLabel("Name this device")).toBeVisible();
  await page.getByLabel("Name this device").fill(phone);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByRole("button", { name: /^To: / })).toBeVisible();
});

/** Stubs the push service and the permission for `page` (see the comments inside). */
async function stubPushService(page: Page): Promise<void> {
  // The push service is stubbed: a real subscription needs Google's push service. The endpoint is
  // under `.invalid`, which the server accepts outside production and which never answers.
  // Headless Chromium says `Notification.permission` is "denied" even when the permission is
  // granted, so the permission is stubbed too.
  await page.addInitScript(() => {
    Object.defineProperty(Notification, "permission", { configurable: true, get: () => "granted" });
    Notification.requestPermission = async () => "granted";
    let current: PushSubscription | null = null;
    const b64u = (bytes: Uint8Array) =>
      btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    PushManager.prototype.subscribe = async function () {
      const pair = await crypto.subtle.generateKey({ name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"]);
      const p256dh = b64u(new Uint8Array(await crypto.subtle.exportKey("raw", pair.publicKey)));
      const auth = b64u(crypto.getRandomValues(new Uint8Array(16)));
      const endpoint = `https://push.invalid/${crypto.randomUUID()}`;
      const sub = {
        endpoint,
        toJSON: () => ({ endpoint, keys: { p256dh, auth } }),
        unsubscribe: async () => {
          current = null;
          return true;
        },
      };
      current = sub as unknown as PushSubscription;
      return current;
    };
    PushManager.prototype.getSubscription = async function () {
      return current;
    };
  });
}

test.describe("with notifications allowed", () => {
  test.use({ permissions: ["notifications"] });

  test("turning the switch on subscribes this device, and the test notification reports 1 failed", async ({ page }) => {
    await stubPushService(page);
    await nameDevice(page, unique("phone-push"));
    await openSettings(page);

    const subscribed = () =>
      page.evaluate(async () => {
        const res = await fetch("/api/v1/push", { headers: { "X-Drop-Device": localStorage.getItem("drop.device") ?? "" } });
        return ((await res.json()) as { subscribed: boolean }).subscribed;
      });
    const toggle = page.getByRole("button", { name: "Notifications" });
    await expect(toggle).toHaveAttribute("aria-pressed", "false");
    await expect(page.getByRole("button", { name: "Send a test notification" })).toHaveCount(0);

    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-pressed", "true");
    expect(await subscribed()).toBe(true);
    // The switch and the test button are phone-sized controls too.
    expect(await tooSmall(page.locator("body")), "Settings, notifications on").toEqual([]);

    await page.getByRole("button", { name: "Send a test notification" }).click();
    await expect(page.getByText("Test notification: 1 failed.")).toBeVisible({ timeout: 20_000 });

    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-pressed", "false");
    expect(await subscribed()).toBe(false);
  });

  test("once on, a phone chooses what it is told about, and the choice is kept", async ({ page }) => {
    await stubPushService(page);
    await nameDevice(page, unique("phone-prefs"));
    await openSettings(page);
    const toggle = page.getByRole("button", { name: "Notifications" });
    const choices = page.getByRole("group", { name: "Notify this device about" });
    const arrivals = choices.getByRole("checkbox", { name: "Items sent to this device" });
    await expect(choices).toHaveCount(0);

    await toggle.click();
    await expect(arrivals).toBeChecked();
    await expect(choices.getByRole("checkbox", { name: "Deliveries it asked for that fail or expire" })).toBeChecked();
    expect(await tooSmall(choices), "notification choices").toEqual([]);
    await arrivals.uncheck();
    await expect(arrivals).not.toHaveAttribute("aria-disabled", "true");

    // Kept by the server for this device: after a reload (the stubbed browser forgets its
    // subscription, so the switch is pressed again) the box is still unticked.
    await page.reload();
    await toggle.click();
    await expect(arrivals).not.toBeChecked();
    await arrivals.check();
    await expect(arrivals).not.toHaveAttribute("aria-disabled", "true");
    await page.reload();
    await toggle.click();
    await expect(arrivals).toBeChecked();
  });
});
