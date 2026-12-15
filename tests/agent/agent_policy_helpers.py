"""Plain helpers for the agent's tests (`from agent_policy_helpers import ...`)."""

from collections.abc import Iterable
from pathlib import Path, PurePath

import pytest

from drop.agent.policy import Policy, Root
from drop.common import deny


def policy_with_root(alias: str, path: Path, *, platform: str = "linux",
                     extra_deny: Iterable[PurePath] = ()) -> Policy:
    """One usable root `alias` at `path`, which is also the home folder; the built-in deny list
    for `platform` (pass `"linux"` to run the Linux rows on every OS)."""
    denied = deny.builtin_paths(platform=platform, home=path, environ={},
                                config_dir=path / ".config" / "drop") + tuple(extra_deny)
    return Policy(roots={alias: Root(alias, str(path), path)}, deny=denied, aliases=(),
                  problems=(), home=path)


def claim_agent_thread(node) -> None:
    """Marks the test `node` as running an agent thread; fails it if one is running already.
    `agent_thread` and `agent_thread_refusing` share the `agent` fixture's journal, so two of
    them in one test would claim and journal the same deliveries."""
    if getattr(node, "_drop_agent_thread", False):
        pytest.fail("agent_thread and agent_thread_refusing share one journal: a test may use "
                    "only one of them.", pytrace=False)
    node._drop_agent_thread = True
