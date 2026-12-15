import { act, fireEvent, render, screen, within } from "@testing-library/react";
import type { RegisteredMe } from "../device/DeviceGate";
import { ComposerContext, draggedCard, endCardDrag, startCardDrag, type ComposerApi } from "../feed/ComposerContext";
import { ItemCard } from "../feed/ItemCard";
import { makeDelivery, makeDevice, makeItem, makeMe } from "../test/factories";
import { PhoneIcon } from "../ui/icons";
import { MachineList } from "./MachineList";

const MF_PC = makeDevice({ id: "01JF00000000000000000MFPC0", name: "mf-pc", online: true });
const THINKPAD = makeDevice({ id: "01JF0000000000000000THINKP", name: "thinkpad", online: false });
const LARK = makeDevice({ id: "01JF00000000000000000LARK0", name: "lark-server", online: true });
const IPHONE = makeDevice({ id: "01JF0000000000000000IPHONE", name: "iPhone", kind: "phone", online: null });
const CHROME = makeDevice({ id: "01JF0000000000000000CHROME", name: "Linux – Chrome", kind: "browser", online: null });
const DEVICES = [THINKPAD, MF_PC, IPHONE, LARK, CHROME];

/** This browser is on mf-pc. */
const ME: RegisteredMe = { ...makeMe(), device: { id: MF_PC.id, name: "mf-pc", kind: "machine" } };

beforeEach(() => history.replaceState(null, "", "/"));

function list(over: Partial<Parameters<typeof MachineList>[0]> = {}) {
  const props = {
    id: "test",
    me: ME,
    devices: DEVICES,
    error: false,
    onRetry: vi.fn(),
    onNavigate: vi.fn(),
    ...over,
  };
  render(<MachineList {...props} />);
  return props;
}

/** The desktop sidebar's list: drop targets, inside a composer that records what it is given. */
function dropList(over: Partial<Parameters<typeof MachineList>[0]> = {}) {
  const composer: ComposerApi = { sendDropped: vi.fn(), setTarget: vi.fn(), sendFiles: vi.fn() };
  const props = { id: "test", me: ME, devices: DEVICES, error: false, onRetry: vi.fn(), onNavigate: vi.fn(), dropTargets: true, ...over };
  render(
    <ComposerContext value={composer}>
      <MachineList {...props} />
    </ComposerContext>,
  );
  return { ...props, composer };
}

const HINT = "Drop on a machine to send it to its inbox.";
const machineRows = () => within(screen.getByRole("list", { name: "Machines" })).getAllByRole("link");
const filesDrag = () => ({ types: ["Files"], items: [], files: [new File(["a"], "a.txt")] });
/** What a drop carries under the card type; it may come from another page. */
const carrying = (id: string) => ({ types: ["application/x-drop-item"], getData: (t: string) => (t === "application/x-drop-item" ? id : "") });
/** A card of this tab being dragged: its `dragstart` recorded the id. */
const cardDrag = (id: string) => {
  startCardDrag(id);
  return carrying(id);
};
const CARD = "01JF8Z3Q4X5Y6Z7A8B9C0D1E2F";
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
/** `POST /items/{id}/deliveries` answered: the delivery to thinkpad's inbox, just asked for. */
const sentAnswer = (machine = THINKPAD) =>
  json(201, { delivery: makeDelivery({ target: { id: machine.id, name: machine.name, kind: "machine" } }), item: makeItem({ id: CARD }) });

test("machines are listed by name, each a link to its page with a presence dot", () => {
  list();
  const machines = screen.getByRole("list", { name: "Machines" });
  const rows = within(machines).getAllByRole("link");
  expect(rows.map((r) => r.getAttribute("href"))).toEqual([
    "#/machine/lark-server",
    "#/machine/mf-pc",
    "#/machine/thinkpad",
  ]);
  // Filled for online, hollow for offline; the word "offline" follows the name of an offline one.
  expect(rows.map((r) => r.querySelector(".dot")?.className)).toEqual([
    "dot dot-online",
    "dot dot-online",
    "dot dot-offline",
  ]);
  expect(rows[0]).not.toHaveTextContent("offline");
  expect(rows[2]).toHaveTextContent(/^thinkpad offline$/);
  // The dot has a text alternative; "offline" is already said in words.
  expect(within(machines).getByRole("link", { name: "lark-server online" })).toBe(rows[0]);
  expect(within(machines).getByRole("link", { name: "thinkpad offline" })).toBe(rows[2]);
  expect(rows[0].querySelector(".dot")).toHaveAttribute("aria-hidden", "true");
});

test('"this device" marks the machine this browser is on', () => {
  list();
  const row = screen.getByRole("link", { name: /^mf-pc/ });
  expect(row).toHaveTextContent(/^mf-pc this device online$/);
  expect(screen.getAllByText("this device")).toHaveLength(1);
});

test("a phone is listed under Phones and tablets with the phone icon and no link; a browser is not listed", () => {
  list();
  const phones = screen.getByRole("list", { name: "Phones and tablets" });
  expect(within(phones).getAllByRole("listitem").map((r) => r.textContent)).toEqual(["iPhone"]);
  expect(within(phones).queryAllByRole("link")).toHaveLength(0);
  const icon = render(<PhoneIcon />).container.innerHTML;
  expect(within(phones).getByRole("listitem").querySelector("svg")?.outerHTML).toBe(icon);
  expect(screen.queryByText("Linux – Chrome")).toBeNull();
});

test("Phones and tablets is left out when there are none", () => {
  list({ devices: [THINKPAD] });
  expect(screen.getByRole("list", { name: "Machines" })).toBeVisible();
  expect(screen.queryByText("Phones and tablets")).toBeNull();
});

test("no machines yet says so", () => {
  list({ devices: [IPHONE] });
  expect(screen.getByText("No machines yet.")).toBeVisible();
});

test("a connector device is not a machine", () => {
  const connector = makeDevice({ id: "01JF0000000000000000CNNCTR", kind: "connector", name: "Claude (claude.ai)", online: null });
  list({ devices: [...DEVICES, connector] });
  expect(machineRows().map((r) => r.getAttribute("href"))).toEqual([
    "#/machine/lark-server",
    "#/machine/mf-pc",
    "#/machine/thinkpad",
  ]);
  expect(screen.queryByText("Claude (claude.ai)")).toBeNull();
  expect(within(screen.getByRole("list", { name: "Phones and tablets" })).getAllByRole("listitem")).toHaveLength(1);
});

test("the iPhone Shortcut is neither a machine nor a phone", () => {
  const shortcut = makeDevice({ id: "01JF0000000000000000SHRTCT", kind: "shortcut", name: "iPhone Shortcut", online: null });
  list({ devices: [...DEVICES, shortcut] });
  expect(machineRows()).toHaveLength(3);
  expect(screen.queryByText("iPhone Shortcut")).toBeNull();
  expect(within(screen.getByRole("list", { name: "Phones and tablets" })).getAllByRole("listitem")).toHaveLength(1);
});

test("a connector alone is no machine yet, and no phone", () => {
  list({ devices: [makeDevice({ id: "01JF0000000000000000CNNCTR", kind: "connector", name: "Claude (claude.ai)", online: null })] });
  expect(screen.getByText("No machines yet.")).toBeVisible();
  expect(screen.queryByText("Phones and tablets")).toBeNull();
  expect(screen.queryByText("Claude (claude.ai)")).toBeNull();
});

test("the machine shown now is the current row", () => {
  list({ current: "thinkpad" });
  expect(screen.getByRole("link", { name: "thinkpad offline" })).toHaveAttribute("aria-current", "page");
  expect(screen.getByRole("link", { name: "lark-server online" })).not.toHaveAttribute("aria-current");
});

test("following a row navigates in the app (and tells the caller); a modified click is left to the browser", () => {
  const onOpen = vi.fn();
  const props = list({ onOpen });
  const row = screen.getByRole("link", { name: "thinkpad offline" });
  expect(fireEvent.click(row)).toBe(false); // default prevented
  expect(props.onNavigate).toHaveBeenCalledWith({ view: "machine", name: "thinkpad" });
  expect(onOpen).toHaveBeenCalledOnce();

  expect(fireEvent.click(row, { ctrlKey: true })).toBe(true);
  expect(props.onNavigate).toHaveBeenCalledOnce();
});

test("while the first load runs it says Loading…", () => {
  list({ devices: null });
  expect(screen.getByText("Loading…")).toBeVisible();
});

test("a failing /devices shows Couldn't load your devices. and Try again refetches", () => {
  const props = list({ devices: null, error: true });
  expect(screen.queryByText("Loading…")).toBeNull();
  expect(screen.getByText("Couldn't load your devices.")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(props.onRetry).toHaveBeenCalledOnce();
});

test("a failed refresh keeps the last list and offers Try again under it", () => {
  list({ error: true });
  expect(screen.getByRole("list", { name: "Machines" })).toBeVisible();
  expect(screen.getByText("Couldn't load your devices.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Try again" })).toBeVisible();
});

test("devices are sorted by name ignoring case (phones may have capitals)", () => {
  list({
    devices: [
      makeDevice({ id: "01JF00000000000000000TAB00", name: "Tab S10", kind: "phone", online: null }),
      makeDevice({ id: "01JF0000000000000000IPHONE", name: "iPhone", kind: "phone", online: null }),
    ],
  });
  const rows = within(screen.getByRole("list", { name: "Phones and tablets" })).getAllByRole("listitem");
  expect(rows.map((r) => r.textContent)).toEqual(["iPhone", "Tab S10"]);
});

describe("on desktop, machines are drop targets while a drag is in progress", () => {
  afterEach(() => {
    endCardDrag();
    vi.unstubAllGlobals();
  });

  test("a dragenter with files on the window marks every machine row and shows the hint; the drag ending takes both away", () => {
    dropList();
    expect(screen.queryByText(HINT)).toBeNull();
    fireEvent.dragEnter(window, { dataTransfer: filesDrag() });
    expect(machineRows().every((r) => r.classList.contains("drop-target"))).toBe(true);
    expect(screen.getByText(HINT)).toBeVisible();
    // The hint is under the list.
    const list = screen.getByRole("list", { name: "Machines" });
    expect(list.compareDocumentPosition(screen.getByText(HINT)) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.dragLeave(window, { dataTransfer: filesDrag() });
    expect(machineRows().some((r) => r.classList.contains("drop-target"))).toBe(false);
    expect(screen.queryByText(HINT)).toBeNull();
  });

  test("a card drag marks them too, and its end (dropped anywhere, or given up) clears them", () => {
    dropList();
    fireEvent.dragEnter(window, { dataTransfer: cardDrag(CARD) });
    expect(machineRows().every((r) => r.classList.contains("drop-target"))).toBe(true);
    fireEvent.dragEnd(window);
    expect(screen.queryByText(HINT)).toBeNull();
    fireEvent.dragEnter(window, { dataTransfer: filesDrag() });
    fireEvent.drop(window, { dataTransfer: filesDrag() });
    expect(screen.queryByText(HINT)).toBeNull();
  });

  test("a drag of anything else (text, a link) marks nothing; the phone's list is never a drop target", () => {
    dropList();
    fireEvent.dragEnter(window, { dataTransfer: { types: ["text/plain", "text/uri-list"] } });
    expect(screen.queryByText(HINT)).toBeNull();
    expect(machineRows()[0]).not.toHaveClass("drop-target");
  });

  test("the menu sheet's list (no dropTargets) ignores drags", () => {
    list();
    fireEvent.dragEnter(window, { dataTransfer: filesDrag() });
    expect(screen.queryByText(HINT)).toBeNull();
    expect(machineRows()[0]).not.toHaveClass("drop-target");
  });

  test("a row accepts the drag (dragover is cancelled, a copy)", () => {
    dropList();
    const dataTransfer = { ...filesDrag(), dropEffect: "none" };
    expect(fireEvent.dragOver(screen.getByRole("link", { name: "thinkpad offline" }), { dataTransfer })).toBe(false);
    expect(dataTransfer.dropEffect).toBe("copy");
    expect(fireEvent.dragOver(screen.getByRole("link", { name: "thinkpad offline" }), { dataTransfer: { types: ["text/plain"] } })).toBe(true);
  });

  test("files dropped on thinkpad go to sendDropped with thinkpad › inbox, and the drop goes no further", () => {
    const { composer } = dropList();
    const onWindow = vi.fn();
    window.addEventListener("drop", onWindow);
    const dataTransfer = filesDrag();
    fireEvent.dragEnter(window, { dataTransfer });
    const dropped = fireEvent.drop(screen.getByRole("link", { name: "thinkpad offline" }), { dataTransfer });
    window.removeEventListener("drop", onWindow);
    expect(dropped).toBe(false); // default prevented: the browser does not open the file
    expect(composer.sendDropped).toHaveBeenCalledOnce();
    expect(composer.sendDropped).toHaveBeenCalledWith(dataTransfer, {
      kind: "machine", id: THINKPAD.id, name: "thinkpad", mode: "folder", root: "inbox",
    });
    // The composer's window listener never sees it, so the files are not also sent to the feed.
    expect(onWindow).not.toHaveBeenCalled();
    expect(screen.queryByText(HINT)).toBeNull();
  });

  test("a card dropped on thinkpad posts /items/<id>/deliveries to its inbox", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => sentAnswer());
    vi.stubGlobal("fetch", fetchMock);
    const { composer } = dropList();
    const row = screen.getByRole("link", { name: "thinkpad offline" });
    await act(async () => fireEvent.drop(row, { dataTransfer: cardDrag(CARD) }));
    expect(fetchMock).toHaveBeenCalledOnce();
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(`/api/v1/items/${CARD}/deliveries`);
    expect(init?.method).toBe("POST");
    expect(JSON.parse(init?.body as string)).toEqual({ to: THINKPAD.id, mode: "folder", root: "inbox", sub: "" });
    expect(composer.sendDropped).not.toHaveBeenCalled();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  test("a card dropped on an offline machine says at once, from the answer, that it is queued; announced politely", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => sentAnswer()));
    dropList();
    await act(async () => fireEvent.drop(screen.getByRole("link", { name: "thinkpad offline" }), { dataTransfer: cardDrag(CARD) }));
    const said = screen.getByText("Queued for thinkpad:inbox — thinkpad is offline");
    expect(said).toHaveAttribute("role", "status");
    expect(screen.getByRole("list", { name: "Machines" }).compareDocumentPosition(said) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // Dismissed, or taken away by the next drag.
    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText(/Queued for/)).toBeNull();
  });

  test("a card dropped on an online machine says it is sending, as its receipt does; the next drag takes that away", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => sentAnswer(LARK)));
    dropList();
    await act(async () => fireEvent.drop(screen.getByRole("link", { name: "lark-server online" }), { dataTransfer: cardDrag(CARD) }));
    expect(screen.getByText("Sending to lark-server:inbox…")).toHaveAttribute("role", "status");
    fireEvent.dragEnter(window, { dataTransfer: filesDrag() });
    expect(screen.queryByText("Sending to lark-server:inbox…")).toBeNull();
  });

  test("the same card dropped on the same machine again while the first request runs sends nothing more", async () => {
    let answer: (r: Response) => void = () => {};
    const fetchMock = vi.fn(() => new Promise<Response>((done) => (answer = done)));
    vi.stubGlobal("fetch", fetchMock);
    dropList();
    const row = () => screen.getByRole("link", { name: "thinkpad offline" });
    await act(async () => fireEvent.drop(row(), { dataTransfer: cardDrag(CARD) }));
    expect(row()).toHaveAttribute("aria-busy", "true");
    await act(async () => fireEvent.drop(row(), { dataTransfer: cardDrag(CARD) }));
    expect(fetchMock).toHaveBeenCalledOnce();
    await act(async () => answer(sentAnswer()));
    expect(row()).not.toHaveAttribute("aria-busy");
    expect(screen.getAllByText("Queued for thinkpad:inbox — thinkpad is offline")).toHaveLength(1);
    // Answered: dropping it again is a new request (a second copy, as asked).
    await act(async () => fireEvent.drop(row(), { dataTransfer: cardDrag(CARD) }));
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  test("a card dragged by its picture (Files as well) is still the card", async () => {
    const fetchMock = vi.fn(async () => sentAnswer());
    vi.stubGlobal("fetch", fetchMock);
    const { composer } = dropList();
    const dataTransfer = { ...cardDrag(CARD), types: ["application/x-drop-item", "Files"] };
    await act(async () => fireEvent.drop(screen.getByRole("link", { name: "thinkpad offline" }), { dataTransfer }));
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(composer.sendDropped).not.toHaveBeenCalled();
  });

  test("a machine removed meanwhile (in another tab): a sentence, no crash, and it can be dismissed", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => json(422, { error: { code: "bad_target", message: "No such machine.", machines: ["lark-server"] } })),
    );
    dropList();
    await act(async () =>
      fireEvent.drop(screen.getByRole("link", { name: "thinkpad offline" }), { dataTransfer: cardDrag(CARD) }),
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Couldn't send: thinkpad is no longer one of your machines.");
    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  test("a card deleted meanwhile: a sentence", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(404, { error: { code: "not_found", message: "No such item." } })));
    dropList();
    await act(async () =>
      fireEvent.drop(screen.getByRole("link", { name: "thinkpad offline" }), { dataTransfer: cardDrag(CARD) }),
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Couldn't send: this item is no longer in the feed.");
  });

  test("a machine without an inbox folder: a sentence naming the keyboard ways, and nothing is sent", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const noInbox = makeDevice({
      id: "01JF00000000000000000LARK0",
      name: "lark-server",
      online: true,
      agent: { version: "0.3.0", platform: "linux", runs_as: "systemd", home: "/home/o", roots: [{ alias: "downloads", path: "/home/o/Downloads", configured: "~/Downloads" }] },
    });
    const { composer } = dropList({ devices: [noInbox, THINKPAD] });
    const row = screen.getByRole("link", { name: "lark-server online" });
    await act(async () => fireEvent.drop(row, { dataTransfer: filesDrag() }));
    await act(async () => fireEvent.drop(row, { dataTransfer: cardDrag(CARD) }));
    expect(composer.sendDropped).not.toHaveBeenCalled();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveTextContent(
      'Couldn\'t send: lark-server has no inbox folder. Pick one of its folders with "Send to…" or the "To:" button.',
    );
  });

  test("a new drag takes an old sentence away", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(404, { error: { code: "not_found", message: "No such item." } })));
    dropList();
    await act(async () =>
      fireEvent.drop(screen.getByRole("link", { name: "thinkpad offline" }), { dataTransfer: cardDrag(CARD) }),
    );
    expect(screen.getByRole("alert")).toBeVisible();
    fireEvent.dragEnter(window, { dataTransfer: filesDrag() });
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("security: a dropped card id is used only when it is this tab's dragged card, and a ULID", () => {
  let fetchMock: ReturnType<typeof vi.fn>;
  beforeEach(() => {
    fetchMock = vi.fn(async () => sentAnswer());
    vi.stubGlobal("fetch", fetchMock);
  });
  afterEach(() => {
    endCardDrag();
    vi.unstubAllGlobals();
  });
  const dropOn = async (dataTransfer: object) =>
    act(async () => fireEvent.drop(screen.getByRole("link", { name: "thinkpad offline" }), { dataTransfer }));

  test("a drop from another page carrying ../../devices under the card type makes no request and says nothing", async () => {
    const { composer } = dropList();
    await dropOn(carrying("../../devices"));
    expect(fetchMock).not.toHaveBeenCalled();
    expect(composer.sendDropped).not.toHaveBeenCalled();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  test("a path-like value is refused even if it is what this tab says it dragged", async () => {
    dropList();
    await dropOn(cardDrag("../../devices"));
    expect(fetchMock).not.toHaveBeenCalled();
  });

  test("a valid-looking id that is not the card being dragged makes no request", async () => {
    dropList();
    startCardDrag(CARD);
    await dropOn(carrying("01JF8Z3Q4X5Y6Z7A8B9C0D1E2G"));
    expect(fetchMock).not.toHaveBeenCalled();
  });

  test("a card drop ends the recorded drag: the same value dropped again makes no request", async () => {
    dropList();
    await dropOn(cardDrag(CARD));
    expect(fetchMock).toHaveBeenCalledOnce();
    await dropOn(carrying(CARD));
    expect(fetchMock).toHaveBeenCalledOnce();
  });

  test("a card unmounted mid-drag leaves nothing recorded: a later drag with the card type lights no row and sends nothing", async () => {
    const { composer } = dropList();
    const card = render(<ItemCard item={makeItem({ id: CARD })} devices={DEVICES} thisDeviceId={MF_PC.id} wide onOpen={() => {}} />);
    fireEvent.dragStart(card.getByTestId("item-card"), { dataTransfer: { setData: () => {}, effectAllowed: "all" } });
    card.unmount();
    for (const dataTransfer of [carrying(CARD), { ...carrying(CARD), types: ["application/x-drop-item", "Files"] }]) {
      fireEvent.dragEnter(window, { dataTransfer });
      expect(screen.queryByText(HINT)).toBeNull();
      expect(machineRows().some((r) => r.classList.contains("drop-target"))).toBe(false);
      await dropOn(dataTransfer);
    }
    expect(fetchMock).not.toHaveBeenCalled();
    expect(composer.sendDropped).not.toHaveBeenCalled();
  });

  test("a drop anywhere else on the page, or the drag's end reaching the window, clears the recorded card", () => {
    startCardDrag(CARD);
    fireEvent.drop(document.body, { dataTransfer: carrying(CARD) });
    expect(draggedCard()).toBeNull();
    startCardDrag(CARD);
    fireEvent.dragEnd(document.body);
    expect(draggedCard()).toBeNull();
  });

  test("a drag with the card type that did not start in this tab does not light the rows", () => {
    dropList();
    fireEvent.dragEnter(window, { dataTransfer: carrying(CARD) });
    expect(screen.queryByText(HINT)).toBeNull();
  });
});
