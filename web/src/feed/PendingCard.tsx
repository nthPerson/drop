import { NOT_SENT } from "../api/deliveries";
import { formatBytes } from "../lib/format";
import { Skipped } from "./Skipped";

interface Props {
  name: string;
  /** Where it goes ("To: thinkpad › inbox"), for a send to a machine; `null` for the feed. */
  to?: string | null;
  sent: number;
  total: number;
  /** Signed out: the upload waits for sign-in and then resumes on its own. */
  paused: boolean;
  /** Why the upload stopped; the card stays until it is dismissed. */
  error: string | null;
  /** What the skip list left out of this send. */
  skipped: string[];
  onCancel: () => void;
}

/** An upload in progress: name, where it goes, progress and Cancel. */
export function PendingCard({ name, to = null, sent, total, paused, error, skipped, onCancel }: Props) {
  return (
    <article className="card pending-card" data-testid="pending-card">
      <div className="file-row">
        <span className="file-info">
          <span className="file-name">{name}</span>
          {to && <span className="pending-to">{to}</span>}
          <span className="file-size">
            {error ? NOT_SENT : paused ? "Paused — sign in to continue" : `${formatBytes(sent)} of ${formatBytes(total)}`}
          </span>
        </span>
        <button type="button" className="text-btn" onClick={onCancel}>
          {error ? "Dismiss" : "Cancel"}
        </button>
      </div>
      {skipped.length > 0 && <Skipped paths={skipped} />}
      {!error && (
        <progress className="pending-progress" max={Math.max(total, 1)} value={Math.min(sent, Math.max(total, 1))} aria-label={`Sending ${name}`} />
      )}
      {error && (
        <p className="card-error" role="alert">
          {error}
        </p>
      )}
    </article>
  );
}
