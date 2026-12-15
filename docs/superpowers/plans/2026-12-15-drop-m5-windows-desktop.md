# Drop M5 — Windows Desktop Implementation Plan

> **For agentic workers:** use superpowers:subagent-driven-development (or superpowers:executing-plans), one task at a time. This plan gives decisions, interfaces and tests, not code. Each task is one sitting. Write each named test first and watch it fail.

**Goal:** On mf-pc and thinkpad, Drop lives in the tray. An arriving file raises one Windows toast with Open and Show in folder; a text sent "To:" the machine raises one toast with Copy. Right-click → Send to → "Drop → lark-server" delivers a file. A shortcut key posts a copied screenshot to the feed. `drop install` sets all of it up per user, without admin.

**Architecture:**
- **Two processes.** The agent still starts from its Startup shortcut, now with `--desktop`. It records each arrival in `agent/recent.json`, raises the toast, and keeps the "Send to" shortcuts current. The tray is a separate `pythonw` process. It reads only the agent's files and writes one flag file (`agent/paused`), so deliveries and toasts go on if it crashes or is quit.
- **Toasts** come from a short-lived Windows PowerShell 5.1 process through WinRT, under the app id `nth.Drop`, registered in `HKCU`. Its script is a constant; the toast XML, ASCII only, goes on its stdin.
- **Toast buttons** use protocol activation: `nth-drop:<action>?d=<delivery id>&k=<key>` runs `pythonw -P -m drop.desktop handle`. The handler finds the arrival by id and key, re-checks the path, then acts. No path or feed text is ever on a command line.
- **Pause** belongs to the agent. While `agent/paused` exists, it closes its event stream and claims nothing. Presence shows the machine offline after the grace period, deliveries stay `pending`, and receipts read as queued. The server keeps no pause state.
- **One notification, not two.** The agent's state report gains `notifies: true`. The server's notifier then skips Web Push for a notify-mode `delivery.created` to that machine; failed and expired notices still go. The web switch explains this.
- **`dropw`** is a `[project.gui-scripts]` entry (no console window) for typing. Shortcuts and the handler run `pythonw.exe -P -m drop.desktop …` from the tool environment, as the agent's shortcut does today.

**Dependencies: none added**, runtime or dev, on any platform. Never `httpx2`.

| Need | Way | Why |
|---|---|---|
| Tray icon | `ctypes` hidden window + `Shell_NotifyIconW` + `TrackPopupMenu` (~250 lines) | ~15 MB all day without httpx; PowerShell+WinForms 60–80 MB; `pystray` needs Pillow for the icon alone. State and menu logic pure, tested on Linux. |
| Toasts with buttons | PowerShell 5.1 WinRT, one process per toast; buttons by protocol activation | No COM activator. `windows-toasts` needs several `winrt-*` binary wheels, and its callbacks die with its process. Toasts are rare: 0.5 s start is fine. XML built and tested in Python. |
| `.lnk` creation | PowerShell `WScript.Shell`, as `service.startup_shortcut_script` already does | Proven on both PCs; `_ps_quote` already quotes. |
| Hotkey | the Start Menu shortcut's `Hotkey` field | No code. `RegisterHotKey` is deferred (spec §14). |
| Clipboard image | `ctypes` (`PNG`, `CF_DIBV5`, `CF_DIB`) + pure-Python DIB→PNG (`zlib`) | Fast from a hotkey, no Pillow; encoder tested on Linux. |
| Registry | stdlib `winreg`, `HKCU` only | No elevation. |

**Spec:**
- Design §2 and §6: the device table, "Text and links sent to a machine", the Mark of the Web, and "nothing opened or run on arrival".
- Design §8 (a native toast from the agent, no browser push there), §13, §14.
- UI spec §9, row M5. Milestone "M5". Research: `agent.md` (tray menu, "Send to" per machine, shortcut key, protocol handler) and `00-cross-check.md` ("Duplicate notifications").
- **Built on the `m4` worktree** (0.5.0). M5 adds no migration. Every existing name below was read there; where the code differs, the code wins. Read `docs/dev/lessons.md` "Windows" first.
- **The agent shows no notification today.** `deliver.perform` returns `None` for `mode == "notify"`, and the backlog says "no pop-up exists before M5". M5 builds the first toast.

## Global Constraints

- **Stack files.** `deploy/compose.yml`, `deploy.sh`, `restore.sh` and `ci-deploy.sh` are untouched. No migration, no environment variable.
- **Imports.** `drop/` imports on Linux and on CI's `windows-latest` without a desktop. `ctypes.windll` and `winreg` are imported inside functions only. Every Win32 or PowerShell call is an injected seam (`run`, `popen`, `reg`, `shell`, `clipboard`); all logic is tested on Linux. No test needs a desktop session. Tests that need Windows APIs skip with "needs Windows".
- **Text for people.** Feed text reaches toasts only through `toast.toast_text`, and menus only through `tray.menu_text`. Both strip C0, C1 and bidi characters (`messages.UNCLEAN` plus U+0080–U+009F) and cut with "…". CLI lines still go through `terminal_safe`. Logs carry ids, codes and counts only.
- **Command lines.** Processes start from argv lists, never `shell=True`. Toasts get a constant `-Command`, with the data on stdin; shortcut scripts quote every value with `_ps_quote`. In-process CLI calls pass text on stdin (`drop text -`), and paths after `--`.
- **One write path.** Deliveries are written only by `safewrite.write_item`. M5 writes only Drop's own files: `recent.json`, `paused`, `desktop/*`, `.lnk` files and two `HKCU` keys. None of these is named by feed content. The one server-supplied part is a `MACHINE_NAME`-checked name in `Drop → <name>.lnk`.
- **Opening.** "Open" is offered when the toast is built, and done at click time, only when (1) the path re-resolves inside its root with no link or junction on the way, (2) its type is not in `connector_rules.BLOCKED_SUFFIXES`, (3) its first bytes are not `head_refused`, and (4) its `:Zone.Identifier` stream is present.

  It then opens with `os.startfile`: ShellExecute, with zone checks, as Explorer opens it. Anything else gets "Show in folder" (`SHOpenFolderAndSelectItems`, no command line). Links: `http`/`https` only.
- **Runs.** Implementers run their focused files; the controller runs the full suites once per lane. Version 0.6.0.

## Verify first (Task 3's first step: mf-pc by command line, the owner by eye)

| Claim | If false |
|---|---|
| PowerShell 5.1, started from `pythonw` with `CREATE_NO_WINDOW`, shows a toast for `nth.Drop`, registered only under `HKCU\Software\Classes\AppUserModelId\nth.Drop` (`DisplayName`, `IconUri`). | `drop install` also stamps `System.AppUserModel.ID` on `Programs\Drop\Drop.lnk`, with PowerShell `Add-Type`. |
| Protocol buttons still launch after PowerShell has exited. | No buttons; the body click (also protocol) shows the folder. |
| A shortcut in `Start Menu\Programs\Drop` honours its `Hotkey`. | `Drop clip.lnk` goes straight in `Programs`. |
| `uv tool install` creates `dropw.exe` for gui-scripts. | Remove `dropw`; everything already runs `pythonw -m drop.desktop`. |

## Review Focus

1. **"Open" on something that runs** (Task 3). These get only "Show in folder", when the toast is built and again at the click:
   - the types `.exe`, `.lnk`, `.url`, `.bat`, `.ps1`, `.iso` and the name `x.exe.`;
   - a `.txt` starting with `MZ`;
   - a file swapped after delivery, or a root turned into a junction;
   - a file that lost its Mark of the Web;
   - a `placed` entry holding `..` or `C:`.
2. **The `nth-drop:` handler** (Task 3). A web page can launch it after a prompt. Each of these exits 1 or 2 and does nothing: a wrong or missing `k`, an unknown action, extra parameters, two URIs, a quote that splits arguments, over 200 characters.
3. **Feed text in toasts and menus** (Tasks 3 and 5): XML metacharacters, `&` (a menu mnemonic), bidi overrides, a 10,000-character label. Non-ASCII and emoji go through PowerShell 5.1's stdin, so the XML must be ASCII with character references.
4. **"Send to" from Explorer** (Task 4).
   - Paths with spaces, `&`, `%`, `'`, `’`, a leading `-` or non-ASCII; a folder.
   - 400 files, which pass Windows' 32k command-line limit.
   - A changing machine list: refresh deletes only what Drop recorded.
5. **Upgrading a 0.5.0 machine** (Tasks 2 and 4).
   - The old `Drop agent.lnk` gains `--desktop`, and a later `drop agent service install` keeps it.
   - `drop uninstall` ends the tray before the reinstall, because Windows locks its files.
   - The registry names the tool's Python, which can move, so `drop install` is re-run.

## Lanes

| Lane | Tasks | Files |
|---|---|---|
| Server + web | 1 | `drop/server/{routes_agent,devices,push,app_web}.py`, `web/src/{settings,api}/*`, tests |
| Agent → desktop | 2 → 3 → (4 ∥ 5) | **2:** `drop/agent/{runner,status,files,log,api,hooks}.py`, `drop/cli/{cmd_agent,cmd_basic}.py` · **3:** `drop/desktop/{__init__,__main__,toast,recent,actions,win32,hooks,handle}.py` · **4:** `drop/agent/service.py`, `drop/cli/{cmd_desktop,main}.py`, `drop/desktop/{install,sendto,send,feed,icons}.py`, `drop/desktop/assets/`, `web/scripts/make-icons.ts`, `web/icons/tray-*.svg`, `pyproject.toml` · **5:** `drop/desktop/{tray,win32tray,clip,clipboard,png}.py` |
| Docs | 6 | `docs/SETUP.md`, `README.md`, `CLAUDE.md`, `docs/dev/backlog.md`, version |

- Tasks 1 and 2 start together. Task 3 builds on Task 2.
- Tasks 4 and 5 then run together; their files are disjoint. Task 3 writes the `__main__` table naming all five `dropw` commands, so neither edits it.
- Task 6 is last.
- Fixed here: `AgentHooks`, the agent's file names, `Arrival` and the URI grammar.

---

### Task 1 — One notification, not two (server and web)

`risk: high` (it widens the agent state parser) · `model: opus`

**Server:**
- `routes_agent._parse_state` accepts `_STATE_KEYS` alone or with `notifies`, which must be a JSON boolean and is stored in `agent_state`. Anything else stays 422 `bad_state`.
- `devices._AGENT_KEYS` gains `"notifies"`; an older agent lists as `null`.
- `push.notices_for` gives no notice for a notify-mode `delivery.created` to a machine whose `json_extract(agent_state, '$.notifies') = 1`. Failed and expired are unchanged.
- `app_web.server_info` gains `"web_url": settings.public_origin`, so both listeners' `/me` carry it. The tray and the toasts open the feed with it.

**Web:**
- `AgentInfo` gains `notifies?: boolean | null`.
- `Settings` passes `agentNotifies` to `<Notifications>`: true when `me.device.kind === "machine"` and that device's `agent?.notifies` is true.
- `Notifications` then shows `AGENT_NOTIFIES_LINE` (in `api/deliveries.ts`): "This machine's Drop agent shows a Windows notification for everything sent here, so this browser does not. Turned on, it tells you only when a delivery you asked for fails or expires."
- The switch stays off until pressed.

**Tests:**
- `test_agent_api.py`: `test_state_may_say_it_notifies`: `GET /devices` shows `agent.notifies is True`. `test_notifies_must_be_a_bool`: `1`, `"yes"` or `null` gives 422. `test_state_without_notifies_lists_null`.
- `test_push_notifier.py`: `test_notify_to_machine_whose_agent_notifies_is_not_pushed`: the stub saw no request. `test_failed_delivery_still_pushed_to_notifying_requester`. `test_notify_to_machine_without_notifies_still_pushed`.
- `test_tailnet.py::test_me_server_carries_web_url`.
- `Notifications.test.tsx`: `agent_notifies_line_under_switch`; `no_agent_line_for_browser_device`.
- `Settings.test.tsx::adopted_notifying_machine_passes_agentNotifies`.

Focused: these files plus `tests/test_push.py`, `tests/test_devices.py` and `web/src/api/wording.test.ts`.

---

### Task 2 — Agent: pause, arrival hooks, `notifies`, `web_url`

`risk: high` (the delivery loop, and files the agent writes) · `model: opus`

**Files, logs, status and API:**
- `AgentFiles` gains four paths in `<config_dir>/agent/`: `paused`, `recent` (`recent.json`), `tray_lock` (`tray.lock`) and `desktop_log` (`desktop.log`).
- `open_log(config_dir, *, name="agent.log")`: desktop processes log to `desktop.log` and never rotate the agent's file.
- `status.FIELDS` gains `paused` (bool) and `web_url` (str or null).
- `AgentApi.devices() -> list[dict]` reads `GET /api/v1/devices` on T. Anything but a list of objects raises `bad_response`.
- New `drop/agent/hooks.py`:

```python
class AgentHooks(Protocol):
    notifies: bool                                   # shows a toast for each delivery
    def delivered(self, c: Claimed, result: DeliveryResult | None) -> None: ...
    def machines(self, devices: list[dict]) -> None: ...
```

**`runner.Agent`** takes `hooks: AgentHooks | None = None` and `paused: Callable[[], bool] = lambda: False`.
- **Pausing.** At the top of `run`'s loop, while `paused()`, it writes `paused=True, connected=False` and sleeps `PAUSE_POLL_S = 2`, still beating. `_listen` checks `paused()` after every frame (pings come every 20 s) and, when it is true, returns normally, which closes the stream. A delivery being written always finishes first. Resuming reconnects and drains as after any reconnect, and the status says `paused=False`.
- **Hooks.** `_complete` calls `hooks.delivered(c, result)` when `done` is true. `machines(api.devices())` runs after each state report, and at most every `MACHINES_S = 300` while listening. A hook's exception is logged by type only and never changes a receipt. A `CliError` that `_goes_up` is still raised.
- **`_check_server`** keeps the server's version. It records `web_url` only for an `http(s)://host[:port]` origin of at most 200 characters, with no path and no control character; anything else is recorded as `null`.
- **`build_state(policy, runs_as, *, notifies=False)`** adds `"notifies": True` only when true. `_report_state` sets it when the hooks notify and the server is 0.6.0 or later, so a 0.5.0 server never sees the key.

**Commands:**
- **`drop agent run --desktop`.** Off `win32` it is refused: `CliError("windows_only", …, exit_code=EXIT_REFUSED)`. On Windows it builds `drop.desktop.hooks.for_agent(config_dir, policy, environ)` (Task 3), imported inside `run`. `paused` is always `files.paused.exists`.
- **`drop agent pause`** writes the flag with `write_atomically` and says "Paused: deliveries wait on the server until drop agent resume." **`drop agent resume`** removes it. Both exit 0, take `--json`, and work on Linux too.
- **`drop doctor`:** `_Doctor.agent` adds "Paused (drop agent resume)." A pause is not a failure.

**Tests:**
- `tests/agent/test_agent_core.py`: `test_paused_agent_claims_nothing`. `test_pause_closes_stream_at_next_frame`. `test_resume_drains_pending`: the queued delivery is delivered. `test_status_says_paused`. `test_delivered_hook_once_per_reported_delivery`: not on `fail`, nor when `complete` is False. `test_hook_error_keeps_receipt_delivered`. `test_notifies_sent_only_with_hooks_and_server_0_6`: absent for a 0.5.0 `/me`. `test_machines_hook_gets_devices_after_state_report`. `test_web_url_recorded_only_when_http_origin`: `javascript:x`, `https://h/p`, ESC each give `null`.
- `tests/agent/test_agent_primitives.py`: `test_status_accepts_paused_and_web_url`; `test_open_log_named_file`.
- `tests/test_cli_basic.py`: `test_agent_pause_resume_flag_file`; `test_run_desktop_refused_off_windows` (exit 5); `test_doctor_says_paused`.

Focused: `tests/agent/`, `tests/test_cli_basic.py` and `tests/test_agent_api.py`.

---

### Task 3 — Toasts, arrivals and the `nth-drop:` handler

`risk: high` (it opens paths named by deliveries and parses URIs any web page can launch) · `model: opus`

**`drop/desktop/recent.py`:**
- `Arrival` is a frozen record of `delivery` and `item` (ULIDs), `kind`, `mode`, `root` (null for a notify), `placed` (the result's root-relative `/` names), `label` (`toast_text`, ≤200), `sender` (≤64), `at`, and `key` (`secrets.token_hex(16)`).
- `record(path, arrival)` keeps the newest 20 and writes atomically.
- `read(path)` gives `[]` for a missing or damaged file, and skips bad entries.
- `find(path, delivery, key)` compares the key with `hmac.compare_digest`.

**`drop/desktop/actions.py`** (pure; checks injected):
- `resolve(arrival, policy, *, index=0) -> Path | None` gives a path only when all of these hold: the root is found by alias in the **current** policy; the segments pass `safewrite.sub_segments`; no component from the root down is `fsops.is_link_like`; the `realpath` lies inside the root's `realpath`; the path exists.
- `open_kind(path, *, has_motw) -> "open" | "show"`. A directory is `open`. A file is `open` only when `connector_rules.windows_extension(name)` is not in `BLOCKED_SUFFIXES`, its first 8 bytes are not `head_refused`, and `has_motw(path)` holds (always true off Windows).
- `safe_web_url(text) -> str | None`: `http` or `https` with a host, ≤2,048 characters, no space or control character.
- `URI = re.compile(r"nth-drop:(open|show|copy|item|feed)(\?d=([0-9A-HJKMNP-TV-Z]{26})&k=([0-9a-f]{32}))?")`, by `fullmatch` only. `feed` takes no parameters; every other action needs them.

**`drop/desktop/toast.py`:**
- `toast_text(s, limit)`.
- `toast_xml(title, body, actions: list[tuple[str, str]], launch) -> str`: `ToastGeneric`, protocol activation, `quoteattr`/`escape`, then encoded ASCII with `xmlcharrefreplace`.
- `APP_ID = "nth.Drop"`.
- `POWERSHELL_TOAST` is a constant script: `[Console]::In.ReadToEnd()` → `Windows.Data.Xml.Dom.XmlDocument` → `ToastNotificationManager.CreateToastNotifier('nth.Drop').Show(...)`.
- `Toaster(run, powershell, system_dir)`: one daemon worker drains a queue of at most 50. Each toast runs `[powershell, "-NoProfile", "-NonInteractive", "-Command", POWERSHELL_TOAST]` with `input=xml`, `cwd=system_dir`, `CREATE_NO_WINDOW` and `timeout=20`. `powershell` and `system_dir` come from `StartupService`. Failures are logged by type only.
- `arrival_toast(arrival, open_kind) -> str` builds this:

| Arrival | Body | Buttons | Body click |
|---|---|---|---|
| folder, `open` | `"<label>" saved to <root>[/<sub>]`, plus " (renamed)" | Open, Show in folder | `show` |
| folder, `show` | the same | Show in folder | `show` |
| notify text | the label | Copy, Open in Drop | `item` |
| notify link | the label | Open link, Copy | `item` |

  The title is "From <sender>", or "Drop".

**`drop/desktop/win32.py`** (Windows bodies; each one a seam):
- `show_in_folder(path)`: `ILCreateFromPathW` and `SHOpenFolderAndSelectItems`, inside `CoInitializeEx`.
- `shell_open(target)`: `os.startfile`.
- `set_clipboard_text(text)`: `CF_UNICODETEXT`, retrying `OpenClipboard` 10× at 50 ms.
- `has_motw(path)`: the `names.ZONE_STREAM` stream opens.
- `post_close(window_class) -> bool`: `FindWindowW`, then `PostMessageW(WM_CLOSE)`.

**`drop/desktop/hooks.py`:**
- `WindowsDesktop(config_dir, policy, toaster, *, notifies=True)` implements `AgentHooks`. `delivered` records the `Arrival`, resolves its first path, takes `open_kind`, and queues the toast. `machines` calls `drop.desktop.sendto.refresh` (Task 4) only when `<config_dir>/desktop/installed.json` has `send_to: true`.
- `for_agent(config_dir, policy, environ)` builds it.

**`drop/desktop/handle.py`:** `dropw handle [--config-dir DIR] [--token-store file] -- URI`.
- **Refusals.** The one positional must `fullmatch` `URI`, or it exits 1 `bad_uri`. The arrival must be found by `d` and `k`, or it exits 2 `not_found`. Either way it logs the code and shows nothing.
- **Actions.** `open`: `resolve`, then `open_kind` again, then `shell_open` or `show_in_folder`. For a link: the item's text through `safe_web_url`. `show`: `resolve`, then `show_in_folder` (the root itself when nothing was placed). `copy`: `GET /api/v1/items/{item}` on T, then `set_clipboard_text(text)`. `item`: the status's `web_url` + `/#/item/<item>`, through `safe_web_url`. `feed`: `web_url` + `/#/`.
- A refused check exits 5 `refused`.

**`drop/desktop/__main__.py`:**
- `main(argv=None)` dispatches `tray`, `send`, `clip`, `handle` and `feed` to `drop.desktop.<name>.run(argv) -> int`.
- An unexpected exception is logged by type, then toasts "Drop failed unexpectedly." unless `--no-toast`, and exits 4.
- Off Windows every command exits 5 `windows_only`; tests call `run` with seams.

**Tests** (in `tests/desktop/`):
- `test_toast.py`: `test_xml_is_ascii_and_parses`: `<&"'>`, `é` and an emoji round-trip through `ElementTree`. `test_toast_text_strips_controls_bidi_and_cuts`. `test_powershell_argv_is_constant`: two toasts give equal argv; the label is only in `input`. `test_folder_toast_open_only_when_open_kind_open`. `test_text_toast_copy_and_item`. `test_uris_carry_only_id_and_key`. `test_toaster_failure_logged_by_type_only`: the label is not in caplog.
- `test_recent.py`: `test_keeps_newest_20`; `test_damaged_file_reads_empty`; `test_find_needs_matching_key`.
- `test_actions.py`: `test_resolve_refuses_dotdot_and_drive_segments`. `test_resolve_refuses_symlink_on_the_way`: skips on Windows (lessons). `test_resolve_refuses_alias_no_longer_configured`. `test_resolve_refuses_missing`. `test_open_kind`: `.pdf` is open; `.exe`, `.lnk`, `.url`, `.iso`, `.ps1`, `x.exe.`, an `MZ`-headed `.txt` and an unmarked file are show. `test_safe_web_url`: `file:`, `javascript:`, `ms-settings:`, a space or a control character gives None. `test_uri_grammar`.
- `test_handle.py`: `test_bad_uri_exits_1_and_acts_not`: extra `&x=`, two URIs, a quote, 201 characters. `test_wrong_key_exits_2`. `test_open_rechecks_at_click`: after the file is swapped for an `MZ` one, only `show_in_folder` runs. `test_copy_sets_item_text`, through `httpx.MockTransport`. `test_item_opens_web_url_item_path`. `test_link_open_refuses_non_http`.
- `test_hooks.py`: `test_delivered_records_then_toasts`; `test_machines_skipped_without_install_manifest`.
- `test_import.py::test_every_desktop_module_imports_off_windows`.

Focused: `tests/desktop/` and `tests/agent/test_agent_core.py`.

---

### Task 4 — `drop install`, shortcuts, "Send to", the Start Menu

`risk: high` (it builds command lines and registry commands; it writes into Startup and SendTo) · `model: opus`

**`drop/agent/service.py`:**
- `ShortcutSpec(lnk, target, args, workdir, description, icon=None, hotkey=None, window_style=7)`.
- `shortcuts_script(specs) -> str`: one `WScript.Shell`, every value through `_ps_quote`, at most 12 shortcuts per script. `startup_shortcut_script` becomes a one-spec call, and its tests still pass.
- `StartupService(..., desktop: bool | None = None)`: `None` means `<config_dir>/desktop/installed.json` exists. When `desktop` is true, `arguments` ends with `--desktop`, so a later `drop agent service install` keeps it.

**`drop/desktop/install.py`.** A pure `plan(...)`, then `apply` through `run`, `reg` and `launch`.
- `PY` is `StartupService.target`. `CFG` is `--config-dir <dir>`, with `--token-store file` when `DROP_TOKEN_STORE=file`. Arguments are joined by `subprocess.list2cmdline`. `…` means `%APPDATA%\Microsoft\Windows\`.

| What | Where | Runs `PY -P -m drop.desktop …` |
|---|---|---|
| Startup | `…\Start Menu\Programs\Startup\Drop agent.lnk` | the agent, via `StartupService(desktop=True)` |
| Startup | `…\Start Menu\Programs\Startup\Drop tray.lnk` | `tray CFG` |
| Start Menu | `…\Start Menu\Programs\Drop\Drop.lnk` | `feed CFG` |
| Start Menu | `…\Start Menu\Programs\Drop\Drop clip.lnk`, hotkey `CTRL+ALT+D` | `clip CFG` |
| Send To | `…\SendTo\Drop → the feed.lnk` | `send CFG --feed --` |
| Send To | `…\SendTo\Drop → <machine>.lnk` (each live machine but this one; `MACHINE_NAME` only; ≤32) | `send CFG --to <machine> --` |
| Protocol | `HKCU\Software\Classes\nth-drop`: `(Default)="URL:Drop"`, `URL Protocol=""`, `shell\open\command` | `list2cmdline([PY, "-P", "-m", "drop.desktop", "handle", *CFG, "--"]) + ' "%1"'` |
| App id | `HKCU\Software\Classes\AppUserModelId\nth.Drop`: `DisplayName="Drop"`, `IconUri=<config_dir>\desktop\drop.png` | — |

- Every shortcut's icon is `<config_dir>\desktop\drop.ico,0`. `install` copies both icons from package assets, so they survive a reinstall.
- The manifest `<config_dir>/desktop/installed.json` is `{"version", "shortcuts", "send_to", "hotkey", "registry"}`. It is written **first**, so a failed install can be undone.

**`drop/cli/cmd_desktop.py`** (added to `main.COMMANDS`):
- **`drop install [--hotkey KEYS | --no-hotkey] [--no-send-to] [--json]`**: `KEYS` must fullmatch `(?i)(ctrl\+alt|ctrl\+shift|alt\+shift|ctrl\+alt\+shift)\+([a-z0-9]|f([1-9]|1[0-2]))` and is upper-cased; anything else is exit 1 `usage`. Off Windows: exit 5 `windows_only`, hint "On Linux: drop agent service install". It needs an enrolment and an `agent.toml`, as `service install` does (exit 3). Order: manifest, icons, registry, `StartupService(desktop=True).install()`, shortcut scripts, then launch the tray detached when `tray.lock` is free. Failures exit 5: `shortcut_failed` or `registry_failed`, with the hint "Run drop install again; drop uninstall removes what was written." Running it again is safe.
- **`drop uninstall [--json]`**: it closes the tray with `post_close("NthDropTray")` and waits up to 10 s for `tray.lock` (exit 5 `still_running` if it stays held), then runs `StartupService.uninstall()`. It deletes only the manifest's `.lnk` files and its two registry keys, recursively, then `desktop/`. It keeps the configuration, the token, `agent.toml` and `recent.json`. Exit 0.

**`drop/desktop/sendto.py`:**
- `wanted(devices, self_id) -> dict[str, ShortcutSpec]`.
- `refresh(devices, self_id, manifest_path, run)` does nothing when the wanted names match the recorded ones and the files exist. Otherwise it removes recorded shortcuts no longer wanted, writes the missing ones in one script, and rewrites the manifest. It never touches a file the manifest does not list.

**The other commands and files:**
- **`drop/desktop/send.py`:** `dropw send CFG (--to MACHINE | --feed) [--no-toast] -- PATH...`. It runs `drop.cli.main.main(["send", "--json", *to, "--", *paths], stdout=StringIO(), stderr=StringIO())` in-process and exits with the CLI's code. It toasts "Sent to <dest>" with `dest.receipt_text`, or the error's message and hint. With no paths it exits 1 with "Select files or folders, then Send to." Past ~32,000 characters Windows starts nothing; the docs say to send the folder.
- **`drop/desktop/feed.py`:** `dropw feed CFG` opens the status's `web_url` + `/#/` through `safe_web_url`; with none, it toasts "Drop has not reached the server yet." It starts the tray if `tray.lock` is free.
- **`drop/desktop/icons.py`:** `ico_from_pngs(pngs: list[bytes]) -> bytes`, PNG-in-ICO, sizes from each IHDR.
- **Assets:** `drop/desktop/assets/drop-{16,32,48,256}.png` and `tray-{online,offline,paused,stopped}-{16,32}.png`. `web/scripts/make-icons.ts` renders them from `icon.svg` and the new `web/icons/tray-*.svg`; they are committed. The wheel carries them as it carries `drop/server/migrations/*.sql`.
- **`pyproject.toml`:** `[project.gui-scripts] dropw = "drop.desktop.__main__:main"`.

**Tests:**
- `tests/agent/test_agent_service.py`: `test_shortcuts_script_quotes_every_value`: `'`, `’`, `$x`, a backtick, `%`. `test_at_most_12_shortcuts_per_script`. `test_startup_args_end_with_desktop_once_installed`. `test_service_install_keeps_desktop_after_drop_install`.
- `tests/desktop/test_install.py`: `test_plan_lists_every_shortcut_and_key`. `test_protocol_command_ends_with_dashdash_quoted_percent1`. `test_hotkey_parsed_and_normalised`; `test_bad_hotkey_exit_1`. `test_install_off_windows_exit_5`. `test_install_needs_enrolment_and_agent_toml`. `test_manifest_written_before_failing_step`: PowerShell fails, exit 5, and the manifest lists everything. `test_uninstall_removes_only_recorded`: a hand-made `Drop → x.lnk` survives. `test_uninstall_closes_tray_then_agent`.
- `tests/desktop/test_sendto.py`: `test_wanted_skips_self_and_bad_names_and_caps_32`. `test_refresh_noop_when_unchanged`: `run` is never called. `test_refresh_writes_added_removes_gone`.
- `tests/desktop/test_send.py`: `test_paths_after_dashdash_reach_cli_intact`: `-rf`, `a&b.txt`, `100%.txt`, `été`. `test_error_toast_has_message_not_traceback`. `test_feed_sends_without_to`.
- `tests/desktop/test_icons.py`: `test_ico_header_offsets_and_sizes`; `test_assets_present`.

Focused: these files plus `tests/test_cli_basic.py`.

---

### Task 5 — The tray and `dropw clip`

`risk: high` (it parses clipboard images from other programs; the tray alone would be low) · `model: opus`

**`drop/desktop/tray.py`** (pure):
- `view(status, agent_running, paused_flag, now) -> TrayView(icon, tooltip)`:

| Icon | When | Tooltip |
|---|---|---|
| `online` | the agent is connected | "Drop: online" |
| `offline` | running, not connected | "Drop: offline, retrying" |
| `paused` | the flag is set | "Drop: paused, deliveries wait" |
| `stopped` | the lock is free, or the heartbeat is older than `HEARTBEAT_FRESH_S` | "Drop: agent stopped", plus a fixed sentence for `bad_token`, `client_too_old` or `server_too_old` |

  Tooltips are at most 127 characters.
- `menu(view, arrivals, has_web_url) -> list[MenuEntry(id, text, enabled, children)]`, in this order: the state (disabled); "Recent arrivals" (at most 10, newest first, each label through `menu_text`, which doubles `&`, strips controls and cuts at 60); "Open feed", then "Open inbox"; "Pause receiving" or "Resume receiving"; "Start agent", only when the agent is stopped; "Settings" (the web app's `/#/settings`), then "Quit tray" (deliveries go on).
- `command(entry_id, ctx)`: an arrival: `show_in_folder` after `actions.resolve`, or the item's web page for a notify. Inbox: `shell_open` of `policy.roots["inbox"].path`, after `is_dir` and not `is_link_like`. Pause sets the flag and Resume removes it. Start runs `StartupService.start()`.
- `run(argv)` takes `tray.lock` (`AgentLock`); when it is held, it exits 0 silently. It then logs to `desktop.log` and starts the Win32 loop.

**`drop/desktop/win32tray.py`** (Windows only):
- A hidden window of class `NthDropTray`, with `Shell_NotifyIconW` add, modify and delete.
- `RegisterWindowMessageW("TaskbarCreated")` re-adds the icon after Explorer restarts.
- The callback is `WM_APP + 1`. A click calls `SetForegroundWindow`, then `TrackPopupMenu` from `menu()`.
- `SetTimer` refreshes the view every 5 s.
- Icons are made by `CreateIconFromResourceEx` from the asset PNGs, at `GetSystemMetrics(SM_CXSMICON)`.
- `WM_CLOSE` deletes the icon and quits.
- Every window-procedure body is guarded: an exception is logged by type, and the loop goes on.

**`drop/desktop/png.py`:**
- `dib_to_png(dib: bytes) -> bytes` takes a header with `biSize` 40, 108 or 124; 24 or 32 bits per pixel; `BI_RGB`, or `BI_BITFIELDS` with BGRA masks; rows top-down or bottom-up. A 32-bit image with all-zero alpha comes out opaque.
- It raises `ImageRefused` with `unsupported_image`, `truncated_image` (stride × height past the data) or `image_too_large` (over 50,000,000 pixels, or a PNG over 99 MB).
- `png_chunks_ok(data)` checks the `PNG` format: the signature, then every chunk within bounds up to `IEND`.

**`drop/desktop/clipboard.py`:** `read() -> ClipText | ClipImage | None`.
- `CF_UNICODETEXT` wins. Then, in order: `PNG` (when `png_chunks_ok`), `CF_DIBV5`, `CF_DIB`. The last two go through `dib_to_png`.
- It retries `OpenClipboard` as `win32.py` does.

**`drop/desktop/clip.py`:** `dropw clip CFG [--to MACHINE] [--no-toast]`.
- **Text:** `main(["text", "-", "--json", *to], stdin=StringIO(text))`.
- **An image:** written to `mkdtemp(prefix="drop-clip-")/clip-<UTC yyyymmdd-HHMMSS>.png`, sent with `main(["send", "--json", *to, "--", path])`, and the folder removed in `finally`.
- **Nothing usable:** exit 5 `nothing_to_send`, with the toast "The clipboard holds no text or picture Drop can send." `ImageRefused` is exit 5 with its sentence.
- **Success** toasts "Sent the clipboard's text" (or "picture") "to the feed" (or "to <machine>").

**Tests** (in `tests/desktop/`):
- `test_tray.py`: `test_view_states`: every row of the table. `test_tooltip_at_most_127`. `test_menu_text_doubles_ampersand_and_strips_bidi`. `test_recent_capped_at_10`. `test_pause_entry_writes_flag_and_resume_removes`. `test_quit_leaves_agent_alone`. `test_second_tray_exits_0_when_locked`. `test_open_inbox_refuses_link`.
- `test_png.py`, read back by a small reader in the test: `test_bottom_up_32bit_round_trips`. `test_24bit_padded_rows`. `test_bitfields_bgra`. `test_zero_alpha_is_opaque`. `test_truncated_refused`. `test_huge_dimensions_refused_before_allocating`. `test_png_chunk_walk_refuses_overrun`.
- `test_clip.py`: `test_text_wins_over_image`. `test_text_goes_by_stdin`: the text `--to x` arrives as text. `test_image_sent_then_temp_removed`. `test_empty_clipboard_exit_5`. `test_clip_to_machine_passes_to`.

Focused: `tests/desktop/`.

---

### Task 6 — Docs, owner steps, version

`risk: low` · `model: sonnet` (the text is given by Tasks 1–5 and the checklists below)

**Version:** 0.6.0, with `uv version 0.6.0`.

**`docs/SETUP.md`:**
- **Part K, "The Windows desktop":** K1: `drop install`. K2: the tray. K3: Send to (on Windows 11, Shift+right-click; for large selections, send the folder). K4: the clip key. K5: toasts, Focus Assist, and the Mark of the Web on Open. K6: pause. K7: `drop uninstall`. K8: troubleshooting.
- **H6, Windows from 0.5.0:** `drop agent service stop` → `uv tool install --reinstall "nth-drop @ …/nth_drop-0.6.0-py3-none-any.whl"` → `drop install` → `drop doctor`. From 0.6.0 on: `drop uninstall` → reinstall → `drop install`.
- **H6, Linux:** unchanged. The server goes first; agents send `notifies` only to a 0.6.0 server.
- **H4:** pause and resume; `service install` keeps `--desktop`.

**Other docs:**
- `CLAUDE.md`: M5 is built, and the layout gains `drop/desktop/`.
- `docs/dev/backlog.md`: close the M2 line "A notification writes nothing and shows nothing yet" and the M4 line about two notifications. Add the owner checklist, and record Decisions 1–10.

**Tests:** none new. The controller checks Part K's commands against Task 4.

---

## Rollout and command-line checks (controller, after the deploy)

**Order:**
1. Push: the 0.6.0 server deploys.
2. On Linux: reinstall, then `drop agent service install`.
3. mf-pc, then thinkpad, through WSL interop (`powershell.exe … </dev/null`, per lessons): `drop agent service stop`; `uv tool install --reinstall …0.6.0…`; `drop install --json`; `drop doctor`.

**Checks without the screen:**
- **Processes.** `drop agent service status` says running. `Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'"` shows one `agent run … --desktop` and one `drop.desktop tray`.
- **Files and keys.** `Test-Path` holds for every path in `installed.json`. `(New-Object -ComObject WScript.Shell).CreateShortcut('…\SendTo\Drop → lark-server.lnk').Arguments` ends `--to lark-server --`. `reg query HKCU\Software\Classes\nth-drop\shell\open\command` ends `-- "%1"`.
- **"Send to".** Run that shortcut's command with `python.exe` for `pythonw.exe` (so the exit code shows), adding `--no-toast` and `"C:\Users\…\drop m5 test & check.txt"`. Expect exit 0, and the file in `~/Drop` on lark-server.
- **Clip.** `Set-Clipboard "drop m5 clip check"`, then `python.exe -P -m drop.desktop clip --config-dir … --no-toast`; `drop ls --limit 1 --json` shows the text.
- **Pause.** `drop agent pause`: `drop machines` soon shows mf-pc offline. `drop text hi --to mf-pc --no-wait` stays queued. `drop agent resume`: it is delivered.
- **Handler refusals.** `… handle --config-dir … -- "nth-drop:open?d=01AAAAAAAAAAAAAAAAAAAAAAAA&k=0000…0000"` exits 2; `-- "nth-drop:run"` exits 1.
- **The server.** `GET /api/v1/devices` shows `agent.notifies: true` for mf-pc and thinkpad.

## Owner checklist (each Windows PC)

1. **The tray.** A Drop icon is in the tray (maybe under ^). Hovering says "Drop: online", and right-clicking shows the menu.
2. **A file.** Send a PDF "To:" this PC. One toast, "From …", with Open and Show in folder. Open shows the PDF (an Office file opens in Protected View); Show in folder selects it.
3. **A script.** Send a `.bat`. The toast offers Show in folder only.
4. **A text.** Send a text "To:" this PC. One toast with Copy; pasting gives the same text. If this browser has Drop notifications on, no second notification appears.
5. **Send to.** Shift+right-click a file → Send to → "Drop → lark-server". A toast reports it delivered, with the path.
6. **The clip key.** Take a snip with Win+Shift+S, then press Ctrl+Alt+D. A toast says the picture was sent, and the feed has a PNG.
7. **Pause.** Tray → Pause receiving. The icon changes, and a delivery sent now shows queued. Resume, and it arrives.
8. **Quit.** Tray → Quit tray. Deliveries still arrive with toasts. Sign out and in again: the icon is back.
9. **The web app.** In a browser set to this machine, Settings shows the line under Notifications.

---

## Decisions for the controller

1. **No new dependency**: `ctypes` tray and clipboard, PowerShell toasts and shortcuts, `winreg` · alt: `pystray`+Pillow, `windows-toasts`+`winrt-*` · if wrong: ~400 lines of Win32 `ctypes` to maintain.
2. **The tray is its own process and reads the agent's files** · alt: a tray thread in the agent · if wrong: one ~15 MB process more; in one process, a tray crash would stop deliveries.
3. **Toast buttons use protocol activation, carrying an id and a 128-bit key only** · alt: a COM activator (`comtypes`/`pywin32`) · if wrong: web pages can launch the scheme after a prompt, but the key and the click-time checks stop them from acting.
4. **Pause = the agent leaves its stream: the server sees the machine offline until Resume** · alt: a server-side paused state · if wrong: receipts say "offline", not "paused"; a forgotten pause shows only in the tray and in `drop doctor`.
5. **The one-notification rule is in the server notifier, keyed on `notifies`** (only Windows agents run with `--desktop`) · alt: only the web line, and both notifications · if wrong: a browser set to that machine gets failure pushes only.
6. **Open only for non-executable types that still carry the Mark of the Web; anything else gets Show in folder** · alt: always Open, relying on SmartScreen · if wrong: one more click to run a received installer.
7. **Clip key Ctrl+Alt+D on a Start Menu shortcut; it can be changed or turned off** · alt: `RegisterHotKey` (deferred, §14) · if wrong: Explorer handles the key, so the first press after logon can lag.
8. **"Send to" lists every live machine except this one, plus "Drop → the feed"**, a name no machine can take · alt: include this machine · if wrong: sending to this machine's own inbox needs the CLI or the web app.
9. **Clipboard text wins over a picture** (Excel and Word put both) · alt: the picture wins · if wrong: copied cells arrive as text.
10. **`drop install` wraps `drop agent service install` and keeps it.** The service keeps `--desktop` once `installed.json` exists; the tray's Settings opens the web app · alt: a separate desktop service command · if wrong: one more command to remember.

All ten are accepted as written (controller, pre-flight).

## Amendments by the controller

- **B1. Task reviews by risk.** Tasks 2, 3 and 4 get a task review: the delivery loop, the
  handler that opens paths, and the code that builds command lines and registry values.
  Tasks 1, 5 and 6 go straight to the final review.
- **B2. "Verify first" is the controller's and the owner's, not the implementer's.** No
  implementer changes anything on a Windows PC. A command-line check on mf-pc could not tell
  a shown toast from a dropped one (the notification history accepts an unregistered app id
  too), so the first row stays open until the owner's checklist, item 2. Task 3 builds what
  the table's left column says; the right column is the fix if the owner's check fails.
- **B3. Linux is unchanged.** A Linux agent never sets `notifies`, shows nothing for a
  notification, and browser push to that machine goes on as in 0.5.0.
- **B4. `drop uninstall` trusts fixed places, not the manifest.** It deletes a recorded
  shortcut only when the path ends in `.lnk` and lies directly inside the user's Startup,
  `Programs\Drop` or SendTo folder. It deletes the two registry keys by their fixed names,
  whatever the manifest says. It removes `<config_dir>/desktop` only when that is a real
  directory (not `fsops.is_link_like`). `sendto.refresh` follows the same rule for the
  shortcuts it removes. Tests: `test_uninstall_ignores_manifest_paths_outside_known_folders`
  and `test_uninstall_leaves_a_linked_desktop_dir` in `tests/desktop/test_install.py`.
- **B5. Worktrees.** Task 1 runs in its own worktree beside Task 2; Tasks 4 and 5 run in
  separate worktrees and are merged before Task 6.
