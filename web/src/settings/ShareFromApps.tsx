import { Fragment, useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import { SignedOutError } from "../api/client";
import {
  ANDROID_SHARE,
  CLOUDFLARE_BOTH_NEEDED,
  CLOUDFLARE_COPY_FAILED,
  CLOUDFLARE_FORGET_TEXT,
  CLOUDFLARE_VALUES_FAILED,
  SHORTCUT_COPY_FAILED,
  SHORTCUT_INTRO,
  SHORTCUT_LOAD_FAILED,
  SHORTCUT_OFF_TEXT,
  SHORTCUT_REPLACE_TEXT,
  SHORTCUT_TOKEN_HINT,
  SHORTCUT_TOKEN_ONCE,
  shortcutErrorText,
  type ConnectorAction,
} from "../api/deliveries";
import {
  forgetCloudflare,
  getCloudflareStatus,
  getCloudflareValues,
  getShortcut,
  mintShortcutToken,
  saveCloudflare,
  turnOffShortcut,
} from "../api/shortcut";
import { ApiError, type CloudflareStatus, type CloudflareValues, type ShortcutStatus } from "../api/types";
import { CopyButton } from "../feed/ItemActions";
import { thisBrowser } from "../lib/userAgent";
import { useWide } from "../lib/useWide";
import { ignoreRepeatedPress } from "../picker/ToPicker";
import { onText } from "./Connector";

const day = (iso: string) =>
  new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });

/**
 * Settings → Share from other apps (M4): what the iPhone Shortcut needs. The owner saves the
 * Cloudflare service token's two values, creates the Shortcut's Drop token, and on the phone copies
 * each into the Shortcut. None of the three is ever put in the page: each is copied from memory
 * (never the address, storage, a log or rendered state). On Android (a tablet asking for the
 * desktop site included: `describeUserAgent`) the share sheet lists Drop itself, so the section is
 * one line.
 */
export function ShareFromApps() {
  const android = thisBrowser().platform === "Android";
  return (
    <section className="settings-section" aria-labelledby="settings-share">
      <h2 id="settings-share" className="settings-heading">
        Share from other apps
      </h2>
      {android ? (
        <p className="settings-note">{ANDROID_SHARE}</p>
      ) : (
        <>
          <p className="settings-note">{SHORTCUT_INTRO}</p>
          <CloudflarePart />
          <TokenPart />
        </>
      )}
    </section>
  );
}

type CloudflareFocus = "save" | "forget" | "cancel" | "id" | null;
/** The phone's copy of the saved values: whether they could be read (the values are in a ref). */
type ValuesState = "none" | "loading" | "ready" | "failed";

/**
 * The Cloudflare service token's Client ID and Secret: two password fields that are never filled
 * back in (uncontrolled, so a typed value is never written into an attribute either), Save, and
 * Forget, which asks first. On the phone layout the saved values are read when the section opens,
 * so each Copy writes the clipboard inside its tap.
 */
function CloudflarePart() {
  const phone = !useWide();
  const [status, setStatus] = useState<CloudflareStatus | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState<"save" | "forget" | null>(null);
  const [error, setError] = useState<{ text: string; field: "id" | "secret" | null } | null>(null);
  const [valuesState, setValuesState] = useState<ValuesState>("none");
  const [copyFailed, setCopyFailed] = useState(false);
  const values = useRef<CloudflareValues | null>(null);
  const idRef = useRef<HTMLInputElement>(null);
  const secretRef = useRef<HTMLInputElement>(null);
  const saveRef = useRef<HTMLButtonElement>(null);
  const forgetRef = useRef<HTMLButtonElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const refocus = useRef<CloudflareFocus>(null);
  const inFlight = useRef(false);
  const generation = useRef(0);
  const questionId = useId();

  const load = useCallback(async () => {
    const mine = ++generation.current;
    let fresh: CloudflareStatus | null;
    try {
      fresh = await getCloudflareStatus();
    } catch {
      fresh = null;
    }
    if (generation.current !== mine) return;
    setStatus(fresh);
    setLoadFailed(fresh === null);
  }, []);

  useEffect(() => {
    void load();
    return () => {
      generation.current++;
    };
  }, [load]);

  // The phone's Copy buttons: the values are read once per save, when the section shows them.
  const savedAt = status?.client_id_set ? status.updated_at : null;
  const wanted = phone && status?.client_id_set === true;
  useEffect(() => {
    values.current = null;
    if (!wanted) {
      setValuesState("none");
      return;
    }
    let live = true;
    setValuesState("loading");
    getCloudflareValues().then(
      (v) => {
        if (!live) return;
        values.current = v.client_id !== null && v.client_secret !== null ? v : null;
        setValuesState(values.current ? "ready" : "failed");
      },
      () => {
        if (live) setValuesState("failed");
      },
    );
    return () => {
      live = false;
      values.current = null;
    };
  }, [wanted, savedAt]);

  useLayoutEffect(() => {
    const which = refocus.current;
    refocus.current = null;
    const refs = { save: saveRef, forget: forgetRef, cancel: cancelRef, id: idRef };
    if (which !== null) refs[which].current?.focus();
  });

  const ask = (yes: boolean, focus: CloudflareFocus) => {
    refocus.current = focus;
    setAsking(yes);
  };

  const failed = (e: unknown, action: "save" | "forget") => {
    const text = shortcutErrorText(e, action);
    const code = e instanceof ApiError ? e.code : "";
    setError(text === null ? null : { text, field: code === "bad_client_id" ? "id" : code === "bad_client_secret" ? "secret" : null });
    // Without a usable answer the server may have acted: the status is asked for again.
    if (!(e instanceof ApiError) && !(e instanceof SignedOutError)) void load();
  };

  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (inFlight.current) return;
    const id = idRef.current?.value.trim() ?? "";
    const secret = secretRef.current?.value.trim() ?? "";
    if (id === "" || secret === "") {
      setError({ text: CLOUDFLARE_BOTH_NEEDED, field: id === "" ? "id" : "secret" });
      return;
    }
    inFlight.current = true;
    setBusy("save");
    setError(null);
    try {
      const fresh = await saveCloudflare(id, secret);
      generation.current++;
      if (idRef.current) idRef.current.value = "";
      if (secretRef.current) secretRef.current.value = "";
      setStatus(fresh);
      setLoadFailed(false);
      setCopyFailed(false);
    } catch (err) {
      failed(err, "save");
    } finally {
      inFlight.current = false;
      setBusy(null);
    }
  };

  const forget = async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy("forget");
    setError(null);
    try {
      const fresh = await forgetCloudflare();
      generation.current++;
      setStatus(fresh);
      setLoadFailed(false);
      ask(false, "id");
    } catch (err) {
      failed(err, "forget");
      ask(false, "forget");
    } finally {
      inFlight.current = false;
      setBusy(null);
    }
  };

  const set = status?.client_id_set === true;
  const invalid = (field: "id" | "secret") => (error?.field === field ? true : undefined);

  return (
    <form className="settings-form" onSubmit={(e) => void save(e)} noValidate>
      <p className="settings-label">Cloudflare service token</p>
      {status === null ? (
        loadFailed ? (
          <div className="devices-error">
            <p className="devices-error-text">{SHORTCUT_LOAD_FAILED}</p>
            <button type="button" className="text-btn" onClick={() => void load()}>
              Try again
            </button>
          </div>
        ) : (
          <p className="muted settings-note">Loading…</p>
        )
      ) : (
        <p className="settings-note">{set && status.updated_at ? `Saved on ${day(status.updated_at)}.` : "Not set."}</p>
      )}
      {valuesState === "ready" && (
        <>
          <div className="field-row">
            <CopyButton
              text={() => values.current?.client_id ?? ""}
              label="Copy Client ID"
              className="text-btn"
              toast={false}
              onError={() => setCopyFailed(true)}
            />
          </div>
          <div className="field-row">
            <CopyButton
              text={() => values.current?.client_secret ?? ""}
              label="Copy Client Secret"
              className="text-btn"
              toast={false}
              onError={() => setCopyFailed(true)}
            />
          </div>
          {copyFailed && (
            <p className="field-error" role="alert">
              {CLOUDFLARE_COPY_FAILED}
            </p>
          )}
        </>
      )}
      {valuesState === "failed" && <p className="field-error">{CLOUDFLARE_VALUES_FAILED}</p>}
      <label htmlFor="shortcut-client-id">Client ID</label>
      <input
        id="shortcut-client-id"
        ref={idRef}
        className="field"
        type="password"
        autoComplete="off"
        spellCheck={false}
        aria-invalid={invalid("id")}
        aria-describedby={invalid("id") ? "shortcut-cloudflare-error" : undefined}
      />
      <label htmlFor="shortcut-client-secret">Client Secret</label>
      <input
        id="shortcut-client-secret"
        ref={secretRef}
        className="field"
        type="password"
        autoComplete="off"
        spellCheck={false}
        aria-invalid={invalid("secret")}
        aria-describedby={invalid("secret") ? "shortcut-cloudflare-error" : undefined}
      />
      {asking ? (
        <div className="action-row confirm-row" role="group" aria-labelledby={questionId}>
          <span id={questionId} className="confirm-question">
            {CLOUDFLARE_FORGET_TEXT}
          </span>
          <span className="confirm-buttons">
            <button
              type="button"
              className="text-btn"
              ref={cancelRef}
              aria-disabled={busy !== null || undefined}
              onKeyDown={ignoreRepeatedPress}
              onClick={() => {
                if (!inFlight.current) ask(false, "forget");
              }}
            >
              Cancel
            </button>
            <button
              type="button"
              className="text-btn danger"
              aria-disabled={busy !== null || undefined}
              onKeyDown={ignoreRepeatedPress}
              onClick={() => void forget()}
            >
              {busy === "forget" ? "Forgetting…" : "Forget"}
            </button>
          </span>
        </div>
      ) : (
        <div className="field-row">
          {/* Its own name (the visible word starts it): This device has a Save of its own. */}
          <button
            type="submit"
            className="primary-btn"
            ref={saveRef}
            aria-label={busy === "save" ? "Saving Cloudflare values" : "Save Cloudflare values"}
            aria-disabled={busy !== null || undefined}
            onKeyDown={ignoreRepeatedPress}
          >
            {busy === "save" ? "Saving…" : "Save"}
          </button>
          {set && (
            <button
              type="button"
              className="text-btn danger"
              ref={forgetRef}
              onKeyDown={ignoreRepeatedPress}
              onClick={() => ask(true, "cancel")}
            >
              Forget
            </button>
          )}
        </div>
      )}
      {error && (
        <p id="shortcut-cloudflare-error" className="field-error" role="alert">
          {error.text}
        </p>
      )}
    </form>
  );
}

type Asking = "replace" | "off" | null;
/** As in `Connector.tsx`: where focus goes after the next render, when its control went away. */
type Focus = "create" | "replace" | "off" | "cancel" | "copy" | "settled" | null;

const BUSY_WORDS: Record<ConnectorAction, string> = {
  create: "Creating…",
  replace: "Replacing…",
  "turn off": "Turning off…",
};

/**
 * The Shortcut's Drop token: Create, Replace and Turn off, as the Claude connector's (whose
 * asking, focus and in-flight rules these are). A new token is never shown: it is held in a ref
 * for "Copy Drop token" until Done, or until the section is left.
 */
function TokenPart() {
  const [status, setStatus] = useState<ShortcutStatus | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [minted, setMinted] = useState(false);
  const [copyFailed, setCopyFailed] = useState(false);
  const [asking, setAsking] = useState<Asking>(null);
  const [busy, setBusy] = useState<ConnectorAction | null>(null);
  const [error, setError] = useState<string | null>(null);
  const questionId = useId();
  const token = useRef<string | null>(null);

  const createRef = useRef<HTMLButtonElement>(null);
  const replaceRef = useRef<HTMLButtonElement>(null);
  const offRef = useRef<HTMLButtonElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const copyRef = useRef<HTMLButtonElement>(null);
  const retryRef = useRef<HTMLButtonElement>(null);
  const refocus = useRef<Focus>(null);
  const inFlight = useRef(false);
  const generation = useRef(0);

  const load = useCallback(async ({ settle = false, clearError = false } = {}) => {
    const mine = ++generation.current;
    let fresh: ShortcutStatus | null;
    try {
      fresh = await getShortcut();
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
    return () => {
      generation.current++;
      token.current = null;
    };
  }, [load]);

  useLayoutEffect(() => {
    const which = refocus.current;
    refocus.current = null;
    if (which === null) return;
    if (which === "settled") {
      const active = document.activeElement;
      if (active !== null && active !== document.body) return;
    }
    const settled = minted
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
        const fresh = await turnOffShortcut();
        generation.current++;
        setStatus(fresh);
        setLoadFailed(false);
        ask(null, "create");
      } else {
        const answer = await mintShortcutToken();
        generation.current++;
        token.current = answer.token;
        setMinted(true);
        setCopyFailed(false);
        if (answer.shortcut !== null) {
          setStatus(answer.shortcut);
          setLoadFailed(false);
        } else {
          void load({ settle: true });
        }
        ask(null, "copy");
      }
    } catch (e) {
      setError(shortcutErrorText(e, action));
      ask(null, action === "turn off" ? "off" : action === "replace" ? "replace" : "create");
      if (!(e instanceof ApiError) && !(e instanceof SignedOutError)) void load({ settle: true });
    } finally {
      inFlight.current = false;
      setBusy(null);
    }
  };

  const done = () => {
    refocus.current = "settled";
    token.current = null;
    setMinted(false);
    setCopyFailed(false);
    setError(null);
  };

  const on = status?.enabled === true;

  return (
    <div className="settings-form">
      <p className="settings-label">Drop token</p>
      <p className="muted settings-note">{SHORTCUT_TOKEN_HINT}</p>
      {minted ? (
        <div className="enroll">
          <div className="field-row">
            <CopyButton
              text={() => token.current ?? ""}
              label="Copy Drop token"
              className="primary-btn"
              toast={false}
              buttonRef={copyRef}
              describedBy="shortcut-token-once"
              onError={() => setCopyFailed(true)}
            />
          </div>
          {copyFailed && (
            <p className="field-error" role="alert">
              {SHORTCUT_COPY_FAILED}
            </p>
          )}
          <p id="shortcut-token-once" className="muted settings-note">
            {SHORTCUT_TOKEN_ONCE}
          </p>
          <div>
            <button type="button" className="text-btn" onKeyDown={ignoreRepeatedPress} onClick={done}>
              Done
            </button>
          </div>
        </div>
      ) : status === null ? (
        loadFailed ? (
          <div className="devices-error">
            <p className="devices-error-text">{SHORTCUT_LOAD_FAILED}</p>
            <button type="button" className="text-btn" ref={retryRef} onClick={() => void load({ settle: true, clearError: true })}>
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
              <button type="button" className="text-btn" ref={replaceRef} onKeyDown={ignoreRepeatedPress} onClick={() => ask("replace", "cancel")}>
                Replace token
              </button>
              <button type="button" className="text-btn danger" ref={offRef} onKeyDown={ignoreRepeatedPress} onClick={() => ask("off", "cancel")}>
                Turn off
              </button>
            </div>
          ) : (
            <div className="action-row confirm-row" role="group" aria-labelledby={questionId}>
              <span id={questionId} className="confirm-question">
                {asking === "replace" ? SHORTCUT_REPLACE_TEXT : SHORTCUT_OFF_TEXT}
              </span>
              <span className="confirm-buttons">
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
    </div>
  );
}
