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
