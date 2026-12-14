import { makeThumbnail } from "./thumbnail";

/** An `Image` that "loads" any URL at the given natural size. */
function stubImage(width: number, height: number) {
  vi.stubGlobal(
    "Image",
    class {
      naturalWidth = width;
      naturalHeight = height;
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      set src(_url: string) {
        setTimeout(() => this.onload?.());
      }
    },
  );
}

function stubCanvas() {
  const drawn: number[][] = [];
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
    drawImage: (_img: unknown, ...args: number[]) => drawn.push(args),
  } as unknown as RenderingContext);
  vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation((cb, type) =>
    cb(new Blob(["x"], { type: type ?? "image/png" })),
  );
  return drawn;
}

beforeEach(() => {
  // jsdom has no object URLs; this file runs in its own environment.
  Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => {} });
});

afterEach(() => {
  vi.restoreAllMocks();
});

test("decodes straight to at most 512 px on the longest side", async () => {
  stubImage(3000, 4000);
  const drawn = stubCanvas();
  const close = vi.fn();
  const createImageBitmap = vi.fn(async () => ({ width: 384, height: 512, close }));
  vi.stubGlobal("createImageBitmap", createImageBitmap);

  const thumb = await makeThumbnail(new File(["x"], "p.jpg", { type: "image/jpeg" }));

  expect(createImageBitmap).toHaveBeenCalledWith(expect.any(File), {
    resizeWidth: 384,
    resizeHeight: 512,
    resizeQuality: "high",
  });
  expect(drawn).toEqual([[0, 0, 384, 512]]);
  expect(thumb?.type).toBe("image/webp");
  expect(close).toHaveBeenCalled();
});

test("never scales a small image up", async () => {
  stubImage(200, 100);
  stubCanvas();
  const createImageBitmap = vi.fn(async () => ({ width: 200, height: 100, close: () => {} }));
  vi.stubGlobal("createImageBitmap", createImageBitmap);
  await makeThumbnail(new File(["x"], "s.png", { type: "image/png" }));
  expect(createImageBitmap).toHaveBeenCalledWith(expect.any(File), {
    resizeWidth: 200,
    resizeHeight: 100,
    resizeQuality: "high",
  });
});

test("null for non-images and when the canvas cannot make WebP", async () => {
  expect(await makeThumbnail(new File(["x"], "a.txt", { type: "text/plain" }))).toBeNull();
  stubImage(10, 10);
  stubCanvas();
  vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation((cb) => cb(new Blob(["x"], { type: "image/png" })));
  vi.stubGlobal("createImageBitmap", vi.fn(async () => ({ width: 10, height: 10, close: () => {} })));
  expect(await makeThumbnail(new File(["x"], "a.png", { type: "image/png" }))).toBeNull();
});
