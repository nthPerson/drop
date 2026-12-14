# Cross-check of the seven Drop research reports

## 1. Contradictions

| # | Topic | Disagreement | Resolution |
|---|---|---|---|
| C1 | Client language | Architecture uses Python for everything. Agent uses one Go binary. Claude allows "uv or single binary". | **Python** for the server, CLI and agent, sharing one package of models and path rules. The owner has no Go toolchain (`which go` finds nothing), and maintenance is solo. Architecture cited `factotum/tray.py` as the Windows tray to reuse, but that file is a server-side staging "tray" (read it). No Python Windows tray exists locally to reuse. Go remains owner question Q3. |
| C2 | Agent transport | Agent proposes a WebSocket protocol (offer/ack/progress). Architecture and hosting propose SSE nudges plus REST claim/complete/fail. | **SSE plus REST.** One realtime mechanism for browsers and agents. The atomic claim makes the WebSocket's ack step redundant. |
| C3 | Directories | Claude says "directories are archived by the CLI". Security sets compression-ratio and nested-archive limits. All others use a manifest plus per-file blobs. | **Manifest.** Delete the archive language and the compression limits. |
| C4 | Symlinks and exec bit | Architecture stores symlinks and recreates them on Linux, and keeps the exec bit. Agent and security drop symlinks and never set +x. | **Skip symlinks with a warning.** Record `mode_exec`. Apply it only on Linux targets, and only for items that did not come from the connector. |
| C5 | `.git` | Features asks whether to exclude `.git` when sending. Agent and security deny any `.git` component when receiving. Together, a project folder sent from the CLI fails. | **Exclude `.git` by default on send.** The agent refuses `.git` only for items from the connector. |
| C6 | Connector auth | Architecture and claude pick a static bearer header. Security picks OAuth with CIMD. Hosting picks Factotum-style OAuth with `/oauth/register` bypassed. | **Static `Authorization: Bearer`.** Verified available on custom connectors on all plans (claim L3). Security's objections (long-lived, no per-client revoke) carry little weight for one owner: revoking means rotating the server-side hash and re-adding the connector. Hosting's DCR path contradicts the spec, which deprecates DCR. Defer OAuth. |
| C7 | How `/mcp` gets past Access | Claude: a path app with Bypass and an IP include. Hosting: a path app with Bypass/Everyone plus tunnel path rules and normalization. Security: a separate hostname and listener. | **Separate hostname `drop-mcp.<domain>`** on its own listener that serves only `/mcp` and `/healthz`. Its Access app uses Bypass/Everyone, which Factotum proves works (`factotum/docs/SETUP.md` §14). The bearer token is the gate. An IP allowlist for Anthropic's ranges is optional hardening, done as a WAF custom rule. Bypass with an IP include is unverified (L10). This leaves no path matching anywhere, and the PWA hostname has no bypass at all. |
| C8 | Connector capabilities | Security says the connector can "post files ≤25 MB" and read "≤10 MB per call". | **Wrong.** Custom connectors receive no file bytes (L5), and Claude Code truncates tool output at 50k characters. Use claude's caps: text ≤20k characters, reads ≤45k characters. |
| C9 | Thumbnails | Features and mobile want server-side thumbnails, including HEIC. Security wants no server-side media parsing. | **Generate thumbnails on the client.** iOS Safari can render HEIC into a canvas. Items from the CLI get no thumbnail; the web shows jpg/png/webp originals inline under a size cap. |
| C10 | Ports and tailnet URL | Claude uses `http://lark-server:<port>` over plain HTTP. Architecture uses one listener. Hosting uses 8760 public, 8761 tailnet, and serve on :8443. | **Hosting's layout, plus M on 8762.** Claude's form is wrong: from lark-dev, `lark-server` resolves to a LAN IPv6 address via `attlocal.net` (`getent`, checked), and plain HTTP skips serve's TLS and identity headers. Always use `https://lark-server.<tailnet>.ts.net:8443`. |
| C11 | Where the CLI token lives | Security: the CLI talks to the local agent, which holds the token. Others: the CLI calls the server directly. | **The CLI calls the server directly.** Use one device token per OS instance, shared by the agent and CLI through one config file. WSL clients with no agent still need the CLI. |
| C12 | Where enrolment happens | Architecture: `POST devices` requires an Access identity. Agent and security: a one-time code. | **The code is minted on W (Access-authenticated) and redeemed on T.** |
| C13 | Chunk size | 16 MiB (architecture) vs 8 MiB (hosting, mobile). Mobile also suggests tus-js-client. | **Server advertises the chunk size, default 8 MiB.** Use the custom raw-PUT protocol, not tus. |
| C14 | Pending deliveries vs expiry | Agent: items with pending deliveries never expire. Features and architecture: they become "expired undelivered" and the sender is notified. | **Features and architecture win.** It is simpler and bounds disk use. |
| C15 | Backups | Architecture: all blobs go into the existing restic scope. Security: exclude blobs. Hosting: a separate repo with the DB plus pinned blobs. | **Hosting's design**, subject to owner question Q6. |
| C16 | Overwrite | Agent: per-root overwrite with `.drop-trash`. Security: never overwrite. | **Never overwrite in v1.** Conflicts are renamed. |
| C17 | iOS Shortcut auth | Mobile: a path app on `/api/ingest/*`. Hosting: a Service Auth policy on the main app. Security: no path apps. | **Add a Service Auth policy on the main app**, and have the app allow only ingest endpoints when the JWT is a service-token one. Caveat: W's check of email = owner must also accept the service-token JWT's identity claim, and that claim is unverified (L11). |
| C18 | Front end | Mobile: React. Architecture: vanilla or Preact. | **React + Vite + vite-plugin-pwa**, following the Car Sounds precedent. |
| C19 | Delivery states | Agent has 9 states. Architecture has 6. | **Architecture's six:** pending, claimed, delivered, failed, cancelled, expired. |

## 2. Load-bearing claims

| # | Claim | Result |
|---|---|---|
| L1 | Request bodies are capped at 100 MB on Free/Pro for proxied traffic, returning 413 | **Verified** (error-413 page). The Workers limits page that several reports cite applies only to Workers. |
| L2 | Proxy read timeout is 125 s | **Verified** (error-524 page). |
| L3 | Custom connectors support `static_headers` on Free through Enterprise. Headers can't be edited after adding. `authorization`/`x-api-key` are standard; custom names need Anthropic approval; max 4 headers. | **Verified** (authentication.md, add-unlisted.md). This also means `CF-Access-Client-*` service-token headers are not usable from the connector. |
| L4 | Anthropic's outbound ranges are 160.79.104.0/21 and 153.61.208.0/20, shared by all customers | **Verified** (platform.claude.com/docs/en/api/ip-addresses). |
| L5 | File transfer needs a directory listing; a connector added by URL silently gets no files | **Verified** (files.md). |
| L6 | MCP 2026-07-28: no `initialize`, `server/discover` is a MUST, no sessions, `Mcp-Method`/`Mcp-Name` headers, `resultType`, `ttlMs`/`cacheScope` | **Verified** (spec changelog). Which Claude surfaces speak it today could not be verified: the blog only says "rolling out". |
| L7 | Python `mcp` 2.3.0 (2026-10-02) supports 2026-07-28 and still answers `initialize` | **Partly verified.** files.md tested 2.3.0 against 2026-07-28. Dual-era serving is implied by py.sdk `/v2/protocol-versions/` but not stated. files.md troubleshooting also warns that a mounted app fails with "Task group is not initialized", which is a reason to run M as its own `uvicorn.Server` rather than mount it in FastAPI. |
| L8 | iOS has no Web Share Target | **Verified.** WebKit 194593 is NEW, last comment 2026-12-04. |
| L9 | `tailscale serve` adds `Tailscale-User-Login`, strips spoofed copies, and adds nothing for tagged nodes | **Verified** (kb/1312). HTTPS on non-443 ports works: verified locally, since lark-dev already serves :3010, :8001 and :9999. Whether serve sends `X-Forwarded-For` is undocumented. All nodes are owned by the user and none is tagged (`tailscale status`). |
| L10 | Access Bypass can include IP ranges | **Could not verify.** The docs only ban identity selectors. Bypass requests are not logged (verified). |
| L11 | Service-token requests carry `Cf-Access-Jwt-Assertion` with a `common_name` claim | **Could not verify.** |
| L12 | iOS Web Push works from a Home Screen app behind Access | **Verified locally.** Factotum does this on the iPhone (`docs/conventions/notifications.md`). |

## 3. Gaps

- **Name resolution from WSL.** Bare `lark-server` resolves to the LAN. The CLI config must store the full ts.net URL, and `drop doctor` must check it.
- **thinkpad's WSL has no tailnet node.** It depends on the Windows Tailscale client plus mirrored networking or DNS. Test this at M1 before promising "Claude on thinkpad".
- **lark-server reaching its own serve URL.** The CLI on lark-server calls its own serve address; test this or let it use 127.0.0.1:8761.
- **Port collisions on lark-server.** Its existing `tailscale serve` and compose ports were not checked. Inventory them first.
- **Bootstrap order.** Tunnel and Access apps, then `CF_ACCESS_AUD`, then the owner email in config, then the first browser login names its device, then enrolment codes, then the connector token is minted in the UI. Nobody wrote this sequence.
- **Upgrades.** Use a `/api/v1` prefix and a schema-version table with plain SQL migrations. Agents send their version, and the server returns `min_client_version` so stale clients fail clearly. Clients update with `uv tool upgrade` from a wheel the server hosts, because the repo is private.
- **Time.** Expiry and receipts use server time only, never agent clocks. WSL clocks drift after sleep.
- **lark-server down.** The CLI exits 4. Agents back off. The PWA outbox in IndexedDB holds shares. No peer-to-peer fallback, and the docs should say so.
- **Duplicate notifications.** A desktop with both a browser push subscription and an agent toast notifies twice. Default browser push to off on devices that run an agent.
- **Tool overlap.** Claude Code sees both the connector tools and the CLI. The skill must say the CLI wins whenever a local path is involved.
- **Testing.** Path-rule tests on a `windows-latest` CI runner, an end-to-end test of compose plus CLI plus agent in CI, Playwright for the PWA, and a manual checklist on iPhone and Tab S10.
- **Naming.** `drop` is a generic name (no collision found locally). Publish the package under a unique name with a `drop` entry point, and name the skill `drop`.
- **Connector token rotation runbook.**

## 4. Overbuild (cut or defer)

- **Cut:** remote pull (`drop_request_pull`, share roots, approval tap); the OAuth server; the signed ed25519 self-update pipeline; per-root `overwrite`, `max_bytes`, `allow_dotfiles` and `.drop-trash`; the WebSocket protocol; per-connector daily byte caps and token buckets (a simple size cap is enough); node-bound tokens.
- **Defer:**
  - Hosting: the dedicated loop-mounted filesystem (an app quota is enough), the separate B2 bucket, healthchecks.io and a staging stack.
  - UI: the audit UI page (keep the events table), read cursor and badging, multi-select, the Undo toast, link cards, code-snippet language tags, search over manifest paths, per-device notification toggles and burst merging.
  - Windows: the modern context menu, `RegisterHotKey`, Linux desktop extras.
  - Phone: the iOS Shortcut (until M4).

## 5. Resolved design

| Decision | Choice | Reason |
|---|---|---|
| Host | lark-server, compose project `drop` (app + cloudflared, own tunnel) | Always on, matches the existing pattern |
| Server | Python 3.13 FastAPI, one process, SQLite WAL, content-addressed blobs on disk | One writer, simple |
| Listeners | W 8760 (Access JWT), T 8761 (127.0.0.1 → `tailscale serve` :8443, device token + owner check), M 8762 (`drop-mcp` host, bearer) | Caller origin is fixed by the socket |
| Front end | React + Vite PWA, same origin | Car Sounds precedent |
| Uploads | Raw-PUT chunks, default 8 MiB, sha256 at finish | Stays under the 413 limit; resumable |
| Directories | Manifest + per-file blobs, no symlinks, zip streamed for browsers | Safe; agent rebuilds the tree |
| Realtime | SSE with 20 s ping; agents claim over REST | One mechanism |
| CLI and agent | Python package, `uv tool install`; one device token per OS instance | One language |
| Devices | mf-pc (Windows), lark-dev (WSL), thinkpad, lark-server (alias bg-pc) | Tailnet names |
| Agent policy | Local TOML roots; `inbox` is the only `remote_ok` root; deny list; rename on conflict; Mark-of-the-Web; never execute | Server compromise can't widen it |
| Claude Code | CLI with `--json` plus the `drop` skill | Bytes never enter the model |
| claude.ai | Remote MCP via SDK 2.3.0 low-level `Server`, both protocol eras, static bearer; tools: list, read, post text, deliver (to inbox), status, machines, pin | Verified working path |
| Thumbnails | Made on the client | No server-side media parsing |
| Expiry | 30 days, pin exempts, sweeper every 15 min, pending deliveries expire | Spec |
| Backup | sqlite `.backup` + pinned blobs | Expiry keeps its meaning |

Milestones:

| Milestone | Scope | What it gives the owner |
|---|---|---|
| **M0** | Server, W listener, tunnel, Access, web feed (text, files, folders via desktop browser), chunked upload, pin and expiry | A browser and phone feed |
| **M1** | T listener, enrolment, CLI (`send/text/ls/get/machines/doctor`), skill | Claude Code moves items through the feed |
| **M2** | Linux agent on lark-server and lark-dev, deliveries, receipts | "Send to lark-server:~/x" |
| **M3** | M listener and connector | claude.ai and mobile Claude can use Drop |
| **M4** | PWA install, Web Push, Android share target, iOS Shortcut | Phone share sheet and notifications |
| **M5** | Windows agent: tray, toasts, Send-to shortcuts, `dropw clip` | Desktop integration |
| **M6** | Search, filters, expiry badges, zip polish | Polish |

## 6. Owner questions

1. **What should "mf-pc" and "thinkpad" mean as delivery targets?** Is the Windows side its own target, separate from WSL (lark-dev)? Do you need a thinkpad-WSL target, which means keeping WSL running there?
2. **Should Claude on claude.ai or mobile deliver only into each machine's Drop inbox (recommended), or into any folder you allow?**
3. **Python everywhere (recommended), or Go for the Windows tray and agent?** Go gives a better single-exe tray, but adds a third language and toolchain.
4. **Should Claude ever be able to fetch files from a machine (remote pull)?** The recommendation is not now.
5. **Is a Cloudflare service token stored in an iPhone Shortcut (synced through iCloud) acceptable?** The alternative is a Shortcut that only works while Tailscale is connected.
6. **Should pinned items and the database be backed up off-site (B2)?** If so, that data persists after deletion for the length of the retention window.

## Sources

- https://developers.cloudflare.com/support/troubleshooting/http-status-codes/4xx-client-error/error-413/
- https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-5xx-errors/error-524/
- https://developers.cloudflare.com/workers/platform/limits/
- https://developers.cloudflare.com/cloudflare-one/access-controls/policies/
- https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/validating-json/ (service-token claims: unverified)
- https://claude.com/docs/connectors/building/authentication.md
- https://claude.com/docs/connectors/custom/add-unlisted.md
- https://claude.com/docs/connectors/building/files.md
- https://claude.com/blog/bringing-mcp-2026-07-28-to-claude
- https://platform.claude.com/docs/en/api/ip-addresses
- https://modelcontextprotocol.io/specification/2026-07-28/changelog
- https://pypi.org/project/mcp/
- https://py.sdk.modelcontextprotocol.io/v2/protocol-versions/ (dual-era serving implied only)
- https://bugs.webkit.org/show_bug.cgi?id=194593
- https://tailscale.com/kb/1312/serve
- Python `os.rename` on Windows raising `FileExistsError`: from memory, unverified
- Local files:
  - `/home/robert/factotum/docs/SETUP.md` (§14 and §16)
  - `/home/robert/factotum/docs/conventions/notifications.md`
  - `/home/robert/factotum/factotum/tray.py`
  - `/home/robert/tailscale_serve_config.txt`
  - `/home/robert/LARK/docker-compose.yml`
  - `/home/robert/Car-Sounds/server/docker-compose*.yml`
  - `/etc/resolv.conf`, `/etc/wsl.conf`, `.wslconfig`
- Local commands: `tailscale status`, `getent hosts`