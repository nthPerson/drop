import { moreText } from "../api/deliveries";
import { displayPath } from "../lib/folder";

/** How many skipped names are listed; the rest are counted. */
const SHOWN = 5;

/** "N skipped", opening to the first few names the skip list left out of a send. */
export function Skipped({ paths }: { paths: string[] }) {
  const shown = paths.slice(0, SHOWN);
  return (
    <details className="skipped">
      <summary>{paths.length} skipped</summary>
      <ul className="skipped-list">
        {shown.map((path) => (
          <li key={path}>{displayPath(path)}</li>
        ))}
        {paths.length > shown.length && <li className="muted">{moreText(paths.length - shown.length)}</li>}
      </ul>
    </details>
  );
}
