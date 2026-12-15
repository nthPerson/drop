# Drop — interface design for desktop and phone

**Status:** decided by the owner on 2026-12-14, through twelve choices, a pair of
clickable mockups and a colour theme the owner supplied. Nothing here is built yet beyond
what M0 already ships.

**Mockups:** <https://claude.ai/artifact/81VJXgQ6XKeLMXD3nj8L1K> (private to the owner).
Two boards, "Desktop browser" and "Phone app", each with working controls and a
Light/Dark tweak. The mockups are the reference for layout and wording; this document is
the reference for the decisions, for colour, and for anything the two disagree on. The
owner approved the layout as drawn and then replaced the colours with the Harbor Blue
theme (`docs/design/harbor-blue-theme.md`, applied in §5.1).

**Relation to the main spec.** This refines §8 ("Web and phone app") of
`2026-12-14-drop-design.md`. It changes one thing there: the composer's row of target
chips becomes a single "To:" picker (decision 4). Everything else in the main spec
stands, including the data model, the delivery rules and the security rules.

## 1. Intent

M0 shipped a working feed with a plain look. The remaining milestones each add interface
(receipts, targets, notifications, search), and without a shared picture each would bolt
its piece on wherever it fit. This document fixes the shape of the whole interface once,
so each milestone builds its part into a known place.

## 2. How to use this document

Read §3 to §5 whenever you touch the web app. Then read the row for your milestone in
§9, which says which views and controls that milestone owns. §10 says what is left to
the builder and which calls were made without the owner.

## 3. Decisions

The owner chose each of these from options laid out side by side (§4).

| # | Question | Decision |
|---|---|---|
| 1 | Desktop layout | A left sidebar and the feed. The sidebar holds Feed, Pinned, the machines with online dots, the phones, Settings and a storage meter. Machines are also drop targets. |
| 2 | Phone navigation | The feed and the composer are the whole screen. One button in the top bar opens a sheet with devices, Pinned and Settings. No tab bar. |
| 3 | Item style | Full-width cards, all on one side, sender name on top. Not chat bubbles. |
| 4 | Choosing a target | One compact "To: Feed" button above the composer. It opens a list of machines with their online state and folders. On desktop you can also drag onto a machine in the sidebar. |
| 5 | Extra views | All four: search and filters, item preview, a page per machine, a Pinned view. |
| 6 | Look | Quiet and native: system fonts, follows the system's light or dark setting. Colours are the owner's Harbor Blue theme: neutral large surfaces, stronger blues kept for actions and focus. |
| 7 | Gestures | Buttons only. No swipe actions. Every action is a visible button or sits in a menu. |
| 8 | Items sent to this device | Highlighted in the one feed: accent border, a "for this device" label, and an unread dot until seen. No separate inbox. |
| 9 | Items sent from this device | Their cards are tinted with Harbor Blue's `sent` colour; every other card uses `received`. The layout does not change: all cards stay on one side. |
| 10 | "notify" on an item already in the feed | Allowed. The server gains a small action that points a device at an existing item: it is highlighted there and raises a notification. The Claude connector does not get this action. |
| 11 | When an item counts as seen | When its card has been on screen for two seconds in a focused window, or as soon as any of its buttons is used. |
| 12 | PDF and text preview | Not offered. Only pictures, audio and video show in place; the server's inline list and the main spec's security section stay as written. |

Anti-goals, from the choices that were turned down: Drop must not look like a chat app,
must not hide actions behind gestures, and must not split the feed into several lists.

## 4. Approaches considered

- **Desktop layout.** Sidebar and feed (chosen); a single centred column like the phone,
  with devices in a menu; three panes with a permanent preview on the right. The sidebar
  won because the machines are things you send to, and they should stay visible and be
  drop targets. Three panes was too much furniture for a feed that is usually glanced at.
- **Phone navigation.** Feed plus one sheet (chosen); a bottom tab bar (Feed, Devices,
  Settings); a slide-in drawer. A tab bar gives permanent space to screens that are
  opened rarely and takes it from the feed and the composer.
- **Item style.** Cards on one side (chosen); chat bubbles with your own items on the
  right; a dense table. Bubbles suit conversation and waste width on files; a table reads
  badly on a phone.
- **Target.** One "To:" picker (chosen); the chip row from the main spec; a target
  chosen after pressing Send. Seven chips do not fit a phone's width and the row grows
  with every device. Asking after Send adds a step to the commonest case, sending to the
  feed.
- **Look.** Quiet and native (chosen); a stronger brand colour and custom type; a dense
  "terminal" look. The app is a utility that sits beside other work.
- **Gestures.** Buttons only (chosen); swipe to pin or delete; long-press menus. Swipes
  cannot be discovered, clash with the browser's own back gesture, and have no desktop
  equivalent.
- **For this device.** Highlight in the feed (chosen); a separate "For me" tab; a banner
  at the top. One timeline keeps the order of events intact.

## 5. Rules that hold everywhere

### 5.1 Look: Harbor Blue

The palette is the owner's Harbor Blue theme. `web/src/styles.css` takes its role names
as the single set of custom properties, replacing M0's names (`--bg` → `--canvas`,
`--accent` → `--primary`, `--accent-text` → `--on-primary`, `--accent-soft` → `--selected`,
`--danger` → `--failed`; `--surface-2`, `--amber`, `--amber-soft` and `--pin` go away).
The app follows the operating system and reacts to a change while open; it has no
appearance setting, so there is no manual override and no theme switch. Set
`color-scheme` with the palette so native form controls and scrollbars match, and put
the palette in the first stylesheet so the first paint is right.

| Role | Light | Dark | Used for |
|---|---|---|---|
| `--canvas` | `#F3F6FA` | `#18212B` | behind the feed; icon tiles; the meter's track |
| `--surface` | `#FFFFFF` | `#202C38` | sidebar, bars, composer, sheets, menus, dialogs, preview |
| `--primary` | `#426990` | `#B8D8F5` | Send and other main actions; labels and icons of secondary actions; file icons; focus ring; unread dot and unread ring (amended 2026-12-15: the unread ring is --primary (owner decision; --selected was not visible against the card)); filled pin; selected chip |
| `--primary-hover` | `#345574` | `#D0E6FA` | a main action under the pointer |
| `--on-primary` | `#FFFFFF` | `#18212B` | label or icon on `--primary` |
| `--sent` | `#DCEBFA` | `#283F58` | cards sent from this device |
| `--received` | `#FFFFFF` | `#303D4A` | every other card |
| `--selected` | `#E5EFF9` | `#263B50` | the active sidebar row; hover on secondary actions; the "for this device" label (amended 2026-12-15: the unread ring is --primary (owner decision; --selected was not visible against the card)); a drop target |
| `--border` | `#D6DFE9` | `#394957` | dividers and card edges (decoration only); the fill of a disabled control |
| `--text` | `#202B38` | `#EAF1F8` | body text, names, every status word |
| `--muted` | `#505968` | `#B3C2D1` | time, size, placeholder, the outline of a field |
| `--online` | `#42865B` | `#89C99C` | presence: filled dot |
| `--offline` | `#828A96` | `#929BA8` | presence: hollow circle |
| `--connecting` | `#A47A29` | `#E0BD77` | a queued delivery; the marker on an item about to expire |
| `--transferring` | `#4779AA` | `#91BDE8` | upload and delivery progress |
| `--completed` | `#36805B` | `#83CBA6` | delivered; "Copied" tick |
| `--failed` | `#B45353` | `#E99A9A` | failed delivery; the icon on Delete |

Rules that come with it:

- **Status colours colour an indicator, never words.** Measured against every background
  they can sit on, `--text`, `--muted` and `--primary` reach 4.5:1 everywhere (the
  tightest is `--primary` on `--sent`, 4.7:1), but the status colours only reach the
  3:1 an icon needs. So a receipt is a coloured icon followed by words in `--text` or
  `--muted`, and Delete is a `--failed` icon with a `--text` label.
- **Presence dots sit on `--surface` only** (sidebar, picker, machine page). `--offline`
  drops below 3:1 on a tinted card.
- **`--border` never marks a control.** It is 1.1 to 1.8:1. A text field or select is
  outlined in `--muted`; an unselected chip likewise.
- **Main action:** `--primary` fill, `--on-primary` label, `--primary-hover` under the
  pointer. One per region: Send in the composer, the first action in the preview.
- **Secondary action** (Copy, Download, Send to…, Show files, Retry, Cancel, Add files,
  the "To:" button): no fill and no outline, label and icon in `--primary`, `--selected`
  fill under the pointer. In the mockups these are outlined grey buttons; build them
  this way instead.
- **Disabled:** `--border` fill, `--muted` label, no hover response, and the disabled
  state exposed to assistive technology.
- **Focus:** a 2 px `--primary` outline with a 2 px gap. Leave room for it where a
  container clips.
- **Active sidebar row:** `--selected` fill and a slim `--primary` marker on its leading
  edge; the presence dot stays separate from both.
- **Type chips:** the chosen one is `--primary` with `--on-primary`; the others have a
  `--muted` outline and a `--text` label.
- **Drop target:** `--selected` fill and a dashed `--primary` outline, with the app's
  existing words "Drop to send" (the theme's sample wording is "Drop to share"; Drop's
  verb everywhere is Send).
- **Motion and contrast:** honour `prefers-reduced-motion` (no animated progress or
  spinner; a static indicator) and `forced-colors` (let the system colours through).

System font stack. Card radius 14 px, controls 9 to 10 px. Icons are inline stroke SVG,
never emoji. State is never shown by colour alone: receipts differ by icon (tick, clock,
ring, triangle), an offline dot is hollow where an online one is filled.

Controls are at least 36 px tall on desktop and 44 px on the phone layout. Every control
is a real `button`, `a`, `input` or `select`. All of this is built with CSS classes; the
content security policy still forbids inline styles and scripts.

### 5.2 The item card

Top to bottom, the same on both layouts:

1. **Header.** Sender name (bold), time, then if the item is addressed to this device a
   "for this device" label and, until seen, an unread dot. On the right the pin toggle
   (outline star, filled when pinned). On desktop the expiry sits left of the pin; on
   the phone it moves to the right end of the action row to save width.
2. **Body.** Text: the text itself. Link, file, folder: a 40 px `--canvas` tile holding
   a `--primary` icon, the name in `--text`, and a line of type and size in `--muted`.
   A long file name keeps its extension visible when it is cut short. Image: a thumbnail (132 × 96 beside the name on desktop,
   full card width on the phone). The name and the thumbnail open the preview.
3. **Receipts**, one line each, newest last (§5.4).
4. **Actions.**

| Kind | Desktop | Phone |
|---|---|---|
| Text | Copy · Send to… · Delete | Copy · Send to… · ⋯ |
| Link | Copy · Open link · Send to… · Delete | Copy · Send to… · ⋯ |
| File, image | Download · Send to… · Delete | Save · Send to… · ⋯ |
| Folder | Show files · Download .zip · Send to… · Delete | Show files · Send to… · ⋯ |

On the phone "⋯" opens the preview, which holds every action including Delete. Delete
asks in place, replacing the action row with "Delete this item for every device?" and
Cancel / Delete. Feedback for Copy and Save is a word beside the buttons on desktop
("Copied", "Saved to Downloads") and a short toast above the composer on the phone.

**Colour.** A card sent from this device is `--sent`; any other is `--received`. Both
have a 1 px `--border` edge.

**Expiry.** "expires in N d" in `--muted`. In the last three days the words turn
`--text`, semibold, behind a small `--connecting` clock. "pinned" when pinned. (The
mockups draw this as an amber pill; the theme has no amber surface.)

**For this device.** The card's edge becomes `--primary` and the label appears
(`--selected` fill, `--text` words). While unread it also has a 3 px `--primary` ring
and a `--primary` dot (amended 2026-12-15: the unread ring is --primary (owner decision;
--selected was not visible against the card)). An item counts as seen once its card has been on screen for two
seconds in a focused window, or as soon as any of its buttons is used (decision 11).
Seen is kept per device on the server, so the badge agrees across reloads.

### 5.3 The "To:" picker

One button above the composer reads "To: Feed", "To: thinkpad › inbox" or "To: iPhone".
A line beside it (desktop) says what that means: "Every device sees it. Nothing is
written to disk." / "Written into that folder. Never overwrites a file." / "Shows on
that device with a notification. Nothing is written to disk."

The picker lists, in this order: Feed; each machine with its online dot and one button
per choice ("notify", then each of its folders such as "inbox" and "downloads"); each
phone and tablet (notification only). On desktop it is a popover above the button; on
the phone it is a bottom sheet. The choice sticks until changed.

The same picker, titled "Send this item to" and without the Feed row, opens from an
item's "Send to…".

Desktop only: dragging an item's card, or files from the desktop, onto a machine in the
sidebar sends to that machine's `inbox`. While a drag is in progress the machine rows
show a dashed outline and a hint line appears under them. Dropping files on the feed
sends them to the current "To:" target, with a "Drop to send" strip above the composer.

### 5.4 Receipts and progress

The icon carries the colour; the words are `--muted` (`--text` for a failure).

| State | Icon and colour | Wording |
|---|---|---|
| Uploading | bar in `--transferring` on a `--surface` track | a percentage when known |
| In progress | ring, `--transferring` | "Sending to lark-server:inbox…" |
| Queued | clock, `--connecting` | "Queued for thinkpad:downloads — thinkpad is offline" |
| Delivered | tick, `--completed` | "Delivered to thinkpad:inbox/build-output" — click or tap copies the path |
| Failed | triangle, `--failed` | "Failed on lark-server:inbox — <reason>" with a Retry button |
| Notification | tick, `--completed` | "Shown on mf-pc with a notification" |

Presence and delivery state are independent: an online machine can show a failed
delivery. A machine is online (filled `--online` dot) or offline (hollow `--offline`
circle); the word "offline" follows the name in lists, and the machine's page spells out
"Online now" or "Last seen …".

### 5.5 Getting around

The web app has no router today. Every view gets an address so the browser's Back button
and a phone's back gesture do the expected thing: Feed (the root), Pinned, a machine's
page, Settings, and an open preview. Opening a preview adds a history entry, so Back
closes it and returns to the same place in the list. Sheets and popovers (the picker,
the phone menu, "Add files") are not history entries. Hash addresses (`#/pinned`,
`#/machine/thinkpad`, `#/settings`, `#/item/<id>`) need no change to the server; path
addresses are fine if the builder also adds the static fallback.

### 5.6 What is not there yet is hidden

A control whose milestone has not landed is absent, never shown disabled. Until M2 a
card has no receipts, no "Send to…" and no "for this device" state, and the composer has
no "To:" row. The sender name is the item's `sender` device, which the API already
returns; "Show files" and "Download .zip" already work in M0. A phone gets no folder
entry in "Add files" because phone browsers cannot pick one; nothing else has to block it.

## 6. Desktop (900 px and wider)

```
┌ Drop    this device: mf-pc ┬ Feed  [search……] All Text Links Images Files Folders [From anyone▾]
│ ▣ Feed                  1  ├──────────────────── Today · Mon 14 Dec ────────────────────
│ ☆ Pinned                1  │ ┌ lark-server · 10:40  (for this device) •   expires in 30 d ☆ ┐
│ MACHINES                   │ │ [⛓] https://status.example.com/drop                          │
│ ▤ lark-server            ● │ │ [Copy] [Open link] [Send to…]                       Delete   │
│ ▭ mf-pc     this device  ● │ └───────────────────────────────────────────────────────────────┘
│ ▭ lark-dev               ● │ ┌ mf-pc · 10:51                              expires in 30 d ☆ ┐
│ ▭ thinkpad      offline  ○ │ │ [▯] meeting-notes.txt   Text file · 4 KB                      │
│ ▭ thinkpad-wsl  offline  ○ │ │ ◷ Queued for thinkpad:downloads — thinkpad is offline         │
│ PHONES AND TABLETS         │ │ [Download] [Send to…]                               Delete   │
│ ▯ iPhone                   │ └───────────────────────────────────────────────────────────────┘
│ ▯ Tab S10                  ├──────────────────────────────────────────────────────────────
│ ≡ Settings                 │ [To: Feed ▾]  Every device sees it. Nothing is written to disk.
│ Storage      2.1 of 20 GB  │ [+ Add files] [Type, paste or drop anything…          ] [Send]
└────────────────────────────┴──────────────────────────────────────────────────────────────
```

- **Sidebar**, 264 px, fixed. "Drop" and "this device: <name>"; Feed (with a count of
  unread items addressed to this device); Pinned (with a count); Machines; Phones and
  tablets; then, pinned to the bottom, Settings and the storage meter. A machine row
  opens that machine's page. Phones and tablets are listed but have no page.
- **Main column.** A bar with the view's title and, in Feed and Pinned, the search field,
  the type chips and the sender filter. Below it the feed, cards centred at up to
  780 px. Below that the composer, which stays in place while the feed scrolls.
- **Composer.** "To:" row, then "Add files" (a menu: Photos, Files, Folder), the text
  field and Send. Enter sends, Shift+Enter makes a new line.
- **Preview** opens as a panel 480 px wide on the right, over a dimmed page.

## 7. Phone (under 900 px, and the installed app)

```
┌──────────────────────────────────────┐   The ≡ button opens a bottom sheet:
│ Drop  this device: iPhone      ⌕  ≡  │     Pinned (count) · Settings
├──────── Today · Mon 14 Dec ──────────┤     Machines (dot, "offline"; opens its page)
│ ┌ lark-server · 10:40 •           ☆ ┐│     Phones and tablets
│ │ (for this device)                 ││     Storage meter
│ │ [⛓] https://status.example.com/…  ││
│ │ [Copy] [Send to…] [⋯]  expires 30d││   The ⌕ button opens a panel under the bar:
│ └───────────────────────────────────┘│     search field, type chips (scroll sideways),
├──────────────────────────────────────┤     sender filter and a result count.
│ [To: Feed                          ▾]│
│ [+] [Type or paste anything…] [Send] │
└──────────────────────────────────────┘
```

- The top bar shows "Drop" and the device name in the feed. In every other view (Pinned,
  a machine, Settings) it shows a back arrow and the view's name.
- "+" opens a small menu: Photos, Files, and the line "Folders can only be sent from a
  computer."
- The picker, the menu and "Send to…" are bottom sheets over a dimmed screen, each with a
  close button; tapping the dimmed area also closes them.
- The preview is a full screen with a back arrow, not a sheet.
- No tab bar, no swipe actions, no pull-to-refresh requirement.

## 8. Views

- **Feed.** Newest at the bottom, day separators ("Today · Mon 14 Dec"), opens scrolled
  to the newest item.
- **Pinned.** The same cards, filtered to pinned items, same order. Empty state: "Nothing
  is pinned. Pin an item to keep it past 30 days."
- **Search and filters.** Filter the list in place; they apply to Feed and Pinned alike.
  Type chips are single-choice: All, Text, Links, Images, Files, Folders. The sender
  filter is a select, "From anyone" first. A result count and a Clear button appear
  while anything is filtering. Empty state: "Nothing matches. Clear the search or the
  filters to see everything."
- **Item preview.** The content (image at full width; full text; the link; a folder's
  file tree with sizes; for any other file an icon and the line "Pictures, audio and
  video are shown here. Other types are download-only."), then Details (name, type and
  size, expiry), then Deliveries (every receipt, or "In the feed for every device. Not
  sent to a folder."), then the actions. What is shown inline follows `INLINE_TYPES` in
  `drop/server/downloads.py`; this design does not widen that list.
- **Machine page.** Status ("Online now" / "Last seen 2 hours ago"), how its agent runs,
  a "Send something here" button (sets "To:" to that machine's inbox and returns to the
  feed), "Folders it accepts" (alias and path, read-only, with the note "These are set
  on the machine itself. Drop can only choose among them, and never overwrites a file
  that is already there."), and "Recent deliveries" to that machine.
- **Settings.** Sections appear as their milestones land: This device (name;
  notifications switch), Add a machine (one-time code and the `drop enroll` command),
  Claude connector (create or revoke the token, with the line "Claude can read the feed,
  post to it, and deliver to a machine's inbox folder. Nowhere else."), Share from other
  apps (phone only: the three values for the iPhone Shortcut, each with a Copy button
  and never displayed; a note that Android needs none of it), Storage.

## 9. What each milestone builds

| When | Interface work |
|---|---|
| Any time; needs no server change | The Harbor Blue palette and its rules (§5.1), including the `--sent` tint. The shell: the sidebar with Feed, Settings, the storage meter (`used_bytes` of `quota_bytes` from `/me`, as the rail shows today) and today's device list where Machines will go; on the phone, the top bar and the menu sheet. Addresses for views (§5.5). The card anatomy of §5.2 for what exists today (header, body, Copy/Download/Show files/Delete, expiry, pin). The item preview for images, audio, video, text and folder trees; a folder with more than 50 entries is fetched with `GET /items/{id}`, because the list leaves its entries out. Settings → This device (name) and Storage. |
| With the first server change to the item list | The Pinned view. The feed loads 50 items at a time and `GET /items` cannot filter, so a pinned item older than the loaded pages would be missing; Pinned needs a `pinned` filter on that route. M1 adds list filters for `drop ls --pinned --kind --from` anyway, so build Pinned with M1 unless the filter is added sooner. |
| M1 | Settings → Add a machine. |
| M2 | Sidebar machine list with online state; the "To:" picker; receipts; "Send to…", including "notify" on an existing item (decision 10: a new server action, owner-only, absent from the connector); machine pages; the "for this device" highlight, the seen rule and the unread count (seen is stored per device); drag onto a machine. The main plan's M2 step 6 says "target chips": build the picker instead. |
| M3 | Settings → Claude connector. Items posted by Claude show the sender "Claude (claude.ai)". |
| M4 | Install as an app; the notifications switch (Web Push); phones and tablets as targets in the picker; Save through the system share dialog; Settings → Share from other apps. Check every phone control is at least 44 px and that nothing needs a hover. |
| M5 | Notifications default to off in the browser on machines that run an agent, with the explanatory line under the switch. The tray and toasts are outside this document. |
| M6 | The search field, the type chips and the sender filter. All three query the server (text search is new in M6; type and sender filters exist from M1); filtering only the loaded pages would silently miss older items. |

The shell is built once, in the first row, and M2 fills in the part of the sidebar that
needs agents: the device list becomes Machines (with online dots and pages) and Phones
and tablets.

## 10. Open, and left to the builder

Nothing is waiting on the owner. The three questions that were open here were settled on
2026-12-14 as decisions 10, 11 and 12.

**Left to the builder:** component and file names; how the sidebar and sheets are
animated, if at all; the exact wording of failure reasons (they come from the agent);
how many receipts to show on a card before collapsing them into "and N more"; the
tablet layout between 600 and 900 px (the phone layout, wider, is acceptable).

**Calls made while drawing the mockups, not chosen by the owner:** the three-way choice
per machine ("notify" and one button per folder) instead of a second step; the unread
count on the Feed row; "⋯" on phone cards leading to the preview; expiry moving to the
action row on the phone; sub-folders of a root are not offered in the picker (the CLI
remains the way to name one); addresses for every view and for the preview (§5.5);
hiding rather than disabling what a later milestone brings (§5.6); building the sidebar
shell before M2 (§9).
