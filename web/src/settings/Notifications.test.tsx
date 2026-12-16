import { fireEvent, render, screen } from "@testing-library/react";
import { pushEnv, stubPush } from "../test/push";
import { Notifications } from "./Notifications";

afterEach(() => pushEnv.restore());

const toggle = () => screen.findByRole("button", { name: "Notifications" });

test("switch_reflects_server_subscribed", async () => {
  stubPush({ permission: "granted", subscribed: true });
  const { unmount } = render(<Notifications />);
  expect(await toggle()).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByText("On. Items sent to this device raise a notification.")).toBeVisible();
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
