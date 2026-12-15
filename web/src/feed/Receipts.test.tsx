import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import type { Delivery, DeviceInfo, Item } from "../api/types";
import { controls } from "../test/controls";
import { makeDevice, makeItem } from "../test/factories";
import { Receipts } from "./Receipts";

const THINKPAD = makeDevice({ id: "01JF0000000000000000THINKP", name: "thinkpad", online: false });
const LARK = makeDevice({ id: "01JF00000000000000000LARK0", name: "lark-server", online: true });
const DEVICES: DeviceInfo[] = [THINKPAD, LARK];
const ID = (n: number) => `01JF8Z3Q4X5Y6Z7A8B9C0DEL0${n}`;

function delivery(n: number, over: Partial<Delivery> = {}): Delivery {
  return {
    id: ID(n),
    item_id: "01JFAKEITEM0000000000000000",
    item_label: "report.pdf",
    target: { id: LARK.id, name: "lark-server", kind: "machine" },
    mode: "folder",
    root: "inbox",
    sub: "",
    status: "pending",
    attempt: 1,
    requested_via: "web",
    requested_by: null,
    created_at: "2026-12-14T10:40:00Z",
    updated_at: "2026-12-14T10:40:07Z",
    result: null,
    error: null,
    dismissed: false,
    ...over,
  };
}
const toThinkpad = { target: { id: THINKPAD.id, name: "thinkpad", kind: "machine" as const } };
const delivered = (n: number, placed = ["report.pdf"]) =>
  delivery(n, { status: "delivered", result: { path: "/home/o/Drop/report.pdf", placed, renames: [] } });
const failed = (n: number) =>
  delivery(n, { status: "failed", error: { code: "denied", message: "Drop never writes there." } });

const item = (deliveries: Delivery[]): Item => makeItem({ deliveries });
const lines = () => screen.getAllByRole("listitem");

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

test("one line per delivery, oldest first, each with its state's icon and the C9 words", () => {
  const all = [
    delivery(1),
    delivery(2, toThinkpad),
    delivered(3),
    delivery(4, { status: "delivered", mode: "notify", root: null }),
    failed(5),
    delivery(6, { status: "cancelled", error: { code: "cancelled", message: "The delivery was cancelled." } }),
    delivery(7, { ...toThinkpad, status: "expired", error: { code: "expired", message: "Expired." } }),
  ];
  render(<Receipts item={item(all)} devices={DEVICES} onChanged={vi.fn()} all />);
  expect(lines().map((l) => l.getAttribute("data-state"))).toEqual([
    "progress", "queued", "delivered", "notified", "failed", "cancelled", "expired",
  ]);
  expect(lines().map((l) => l.querySelector(".receipt-text")?.textContent)).toEqual([
    "Sending to lark-server:inbox…",
    "Queued for thinkpad:inbox — thinkpad is offline",
    "Delivered to lark-server:inbox/report.pdf",
    "Shown on lark-server with a notification",
    "Failed on lark-server:inbox — Drop never writes there.",
    "Cancelled — not sent to lark-server:inbox",
    "Expired before thinkpad came online",
  ]);
  for (const line of lines()) {
    // The icon carries the colour; the words never take a status class.
    expect(line.querySelector("svg.receipt-icon")).not.toBeNull();
    expect(line.querySelector(".receipt-text")?.className).toBe("receipt-text");
  }
});

test("failed lines carry Retry, pending and claimed ones Cancel, the rest neither", () => {
  const all = [delivery(1), delivery(2, { status: "claimed" }), failed(3), delivered(4)];
  render(<Receipts item={item(all)} devices={DEVICES} onChanged={vi.fn()} all />);
  const [pending, claimed, fail] = lines();
  expect(within(pending).getByRole("button", { name: "Cancel" })).toBeVisible();
  expect(within(claimed).getByRole("button", { name: "Cancel" })).toBeVisible();
  expect(within(fail).getByRole("button", { name: "Retry" })).toBeVisible();
  expect(screen.getAllByRole("button", { name: /^(Retry|Cancel)$/ })).toHaveLength(3);
});

test("Retry posts {} to the delivery's retry route and passes on the item with the answer in place", async () => {
  const back = delivery(3, { attempt: 2 });
  const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => json(200, back));
  vi.stubGlobal("fetch", fetchMock);
  const onChanged = vi.fn();
  render(<Receipts item={item([delivered(1), failed(3)])} devices={DEVICES} onChanged={onChanged} />);
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Retry" })));
  expect(fetchMock).toHaveBeenCalledTimes(1);
  const [url, init] = fetchMock.mock.calls[0];
  expect(url).toBe(`/api/v1/deliveries/${ID(3)}/retry`);
  expect(init?.method).toBe("POST");
  expect(init?.body).toBe("{}");
  expect(onChanged).toHaveBeenCalledWith(item([delivered(1), back]));
});

test("Cancel posts {} to the delivery's cancel route", async () => {
  const back = delivery(1, { status: "cancelled", error: { code: "cancelled", message: "The delivery was cancelled." } });
  const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => json(200, back));
  vi.stubGlobal("fetch", fetchMock);
  const onChanged = vi.fn();
  render(<Receipts item={item([delivery(1)])} devices={DEVICES} onChanged={onChanged} />);
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Cancel" })));
  const [url, init] = fetchMock.mock.calls[0];
  expect(url).toBe(`/api/v1/deliveries/${ID(1)}/cancel`);
  expect(init?.method).toBe("POST");
  expect(init?.body).toBe("{}");
  expect(onChanged).toHaveBeenCalledWith(item([back]));
});

test("after a Retry the line shows its new state and keeps the focus", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => json(200, delivery(1, { ...toThinkpad, attempt: 2 }))));
  function Live() {
    const [it, setIt] = useState(item([delivery(1, { ...toThinkpad, status: "failed", error: { code: "x", message: "No." } })]));
    return <Receipts item={it} devices={DEVICES} onChanged={setIt} />;
  }
  render(<Live />);
  const retry = screen.getByRole("button", { name: "Retry" });
  retry.focus(); // as a browser's click does
  await act(async () => fireEvent.click(retry));
  const [line] = lines();
  // Never left on the Cancel that replaced Retry, where a second Enter would cancel the retry.
  expect(within(line).getByRole("button", { name: "Cancel" })).not.toHaveFocus();
  expect(line).toHaveAttribute("data-state", "queued");
  expect(line).toHaveTextContent("Queued for thinkpad:inbox — thinkpad is offline");
  expect(line).toHaveFocus();
});

test("clicking a delivered folder line copies the full path, then reads Copied", async () => {
  const writeText = vi.fn(async (_text: string) => {});
  vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
  render(<Receipts item={item([delivered(1), delivery(2, { status: "delivered", mode: "notify", root: null })])} devices={DEVICES} onChanged={vi.fn()} />);
  const [folder, notify] = lines();
  expect(within(notify).queryByRole("button")).toBeNull(); // a notification has no path
  const copy = within(folder).getByRole("button", { name: /^Delivered to lark-server:inbox\/report\.pdf/ });
  await act(async () => fireEvent.click(copy));
  expect(writeText).toHaveBeenCalledWith("/home/o/Drop/report.pdf");
  expect(within(folder).getByRole("status")).toHaveTextContent("Copied");
});

test("five receipts show the newest three and 'and 2 more', which shows them all", () => {
  const all = [1, 2, 3, 4, 5].map((n) => delivered(n, [`f${n}.txt`]));
  render(<Receipts item={item(all)} devices={DEVICES} onChanged={vi.fn()} />);
  expect(lines().map((l) => l.textContent)).toEqual([
    expect.stringContaining("f3.txt"), expect.stringContaining("f4.txt"), expect.stringContaining("f5.txt"),
  ]);
  fireEvent.click(screen.getByRole("button", { name: "and 2 more" }));
  expect(lines()).toHaveLength(5);
  expect(screen.queryByRole("button", { name: /more$/ })).toBeNull();
  expect(lines()[0]).toHaveFocus();
});

test("three receipts show without 'more'; `all` shows any number", () => {
  const { unmount } = render(<Receipts item={item([1, 2, 3].map((n) => delivered(n)))} devices={DEVICES} onChanged={vi.fn()} />);
  expect(lines()).toHaveLength(3);
  expect(screen.queryByRole("button", { name: /more$/ })).toBeNull();
  unmount();
  render(<Receipts item={item([1, 2, 3, 4, 5].map((n) => delivered(n)))} devices={DEVICES} onChanged={vi.fn()} all />);
  expect(lines()).toHaveLength(5);
});

test("no deliveries, no list", () => {
  const { container } = render(<Receipts item={item([])} devices={DEVICES} onChanged={vi.fn()} />);
  expect(container).toBeEmptyDOMElement();
});

describe("one request per press", () => {
  test("two presses on Retry before it re-renders post once; while in flight it is aria-disabled", () => {
    const fetchMock = vi.fn(() => new Promise<Response>(() => {}));
    vi.stubGlobal("fetch", fetchMock);
    render(<Receipts item={item([failed(1)])} devices={DEVICES} onChanged={vi.fn()} />);
    const retry = screen.getByRole("button", { name: "Retry" });
    act(() => {
      retry.click();
      retry.click();
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(retry).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(retry);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  test("a held Enter or Space on Retry and Cancel presses nothing", () => {
    render(<Receipts item={item([failed(1), delivery(2)])} devices={DEVICES} onChanged={vi.fn()} />);
    for (const name of ["Retry", "Cancel"]) {
      const button = screen.getByRole("button", { name });
      expect(fireEvent.keyDown(button, { key: "Enter", repeat: true })).toBe(false);
      expect(fireEvent.keyDown(button, { key: " ", repeat: true })).toBe(false);
      expect(fireEvent.keyDown(button, { key: "Enter" })).toBe(true);
    }
  });

  test("a failed Cancel says why and the button works again", async () => {
    const answers = [
      json(500, { error: { code: "internal", message: "No." } }),
      json(200, delivery(1, { status: "cancelled" })),
    ];
    const fetchMock = vi.fn(async () => answers.shift() as Response);
    vi.stubGlobal("fetch", fetchMock);
    const onChanged = vi.fn();
    render(<Receipts item={item([delivery(1)])} devices={DEVICES} onChanged={onChanged} />);
    const cancel = screen.getByRole("button", { name: "Cancel" });
    await act(async () => fireEvent.click(cancel));
    expect(screen.getByRole("alert")).toHaveTextContent("Couldn't cancel: the server had a problem. Try again.");
    expect(cancel).not.toHaveAttribute("aria-disabled");
    await act(async () => fireEvent.click(cancel));
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(onChanged).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  test("a Retry that never answers gives up after 20 seconds, says so, and Retry works again", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    vi.stubGlobal(
      "fetch",
      vi.fn(
        (_url: string, init?: RequestInit) =>
          new Promise<Response>((_, reject) =>
            init?.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))),
          ),
      ),
    );
    render(<Receipts item={item([failed(1)])} devices={DEVICES} onChanged={vi.fn()} />);
    const retry = screen.getByRole("button", { name: "Retry" });
    fireEvent.click(retry);
    expect(retry).toHaveAttribute("aria-disabled", "true");
    await act(() => vi.advanceTimersByTimeAsync(20_000));
    expect(screen.getByRole("alert")).toHaveTextContent(
      "The Drop server took too long to answer. If nothing changes here, try again.",
    );
    expect(retry).not.toHaveAttribute("aria-disabled");
  });
});

test("every control is a real button", () => {
  render(<Receipts item={item([failed(1), delivery(2), delivered(3)])} devices={DEVICES} onChanged={vi.fn()} />);
  for (const c of controls(screen.getByRole("list"))) expect(c.tagName).toBe("BUTTON");
});

describe("a refused Retry or Cancel (409)", () => {
  function Live({ start }: { start: Delivery }) {
    const [it, setIt] = useState(item([start]));
    return <Receipts item={it} devices={DEVICES} onChanged={setIt} />;
  }

  test("reads the delivery again: a Cancel too late shows the delivered line, without Cancel, focus on the line", async () => {
    const urls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        urls.push(url);
        if (url.endsWith("/cancel")) {
          return json(409, { error: { code: "not_cancellable", message: "Only a delivery not yet finished can be cancelled." } });
        }
        return json(200, delivered(1));
      }),
    );
    render(<Live start={delivery(1)} />);
    const cancel = screen.getByRole("button", { name: "Cancel" });
    cancel.focus();
    await act(async () => fireEvent.click(cancel));
    expect(urls).toEqual([`/api/v1/deliveries/${ID(1)}/cancel`, `/api/v1/deliveries/${ID(1)}`]);
    const [line] = lines();
    expect(line).toHaveAttribute("data-state", "delivered");
    expect(within(line).queryByRole("button", { name: "Cancel" })).toBeNull();
    // The line says what happened instead; the refusal no longer applies to it.
    expect(screen.queryByRole("alert")).toBeNull();
    expect(line).toHaveFocus();
  });

  test("when the delivery read again is unchanged, the button is still there and keeps the focus", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        url.endsWith("/retry") ? json(409, { error: { code: "not_retryable", message: "No." } }) : json(200, failed(1)),
      ),
    );
    render(<Live start={failed(1)} />);
    const retry = screen.getByRole("button", { name: "Retry" });
    retry.focus();
    await act(async () => fireEvent.click(retry));
    expect(screen.getByRole("alert")).toHaveTextContent(/^Couldn't retry: only a failed delivery can be retried/);
    expect(screen.getByRole("button", { name: "Retry" })).toBe(retry);
    expect(retry).toHaveFocus();
  });

  test("when reading it again fails too, the sentence stays and the button works again", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        url.endsWith("/retry")
          ? json(409, { error: { code: "not_retryable", message: "No." } })
          : json(500, { error: { code: "internal", message: "No." } }),
      ),
    );
    render(<Live start={failed(1)} />);
    const retry = screen.getByRole("button", { name: "Retry" });
    await act(async () => fireEvent.click(retry));
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Couldn't retry: only a failed delivery can be retried, while its item is in the feed and its machine is enrolled.",
    );
    expect(retry).not.toHaveAttribute("aria-disabled");
  });
});

test("a line's error sentence goes once the delivery's state changes", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => json(500, { error: { code: "internal", message: "No." } })));
  const { rerender } = render(<Receipts item={item([failed(1)])} devices={DEVICES} onChanged={vi.fn()} />);
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Retry" })));
  expect(screen.getByRole("alert")).toHaveTextContent("Couldn't retry: the server had a problem. Try again.");
  rerender(<Receipts item={item([failed(1)])} devices={DEVICES} onChanged={vi.fn()} />);
  expect(screen.getByRole("alert")).toBeVisible(); // the same state: still relevant
  rerender(<Receipts item={item([delivery(1, { attempt: 2 })])} devices={DEVICES} onChanged={vi.fn()} />);
  expect(screen.queryByRole("alert")).toBeNull();
});

describe("renames, in the preview", () => {
  const renamed = (count: number) =>
    delivery(1, {
      status: "delivered",
      result: {
        path: "/home/o/Drop/out",
        placed: ["out"],
        renames: Array.from({ length: count }, (_, i) => ({ from: `out/CON${i}.txt`, to: `out/_CON${i}.txt` })),
      },
    });
  const preview = (d: Delivery) =>
    render(<Receipts item={item([d])} devices={DEVICES} onChanged={vi.fn()} all renames />);
  const pairs = (c: HTMLElement) => [...c.querySelectorAll(".rename")].map((p) => p.textContent);

  test("none: no count, no list", () => {
    const { container } = preview(renamed(0));
    expect(container.querySelector("details")).toBeNull();
    expect(screen.queryByText(/changed on arrival/)).toBeNull();
  });

  test("some: one line with the count, a closed list of from → to under it", () => {
    const { container } = preview(renamed(3));
    const details = container.querySelector("details") as HTMLDetailsElement;
    expect(details.open).toBe(false);
    expect(details.querySelector("summary")).toHaveTextContent("3 names changed on arrival");
    expect(pairs(container)).toEqual(["out/CON0.txt → out/_CON0.txt", "out/CON1.txt → out/_CON1.txt", "out/CON2.txt → out/_CON2.txt"]);
    expect(within(details).queryByText(/more$/)).toBeNull();
    // Inside the delivered line, below its words.
    expect(lines()[0]).toContainElement(details);
  });

  test("exactly 100: all of them, nothing more", () => {
    const { container } = preview(renamed(100));
    expect(pairs(container)).toHaveLength(100);
    expect(container.querySelector("summary")).toHaveTextContent("100 names changed on arrival");
    expect(screen.queryByText(/^and \d+ more$/)).toBeNull();
  });

  test("more than 100: the first 100, then 'and N more'", () => {
    const { container } = preview(renamed(250));
    expect(pairs(container)).toHaveLength(100);
    expect(pairs(container)[99]).toBe("out/CON99.txt → out/_CON99.txt");
    expect(container.querySelector("summary")).toHaveTextContent("250 names changed on arrival");
    expect(within(container.querySelector("details") as HTMLElement).getByText("and 150 more")).toBeInTheDocument();
  });

  test("names are text, never markup", () => {
    const d = renamed(1);
    d.result!.renames = [{ from: "<img src=x onerror=alert(1)>", to: "_img.txt" }];
    const { container } = preview(d);
    expect(pairs(container)).toEqual(["<img src=x onerror=alert(1)> → _img.txt"]);
    expect(container.querySelector("img")).toBeNull();
  });

  test("a card in the feed does not show them", () => {
    const { container } = render(<Receipts item={item([renamed(3)])} devices={DEVICES} onChanged={vi.fn()} />);
    expect(container.querySelector("details")).toBeNull();
  });
});

test("a delivery in a status this page does not know renders a line, not a blank app", () => {
  const odd = delivery(1, { status: "rejected" as unknown as Delivery["status"] });
  render(<Receipts item={item([odd])} devices={DEVICES} onChanged={vi.fn()} />);
  expect(screen.getByText("lark-server:inbox: rejected")).toBeInTheDocument();
  expect(controls(screen.getByRole("list"))).toEqual([]);
});
