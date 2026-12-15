"""What a failed delivery's receipt says: one sentence per code the agent reports (C9 shows it
as `Failed on <destination> — <message>`). The server's text is never echoed into a receipt."""
import re

from drop.common.paths import BIDI_CHARS

# The `fail` route's rules (C5): a snake_case code, and a message of at most 500 characters
# without control or bidi characters or lone surrogates.
FAIL_CODE = re.compile(r"[a-z][a-z0-9_]{0,39}")
MAX_FAIL_MESSAGE = 500
UNCLEAN = re.compile("[\x00-\x1f\x7f\ud800-\udfff" + "".join(sorted(BIDI_CHARS)) + "]")

MESSAGES: dict[str, str] = {
    # The safe writer's refusals (`drop.common.safewrite.WRITE_REFUSED_CODES`).
    "bad_path": "A path in the item is not allowed on this machine.",
    "path_too_long": "A path in the item is too long for this folder on Windows.",
    "size_mismatch": "A file arrived with a different size from the one sent.",
    "hash_mismatch": "A file arrived different from the one sent.",
    "symlink_in_path": "A folder on the way is a link; Drop does not follow links.",
    "not_a_directory": "A folder on the way is a file.",
    "too_many_clashes": "Too many files of the same name are already there.",
    "bad_manifest": "The item's file list is damaged.",
    "bad_server_url": "The server's address cannot be recorded on the files.",
    "no_mark_of_the_web": "This folder cannot hold Windows' mark of a downloaded file; use a "
                          "folder on an NTFS drive.",
    "place_failed": "A file could not be moved into place.",
    "denied": "Drop never writes there: a protected folder, or a file tools load on their own.",
    "blocked_type": "Requests from Claude cannot deliver scripts or programs.",
    # The runner's own.
    "interrupted": "The agent stopped while writing this delivery; nothing more was written. "
                   "Retry to send it again.",
    "agent_error": "The agent hit an unexpected error.",
    # `perform`'s own (`drop.agent.deliver`).
    "unknown_root": "This machine has no folder by that name.",
    "not_connector_safe": "Requests from Claude can only reach the inbox.",
    "bad_item": "The item's description from the server is damaged.",
    "claim_lost": "The server took this delivery back before it finished; it will be tried "
                  "again.",
}


class DeliveryRefused(Exception):
    """`perform` will not deliver this: `code` is a key of `MESSAGES`."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def receipt(code: str, placed: int = 0) -> tuple[str, str]:
    """The code and message a failure is reported with: an unknown code is `agent_error`, and
    `placed` top-level names already in place are counted at the end of the message."""
    if code not in MESSAGES:
        code = "agent_error"
    message = MESSAGES[code]
    if placed:
        message += f" {placed} of its top-level names were already placed."
    return code, message


def clean_message(text: str) -> str:
    """`text` as the `fail` route accepts it: without control or bidi characters or lone
    surrogates, cut to `MAX_FAIL_MESSAGE` characters."""
    return UNCLEAN.sub("", text)[:MAX_FAIL_MESSAGE]


def is_clean(text: object, limit: int) -> bool:
    """A string of at most `limit` characters that `clean_message` would not change."""
    return isinstance(text, str) and len(text) <= limit and UNCLEAN.search(text) is None
