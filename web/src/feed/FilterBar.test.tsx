import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { createRef, useState } from "react";
import type { DeviceInfo } from "../api/types";
import { EMPTY_FILTERS, type Filters } from "../lib/filters";
import { makeDevice } from "../test/factories";
import { FilterBar } from "./FilterBar";

const ME = "01JF0000000000000000000ME0";
const DEVICES: DeviceInfo[] = [
  makeDevice({ id: "01JF0000000000000000THNKPD", name: "thinkpad" }),
  makeDevice({ id: ME, name: "mf-pc", kind: "browser" }),
  makeDevice({ id: "01JF0000000000000000000OTH", name: "iPhone", kind: "phone" }),
  makeDevice({ id: "01JF00000000000000000LARK0", name: "lark-server" }),
];

afterEach(() => {
  vi.useRealTimers();
});

interface Opts {
  filters?: Filters;
  total?: number | null;
  devices?: DeviceInfo[] | null;
  onChange?: (f: Filters) => void;
}

/** A bar whose filters only change when the test re-renders it (`onChange` is a spy). */
function renderFixed({ filters = EMPTY_FILTERS, total = null, devices = DEVICES, onChange = vi.fn() }: Opts = {}) {
  const inputRef = createRef<HTMLInputElement>();
  const props = { filters, onChange, total, devices, thisDeviceId: ME, layout: "bar" as const, inputRef };
  const view = render(<FilterBar {...props} />);
  return {
    ...view,
    onChange,
    inputRef,
    field: screen.getByRole("searchbox", { name: "Search" }) as HTMLInputElement,
    rerenderWith: (over: Partial<typeof props>) => view.rerender(<FilterBar {...props} {...over} />),
  };
}

/** A bar that keeps its own filters, as the shell does. */
function Stateful({ initial = EMPTY_FILTERS, seen }: { initial?: Filters; seen: (f: Filters) => void }) {
  const [filters, setFilters] = useState(initial);
  const inputRef = createRef<HTMLInputElement>();
  return (
    <FilterBar
      filters={filters}
      onChange={(f) => {
        seen(f);
        setFilters(f);
      }}
      total={3}
      devices={DEVICES}
      thisDeviceId={ME}
      layout="panel"
      inputRef={inputRef}
    />
  );
}

test("typing_debounced_300ms", () => {
  const { field, onChange } = renderFixed();
  expect(field).toHaveAttribute("placeholder", "Search text and file names");
  expect(field).toHaveAttribute("maxLength", "200");
  expect(field).toHaveAttribute("enterKeyHint", "search");
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  fireEvent.change(field, { target: { value: "ze" } });
  act(() => vi.advanceTimersByTime(200));
  fireEvent.change(field, { target: { value: "zebra " } });
  act(() => vi.advanceTimersByTime(299));
  expect(onChange).not.toHaveBeenCalled();
  act(() => vi.advanceTimersByTime(1));
  expect(onChange).toHaveBeenCalledTimes(1);
  expect(onChange).toHaveBeenCalledWith({ text: "zebra", type: "all", sender: null });
  // The field keeps what was typed.
  expect(field.value).toBe("zebra ");
});

test("an unchanged trimmed text asks nothing", () => {
  const { field, onChange } = renderFixed({ filters: { ...EMPTY_FILTERS, text: "zebra" } });
  expect(field.value).toBe("zebra");
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  fireEvent.change(field, { target: { value: " zebra  " } });
  act(() => vi.advanceTimersByTime(1000));
  fireEvent.keyDown(field, { key: "Enter" });
  expect(onChange).not.toHaveBeenCalled();
});

test("enter_applies_at_once", () => {
  const { field, onChange } = renderFixed();
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  fireEvent.change(field, { target: { value: "quartz" } });
  fireEvent.keyDown(field, { key: "Enter" });
  expect(onChange).toHaveBeenCalledTimes(1);
  expect(onChange).toHaveBeenCalledWith({ text: "quartz", type: "all", sender: null });
  // The pending debounce is cancelled, not run a second time.
  act(() => vi.advanceTimersByTime(1000));
  expect(onChange).toHaveBeenCalledTimes(1);
});

test("escape_clears_then_keeps_the_focus", () => {
  const { field, onChange } = renderFixed({ filters: { ...EMPTY_FILTERS, text: "zebra" } });
  field.focus();
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  fireEvent.keyDown(field, { key: "Escape" });
  expect(field.value).toBe("");
  expect(onChange).toHaveBeenCalledTimes(1);
  expect(onChange).toHaveBeenCalledWith(EMPTY_FILTERS);
  expect(field).toHaveFocus();
  // Escape in the empty field leaves the focus where it is, not on the page's body.
  fireEvent.keyDown(field, { key: "Escape" });
  expect(field).toHaveFocus();
  expect(onChange).toHaveBeenCalledTimes(1);
  act(() => vi.advanceTimersByTime(1000));
  expect(onChange).toHaveBeenCalledTimes(1);
});

test("Escape while a debounce is pending cancels it", () => {
  const { field, onChange } = renderFixed();
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  fireEvent.change(field, { target: { value: "zeb" } });
  fireEvent.keyDown(field, { key: "Escape" });
  act(() => vi.advanceTimersByTime(1000));
  expect(field.value).toBe("");
  expect(onChange).not.toHaveBeenCalled();
});

test("chips_single_choice_aria_pressed", () => {
  const seen = vi.fn();
  render(<Stateful seen={seen} />);
  const group = screen.getByRole("group", { name: "Type" });
  const chips = within(group).getAllByRole("button");
  expect(chips.map((c) => c.textContent)).toEqual(["All", "Text", "Links", "Images", "Files", "Folders"]);
  const pressed = () => chips.filter((c) => c.getAttribute("aria-pressed") === "true").map((c) => c.textContent);
  expect(pressed()).toEqual(["All"]);
  expect(chips[0]).toHaveClass("chip", "chip-on");
  fireEvent.click(within(group).getByRole("button", { name: "Images" }));
  expect(pressed()).toEqual(["Images"]);
  expect(seen).toHaveBeenLastCalledWith({ text: "", type: "images", sender: null });
  expect(within(group).getByRole("button", { name: "Images" })).toHaveClass("chip-on");
  expect(chips[0]).not.toHaveClass("chip-on");
  fireEvent.click(within(group).getByRole("button", { name: "Folders" }));
  expect(pressed()).toEqual(["Folders"]);
  fireEvent.click(within(group).getByRole("button", { name: "Folders" }));
  expect(pressed()).toEqual(["Folders"]);
});

test("a chip pressed while the text waits for its debounce takes the text along", () => {
  const { field, onChange } = renderFixed();
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  fireEvent.change(field, { target: { value: "zebra" } });
  fireEvent.click(screen.getByRole("button", { name: "Text" }));
  expect(onChange).toHaveBeenCalledWith({ text: "zebra", type: "text", sender: null });
  act(() => vi.advanceTimersByTime(1000));
  expect(onChange).toHaveBeenCalledTimes(1);
});

test("sender_lists_devices_this_one_marked", () => {
  const seen = vi.fn();
  render(<Stateful seen={seen} />);
  const select = screen.getByRole("combobox", { name: "Sender" }) as HTMLSelectElement;
  expect(select).toHaveClass("sender-select");
  expect([...select.options].map((o) => o.textContent)).toEqual([
    "From anyone",
    "iPhone",
    "lark-server",
    "mf-pc (this device)",
    "thinkpad",
  ]);
  expect(select.value).toBe("");
  fireEvent.change(select, { target: { value: "01JF00000000000000000LARK0" } });
  expect(seen).toHaveBeenLastCalledWith({ text: "", type: "all", sender: "01JF00000000000000000LARK0" });
  expect(select.value).toBe("01JF00000000000000000LARK0");
  fireEvent.change(select, { target: { value: "" } });
  expect(seen).toHaveBeenLastCalledWith(EMPTY_FILTERS);
});

test("removed_sender_resets", () => {
  const filters = { ...EMPTY_FILTERS, text: "notes", sender: "01JF00000000000000000LARK0" };
  const { onChange, rerenderWith } = renderFixed({ filters });
  expect(onChange).not.toHaveBeenCalled();
  // While the devices are loading again, the choice stays.
  rerenderWith({ devices: null });
  expect(onChange).not.toHaveBeenCalled();
  rerenderWith({ devices: DEVICES.filter((d) => d.name !== "lark-server") });
  expect(onChange).toHaveBeenCalledTimes(1);
  expect(onChange).toHaveBeenCalledWith({ ...filters, sender: null });
});

test("clear_resets_and_focuses_field", () => {
  const seen = vi.fn();
  render(<Stateful seen={seen} initial={{ text: "zebra", type: "images", sender: ME }} />);
  const field = screen.getByRole("searchbox", { name: "Search" }) as HTMLInputElement;
  expect(field.value).toBe("zebra");
  fireEvent.click(screen.getByRole("button", { name: "Clear" }));
  expect(seen).toHaveBeenLastCalledWith(EMPTY_FILTERS);
  expect(field.value).toBe("");
  expect(field).toHaveFocus();
  expect(screen.getByRole("button", { name: "All" })).toHaveAttribute("aria-pressed", "true");
  expect((screen.getByRole("combobox", { name: "Sender" }) as HTMLSelectElement).value).toBe("");
  expect(screen.queryByRole("button", { name: "Clear" })).toBeNull();
});

test("count_and_clear_hidden_when_not_filtering", () => {
  const { rerenderWith } = renderFixed({ total: 3 });
  expect(screen.queryByRole("status")).toBeNull();
  expect(screen.queryByRole("button", { name: "Clear" })).toBeNull();

  rerenderWith({ filters: { ...EMPTY_FILTERS, type: "text" }, total: null });
  const status = screen.getByRole("status");
  expect(status).toHaveClass("result-count");
  expect(status).toHaveTextContent("");
  expect(screen.getByRole("button", { name: "Clear" })).toHaveClass("text-btn");
  rerenderWith({ filters: { ...EMPTY_FILTERS, type: "text" }, total: 1 });
  expect(screen.getByRole("status")).toHaveTextContent("1 item");
  rerenderWith({ filters: { ...EMPTY_FILTERS, type: "text" }, total: 12 });
  expect(screen.getByRole("status")).toHaveTextContent("12 items");
});

test("the field is the ref the shell focuses; the layout names its class", () => {
  const { inputRef, field, container } = renderFixed();
  expect(inputRef.current).toBe(field);
  expect(field).toHaveClass("search-field");
  expect(container.querySelector(".filter-bar.filter-bar-bar")).not.toBeNull();
});
