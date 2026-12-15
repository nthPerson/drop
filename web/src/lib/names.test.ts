import { byName, sameName } from "./names";

test("names sort ignoring case, then by their exact spelling", () => {
  const names = ["Zeta", "alpha", "beta", "Alpha", "lark-dev", "Lark-server"].map((name) => ({ name }));
  expect(names.sort(byName).map((d) => d.name)).toEqual(["Alpha", "alpha", "beta", "lark-dev", "Lark-server", "Zeta"]);
});

test("sameName folds ASCII case only, as the server's NOCASE does", () => {
  expect(sameName("ThinkPad", "thinkpad")).toBe(true);
  expect(sameName("thinkpad", "thinkpad-wsl")).toBe(false);
  expect(sameName("Ä", "ä")).toBe(false);
});
