"""`drop deliver` (an item already in the feed, to a machine) and `drop status` (its receipts)."""

import argparse
from typing import Any

from drop.cli import dest
from drop.cli.api import ApiClient
from drop.cli.errors import CliError
from drop.cli.output import Context, Result
from drop.cli.refs import resolve_ref
from drop.common.ids import is_id

STATUS_HELP = ("Show where an item's deliveries have got to. ID is a delivery id or an item id "
               "(both are ULIDs): it is looked up as a delivery first, then as an item; a "
               "delivery id shows every delivery of its item")


def register(subparsers: Any) -> None:
    p = subparsers.add_parser("deliver", help="deliver an item in the feed to a machine")
    p.add_argument("ref", metavar="ID|latest[:kind]")
    dest.add_arguments(p, required=True)
    p.set_defaults(func=deliver)

    p = subparsers.add_parser("status", help="show where an item's deliveries have got to",
                              description=STATUS_HELP + ".")
    p.add_argument("ref", metavar="ID|latest[:kind]")
    p.set_defaults(func=status)


def deliver(args: argparse.Namespace, ctx: Context) -> Result:
    api = ctx.api()
    dest.require_deliveries(dest.server_info(api))
    item = resolve_ref(api, args.ref)
    target = dest.resolve_destination(args.to, dest.devices(api),
                                      is_text=item["kind"] in ("text", "link"))
    try:
        answer = api.post_json(f"/api/v1/items/{item['id']}/deliveries", target.body())
    except CliError as error:
        raise dest.refused(error, target, api) from None
    return dest.report(api, {"item": item["id"]}, [], [answer["delivery"]],
                       wait=not args.no_wait, timeout_s=args.timeout)


def status(args: argparse.Namespace, ctx: Context) -> Result:
    api = ctx.api()
    dest.require_deliveries(dest.server_info(api))
    item_id, deliveries = _receipts(api, args.ref)
    online = dest.online_by_device(api)
    presence = [online.get(d["target"]["id"]) for d in deliveries]
    lines = [dest.receipt_text(d, o) for d, o in zip(deliveries, presence, strict=True)]
    return Result({"item": item_id,
                   "deliveries": [dest.summary(d, o) for d, o in zip(deliveries, presence,
                                                                    strict=True)]},
                  lines or ["Not sent to any machine."])


def _receipts(api: ApiClient, ref: str) -> tuple[str | None, list[dict]]:
    """The item `ref` names and its deliveries, oldest first. A ULID is tried as a delivery
    first; on 404 it is an item reference, as is anything else (`latest[:kind]`)."""
    if is_id(ref.upper()):
        try:
            delivery = api.get_json(f"/api/v1/deliveries/{ref.upper()}")
        except CliError as error:
            if error.code != "not_found":
                raise
        else:
            return _with_its_item(api, delivery)
    item = resolve_ref(api, ref)
    return item["id"], item["deliveries"]


def _with_its_item(api: ApiClient, delivery: dict) -> tuple[str | None, list[dict]]:
    """Every delivery of `delivery`'s item; only `delivery` once the item is deleted or purged."""
    item_id = delivery["item_id"]
    if item_id is None:
        return None, [delivery]
    try:
        item = api.get_json(f"/api/v1/items/{item_id}")
    except CliError as error:
        if error.code != "not_found":
            raise
        return item_id, [delivery]
    return item_id, item["deliveries"]
