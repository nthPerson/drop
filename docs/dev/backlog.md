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

- [ ] Re-run the authenticated smoke check from Part D of `docs/SETUP.md`; it has never
      been confirmed passing with a real Access cookie.
- [ ] Upload `skills/drop` to claude.ai as a skill and confirm it reaches Claude Code on
      lark-dev and thinkpad (`docs/SETUP.md`, step G5).
- [ ] Look at the new web interface (sidebar, Pinned, Settings, cards, preview) on a phone
      and on a desktop.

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
- Engineering: `tests/test_events.py::test_stream_ends_at_cut_off_despite_a_steady_flow_of_events`
  is timing-sensitive and should be made deterministic (planned with M2).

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
