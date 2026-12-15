import { test as base, expect, type Page } from "@playwright/test";

/** Every test fails if the page logs a Content-Security-Policy violation or throws. */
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
      await use(problems);
    },
    { auto: true },
  ],
});

test.afterEach(({ problems }) => {
  expect(problems).toEqual([]);
});

const composer = (page: Page) => page.getByPlaceholder("Type, paste or drop anything…");
const sidebar = (page: Page) => page.getByRole("complementary");

async function nameDevice(page: Page, name: string) {
  await page.goto("/");
  await page.getByLabel("Name this device").fill(name);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(composer(page)).toBeVisible();
}

test("Settings has an address, Back returns to the feed, and a rename reaches the sidebar", async ({ page }) => {
  await nameDevice(page, "e2e-shell");
  await expect(page).toHaveURL(/#\/$/);
  await expect(sidebar(page).getByText(/this device:/)).toHaveText("this device: e2e-shell");

  await sidebar(page).getByRole("link", { name: "Settings" }).click();
  await expect(page).toHaveURL(/#\/settings$/);
  await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
  await expect(composer(page)).toBeHidden();

  await page.goBack();
  await expect(page).toHaveURL(/#\/$/);
  await expect(composer(page)).toBeVisible();

  await sidebar(page).getByRole("link", { name: "Settings" }).click();
  await page.getByLabel("Name", { exact: true }).fill("e2e-shell-renamed");
  // Settings has two Saves ("Save Cloudflare values" too), and Playwright matches names by substring.
  await page.getByRole("region", { name: "This device" }).getByRole("button", { name: "Save", exact: true }).click();
  await expect(sidebar(page).getByText(/this device:/)).toHaveText("this device: e2e-shell-renamed");
});

test("on a phone-sized screen the menu sheet opens and closes without changing the address", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  await nameDevice(page, "e2e-phone");
  await expect(sidebar(page)).toHaveCount(0);

  await page.getByRole("button", { name: "Menu" }).click();
  const sheet = page.getByRole("dialog", { name: "Menu" });
  // Browsers are not listed (only machines, phones and tablets); the sheet has the machines' list.
  await expect(sheet.getByRole("heading", { name: "Machines" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(sheet).toHaveCount(0);
  await expect(page).toHaveURL(/#\/$/);

  await page.getByRole("button", { name: "Menu" }).click();
  await sheet.getByRole("link", { name: "Settings" }).click();
  await expect(sheet).toHaveCount(0);
  await expect(page).toHaveURL(/#\/settings$/);
  await page.getByRole("button", { name: "Back" }).click();
  await expect(page).toHaveURL(/#\/$/);
  await expect(composer(page)).toBeVisible();
});

test("a visit to Settings keeps the draft, and a file dropped there is sent from the feed", async ({ page }) => {
  await nameDevice(page, "e2e-drop-settings");
  await composer(page).fill("still here after Settings");
  await sidebar(page).getByRole("link", { name: "Settings" }).click();
  await expect(composer(page)).toBeHidden();

  const dataTransfer = await page.evaluateHandle(() => {
    const dt = new DataTransfer();
    dt.items.add(new File(["dropped while in Settings"], "settings-drop.txt", { type: "text/plain" }));
    return dt;
  });
  await page.dispatchEvent("body", "dragenter", { dataTransfer });
  await expect(page.getByText("Drop to send")).toBeVisible();
  await page.dispatchEvent("body", "drop", { dataTransfer });

  await expect(page).toHaveURL(/#\/$/);
  await expect(page.getByTestId("item-card").filter({ hasText: "settings-drop.txt" })).toBeVisible();
  await expect(page.getByText("Drop to send")).toHaveCount(0);
  await expect(composer(page)).toHaveValue("still here after Settings");
});
