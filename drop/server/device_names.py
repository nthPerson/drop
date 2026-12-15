"""Whether a machine name is free: the one test that enrolment and the agent's aliases share.

Names are unique ignoring ASCII case across every device, revoked ones included (the index
`devices_name_nocase`); aliases are checked here, against live devices only, because a revoked
machine's agent reports nothing any more.
"""

import sqlite3

# A live device `d` whose name, or one of whose aliases, is the bound name (given twice),
# ignoring ASCII case.
_LIVE_AND_NAMED = (
    "d.revoked_at IS NULL AND (d.name = ? COLLATE NOCASE OR EXISTS (SELECT 1 FROM"
    " json_each(d.aliases) j WHERE j.type = 'text' AND j.value = ? COLLATE NOCASE))"
)


def taken_by_another(conn: sqlite3.Connection, name: str, *, except_id: str | None) -> bool:
    """A live device other than `except_id` has `name` as its name or as one of its aliases,
    ignoring ASCII case."""
    return conn.execute(
        f"SELECT 1 FROM devices d WHERE d.id IS NOT ? AND {_LIVE_AND_NAMED}",
        (except_id, name, name),
    ).fetchone() is not None


def live_machine(conn: sqlite3.Connection, name: str) -> str | None:
    """The id of the live machine whose name or one of whose aliases is `name`, ignoring ASCII
    case, as `taken_by_another` compares; None when there is none. Other kinds of device
    (browsers, phones, the connector) are never one. Names and aliases are kept apart by that
    same check; should two machines match all the same, the older one (the lower id) wins."""
    row = conn.execute(
        f"SELECT d.id FROM devices d WHERE d.kind = 'machine' AND {_LIVE_AND_NAMED}"
        " ORDER BY d.id LIMIT 1",
        (name, name),
    ).fetchone()
    return None if row is None else row["id"]


def live_machine_names(conn: sqlite3.Connection) -> list[str]:
    """The names of the live machines, sorted: what a refused destination offers instead."""
    return [r[0] for r in conn.execute(
        "SELECT name FROM devices WHERE kind = 'machine' AND revoked_at IS NULL ORDER BY name"
    )]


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
