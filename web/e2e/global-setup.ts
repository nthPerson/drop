import { mkdirSync } from "node:fs";
import { fileURLToPath } from "node:url";

/** Git cannot hold an empty folder, so the fixture folder's empty sub-folder is made here. */
export default function globalSetup(): void {
  mkdirSync(fileURLToPath(new URL("./fixtures/proj/empty", import.meta.url)), { recursive: true });
}
