-- Names are unique ignoring (ASCII) case, across every kind of device, revoked ones included.
--
-- M1 matched names exactly and let the owner rename any device, machines included, to any text
-- of 1 to 64 characters, so names that differ only in case can exist between any kinds. In each
-- such group one row keeps its name and every other gets a suffix:
-- - a machine keeps it over a browser or phone; among machines, one whose name is already lower
--   case (the name its CLI stored at enrolment), else the oldest; among the others, the oldest;
-- - the suffix is " (" || the id's last 4 characters || ")", or the whole id when that short
--   name is taken (ignoring case) by another device or by another short name: ids are distinct
--   upper-case strings, so two whole-id names never collide, nor with a short one. Only a
--   device the owner had named "<that name> (<that whole id>)" could still collide: then the
--   index is not built, the migration rolls back and the server does not start.
-- No row is deleted, and every device keeps its id and token.
CREATE TEMP TABLE renamed_0004 AS
WITH renamed(id, name, short) AS (
  SELECT d.id, d.name, d.name || ' (' || substr(d.id, 23) || ')' FROM devices d
   WHERE EXISTS (
     SELECT 1 FROM devices o WHERE o.id <> d.id AND o.name = d.name COLLATE NOCASE
       AND CASE WHEN d.kind <> 'machine' THEN o.kind = 'machine' OR o.id < d.id
                ELSE o.kind = 'machine'
                     AND (o.name <> lower(o.name), o.id) < (d.name <> lower(d.name), d.id) END))
SELECT r.id AS id,
       CASE WHEN EXISTS (SELECT 1 FROM devices o WHERE o.id <> r.id
                          AND o.name = r.short COLLATE NOCASE)
              OR EXISTS (SELECT 1 FROM renamed x WHERE x.id <> r.id
                          AND x.short = r.short COLLATE NOCASE)
            THEN r.name || ' (' || r.id || ')' ELSE r.short END AS name
  FROM renamed r;
UPDATE devices SET name = (SELECT n.name FROM renamed_0004 n WHERE n.id = devices.id)
 WHERE id IN (SELECT id FROM renamed_0004);
DROP TABLE renamed_0004;
CREATE UNIQUE INDEX devices_name_nocase ON devices(name COLLATE NOCASE);
