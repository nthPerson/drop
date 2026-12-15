import { test as base, expect, type APIRequestContext, type Locator, type Page } from "@playwright/test";
import type { Delivery } from "../src/api/types";
import { claimAndComplete, claimAndFail, closeStreams, enrolMachine } from "./agent";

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

const MACHINE = "e2e-deliveries";
const DENIED = "Drop never writes there: a protected folder, or a file tools load on their own.";

/** The newest pending delivery to `machine`, read on W as the page would. */
async function pendingTo(request: APIRequestContext, machine: string): Promise<Delivery> {
  const res = await request.get(`/api/v1/deliveries?target=${machine}&status=pending&limit=1`);
  expect(res.ok()).toBe(true);
  const { deliveries } = (await res.json()) as { deliveries: Delivery[] };
  expect(deliveries).toHaveLength(1);
  return deliveries[0];
}

/** "Send to…" on `card`, then the machine's `inbox` in the picker. */
async function sendToInbox(page: Page, card: Locator) {
  await card.getByRole("button", { name: "Send to…" }).click();
  const picker = page.getByRole("dialog", { name: "Send this item to" });
  await picker.getByRole("group", { name: `${MACHINE} offline` }).getByRole("button", { name: "inbox" }).click();
  await expect(picker).toHaveCount(0);
}

test("a text sent to an offline machine: queued, delivered, failed, retried, without a reload", async ({ page, request }) => {
  // Enrolled before the page loads, with no agent stream: the machine is offline throughout.
  const machine = await enrolMachine(request, MACHINE);
  await page.goto("/");
  await page.getByLabel("Name this device").fill("e2e-browser-deliveries");
  await page.getByRole("button", { name: "Continue" }).click();

  // Other specs share the feed: this one finds its own card by its text.
  const text = `deliveries e2e ${Date.now()}`;
  await page.getByPlaceholder("Type, paste or drop anything…").fill(text);
  await page.getByRole("button", { name: "Send", exact: true }).click();
  const card = page.getByTestId("item-card").filter({ hasText: text });
  await expect(card).toHaveCount(1);
  const lines = card.getByRole("listitem");
  // Each line's words, without its Retry or Cancel.
  const words = lines.locator(".receipt-text");

  await sendToInbox(page, card);
  await expect(words).toHaveText([`Queued for ${MACHINE}:inbox — ${MACHINE} is offline`]);
  await expect(lines.first().getByRole("button", { name: "Cancel" })).toBeVisible();

  // The agent claims and places it as note.txt; the event stream brings the receipt.
  const first = await pendingTo(request, machine.id);
  await claimAndComplete(machine.token, first.id, { path: "/home/o/Drop/note.txt", placed: ["note.txt"], renames: [] });
  await expect(words.first()).toHaveText(`Delivered to ${MACHINE}:inbox/note.txt`);
  await expect(lines.first()).toHaveAttribute("data-state", "delivered");

  // A second send, which the agent refuses.
  await sendToInbox(page, card);
  await expect(lines).toHaveCount(2);
  await expect(words.nth(1)).toHaveText(`Queued for ${MACHINE}:inbox — ${MACHINE} is offline`);
  const second = await pendingTo(request, machine.id);
  await claimAndFail(machine.token, second.id, "denied", DENIED);
  await expect(words.nth(1)).toHaveText(`Failed on ${MACHINE}:inbox — ${DENIED}`);
  await expect(lines.nth(1)).toHaveAttribute("data-state", "failed");

  // Retry: queued again at once, and the line keeps the focus.
  await lines.nth(1).getByRole("button", { name: "Retry" }).click();
  await expect(words.nth(1)).toHaveText(`Queued for ${MACHINE}:inbox — ${MACHINE} is offline`);
  await expect(lines.nth(1)).toBeFocused();
  expect((await pendingTo(request, machine.id)).attempt).toBe(2);
});
