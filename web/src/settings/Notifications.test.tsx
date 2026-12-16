import { fireEvent, render, screen, within } from "@testing-library/react";
import { pushEnv, stubPush } from "../test/push";
import { Notifications } from "./Notifications";

afterEach(() => pushEnv.restore());

const toggle = () => screen.findByRole("button", { name: "Notifications" });

test("switch_reflects_server_subscribed", async () => {
  stubPush({ permission: "granted", subscribed: true });
  const { unmount } = render(<Notifications />);
  expect(await toggle()).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByText("On. This device is told about what is ticked below.")).toBeVisible();
  unmount();

  stubPush({ permission: "granted", subscribed: false });
  render(<Notifications />);
  expect(await toggle()).toHaveAttribute("aria-pressed", "false");
  expect(screen.getByText("Off. Items sent to this device wait in the feed.")).toBeVisible();
});

test("test_button_only_when_on", async () => {
  const env = stubPush({ permission: "granted", subscribed: false });
  render(<Notifications />);
  const sw = await toggle();
  expect(screen.queryByRole("button", { name: "Send a test notification" })).toBeNull();

  fireEvent.click(sw);
  await vi.waitFor(() => expect(sw).toHaveAttribute("aria-pressed", "true"));
  expect(env.order).toContain("PUT /push/subscription");
  fireEvent.click(screen.getByRole("button", { name: "Send a test notification" }));
  expect(await screen.findByText("Test notification: 1 failed.")).toBeVisible();

  fireEvent.click(sw);
  await vi.waitFor(() => expect(sw).toHaveAttribute("aria-pressed", "false"));
  expect(env.order.at(-1)).toBe("POST /push/unsubscribe");
  expect(screen.queryByRole("button", { name: "Send a test notification" })).toBeNull();
});

test("no switch where it cannot work: each state says why in one line", async () => {
  stubPush({
    ua: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1",
    pushManager: false,
  });
  const { unmount } = render(<Notifications />);
  expect(await screen.findByText(/Add to Home Screen/)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Notifications" })).toBeNull();
  unmount();

  stubPush({ permission: "denied" });
  render(<Notifications />);
  expect(await screen.findByText(/blocked/)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Notifications" })).toBeNull();
});

test("a refused turn-on says why and leaves the switch off", async () => {
  stubPush({ permission: "granted", subscribed: false, putStatus: 422 });
  render(<Notifications />);
  const sw = await toggle();
  fireEvent.click(sw);
  expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't turn on notifications: Notifications go only through a known push service.");
  expect(sw).toHaveAttribute("aria-pressed", "false");
});

const AGENT_LINE =
  "This machine's Drop agent shows a Windows notification for everything sent here, so this browser does not. Turned on, it tells you only when a delivery you asked for fails or expires.";

test("agent_notifies_line_under_switch", async () => {
  const env = stubPush({ permission: "granted", subscribed: false });
  render(<Notifications agentNotifies />);
  const sw = await toggle();
  const line = screen.getByText(AGENT_LINE);
  expect(line).toBeVisible();
  // Under the switch, and part of what the switch is described by.
  expect(sw.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(sw.getAttribute("aria-describedby")?.split(" ")).toContain(line.id);
  // The switch stays off until pressed: nothing is subscribed on its own.
  expect(sw).toHaveAttribute("aria-pressed", "false");
  expect(env.order).not.toContain("PUT /push/subscription");
});

test("no_agent_line_for_browser_device", async () => {
  stubPush({ permission: "granted", subscribed: true });
  const { unmount } = render(<Notifications />);
  await toggle();
  expect(screen.queryByText(AGENT_LINE)).toBeNull();
  unmount();

  stubPush({ permission: "granted", subscribed: true });
  render(<Notifications agentNotifies={false} />);
  await toggle();
  expect(screen.queryByText(AGENT_LINE)).toBeNull();
});

const LEGEND = "Notify this device about";
const ARRIVALS = "Items sent to this device";
const PROBLEMS = "Deliveries it asked for that fail or expire";
const group = () => screen.findByRole("group", { name: LEGEND });
const boxes = (g: HTMLElement) => within(g).getAllByRole("checkbox").map((b) => b.closest("label")?.textContent);

test("prefs_shown_only_when_on", async () => {
  const env = stubPush({ permission: "granted", subscribed: false });
  render(<Notifications kind="phone" />);
  const sw = await toggle();
  expect(screen.queryByRole("group", { name: LEGEND })).toBeNull();

  fireEvent.click(sw);
  const g = await group();
  expect(boxes(g)).toEqual([ARRIVALS, PROBLEMS]);
  expect(within(g).getByRole("checkbox", { name: ARRIVALS })).toBeChecked();
  expect(within(g).getByRole("checkbox", { name: PROBLEMS })).toBeChecked();
  expect(env.order).toContain("GET /push");

  fireEvent.click(sw);
  await vi.waitFor(() => expect(sw).toHaveAttribute("aria-pressed", "false"));
  expect(screen.queryByRole("group", { name: LEGEND })).toBeNull();
});

test("browser_sees_only_problems", async () => {
  stubPush({ permission: "granted", subscribed: true });
  const { unmount } = render(<Notifications kind="browser" />);
  expect(boxes(await group())).toEqual([PROBLEMS]);
  unmount();

  // Without a kind the component takes the narrowest view: a browser's.
  stubPush({ permission: "granted", subscribed: true });
  render(<Notifications />);
  expect(boxes(await group())).toEqual([PROBLEMS]);
});

test("notifying_machine_sees_only_problems", async () => {
  stubPush({ permission: "granted", subscribed: true });
  const { unmount } = render(<Notifications kind="machine" agentNotifies />);
  expect(boxes(await group())).toEqual([PROBLEMS]);
  unmount();

  // A machine whose agent does not show its own notifications is told about arrivals too.
  stubPush({ permission: "granted", subscribed: true });
  render(<Notifications kind="machine" />);
  expect(boxes(await group())).toEqual([ARRIVALS, PROBLEMS]);
});

test("phone_sees_both", async () => {
  stubPush({ permission: "granted", subscribed: true, prefs: { arrivals: false, problems: true } });
  render(<Notifications kind="phone" />);
  const g = await group();
  expect(boxes(g)).toEqual([ARRIVALS, PROBLEMS]);
  expect(within(g).getByRole("checkbox", { name: ARRIVALS })).not.toBeChecked();
  expect(within(g).getByRole("checkbox", { name: PROBLEMS })).toBeChecked();
});

test("unticking_saves_at_once", async () => {
  const env = stubPush({ permission: "granted", subscribed: true });
  render(<Notifications kind="phone" />);
  const arrivals = within(await group()).getByRole("checkbox", { name: ARRIVALS });
  fireEvent.click(arrivals);
  // At once: the request is out and the box is busy until it is answered.
  expect(arrivals).toHaveAttribute("aria-disabled", "true");
  expect(arrivals).not.toBeChecked();
  fireEvent.click(arrivals); // a second press while it is saved does nothing
  await vi.waitFor(() => expect(arrivals).not.toHaveAttribute("aria-disabled"));
  expect(arrivals).not.toBeChecked();
  expect(env.order.filter((k) => k === "PUT /push/prefs")).toHaveLength(1);
  expect(env.bodies["PUT /push/prefs"]).toEqual({ arrivals: false });
  expect(screen.queryByRole("alert")).toBeNull();

  fireEvent.click(within(await group()).getByRole("checkbox", { name: PROBLEMS }));
  await vi.waitFor(() => expect(env.bodies["PUT /push/prefs"]).toEqual({ problems: false }));
});

test("failed_save_reverts_and_says_so", async () => {
  stubPush({ permission: "granted", subscribed: true, prefsStatus: 500 });
  render(<Notifications kind="phone" />);
  const problems = within(await group()).getByRole("checkbox", { name: PROBLEMS });
  fireEvent.click(problems);
  expect(problems).not.toBeChecked();
  expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't save the notification choice: the server had a problem. Try again.");
  expect(problems).toBeChecked();
  expect(problems).not.toHaveAttribute("aria-disabled");
});
