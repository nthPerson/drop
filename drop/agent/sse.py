"""Server-sent events, read from the lines of the agent's event stream (C5)."""
from collections.abc import Iterable, Iterator
from dataclasses import dataclass


@dataclass(frozen=True)
class SseEvent:
    type: str
    data: str
    id: str | None


PING = SseEvent("ping", "", None)


def iter_sse(lines: Iterable[str]) -> Iterator[SseEvent]:
    """The events in `lines`, as the WHATWG event-stream format reads them, except that `id` is
    the event's own (not carried over to the next event) and a comment line (`: ping`, the
    server's keep-alive) is an event of its own, so a reader can tell the stream is alive. A blank
    line ends an event; one without a `data` line, or unfinished when the lines end, is dropped."""
    event_type, data, event_id = "", [], None
    for raw in lines:
        line = raw.rstrip("\r\n")
        if not line:
            if data:
                yield SseEvent(event_type or "message", "\n".join(data), event_id)
            event_type, data, event_id = "", [], None
            continue
        if line.startswith(":"):
            yield PING
            continue
        field, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if field == "event":
            event_type = value
        elif field == "data":
            data.append(value)
        elif field == "id" and "\0" not in value:
            event_id = value
        # `retry` and unknown fields are ignored.
