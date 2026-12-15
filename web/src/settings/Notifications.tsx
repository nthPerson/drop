import { useEffect, useId, useRef, useState } from "react";
import { AGENT_NOTIFIES_LINE, PUSH_STATE_TEXT, pushErrorText, pushTestText, type PushAction } from "../api/deliveries";
import { sendTest, state as pushState, turnOff, turnOn, type PushState } from "../push/push";

/**
 * Settings → This device → Notifications: a switch (a button with `aria-pressed`) where push can
 * work, one line saying what the state means, and "Send a test notification" while it is on.
 * A press calls `turnOn` at once, inside the tap, as iOS requires for its permission prompt.
 * With `agentNotifies` (this browser is a machine whose agent shows its own notifications), a
 * second line under the switch says what is left for it: the server pushes it only failed and
 * expired deliveries. The switch is left as it is: off until pressed.
 */
export function Notifications({ agentNotifies = false }: { agentNotifies?: boolean }) {
  const [current, setCurrent] = useState<PushState | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tested, setTested] = useState("");
  // Set at once, before the re-render that shows `busy`: a second press in the same frame sees it.
  const inFlight = useRef(false);
  const lineId = useId();
  const agentLineId = useId();

  useEffect(() => {
    let live = true;
    pushState().then(
      (s) => live && setCurrent(s),
      (e: unknown) => live && setError(pushErrorText(e, "load")),
    );
    return () => {
      live = false;
    };
  }, []);

  const run = async (action: PushAction, work: () => Promise<void>) => {
    try {
      await work();
    } catch (e) {
      setError(pushErrorText(e, action));
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };

  const toggle = () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    setTested("");
    if (current === "on") {
      void run("turn off", async () => {
        await turnOff();
        setCurrent("off");
      });
    } else {
      // First, synchronously: nothing may come between the tap and the permission request.
      const on = turnOn();
      void run("turn on", async () => setCurrent(await on));
    }
  };

  const test = () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    setTested("");
    void run("test", async () => setTested(pushTestText(await sendTest())));
  };

  const switchable = current === "on" || current === "off";
  const agentLine = switchable && agentNotifies;
  return (
    <div className="settings-form">
      <p className="settings-label">Notifications</p>
      {switchable && (
        <div className="field-row">
          <button
            type="button"
            className="switch"
            aria-pressed={current === "on"}
            aria-describedby={agentLine ? `${lineId} ${agentLineId}` : lineId}
            aria-disabled={busy || undefined}
            onClick={toggle}
          >
            <span className="switch-track" aria-hidden="true">
              <span className="switch-thumb" />
            </span>
            Notifications
          </button>
        </div>
      )}
      <p id={lineId} className="muted settings-note">
        {current ? PUSH_STATE_TEXT[current] : ""}
      </p>
      {agentLine && (
        <p id={agentLineId} className="muted settings-note">
          {AGENT_NOTIFIES_LINE}
        </p>
      )}
      {error && (
        <p className="field-error" role="alert">
          {error}
        </p>
      )}
      {current === "on" && (
        <div className="field-row">
          <button type="button" className="text-btn" aria-disabled={busy || undefined} onClick={test}>
            Send a test notification
          </button>
        </div>
      )}
      <p className="muted settings-note" role="status">
        {tested}
      </p>
    </div>
  );
}
