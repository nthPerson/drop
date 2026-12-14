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
