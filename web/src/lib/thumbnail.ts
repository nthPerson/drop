const MAX_SIDE = 512;
const QUALITY = 0.8;

/**
 * A WebP preview of an image, at most 512 px on its longest side, made in the browser (the server
 * never decodes media). `null` for non-images and on any failure, including a browser whose canvas
 * cannot encode WebP — the feed then falls back to the file itself or an icon.
 */
export async function makeThumbnail(file: File): Promise<Blob | null> {
  if (!file.type.startsWith("image/")) return null;
  let bitmap: ImageBitmap | null = null;
  try {
    bitmap = await createImageBitmap(file);
    const scale = Math.min(1, MAX_SIDE / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const ctx = canvas.getContext("2d");
    if (!ctx) return null;
    ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise<Blob | null>((ok) => canvas.toBlob(ok, "image/webp", QUALITY));
    // A canvas that cannot encode WebP silently returns PNG instead.
    return blob && blob.type === "image/webp" ? blob : null;
  } catch {
    return null;
  } finally {
    bitmap?.close();
  }
}
