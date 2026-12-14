## Recommendation

**Shape: two hostnames, three listeners, and the receiving agent enforces its own rules.**

- **`drop.<domain>`: the web app and PWA.**
  - One Cloudflare Access app covers the whole hostname: Allow, owner email, 30-day session. There is no path-scoped app and no Bypass policy.
  - cloudflared routes it to listener **W**.
  - W checks `Cf-Access-Jwt-Assertion` on every request: RS256, keys picked by `kid` from `https://<team>.cloudflareaccess.com/cdn-cgi/access/certs`, `aud` equal to the app's AUD tag, exact `iss`, `exp`/`nbf`, and email equal to the owner. This is Factotum's `consent_identity` reused.
  - W also hosts the OAuth consent page `/oauth/authorize`.
- **`drop-mcp.<domain>`: the remote MCP connector.**
  - Routed to listener **M**, a separate ASGI app whose only routes are `/mcp`, `/oauth/token` and the `/.well-known/*` documents. Every other path returns 404 (the same pattern as LARK's backend-public).
  - Access app with a Bypass policy that only includes Anthropic's outbound ranges, `160.79.104.0/21` and `153.61.208.0/20`. Requests from anywhere else get the Access login, so they are blocked.
  - M enforces OAuth itself.
  - OAuth metadata: issuer is `https://drop-mcp…`, the `authorization_endpoint` points at W's Access-gated `/oauth/authorize`, and the token endpoint is on M. Path matching inside Access is never used.
- **Tailnet listener T: agents and CLI.**
  - Published only on `127.0.0.1` and fronted by `tailscale serve` (HTTPS).
  - It has no Cloudflare route at all.
  - Agents connect outbound to it over a long-lived connection. Agents open no inbound ports.
- **Origin lock-down.**
  - Drop gets its own named tunnel and its own compose project, with cloudflared on Drop's private network. W and M are not published on the host.
  - Docker-published ports bypass ufw, so every published port binds to `127.0.0.1` (the lesson recorded in LARK's compose file).
  - The container runs non-root, read-only rootfs, `cap_drop: ALL`, `no-new-privileges`, pids/memory limits, no Docker socket, not on `lark_network`, and no `/etc/lark` mount. lark-server holds LARK production data, so a Drop compromise must not reach it.

**Authentication by client**

| Client | Gate | Origin check |
|---|---|---|
| Browser / PWA | Access login (one-time PIN or IdP) | Access JWT on every request, on W |
| Agent (one per OS instance; WSL `lark-dev` is its own device) | Tailscale reachability | Per-device bearer token (256-bit, stored server-side as SHA-256, constant-time compare) on T. Also: if a `Tailscale-User-Login` header is present and is not the owner, reject. |
| CLI and local Claude Code (stdio MCP) | Same as agent | Talks to the local agent over a user-only socket or loopback; the agent holds the token |
| claude.ai / Desktop / mobile | OAuth 2.1 (MCP spec 2026-07-28) | Opaque access token (1 h) bound to resource `https://drop-mcp…/mcp`; rotating refresh token; tokens hashed |

- **OAuth details:**
  - Client registration is by CIMD only. Advertise `client_id_metadata_document_supported: true` and `"none"`, since Claude needs both before it picks CIMD. Accept only `claude.ai`/`claude.com` client-ID URLs, with no redirects and a 16 KB cap.
  - DCR is off: the spec now deprecates it, and it is a public write endpoint.
  - PKCE S256, the RFC 9207 `iss` parameter, and `invalid_grant` on a bad refresh.
  - Consent is behind Access, plus Factotum's 10-minute "arm" window.
- **Enrolment:** the web UI issues a one-time code (single use, 10 minutes). Running `drop enroll <code>` over T returns the device token.
- **Revocation:** revoking in the web UI deletes the token hash, drops the live connection and cancels queued deliveries. For a lost laptop, also remove the node from Tailscale.
- **Token storage on devices:**
  - Windows: Credential Manager (DPAPI, per user).
  - Linux/WSL: `~/.config/drop/credentials`, mode 0600. WSL usually has no keyring.
  - This only protects against offline theft. BitLocker on the thinkpad matters more.

**Delivering into a machine.** The receiving agent is where the rules are enforced. A compromised server, or a tricked Claude, can do no more than the agent's local config allows.

- **Destinations:**
  - A local config file, editable only on that machine, names the allowed folders (e.g. `downloads → ~/Downloads/Drop`).
  - Requests name a folder by its alias plus a relative path. Absolute paths are never accepted.
  - Each alias carries a `remote_ok` flag. By default only the Drop inbox has it.
  - A built-in deny list overrides the config: Startup and Start Menu folders, `~/.ssh`, shell rc and profile files, `~/.config/autostart`, systemd user directories, `~/.claude`, `.git/` (hooks), PowerShell profile directories, `AppData\…\Code\User`.
- **Writing a file:**
  - Resolve the real path and require it to stay under the alias root.
  - Refuse to follow symlinks, junctions or reparse points in any path component.
  - Create with `O_EXCL|O_NOFOLLOW`, write to a temp file, then rename.
  - Never overwrite: on a name clash, add a ` (n)` suffix.
- **Filenames:**
  - Normalise to NFC.
  - Reject `/ \ : NUL`, control characters, bidi override characters (U+202E and similar), names with leading/trailing dots or spaces, Windows reserved names (CON, PRN, AUX, NUL, COM/LPT 1–9, with or without an extension), and names over the length limit.
  - Detect clashes case-insensitively.
- **Hazardous types:**
  - On Windows, add `Zone.Identifier` with `ZoneId=3` (Mark of the Web) to every delivered file.
  - Items from the remote connector never deliver `.lnk .url .scf .library-ms .searchConnector-ms .appref-ms desktop.ini autorun.inf`, `.desktop` files, executables or scripts. They are refused unless the owner approves them in the web UI.
  - On Linux: never set the execute bit or setuid, files are 0644, extended attributes are stripped.
- **Directories:**
  - The sender packs them in a manifest format with no links and no devices.
  - The agent's extractor rejects absolute paths, `..`, drive letters, UNC paths, backslashes, symlinks, hardlinks and device entries.
  - Limits: 10k entries, 500 MB uncompressed, a 100:1 compression ratio. Nested archives are not unpacked.
- **No execution, ever:** there is no open or run command. "Show folder" happens only on a local click.

**Serving uploaded content (W)**

- Every blob response gets:
  - `X-Content-Type-Options: nosniff`
  - `Content-Security-Policy: sandbox; default-src 'none'`
  - `Cross-Origin-Resource-Policy: same-origin`
  - A Content-Type chosen by the server from an allowlist.
- Only raster images, audio and video are shown inline. Everything else, including HTML, SVG and PDF, is sent with `Content-Disposition: attachment` and an RFC 6266 `filename*`.
- Thumbnails are made on the uploading device, so the server never decodes media.
- App pages:
  - Strict CSP: `script-src 'self'`, no inline script, `object-src 'none'`, `frame-ancestors 'none'`, `base-uri 'none'`.
  - Text is inserted with `textContent`; links are made clickable only for http(s).

**CSRF.** Access's cookie defaults to SameSite=None, so Drop cannot rely on the cookie alone.

- Every mutation requires `application/json` (Factotum's `JsonOnlyMutations`).
- It also requires the request's `Origin` to be Drop's own origin and `Sec-Fetch-Site: same-origin`.
- WebSocket upgrades must carry a matching `Origin`.
- GET requests have no side effects.
- The Web Share Target POST is handled inside the service worker, so the server never accepts a form POST.
- Set the Access app cookie to SameSite=Lax after testing it with the installed PWA.

**What Claude may do**

| Capability | Local CLI / Claude Code | Remote connector |
|---|---|---|
| List and read feed items (≤10 MB of content per call) | yes | yes |
| Post text or files to the feed | yes | yes (≤25 MB per item, daily byte cap) |
| Send to a machine | any alias | only `remote_ok` aliases, type-filtered |
| Delete or unpin, device management, destination config | CLI only | never |
| Fetch from a machine | not built | not built |

- Every Claude delivery creates a feed entry ("Claude → thinkpad:inbox, file.pdf") and a notification on the receiving machine.
- Tool results wrap item content in an "untrusted data" envelope.
- The send tool carries `destructiveHint: true`.
- Local Claude Code has a shell and can read the token, so scoping its token would add nothing. The agent's local rules are what protect each machine.

**Data**

- **No application-level encryption at rest.** lark-server's disk is unencrypted, and a key would sit on the same disk.
- **No end-to-end encryption.** It cannot coexist with the remote connector: the server must hand plaintext to Claude through Anthropic. It would also break server-side search and thumbnails, and phone sharing would need key management in the browser. Accepted consequence: Cloudflare sees plaintext for browser/phone traffic. Tailscale traffic is end-to-end WireGuard.
- **Backups:** exclude the blob directory from restic. The B2 history keeps deleted files for 90 days by design, which would defeat expiry.
- **Expiry sweeper:** deletes the row, blob, thumbnail, partial uploads and agent staging files. A nightly orphan scan reconciles blobs with the database.
- **Audit:** an append-only table recording who (Access email, device or OAuth client), what, item, destination, bytes, sha256 and source. No content. Kept 1 year and shown in the UI. The agent keeps its own delivery log.
- **Quotas:** a per-principal token bucket, streamed upload abort at 100 MB, a total store quota (e.g. 20 GB), and backoff on failed authentication.
- **No server-side link previews in the MVP** (SSRF risk). Later, only through an isolated fetcher that blocks loopback, RFC1918, `100.64/10`, link-local and IPv6 ULA, re-checks after DNS and every redirect, and caps size and time.
- **Secrets** (tunnel token, database password) live in `/etc/drop` with mode 0640, are escrowed in 1Password following LARK's pattern, and never go in the repo or CI logs.

## Decisions
- **Split the public surface:** two hostnames and separate listeners, instead of path-scoped Access Bypass apps. Path matching folds case, decodes `%xx` and resolves `..`, and it already caused the earlier incident. A single listener with a route filter would make one bug expose everything.
- **Agent authentication:** Tailscale plus a per-device token, rather than trusting the tailnet alone. All of the owner's devices share one Tailscale user, so the network cannot tell devices apart or revoke one. Tagged devices get no identity headers. Any infected tailnet node could reach the server.
- **Connector authentication:** OAuth with CIMD, rather than a static header. Static headers now work on custom connectors, but they are long-lived, cannot be revoked per client, and have no consent step. DCR is deprecated and opens a public registration endpoint.
- **Where rules are enforced:** on the receiving agent, rather than on the server or in prompts. A server compromise or prompt injection must not widen what can be written.
- **No E2EE and no app-level encryption at rest:** incompatible with the connector, and the key would sit on the same disk.
- **Content origin:** same origin with CSP sandbox and attachment headers, rather than a separate download origin. Cross-host Access redirects are risky in an installed iOS PWA. A separate origin can come later.
- **Thumbnails** are made on the client, not the server: no untrusted image parsing on the LARK host.

## Risks and gotchas
Ranked by likelihood × impact. **[MVP]** means it must be done before first use; **[Later]** means hardening.
1. **Access misconfiguration exposes the UI or API** (wrong hostname, catch-all tunnel route, a later "quick bypass"). Mitigations: JWT check on all of W **[MVP]**; M has no other routes **[MVP]**; a deploy smoke test from outside expects a 302 to `cloudflareaccess.com` on W and a 401 with `WWW-Authenticate` on M **[MVP]**.
2. **Prompt injection makes the remote Claude plant files**, or leak feed content through other connectors (Gmail, Slack). Mitigations: `remote_ok`, the deny list, the type filter and Mark of the Web **[MVP]**; no fetch-from-machine **[MVP]**; the owner keeps send tools in other connectors on "ask" (whether claude.ai has per-tool approval was not verified).
3. **Stored XSS through HTML or SVG** would give the attacker the whole session, including send-to-machine. Mitigation: the serving headers **[MVP]**.
4. **Path traversal, archive or filename tricks on a receiving machine.** Mitigation: the agent's write and extract rules **[MVP]**; a fuzz test suite **[MVP]**.
5. **Media or archive parsing exploit on lark-server reaching LARK.** Mitigation: no server-side parsing plus container isolation **[MVP]**.
6. **Device token theft.** Mitigation: hashed storage and revocation **[MVP]**; binding each token to its Tailscale node (needs the peer IP; whether `tailscale serve` passes it in `X-Forwarded-For` was **not verified**) and 30-day rotation **[Later]**.
7. **Cross-site requests and WebSocket hijacking**, because of the SameSite=None default. Mitigation: the CSRF controls above **[MVP]**.
8. **OAuth consent phishing.** Mitigation: the arm window and the Access-gated consent page **[MVP]**.
9. **Data outliving expiry** (backups, thumbnails, SSD remnants). Mitigation: restic exclusion and the sweeper **[MVP]**. Blocks left on the SSD remain; accepted.
10. **Disk-fill denial of service.** Mitigation: quotas **[MVP]**.
11. **Access key rotation** (every 6 weeks, old key valid 7 more days). Mitigation: cache the JWKS for 1 h and refetch when an unknown `kid` arrives **[MVP]**.
12. **The Cloudflare Free plan caps request bodies at 100 MB.** Mitigation: send large items over Tailscale or chunk them **[MVP]**.
13. **Anthropic's outbound IPs are shared by all customers**, so the IP gate only cuts noise; OAuth is the real gate. If the ranges change (Anthropic says not without notice), update the policy **[Later monitoring]**.

## Build steps
1. Threat-model ADR and security test checklist. No dependencies.
2. Compose hardening: dedicated tunnel, separate networks, loopback-only ports, non-root container (depends on the architecture area).
3. Access JWT verifier middleware on W, with JWKS caching and owner-email check (copy from Factotum's `oauth.py`).
4. CSRF middleware: JSON-only, `Origin` and `Sec-Fetch-Site` checks, WebSocket `Origin` check.
5. Blob-serving headers and inline type allowlist; app CSP.
6. Device registry: enrolment codes, hashed tokens, revocation, last-used.
7. T listener authentication and `tailscale serve` configuration.
8. Agent write path: destinations config, deny list, safe filename/create/rename, Mark of the Web, no execute bit (agent area).
9. Safe directory extractor with fuzz tests (agent area).
10. M app: protected-resource metadata, AS metadata, CIMD client, token endpoint; consent on W (port from Factotum).
11. MCP tool set with capability table, untrusted-data envelope, annotations, per-connector quotas (MCP area).
12. Audit log table and UI page.
13. Rate limits and storage quota.
14. Expiry sweeper and orphan scan; restic exclusion (ops area).
15. External smoke tests in CI/deploy for both hostnames.
16. Later: node-bound tokens, token rotation, isolated link-preview fetcher, separate download origin, Access binding cookie (test with the PWA first).

## Open questions for the owner
1. Should Claude, remote or local, ever be able to *fetch* files from a machine? If yes, it needs per-request approval in the web UI and outbox-only roots on each machine.
2. Should the remote connector ever deliver executables or scripts (e.g. "send this install script to thinkpad")? The default here is no without web-UI approval.
3. Should *pinned* items be backed up off-site? That reintroduces 90-day persistence for them.

## Sources
- https://developers.cloudflare.com/cloudflare-one/identity/authorization-cookie/validating-json/
- https://developers.cloudflare.com/cloudflare-one/policies/access/ (Bypass is not logged and has no identity selectors; evaluation order)
- https://developers.cloudflare.com/cloudflare-one/access-controls/policies/app-paths/
- https://dev.classmethod.jp/en/articles/cloudflare-access-public-path-overrides/ (2026-12-12; case, encoding and `..` matching; tested on Worker public path overrides, so Access apps are probably similar but this was **not verified directly**)
- https://developers.cloudflare.com/cloudflare-one/access-controls/access-settings/session-management/
- https://developers.cloudflare.com/cloudflare-one/access-controls/service-credentials/service-tokens/
- https://developers.cloudflare.com/cloudflare-one/identity/authorization-cookie (SameSite default None, HttpOnly, binding cookie; read through search summaries, not the full page)
- https://developers.cloudflare.com/workers/platform/limits (100 MB Free plan; that it applies to tunnel traffic is **inferred, not verified**)
- https://tailscale.com/kb/1312/serve ; https://tailscale.com/kb/1537/grants-app-capabilities
- https://modelcontextprotocol.io/specification/latest/basic/authorization (2026-07-28; CIMD SHOULD, DCR deprecated)
- https://claude.com/docs/connectors/building/authentication.md
- https://platform.claude.com/docs/en/agents-and-tools/mcp-tunnels/overview (API and Managed Agents only, "not available as connectors in claude.ai", so not usable for Drop)
- https://platform.claude.com/docs/en/api/ip-addresses
- https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-fscc/6e3f7352-d11c-4d76-8c39-2516a9df36e8 ; https://textslashplain.com/2022/12/02/mark-of-the-web-additional-guidance (Mark of the Web effect on SmartScreen confirmed only by secondary sources)
- Local files:
  - /home/robert/factotum/factotum/oauth.py
  - /home/robert/factotum/factotum/api.py (JsonOnlyMutations, /mcp)
  - /home/robert/factotum/docs/SETUP.md §7, §14, §16, §17
  - /home/robert/LARK/docker-compose.yml
  - /home/robert/LARK/docs/ACCESS.md
  - /home/robert/LARK/docs/SECURITY_POSTURE.md
- **Not verified:**
  - per-tool approval settings in claude.ai
  - whether Claude enforces confirmation based on MCP tool annotations
  - whether `tailscale serve` sends `X-Forwarded-For`
  - Access binding cookie compatibility with an installed PWA
