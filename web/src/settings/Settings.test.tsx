import { fireEvent, render, screen } from "@testing-library/react";
import type { RegisteredMe } from "../device/DeviceGate";
import { Settings } from "./Settings";

const ME: RegisteredMe = {
  email: "owner@example.com",
  device: { id: "01JF0000000000000000000ME0", name: "mf-pc", kind: "browser" },
  server: {
    chunk_bytes: 8388608,
    max_item_bytes: 104857600,
    quota_bytes: 21_474_836_480,
    used_bytes: 2_254_857_830,
    expiry_days: 30,
    max_manifest_entries: 10000,
    max_path_depth: 32,
    max_segment_bytes: 255,
  },
  counts: { pinned: 2 },
};

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });

function serve(res: () => Response) {
  const f = vi.fn(async (_url: string, _init: RequestInit) => res());
  vi.stubGlobal("fetch", f);
  return f;
}

afterEach(() => vi.unstubAllGlobals());

function rename(to: string) {
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: to } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
}

test("Save renames this device", async () => {
  const renamed = { ...ME.device, name: "New name" };
  const f = serve(() => json(200, renamed));
  const onRenamed = vi.fn();
  render(<Settings me={ME} onRenamed={onRenamed} />);
  expect(screen.getByLabelText("Name")).toHaveValue("mf-pc");

  rename("New name");
  await vi.waitFor(() => expect(onRenamed).toHaveBeenCalledWith(renamed));
  const [url, init] = f.mock.calls[0];
  expect(url).toBe(`/api/v1/devices/${ME.device.id}`);
  expect(init.method).toBe("PATCH");
  expect(init.body).toBe('{"name":"New name"}');
});

test("a name another device has is refused under the field", async () => {
  serve(() => json(409, { error: { code: "name_taken", message: "Another device already has this name." } }));
  const onRenamed = vi.fn();
  render(<Settings me={ME} onRenamed={onRenamed} />);

  rename("iPhone");
  const error = await screen.findByText("Another device already has this name.");
  expect(screen.getByLabelText("Name")).toHaveAttribute("aria-describedby", error.id);
  expect(screen.getByLabelText("Name")).toHaveAttribute("aria-invalid", "true");
  expect(onRenamed).not.toHaveBeenCalled();
});

test("Save is off until the name changes", () => {
  serve(() => json(200, ME.device));
  render(<Settings me={ME} onRenamed={vi.fn()} />);
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: "  mf-pc " } });
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
});

test("Storage shows the meter, the figures and the expiry rule", () => {
  render(<Settings me={ME} onRenamed={vi.fn()} />);
  expect(screen.getByRole("heading", { name: "This device" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "Storage" })).toBeVisible();
  expect(screen.getByRole("meter")).toHaveAttribute("max", "21474836480");
  expect(screen.getByText("2.1 GB of 20 GB used")).toBeVisible();
  expect(screen.getByText("Items expire after 30 days unless pinned.")).toBeVisible();
});

test("Add a machine sits between This device and Storage", () => {
  render(<Settings me={ME} onRenamed={vi.fn()} />);
  const headings = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent);
  expect(headings).toEqual(["This device", "Add a machine", "Storage"]);
  expect(screen.getByRole("button", { name: "Create a code" })).toBeVisible();
});
