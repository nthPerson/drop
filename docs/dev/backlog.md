# Development backlog

What is left to do, what only the owner can do, and what was decided along the way.
The milestone plan is `docs/superpowers/plans/2026-12-14-drop-development-plan.md`; each
milestone gets its own task plan beside it. This file is not a progress log: finished
work is in `git log`.

## Standing decisions from the owner (2026-12-14)

These cover the unattended build of M1 to M6.

- **Shipping.** Push to `main` at the end of each milestone, once every local suite
  passes and the milestone has been reviewed. CI deploys it; check the host and the smoke
  test before starting the next milestone.
- **Machines.** The CLI and agent may be installed on lark-server, lark-dev, mf-pc
  (Windows, reached through WSL), thinkpad-wsl and thinkpad (Windows, reached through its
  WSL). On lark-server this includes copying changed stack files into `/srv/drop-stack`,
  appending new non-secret settings to its `.env` without reading what is there, and
  adding the `tailscale serve` entry on port 8443. No `sudo` anywhere.
- **Cloudflare, claude.ai, phones.** Not reachable from the build. Build and test against
  local stand-ins, deploy the server side, and leave exact steps in `docs/SETUP.md` and in
  the checklist below.
- **Where to stop.** After M6, also build deferred items that are small and stay inside
  the app (unread badges, per-device notification toggles). Nothing that needs new
  infrastructure or accounts.
- **Interface.** Decisions 9 to 12 in `docs/superpowers/specs/2026-12-14-drop-ui-design.md`.
- **Subagents** doing implementation and review run on Opus.

## For the owner to do

Steps that need a Cloudflare login, a claude.ai login, a phone in hand, or a look at a
Windows desktop. Each milestone adds its own here as it lands.

- [x] Publish listener T with `tailscale serve` on lark-server (`docs/SETUP.md`, step G3):
      done by the owner on 2026-12-15. All five machines (lark-server, lark-dev, mf-pc,
      thinkpad-wsl, thinkpad) are enrolled on 0.3.0 with their agent installed and online
      (2026-12-15); a file, a folder and a note were delivered to them and then removed.
- [ ] Re-run the authenticated smoke check from Part D of `docs/SETUP.md`; it has never
      been confirmed passing with a real Access cookie.
- [ ] Upload `skills/drop` to claude.ai as a skill and confirm it reaches Claude Code on
      lark-dev and thinkpad (`docs/SETUP.md`, step G5).
- [ ] Look at the new web interface (sidebar, Pinned, Settings, cards, preview) on a phone
      and on a desktop.
- [ ] In Firefox or Safari, scroll down the feed, open Settings, come back: the feed
      should be where it was (checked in Chromium only).
- [ ] On mf-pc and on thinkpad, look at the properties of a file an agent delivered: Explorer
      should show the "This file came from another computer" block (the Mark of the Web).
      The mark itself is confirmed on mf-pc (the file's `Zone.Identifier` stream says
      `ZoneId=3`, 2026-12-15); only the look in Explorer is unchecked.
- [ ] Decide whether thinkpad-wsl and lark-dev should be kept awake. WSL stops a while after
      its last window closes, and its agent with it, so deliveries to it queue until a
      window is opened (the install checklist's WSL step measures how long). The options:
      accept the queuing (the default), a `.wslconfig` idle setting, or a hidden long-running
      `wsl.exe` started at sign-in. Each costs memory on that PC.
- [ ] Re-upload `skills/drop` to claude.ai, so Claude Code on every machine learns `--to`,
      the `denied` refusal and the `--replace` rule, and Claude on the web learns when to use
      the connector's tools (`docs/SETUP.md`, steps G5 and I10).
- [ ] Set up the Claude connector: `docs/SETUP.md`, Part I (a hostname on the tunnel, an Access
      bypass for it, a cache rule, the `DROP_MCP_ORIGIN` repository variable, a token from
      Settings, the connector in claude.ai, tool permissions, the checks with a hostile item).
      M3 (0.4.0) was deployed on 2026-12-15 and all five machines were upgraded to the 0.4.0
      client the same day; until Part I is done, listener M runs inside the container,
      unreachable from outside, and each deploy shows a warning that its hostname is not
      checked.
- [ ] Follow `docs/SETUP.md` Part J. M4 (0.5.0) was deployed on 2026-12-15 and all five
      machines were upgraded to the 0.5.0 client the same day, but M4 has never run on a real
      phone: each item below is the first real test of that step.
- [ ] Cloudflare (J4): create the service token `drop-shortcut`, add a `Service Auth` policy that
      includes it to the existing Drop application (no new application, no Bypass), save the
      Client ID and Secret in Drop's **Settings**, **Share from other apps**, and run J4's `curl`.
      It should answer 401 `bad_token`. A `signed_out` instead means the Access sign-in token's
      Client ID claim is not `common_name` (taken from Cloudflare's documentation, never seen
      live; J6's table says what to report).
- [ ] Android tablet, Chrome (J1, J3, J8): install the app; turn on notifications and send a
      test notification; set Chrome's battery use to Unrestricted; share a photo from Gallery
      (**Shared to Drop**, then **Add to feed**; its size should match Gallery's) and a video of
      about 100 MB; send a text **To:** the tablet and tap the notification.
- [ ] iPhone (J2, J3, J8): Add to Home Screen, open it from there, sign in and name it; turn on
      notifications and send a test notification; send a photo **To:** the iPhone, then
      **Save**, **Save Image** to Photos; after the Access session has expired, **Sign in again**
      should sign in inside the app.
- [ ] iPhone Shortcut (J5, J6, J8): build **Send to Drop**; copy the Client ID, Client Secret and
      Drop token from the app on the iPhone; share a photo (its size should match Photos' info, or
      Shortcuts converted it), a Safari page (a link item) and a video over 99 MB (an alert).
      Check that Shortcuts' actions, the `error.message` key and the headers are as J5 says;
      correct J5 where they are not.
- [ ] The Windows desktop (`docs/SETUP.md` Part K). M5 is deployed (0.6.1), and `drop install`
      has been run on both Windows PCs (mf-pc, thinkpad): item 1 is done on each. Go through
      the rest of this list on each PC, in this order. What was checked from the command line
      on mf-pc: the shortcuts exist (Startup, Start menu, five under Send to), the agent and
      the tray process run, the handler opens a folder and a file's folder and copies a text,
      the clipboard command and Send to's command post what they are given with exact names,
      pause holds a delivery until resume, and `drop uninstall` closes the tray. What nobody
      has seen yet is the screen: whether a toast appears at all under the app id `nth.Drop`
      is the first thing to look at (item 2; K8 says what to report if none does). On
      thinkpad the tray was started over ssh, so its icon may only show after the next
      sign-in. `desktop.log` is `agent\desktop.log` in the configuration folder.
  1. [ ] Install: `drop install`, then `drop doctor`. It prints `Installed Drop for this user:
     ...`; after ten seconds every `drop doctor` line says `ok`.
  2. [ ] A toast at all: send a PDF named `résumé 🎉.pdf` **To:** this PC. One toast, "From
     ...", with **Open** and **Show in folder**; the `é` and the emoji show as sent.
  3. [ ] Its buttons: **Open** shows the PDF; **Show in folder** opens Explorer with the file
     selected. Click a button again a minute later: it still works. `desktop.log` has no line
     `handle: refused bad_uri` (that would mean Windows changed the link on its way).
  4. [ ] An Office file (`.docx`): **Open** shows it in Protected View.
  5. [ ] A script: send a `.bat`. The toast offers **Show in folder** only.
  6. [ ] A folder next to a program: deliver a folder named `photos` while a file `photos.exe`
     lies next to it, then **Open** it. Explorer opens the folder, and nothing runs.
  7. [ ] A hostile text: send the text `$(calc) '; calc` **To:** this PC. The toast shows it
     exactly as written, and no Calculator opens. **Copy**, then paste into Notepad once the
     toast has gone: the same text.
  8. [ ] One notification: for that text, a browser set to this PC with Drop notifications on
     shows no second notification, and its **Settings** shows the line under
     **Notifications**.
  9. [ ] A link: send a link **To:** this PC. **Open link** opens it in the browser.
  10. [ ] The tray: a Drop icon is in the notification area (maybe under `^`). Hovering says
      "Drop: online"; right-clicking shows the menu; a click elsewhere closes it.
  11. [ ] Tray, **Open inbox**: Explorer opens the inbox. Tray, **Recent arrivals**, then an
      entry: a file shows in its folder, a text or link opens in Drop.
  12. [ ] Send to: Shift+right-click a file, **Send to**. The entries read "Drop → the feed" and
      "Drop → lark-server" with the arrow (not `â†’`). Send a file named `100% & 'x'.txt` and
      one named `%USERNAME%.txt` to the feed: each arrives with exactly that name (Windows must
      not put your user name in the second), and a toast reports it. Do the same with a
      file in a folder whose name holds a space.
  13. [ ] If this PC's Windows user folder has a space or a non-ASCII letter in its name:
      **Drop** in the Start Menu and a Send to entry both work.
  14. [ ] The clipboard key: take a snip with Win+Shift+S, then press Ctrl+Alt+D. A toast says
      the picture was sent; open the PNG from the feed: not upside down, not shifted, colors
      right. Then copy a few Excel cells and press Ctrl+Alt+D: they arrive as text.
  15. [ ] Another key: `drop install --hotkey ctrl+alt+f9`, then Ctrl+Alt+F9 sends the
      clipboard. `drop install` puts Ctrl+Alt+D back.
  16. [ ] Pause: tray, **Pause receiving**. Within a few seconds the icon changes and `drop
      doctor` says `Paused`; a delivery sent now shows queued. **Resume receiving**: within a
      few seconds it arrives, with its toast.
  17. [ ] Start agent: `drop agent service stop`; the tray's menu offers **Start agent**; click
      it, and `drop doctor` says `ok` again.
  18. [ ] Quit: tray, **Quit tray**. Deliveries still arrive with toasts. Sign out and in again:
      the icon is back.
  19. [ ] The icon looks right at 125% and 150% display scaling, and comes back after Explorer
      restarts (End task on Windows Explorer, then run a new task `explorer`).
  20. [ ] `drop uninstall`: the icon disappears within ten seconds, it prints `Removed Drop's
      desktop ...`, and the Send to and Start Menu entries are gone. Then `drop install` and
      `drop doctor` again (with `--hotkey` or `--no-send-to` if this PC used them).

- [ ] M6 (0.7.0): search, filters, notification choices and badges are deployed, and every
      machine runs the 0.7.0 client. Checked from a terminal against the live server: its log
      shows `search index: mode=fts rebuilt=True items=0 ms=0 repaired=False`, then
      `rebuilt=False`; `drop ls --search` found a test text by one word, by two words in another
      order and in another case, and a test folder by a file name inside it; `"`, `50%`, `off_now`,
      `NEAR(...)`, `title:...` and `word*` matched only literally; a two-letter word worked; nine
      words exit 1 with `bad_q`; after `drop rm` the search found nothing. Not checked: `/me`'s
      `server.search` over T (the log line says `fts`), and the zip length, which needs Access
      (item 4). What is left is the screen, on a desktop browser and on the phones:
  1. [ ] Desktop search. Type a word from an old item: it appears with "1 item". Clear brings
     the feed back where it was. Press `/` from anywhere outside the composer to focus the search.
  2. [ ] Chips and sender. Images shows only pictures; From "iPhone Shortcut" shows only its items.
  3. [ ] Phone. The magnifier opens the panel; the chips scroll sideways; closing it shows the
     whole feed again.
  4. [ ] Zip. Download .zip of a folder: the browser shows its size and progress.
  5. [ ] Choices. On the iPhone, untick "Items sent to this device". Send it a text "To:" it: no
     notification. Tick it again: the next one comes.
  6. [ ] Badges. Send the iPhone two texts "To:" it. The Home Screen icon shows 2. Opening Drop
     and looking at both clears it. On a desktop, the tab reads "(2) Drop" until they are seen.
     The badge's place in the push (`app_badge` inside `notification`, as a string) matches
     webkit.org's "Meet Declarative Web Push"; what remains is seeing it on the iPhone.

## Decisions made during M1 that the owner may want to revisit

- The "Saved to Downloads" confirmation from the interface spec (§5.2) is not built: a
  plain download link cannot know when the save has finished.
- The Pinned row in the sidebar shows no number when nothing is pinned (the interface spec
  says "with a count").
- In Settings, "Add a machine" shows the install line before the enrol command.
- A file dropped or pasted in any view is sent, and the app switches to the feed.
- A revoked device keeps its name, so the name cannot be enrolled again. (Settled in M2: a
  removed machine's name is free, and enrolling under it brings back the same entry.)
- `drop get` never overwrites and never sets an executable bit, and on Windows it refuses a
  drive that cannot hold the Mark of the Web (FAT32, exFAT) rather than write files there
  unmarked.
- Inside WSL, `drop enroll` without `--name` names the machine `<host>-wsl`, because WSL
  shares its Windows host's name and enrolling under a name another machine holds takes
  that name over. M2 made the take-over explicit (`drop enroll --replace`).
- The token file of the file store has the server on its second line, and a token saved
  for a different server than the configuration names is treated as "not enrolled".
- `drop get` has no deny list in M1: an item named `CLAUDE.md` or `.mcp.json` is written
  into the chosen folder like any other (never over an existing file). M2 added the list.

## Decisions open for the owner after M2

- **Blocked file types for Claude's deliveries.** A delivery the connector (M3) asks for refuses
  shortcuts, scripts and programs by a deny list of extensions plus a check of the first bytes
  (`CONNECTOR_BLOCKED_SUFFIXES` in `drop/agent/policy.py`; since M3 it is defined in
  `drop/common/connector_rules.py` as `BLOCKED_SUFFIXES`, and `policy.py` re-exports it), as
  the spec says. The alternative is an allow list of inert types, which would also refuse
  ordinary files Claude is asked to deliver. Types not on the list today: `.website`, `.hlp`,
  `.gadget`, `.vb`, `.ocx`, `.sys`, `.cab`, `.xbap`, `.mht`/`.mhtml`, `.cer`/`.crt`,
  macro-enabled Office files (`.docm`, `.xlsm`, `.pptm`, `.xlam`, `.ppam`), `.dylib`,
  `.deb`/`.rpm`.
- **`tailscale serve` on lark-server** needs `sudo`, so only the owner can run it: done on
  2026-12-15 (the first item under "For the owner to do").
- **The Mark of the Web in Explorer:** the check under "For the owner to do".
- **`--allow-tool-files` and the home folder.** With the flag, `drop get --out ~` can put a
  top-level `CLAUDE.md` into the home folder, which Claude Code reads for every project below
  it. Candidate rule: refuse tool names when the target is the home folder, whatever the flag.
- **A browser on a machine adopts the machine's device** (Settings, "This browser is on"), so
  items sent from that browser are attributed to the machine, and two browsers on one machine
  share seen state.
- **A notification writes nothing and shows nothing yet.** Closed by M5 (0.6.0): on a Windows
  machine whose agent runs with the desktop (`drop install`) it shows a Windows toast; a
  notification still writes nothing, and on Linux still shows nothing. The item is marked "for
  this device" in a browser set to that machine, and the receipt still reads "Shown on <machine>
  with a notification".
- **Names shaped like a Windows short name** (`REPORT~1.TXT`) are refused on every agent off
  Windows (WSL could otherwise reach another folder through one), with the sentence for a
  protected folder; the owner renames such a file.
- **Windows `drop agent service stop` ends the agent at once**: a delivery being written is
  reported `interrupted` and needs Retry. The command's help now says so for each system
  (docs/SETUP.md H4 describes both).
- **M3 and the MCP SDK.** M3 shipped with a hand-written dispatcher, chosen by default because
  the owner had not answered when the milestone started. The owner may still choose the SDK (it
  needs `httpx2`, which `CLAUDE.md` forbids) or the older SDK and protocol; switching redoes the
  dispatcher and listener M only (lessons, 'Agent and deliveries').
- **Real names in docs/SETUP.md.** Lines written in M0 carry the live web domain and a real
  user name in an `ssh` example (Task 15's review lists them). The repository is public:
  replace them with `drop.example.com` and `owner@host.example.ts.net`, or keep them.
- **The spec's skip list and `.hg`.** The spec's §5.4 skip list does not name `.hg`; the code,
  the README and `docs/SETUP.md` do (M3). The spec is not edited without the owner.

## Deferred from M2

Found by M2's reviews and left for later on purpose. The milestone's final fix wave has landed;
what it fixed is struck from this list, and what it left is listed here.

Agent and safe writer (`drop/agent/`, `drop/common/`):

- Stop: no stop check at the top of a drain or between the start-up steps, so a hung server
  can hold a stop up to 30 s per request; the signal handler calls `Event.set()` where a plain
  flag would avoid a tiny deadlock window (stop coherence).
- A free-space floor before staging: a full disk while receiving is reported as `agent_error`
  today (AGT-5), with no code of its own.
- `claim_lost` never reaches a receipt (the server refuses the `fail` of a claim it no longer
  holds), so its sentence, which says "it will be tried again", is unused.
- After a refusal whose `fail` call was lost, the requeued attempt is reported `interrupted`,
  not the real code (needs a `refused` journal state).
- A failed log rotation is retried on every record; the agent drains again on its own
  `claimed` and `delivered` events (two extra requests per delivery).
- The journal's compaction drops lines with an unknown state, so a downgrade loses records a
  newer version wrote.
- Windows: an install that ended the old agent but could not write the shortcut, or whose
  lock did not free within 10 s, leaves no agent running; the second case reads as a refusal.
- Windows: the Startup shortcut stores the resolved configuration path (a mapped drive
  appears as a UNC path).
- Windows: `service stop` checks `runs_as == "foreground"` before the pid and `stopped_at`
  checks, so in a one-write window a stopped agent can be named as running in a terminal
  (safe side, wrong words).
- `drop doctor` names an unusable root under both `agent_config` and `agent`.
- A sentence per `denied` reason: the short-name refusal off Windows reads as a protected
  folder; give each reason, the 8.3-shape case included, its own sentence in the agent,
  `drop get` and the web app together.
- Refusal reasons are decided per path in manifest order, so a liftable `tool_name` (with the
  flag hint) can be reported before an unliftable `protected` on a later path.
- A root that already is a git repository layout accepts an item bringing `config` or
  `hooks/` (the agent refuses a sub-folder that is one, and any `.git`); a folder item named
  `commondir` into a target holding `HEAD` is over-refused.
- A root deleted after the agent started is found only when a delivery is written (AGT-6).
- Staging left by a killed agent waits for the next start's sweep (AGT-7).
- `.husky` and `.githooks` are not tool folders (AGT-8).
- `policy.check_target` is dead code, and one line is over the length limit (AGT-9).
- `write_item`'s clean-up removes the `sub` folders it made by their lexical path; check the
  parent chain before each `rmdir`. Anchoring placement to directory handles (`O_NOFOLLOW`
  folder descriptors, Windows handles) would close the remaining race, at the cost of
  changing the `fsops` API.
- `partial` on a refusal can name a complete top-level file; its wording says "folder" and
  `drop get` says "partly written".
- `text_item_file` turns the title `.txt` into a bare dot-file name; fall back to the id.
- `has_unsafe_chars` allows C1 controls (U+0080 to U+009F) and the marks U+200E, U+200F and
  U+061C; every text check inherits that.
- `deny` and `safewrite` import each other; move `WriteRefused` into a module both import.
- `is_tool_name` does not strip trailing dots and spaces (unreachable through `write_item`).
- `deny._Form.profiles()` returns a list. When it was flagged it could hold at most one
  profile; since mounted profiles are matched anywhere in a path, it can hold several, so
  check whether the list is still the right shape before simplifying it.
- `write_status` needs a `Path` while `read_status` wraps its argument; `DeliveryResult` is
  frozen but holds lists; two log handlers closed out of order leave the `drop` logger at the
  wrong level (tests only).

Command line (`drop/cli/`):

- `drop doctor` could warn when the inbox is the home folder or holds another root.
- The `unknown_root` hint reads `/devices` while handling the refusal; if that read fails, its
  error (exit 3 or 4) replaces `unknown_root` (exit 5).
- Refused aliases are only logged as a count (CLI-8).
- A 0.3.0 client against a 0.2.0 server says misleading things (CLI-9).
- Gaps in the skill test's net (CLI-12).
- `drop agent`: `agent.toml` is read twice; `init` says `created: true` after failing to make a
  folder; `deny add` does not warn when it makes a root unusable; `default_config`'s `environ`
  is unused.
- A bad hand-written `[deny]` entry blocks every `drop agent` command but `init` (edit the file
  by hand); `deny remove` matches case-sensitively and refuses entries that would not read
  back unchanged, so some hand-written entries cannot be removed from the command line.
- A quoted `~someone/x` is stored as `<cwd>/~someone/x`.
- The `drop agent` commands say "Restart the agent"; under systemd, an entry naming a new
  variable needs `drop agent service install` (the docs say so).
- A token path that exists but cannot be read or replaced is found only after the code is
  used.
- `drop status` against a server older than 0.3.0 is refused outright; no version-table rows
  for pre-release strings.

Server (`drop/server/`):

- A delivery can be created for an item past its expiry that the sweep has not reached (it
  expires at the next sweep).
- `deliver` is parsed before `device_required` (422 before 428).
- Browser and phone names are not checked against machines' aliases.
- Presence: the writer's `shutdown(wait=True)` blocks the event loop in the lifespan; a second
  lifespan drops presence writes (a test-only trap); `record_presence` catches only
  `sqlite3.Error` and `OSError`.
- `_AgentStream.__call__` repeats `_EventStream`'s teardown and imports the private
  `routes_items._open_log`.
- A kicked `/events` stream can still send the batch it had read (at most 500 events, ids and
  types only).
- The `bad_result` message names the 4,096-character limit but not the entry counts or the
  16 MiB cap; list pages cut renames to 100 with no `renames_truncated` marker.
- `blobs.py` keeps a private `_fsync_dir`, a second copy of `fsops.fsync_dir`.
- No `delivery.dismissed` event: another tab keeps a dismissed notice until its next fetch
  (SRV-2).
- List pages do not cut `placed` as they cut `renames` (SRV-3).
- The 0004 keeper rule ignores `revoked_at`.
- Machines renamed in M1 to names the new rule forbids keep working but cannot be renamed.

Web app (`web/`):

- Notices are fetched twice on load; repeated test helpers and copy logic; deleting from a
  card drops focus to `<body>`; 101 renames are not tested directly (250 cover the branch).
- `Shell.test.tsx` waits a real 700 ms to prove nothing happens; the back-forward cache
  catch-up on `pageshow` is unchecked.
- End-to-end: about 570 access-log lines per run; the readiness check covers W only; a
  possible keep-alive race in `e2e/agent.ts`'s `call()`; the presence test waits out the
  15 s grace; two end-to-end gaps (WEB1-7).
- Focus and announcement after "Send something here" (WEB1-4).
- An older answer can overwrite a newer copy of a card: a per-item request counter (WEB2-3).
- The feed's upload error wording (ledger 345 #4).
- Retry the follow on a stream reconnect (ledger 352).
- An open preview does not follow events.
- The notices list holds 20.
- Cards under the sticky notices or the "To:" popover count as on screen.

Tests (`tests/`):

- No test of a damaged token file, then an enrolment whose configuration save fails.
- `test_a_kept_claim_that_lapsed_is_dropped_quietly` never reaches `_settle_kept`'s
  `except CliError` branch.
- No test that a notify delivery with an unknown origin is refused; the origin rows prove
  nothing was written, not that nothing was fetched.
- `drop agent roots add` with a short-name folder has no test of its own.
- The process guard in `tests/agent/test_agent_service.py` checks only the first word of the
  command; the module docstring does not mention the guard test's real
  `sys.executable -c pass`.
- The SIGTERM test's own stop is not recorded, so a later restart's wait could count an old
  agent's presence after 15 s; the command-level agent test stops the loop through the
  private `Agent._stop_event`.
- `tests/test_skill.py`'s `_paragraphs` treats a table as one paragraph.
- `_send` and the W/T client set-up are repeated in `test_agent_api.py` and
  `test_revoke.py`.
- `tests/test_smoke_script.py::test_refused_cookie_that_expired_says_so` failed once in a
  full run and passed alone (timing).
- Docstring lines over 100 characters in `drop/agent/service.py` and `drop/cli/dest.py`.
- From the re-review of the final fix wave:
  - With a preview or the menu sheet open over the feed, a file drag shows the "Drop to
    send" strip inside the composer, which the open layer covers (fully on the phone); the
    drop still goes to the saved "To:" and the pending card names it. Choose the overlay
    when the shell is `inert` as well as when it is hidden (`web/src/feed/Composer.tsx`).
  - The `name_taken` hint for an alias repeats the name as typed (`drop agent alias remove
    Box`), which fails because aliases are lower-case (`drop/cli/cmd_basic.py`).
  - If a machine is removed between the agent's last claim check and its report, the files
    are placed, the report is refused (401) and the "placed but not reported" line is not
    logged (`drop/agent/runner.py`, `_complete`). docs/SETUP.md H5 describes the remaining
    window as a cancel during the move; it runs until the agent's report reaches the
    server, and a delete or a removal in it also leaves the files.
  - A root that is itself a bare git repository still accepts a delivery into `hooks`.

## Deferred from M3

- Check whether claude.ai sends an `Origin` header. If it sends one not in `ALLOWED_ORIGINS`
  (`drop/server/app_mcp.py`), every call fails with 403 `bad_origin`, logged as a count.
- Per-connector byte caps (cut by C8 in `docs/research/00-cross-check.md`).
- `drop_read` for PDFs: the spec gives metadata only.
- Phones as `drop_post` targets: still deferred after M4 (decision 10 of M4's plan). A phone's
  name ("iPhone – app") fails the connector's `OUTSIDE_NAME` check, so the connector refuses it;
  it needs a phone naming rule for the connector first. The web app can notify a phone.
- `drop_deliver`'s precheck does not apply the off-Windows rules (8.3-shaped names such as
  `REPORT~1.PDF`, a Windows run such as `Documents/PowerShell`): the agent refuses them later as
  `protected`. Apply `deny.SHORT_NAME` and the run check when the target's platform is not `win32`.
- Settings' Claude connector section loads its status once: "Create token" in a stale tab
  replaces a token made in another tab without asking. Reload the status before minting.
- After a refused copy of the connector's token, "Copying did not work…" stays when a later copy
  succeeds (`Connector.tsx`, `copyFailed`).
- ~~`drop_list`'s `query` scans every live text in full~~ (closed in M6: it uses the search index
  in `fts` mode; in `like` mode, and for a word under three characters, it still reads every live
  text in full).
- M logs a client that hangs up mid-body as an ERROR (`ClientDisconnect`, a 500 to nobody):
  catch it in `app_mcp._json_body` and log one INFO line.
- `guards.JsonBodyLimit` gained `limit=` and `applies=` for M, which no longer uses it: restore
  the M2 signature.
- After a rollback across migration 0005 (0.4.0 to 0.3.0 and back), a pin made on 0.3.0 can keep
  the connector as its pinner; run `UPDATE items SET pinned_by_device_id = NULL` before rolling
  forward (SETUP's Day-two note says what the owner can do instead).
- The web composer and, off Windows, the CLI's excludes match skipped names (`.git`, `.hg`) with
  case: `.HG` and `.Git` are sent, and the agent refuses them. Fix both together.
- Default-ignorable code points (`.g<ZWNJ>it`, `.h<ZWJ>g`) pass the tool-name checks; only HFS+
  ignores them.
- Revoking the connector mid-flight is tested through a real agent only for a pending delivery
  via Turn off (Replace and a claimed delivery are tested at unit level).
- A late mint commit after the web app's timeout could leave a dead token on screen (one worker,
  `BEGIN IMMEDIATE`: it needs a stuck first request).
- Migration 0005's comment says "browser or phone" for the device renamed off the connector's
  name; it renames any kind but `connector` (machines too). Comment only.
- Two long paths that differ only before their last 99 characters are shown alike by the
  connector's tools (display only; ids tell them apart).
- The connector's log-sentinel test does not cover device names (nothing logs one today).
- `smoke.sh`'s curl reads `~/.curlrc` (no `-q`); and its tests do not cover a final newline,
  non-ASCII, a secret-looking header or an old openssl.
- Listener M: the dispatcher's catch-all logs only the exception type (add `where`, as
  `_internal` does); its 500 line has one frame and no chain.
- Listener M: an explicit `clientInfo: null` is refused -32602; integer request ids are not
  bounded (up to 4,300 digits are echoed, to a token holder only).
- Listener M's dispatcher tests: the modern -32022 case, the plain-`str` header branch,
  requests not validated against `mcp-types`, one model set.
- `McpHeaders` swallows every exception after `_internal` has logged it: narrow it.
- W and T log a 500's traceback, message included (`guards.py`'s `exc_info=exc` and uvicorn's
  re-raise): the same two changes as M's would keep content out of their logs.
- From the re-review of M3's final fix wave: SETUP I4's cache check uses `curl -sI`, which M
  answers 405, so it passes with or without the cache rule (check a `POST` or drop the check);
  `DROP_MCP_ORIGIN=/` strips to empty and `smoke.sh` then skips the connector checks without
  the warning; `drop_deliver`'s precheck can answer `blocked_type` where the agent answers
  `denied` (both refuse; only the code differs); README's "Lint the deploy scripts" row does
  not pin shellcheck as `CLAUDE.md` does.

## Deferred from M4

- Not run on a real device (the owner's checklist above): Android's share sheet and
  `beforeinstallprompt`, iOS standalone sign-in through Access, real push on iOS and Android, the
  Shortcuts app's requests (headers, bodies, `error.message`), Safari's clipboard rules for the
  phone layout's Copy buttons. In headless Chromium `canShareFiles()` is false, so the share-sheet
  Save (`ShareSave`) is covered by unit tests only; the phone layout of Settings → Share from other
  apps has no end-to-end test and no 44 px check.
- An ingest request without `Content-Length` reserves the full 99 MB, so it fails 507 when less
  than that is free.
- A share that is confirmed with text and files posts its text again on the next tap if the app
  closes between the text's 201 and the rewrite of its waiting entry (`share/outbox.ts`).
- Composer uploads still running are lost when the installed app leaves the page to sign in
  (waiting shares stay).
- The notifier's cursor is in memory, starting at the newest event: an event just before a
  restart is never pushed (decision 6).
- A machine that runs an agent and whose browser has notifications on gets two notifications for
  one notify delivery. Closed by M5 for Windows agents run with `--desktop` against a 0.6.0
  server: the server sends that browser failure and expiry pushes only, and Settings says so. A
  Linux machine has no toast and keeps browser push as before.
- A receipt for a phone says "Sent to <name> as a notification." It cannot say the phone showed it:
  a notify delivery to a phone is stored `delivered` at once and the push is best-effort.
- ~~The sender list has no filter by sender yet~~ (closed in M6: the sender select lists the iPhone
  Shortcut).
- From M4's final review, deferred:
  - The notifications switch cannot recover from a subscription made with an old key (after a
    restore without `push_keys`): `turnOn` must `unsubscribe()` the browser's old subscription
    first, or on `InvalidStateError` (`web/src/push/push.ts`).
  - Turning off unsubscribes the browser before telling the server; if that request fails, the
    server keeps the endpoint until a send answers 404/410. The worker has no
    `pushsubscriptionchange` handler either.
  - The worker drops the payload's `renotify` (`sw/handlers.ts`), so the same item sent to an
    Android phone twice replaces its first notification silently.
  - Save on an iPhone reports a sign-out as a fetch failure (no banner), and holds the file twice
    (`arrayBuffer()` then `new File`): build it from `res.blob()`.
  - ~~The switch's lines are wrong on a desktop browser~~ (closed in M6: the arrivals choice is
    hidden there; the "off" line remains).
  - Turning on waits for ever when the worker never registered (`serviceWorker.ready`): race it
    with `ACTION_TIMEOUT_MS`.
  - After J4 the service token passes Access for the whole hostname (the static app, `/healthz`,
    `/readyz`; every owner route refuses it): J4 should say so, and Day-two's "`/readyz` is behind
    the login like every other path" no longer holds for it.
  - Push endpoints and their `aud` are taken from the raw netloc, not a canonical form (vendor
    hosts only, no SSRF).
  - One event can be pushed twice when a later batch raises (needs a backlog over 500 events).
  - Shutdown can wait on the notifier's network calls (bounded by timeouts).
  - The lifespan's notifier wiring has no test.
  - Test hygiene: `Stub` and `Sub` imported across test modules; a test reads `_waiters`.
  - Ingest's `_discard` runs synchronous SQLite on the event loop (up to `busy_timeout`), and a
    cancellation inside `_reserve` leaves the row and temp file until the sweeper's 24 h pass.
  - `test_token_compared_in_constant_time` cannot fail on what it claims: spy on the arguments.
  - The worker's `install` precaches nothing: the app opens offline only from the second launch.

## Deferred from M5

From M5's final review (M7 to M11) and the earlier Minors it sent to the backlog:

- From the review of 0.6.1 (which also closed the item that stood here: `drop install` now holds
  the manifest lock while its shortcuts are written):
  - A folder that has a shortcut's name (say `Programs\Drop\Drop clip.lnk`) takes the renamed
    file into itself and the install reports success (`drop/agent/service.py`,
    `shortcuts_script`): refuse when the final name is a folder.
  - `drop agent service install` and `uninstall` do not remove a leftover `drop-saving-*.lnk` in
    the Startup folder (only `drop install`, `drop uninstall` and the agent's refresh do). One can
    only be left by a kill between the save and the rename, and it would start the agent at
    sign-in.
  - The rename's destination is not a literal path. Square brackets and spaces in the folder were
    checked on Windows PowerShell 5.1 and work; a backtick in it was not checked.
- `set_clipboard_text` opens the clipboard with no owner window (`drop/desktop/win32.py`), which
  MSDN says can make `SetClipboardData` fail; it usually works. Waits on the checklist's Copy
  item (7). Copy also puts the server's `\n` text on the clipboard where Windows programs expect
  `\r\n`.
- `send._receipt` words an `expired` or `cancelled` delivery as "Sent to ..."
  (`drop/desktop/send.py`): every status in `dest.FAILED` should read "Failed on". Rare, since
  Send to waits for the receipt.
- `drop install` rewrites `drop.ico` and `drop.png` every time (`drop/desktop/install.py`): a
  re-install while Explorer holds one exits `icons_failed`; skip the write when the bytes are
  unchanged. Running it again works.
- `dropw` (the windowless command) and `dropw clip --to MACHINE` are documented nowhere; Part K
  names only the shortcuts that run them.
- Lines over 100 characters in `drop/desktop/actions.py` and `drop/agent/status.py`: ruff does
  not check the length.
- While the tray holds `desktop.log` open, other processes cannot rotate it
  (`drop/agent/log.py`); the tray rotates it at its own next line, so it stays bounded.
- After a pause, `drain` may list what is pending once more while the stream is still open
  (`drop/agent/runner.py`): it claims nothing, so it is harmless.
- While paused with no web address, the agent asks `/me` every five minutes
  (`drop/agent/runner.py`, `_check_while_paused`): one small request.
- A clean reconnect re-checks neither `notifies` nor `web_url` (`drop/agent/runner.py`): only a
  reconnect after a failure does. Rolling out the server first avoids it.

- WScript.Shell cannot save a shortcut whose folder has a character outside the ANSI code page
  either (a Windows profile folder such as `C:\Users\<name>` with one), for every shortcut since
  0.3.0's Startup one; 0.6.1 saves under a plain name only, not a plain folder.

From the re-review of M5's final fix wave:

- The agent's status write retries for 0.45 s on every heartbeat while `status.json` stays
  unwritable (`drop/agent/runner.py`): only on a broken install; cap it if it is ever seen.
- The source rules in the tests are tripwires, not proofs: the encoding rule misses
  `subprocess` with `text=True` and `io.TextIOWrapper`, and the `shell_open` rule checks that
  a `may_shell_open` call comes earlier, not that its result guards the call.
- `drop/agent/service.py`: `systemctl` is run with `text=True` and no `errors=`, and
  `StartupService.install`'s PowerShell call has no timeout (both older than M5).
- A refresh that starts just as `drop uninstall` deletes `desktop/` can recreate an empty
  `installed.lock` there: harmless, removed by the next install or uninstall.

## Deferred from M6

- Search: `db.migrate` runs twice at every start, so the index check runs twice and logs twice.
  Since the final fix wave the check includes FTS5's integrity check, about two seconds for 70 MB
  of text, so a start spends that twice. Revisit the start check's cost before `drop.db` holds
  about 200 MB of text: around 250 MB, a start that rebuilds the index nears the deploy's 60 s
  wait for health.
- Search: on SQLite 3.46 (the production image's) an index that lost `_data` rows cannot be
  opened, so it cannot be dropped and rebuilt: every start logs `search index unavailable` and
  search stays on `like`, correct but slower. It can be repaired by hand (verified on 3.46.1 in
  a scratch database, not on the host): with the app stopped and a copy of `drop.db` made first,
  Python's `sqlite3` in the app image, in one transaction, creates a scratch FTS5 table of the
  same definition, replaces the rows of `item_search_v1_data` with the scratch table's `_data`
  rows, drops `item_search_v1`, and drops the scratch table; the next start rebuilds the index.
  Making the start do this itself is the better fix.
- Zip: no test covers the zip64 forms of the length (lower `zipfile.ZIP64_LIMIT` with
  `monkeypatch`). `_blob_has_size` reaches around `BlobStore` with `os.stat`. A first file name
  near 200 characters cuts the middle of " and N more". Closing an abandoned archive builds its
  central directory on the event loop (about 10 ms at 10,000 entries). Two test-quality points:
  the "independent" `Zeros` cross-check in `test_zip_length_reads_no_blob_and_stays_small` runs
  the same `_zip_parts`, so it cannot disagree with `zip_length`; and `b"y" not in sent` in the
  aborted-zip test searches the header bytes too (assert on file `b`'s header offset instead).
- Web: the `/` key also focuses search with Shift held (layouts that need Shift for the slash).
  The notification choices' checkboxes are drawn by the app, and nobody has seen them on a real
  iPhone. The scroll position kept under `hidden` was checked in Chromium only. Where WebKit
  reads the badge (`notification.app_badge`, as webkit.org's article has it) is still to be seen
  on the iPhone (the owner's item 6); moving it is one line in `push.py`'s `_encode` plus
  `shapeNotification`.
- From M6's final review:
  - During a rollback to 0.6.1, a 0.7.0 tab's search shows every item: the old server ignores `q`
    and sends no `total`. Show the search field only when `me.server.search` is present (M2).
  - The live-event match (`matchesFilters`, JS `toLowerCase`) and the server's `like` (A to Z
    only) disagree on case outside A to Z, so a new item can stay in a result list it does not
    belong to (M4).
  - The "To:" picker still offers a phone with arrivals off as notifiable; one line under the
    phone's row would say so (M5).
  - `sw.ts` `show()` has no unit test (badge set, cleared at 0, a refusing `setAppBadge`); a seam
    like `shapeNotification`'s would let one test cover it (M6).

## Small things, no plan yet

- The Mark of the Web an agent writes on Windows records the server's address as `HostUrl`,
  so a delivered file carries the tailnet name of the Drop server in its `Zone.Identifier`
  stream. It stays on NTFS and is lost on upload or e-mail; `about:internet` would mark the
  file the same way without the name.
- `uv tool install` of the client wheel also installs the server's dependencies (uvicorn,
  watchfiles, websockets, ...), because the wheel is the whole package. A `server` extra would
  make the client install smaller.

- `drop send`: when one of several items fails, the ids already created are not in the
  error; `--note` titles every item; a refused note is refused only after the upload.
- `drop`: `--help` with `--json` prints help text; a BOM on piped text is kept;
  `parse_version` accepts only `N.N.N`.
- Windows PowerShell 5.1 shows mojibake when it captures `--json` output with non-ASCII
  text (`$x = drop ls --json`).
- Server: the admin command shows a traceback on an empty database file; `GET /client`
  without the final slash redirects to an `http://` address.
- Tests: no two-connection test of redeeming one code twice; the keyring path has no
  test of enrol, use, re-enrol; symlink tests skip on Windows; `tests/test_compose.py`
  gets PyYAML only through `uvicorn[standard]`; the skill test checks commands and
  flags but not `latest:KIND` values.
- Web app: Settings' name error stays while typing; two event streams are open while
  Pinned is shown; the enrol command copied from "Add a machine" has no `--name`
  (harmless once M2 refuses a take-over that was not asked for).

## Decisions made during M5 that the owner may want to revisit

From the plan's "Decisions for the controller", all accepted as written; each ends with the cost if
it was the wrong choice.

1. **No new dependency:** the tray and clipboard use `ctypes`, toasts and shortcuts use PowerShell,
   the registry uses `winreg` (instead of `pystray` and Pillow, or `windows-toasts` and `winrt-*`).
   Cost: about 400 lines of Win32 `ctypes` to maintain.
2. **The tray is its own process and reads the agent's files** (instead of a thread in the agent).
   Cost: one more process of about 15 MB; in one process a tray crash would stop deliveries.
3. **Toast buttons use protocol activation, carrying an id and a 128-bit key only** (instead of a
   COM activator through `comtypes` or `pywin32`). Cost: a web page can launch the `nth-drop:`
   scheme after a prompt, but the key and the checks at the click stop it from acting.
4. **Pause is the agent leaving its stream, so the server sees the machine offline until Resume**
   (instead of a paused state on the server). Cost: receipts say "offline", not "paused"; a
   forgotten pause shows only in the tray and in `drop doctor`.
5. **The one-notification rule is in the server's notifier, keyed on `notifies`** (only Windows
   agents run with `--desktop`), instead of only a line in the web app. Cost: a browser set to that
   machine gets failure pushes only.
6. **Open only for types on an allow list that still carry the Mark of the Web; anything else gets
   Show in folder** (instead of always Open, relying on SmartScreen). Cost: one more click to run a
   received installer. The ruling below made the list an allow list.
7. **The clipboard key is Ctrl+Alt+D on a Start Menu shortcut, and can be changed or turned off**
   (instead of `RegisterHotKey`, deferred in §14). Cost: Explorer handles the key, so the first
   press after logon can lag.
8. **"Send to" lists every live machine except this one, plus "Drop → the feed"**, a name no
   machine can take (instead of including this machine). Cost: sending to this machine's own inbox
   needs the CLI or the web app.
9. **Clipboard text wins over a picture** (Excel and Word put both). Cost: copied cells arrive as
   text, not as a picture.
10. **`drop install` wraps `drop agent service install` and keeps it:** the service keeps
    `--desktop` once `installed.json` exists, and the tray's Settings opens the web app (instead of
    a separate desktop service command). Cost: one more command to remember.

Amendments and rulings made while building:

- **B2. "Verify first" belongs to the controller and the owner.** Whether a toast appears at all
  under the app id `nth.Drop` has not been checked on a real desktop: a command-line check cannot
  tell a shown toast from a dropped one. The owner's checklist item 2 settles it; the fix, if
  none appears, is to stamp the app id on the Start Menu shortcut (`docs/SETUP.md` K8).
- **B4. `drop uninstall` trusts fixed places, not the manifest.** It deletes a recorded shortcut
  only when it is a `.lnk` directly inside the Startup, `Programs\Drop` or SendTo folder, the two
  registry keys by their fixed names, and `desktop/` only when it is a real folder. Cost: a
  shortcut moved elsewhere by hand is not removed.
- **Open by allow list** (`actions.OPEN_TYPES`, replacing the blocklist of Decision 6). Cost: an
  unlisted type, even a harmless one, needs **Show in folder** and a double-click.
- **An agent that starts paused still asks the server for its web address**, once and then every
  five minutes, without claiming or reporting, so **Open feed** and **Settings** work. Cost: a
  paused machine still makes a small request.
- **`drop agent run` waits up to a second for its lock** (five tries, 0.2 s apart), because the
  tray probes that lock at sign-in. Cost: a second agent started by hand answers
  `already_running` about a second late.

## Decisions made during M6 that the owner may want to revisit

From the plan's "Decisions for the controller", all accepted as written; each ends with the cost if
it was the wrong choice.

1. **An FTS5 `trigram` index, with `LIKE` as the fallback, rebuilt at start** rather than in a
   numbered migration (instead of `LIKE` only). Cost: about 150 lines, and an index of roughly three
   times the text inside `drop.db`.
2. **Words are ANDed literal substrings; a word under 3 characters sends that search to `LIKE`**
   (instead of one phrase, or word tokens with prefixes). Cost: `drop_list`'s meaning widened:
   "march invoice" now finds "invoice for March". The two modes differ in one way: `fts` ignores
   case for every letter, `like` only for A to Z.
3. **Index writes are explicit calls in four places, plus a prune in the purge**, not SQL triggers.
   Cost: a new write path can forget a call (the join still hides deleted items; the next start or
   purge cleans up).
4. **The search is not in the address**; it lives in the shell across Feed, Pinned and the preview.
   Cost: a reload loses the search.
5. **On the phone, closing the search panel clears the filters.** Cost: a search is retyped after
   a look at the full feed.
6. **The Files chip is `file,files`, pictures included.** Cost: Files also lists photos.
7. **The sender select lists live devices only.** Cost: items from a removed device cannot be
   filtered by sender (a `senders` route would add it).
8. **The count comes from `count=true`, asked again on each item event while filtering.** Cost: one
   `COUNT` per item event while a filter is on.
9. **Two choices per device (arrivals, problems), both on by default, set only from that device.**
   Cost: setting a phone's choices needs the phone.
10. **Badges are this device's unread count (`/me`) on the app icon, the tab title and the phone
    bar; the push carries the same count.** Cost: the badge stays 0 for items sent "To: Feed".
11. **The zip's `Content-Length` comes from a dry run over zero bytes through the same writer.**
    Cost: about 0.1 s of CPU per 100 MB zip (the analytic way risks a wrong length after a Python
    change).
12. **`drop ls --search` refuses a server older than 0.7.0** (exit 5, `server_too_old`). Cost: one
    extra `/me` request per search.

### Not in this plan (M6)

- Searching inside files (PDF or document text), relevance ranking, or highlighting matches.
  Results keep feed order.
- Search in the address (`#/?q=`), and saved searches.
- Filtering by a sender that has been removed (the select lists live devices).
- Unicode case folding in the `like` fallback (A to Z only); accent-insensitive search.
- Burst merging, and notifications for feed items not sent to this device.
- Changing another device's notification choices from Settings, Devices.
- Zip: local-time or extended timestamps, the Info-ZIP Unicode path field for old Windows
  Explorer, zipping a sub-folder, resumable (`Range`) zips.
- Unread state for items not addressed to this device (decision 8 of the interface spec stands).

## Not started

Nothing: M0 to M6 are built and deployed (0.7.0). The small extras planned for after M6 (unread
badges, notification choices per device) were built with M6. What remains is below and in the
"Deferred from ..." sections above.

## Deferred (spec §14)

OAuth for the connector; off-site backup; link preview cards; search over directory
contents; multi-select and undo; Windows 11 top-level context menu; a registered global
hotkey; Linux desktop tray; signed self-updating clients; a staging stack; a dedicated
filesystem for `/srv/drop`.
