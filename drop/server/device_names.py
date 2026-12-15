"""Whether a machine name is free: the one test that enrolment and the agent's aliases share.

Names are unique ignoring ASCII case across every device, revoked ones included (the index
`devices_name_nocase`); aliases are checked here, against live devices only, because a revoked
machine's agent reports nothing any more.
"""

import sqlite3


def taken_by_another(conn: sqlite3.Connection, name: str, *, except_id: str | None) -> bool:
    """A live device other than `except_id` has `name` as its name or as one of its aliases,
    ignoring ASCII case."""
    return conn.execute(
        "SELECT 1 FROM devices d WHERE d.id IS NOT ? AND d.revoked_at IS NULL AND"
        " (d.name = ? COLLATE NOCASE OR EXISTS (SELECT 1 FROM json_each(d.aliases) j"
        " WHERE j.type = 'text' AND j.value = ? COLLATE NOCASE))",
        (except_id, name, name),
    ).fetchone() is not None


def alias_holder(conn: sqlite3.Connection, name: str, *, except_id: str | None) -> str | None:
    """The name of a live device other than `except_id` that has `name` as one of its aliases,
    ignoring ASCII case; None when there is none."""
    row = conn.execute(
        "SELECT d.name FROM devices d WHERE d.id IS NOT ? AND d.revoked_at IS NULL AND"
        " EXISTS (SELECT 1 FROM json_each(d.aliases) j"
        " WHERE j.type = 'text' AND j.value = ? COLLATE NOCASE) ORDER BY d.id LIMIT 1",
        (except_id, name),
    ).fetchone()
    return None if row is None else row["name"]
