import { isUlid } from "./ids";

test("a ULID is 26 Crockford base-32 characters, nothing else", () => {
  expect(isUlid("01JF8Z3Q4X5Y6Z7A8B9C0D1E2F")).toBe(true);
  for (const bad of [
    "../../devices",
    "01JF8Z3Q4X5Y6Z7A8B9C0D1E2", // 25
    "01JF8Z3Q4X5Y6Z7A8B9C0D1E2FF", // 27
    "01JF8Z3Q4X5Y6Z7A8B9C0D1E2I", // I, L, O and U are not in the alphabet
    "01jf8z3q4x5y6z7a8b9c0d1e2f",
    "01JF8Z3Q4X5Y6Z7A8B9C0D1E/F",
    "",
    null,
    42,
  ]) {
    expect(isUlid(bad)).toBe(false);
  }
});
