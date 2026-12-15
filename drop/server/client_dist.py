"""The client wheel that listener T serves for `uv tool install`."""

from pathlib import Path

WHEEL_GLOB = "nth_drop-*-py3-none-any.whl"


def find_wheel(client_dir: Path | None) -> Path | None:
    """The one client wheel in `client_dir`; None when there is none or more than one, since
    the server cannot tell which of several the owner meant to offer."""
    if client_dir is None or not client_dir.is_dir():
        return None
    wheels = [p for p in client_dir.glob(WHEEL_GLOB) if p.is_file()]
    return wheels[0] if len(wheels) == 1 else None
