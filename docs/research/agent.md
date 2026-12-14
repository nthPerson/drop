## Recommendation

**One Go binary, `drop`, does everything.** It runs as the CLI, the agent (`drop agent`) and the tray (`dropw.exe`, the same source built with `-H=windowsgui` so no console window flashes). Later it can also serve an MCP stdio server (`drop mcp`); that belongs to the MCP area.

**Delivery targets (one agent per filesystem):**
- `mf-pc`: Windows agent with tray.
- `mf-pc-wsl`, alias `lark-dev`: a headless agent under systemd inside WSL. mf-pc's WSL already runs systemd, stays on, and uses mirrored networking (Factotum relies on this).
- `thinkpad`: Windows agent with tray.
- `thinkpad-wsl`: optional.
- `lark-server`, alias `bg-pc`: a headless system unit with `User=robert`, the same pattern as Factotum's unit. It writes host paths, not paths inside a container.

The Windows agent does **not** write into WSL through `\\wsl.localhost`. That path goes over 9P, which is slow, and Linux file ownership and permissions become murky. `\\wsl$` also fails to resolve when the distro is stopped.

**Destination syntax:** `--to thinkpad:downloads/receipts`, meaning a machine, then a root alias, then a relative subpath. The CLI also accepts `thinkpad:~/Downloads/x` and maps it to the root whose reported path matches. Anything outside the roots is rejected with an error that lists the valid roots, so Claude can correct itself. If a Linux-style path is sent to `mf-pc`, the error suggests `mf-pc-wsl`.

**Connection.** Agents and the CLI talk to the server only over the tailnet, at the server's Tailscale address. They never go through Cloudflare. Auth is a per-agent bearer token. To enroll: the web app shows a one-time code, valid for 10 minutes, and `drop enroll --name thinkpad --code XXXX` exchanges it for a 256-bit token. On Windows the token goes in DPAPI or Credential Manager; on Linux, in a 0600 file. Tokens can be revoked from the web app.

**Delivery protocol** (JSON over a WebSocket at `/agent/v1/ws`):
- **Agent to server:**
  - `hello{agent_id, version, os, roots[{alias, display_path, overwrite, max_bytes}], free_bytes, inflight[]}`
  - `ack{id, accepted|rejected, reason}`
  - `progress{id, bytes}`
  - `done{id, files[{rel, final_path, sha256, size}], renamed}`
  - `failed{id, code, retryable}`
- **Server to agent:**
  - `offer{id, item_id, kind, root, subpath, conflict, total_bytes, origin(web|phone|cli|claude-code|claude-connector), note}`
  - `cancel{id}`
  - `update{version}`
  - `ping`
- **Downloads:** `GET /agent/v1/items/{id}/manifest`, which returns entries `{path, size, sha256}`, then `GET /agent/v1/blobs/{sha256}` with HTTP Range.
- **Server state machine:** queued → offered → accepted → transferring → delivered, or rejected / failed (retryable goes back to queued) / cancelled / expired.
- **Queueing:** offers are re-sent on every `hello`, so a sleeping or offline machine simply gets its queue when it reconnects. The queue TTL is the item's expiry, and items with pending deliveries must not expire (server area).
- **Receipts:** the agent records each delivery id in a local journal, so a repeated offer causes no repeat write. The feed shows a receipt such as "Delivered to thinkpad: …\Downloads\Drop\report (2).pdf, sha256 OK, 14:02".
- **Keepalive:** app-level ping every 20 s with a 45 s read deadline. Reconnect with exponential backoff and jitter, which covers sleep and Modern Standby silently killing the socket. One transfer at a time per agent.

**Writing files safely:**
1. Check free space is at least 1.1 × the size.
2. Stream into `<root>/.drop-partial/<id>/`, hashing as it streams. A resumed file is re-hashed first, then continued with Range.
3. On a hash mismatch, delete and retry up to 3 times.
4. All writes go through Go's `os.Root`, which blocks `..` and symlink escapes (Go 1.24/1.25).
5. Move into place with a **no-replace** rename: `renameat2(RENAME_NOREPLACE)` on Linux, `MoveFileExW` without `MOVEFILE_REPLACE_EXISTING` on Windows. Fall back to link plus unlink if the filesystem doesn't support it. Go's `os.Rename` silently overwrites, and on Windows it passes `MOVEFILE_REPLACE_EXISTING`.
6. Directories are assembled in staging, then renamed into place as one unit.

**Conflicts.** The default is `rename`, giving "name (2).ext" or "dir (2)". `skip` fails the delivery with "exists". `overwrite` works only if the root allows it, and the old file is moved to `.drop-trash/` for 7 days rather than destroyed.

**Path rules for unpacking** (enforced by the agent, re-checked on every write). Reject:
- absolute paths, drive letters, UNC paths, `..`, `:` (alternate data streams), `\` in names, `<>"|?*` and control characters, trailing dots or spaces;
- reserved names with or without an extension: CON, PRN, AUX, NUL, COM0-9, LPT0-9 and the superscript-digit forms;
- bidi override characters such as U+202E;
- components longer than 255 characters, total paths over 240 characters on Windows, more than 32 levels, more than 10,000 entries.

Also:
- Normalize names to NFC.
- On Windows targets, find case-insensitive collisions inside the manifest and rename the later ones.
- The manifest has no symlink or hardlink type. The sending CLI skips symlinks and special files with a warning.
- Never set the exec bit (files 0644, dirs 0755).
- On Windows, write Mark-of-the-Web (`Zone.Identifier`, ZoneId=3) on received files.

**Safety policy is local only.** It lives in `%APPDATA%\Drop\agent.toml` or `~/.config/drop/agent.toml`, and the server can neither read nor change it beyond the roots list the agent reports. You change it by editing the file (tray → "Settings…" opens it) or with `drop agent roots add|rm|set`, run on that machine; the agent reloads on change.
- **Default roots:** `inbox` (`Downloads\Drop` or `~/Drop`) and `downloads`. You add others, such as `projects=~/projects`.
- **Per-root settings:** `overwrite` (never by default), `max_bytes` (100 MB), `allow_dotfiles` (false).
- **Denied even if you configure them:** Startup and Start Menu folders, SendTo, `%APPDATA%\Microsoft\Windows`, `%WINDIR%`, Program Files, `~/.ssh`, `~/.config/{autostart,systemd}`, shell rc files, any `.git` component, `desktop.ini`/`autorun.inf`, and `.lnk/.url/.scf/.desktop` outside the inbox.
- **Never executes anything.** For a received text item, the notification offers a "Copy" button. For links, "Open" appears only for http(s), only on click. Risky extensions get only "Show in folder".
- **Recommended default:** `claude-connector` deliveries go to `inbox` only (see the open questions).

**Desktop surface, Windows MVP:**
- `dropw.exe agent --tray` autostarts from `HKCU\…\Run`. No admin is needed, and it must never run elevated, because elevated apps cannot show notifications.
- Tray menu: status, recent arrivals, Open feed, Open inbox, Pause receiving, Settings, Quit.
- Arrival notifications through go-toast v2 (native WinRT): "From iPhone: photo.jpg → Downloads\Drop", with Open / Show in folder buttons.
- **"Send to" gets one shortcut per machine** ("Drop → thinkpad", "Drop → lark-server", "Drop → feed"), generated from the server's machine list. No picker UI is needed.
- **Paste hotkey at almost no cost:** a Start Menu shortcut whose "Shortcut key" runs `dropw clip`, which sends clipboard text or an image to the feed.

**Cut from MVP:**
- The Windows 11 top-level context-menu entry. It needs a COM `IExplorerCommand` plus a signed sparse MSIX package. "Send to" is reachable through Show more options or Shift+right-click.
- A `RegisterHotKey`-based hotkey.
- Linux desktop extras. They would be cheap later with the same binary: the tray over StatusNotifierItem, D-Bus notifications, a Nautilus script, and a desktop-environment shortcut for `drop clip`.

**Verdict:** CLI + agent + notifications + per-machine "Send to" shortcuts cover about 90% of the value. A minimal tray is cheap and gives a visible "running / offline" indicator, so it is in. The modern context menu and the native hotkey are not worth building now.

**Install and update:**
- **Windows:** fetch `drop.exe` from the server over the tailnet, then `drop install`. It writes everything per-user with no admin: `%LOCALAPPDATA%\Programs\Drop`, user PATH, the Run key, the Start Menu shortcut, the "Send to" shortcuts, a `drop:` protocol handler in `HKCU\Software\Classes`, and toast app data. Then `drop enroll`.
- **Linux:** binary in `~/.local/bin`, plus `sudo drop install --systemd` once for the system unit.
- **Updates:** GitHub Actions builds and **signs with an ed25519 key that lives only in CI**, then uploads to the server. The agent checks hourly or when told by an `update` message, verifies the signature against a key embedded in the binary, and never updates mid-transfer. On Windows the running exe is renamed to `.old`, the new one written, and the agent relaunched. On Linux the file is replaced, the process exits, and systemd restarts it. `drop agent rollback` restores the previous version.

## Decisions
- **Language** → Go 1.25+: one static binary per platform, `os.Root` for traversal-resistant writes, mature tray, notification and WebSocket libraries, low idle memory.
  - Rejected Python: needs a runtime on Windows, and packaging it as an exe and auto-updating it is painful.
  - Rejected Node SEA: binaries are around 90 MB and the tray needs native addons.
  - Rejected Rust/Tauri or .NET: a heavier new toolchain, or a Windows-first stack that is a poor fit for headless Linux.
- **WSL** → a separate headless agent in WSL as its own target.
  - Rejected writing via `\\wsl.localhost` from Windows: 9P is slow and ownership is muddled.
  - Rejected a WSL agent writing to `/mnt/c`: slow DrvFs, and nothing would run in WSL to show notifications.
- **Transport** → an outbound WebSocket for control plus HTTP Range for data.
  - Rejected SSE plus POSTs: workable, but acks and progress want two-way messages.
  - Rejected long-poll: higher latency and more chatter.
- **Directory format** → a manifest plus per-file blobs.
  - Rejected a single zip: it can't resume per file, and it is the zip-slip surface. The server can still offer zip to browsers.
- **Policy authority** → the agent's local file.
  - Rejected server-managed policy: a compromised server or a prompt-injected connector could widen where files land.
- **Desktop entry point** → per-machine "Send to" shortcuts.
  - Rejected the Windows 11 `IExplorerCommand` entry: it needs a sparse package, signing and COM.
- **Autostart** → the HKCU Run key.
  - Rejected a Windows service: needs admin, and a service cannot show notifications.
  - Rejected a Scheduled Task: no benefit here.
- **Updates** → signed releases served by the Drop server itself.
  - Rejected winget/scoop/apt: overkill for 3 machines.
  - Rejected direct GitHub Releases: a private repo would need a token on every machine.

## Risks and gotchas
- **Go's `os.Rename` overwrites** (on Windows it passes `MOVEFILE_REPLACE_EXISTING`) → use the per-OS no-replace rename helper, with tests on Windows CI.
- **`os.Root` allows Windows reserved names to error but doesn't sanitize names**, and doesn't block bind mounts → keep our own name rules.
- **A compromised server could push a malicious update to every machine** → the signing key never touches the server; pin the public key in the binary.
- **Prompt-injected Claude writes files** → allowlist plus denylist, inbox-only for connector deliveries, never execute, Mark-of-the-Web, origin shown in notifications and receipts.
- **WSL idle shutdown on thinkpad** (`instanceIdleTimeout` defaults to 15 s) → the target shows offline and deliveries queue, or set `instanceIdleTimeout=-1`. Whether a systemd service alone keeps a distro alive is **unverified**.
- **The Windows agent runs only while you are logged in**, so after a reboot for Windows Update deliveries queue until login → accept this; mf-pc-wsl covers headless needs.
- **fyne.io/systray documents a cgo requirement** → build Windows on a `windows-latest` runner, or evaluate the pure-Go gogpu/systray.
- **Defender may flag an unsigned Go exe** → a folder exclusion or code signing. Whether Microsoft's Trusted/Artifact Signing is available to individuals is **unverified**.
- **"Send to" passes paths on the command line**, which is capped at about 32k characters → for large selections, send the parent folder.
- **Console flashes from a console-subsystem exe** → use `dropw.exe` for the tray, the hotkey and "Send to".
- **Hotkey libraries cover X11 only** (no Wayland) → use desktop-environment shortcuts on Linux.

## Build steps
1. `pathsafe` package with name rules, normalization and collision handling, plus table and fuzz tests. No dependencies.
2. Safe writer: staging, hashing, resume, the no-replace rename, conflict naming, trash, `os.Root`. Tests on Linux and Windows CI.
3. Config and policy: roots, denylist, the `drop agent roots` commands, hot reload.
4. Enrollment and token storage. *Depends on the server's enrollment endpoint.*
5. CLI `send/msg/ls/get/machines --json`, including directory walking. *Depends on the server's upload API and manifest model.*
6. Agent WebSocket client: hello/offer/ack/progress/done, journal, reconnect. *Depends on the server's delivery state machine.*
7. systemd unit; deploy to lark-server and mf-pc-wsl; end-to-end test including offline queueing.
8. Windows: `dropw` build, tray, notifications, `drop install` (Run key, Start Menu, "Send to" per machine, protocol handler), Mark-of-the-Web.
9. Signed self-update and the CI release pipeline.
10. `dropw clip` and the shortcut hotkey.
11. Later: `drop mcp` (MCP area), `RegisterHotKey`, Linux desktop extras, the Windows 11 modern context menu.

## Open questions for the owner
1. Is adding Go as a third language acceptable? If not, the fallback is Python for the headless agents and a far weaker Windows desktop story.
2. Should deliveries that come from the claude.ai / desktop / mobile connector be limited to each machine's inbox (recommended), or be allowed into any allowlisted root, as Claude Code on your machines can?
3. Do you want a `thinkpad-wsl` target, which means keeping WSL running on the thinkpad, or is `mf-pc-wsl` enough?

## Sources
- https://learn.microsoft.com/windows/apps/desktop/modernize/integrate-packaged-app-with-file-explorer (Windows 11 menu needs `IExplorerCommand` plus a sparse package)
- https://tweaktown.com/guides/11464/the-send-to-menu-is-the-right-click-feature-on-windows-11-that-nobody-bothers-to-customize/index.html , https://www.positioniseverything.net/windows-11-send-to-menu-add-remove-or-restore-the-right-click-command/ ("Send to" sits under Show more options; `shell:sendto`)
- https://learn.microsoft.com/en-us/windows/apps/develop/notifications/app-notifications/app-notifications-quickstart (no notifications from elevated apps)
- https://learn.microsoft.com/en-us/windows/apps/design/shell/tiles-and-notifications/send-local-toast-other-apps
- https://pkg.go.dev/git.sr.ht/~jackmordaunt/go-toast/v2 (native WinRT, activation callback; cgo status unconfirmed)
- https://pkg.go.dev/fyne.io/systray (cgo required; Linux uses D-Bus StatusNotifierItem)
- https://pkg.go.dev/golang.design/x/hotkey (Windows and X11 only)
- https://pkg.go.dev/os#Root (Go 1.24/1.25 methods and escape rules)
- https://pkg.go.dev/os#Rename
- https://raw.githubusercontent.com/golang/go/master/src/internal/syscall/windows/syscall_windows.go (`MOVEFILE_REPLACE_EXISTING`)
- https://learn.microsoft.com/windows/wsl/wsl-config (`instanceIdleTimeout` 15000, `vmIdleTimeout`, systemd)
- https://learn.microsoft.com/en-us/windows/dev-environment/wsl-interop (`\\wsl$` needs a running distro; 9P is slow)
- https://learn.microsoft.com/windows/wsl/file-permissions
- https://github.com/microsoft/WSL/issues/13291 (idle-timeout bug reports)
- https://tailscale.com/kb/1312/serve (identity headers; none for tagged nodes)
- https://isc.sans.edu/diary/31732 , https://textslashplain.com/2016/04/04/downloads-and-the-mark-of-the-web/ (Mark-of-the-Web)
- Local: /home/robert/factotum/deploy/factotum.service, /home/robert/factotum/docs/SETUP.md (mf-pc WSL runs systemd, is always on, uses mirrored networking)
- **Unverified (from memory):** renaming a running exe on Windows; PowerShell downloads not getting Mark-of-the-Web; Defender false positives on Go binaries; the "Send to" argument-length failure mode; whether the HKCU Run key needs no admin; the Start Menu shortcut hotkey behaviour.