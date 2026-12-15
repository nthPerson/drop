# Drop

A self-hosted replacement for Microsoft Edge Drop: one private feed for passing text, links,
files and whole folders between your own devices.

Microsoft removed Edge Drop. This project puts the same idea on a machine you own: open the feed
in any browser, drop something in, and it is there on every other device a moment later. It is
built for **one person and their own devices**, not for sharing with other people.

It is designed to go further than the original in two ways, both still to come (see
[Roadmap](#roadmap)): pushing things straight into a folder on a named computer, and letting
Claude send and fetch for you.

## Status

| | |
| --- | --- |
| **Works today (M0)** | the server and the web feed, in any desktop or phone browser |
| **Not built yet** | command line, Claude integration, push to a machine, phone share sheet, Windows tray |

## Contents

- [Using the feed](#using-the-feed)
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
3. **Send something.** Type or paste into the box at the bottom and press Enter.
4. **Open the same address on another device.** The item is already there, and anything you
   send from either side appears on the other without reloading.

### Sending

| To send | Do this |
| --- | --- |
| A note or a link | Type or paste, then **Enter**. **Shift+Enter** makes a new line. |
| Files or photos | Drag them onto the page, paste them, or use **Add files** (**Files** or **Photos**). |
| A screenshot or copied image | Paste it. |
| A folder | Drag it onto the page, or choose **Folder** under **Add files**. |

A folder keeps its structure, including empty sub-folders. These are left out on purpose, and
the feed tells you what it skipped: `.git`, `node_modules`, `.venv`, `__pycache__`, `.DS_Store`
and `Thumbs.db`.

Large uploads go up in pieces and show their progress. If the connection drops, the upload
carries on from where it stopped rather than starting again. Sending something the server
already holds (the same file twice, or an unchanged file inside a folder) skips the upload.

### Receiving

| On a card | What it does |
| --- | --- |
| **Copy** | copies a note or link to the clipboard |
| A link | opens in a new tab |
| A file name | downloads that file |
| **Show files** | lists what is inside a folder; each file downloads on its own |
| **Download .zip** | downloads a whole folder as one zip, built as it downloads |
| **☆ / ★** | pins the item so it never expires; click again to unpin |
| **Delete** | removes the item from every device, after asking |

Images show a thumbnail. Common image, audio and video types can open in the browser; every
other file always downloads rather than opens, so nothing you received can run in the page.

### Keeping things

Everything expires **30 days** after it was sent, and each card says when. **Pin** an item to
keep it until you unpin it. Expired and deleted items are removed from the server, not just
hidden.

### Devices and storage

The **Devices and storage** panel lists the devices that have used your Drop and shows how much
of the storage quota is in use.

### If something looks wrong

- **"You're signed out"** means the sign-in session ended. Uploads pause; sign in again and they
  resume.
- **An item is missing on one device:** reload that tab once. Open tabs normally catch up by
  themselves within about 20 seconds.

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

What you need: a Linux host with Docker, a domain on Cloudflare, and a free Cloudflare Zero Trust
team. The host needs no open ports; the tunnel connects outwards.

Settings live in `.env` on the host ([deploy/.env.example](deploy/.env.example)):

| Variable | Meaning |
| --- | --- |
| `DROP_IMAGE` | the image to run, without a tag |
| `DROP_PUBLIC_ORIGIN` | the public address, for example `https://drop.example.com` |
| `DROP_ACCESS_TEAM_DOMAIN` | your Access team, `<team>.cloudflareaccess.com` |
| `DROP_ACCESS_AUD` | the Access application's audience tag |
| `DROP_OWNER_EMAILS` | the email address(es) allowed in, comma-separated |
| `TUNNEL_TOKEN` | the Cloudflare tunnel's token |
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
`docs/SETUP.md` section D2 shows how to get one with `cloudflared`.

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
browser ──HTTPS──▶ Cloudflare (Access login) ──tunnel──▶ cloudflared ──▶ app :8760
                                                                          ├─ SQLite (WAL)
                                                                          └─ files, stored by content hash
```

- **One Python process** (FastAPI, a single uvicorn worker) serves the API and the built web app.
- **Sign-in is checked twice:** by Cloudflare Access at the edge, and again by the app, which
  verifies the signed token on every API request. Reaching the app directly gets you nothing.
- **Files are stored once per content** (by SHA-256), so duplicates cost no space.
- **Live updates** are a server-sent event stream; tabs also re-read the event log, so they
  catch up after a gap.
- **The web app** is React and TypeScript, built with Vite. It makes thumbnails in the browser
  and runs under a strict content security policy.

The design and its reasoning are in the [spec](docs/superpowers/specs/2026-12-14-drop-design.md).

## The API

Everything is under `/api/v1` and requires the owner. Errors look like
`{"error": {"code": "...", "message": "..."}}`; times are UTC, ISO-8601.

| Method and path | Purpose |
| --- | --- |
| `GET /me` | who you are, this device, limits and storage in use |
| `GET /devices`, `POST /devices`, `PATCH /devices/{id}` | list, register and rename devices |
| `GET /items`, `GET /items/{id}` | the feed, newest first, and one item |
| `POST /items` | create a text, file or folder item from uploaded content |
| `DELETE /items/{id}` | delete an item |
| `PUT /items/{id}/pin`, `DELETE /items/{id}/pin` | pin and unpin |
| `GET /items/{id}/files/{idx}` | download one file (supports byte ranges) |
| `GET /items/{id}/files/{idx}/thumb` | its thumbnail |
| `GET /items/{id}/zip` | a folder as a streamed zip |
| `POST /blobs/check` | which content hashes the server already holds |
| `POST /uploads`, `PUT /uploads/{id}`, `GET /uploads/{id}` | start an upload, send a chunk, ask how far it got |
| `POST /uploads/{id}/finish`, `DELETE /uploads/{id}` | finish (hash is verified) or cancel |
| `GET /events` | the live event stream |

`/healthz` and `/readyz` sit outside `/api/v1` for the container's health check; from the
internet they are behind the login like everything else.

## Developing

| Task | Command |
| --- | --- |
| Server tests | `uv run pytest -q` |
| Lint | `uv run ruff check .` |
| Web unit tests | `pnpm -C web test` |
| Typecheck and build the web app | `pnpm -C web build` |
| Browser end-to-end tests | `pnpm -C web e2e` |
| Lint the deploy scripts | `uvx --from shellcheck-py shellcheck deploy/*.sh` |

The end-to-end tests start a real server on port 8760, so stop a local one first. Their first
run after a change takes a couple of minutes; later runs take seconds.

```text
drop/common/     ids, time and path rules shared by server and (later) clients
drop/server/     the FastAPI app: sign-in, uploads, items, downloads, events, sweeper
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
| M1 | a command line tool and a Claude Code skill: "send this to the feed" from a terminal |
| M2 | agents on each machine: push straight into a folder on a named computer |
| M3 | a Claude connector, so claude.ai, desktop and mobile can use the feed |
| M4 | phone app: the share sheet and notifications |
| M5 | Windows desktop: tray icon, toasts, "Send to", a paste hotkey |
| M6 | search and filters |

The plan for each is in the
[development plan](docs/superpowers/plans/2026-12-14-drop-development-plan.md).
