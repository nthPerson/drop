-- Web Push (M4): the server's VAPID key pair, and each device's push subscriptions.
--
-- One key pair, made by the first `GET /api/v1/push`. Every subscription was made against its
-- public key, so making a new pair empties `push_subscriptions` in the same transaction. Both
-- live in the database, so a restore brings keys and subscriptions back together. The private
-- key and each `auth` secret never leave the server.
CREATE TABLE push_keys (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  private_key TEXT NOT NULL,  -- the P-256 scalar, base64url
  public_key TEXT NOT NULL,   -- its uncompressed point, base64url
  created_at TEXT NOT NULL
);
CREATE TABLE push_subscriptions (
  id TEXT PRIMARY KEY,
  device_id TEXT NOT NULL REFERENCES devices(id),
  endpoint TEXT NOT NULL UNIQUE,
  p256dh TEXT NOT NULL,
  auth TEXT NOT NULL,
  created_at TEXT NOT NULL,
  last_success_at TEXT,
  last_failure_at TEXT,
  last_status INTEGER
);
CREATE INDEX push_subscriptions_device ON push_subscriptions(device_id);
