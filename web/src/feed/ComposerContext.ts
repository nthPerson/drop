import { createContext, useMemo, useRef, type RefObject } from "react";
import { isUlid } from "../lib/ids";
import type { Target } from "../picker/target";
import type { SendOutcome } from "../share/outbox";

/** The type a dragged card carries (desktop only); its value is the item's id. */
export const ITEM_TYPE = "application/x-drop-item";

/**
 * The card this tab is dragging, set by its `dragstart` and cleared by its `dragend`, by a drop on
 * a machine (`takeDraggedCard`), by any other drop or `dragend` that reaches the window, and by the
 * card's going away mid-drag (its `dragend` then fires on a node outside the page). A drag that
 * starts on another page can carry any string under `ITEM_TYPE`; a dropped value is used only when
 * it equals this one.
 */
let dragged: string | null = null;
let windowListening = false;

export function startCardDrag(id: string): void {
  dragged = id;
  // Once per page; bubbling, so a machine row's own drop handler takes the id first.
  if (!windowListening && typeof window !== "undefined") {
    windowListening = true;
    window.addEventListener("dragend", endCardDrag);
    window.addEventListener("drop", endCardDrag);
  }
}

export function endCardDrag(): void {
  dragged = null;
}

export function draggedCard(): string | null {
  return dragged;
}

/**
 * The id of the card dropped, when the drop is the end of this tab's own card drag and the id is a
 * ULID; else `null`, and nothing is to be sent. Either way the drag is over.
 */
export function takeDraggedCard(dt: DataTransfer): string | null {
  const id = dt.getData(ITEM_TYPE);
  const mine = dragged;
  dragged = null;
  return mine !== null && id === mine && isUlid(id) ? id : null;
}

/**
 * What a drag carries that Drop can send: one of this tab's cards, or files from outside the page.
 * A card wins: Chrome adds `Files` to the drag of a picture, and a card's thumbnail is one. A drag
 * with the card type that this tab did not start (or no longer records) is neither: not a card,
 * and not its picture as files. `types` is readable during the whole drag, the data only on the drop.
 */
export function dragKind(dt: DataTransfer | null | undefined): "item" | "files" | null {
  if (!dt) return null;
  const types = Array.from(dt.types ?? []);
  if (types.includes(ITEM_TYPE)) return dragged !== null ? "item" : null;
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
  /**
   * Sends loose files to `to` as the composer sends picked ones, with their pending cards, and says
   * how it ended (`SendOutcome`); a send the owner cancels counts as refused. For the share outbox.
   */
  sendFiles(files: File[], to: Target): Promise<SendOutcome>;
}

const NOTHING: ComposerApi = { sendDropped: () => {}, setTarget: () => {}, sendFiles: async () => "retry" };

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
      // No composer mounted: the files stay where they are, for a later try.
      sendFiles: (files, to) => handle.current?.sendFiles(files, to) ?? Promise.resolve("retry"),
    }),
    [],
  );
  return { api, handle };
}
