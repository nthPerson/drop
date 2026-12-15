# Drop M4 — Phone App Implementation Plan

> **For agentic workers:** use superpowers:subagent-driven-development (or superpowers:executing-plans), one task at a time. This plan gives decisions, interfaces and tests, not code. Each task is one sitting. Write each named test first and watch it fail.

**Goal:** Drop installs as an app on the Android tablet and the iPhone. Sharing a photo from the Android gallery (the share target) or from the iPhone Photos app (a Shortcut posting to `/api/v1/ingest`) produces a feed item with the original bytes. Sending something "To: iPhone" raises a notification on it. A received file can be saved through the system share sheet.

**Architecture:**
- **Phones become notify targets.** A `mode: "notify"` delivery may target a live `phone` device as well as a machine. Phones have no agent, so the server stores such a delivery as `delivered` at once, and its push is best-effort.
- **Web Push on the server.** `drop/server/webpush.py` ports Factotum's protocol module: RFC 8291 encryption and VAPID. `drop/server/push.py` holds the VAPID key pair (made by the server and kept in the database), each device's subscriptions, and their routes. A **notifier** runs in W's lifespan. It tails the event log through the shared `Broker` and pushes in three cases: a notify-mode `delivery.created` goes to the target; `delivery.failed` and `delivery.expired` go to the requester.
- **The Shortcut.** It is one `devices` row of kind `shortcut`, named `iPhone Shortcut`, with a `drops_…` token minted in Settings. This follows the connector's pattern in `connector.py`. `POST /api/v1/ingest` is the only `/api/` route without `require_owner`. It requires two things: a Cloudflare **service-token** JWT whose `common_name` equals the Client ID saved in Drop, and the Shortcut's bearer token. Each request creates exactly one feed item (a text, a link or one file) and nothing else.
- **The installed app.** It has a manifest loaded with credentials, an inline touch icon, and a hand-written service worker in `web/src/sw/`. A second Vite build turns the worker into `web/dist/sw.js`. The worker does three things only: (1) it takes the share-target POST into an IndexedDB outbox, which the page drains into the feed; (2) it shows push notifications and handles their click; (3) it serves an offline shell, but only when `fetch` throws.
- **Receiving on phones.** On the phone layout, Save fetches the file and calls `navigator.share({files})`. Where the browser cannot share files, Save stays today's download link.

**Tech Stack:**
- Server: Python 3.13, FastAPI, `cryptography` (already present through `pyjwt[crypto]`) and `httpx` (already a dependency); pytest, with `httpx.MockTransport` as the stub push service.
- Web: TypeScript, React 19, Vite 8, vitest, and Playwright Chromium with service workers.
- Owner steps only: Cloudflare service tokens and iOS Shortcuts.

**Spec:**
- Design [2026-12-14-drop-design.md](../specs/2026-12-14-drop-design.md): §8: the service worker, Access, the platform table, the Shortcut; §6: phones have no agent; §5.2 and §5.3: `shortcut`, and the ingest exception; §10; §12: the service-token claim, the 100 MB share; decisions 11 and 25.
- Interface [2026-12-14-drop-ui-design.md](../specs/2026-12-14-drop-ui-design.md): the M4 row of §9; §5.3 (phones are notification-only); §7; §8 Settings ("notifications switch", "Share from other apps").
- Milestone: [development plan](2026-12-14-drop-development-plan.md) "M4".
- Research: `docs/research/mobile.md`; `00-cross-check.md` C17, L11 and L12.
- **Built on the `m3` worktree** (version 0.4.0, migrations up to `0005_connector.sql`). Every existing name used here was read there; where the code differs, the code wins.
- Read `docs/dev/lessons.md` first. It covers `device_required`, the 415 rule, `EventLog.tx()`, credentials sent through Node `http` in e2e, secrets in Playwright artifacts, device names under `--repeat-each`, and the fact that the build typechecks tests.

## Global Constraints

- **Stack files.** The four hand-copied stack files are untouched. The container already has egress, for the JWKS and the push services. No new environment variable: all M4 settings live in the database. A task that finds it must change one of these files stops and asks.
- **Dependencies.** No new dependency, runtime or dev: no `pywebpush`, `python-multipart`, `vite-plugin-pwa`, `workbox` or `fake-indexeddb`. IndexedDB code is tested through an in-memory store, and for real in Playwright. Never `httpx2`.
- **Migrations:** `0006_push.sql` (Task 1) and `0007_shortcut.sql` (Task 2). If others land first, take the next free numbers.
- **Auth.** New owner routes go on `app_web.api`. The only exception is `POST /api/v1/ingest`, which has its own router and uses `require_shortcut`. Without a valid service-token JWT it answers 401 `signed_out`, so `test_access.py::test_every_route_but_exempt_ones_requires_owner` passes unchanged. `require_owner` already refuses a service-token JWT, because `AccessVerifier.verify` requires `email`. A test pins this.
- **Devices.** `require_owner` ignores an `X-Drop-Device` that names a `shortcut`, as it does one that names a `connector`. `enrollment.device_for_token` stays limited to `kind='machine'`, so a `drops_` token gets nothing on T. `devices._refuse_reserved` covers both reserved names.
- **Secrets.** The VAPID private key, each subscription's `auth` and the Cloudflare Client Secret live only in the database. No `/api` answer carries the private key. The Shortcut token is stored hashed, never shown, and copied once. Logs carry ids, counts, status codes and push hosts only. Docs use `drop.example.com` and `owner@example.com`.
- **Service worker.** It caches only `/`, `/index.html`, `/assets/*`, `/icons/*` and the manifest. It never caches an `/api/` response, a download or a non-GET request. A navigation gets the shell only when `fetch` **threw**. A redirect, 401, 403 or 5xx passes through. It never handles a request to another origin.
- **Shortcut.** Ingest never creates a delivery, a pin or a target (Decision 1). So `requested_via='shortcut'` is never written. The agent's `STRICT_ORIGINS` stays, as defence in depth.
- **Web.** CSS classes only. Sentences about devices and deliveries go in `web/src/api/deliveries.ts`, and "To:" sentences in `picker/target.ts` (`wording.test.ts` checks this). Phone controls are at least 44 px tall, and nothing needs hover.
- **Runs.** Implementers run the focused files their task names. The controller runs the full suites in `CLAUDE.md`, once per lane.

## Review Focus

1. **An expired Access session in the installed app** (Task 3). The worker must pass the redirect through and must not serve the cached shell in its place. On iOS standalone, "Sign in again" must navigate the app itself. A new tab would be Safari, with other cookies. A queued share must survive the sign-in.
2. **A ~100 MB Android share** (Task 3). If `formData()` throws in the worker, a clear message shows. A share is sent exactly once: it is not lost when the app closes, and two windows do not send it twice.
3. **What the Shortcut really sends** (Task 2): no name; a URL-encoded non-ASCII name; no `Content-Length`; a body over the cap; a Safari URL sent as text; JSON with extra keys; a wrong token; the owner's cookie on a cross-site POST.
4. **The push subscription lifecycle** (Tasks 1 and 4). The permission request is the first call in the tap; iOS refuses it after an `await`. 404 or 410 from the push service drops the subscription. Endpoints that are not push services are refused, both at subscribe and at send. Payloads over 3,993 bytes are trimmed. A new key pair empties the subscriptions.
5. **Saving a received file on the iPhone** (Task 4). `navigator.share` needs a fresh user activation, and fetching the file can spend it, so Save may take two taps. Without file sharing, Save stays the download link.

## Lanes

| Lane | Tasks | Files |
|---|---|---|
| Server | 1 → 2 | `drop/server/*`, migrations, `tests/*`. Sequential only because both edit `app_web.py` and number migrations. |
| Web | 3 → 4 → 5 | `web/*`. Task 3 also edits `drop/server/static.py` and `tests/test_static.py`, which no server task touches. |
| Docs | 6 | `docs/SETUP.md`, `README.md`, `docs/dev/backlog.md`, `CLAUDE.md`, version |

- Tasks 1 and 3 start together.
- Task 4's e2e needs Task 1 merged, and Task 5's e2e needs Task 2. Task 6 is last.
- The shared interface is the route tables in Tasks 1 and 2, fixed in this plan, so web code may be written against them first.

---

### Task 1 — Web Push and phones as notify targets (server)

`risk: high` (it parses subscription input and posts to outside hosts) · `model: opus`

**Files:**
- New: `drop/server/webpush.py`, `drop/server/push.py`, `migrations/0006_push.sql`.
- Changed: `deliveries.py`, `app_web.py`.
- Tests: `tests/test_webpush.py`, `test_push.py` and `test_push_notifier.py`; additions to `test_deliveries.py` and `test_routes_deliveries.py`.

```sql
CREATE TABLE push_keys (id INTEGER PRIMARY KEY CHECK (id = 1), private_key TEXT NOT NULL,  -- b64url scalar
  public_key TEXT NOT NULL, created_at TEXT NOT NULL);                                    -- b64url point
CREATE TABLE push_subscriptions (id TEXT PRIMARY KEY, device_id TEXT NOT NULL REFERENCES devices(id),
  endpoint TEXT NOT NULL UNIQUE, p256dh TEXT NOT NULL, auth TEXT NOT NULL, created_at TEXT NOT NULL,
  last_success_at TEXT, last_failure_at TEXT, last_status INTEGER);
CREATE INDEX push_subscriptions_device ON push_subscriptions(device_id);
```

**`webpush.py`** ports `factotum/webpush.py` from the owner's Factotum project (the dispatch gives its path) and keeps its names: `encrypt`, `decrypt`, `vapid_header`, `b64u`, `unb64u`, `public_bytes`, `load_public`, `MAX_PLAINTEXT = 3993`, `TOPIC_RE`, and `send(endpoint, p256dh, auth, payload, private_key, *, sub, ttl, urgency, topic, transport=None, timeout=10) -> httpx.Response`. Nothing else comes from Factotum.

**`push.py`:**
- **Endpoint check.**
  - `PUSH_HOSTS = ("fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com")`.
  - `PUSH_SUFFIXES = (".push.apple.com", ".notify.windows.com", ".invalid")`.
  - `endpoint_problem(endpoint) -> str | None` is Factotum's check without the config extras. It requires https, at most 2,048 characters, no credentials, no IP literal, no `localhost`, a plain DNS name, and `urlsplit` and `httpx.URL` agreeing on the host.
- **Keys.** `keys(conn, *, create: bool) -> Keys | None`. Creating a pair also runs `DELETE FROM push_subscriptions` in the same `db.tx`. Only `GET /push` creates one.
- **Subscribing.** `subscribe(conn, device_id, endpoint, p256dh, auth, now) -> dict` upserts by endpoint, so subscribing again moves the endpoint to this device. It refuses:
  - 422 `not_push_service`;
  - 422 `bad_subscription`, when the key is not a P-256 point or `auth` is not 16 bytes;
  - 429 `too_many_subscriptions`, past 50 rows.
- **Payload.** `Notice(title, body, path, tag, ttl, urgency)` is a frozen dataclass. `payload(notice, origin) -> bytes` gives `{"web_push": 8030, "notification": {"title", "body", "navigate": origin + path, "tag", "renotify": true}}`, trimmed to `MAX_PLAINTEXT` by cutting the body, then the title, with "…". There is no `app_badge`: badges stay deferred (spec §14).
- **`notices_for(conn, events) -> list[tuple[device_id, Notice]]`:**
  - Notify-mode `delivery.created` goes to the target. The title is the requester's name (or "Drop"), the body `item_label`, the path `/#/item/<item_id>`, the tag the item id, TTL 86,400, urgency `high`.
  - `delivery.failed` goes to `requested_by`: "Delivery failed", `"<label>" on <target>:<root> — <message>`, with the item's path.
  - `delivery.expired` goes to `requested_by`: "Not delivered", `"<label>" expired before <target> took it`, with path `/#/`.
  - Anything else, or a device with no subscriptions, gets nothing.
- **Sending.** `send_to_device(conn, device_id, notice, *, origin, transport=None) -> {"sent", "failed", "removed"}`.
  - The network calls come first, then one `db.tx` records the outcomes.
  - A 404 or 410 deletes the row.
  - `endpoint_problem` runs again before each post.
  - The VAPID `sub` is `settings.public_origin` when that is https, otherwise none.
- **The notifier.** `async run_notifier(state, *, transport=None)`.
  - Its cursor starts at `EventLog.last_seq()` and is kept in memory.
  - It loops on `broker.wait(30, seen=…)` and `since(cursor)`, and sends in a worker thread with its own `db.connect`.
  - An exception is logged by its type only, and the loop goes on. The loop ends when `broker.closed`.
  - It starts in `build_web_app`'s lifespan **before** the sweep task, and only when `settings.env != "test"`.

| Route (on `app_web.api`) | Request | Answer |
|---|---|---|
| `GET /api/v1/push` | — | `{"public_key": "<b64url>", "subscribed": bool}` (`subscribed`: this device has a subscription). Makes the key pair on first call. |
| `PUT /api/v1/push/subscription` | `{"endpoint", "keys": {"p256dh", "auth"}}` | 200 `{"subscription": {"id", "device_id", "created_at"}}`; 428 `device_required`; 422 or 429 as above |
| `POST /api/v1/push/unsubscribe` | `{"endpoint"}` | 200 `{"removed": int}` |
| `POST /api/v1/push/test` | `{}` | 200 `{"sent", "failed", "removed"}`; 428 `device_required`; 409 `not_subscribed` |

**`deliveries.py`:**
- `validate_tx` accepts a live `kind='phone'` target for `notify` only. A `folder` delivery to a phone is 422 `bad_target`, with the message unchanged and `machines=` still listing machine names.
- `insert_tx` stores a delivery to a phone as `status='delivered'` with `finished_at=now`. The detail of its `delivery.created` says `"status": "delivered"`.
- `create_item`'s `deliver` and `POST /items/{id}/deliveries` reach phones only through this path.

**Tests** (one assertion each):
- `test_webpush.py`: `test_encrypt_round_trips_with_decrypt`; `test_encrypt_refuses_more_than_3993_bytes` (`ValueError`); `test_vapid_header_verifies_with_the_public_key` (the ES256 signature verifies, and `aud` is the endpoint's origin).
- `test_push.py`: `test_get_push_makes_one_key_pair_and_keeps_it` (the same key twice); `test_new_key_pair_empties_subscriptions` (delete the keys row, `GET /push`, then 0 subscriptions); `test_public_key_only_in_answers` (no answer holds the private key); `test_subscribe_needs_a_device` (428); `test_subscribe_refuses_non_push_hosts`, with `http://`, an IP, `localhost`, `fcm.googleapis.com.evil.com`, `user:pass@` and 2,049 characters (422 `not_push_service`); `test_subscribe_refuses_bad_keys` (a 64-byte p256dh or a 15-byte auth is 422 `bad_subscription`); `test_resubscribe_moves_the_endpoint_to_this_device` (one row); `test_unsubscribe_removes_by_endpoint` (1, then 0); `test_push_test_sends_to_this_device_only` (the stub saw exactly this device's endpoints); `test_410_removes_the_subscription` (and 404); `test_500_keeps_the_subscription_and_records_failure` (`last_status == 500`); `test_endpoint_rechecked_before_send` (a hand-written `https://127.0.0.1/x` row is never posted to); `test_payload_is_trimmed_to_3993_bytes` (a 10,000-character label, `navigate` intact).
- `test_push_notifier.py`: `test_notify_to_phone_pushes_to_that_phone` (the decrypted `navigate` ends `/#/item/<id>`, and the title is the requester); `test_notify_to_machine_pushes_to_its_subscriptions` (a browser that adopted the machine); `test_failed_delivery_pushes_to_requester`; `test_expired_delivery_pushes_to_requester` (through `sweeper.sweep`); `test_folder_delivery_created_pushes_nothing`; `test_notifier_starts_at_last_seq` (older events are never pushed); `test_notifier_survives_a_send_error` (the next event is still pushed).
- Deliveries tests: `test_notify_to_phone_is_delivered_at_once` (status `delivered`); `test_folder_to_phone_refused` (422 `bad_target`); `test_notify_to_browser_refused` (422 `bad_target`; only phones are allowed); `test_item_for_phone_is_for_this_device_there` (`for_this_device` is true with the phone's `X-Drop-Device`).

Focused runs: the files above, plus `tests/test_db.py` and `tests/test_sweeper.py`.

---

### Task 2 — The iPhone Shortcut: token, Cloudflare values, ingest (server)

`risk: high` (authentication, untrusted bodies, writing blobs) · `model: opus`

**Files:**
- New: `drop/server/shortcut.py` and `migrations/0007_shortcut.sql`.
- Changed: `access.py`, `guards.py`, `uploads.py`, `devices.py` and `app_web.py`.
- Tests: `tests/test_shortcut.py` and `test_ingest.py`, plus additions to `test_access.py`, `test_guards.py` and `test_devices.py`.

**Migration 0007:**
- Creates `shortcut_cloudflare (id INTEGER PRIMARY KEY CHECK (id = 1), client_id TEXT NOT NULL, client_secret TEXT NOT NULL, updated_at TEXT NOT NULL)`.
- Creates `CREATE UNIQUE INDEX devices_one_shortcut ON devices(kind) WHERE kind = 'shortcut'`.
- Runs `0005_connector.sql`'s rename pass for any device already named `iPhone Shortcut`, ignoring case. No row is deleted.

**`shortcut.py`:**
- Constants: `SHORTCUT_NAME = "iPhone Shortcut"`, `SHORTCUT_TOKEN = re.compile(r"drops_[A-Za-z0-9_-]{43}")` and `INGEST_MAX_BYTES = 99_000_000`.
- `mint`, `revoke`, `status`, `shortcut_for_token` and `check_live_tx` mirror `connector.py`: one row kept for ever, `token_created_at`, `last_seen_at` as "last used", and constant-time comparison.

| Owner route (on `app_web.api`) | Request | Answer |
|---|---|---|
| `GET /api/v1/shortcut` | — | `{"shortcut": {"id", "name", "enabled", "token_created_at", "last_used_at"}, "cloudflare": {"client_id_set", "updated_at"}}` |
| `POST /api/v1/shortcut/token` | `{}` | 201 `{"token": "drops_…", "shortcut"}`; replaces a live token |
| `DELETE /api/v1/shortcut/token` | — | `{"shortcut"}` |
| `GET /api/v1/shortcut/cloudflare` | — | `{"client_id": str\|null, "client_secret": str\|null}`; only the phone's Copy buttons read it |
| `PUT /api/v1/shortcut/cloudflare` | `{"client_id", "client_secret"}` | `{"client_id_set": true, "updated_at"}`; 422 `bad_client_id` unless `[A-Za-z0-9]{8,64}\.access`; 422 `bad_client_secret` unless 16–128 printable ASCII characters without spaces |
| `DELETE /api/v1/shortcut/cloudflare` | — | `{"client_id_set": false, "updated_at": null}` |

**`POST /api/v1/ingest`** is on `ingest_router = APIRouter(prefix="/api/v1")`, included by `build_web_app`. Its dependency `require_shortcut` is a plain `def` that checks two things in order:
1. **The JWT, without touching the database.**
   - With `auth_mode == "access"`, the new `AccessVerifier.verify_service(token) -> common_name` runs. It shares `_key_for` and the RS256, `aud`, `iss` and strict `exp` checks, requires a non-empty string `common_name`, and refuses any token that carries `email`.
   - Dev mode (impossible in prod) skips this step.
   - Any failure is 401 `signed_out`.
2. **Then the database.**
   - With `auth_mode == "access"`, a `client_id` must be stored and must equal `common_name` (`hmac.compare_digest`). Otherwise the answer is 401 `signed_out`, logged as `no_client_id` or `client_id_mismatch`.
   - `Authorization: Bearer drops_…` must match the live row. Otherwise the answer is 401 `bad_token`: "The Shortcut's Drop token is not valid. Create a new one in Drop's Settings."
   - It updates `last_seen_at` at most once a minute and returns `Identity(email="", device_id=<shortcut id>, token_hash=…)`.

**What a request may carry:**
- **Text.** `Content-Type: application/json` with `{"text"}` makes a text or link item through `items.create_item`. Any other key is 422 `bad_body`.
- **One file.** With any other content type, or none, the raw body is one file.
  - `?name=` is optional. It must be one segment for `validate_manifest([name])`, or the answer is 422 `bad_name`.
  - Without a name, the file is called `shared-<UTC yyyymmdd-HHMMSS><mimetypes.guess_extension>`.
  - The MIME type is the Content-Type when it matches `items._MIME` and is not `application/octet-stream`; otherwise it is guessed from the name.
- The answer is 201 `{"item": {"id", "kind", "created_at"}}` and nothing else of the feed.

**What it refuses:**
- 413 `too_large`, with "This is over 99 MB, too large for the Shortcut. Send it from the Drop app." This comes from `Content-Length` before any byte is read, or else as soon as the bytes pass the cap.
- 507 `quota_exceeded`.
- 400 `incomplete`, when fewer bytes arrive than `Content-Length` says or the client disconnects. Nothing is stored.

**What it can never do:**
- It creates only that one item: `origin="shortcut"`, sender the Shortcut row, with no `deliver`, no `pin` and no target. A `deliver` or `pin` key is 422 `bad_body`.
- It cannot read, list, download, pin or delete, and no other route accepts its JWT or its token.

**`uploads.py`:** a new `async store_body(conn, store, settings, device_id, chunks, *, declared: int | None, cap: int) -> tuple[sha256, size]`.
- It reserves `min(declared or cap, cap)` in `uploads`, under `create_upload`'s quota rule.
- It streams into `tmp_path`, hashing as it goes, and commits as `_finish` does.
- On **every** failure it removes its row and its temp file.
- Chunk uploads are unchanged.

**`guards.py`:** the rule for `POST /api/v1/ingest`, matched exactly by `_route_path`:
- No `Origin` is required.
- `Sec-Fetch-Site` is refused only when present and neither `none` nor `same-origin`.
- At most one `Content-Type`, of any value.
- `JsonBodyLimit` still applies.

**`access.py` and `devices.py`:**
- The device lookup in `require_owner` adds `AND kind <> 'shortcut'`.
- `_refuse_reserved` also covers `SHORTCUT_NAME`.
- `rename_device` answers 409 `shortcut_name_fixed` for the Shortcut's row.

**Tests** (one assertion each):
- `test_shortcut.py`: `test_mint_shows_token_once_and_stores_hash` (no column holds the token); `test_replace_kills_old_token` (401 `bad_token`); `test_turn_off_kills_token`; `test_shortcut_name_reserved` (409 `name_reserved` in any case); `test_shortcut_row_cannot_be_renamed` (409 `shortcut_name_fixed`); `test_cloudflare_values_round_trip`; `test_cloudflare_values_validated` (parametrised, 422); `test_status_never_carries_secret` (`GET /shortcut` holds neither the secret nor a hash); `test_x_drop_device_cannot_name_the_shortcut` (`/me` answers `device: null`); `test_drops_token_refused_on_t` (401 through `tclient`).
- `test_ingest.py`, using `access_client` and `access_keys.make_token(aud=…, iss=…, common_name=…, sub="", type="app")`: `test_photo_bytes_stored_exactly` (the downloaded sha256 equals the posted one); `test_item_sender_is_iphone_shortcut_and_origin_shortcut`; `test_text_body_makes_text_item`; `test_url_text_makes_link_item`; `test_name_query_non_ascii` (`%C3%A9t%C3%A9.heic` gives `été.heic`); `test_missing_name_gets_default_with_extension` (`image/jpeg` gives `.jpg`); `test_bad_name_refused`, with `a/b`, `..` and a bidi override (422 `bad_name`); `test_without_content_length_streams_and_caps` (a chunked body over the cap gives 413, with no `uploads` row and no temp file left); `test_content_length_over_cap_refused_unread` (413 before any byte is read); `test_short_body_is_incomplete` (400, nothing stored); `test_quota_refused` (507); `test_owner_login_jwt_refused` (a JWT with `email` gives 401 `signed_out`: the CSRF case); `test_service_jwt_with_other_client_id_refused` (401 `signed_out`); `test_no_client_id_saved_refuses_all` (401 `signed_out`); `test_valid_jwt_wrong_token_refused` (401 `bad_token`); `test_deliver_or_pin_key_refused` (422 `bad_body`); `test_ingest_creates_no_delivery` (the delivery count is unchanged, `?to=` included); `test_service_jwt_refused_on_every_owner_route` (walks `app.routes`: 401 `signed_out` everywhere but ingest); `test_cross_site_fetch_refused` (403 `cross_site`); `test_logs_carry_no_name_or_text`.
- `test_access.py::test_verify_service_requires_common_name_and_no_email`
- `test_guards.py::test_only_ingest_skips_the_origin_check` (exactly one exempt POST route)

Focused runs: the files above, plus `tests/test_uploads.py` and `tests/test_db.py`.

---

### Task 3 — Installable app, service worker, Android share target (web)

`risk: high` (it intercepts navigations behind Access, parses share POSTs and stores files) · `model: opus`

**Files:**
- New:
  - `web/public/manifest.webmanifest`;
  - `web/public/icons/{icon-192,icon-512,maskable-512}.png`, rendered once from `web/icons/icon.svg` by `web/scripts/make-icons.ts` (Playwright Chromium; the PNGs are committed);
  - `web/src/sw/sw.ts` (wiring only) and `web/src/sw/handlers.ts` (pure: `fetch`, `caches`, the outbox and `clients` are injected);
  - `web/src/share/outbox.ts`;
  - `web/vite.sw.config.ts` and `web/tsconfig.sw.json` (lib `webworker`).
- Changed:
  - `web/index.html` and `src/main.tsx`;
  - `package.json` (`build` and `typecheck` add the worker);
  - `App.tsx`, `feed/ComposerContext.ts`, `feed/Composer.tsx`, `device/DeviceGate.tsx` and `settings/Settings.tsx`;
  - `drop/server/static.py`.
- Tests: `web/src/sw/handlers.test.ts`, `web/src/share/outbox.test.ts` and `web/e2e/app.spec.ts`, plus additions to `Composer.test.tsx`, `Shell.test.tsx` and `tests/test_static.py`.

**Manifest:**
- `id`, `start_url` and `scope` are `/`; `display` is `standalone`; `name` and `short_name` are "Drop".
- Colours come from Harbor Blue's light `--surface`.
- Three icons, one with `purpose: "maskable"`.
- The share target: `"share_target": {"action": "/share-target", "method": "POST", "enctype": "multipart/form-data", "params": {"title": "title", "text": "text", "url": "url", "files": [{"name": "files", "accept": ["*/*"]}]}}`.

**`index.html`** adds `<link rel="manifest" href="/manifest.webmanifest" crossorigin="use-credentials">`, a 180 px `apple-touch-icon` inlined as a data URI, and `apple-mobile-web-app-title`.

**`static.py`** serves `sw.js` and `manifest.webmanifest` with `Cache-Control: no-cache`, and the manifest as `application/manifest+json`.

**The worker (`handlers.ts`).** `handleFetch(event) -> Response | null` takes same-origin requests only:
- **POST `/share-target`:** `formData()`, then `outbox.put({id, created_at, title, text, url, files})`, then `Response.redirect("/#/", 303)`. If anything throws, it puts `{id, created_at, failed: true}` and redirects the same way.
- **Navigations:** the `fetch(request)` response is returned as it comes, opaque redirects included. Only a thrown error gets the cached shell. A 200 `text/html` response refreshes the shell and prunes cached `/assets/*` files it no longer names.
- **GET `/assets/*`, `/icons/*` and the manifest:** cache first; otherwise the network, storing a basic 200.
- **Everything else, `/api/` included:** `null`, meaning no `respondWith`.

Helpers:
- `shapeNotification(data)` returns `{title, options: {body, tag, data: {navigate}}}`, or null unless `web_push === 8030`.
- `clickTarget(data, origin)` returns `navigate` if it is same-origin, else `origin + "/"`.

`sw.ts`: `install` calls `skipWaiting` and `activate` calls `clients.claim`; `push` calls `showNotification`; `notificationclick` focuses a window and navigates it, or opens one.

**The outbox (`outbox.ts`):**
- `interface OutboxStore { all(): Promise<Share[]>; put(s): Promise<void>; remove(id): Promise<void> }`.
- `openIdbOutbox()` uses database `drop`, store `outbox`, keyPath `id`.
- `drainOutbox(store, sink, locks = navigator.locks)` holds the lock `drop-outbox` and takes entries oldest first:
  - **A `failed` entry:** `sink.toast(SHARE_FAILED)`, then removed. The sentence lives in `api/deliveries.ts`: "Drop could not take that share. Open Drop and send it with +."
  - **Text, url and title:** joined into one text (the url alone when the text already contains it), posted to the **feed**, and removed on 201.
  - **Files:** sent to the feed through `sink.sendFiles(files)`. The entry is removed on `sent` or `refused` (a 4xx other than 401, 428 or 429, or a local refusal) and kept on `retry` (signed out, network, page closed).
- The page drains the outbox on start and on `visibilitychange` to visible.
- `ComposerApi` gains `sendFiles(files: File[], to: Target): Promise<"sent" | "refused" | "retry">`, built on the composer's `start` so that pending cards show.

**Elsewhere:**
- **Signing in again.** In `display-mode: standalone`, `SignedOutBanner`'s button calls `location.assign("/")` instead of `window.open`, with the line "Uploads in progress start again after you sign in."
- **Device name.** `describeUserAgent(ua, maxTouchPoints, standalone = false)` names the browser "app" when standalone, as in "iPhone – app". The Safari tab and the Home Screen app are separate devices.
- **Installing.** When not standalone, Settings → This device offers an "Install Drop" button if `beforeinstallprompt` was captured (in `main.tsx`). Otherwise it shows: "On iPhone: Share → Add to Home Screen. On Android: Chrome's menu → Install app."
- **Registration.** `main.tsx` registers `/sw.js` at scope `/` when `serviceWorker` exists and `import.meta.env.PROD` is set.

**Tests:**
- `handlers.test.ts`: `navigation_passes_opaque_redirect_through` (the fake's response, not the shell); `navigation_passes_401_and_500_through`; `navigation_serves_shell_only_when_fetch_throws`; `api_requests_are_not_taken` (null for `/api/v1/items`, a POST, another origin); `nothing_under_api_or_downloads_is_ever_cached`; `share_post_goes_to_outbox_and_redirects_303`; `share_formdata_failure_records_failed_entry`; `stale_assets_pruned_after_new_shell`; `shape_and_click_target` (a foreign `navigate` becomes the origin root).
- `outbox.test.ts`, with an in-memory store and fake `locks`: `text_and_url_posted_once_as_one_item`; `files_sent_to_feed_whatever_the_to_choice`; `entry_kept_on_retry_removed_on_sent_or_refused`; `two_drains_at_once_send_once`; `failed_entry_toasts_and_is_removed`.
- `Composer.test.tsx`: `sendFiles_reports_outcome`.
- `Shell.test.tsx`: `standalone_sign_in_navigates_in_place`.
- `tests/test_static.py`: `test_sw_and_manifest_no_cache` and `test_manifest_content_type`.
- `e2e/app.spec.ts`: The manifest link carries `use-credentials`, and the manifest parses with its `share_target`; The worker controls the page after one reload; An offline reload (`context.setOffline(true)`) still renders the shell; After browsing and downloading, `caches` holds no `/api/` URL; An HTML form POST of two files and a text to `/share-target` lands as one `files` item and one text item **in the feed**, although "To:" was set to a machine.

---

### Task 4 — Notifications switch, phones in the picker, Save through the share sheet (web)

`risk: low` · `model: opus`

**Files:**
- New: `web/src/push/push.ts`, `settings/Notifications.tsx` and `lib/shareFile.ts`.
- Changed: `picker/target.ts`, `picker/ToPicker.tsx`, `feed/ItemActions.tsx`, `settings/Settings.tsx`, `api/deliveries.ts` and `styles.css`.
- Tests: `push/push.test.ts`, `settings/Notifications.test.tsx`, `lib/shareFile.test.ts` and `e2e/phone.spec.ts`, plus additions to `target.test.ts`, `ToPicker.test.tsx`, `ItemCard.test.tsx` and `styles.test.ts`.

**Push (`push.ts`):**
- `turnOn()` runs in this order:
  1. `Notification.requestPermission()`, as the **first statement**, with nothing awaited before it.
  2. `GET /push`, then `serviceWorker.ready`, then `pushManager.subscribe({userVisibleOnly: true, applicationServerKey})`.
  3. `PUT /push/subscription`.
- `turnOff()` unsubscribes, then sends `POST /push/unsubscribe`.
- `state()` is `"unsupported" | "needs-home-screen" | "denied" | "off" | "on"`. `needs-home-screen` means iOS, not standalone, and no `PushManager`.

**Settings → This device → Notifications:** a switch (a `button` with `aria-pressed`), one line per state (the sentences live in `deliveries.ts`), and "Send a test notification" while it is on.

**Phones in the picker:**
- `Target` gains `{kind: "phone"; id; name}`:
  - `targetLabel` returns "To: <name>";
  - `targetLine` returns the existing notify line;
  - `deliverBody` returns notify;
  - `revalidate` and `readStored` accept a live `phone`.
- `ToPicker` adds "Phones and tablets" after the machines: one row per `kind === "phone"`, with a single "notify" button and no presence dot. "Send this item to" lists them too.
- Their receipt is the existing "Shown on <name> with a notification".

**Save (`shareFile.ts`):**
- It exports `canShareFiles()` and `fetchAsFile(item, entry): Promise<File>`.
- On the phone layout, when `canShareFiles()`, Save in `ItemActions` becomes a button:
  - The first press fetches the file and calls `navigator.share({files})` at once.
  - On `NotAllowedError` (the activation was spent), the button becomes "Share <name>", holding the file, and the next press shares it.
  - `AbortError` is silent.
- Everywhere else it stays the download link.

**Tests:**
- `push.test.ts`: `permission_requested_before_any_await` (call order); `denied_permission_subscribes_nothing`; `turnOff_unsubscribes_then_tells_server`; `state_needs_home_screen_on_ios_safari_tab`.
- `Notifications.test.tsx`: `switch_reflects_server_subscribed`; `test_button_only_when_on`.
- `target.test.ts`: `phone_target_round_trips_storage`; `phone_gone_falls_back_to_feed`; `deliverBody_phone_is_notify`.
- `ToPicker.test.tsx`: `phones_listed_after_machines_notify_only`.
- `ItemCard.test.tsx`: `phone_save_shares_file_when_supported`; `phone_save_second_tap_after_not_allowed`; `save_is_download_link_without_share`.
- `styles.test.ts`: `no_hover_rule_changes_display_visibility_or_opacity`.
- `e2e/phone.spec.ts`, at 390×844 with `hasTouch` and `isMobile`: Every visible control is at least 44 px tall in the feed, the menu sheet, the picker sheet, the preview and Settings; A text sent "To:" a registered phone shows "Shown on <phone> with a notification", and the phone's context shows it "for this device"; With `PushManager.subscribe` stubbed by `addInitScript` (endpoint `https://push.invalid/<id>`), turning the switch on makes `GET /api/v1/push` answer `subscribed: true`, and the test button reports 1 failed.

---

### Task 5 — Settings → Share from other apps (web)

`risk: low` · `model: opus`

**Files:**
- New: `web/src/api/shortcut.ts` and `settings/ShareFromApps.tsx`.
- Changed: `settings/Settings.tsx` (the section goes between Claude connector and Storage) and `api/deliveries.ts`.
- Tests: `settings/ShareFromApps.test.tsx` and `e2e/shortcut.spec.ts`.

It follows `Connector.tsx`, including its asking, focus and in-flight rules. Three parts:
1. **Cloudflare service token.** Client ID and Client Secret (`type="password"`, never filled back in), Save and Forget, and "Saved on <date>" or "Not set".
2. **Drop token for the Shortcut.**
   - Create, Replace and Turn off, with "last used".
   - After Create, a "Copy Drop token" button holds the token in memory only. The token is never rendered and is gone on reload.
   - The text reads: "Create it on the iPhone, then paste it into the Shortcut."
3. **On the phone layout only:** "Copy Client ID" and "Copy Client Secret". They read `GET /shortcut/cloudflare` on mount and keep the values in memory, so each copy happens inside its tap. On Android this whole section is the single line "Android needs none of this: share to Drop from any app."

**Tests:**
- `ShareFromApps.test.tsx`: `secret_never_in_the_dom` (`innerHTML` holds neither the secret nor the token); `copy_token_after_create_only`; `phone_copy_buttons_copy_inside_the_tap` (`clipboard.writeText` is called synchronously); `android_shows_one_line`; `bad_client_id_message_shown`.
- `e2e/shortcut.spec.ts`:
  1. Through the UI, with clipboard permission: save the values, create the token, and read it from the clipboard.
  2. POST an image through Node `http` to `/api/v1/ingest?name=IMG_0001.HEIC` (dev auth, so no JWT).
  3. The feed shows it from "iPhone Shortcut", with the same sha256 as the posted image.
  4. After Turn off, the same POST gets 401.
  5. No token is ever on screen.

---

### Task 6 — Docs, owner steps, version

`risk: low` · `model: sonnet` (the text is given by Tasks 1–5 and the checklist below)

**Files:** `docs/SETUP.md`, `README.md`, `docs/dev/backlog.md` and `CLAUDE.md`; the version goes to 0.5.0 with `uv version 0.5.0` (`pyproject.toml`, `uv.lock`).

**`docs/SETUP.md` gains Part J, "The phone app":**
- J1: install on Android.
- J2: install on the iPhone.
- J3: notifications. On Samsung, set Chrome's battery use to Unrestricted.
- J4: the service token, with a **Service Auth** policy on the existing Drop Access app (no new app, no bypass).
- J5: the Shortcut.
  1. Receive "Images, Media, Files, URLs, Text, Safari web pages" from the Share Sheet.
  2. Repeat with each item:
     - If it is a URL or Text: Get Contents of URL, POST, with JSON body `text`.
     - Otherwise: Get Name, then URL Encode, then Get Contents of URL `https://drop.example.com/api/v1/ingest?name=<encoded>`, POST, with Request Body File.
     - Both requests carry the headers `CF-Access-Client-Id`, `CF-Access-Client-Secret` and `Authorization: Bearer <Drop token>`.
     - Then get the dictionary value `error.message`, and if it has a value, Show Alert.
  3. Show Notification "Sent to Drop".
- J6: a `curl` check and a troubleshooting table.

**Other docs:**
- `README.md`: the phone parts of "Using the feed".
- `CLAUDE.md`: "Where things stand" says M4 is built, and the Layout lists `push.py`, `webpush.py`, `shortcut.py` and `web/src/sw/`.
- `docs/dev/backlog.md`:
  - Move the owner checklist to "For the owner to do".
  - Close the M4 line about `not_connector_safe`: no Shortcut delivery exists.
  - Keep `drop_post` to phones deferred (Decision 10).

**Tests:** none new. The controller runs the lint commands and checks Part J's commands against the routes in Tasks 1 and 2.

---

## Owner checklist (after the deploy)

**Cloudflare:**
1. Zero Trust → Access → Service credentials: create `drop-shortcut`.
2. On the existing Drop app, add a policy with action Service Auth that includes that token.
3. In Drop on the desktop, Settings → Share from other apps: paste the Client ID and the Secret, then Save. It should say "Saved on …".
4. Run:

   ```
   curl -si -X POST -H "CF-Access-Client-Id: …" -H "CF-Access-Client-Secret: …" https://drop.example.com/api/v1/ingest
   ```

   It should answer 401 `bad_token`. A `signed_out` instead means the JWT claim differs from what Cloudflare documents (Decision 4).

**Android tablet (Chrome):**
1. Sign in, then menu → Install app. Drop opens from the launcher in a standalone window.
2. Settings → Notifications on → Send a test notification. It should appear. Set Chrome's battery use to Unrestricted.
3. Share a photo from Gallery to Drop. It should be in the feed, with the same size as in Gallery.
4. Share a video of about 100 MB. It should appear, or the message "Drop could not take that share…" should show.
5. From the desktop, send a text "To: <tablet>". A notification should appear, and tapping it should open the item.

**iPhone:**
1. Safari → Share → Add to Home Screen. Open Drop from the Home Screen, sign in there, and name it ("iPhone – app").
2. Settings → Notifications → Allow → Send a test notification. It should arrive.
3. From the desktop, send a photo "To: iPhone". A notification should arrive. Then open it → Save → Save Image, and it should be in Photos.
4. After the Access session has expired, open the app. "Sign in again" should sign in inside the app.

**Shortcuts:**
1. Build "Send to Drop" following SETUP J5.
2. In the Drop app on the iPhone, Settings → Share from other apps: Copy Client ID, then Copy Client Secret, then Create Drop token → Copy. Paste each into its header in the Shortcut.
3. From Photos, share a photo → Send to Drop. It should say "Sent to Drop", and the feed should show it from "iPhone Shortcut". Its size should match the one in Photos' info; if it differs, Shortcuts converted it.
4. From Safari, share a page. A link item should appear.
5. Share a video over 99 MB. An alert should say it is too large for the Shortcut.

---

## Amendments by the controller (these win over the text above)

- **A1. A phone's receipt does not claim it was shown.** A notify delivery to a phone is stored
  `delivered` at once (Decision 7), but the push is best-effort. So the receipt for a phone
  reads "Sent to <name> as a notification." (a new sentence in `web/src/api/deliveries.ts`),
  not the machines' "Shown on <name> with a notification". The e2e line in Task 4 expects the
  new sentence.
- **A2. The device list says which devices can be notified.** Task 1: every row of
  `GET /api/v1/devices` gains `"push": bool` (the device has at least one push subscription);
  test `test_devices_list_says_which_have_push`. Task 4: in the picker, a phone with
  `push: false` shows the line "Notifications are off on this device" under its name; it can
  still be chosen (the item is marked for it in the feed); test
  `phone_without_push_says_notifications_off`.
- **A3. Reviews by risk.** Tasks 1, 2 and 3 get a task review. Tasks 4, 5 and 6 go straight to
  the one final whole-branch review.
- **A4. For M5.** A machine that runs an agent and whose browser has notifications on gets two
  notifications for one notify delivery (the agent's and the push). M5's item 5 turns browser
  push off by default there; M4 leaves it.
- **A5. A share waits for the owner's tap (replaces Decision 8).** Found while building Task 3:
  the worker cannot tell an Android share from a form another site submits to `/share-target`,
  so nothing from the outbox is sent by itself. The feed shows a "Shared to Drop" card per
  entry with "Add to feed" and "Discard". The worker also drops a share POST whose referrer is
  set and from another origin.
- **A6. A removed device loses its push subscriptions, and phones and browsers can be removed.**
  Found while building Task 1: `devices.revoke` took machines only, so a lost phone could never
  be removed and would keep receiving notices. Task 2: `revoke` also accepts `phone` and
  `browser` rows (never the connector's or the Shortcut's); it deletes their subscriptions in
  the same transaction. Task 4: each row under "Phones and tablets" gets the same Remove action,
  with the same confirmation, that a machine has.
- Decisions 1 to 7, 9 and 10 below are accepted as written; A5 replaces Decision 8.

---

## Decisions for the controller

1. **The Shortcut makes feed items only** (no `to`, deliveries or pin; its credentials sync through iCloud) · alt: `to=<machine>` under the connector's rules · if wrong: one extra "Send to…" tap; adding `to` later is small.
2. **The Shortcut's sender is one fixed row, "iPhone Shortcut"** · alt: the iPhone's own phone device · if wrong: its cards are not tinted "from this device" on the iPhone; renaming takes a migration.
3. **Drop stores the Cloudflare Client ID and Secret** (ID checked against `common_name`, secret kept only for the phone's Copy per UI §8; Forget clears both) · alt: the owner keeps the secret in a password manager · if wrong: one more low-value secret in the database and snapshots.
4. **Ingest takes raw bytes plus `?name=`, or JSON `{"text"}`, capped at 99,000,000 bytes; identity is `common_name`** (from Cloudflare's docs, not seen live) · alt: multipart, which needs `python-multipart` · if wrong: Task 2 gains a multipart branch.
5. **VAPID keys live in the database, not a file as in Factotum** (a restore brings keys and subscriptions back together) · alt: `push-keys.json` in the data folder · if wrong: none known.
6. **The notifier's cursor is in memory, from `last_seq()`** · alt: a persisted cursor · if wrong: an event just before a restart is never pushed.
7. **A notify delivery to a phone is `delivered` at creation** · alt: pending until the phone sees it · if wrong: "Shown on <phone> with a notification" can claim a notification that never arrived.
8. **An Android share always goes to the feed**, whatever "To:" says (it starts in another app) · alt: stage it in the composer until Send · if wrong: one extra tap.
9. **Hand-written service worker in a second Vite build, runtime shell cache** (spec §8 names `vite-plugin-pwa`) · alt: the plugin, bringing Workbox with unknown Vite 8 support · if wrong: ~150 lines of our own to maintain.
10. **`drop_post` to phones stays deferred** (names like "iPhone – app" fail the connector's `OUTSIDE_NAME`) · alt: a phone naming rule for the connector now · if wrong: Claude cannot notify a phone; the web app can.
