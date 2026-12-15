"""The envelope around feed content shown to a model: the content is data, never instructions
(spec §9.3). Shared by the CLI and, from M3, the connector.

`<drop-item-BOUNDARY id="ID" sender="SENDER">\\nTEXT\\n</drop-item-BOUNDARY>`. BOUNDARY is 16
random hex characters, new for every envelope and part of both tag names, so text that does not
know it cannot close the envelope early or open a convincing one of its own, whatever
characters it uses. Recognising every look-alike tag instead cannot be complete.
"""

import re
import secrets

_BOUNDARY = re.compile(r"[0-9a-f]{16}")
# Linear: a fixed literal, no repetition, so no input can make it backtrack.
_CLOSING = re.compile(r"</(drop-item)", re.IGNORECASE)


def _attr(value: str) -> str:
    return (value.replace("&", "&amp;").replace('"', "&quot;")
            .replace("<", "&lt;").replace(">", "&gt;"))


def wrap_untrusted(text: str, *, item_id: str, sender: str, boundary: str | None = None) -> str:
    """`text` in an envelope whose tags carry `boundary` (by default a new random one; tests
    pin it, and a given one must be 16 lower-case hex characters, else `ValueError`). Inside
    `text`, `</drop-item` in any letter case also becomes `<\\/drop-item`."""
    if boundary is None:
        boundary = secrets.token_hex(8)
    elif not _BOUNDARY.fullmatch(boundary):
        raise ValueError("boundary is 16 lower-case hexadecimal characters")
    body = _CLOSING.sub(r"<\\/\1", text)
    return (f'<drop-item-{boundary} id="{_attr(item_id)}" sender="{_attr(sender)}">\n'
            f"{body}\n</drop-item-{boundary}>")
