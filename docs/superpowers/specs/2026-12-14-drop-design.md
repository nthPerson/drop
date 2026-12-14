# Drop — design

Date: 2026-12-14 · Status: approved by owner 2026-12-14

Research behind this document is in [docs/research/](../../research/); start with
[00-cross-check.md](../../research/00-cross-check.md), which resolves the disagreements
between the seven area reports.

## 1. Intent

Microsoft removed Edge Drop, the one tool the owner used to pass things between their own
devices. Drop replaces it with a self-hosted app and goes further in two ways:

- **Push to a machine.** Besides a shared feed, anything can be delivered straight into a
  folder on a named computer, even when nobody is sitting at it.
- **Claude can use it.** "Send this to the thinkpad" works from Claude Code on any machine,
  and the feed is reachable from claude.ai, Claude desktop and Claude mobile.

It is for one person and their own devices.

## 2. Goals, non-goals, anti-goals

**Goals**

- A chat-style feed of text, links, images, files, multi-file batches and directories,
  stored on the owner's server, with originals kept byte-for-byte.
- Deliver any item into a folder on mf-pc, lark-dev, thinkpad, thinkpad-wsl or lark-server,
  queued while the target is offline, with a receipt showing the final path.
- Send from: any browser, an installed phone/tablet app via the system Share sheet, a
  command line, the Windows desktop (tray, "Send to", paste hotkey), and Claude.
- Items expire after 30 days unless pinned.
- Reachable from anywhere through Cloudflare Access; machine-to-server traffic stays on
  the tailnet.

**Non-goals (this version)**

- Other users, accounts, or share links to outsiders.
- Browser sidebar extension; clipboard sync.
- Items over 100 MB.
- Claude fetching a file off a remote machine's disk through Drop (see §9.4).
- End-to-end encryption (incompatible with the Claude connector, see §10).
- A native iOS app.

**Anti-goals — these would make it a failure even if it works**

- A file landing somewhere it can run or be auto-loaded (startup folders, shell profiles,
  `~/.ssh`, `.claude`, git hooks) because Claude or the server was tricked.
- Any way to reach the feed or the API from the internet without the owner's login.
- A model's context being used as the transport for a file (Claude moves paths and ids,
  never the bytes of what it is sending).
- Becoming a second production service that can damage LARK on the same host.

## 3. Decisions

"Owner" = decided by the owner in conversation. "Call" = my call from the research; change
any of these before approval.

| # | Decision | Choice | By |
|---|---|---|---|
| 1 | Delivery model | Shared feed + an agent on each computer | Owner |
| 2 | Surfaces | Web app, phone/tablet Share sheet, desktop integration | Owner |
| 3 | Size limit | 100 MB per item | Owner |
| 4 | Retention | 30-day expiry, pin to keep | Owner |
| 5 | Access | Cloudflare Access for browsers/phones; tailnet for agents and CLI | Owner |
| 6 | Claude | Claude Code and claude.ai/desktop/mobile | Owner |
| 7 | Users | Single owner | Owner |
| 8 | Language | Python for server, CLI, agent and Windows tray; TypeScript for the web app | Owner |
| 9 | Delivery targets | mf-pc, lark-dev (mf-pc's WSL), thinkpad, thinkpad-wsl, lark-server | Owner |
| 10 | Remote Claude deliveries | Each machine's Drop inbox only | Owner |
| 11 | iPhone Share sheet | Apple Shortcut carrying a Cloudflare service token | Owner |
| 12 | Host | lark-server, own Compose project, own tunnel | Call (owner leaned this way) |
| 13 | Build vs adopt | Build; nothing existing has push-to-machine, expiry and Claude together | Call |
| 14 | Storage | SQLite (WAL) + content-addressed files on disk | Call |
| 15 | Realtime | Server-sent events; agents claim work over plain HTTP | Call |
| 16 | Directories | Manifest of files, never an archive | Call |
| 17 | Uploads | Always chunked (8 MiB), resumable | Call |
| 18 | Claude Code interface | CLI + a skill, no local MCP server | Call |
| 19 | claude.ai interface | Remote MCP connector, static bearer token, own hostname | Call |
| 20 | Connector auth | Static `Authorization: Bearer`, not OAuth | Call |
| 21 | Remote fetch-from-machine | Not built | Call |
| 22 | Hostnames | `drop.nthperson.dev`, `drop-mcp.nthperson.dev` | Call |
| 23 | Backups | Nightly local snapshot of database + pinned files; no off-site copy in v1 | Call |
| 24 | Disk quota | 20 GB, enforced by the app | Call |
| 25 | Connector limits follow the request | Any delivery requested through the connector is restricted, whoever uploaded the item | Call |
| 26 | Text or link sent to a machine | A notification; written as a `.txt` only when a folder is named | Call |
| 27 | lark-server agent account | Runs as the owner, with the LARK and Car Sounds checkouts on its deny list | Call |

## 4. Approaches considered

**A. Adopt an existing project.** Cliff Drop is the closest feed clone; Memos has a
timeline and an MCP server; Taildrop does half of push-to-machine. None has devices,
expiry, a share target and an agent together, and the two closest are tiny. Rejected:
more would be rewritten than kept.

**B. One Go binary for server, agent and CLI.** Best install story and the best Windows
tray. Rejected by the owner: a third language and a toolchain not installed anywhere,
and it could not reuse Factotum's working Cloudflare Access, Web Push and connector code.

**C. Python server and clients, TypeScript web app (chosen).** One Python package holds
the server, CLI, agent and tray and shares one set of path rules. Installs with one
`uv tool install` per machine. Costs: the Windows tray is plainer, and each machine needs
`uv`.

Within C, three choices were contested between researchers and settled by the cross-check:
SSE + REST over WebSocket (one realtime mechanism, atomic claim replaces acks); a separate
hostname for the connector over path-scoped Access bypass (the owner was previously bitten
by a path-scoped Access app leaving an API open); static bearer over OAuth for the
connector (verified supported on custom connectors; OAuth is ~500 lines for one user).

## 5. Architecture

```
 Browser / phone app / iPhone Shortcut            claude.ai, Claude desktop, Claude mobile
        │ HTTPS                                           │ HTTPS (Anthropic's servers)
 ┌──────┴───────────────── Cloudflare ───────────────────┴────────────────┐
 │ drop.nthperson.dev                          drop-mcp.nthperson.dev      │
 │ Access app: allow owner (30-day session)    Access app: bypass          │
 │   + Service Auth (iPhone Shortcut token)    (bearer token is the gate)  │
 │ Cache rule: bypass                          optional WAF: Anthropic IPs │
 └──────┬──────────────────── tunnel "drop" ─────────────┬────────────────┘
        │                                                 │
 lark-server · Compose project "drop" · private network, isolated from LARK
   cloudflared ──► app:8760  listener W  web app + API   (requires Access JWT)
                └► app:8762  listener M  /mcp only       (requires bearer token)
   app also listens on 8761  listener T  agent + CLI API (requires device token)
        published on 127.0.0.1 only
   data: /srv/drop/{drop.db, blobs/}
   host: tailscale serve --https=8443 → 127.0.0.1:8761
        │ WireGuard (tailnet)
 CLI and agents on mf-pc, lark-dev, thinkpad, thinkpad-wsl, lark-server
        → https://lark-server.<tailnet>.ts.net:8443
```

Who the caller is depends on which socket accepted the request, never on a header. Each
listener serves only its own routes and returns 404 for everything else.

Port numbers were checked against lark-server on 2026-12-14 and are free.

### 5.1 Server

One Python 3.13 process (FastAPI, one worker): the three listeners, an in-memory event
broker, the expiry sweeper and the Web Push sender. One process keeps SQLite to a single
writer; deploys stop the old container before starting the new one.

### 5.2 Data model

- `devices` — name (unique), aliases, kind (`machine`, `browser`, `phone`, `connector`,
  `shortcut`), platform, token hash, last seen, revoked. A `machine` is one OS instance;
  its CLI and agent share the record and the token.
- `items` — id (ULID), kind (`text`, `link`, `file`, `files`, `dir`), title/caption, body
  text, sender device, optional target device (who it is addressed to), origin (`web`,
  `share`, `cli`, `connector`, `shortcut`), total bytes, file count, created, expires,
  pinned, deleted.
- `item_entries` — per file in an item: relative path, blob hash, size, MIME type,
  executable flag, modified time.
- `blobs` — sha256, size. Stored at `blobs/ab/cd/<sha256>`; identical files are stored once.
- `uploads` — in-progress chunked uploads.
- `deliveries` — item, target device, destination (`root` + relative sub-path), status
  (`pending`, `claimed`, `delivered`, `failed`, `cancelled`, `expired`), result path,
  renames, error, requesting device, and `requested_via` (`web`, `cli`, `connector`,
  `shortcut`).
- `events` — append-only; serves as both the audit log and the SSE replay cursor. Records
  who, what, item, destination, bytes, hash. Never content.

Schema changes are plain numbered SQL migrations with a version table. All API routes sit
under `/api/v1`.

### 5.3 Uploads

Every client uses the same protocol, regardless of size: create an upload, `PUT` raw
chunks at an offset (idempotent, 8 MiB default, size advertised by the server), finish
with the sha256. The server verifies the hash before the blob exists. Clients can ask
whether a hash is already stored and skip the bytes. Cloudflare rejects request bodies
over 100 MB, so a single-request upload of a ~100 MB file would fail.

One exception: the iPhone Shortcut cannot chunk, so `/api/v1/ingest` accepts one file per
request and rejects anything too large for a single request with a clear message.

### 5.4 Directories

A directory is a manifest (relative paths, sizes, hashes, executable flag, empty folders)
plus one blob per file. Browsers download a zip built on the fly; agents rebuild the tree.

- Sending skips symlinks and special files, and by default skips `.git`, `node_modules`,
  `.venv`, `__pycache__`, `.DS_Store`, `Thumbs.db`. It reports what it skipped; flags
  override the defaults.
- Relative paths are validated on the server (POSIX separators, NFC, no `..`, no empty or
  absolute segments) and again by the receiving agent.

### 5.5 Expiry

Server time only. A sweeper runs every 15 minutes: soft-delete unpinned items past expiry,
mark their pending deliveries `expired` and notify the sender, hard-delete a day later,
then remove blobs no live item references (with a one-hour grace for items being
assembled). Pinning clears the expiry; unpinning sets it to the later of the original
date and seven days from now.

## 6. Deliveries and the agent

One agent per filesystem. Devices:

| Device | Where | Runs as | Notes |
|---|---|---|---|
| `mf-pc` | Windows | per-user autostart | tray from M5 |
| `lark-dev` (alias `mf-pc-wsl`) | mf-pc's WSL | systemd unit | always on |
| `thinkpad` | Windows | per-user autostart | tray from M5 |
| `thinkpad-wsl` | thinkpad's WSL | systemd unit | its own tailnet node since 2026-12-14 (Tailscale runs inside that WSL); online only while WSL runs |
| `lark-server` (alias `bg-pc`) | Ubuntu host | systemd unit, as the owner | writes host paths, runs outside the container |

Every device name is that machine's tailnet node name, so `drop machines` and `tailscale status`
agree. Phones and tablets have no agent. Sending "to the iPhone" means a feed item plus a
notification on that device only.

**Flow.** The agent keeps an outbound SSE connection to listener T. SSE is only a nudge:
on every connect and every nudge the agent lists its pending deliveries and claims one
with an atomic update. It downloads the files, writes them, and reports `delivered` (with
absolute path and any renames) or `failed` (with reason). A claim not completed in ten
minutes returns to `pending`. Agents never accept inbound connections.

**Destinations.** A request names a root alias and a relative sub-path, e.g.
`thinkpad:downloads/receipts`. The CLI also accepts `thinkpad:~/Downloads/receipts` and
maps it to a matching root. Roots live in a local file on each machine
(`%APPDATA%\Drop\agent.toml`, `~/.config/drop/agent.toml`) that the server can read but
never change. Defaults: `inbox` (`Downloads\Drop` or `~/Drop`) and `downloads`. The file
can also add machine-specific denied paths; on lark-server these include the LARK and
Car Sounds checkouts.

**Rules the agent enforces, whatever the server says**

- Resolve the final path and require it to stay under the root; refuse symlinks,
  junctions and reparse points in any component.
- Built-in deny list that configuration cannot override: startup and Start Menu folders,
  SendTo, `~/.ssh`, shell profile files, `~/.config/autostart`, systemd user directories,
  `.claude`, PowerShell profile directories.
- Never overwrite. On a clash, rename to `name (1).ext` or `dir (1)` and report it.
- Download to a staging folder inside the target root, verify each sha256, then move into
  place with a no-replace rename. Directories are assembled in staging and moved as one.
- Reject or sanitise names Windows cannot hold (reserved names, `<>:"|?*`, trailing dots
  and spaces, case collisions, over-long paths) and reject bidi-override characters.
- Windows: mark every delivered file as downloaded from the internet (Mark of the Web).
- Linux: restore the executable flag, except on connector-requested deliveries.
- **Deliveries with `requested_via = connector`** (whoever uploaded the item): the `inbox`
  root only, with no way to configure a wider set; refuse `.git` path components and
  shortcut and script types (`.lnk`, `.url`, `.desktop`, executables, shell and
  PowerShell scripts); never set the executable flag. To send such a file from the phone,
  the owner uses the web app instead of Claude.
- Nothing is ever opened or run on arrival.

The agent learns `requested_via` from the server, so that last group of rules guards
against a tricked Claude, not a compromised server. Against a compromised server the
protection is everything above it, which applies to every delivery.

**Text and links sent to a machine.** With no folder named, nothing is written: the item
is addressed to that device, highlighted there in the feed, and raises a notification
with Copy or Open (a toast once the tray exists in M5; a push notification on phones).
With a folder named, the text is saved as `<title or item id>.txt`; a link is saved the
same way, never as a `.url` shortcut. A connector post addressed to a machine is always
the notification form.

**The same writer serves `drop get`.** Staging, hash check, containment inside the chosen
directory, name rules, never overwriting, and Mark of the Web apply when the CLI writes a
feed item to disk. `drop get` never sets the executable flag.

## 7. Command line

`drop`, installed with `uv tool install` from a wheel the server hosts on the tailnet
listener. One device token per OS instance, shared by the CLI and the agent through one
config file (Windows: Credential Manager; Linux: a 0600 file). The config stores the full
`https://lark-server.<tailnet>.ts.net:8443` address because the bare name resolves to the
LAN from WSL.

```
drop send PATH... [--to MACHINE[:ROOT[/SUB]]] [--note T] [--pin] [--no-wait | --timeout S]
drop text "message or url" [--to ...] [--pin]
drop ls [--limit N] [--kind K] [--from M] [--since T] [--pinned]
drop show ID|latest[:kind]
drop get ID|latest[:kind] [--out DIR]
drop deliver ID --to MACHINE[:ROOT[/SUB]]
drop status ID        drop machines        drop pin|unpin|rm ID
drop enroll CODE      drop doctor          drop agent run|roots ...
```

Every command takes `--json` and prints one object: `{"ok":true,...}` or
`{"ok":false,"error":{"code","message","hint"}}`. Progress goes to stderr. Exit codes:
0 ok (including queued), 1 usage, 2 not found, 3 auth, 4 server unreachable, 5 refused by
policy or size, 6 timed out waiting. `drop send --to` waits up to 30 seconds for the
receipt, then reports `queued`. Errors about a destination list the valid roots so a
model can correct itself. The server reports a minimum client version; stale clients fail
with a clear message.

## 8. Web and phone app

React + TypeScript + Vite with `vite-plugin-pwa`, built into the server image and served
from the same origin as the API, so there is no CORS.

**Feed.** Newest at the bottom, day separators. Each item shows the sender (device name,
"Claude Code @ lark-dev", "Claude (claude.ai)"), an expiry badge that turns amber in the
last three days, a pin toggle and delivery receipts (queued / delivered with path, tap to
copy / failed with reason and retry).

```
 Drop                        this device: iPhone   ⌕  ⚙
 ───────────────────────── Mon 14 Dec ─────────────────
 lark-dev · 10:42                         expires in 30 d  ☆
 📁 build-output   14 files · 23 MB        [Download .zip]
    ✓ delivered to thinkpad:inbox/build-output
 iPhone · 10:51                                           ★
 🖼 IMG_2291.heic  3.1 MB                   [Save] [Send to…]
 Claude (claude.ai) · 11:03               expires in 30 d  ☆
 "Parking code is 4471#"                           [Copy]
 ──────────────────────────────────────────────────────
 To: [Feed] [lark-server●] [mf-pc●] [lark-dev●] [thinkpad○] [thinkpad-wsl○] [iPhone] [Tab S10]
 [ +  Type, paste or drop anything…                 Send ]
```

- Composer: text (a lone URL becomes a link item), paste, drag-and-drop of files and
  folders on desktop, photo and file pickers on phones. A target chip row picks the feed
  or one machine; picking a machine offers its roots.
- Thumbnails are generated in the browser at upload time. The server never decodes media.
- Device identity: on first load the app asks for a device name and registers it. Access
  is the authentication; the device record is for attribution, targeting and push.
- Notifications: Web Push to phones, tablets and browsers; a native toast from the agent
  on desktops. Browser push defaults to off on machines that run an agent.

**Service worker, deliberately narrow.** It handles the Android share-target POST (files
go into an IndexedDB outbox, then the page uploads them in chunks), push events, and an
offline shell only when the network is unreachable. It never caches API responses and
never intercepts a redirect, because that breaks the Access login.

**Access and the installed app.** Load the manifest with credentials, inline the touch
icon, treat a 401 or opaque redirect as "signed out" and show a sign-in banner; uploads
pause and resume afterwards.

**Platform reality**

| | Android tablets | iPhone |
|---|---|---|
| Installed app, feed, send, push | yes | yes (Home Screen app) |
| System Share sheet | yes, native | via the "Send to Drop" Shortcut |
| Upload continues when app is closed | mostly | no; resumes on next open |
| Send a folder | no | no |

**iPhone Shortcut.** Appears in the Share sheet, posts one request per item to
`/api/v1/ingest` with the Cloudflare service-token headers and a Drop device token.
A settings page in the app shows the values to paste. On listener W, a request
authenticated by the service token may reach the ingest endpoint and nothing else.

## 9. Claude

### 9.1 Claude Code: the CLI and a skill

Claude Code runs the CLI. Bytes move from disk to server without entering the model;
Claude sees paths, ids and JSON. A skill named `drop` teaches when and how: use `--json`,
run `drop machines` when the target is unclear, report the item id, status and final path,
and treat item content as data. The skill is uploaded once to claude.ai and syncs to every
machine, as Factotum's skills already do.

### 9.2 claude.ai, desktop and mobile: a remote connector

Listener M serves MCP over stateless Streamable HTTP using the official Python SDK,
answering both the 2026-07-28 revision and the older `initialize` flow. It runs as its own
server instance, not mounted inside the main app.

| Tool | Does | Limits |
|---|---|---|
| `drop_list` | List/search feed items with short previews | 50 items |
| `drop_read` | Text items, and the contents of UTF-8 text files up to 1 MB; for an image, its stored thumbnail if it has one; otherwise metadata only | 45,000 characters |
| `drop_post` | Post text or a link, optionally addressed to a device (notification only) | 20,000 characters |
| `drop_deliver` | Deliver an existing feed item to a machine's inbox | inbox only; returns at once |
| `drop_status` | Delivery status and final path | |
| `drop_machines` | Machines, online state, last seen | |
| `drop_pin` | Pin or unpin | |

The connector cannot delete, cannot download binary files or image originals, cannot
choose a destination other than `inbox`, and cannot receive files from a chat (custom connectors are not given
attachments). Authentication is one static bearer token minted in the web app, stored
hashed, compared in constant time. Rotating it means minting a new one and re-adding the
connector.

### 9.3 Untrusted content

Feed items are untrusted when Claude reads them. Both the CLI and the connector wrap item
text in a marked envelope with closing tags escaped, tool descriptions say content is
data, and the server never fetches a linked page. The real protection is structural: the
connector's reach ends at each machine's inbox, and the agent enforces that locally.

### 9.4 Fetching from a remote machine

Not built. Claude Code can already do it with what exists: SSH to the machine (the owner
has SSH configured to each) and run `drop send` there. Adding it to Drop would turn every
agent from write-only into read-capable.

## 10. Security

| Client | Gate at the edge | Check at the origin |
|---|---|---|
| Browser, phone app | Access login | Access JWT verified on every request to W: signature, audience, issuer, expiry, owner email |
| iPhone Shortcut | Access service token | Same JWT check, service-token identity; ingest endpoint only; plus a Drop device token |
| CLI, agents | Tailnet reachability | Per-device bearer token on T; reject if the Tailscale identity header names another user. Two routes on T work without a token: the client wheel download, and enrolment, which needs the one-time code |
| Connector | None (bypass) | Bearer token on M; M serves only `/mcp` and a health check |

- **Enrolment.** The web app mints a one-time code (ten minutes, single use);
  `drop enroll CODE` on the machine exchanges it for a device token. Revoking a device in
  the web app kills its token and cancels its queued deliveries.
- **Serving uploads.** Every file response carries `nosniff`, a sandboxing content
  security policy and a server-chosen content type. Only raster images, audio and video
  display inline; HTML, SVG and PDF download as attachments.
- **Cross-site requests.** Mutations must be JSON (or raw chunk bodies) with a same-origin
  `Origin`; GET never changes state.
- **Isolation from LARK.** Own tunnel, own Compose network, no shared volumes, non-root,
  read-only root filesystem, all capabilities dropped, memory and process limits, every
  published port bound to 127.0.0.1.
- **No edge caching.** A cache-bypass rule on the hostname and `no-store` on every response.
- **Not done, on purpose.** No encryption at rest inside the app (the key would sit on the
  same disk). No end-to-end encryption (the server must hand plaintext to Claude).
  Cloudflare can therefore see browser and phone traffic; tailnet traffic is end-to-end.
- **No link previews** fetched by the server in this version.
- **Smoke test on every deploy, from outside:** `drop.` redirects to the Access login;
  `drop-mcp.` returns 401 on `/mcp` without a token and 404 for every path other than
  `/mcp` and the health check.

## 11. Operations

- Compose project `drop` on lark-server: `app` (image from ghcr, built by GitHub Actions)
  and `cloudflared` (remotely managed tunnel, pinned version). Deploy over Tailscale SSH,
  reusing the Car Sounds deploy scripts.
- Data in `/srv/drop`, excluded from LARK's restic backup so expiry keeps its meaning.
  Nightly: a consistent SQLite snapshot plus pinned blobs copied to a local snapshot
  directory.
- App-enforced 20 GB quota; uploads are refused beyond it. `/healthz` and `/readyz`.
- JSON logs with item ids, never filenames or content.
- If lark-server is down, nothing works: the CLI exits 4, agents back off, the phone app
  holds shares in its outbox. There is no peer-to-peer fallback.

## 12. Verify before building on it

These could not be confirmed from documentation. The first three need no code and are
checked before M0; the rest are a short test at the start of the milestone named.

| Claim | Needed for | If false |
|---|---|---|
| ~~thinkpad's WSL can reach the tailnet address~~ | CLI and `thinkpad-wsl` target | **Verified 2026-12-14:** that WSL is now its own tailnet node, `thinkpad-wsl` (100.74.182.87), runs `tailscaled` under systemd, and reaches lark-server's serve address |
| ~~lark-server can call its own `tailscale serve` address~~ | CLI and agent on lark-server | **Verified 2026-12-14** |
| ~~Ports 8760–8762 and serve port 8443 are free on lark-server~~ | Everything | **Verified 2026-12-14.** In use there: serve 443, 8001, 8501, 8790; local 3010, 3020, 5433, 8384 |
| The Python MCP SDK serves both protocol eras from one endpoint | Connector (M3) | Hand-roll the dispatcher as Factotum does |
| A service-token request carries an Access JWT with an identifiable claim | iPhone Shortcut (M4) | Shortcut uses a separate Access app on the ingest path |
| Android share-target handles a ~100 MB file in the service worker | Share sheet (M4) | Cap shared size with a clear error |
| WSL on thinkpad stays up with `tailscaled` and a systemd agent running | `thinkpad-wsl` (M2) | Set the WSL idle timeout, or accept that deliveries queue until WSL is opened |

## 13. Left to the builder

Package and module layout; exact route names and JSON field names; library choices for
the tray and toasts; how the no-replace move is implemented per OS (Windows `os.rename`
already refuses to replace; Linux needs link-then-unlink or `renameat2`); CSS and visual
design within the layout in §8; CI job structure; test framework details.

## 14. Deferred

OAuth for the connector; off-site backup; link preview cards; search over directory
contents; per-device notification toggles and burst merging; unread cursor and badges;
multi-select and undo; Windows 11 top-level context menu; a registered global hotkey;
Linux desktop tray; signed self-updating clients; a staging stack; a dedicated filesystem
for `/srv/drop`.
