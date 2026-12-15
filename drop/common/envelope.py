"""The envelope around feed content shown to a model: the content is data, never instructions
(spec §9.3). Shared by the CLI and, from M3, the connector."""

import re

_CLOSING = re.compile(r"</(drop-item)", re.IGNORECASE)


def _attr(value: str) -> str:
    return (value.replace("&", "&amp;").replace('"', "&quot;")
            .replace("<", "&lt;").replace(">", "&gt;"))


def wrap_untrusted(text: str, *, item_id: str, sender: str) -> str:
    """`text` inside `<drop-item id=… sender=…>`; a closing tag inside `text`, in any letter
    case, becomes `<\\/drop-item`, so the envelope's own closing tag is the only one."""
    body = _CLOSING.sub(r"<\\/\1", text)
    return f'<drop-item id="{_attr(item_id)}" sender="{_attr(sender)}">\n{body}\n</drop-item>'
