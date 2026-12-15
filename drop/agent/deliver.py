"""Performing a claimed delivery (spec §6): the item written into one of this machine's roots
through the safe writer, with the stricter rules for deliveries the Claude connector asked for.

`perform` decides, writes and returns the result to report; `Agent.handle` journals and reports
it. A refusal is raised: `DeliveryRefused` for what the delivery itself decides, `WriteRefused`
from the writer (with what it had already placed). A transport error while fetching is raised as
`ApiClient` raises it, for the run loop to keep the claim. Nothing here opens or runs a file.
"""
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from drop.agent.api import AgentApi
from drop.agent.messages import DeliveryRefused
from drop.agent.model import Claimed, DeliveryResult
from drop.agent.policy import INBOX, Policy, connector_vet, connector_vet_head, git_vet
from drop.cli.errors import EXIT_AUTH, CliError
from drop.common import results
from drop.common.entries import BadEntries, item_entries
from drop.common.ids import is_id
from drop.common.safewrite import (
    Fetch,
    ManifestFile,
    WriteResult,
    sub_segments,
    text_item_file,
    write_item,
)

# Who asked for a delivery (C1's `requested_via`). The owner's own requests get the owner's rules;
# the Claude connector's, and the phone shortcut's (M4, until that milestone decides otherwise),
# the strictest: inbox only, no sub-folder, the connector's vets, no executable bit. Anything else
# is refused, never guessed. No delivery, whoever asked, carries a git repository.
OWNER_ORIGINS = frozenset({"web", "cli"})
STRICT_ORIGINS = frozenset({"connector", "shortcut"})
_clock = time.monotonic  # when the claim was last renewed (tests replace it)


def perform(c: Claimed, policy: Policy, api: AgentApi, *, host_url: str,
            platform: str = sys.platform, progress_every_s: float = 30) -> DeliveryResult | None:
    """Writes the claimed delivery and returns its result; None for a notice, which writes
    nothing. While the files download the claim is renewed at most every `progress_every_s`."""
    delivery = c.delivery
    via = delivery.get("requested_via")
    if not (isinstance(via, str) and via in OWNER_ORIGINS | STRICT_ORIGINS):
        raise DeliveryRefused("bad_item")
    mode = delivery.get("mode")
    if mode == "notify":
        return None
    sub = delivery.get("sub")
    if mode != "folder" or not isinstance(sub, str):
        raise DeliveryRefused("bad_item")
    alias = delivery.get("root")
    strict = via in STRICT_ORIGINS
    # Before the root is looked up: a strict delivery anywhere but the inbox is refused as such,
    # whatever roots this machine has.
    if strict and (alias != INBOX or sub != ""):
        raise DeliveryRefused("not_connector_safe")
    root = policy.roots.get(alias) if isinstance(alias, str) else None
    if root is None:
        raise DeliveryRefused("unknown_root")
    files, empty_dirs, fetch = _contents(c, api, progress_every_s)
    if strict:
        rules: dict[str, Any] = {"vet": connector_vet, "vet_head": connector_vet_head,
                                 "restore_exec": False}
    else:
        # A `.git` or `.hg` is refused at any depth whoever asked (`git_vet`); the connector's
        # vet refuses that and more.
        rules = {"vet": git_vet, "vet_head": None, "restore_exec": platform != "win32"}
    total = sum(f.size for f in files)
    # The deny list applies whoever asked; tool files are never allowed into a root.
    written = write_item(root.path, files, empty_dirs, fetch, sub=sub, host_url=host_url,
                         home=policy.home, denied_paths=policy.deny, allow_tool_files=False,
                         before_place=lambda: _confirm_claim(c, api, total), **rules)
    return _fitted(_result(root.path, sub, written))


def _confirm_claim(c: Claimed, api: AgentApi, bytes_done: int) -> None:
    """Renews the claim once more right before anything is placed: a delivery cancelled, whose
    item was deleted or whose machine was removed while it downloaded is never placed. The
    periodic renewals alone miss an item that downloads in less than one interval.

    `claim_lost` when the server no longer holds the claim (409), no longer knows the delivery
    (404) or refuses this machine's token (401). Any other error is raised as it came (the run
    loop keeps the claim); either way the writer removes the staging and places nothing."""
    try:
        held = api.progress(c, bytes_done)
    except CliError as error:
        if error.exit_code != EXIT_AUTH and error.code != "not_found":
            raise
        held = False
    if not held:
        raise DeliveryRefused("claim_lost")


def _contents(c: Claimed, api: AgentApi,
              progress_every_s: float) -> tuple[list[ManifestFile], list[str], Fetch]:
    """The item's files, its empty folders and how to fetch them; `bad_item` for an item the
    writer cannot use."""
    item = c.item
    if not isinstance(item, dict) or not is_id(item.get("id")):
        raise DeliveryRefused("bad_item")
    kind = item.get("kind")
    if kind in ("text", "link"):
        try:
            file, data = text_item_file(item)
        except ValueError:
            raise DeliveryRefused("bad_item") from None
        return [file], [], lambda f, sink: sink(data)
    if kind not in ("file", "files", "dir"):
        raise DeliveryRefused("bad_item")
    try:
        # The mtime goes to the writer as it came: the writer refuses a malformed one
        # (`bad_manifest`) and leaves one it cannot set.
        files, dirs = item_entries(item)
    except BadEntries:
        raise DeliveryRefused("bad_item") from None
    return files, dirs, _fetcher(c, api, progress_every_s)


def _fetcher(c: Claimed, api: AgentApi, every_s: float) -> Fetch:
    """Streams each file from the server, renewing the claim at most every `every_s` with the
    bytes received so far for the whole item; `claim_lost` once the server has taken it back."""
    done, renewed = 0, _clock()

    def fetch(f: ManifestFile, sink: Callable[[bytes], None]) -> None:
        def counted(chunk: bytes) -> None:
            nonlocal done, renewed
            sink(chunk)
            done += len(chunk)
            now = _clock()
            if now - renewed >= every_s:
                renewed = now
                if not api.progress(c, done):
                    raise DeliveryRefused("claim_lost")

        api.fetch_file(c.item["id"], f.key, counted)

    return fetch


def _result(root: Path, sub: str, written: WriteResult) -> DeliveryResult:
    """`placed` relative to the root (so with `sub`), `/`-separated; `path` the one name placed,
    or the folder they were placed in."""
    segments = sub_segments(sub)  # the writer has accepted it already
    # The writer places each top-level name straight into root/sub, as `placed` says.
    placed = ["/".join([*segments, p.name]) for p in written.placed]
    if len(written.placed) == 1:
        path = str(written.placed[0])
    elif written.placed:
        path = str(written.placed[0].parent)
    else:
        path = str(root.resolve().joinpath(*segments))
    return DeliveryResult(path, placed, list(written.renames))


def _fits(result: DeliveryResult) -> bool:
    """Whether the server can store `result` (`drop.common.results`)."""
    strings = [result.path or "", *result.placed,
               *(s for r in result.renames for s in (r.original, r.written))]
    try:
        size = results.stored_result(result.as_json())[1]
    except ValueError:  # a lone surrogate: never storable
        return False
    return (len(result.placed) <= results.MAX_RESULT_PLACED
            and len(result.renames) <= results.MAX_RESULT_RENAMES
            and all(len(s) <= results.MAX_RESULT_PATH for s in strings)
            and size <= results.MAX_RESULT_BYTES)


def _fitted(result: DeliveryResult) -> DeliveryResult:
    """`result`, or with only its top-level renames when the whole would not fit. One that still
    does not fit is sent as it is: the server refuses it (`bad_result`) and `handle` fails the
    delivery instead of sending it again."""
    if _fits(result):
        return result
    top = [r for r in result.renames if "/" not in r.original]
    return DeliveryResult(result.path, result.placed, top)
