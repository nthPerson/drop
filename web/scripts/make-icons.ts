// Renders the app's icons from `icons/icon.svg` with Playwright's Chromium. Run once after changing
// the mark (`pnpm -C web icons`); the PNGs and the inlined touch icon are committed.
//
// - public/icons/icon-192.png and icon-512.png: rounded corners, for browsers that use them as they are;
// - public/icons/maskable-512.png: full bleed, for launchers that cut their own shape;
// - the 180 px apple-touch-icon in index.html, inlined as a data URI: Safari fetches it without
//   the sign-in cookie, so a file behind the sign-in proxy would never load. Full bleed, as iOS
//   rounds it itself and paints transparency black;
// - ../drop/desktop/assets/drop-{16,32,48,256}.png: the Windows desktop's icon (shortcuts, the toast's
//   app id), rounded; `drop install` packs them into an .ico (drop.desktop.icons);
// - ../drop/desktop/assets/tray-{online,offline,paused,stopped}-{16,32}.png: the tray's icons, from
//   icons/tray-*.svg.
import { readFileSync, writeFileSync } from "node:fs";
import { chromium } from "@playwright/test";

const svg = readFileSync("icons/icon.svg", "utf8");

/** `source` (512 px) at `size` px, with corners of `radius` (a fraction of the side). */
function variant(size: number, radius: number, source: string = svg): string {
  return source
    .replace('width="512" height="512"', `width="${size}" height="${size}"`)
    .replace('rx="0"', `rx="${Math.round(512 * radius)}"`);
}

const browser = await chromium.launch();
try {
  const page = await browser.newPage({ deviceScaleFactor: 1 });
  const render = async (size: number, radius: number, source: string = svg): Promise<Buffer> => {
    await page.setViewportSize({ width: size, height: size });
    await page.setContent(`<!doctype html><html><body style="margin:0">${variant(size, radius, source)}</body></html>`);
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
  const assets = "../drop/desktop/assets";
  for (const size of [16, 32, 48, 256]) writeFileSync(`${assets}/drop-${size}.png`, await render(size, 0.1875));
  for (const state of ["online", "offline", "paused", "stopped"]) {
    const tray = readFileSync(`icons/tray-${state}.svg`, "utf8");
    for (const size of [16, 32]) writeFileSync(`${assets}/tray-${state}-${size}.png`, await render(size, 0, tray));
  }
} finally {
  await browser.close();
}
