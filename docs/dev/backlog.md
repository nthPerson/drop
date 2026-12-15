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

- [ ] **First, because the machines wait on it:** on lark-server run
      `sudo tailscale serve --bg --https=8443 http://127.0.0.1:8761` and check
      `tailscale serve status` (`docs/SETUP.md`, step G3). It needs `sudo`, so the build
      could not do it. Until it is done only lark-server itself can use the command line
      (it is enrolled over `http://127.0.0.1:8761`); lark-dev, mf-pc, thinkpad and
      thinkpad-wsl are not installed yet (step G4, or ask Claude to do them).
- [ ] Re-run the authenticated smoke check from Part D of `docs/SETUP.md`; it has never
      been confirmed passing with a real Access cookie.
- [ ] Upload `skills/drop` to claude.ai as a skill and confirm it reaches Claude Code on
      lark-dev and thinkpad (`docs/SETUP.md`, step G5).
- [ ] Look at the new web interface (sidebar, Pinned, Settings, cards, preview) on a phone
      and on a desktop.
- [ ] In Firefox or Safari, scroll down the feed, open Settings, come back: the feed
      should be where it was (checked in Chromium only).

## Decisions made during M1 that the owner may want to revisit

- The "Saved to Downloads" confirmation from the interface spec (§5.2) is not built: a
  plain download link cannot know when the save has finished.
- The Pinned row in the sidebar shows no number when nothing is pinned (the interface spec
  says "with a count").
- In Settings, "Add a machine" shows the install line before the enrol command.
- A file dropped or pasted in any view is sent, and the app switches to the feed.
- A revoked device keeps its name, so the name cannot be enrolled again; to be settled with
  M2's revocation.
- `drop get` never overwrites and never sets an executable bit, and on Windows it refuses a
  drive that cannot hold the Mark of the Web (FAT32, exFAT) rather than write files there
  unmarked.
- Inside WSL, `drop enroll` without `--name` names the machine `<host>-wsl`, because WSL
  shares its Windows host's name and enrolling under a name another machine holds takes
  that name over. M2 makes the take-over explicit (`drop enroll --replace`).
- The token file of the file store has the server on its second line, and a token saved
  for a different server than the configuration names is treated as "not enrolled".
- `drop get` has no deny list in M1: an item named `CLAUDE.md` or `.mcp.json` is written
  into the chosen folder like any other (never over an existing file). M2 adds the list.
- Engineering: `tests/test_events.py::test_stream_ends_at_cut_off_despite_a_steady_flow_of_events`
  is timing-sensitive and should be made deterministic (planned with M2).

## Known gaps, in the plan for M2

Found by M1's final review and left out of its fix wave on purpose.

- Enrolling under a live machine's name replaces that machine without asking; machines
  can be renamed through the API to names the enrol rules refuse; names are compared
  with case on the server. (M2: `--replace`, fixed machine names, case-insensitive
  uniqueness.)
- Listener T answers an unknown path without the error envelope; no test of the event
  stream over T.
- The writer: Windows path length ignores the `:Zone.Identifier` stream; `CONIN$` and
  `CONOUT$` are not reserved; a failed Mark of the Web shows as `write_failed`; a
  partial placement is not listed; sub-folders are created before the containment
  check (unused by `drop get`); a malformed mtime is not `bad_response`.
- Web app: deleting from the preview leaves the card until the event arrives; no focus
  move or announcement on a view change; the device list says "Loading…" for ever if
  its request fails, and every event refetches it without a pause.

## Small things, no plan yet

- `drop send`: when one of several items fails, the ids already created are not in the
  error; `--note` titles every item; a refused note is refused only after the upload.
- `drop`: `--help` with `--json` prints help text; a BOM on piped text is kept;
  `parse_version` accepts only `N.N.N`.
- Windows PowerShell 5.1 shows mojibake when it captures `--json` output with non-ASCII
  text (`$x = drop ls --json`).
- Server: a bad `DROP_WEB_PORT` or `DROP_TAILNET_PORT` fails without naming the
  variable; the admin command shows a traceback on an empty database file; `GET /client`
  without the final slash redirects to an `http://` address.
- Tests: no two-connection test of redeeming one code twice; the keyring path has no
  test of enrol, use, re-enrol; symlink tests skip on Windows; `tests/test_compose.py`
  gets PyYAML only through `uvicorn[standard]`; the skill test checks commands and
  flags but not `latest:KIND` values.
- Web app: Settings' name error stays while typing; two event streams are open while
  Pinned is shown; the enrol command copied from "Add a machine" has no `--name`
  (harmless once M2 refuses a take-over that was not asked for).

## Not started

- M2 Agents and deliveries
- M3 Claude connector
- M4 Phone app
- M5 Windows desktop
- M6 Search and filters
- After M6: small extras from the spec's deferred list (§14)

## Deferred (spec §14)

OAuth for the connector; off-site backup; link preview cards; search over directory
contents; multi-select and undo; Windows 11 top-level context menu; a registered global
hotkey; Linux desktop tray; signed self-updating clients; a staging stack; a dedicated
filesystem for `/srv/drop`.
