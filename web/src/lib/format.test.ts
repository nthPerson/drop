import { expiryLabel, formatBytes, splitName } from "./format";
const now = new Date("2026-12-14T12:00:00Z");
test("expiry labels", () => {
  expect(expiryLabel(null, now)).toBeNull();
  expect(expiryLabel("2026-12-26T12:00:00Z", now)).toEqual({ text: "expires in 12 d", urgent: false });
  expect(expiryLabel("2026-12-16T12:00:00Z", now)).toEqual({ text: "expires in 2 d", urgent: true });
  expect(expiryLabel("2026-12-14T20:00:00Z", now)).toEqual({ text: "expires today", urgent: true });
});
test("bytes", () => { expect(formatBytes(0)).toBe("0 B"); expect(formatBytes(24117248)).toBe("23 MB"); });
test.each([["report.final.pdf", ["report.final", ".pdf"]], [".bashrc", [".bashrc", ""]],
  ["noext", ["noext", ""]], ["a.thisisnotanext", ["a.thisisnotanext", ""]]])("splitName %s", (n, want) => {
  expect(splitName(n)).toEqual(want);
});
