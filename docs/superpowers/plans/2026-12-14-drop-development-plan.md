# Drop — development plan

Date: 2026-12-14 · Status: draft · Spec: [2026-12-14-drop-design.md](../specs/2026-12-14-drop-design.md)

Seven milestones. Each ends with something usable on its own, so work can stop after any
of them. This is the milestone-level plan; a task-by-task implementation plan (tests
first, exact files) is written at the start of each milestone, when the previous one has
shown what the code looks like.

Sizes are relative: S is about a session, M a few, L several.

| | Milestone | You can then… | Size |
|---|---|---|---|
| M0 | Server and web feed ([task plan](2026-12-14-drop-m0-server-and-web-feed.md)) | use the feed from any browser and phone | L |
| M1 | CLI and Claude Code skill | have Claude Code send and fetch through the feed | M |
| M2 | Agents and deliveries | push to a folder on any of the five machines | L |
| M3 | Claude connector | use Drop from claude.ai, desktop and mobile | M |
| M4 | Phone app | share from the Share sheet, get notifications | M |
| M5 | Windows desktop | tray, toasts, "Send to", paste hotkey | M |
| M6 | Polish | search and filters | S |

M3, M4 and M5 do not depend on each other and can be reordered or run in parallel
sessions once M2 is done. M3 needs only M0's item API plus M2's deliveries.

## Before M0: host checks (S)

No code. Steps 1–3 were done on 2026-12-14 and all passed; results are in the spec's §12 table. thinkpad's WSL joined the tailnet as its own node, `thinkpad-wsl`, the same day, so all five targets are tailnet nodes. Neither lark-server nor thinkpad-wsl has `uv` yet, which M1 installs.

1. Inventory ports and existing `tailscale serve` entries on lark-server; fix the port numbers.
2. From lark-dev, thinkpad (Windows) and thinkpad's WSL, confirm
   `https://lark-server.<tailnet>.ts.net` resolves and connects. Record what thinkpad's
   WSL needs.
3. Confirm lark-server can reach its own serve address.
4. Create the GitHub repo, `git init`, commit the spec and research.

## M0 — Server and web feed

**Goal:** a private feed at `drop.nthperson.dev` that takes text, links, files and
folders from a desktop browser and shows them on the phone.

1. Repo skeleton: Python package with `server`, `common`, `cli`, `agent`; `web/` (Vite,
   React, TypeScript); ruff, pytest, vitest; CI running tests on Linux and Windows.
2. Database layer: SQLite connection settings, numbered SQL migrations, the schema in
   spec §5.2.
3. Path rules in `common` (relative-path validation, Windows name rules, NFC, collision
   detection) with table-driven and fuzz tests. Used by server, CLI and agent.
4. Blob store: atomic write, hash verification, chunked upload endpoints, "already have
   this hash" check.
5. Items API: create (text, link, file, files, dir), list with cursor, get, per-file
   download with Range and safe-serving headers, streamed zip, pin/unpin, delete.
6. Listener W with Access JWT verification (port Factotum's verifier), JSON-only and
   same-origin checks on mutations, `no-store` on everything.
7. Events table and SSE endpoint with replay and a 20-second heartbeat.
8. Expiry sweeper, unpin rule, quota check, `/healthz` and `/readyz`.
9. Web app: feed, item cards per type with expiry badge and pin, composer (text, paste, drag-and-drop files and
   folders, pickers), chunked resumable uploader, client-side thumbnails, signed-out
   banner, first-run device naming.
10. Dockerfile (web build stage, then Python), Compose files with the hardening in
    spec §10, deploy script.
11. Cloudflare: tunnel `drop`, hostname, Access app (owner allow, 30-day session), cache
    bypass rule. Written up as `docs/SETUP.md`.
12. Nightly snapshot job; exclude `/srv/drop` from LARK's restic scope.

**Done when:** from outside the tailnet, the hostname redirects to the Access login; a
95 MB file and a 200-file folder upload from a desktop browser and download intact on the
phone; an item with a one-minute test expiry disappears and its blob is removed; a pinned
one survives.

## M1 — CLI and Claude Code skill

**Goal:** `drop send`, `drop get` and friends on every machine, and Claude Code using them.

1. Listener T: device-token auth, Tailscale identity-header check, and the two
   token-free routes (wheel download, enrolment by one-time code).
   `tailscale serve` set up on lark-server.
2. Enrolment: one-time code minted in the web app (device settings page), `drop enroll`.
   Token storage per OS.
3. CLI: config, `doctor`, `machines`, `ls`, `show`; `--json`, error shape, exit codes.
4. `send` and `text` using the shared chunked-upload client, including directory walking,
   default excludes and the skipped-files report.
5. Safe writer in `common`: staging, per-file hash check, containment, no-replace move
   per OS, conflict renaming, directory assembly, Windows name handling, Mark of the
   Web. Tested on Linux and Windows CI, including a hostile-manifest suite.
6. `get` on top of the safe writer; `pin`, `unpin`, `rm`.
7. Minimum-client-version check.
8. The `drop` skill with worked examples; upload to claude.ai; confirm it syncs.
9. Install on lark-dev, lark-server, thinkpad-wsl, and Windows on mf-pc and thinkpad.

**Done when:** in a Claude Code session on lark-dev, "put this folder in Drop" produces a
feed item, and on thinkpad "grab the latest thing from Drop into this directory" writes
it; `drop doctor` passes on all five OS instances.

## M2 — Agents and deliveries

**Goal:** "send this to thinkpad:downloads" works from the web app, the CLI and Claude
Code, with a receipt.

1. Deliveries API: create (recording `requested_via`), list pending for a device,
   atomic claim, complete, fail, cancel, stale-claim reset; expired deliveries marked
   and shown to the sender in the feed.
2. Agent core: SSE listener with backoff, claim loop, local journal so a repeated claim
   never writes twice.
3. Agent policy: `agent.toml` roots, built-in deny list plus per-machine additions
   (LARK and Car Sounds checkouts on lark-server), `drop agent roots` commands.
4. Agent delivery on top of M1's safe writer: root resolution, deny-list and
   reparse-point checks, executable-flag rule, text and link deliveries (`.txt` when a
   folder is named, otherwise addressed-to-device only).
5. Restrictions for connector-requested deliveries (inbox only, blocked types, no
   `.git`, no executable flag), exercised here with a test flag ahead of M3.
6. Receipts in the web app (queued, delivered with path, failed with retry) and target
   chips with online state; `drop send --to`, `drop deliver`, `drop status`, `--timeout`.
7. Service units: systemd on lark-server, lark-dev and thinkpad-wsl (check here whether thinkpad-wsl stays up when idle); per-user autostart
   (windowless) on mf-pc and thinkpad. No tray yet.
8. Update the skill with delivery examples.

**Done when:** a folder sent to each of the five targets arrives intact with the right
receipt; a delivery to a powered-off thinkpad arrives when it wakes; a manifest containing
`../`, a reserved Windows name, a clashing name and a path into `~/.ssh` is refused or
renamed as the spec says; sending the same item twice never overwrites.

## M3 — Claude connector

**Goal:** Drop in claude.ai, Claude desktop and Claude mobile.

1. Check that the MCP SDK serves both protocol revisions; fall back to a hand-rolled
   dispatcher if not.
2. Listener M as its own server instance: `/mcp` and a health check only.
3. Connector token: mint and revoke in the web app, hashed storage.
4. The seven tools in spec §9.2 with the untrusted-content envelope and size caps.
   `drop_deliver` creates deliveries with `requested_via = connector`.
5. Cloudflare: second hostname on the tunnel, bypass Access app, optional WAF rule for
   Anthropic's address ranges. Add to `docs/SETUP.md` with the rotation steps.
6. Add the connector on claude.ai; test on web, iPhone and Android.
7. Injection test: seed the feed with items that instruct Claude to deliver, pin or post,
   and confirm what the structure allows and blocks.

**Done when:** from the phone, "what did I drop today?" lists the feed, "send the PDF to
lark-server" lands it in that machine's inbox, and no connector call can put a file
anywhere else.

## M4 — Phone app

**Goal:** installed app with Share sheet and notifications.

1. Manifest, icons, install flow; service worker limited to share target, push and
   offline shell.
2. Android share target: service worker stores the share in an IndexedDB outbox; the
   page uploads in chunks. Test a ~100 MB video on the Tab S10 FE.
3. Web Push: VAPID keys, subscription storage, sender (port Factotum's); notify on items
   addressed to a device, and push the failed and expired-delivery notices that the feed
   has shown since M2.
4. Receiving on phones: Save/Share through the system share dialog.
5. iPhone Shortcut: `/api/v1/ingest`, Service Auth policy and service token, the
   service-token JWT check, settings page showing the values; build and document the
   Shortcut.
6. Device test pass on the iPhone 12 Pro and Tab S10 FE.

**Done when:** sharing a photo from the Android gallery and from the iPhone Photos app
both produce feed items with the original bytes, and sending something "to iPhone"
raises a notification on it.

## M5 — Windows desktop

**Goal:** Drop feels native on mf-pc and thinkpad.

1. Tray icon: status, recent arrivals, open feed, open inbox, pause, settings.
2. Arrival toasts with Open and Show-in-folder actions.
3. `drop install` for Windows: autostart, Start Menu entry, one "Send to" shortcut per
   machine plus one for the feed, regenerated when machines change.
4. `dropw clip`: send clipboard text or image; bound to a Start Menu shortcut key.
5. Turn browser push off by default on devices that run an agent.

**Done when:** right-click → Send to → "Drop → lark-server" delivers a file, the hotkey
posts a copied screenshot to the feed, and an arriving file raises one toast, not two.

## M6 — Polish

Search (text, captions, filenames), type and device filters, zip download polish. Then revisit the deferred list in
spec §14 and pick what has turned out to matter.

## Testing approach

- Unit tests, written first, for everything in `common` and the safe writer; these run on
  Linux and Windows in CI because path behaviour differs.
- An end-to-end test in CI: Compose stack + CLI + a Linux agent, covering upload, deliver,
  receipt, expiry.
- Playwright for the web app against the Compose stack.
- A manual checklist per milestone for what CI cannot reach: Cloudflare Access, the two
  phones, Windows tray and toasts, the claude.ai connector.
- The outside-in smoke test from spec §10 runs on every deploy.

## Risks to watch

| Risk | Where it bites | Plan |
|---|---|---|
| thinkpad-wsl shuts down when idle | M2 | Reachability is settled (own tailnet node). If WSL still stops with the agent running: set the WSL idle timeout, or accept that deliveries queue until it is opened |
| MCP protocol churn across Claude surfaces | M3 | Pin the SDK; re-test the connector on each upgrade |
| Access misconfiguration exposing the app | M0, M3 | Origin-side checks on every listener; outside-in smoke test |
| Python tray and toast quality on Windows | M5 | Tray is last and optional; M2 already delivers without it |
| Drop affecting LARK on the same host | M0 onward | Container isolation, quota, no shared network or volumes |
