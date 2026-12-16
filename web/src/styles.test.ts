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

test("receipts: each state's icon in its colour (UI §5.4), cancelled and expired muted", () => {
  const icon = (state: string) => ruleFor(css, `.receipt[data-state="${state}"] .receipt-icon`);
  expect(icon("progress")).toContain("color: var(--transferring)");
  expect(icon("queued")).toContain("color: var(--connecting)");
  expect(icon("delivered")).toContain("color: var(--completed)");
  expect(icon("notified")).toContain("color: var(--completed)");
  expect(icon("failed")).toContain("color: var(--failed)");
  expect(icon("cancelled")).toContain("color: var(--muted)");
  expect(icon("expired")).toContain("color: var(--muted)");
});

test("receipts: the words are muted, a failure's in the text colour, and never a status colour", () => {
  expect(ruleFor(css, ".receipt-text")).toContain("color: var(--muted)");
  expect(ruleFor(css, '.receipt[data-state="failed"] .receipt-text')).toContain("color: var(--text)");
  const status = /var\(--(online|offline|connecting|transferring|completed|failed)\)/;
  for (const m of css.matchAll(/([^{}]*\.receipt-(?:text|copy)[^{}]*){([^}]*)}/g)) expect(m[2]).not.toMatch(status);
});

test("a delivered line's copy button is a control without fill or outline, the line's words inside", () => {
  const copy = ruleFor(css, ".receipt-copy");
  expect(copy).toContain("min-height: var(--control-height)");
  expect(copy).toContain("background: transparent");
  expect(copy).toContain("border: 0");
  expect(ruleFor(css, ".receipt-copy:hover")).toContain("background: var(--selected)");
});

test("notices: on --surface above the list, a muted icon beside text-coloured words", () => {
  expect(ruleFor(css, ".notices")).toContain("position: sticky");
  expect(ruleFor(css, ".notice-list")).toContain("background: var(--surface)");
  expect(ruleFor(css, ".notice-icon")).toContain("color: var(--muted)");
  expect(ruleFor(css, ".notice-text")).toContain("color: var(--text)");
});

test("the in-progress ring may turn, but not for those who ask for no motion", () => {
  expect(ruleFor(css, '.receipt[data-state="progress"] .receipt-icon')).toMatch(/animation: receipt-turn /);
  const still = mediaBlocks("(prefers-reduced-motion: reduce)").join("\n");
  expect(still).toContain("animation: none !important");
});

test("a focused card never hides under the sticky notices: their height is capped and the feed scrolls past the cap", () => {
  // No style attributes (CSP): the notices' box is bounded in CSS, and the bound is the padding.
  const list = ruleFor(css, ".notice-list");
  expect(list).toContain("max-height: var(--notice-list-max)");
  expect(list).toContain("box-sizing: border-box");
  expect(ruleFor(css, ".notices")).toMatch(/padding: var\(--notices-pad\) /);
  expect(ruleFor(css, ".feed:has(> .notices)")).toContain(
    "scroll-padding-top: calc(var(--notices-pad) + var(--notice-list-max) + 8px)",
  );
  const feed = ruleFor(css, ".feed");
  expect(feed).toContain("--notices-pad: 12px");
  expect(feed).toMatch(/--notice-list-max: calc\(/);
});

test("renames: the count is a control at least the control height, the names text-coloured and wrapping", () => {
  const summary = ruleFor(css, ".receipt-renames > summary");
  expect(summary).toContain("min-height: var(--control-height)");
  expect(summary).toContain("color: var(--primary)");
  expect(ruleFor(css, ".receipt-renames > summary:hover")).toContain("background: var(--selected)");
  const name = ruleFor(css, ".rename");
  expect(name).toContain("overflow-wrap: anywhere");
  expect(name).toContain("color: var(--text)");
});

// ---- Task 13: drop targets, the composer's To: row and its picker ---------------------------

test("a machine row in the drop-target state: --selected fill and a dashed --primary outline", () => {
  // UI §5.1: "Drop target: --selected fill and a dashed --primary outline".
  const target = ruleFor(css, ".machine-row.drop-target");
  expect(target).toContain("background: var(--selected)");
  expect(target).toMatch(/outline: 2px dashed var\(--primary\)/);
  expect(mediaBlocks("(forced-colors: active)").join("\n")).toMatch(/\.machine-row\.drop-target[^{]*{[^}]*outline-color: Highlight/);
});

test("on a drop-target row the presence dot keeps its --surface ring and interior, as on a selected row", () => {
  // The fill is --selected, where --offline is 2.99:1: the dot's own ring and interior (Task 11b)
  // must reach it unchanged. Nothing may restyle a dot inside a drop target or a filled row.
  expect(ruleFor(css, ".dot")).toContain("box-shadow: 0 0 0 3px var(--surface)");
  expect(ruleFor(css, ".dot-offline")).toContain("background: var(--surface)");
  expect(css).not.toMatch(/\.(drop-target|nav-row|machine-row)[^{,]*\s\.dot/);
  expect(ruleFor(css, ".machine-row.drop-target")).not.toContain("box-shadow");
});

test("the hint under the machines is muted words, no status colour", () => {
  const hint = ruleFor(css, ".drop-hint");
  expect(hint).toContain("font-size");
  expect(hint).not.toMatch(/var\(--(online|offline|connecting|transferring|completed|failed)\)/);
});

test("on desktop the file drop strip leaves the sidebar's machines visible", () => {
  const wide = mediaBlocks("(min-width: 900px)").join("\n");
  expect(ruleFor(wide, ".drop-overlay")).toContain("left: 264px");
});

test("the composer's picker opens above its button and fits under the window's top whatever the text field's height", () => {
  // The To: row sits right above the text field, which grows to 30vh; below that the composer has
  // 12 px of padding, and the popover keeps 6 px from the button: 70dvh - 90px always fits.
  const above = ruleFor(css, ".picker-above");
  expect(above).toContain("max-height: min(440px, calc(70dvh - 90px))");
  expect(ruleFor(css, ".composer-text")).toContain("max-height: 30vh");
  expect(ruleFor(css, ".composer-to")).toContain("position: relative");
});

test("a busy or empty Send (aria-disabled) looks disabled and takes no hover fill", () => {
  expect(css).toMatch(/\.primary-btn\[aria-disabled="true"\][^{]*{[^}]*background: var\(--border\)/);
  expect(css).toMatch(/\.primary-btn:hover:enabled:not\(\[aria-disabled="true"\]\)/);
  expect(css).not.toMatch(/\.primary-btn:hover:enabled\s*[,{]/);
});

// ---- Task 13, fix round 1 -------------------------------------------------------------------

test("the composer's 'no longer available' line is always there (so it is announced) and takes no room when empty", () => {
  // `.composer` is a column with an 8px gap: the empty line gives that gap back.
  expect(ruleFor(css, ".composer")).toContain("gap: 8px");
  expect(ruleFor(css, ".to-gone")).toContain("margin: 0");
  expect(ruleFor(css, ".to-gone:empty")).toContain("margin-bottom: -8px");
  expect(css).not.toMatch(/\.to-gone[^{]*{[^}]*display: none/);
});

test("what a card drop became sits under the machines as the failure does, its line taking no room when empty", () => {
  expect(css).toMatch(/\.drop-failure,\s*\.drop-sent\s*{[^}]*margin-top: 6px/);
  const line = ruleFor(css, ".drop-sent-text");
  expect(line).toContain("margin: 0");
  expect(line).toContain("font-size: 13px");
  expect(line).not.toMatch(/var\(--(online|offline|connecting|transferring|completed|failed)\)/);
});

// ---- Task 14: for this device, unread ----------------------------------------------------------

/** WCAG 2 contrast ratio of two `#RRGGBB` colours. */
function contrast(a: string, b: string): number {
  const lum = (hex: string) => {
    const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
    const lin = (c: number) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
  };
  const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

test("a card for this device: a --primary edge, and while unread a 3 px --primary ring", () => {
  expect(ruleFor(css, ".card-for-me")).toContain("border-color: var(--primary)");
  expect(ruleFor(css, ".card-unread")).toContain("box-shadow: 0 0 0 3px var(--primary)");
});

test('the "for this device" label: --selected fill, --text words; the unread dot a --primary disc', () => {
  const label = ruleFor(css, ".for-me-label");
  expect(label).toContain("background: var(--selected)");
  expect(label).toContain("color: var(--text)");
  const dot = ruleFor(css, ".unread-dot");
  expect(dot).toContain("background: var(--primary)");
  expect(dot).toContain("border-radius: 50%");
});

test.each([
  ["light", LIGHT],
  ["dark", DARK],
])("for this device reads in the %s theme: the label's words 4.5:1, the dot and the edge 3:1", (_theme, p) => {
  // The label's words on its fill.
  expect(contrast(p.text, p.selected)).toBeGreaterThanOrEqual(4.5);
  // The dot, on either card colour.
  expect(contrast(p.primary, p.received)).toBeGreaterThanOrEqual(3);
  expect(contrast(p.primary, p.sent)).toBeGreaterThanOrEqual(3);
  // The edge, between the ring (or the canvas, once seen) and the card.
  for (const next of [p.selected, p.canvas, p.received, p.sent]) expect(contrast(p.primary, next)).toBeGreaterThanOrEqual(3);
  // The Feed row's count: muted figures on the sidebar, or on the current row's fill.
  expect(contrast(p.muted, p.surface)).toBeGreaterThanOrEqual(4.5);
  expect(contrast(p.muted, p.selected)).toBeGreaterThanOrEqual(4.5);
});

test.each([
  ["light", LIGHT],
  ["dark", DARK],
])("the unread ring (--primary, owner decision 2026-12-15) reaches 3:1 in the %s theme", (_theme, p) => {
  // It sits on the canvas outside the card and meets the card's own colour at its edge.
  for (const next of [p.canvas, p.received, p.sent]) expect(contrast(p.primary, next)).toBeGreaterThanOrEqual(3);
});

test("a focused control in an unread card keeps a focus ring of its own, apart from the card's ring", () => {
  // The focus ring is drawn outside the control (offset), inside the card's padding; the card itself
  // takes no focus style, so the two --primary rings never touch or merge.
  const focus = ruleFor(css, ":focus-visible");
  expect(focus).toContain("outline: 2px solid var(--primary)");
  expect(focus).toContain("outline-offset: 2px");
  expect(css).not.toMatch(/\.card(-unread|-for-me)?[^{,]*:focus/);
  // Room for the offset and the outline (4 px) inside every edge: the closest control, the pin
  // (margin-right: -8px), ends 6 px inside the card's right edge.
  expect(ruleFor(css, ".card")).toMatch(/padding: 10px 14px 8px/);
  expect(ruleFor(css, ".card-head .pin")).toContain("margin-right: -8px");
});

test("nothing about unread moves: no transition or animation on the ring, the dot or the label", () => {
  for (const sel of [".card-for-me", ".card-unread", ".unread-dot", ".for-me-label"]) {
    expect(ruleFor(css, sel)).not.toMatch(/transition|animation/);
  }
  expect(css).not.toMatch(/\.(card-unread|unread-dot|card-for-me|for-me-label)[^{]*{[^}]*(transition|animation)/);
});

test("forced colours: the dot and the label keep a system-coloured mark", () => {
  const forced = mediaBlocks("(forced-colors: active)").join("\n");
  expect(ruleFor(forced, ".unread-dot")).toContain("background: CanvasText");
  expect(ruleFor(forced, ".for-me-label")).toContain("border: 1px solid CanvasText");
});

test("the Feed row's unread count is the same muted figures as the Pinned count", () => {
  const count = ruleFor(css, ".nav-count");
  expect(count).toContain("color: var(--muted)");
  expect(count).toContain("margin-left: auto");
});

// ---- M4: the phone -----------------------------------------------------------------------------

test("no_hover_rule_changes_display_visibility_or_opacity", () => {
  // UI §9, M4: nothing needs a hover. A touch screen has none, so a hover may tint a control but
  // never show, hide or fade one in.
  const hovers = [...css.matchAll(/([^{}]*:hover[^{}]*){([^}]*)}/g)];
  expect(hovers.length).toBeGreaterThan(5); // the scan found the hover rules
  for (const [, selector, body] of hovers) {
    expect({ selector: selector.trim(), body }).not.toEqual(
      expect.objectContaining({ body: expect.stringMatching(/(^|[;\s])(display|visibility|opacity)\s*:/) }),
    );
  }
});

test("a notification choice's checkbox covers its whole row, at least the control height, and draws its box beside the words", () => {
  const row = block(/\n\.push-pref \{([^}]*)\}/);
  expect(row).toContain("min-height: var(--control-height)");
  expect(row).toContain("position: relative");
  const input = block(/\n\.push-pref input \{([^}]*)\}/);
  for (const rule of ["position: absolute", "inset: 0", "width: 100%", "height: 100%", "opacity: 0"]) expect(input).toContain(rule);
  expect(input).not.toMatch(/(^|[^-])(width|height): \d+px/);
  expect(block(/\.push-pref input:checked \+ \.push-pref-box \{([^}]*)\}/)).toContain("background: var(--primary)");
  expect(block(/\.push-pref input:focus-visible \+ \.push-pref-box \{([^}]*)\}/)).toContain("outline: 2px solid var(--primary)");
});
