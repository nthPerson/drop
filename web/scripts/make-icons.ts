// Renders the app's icons from `icons/icon.svg` with Playwright's Chromium. Run once after changing
// the mark (`pnpm -C web icons`); the PNGs and the inlined touch icon are committed.
//
// - public/icons/icon-192.png and icon-512.png: rounded corners, for browsers that use them as they are;
// - public/icons/maskable-512.png: full bleed, for launchers that cut their own shape;
// - the 180 px apple-touch-icon in index.html, inlined as a data URI: Safari fetches it without
//   the sign-in cookie, so a file behind the sign-in proxy would never load. Full bleed, as iOS
//   rounds it itself and paints transparency black.
import { readFileSync, writeFileSync } from "node:fs";
import { chromium } from "@playwright/test";

const svg = readFileSync("icons/icon.svg", "utf8");

/** The mark at `size` px, with corners of `radius` (a fraction of the side). */
function variant(size: number, radius: number): string {
  return svg
    .replace('width="512" height="512"', `width="${size}" height="${size}"`)
    .replace('rx="0"', `rx="${Math.round(512 * radius)}"`);
}

const browser = await chromium.launch();
try {
  const page = await browser.newPage({ deviceScaleFactor: 1 });
  const render = async (size: number, radius: number): Promise<Buffer> => {
    await page.setViewportSize({ width: size, height: size });
    await page.setContent(`<!doctype html><html><body style="margin:0">${variant(size, radius)}</body></html>`);
    return page.screenshot({ omitBackground: true, clip: { x: 0, y: 0, width: size, height: size } });
  };
  writeFileSync("public/icons/icon-192.png", await render(192, 0.1875));
  writeFileSync("public/icons/icon-512.png", await render(512, 0.1875));
  writeFileSync("public/icons/maskable-512.png", await render(512, 0));
  const touch = `data:image/png;base64,${(await render(180, 0)).toString("base64")}`;
  const index = readFileSync("index.html", "utf8");
  const updated = index.replace(/(<link rel="apple-touch-icon" sizes="180x180" href=")[^"]*(")/, `$1${touch}$2`);
  if (updated === index && !index.includes(touch)) throw new Error("index.html has no apple-touch-icon link to fill");
  writeFileSync("index.html", updated);
} finally {
  await browser.close();
}
