const MAX_SIDE = 512;
const QUALITY = 0.8;

/** The image's size from its header, read by an `<img>` that is never painted (so never decoded). */
async function naturalSize(file: File): Promise<{ width: number; height: number }> {
  const url = URL.createObjectURL(file);
  try {
    const img = new Image();
    await new Promise<void>((ok, fail) => {
      img.onload = () => ok();
      img.onerror = () => fail(new Error("The image cannot be read."));
      img.src = url;
    });
    return { width: img.naturalWidth, height: img.naturalHeight };
  } finally {
    URL.revokeObjectURL(url);
  }
}

/**
 * A WebP preview of an image, at most 512 px on its longest side, made in the browser (the server
 * never decodes media). The image is decoded straight to that size, so a full-resolution bitmap is
 * never held. `null` for non-images and on any failure, including a browser whose canvas cannot
 * encode WebP — the feed then falls back to the file itself or an icon.
 */
export async function makeThumbnail(file: File): Promise<Blob | null> {
  if (!file.type.startsWith("image/")) return null;
  let bitmap: ImageBitmap | null = null;
  try {
    const { width, height } = await naturalSize(file);
    if (!width || !height) return null;
    const scale = Math.min(1, MAX_SIDE / Math.max(width, height));
    const w = Math.max(1, Math.round(width * scale));
    const h = Math.max(1, Math.round(height * scale));
    bitmap = await createImageBitmap(file, { resizeWidth: w, resizeHeight: h, resizeQuality: "high" });
    const canvas = document.createElement("canvas");
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext("2d");
    if (!ctx) return null;
    // Drawn at the target size, in case a browser ignored the resize options.
    ctx.drawImage(bitmap, 0, 0, w, h);
    const blob = await new Promise<Blob | null>((ok) => canvas.toBlob(ok, "image/webp", QUALITY));
    // A canvas that cannot encode WebP silently returns PNG instead.
    return blob && blob.type === "image/webp" ? blob : null;
  } catch {
    return null;
  } finally {
    bitmap?.close();
  }
}
