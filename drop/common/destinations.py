"""Where a delivery may go: machine names, root aliases and the sub-folder rule. Pure, no I/O.

Shared by the server (which checks a destination before storing it) and the agent (which checks
it again before writing), so the two can never disagree about what is acceptable. `is_queued`
is shared by `drop status --json` and the connector's `drop_status`, so both say "queued" for
the same deliveries.
"""

import re

from drop.common.names import safe_segment
from drop.common.paths import normalize_rel_path

# A machine's name, as given at enrolment (and an alias it reports).
MACHINE_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
# A root's alias in a machine's agent configuration; `notify` is never one.
ROOT_ALIAS = re.compile(r"[a-z][a-z0-9_-]{0,31}")
DEFAULT_ROOTS = ("inbox", "downloads")
_NOT_A_ROOT = "notify"


def is_root_alias(s: str) -> bool:
    return isinstance(s, str) and s != _NOT_A_ROOT and ROOT_ALIAS.fullmatch(s) is not None


def normalize_sub(raw: str) -> str:
    """`raw` as a normalised relative path (`""` for none), the same rule as the writer's
    `safewrite.sub_segments`.

    Raises `PathError` for a path `normalize_rel_path` refuses, and `ValueError("unsafe_name")`
    when a segment is a name `safe_segment` would change (`D:evil`, `CON`, `x.`): the owner
    named this folder, so it is refused rather than renamed.
    """
    if raw == "":
        return ""
    path = normalize_rel_path(raw)
    if any(safe_segment(s) != s for s in path.split("/")):
        raise ValueError("unsafe_name")
    return path


def is_queued(d: dict, target_online: bool | None) -> bool:
    """C9's queued state: `pending` while its machine is offline. It decides both the `--json`
    word and the "Queued for …" sentence, so the two never disagree. (A claimed delivery is in
    progress whatever the presence; after a wait, any open delivery to an offline machine is
    still exit 0.)"""
    return d["status"] == "pending" and target_online is False
