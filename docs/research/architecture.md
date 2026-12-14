## Recommendation

**Stack: Python 3.13 + FastAPI for the server, agent and CLI, all in one package. The PWA is TypeScript + Vite (no framework, or Preact). SQLite in WAL mode. Blobs live on local disk. It runs as Docker Compose (api + cloudflared) on lark-server, and the tailnet reaches it through `tailscale serve`.**

**Server process.** There is one uvicorn worker and one asyncio process. It holds the REST API, the SSE broker (in-memory pub/sub), the expiry sweeper (a background task), the Web Push sender, and the official MCP Python SDK (v2) mounted at `/mcp`. It uses Streamable HTTP with `stateless_http=True, json_response=True`. A single process keeps SQLite to one writer and makes the pub/sub trivial.

**Data model (SQLite, WAL, `synchronous=NORMAL`, `foreign_keys=ON`):**
- `devices(id, name UNIQUE, kind[agent|cli|browser|phone|claude], platform, token_hash, default_dest, created_at, last_seen_at, revoked_at)`
- `items(id ULID, kind[text|link|file|files|dir], title, body_text, url, sender_device_id, target_device_id NULL, origin[web|share|cli|mcp|agent], total_bytes, file_count, created_at, expires_at NULL, pinned_at NULL, deleted_at NULL)`. Pinning sets `expires_at=NULL`. Unpinning sets `expires_at=max(created+30d, now+7d)`.
- `item_entries(item_id, idx, rel_path, type[file|dir|symlink], blob_sha256, size, mime, mode_exec BOOL, mtime, link_target)`
- `blobs(sha256 PK, size, created_at)`. The path is derived: `blobs/ab/cd/<sha256>`.
- `uploads(id, device_id, size, received, created_at)`. Each upload is a temp file under `blobs/tmp/`.
- `deliveries(id, item_id, target_device_id, dest_spec TEXT, status[pending|claimed|delivered|failed|cancelled|expired], attempts, claimed_at, finished_at, result_path, error, requested_by_device_id)`
- `events(seq INTEGER PK AUTOINCREMENT, at, type, item_id, delivery_id, device_id, detail JSON)`. This one table is both the **audit log** and the **SSE replay cursor**. Events are pruned after 1 year.

**Blob storage.** Blobs are content-addressed by SHA-256, which gives dedupe across items for free. Writes go into `blobs/tmp/` on the same filesystem: stream to disk while hashing, `fsync`, then `os.replace` into the final path, which is atomic. If the blob already exists, the temp file is discarded. Blobs are never modified.

**Uploads.** Every client uses one chunked protocol regardless of size. There is no single-request upload path for files.
`POST /api/uploads {size}` → `{id, chunk_size: 16 MiB}`. Then `PUT /api/uploads/{id}?offset=N` with a raw body, which is idempotent. Then `POST /api/uploads/{id}/finish {sha256}`: the server verifies the hash and returns the blob. `HEAD /api/blobs/{sha256}` lets the CLI or agent skip bytes the server already has. There is a server-side cap of 100 MB per item and a disk quota, e.g. 20 GB, past which uploads are refused.

**Directories** are stored as a **manifest, not an archive**. Each file is its own blob, plus `item_entries` rows. This gives per-file dedupe and resume, single-file preview in the web app, and a browser "Download as zip" that streams from `GET /api/items/{id}/zip` (stdlib `zipfile` writes to unseekable streams).
- Rules the server enforces on `rel_path`: POSIX separators, NFC-normalised, relative, no `..`, no empty segment, no NUL, no backslash.
- Only the POSIX exec bit is kept.
- Symlinks are recorded as entries. The agent recreates them only on Linux, and only when relative and inside the tree. Otherwise it skips them and reports why.
- The Windows agent sanitises names it cannot write: reserved names (CON, NUL…), `<>:"|?*`, trailing dot or space, case collisions, and long paths. It returns the renames in its delivery result.

**HTTP API (`/api`, JSON):**
- Status and devices: `GET health`, `GET me`. `GET/POST/PATCH/DELETE devices`; `POST devices` mints a token once and requires an Access identity.
- Uploads and blobs: `uploads…` as above, `HEAD blobs/{sha}`.
- Items: `GET items?before=&limit=`, `POST items {kind, text|url|entries[], target?, dest?}`, `GET items/{id}`, `GET items/{id}/files/{idx}` (with Range support), `GET items/{id}/zip`, `PUT/DELETE items/{id}/pin`, `DELETE items/{id}`.
- Deliveries: `POST items/{id}/deliveries {target, dest}`, `GET deliveries?mine&status=pending`, `POST deliveries/{id}/claim|complete|fail`.
- Events and push: `GET events` (SSE, honours `Last-Event-ID`/`?since=`), `POST push/subscriptions`.
- Audit: `GET audit`.
- Outside `/api`: `POST /share` (the PWA share target fallback, see Risks) and `/mcp`.

Downloads are always item-scoped, so expiry and deletion are enforced. There is no bare blob GET.

**Real-time.** SSE carries everything.
- The browser gets the feed stream. Each agent gets a stream filtered to its own device's deliveries.
- The server sends a `: ping` comment every 20 s, plus `Cache-Control: no-cache` and `X-Accel-Buffering: no`.
- SSE is only a nudge. On every (re)connect, agents read `GET deliveries?status=pending` and claim deliveries atomically (`UPDATE … WHERE status='pending'`). A stale claim older than 10 minutes reverts to pending.
- Phones get Web Push when the app is closed. That design belongs to the PWA area; the server stores the subscriptions and sends the pushes.

**Expiry sweeper.** It runs every 15 min:
1. Soft-delete unpinned items past `expires_at`.
2. Set their pending deliveries to `expired`.
3. Hard-delete items soft-deleted more than 24 h ago.
4. GC blobs referenced by no live entry, with a 1 h grace period after creation to avoid racing an item being assembled.
5. Delete uploads older than 24 h.
6. Prune old events.

**Deploy on lark-server.**
- `docker-compose.yml` follows the Car Sounds pattern: `name: drop`, `api` from a ghcr image built by GitHub Actions, and `cloudflared` reaching `api:8000` on the compose network. There is no postgres.
- One bind-mounted data **directory** (not a file) `/srv/drop/{drop.db,blobs/}`, inside the existing restic→B2 backup scope. The DB is backed up with `sqlite3 .backup` before restic runs.
- The api publishes `127.0.0.1:<port>:8000` only. On the host, `tailscale serve --bg --https=<port> http://127.0.0.1:<port>` gives agents and CLI `https://lark-server.<tailnet>.ts.net:<port>` with a real certificate. The port is a free one such as 8760.

**Repo layout:**
- `drop/` Python package:
  - `common/` (pydantic models, path rules, chunked-upload client)
  - `server/` (`app.py`, `db.py`, `migrations/*.sql`, `blobs.py`, `events.py`, `sweeper.py`, `mcp.py`, `push.py`)
  - `agent/`
  - `cli/`
- `pyproject.toml` with extras `drop[server]` (fastapi, uvicorn, mcp, pywebpush) and `drop[tray]` (Windows tray and notifications). The base install (httpx, platformdirs) is the CLI and agent.
- `web/`: Vite TS PWA (pnpm), built into the image and served statically by FastAPI.
- `deploy/`: Dockerfile, compose files, cloudflared example, Linux agent systemd unit, Windows install script.
- `tests/`.
- The CLI and agent are installed with `uv tool install git+https://github.com/<owner>/drop` on Windows, WSL and Ubuntu.

## Decisions

- **Language** → Python everywhere except the PWA.
  - Rejected Go single binary: it has the best distribution story and a Tier 1 MCP SDK, but it would be a third language for a solo maintainer, and the PWA is TypeScript anyway.
  - Rejected all-TypeScript/Node: shared types are nice, but Node on Windows plus a Node tray/notification stack is a heavier install than `uv tool install`. Python also lets the owner lift Factotum's proven MCP/OAuth/Access-JWT code.
- **MCP** → the official Python SDK v2 (Tier 1; Streamable HTTP; resource-server `TokenVerifier`; RFC 9728 metadata generated automatically).
  - Rejected hand-rolling JSON-RPC as Factotum did: the 2026-07-28 spec moved to stateless transport, and tracking that is the SDK's job.
  - Factotum's `oauth.py` stays the fallback if OAuth is needed.
- **claude.ai auth** → a static `Authorization: Bearer` header. Claude now supports `static_headers` on custom connectors on all plans, for claude.ai, Desktop and mobile. This avoids running an OAuth authorization server.
  - Rejected OAuth with CIMD/DCR as first choice: it is far more code for one user. Keep it as plan B. The security area owns the final call.
- **Database** → SQLite (WAL).
  - Rejected Postgres: an extra container, its own backups, and no concurrency need at one user.
- **Real-time** → SSE with 20 s heartbeats.
  - Rejected WebSocket: bidirectional is not needed, and it means more code and reconnect logic.
  - Rejected long-poll alone: worse latency and more requests. It is kept only as the agent's fallback, `GET deliveries?wait=25`.
- **Directories** → manifest of content-addressed files.
  - Rejected tar/zip archive: no dedupe or resume, opaque in the UI, and it bakes in symlink and traversal hazards.
- **Uploads** → always 16 MiB chunks.
  - Rejected a single multipart POST: Cloudflare Free/Pro caps the request body at exactly 100 MB, and a ~99 MB file plus multipart overhead returns 413.
  - Rejected tus: too heavy for this.
- **Deployment** → Docker Compose plus CI to ghcr, like LARK and Car Sounds.
  - Rejected a systemd venv service like Factotum: compose is the pattern already used on lark-server and keeps it self-contained.
- **Tailnet ingress** → host `tailscale serve` to a loopback-published port.
  - Rejected binding compose to the Tailscale IP: it fails if Docker starts before tailscaled.
  - Rejected a tailscale sidecar container: more moving parts.

## Risks and gotchas

- **Cloudflare idle timeout.** The proxy read timeout is now documented as **125 s** (older sources say 100 s) → 524 errors or dropped streams. Mitigation: 20 s SSE heartbeats, and the client reconnects with `Last-Event-ID`.
- **cloudflared buffers responses** unless they are `text/event-stream`. Mitigation: set the content type on every stream, and never send downloads through anything that buffers. Downloads stream with Range support.
- **Android Web Share Target** posts the whole shared file in one multipart request, so a large file hits the 100 MB/413 cap. Mitigation: the service worker intercepts `POST /share`, stores the files in IndexedDB and redirects; the page then chunk-uploads. `/share` server-side is only a no-JS fallback for small items. iOS has no share-target support; that belongs to the PWA area.
- **One process only.** In-memory SSE pub/sub and SQLite single-writer break with more than one uvicorn worker, or when old and new containers overlap during deploy. Mitigation: `--workers 1`, and compose `stop` before `up` (no rolling deploy). Use `BEGIN IMMEDIATE` for writes.
- **Blob GC racing item creation.** Mitigation: the 1 h grace period, plus the reference check in the same transaction as the delete.
- **Paths that cannot be written on Windows, and the WSL vs Windows split on mf-pc and thinkpad.** Mitigation: the server rejects unsafe paths, and the agent sanitises and reports. The agent area must decide whether "mf-pc" means the Windows agent, with WSL Claude using the CLI only.
- **MCP SDK and protocol churn.** Claude says 2026-07-28 support is "rolling out"; I could not verify which revisions Python SDK v2 negotiates. Mitigation: pin the SDK version, and run a contract test against Claude Code plus a manual claude.ai connector check on each upgrade.
- **The `/mcp` path needs a Cloudflare Access bypass** for claude.ai's servers. Mitigation: the bypass covers that path only, the bearer token is checked in the app with a constant-time compare, and the security area decides the rest.
- **Disk exhaustion** from repeated 100 MB drops. Mitigation: the quota check before an upload starts, plus a sweeper metric in `/api/health`.

## Build steps

1. Repo skeleton: pyproject with extras, ruff/pytest, Vite `web/`, GitHub Actions for test and ghcr image.
2. `db.py`: SQLite connection with PRAGMAs, plain-SQL migrations, the schema above.
3. Path-rule module in `common/` with tests (traversal, NFC, Windows names).
4. Blob store: atomic write, hash verify, chunked uploads API, `HEAD blobs`.
5. Items API: text, link, file and multi-file items, item-scoped download with Range, streaming zip.
6. Device registry and auth middleware (Access JWT or device bearer). Depends on the security area.
7. Events table, SSE endpoint with replay and heartbeat.
8. Deliveries API with atomic claim and stale-claim reset. Depends on the agent area for the `dest_spec` semantics.
9. Expiry sweeper, pin/unpin, quota.
10. `/mcp` mount with SDK v2 and its tools. Depends on the MCP area.
11. Web Push sender and subscriptions. Depends on the PWA area.
12. Dockerfile (multi-stage: pnpm build then python slim), compose, cloudflared config, `tailscale serve` instructions, `.backup` hook for restic.
13. CLI (`drop send/ls/get/pin`) on the shared upload client, then the agent. Owned by the agent/CLI area.

## Open questions for the owner

- Is a 20 GB disk quota on lark-server acceptable, and should it be another size?
- On mf-pc and thinkpad, should "deliver to mf-pc" land on the Windows side (Windows agent) or in WSL? This changes which agent gets installed where.

## Sources

- https://developers.cloudflare.com/workers/platform/limits/ (request body: Free/Pro 100 MB, 413)
- https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-5xx-errors/error-524/ (125 s proxy read timeout)
- https://developers.cloudflare.com/tunnel/troubleshooting/ (tunnel buffers unless `text/event-stream`)
- https://modelcontextprotocol.io/docs/sdk (SDK tiers: TS, Python, Go, C#, Rust, Ruby Tier 1)
- https://py.sdk.modelcontextprotocol.io and https://py.sdk.modelcontextprotocol.io/v2/run/authorization/ (v2 stable; TokenVerifier; automatic RFC 9728; embedded AS discouraged)
- https://ts.sdk.modelcontextprotocol.io (v2 stable)
- https://go.sdk.modelcontextprotocol.io
- https://blog.modelcontextprotocol.io/posts/2026-07-28/ and secondary coverage of stateless transport. Spec details are partly **unverified** (I did not read the spec text).
- https://blog.modelcontextprotocol.io/posts/sdk-betas-2026-07-28/ (search snippet only; **unverified** whether Python needs a flag for the new revision)
- https://claude.com/blog/bringing-mcp-2026-07-28-to-claude ("rolling out")
- https://claude.com/docs/connectors/building/authentication.md (static_headers on custom connectors; CIMD/DCR rules; callback URLs)
- https://tailscale.com/kb/1312/serve (HTTPS certs, proxying, identity headers. Streaming and body limits are not documented: **unverified**)
- https://docs.astral.sh/uv/concepts/tools/ (tool install; Windows copies executables. Automatic Python download and git-URL install were not confirmed on that page: **unverified**, though widely used)
- https://simonwillison.net/2026/Apr/7/sqlite-wal-docker-containers/ and https://www.sqlite.org/wal.html (search snippets)
- https://docs.python.org/3/library/tarfile.html (3.14 default `data` filter; this is part of why I recommend against archives)
- Local files read:
  - /home/robert/factotum/pyproject.toml
  - /home/robert/factotum/deploy/factotum.service
  - /home/robert/factotum/deploy/cloudflared-factotum.service
  - /home/robert/factotum/SPEC.md (connector section, around lines 5155–5211)
  - /home/robert/factotum/factotum/mcp_http.py (header)
  - /home/robert/factotum/factotum/tray.py (header)
  - /home/robert/Car-Sounds/server/package.json
  - /home/robert/Car-Sounds/server/Dockerfile
  - /home/robert/Car-Sounds/server/docker-compose.yml
