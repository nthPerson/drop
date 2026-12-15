"""The envelope around feed content shown to a model: the content is data, never instructions
(spec §9.3). Shared by the CLI and, from M3, the connector."""

import re

# `<`, then any whitespace and zero-width characters, an optional `/`, more of the same, then
# `drop-item` in any case: the reader is a model, so near-misses of either tag count too.
_FILLER = r"[\s\u200b-\u200d\u2060\ufeff]*"
_TAG = re.compile(rf"<{_FILLER}(/?){_FILLER}(drop-item)", re.IGNORECASE)


def _attr(value: str) -> str:
    return (value.replace("&", "&amp;").replace('"', "&quot;")
            .replace("<", "&lt;").replace(">", "&gt;"))


def wrap_untrusted(text: str, *, item_id: str, sender: str) -> str:
    """`text` inside `<drop-item id=… sender=…>`. Inside `text`, a closing tag in any letter
    case becomes `<\\/drop-item` and an opening one `<\\drop-item`, the filler between `<` and
    the name dropped, so the envelope's own two tags are the only ones."""
    body = _TAG.sub(r"<\\\1\2", text)
    return f'<drop-item id="{_attr(item_id)}" sender="{_attr(sender)}">\n{body}\n</drop-item>'
