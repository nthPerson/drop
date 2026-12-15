import css from "./styles.css?raw";
const LIGHT = { canvas: "#F3F6FA", surface: "#FFFFFF", primary: "#426990", "primary-hover": "#345574",
  "on-primary": "#FFFFFF", sent: "#DCEBFA", received: "#FFFFFF", selected: "#E5EFF9", border: "#D6DFE9",
  text: "#202B38", muted: "#505968", online: "#42865B", offline: "#828A96", connecting: "#A47A29",
  transferring: "#4779AA", completed: "#36805B", failed: "#B45353" };
const DARK = { canvas: "#18212B", surface: "#202C38", primary: "#B8D8F5", "primary-hover": "#D0E6FA",
  "on-primary": "#18212B", sent: "#283F58", received: "#303D4A", selected: "#263B50", border: "#394957",
  text: "#EAF1F8", muted: "#B3C2D1", online: "#89C99C", offline: "#929BA8", connecting: "#E0BD77",
  transferring: "#91BDE8", completed: "#83CBA6", failed: "#E99A9A" };
const block = (re: RegExp) => css.match(re)?.[1] ?? "";
test("every Harbor Blue role has its light and dark value", () => {
  const root = block(/:root\s*{([^}]*)}/);
  const dark = block(/prefers-color-scheme:\s*dark\)\s*{\s*:root\s*{([^}]*)}/);
  for (const [k, v] of Object.entries(LIGHT)) expect(root.toUpperCase()).toContain(`--${k}: ${v}`.toUpperCase());
  for (const [k, v] of Object.entries(DARK)) expect(dark.toUpperCase()).toContain(`--${k}: ${v}`.toUpperCase());
  expect(root).toContain("color-scheme: light dark");
});
test("M0's property names are gone", () => {
  for (const old of ["--bg:", "--surface-2", "--accent", "--amber", "--danger", "--pin:"]) expect(css).not.toContain(old);
});

/** The body of each `@media (<query>)` block, braces balanced. */
function mediaBlocks(query: string): string[] {
  const blocks: string[] = [];
  const head = `@media ${query} {`;
  for (let at = css.indexOf(head); at !== -1; at = css.indexOf(head, at + 1)) {
    let depth = 0;
    const start = at + head.length;
    for (let i = start - 1; i < css.length; i++) {
      if (css[i] === "{") depth++;
      else if (css[i] === "}" && --depth === 0) {
        blocks.push(css.slice(start, i));
        break;
      }
    }
  }
  return blocks;
}
const ruleFor = (text: string, selector: string) => {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return text.match(new RegExp(`(?:^|[},\\s])${escaped}\\s*(?:,[^{]*)?{([^}]*)}`, "m"))?.[1] ?? "";
};

test("an empty status region stays in the layout, so what it says next is announced", () => {
  // display: none takes a live region out of the accessibility tree; filling it then is read
  // out unreliably (VoiceOver above all). Visually hidden keeps it there.
  const empty = ruleFor(css, ".settings-note:empty");
  expect(empty).not.toMatch(/display:\s*none/);
  expect(empty).toContain("position: absolute");
  expect(empty).toContain("clip-path: inset(50%)");
});

test("on the phone, file-tree rows are at least the control height", () => {
  const phone = mediaBlocks("(max-width: 899.98px)").join("\n");
  expect(ruleFor(phone, ".tree-file a")).toContain("min-height: var(--control-height)");
  expect(ruleFor(phone, ".tree-dir")).toContain("min-height: var(--control-height)");
});

test("presence: the online dot is filled, the offline one a hollow ring, in the presence colours", () => {
  const online = ruleFor(css, ".dot-online");
  const offline = ruleFor(css, ".dot-offline");
  expect(online).toContain("background: var(--online)");
  expect(offline).toContain("border: 2px solid var(--offline)");
  // A surface interior: a transparent one lets a row's --selected fill meet the ring's inner edge.
  expect(offline).toContain("background: var(--surface)");
  expect(ruleFor(css, ".dot")).toContain("border-radius: 50%");
});

test("a presence dot keeps a --surface ring, so it never sits on a selected or hovered row's fill", () => {
  // UI §5.1: dots on --surface only; --offline on --selected is 2.99:1.
  expect(ruleFor(css, ".dot")).toContain("box-shadow: 0 0 0 3px var(--surface)");
});

test("the picker is --surface and its machine rows never take a fill, so their dots stay on --surface", () => {
  // UI §5.1: presence dots on --surface only. The popover can open over a --sent card; the sheet
  // is a .bottom-sheet. Hover and the current choice fill the chips, never the row with the dot.
  expect(ruleFor(css, ".picker-popover")).toContain("background: var(--surface)");
  expect(ruleFor(css, ".bottom-sheet")).toContain("background: var(--surface)");
  expect(ruleFor(css, ".picker-row")).not.toContain("background");
  expect(ruleFor(css, ".picker-machine")).not.toContain("background");
  expect(css).not.toMatch(/\.picker-(row|machine)[^{]*(:hover|:focus|\[aria-)/);
});

test("picker chips: muted outline and text label; the current one primary with on-primary", () => {
  const chip = ruleFor(css, ".choice");
  expect(chip).toContain("border: 1px solid var(--muted)");
  expect(chip).toContain("color: var(--text)");
  expect(chip).toContain("min-height: var(--control-height)");
  const current = ruleFor(css, '.choice[aria-current="true"]');
  expect(current).toContain("background: var(--primary)");
  expect(current).toContain("color: var(--on-primary)");
});

test("a busy secondary action (aria-disabled) looks disabled and takes no hover fill", () => {
  const busy = ruleFor(css, '.text-btn[aria-disabled="true"]');
  expect(busy).toContain("background: var(--border)");
  expect(busy).toContain("color: var(--muted)");
  expect(css).toMatch(/\.text-btn:hover:enabled:not\(\[aria-disabled="true"\]\)/);
});
