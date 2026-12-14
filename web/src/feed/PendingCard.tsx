import { formatBytes } from "../lib/format";

interface Props {
  name: string;
  sent: number;
  total: number;
  /** Signed out: the upload waits for sign-in and then resumes on its own. */
  paused: boolean;
  /** Why the upload stopped; the card stays until it is dismissed. */
  error: string | null;
  onCancel: () => void;
}

/** An upload in progress: name, progress and Cancel. */
export function PendingCard({ name, sent, total, paused, error, onCancel }: Props) {
  return (
    <article className="card pending-card" data-testid="pending-card">
      <div className="file-row">
        <span className="file-info">
          <span className="file-name">{name}</span>
          <span className="file-size">
            {error ? "Not sent" : paused ? "Paused — sign in to continue" : `${formatBytes(sent)} of ${formatBytes(total)}`}
          </span>
        </span>
        <button type="button" className="text-btn" onClick={onCancel}>
          {error ? "Dismiss" : "Cancel"}
        </button>
      </div>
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
