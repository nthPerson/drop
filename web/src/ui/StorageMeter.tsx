import type { ServerLimits } from "../api/types";
import { formatBytes } from "../lib/format";

/** "2.1 GB of 20 GB used" over a meter; the sidebar, the menu sheet and Settings show the same. */
export function StorageMeter({ server, id }: { server: ServerLimits; id: string }) {
  return (
    <div className="storage">
      <meter
        className="storage-meter"
        min={0}
        max={server.quota_bytes}
        value={server.used_bytes}
        aria-labelledby={`${id}-text`}
      />
      <p id={`${id}-text`} className="storage-text">
        {formatBytes(server.used_bytes)} of {formatBytes(server.quota_bytes)} used
      </p>
    </div>
  );
}
