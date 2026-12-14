import { api, SignedOutError } from "./client";
test("401 becomes SignedOutError", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 401 })));
  await expect(api("/me")).rejects.toBeInstanceOf(SignedOutError);
});
test("opaque redirect becomes SignedOutError", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => ({ type: "opaqueredirect", status: 0, ok: false })));
  await expect(api("/me")).rejects.toBeInstanceOf(SignedOutError);
});
test("sends device header and manual redirect", async () => {
  localStorage.setItem("drop.device", "D1");
  const f = vi.fn(async () => new Response("{}", { status: 200 }));
  vi.stubGlobal("fetch", f);
  await api("/me");
  const [url, init] = f.mock.calls[0];
  expect(url).toBe("/api/v1/me");
  expect(init.redirect).toBe("manual");
  expect(new Headers(init.headers).get("X-Drop-Device")).toBe("D1");
});
