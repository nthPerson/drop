import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent, type RefObject } from "react";
import type { DeviceInfo } from "../api/types";
import {
  EMPTY_FILTERS,
  type Filters,
  isFiltering,
  MAX_QUERY_CHARS,
  resultCountText,
  TYPE_CHIPS,
} from "../lib/filters";

/** How long the field waits after the last keystroke before it searches. */
export const SEARCH_DEBOUNCE_MS = 300;

interface Props {
  filters: Filters;
  onChange: (filters: Filters) => void;
  /** Every match, from the server (`count=true`); `null` until the list has answered. */
  total: number | null;
  /** The live devices, for the sender select; `null` until the first answer. */
  devices: DeviceInfo[] | null;
  thisDeviceId: string;
  /** "bar": beside the view's title (desktop); "panel": under the phone's top bar. */
  layout: "bar" | "panel";
  /** The search field, for `/` and for the phone's Search button to focus. */
  inputRef: RefObject<HTMLInputElement | null>;
  /**
   * Where Clear puts the focus when the field goes away with the filters (the phone's panel, shown
   * only because something filtered, closes); the field itself otherwise.
   */
  focusAfterClear?: RefObject<HTMLElement | null>;
}

/** The search field, the type chips, the sender select, and while anything filters, the count and Clear (UI §8). */
export function FilterBar({ filters, onChange, total, devices, thisDeviceId, layout, inputRef, focusAfterClear }: Props) {
  // The field keeps its own text; the filters take it (trimmed) after a pause, on Enter, or with a chip.
  const [text, setText] = useState(filters.text);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // The latest filters and `onChange`, read when the debounce fires.
  const latest = useRef({ filters, onChange });
  useLayoutEffect(() => {
    latest.current = { filters, onChange };
  }, [filters, onChange]);

  const cancel = () => {
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
  };
  useEffect(() => cancel, []);

  /** Applies `value` as the search text, unless its trimmed text is the one already applied. */
  const apply = (value: string) => {
    cancel();
    const { filters: now, onChange: change } = latest.current;
    const trimmed = value.trim();
    if (trimmed !== now.text.trim()) change({ ...now, text: trimmed });
  };

  /** Another choice: the text waiting for its pause goes with it. */
  const choose = (over: Partial<Filters>) => {
    cancel();
    const now = latest.current.filters;
    latest.current.onChange({ ...now, text: text.trim(), ...over });
  };

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter") {
      e.preventDefault();
      apply(e.currentTarget.value);
    } else if (e.key === "Escape") {
      // Clears the text; in an empty field it does nothing, and the focus stays here.
      e.preventDefault();
      if (e.currentTarget.value !== "") {
        setText("");
        apply("");
      }
    }
  };

  // A chosen sender that is no longer a live device (removed, revoked) stops filtering.
  const sender = filters.sender;
  useEffect(() => {
    if (sender === null || devices === null || devices.some((d) => d.id === sender)) return;
    const now = latest.current.filters;
    latest.current.onChange({ ...now, sender: null });
  }, [devices, sender]);

  const clear = () => {
    cancel();
    setText("");
    latest.current.onChange(EMPTY_FILTERS);
    (focusAfterClear ?? inputRef).current?.focus();
  };

  const byName = [...(devices ?? [])].sort((a, b) => a.name.localeCompare(b.name));

  return (
    <div className={`filter-bar filter-bar-${layout}`}>
      <input
        type="search"
        className="search-field"
        aria-label="Search"
        placeholder="Search text and file names"
        maxLength={MAX_QUERY_CHARS}
        enterKeyHint="search"
        autoComplete="off"
        spellCheck={false}
        ref={inputRef}
        value={text}
        onChange={(e) => {
          const value = e.target.value;
          setText(value);
          cancel();
          timer.current = setTimeout(() => apply(value), SEARCH_DEBOUNCE_MS);
        }}
        onKeyDown={onKeyDown}
      />
      <div role="group" aria-label="Type" className="type-chips">
        {TYPE_CHIPS.map((chip) => {
          const on = filters.type === chip.id;
          return (
            <button
              key={chip.id}
              type="button"
              className={on ? "chip chip-on" : "chip"}
              aria-pressed={on}
              onClick={() => {
                if (!on) choose({ type: chip.id });
              }}
            >
              {chip.label}
            </button>
          );
        })}
      </div>
      <select
        className="sender-select"
        aria-label="Sender"
        value={filters.sender ?? ""}
        onChange={(e) => choose({ sender: e.target.value === "" ? null : e.target.value })}
      >
        <option value="">From anyone</option>
        {byName.map((d) => (
          <option key={d.id} value={d.id}>
            {d.id === thisDeviceId ? `${d.name} (this device)` : d.name}
          </option>
        ))}
      </select>
      {isFiltering(filters) && (
        <>
          <span role="status" className="result-count">
            {total === null ? "" : resultCountText(total)}
          </span>
          <button type="button" className="text-btn" onClick={clear}>
            Clear
          </button>
        </>
      )}
    </div>
  );
}
