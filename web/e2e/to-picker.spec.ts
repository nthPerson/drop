import { test as base, expect } from "@playwright/test";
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

const MACHINE = "e2e-picker";

test("the composer's To: sends a text straight to a machine's inbox, and the choice survives a reload", async ({ page, request }) => {
  // Enrolled with no agent stream: the machine is offline throughout.
  await enrolMachine(request, MACHINE);
  await page.goto("/");
  await page.getByLabel("Name this device").fill("e2e-browser-picker");
  await page.getByRole("button", { name: "Continue" }).click();

  const to = page.getByRole("button", { name: /^To: / });
  await expect(to).toHaveText("To: Feed");
  await expect(page.getByText("Every device sees it. Nothing is written to disk.")).toBeVisible();

  await to.click();
  const picker = page.getByRole("dialog", { name: "Send to" });
  // It opens above the button: the composer is at the bottom of the window.
  const [pickerBox, toBox] = [await picker.boundingBox(), await to.boundingBox()];
  expect(pickerBox!.y + pickerBox!.height).toBeLessThanOrEqual(toBox!.y);
  expect(pickerBox!.y).toBeGreaterThanOrEqual(0);
  await picker.getByRole("group", { name: `${MACHINE} offline` }).getByRole("button", { name: "inbox" }).click();
  await expect(picker).toHaveCount(0);
  await expect(to).toHaveText(`To: ${MACHINE} › inbox`);
  await expect(to).toBeFocused();
  await expect(page.getByText("Written into that folder. Never overwrites a file.")).toBeVisible();

  const field = page.getByPlaceholder("Type, paste or drop anything…");
  await field.fill("hello");
  await field.press("Enter");
  // Other specs share the feed: this card is the newest whose text is exactly "hello".
  const card = page
    .getByTestId("item-card")
    .filter({ has: page.locator(".card-text").getByText("hello", { exact: true }) })
    .last();
  await expect(card.locator(".receipt-text")).toHaveText([`Queued for ${MACHINE}:inbox — ${MACHINE} is offline`]);
  await expect(field).toHaveValue("");

  await page.reload();
  await expect(page.getByRole("button", { name: /^To: / })).toHaveText(`To: ${MACHINE} › inbox`);
});
