// Mirrors of the server's JSON shapes (Tasks 4–7). Keep field names exactly as the server sends them.

export type DeviceKind = "machine" | "browser" | "phone" | "connector" | "shortcut";

/** `{id, name, kind}` as returned by `POST /devices`, inside `GET /me` and as an item's `sender`. */
export interface Device {
  id: string;
  name: string;
  kind: DeviceKind;
}

export interface ServerLimits {
  chunk_bytes: number;
  max_item_bytes: number;
  quota_bytes: number;
  used_bytes: number;
  expiry_days: number;
  /** The manifest rules of `drop/common/paths.py`, checked before a folder is uploaded. */
  max_manifest_entries: number;
  max_path_depth: number;
  max_segment_bytes: number;
}

/** What a machine's agent reported about itself (C5's state report, without its aliases). */
export interface AgentInfo {
  version: string;
  platform: string;
  runs_as: "systemd" | "startup" | "foreground";
  home: string;
  /** The folders it accepts, in the order it reported them. */
  roots: { alias: string; path: string; configured: string }[];
  /** It shows its own (Windows) notification for each delivery, so the server pushes none to it;
   * `null` from an agent that does not say (every Linux agent, and any before 0.6.0). */
  notifies?: boolean | null;
}

/** An entry of `GET /api/v1/devices` (C7). */
export interface DeviceInfo extends Device {
  platform: string;
  created_at: string;
  last_seen_at: string | null;
  aliases: string[];
  /** `null` for every kind but `machine`. */
  online: boolean | null;
  /** `null` until a machine's agent has reported its state, and for every other kind. */
  agent: AgentInfo | null;
  /** The device has a push subscription (Web Push), so a notify delivery can raise a notification. */
  push: boolean;
}

/** `GET /api/v1/push`: the server's public VAPID key, and whether this device is subscribed. */
export interface PushInfo {
  public_key: string;
  subscribed: boolean;
  /** This device's notification choices (M6): arrivals and problems; both true without a device. */
  arrivals: boolean;
  problems: boolean;
}

/** `POST /api/v1/push/test`: what became of the test notification, per subscription. */
export interface PushTestResult {
  sent: number;
  failed: number;
  removed: number;
}

/** `GET /api/v1/me` */
export interface Me {
  email: string;
  device: Device | null;
  server: ServerLimits;
  /** Live pinned items; live items for this device it has not marked seen. */
  counts: { pinned: number; unread: number };
}

/** `POST /api/v1/enroll-codes`: a one-time code for `drop enroll`, good for ten minutes. */
export interface EnrollCode {
  code: string;
  expires_at: string;
  /** The whole `drop enroll …` line, with `--server` when the server knows its tailnet address. */
  command: string;
  server_url: string | null;
  /** The `uv tool install …` line, when the server has a tailnet address and a client wheel. */
  install: string | null;
}

/**
 * The Claude connector as `GET /api/v1/connector` describes it (C3), never its token. `id` is
 * `null` until the first token is made; `enabled` is false when it was never set up or was turned
 * off. Replacing the token clears `last_used_at`.
 */
export interface ConnectorStatus {
  id: string | null;
  name: string;
  enabled: boolean;
  token_created_at: string | null;
  last_used_at: string | null;
}

/**
 * The iPhone Shortcut as `GET /api/v1/shortcut` describes it, never its token: the same fields as
 * the connector's status. `id` is `null` until the first token is made.
 */
export interface ShortcutStatus {
  id: string | null;
  name: string;
  enabled: boolean;
  token_created_at: string | null;
  last_used_at: string | null;
}

/** Whether the owner's Cloudflare service-token values are saved, and when; never the values. */
export interface CloudflareStatus {
  client_id_set: boolean;
  updated_at: string | null;
}

/** The saved values themselves (`GET /shortcut/cloudflare`), for the phone's Copy buttons only. */
export interface CloudflareValues {
  client_id: string | null;
  client_secret: string | null;
}

export type ItemKind = "text" | "link" | "file" | "files" | "dir";

export interface Entry {
  idx: number;
  path: string;
  type: "file" | "dir";
  size: number;
  mime: string | null;
  has_thumb: boolean;
}

export type DeliveryStatus = "pending" | "claimed" | "delivered" | "failed" | "cancelled" | "expired";

/**
 * Where a delivered folder delivery landed. `placed` are paths under the root, `/`-separated, `sub`
 * included; each string can be 4096 characters and `placed` 10,000 entries, so show `placed[0]`
 * and a count, never the whole list. In feed pages `renames` holds its first 100 entries only.
 */
export interface DeliveryResult {
  path: string;
  placed: string[];
  renames: { from: string; to: string }[];
}

/** C1: one item sent to one machine, as every delivery route answers it and the item embeds it. */
export interface Delivery {
  id: string;
  /** `null` once the item has been purged. */
  item_id: string | null;
  item_label: string;
  target: Device;
  mode: "folder" | "notify";
  /** `null` for notify. */
  root: string | null;
  /** `""` for notify and for the root itself. */
  sub: string;
  status: DeliveryStatus;
  attempt: number;
  requested_via: "web" | "cli" | "connector" | "shortcut";
  requested_by: Device | null;
  created_at: string;
  updated_at: string;
  /** Set only when a folder delivery is `delivered`. */
  result: DeliveryResult | null;
  /** Set when `failed`, `cancelled` or `expired`. */
  error: { code: string; message: string } | null;
  dismissed: boolean;
}

export interface Item {
  id: string;
  kind: ItemKind;
  title: string;
  text: string | null;
  sender: Device | null;
  /** The first machine the item was sent to. */
  target_device: Device | null;
  origin: string;
  total_bytes: number;
  file_count: number;
  created_at: string;
  expires_at: string | null;
  pinned: boolean;
  /** Omitted from list responses when an item has more than 50 entries. */
  entries?: Entry[];
  entries_truncated?: true;
  /** Oldest first, every status. */
  deliveries: Delivery[];
  /** The item has a delivery to the device viewing it that is not cancelled. */
  for_this_device: boolean;
  /** That device has marked it seen; always false when `for_this_device` is false. */
  seen: boolean;
}

/** `GET /api/v1/items` */
export interface ItemPage {
  items: Item[];
  next_before: string | null;
  /** Every match, ignoring `before` and `limit`; only when asked for with `count=true`. */
  total?: number;
}

/** `data:` of an SSE frame on `GET /api/v1/events`. */
export interface FeedEvent {
  seq: number;
  type: string;
  item_id: string | null;
  at: string;
}

/** The `error` member of every error body; 409 `offset_gap` also carries `received`. */
export interface ApiErrorDetail {
  code: string;
  message: string;
  received?: number;
}

export interface ApiErrorBody {
  error: ApiErrorDetail;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly detail: ApiErrorDetail;

  constructor(status: number, detail: ApiErrorDetail) {
    super(detail.message);
    this.name = "ApiError";
    this.status = status;
    this.code = detail.code;
    this.detail = detail;
  }
}
