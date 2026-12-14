/** A file picked, pasted or dropped, with the relative path it is sent under (`/`-separated). */
export interface PendingEntry {
  path: string;
  file: File;
}

/** Picked or pasted files; a folder picker's files keep their `webkitRelativePath`. */
export function entriesFromFileList(files: ArrayLike<File>): PendingEntry[] {
  return Array.from(files, (file) => ({ path: file.webkitRelativePath || file.name, file }));
}

const fileOf = (entry: FileSystemFileEntry) => new Promise<File>((ok, fail) => entry.file(ok, fail));

/** All children of a directory: `readEntries` hands them out in batches until one comes back empty. */
async function childrenOf(dir: FileSystemDirectoryEntry): Promise<FileSystemEntry[]> {
  const reader = dir.createReader();
  const all: FileSystemEntry[] = [];
  for (;;) {
    const batch = await new Promise<FileSystemEntry[]>((ok, fail) => reader.readEntries(ok, fail));
    if (batch.length === 0) return all;
    all.push(...batch);
  }
}

async function walk(entry: FileSystemEntry, path: string, out: { entries: PendingEntry[]; emptyDirs: string[] }) {
  if (entry.isFile) {
    out.entries.push({ path, file: await fileOf(entry as FileSystemFileEntry) });
    return;
  }
  if (!entry.isDirectory) return;
  const children = await childrenOf(entry as FileSystemDirectoryEntry);
  if (children.length === 0) out.emptyDirs.push(path);
  for (const child of children) await walk(child, `${path}/${child.name}`, out);
}

/**
 * The files of a drop, walking dropped folders; a dropped folder's name is the first path segment.
 * Entries are taken from the list synchronously, because it is emptied once the drop event ends.
 */
export async function entriesFromDataTransfer(
  items: DataTransferItemList,
): Promise<{ entries: PendingEntry[]; emptyDirs: string[] }> {
  const roots: (FileSystemEntry | File)[] = [];
  for (const item of Array.from(items)) {
    if (item.kind !== "file") continue;
    const entry = item.webkitGetAsEntry?.();
    const root = entry ?? item.getAsFile();
    if (root) roots.push(root);
  }
  const out = { entries: [] as PendingEntry[], emptyDirs: [] as string[] };
  for (const root of roots) {
    if (root instanceof File) out.entries.push({ path: root.name, file: root });
    else await walk(root, root.name, out);
  }
  return out;
}

/** One loose file, several loose files, or a folder (any path with a `/`, or an empty folder). */
export function kindFor(entries: PendingEntry[], emptyDirs: string[]): "file" | "files" | "dir" {
  if (emptyDirs.length > 0 || entries.some((x) => x.path.includes("/"))) return "dir";
  return entries.length === 1 ? "file" : "files";
}
