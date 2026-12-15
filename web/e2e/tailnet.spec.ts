import { expect, test, type APIRequestContext } from "@playwright/test";
import type { DeviceInfo, Item } from "../src/api/types";
import { claimAndComplete, claimAndFail, closeStreams, enrolMachine, holdStream, reportState } from "./agent";

// A test that fails while it holds a stream must not leave its machine online.
test.afterEach(() => closeStreams());

const ULID = /^[0-9A-HJKMNP-TV-Z]{26}$/;
const INBOX = { alias: "inbox", path: "/home/o/Drop", configured: "~/Drop" };

/** The device as W's `GET /devices` lists it, or undefined. */
async function listed(request: APIRequestContext, id: string): Promise<DeviceInfo | undefined> {
  const res = await request.get("/api/v1/devices");
  expect(res.ok()).toBe(true);
  return ((await res.json()) as { devices: DeviceInfo[] }).devices.find((d) => d.id === id);
}

test("a machine enrolled on listener T reports its state and holds its stream; W lists it online", async ({ request }) => {
  test.setTimeout(60_000); // going offline waits out the 15-second presence grace

  const { id, token } = await enrolMachine(request, "e2e-plumbing");
  expect(id).toMatch(ULID);
  expect(token).not.toBe("");
  expect(await listed(request, id)).toMatchObject({ name: "e2e-plumbing", kind: "machine", online: false, agent: null });

  expect(await reportState(token, [INBOX])).toEqual({ aliases_refused: [] });
  const close = await holdStream(token);
  await expect.poll(async () => (await listed(request, id))?.online).toBe(true);
  expect(await listed(request, id)).toMatchObject({
    name: "e2e-plumbing",
    kind: "machine",
    platform: "linux",
    online: true,
    agent: { version: "0.3.0", runs_as: "foreground", home: "/home/o", roots: [INBOX] },
  });

  await close();
  await expect.poll(async () => (await listed(request, id))?.online, { timeout: 30_000 }).toBe(false);
});

test("the claim helpers complete and fail deliveries made on W", async ({ request, baseURL }) => {
  // W sends items from a registered device.
  const browser = await request.post("/api/v1/devices", {
    headers: { Origin: baseURL as string },
    data: { name: "e2e-browser-tailnet", kind: "browser", platform: "Linux" },
  });
  expect(browser.status()).toBe(201);
  const headers = { Origin: baseURL as string, "X-Drop-Device": ((await browser.json()) as { id: string }).id };
  const { id, token } = await enrolMachine(request, "e2e-plumbing-claims");
  const send = async (text: string) => {
    const res = await request.post("/api/v1/items", {
      headers,
      data: { kind: "text", text, deliver: { to: id, mode: "folder", root: "inbox", sub: "" } },
    });
    expect(res.status()).toBe(201);
    const item = (await res.json()) as Item;
    expect(item.deliveries).toHaveLength(1);
    return item;
  };

  const first = await send("e2e-plumbing one");
  const delivered = await claimAndComplete(token, first.deliveries[0].id, {
    path: "/home/o/Drop",
    placed: ["note.txt"],
    renames: [],
  });
  expect(delivered).toMatchObject({ status: "delivered", result: { placed: ["note.txt"] } });

  const second = await send("e2e-plumbing two");
  const failed = await claimAndFail(token, second.deliveries[0].id, "denied", "Drop never writes there.");
  expect(failed).toMatchObject({ status: "failed", error: { code: "denied", message: "Drop never writes there." } });

  for (const item of [first, second]) {
    expect((await request.delete(`/api/v1/items/${item.id}`, { headers })).ok()).toBe(true);
  }
});
