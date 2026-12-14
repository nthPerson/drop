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

/**
 * The kind of one group from `groupSelection`: one loose file, several loose files, or a folder
 * (any path with a `/`, or an empty folder).
 */
export function kindFor(entries: PendingEntry[], emptyDirs: string[]): "file" | "files" | "dir" {
  if (emptyDirs.length > 0 || entries.some((x) => x.path.includes("/"))) return "dir";
  return entries.length === 1 ? "file" : "files";
}

export interface SelectionGroup {
  kind: "file" | "files" | "dir";
  entries: PendingEntry[];
  emptyDirs: string[];
}

/**
 * Splits a selection into items the server accepts: a `dir` item must hold exactly one top-level
 * folder, and `file`/`files` items only loose files. Gives one `dir` group per top-level folder
 * (in order of first appearance, with its own entries and empty folders), then the loose
 * top-level files together as one `file` or `files` group.
 */
export function groupSelection(entries: PendingEntry[], emptyDirs: string[]): SelectionGroup[] {
  const folders = new Map<string, { entries: PendingEntry[]; emptyDirs: string[] }>();
  const folder = (path: string) => {
    const top = path.split("/")[0];
    let group = folders.get(top);
    if (!group) {
      group = { entries: [], emptyDirs: [] };
      folders.set(top, group);
    }
    return group;
  };
  const loose: PendingEntry[] = [];
  for (const entry of entries) {
    if (entry.path.includes("/")) folder(entry.path).entries.push(entry);
    else loose.push(entry);
  }
  for (const dir of emptyDirs) folder(dir).emptyDirs.push(dir);

  const groups = [...folders.values()];
  if (loose.length > 0) groups.push({ entries: loose, emptyDirs: [] });
  return groups.map((g) => ({ kind: kindFor(g.entries, g.emptyDirs), ...g }));
}
