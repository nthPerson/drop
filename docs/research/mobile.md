## Recommendation

**What each device gets in the MVP**
- **Android tablets (Chrome 159+):** the full experience. The app is installed from Chrome and shows up in the system Share sheet for files, images, text and links through `share_target`. It also gets Web Push, resumable uploads, and items delivered to the device through push.
- **iPhone 12 Pro (iOS 26/27):** an installed Home Screen web app for the feed, sending, pasting, the photo picker, Web Push and "Save/Share" of received items.
  - Share-sheet sending uses an **Apple Shortcut** ("Send to Drop") instead. iOS still ignores `share_target` (WebKit bug 194593, open since 2019; caniuse shows no support through iOS 27.2).
  - The iPhone gets no background uploads: an upload pauses when the app is closed and resumes the next time it is opened.
- **Desktop browsers:** the full web app with drag-and-drop of files and whole folders, a paste anywhere, and folder picking. The tray icon, right-click menu and hotkey come from the desktop agent, not the browser.

**Front end.** React 19 + TypeScript + Vite + `vite-plugin-pwa` (injectManifest, hand-written `sw.ts`). This is the same toolchain as Car Sounds (`/home/robert/Car-Sounds/vite.config.ts`).
- No router library beyond a small hash/route switch. Use TanStack Query for the feed and `tus-js-client` for uploads (or a small custom chunker if the server side picks its own protocol).
- `vite build` produces static files that the Drop server serves **from the same origin** as `/api`, built inside the Docker image. Nothing is cross-origin, so no CORS and no Access preflight problems.

**Service worker: narrow on purpose.**
1. `POST /share-target`: read `formData()` and put the files and text into an IndexedDB "outbox". Answer `Response.redirect('/?share=<id>', 303)`. Access never sees this POST, so an expired session cannot lose the share; the page signs in, then finds the outbox entry.
2. Navigations: network-first with `redirect:'manual'` passthrough. Serve the precached shell **only when the network throws** (offline), never when the network answered with a redirect or an error. Intercepting navigations breaks Access's login redirect: Car Sounds hit this, and there are community incident write-ups.
3. `push` and `notificationclick` handlers.
4. Precache only the app shell and icons. Never cache `/api` responses or item contents in Cache Storage (everything is private). The outbox is the only stored data; it is cleared after upload and by "Forget this device".

**Cloudflare Access with an installed app (known fixes).** Several of these are already proven in Factotum's `docs/conventions/notifications.md`.
- Use `<link rel="manifest" crossorigin="use-credentials">`, or Access answers the manifest with its login page.
- Inline the `apple-touch-icon` as a data URI: iOS fetches it without the cookie.
- Send `X-Requested-With: XMLHttpRequest` on every `/api` fetch, so an expired session returns **401 instead of a 302**. Also treat `opaqueredirect` (fetch with `redirect:'manual'`) and 401/403 as "signed out", and show a "Sign in again" banner that does a top-level reload. Uploads pause at that point and resume from the server-reported offset.
- Set the Access application session to **1 month** (the maximum) and the global session to match.
- iOS sends the cross-origin login through Safari View Controller inside the app. A Home Screen app has its own cookie jar, separate from Safari, and is exempt from the 7-day ITP cap. Sign in once inside the installed app.
- Never put `/sw.js` or app routes in an Access Bypass.
- Cloudflare's 100 MB per-request body limit on Free/Pro means **chunked uploads of 8 MiB** for everything, not only large items.

**Screens**
- **Phone (one column, chat-style like Edge Drop, newest at the bottom):**
  - Top bar: "Drop", this device's name, a search icon and settings.
  - Day separators in the feed.
  - Composer pinned to the bottom:
    - a **target chip row** above the input: `Feed` (default) · `lark-server` · `thinkpad` · `mf-pc` · `iPhone` · `Tab S10`. Each chip has an online dot. Tapping a machine chip opens a folder picker with presets (Downloads, Desktop, Drop inbox) and recent paths.
    - a multi-line text field (URLs are detected automatically), a "+" sheet (Photos/Camera, Files, Folder where supported, Paste) and Send.
  - Pending uploads appear as cards with progress, pause and cancel.
- **Desktop (two columns):**
  - Left rail: devices (online/last seen, queued count), filters (All, Pinned, Images, Files, Links, Text), and storage used.
  - Right: the feed and composer.
  - The whole window is a drop zone with an overlay ("Drop to send to: Feed ▾"). Ctrl/Cmd+V anywhere attaches the clipboard to the composer. Enter sends and Shift+Enter adds a new line.
- **Item cards:**
  - Header: source device icon and name, time, and target pills with receipt state: queued (clock), delivered ("saved to thinkpad:~/Downloads/x.pdf", tap to copy the path), failed (reason and Retry).
  - Body by type:
    - text: wrapped, with Copy
    - link: domain and title, using metadata fetched by the server if the server area adds it
    - images: thumbnail grid, tap for a full-screen viewer
    - video/audio: inline player (needs HTTP range support)
    - file: icon, name, size, Download and Share
    - folder bundle: name, N files, total size, an expandable tree, and "Download .zip" (zip streamed by the server)
  - Footer: expiry badge ("expires in 12 d", amber under 3 days), pin toggle (pinned means no expiry), and a ⋯ menu (Send to machine…, Delete).
- **Search:** a text query plus filter chips (type, device, pinned, date range), answered by the server.

**Send-to-machine flow.**
1. Choose items, either in the composer or with "Send to machine…" on an existing card.
2. Pick a target chip, then a folder (a default per agent, remembered).
3. Send creates the item plus a delivery record. The card shows "queued" until the agent reports back, then "delivered" with the final path, or "failed".
4. Browser and phone targets get a Web Push notification, and the item is highlighted "for this device".

**First run and device identity.**
1. On first load, a sheet asks "Name this device", prefilled from User-Agent Client Hints or the user-agent string (e.g. "Galaxy Tab S10 FE – Chrome").
2. The app calls `POST /api/devices`, which returns a `device_id` and a device secret. The secret goes into IndexedDB plus an HttpOnly `drop_device` cookie.
3. The app calls `navigator.storage.persist()` and offers "Turn on notifications". The permission request must be the first call in the tap handler; an `await` before it makes iOS refuse.

Access remains the authentication. The device identity is for attribution, targeting, push and receipts. On iOS, a Safari tab and the Home Screen app are separate storage, so they register as two devices; the app should tell the owner to use the installed app.

**Receiving on a phone.**
- "Save/Share" uses `navigator.share({files})` with a blob fetched before the tap, so iOS can offer Save Image or Save to Files.
- Otherwise it falls back to opening the file URL. `<a download>` inside an iOS standalone app is unreliable; this needs a device test.

**iPhone Shortcut** (generated from a Settings page that shows the values to paste):
- Show in Share Sheet; accepts images, media, files, URLs, text and Safari pages.
- Optionally asks for a target: "Choose from List", filled from `GET /api/targets` JSON.
- Repeats over each item with "Get Contents of URL": a POST with a **Form** body (file plus `target`, `path`, `text`). Headers:
  - `CF-Access-Client-Id` and `CF-Access-Client-Secret` (a dedicated Access service token)
  - `Authorization: Bearer <device token>`
- Uses a separate Access application on the path `/api/ingest/*` (path-specific apps take precedence) with a **Service Auth** policy.

## Decisions
- Share sheet on iOS → Apple Shortcut over the public hostname with an Access service token and a Drop device token.
  - Rejected: a native share extension. It needs the paid $99/yr Apple Developer Program and Xcode on a Mac (the owner has none). Free profiles expire in 7 days.
  - Rejected for now: a Tailscale-only Shortcut (the Tailscale Connect action, then POST to the tailnet). It needs the VPN up, and iOS allows only one VPN with On Demand at a time. Keep it as a fallback if the owner won't put the service token on the phone.
- Front-end stack → React + Vite + TS + vite-plugin-pwa, served as static files by the API server.
  - Rejected: Next.js (SSR and a second server add nothing for a private SPA and complicate the service worker and Access).
  - Rejected: Svelte/Preact (smaller, but a new toolchain for one maintainer).
- Service worker scope → share-target POST, an offline-only shell fallback, and push.
  - Rejected: Factotum's "no fetch handler" rule (share_target requires one).
  - Rejected: Workbox navigation routes (they break the Access redirect).
- Uploads → resumable 8 MiB chunks, same origin.
  - Rejected: a single multipart POST (Cloudflare 100 MB limit, no resume on mobile).
  - Rejected: the Background Fetch API (Chrome's docs say it accepts no request bodies).
- Folders → upload files with `webkitRelativePath` / `webkitGetAsEntry()` paths into one bundle item, with the zip made by the server for browser download.
  - Rejected: zipping in the client (the agent should recreate the tree, and zipping is CPU-heavy on phones).
- Folder picking → `<input webkitdirectory>` everywhere (Safari iOS 18.4+, Firefox, Chromium) plus drag-and-drop entries.
  - Rejected: `showDirectoryPicker` as the main path (Chromium desktop only).
- Paste → the `paste` event's `clipboardData.files`/items as the main path, plus a Paste button using `navigator.clipboard.read()` where it exists (Safari shows its own Paste callout).
- Camera and photos → `<input type=file multiple accept="image/*,video/*">` without `capture`, plus a separate "Files" input with no `accept` to get originals.

## Risks and gotchas
- **Large Android shares (around 100 MB of video) buffered by `formData()` in the service worker could hit memory limits.** No documented limit was found. Mitigation: write to IndexedDB at once, test on the Tab S10 FE, and show an error if `formData()` throws.
- **iOS uploads stop when the app goes to the background** (no Background Sync or Fetch on iOS). Mitigation: resumable chunks, an outbox that resumes on `visibilitychange` and on launch, and a "Keep Drop open until sent" hint.
- **The Shortcut has to send one request per file and cannot chunk.** A file near 100 MB can hit a 413. Mitigation: the server returns a clear error and the Shortcut shows it. Send bigger files through the app.
- **Secrets in the Shortcut sync through iCloud.** Mitigation: a dedicated, revocable service token limited to `/api/ingest/*`, and a per-Shortcut device token that can be revoked in Drop.
- **Samsung battery optimisation delays or drops push.** Mitigation: send with `Urgency: high`, and tell the owner to set Chrome to "Unrestricted".
- **iOS push:** Home Screen only, one permission prompt (a refusal is final), Declarative Web Push on iOS 18.4+. Mitigation: reuse Factotum's push code and conventions (declarative payload plus a worker `shape()`, top-level `app_badge`, payload ≤ 3993 bytes, a host allow-list for endpoints).
- **HEIC photos from the iPhone won't display in Chrome.** Mitigation: the server generates JPEG/WebP thumbnails (a dependency on the server area).
- **iOS 26/27 standalone quirks:** no pull-to-refresh, keyboard overlap, `env(safe-area-inset-*)`. Mitigation: an explicit refresh control, refetch on focus, `viewport-fit=cover`.
- **Two origins (the public hostname and the tailnet name) would mean two installs and two push subscriptions.** Mitigation: install the app only from the public hostname; the tailnet is for agents and the CLI.

## Build steps
1. Scaffold the Vite + React + TS app with vite-plugin-pwa (manifest, icons, inline touch icon, manifest with `use-credentials`). Depends on the server serving static files.
2. API client wrapper with `X-Requested-With`, `redirect:'manual'`, signed-out detection and a re-sign-in banner.
3. First-run device naming and registration. Depends on the server's devices API.
4. Read-only feed with item cards per type, expiry and pin, using cursor pagination. Depends on the feed API.
5. Composer for text and links, plus the target chip row (targets API with online state, which depends on the agent area).
6. Chunked, resumable uploader and IndexedDB outbox with pending cards. Depends on the server's upload protocol.
7. File and photo pickers, paste, desktop drag-and-drop including folders (bundle item).
8. Send-to-machine folder picker and delivery receipt pills, updated live over SSE or WebSocket. Depends on the server events and agent receipts.
9. Service worker: the share-target POST to the outbox; `share_target` in the manifest (POST, multipart, `files` accepting MIME types and extensions).
10. Web Push: subscribe UI and worker handlers, reusing Factotum's push conventions. Depends on server VAPID sending.
11. Receive actions: Download, Share/Save (`navigator.share`), image viewer, media player (server range support), zip download.
12. Search and filters.
13. Settings: device list, rename, forget, "Set up iPhone Shortcut" page (mints a device token), notification test.
14. Access setup: app session of 1 month; `/api/ingest/*` Service Auth app plus a service token. Belongs to the security/ops area.
15. Device test matrix: iPhone 12 Pro (iOS 26/27), Tab S10 FE (Chrome), Windows Edge and Chrome.

## Open questions for the owner
- Is putting a Cloudflare Access service token in an iPhone Shortcut (synced through iCloud) acceptable? If not, the Shortcut goes over Tailscale instead, which means Tailscale must be connected when sharing.
- Is a native iOS app ever wanted? It needs a Mac or a cloud Mac CI, plus the $99/yr developer program. If yes, the API should be kept stable for it now.
- Which identity provider does Access use for this app (one-time PIN or Google)? Google sign-in inside an iOS standalone app is less proven than PIN and needs a device test.

## Sources
- https://developer.chrome.com/docs/capabilities/web-apis/web-share-target
- https://caniuse.com/mdn-manifests_webapp_share_target (shows desktop Chrome 89+ without an OS breakdown; ChromeOS-only per https://progressivewebapps.com/capabilities/share-target/, not verified on Windows)
- https://bugs.webkit.org/show_bug.cgi?id=194593 (cited via https://github.com/waiff/sreality/issues/1763, a secondary source)
- https://webkit.org/blog/16993/news-from-wwdc25-web-technology-coming-this-fall-in-safari-26-beta/
- https://webkit.org/blog/16535/meet-declarative-web-push/
- https://openpwa.net/reference/storage/home-screen-storage-isolation/
- https://developers.cloudflare.com/cloudflare-one/identity/service-tokens/
- https://developers.cloudflare.com/cloudflare-one/access-controls/access-settings/session-management/
- https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/cors/
- https://developers.cloudflare.com/cloudflare-one/access-controls/policies/app-paths/
- https://developers.cloudflare.com/workers/platform/limits/ and https://developers.cloudflare.com/support/troubleshooting/http-status-codes/4xx-client-error/error-413/
- https://tailscale.com/kb/1233/mac-ios-shortcuts/ and https://tailscale.com/kb/1291/ios-shortcuts
- https://support.apple.com/guide/shortcuts/apd58d46713f/ios (Form body for uploads: community reports, partly unverified)
- https://developer.apple.com/support/compare-memberships (TestFlight build expiry not verified)
- https://developer.chrome.com/blog/background-fetch (no request bodies; may be outdated)
- https://caniuse.com/native-filesystem-api, https://caniuse.com/input-file-directory (Android webkitdirectory behaviour not verified on a device), https://caniuse.com/async-clipboard, https://caniuse.com/web-share (file sharing support not shown there; iOS 15+ comes from memory, not verified), https://caniuse.com/background-sync
- Community reports on service workers locking out Access (secondary): https://levandor-docs.pages.dev/projects/levandor-crm/incident-2026-05-10-sw-cf-access-lockout, https://intercom.help/progressier/en/articles/7212325-troubleshooting-web-push-notifications-for-pwas-on-android
- Local: /home/robert/Car-Sounds/vite.config.ts, /home/robert/factotum/docs/conventions/notifications.md, /home/robert/factotum/web/sw.js, /home/robert/factotum/web/index.html, /home/robert/factotum/web/app.js (the `fetch` and signed-out handling)
- Not verified anywhere: HEIC transcoding by the iOS file picker, how `<a download>` behaves in iOS standalone mode, how long a Shortcut keeps running in the background, and any memory limit for share-target `formData()` on Android.