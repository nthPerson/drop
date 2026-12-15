CREATE TABLE deliveries (
  id TEXT PRIMARY KEY,
  item_id TEXT REFERENCES items(id) ON DELETE SET NULL,
  item_label TEXT NOT NULL DEFAULT '',
  target_device_id TEXT NOT NULL REFERENCES devices(id),
  mode TEXT NOT NULL CHECK (mode IN ('folder','notify')),
  root TEXT, sub TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL CHECK (status IN ('pending','claimed','delivered','failed','cancelled','expired')),
  attempt INTEGER NOT NULL DEFAULT 1,
  requested_by_device_id TEXT REFERENCES devices(id),
  requested_via TEXT NOT NULL CHECK (requested_via IN ('web','cli','connector','shortcut')),
  claim_id TEXT, claimed_at TEXT, progress_bytes INTEGER NOT NULL DEFAULT 0,
  result TEXT, error_code TEXT, error_message TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, finished_at TEXT, dismissed_at TEXT);
CREATE INDEX deliveries_target ON deliveries(target_device_id, status);
CREATE INDEX deliveries_item ON deliveries(item_id);
CREATE TABLE item_seen (
  item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  device_id TEXT NOT NULL REFERENCES devices(id),
  seen_at TEXT NOT NULL, PRIMARY KEY (item_id, device_id));
ALTER TABLE devices ADD COLUMN agent_state TEXT;
