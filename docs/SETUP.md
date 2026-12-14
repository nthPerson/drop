# Setting up Drop (M0)

This guide is for you, the owner, and you do every step by hand: nothing in the repository creates
GitHub, Cloudflare or host resources for you. Each step is labelled **once** (never repeated) or
**every deploy**. Placeholders are in angle brackets or use `example.com`; put your own values in
only where this guide says so, and never commit them.

The shape of it: GitHub Actions builds the image and pushes it to GHCR. On `lark-server`, Docker
Compose runs two containers, `app` (the Drop server on port 8760, reachable only on the Compose
network) and `cloudflared` (a remotely managed tunnel). Cloudflare Access sits in front of
`drop.nthperson.dev` and the server checks the Access login again on every request.

## Part A: GitHub (once)

1. Create an empty repository on GitHub (private is fine). Do not add a README or licence.
2. Push the code, with `main` as the branch CI publishes from:

   ```bash
   git remote add origin git@github.com:<your-github-user>/drop.git
   git push -u origin main
   ```

3. Open the repository's **Actions** tab and look at the first run of the `ci` workflow. The
   `python` job runs on both `ubuntu-latest` and `windows-latest`. The Windows run has never been
   run before, so check both. If either fails, fix that before going on.
4. The `image` job only runs on a push to `main`, and only after `python` and `web` pass. When it is
   green, the image exists at `ghcr.io/<your-github-user-lowercase>/drop` with the tags `main` and
   the commit SHA. **You cannot deploy until this has happened once.**
5. Let the server pull the image. Pick one:
   - **Option 1, public package.** GitHub profile, **Packages**, `drop`, **Package settings**,
     **Change visibility**, Public. Nothing to configure on the server. Anyone can pull the image
     (it contains no secrets; the configuration is in `.env`).
   - **Option 2, token.** GitHub, **Settings**, **Developer settings**, **Personal access tokens**,
     **Tokens (classic)**, **Generate new token (classic)** with only the `read:packages` scope.
     Then, once, on `lark-server`:

     ```bash
     read -rs -p 'GitHub token: ' GHT && echo
     printf '%s' "$GHT" | docker login ghcr.io -u <your-github-user> --password-stdin
     unset GHT
     ```

     Docker keeps the credential in `~/.docker/config.json` of the user who runs `deploy.sh`.

## Part B: Cloudflare (once)

You need a Cloudflare account with the `nthperson.dev` zone and Zero Trust enabled.

### B1. The tunnel

1. Cloudflare dashboard, **Zero Trust**, **Networks**, **Tunnels** (called **Connectors** in newer
   dashboards), **Create a tunnel**.
2. Connector type **Cloudflared**. **Tunnel name:** `drop`. Save.
3. On the "Install and run connectors" page, do not run the shown command. Copy only the **token**
   (the long string after `--token` or `tunnel run`). This is `TUNNEL_TOKEN` in step C4. Treat it
   as a password.
4. Next, **Public Hostname** tab, **Add a public hostname**:
   - **Subdomain:** `drop`; **Domain:** `nthperson.dev`; **Path:** empty.
   - **Service type:** `HTTP`; **URL:** `app:8760`, giving `http://app:8760`.

   It must be the Compose service name `app`, not `localhost`: `cloudflared` runs in its own
   container, where `localhost` is itself.

   Save. The tunnel shows as inactive until the first deploy.

### B2. The Access application

1. **Zero Trust**, **Access**, **Applications** (in newer dashboards **Access controls**,
   **Applications**), **Add an application**, **Self-hosted**.
2. **Application name:** `Drop`. **Session Duration:** `1 month`.
3. **Add public hostname** (called "Application domain" in some versions): **Subdomain** `drop`,
   **Domain** `nthperson.dev`, **Path** empty.
4. Add exactly one policy:
   - **Policy name:** `Owner`; **Action:** `Allow`.
   - **Include** rule: selector `Emails`, value `you@example.com` (use your real address, plus any
     other address you sign in with, one entry each).
5. Save the application.

The application must cover the **whole hostname**: one application, one Allow policy, **no Bypass
policy** and **no path-scoped application** (no `drop.nthperson.dev/healthz` exemption, nothing
else). M0 has no second hostname; a later milestone adds a separate one for the connector. Every
path, including `/healthz` and `/readyz`, has to sit behind the login: the smoke test checks that,
and a public health endpoint would show anyone that the service exists and is up.

6. Note two values for `.env`:
   - **AUD tag:** open the application, **Overview** (or **Basic information**), field
     **Application Audience (AUD) Tag**. Copy it as `<AUD tag>`.
   - **Team domain:** `<your-team>.cloudflareaccess.com`, shown under **Zero Trust**, **Settings**,
     **Custom Pages** ("Team domain"), or in the Location header of any Access redirect. Without
     `https://`.

### B3. The Cache Rule

1. Cloudflare dashboard, select the `nthperson.dev` zone, **Caching**, **Cache Rules**,
   **Create rule**.
2. **Rule name:** `Drop: never cache`. **If incoming requests match:** field `Hostname`, operator
   `equals`, value `drop.nthperson.dev`.
3. **Then:** **Cache eligibility**, **Bypass cache**. Deploy.

The server already sends `Cache-Control: private, no-store`; this rule is the second lock.

## Part C: lark-server (once, except where marked)

Over Tailscale SSH, as the user that runs Docker. `sudo` is needed only in step 1 and in the restore procedure under Day-two (the data directory belongs to user 10001).

1. Create the data directory, owned by the container's user. **This is required before the first
   deploy**: the container runs as `10001:10001` with a read-only root filesystem, and if it cannot
   write `/srv/drop` the app never becomes healthy and `deploy.sh` reports "not healthy".

   ```bash
   sudo mkdir -p /srv/drop /srv/drop-stack
   sudo chown 10001:10001 /srv/drop
   sudo chown "$USER" /srv/drop-stack
   ```

2. Keep `/srv/drop` out of LARK's restic backup (or add it to the exclude list), so that expiry
   means what it says: an expired item must not live on in a backup. Drop's own nightly snapshots
   in `/srv/drop/snapshots` are separate (see Day-two). Check your restic configuration and
   confirm `/srv/drop` is neither a backup path nor under one that is not excluded.
3. Copy the four stack files (`compose.yml`, `deploy.sh`, `restore.sh` and `.env.example`) into
   `/srv/drop-stack`. From your development machine:

   ```bash
   scp deploy/compose.yml deploy/deploy.sh deploy/restore.sh deploy/.env.example lark-server:/srv/drop-stack/
   ```

   Then on `lark-server`:

   ```bash
   cd /srv/drop-stack
   chmod +x deploy.sh restore.sh
   cp .env.example .env
   chmod 600 .env
   ```

4. Edit `/srv/drop-stack/.env`. Every value matters, because the server refuses to start in
   production without them:

   | Variable | Value |
   |---|---|
   | `DROP_IMAGE` | `ghcr.io/<your-github-user-lowercase>/drop` (no tag) |
   | `DROP_PUBLIC_ORIGIN` | `https://drop.nthperson.dev` |
   | `DROP_ACCESS_TEAM_DOMAIN` | `<your-team>.cloudflareaccess.com` (from B2) |
   | `DROP_ACCESS_AUD` | `<AUD tag>` (from B2) |
   | `DROP_OWNER_EMAILS` | `you@example.com`, comma-separated if several; must match the Access policy |
   | `TUNNEL_TOKEN` | the token from B1 |

   Do not set `DROP_ENV` or `DROP_AUTH_MODE` there. `compose.yml` fixes them to `prod` and
   `access` (`DROP_ENV` accepts only `dev`, `test` or `prod`). In that mode the server refuses to
   start unless the team domain, the AUD tag and the owner emails are all set, so a missing value
   shows up as a container that exits at once; read `docker compose logs app`.

## Part D: First deploy and smoke test

### D1. Deploy (every deploy)

`deploy.sh <tag>` pulls `${DROP_IMAGE}:<tag>`, stops `app`, starts the stack and waits up to 60
seconds for the app to be healthy. It prints the previous tag first. The tag is the commit SHA
(from the Actions run, or `git rev-parse HEAD` on the pushed commit) or `main`.

```bash
cd /srv/drop-stack
./deploy.sh <tag>
```

Expect `app healthy on tag <tag> (previous tag: none)` on the first run. If compose.yml or
deploy.sh changed in the repository, copy them again (step C3) before deploying. After the first
deploy, the tunnel in the Cloudflare dashboard turns **Healthy**.

### D2. Smoke test (every deploy)

Run it from a machine on the plain internet, not through the tailnet: a laptop on a phone hotspot,
for example. It needs `bash` and `curl`.

```bash
export DROP_ACCESS_TEAM_DOMAIN=<your-team>.cloudflareaccess.com
./deploy/smoke.sh https://drop.nthperson.dev
```

Setting `DROP_ACCESS_TEAM_DOMAIN` (the same value as in `.env`) is recommended: the redirect must
then go to exactly your team's Access login. Without it, a redirect to any `cloudflareaccess.com`
team passes, and the script prints a note that the team was not checked.

Four unauthenticated checks (`/`, `/api/v1/items`, `/healthz` and `/readyz` each answer 302 to
`cloudflareaccess.com`, without following the redirect) and one authenticated check. Expect four
`PASS` lines, a `SKIP` notice for the authenticated check and exit code 0. Any `FAIL` means something
is reachable without the login, or the tunnel or Access is misconfigured: do not use the service
until it passes.

For the authenticated check, sign in to `https://drop.nthperson.dev` in a browser, open the
developer tools, **Application** (Chrome) or **Storage** (Firefox), **Cookies**, copy the value of
`CF_Authorization`, and pass it as the second argument. Type it without leaving it in your shell
history:

```bash
read -rs -p 'CF_Authorization value: ' CFA && echo
./deploy/smoke.sh https://drop.nthperson.dev "CF_Authorization=$CFA"
unset CFA
```

It then also checks that `GET /api/v1/me` answers 200 with `Cache-Control: private, no-store` and
no `CF-Cache-Status: HIT`. The script never prints the cookie.

## Part E: Acceptance checklist (once, after the first deploy)

1. Sign in on a desktop browser, name the device, post a line of text.
2. Upload a file of about 95 MB. Watch the progress. Download it on the phone and compare the
   size with the original.
3. Upload a folder of about 200 files. Download the zip on another machine; the tree matches.
4. Open the feed on the iPhone and on an Android tablet. Items posted on the desktop appear
   without a reload.
5. Expiry. Pin one item in the feed. Note the id of an unpinned item: open the browser developer
   tools, **Network**, and look at the `/api/v1/items` response, or copy it from the item's link.
   Leave the feeds open on two devices and run, on `lark-server`:

   ```bash
   cd /srv/drop-stack
   docker compose exec app python -m drop.server.sweeper --expire-item <id>
   ```

   The command prints a one-line result and exits 0. It exits 2, changing nothing, if the id
   does not exist, is already deleted or is pinned (so the pinned item cannot be expired this
   way, which is the point of the check). **What you will see:** the hook runs in a separate
   process, so it cannot wake the server's open streams directly. It does not need to: each open
   feed re-reads the event log at least every 20 seconds, so the expired item should disappear
   from every open feed within about 20 seconds, with no reload. A feed that has lost its
   connection catches up when it reconnects. The pinned item stays everywhere. If an item is
   still showing after a minute, reload once; if it is still there after that, something is
   wrong.

## Day-two

All commands run in `/srv/drop-stack` on `lark-server`.

- **Logs.** `docker compose logs app` (add `-f` to follow, `--since 1h` to limit). `cloudflared`
  has its own: `docker compose logs cloudflared`. Logs carry ids, never filenames or content.
- **Readiness.** From the host, the app is only on the Compose network, so ask it from inside the
  container:

  ```bash
  docker compose exec app python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8760/readyz').read().decode())"
  ```

  It prints `used_bytes`, `quota_bytes` (20 GiB) and `last_sweep_at` (null for the first 10
  seconds after a start). HTTP 503 (an exception, from this one-liner) means the database cannot
  take writes or the quota is full. From the outside, `/readyz` is behind the login like every
  other path.
- **Background work.** The server sweeps every 15 minutes (expiry, purge, blob collection) and
  writes one snapshot per UTC day, after 03:00 UTC.
- **Snapshots.** `/srv/drop/snapshots/YYYY-MM-DD/` holds `drop.db` (a consistent copy) and `blobs/`
  (the blobs of pinned items only); the newest 14 days are kept. A directory without `drop.db`
  is incomplete: do not restore from it. These are not in the restic backup; copy one off the
  machine yourself if you want it elsewhere.
- **Restore a snapshot.** A snapshot holds the database and the contents of pinned items only.
  After a restore:
  - everything posted since the snapshot is gone;
  - unpinned items in the restored database may point at file contents that have since been
    removed, so their downloads fail until they expire;
  - the database you replace, with its `-wal` and `-shm` files, is kept in
    `/srv/drop/replaced-<UTC timestamp>/`, so the state before the restore can be put back.

  `restore.sh` sits next to `deploy.sh` and is run from `/srv/drop-stack` as your own user (it
  uses `sudo` itself for the files in `/srv/drop`). List the complete snapshots, then restore one:

  ```bash
  cd /srv/drop-stack
  ./restore.sh --list
  ./restore.sh <YYYY-MM-DD>
  ```

  The version to start is read from the app container (a stopped one counts); if that is not
  possible the script says so and you pass the tag: `./restore.sh <YYYY-MM-DD> <tag>`.

  **What it does.** It checks everything first, and asks for your `sudo` password while the app
  is still running. Then it stops the app, copies the snapshot database to
  `/srv/drop/drop.db.restoring` and checks the copy, and only then moves the live `drop.db`,
  `drop.db-wal` and `drop.db-shm` into a new `/srv/drop/replaced-<UTC timestamp>/` and renames the
  copy into place. It copies the pinned blob files that are missing (existing files are never
  overwritten), fixes ownership and runs `deploy.sh <tag>`. It never deletes a database file;
  the only thing it removes is its own temporary copy.

  The check of the copy uses the `sqlite3` command if it is installed (`sudo apt install sqlite3`
  to have it). If `sqlite3` is missing or cannot run, the script prints a line starting with
  `notice:` and carries on without the check. If the check runs and fails, the restore stops
  before any live file is moved (see "If it ends early" below; the next step is then just to
  start the app again).

  **On success** you see `restoring <snapshot>, then starting tag <tag>; the live state goes to
  /srv/drop/replaced-<UTC timestamp>`, then `integrity check of the copy: ok` (or the `notice:`
  line), the output of `deploy.sh` ending with `app healthy on tag <tag>`, and finally:

  ```text
  restored snapshot <YYYY-MM-DD> on tag <tag>.
  The previous state is kept in /srv/drop/replaced-<UTC timestamp>. To put it back: ./restore.sh --undo /srv/drop/replaced-<UTC timestamp> <tag>
  ```

  Then check the logs and `/readyz`.

  **If it refuses**, it prints one line starting with `restore.sh:` that says why (no such
  snapshot, a symlink where a directory should be, a directory that already exists, a leftover
  `drop.db.restoring` from an earlier run, a `drop.db-wal` without its `drop.db`, ...) and exits
  with status 1, or prints the usage and exits with status 2. The app was not stopped and nothing
  was changed.

  **If it ends early** (an error, or you press Ctrl-C) after it has started stopping the app, it
  does not roll back by itself. It looks at the disk and prints a report like this:

  ```text
  restore.sh: FAILED (exit 1). The restore did not complete.
  Database files on disk now:
    /srv/drop/drop.db-wal
    /srv/drop/drop.db-shm
    /srv/drop/replaced-20261214T210000Z/drop.db

  The live database files were only partly moved into /srv/drop/replaced-20261214T210000Z.
  Do not start the app and do not run --undo before they are back. The command below
  first moves them back where they came from, then starts the app on the unchanged state.
  Next step. Run exactly this in /srv/drop-stack (one command; it stops at the first error):

      sudo mv -n -- /srv/drop/replaced-20261214T210000Z/drop.db /srv/drop/drop.db \
        && ./deploy.sh <tag>

  Nothing was deleted.
  ```

  (After Ctrl-C the first line reads `INTERRUPTED (exit 130)`.) The list shows where every
  database file is at that moment, and the next step is chosen from it: `./deploy.sh <tag>` when
  nothing was changed or when only the start failed, `./restore.sh --undo ...` when the previous
  state is complete in `replaced-...`, or, if the files were only partly moved, the exact `mv`
  commands that put them back followed by the start. Run exactly that command and nothing else
  first; in particular do not start the app while the report says the files are not together.
  The moves themselves take a few milliseconds and Ctrl-C is held until they have finished, so an
  interruption cannot split them; a failing `mv` still can, and that is what the report is for.

  **To put the previous state back** (after a restore, or when the report says so):

  ```bash
  ./restore.sh --undo /srv/drop/replaced-<UTC timestamp>
  ```

  This moves the current database files, if there are any, into
  `/srv/drop/undone-<UTC timestamp>/` (so a leftover `-wal` of the restored database cannot be
  applied to the old one), moves the old ones back and starts the same tag. If the data directory
  has no database files (a restore that stopped after moving them aside), nothing is set aside.
  It refuses, changing nothing, if the directory is not a real `replaced-...` directory directly
  inside `/srv/drop` (a symlink, a path through a symlink or with `..` is refused) or has no
  `drop.db`, or if `/srv/drop` holds a `drop.db-wal` or `drop.db-shm` without a `drop.db`, since
  it cannot tell which database they belong to. If the undo ends early it prints the same kind of
  report; if only the start failed, the files are in place and `./deploy.sh <tag>` is all that is
  needed. Blob files copied by the restore stay; the sweep collects any that nothing uses.

  The `replaced-...` and `undone-...` directories are yours to delete by hand (`sudo rm -r`), once
  the app has been healthy for a few days and you no longer need the earlier state; until then
  they hold the only copy of everything posted after the snapshot.
- **Upgrade.** Wait for the `image` job of the new commit to finish, then
  `./deploy.sh <new tag>`, then run the smoke test.
- **Roll back.** `deploy.sh` printed `previous tag: <tag>` when you upgraded; run
  `./deploy.sh <previous tag>`. If you lost the line, `docker image ls` lists the tags that are
  still on the host, and the Actions runs give the commit SHAs. Data is not rolled back: a newer
  version may have migrated the database, so restore a snapshot too if the old version rejects it.
