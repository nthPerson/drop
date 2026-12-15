import { expiryLabel, formatAgo, formatBytes, splitName } from "./format";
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
test.each([
  ["2026-12-14T12:00:00Z", "just now"],
  ["2026-12-14T11:59:01Z", "just now"],
  ["2026-12-14T12:00:30Z", "just now"], // a clock slightly ahead of this one
  ["2026-12-14T11:59:00Z", "1 minute ago"],
  ["2026-12-14T11:55:00Z", "5 minutes ago"],
  ["2026-12-14T11:00:01Z", "59 minutes ago"],
  ["2026-12-14T11:00:00Z", "1 hour ago"],
  ["2026-12-14T10:00:00Z", "2 hours ago"],
  ["2026-12-13T12:00:01Z", "23 hours ago"],
  ["2026-12-13T12:00:00Z", "1 day ago"],
  ["2026-12-11T12:00:00Z", "3 days ago"],
])("formatAgo %s", (iso, want) => {
  expect(formatAgo(iso, now)).toBe(want);
});
