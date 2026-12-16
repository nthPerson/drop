# Drop

A self-hosted replacement for Microsoft Edge Drop: one private feed for passing text, links,
files and whole folders between your own devices.

Microsoft removed Edge Drop. This project puts the same idea on a machine you own: open the feed
in any browser, drop something in, and it is there on every other device a moment later. It is
built for **one person and their own devices**, not for sharing with other people.

It goes further than the original. A command line, `drop`, sends and fetches from any terminal,
and a Claude Code skill lets Claude Code do it for you. Each of your computers can run a small
agent, so something sent "to thinkpad" lands straight in a folder there. A Claude connector
lets Claude on the web, desktop and phone use the feed too.

## Status

| | |
| --- | --- |
| **Works today (M0 to M6)** | the server; the web app, in any desktop or phone browser; the `drop` command line on Linux and Windows; a Claude Code skill; an agent on each Linux and Windows machine that writes what you send to it into its folders, with a receipt; on Windows, a tray icon, pop-up notifications, "Send to" and a clipboard key (`drop install`, [docs/SETUP.md](docs/SETUP.md) Part K); a Claude connector for claude.ai, desktop and phone; Drop installed as an app on Android and iPhone, with notifications, sharing from other Android apps, and an iPhone Shortcut; search over titles, text and file names, with filters by type and sender, choices about which notifications a phone gets, and unread counts on the app icon and the tab |

## Contents

- [Using the feed](#using-the-feed)
- [Command line](#command-line)
- [Sending to a machine](#sending-to-a-machine)
- [Limits and lifetimes](#limits-and-lifetimes)
- [Run it on your own computer](#run-it-on-your-own-computer)
- [Host it](#host-it)
- [Operating it](#operating-it)
- [How it works](#how-it-works)
- [The API](#the-api)
- [Developing](#developing)
- [Roadmap](#roadmap)

## Using the feed

### Getting started

1. **Open your Drop address** in a browser. Cloudflare Access asks you to sign in; only the
   owner's email address gets through.
2. **Name the device** when asked ("Thinkpad", "iPhone"). Other devices show this name next to
   what you send. You do this once per browser.
3. **Send something.** Type or paste into the box at the bottom of the feed and press Enter.
4. **Open the same address on another device.** The item is already there, and anything you
   send from either side appears on the other without reloading.

On a desktop, the sidebar on the left holds the views (**Feed**, **Pinned**), the devices that use
your Drop, **Settings** and the storage in use. On a phone, the **Menu** button at the top opens
the same as a sheet.

### Sending

| To send | Do this |
| --- | --- |
| A note or a link | Type or paste, then **Enter**. **Shift+Enter** makes a new line. |
| Files or photos | Drag them onto the page, paste them, or use **Add files** (**Files** or **Photos**). |
| A screenshot or copied image | Paste it. |
| A folder | Drag it onto the page, or choose **Folder** under **Add files**. |

The box is in the feed. A file dropped or pasted in another view is sent all the same, and the
app switches to the feed to show it going up.

A folder keeps its structure, including empty sub-folders. These are left out on purpose, and
the feed tells you what it skipped: `.git`, `.hg`, `node_modules`, `.venv`, `__pycache__`,
`.DS_Store` and `Thumbs.db`.

Large uploads go up in pieces and show their progress. If the connection drops, the upload
carries on from where it stopped rather than starting again. Sending something the server
already holds (the same file twice, or an unchanged file inside a folder) skips the upload.

### Receiving

Each card shows who sent it, when, and when it expires, with the actions for its kind:

| On a card | What it does |
| --- | --- |
| **Copy** | copies a note or link to the clipboard |
| **Open link** | opens a link in a new tab |
| **Download** (**Save** on a phone) | downloads a single file |
| **Show files** | lists what is inside a folder, or the files sent together; each downloads on its own |
| **Download .zip** | downloads a whole folder as one zip, built as it downloads; the browser knows its size and shows progress |
| **☆ / ★** | pins the item so it never expires; click again to unpin |
| **Delete** | removes the item from every device, after asking |

On a phone a card shows **Copy**, **Save** or **Show files**; **More actions** opens the
preview, which has the rest.

**The preview.** Click an item's name or thumbnail to open it in a panel over the feed (the
whole screen on a phone), with its details and every action. Pictures, audio and video are shown
there; every other type downloads rather than opens, so nothing you received can run in the
page. Images get a thumbnail on their card.

### Searching and filtering

The bar above the feed (and above **Pinned**) has a search field, type chips and a sender select.

- **Search.** Type words: an item matches when its title, its text or a file name inside it
  contains every one of them, in any order, ignoring case. A word is matched as typed, as a piece
  of text: `invo` finds "invoice", and `*`, `OR` and quotes mean nothing special. A search is up to
  200 characters and 8 words. The results keep feed order, newest first, and the bar says how many
  there are ("1 item"). **Clear** brings the whole feed back where you left it. **Escape** in
  the field empties the text only; a chip or a sender still filters until you press Clear. Press **/** anywhere outside the box where you write to jump to the search field.
- **Chips.** **All**, **Text**, **Links**, **Images**, **Files** (pictures are files too) and
  **Folders**. The **From anyone** select lists the devices that exist now, with "iPhone Shortcut" for
  what the Shortcut adds; an item from a device that has been removed cannot be filtered by sender. A chip, a sender and a search combine: all of them must hold.
- **On a phone.** The magnifier in the top bar opens a panel with the same field, the chips
  (they scroll sideways) and the sender select; closing the panel clears the search and the
  filters and shows the whole feed.
- **What it does not search.** The inside of files (a PDF's words, a document's text), and the
  address bar: a search is not kept when you reload the page.

### Keeping things

Everything expires **30 days** after it was sent, and each card says when. **Pin** an item to
keep it until you unpin it; the **Pinned** view lists everything pinned. Expired and deleted
items are removed from the server, not just hidden.

### On a phone or tablet

Set-up is in [`docs/SETUP.md`](docs/SETUP.md), Part J.

- **Install it.** On Android, Chrome's menu, **Install app**. On an iPhone, Safari's **Share**,
  **Add to Home Screen**, then open Drop from the Home Screen and sign in there. It then opens in
  a window of its own.
- **Notifications.** **Settings**, **This device**, **Notifications** turns them on for that
  phone (on an iPhone, only from the Home Screen app). Once on, under **Notify this device about** two choices appear, and each
  is kept as soon as you tick or untick it: **Items sent to this device** (a notification when
  something is sent "To:" this phone) and **Deliveries it asked for that fail or expire**. Both start on, and each device sets its own, from that device. **Send a test
  notification** checks it. A
  phone shows in the **To:** picker under **Phones and tablets**; choosing it sends a
  notification, and the item stays in the feed. The receipt reads "Sent to <name> as a
  notification." A phone with notifications off says "Notifications are off on this device" in the
  picker. **Settings**, **Phones, tablets and browsers** removes a lost or replaced phone, and its
  notifications with it; installed again, it can take its old name. An Android tablet whose
  Chrome asks for the desktop site is still listed as a tablet.
- **Unread counts.** The number of items sent to this device that you have not seen shows on
  the installed app's icon (a notification also carries it), in the browser tab as "(2) Drop",
  and beside the title in the phone's top bar. It counts only items sent "To:" this device, and
  it goes when you have seen them. Where the system does not offer app icon badges, the icon
  stays plain and the rest works.
- **Share from other Android apps.** Choose **Drop** in the share sheet. Drop opens with a card,
  **Shared to Drop**; **Add to feed** puts it in the feed, **Discard** throws it away. Nothing is
  sent before you tap.
- **Share from the iPhone.** A Shortcut, **Send to Drop**, adds what you share to the feed (a
  photo or file, a web page as a link, text), up to 99 MB each. It needs a Cloudflare service
  token and a Drop token, both from **Settings**, **Share from other apps**; the steps are in
  SETUP J4 and J5. It only adds to the feed.
- **Save to Photos.** On an iPhone or iPad, **Save** on a card hands the file to the share sheet,
  which offers **Save Image**; if the share sheet refuses the file twice, **Save** becomes an
  ordinary download. On Android, **Save** downloads the file, as on a computer.

### Settings

| Section | What it does |
| --- | --- |
| **This device** | renames this browser, and turns on its notifications and offers to install Drop as an app; other devices show the name next to what you send. A machine keeps the name it was enrolled with. Its field **This browser is on** names the machine this browser runs on, if any: items sent to that machine are then marked "for this device" here ([In the web app](#in-the-web-app)) |
| **Add a machine** | makes a one-time code for enrolling the command line on a computer (see [Command line](#command-line)) |
| **Phones, tablets and browsers** | lists them, each with **Remove** (a lost or replaced phone stops being notified) |
| **Claude connector** | creates the token for Claude's connector, replaces it, or turns the connector off (see [Claude on the web and phone](#claude-on-the-web-and-phone-the-connector)) |
| **Share from other apps** | the iPhone Shortcut's Cloudflare values and Drop token (see [On a phone or tablet](#on-a-phone-or-tablet)); on Android it says none is needed |
| **Storage** | how much of the storage quota is in use |

Names are unique without regard to case, across browsers, phones and machines.

### If something looks wrong

- **"You're signed out"** means the sign-in session ended. Uploads pause; sign in again and they
  resume.
- **An item is missing on one device:** reload that tab once. Open tabs normally catch up by
  themselves within about 20 seconds.

## Command line

`drop` sends to the feed and fetches from it in a terminal, on Linux and Windows. It reaches the
server over your [Tailscale](https://tailscale.com/) network, not through Cloudflare, so it needs
no browser sign-in: each machine is enrolled once with a one-time code and keeps a device token
of its own.

### Install and enrol

1. In the web app, **Settings**, **Add a machine**, **Create a code**. It shows the code, then
   the install line and the enrol command, each of those two with a **Copy** button. The code
   works once, for ten minutes.
2. On the machine, with [uv](https://docs.astral.sh/uv/) installed and its tool folder
   (`~/.local/bin`) on `PATH`:

   ```bash
   uv tool install "nth-drop @ https://host.example.ts.net:8443/client/nth_drop-0.7.0-py3-none-any.whl"
   ```

   ```bash
   drop enroll --server https://host.example.ts.net:8443 --name <NAME> <CODE>
   ```

   ```bash
   drop doctor
   ```

   If the shell then says `drop` is not found, run `uv tool update-shell` and open a new
   terminal. [docs/SETUP.md](docs/SETUP.md), step G4, has blocks for Linux and Windows that also
   install uv and work in the same terminal.

`<NAME>` is lower-case letters, digits and hyphens (at most 63, not starting or ending with a
hyphen), and must not be another device's name, compared without regard to case. Enrolling
under a name a machine already holds is refused (`name_taken`) unless you add `--replace`, which
makes this machine take the other's place and signs the other out: use it when you reinstall a
machine or replace a lost one, and only after checking which computer holds that name. A
machine removed in the web app gives its name back: enrolling under it again needs no
`--replace`. `--replace` needs the 0.3.0 client; upgrade an older one first. A machine cannot be
renamed: remove it and enrol it under the new name. Without `--name` the machine is named after
its host name; WSL shares its Windows host's name, so inside WSL the default is `<host>-wsl`. On
Linux the token is kept in a file only you can read; on Windows, in Windows Credential Manager.
[docs/SETUP.md](docs/SETUP.md), step G4, has the details: per-system install commands, machines
reached over SSH, Windows sessions where Credential Manager is not available
(`DROP_TOKEN_STORE=file`), upgrading, and what to do about a lost machine.

### Commands

| Command | What it does |
| --- | --- |
| `drop send PATH...` | sends files and folders: the loose files named together are one item, and each folder is an item of its own. `--note T` gives each item a title, `--pin` keeps them, `--exclude PATTERN` leaves out matching names, `--to DEST` also delivers them to a machine ([Sending to a machine](#sending-to-a-machine)) |
| `drop text 'TEXT'` | sends a note or a link; `drop text -` reads it from stdin, which suits any text (single quotes only when it holds no `'`; never double quotes, where the shell expands `$` and backticks). `--pin` keeps it, `--to DEST` delivers it |
| `drop deliver REF --to DEST` | delivers an item already in the feed to a machine |
| `drop status ID` | shows where an item's deliveries have got to; ID is a delivery id or an item reference |
| `drop ls` | lists the feed, newest first. `--limit N` (1 to 100, default 20), `--kind text,link,file,files,dir,image`, `--from DEVICE`, `--since 2h` (or `30m`, `3d`, `2w`, a date or a time), `--pinned`, `--search WORDS` (every word must be in the title, text or a file name), `--before ID` (the `next_before` of the page before) |
| `drop show REF` | shows one item: its details, its files and its text |
| `drop get REF` | writes an item's files, or its text as a `.txt` file, into the current folder; `--out DIR` names another existing folder. `--allow-tool-files` lets an item named `CLAUDE.md`, `.claude`, `.vscode` and the like land directly in the `--out` folder, and lets an item make it a git repository; a project folder holding them never needs it, and it never allows writing into such a folder or a protected one, nor a dot name straight into your home folder |
| `drop pin REF`, `drop unpin REF` | keeps an item, or lets it expire again |
| `drop rm ID` | deletes an item for every device; it takes an id only, never `latest` |
| `drop machines` | lists the devices that use the feed; for a machine, whether its agent is online and the folders it accepts |
| `drop doctor` | checks the configuration, the server, the token, the version and the clock, and this machine's agent |
| `drop enroll CODE` | enrols this machine; `--replace` takes the place of the machine already enrolled under that name |
| `drop agent ...` | this machine's agent: its folders, its deny list, its other names and its service ([docs/SETUP.md](docs/SETUP.md), Part H) |

`REF` is an item id, `latest`, or `latest:KIND` such as `latest:image`.

- **What `send` leaves out.** `.git`, `.hg`, `node_modules`, `.venv`, `__pycache__`, `.DS_Store`
  and `Thumbs.db`, inside folders and also when you name one on the command line;
  `--no-default-excludes` sends them. Symlinks and special files are never sent. It tells you
  what it skipped. Files the server already holds are not uploaded again.
- **What `get` will not do.** It never overwrites: a name that is taken gets a number, such as
  `notes (1).txt`, and it tells you. It never sets an executable bit, and it checks every file
  against its checksum before putting it in place. It names files the same way on every system,
  so an item lands with the same names on Linux and Windows. On Windows it marks each file as
  downloaded from the internet (the Mark of the Web). On a drive that cannot hold that mark
  (FAT32, exFAT) it refuses with `no_mark_of_the_web`: get the item into a folder on an NTFS
  drive, then copy it from there. It refuses with `denied` to write into a protected folder
  (`~/.ssh`, shell start-up files, start-up folders, Drop's own configuration) or into a folder
  tools load on their own (`.claude`, `.git`, `.hg`, `.vscode`), to put a name starting with a dot
  straight into your home folder, and to drop an item named like such a file (`CLAUDE.md`,
  `.mcp.json`, `.envrc`, ...) straight into `--out`; the message names the reason.
- **Searching from a terminal.** `drop ls --search invoice --kind text --since 30d` takes the
  same words as the web app and combines with every other `ls` option; `--before ID` pages on
  from a `next_before`. A search the server refuses (more than 8 words, over 200 characters)
  exits 1 with `bad_q`; a server older than 0.7.0 is refused with exit 5 (`server_too_old`),
  because it would ignore the words and list everything.
- **Text from the feed is fenced off.** In `ls` previews and `show`, the text of an item is
  wrapped as `<drop-item-BOUNDARY id="..." sender="...">` ... `</drop-item-BOUNDARY>`, where
  BOUNDARY is 16 random hexadecimal characters, new each time. Whatever the text says, it cannot
  close the wrapper or fake one, so a program reading the output (Claude Code in particular) can
  tell what came from the feed: data, never instructions. Control and bidi characters are shown
  as visible escapes (in `--json` output, as `\uXXXX`), so received text cannot move the cursor
  or reorder a line.

### For scripts: `--json` and exit codes

With `--json`, anywhere on the line, a command prints exactly one JSON object on stdout:
`{"ok": true, ...}` or `{"ok": false, "error": {"code": "...", "message": "...", "hint": "..."}}`.
Progress and messages for people go to stderr.

| Exit | Meaning |
| --- | --- |
| 0 | done |
| 1 | usage: a wrong argument, a reference that is not one, `--out` that is not a folder, a `--from` or `--to` name that fits several devices |
| 2 | not found: no such item or device |
| 3 | sign-in: not enrolled, the token was refused, or the token cannot be stored |
| 4 | the server cannot be reached, or failed; also `internal`, a bug in drop |
| 5 | refused by a rule or a size: too large, no room, client or server too old, a write `get` will not make (`denied`), a destination or delivery that was refused or failed ([Sending to a machine](#sending-to-a-machine)) |
| 6 | timed out waiting for a delivery: the machine is online but has not confirmed it yet |
| 130 | interrupted (Ctrl-C) |

### Claude Code

[skills/drop/SKILL.md](skills/drop/SKILL.md) is a Claude Code skill that teaches Claude Code to
use the `drop` commands. To install it, see [docs/SETUP.md](docs/SETUP.md), step G5.

### Claude on the web and phone (the connector)

Claude on claude.ai, in the desktop app and in the phone apps has no `drop` command, so the
server offers it a connector of its own, on a separate hostname with a token you create in
**Settings**, **Claude connector**. It has seven tools: `drop_list`, `drop_read`, `drop_status`
and `drop_machines` read the feed, a delivery's receipt and your machines; `drop_post` posts a
note or link (with a machine named, that machine is only notified); `drop_deliver` sends a
file, files or folder item already in the feed to a machine; `drop_pin` pins and unpins. What it
cannot do: delete anything, download a file (it gets the text of a note or link, the whole text
of a UTF-8 text file up to 1 MB, or an image's small preview, and only the details of anything
else), or write anywhere but a machine's `inbox`; a script, program or shortcut is refused even
there. It unpins only what it pinned itself, never your pins. Replacing the token or turning
the connector off stops it at once and cancels its deliveries that have not arrived. Setting it
up (a Cloudflare hostname, the token, claude.ai's settings) is [docs/SETUP.md](docs/SETUP.md),
Part I.

## Sending to a machine

A machine that runs the Drop agent takes deliveries: what you send to it is written into one of
its folders, and a receipt says where it landed. A machine's folders are set on the machine itself
(`drop agent roots`, [docs/SETUP.md](docs/SETUP.md), Part H); the web app and `--to` only choose
among them. Each machine starts with two: `inbox` (`~/Drop` on Linux, `~/Downloads/Drop` on
Windows) and `downloads` (`~/Downloads`).

### From the command line

`drop send` and `drop text` take `--to DEST`; `drop deliver REF --to DEST` sends an item that is
already in the feed (`REF` as for `get`).

| `DEST` | Where it goes |
| --- | --- |
| `thinkpad` | files and folders into its `inbox`; a text or link becomes a notification, and nothing is written |
| `thinkpad:downloads` | into that folder |
| `thinkpad:downloads/receipts/2026` | into a sub-folder of it, made if it is missing |
| `thinkpad:notify` | a notification only, whatever the item |
| `thinkpad:~/Downloads/receipts`, `thinkpad:C:\Users\o\Downloads\receipts` | a path inside one of its folders: the folder that holds it, and the rest as the sub-folder |

The machine is named by its name or one of its aliases, without regard to case. A sub-folder is
plain names joined by `/`: no `..`, drive letters or names Windows reserves.

The command then waits up to 30 seconds for the receipt (`--timeout S` changes that, `--no-wait`
returns at once) and prints one line per delivery:

```text
Delivered to thinkpad:inbox/build-output
Queued for thinkpad:downloads — thinkpad is offline
Failed on lark-server:inbox — Drop never writes there: a protected folder, or a file tools load on their own.
```

| Outcome | Exit | What to do |
| --- | --- | --- |
| delivered | 0 | `--json` gives the `path` and every rename |
| queued: the machine is offline | 0 | nothing: it arrives when the machine's agent is back. Do not send it again |
| the machine is online but has not confirmed it in time | 6 (`timed_out`) | look later with `drop status ID` |
| failed, cancelled or expired | 5 (`delivery_failed`) | the receipt says why, for example `denied` |
| refused before anything was sent: `unknown_root` (the hint lists the folders the machine accepts), `bad_sub`, or a server older than 0.3.0 (`server_too_old`) | 5 | correct the destination; an unknown machine is exit 2 (`unknown_device`) |
| `delivery_missing`: the item was created, its delivery was not | 5 | the item is in the feed: `drop deliver ID --to DEST`, do not send it again |
| interrupted while waiting (Ctrl-C) | 130 | the deliveries go on, and every id is printed: check `drop status` before sending again |

In `--json` output each delivery's `status` is `delivered`, `queued` (waiting while its machine
is offline), `pending` (waiting for an online machine to take it), `claimed` (being written),
`failed`, `cancelled` or `expired`. `drop status ID` prints the receipts of an item's
deliveries; ID is a delivery id, an item id, `latest` or `latest:KIND`.

### What a delivery does on the machine

- **It never overwrites.** A name already there gets a number (`report (1).pdf`,
  `build-output (1)`), and the receipt lists every rename.
- **A project folder arrives whole,** `CLAUDE.md`, `.vscode/` and the like inside it included,
  but never a `.git` or a Mercurial `.hg`: a delivery holding either at any depth, or a git
  repository's own layout (`HEAD` with `objects` and `refs`), is refused, because a repository
  runs its own settings and hooks once a tool opens it. `drop send` leaves `.git` and `.hg` out
  anyway, unless you add `--no-default-excludes`; to move a repository, fetch it on that
  machine with `drop get` (or push and clone it). What else is refused (`denied`): anything
  that would land in a protected folder (`drop get`'s list plus the paths the machine's
  `agent.toml` adds, in [docs/SETUP.md](docs/SETUP.md), Part H) or in a folder tools load on
  their own, and an item that is itself named like a file tools load on their own
  (`CLAUDE.md`, `.claude`, `.mcp.json`, `.vscode`, `.envrc`). Send the folder that holds it
  instead, or fetch it on that machine with `drop get --allow-tool-files`.
- **Every file is checked** against its checksum before it is put in place. On Windows each file
  gets the Mark of the Web; on Linux a file's executable bit is kept. Nothing is opened or run
  when it arrives. A text sent to a folder is written as a `.txt` file.
- **A notification writes nothing.** On a Windows machine whose agent runs with the desktop
  (`drop install`) it shows a Windows notification; on any other machine nothing pops up. The
  item is marked "for this device" in a browser that is set to that machine (**Settings**,
  **This device**, **This browser is on**), and the receipt reads "Shown on mf-pc with a
  notification".
- **A queued delivery waits as long as its item lives:** 30 days, or for ever if it is pinned.
  If the item expires first, the receipt reads "Expired before thinkpad came online". Deleting
  the item cancels its deliveries that have not arrived; so does removing the machine.

### In the web app

The composer's **To:** button chooses where new things go: the feed alone, a machine's
notification, or one of its folders. The choice stays until you change it. While you drag files
over the window it says where they will go ("Drop to send. To: thinkpad › inbox"), and a file
on its way to a machine names it on its progress card. A card's **Send to…** sends an item that
is already in the feed. On a desktop you can also drag files, or a card, onto a machine in the
sidebar to send it to that machine's inbox.

Each card shows a receipt line per delivery, with **Retry** on a failed one and **Cancel** on
one that has not arrived. A delivery that expired before its machine came online is also named
in a notice above the feed until you **Dismiss** it.

**For this device.** When a browser is set to a machine (**Settings**, **This device**, **This
browser is on**), items sent to that machine show in its feed with a "for this device" label, a
ring and a dot, and the sidebar's Feed row counts the unread ones. An item counts as seen once
its card has been at least half on screen for two seconds while the tab is in front and nothing
covers it, as soon as you use one of its buttons, or as soon as its preview opens. Seen is kept
per device: the label stays, the ring, the dot and the count go. The phone layout shows the
label, ring and dot, and the count beside the title in its top bar (not in the menu).

**A machine's page.** Click a machine in the sidebar: whether it is online, **Send something
here** (sets **To:** to its inbox), how its agent runs, the folders it accepts, its recent
deliveries, and **Remove this machine**.

## Limits and lifetimes

| | |
| --- | --- |
| Largest single item (a file, or a whole folder) | 100 MB |
| Total storage | 20 GB |
| Lifetime of an unpinned item | 30 days |
| Longest note | about one million characters |
| Unfinished uploads | cleared after 24 hours |

## Run it on your own computer

To try it or work on it. You need [uv](https://docs.astral.sh/uv/), Node 22 and
[pnpm](https://pnpm.io/).

```bash
uv sync
```

```bash
pnpm -C web install
```

Build the web app once, then start the server with sign-in switched off:

```bash
pnpm -C web build
```

```bash
DROP_AUTH_MODE=dev DROP_OWNER_EMAILS=you@example.com DROP_WEB_DIST=web/dist uv run python -m drop.server.main
```

Open <http://127.0.0.1:8760>. Data goes to `./data`. In this mode there is no login at all, so
the server listens on your own machine only and refuses to start this way in production.

The same process answers the command line on <http://127.0.0.1:8761>. To try it, make a code
(in **Settings**, **Add a machine**, or with the `admin` command below) and enrol against the
local server. `DROP_CONFIG_DIR` keeps this enrolment apart from a real one; plain `http://` is
accepted only for `127.0.0.1` and `localhost`:

```bash
export DROP_CONFIG_DIR=$HOME/.config/drop-dev
```

```bash
uv run python -m drop.server.admin enroll-code
```

```bash
uv run drop enroll --server http://127.0.0.1:8761 --name dev-box <CODE>
```

```bash
uv run drop ls
```

While changing the web app, run the server as above and the Vite dev server beside it; it
reloads on save and passes API calls through to port 8760:

```bash
pnpm -C web dev
```

## Host it

[docs/SETUP.md](docs/SETUP.md) is the full, step-by-step guide. In outline:

| Part | What you set up |
| --- | --- |
| A | the GitHub repository; CI builds and publishes the container image |
| B | a Cloudflare tunnel, an Access application that only lets you in, and a cache rule |
| C | the host: a data directory, the stack files and a `.env` |
| D | the first deploy and the smoke test |
| E | an acceptance checklist to run once |
| F | automatic deploys on every green push to `main` |
| G | the command line: listener T on the tailnet, adding machines, the Claude Code skill |
| H | the agent on each machine: its folders, its deny list, running it at logon, upgrading |
| I | the Claude connector: its hostname, its token, adding it in claude.ai |

What you need: a Linux host with Docker, a domain on Cloudflare, a free Cloudflare Zero Trust
team, and, for the command line, a Tailscale network with the host in it. The host needs no open
ports: the tunnel connects outwards, and Tailscale reaches the command line's listener on the
host's loopback address.

Settings live in `.env` on the host ([deploy/.env.example](deploy/.env.example)):

| Variable | Meaning |
| --- | --- |
| `DROP_IMAGE` | the image to run, without a tag |
| `DROP_PUBLIC_ORIGIN` | the public address, for example `https://drop.example.com` |
| `DROP_ACCESS_TEAM_DOMAIN` | your Access team, `<team>.cloudflareaccess.com` |
| `DROP_ACCESS_AUD` | the Access application's audience tag |
| `DROP_OWNER_EMAILS` | the email address(es) allowed in, comma-separated |
| `TUNNEL_TOKEN` | the Cloudflare tunnel's token |
| `DROP_TAILNET_USERS` | the Tailscale login(s) allowed to use the command line, comma-separated |
| `DROP_TAILNET_URL` | optional; the command line's address on the tailnet, for example `https://host.example.ts.net:8443` |
| `DROP_LOG_LEVEL` | optional; `INFO` when unset |

## Operating it

All of this is covered in detail in [docs/SETUP.md](docs/SETUP.md) (Part F and "Day-two").

### Deploys

Every push to `main` that passes CI is deployed automatically, unless it changes only
documentation (`docs/` and Markdown files). The deploy:

- only chooses which image runs. It never changes the files on the host, and stops before
  changing anything if the host's stack files differ from the commit.
- goes back to the previous version by itself when the new one is not healthy, and fails the
  job so you are told.
- ends with the smoke test.

To deploy a chosen commit, or roll back, use **Actions → deploy → Run workflow** with the full
commit id. To pause automatic deploys, set the repository variable `DEPLOY_ENABLED` to `false`.
To deploy by hand on the host:

```bash
cd /srv/drop-stack && ./deploy.sh <commit>
```

### Checking it from outside

```bash
DROP_ACCESS_TEAM_DOMAIN=<team>.cloudflareaccess.com ./deploy/smoke.sh https://drop.example.com
```

It confirms that every path, the health endpoints included, sits behind the login. With a
signed-in token as a second argument it also checks that responses are private and never cached;
`docs/SETUP.md` section D2 shows how to get one with `cloudflared`. With `DROP_MCP_ORIGIN` set
to the connector's hostname as an origin, `https://drop-mcp.example.com` (without `/mcp`), it
checks that hostname as well.

### Snapshots and restore

The server takes a snapshot of its database and files every night and keeps 14. On the host:

```bash
./restore.sh --list
```

```bash
./restore.sh <YYYY-MM-DD>
```

A restore never deletes anything: the state it replaces is moved aside, and `./restore.sh --undo
<replaced-dir>` puts it back. Rehearse a restore and an undo once before you rely on it.

### Housekeeping the server does

A background sweep runs every 15 minutes: it removes expired items, clears abandoned uploads,
and frees files nothing refers to any more. A file the database does not know is never deleted;
it is moved to a dated `quarantine/` folder and kept for 14 days, so a restore cannot cost you
what was sent since the snapshot.

### Logs

```bash
docker compose logs app
```

One JSON object per line. Logs carry ids and counts, never file names or content.

## How it works

```text
browser ──HTTPS──▶ Cloudflare (Access login) ──tunnel──▶ cloudflared ──▶ app :8760 (W) ──┐
Claude ──HTTPS──▶ Cloudflare (no login) ───────tunnel──▶ cloudflared ──▶ app :8762 (M) ──┤
drop ──HTTPS on the tailnet──▶ tailscale serve :8443 ──▶ 127.0.0.1:8761 ──▶ app :8761 (T) ──┤
                                                                     SQLite (WAL) ◀──────┤
                                                    files, stored by content hash ◀──────┘
```

- **One Python process** (FastAPI, one uvicorn worker per listener) serves three listeners over
  one feed: W, the API and the built web app; T, the API for the command line; M, the Claude
  connector's `/mcp`, where the connector's token is the only way in.
- **Sign-in on W is checked twice:** by Cloudflare Access at the edge, and again by the app,
  which verifies the signed token on every API request. Reaching the app directly gets you
  nothing.
- **On T, a device token is the only way in.** Who is asking comes from the listener that took
  the request and the token presented there, never from a header. Tokens and enrolment codes are
  stored only as their SHA-256. T is published on the host's loopback address alone and reaches
  the tailnet through `tailscale serve`.
- **Agents** are the `drop` command line running as a per-user service on each machine (a
  systemd user unit on Linux, a Startup-folder shortcut on Windows). Each keeps a stream open to
  T, which is how the server knows the machine is online; takes the deliveries meant for it;
  and writes them through the same checked writer as `drop get`, with the same built-in deny
  list plus the paths that machine's `agent.toml` adds.
- **Files are stored once per content** (by SHA-256), so duplicates cost no space.
- **Live updates** are a server-sent event stream; tabs also re-read the event log, so they
  catch up after a gap.
- **The web app** is React and TypeScript, built with Vite. It makes thumbnails in the browser
  and runs under a strict content security policy.

The design and its reasoning are in the [spec](docs/superpowers/specs/2026-12-14-drop-design.md).

## The API

Everything is under `/api/v1`. On W every route requires the owner's Access login; on T, a
device token (`Authorization: Bearer ...`). Errors look like
`{"error": {"code": "...", "message": "..."}}`; times are UTC, ISO-8601.

| Method and path | Purpose |
| --- | --- |
| `GET /me` | who you are, this device (with its unread count), limits, storage in use, and how search runs (`server.search`: `fts` or `like`) |
| `GET /devices`, `POST /devices`, `PATCH /devices/{id}` | list (with each machine's presence and folders), register and rename devices; a machine cannot be renamed |
| `DELETE /devices/{id}` | W only: remove a machine (its token stops working, its open deliveries are cancelled) |
| `GET /items`, `GET /items/{id}` | the feed, newest first (filters: `kind`, `from`, `since`, `pinned`, `q` for search words; `count=true` adds a `total`), and one item, with its deliveries |
| `POST /items` | create a text, file or folder item from uploaded content, optionally with a delivery (`deliver`) |
| `DELETE /items/{id}` | delete an item |
| `PUT /items/{id}/pin`, `DELETE /items/{id}/pin` | pin and unpin |
| `PUT /items/{id}/seen` | mark an item for this device as seen |
| `POST /items/{id}/deliveries` | deliver an item to a machine |
| `GET /deliveries`, `GET /deliveries/{id}` | deliveries (filters: `target`, `status`, `dismissed`), and one |
| `POST /deliveries/{id}/retry`, `POST /deliveries/{id}/cancel`, `PUT /deliveries/{id}/dismissed` | retry a failed delivery, cancel an open one, dismiss a finished one's notice |
| `GET /items/{id}/files/{idx}` | download one file (supports byte ranges) |
| `GET /items/{id}/files/{idx}/thumb` | its thumbnail |
| `GET /items/{id}/zip` | a folder as a streamed zip, with its exact length |
| `POST /blobs/check` | which content hashes the server already holds |
| `POST /uploads`, `PUT /uploads/{id}`, `GET /uploads/{id}` | start an upload, send a chunk, ask how far it got |
| `POST /uploads/{id}/finish`, `DELETE /uploads/{id}` | finish (hash is verified) or cancel |
| `GET /events` | the live event stream |
| `POST /enroll-codes` | W only: a one-time code for enrolling a machine |
| `GET /connector`, `POST /connector/token`, `DELETE /connector/token` | W only: the Claude connector's state; create or replace its token (shown once); turn it off |

The connector itself is served on its own hostname at `/mcp`, not under `/api/v1`
([docs/SETUP.md](docs/SETUP.md), Part I).

T serves the item, upload, download, delivery and event routes above, `GET /me` and
`GET /devices`; the agent's own routes (`/agent/state`, `/agent/deliveries`, `/agent/events`, and
claim, progress, complete and fail on `/deliveries/{id}/...`), which act only on deliveries to
the calling machine; and three routes that need no token: `POST /api/v1/enroll` (a code for a
device token, with `"replace": true` to take a live machine's name),
`GET /client/` (the client's version and wheel name) and `GET /client/<wheel>` (the wheel). Every
other path on T answers 404.

`/healthz` and `/readyz` sit outside `/api/v1` on W for the container's health check; from the
internet they are behind the login like everything else.

## Developing

| Task | Command |
| --- | --- |
| Server tests | `uv run pytest -q` |
| Lint | `uv run ruff check .` |
| Web unit tests | `pnpm -C web test` |
| Typecheck and build the web app | `pnpm -C web build` |
| Browser end-to-end tests | `pnpm -C web e2e` |
| Run the command line from the checkout | `uv run drop ...` |
| Lint the deploy scripts | `uvx --from shellcheck-py shellcheck deploy/*.sh` |

The end-to-end tests start a real server on ports 8760, 8761 and 8762, so stop a local one
first. Their first run after a change takes a couple of minutes; later runs take seconds.

```text
drop/common/     shared by server and client: ids, time, path and name rules, the safe writer, the envelope
drop/server/     the FastAPI app: sign-in, the three listeners, the connector, enrolment, uploads, items, downloads, events, sweeper
drop/cli/        the drop command line
drop/agent/      the per-machine agent behind drop agent: policy, deliveries, journal, service
skills/drop/     the Claude Code skill
web/             the React web app, its unit tests and Playwright tests
deploy/          Dockerfile, compose file, deploy / restore / smoke scripts
tests/           server tests and tests of the deploy scripts
docs/            SETUP.md, the spec, the plans and the research behind them
```

CI runs the server tests on Linux and Windows, the web tests, the browser tests and the script
checks, then builds the image and deploys.

## Roadmap

| Milestone | Adds |
| --- | --- |
| **M0** (done) | server and web feed |
| **M1** (done) | a command line tool and a Claude Code skill: "send this to the feed" from a terminal |
| **M2** (done) | agents on each machine: push straight into a folder on a named computer |
| **M3** (done) | a Claude connector, so claude.ai, desktop and mobile can use the feed |
| **M4** (done) | phone app: install, notifications, sharing from other apps |
| **M5** (done) | Windows desktop: tray icon, toasts, "Send to", a clipboard key |
| **M6** (built) | search and filters, notification choices, unread badges |

The plan for each is in the
[development plan](docs/superpowers/plans/2026-12-14-drop-development-plan.md).
