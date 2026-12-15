/** A file picked, pasted or dropped, with the relative path it is sent under (`/`-separated). */
export interface PendingEntry {
  path: string;
  file: File;
}

/** Folders never sent, wherever they are in a selection (spec §5.4): a sent folder leaves them out. */
const SKIPPED_FOLDERS = new Set([".git", ".hg", "node_modules", ".venv", "__pycache__"]);
/** Files never sent: operating-system litter. */
const SKIPPED_FILES = new Set([".DS_Store", "Thumbs.db"]);

/** Whether a folder (`isDir`) or a file with this name is left out of a send. */
function isSkipped(name: string, isDir: boolean): boolean {
  return SKIPPED_FOLDERS.has(name) || (!isDir && SKIPPED_FILES.has(name));
}

/**
 * Leaves out entries under a skipped folder and skipped files. `skipped` names each left-out folder
 * (once) and file, in order of first appearance.
 */
export function skipDefaults(entries: PendingEntry[]): { entries: PendingEntry[]; skipped: string[] } {
  const kept: PendingEntry[] = [];
  const skipped = new Set<string>();
  for (const entry of entries) {
    const segments = entry.path.split("/");
    const at = segments.findIndex((name, i) => isSkipped(name, i < segments.length - 1));
    if (at < 0) kept.push(entry);
    else skipped.add(segments.slice(0, at + 1).join("/"));
  }
  return { entries: kept, skipped: [...skipped] };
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

interface Walked {
  entries: PendingEntry[];
  emptyDirs: string[];
  /** What the skip list left out, without walking into it. */
  skipped: string[];
}

async function walk(entry: FileSystemEntry, path: string, out: Walked) {
  if (isSkipped(entry.name, entry.isDirectory)) {
    out.skipped.push(path);
    return;
  }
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
export async function entriesFromDataTransfer(items: DataTransferItemList): Promise<Walked> {
  const roots: (FileSystemEntry | File)[] = [];
  for (const item of Array.from(items)) {
    if (item.kind !== "file") continue;
    const entry = item.webkitGetAsEntry?.();
    const root = entry ?? item.getAsFile();
    if (root) roots.push(root);
  }
  const out: Walked = { entries: [], emptyDirs: [], skipped: [] };
  for (const root of roots) {
    if (root instanceof File) {
      if (isSkipped(root.name, false)) out.skipped.push(root.name);
      else out.entries.push({ path: root.name, file: root });
    } else {
      await walk(root, root.name, out);
    }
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
  /** What the skip list left out of this group. */
  skipped: string[];
}

/**
 * Splits a selection into items the server accepts: a `dir` item must hold exactly one top-level
 * folder, and `file`/`files` items only loose files. Gives one `dir` group per top-level folder
 * (in order of first appearance, with its own entries and empty folders), then the loose
 * top-level files together as one `file` or `files` group.
 */
export function groupSelection(entries: PendingEntry[], emptyDirs: string[], skipped: string[] = []): SelectionGroup[] {
  type Group = Omit<SelectionGroup, "kind">;
  const folders = new Map<string, Group>();
  const folder = (path: string) => {
    const top = path.split("/")[0];
    let group = folders.get(top);
    if (!group) {
      group = { entries: [], emptyDirs: [], skipped: [] };
      folders.set(top, group);
    }
    return group;
  };
  const loose: Group = { entries: [], emptyDirs: [], skipped: [] };
  for (const entry of entries) {
    if (entry.path.includes("/")) folder(entry.path).entries.push(entry);
    else loose.entries.push(entry);
  }
  for (const dir of emptyDirs) folder(dir).emptyDirs.push(dir);
  for (const path of skipped) (path.includes("/") ? folder(path) : loose).skipped.push(path);

  const out: SelectionGroup[] = [...folders.values()].map((g) => ({ kind: "dir", ...g }));
  if (loose.entries.length > 0 || loose.skipped.length > 0) out.push({ kind: kindFor(loose.entries, []), ...loose });
  return out;
}

/** The manifest rules of `drop/common/paths.py`, as `GET /me` gives them. */
export interface PathRules {
  max_manifest_entries: number;
  max_path_depth: number;
  max_segment_bytes: number;
}

// The characters the server refuses in a path: C0 controls and DEL, and bidi overrides/isolates.
const CONTROL = /[\u0000-\u001f\u007f]/;
const BIDI = /[\u202a-\u202e\u2066-\u2069]/;
const UNSAFE = /[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]/g;
const DRIVE = /^[A-Za-z]:$/;
const utf8 = new TextEncoder();

/** A path as it is safe to show: the characters the server refuses are spelled out as `\uXXXX`. */
export function displayPath(path: string): string {
  return path.replace(UNSAFE, (c) => `\\u${c.charCodeAt(0).toString(16).toUpperCase().padStart(4, "0")}`);
}

/** Why the server would refuse this path, in the order `normalize_rel_path` checks, or null. */
function pathProblem(raw: string, rules: PathRules): string | null {
  const path = raw.normalize("NFC");
  if (!path) return "it is empty";
  if (path.startsWith("/")) return "it is an absolute path";
  if (path.includes("\\")) return "a name contains a backslash";
  if (CONTROL.test(path)) return "a name contains a control character";
  if (BIDI.test(path)) return "a name contains a text-direction character";
  const segments = path.split("/");
  if (segments.includes("")) return "it has an empty name";
  if (segments.some((s) => s === "." || s === "..")) return `a folder is named "." or ".."`;
  if (DRIVE.test(segments[0])) return "it starts with a drive letter";
  if (segments.some((s) => utf8.encode(s).length > rules.max_segment_bytes)) {
    return `a name is longer than ${rules.max_segment_bytes} bytes`;
  }
  if (segments.length > rules.max_path_depth) return `it is more than ${rules.max_path_depth} levels deep`;
  return null;
}

/**
 * Why the server would refuse this group's item, naming the first offending path, or null. Checks
 * what the browser can before any byte is uploaded: the entry count and each path's rules.
 */
export function checkGroup(group: SelectionGroup, rules: PathRules): string | null {
  const count = group.entries.length + group.emptyDirs.length;
  if (count > rules.max_manifest_entries) {
    const top = (group.entries[0]?.path ?? group.emptyDirs[0]).split("/")[0];
    const what = group.kind === "dir" ? `"${displayPath(top)}" holds ${count} files and folders` : `That's ${count} files`;
    return `${what}; the server takes at most ${rules.max_manifest_entries} in one item.`;
  }
  for (const path of [...group.entries.map((x) => x.path), ...group.emptyDirs]) {
    const problem = pathProblem(path, rules);
    if (problem) return `Can't send "${displayPath(path)}": ${problem}.`;
  }
  return null;
}
