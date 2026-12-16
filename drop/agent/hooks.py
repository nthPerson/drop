"""What the agent calls on each arrival, for a desktop that shows it (M5: toasts and the tray on
Windows, `drop.desktop`). The agent runs without hooks everywhere else.

The agent calls both methods on the thread that runs it, after the server has the receipt: a
hook can neither change a receipt nor delay one. An exception from a hook is logged by its type
only and the agent goes on (a `CliError` that concerns more than the one call, an unreachable
server or a refused token, is still raised as the agent's own would be)."""
from typing import Protocol

from drop.agent.model import Claimed, DeliveryResult


class AgentHooks(Protocol):
    notifies: bool  # shows a toast for each delivery: the state report says so (`notifies`)

    def delivered(self, c: Claimed, result: DeliveryResult | None) -> None:
        """Once for each delivery the server accepted as delivered (`result` None for a
        notice); never for a failure, nor when the claim had lapsed."""

    def machines(self, devices: list[dict]) -> None:
        """The devices `GET /api/v1/devices` lists: after each state report, and at most every
        `runner.MACHINES_S` while the agent listens."""
