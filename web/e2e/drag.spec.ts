import { resolve } from "node:path";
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

const MACHINE = "e2e-drag";
const QUEUED = `Queued for ${MACHINE}:inbox — ${MACHINE} is offline`;
const HINT = "Drop on a machine to send it to its inbox.";

const sidebar = (page: Page) => page.getByRole("complementary");
const row = (page: Page) => sidebar(page).getByRole("link", { name: `${MACHINE} offline` });
const cardNamed = (page: Page, name: string) => page.getByTestId("item-card").filter({ hasText: name });

/** The live items whose single file or folder is called `name`, read on W. */
async function itemsNamed(page: Page, name: string): Promise<Item[]> {
  const res = await page.request.get("/api/v1/items?limit=100");
  expect(res.ok()).toBe(true);
  const { items } = (await res.json()) as { items: Item[] };
  return items.filter((i) => i.entries?.some((e) => e.path === name || e.path.startsWith(`${name}/`)));
}

/** Enrolled once, by the first test, before its page loads; no agent stream: offline throughout. */
let enrolled: Promise<unknown> | null = null;
/** Each test's browser is a device of its own, and names are unique. */
let browsers = 0;

test.beforeEach(async ({ page, request }) => {
  enrolled ??= enrolMachine(request, MACHINE);
  await enrolled;
  await page.goto("/");
  await page.getByLabel("Name this device").fill(`e2e-browser-drag-${++browsers}`);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(row(page)).toBeVisible();
});

test("a card dragged onto a machine is delivered to its inbox", async ({ page }) => {
  const text = `drag e2e ${Date.now()}`;
  const field = page.getByPlaceholder("Type, paste or drop anything…");
  await field.fill(text);
  await field.press("Enter");
  const card = cardNamed(page, text);
  await expect(card).toHaveCount(1);
  await expect(card.getByRole("listitem")).toHaveCount(0);

  // Grabbed by its edge: a press on a text card's words selects them instead.
  await card.dragTo(row(page), { sourcePosition: { x: 6, y: 5 } });
  await expect(card.locator(".receipt-text")).toHaveText([QUEUED]);
  // A card drag is not files: the composer's strip never showed, and the feed got no new item.
  await expect(page.getByText("Drop to send")).toHaveCount(0);
  await expect(cardNamed(page, text)).toHaveCount(1);
  await expect(row(page)).not.toHaveClass(/drop-target/);
  await expect(sidebar(page).getByText(HINT)).toHaveCount(0);
});

test("files and a folder dropped on a machine: each one item, delivered to its inbox, never also sent to the feed", async ({ page }) => {
  const name = `drag-e2e-${Date.now()}.txt`;
  const dataTransfer = await page.evaluateHandle((fileName) => {
    const dt = new DataTransfer();
    dt.items.add(new File(["dropped on a machine"], fileName, { type: "text/plain" }));
    return dt;
  }, name);
  await row(page).dispatchEvent("dragenter", { dataTransfer });
  await expect(row(page)).toHaveClass(/drop-target/);
  await expect(sidebar(page).getByText(HINT)).toBeVisible();
  await row(page).dispatchEvent("drop", { dataTransfer });

  const card = cardNamed(page, name);
  await expect(card.locator(".receipt-text")).toHaveText([QUEUED]);
  await expect(page.getByTestId("pending-card")).toHaveCount(0);
  await expect(card).toHaveCount(1);
  expect(await itemsNamed(page, name)).toHaveLength(1);
  await expect(row(page)).not.toHaveClass(/drop-target/);
  await expect(page.getByText("Drop to send")).toHaveCount(0);

  // A folder from disk, through Chromium's own drag input, onto the row: the whole folder is one
  // item delivered there (the composer's uploader walks it), not its first file.
  const before = (await itemsNamed(page, "proj")).length;
  const box = (await row(page).boundingBox())!;
  const at = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  const cdp = await page.context().newCDPSession(page);
  const data = { items: [], files: [resolve("e2e/fixtures/proj")], dragOperationsMask: 1 };
  for (const type of ["dragEnter", "dragOver", "drop"] as const) {
    await cdp.send("Input.dispatchDragEvent", { type, ...at, data });
  }
  await cdp.detach();
  await expect.poll(async () => (await itemsNamed(page, "proj")).length).toBe(before + 1);
  await expect(page.getByTestId("pending-card")).toHaveCount(0);
  const proj = (await itemsNamed(page, "proj"))[0]; // newest first
  expect(proj.kind).toBe("dir");
  expect(proj.file_count).toBe(3);
  expect(proj.deliveries.map((d) => [d.target.name, d.root])).toEqual([[MACHINE, "inbox"]]);
  expect((await itemsNamed(page, "proj")).length).toBe(before + 1);
});
