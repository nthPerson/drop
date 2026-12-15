"""The agent's side of the agent protocol (C5), over M1's `ApiClient` on listener T.

Every method lets `CliError` through as `ApiClient` raises it (401 `bad_token` exit 3, transport
errors and 5xx exit 4, ...), except the two answers that are part of the protocol's normal
course: `claim` returns None when the delivery is no longer pending (another claim won), and
`progress`, `complete` and `fail` return False when this machine's claim has lapsed.
"""
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import httpx

from drop.agent.messages import FAIL_CODE, clean_message
from drop.agent.model import Claimed, DeliveryResult
from drop.agent.sse import SseEvent, iter_sse
from drop.cli.api import ApiClient, bad_response
from drop.cli.errors import CliError
from drop.common.ids import is_id

# The server pings every 20 s: a read that waits 60 s has missed two.
STREAM_TIMEOUT = httpx.Timeout(connect=10, read=60, write=10, pool=10)


class AgentApi:
    def __init__(self, api: ApiClient):
        self.api = api
        # Called after each `progress` request the server answered: the agent's heartbeat
        # (`Agent` sets it), so a long write that renews its claim keeps the agent alive in
        # its status file.
        self.on_renew: Callable[[], None] | None = None

    def me(self) -> dict[str, Any]:
        return self.api.get_json("/api/v1/me")

    def report_state(self, state: dict[str, Any]) -> list[str]:
        """Sends the state report; returns the aliases the server refused."""
        refused = self.api.put_json("/api/v1/agent/state", state).get("aliases_refused")
        if not isinstance(refused, list) or not all(isinstance(a, str) for a in refused):
            raise bad_response()
        return refused

    def devices(self) -> list[dict]:
        """The devices the server lists (`GET /api/v1/devices` on T); `bad_response` for any
        answer that is not a list of objects."""
        devices = self.api.get_json("/api/v1/devices").get("devices")
        if not isinstance(devices, list) or not all(isinstance(d, dict) for d in devices):
            raise bad_response()
        return devices

    def pending(self) -> list[dict[str, Any]]:
        """This machine's pending deliveries, oldest first."""
        deliveries = self.api.get_json("/api/v1/agent/deliveries").get("deliveries")
        if not isinstance(deliveries, list) or not all(_is_delivery(d) for d in deliveries):
            raise bad_response()
        return deliveries

    def claim(self, delivery_id: str) -> Claimed | None:
        if not is_id(delivery_id):
            raise bad_response()
        try:
            body = self.api.post_json(f"/api/v1/deliveries/{delivery_id}/claim", {})
        except CliError as error:
            if error.code == "not_pending":
                return None
            raise
        delivery, item, claim = body.get("delivery"), body.get("item"), body.get("claim")
        if not (_is_delivery(delivery) and delivery["id"] == delivery_id
                and isinstance(item, dict) and is_id(claim)):
            raise bad_response()
        return Claimed(delivery, item, claim)

    def progress(self, c: Claimed, bytes_done: int) -> bool:
        """Renews the claim; False when it has lapsed. Calls `on_renew` either way."""
        held = self._held(c, "progress", {"claim": c.claim, "bytes": bytes_done})
        if self.on_renew is not None:
            self.on_renew()
        return held

    def complete(self, c: Claimed, result: DeliveryResult | None) -> bool:
        """Reports the delivery as delivered (`result` None for a notice); False when the claim
        has lapsed. A result the server cannot store is 422 `bad_result`: never send it again."""
        return self._held(c, "complete", {
            "claim": c.claim, "result": None if result is None else result.as_json()})

    def fail(self, c: Claimed, code: str, message: str) -> bool:
        """Reports the delivery as failed; False when the claim has lapsed. A code the server
        would refuse is sent as `agent_error`, and the message is cleaned and cut to fit, so a
        failure can always be reported."""
        if not FAIL_CODE.fullmatch(code):
            code = "agent_error"
        return self._held(c, "fail", {"claim": c.claim, "code": code,
                                      "message": clean_message(message)})

    def _held(self, c: Claimed, action: str, body: dict[str, Any]) -> bool:
        try:
            self.api.post_json(f"/api/v1/deliveries/{c.delivery['id']}/{action}", body)
        except CliError as error:
            if error.code == "not_claimed":
                return False
            raise
        return True

    @contextmanager
    def stream(self) -> Iterator[Iterator[SseEvent]]:
        """The agent's event stream (C5): `delivery.*` frames for this machine and pings. A
        broken or silent connection raises `CliError` `unreachable` while it is read."""
        with self.api.stream("/api/v1/agent/events", timeout=STREAM_TIMEOUT) as response:
            # httpx joins chunks into lines and decodes them whole, so a line or a UTF-8
            # character split across chunks, and `\r\n`, arrive intact.
            yield iter_sse(response.iter_lines())

    def fetch_file(self, item_id: str, idx: int, sink: Callable[[bytes], None]) -> None:
        """Streams the item's file number `idx` into `sink`, chunk by chunk."""
        if not is_id(item_id) or type(idx) is not int:
            raise bad_response()
        with self.api.stream(f"/api/v1/items/{item_id}/files/{idx}") as response:
            for chunk in response.iter_bytes():
                sink(chunk)


def _is_delivery(value: object) -> bool:
    return (isinstance(value, dict) and is_id(value.get("id"))
            and type(value.get("attempt")) is int and value["attempt"] >= 1)
