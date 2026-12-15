-- The Claude connector (M3): one `devices` row of kind 'connector', its token's age, and who
-- pinned an item.
--
-- The connector's row is named 'Claude (claude.ai)', and no other device may hold that name
-- ignoring case. A device that already does (a browser or phone renamed so in M2) is renamed as
-- 0004 renames: the suffix is " (" || the id's last 4 characters || ")", or the whole id when
-- that short name is taken (ignoring case) by another device. No row is deleted, and every
-- device keeps its id and token.
ALTER TABLE devices ADD COLUMN token_created_at TEXT;
-- NULL for every pin made before this migration: those pins are not the connector's.
ALTER TABLE items ADD COLUMN pinned_by_device_id TEXT REFERENCES devices(id);
CREATE TEMP TABLE renamed_0005 AS
WITH renamed(id, name, short) AS (
  SELECT d.id, d.name, d.name || ' (' || substr(d.id, 23) || ')' FROM devices d
   WHERE d.kind <> 'connector' AND d.name = 'Claude (claude.ai)' COLLATE NOCASE)
SELECT r.id AS id,
       CASE WHEN EXISTS (SELECT 1 FROM devices o WHERE o.id <> r.id
                          AND o.name = r.short COLLATE NOCASE)
              OR EXISTS (SELECT 1 FROM renamed x WHERE x.id <> r.id
                          AND x.short = r.short COLLATE NOCASE)
            THEN r.name || ' (' || r.id || ')' ELSE r.short END AS name
  FROM renamed r;
UPDATE devices SET name = (SELECT n.name FROM renamed_0005 n WHERE n.id = devices.id)
 WHERE id IN (SELECT id FROM renamed_0005);
DROP TABLE renamed_0005;
CREATE UNIQUE INDEX devices_one_connector ON devices(kind) WHERE kind = 'connector';
