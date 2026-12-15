import { SignedOutError } from "../api/client";
import { makeItem } from "../test/factories";
import { canShareFiles, fetchAsFile } from "./shareFile";

const ENTRY = { idx: 0, path: "scans/report.pdf", type: "file" as const, size: 3, mime: "application/pdf", has_thumb: false };
const ITEM = makeItem({ id: "01JF0000000000000000ITEM01", kind: "file", file_count: 1, total_bytes: 3, entries: [ENTRY] });

afterEach(() => {
  vi.unstubAllGlobals();
  delete (navigator as { share?: unknown }).share;
  delete (navigator as { canShare?: unknown }).canShare;
});

const offer = (canShare: (data: ShareData) => boolean) => {
  Object.defineProperty(navigator, "share", { configurable: true, value: vi.fn() });
  Object.defineProperty(navigator, "canShare", { configurable: true, value: vi.fn(canShare) });
};

test("files can be shared only where the browser says it can share a file", () => {
  expect(canShareFiles()).toBe(false);
  offer((data) => (data.files?.length ?? 0) > 0);
  expect(canShareFiles()).toBe(true);
  offer(() => false);
  expect(canShareFiles()).toBe(false);
  offer(() => {
    throw new TypeError("no");
  });
  expect(canShareFiles()).toBe(false);
});

test("the file is fetched as a download and named as it was sent, with its type", async () => {
  const f = vi.fn(async (_url: string, _init?: RequestInit) => new Response("abc", { status: 200 }));
  vi.stubGlobal("fetch", f);
  const file = await fetchAsFile(ITEM, ENTRY);
  expect(f.mock.calls[0][0]).toBe(`/api/v1/items/${ITEM.id}/files/0?download=1`);
  expect(file.name).toBe("report.pdf");
  expect(file.type).toBe("application/pdf");
  expect(await file.text()).toBe("abc");
});

test("a refused or redirected fetch is an error, never an empty file", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response("gone", { status: 404 })));
  await expect(fetchAsFile(ITEM, ENTRY)).rejects.toThrow();
  vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 401 })));
  await expect(fetchAsFile(ITEM, ENTRY)).rejects.toBeInstanceOf(SignedOutError);
});
