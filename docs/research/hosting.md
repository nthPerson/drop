## Recommendation

**Host on lark-server** as its own Docker Compose project (`name: drop`), following the Car Sounds pattern. The stack has two containers: the app (one image, SQLite plus a blob directory, no Postgres) and cloudflared running a dedicated, remotely managed tunnel whose token sits in the stack's `.env`. Images come from ghcr and are deployed by GitHub Actions over Tailscale and SSH. mf-pc is rejected because it is a desktop that sleeps and reboots, its WSL VM stops, it is itself a client, and it has no B2 backups.

Topology:
```
Browser/PWA, iOS Shortcut, claude.ai (Anthropic 160.79.104.0/21, 153.61.208.0/20)
   │ HTTPS 443
Cloudflare edge: Access app "Drop" (owner Allow + Service Auth) and
                 Access app "Drop MCP" (path-scoped Bypass), Cache Rule: bypass
   │ tunnel "drop" (remotely managed)
lark-server ─ compose project "drop" (network drop_net, isolated from lark_network)
   ├─ cloudflared (pinned version ≥2026.10, TUNNEL_DISABLE_PATH_NORMALIZATION=false)
   │     └─> http://app:8760   PUBLIC listener (compose network only, not published)
   └─ app (non-root, read-only rootfs, cap_drop ALL, mem/pids limits)
         8761 TAILNET listener ─ published 127.0.0.1:8761 only
         /srv/drop  (dedicated filesystem: LV, or a loop-mounted ext4 image of about 30 GB)
   host tailscaled: tailscale serve --bg --https=8443 http://127.0.0.1:8761
   │ WireGuard
Agents and CLI on mf-pc/lark-dev, thinkpad, Windows tray apps
   → https://lark-server.<tailnet>.ts.net:8443
```

**Tunnel.** Create a new remotely managed tunnel `drop`. Do not add the hostname to LARK's host-level tunnel or to Car Sounds' tunnel: that keeps tokens and blast radius separate, and the tunnel is torn down with the stack. Public hostname `drop.nthperson.dev` → `http://app:8760`, with two ingress rules:
1. path `^/(mcp|\.well-known/oauth-[a-z-]+(/mcp)?|oauth/(register|token))$` with no Access origin check;
2. catch-all with "Protect with Access" (team plus the Drop app's AUD), so cloudflared also rejects requests that carry no Access JWT.

Turn path normalization on now, because the config mixes path rules with Access-validated rules.

**Access layout** (copied from Factotum's working setup):
- **App "Drop"** covers the whole host. Policies: Allow for the owner's emails, with a 1-month session; plus a Service Auth policy for one service token used by the iOS Shortcut.
- **App "Drop MCP"** is path-scoped to `/mcp`, `/.well-known/oauth-protected-resource`, `/.well-known/oauth-protected-resource/mcp`, `/.well-known/oauth-authorization-server`, `/oauth/register` and `/oauth/token`, with a Bypass/Everyone policy. Drop's own OAuth tokens are the gate.
- **Never bypass `/oauth/authorize`.** The consent page stays behind Access, and Access is its login.
- The app verifies `Cf-Access-Jwt-Assertion` itself (env `CF_ACCESS_TEAM_DOMAIN` and `CF_ACCESS_AUD`, as in Car Sounds).
- Add an IP Access rule that allows Anthropic's outbound ranges, so Bot Fight Mode cannot challenge connector traffic. Bot Fight Mode cannot be skipped with WAF rules.

**Uploads.** Chunk from day one. Free and Pro zones cap request bodies at 100 MB, so a 100 MB file plus overhead fails as one request.
- Use a resumable protocol: `POST /uploads` → `PUT /uploads/{id}?offset=` with a raw `application/octet-stream` body (no multipart overhead) and a per-chunk SHA-256 → `POST /uploads/{id}/complete` (a fast rename on the same filesystem).
- Default chunk size is 8 MiB. The server advertises a maximum of 16 MiB, and clients drop to 2 MiB on slow links so each request stays well inside the 125 s proxy read timeout and the 30 s write timeout.
- The same protocol runs on the tailnet listener. Incomplete uploads are swept after 24 h.

**Streaming.** Use SSE for feed and agent events, with `Content-Type: text/event-stream` (cloudflared buffers other content types) and `Cache-Control: no-cache`.
- Send a heartbeat comment every 20 s and support `Last-Event-ID` resume.
- Clients reconnect with backoff, because tunnel and edge restarts drop long-lived connections.
- Downloads must send their first byte quickly. Directory zips stream; they are not pre-built.

**No edge caching.** Add a Cache Rule for `drop.nthperson.dev` set to bypass cache. The app also sends `Cache-Control: private, no-store` on every response. Cloudflare caches by file extension (`.jpg`, `.pdf`, `.zip`), so blob URLs would otherwise be cached.

**PWA behind Access.**
- Load the manifest with `crossorigin="use-credentials"` and inline the icons (Factotum's lessons).
- The service worker never caches API responses. When a fetch comes back as an opaque redirect or 401, the page shows "Sign in again" (a top-level navigation to `/`).
- The `share_target` POST is handled inside the service worker: files are stored in IndexedDB, the worker redirects to `/share`, and the page uploads them. A share therefore survives an expired session and never depends on SameSite cookie behaviour on an OS-initiated POST.
- iOS has no `share_target`. Use an iOS Shortcut that posts with `CF-Access-Client-Id`/`CF-Access-Client-Secret` plus a Drop device token.

**Telling tailnet callers from Cloudflare callers.** The app runs two listeners, and the caller's origin is fixed by which socket accepted the request, never by a header.
- **Public listener (8760):** requires a valid Access JWT, or a Drop OAuth token on the MCP paths only. It serves the UI, the API and device pairing (minting device tokens).
- **Tailnet listener (8761):** bound only to host loopback. It requires a per-device bearer token and also checks that `Tailscale-User-Login` equals the owner (serve sets this header and strips spoofed copies). It serves agent and CLI endpoints plus an unauthenticated `/healthz`.
- Agents only connect outward to the server; the server never dials agents.

**Operations.**
- **Backups:** a separate restic repository in its own B2 bucket, with a key limited to that bucket. Do not use LARK's repository, which has its own root credentials, tags and mass-deletion checks.
  - Nightly job: `drop backup-prep` writes a consistent `sqlite3 .backup` snapshot and a `--files-from` list of pinned blobs only, then restic runs.
  - Retention: keep 14 daily and 8 weekly snapshots.
  - Expiring blobs are not backed up. They are transient, and backing them up would keep "expired" content in B2 for the whole retention period.
- **Disk:** the dedicated filesystem means Drop can never fill LARK's root filesystem. The app also enforces a quota and returns 507 above 85%. The expiry sweeper runs hourly.
- **Health:** `/healthz` for liveness; `/readyz` checks that the DB and filesystem are writable and free space is above the threshold. The compose healthcheck uses `drop healthcheck`.
- **Alerting:** healthchecks.io checks (the same service as `lark-alert`) for an app heartbeat every 5 min (pushed by the sweeper), the backup result, and a disk threshold. Also turn on Cloudflare's Tunnel Health Alert by email.
- **Logs:** JSON to stdout, json-file driver with `max-size 50m`, `max-file 5` (LARK's setting). Log item ids, never file names or contents.
- **Upgrades:** pin cloudflared and app base images by version or digest, and let Dependabot bump them. A cloudflared that is too old caused Factotum's 1033 errors.

## Decisions
- **Host:** lark-server. Rejected mf-pc, which has poor uptime as a desktop, a stopping WSL VM, and no off-site backup.
- **Tunnel:** a new remotely managed tunnel, run in the stack's compose. Rejected adding a hostname to LARK's tunnel (shared token and blast radius). Rejected a locally managed config-file tunnel, which Cloudflare now positions for dev and legacy use.
- **MCP auth:** Drop's own OAuth server with Bypass on the discovery, register and token paths (Factotum pattern, proven with claude.ai). Rejected Access Managed OAuth: claude.ai compatibility is unverified, it requires RFC 8707, and access tokens last 15 minutes.
- **Chunking:** 8 MiB raw-PUT chunks from day one. Rejected single multipart POST (hits the 100 MB cap). Rejected tus (extra dependency, little gain for one user).
- **Tailnet exposure:** `tailscale serve` HTTPS on :8443 to loopback. Rejected binding the app to the tailscale0 IP (no TLS, no identity headers). Rejected plain HTTP over WireGuard (browsers and agents would need special cases). Rejected Tailscale Services (requires re-tagging lark-server, which changes its identity and ACLs).
- **Caller separation:** two listeners. Rejected header sniffing on one port, which can be spoofed by anything that reaches the port.
- **Realtime transport:** SSE. Rejected WebSocket (more moving parts; SSE is enough for one-way events).
- **Backup scope:** DB plus pinned blobs, in a separate restic repository. Rejected backing up all blobs (defeats expiry, and costs more).
- **Staging:** none by default; see the open questions.

## Risks and gotchas
- **Drop compromise could pivot to LARK.** Mitigation: separate network, non-root user, read-only rootfs, `no-new-privileges`, no Docker socket, no shared volumes, resource limits.
- **The disk can fill.** Mitigation: dedicated filesystem plus quota plus alerts.
- **A cloudflared restart or dashboard edit drops SSE streams and uploads in flight.** Mitigation: resumable chunks and reconnecting clients.
- **Bot Fight Mode, if on, may challenge `/mcp`.** Mitigation: the IP Access rule for Anthropic's ranges; test with `curl` from outside.
- **A Bypass path set too wide (for example a wildcard over `/oauth/*`) exposes the consent page.** Mitigation: list exact paths and add a test that `/oauth/authorize` returns 302 to Access.
- **WSL clients:** Tailscale running in both Windows and WSL breaks traffic, and MagicDNS may not resolve inside WSL that relies on the Windows client. Mitigation: the CLI config holds `tailnet_url` plus `public_url` and a service token as a fallback; check thinkpad WSL early.
- **The edge may buffer whole request bodies** (unverified). That is another reason for small chunks.
- **The Access session expiring inside the installed PWA.** Mitigation: the service-worker design above, plus a 1-month session.
- **Deploys break in-flight transfers.** Mitigation: resumable uploads; `TimeoutStopSec`-style grace period in compose (`stop_grace_period: 20s`).

## Build steps
1. Prepare the host on lark-server: create the dedicated `/srv/drop` filesystem and the `drop` directory layout. No dependencies.
2. Compose files: base, prod overlay and build overlay; hardening; log rotation; healthcheck; `127.0.0.1:8761` publish. Depends on the app image from the architecture area.
3. Implement the two listeners and the per-listener auth middleware (Access JWT verification, device tokens, Tailscale header check). Depends on the security area.
4. Implement the chunked upload API and the SSE endpoint with heartbeats. Shared with the architecture and API areas.
5. Cloudflare: tunnel, the two ingress rules, the Access apps "Drop" and "Drop MCP", the service token, the Cache Rule, the IP Access rule and the tunnel alert. Write these up as a SETUP doc in the style of Factotum's §7 and §16.
6. Run `tailscale serve --bg --https=8443 http://127.0.0.1:8761` on lark-server and verify it from lark-dev, thinkpad and thinkpad WSL.
7. Add the service-worker share handling and the session-expiry UX. Depends on the PWA area.
8. Backups: `drop backup-prep`, the restic wrapper, systemd service and timer units with `OnFailure` alerts, and a restore runbook with one tested restore.
9. Monitoring: healthchecks.io heartbeat, backup and disk checks.
10. CI/CD: PR lanes; on push to main, build `ghcr.io/nthperson/drop:<sha>`, then `tailscale/github-action` plus SSH with a pinned host key runs `deploy.sh` (pull, migrate, `up -d`, wait for healthy, roll back on failure). Reuses Car Sounds' deploy chassis.
11. Smoke tests: a 100 MB upload via the public URL and via the tailnet; SSE survives 10 minutes; `/oauth/authorize` is gated; `/mcp` is reachable from outside; responses carry no-store and do not show a cache hit.

## Open questions for the owner
1. **Off-site backup of pinned items and the DB:** a new Backblaze B2 bucket (restic-encrypted, like LARK), or keep everything on your own machines with an rsync mirror to mf-pc, as Car Sounds does?
2. **Staging:** do you want a staging stack on mf-pc with a develop→main promotion, as Car Sounds has, or deploy straight to lark-server?

## Sources
- https://developers.cloudflare.com/workers/platform/limits/ (request body limit by plan)
- https://developers.cloudflare.com/support/troubleshooting/http-status-codes/4xx-client-error/error-413 (seen in search results only)
- https://developers.cloudflare.com/fundamentals/reference/connection-limits/
- https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/troubleshoot-tunnels/common-errors/ (SSE buffering)
- https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/configure-tunnels/cloudflared-parameters/origin-parameters/
- https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/local-management/configuration-file/
- https://developers.cloudflare.com/changelog/post/2026-10-22-cloudflared-path-normalization/ (seen in search summary)
- https://developers.cloudflare.com/tunnel/features/locally-managed-tunnels/ (remote management recommended; seen in search summary)
- https://developers.cloudflare.com/cache/concepts/default-cache-behavior/
- https://developers.cloudflare.com/network/websockets/
- https://developers.cloudflare.com/bots/get-started/bot-fight-mode/
- https://developers.cloudflare.com/cloudflare-one/access-controls/policies/
- https://developers.cloudflare.com/cloudflare-one/access-controls/service-credentials/service-tokens/
- https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/validating-json/ (UNVERIFIED: whether service-token requests carry a JWT)
- https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/cors/
- https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/
- https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/monitor-tunnels/notifications (free-tier availability UNVERIFIED)
- https://support.claude.com/en/articles/11175166-custom-connectors
- https://platform.claude.com/docs/en/api/ip-addresses
- https://community.home-assistant.io/t/self-healing-cloudflare-access-recovery-for-the-ha-web-frontend/1005718 and https://gramps.discourse.group/t/cannot-access-gramps-web-once-cloudflare-access-session-expires/9386 (Gramps seen in search only)
- https://caniuse.com/mdn-manifests_webapp_share_target (from search summary; iOS share_target not supported)
- https://tailscale.com/kb/1312/serve
- https://tailscale.com/kb/1242/tailscale-serve
- https://tailscale.com/kb/1552/tailscale-services
- https://tailscale.com/docs/install/windows/wsl2 (from search summary). MagicDNS inside WSL with only the Windows client is UNVERIFIED.
- Local files read:
  - /home/robert/factotum/deploy/cloudflared-factotum.service
  - /home/robert/factotum/deploy/factotum.service
  - /home/robert/factotum/README.md
  - /home/robert/factotum/docs/SETUP.md (§7, §14–17)
  - /home/robert/LARK/docker-compose.yml
  - /home/robert/LARK/scripts/host/{lark-restic-backup.sh,restic.excludes,lark-restic,lark-restic-forget.sh,lark-alert,lark-freshness}
  - /home/robert/LARK/scripts/host/systemd/lark-restic-backup.timer
  - /home/robert/Car-Sounds/server/docker-compose{,.prod,.staging}.yml
  - /home/robert/Car-Sounds/server/deploy/*
  - /home/robert/Car-Sounds/server/scripts/backup-offsite.sh
  - /home/robert/Car-Sounds/.github/workflows/pipeline.yml (grep only)