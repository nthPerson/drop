import { useEffect, useRef, useState } from "react";
import { api, SignedOutError } from "../api/client";
import { ApiError, type EnrollCode } from "../api/types";
import { CopyButton } from "../feed/ItemActions";

/** How often "Expires in N min" is brought up to date. */
const TICK_MS = 30_000;
const MINUTE_MS = 60_000;

/**
 * Settings → Add a machine: a one-time enrolment code and the commands to run on the new machine.
 * The code is a credential: it is fetched only when asked for, lives in this component's state
 * alone (never the address or storage), and goes when it expires or the section is left.
 */
export function AddMachine() {
  const [code, setCode] = useState<EnrollCode | null>(null);
  const [now, setNow] = useState(0);
  const [expired, setExpired] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const codeRef = useRef<HTMLParagraphElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);

  const create = async () => {
    setBusy(true);
    setError(null);
    try {
      const fresh = await api<EnrollCode>("/enroll-codes", { method: "POST", body: {} });
      setNow(Date.now());
      setExpired(false);
      setCode(fresh);
    } catch (err) {
      if (err instanceof ApiError) setError(err.message);
      // Signed out: the app-wide banner says so.
      else if (!(err instanceof SignedOutError)) setError("Can't reach the Drop server.");
    } finally {
      setBusy(false);
    }
  };

  // Count down while a code is shown; forget it once it has expired.
  useEffect(() => {
    if (!code) return;
    const end = Date.parse(code.expires_at);
    let timer: ReturnType<typeof setTimeout>;
    const schedule = () => {
      timer = setTimeout(
        () => {
          const t = Date.now();
          if (t >= end) {
            setCode(null);
            setExpired(true);
          } else {
            setNow(t);
            schedule();
          }
        },
        Math.max(0, Math.min(TICK_MS, end - Date.now())),
      );
    };
    schedule();
    return () => clearTimeout(timer);
  }, [code]);

  // The new code takes the focus from the button it replaces, so it is read out at once.
  useEffect(() => {
    if (code) codeRef.current?.focus();
  }, [code]);

  // The expired code took any focus inside it away: give it to the button that comes back.
  useEffect(() => {
    if (expired && document.activeElement === document.body) buttonRef.current?.focus();
  }, [expired]);

  const minutes = code ? Math.max(1, Math.ceil((Date.parse(code.expires_at) - now) / MINUTE_MS)) : 0;

  return (
    <section className="settings-section" aria-labelledby="settings-add-machine">
      <h2 id="settings-add-machine" className="settings-heading">
        Add a machine
      </h2>
      <p className="settings-note">
        Install Drop on the machine, then run the command there. The code works once, for ten minutes.
      </p>
      {code && (
        <div className="enroll">
          <p className="enroll-code" ref={codeRef} tabIndex={-1}>
            {code.code}
          </p>
          {code.install && <CommandLine id="enroll-install" label="Install Drop" text={code.install} />}
          <CommandLine
            id="enroll-command"
            label={code.install ? "Then run" : "Run on the machine"}
            text={code.command}
          />
          <p className="muted settings-note">Expires in {minutes} min</p>
        </div>
      )}
      <p className="settings-note" role="status">
        {expired ? "This code has expired." : ""}
      </p>
      {error && (
        <p className="field-error" role="alert">
          {error}
        </p>
      )}
      {!code && (
        <div>
          <button type="button" className="primary-btn" ref={buttonRef} disabled={busy} onClick={() => void create()}>
            {expired ? "Create another code" : "Create a code"}
          </button>
        </div>
      )}
    </section>
  );
}

/** A command to run on the machine, labelled, with its own Copy button. */
function CommandLine({ id, label, text }: { id: string; label: string; text: string }) {
  return (
    <div className="command" role="group" aria-labelledby={id}>
      <span id={id} className="command-label">
        {label}
      </span>
      <div className="command-row">
        <code className="command-text">{text}</code>
        <CopyButton text={text} className="text-btn" toast={false} />
      </div>
    </div>
  );
}
