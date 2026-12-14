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
  const f = vi.fn(async (_url: string, _init: RequestInit) => new Response("{}", { status: 200 }));
  vi.stubGlobal("fetch", f);
  await api("/me");
  const [url, init] = f.mock.calls[0];
  expect(url).toBe("/api/v1/me");
  expect(init.redirect).toBe("manual");
  expect(new Headers(init.headers).get("X-Drop-Device")).toBe("D1");
});
test("a bodiless PUT sends an empty JSON object", async () => {
  const f = vi.fn(async (_url: string, _init: RequestInit) => new Response("{}", { status: 200 }));
  vi.stubGlobal("fetch", f);
  await api("/items/I1/pin", { method: "PUT" });
  const [, init] = f.mock.calls[0];
  expect(init.method).toBe("PUT");
  expect(init.body).toBe("{}");
  expect(new Headers(init.headers).get("Content-Type")).toBe("application/json");
});
test("a bodiless GET or DELETE sends no body and no content type", async () => {
  const f = vi.fn(async (_url: string, _init: RequestInit) => new Response(null, { status: 204 }));
  vi.stubGlobal("fetch", f);
  await api("/items/I1", { method: "DELETE" });
  await api("/items");
  for (const [, init] of f.mock.calls) {
    expect(init.body).toBeUndefined();
    expect(new Headers(init.headers).has("Content-Type")).toBe(false);
  }
});
test("a plain object body is sent as JSON", async () => {
  const f = vi.fn(async (_url: string, _init: RequestInit) => new Response("{}", { status: 201 }));
  vi.stubGlobal("fetch", f);
  await api("/devices", { method: "POST", body: { name: "iPhone", kind: "phone" } });
  const [, init] = f.mock.calls[0];
  expect(init.body).toBe('{"name":"iPhone","kind":"phone"}');
  expect(new Headers(init.headers).get("Content-Type")).toBe("application/json");
});
test("a Blob body passes through with the caller's content type", async () => {
  const f = vi.fn(async (_url: string, _init: RequestInit) => new Response('{"received":3}', { status: 200 }));
  vi.stubGlobal("fetch", f);
  const chunk = new Blob([new Uint8Array([1, 2, 3])]);
  await api("/uploads/U1?offset=0", {
    method: "PUT",
    body: chunk,
    headers: { "Content-Type": "application/octet-stream" },
  });
  const [, init] = f.mock.calls[0];
  expect(init.body).toBe(chunk);
  expect(new Headers(init.headers).get("Content-Type")).toBe("application/octet-stream");
});
