"""`drop agent init|roots|deny|alias`: the folders this machine accepts deliveries into
(`agent.toml`, `drop.agent.policy`); nothing there talks to the server. `drop agent run`: the
agent itself, which receives deliveries into those folders until it is stopped. `drop agent
pause|resume`: the flag file the running agent polls."""

import argparse
import functools
import os
import signal
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from drop.agent import deliver
from drop.agent import policy as agent_policy
from drop.agent import service as agent_service
from drop.agent.api import AgentApi
from drop.agent.files import agent_files
from drop.agent.journal import Journal
from drop.agent.lock import AgentLock
from drop.agent.log import open_log
from drop.agent.runner import Agent
from drop.agent.status import write_status
from drop.cli.errors import (
    ENROLL_HINT,
    EXIT_AUTH,
    EXIT_NOT_FOUND,
    EXIT_REFUSED,
    EXIT_USAGE,
    CliError,
)
from drop.cli.output import Context, Result
from drop.common.destinations import MACHINE_NAME, is_root_alias
from drop.common.fsops import write_atomically
from drop.common.paths import has_unsafe_chars
from drop.common.timeutil import now_utc, to_iso

_RESTART = "Restart the agent for this to take effect."
RUNS_AS = ("systemd", "startup", "foreground")
# `run` tries the agent's lock this many times, this far apart, before `already_running`: on
# Windows the tray probes that lock (takes it and lets go at once), and both start at sign-in.
LOCK_TRIES = 5
LOCK_WAIT_S = 0.2
_lock_sleep = time.sleep  # tests replace it


def register(subparsers: Any) -> None:
    agent = subparsers.add_parser("agent", help="the folders this machine accepts deliveries into")
    actions = agent.add_subparsers(dest="agent_action", metavar="ACTION", required=True)

    p = _leaf(actions, "init", "write agent.toml with the default folders and create them")
    p.add_argument("--force", action="store_true", help="write the defaults over an existing file")
    p.set_defaults(func=init)

    roots = _leaf(actions, "roots", "list the folders deliveries may go to")
    roots.set_defaults(func=roots_list)
    roots_actions = roots.add_subparsers(dest="roots_action", metavar="ACTION")
    p = _leaf(roots_actions, "add", "add a folder under ALIAS, or point ALIAS at another one")
    p.add_argument("alias", metavar="ALIAS")
    p.add_argument("path", metavar="PATH")
    p.set_defaults(func=roots_add)
    p = _leaf(roots_actions, "remove", "stop accepting deliveries into ALIAS")
    p.add_argument("alias", metavar="ALIAS")
    p.set_defaults(func=roots_remove)

    deny = _leaf(actions, "deny", "add to the paths deliveries never go into on this machine")
    deny_actions = deny.add_subparsers(dest="deny_action", metavar="ACTION", required=True)
    for name, func, text in (("add", deny_add, "never deliver into PATH"),
                             ("remove", deny_remove, "remove a path added with deny add")):
        p = _leaf(deny_actions, name, text)
        p.add_argument("path", metavar="PATH")
        p.set_defaults(func=func)

    p = _leaf(actions, "run", "receive deliveries into this machine's folders until stopped")
    p.add_argument("--runs-as", choices=RUNS_AS, default="foreground",
                   help="what started it: the systemd user unit, the Windows Startup folder, or "
                        "a person (the default)")
    p.add_argument("--token-store", choices=("file",),
                   help="read the token from the file store, as DROP_TOKEN_STORE=file does")
    p.add_argument("--config-dir", metavar="DIR",
                   help="use this configuration folder, as DROP_CONFIG_DIR=DIR does")
    p.add_argument("--desktop", action="store_true",
                   help="also tell the Windows desktop of each arrival (Windows only)")
    p.set_defaults(func=run)

    _leaf(actions, "pause", "stop taking deliveries until resume; they wait on the server") \
        .set_defaults(func=pause)
    _leaf(actions, "resume", "take deliveries again after a pause").set_defaults(func=resume)

    alias = _leaf(actions, "alias", "other names this machine answers to")
    alias_actions = alias.add_subparsers(dest="alias_action", metavar="ACTION", required=True)
    for name, func, text in (("add", alias_add, "answer to NAME as well"),
                             ("remove", alias_remove, "stop answering to NAME")):
        p = _leaf(alias_actions, name, text)
        p.add_argument("name", metavar="NAME")
        p.set_defaults(func=func)

    svc = _leaf(actions, "service", "run the agent at logon: a systemd user unit or a Startup "
                                    "shortcut")
    svc_actions = svc.add_subparsers(dest="service_action", metavar="ACTION", required=True)
    for name, text in (("install", "install the service and (re)start the agent"),
                       ("uninstall", "stop the agent and remove the service"),
                       ("start", "start the agent"),
                       ("stop", ("stop the agent (on Linux it finishes the delivery in hand "
                                 "first; on Windows that delivery ends as interrupted and can be "
                                 "retried)")),
                       ("status", "say whether the service is installed and the agent runs")):
        _leaf(svc_actions, name, text).set_defaults(func=service_command)


def _leaf(actions: Any, name: str, text: str) -> argparse.ArgumentParser:
    """A sub-command parser that takes `--json` too (`main` adds it to the top level only)."""
    p = actions.add_parser(name, help=text)
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                   help="print one JSON object (for scripts and Claude Code)")
    return p


# --- shared ----------------------------------------------------------------------------------


def _config_dir(ctx: Context) -> Path:
    return Path(os.path.abspath(ctx.config_dir()))


def policy_error(error: agent_policy.PolicyError, config_dir: Path) -> CliError:
    path = config_dir / agent_policy.AGENT_FILE
    if error.code == "agent_not_configured":
        return CliError("agent_not_configured",
                        f"This machine has no agent configuration ({path}).",
                        exit_code=EXIT_AUTH, hint="Run: drop agent init")
    return CliError("bad_agent_config",
                    f"This machine's agent configuration {path} is damaged: {error.detail}.",
                    exit_code=EXIT_AUTH,
                    hint="Fix the file by hand, or run drop agent init --force to replace it "
                         "with the defaults: that loses every root, denied path and alias in it.")


def _load(ctx: Context) -> tuple[agent_policy.AgentConfig, agent_policy.Policy]:
    config_dir = _config_dir(ctx)
    try:
        cfg = agent_policy.read_config(config_dir)
        return cfg, agent_policy.load_policy(config_dir, environ=ctx.environ)
    except agent_policy.PolicyError as error:
        raise policy_error(error, config_dir) from None


def _save(ctx: Context, cfg: agent_policy.AgentConfig) -> None:
    config_dir = _config_dir(ctx)
    try:
        agent_policy.save_config(config_dir, cfg.roots, cfg.deny, cfg.aliases)
    except OSError as error:
        raise CliError("config_unwritable",
                       f"Drop cannot write {config_dir / agent_policy.AGENT_FILE} "
                       f"({type(error).__name__}).", exit_code=EXIT_AUTH,
                       hint="Check that folder's owner and permissions, or set DROP_CONFIG_DIR "
                            "to another folder.") from None


def _place(ctx: Context, home: Path) -> dict[str, Any]:
    return {"home": home, "environ": ctx.environ, "platform": sys.platform}


def _bad_path() -> CliError:
    return CliError("bad_path", "That path is empty, is not valid UTF-8, or holds a control or "
                    "bidi character.", exit_code=EXIT_USAGE)


def _utf8(text: str) -> bool:
    try:
        text.encode("utf-8")  # a non-UTF-8 name arrives as surrogate escapes, which fail here
    except UnicodeEncodeError:
        return False
    return True


def _expanded(raw: str, place: dict[str, Any]) -> str:
    """`raw` with `~` and variables expanded; a variable that is not set is refused."""
    if not raw or not _utf8(raw) or has_unsafe_chars(raw):
        raise _bad_path()
    try:
        return agent_policy.expand_text(raw, **place)
    except agent_policy.UnusablePath as unusable:
        raise CliError("variable_not_set", f"{raw} uses the variable {unusable.variable}, which "
                       "is not set.", exit_code=EXIT_USAGE,
                       hint="Set it, or give the path without it.") from None


def _as_read_back(stored: str, place: dict[str, Any]) -> str:
    """`stored`, refused unless the agent will read it back as this same path."""
    if not _utf8(stored) or has_unsafe_chars(stored):
        raise _bad_path()
    if not agent_policy.reads_as_written(stored, home=place["home"], environ=place["environ"]):
        raise CliError("ambiguous_path", f"{stored} cannot be stored: its name contains text "
                       "Drop would read as a variable ($NAME, ${NAME} or %NAME%) or as ~.",
                       exit_code=EXIT_USAGE, hint="Rename the folder, or choose another one.")
    return stored


def _root_to_store(raw: str, place: dict[str, Any]) -> str:
    """`raw` as written when it names an absolute path once expanded; a relative one is stored
    absolute, since the agent does not run in this folder."""
    text = _expanded(raw, place)
    return raw if Path(text).is_absolute() else _as_read_back(os.path.abspath(text), place)


def _deny_to_store(raw: str, place: dict[str, Any]) -> str:
    """A denied path is stored expanded and absolute: what it protects cannot change later."""
    return _as_read_back(os.path.abspath(_expanded(raw, place)), place)


# --- init ------------------------------------------------------------------------------------


def init(args: argparse.Namespace, ctx: Context) -> Result:
    config_dir = _config_dir(ctx)
    path = config_dir / agent_policy.AGENT_FILE
    if path.exists() and not args.force:
        exists = f"{path} exists already; drop agent init --force writes the defaults over it."
        return Result({"config": str(path), "created": False}, [exists])
    cfg = agent_policy.default_config(sys.platform, ctx.environ)
    _save(ctx, cfg)
    place = _place(ctx, agent_policy.default_home(ctx.environ))
    lines = [f"Wrote {path}."]
    for alias, configured in cfg.roots.items():
        folder = agent_policy.expand(configured, **place)
        if not os.path.exists(folder):
            try:
                folder.mkdir(parents=True)
                lines.append(f"Created {folder} for {alias}.")
            except OSError:
                pass  # `drop agent roots` names it as a problem
    return Result({"config": str(path), "created": True}, lines)


# --- roots -----------------------------------------------------------------------------------


def roots_list(args: argparse.Namespace, ctx: Context) -> Result:
    cfg, policy = _load(ctx)
    place = _place(ctx, policy.home)
    entries = []
    for alias, configured in cfg.roots.items():
        root = policy.roots.get(alias)
        if root is not None:
            path = str(root.path)
        else:
            try:
                path = str(agent_policy.locate(configured, **place)[1])
            except agent_policy.UnusablePath:
                path = configured  # `problems` says why
        entries.append({"alias": alias, "configured": configured, "path": path,
                        "usable": root is not None})
    width = max((len(e["alias"]) for e in entries), default=0)
    lines = [f"{e['alias']:<{width}}  {e['path']}" + ("" if e["usable"] else "  (not usable)")
             for e in entries]
    return Result({"roots": entries, "problems": list(policy.problems)},
                  lines + list(policy.problems))


def roots_add(args: argparse.Namespace, ctx: Context) -> Result:
    if not is_root_alias(args.alias):
        raise CliError("bad_alias", f"{args.alias} is not a root alias: use 1 to 32 lower-case "
                       "letters, digits, - or _, starting with a letter (not notify).",
                       exit_code=EXIT_USAGE)
    cfg, policy = _load(ctx)
    place = _place(ctx, policy.home)
    configured = _root_to_store(args.path, place)
    lexical, real = agent_policy.locate(configured, **place)
    if not os.path.isdir(real):
        raise CliError("not_a_directory", f"{args.path} is not an existing folder.",
                       exit_code=EXIT_USAGE, hint="Create the folder first.")
    reason = agent_policy.root_refusal(lexical, real, policy.deny, platform=place["platform"])
    if reason is not None:
        raise CliError("denied", f"{args.path} {agent_policy.ROOT_REFUSALS[reason]}, so it "
                       "cannot be a root.", exit_code=EXIT_REFUSED, hint="Choose another folder.")
    _save(ctx, agent_policy.AgentConfig({**cfg.roots, args.alias: configured}, cfg.deny,
                                        cfg.aliases))
    root = {"alias": args.alias, "configured": configured, "path": str(real), "usable": True}
    return Result({"root": root}, [f"Root {args.alias} is {real}. {_RESTART}"])


def roots_remove(args: argparse.Namespace, ctx: Context) -> Result:
    cfg, _ = _load(ctx)
    if args.alias not in cfg.roots:
        raise CliError("not_found", f"There is no root {args.alias}.", exit_code=EXIT_NOT_FOUND,
                       hint="List them: drop agent roots")
    if args.alias == agent_policy.INBOX:
        raise CliError("inbox_required", "The inbox root cannot be removed: deliveries that name "
                       "no root go there.", exit_code=EXIT_REFUSED,
                       hint="Point it at another folder: drop agent roots add inbox PATH")
    roots = {a: p for a, p in cfg.roots.items() if a != args.alias}
    _save(ctx, agent_policy.AgentConfig(roots, cfg.deny, cfg.aliases))
    return Result({"removed": args.alias}, [f"Removed root {args.alias}. {_RESTART}"])


# --- deny ------------------------------------------------------------------------------------


def deny_add(args: argparse.Namespace, ctx: Context) -> Result:
    cfg, policy = _load(ctx)
    path = _deny_to_store(args.path, _place(ctx, policy.home))
    paths = cfg.deny if path in cfg.deny else [*cfg.deny, path]
    _save(ctx, agent_policy.AgentConfig(cfg.roots, paths, cfg.aliases))
    return Result({"deny": paths}, [f"Deliveries never go into {path}. {_RESTART}"])


def deny_remove(args: argparse.Namespace, ctx: Context) -> Result:
    cfg, policy = _load(ctx)
    place = _place(ctx, policy.home)
    path = _deny_to_store(args.path, place)

    def same(entry: str) -> bool:  # an entry written by hand may still read `~/x`
        # `_load` has already refused the file if any entry cannot be expanded.
        return entry == path or str(agent_policy.expand(entry, **place)) == path

    paths = [p for p in cfg.deny if not same(p)]
    if len(paths) == len(cfg.deny):
        raise CliError("not_found", f"{path} is not among the paths added with drop agent deny "
                       "add.", exit_code=EXIT_NOT_FOUND)
    _save(ctx, agent_policy.AgentConfig(cfg.roots, paths, cfg.aliases))
    return Result({"deny": paths}, [f"Removed {path} from the denied paths. {_RESTART}"])


# --- alias -----------------------------------------------------------------------------------


def alias_add(args: argparse.Namespace, ctx: Context) -> Result:
    if not MACHINE_NAME.fullmatch(args.name):
        raise CliError("bad_alias", f"{args.name} is not a machine name: use lower-case letters, "
                       "digits and -, at most 63, not starting or ending with -.",
                       exit_code=EXIT_USAGE)
    cfg, _ = _load(ctx)
    aliases = cfg.aliases if args.name in cfg.aliases else [*cfg.aliases, args.name]
    _save(ctx, agent_policy.AgentConfig(cfg.roots, cfg.deny, aliases))
    return Result({"aliases": aliases}, [f"This machine also answers to {args.name}. {_RESTART}"])


def alias_remove(args: argparse.Namespace, ctx: Context) -> Result:
    cfg, _ = _load(ctx)
    if args.name not in cfg.aliases:
        raise CliError("not_found", f"{args.name} is not one of this machine's aliases.",
                       exit_code=EXIT_NOT_FOUND)
    aliases = [a for a in cfg.aliases if a != args.name]
    _save(ctx, agent_policy.AgentConfig(cfg.roots, cfg.deny, aliases))
    line = f"This machine no longer answers to {args.name}. {_RESTART}"
    return Result({"aliases": aliases}, [line])


# --- service ---------------------------------------------------------------------------------


def service_command(args: argparse.Namespace, ctx: Context) -> Result:
    """`drop agent service ACTION`; never asks anything. `install` first checks that the agent
    has what it needs to run (an enrolment and `agent.toml`), so it never installs an agent that
    would only exit."""
    environ = dict(ctx.environ)
    if environ.get("DROP_CONFIG_DIR"):  # the service does not run in this folder
        environ["DROP_CONFIG_DIR"] = str(_config_dir(ctx))
    svc = agent_service.service_for(sys.platform, environ=environ, config_dir=_config_dir(ctx))
    action = args.service_action
    if action == "install":
        ctx.config()
        _load(ctx)
        report = svc.install()
    elif action == "uninstall":
        report = svc.uninstall()
    elif action == "start":
        report = svc.start()
    elif action == "stop":
        report = svc.stop()
    else:
        report = svc.status()
    return Result(report, [report["detail"]])


# --- pause and resume ------------------------------------------------------------------------

PAUSED = "Paused: deliveries wait on the server until drop agent resume."
RESUMED = "Resumed: the agent takes deliveries again."


def _flag_unwritable(path: Path, error: OSError) -> CliError:
    return CliError("config_unwritable", f"Drop cannot change {path} ({type(error).__name__}).",
                    exit_code=EXIT_AUTH, hint="Check that folder's owner and permissions.")


def pause(args: argparse.Namespace, ctx: Context) -> Result:
    """Writes the pause flag. A running agent sees it at the stream's next frame (pings come
    every 20 s), finishes any delivery it is writing, and closes its stream."""
    files = agent_files(_config_dir(ctx))
    try:
        files.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_atomically(files.paused, to_iso(now_utc()) + "\n", newline="\n")
    except OSError as error:
        raise _flag_unwritable(files.paused, error) from None
    return Result({"paused": True}, [PAUSED])


def resume(args: argparse.Namespace, ctx: Context) -> Result:
    """Removes the pause flag; the agent reconnects within `PAUSE_POLL_S` and drains."""
    files = agent_files(_config_dir(ctx))
    try:
        files.paused.unlink(missing_ok=True)
    except OSError as error:
        raise _flag_unwritable(files.paused, error) from None
    return Result({"paused": False}, [RESUMED])


# --- run -------------------------------------------------------------------------------------


def _take_lock(lock: AgentLock) -> bool:
    """Takes `lock`, trying `LOCK_TRIES` times `LOCK_WAIT_S` apart; False while another holds
    it all that time."""
    for attempt in range(LOCK_TRIES):
        if lock.acquire():
            return True
        if attempt < LOCK_TRIES - 1:
            _lock_sleep(LOCK_WAIT_S)
    return False


def run(args: argparse.Namespace, ctx: Context) -> Result:
    if args.desktop and sys.platform != "win32":
        raise CliError("windows_only", "drop agent run --desktop runs on Windows only.",
                       exit_code=EXIT_REFUSED, hint="Run it without --desktop.")
    # A Startup shortcut cannot set these variables itself.
    if args.token_store == "file":
        ctx.environ = {**ctx.environ, "DROP_TOKEN_STORE": "file"}
    if args.config_dir:
        ctx.environ = {**ctx.environ, "DROP_CONFIG_DIR": args.config_dir}
    config_dir = _config_dir(ctx)
    _, policy = _load(ctx)
    api = ctx.api()
    files = agent_files(config_dir)
    lock = AgentLock(files.lock)
    if not _take_lock(lock):
        raise CliError("already_running", "An agent is already running for this user on this "
                       "machine.", exit_code=EXIT_REFUSED, hint="See it: drop agent service status")
    stop = threading.Event()
    try:
        log_handler = open_log(config_dir)
        try:
            agent_api = AgentApi(api)
            # The server's address is recorded on each file (Windows' Mark of the Web).
            perform = functools.partial(deliver.perform, policy=policy, api=agent_api,
                                        host_url=ctx.config().server_url)
            hooks = None
            if args.desktop:  # Windows only (refused above): nothing imports drop.desktop else
                from drop.desktop.hooks import for_agent
                hooks = for_agent(config_dir, policy, ctx.environ)
            agent = Agent(agent_api, Journal(files.journal), perform, policy=policy,
                          runs_as=args.runs_as, status_path=files.status, sleep=stop.wait,
                          hooks=hooks, paused=files.paused.exists)
            with _stop_on_signals(stop, agent):
                code = agent.run(stop)
            try:
                write_status(files.status, stopped_at=now_utc())
            except OSError:
                pass  # the next run reads this one as an unclean stop
        finally:
            log_handler.close()
    finally:
        lock.release()
    if code == EXIT_AUTH:
        raise CliError(agent.stopped_by or "bad_token", "The server no longer accepts this "
                       "machine's token: it was revoked, or the machine was enrolled again.",
                       exit_code=EXIT_AUTH, hint=ENROLL_HINT)
    if agent.stopped_by == "client_too_old":
        raise api.too_old(None)
    if agent.stopped_by == "server_too_old":
        raise CliError("server_too_old", "The Drop server is older than this agent needs (0.3.0 "
                       "or newer).", exit_code=EXIT_REFUSED, hint="Update the server first.")
    return Result({"stopped": True}, ["The agent stopped."])


@contextmanager
def _stop_on_signals(stop: threading.Event, agent: Agent) -> Iterator[None]:
    """SIGINT and SIGTERM set `stop`. An agent waiting for the server stops at once; one writing
    a delivery finishes and reports it first, and claims no more. A second signal stops it at
    once whatever it is doing, as Ctrl-C does (the journal reports that delivery as interrupted
    on the next start). On Windows the service stops the agent with TerminateProcess instead."""
    def handler(signum: int, frame: Any) -> None:
        if stop.is_set():
            raise KeyboardInterrupt
        stop.set()
        agent.stop_now_if_idle()

    previous = {}
    for sig in (signal.SIGINT, signal.SIGTERM):  # both exist on Windows too
        try:
            previous[sig] = signal.signal(sig, handler)
        except ValueError:  # not the main thread (a test): nothing to stop the agent by signal
            pass
    try:
        yield
    finally:
        for sig, old in previous.items():
            signal.signal(sig, signal.SIG_DFL if old is None else old)
