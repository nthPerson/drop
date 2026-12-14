## Recommendation

**Build Drop from scratch. Don't fork anything.** No existing project covers most of what's needed:
- **Cliff Drop** (MIT, SvelteKit) is the closest feed clone. It has a chat timeline, search, type filters, thumbnails, WebSockets and a 50 MB cap. It has no expiry, pin, share target, notifications, device registry, agent, CLI or MCP. It is tiny (4 stars, 27 commits).
- **Memos** has a timeline, attachments and a native MCP server. It has no devices, no push-to-machine, no expiry and no share target.
- **Taildrop** covers about half of push-to-machine. It is "public alpha", has no feed or history, has no documented folder support, and on Linux files are received as root.
- **AnyDrop, Milkbox and eigger/drop** each have 0 stars.
- **LocalSend, PairDrop and croc** are peer-to-peer and need both ends present.

What to borrow:
- **Pushbullet:** an item has an optional target device; no target means a broadcast.
- **Taildrop:** "Send with…" from the right-click menu, and an inbox folder on each machine.
- **croc:** conflict policies (prompt, overwrite, rename) and exclude flags for folders.
- **PsiTransfer:** resumable uploads, and downloading a batch as a zip.
- **LocalSend:** trusted devices skip the accept prompt.
- **Edge Drop:** a chat timeline that keeps originals byte-for-byte. The "original quality" is the thing people praised.

### Item types (one feed item each; the ~100 MB cap applies to the item's total size)
- **Text:** shown plain with clickable links, with a Copy button. Long text collapses with "show more". Text over 1 MB is stored as a `.txt` file item instead.
- **Link:** text that is a single URL. Shows a card (title, favicon, domain) with Open and Copy buttons. The card's preview is fetched later (Next).
- **Code snippet:** text with a language tag, set from ``` fences or by Claude. Shows syntax highlighting, Copy, and "Save as…" with a suggested filename.
- **Image:** the original is stored untouched. A thumbnail is generated, with EXIF rotation applied and HEIC converted for the preview only. Opens in a lightbox. Download always gives the original bytes.
- **File:** shows an icon, name, size and sha256, with Download. Browsers show inline previews of PDF, text, audio and video.
- **Multi-file batch:** one item with N children ("5 files, 23 MB"). Images show as a thumbnail grid. Children can be downloaded one by one, or all as a zip.
- **Directory:** stored as separate blobs plus a manifest of relative paths, modification times, the executable bit and empty folders. The feed shows a collapsible tree with file count and size. Browsers download it as a zip built on the fly. Agents rebuild the tree exactly.
  - **Sending:** the CLI or agent applies default excludes (`node_modules`, `.venv`, `__pycache__`, `.DS_Store`, `Thumbs.db`) and shows "excluded N files". Use `--no-default-excludes` and `--exclude` to change that.
  - **Symlinks:** never followed; they are listed as skipped.
  - **Receiving on Windows:** the agent cleans up names (`:?*<>|`, trailing dots, `CON`/`NUL`, case collisions, paths over 260 characters) and reports each rename in the receipt.
- **Folders from phones:** phones can't send folders. Desktop browsers can, through the folder picker or drag-and-drop.

### Send to a machine (what the user sees)
- **Composer target chip:** defaults to "Feed (all devices)". It can be set to one device, with an optional folder.
- **Folders:** each agent has a default inbox (e.g. `~/Downloads/Drop`) and a local allow-list of named roots ("downloads", "desktop", "projects"). The sender gives `root:relative/path` or a path inside an allowed root. The agent is the authority and refuses anything outside the allow-list. The server never decides where files land.
- **Phones and tablets have no agent.** "Send to iPhone" means a feed item plus a push notification to that device only. Phones can never be a folder destination.
- **Conflicts:** the default is rename (`name (1).ext`; a folder becomes `dir (1)`). Other options are `overwrite`, `skip`, `fail`, and for folders `merge`. Nothing is overwritten silently. Claude always gets the default.
- **Writes are atomic:** download to `.drop-partial` in the target folder, verify sha256, then rename.
- **Offline targets:** the item is queued on the server and the composer shows "queued, thinkpad last seen 3 h ago". Delivery is first-in, first-out on reconnect. The sender can cancel a pending delivery. If the item expires before delivery, it is marked "expired undelivered" and the sender is notified.
- **Receipts:** `queued → delivering → delivered (absolute path, any renames) | failed (reason) | cancelled`. They show as chips on the feed item and are returned to the CLI and MCP. `drop send --wait` blocks until a final state or a timeout.
- **Text or link sent to a machine:** a notification on that machine with Copy or Open. Text is saved as `.txt` only when a folder is given. Opening links automatically on arrival is a later feature, and it is never available to the remote connector.

### Pull (feed to machine on demand) — MVP
- `drop get latest|<id> --to .` and the matching MCP tool. Example: "grab the photo I just dropped from my phone".

### Feed behaviour
- **Layout:** newest at the bottom, chat style, with sticky day headers. Each item shows its sender: device name, or "Claude (claude.ai)", or "Claude Code @ lark-dev".
- **Composer:** drag and drop, paste (images, files, text), Enter to send, and an optional caption.
- **Filters:** by type, by sending or target device, pinned, undelivered or failed, and expiring soon.
- **Search:** full text over text bodies, captions, filenames, paths inside directory manifests, and link titles.
- **Pin:** pinned items never expire. When an item is unpinned, its expiry becomes the later of its original expiry and now + 7 days.
- **Expiry:** about 30 days from creation. An amber "expires in N days" badge appears in the last 3 days. There are no expiry notifications.
- **Delete:** immediate, with a 10-second Undo toast. Items can't be edited apart from pin and caption.
- **Read state:** each device keeps an "unread since this device last opened Drop" cursor rather than per-item marks. Items a device sent itself are always read. The unread count is shown with the Badging API where it is supported (support is unverified).
- **Copy buttons:** on text, code and link URLs, and "Copy image" for images. Every item also has a "Copy link to item"; the link is only useful to the owner, because it sits behind Access.
- **Selection:** multi-select to pin or delete several items.

### Notifications
- Each device has two toggles:
  - "Items sent to this device": on by default.
  - "All new feed items from other devices": on by default, which matches Edge Drop.
- **Never notified:** the sending device itself.
- **Always notified:** delivery failures and expired-undelivered items, to the sending device.
- **One notification per item, not per file.** Bursts within about 10 seconds are merged using a notification tag.
- **Actions:** Copy (text), Open (link), "Show in folder" (file delivered by an agent, as a Windows toast from the agent), and Open in Drop.
- **Channels:**
  - Phones, tablets and browsers: Web Push. Factotum already runs declarative Web Push with VAPID and could be reused (`factotum/app_push.py`, `factotum/webpush.py`).
  - Desktops: the agent shows a native toast.

### Claude features (product level)
- **Claude Code (local):**
  - Send a file, folder, text or snippet to the feed or to a device, with a folder and a conflict policy.
  - List devices with online status and last-seen time.
  - List and search the feed.
  - Get an item into a local path.
  - Check status, wait, or cancel.
- **claude.ai remote connector:**
  - Send text, links, snippets, and text files Claude writes itself (content passed as a string).
  - Read and search the feed, and see devices and delivery status.
  - Deliveries go only to the target's inbox root.
  - **File bytes can't move through a personal connector.** Claude's file-transfer extension is beta, and it only works for connectors listed in the Connectors Directory with hosts Anthropic has approved. A connector added by URL gets no files and no error. Files therefore stay CLI or web only, and the connector returns item links.
- **Labels:** every item Claude creates carries a "via Claude" label.

### Phone share sheet
- **Android:** a PWA with Web Share Target.
- **iPhone:** iOS still has no Web Share Target. WebKit bug 194593 is still NEW, with its latest comment on 2026-12-04. Ship an Apple Shortcut ("Send to Drop") that posts to the API. That needs a credential path from the security area (an Access service token, or over Tailscale).

## Decisions
- **Adopt or fork vs build** → Build. Forking Cliff Drop was rejected: a different stack, and it lacks devices, agents, expiry and MCP, so it would mostly be a rewrite. Memos and its MCP was rejected because it is a notes app and doesn't fit devices or delivery.
- **Push-to-machine transport** → Server queue plus our own agent. Taildrop was rejected: alpha, no history or receipts, files received as root on Linux, no folder support documented. LocalSend was rejected: same LAN only, and the receiver app must be running.
- **Targeting model** → Every item lands in the feed, with an optional single target device (Pushbullet style). Separate "messages" and "deliveries" were rejected because they would split history.
- **Default conflict policy** → Rename. Overwrite was rejected because it destroys data silently. Prompt was rejected because nobody may be at the machine.
- **Folder storage** → Blob per file plus a manifest. Storing a tar blob was rejected because it can't be searched or previewed and doesn't allow per-file dedupe or resume.
- **Read state** → A cursor per device. Per-item, per-device marks were rejected as extra state that brings little benefit for one user.
- **iOS share sheet** → An Apple Shortcut. A native iOS app was rejected as too heavy for one user.

## Risks and gotchas
- **Cloudflare's request body limit is 100 MB on Free and Pro, so a ~100 MB item will fail as one request.** Mitigation: chunked, resumable uploads for every item (transport area).
- **The remote connector can't carry files.** Mitigation: say so in the tool descriptions, and return item links.
- **Delivering into WSL and Windows on mf-pc is ambiguous.** Mitigation: treat the WSL instance ("lark-dev") and the Windows desktop ("mf-pc") as separate devices, each with its own agent and roots.
- **Folder deliveries can be partial.** Mitigation: stage into `dir.drop-partial/`, then rename the whole folder at the end. Report per-file renames.
- **HEIC and Live Photos from the iPhone.** Mitigation: keep the original, convert for previews only, and offer "download as JPEG".
- **Notification noise with five or more devices.** Mitigation: per-device toggles and merged bursts.
- **Directory upload from mobile browsers doesn't work.** Mitigation: document that folders come from desktops, the CLI and agents.

## Build steps
1. Item and manifest data model: types, children, target, delivery state, expiry, pin. Needs the architecture decision on the database and storage.
2. Chunked, resumable upload plus finalisation with sha256. Needs the transport and Cloudflare area.
3. Feed API: create, list, search, pin, delete, download, zip on the fly.
4. Web feed UI: timeline, composer, paste and drag-and-drop, previews, copy buttons, filters, Undo.
5. Expiry sweeper with pin handling and the expiring-soon badge.
6. Device registry: last seen, online, per-device notification settings. Needs the auth and security area.
7. Agent core: register, receive queued deliveries, allowed roots, conflict policies, atomic writes, receipts.
8. Agent folder handling: rebuild trees, Windows name clean-up, default excludes when sending.
9. CLI: `send`, `get`, `ls`, `search`, `devices`, `status`, `--wait`, `cancel`. Needs step 7.
10. Claude Code MCP or skill wrapping the CLI. Needs the MCP area.
11. Remote connector tools (text, snippets, feed reading, status). Needs the MCP and Access area.
12. Web Push for PWAs; toasts and "Show in folder" from the Windows agent.
13. Android share target; iOS Shortcut.
14. Next: Windows "Send to" entry, paste hotkey, tray recents, link cards, read cursor and badges.

## Open questions for the owner
1. **Should Claude on claude.ai be allowed to deliver to any allowed root, or only to each machine's inbox folder?** This changes the connector's tools and the agent's policy.
2. **Default folder excludes:** skip `.git` too, or keep it as croc does?
3. **Should a text sent to a desktop also be saved as a file, or only shown as a notification with Copy?**

## Sources
- https://www.windowslatest.com/2026/08/29/microsoft-dumps-its-best-file-sharing-tool-for-windows-android-ios-called-edge-drop/
- https://piunikaweb.com/2026/08/31/edge-drop-removed-alternatives/
- https://www.edgedrop.app/blog/cliff-drop-qrdrop-flitdrop-vs-edge-drop
- https://github.com/RussellJapheth/cliff-drop
- https://github.com/darwintjoe/anydrop
- https://github.com/kypflug/milkbox
- https://github.com/eigger/drop
- https://github.com/schlagmichdoch/PairDrop
- https://github.com/schollz/croc
- https://github.com/psi-4ward/psitransfer
- https://github.com/stonith404/pingvin-share (archived 2025-06-29; successor smp46/pingvin-share-x, not checked)
- https://github.com/timvisee/send
- https://tailscale.com/kb/1106/taildrop
- https://userbase.kde.org/KDEConnect
- https://magic-wormhole.readthedocs.io/en/latest/welcome.html
- https://docs.pushbullet.com/
- https://www.usememos.com/docs/integrations/mcp (from search snippet only)
- https://telegram.org/blog/new-saved-messages-and-9-more (from search snippet)
- https://support.signal.org/hc/articles/360043272451 (from search snippet)
- LocalSend: https://github.com/localsend/localsend and https://ubuntuhandbook.org/index.php/2026/11/localsend-1-19-0-released-with-rpm-package-for-fedora-rhel-opensuse/ (folder support taken from secondary sources; unverified)
- https://claude.com/docs/connectors/building/files.md
- https://bugs.webkit.org/show_bug.cgi?id=194593
- https://developers.cloudflare.com/workers/platform/limits/
- https://developer.mozilla.org/en-US/docs/Web/API/Badging_API (iOS and Android support unverified)
- Local files: /home/robert/factotum/factotum/webpush.py, /home/robert/factotum/factotum/app_push.py, /home/robert/factotum/README.md (grep only)