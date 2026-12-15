import type { Entry, Item } from "../api/types";
import { formatBytes } from "../lib/format";
import { downloadUrl } from "./itemInfo";

interface TreeNode {
  name: string;
  entry?: Entry;
  children: Map<string, TreeNode>;
}

function buildTree(entries: Entry[]): TreeNode {
  const root: TreeNode = { name: "", children: new Map() };
  for (const entry of entries) {
    let node = root;
    for (const part of entry.path.split("/")) {
      let child = node.children.get(part);
      if (!child) {
        child = { name: part, children: new Map() };
        node.children.set(part, child);
      }
      node = child;
    }
    node.entry = entry;
  }
  return root;
}

function TreeList({ item, node }: { item: Item; node: TreeNode }) {
  const children = [...node.children.values()].sort((a, b) => {
    const aDir = a.children.size > 0 || a.entry?.type === "dir";
    const bDir = b.children.size > 0 || b.entry?.type === "dir";
    return aDir === bDir ? a.name.localeCompare(b.name) : aDir ? -1 : 1;
  });
  return (
    <ul className="tree">
      {children.map((child) => (
        <li key={child.name}>
          {child.entry?.type === "file" ? (
            <span className="tree-file">
              <a href={downloadUrl(item, child.entry.idx)} download>
                {child.name}
              </a>
              <span className="file-size">{formatBytes(child.entry.size)}</span>
            </span>
          ) : (
            <details open>
              <summary className="tree-dir">{child.name}/</summary>
              {child.children.size > 0 && <TreeList item={item} node={child} />}
            </details>
          )}
        </li>
      ))}
    </ul>
  );
}

/** An item's files and folders as a tree, each file a download with its size. */
export function FileTree({ item, entries }: { item: Item; entries: Entry[] }) {
  return <TreeList item={item} node={buildTree(entries)} />;
}
