-- Names are unique ignoring (ASCII) case, across every kind of device, revoked ones included.
-- Rows that would collide: a non-machine whose name equals (ignoring ASCII case) a machine's,
-- or an older non-machine's, gets " (" || its id's last 4 characters || ")" appended. Machine
-- names are lower case by MACHINE_NAME, so two machines cannot collide and no machine is renamed.
-- No row is deleted.
UPDATE devices SET name = name || ' (' || substr(id, 23) || ')'
 WHERE kind <> 'machine' AND EXISTS (
   SELECT 1 FROM devices o WHERE o.id <> devices.id AND o.name = devices.name COLLATE NOCASE
     AND (o.kind = 'machine' OR o.id < devices.id));
CREATE UNIQUE INDEX devices_name_nocase ON devices(name COLLATE NOCASE);
