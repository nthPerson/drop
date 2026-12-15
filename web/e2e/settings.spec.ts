import { test as base, expect, type Page } from "@playwright/test";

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

test.afterEach(({ problems }) => {
  expect(problems).toEqual([]);
});

const CODE = /^[0-9A-HJKMNP-TV-Z]{5}-[0-9A-HJKMNP-TV-Z]{5}$/;

async function nameDevice(page: Page, name: string) {
  await page.goto("/");
  await page.getByLabel("Name this device").fill(name);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByPlaceholder("Type, paste or drop anything…")).toBeVisible();
}

test("Add a machine makes a one-time code and shows the command; leaving Settings forgets it", async ({ page }) => {
  await nameDevice(page, "e2e-settings-enroll");
  const sidebar = page.getByRole("complementary");
  await sidebar.getByRole("link", { name: "Settings" }).click();

  const section = page.getByRole("region", { name: "Add a machine" });
  await expect(
    section.getByText("Install Drop on the machine, then run the command there. The code works once, for ten minutes."),
  ).toBeVisible();
  await section.getByRole("button", { name: "Create a code" }).click();

  const shown = section.getByText(CODE);
  await expect(shown).toBeVisible();
  const code = (await shown.textContent()) as string;
  expect(code).toMatch(CODE);
  // The e2e server has no DROP_TAILNET_URL: no --server, no install line.
  await expect(section.getByText(`drop enroll ${code}`, { exact: true })).toBeVisible();
  await expect(section.getByText(/uv tool install/)).toHaveCount(0);
  await expect(section.getByRole("button", { name: "Copy" })).toHaveCount(1);
  await expect(section.getByText(/^Expires in (9|10) min$/)).toBeVisible();
  expect(page.url()).not.toContain(code);
  const stored = await page.evaluate(() => JSON.stringify({ ...localStorage, ...sessionStorage }));
  expect(stored).not.toContain(code);

  await sidebar.getByRole("link", { name: "Feed" }).click();
  await sidebar.getByRole("link", { name: "Settings" }).click();
  await expect(section.getByRole("button", { name: "Create a code" })).toBeVisible();
  await expect(page.getByText(code)).toHaveCount(0);
});
