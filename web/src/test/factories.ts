import type { DeviceInfo, Item, Me, ServerLimits } from "../api/types";

/** The server's limits as the tests' server answers them; override single figures with a spread. */
export const LIMITS: ServerLimits = {
  chunk_bytes: 8388608,
  max_item_bytes: 104857600,
  quota_bytes: 21_474_836_480,
  used_bytes: 0,
  expiry_days: 30,
  max_manifest_entries: 10000,
  max_path_depth: 32,
  max_segment_bytes: 255,
};

/**
 * An item as the server sends it, every field filled (M1's and M2's), so a field added to `Item`
 * needs one edit here. Values a test asserts on belong in that test, as overrides.
 */
export function makeItem(over: Partial<Item> = {}): Item {
  return {
    id: "01JFAKEITEM0000000000000000",
    kind: "text",
    title: "",
    text: null,
    sender: null,
    target_device: null,
    origin: "web",
    total_bytes: 0,
    file_count: 0,
    created_at: "2026-12-14T10:42:00Z",
    expires_at: "2027-01-13T10:42:00Z",
    pinned: false,
    entries: [],
    deliveries: [],
    for_this_device: false,
    seen: false,
    ...over,
  };
}

/** An entry of `GET /devices`: an offline machine without an agent unless overridden. */
export function makeDevice(over: Partial<DeviceInfo> = {}): DeviceInfo {
  return {
    id: "01JFAKEDEV0000000000000000",
    name: "thinkpad",
    kind: "machine",
    platform: "linux",
    created_at: "2026-12-14T10:00:00Z",
    last_seen_at: null,
    aliases: [],
    online: false,
    agent: null,
    ...over,
  };
}

/** `GET /me` as the server sends it, every field filled. */
export function makeMe(over: Partial<Me> = {}): Me {
  return {
    email: "owner@example.com",
    device: null,
    server: LIMITS,
    counts: { pinned: 0, unread: 0 },
    ...over,
  };
}
