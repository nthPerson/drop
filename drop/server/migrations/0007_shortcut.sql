-- The iPhone Shortcut (M4): the owner's Cloudflare service-token values, one `devices` row of
-- kind 'shortcut', and the name it holds.
--
-- The Client ID is checked against the service-token JWT's `common_name`; the Client Secret is
-- kept only so the owner's phone can copy it into the Shortcut. Forgetting them deletes the row.
CREATE TABLE shortcut_cloudflare (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  client_id TEXT NOT NULL,
  client_secret TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
-- The Shortcut's row is named 'iPhone Shortcut', and no other device may hold that name ignoring
-- case. A device that already does is renamed as 0005 renames: the suffix is " (" || the id's
-- last 4 characters || ")", or the whole id when that short name is taken (ignoring case) by
-- another device. No row is deleted, and every device keeps its id and token.
CREATE TEMP TABLE renamed_0007 AS
WITH renamed(id, name, short) AS (
  SELECT d.id, d.name, d.name || ' (' || substr(d.id, 23) || ')' FROM devices d
   WHERE d.kind <> 'shortcut' AND d.name = 'iPhone Shortcut' COLLATE NOCASE)
SELECT r.id AS id,
       CASE WHEN EXISTS (SELECT 1 FROM devices o WHERE o.id <> r.id
                          AND o.name = r.short COLLATE NOCASE)
              OR EXISTS (SELECT 1 FROM renamed x WHERE x.id <> r.id
                          AND x.short = r.short COLLATE NOCASE)
            THEN r.name || ' (' || r.id || ')' ELSE r.short END AS name
  FROM renamed r;
UPDATE devices SET name = (SELECT n.name FROM renamed_0007 n WHERE n.id = devices.id)
 WHERE id IN (SELECT id FROM renamed_0007);
DROP TABLE renamed_0007;
CREATE UNIQUE INDEX devices_one_shortcut ON devices(kind) WHERE kind = 'shortcut';
