import { act, fireEvent, render, screen, within } from "@testing-library/react";
import type { Delivery } from "../api/types";
import { Notices } from "./Notices";

const ID = (n: number) => `01JF8Z3Q4X5Y6Z7A8B9C0DEL0${n}`;
const LIST = "/api/v1/deliveries?status=expired&dismissed=false";

function expired(n: number, over: Partial<Delivery> = {}): Delivery {
  return {
    id: ID(n),
    item_id: null,
    item_label: "report.pdf",
    target: { id: "01JF0000000000000000THINKP", name: "thinkpad", kind: "machine" },
    mode: "folder",
    root: "inbox",
    sub: "",
    status: "expired",
    attempt: 1,
    requested_via: "web",
    requested_by: null,
    created_at: "2026-12-14T10:40:00Z",
    updated_at: "2027-01-13T10:40:00Z",
    result: null,
    error: { code: "expired", message: "The item expired before the machine came online." },
    dismissed: false,
    ...over,
  };
}

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
let listed: Delivery[];
let dismiss: (id: string) => Promise<Response>;
let fetchMock: ReturnType<typeof vi.fn<(url: string, init?: RequestInit) => Promise<Response>>>;

beforeEach(() => {
  listed = [expired(1)];
  dismiss = async (id) => json(200, { ...listed.find((d) => d.id === id), dismissed: true });
  fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === LIST) return json(200, { deliveries: listed, next_before: null });
    const m = /^\/api\/v1\/deliveries\/(\w+)\/dismissed$/.exec(url);
    if (m && init?.method === "PUT") return dismiss(m[1]);
    return new Response(null, { status: 404 });
  });
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

/** A notice line by its whole text (the label sits in its own element). */
const notice = (text: string) => (_: string, el: Element | null) =>
  (el?.classList.contains("notice-text") ?? false) && el?.textContent === text;

const dismissCalls = () => fetchMock.mock.calls.filter(([, init]) => init?.method === "PUT");

test("one expired delivery: one line naming the item and the machine, with Dismiss", async () => {
  render(<Notices refreshKey={0} />);
  const line = await screen.findByText(notice("Not delivered: “report.pdf” expired before thinkpad came online."));
  expect(line).toBeVisible();
  expect(fetchMock).toHaveBeenCalledWith(LIST, expect.anything());
  expect(screen.getByRole("button", { name: "Dismiss" })).toBeVisible();
});

test("Dismiss sends PUT …/dismissed with {} and removes the line", async () => {
  render(<Notices refreshKey={0} />);
  const button = await screen.findByRole("button", { name: "Dismiss" });
  await act(async () => fireEvent.click(button));
  const [[url, init]] = dismissCalls();
  expect(url).toBe(`/api/v1/deliveries/${ID(1)}/dismissed`);
  expect(init?.body).toBe("{}");
  expect(screen.queryByText(/^Not delivered:/)).toBeNull();
  expect(screen.queryByRole("region", { name: "Notices" })).toBeNull();
});

test("dismissing one moves focus to the next notice's Dismiss", async () => {
  listed = [expired(1), expired(2, { item_label: "notes.txt" })];
  render(<Notices refreshKey={0} />);
  const [first] = await screen.findAllByRole("button", { name: "Dismiss" });
  first.focus();
  await act(async () => fireEvent.click(first));
  const [remaining] = screen.getAllByRole("listitem");
  expect(remaining).toHaveTextContent("“notes.txt”");
  expect(within(remaining).getByRole("button", { name: "Dismiss" })).toHaveFocus();
});

test("nothing expired, nothing shown", async () => {
  listed = [];
  const { container } = render(<Notices refreshKey={0} />);
  await act(async () => {});
  expect(container).toBeEmptyDOMElement();
});

test("a new refreshKey (a delivery.expired event) fetches the list again", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  listed = [];
  const { rerender } = render(<Notices refreshKey={0} />);
  await act(() => vi.advanceTimersByTimeAsync(0));
  listed = [expired(1)];
  rerender(<Notices refreshKey={1} />);
  await act(() => vi.advanceTimersByTimeAsync(500));
  expect(screen.getByText(notice("Not delivered: “report.pdf” expired before thinkpad came online."))).toBeVisible();
  expect(fetchMock.mock.calls.filter(([url]) => url === LIST)).toHaveLength(2);
});

test("two presses on Dismiss before it re-renders send one request; a held key presses nothing", async () => {
  let answer: (r: Response) => void = () => {};
  dismiss = () => new Promise((resolve) => (answer = resolve));
  render(<Notices refreshKey={0} />);
  const button = await screen.findByRole("button", { name: "Dismiss" });
  expect(fireEvent.keyDown(button, { key: "Enter", repeat: true })).toBe(false);
  act(() => {
    button.click();
    button.click();
  });
  expect(dismissCalls()).toHaveLength(1);
  expect(button).toHaveAttribute("aria-disabled", "true");
  await act(async () => answer(json(200, { ...expired(1), dismissed: true })));
  expect(screen.queryByRole("button", { name: "Dismiss" })).toBeNull();
});

test("a refused Dismiss says why, keeps the line, and Dismiss works again", async () => {
  const answers = [json(500, { error: { code: "internal", message: "No." } })];
  dismiss = async (id) => answers.shift() ?? json(200, { ...expired(1), id, dismissed: true });
  render(<Notices refreshKey={0} />);
  const button = await screen.findByRole("button", { name: "Dismiss" });
  await act(async () => fireEvent.click(button));
  expect(screen.getByRole("alert")).toHaveTextContent("Couldn't dismiss: the server had a problem. Try again.");
  expect(button).not.toHaveAttribute("aria-disabled");
  await act(async () => fireEvent.click(button));
  expect(screen.queryByText(/^Not delivered:/)).toBeNull();
});

test("dismissing the last notice hands the focus on (onEmptied); without the focus it is left alone", async () => {
  const onEmptied = vi.fn();
  const { unmount } = render(<Notices refreshKey={0} onEmptied={onEmptied} />);
  const button = await screen.findByRole("button", { name: "Dismiss" });
  button.focus();
  await act(async () => fireEvent.click(button));
  expect(onEmptied).toHaveBeenCalledTimes(1);
  unmount();

  render(<Notices refreshKey={0} onEmptied={onEmptied} />);
  const other = await screen.findByRole("button", { name: "Dismiss" });
  await act(async () => fireEvent.click(other)); // a pointer press that left the focus elsewhere
  expect(onEmptied).toHaveBeenCalledTimes(1);
});

// Final fix wave, C5: a label can start a text, and a text can hold a bidi override (U+202E).
test("the item's label sits in its own bdi, so its bidi controls stay inside it", async () => {
  listed = [expired(1, { item_label: "\u202Eevil text" })];
  render(<Notices refreshKey={0} />);
  const line = await screen.findByText((_, el) => el?.classList.contains("notice-text") ?? false);
  const isolated = line.querySelector("bdi");
  expect(isolated?.textContent).toBe("\u202Eevil text");
  expect(line.textContent).toBe("Not delivered: “\u202Eevil text” expired before thinkpad came online.");
});
