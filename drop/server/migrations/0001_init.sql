CREATE TABLE devices (
  id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, aliases TEXT NOT NULL DEFAULT '[]',
  kind TEXT NOT NULL CHECK (kind IN ('machine','browser','phone','connector','shortcut')),
  platform TEXT NOT NULL DEFAULT '', token_hash TEXT,
  created_at TEXT NOT NULL, last_seen_at TEXT, revoked_at TEXT);
CREATE TABLE blobs (sha256 TEXT PRIMARY KEY, size INTEGER NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE uploads (
  id TEXT PRIMARY KEY, device_id TEXT REFERENCES devices(id), size INTEGER NOT NULL,
  received INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE items (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('text','link','file','files','dir')),
  title TEXT NOT NULL DEFAULT '', body_text TEXT,
  sender_device_id TEXT REFERENCES devices(id), target_device_id TEXT REFERENCES devices(id),
  origin TEXT NOT NULL CHECK (origin IN ('web','share','cli','connector','shortcut')),
  total_bytes INTEGER NOT NULL DEFAULT 0, file_count INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, expires_at TEXT, pinned_at TEXT, deleted_at TEXT);
CREATE INDEX items_live ON items(deleted_at, id);
CREATE INDEX items_expiry ON items(expires_at) WHERE deleted_at IS NULL;
CREATE TABLE item_entries (
  item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE, idx INTEGER NOT NULL,
  rel_path TEXT NOT NULL, type TEXT NOT NULL CHECK (type IN ('file','dir')),
  blob_sha256 TEXT REFERENCES blobs(sha256), thumb_sha256 TEXT REFERENCES blobs(sha256),
  size INTEGER NOT NULL DEFAULT 0, mime TEXT NOT NULL DEFAULT 'application/octet-stream',
  mode_exec INTEGER NOT NULL DEFAULT 0, mtime TEXT,
  PRIMARY KEY (item_id, idx));
CREATE INDEX entries_blob ON item_entries(blob_sha256);
CREATE INDEX entries_thumb ON item_entries(thumb_sha256);
CREATE TABLE events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, type TEXT NOT NULL,
  item_id TEXT, device_id TEXT, actor TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '{}');
