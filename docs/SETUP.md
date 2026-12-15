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
3. Copy the five stack files (`compose.yml`, `deploy.sh`, `restore.sh`, `ci-deploy.sh` and
   `.env.example`) into `/srv/drop-stack`. From your development machine:

   ```bash
   scp deploy/compose.yml deploy/deploy.sh deploy/restore.sh deploy/ci-deploy.sh deploy/.env.example lark-server:/srv/drop-stack/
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

Expect `app healthy on tag <tag> (previous tag: none)` on the first run. If a stack file changed
in the repository, copy them again (step C3) before deploying. Once Part F is set up, every green
push to `main` runs this for you. After the first
deploy, the tunnel in the Cloudflare dashboard turns **Healthy**.

### D2. Smoke test (every deploy)

Run it from any machine with `bash` and `curl`, a tailnet member included. What matters is that
`drop.nthperson.dev` resolves to Cloudflare there and not straight to the host, and the test
proves that itself: only Cloudflare Access answers with a redirect to your team's login, so a
request that went around Cloudflare fails its check.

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

The authenticated check needs your Access token for this application. The surest way is
`cloudflared` on the machine running the test: the first command opens a browser to sign in, the
second hands the token to the script without it ever appearing on screen or in your shell history.

```bash
cloudflared access login https://drop.nthperson.dev
./deploy/smoke.sh https://drop.nthperson.dev "CF_Authorization=$(cloudflared access token -app=https://drop.nthperson.dev)"
```

Without `cloudflared`, copy the cookie from a browser: sign in to `https://drop.nthperson.dev`,
open the developer tools, **Application** (Chrome) or **Storage** (Firefox), **Cookies**. The list
has two sites that each hold a cookie named `CF_Authorization`: choose
**`https://drop.nthperson.dev`**, not `https://<your-team>.cloudflareaccess.com` (that one is the
team's own session and Access refuses it here). Copy the whole value and pass it as the second
argument, typed so that it stays out of your shell history. Run both lines in the same terminal:

```bash
read -rs -p 'CF_Authorization value: ' CFA && echo
./deploy/smoke.sh https://drop.nthperson.dev "CF_Authorization=$CFA"
unset CFA
```

It then also checks that `GET /api/v1/me` answers 200 with `Cache-Control: private, no-store` and
no `CF-Cache-Status: HIT`. The script never prints the cookie. If this check fails with
`expected 200, got 302`, Cloudflare Access refused the cookie before the request reached the host,
and a `HINT` line says what is wrong with it: empty, cut short, the team site's cookie, expired, or
another application's. `got 401` means the app refused it; `docker compose logs app` on the host
then has a line `access denied: <reason>`.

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
6. Open the zip of a downloaded folder in Windows Explorer, in macOS Finder and in the iOS Files
   app; each shows the same tree, names intact. Send a photo from the iPhone and check that its
   card shows a thumbnail.

## Part F: Automatic deploys (once)

After this, every push to `main` that passes CI is deployed: the `production` job joins your
tailnet, makes one SSH request to `lark-server`, and runs the smoke test. A push that changes
only documentation (files under `docs/`, and Markdown files anywhere) builds its image and is
not deployed; the run's summary says which it was. The **Run workflow**
button of the `deploy` workflow deploys a commit you choose, which is also how to roll back.

What the automation may do is deliberately narrow:

- The SSH key it uses can run one command on the host, `/srv/drop-stack/ci-deploy.sh`, and
  nothing else: no shell, no file copy, no port forwarding.
- That command accepts one request, "deploy this commit", and the commit must have an image.
- It never changes the stack files. It compares the host's `compose.yml`, `deploy.sh`,
  `restore.sh` and `ci-deploy.sh` with the commit being deployed, and if one differs it stops
  before changing anything (exit 3). Copy the files by hand (step C3), then re-run the job.
- If the new version is not healthy after 60 seconds, it deploys the version that was running
  before and fails the job (exit 5), so GitHub emails you and Drop stays up.

### F1. The deploy key (on `lark-server`)

1. `ci-deploy.sh` must be in `/srv/drop-stack` (step C3 copies it).
2. Make a key pair that is used for nothing else, with no passphrase:

   ```bash
   ssh-keygen -t ed25519 -N '' -C drop-ci-deploy -f ~/drop-ci-deploy
   ```

3. Allow the public half to run the one command, and only from tailnet addresses. This is one
   line appended to `~/.ssh/authorized_keys`:

   ```bash
   printf 'command="/srv/drop-stack/ci-deploy.sh",restrict,from="100.64.0.0/10,fd7a:115c:a1e0::/48" %s\n' "$(cat ~/drop-ci-deploy.pub)" >> ~/.ssh/authorized_keys
   ```

4. Check the lock from another tailnet machine, with the private key copied there for the
   moment: any command you send is refused by the script.

   ```bash
   ssh -i drop-ci-deploy -o IdentitiesOnly=yes robert@<lark-server tailnet IP> id
   ```

   Expect `ci-deploy: request not understood: ...` and no output of `id`.

### F2. Tailscale

The runner joins the tailnet as a short-lived device tagged `tag:ci`, the same tag LARK's deploy
uses, so the existing access rule from `tag:ci` to `lark-server` port 22 covers it. It needs an
OAuth client: **Tailscale admin console**, **Settings**, **OAuth clients**, **Generate OAuth
client**, scope **Auth Keys: Write**, tag `tag:ci`. Note the client id and the secret (the secret
is shown once). LARK's client works too if you still have its secret.

### F3. GitHub

1. **Settings**, **Environments**, **New environment**, name `production`. Under **Deployment
   branches and tags** choose **Selected branches and tags** and add `main`. Only runs on `main`
   can then read the secrets below, whatever a workflow file on another branch says.
2. In that environment, add five **secrets**:

   | Secret | Value |
   | --- | --- |
   | `TS_OAUTH_CLIENT_ID` | the OAuth client id from F2 |
   | `TS_OAUTH_SECRET` | the OAuth client secret from F2 |
   | `DEPLOY_SSH_KEY` | the whole private key file `~/drop-ci-deploy` from F1 |
   | `DEPLOY_SSH_TARGET` | `robert@<lark-server tailnet IP>` |
   | `DEPLOY_SSH_KNOWN_HOSTS` | the output of `ssh-keyscan -t ed25519 <lark-server tailnet IP>`, run on a tailnet machine |

   Then delete the private key file from every disk it was on: GitHub holds the only copy.
3. **Settings**, **Secrets and variables**, **Actions**, **Variables**, add three **repository
   variables**:

   | Variable | Value |
   | --- | --- |
   | `DROP_PUBLIC_ORIGIN` | `https://drop.nthperson.dev` |
   | `DROP_ACCESS_TEAM_DOMAIN` | `<your-team>.cloudflareaccess.com` |
   | `DEPLOY_ENABLED` | `true` |

   `DEPLOY_ENABLED` is the switch: with any other value, or unset, pushes to `main` build the image
   and deploy nothing.

### F4. First run

**Actions**, **deploy**, **Run workflow**, branch `main`, and for `sha` the commit that is running
now (`git rev-parse origin/main`). Expect the `Deploy on the host` step to print
`ci-deploy: stack files match commit ...`, `app healthy on tag ...` and `ci-deploy: deployed ...`,
then four `PASS` lines from the smoke test.

When the `Deploy on the host` step fails, its last `ci-deploy:` line says why. The exit status
means:

| Exit | Meaning | What to do |
| --- | --- | --- |
| 3 | a stack file on the host differs from the commit; nothing changed | copy the files (step C3), re-run the job |
| 4 | no image for that commit; nothing changed | check the `image` job of that commit's CI run |
| 5 | the new version was not healthy; the previous one is running again | read the `app log` lines in the step's output |
| 6 | not healthy, and nothing to go back to: Drop is down | `docker compose logs app` on the host, then `./deploy.sh <a good tag>` |
| 7 | another deploy was running | re-run the job |
| 255 | SSH could not connect | check the tailnet rule for `tag:ci` and the three `DEPLOY_SSH_*` secrets |

To roll back by hand, run the `deploy` workflow with an earlier commit. To pause automatic deploys,
set `DEPLOY_ENABLED` to `false`.

## Day-two

All commands run in `/srv/drop-stack` on `lark-server`.

- **Logs.** `docker compose logs app` (add `-f` to follow, `--since 1h` to limit). `cloudflared`
  has its own: `docker compose logs cloudflared`. Logs carry ids, never filenames or content.
  Each line of the app's log is one JSON object (time in UTC, level, logger, message), for
  example after every sweep:

  ```text
  {"time": "2026-12-14T03:15:00Z", "level": "INFO", "logger": "drop.sweeper", "message": "sweep done: {'expired': 1, 'purged': 0, 'blobs_deleted': 2, 'blobs_quarantined': 0, 'orphan_pass_skipped': False, 'uploads_deleted': 0, 'uploads_quarantined': 0, 'events_pruned': 0, 'quarantine_purged': 0}"}
  ```

  An error carries its traceback in an `exc` member of the same line. Refused sign-ins log
  `access denied: <code>` at INFO. Requests themselves are not logged by the app (Cloudflare and
  the tunnel log them). `--no-log-prefix` drops Compose's `app-1 |` prefix, so the lines can be
  piped to `jq` if it is installed.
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
- **Quarantine.** A blob file that no database row refers to (and that is more than an hour old)
  is not deleted: the sweep moves it to `/srv/drop/quarantine/<YYYY-MM-DD>/` (a name already taken
  there gets `.1`, `.2`, ...), and so does an upload's temporary file that no pending upload
  owns. Day directories older than 14 days are deleted. Quarantined files do not count towards
  the 20 GiB. If more than 20 blob files,
  and more than a quarter of all of them, have no row, the sweep moves none and logs an ERROR
  `orphan pass skipped: ...`: the database is probably not the one the files belong to (check
  `drop.db` before anything else). A file in quarantine is named after the SHA-256 of its
  contents; to put one back, move it to `/srv/drop/blobs/<first two characters>/<next two>/<name>`
  (`sudo mv -n`). It is used only if its database row exists (as after an undo); otherwise
  sending the same file again re-creates the row and puts the file back by itself.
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
    `/srv/drop/replaced-<UTC timestamp>/`, so the state before the restore can be put back. The
    same directory holds hard links to every live blob file, in `blobs/`: they take no extra
    space, and they keep the files posted after the snapshot when the restored app's sweep moves
    them out of the live store;
  - open Drop tabs do not follow the restored feed (its event numbers start lower again): reload
    every open tab, on every device, after a restore or an undo.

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
  copy into place. Before that move, it links the live blob files into the new directory's
  `blobs/` (`cp -al`; if the file system cannot link, it copies them, after a `notice:` line).
  After it, it copies the pinned blob files that are missing (existing files are never
  overwritten), fixes ownership and runs `deploy.sh <tag>`. It never deletes a database file;
  the only thing it removes is its own temporary copy.

  The check of the copy refuses an empty file. It then uses the `sqlite3` command if it is
  installed (`sudo apt install sqlite3` to have it) to run SQLite's quick check and to make sure
  the file is a Drop database (it has a recorded migration). If `sqlite3` is missing or cannot
  run, the script prints a line starting with `notice:` and carries on without that part. If the
  check runs and fails, the restore stops before any live file is moved (see "If it ends early" below; the next step is then just to
  start the app again).

  **On success** you see `restoring <snapshot>, then starting tag <tag>; the live state goes to
  /srv/drop/replaced-<UTC timestamp>`, then `integrity check of the copy: ok` (or the `notice:`
  line), the output of `deploy.sh` ending with `app healthy on tag <tag>`, and finally:

  ```text
  restored snapshot <YYYY-MM-DD> on tag <tag>.
  The previous state is kept in /srv/drop/replaced-<UTC timestamp>. To put it back: ./restore.sh --undo /srv/drop/replaced-<UTC timestamp> <tag>
  /srv/drop/replaced-<UTC timestamp> holds the earlier database and links to the blob files it refers to: they take no
  extra space until files are removed from the live store, and deleting /srv/drop/replaced-<UTC timestamp> is what finally
  releases them.
  ```

  Then check the logs and `/readyz`, and reload every open Drop tab.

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
  it cannot tell which database they belong to. Before it moves any database file, it links back
  from `replaced-.../blobs/` every blob file the live store lacks (never replacing one), so the
  items posted after the snapshot can be downloaded again. If the undo ends early it prints the
  same kind of report; if only the start failed, the files are in place and `./deploy.sh <tag>` is
  all that is needed. Blob files copied by the restore stay; the sweep moves any that nothing uses
  to the quarantine. Reload every open Drop tab afterwards.

  The `replaced-...` and `undone-...` directories are yours to delete by hand (`sudo rm -r`), once
  the app has been healthy for a few days and you no longer need the earlier state; until then
  they hold the only copy of everything posted after the snapshot. The blob files linked into
  `replaced-.../blobs/` take space only once they are gone from the live store; deleting the
  directory is what finally releases them. A `replaced-...` directory left by a restore that
  ended before moving anything holds no database file, only those links, and can be deleted.
- **Upgrade.** Wait for the `image` job of the new commit to finish, then
  `./deploy.sh <new tag>`, then run the smoke test.
- **Roll back.** `deploy.sh` printed `previous tag: <tag>` when you upgraded; run
  `./deploy.sh <previous tag>`. If you lost the line, `docker image ls` lists the tags that are
  still on the host, and the Actions runs give the commit SHAs. Data is not rolled back: a newer
  version may have migrated the database, so restore a snapshot too if the old version rejects it.
