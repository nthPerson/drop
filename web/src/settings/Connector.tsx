import { Fragment, useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { SignedOutError } from "../api/client";
import { getConnector, mcpUrl, mintConnectorToken, turnOffConnector } from "../api/connector";
import {
  CONNECTOR_LOAD_FAILED,
  CONNECTOR_OFF_TEXT,
  CONNECTOR_REPLACE_TEXT,
  connectorErrorText,
  connectorSteps,
  type ConnectorAction,
} from "../api/deliveries";
import { ApiError, type ConnectorStatus } from "../api/types";
import { CopyButton } from "../feed/ItemActions";
import { formatAgo } from "../lib/format";
import { ignoreRepeatedPress } from "../picker/ToPicker";

/** Which question is asked in place of the buttons. */
type Asking = "replace" | "off" | null;
/**
 * Where focus goes after the next render, when the control it was on went away. `settled`: the
 * main control of whatever the section now shows, after a reload or Done, and only when focus was
 * lost with the control that had it (it is on the page's body): focus the owner put elsewhere,
 * the token field included, stays where it is.
 */
type Focus = "create" | "replace" | "off" | "cancel" | "copy" | "settled" | null;

/** Said when the browser refused to copy: the field is the way left. Never names the token. */
const COPY_FAILED = "Copying did not work in this browser. Select the token in the field above and copy it from there.";

const BUSY_WORDS: Record<ConnectorAction, string> = {
  create: "Creating…",
  replace: "Replacing…",
  "turn off": "Turning off…",
};

/**
 * "On since 14 Dec 2026. Last used 5 minutes ago." (or "never": a new token has not been used).
 * The iPhone Shortcut's status reads the same.
 */
export function onText(c: Pick<ConnectorStatus, "token_created_at" | "last_used_at">): string {
  const since = c.token_created_at
    ? `On since ${new Date(c.token_created_at).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })}.`
    : "On.";
  return `${since} Last used ${c.last_used_at ? formatAgo(c.last_used_at, new Date()) : "never"}.`;
}

/**
 * Settings → Claude connector (C5): create the connector's token, replace it, or turn it off.
 * The token is a credential shown once: it lives in this component's state alone (never the
 * address, storage or a log) and goes on "Done" or when the section is left. Replace and Turn
 * off ask in place, as Delete does on a card. Each request is sent once per press, and one
 * without an answer reloads the status, since the server may have acted all the same.
 */
export function Connector() {
  const [status, setStatus] = useState<ConnectorStatus | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [token, setToken] = useState<string | null>(null);
  const [copyFailed, setCopyFailed] = useState(false);
  const [asking, setAsking] = useState<Asking>(null);
  const [busy, setBusy] = useState<ConnectorAction | null>(null);
  const [error, setError] = useState<string | null>(null);
  const questionId = useId();

  const createRef = useRef<HTMLButtonElement>(null);
  const replaceRef = useRef<HTMLButtonElement>(null);
  const offRef = useRef<HTMLButtonElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const copyRef = useRef<HTMLButtonElement>(null);
  const retryRef = useRef<HTMLButtonElement>(null);
  const refocus = useRef<Focus>(null);
  // Set at once, before the re-render that shows `busy`: a second press in the same frame sees it.
  const inFlight = useRef(false);
  // Each load and each answer that carries a status takes a number; an older load is ignored.
  const generation = useRef(0);

  /**
   * Asks for the status. `settle`: focus then goes to what the section shows (a reload after an
   * error, Try again). `clearError`: a status that loads takes the sentence of an earlier failure
   * away (Try again); a reload after an error keeps it, since it says what happened.
   */
  const load = useCallback(async ({ settle = false, clearError = false } = {}) => {
    const mine = ++generation.current;
    let fresh: ConnectorStatus | null;
    try {
      fresh = await getConnector();
    } catch {
      fresh = null;
    }
    if (generation.current !== mine) return;
    if (settle) refocus.current = "settled";
    setStatus(fresh);
    setLoadFailed(fresh === null);
    if (fresh !== null && clearError) setError(null);
  }, []);

  useEffect(() => {
    void load();
    // Left: whatever answer is still on its way is ignored.
    return () => {
      generation.current++;
    };
  }, [load]);

  // The control that had focus went away: give it to the one that took its place. A new token
  // never takes focus itself (a screen reader would read it out unasked): Copy beside it does.
  // A layout effect, so it runs inside the commit that mounted the target: a passive one can be
  // left pending until the next press, whose render then runs it with the target not yet mounted,
  // and the press's own focus is lost.
  useLayoutEffect(() => {
    const which = refocus.current;
    refocus.current = null;
    if (which === null) return;
    if (which === "settled") {
      const active = document.activeElement;
      if (active !== null && active !== document.body) return;
    }
    const settled =
      token !== null
        ? copyRef
        : status === null
          ? retryRef
          : status.enabled
            ? asking === null
              ? replaceRef
              : cancelRef
            : createRef;
    const refs = { create: createRef, replace: replaceRef, off: offRef, cancel: cancelRef, copy: copyRef, settled };
    refs[which].current?.focus();
  });

  const ask = (question: Asking, focus: Focus) => {
    refocus.current = focus;
    setAsking(question);
  };

  const run = async (action: ConnectorAction) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(action);
    setError(null);
    try {
      if (action === "turn off") {
        const fresh = await turnOffConnector();
        generation.current++;
        setStatus(fresh);
        setLoadFailed(false);
        ask(null, "create");
      } else {
        const minted = await mintConnectorToken();
        generation.current++;
        setToken(minted.token);
        setCopyFailed(false);
        // The token is live whatever came with it: show it, and ask for a status that makes sense.
        if (minted.connector !== null) {
          setStatus(minted.connector);
          setLoadFailed(false);
        } else {
          // Settled when it answers: Done pressed meanwhile has focused a control of the old status.
          void load({ settle: true });
        }
        ask(null, "copy");
      }
    } catch (e) {
      setError(connectorErrorText(e, action));
      ask(null, action === "turn off" ? "off" : action === "replace" ? "replace" : "create");
      // No usable answer (given up, lost, never sent, or without a token): the server may have
      // acted all the same, so the status is asked for again, and focus follows what it shows.
      // Signed out, the app-wide banner says so and nothing is asked.
      if (!(e instanceof ApiError) && !(e instanceof SignedOutError)) void load({ settle: true });
    } finally {
      inFlight.current = false;
      setBusy(null);
    }
  };

  const done = () => {
    refocus.current = "settled";
    setToken(null);
    setCopyFailed(false);
    setError(null);
  };

  const on = status?.enabled === true;

  return (
    <section className="settings-section" aria-labelledby="settings-connector">
      <h2 id="settings-connector" className="settings-heading">
        Claude connector
      </h2>
      <p className="settings-note">
        Claude can read the feed, post to it, and deliver to a machine's inbox folder. Nowhere else.
      </p>
      {token !== null ? (
        <div className="enroll">
          <div className="settings-form">
            <label htmlFor="connector-token">Token</label>
            <div className="field-row">
              <input
                id="connector-token"
                className="field token-field"
                type="text"
                value={token}
                readOnly
                autoComplete="off"
                spellCheck={false}
              />
              <CopyButton
                text={token}
                className="text-btn"
                toast={false}
                buttonRef={copyRef}
                describedBy="connector-token-once"
                onError={() => setCopyFailed(true)}
              />
            </div>
            {copyFailed && (
              <p className="field-error" role="alert">
                {COPY_FAILED}
              </p>
            )}
          </div>
          <ol className="connector-steps">
            {connectorSteps(mcpUrl(location.origin)).map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ol>
          <p id="connector-token-once" className="muted settings-note">
            This token is shown once. Drop keeps only a fingerprint of it.
          </p>
          <div>
            <button type="button" className="primary-btn" onKeyDown={ignoreRepeatedPress} onClick={done}>
              Done
            </button>
          </div>
        </div>
      ) : status === null ? (
        loadFailed ? (
          <div className="devices-error">
            <p className="devices-error-text">{CONNECTOR_LOAD_FAILED}</p>
            <button
              type="button"
              className="text-btn"
              ref={retryRef}
              onClick={() => void load({ settle: true, clearError: true })}
            >
              Try again
            </button>
          </div>
        ) : (
          <p className="muted settings-note">Loading…</p>
        )
      ) : on ? (
        <Fragment key="on">
          <p className="settings-note">{onText(status)}</p>
          {asking === null ? (
            <div className="field-row">
              <button
                type="button"
                className="text-btn"
                ref={replaceRef}
                onKeyDown={ignoreRepeatedPress}
                onClick={() => ask("replace", "cancel")}
              >
                Replace token
              </button>
              <button
                type="button"
                className="text-btn danger"
                ref={offRef}
                onKeyDown={ignoreRepeatedPress}
                onClick={() => ask("off", "cancel")}
              >
                Turn off
              </button>
            </div>
          ) : (
            <div className="action-row confirm-row" role="group" aria-labelledby={questionId}>
              <span id={questionId} className="confirm-question">
                {asking === "replace" ? CONNECTOR_REPLACE_TEXT : CONNECTOR_OFF_TEXT}
              </span>
              <span className="confirm-buttons">
                {/* Busy while the request is in flight, but focusable still (`aria-disabled`). */}
                <button
                  type="button"
                  className="text-btn"
                  ref={cancelRef}
                  aria-disabled={busy !== null || undefined}
                  onKeyDown={ignoreRepeatedPress}
                  onClick={() => {
                    if (!inFlight.current) ask(null, asking === "replace" ? "replace" : "off");
                  }}
                >
                  Cancel
                </button>
                {asking === "replace" ? (
                  <button
                    type="button"
                    className="text-btn"
                    aria-disabled={busy !== null || undefined}
                    onKeyDown={ignoreRepeatedPress}
                    onClick={() => void run("replace")}
                  >
                    {busy === "replace" ? BUSY_WORDS.replace : "Replace"}
                  </button>
                ) : (
                  <button
                    type="button"
                    className="text-btn danger"
                    aria-disabled={busy !== null || undefined}
                    onKeyDown={ignoreRepeatedPress}
                    onClick={() => void run("turn off")}
                  >
                    {busy === "turn off" ? BUSY_WORDS["turn off"] : "Turn off"}
                  </button>
                )}
              </span>
            </div>
          )}
        </Fragment>
      ) : (
        <Fragment key="off">
          <p className="settings-note">Not set up.</p>
          <div>
            <button
              type="button"
              className="primary-btn"
              ref={createRef}
              aria-disabled={busy !== null || undefined}
              onKeyDown={ignoreRepeatedPress}
              onClick={() => void run("create")}
            >
              {busy === "create" ? BUSY_WORDS.create : "Create token"}
            </button>
          </div>
        </Fragment>
      )}
      {error && (
        <p className="field-error" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}
