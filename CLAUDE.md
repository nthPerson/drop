# Drop

A self-hosted replacement for Microsoft Edge Drop: one private feed for passing text, files and
folders between the owner's own devices. Single user. `README.md` explains use and operation;
`docs/SETUP.md` is the hosting guide.

## Where things stand

- **Built (M0 to M6), all deployed and live, version 0.7.0:** the server and the web app;
  listener T, enrolment, the `drop` CLI and the Claude Code skill; per-machine agents and
  deliveries into their folders; the Claude connector (listener M); the phone app (installable,
  Web Push, Android share target, iPhone Shortcut); the Windows desktop (`drop install`: tray,
  toasts, Send to, clipboard key, pause); search, filters, notification choices and badges.
  The milestone plan is finished; what is left is in `docs/dev/backlog.md`.
- The spec is the authority: `docs/superpowers/specs/2026-12-14-drop-design.md`. The milestone
  plan is `docs/superpowers/plans/2026-12-14-drop-development-plan.md`. The interface is
  decided in `docs/superpowers/specs/2026-12-14-drop-ui-design.md` (layout, cards, the "To:"
  picker, what each milestone adds to the web app): read it before changing `web/`, and
  where it differs from §8 of the spec, it wins. Do not edit the spec,
  the plans or `docs/research/` unless asked; `docs/SETUP.md` and `README.md` are kept current.

## Pushing to `main` deploys to production

Every push to `main` that passes CI is deployed to the live host automatically (repository
variable `DEPLOY_ENABLED`). The one exception is a push whose changed files are all under
`docs/` or are Markdown files (`.github/scripts/needs-deploy.sh` decides). So:

- Commit and push only when asked. Say that a push will deploy.
- The deploy only chooses which image runs. `deploy/compose.yml`, `deploy.sh`, `restore.sh` and
  `ci-deploy.sh` are hand-copied to the host on purpose; if a commit changes one of them, the
  deploy stops (exit 3) until the owner copies it (`docs/SETUP.md`, step C3). Tell the owner
  when a change touches these four files.
- Never widen what the CI key can do: `ci-deploy.sh` accepts one request shape and must stay
  that narrow. Do not add file sync, shell access or new commands to it without asking.
- Do not change anything on the host, in Cloudflare, or in the GitHub repository settings
  without being asked. Reading logs and state over `ssh lark-server` is fine when the owner has
  asked for help with the deployment.

## Commands

| Task | Command |
| --- | --- |
| Install | `uv sync` and `pnpm -C web install` |
| Server tests | `uv run pytest -q` |
| Lint | `uv run ruff check .` |
| Web unit tests | `pnpm -C web test` |
| Typecheck and build the web app | `pnpm -C web build` |
| Browser end-to-end tests | `pnpm -C web e2e` |
| Shell scripts | `uvx --from shellcheck-py==0.9.0.6 shellcheck deploy/*.sh .github/scripts/*.sh` |
| Workflows | `uvx --from actionlint-py actionlint .github/workflows/*.yml` |
| Run locally, no login | `DROP_AUTH_MODE=dev DROP_OWNER_EMAILS=you@example.com DROP_WEB_DIST=web/dist uv run python -m drop.server.main` |
| Run the CLI locally | `uv run drop …` |

Run all of the first five before saying a change is done. Use `uv` and `pnpm -C web`, never
`pip` or `npm`.

Things that cost time if you do not know them:

- CI's runner has an **older shellcheck** (0.9/0.10) than `uvx` installs by default. Check with
  the pinned old version above, or the `deploy-scripts` job fails and blocks the image.
- CI runs the server tests on **Windows** too. Code under `drop/` must work there: no POSIX-only
  imports at module level, and `os.fsync` only on a handle opened for writing. Tests of bash
  scripts skip on Windows; a test module that imports `fcntl` must do it inside the test.
- The end-to-end tests start a real server on **ports 8760, 8761 and 8762** (W, T and M;
  `DROP_E2E_PORT=N` moves them to N, N+1 and N+2, so parallel lanes pick ports at least three
  apart). Their first run after a change takes about two minutes (cold start), later runs
  seconds: a slow first run is not a hang.
- Do not install `httpx2`. The Starlette test-client deprecation warning is silenced in
  `pyproject.toml` on purpose.

## Layout

```text
drop/common/     ids (ULID), time (to_iso), path rules, names.py, fsops.py, safewrite.py,
                 envelope.py, version.py: shared by server and CLI
drop/server/     app_web.py (routes, router), app_tailnet.py (listener T), access.py (sign-in),
                 enrollment.py, admin.py, client_dist.py, uploads.py, blobs.py, items.py,
                 routes_items.py, search.py, downloads.py, events.py, sweeper.py, db.py, guards.py,
                 config.py, main.py, migrations/, app_mcp.py, mcp_protocol.py, mcp_tools.py,
                 mcp_registry.py, mcp_read.py, mcp_write.py, connector.py, push.py, webpush.py,
                 shortcut.py
drop/cli/        the drop command line (main.py, cmd_*.py, api.py, config.py, errors.py)
drop/agent/      the per-machine agent (policy.py, runner.py, deliver.py, journal.py, service.py)
drop/desktop/    the Windows desktop (install.py, tray.py, toast.py, actions.py, handle.py, send.py,
                 clip.py, win32.py): every Windows call is an injected seam, so it is tested on
                 Linux; a folder is opened only through `open_folder`, a file or link through
                 `shell_open`, and only behind `actions.may_shell_open`
skills/drop/     the Claude Code skill (SKILL.md)
web/src/         api/ (client, uploader, events), shell/, feed/, preview/, settings/, device/,
                 ui/, lib/, sw/ (service worker), share/, push/
web/e2e/         Playwright tests against a real server
deploy/          Dockerfile, compose.yml, deploy.sh, ci-deploy.sh, restore.sh, smoke.sh
tests/           server tests; tests of the deploy scripts with stubbed docker and curl
```

## Rules the code follows

- **Every API route requires the owner by default.** Routes hang off the one router in
  `app_web.py` (`APIRouter(prefix="/api/v1", dependencies=[Depends(require_owner)])`). A test
  walks all routes and fails on an unprotected one; only `/healthz`, `/readyz` and the static
  app are exempt. The one exception is `POST /api/v1/ingest` (`shortcut.py`'s own router): it
  takes a Cloudflare service-token JWT plus the Shortcut's own `drops_` token, and can only add
  one feed item; give it no second route. Authenticate before touching the database.
- **Every route on listener T requires a device token** (only `/client/…` and
  `POST /api/v1/enroll` are exempt); who is asking comes from the socket that accepted the
  request and its token, never from a header.
- **T is published on host loopback only** and reaches the tailnet through `tailscale serve`:
  never Funnel, never a tunnel hostname.
- **Listener M** (8762) serves only `/mcp` and `/healthz`; every route but health requires the
  connector token; feed text leaves it only inside the envelope; `drop_deliver` has no
  destination parameter (inbox only); the connector unpins only its own pins.
- **CLI output for people goes through `terminal_safe`; feed text through the boundary
  envelope** (`drop/common/envelope.py`).
- The agent writes only through `drop.common.safewrite.write_item`, with
  `denied_paths=policy.deny` (and the connector `vet` for connector deliveries); never add a
  second write path.
- **Search:** the query is bound, never formatted into SQL; FTS5 gets quoted phrases only; logs
  never carry it.
- **Errors** are `{"error": {"code", "message"}}`. **Times** are UTC ISO-8601 with `Z`, through
  `to_iso`. **Ids** are ULIDs.
- **Writes** go through `db.tx` (`BEGIN IMMEDIATE`); anything that emits an event uses
  `EventLog.tx()`, and listeners are notified only after the commit.
- **One uvicorn worker.** Per-upload locks and the event broker live in the process.
- **Limits** (in `config.py`): 100 MB per item, 20 GB quota, 8 MiB chunks, 30-day expiry.
  Uploads reserve their declared size against the quota.
- **Never delete a file the database does not know.** The sweeper moves orphans to
  `quarantine/<date>/`; `restore.sh` never deletes a database file. This is what makes a
  restore safe; do not "simplify" it.
- **Logs carry ids and counts only**, never file names, text or email addresses.
- **`/api/` responses** are `Cache-Control: private, no-store`.
- **Web app:** CSS classes only. The content security policy forbids inline styles and inline
  scripts; no `dangerouslySetInnerHTML`. Received files are served as downloads unless their
  type is on the inline allowlist in `downloads.py`.
- **Dev sign-in (`DROP_AUTH_MODE=dev`) must stay impossible in production.** `config.py` refuses
  it when `DROP_ENV=prod`, and the server binds all interfaces only in prod.
- **Workflows:** third-party actions are pinned to a commit with the version in a comment;
  top-level `permissions: contents: read`.

## Working here

- Write the failing test first for a bug or a new behaviour, and watch it fail.
- The deploy scripts are tested by running them against stubs (`tests/test_*_script.py`); keep
  that up when changing them.
- The repository is public. Keep secrets, tokens and personal email addresses out of code,
  tests, docs and commit messages; use `owner@example.com` in examples.
- Sub-agents working in worktrees may be unable to write outside them; have them report inside
  their own worktree.
