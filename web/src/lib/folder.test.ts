import { entriesFromDataTransfer, entriesFromFileList, groupSelection, kindFor, type PendingEntry } from "./folder";

const e = (path: string): PendingEntry => ({ path, file: new File(["x"], path.split("/").pop() as string) });

/** A `FileList` as a folder picker produces it: each file carries its `webkitRelativePath`. */
function fileList(files: [path: string, content: string][]): FileList {
  const list = files.map(([path, content]) => {
    const file = new File([content], path.split("/").pop() as string);
    Object.defineProperty(file, "webkitRelativePath", { value: path });
    return file;
  });
  return Object.assign(list, { item: (i: number) => list[i] ?? null }) as unknown as FileList;
}

test("kindFor", () => {
  expect(kindFor([e("a.txt")], [])).toBe("file");
  expect(kindFor([e("a.txt"), e("b.txt")], [])).toBe("files");
  expect(kindFor([e("p/a.txt")], [])).toBe("dir");
  expect(kindFor([], ["p/empty"])).toBe("dir");
});
test("entriesFromFileList keeps relative paths", () => {
  expect(entriesFromFileList(fileList([["proj/src/a.ts", "x"]]))[0].path).toBe("proj/src/a.ts");
});

describe("groupSelection splits a selection into items the server accepts", () => {
  const paths = (groups: ReturnType<typeof groupSelection>) =>
    groups.map((g) => ({ kind: g.kind, entries: g.entries.map((x) => x.path), emptyDirs: g.emptyDirs }));

  test("one folder", () => {
    expect(paths(groupSelection([e("p/a.txt"), e("p/s/b.txt")], ["p/logs"]))).toEqual([
      { kind: "dir", entries: ["p/a.txt", "p/s/b.txt"], emptyDirs: ["p/logs"] },
    ]);
  });
  test("two folders", () => {
    expect(paths(groupSelection([e("p/a.txt"), e("q/b.txt"), e("p/c.txt")], ["q/empty"]))).toEqual([
      { kind: "dir", entries: ["p/a.txt", "p/c.txt"], emptyDirs: [] },
      { kind: "dir", entries: ["q/b.txt"], emptyDirs: ["q/empty"] },
    ]);
  });
  test("a folder plus loose files", () => {
    expect(paths(groupSelection([e("x.txt"), e("p/a.txt"), e("y.txt")], []))).toEqual([
      { kind: "dir", entries: ["p/a.txt"], emptyDirs: [] },
      { kind: "files", entries: ["x.txt", "y.txt"], emptyDirs: [] },
    ]);
  });
  test("a single loose file", () => {
    expect(paths(groupSelection([e("a.txt")], []))).toEqual([{ kind: "file", entries: ["a.txt"], emptyDirs: [] }]);
  });
  test("several loose files", () => {
    expect(paths(groupSelection([e("a.txt"), e("b.txt"), e("c.txt")], []))).toEqual([
      { kind: "files", entries: ["a.txt", "b.txt", "c.txt"], emptyDirs: [] },
    ]);
  });
  test("an empty folder alone", () => {
    expect(paths(groupSelection([], ["empty"]))).toEqual([{ kind: "dir", entries: [], emptyDirs: ["empty"] }]);
  });
  test("a loose file plus an empty folder", () => {
    expect(paths(groupSelection([e("a.txt")], ["empty"]))).toEqual([
      { kind: "dir", entries: [], emptyDirs: ["empty"] },
      { kind: "file", entries: ["a.txt"], emptyDirs: [] },
    ]);
  });
  test("nothing selected", () => {
    expect(groupSelection([], [])).toEqual([]);
  });
});

test("entriesFromFileList falls back to the file name", () => {
  const list = fileList([]);
  const plain = Object.assign([new File(["x"], "photo.jpg")], { item: () => null }) as unknown as FileList;
  expect(entriesFromFileList(list)).toEqual([]);
  expect(entriesFromFileList(plain)[0].path).toBe("photo.jpg");
});

// Minimal stand-ins for the File and Directory Entries API that `webkitGetAsEntry()` returns.
type FakeNode = File | { name: string; children: FakeNode[] };

function entryFor(node: FakeNode): FileSystemEntry {
  if (node instanceof File) {
    return {
      isFile: true,
      isDirectory: false,
      name: node.name,
      file: (ok: (f: File) => void) => ok(node),
    } as unknown as FileSystemEntry;
  }
  return {
    isFile: false,
    isDirectory: true,
    name: node.name,
    createReader: () => {
      // Browsers hand out directory contents in batches; return one child per call.
      let i = 0;
      return {
        readEntries: (ok: (batch: FileSystemEntry[]) => void) => {
          const batch = i < node.children.length ? [entryFor(node.children[i])] : [];
          i += 1;
          setTimeout(() => ok(batch));
        },
      };
    },
  } as unknown as FileSystemEntry;
}

function dataTransferItems(nodes: FakeNode[]): DataTransferItemList {
  const items = nodes.map((node) => ({
    kind: "file",
    webkitGetAsEntry: () => entryFor(node),
    getAsFile: () => (node instanceof File ? node : null),
  }));
  return items as unknown as DataTransferItemList;
}

test("entriesFromDataTransfer walks dropped folders and keeps empty ones", async () => {
  const tree: FakeNode = {
    name: "proj",
    children: [
      new File(["a"], "a.ts"),
      { name: "src", children: [new File(["b"], "b.ts"), new File(["c"], "c.ts")] },
      { name: "logs", children: [] },
    ],
  };
  const { entries, emptyDirs } = await entriesFromDataTransfer(dataTransferItems([tree]));
  expect(entries.map((x) => x.path)).toEqual(["proj/a.ts", "proj/src/b.ts", "proj/src/c.ts"]);
  expect(entries[1].file.name).toBe("b.ts");
  expect(emptyDirs).toEqual(["proj/logs"]);
});

test("entriesFromDataTransfer takes loose files by name", async () => {
  const { entries, emptyDirs } = await entriesFromDataTransfer(
    dataTransferItems([new File(["1"], "one.txt"), new File(["2"], "two.txt")]),
  );
  expect(entries.map((x) => x.path)).toEqual(["one.txt", "two.txt"]);
  expect(emptyDirs).toEqual([]);
});

// ---- final review: the default skip list and the pre-check (F5) ---------------------------

import { checkGroup, skipDefaults } from "./folder";

const RULES = { max_manifest_entries: 10_000, max_path_depth: 32, max_segment_bytes: 255 };

test("skipDefaults drops the default folders and files and names what it dropped", () => {
  const { entries, skipped } = skipDefaults([
    e("proj/a.txt"),
    e("proj/node_modules/dep/index.js"),
    e("proj/node_modules/dep/package.json"),
    e("proj/.git/HEAD"),
    e("proj/src/__pycache__/m.pyc"),
    e("proj/.venv/bin/python"),
    e("proj/.DS_Store"),
    e("proj/sub/Thumbs.db"),
    e("proj/src/main.py"),
    e("Thumbs.db"),
    e("notes.git"),
  ]);
  expect(entries.map((x) => x.path)).toEqual(["proj/a.txt", "proj/src/main.py", "notes.git"]);
  expect(skipped).toEqual([
    "proj/node_modules",
    "proj/.git",
    "proj/src/__pycache__",
    "proj/.venv",
    "proj/.DS_Store",
    "proj/sub/Thumbs.db",
    "Thumbs.db",
  ]);
});

test("skipDefaults leaves out a Mercurial .hg folder as it leaves out .git", () => {
  // A machine refuses a delivery holding a `.hg` at any depth, as it refuses a `.git`.
  const { entries, skipped } = skipDefaults([
    e("proj/a.txt"),
    e("proj/.hg/hgrc"),
    e("proj/.hg/store/data/a.txt.i"),
    e("proj/.hgignore"),
    e("proj/.hgtags"),
    e("proj/hg/x.txt"),
  ]);
  expect(entries.map((x) => x.path)).toEqual(["proj/a.txt", "proj/.hgignore", "proj/.hgtags", "proj/hg/x.txt"]);
  expect(skipped).toEqual(["proj/.hg"]);
});

test("entriesFromDataTransfer does not walk into skipped folders and reports them", async () => {
  let walkedIntoNodeModules = false;
  const nodeModules = { name: "node_modules", children: [new File(["d"], "dep.js")] };
  const tree: FakeNode = {
    name: "proj",
    children: [new File(["a"], "a.ts"), nodeModules, new File(["x"], ".DS_Store"), { name: ".git", children: [] }],
  };
  const items = dataTransferItems([tree]);
  const original = nodeModules.children;
  Object.defineProperty(nodeModules, "children", {
    get: () => {
      walkedIntoNodeModules = true;
      return original;
    },
  });
  const { entries, emptyDirs, skipped } = await entriesFromDataTransfer(items);
  expect(entries.map((x) => x.path)).toEqual(["proj/a.ts"]);
  expect(emptyDirs).toEqual([]);
  expect(skipped).toEqual(["proj/node_modules", "proj/.DS_Store", "proj/.git"]);
  expect(walkedIntoNodeModules).toBe(false);
});

test("groupSelection hands each group its own skipped paths", () => {
  const groups = groupSelection([e("p/a.txt"), e("x.txt")], [], ["p/node_modules", "q/.git", ".DS_Store"]);
  expect(groups.map((g) => [g.entries.map((x) => x.path), g.skipped])).toEqual([
    [["p/a.txt"], ["p/node_modules"]],
    [[], ["q/.git"]],
    [["x.txt"], [".DS_Store"]],
  ]);
});

describe("checkGroup refuses what the server would, naming the first offending path", () => {
  const group = (paths: string[], emptyDirs: string[] = []) => groupSelection(paths.map(e), emptyDirs)[0];

  test("an acceptable folder", () => {
    expect(checkGroup(group(["p/a.txt", "p/s/é.txt"], ["p/empty"]), RULES)).toBeNull();
  });
  test("too many entries", () => {
    const paths = Array.from({ length: 4 }, (_, i) => `p/${i}.txt`);
    expect(checkGroup(group(paths, ["p/e"]), { ...RULES, max_manifest_entries: 4 })).toBe(
      `"p" holds 5 files and folders; the server takes at most 4 in one item.`,
    );
  });
  test.each([
    ["p/a\\b.txt", "a name contains a backslash"],
    ["p/a\u0001.txt", "a name contains a control character"],
    ["p/a\u202e.txt", "a name contains a text-direction character"],
    ["p/../a.txt", `a folder is named "." or ".."`],
    ["p/./a.txt", `a folder is named "." or ".."`],
    ["p//a.txt", "it has an empty name"],
    [`p/${"x".repeat(256)}`, "a name is longer than 255 bytes"],
    [`p/${"é".repeat(128)}`, "a name is longer than 255 bytes"],
    [`p/${Array.from({ length: 32 }, () => "d").join("/")}/a.txt`, "it is more than 32 levels deep"],
  ])("%s", (bad, why) => {
    const shown = bad.replace("\u0001", "\\u0001").replace("\u202e", "\\u202E");
    expect(checkGroup(group(["p/ok.txt", bad, "p/z/also-bad\\.txt"]), RULES)).toBe(`Can't send "${shown}": ${why}.`);
  });
  test("a drive letter or an absolute path", () => {
    expect(checkGroup(groupSelection([e("C:/a.txt")], [])[0], RULES)).toBe(`Can't send "C:/a.txt": it starts with a drive letter.`);
    expect(checkGroup(groupSelection([e("/a/b.txt")], [])[0], RULES)).toBe(`Can't send "/a/b.txt": it is an absolute path.`);
  });
});
