import { createContext, useMemo, useRef, type RefObject } from "react";
import type { Target } from "../picker/target";

/** The type a dragged card carries (desktop only); its value is the item's id. */
export const ITEM_TYPE = "application/x-drop-item";

/**
 * What a drag carries that Drop can send: one of its own cards, or files from outside the page.
 * A card wins: Chrome adds `Files` to the drag of a picture, and a card's thumbnail is one.
 * `types` is readable during the whole drag, the data only on the drop.
 */
export function dragKind(dt: DataTransfer | null | undefined): "item" | "files" | null {
  if (!dt) return null;
  const types = Array.from(dt.types ?? []);
  if (types.includes(ITEM_TYPE)) return "item";
  if (types.includes("Files")) return "files";
  return null;
}

/** What the composer does for the rest of the shell. */
export interface ComposerApi {
  /**
   * Sends the files and folders of a drop to `to`, as the composer sends its own (one item per
   * top-level folder plus one for the loose files, each delivered), with their pending cards in
   * the composer. Call it during the drop event: the browser empties `dt` once the event ends.
   */
  sendDropped(dt: DataTransfer, to: Target): void;
  /** Changes the composer's "To:" choice, which sticks. */
  setTarget(t: Target): void;
}

const NOTHING: ComposerApi = { sendDropped: () => {}, setTarget: () => {} };

/**
 * The composer's `ComposerApi`, for the machine list (a drop on a machine) and the machine page
 * ("Send something here"), which are not inside the composer. Outside a provider it does nothing.
 */
export const ComposerContext = createContext<ComposerApi>(NOTHING);

/**
 * For the shell: `api` is a stable `ComposerApi` to provide, which forwards to whatever the
 * mounted composer put in `handle` (its `handle` prop).
 */
export function useComposerBridge(): { api: ComposerApi; handle: RefObject<ComposerApi | null> } {
  const handle = useRef<ComposerApi | null>(null);
  const api = useMemo<ComposerApi>(
    () => ({
      sendDropped: (dt, to) => handle.current?.sendDropped(dt, to),
      setTarget: (t) => handle.current?.setTarget(t),
    }),
    [],
  );
  return { api, handle };
}
