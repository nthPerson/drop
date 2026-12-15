"""What an agent reports when it has placed a delivery (C1's `result`): the limits the server
holds it to, and the form in which it is stored. Pure, no I/O.

Shared by the server (which refuses a result over them) and the agent (which trims its result
before sending it), so the two agree on one copy.
"""

import json
from typing import Any

MAX_RESULT_PATH = 4096  # characters: the path, each name placed, each side of a rename
MAX_RESULT_PLACED = 10_000  # one per top-level name of the largest item
# One per entry of the largest item (a renamed top folder renames everything beneath it), plus
# one clash rename per top-level name.
MAX_RESULT_RENAMES = 20_000
# Bytes of the stored form. An honest result for the largest item, every entry renamed at
# 88 characters of 3-byte script, is about 5.5 MB.
MAX_RESULT_BYTES = 16 * 1024 * 1024


def stored_result(result: Any) -> tuple[str, int]:
    """`result` as stored: JSON with non-ASCII text as is, and its size in UTF-8 bytes. Raises
    `UnicodeEncodeError` (a `ValueError`) when a string in it is not valid Unicode (a lone
    surrogate), which could not be stored."""
    text = json.dumps(result, ensure_ascii=False)
    return text, len(text.encode("utf-8"))
