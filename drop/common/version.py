"""The installed version of Drop (server and client ship as one distribution, `nth-drop`)."""

import re
from importlib.metadata import PackageNotFoundError, version

try:
    VERSION: str = version("nth-drop")
except PackageNotFoundError:  # running from a source tree that was never installed
    VERSION = "0.0.0"

# The oldest server that takes deliveries to a machine (`--to`, `drop deliver`, `drop status`).
MIN_DELIVERY_SERVER_VERSION = "0.3.0"
# The oldest server that answers `GET /items?q=` (`drop ls --search`); an older one ignores `q`.
MIN_SEARCH_SERVER_VERSION = "0.7.0"

_VERSION = re.compile(r"([0-9]+)\.([0-9]+)\.([0-9]+)")


def parse_version(s: str) -> tuple[int, int, int] | None:
    """`(major, minor, patch)` for exactly `N.N.N` (ASCII digits), else None."""
    match = _VERSION.fullmatch(s) if isinstance(s, str) else None
    if match is None:
        return None
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch
