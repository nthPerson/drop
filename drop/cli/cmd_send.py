"""`drop send` and `drop text`."""

import argparse
from pathlib import Path
from typing import Any, TextIO

from drop.cli import dest
from drop.cli.errors import EXIT_REFUSED, EXIT_USAGE, CliError
from drop.cli.output import Context, Result
from drop.cli.uploader import Progress, send_items
from drop.cli.walk import DEFAULT_EXCLUDES, plan_send

# What to do about each reason a path was left out, for the hint of `nothing_to_send`.
_WHY = {
    "excluded": "To send an excluded name, add --no-default-excludes (or drop the matching "
                "--exclude).",
    "symlink": "Symlinks are never sent; name the file or folder they point to.",
    "special": "Special files such as pipes and devices are never sent.",
    "unreadable": "Check that this user can read it.",
}


def register(subparsers: Any) -> None:
    p = subparsers.add_parser("send", help="send files and folders to the feed")
    p.add_argument("paths", nargs="+", metavar="PATH", help="files and folders to send")
    p.add_argument("--note", metavar="T", help="a title for the item")
    p.add_argument("--pin", action="store_true", help="keep the item until it is unpinned")
    p.add_argument("--exclude", action="append", default=[], metavar="PATTERN",
                   help="leave out files and folders whose name matches (repeatable)")
    p.add_argument("--no-default-excludes", action="store_true",
                   help=f"also send {', '.join(DEFAULT_EXCLUDES)}")
    dest.add_arguments(p)
    p.set_defaults(func=send)

    p = subparsers.add_parser("text", help="send a text or a link to the feed")
    p.add_argument("text", metavar="TEXT|-", help="the text, or - to read it from stdin")
    p.add_argument("--pin", action="store_true", help="keep the item until it is unpinned")
    dest.add_arguments(p)
    p.set_defaults(func=text)


def progress_reporter(stream: TextIO) -> Progress | None:
    """Writes upload progress to `stream` when it is a terminal; None otherwise."""
    if not stream.isatty():
        return None

    def report(done: int, total: int) -> None:
        stream.write(f"\r{done * 100 // total if total else 100:3d}% of {total} bytes")
        if done >= total:
            stream.write("\n")
        stream.flush()

    return report


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def send(args: argparse.Namespace, ctx: Context) -> Result:
    dest.check_arguments(args)
    excludes = (() if args.no_default_excludes else DEFAULT_EXCLUDES) + tuple(args.exclude)
    items, skipped = plan_send([Path(p) for p in args.paths], excludes=excludes)
    if not items:
        left_out = ", ".join(f"{s.rel} ({s.reason})" for s in skipped)
        raise CliError("nothing_to_send", f"Nothing was sent; left out: {left_out}.",
                       exit_code=EXIT_REFUSED,
                       hint=" ".join(dict.fromkeys(_WHY[s.reason] for s in skipped)))
    api = ctx.api()
    server = dest.server_info(api)
    # Checked before anything is uploaded: a wrong destination, or a server that cannot
    # deliver, sends nothing.
    target = None
    if args.to is not None:
        dest.require_deliveries(server)
        target = dest.resolve_destination(args.to, dest.devices(api), is_text=False)
    try:
        created, uploaded, reused = send_items(api, items, note=args.note, pin=args.pin,
                                               server=server,
                                               progress=progress_reporter(ctx.stderr),
                                               deliver=None if target is None else target.body())
    except CliError as error:
        raise error if target is None else dest.refused(error, target, api) from None
    summary = [{k: i[k] for k in ("id", "kind", "title", "total_bytes", "file_count")}
               for i in created]
    lines = [f"Sent {planned.title} ({i['kind']}, {_count(i['file_count'], 'file')}, "
             f"{_count(i['total_bytes'], 'byte')}) as {i['id']}."
             for planned, i in zip(items, summary, strict=True)]
    lines += [f"Skipped {s.rel} ({s.reason})." for s in skipped]
    lines.append(f"Uploaded {_count(uploaded, 'byte')}; {_count(reused, 'byte')} "
                 "were already on the server.")
    data = {"items": summary, "skipped": [{"path": s.rel, "reason": s.reason} for s in skipped],
            "uploaded_bytes": uploaded, "reused_bytes": reused}
    if target is None:
        return Result(data, lines)
    return dest.report(api, data, lines, [dest.delivery_of(i) for i in created],
                       wait=not args.no_wait, timeout_s=args.timeout)


def text(args: argparse.Namespace, ctx: Context) -> Result:
    dest.check_arguments(args)
    if args.text == "-":
        try:
            raw = ctx.stdin.read()
        except UnicodeDecodeError:
            # Refused rather than replaced: the owner would otherwise send altered text.
            raise CliError("not_utf8", "The text on stdin is not UTF-8.", exit_code=EXIT_USAGE,
                           hint="Convert it to UTF-8 first, or send it as a file.") from None
    else:
        raw = args.text
    body = raw.strip()
    if not body:
        raise CliError("empty_text", "There is no text to send.", exit_code=EXIT_USAGE)
    api = ctx.api()
    request = {"kind": "text", "text": body, "pin": args.pin}
    target = None
    if args.to is not None:
        dest.require_deliveries(dest.server_info(api))
        target = dest.resolve_destination(args.to, dest.devices(api), is_text=True)
        request["deliver"] = target.body()
    try:
        item = api.post_json("/api/v1/items", request)
    except CliError as error:
        raise error if target is None else dest.refused(error, target, api) from None
    data = {"item": {"id": item["id"], "kind": item["kind"]}}
    lines = [f"Sent {item['kind']} as {item['id']}."]
    if args.to is None:
        return Result(data, lines)
    return dest.report(api, data, lines, [dest.delivery_of(item)], wait=not args.no_wait,
                       timeout_s=args.timeout)
