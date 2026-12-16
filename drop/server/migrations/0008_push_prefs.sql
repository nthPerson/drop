-- Notification choices per device (M6): whether its push subscriptions are told about items sent
-- to it (`push_arrivals`) and about deliveries it asked for that fail or expire (`push_problems`).
-- 1 means on, 0 off; every device, those from before this migration too, starts with both on.
-- Two ADD COLUMNs with a constant default: SQLite rewrites no row. An older server ignores both
-- columns, so rolling back the image needs no change to the database.
ALTER TABLE devices ADD COLUMN push_arrivals INTEGER NOT NULL DEFAULT 1;
ALTER TABLE devices ADD COLUMN push_problems INTEGER NOT NULL DEFAULT 1;
