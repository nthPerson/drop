import { test as base, expect, type Page } from "@playwright/test";
import { closeStreams, enrolMachine, holdStream, reportState } from "./agent";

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
// A test that fails while it holds a stream must not leave its machine online.
test.afterEach(() => closeStreams());

const INBOX = { alias: "inbox", path: "/home/o/Drop", configured: "~/Drop" };
const sidebar = (page: Page) => page.getByRole("complementary");

test("a machine's presence, its page, a browser on it, and removing it", async ({ page, request }) => {
  test.setTimeout(90_000); // going offline waits out the 15-second presence grace

  // Enrolled before the page loads: enrolment appends no event for an open tab to follow.
  const { id, token } = await enrolMachine(request, "e2e-machines");
  await page.goto("/");
  await page.getByLabel("Name this device").fill("e2e-browser-machines");
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByPlaceholder("Type, paste or drop anything…")).toBeVisible();
  const browserId = await page.evaluate(() => localStorage.getItem("drop.device"));
  expect(browserId).not.toBeNull();

  // Offline: a hollow dot and the word.
  const row = sidebar(page).getByRole("link", { name: /^e2e-machines / });
  await expect(row).toHaveAccessibleName("e2e-machines offline");
  await expect(row.locator(".dot-offline")).toHaveCount(1);

  // Its agent stream opens: online within 5 seconds, a filled dot, no "offline".
  const close = await holdStream(token);
  await expect(row).toHaveAccessibleName("e2e-machines online", { timeout: 5_000 });
  await expect(row.locator(".dot-online")).toHaveCount(1);
  await expect(row).not.toContainText("offline");

  // Its page.
  await row.click();
  await expect(page).toHaveURL(/#\/machine\/e2e-machines$/);
  await expect(page.getByRole("heading", { level: 1, name: "e2e-machines" })).toBeFocused();
  await expect(row).toHaveAttribute("aria-current", "page");
  await expect(page.getByText("Online now")).toBeVisible();
  await expect(page.getByText("No agent has connected yet.")).toBeVisible();
  await expect(page.getByRole("region", { name: "Folders it accepts" })).toHaveCount(0);

  await reportState(token, [INBOX]);
  const folders = page.getByRole("region", { name: "Folders it accepts" });
  await expect(folders.getByRole("term")).toHaveText(["inbox"]);
  await expect(folders.getByRole("definition")).toHaveText(["~/Drop"]);
  await expect(page.getByText("Started by hand")).toBeVisible();
  await expect(page.getByText("No agent has connected yet.")).toHaveCount(0);

  // The stream closes: offline after the grace.
  await close();
  await expect(row).toHaveAccessibleName("e2e-machines offline", { timeout: 20_000 });
  await expect(page.getByText(/^Last seen /)).toBeVisible();

  // This browser is on e2e-machines.
  await sidebar(page).getByRole("link", { name: "Settings" }).click();
  await page.getByLabel("This browser is on").selectOption({ label: "e2e-machines" });
  await expect(sidebar(page).getByText(/this device:/)).toHaveText("this device: e2e-machines");
  await expect(page.getByText("A machine keeps the name it was enrolled with.")).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem("drop.device"))).toBe(id);

  // Removing it: asked in place, then back at the feed, the machine gone, this browser itself again.
  await sidebar(page).getByRole("link", { name: /^e2e-machines / }).click();
  await page.getByRole("button", { name: "Remove this machine" }).click();
  await expect(
    page.getByText(
      "Remove e2e-machines? Its token stops working and its queued deliveries are cancelled. Enrolling it again under the same name brings it back.",
    ),
  ).toBeVisible();
  await page.getByRole("button", { name: "Remove", exact: true }).click();
  await expect(page).toHaveURL(/#\/$/);
  await expect(sidebar(page).getByRole("link", { name: /^e2e-machines / })).toHaveCount(0);
  await expect(sidebar(page).getByText(/this device:/)).toHaveText("this device: e2e-browser-machines");
  expect(await page.evaluate(() => localStorage.getItem("drop.device"))).toBe(browserId);
  expect(await page.evaluate(() => localStorage.getItem("drop.browserDevice"))).toBeNull();
  await expect(page.getByPlaceholder("Type, paste or drop anything…")).toBeVisible();

  // The device list on the server agrees.
  const res = await request.get("/api/v1/devices");
  const listed = ((await res.json()) as { devices: { id: string }[] }).devices.map((d) => d.id);
  expect(listed).not.toContain(id);
});

test("an unknown machine's address says so", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("Name this device").fill("e2e-browser-machines-unknown");
  await page.getByRole("button", { name: "Continue" }).click();
  await page.goto("/#/machine/e2e-nobody");
  await expect(page.getByText("No machine is called e2e-nobody.")).toBeVisible();
});
