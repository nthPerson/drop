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

/** `GET /api/v1/me` */
export interface Me {
  email: string;
  device: Device | null;
  server: ServerLimits;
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

export interface Item {
  id: string;
  kind: ItemKind;
  title: string;
  text: string | null;
  sender: Device | null;
  target_device: null;
  origin: string;
  total_bytes: number;
  file_count: number;
  created_at: string;
  expires_at: string | null;
  pinned: boolean;
  /** Omitted from list responses when an item has more than 50 entries. */
  entries?: Entry[];
  entries_truncated?: true;
  deliveries: unknown[];
}

/** `GET /api/v1/items` */
export interface ItemPage {
  items: Item[];
  next_before: string | null;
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
