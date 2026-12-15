"""What the agent holds while it handles a delivery, and what it reports back (C1, C5)."""
from dataclasses import dataclass
from typing import Any

from drop.common.names import Rename


@dataclass(frozen=True)
class Claimed:
    """A delivery this agent has claimed: the delivery (C1), its item (C3) and the claim id."""
    delivery: dict
    item: dict
    claim: str


@dataclass(frozen=True)
class DeliveryResult:
    """Where a delivery landed: the absolute path, the top-level names placed (relative to the
    root, `/`-separated) and every name that was changed on the way."""
    path: str | None
    placed: list[str]
    renames: list[Rename]

    def as_json(self) -> dict[str, Any]:
        """The result as `complete` sends it (C5)."""
        return {"path": self.path, "placed": list(self.placed),
                "renames": [{"from": r.original, "to": r.written} for r in self.renames]}

    @classmethod
    def from_json(cls, obj: object) -> "DeliveryResult":
        """The inverse of `as_json`; `ValueError` for anything else."""
        if not isinstance(obj, dict) or set(obj) != {"path", "placed", "renames"}:
            raise ValueError("not a delivery result")
        path, placed, renames = obj["path"], obj["placed"], obj["renames"]
        if not (path is None or isinstance(path, str)):
            raise ValueError("bad path")
        if not isinstance(placed, list) or not all(isinstance(p, str) for p in placed):
            raise ValueError("bad placed")
        if not isinstance(renames, list) or not all(
                isinstance(r, dict) and set(r) == {"from", "to"}
                and isinstance(r["from"], str) and isinstance(r["to"], str) for r in renames):
            raise ValueError("bad renames")
        return cls(path, placed, [Rename(r["from"], r["to"]) for r in renames])
