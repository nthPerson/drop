# Drop M2 — Agents and Deliveries Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** "Send this to thinkpad:downloads" works from the web app, the CLI and Claude Code, with a receipt: a per-user agent on each of the five machines claims its deliveries over listener T and writes them through the safe writer, and the web app shows the machines with their online state, the "To:" picker, receipts, machine pages and the items meant for this device.

**Architecture:** The server gains a `deliveries` table with an atomic claim protocol (pending → claimed → delivered/failed, stale claims back to pending after ten minutes), receipts inside the item JSON, an agent-only API and event stream on listener T, and in-process presence (a machine is online while its agent's stream is open). A new `drop/agent` package (same distribution, `nth-drop`) holds the folder policy (`agent.toml`, the built-in deny list, the connector rules), a local journal so a repeated claim never writes twice, and the run loop; it writes through M1's safe writer, hardened here. The CLI gains `--to`, `deliver`, `status`, `agent …` and service installation as `systemd --user` units on Linux and a Startup-folder shortcut on Windows. The web lane builds the M2 row of the interface spec on top of M1's shell.

**Tech Stack:** Python 3.13 (FastAPI, uvicorn, httpx, stdlib `sqlite3`, `tomllib`, `argparse`, `ctypes`), pytest; TypeScript, React 19, Vite, vitest, Playwright; `systemd --user`; Windows Startup folder through PowerShell's `WScript.Shell`; Tailscale serve (unchanged).

**Spec:** [docs/superpowers/specs/2026-12-14-drop-design.md](../specs/2026-12-14-drop-design.md) — §5.2 (deliveries, events), §5.5 (expiry), §6 (all of it, including "Rules the agent enforces, whatever the server says" and "Text and links sent to a machine"), §7 (`--to`, `deliver`, `status`, `machines`, `agent`, exit codes, `--timeout`), §10 (revocation), §11, §12 (WSL idle). Interface: [docs/superpowers/specs/2026-12-14-drop-ui-design.md](../specs/2026-12-14-drop-ui-design.md) — decisions 4, 8, 9, 10, 11; §5.2–§5.6, §6–§8 and the M2 row of §9; where it differs from spec §8 it wins (the "To:" picker replaces the chip row). Milestone: [2026-12-14-drop-development-plan.md](2026-12-14-drop-development-plan.md), "M2". Built on: M1 as shipped (version `0.2.0`; plan [2026-12-14-drop-m1-cli-and-skill.md](2026-12-14-drop-m1-cli-and-skill.md)). This plan was reconciled with M1's code on 2026-12-15: every "M1 …" name below is one that exists in the code. Where the M1 plan and the code differ, the code wins; check `docs/dev/lessons.md` before starting a task.

## Global Constraints

- Branch cut from `main` after M1 has shipped (M1's final fix wave, branch `m1` at `56e9709`, included: `main.py`'s `serve_all`, `route.ts`'s `back()` with its `leavingFrom` flag, `cmd_basic.py`'s enrol and `_device_id`, `main.py`'s `_emit` escaping; rebase on them). Python `requires-python = ">=3.12"`; image `python:3.13-slim`. Task 6a bumps the version to `0.3.0` (the agent's server-version check needs it; see Task 6a). The server's `MIN_CLIENT_VERSION` stays `"0.2.0"`: **not raised**, because no M2 change alters a request an M1 client makes or removes a field it reads (M2 only adds routes and adds fields to `/devices`, the item JSON and `/me`), so an M1 CLI keeps working against an M2 server. The agent refuses to run against a server whose `server.version` is below `0.3.0` (exit 5 `server_too_old`). No test may pin the version literal: compare with `drop.common.version.VERSION`.
- Use `uv` and `pnpm -C web` only. **No new runtime dependencies** (`tomllib` is stdlib; `agent.toml` is written by our own fixed-format writer). Never install `httpx2`.
- All API routes under `/api/v1`. Errors `{"error": {"code": "<snake_case>", "message": "<sentence>", ...}}` (`ApiError(status, code, message, **extra)`). Times through `to_iso`. Ids are ULIDs. Writes through `db.tx`; anything emitting an event through `EventLog.tx()`; functions named `*_tx` run inside the caller's `EventLog.tx()` and never open one. One uvicorn worker per listener, one process for both; the broker, the presence registry and the upload locks live in that process.
- **Listener W** (8760): every `/api/` route requires the owner; the M0 route-walk test keeps passing. **Listener T** (8761): every route but M1's three token-free ones (`/client/`, `/client/{filename}`, `POST /api/v1/enroll`) requires a device token; M1's route-walk test (`test_every_route_but_token_free_ones_requires_a_token`) keeps passing. The agent routes (`/api/v1/agent/*`, claim, progress, complete, fail) exist **only on T** and act only on deliveries whose target is the calling machine; on W they do not exist (404 in tests; where the static fallback is mounted a non-GET answers 405).
- Listener T facts from M1 (`drop/server/app_tailnet.py`): `TailnetGuard` allows a request **without** a `Tailscale-User-Login` header and refuses a present one that is not in `DROP_TAILNET_USERS`; it refuses any request carrying `Origin` or `Sec-Fetch-Site` (no browsers on T) and any non-JSON mutation. T reuses the M0 routers by `app.dependency_overrides[require_owner] = require_device`; FastAPI caches an overridden dependency under the original callable, so on those routers `require_device` runs **twice per request** — never hang a once-only side effect on it. Both listeners run in one process; `main.serve_all` captures signals once for both.
- Logs carry ids and counts only — server **and agent**: never file names, paths, roots, text, device names, tokens or claim ids. The agent's journal and status file are state, not logs, and may hold paths.
- Code under `drop/` must work on Windows (CI runs pytest there): no POSIX-only imports at module level (`fcntl`, `pwd`; `ctypes` libc loaded inside functions), `os.fsync` only on a handle opened for writing, directory fsync on POSIX only, tests of POSIX-only behaviour skip on Windows, symlink tests skip when `os.symlink` raises `OSError`. Anything joined under a root refuses a segment containing `:` (pathlib on Windows treats `X:` as a drive); Linux CI guards this with `PureWindowsPath`. ruff 0.17 flags a catch-all `except Exception` (`BLE001`): a deliberate one carries `# noqa: BLE001 - <reason>`, as M1's `main` and keyring store do.
- **CLI conventions (M1, `drop/cli/`).** The CLI runs as `python -m drop.cli` or the `drop` entry point (`drop.cli.main:main`); there is **no** `drop/__main__.py`, so never write `python -m drop`. A command module has `register(subparsers)` and is listed in `main.COMMANDS`; a handler returns `Result(data, lines, exit_code=0)` or raises `CliError(code, message, exit_code=, hint=)` (`drop/cli/errors.py`: `EXIT_USAGE` 1, `EXIT_NOT_FOUND` 2, `EXIT_AUTH` 3, `EXIT_UNREACHABLE` 4, `EXIT_REFUSED` 5, `EXIT_TIMEOUT` 6). `main` has a last-resort handler (`internal`, exit 4) and passes every human-mode line and error text through `terminal_safe`: never write to stdout/stderr around it. HTTP goes through `ctx.api()` → `ApiClient` (built with `trust_env=False`; `get_json`, `post_json`, `put_json`, `delete_json`, `put_bytes`, `delete`, `stream`), which turns error answers into `CliError` (401 → `bad_token` exit 3, 409 → exit 5, 426 → `client_too_old` exit 5, 5xx/transport → exit 4). Token stores (`FileTokenStore(directory, server_url)`, `KeyringTokenStore(server_url)`, from `ctx.token_store_for(server)`) have `get`, `set`, `delete`, `probe`, `backup`, `restore`; the file store's token file holds the token on its first line and the server it was saved for on its second, so never read it raw (`FileTokenStore(...).get()` gives the token, and `not_enrolled` when the second line names another server); `token_store_unavailable`, `config_unwritable`, `config_unreadable`, `bad_config`, `not_enrolled` are exit 3. `drop send` applies the default excludes to named paths too. New M2 commands follow all of this; `tests/test_skill.py` requires every `drop …` in backticks in the skill to parse and every snake_case code it names to appear quoted in the CLI's sources.
- **Feed text shown to an assistant** goes through `drop.common.envelope.wrap_untrusted(text, item_id=, sender=)`: `<drop-item-BOUNDARY id="…" sender="…">\n…\n</drop-item-BOUNDARY>` with a random 16-hex boundary per call. Any M2 CLI output or skill example that carries item text (or a delivery's `item_label`, which can be the start of a text) uses it or leaves the text out.
- **Agent rules (spec §6), whatever the server says:** final path resolved and kept under the root; symlinks, junctions and reparse points refused in every component below the root; the built-in deny list cannot be overridden by configuration; never overwrite (`name (1).ext`, `dir (1)`, reported); stage inside the root, verify each sha256, move with a no-replace rename, directories assembled in staging and moved as one; Windows-hostile names sanitised and bidi overrides refused; Mark of the Web on every file on Windows; Linux restores the executable flag except on connector-requested deliveries; `requested_via = connector` → `inbox` root only with no sub-folder, `.git` components refused, shortcut and script types refused, executable flag never set; nothing is opened or run on arrival.
- No `sudo` anywhere. The agent runs per user: a `systemd --user` unit on Linux (lingering is already on) whose `ExecStart` is the tool environment's own interpreter, `<sys.executable> -m drop.cli agent run --runs-as systemd` (`~/.local/bin` is not on a non-interactive SSH `PATH`, so nothing may depend on finding `drop` there); a Startup-folder shortcut on Windows that runs `pythonw.exe -m drop.cli agent run --runs-as startup` from the tool's own environment. No tray, no toasts, no `drop install` (M5).
- Web: CSS classes only (no `style=`, no inline scripts, no `dangerouslySetInnerHTML`); Harbor Blue role names only; status colours colour icons, never words; presence dots only on `--surface`; controls are real `button`/`a`/`input`/`select`, ≥ 36 px on desktop and ≥ 44 px under 900 px; buttons only, no gestures; `INLINE_TYPES` is not widened. Phones and tablets are **not** targets in M2 (the picker lists them from M4); no notifications switch (M4).
- Web facts from M1: the feed and the composer already stay mounted in every view (`<div className="feed-view" hidden={view !== "feed"}>` in `App.tsx`), and a file dropped or pasted outside the feed is sent and switches to `#/` (`Composer`'s `onFiles`); the composer's window drop zone already ignores drags without `"Files"`. `useRoute()` gives `{ route, base, navigate, back }` (`web/src/lib/route.ts`); close views with `back()`. `App`'s `useDevicesAndFigures` refetches `/devices` and `/me` after every live event (the feed calls `onActivity` on each), and `Feed` refetches an item for every event that carries an `item_id` (except `item.deleted`/`item.expired`), so new event types only need adding to `EVENT_TYPES` in `web/src/api/events.ts` to be followed. Collect a container's buttons and links with `controls(el)` from `web/src/test/controls.ts` (`getAllByRole(/button|link/)` never matches). Vitest reads `styles.css` only because `test.css.include` names it in `web/vite.config.ts`.
- **Deploy files.** M2 changes none of `deploy/compose.yml`, `deploy.sh`, `restore.sh`, `ci-deploy.sh`, and not the `Dockerfile`; the automatic deploy is not stopped by this milestone. The CI deploy key is not touched.
- Public repository: `owner@example.com`, `drop.example.com`, `host.example.ts.net`. The five machine names come from the public spec and are used in tests as M1 did; no tailnet names, logins or tokens.
- Playwright ports per lane, set with `DROP_E2E_PORT` (listener T on that port + 1 once Task 11a lands): **8760** lane S, **8770** lane W, **8780** lane A. (M1's `tests/test_e2e_cli.py` keeps these and their + 1 ports out of its free-port choice.) One Playwright run shares one server and one data directory: a machine enrolled by one spec is still there in the next, so each spec enrols a machine name of its own.
- A task is done when all five checks pass: `uv run pytest -q`, `uv run ruff check .`, `pnpm -C web test`, `pnpm -C web build`, `DROP_E2E_PORT=<lane port> pnpm -C web e2e` (first run after a change takes about two minutes). Existing tests keep passing unless a step says which one changes. Commit at the end of each task; never push (a push to `main` deploys).

## Review Focus

1. **The agent dies mid-delivery** (WSL stopped by Windows, laptop lid closed, `systemctl --user restart`) — after it comes back the delivery is reported once, never written a second time, no `.drop-staging-*` folder is left in the root, and a write that was cut off is reported failed `interrupted` (not delivered twice, not silently re-written). — Tasks 4a and 6b (`test_stale_staging_is_swept` in 4a; `test_run_sweeps_staging_at_start`, `test_written_but_unreported_is_reported_without_writing`, `test_writing_without_written_reports_interrupted` in 6b).
2. **A machine stays offline until the item expires** — its queued delivery turns `expired`, the sender sees a notice in the feed although the item has left it, and the agent, when it comes back, never writes the expired item. — Tasks 1, 2 and 12b (`test_item_expiry_expires_open_deliveries` asserts `pending_for` is empty afterwards, `test_list_deliveries_by_target_and_expired`, `notices.test.tsx`).
3. **Two claimers at once** (a second agent started by hand beside the service, a server restart while a claim is out) — exactly one writes; the loser gets 409 and moves on; a second agent process refuses to start. — Tasks 1 and 6a (`test_claim_is_atomic_under_threads` in 1, `test_second_agent_refuses_to_start` in 6a).
4. **A hostile or broken server** — a manifest with `../`, an absolute path, `CON.txt`, a case clash, a path into `~/.ssh`, a top-level `CLAUDE.md` (while a project folder holding one is delivered whole), `sub="D:evil"`, an unknown root, a connector delivery aimed at `downloads` or holding `run.sh`, a garbage `mtime`, a short file — is refused or renamed exactly as the spec says, and nothing is left behind. — Task 7 (`test_hostile_server_suite`).
5. **A browser on an enrolled machine** — an item sent to that machine is highlighted in that browser's feed and counted unread; it is marked seen only after two seconds on screen in a focused, visible window (not while the tab is in the background), or at once when one of its buttons is used; the count agrees after a reload. — Tasks 2 and 14 (`test_for_this_device_and_seen_follow_the_viewer`, `useSeen.test.tsx`, `for-this-device.spec.ts`).

## Lanes

Three lanes that touch disjoint files, meeting only at the contracts below. All tasks land on the one branch `m2`, one task at a time: a task starts from the branch with every task it waits for already committed, and ends with all five checks passing there. The lanes say who may edit which files, not that work runs on separate branches.

| Lane | Tasks, in order | Files | E2E port |
|---|---|---|---|
| S — server | 1 → 2 → 3b → 3a (3b after 2; 3a after lane A's Task 5a, for `drop enroll --replace`; 3a and 3b need nothing from each other) | `drop/server/**`, `drop/common/destinations.py` (new), `tests/conftest.py`, the server's top-level test modules (`tests/test_*.py` except those lane A owns) | 8760 |
| A — agent, CLI, writer | 5a → 4a → 4b → 5b → 6a → 6b → 7 → 8 → 9 → 10 (5a and 4a any time; 5b after 1 and 4b; 6a after 3a and 5b; 6b after 3b and 6a; 7 after 4b, 5b, 6b; 8 after 2, 3a, 3b, 7; 9 after 6b; 10 after 7, 8, 9) | `drop/agent/**`, `drop/cli/**`, `drop/common/{safewrite,fsops,names,ids,deny}.py`, `tests/test_{safewrite,fsops,names,skill,deny}.py`, `tests/test_cli_*.py`, `tests/agent/**`, `pyproject.toml`, `uv.lock`, `skills/drop/SKILL.md` | 8780 |
| W — web | 11a → 11b → 12a → 12b → 13 → 14 (unit tests any time; each task's Playwright step after 2, 3a and 3b) | `web/**` only | 8770 |
| Final | 15, after everything | `docs/SETUP.md`, `README.md`, `docs/dev/backlog.md`, `CLAUDE.md` (one line at most), `.github/workflows/ci.yml` (only if Step 3 of Task 15 says so) | — |

Lane A's tests live in `tests/agent/` with their own `tests/agent/conftest.py`; module names there start with `test_agent_` or `test_cli_deliver` so no basename repeats one at the top level (`tests/` has no `__init__.py`). Lane A reads the root `conftest.py` fixtures (`settings`, `app`, `client`, `device`, `dclient`, `tailnet_app`, `machine`, `mclient`, `make_cli`, `cli`, `enrolled_cli`, `upload_bytes`, `conn`, `events`, `blobs`; from Task 1 also `other_machine`, the machine `thinkpad`) and never edits that file. Facts about them: `machine` is the `Enrolled` result for `lark-dev` (`machine.device["id"]`, `machine.token`); `enrolled_cli` enrols the CLI as `lark-dev` too (the same device, with a new token that `mclient` is switched to), its configuration and token file under `tmp_path / "cfg"`; `make_cli(cfg_dir)` runs `main` in-process against `tailnet_app` with `environ` = exactly `{"DROP_CONFIG_DIR", "DROP_TOKEN_STORE": "file"}` — no `HOME`, `USERPROFILE` or `APPDATA` — so a test that needs those (the agent's policy) builds its own runner the same way in `tests/agent/conftest.py`; `events` is an `EventLog(conn)` without a broker. A version bump would break `tests/test_tailnet.py` (lane S), which pins `"0.2.0"`: Task 3a makes it compare with `VERSION` before Task 6a bumps.

**Order across lanes.** Each task waits only for the tasks named in its heading (and the lane order above):

| Task | Waits for |
|---|---|
| 1, 4a, 5a | nothing |
| 2 | 1 |
| 3b | 2 |
| 3a | 5a |
| 4b | 4a |
| 5b | 1, 4b |
| 6a | 3a, 5b |
| 6b | 3b, 6a |
| 7 | 4b, 5b, 6b |
| 8 | 2, 3a, 3b, 7 |
| 9 | 6b |
| 10 | 7, 8, 9 |
| 11a | its Playwright step: 2, 3a, 3b |
| 11b, 12a, 12b, 13, 14 | the one before it in lane W, and 2, 3a, 3b for its Playwright step |
| 15 | every other task |

Every edge points from a task to one listed earlier in this order, which is therefore a valid one-at-a-time sequence and shows there is no cycle: **1, 2, 3b, 5a, 3a, 4a, 4b, 5b, 6a, 6b, 7, 8, 9, 10, 11a, 11b, 12a, 12b, 13, 14, 15.** Lane W may instead run as soon as 2, 3a and 3b have landed, interleaved with lane A's tasks, since the two lanes share no file.

---

## Contracts

### C1. The delivery object

Returned by every delivery route and embedded in the item JSON:

```json
{"id": "01JF8Z3Q4X5Y6Z7A8B9C0D1E2F", "item_id": "01JF8Z…" , "item_label": "build-output",
 "target": {"id": "01JF…", "name": "thinkpad", "kind": "machine"},
 "mode": "folder", "root": "downloads", "sub": "receipts",
 "status": "delivered", "attempt": 1,
 "requested_via": "web", "requested_by": {"id": "01JF…", "name": "mf-pc", "kind": "machine"},
 "created_at": "2026-12-14T10:40:00Z", "updated_at": "2026-12-14T10:40:07Z",
 "result": {"path": "C:\\Users\\o\\Downloads\\receipts\\build-output",
            "placed": ["receipts/build-output"],
            "renames": [{"from": "build-output/CON.txt", "to": "build-output/_CON.txt"}]},
 "error": null, "dismissed": false}
```

- `mode` is `folder` or `notify`; `root` is `null` and `sub` is `""` for `notify`. `status` is one of `pending`, `claimed`, `delivered`, `failed`, `cancelled`, `expired`. `requested_via` is `web` (W), `cli` (T) or `connector`/`shortcut` (M3/M4; reachable now only through `deliveries.create_delivery`). Items' `origin` also allows `share` (the phone's share sheet); a delivery has no `share` value, and M4 adds one by migration if it needs it.
- `item_id` is `null` once the item has been purged; `item_label` (the title, else the first entry's top segment, else the first 60 characters of the text) is kept so a notice can still name it. Because it can be the start of a text, the CLI never prints it outside the envelope (it leaves it out of its delivery objects).
- `result` is set only when `delivered` (`null` for `notify`); `placed` are paths relative to the root, `/`-separated. `error` is `{"code", "message"}` when `failed`, `cancelled` or `expired` (codes below), else `null`.

### C2. Creating a delivery (W and T)

Destination body, used in both places:

```json
{"to": "<machine device id>", "mode": "folder", "root": "inbox", "sub": ""}
```

- `POST /api/v1/items` accepts an optional `"deliver": {…destination…}`. Item and delivery are written in one transaction; any destination error answers 422 and creates **nothing**. With a `deliver`, `items.target_device_id` is set to `to`. Response: the item JSON (C3) whose `deliveries` holds the new one.
- `POST /api/v1/items/{id}/deliveries` with the destination body → 201 `{"delivery": C1, "item": C3}`; 404 `not_found` for a missing item or a soft-deleted one (`items.deleted_at` set). It sets `items.target_device_id` to `to` only when the item has none yet, so `target_device` names the first machine an item was sent to.
- `requested_via` is the listener's, read as M1's `routes_items.create_item` reads the item origin: `getattr(request.app.state, "item_origin", "web")` (T sets `"cli"`; W leaves it unset); `requested_by` is the caller's device (`identity.device_id`, may be `null` on W).
- Validation, in this order:

| Condition | Answer |
|---|---|
| `to` not a live device of kind `machine` | 422 `bad_target`, extra `"machines": ["lark-dev", "lark-server", …]` (live machine names, sorted) |
| `mode` not `folder`/`notify` | 422 `bad_destination` |
| `notify` with a `root` or a non-empty `sub` | 422 `bad_destination` |
| `folder` and `root` missing or not in the machine's roots (its reported `agent.roots`, else `["inbox", "downloads"]`) | 422 `unknown_root`, extra `"roots": [<the machine's aliases in reported order>]` |
| `sub` not a normalised relative path, or a segment `safe_segment` would change (`D:evil`, `CON`, `a?`) | 422 `bad_sub` |
| `requested_via == "connector"` and not (`notify`, or `folder` with `root == "inbox"` and `sub == ""`) | 422 `inbox_only` |

Root aliases match `ROOT_ALIAS = r"[a-z][a-z0-9_-]{0,31}"` and are never `notify`.

### C3. Reading (W and T)

- Item JSON (M0 shape plus C1 of M1) fills the two placeholders M0 already emits (`"target_device": null` and `"deliveries": []` in `items._item_json`) and gains two keys:
  - `"target_device": {"id","name","kind"} | null` (from the existing column `items.target_device_id`);
  - `"deliveries": [C1, …]` oldest first, every status;
  - `"for_this_device": bool` — the item has a delivery to the **viewer** (`identity.device_id`) whose status is not `cancelled`;
  - `"seen": bool` — the viewer has marked it seen (always `false` when `for_this_device` is `false`).
  These are computed per request in both `GET /items` and `GET /items/{id}` (and in the create, pin and delivery-create responses). M1's `items.get_item(conn, item_id)` and `items.list_items(conn, before, limit, filters)` take no viewer, and `routes_items.get_item` takes no identity: Task 2 adds a keyword `viewer: str | None = None` to both and passes `identity.device_id` from every route that answers an item.
- `GET /api/v1/deliveries/{id}` → C1; 404 `not_found`.
- `GET /api/v1/deliveries?target=<device id>&status=<comma list>&dismissed=<true|false>&before=<delivery id>&limit=<1–100, default 20>` → `{"deliveries": [C1], "next_before": "<id>" | null}`, newest first. 422 `bad_target` (`target` not a ULID; no extra fields, unlike C2's) / `bad_status` / `bad_before`. A `target` that is a ULID but no device answers an empty list.
- `GET /api/v1/me` on **W only** (T's `/me` keeps its M1 shape): `counts` gains `"unread": <int>` — live items with `for_this_device` true and `seen` false for the viewer (0 when the viewer has no device).

### C4. Owner actions (W and T unless marked)

| Route | Body | From → to | Answer |
|---|---|---|---|
| `POST /deliveries/{id}/retry` | `{}` | `failed` → `pending`, `attempt` + 1, `error` cleared | 200 C1; else 409 `not_retryable` |
| `POST /deliveries/{id}/cancel` | `{}` | `pending`/`claimed` → `cancelled` (`error.code` `cancelled`) | 200 C1; else 409 `not_cancellable` |
| `PUT /deliveries/{id}/dismissed` | `{}` | any final status; sets `dismissed` | 200 C1; 409 `not_final` |
| `PUT /items/{id}/seen` | `{}` | records (viewer, item) once | 200 `{"item_id","seen_at"}` (the first time's), 428 `device_required`, 404 |
| `DELETE /devices/{id}` (**W only**) | — | revoke a machine: token gone, open deliveries `cancelled` (`error.code` `revoked`), its agent streams closed | 204; 409 `not_a_machine`; 404 |
| `PATCH /devices/{id}` (W, M0 route) | `{"name"}` | a `machine` refuses | 409 `machine_name_fixed` ("A machine keeps the name it was enrolled with.") |

Deleting an item (`DELETE /items/{id}`) cancels its `pending`/`claimed` deliveries (`error.code` `item_deleted`). Re-enrolling under the name of a **revoked** machine brings that row back (same id, `revoked_at` cleared, new token, `replaced: true`). Re-enrolling under a **live** machine's name needs `"replace": true` in `POST /api/v1/enroll` (T), else 409 `name_taken`; a `replace` that is not a JSON boolean is 422 `bad_replace` (Task 3a). Names are compared ignoring ASCII case.

### C5. The agent protocol (T only, calling machine only)

| Route | Body | Answer |
|---|---|---|
| `PUT /api/v1/agent/state` | `{"version":"0.3.0","platform":"linux","runs_as":"systemd"\|"startup"\|"foreground","home":"/home/o","roots":[{"alias":"inbox","path":"/home/o/Drop","configured":"~/Drop"}],"aliases":["mf-pc-wsl"]}` | 200 `{"aliases_refused": [...]}`. ≤ 32 roots, each alias `ROOT_ALIAS`, path ≤ 1024 chars without control characters; aliases are machine names not used by another live device's name or alias (refused ones are listed, the rest stored as a JSON list in `devices.aliases`, the M0 column that exists already, `TEXT NOT NULL DEFAULT '[]'`; M2 adds no column for them). Body over 16 KiB or malformed → 422 `bad_state`. Stored in `devices.agent_state`; a change appends `device.updated`. |
| `GET /api/v1/agent/deliveries` | — | `{"deliveries": [C1]}` — this machine's `pending`, oldest first, after requeuing stale claims |
| `POST /api/v1/deliveries/{id}/claim` | `{}` | 200 `{"delivery": C1, "claim": "<ULID>", "item": C3}`; 409 `not_pending` (extra `status`); 404 if not this machine's |
| `POST /api/v1/deliveries/{id}/progress` | `{"claim","bytes":N}` | 200 `{}`; renews the claim (`claimed_at = now`); 409 `not_claimed` (extra `status`) |
| `POST /api/v1/deliveries/{id}/complete` | `{"claim","result":{"path","placed","renames"}}` (`result` `null` for notify) | 200 C1 `delivered`; 409 `not_claimed`; 422 `bad_result` when `result` is not `null` for notify or a valid `{path, placed, renames}` for a folder (Task 3b) |
| `POST /api/v1/deliveries/{id}/fail` | `{"claim","code","message"}` (`code` snake_case ≤ 40, `message` ≤ 500, no control characters) | 200 C1 `failed`; 409 `not_claimed` |
| `GET /api/v1/agent/events` | — | SSE: `event: delivery.*` frames for deliveries **to this machine** (data `{"seq","type","item_id","at"}`), `: ping` every 20 s, ends after `MAX_STREAM_S`. While open the machine is online (C7). Starts at "now"; the agent lists pending on every connect. |

A claim not completed, failed or renewed within `CLAIM_TTL = 10 min` returns to `pending` (event `delivery.requeued`, `attempt` unchanged) the next time anyone lists or claims for that machine, or at the next sweep. The agent renews at most every 30 s while it downloads.

### C6. Events

`EVENT_TYPES` gains: `delivery.created`, `delivery.claimed`, `delivery.delivered`, `delivery.failed`, `delivery.cancelled`, `delivery.expired`, `delivery.requeued`, `device.online`, `device.offline`, `device.updated`, `item.seen`.

- For `delivery.*`: `item_id` = the item, `device_id` = the **target machine**, `detail` = `{"delivery": "<id>", "status": "<new status>"}` (plus `"bytes"` on `delivered`). `actor` = the requesting device id, `"agent"` or `"sweeper"`.
- For `device.*`: `device_id` = the device, `item_id` null. For `item.seen`: `item_id`, `device_id` = the viewer.
- `GET /api/v1/events` (W and T) streams every type; the web app refetches the item on `delivery.*` and `item.seen`, the device list on `device.*`, and `/me` on `item.seen` and `delivery.created`. M1's web app already does more than that once the types are known: `Feed` refetches the item for any event carrying an `item_id`, and `App.useDevicesAndFigures` refetches `/devices` and `/me` on every event. So the web side only extends `EVENT_TYPES` in `web/src/api/events.ts` (the stream ignores unknown types); the refetch rules need no new code.

### C7. Devices and presence (W and T)

`GET /api/v1/devices` → `{"devices": [{"id","name","kind","platform","created_at","last_seen_at","aliases":[...],"online": bool | null,"agent": {"version","platform","runs_as","home","roots":[{"alias","path","configured"}]} | null}]}` — live devices; `online` is `null` for every kind but `machine`. A machine is online while at least one agent stream of it is open, and for `PRESENCE_GRACE_S = 15` seconds after the last one closes (so the 10-minute stream rollover never flickers). Transitions append `device.online` / `device.offline` and set `last_seen_at`.

### C8. Destination strings (CLI)

`MACHINE[:ROOT[/SUB]]`, `MACHINE:notify`, `MACHINE:~/path`, `MACHINE:/abs/path`, `MACHINE:C:\path`. `MACHINE` matches a name or alias case-insensitively. No root: a text or link → `notify`; anything else → `inbox`. A path form maps to the reported root with the longest matching path prefix (`~` against the machine's reported `home`; case-insensitive and `\` as `/` when its platform is `win32`); the rest becomes `sub`.

### C9. Receipt wording (web and CLI)

One sentence per delivery state, the same in the web app (Task 11a's `receiptText`) and in `drop status`'s human output (Task 8). `<destination>` is `MACHINE:ROOT[/SUB]` (`MACHINE` alone for notify), `<machine>` the target's name, `<error.message>` the agent's reason (Task 6b's `MESSAGES`); "target online" comes from `/devices` (C7). The CLI passes each line through `terminal_safe`. The examples below are the exact output for those inputs, and the test tables in Tasks 8 and 11a use them.

| Delivery | State | Text |
|---|---|---|
| `pending`, target online (or unknown) / `claimed` | progress | `Sending to thinkpad:inbox…` |
| `pending`, target offline | queued | `Queued for thinkpad:downloads — thinkpad is offline` |
| `delivered`, folder, one placed | delivered | `Delivered to thinkpad:inbox/build-output` |
| `delivered`, folder, several placed | delivered | `Delivered to thinkpad:inbox/receipts (3 items)` |
| `delivered`, notify | notified | `Shown on mf-pc with a notification` |
| `failed` | failed | `Failed on lark-server:inbox — <error.message>` |
| `cancelled` | cancelled | `Cancelled — not sent to thinkpad:inbox` |
| `expired` | expired | `Expired before thinkpad came online` |

Patterns: progress `Sending to <destination>…`; queued `Queued for <destination> — <machine> is offline`; delivered `Delivered to <machine>:<root>/<placed[0]>` when one name was placed (`placed` already includes `sub`), `Delivered to <destination> (<n> items)` when several were; notified `Shown on <machine> with a notification`; failed `Failed on <destination> — <error.message>`; cancelled `Cancelled — not sent to <destination>`; expired `Expired before <machine> came online`.

---

## File Structure

```
drop/common/destinations.py      ROOT_ALIAS, MACHINE_NAME, DEFAULT_ROOTS, normalize_sub() (lane S)
drop/server/migrations/0003_deliveries.sql
drop/server/deliveries.py        state machine, validation, JSON, sweeps                (lane S)
drop/server/routes_deliveries.py W+T routes of C2–C4                                    (lane S)
drop/server/device_auth.py       require_device, _bearer_token (moved out of app_tailnet) (lane S)
drop/server/presence.py          Presence registry                                      (lane S)
drop/server/routes_agent.py      T-only routes of C5                                    (lane S)
drop/common/{safewrite,fsops,names}.py hardened; ids.ulid_ms(); drop/cli/cmd_get.py   (lane A)
drop/common/deny.py              the one deny list: tool-file names, protected folders  (lane A)
drop/server/migrations/0004_device_names.sql  names unique ignoring case           (lane S)
drop/agent/__init__.py
drop/agent/policy.py             agent.toml, deny list, connector rules                 (lane A)
drop/agent/sse.py                SSE line parser
drop/agent/api.py                AgentApi over the M1 ApiClient
drop/agent/journal.py            Journal
drop/agent/lock.py               AgentLock
drop/agent/status.py             status.json
drop/agent/runner.py             Agent: drain, handle, run
drop/agent/deliver.py            perform(): one claimed delivery
drop/agent/service.py            systemd unit / Startup shortcut, start, stop, status
drop/cli/dest.py                 resolve_destination(), wait_for()
drop/cli/cmd_deliver.py          deliver, status (--to on send/text lives in cmd_send.py)
drop/cli/cmd_agent.py            agent run|init|roots|deny|alias|service
web/src/api/deliveries.ts        delivery helpers and receipt wording
web/src/machines/{useDevices,MachinePage,MachineList}.tsx
web/src/picker/{ToPicker,target}.ts(x)
web/src/feed/{Receipts,Notices}.tsx, web/src/feed/useSeen.ts
web/e2e/agent.ts                 enrol a machine and act as its agent from Node
```

---

### Task 1: Deliveries schema, state machine, events and sweeps (lane S)

**Files:**
- Create: `drop/server/migrations/0003_deliveries.sql`, `drop/server/deliveries.py`, `drop/common/destinations.py`, `tests/test_deliveries.py`, `tests/test_destinations.py`
- Modify: `drop/server/events.py` (types, `sse_frames(accept=, clock=)`), `drop/server/sweeper.py`, `drop/server/enrollment.py` (imports `MACHINE_NAME` from `destinations` instead of defining it; `enrollment.MACHINE_NAME` stays importable), `tests/test_events.py` (make the cut-off test deterministic), `tests/test_sweeper.py` (add `test_sweep_reports_the_delivery_counts`: a sweep of an empty database returns `deliveries_expired`, `claims_requeued` and `deliveries_purged`, each 0), `tests/conftest.py` (new fixture `other_machine`: redeems a second code as `thinkpad`, platform `"linux"`, exactly as the `machine` fixture does; Tasks 2 and 3b use it too), `tests/test_db.py` (add `deliveries` and `item_seen` to the table set `test_migrate_is_idempotent` expects; it already reads the latest migration number from the files, so nothing pins a version)

**Interfaces:**
- Consumes: `db.tx`, `EventLog` (`drop/server/events.py`; `append` stamps `at` with `now_utc()` itself), `new_id`, `to_iso`, `ApiError(status, code, message, **extra)` (M0, `drop/server/errors.py`: keyword arguments become `extra` and join `code` and `message` in the answer), `paths.normalize_rel_path`, `PathError`, `names.safe_segment` and `safewrite.sub_segments` (M1, read only).
- Produces:
  - Migration `0003_deliveries.sql`:
    ```sql
    CREATE TABLE deliveries (
      id TEXT PRIMARY KEY,
      item_id TEXT REFERENCES items(id) ON DELETE SET NULL,
      item_label TEXT NOT NULL DEFAULT '',
      target_device_id TEXT NOT NULL REFERENCES devices(id),
      mode TEXT NOT NULL CHECK (mode IN ('folder','notify')),
      root TEXT, sub TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL CHECK (status IN ('pending','claimed','delivered','failed','cancelled','expired')),
      attempt INTEGER NOT NULL DEFAULT 1,
      requested_by_device_id TEXT REFERENCES devices(id),
      requested_via TEXT NOT NULL CHECK (requested_via IN ('web','cli','connector','shortcut')),
      claim_id TEXT, claimed_at TEXT, progress_bytes INTEGER NOT NULL DEFAULT 0,
      result TEXT, error_code TEXT, error_message TEXT,
      created_at TEXT NOT NULL, updated_at TEXT NOT NULL, finished_at TEXT, dismissed_at TEXT);
    CREATE INDEX deliveries_target ON deliveries(target_device_id, status);
    CREATE INDEX deliveries_item ON deliveries(item_id);
    CREATE TABLE item_seen (
      item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
      device_id TEXT NOT NULL REFERENCES devices(id),
      seen_at TEXT NOT NULL, PRIMARY KEY (item_id, device_id));
    ALTER TABLE devices ADD COLUMN agent_state TEXT;
    ```
  - `destinations.ROOT_ALIAS = re.compile(r"[a-z][a-z0-9_-]{0,31}")`, `destinations.MACHINE_NAME` (M1's pattern from `enrollment.py`, moved unchanged so the agent can check machine aliases without importing server code), `DEFAULT_ROOTS = ("inbox", "downloads")`, `is_root_alias(s: str) -> bool` (false for `"notify"`), `normalize_sub(raw: str) -> str` — the same rule as M1's `safewrite.sub_segments`, so the server never accepts a `sub` the writer would refuse: `""` for `""`; else `normalize_rel_path`, then `ValueError("unsafe_name")` if any segment differs from `safe_segment(segment)`; `PathError` propagates. (It cannot simply call `sub_segments`, which raises the writer's `WriteRefused`; a test asserts the two agree on the `HOSTILE_SUBS` table of `tests/test_safewrite.py`, which M1 already has: `tests/test_destinations.py` imports it with `from tests.test_safewrite import HOSTILE_SUBS`, the pattern `tests/test_sweeper_cli.py` uses. Lane A's Task 4b only adds rows to that list, so the import keeps working whichever lands first.)
  - `deliveries.CLAIM_TTL = timedelta(minutes=10)`, `ORPHAN_KEPT = timedelta(days=30)`.
  - `@dataclass(frozen=True) class Destination: target_id: str; mode: str; root: str | None = None; sub: str = ""`; `parse_destination(raw: object) -> Destination` (shape only; 422 `bad_destination`).
  - `validate_tx(conn, dest: Destination, requested_via: str) -> Destination` — the C2 table in order; returns the normalised destination.
  - `insert_tx(conn, events, *, item_id: str, dest: Destination, requested_by: str | None, requested_via: str, now: datetime) -> str` (validates, inserts `pending`, appends `delivery.created`; returns the id).
  - `create_delivery(conn, events, *, item_id, dest, requested_by, requested_via, now) -> dict` (own `events.tx()`; 404 `not_found` for a missing item or one with `deleted_at` set; sets `items.target_device_id` when it is null; returns C1).
  - `delivery_json(conn, delivery_id: str) -> dict`; `for_items(conn, item_ids: list[str]) -> dict[str, list[dict]]` (batched, oldest first).
  - `list_deliveries(conn, *, target_id: str | None = None, statuses: frozenset[str] = frozenset(), dismissed: bool | None = None, before: str | None = None, limit: int = 20) -> tuple[list[dict], str | None]`.
  - `requeue_stale_tx(conn, events, now, *, target_id: str | None = None) -> int`; `pending_for(conn, events, device_id, now) -> list[dict]`.
  - `claim(conn, events, delivery_id, device_id, now) -> tuple[dict, str]` — one `UPDATE … SET status='claimed', claim_id=?, claimed_at=? WHERE id=? AND target_device_id=? AND status='pending' RETURNING id` after requeuing stale claims for that device; 404 `not_found` when the delivery is not this device's, 409 `not_pending` (extra `status`) otherwise.
  - `renew(conn, delivery_id, device_id, claim_id, bytes_done, now) -> None`; `complete(conn, events, delivery_id, device_id, claim_id, result: dict | None, now) -> dict`; `fail(conn, events, delivery_id, device_id, claim_id, code, message, now) -> dict` — all 409 `not_claimed` (extra `status`) unless `status='claimed' AND claim_id=?` and the claim is not stale.
  - `cancel(conn, events, delivery_id, now, *, actor: str | None) -> dict`; `retry(conn, events, delivery_id, now, *, actor) -> dict`; `dismiss(conn, delivery_id, now) -> dict` (C4).
  - `end_open_tx(conn, events, *, item_ids: list[str] | None = None, target_id: str | None = None, status: str, code: str, message: str, now) -> int` — `pending`/`claimed` → `cancelled` or `expired`.
  - `events.EVENT_TYPES` per C6. `sse_frames(log, since, ping_s=20, max_s=None, *, accept: Callable[[dict], bool] | None = None, clock: Callable[[], float] | None = None)` — events failing `accept` are skipped (but advance `last`); `clock` replaces `loop.time()` everywhere in the function.
  - `sweeper.sweep` adds, in order: `_expire` also calls `end_open_tx(item_ids=<expired>, status="expired", code="item_expired", message="The item expired before the machine came online.")` in the same transaction; after `_expire`, `requeue_stale_tx(conn, events, now)` inside its own `with events.tx():`, as `_expire` does (a `*_tx` function never opens one); after `_purge`, `_purge_deliveries` deletes rows with `item_id IS NULL AND finished_at <= now - ORPHAN_KEPT`. Result keys `deliveries_expired`, `claims_requeued`, `deliveries_purged`.

- [ ] **Step 1: Write the failing tests** — `tests/test_deliveries.py`. Helpers, defined in the module: `T0 = datetime(2026, 12, 15, 12, tzinfo=UTC)`; `import logging`; `_item(dclient)` posts a text item `"hello"` and returns its JSON; `dest(machine, device=None, *, to=None, mode="folder", root=None, sub="")` builds a `Destination` whose `target_id` is `machine.device["id"]`, or `device["id"]` for `to="browser"`, or `new_id()` for `to="unknown"`; `_pending(conn, events, dclient, machine)` creates one `pending` delivery to `inbox` and returns C1; `other_machine` is a new root fixture (below). `machine` is M1's root fixture: an `enrollment.Enrolled` with `.device` (`id`, `name`, `kind`) and `.token`, named `lark-dev`. `events` is the root fixture (an `EventLog` without a broker); `conn` and `dclient` share one database.

```python
def test_migration_adds_deliveries_seen_and_agent_state(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(devices)")}
    assert "agent_state" in cols
    latest = max(v for v, _ in db._migration_files())  # Task 3a adds 0004: never pin the number
    assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == latest
    assert conn.execute("SELECT 1 FROM schema_version WHERE version = 3").fetchone()

def test_create_claim_complete(conn, events, dclient, machine):
    item = _item(dclient)
    d = dl.create_delivery(conn, events, item_id=item["id"], dest=dest(machine, root="inbox"),
                           requested_by=None, requested_via="web", now=T0)
    assert (d["status"], d["attempt"], d["root"], d["sub"], d["target"]["name"]) == ("pending", 1, "inbox", "", "lark-dev")
    got, claim = dl.claim(conn, events, d["id"], machine.device["id"], T0)
    assert got["status"] == "claimed" and is_id(claim)
    done = dl.complete(conn, events, d["id"], machine.device["id"], claim,
                       {"path": "/h/Drop/x.txt", "placed": ["x.txt"], "renames": []}, T0)
    assert done["status"] == "delivered" and done["result"]["placed"] == ["x.txt"]
    rows = conn.execute("SELECT type, device_id FROM events WHERE type LIKE 'delivery.%' ORDER BY seq").fetchall()
    assert [tuple(r) for r in rows] == [("delivery.created", machine.device["id"]),
        ("delivery.claimed", machine.device["id"]), ("delivery.delivered", machine.device["id"])]

def test_claim_is_atomic_under_threads(settings, conn, events, dclient, machine):
    d = _pending(conn, events, dclient, machine)
    def one(_):
        c = db.connect(settings.data_dir / "drop.db")
        try:
            return dl.claim(c, EventLog(c), d["id"], machine.device["id"], T0)[1]
        except ApiError as e:
            return e.code
        finally:
            c.close()
    with ThreadPoolExecutor(8) as pool:
        out = list(pool.map(one, range(8)))
    assert sum(is_id(x) for x in out) == 1 and out.count("not_pending") == 7

def test_another_machines_delivery_is_404(conn, events, dclient, machine, other_machine): ...
    # claim/complete/fail by other_machine -> ApiError 404 not_found

def test_complete_needs_the_current_claim(conn, events, dclient, machine):
    # complete with new_id() -> 409 not_claimed with extra status "claimed"

def test_stale_claim_returns_to_pending_after_ten_minutes(conn, events, dclient, machine):
    d = _pending(conn, events, dclient, machine)
    _, claim = dl.claim(conn, events, d["id"], machine.device["id"], T0)
    assert dl.pending_for(conn, events, machine.device["id"], T0 + timedelta(minutes=9, seconds=59)) == []
    again = dl.pending_for(conn, events, machine.device["id"], T0 + timedelta(minutes=10))
    assert [x["id"] for x in again] == [d["id"]] and again[0]["attempt"] == 1
    with pytest.raises(ApiError) as e:
        dl.complete(conn, events, d["id"], machine.device["id"], claim, None, T0 + timedelta(minutes=10))
    assert e.value.code == "not_claimed"

def test_renew_keeps_a_slow_claim(conn, events, dclient, machine):
    # claim at T0, renew at T0+9 min, pending_for at T0+15 min -> [] (still claimed)

def test_fail_then_retry(conn, events, dclient, machine):
    # fail(code="denied", message="…") -> status failed, error {"code":"denied",…};
    # retry -> pending, attempt 2, error None; retry again -> 409 not_retryable

def test_cancel_and_dismiss_rules(conn, events, dclient, machine):
    # cancel pending -> cancelled, error.code "cancelled"; cancel again -> 409 not_cancellable;
    # dismiss pending -> 409 not_final; dismiss cancelled -> dismissed True

@pytest.mark.parametrize("kw,code", [
    (dict(to="browser"), "bad_target"), (dict(to="unknown"), "bad_target"),
    (dict(mode="push"), "bad_destination"), (dict(mode="notify", root="inbox"), "bad_destination"),
    (dict(root="desktop"), "unknown_root"), (dict(root="inbox", sub="../x"), "bad_sub"),
    (dict(root="inbox", sub="D:evil"), "bad_sub"), (dict(root="inbox", sub="a/CON"), "bad_sub"),
    (dict(root="inbox", sub="a\u202eb"), "bad_sub")])
def test_destination_validation(conn, events, dclient, machine, device, kw, code):
    with pytest.raises(ApiError) as e:
        dl.create_delivery(conn, events, item_id=_item(dclient)["id"], dest=dest(machine, device, **kw),
                           requested_by=None, requested_via="web", now=T0)
    assert (e.value.status, e.value.code) == (422, code)
    if code == "bad_target":
        assert e.value.extra["machines"] == ["lark-dev"]
    if code == "unknown_root":
        assert e.value.extra["roots"] == ["inbox", "downloads"]

def test_roots_come_from_the_agent_state(conn, events, dclient, machine):
    # devices.agent_state with roots [inbox, music] -> root "music" accepted, "downloads" -> unknown_root
    # with extra roots ["inbox", "music"]

@pytest.mark.parametrize("dest_kw,ok", [(dict(root="inbox"), True), (dict(mode="notify"), True),
    (dict(root="downloads"), False), (dict(root="inbox", sub="x"), False)])
def test_connector_requests_reach_the_inbox_only(conn, events, dclient, machine, dest_kw, ok): ...
    # requested_via="connector"; not ok -> 422 inbox_only

def test_item_expiry_expires_open_deliveries(conn, events, blobs, dclient, machine):
    # pending and claimed deliveries on an item whose expires_at is past; sweep(now)
    # -> both "expired", error.code "item_expired", events delivery.expired x2 with device_id = machine;
    # a delivered one on the same item stays "delivered"; pending_for(...) == []

def test_sweep_requeues_stale_claims(conn, events, blobs, dclient, machine): ...
def test_purged_items_leave_their_deliveries_for_thirty_days(conn, events, blobs, dclient, machine):
    # expire + purge the item -> delivery row kept with item_id None and item_label "hello";
    # sweep at finished_at + 30 d -> row gone

def test_delivery_logs_carry_ids_and_counts_only(conn, events, dclient, machine, caplog):
    caplog.set_level(logging.DEBUG, logger="drop")
    # create (root "inbox", sub "receipts/2026"), claim, complete with path "/h/Drop/receipts/2026/x.txt",
    # then a second one failed with message "secret words"
    for leaked in ("receipts", "/h/Drop", "x.txt", "lark-dev", "secret words", "hello", claim):
        assert leaked not in caplog.text
```

`tests/test_destinations.py`: `normalize_sub` table — `""`→`""`, `"a/b"`→`"a/b"`, NFD→NFC, `"../x"`/`"/x"`/`"a//b"` raise `PathError`, `"D:evil"`, `"CON"`, `"x."` raise `ValueError`; and, run on every OS:

```python
def test_a_drive_like_segment_never_reaches_a_windows_join():
    for raw in ("D:evil", "a/C:x", "x:"):
        with pytest.raises((ValueError, PathError)):
            normalize_sub(raw)
    assert PureWindowsPath("C:/root").joinpath(*normalize_sub("a/b").split("/")).drive == "C:"
```

In `tests/test_events.py` add `test_accept_filters_frames` and **replace** the body of `test_stream_ends_at_cut_off_despite_a_steady_flow_of_events`: no thread; a `Log` subclass whose `since()` appends one new event every call (a steady flow) and records `last_seq()` calls; a fake clock that advances 0.1 s per read; `max_s=0.25`. Assert the stream ends, `last_seq` was called once, the ids are exactly `1..cut_off`, and more than `cut_off` events exist afterwards. No sleeps, no `wait_for`.

- [ ] **Step 2: Run** `uv run pytest tests/test_deliveries.py tests/test_destinations.py tests/test_events.py tests/test_sweeper.py tests/test_db.py -q` — expect FAIL.
- [ ] **Step 3: Implement.** Every status change sets `updated_at`, and `finished_at` for a final status. `item_label` is computed once at insert. The JSON of `result` is stored as text and parsed in `delivery_json`. Raise `ApiError(…, machines=…)` / `roots=` / `status=` through the keyword `extra` of M0's `ApiError`. `0003_deliveries.sql` runs with `foreign_keys=ON`, so `ON DELETE SET NULL` on `deliveries.item_id` is what lets `sweeper._purge` keep deleting items.
- [ ] **Step 4: Run** `uv run pytest -q && uv run ruff check .`; `pnpm -C web test && pnpm -C web build`; `DROP_E2E_PORT=8760 pnpm -C web e2e` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(deliveries): schema, claim protocol, expiry and stale-claim sweeps"`

---

### Task 2: Delivery routes, receipts in the item JSON, notify, seen and unread (lane S)

**Files:**
- Create: `drop/server/routes_deliveries.py`, `tests/test_routes_deliveries.py`, `tests/test_seen.py`
- Modify: `drop/server/items.py` (`create_item` takes `deliver`; `get_item`/`list_items` take `viewer`; `delete_item` cancels), `drop/server/routes_items.py` (pass `viewer`, `PUT /items/{id}/seen`; M1's `get_item(item_id, conn)` and `list_items(conn, …)` route functions take no identity, so both gain `identity: Owner`), `drop/server/app_web.py` (include the router; `counts.unread`), `drop/server/app_tailnet.py` (include the router in `api`), `tests/test_items.py` (add `test_a_plain_item_has_empty_delivery_fields`: `target_device` None, `deliveries` [], `for_this_device` and `seen` False; no M1 assertion there names these keys), `tests/test_access.py` (line 180: the expected `/me` becomes `"counts": {"pinned": 0, "unread": 0}`)

**Interfaces:**
- Consumes: Task 1 (`parse_destination`, `insert_tx`, `create_delivery`, `for_items`, `list_deliveries`, `retry`, `cancel`, `dismiss`, `end_open_tx`); M1's `getattr(request.app.state, "item_origin", "web")` (only T sets it, to `"cli"`).
- Produces:
  - `items.create_item(conn, events, blobs, settings, identity, payload, *, origin="web")` — when `payload["deliver"]` is present, `parse_destination` it before anything else and, inside the item's `events.tx()`, call `insert_tx(… requested_via=origin, requested_by=identity.device_id)` after the item rows (a 422 rolls the item back); set `target_device_id`.
  - `items.get_item(conn, item_id, *, viewer: str | None = None) -> dict`; `items.list_items(conn, before, limit, filters=ListFilters(), *, viewer: str | None = None)` — fill `target_device`, `deliveries`, `for_this_device`, `seen` (C3) with one batched query each, on top of M0's `_item_json` placeholders. Every caller that answers an item passes the viewer: `create_item` (which ends in `get_item`), `set_pinned` (ends in `get_item`; gains the viewer from its existing `device_id` argument), the routes for list, read, pin and unpin, and the new delivery-create route.
  - `items.unread_count(conn, viewer: str | None) -> int`; `items.mark_seen(conn, events, item_id, viewer, now) -> str` (returns the stored `seen_at`; appends `item.seen` only the first time).
  - `items.delete_item` calls `end_open_tx(item_ids=[id], status="cancelled", code="item_deleted", message="The item was deleted.")`.
  - `routes_deliveries.router = APIRouter(dependencies=[Depends(require_owner)])` with C2's `POST /items/{id}/deliveries` and C3/C4's delivery routes; included into W's `api` and T's router.
  - `/me` `counts = {"pinned": …, "unread": items.unread_count(conn, identity.device_id)}` on W; T's `/me` keeps its M1 shape.

- [ ] **Step 1: Write the failing tests** — `tests/test_routes_deliveries.py`:

```python
def _machine_id(dclient):
    return next(d["id"] for d in dclient.get("/api/v1/devices").json()["devices"] if d["name"] == "lark-dev")

def test_item_and_delivery_are_created_together(dclient, machine, upload_bytes):
    sha = upload_bytes(dclient, b"pdf")
    body = {"kind": "file", "entries": [{"path": "r.pdf", "sha256": sha, "size": 3}],
            "deliver": {"to": _machine_id(dclient), "mode": "folder", "root": "inbox", "sub": "receipts"}}
    item = dclient.post("/api/v1/items", json=body).json()
    (d,) = item["deliveries"]
    assert (d["status"], d["root"], d["sub"], d["requested_via"]) == ("pending", "inbox", "receipts", "web")
    assert item["target_device"]["name"] == "lark-dev"

def test_a_bad_destination_creates_no_item(dclient, machine):
    r = dclient.post("/api/v1/items", json={"kind": "text", "text": "x",
        "deliver": {"to": _machine_id(dclient), "mode": "folder", "root": "desktop"}})
    assert (r.status_code, r.json()["error"]["code"], r.json()["error"]["roots"]) == (422, "unknown_root", ["inbox", "downloads"])
    assert dclient.get("/api/v1/items").json()["items"] == []

def test_text_with_notify(dclient, machine):
    item = dclient.post("/api/v1/items", json={"kind": "text", "text": "Parking code is 4471#",
        "deliver": {"to": _machine_id(dclient), "mode": "notify"}}).json()
    assert item["deliveries"][0]["mode"] == "notify" and item["deliveries"][0]["root"] is None

def test_deliver_an_existing_item_from_each_listener(dclient, mclient, machine):
    item = dclient.post("/api/v1/items", json={"kind": "text", "text": "t"}).json()
    dest = {"to": _machine_id(dclient), "mode": "folder", "root": "inbox"}
    w = dclient.post(f"/api/v1/items/{item['id']}/deliveries", json=dest)
    t = mclient.post(f"/api/v1/items/{item['id']}/deliveries", json=dest)
    assert (w.status_code, t.status_code) == (201, 201)
    assert (w.json()["delivery"]["requested_via"], t.json()["delivery"]["requested_via"]) == ("web", "cli")
    assert t.json()["delivery"]["requested_by"]["name"] == "lark-dev"
    assert [d["id"] for d in t.json()["item"]["deliveries"]] == [w.json()["delivery"]["id"], t.json()["delivery"]["id"]]

def test_list_carries_receipts(dclient, machine): ...   # GET /items and GET /items/{id} agree on deliveries
def test_deleting_an_item_cancels_open_deliveries(dclient, machine, conn): ...  # error.code item_deleted
def test_retry_cancel_dismiss_routes(dclient, machine, conn, events): ...       # C4 codes through HTTP
def test_list_deliveries_by_target_and_expired(dclient, machine, conn, events): ...
    # ?target=<id> newest first with next_before paging (limit=1);
    # ?status=expired&dismissed=false lists one expired delivery whose item was purged
    # (item_id None, item_label kept); bad params -> 422 bad_target / bad_status / bad_before
def test_delivering_a_deleted_item_is_404(dclient, machine): ...
    # DELETE the item, then POST /items/{id}/deliveries -> 404 not_found
def test_the_first_target_stays_the_items_target(dclient, machine, other_machine): ...
    # a feed item delivered to lark-dev then thinkpad -> target_device.name "lark-dev" in both answers
```

`tests/test_seen.py`:

```python
def test_for_this_device_and_seen_follow_the_viewer(app, client, dclient, device, machine, conn, events):
    # an item delivered (notify) to the machine `lark-dev`
    as_machine = TestClient(app, headers={"Origin": "https://drop.test", "X-Drop-Device": machine.device["id"]})
    mine = as_machine.get(f"/api/v1/items/{item_id}").json()
    assert (mine["for_this_device"], mine["seen"]) == (True, False)
    assert as_machine.get("/api/v1/me").json()["counts"]["unread"] == 1
    other = dclient.get(f"/api/v1/items/{item_id}").json()
    assert (other["for_this_device"], other["seen"]) == (False, False)
    r = as_machine.put(f"/api/v1/items/{item_id}/seen", json={})
    first = r.json()["seen_at"]
    assert as_machine.put(f"/api/v1/items/{item_id}/seen", json={}).json()["seen_at"] == first
    assert as_machine.get("/api/v1/me").json()["counts"]["unread"] == 0
    assert conn.execute("SELECT count(*) FROM events WHERE type='item.seen'").fetchone()[0] == 1

def test_a_cancelled_delivery_is_not_for_this_device(...): ...
def test_seen_needs_a_device(client): ...   # no X-Drop-Device -> 428 device_required
```

- [ ] **Step 2: Run** `uv run pytest tests/test_routes_deliveries.py tests/test_seen.py tests/test_items.py tests/test_access.py -q` — expect FAIL.
- [ ] **Step 3: Implement.** `get_conn`-per-request as everywhere; identity from `require_owner` (on T it is the machine). Both route walks (W in `test_access.py`, T in `test_tailnet.py`) must pass unchanged.
- [ ] **Step 4: Run** `uv run pytest -q && uv run ruff check .`; `pnpm -C web test && pnpm -C web build`; `DROP_E2E_PORT=8760 pnpm -C web e2e` (the web app ignores the new fields) — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(deliveries): routes on both listeners, receipts and seen state in the item JSON"`

---

### Task 3a: Enrolment replace guard, revived names, names unique ignoring case (lane S; after Task 5a)

**Files:**
- Create: `drop/server/migrations/0004_device_names.sql`
- Modify: `drop/server/app_tailnet.py` (`replace` on `/enroll` only), `drop/server/devices.py` (machines keep their name), `drop/server/enrollment.py` (revived names, the replace guard, case-insensitive names), `tests/conftest.py` (`enrolled_cli` adds `--replace`, since it enrols the CLI under the name the live `machine` fixture holds), `tests/test_tailnet.py` (lines 94 and 179 compare `server["version"]` with `drop.common.version.VERSION` instead of the literal `"0.2.0"`, so Task 6a's bump does not break them; `min_client_version` stays `"0.2.0"`; the wheel-name test at line 309 reads the version from the file name and needs no change; line 187's re-enrolment of the live `lark-dev` sends `"replace": true`), `tests/test_enrollment.py` (line 79's second enrolment passes `replace=True`), `tests/test_devices.py`, `tests/test_db.py` (the migration test below)

**Order:** Task 3a starts after lane A's Task 5a has landed, because Task 5a gives `drop enroll` its `--replace` flag and updates M1's CLI tests that re-enrol a live name (`tests/test_cli_basic.py`). Sent before the server reads it, the extra `"replace"` key is ignored, so Task 5a can land first; the other way round, the full `uv run pytest -q` of Task 3a would fail on lane A's files, which lane S may not edit. Task 3a needs nothing from Task 3b, and Task 3b nothing from it; the lanes run on one branch, one task at a time (see Lanes).

**Interfaces:**
- Consumes: M1 `redeem_code(conn, raw_code, name, platform, now) -> Enrolled`, `MACHINE_NAME`, `devices.create_device`/`rename_device` (409 `name_taken` on an `IntegrityError`), `db._migration_files`; M1's `drop enroll` defaults the name to `<host>-wsl` inside WSL (M1 final fix wave), which stays; Task 5a's `drop enroll --replace`.
- Produces:
  - `enrollment.redeem_code(conn, raw_code, name, platform, now, *, replace: bool = False)` — the explicit replace guard (M1 final review A Minor 2, B Minor 7: two VMs or a WSL instance and its Windows host enrolled under one default name took each other's token, and the CLI said so only afterwards). The holder of the name is looked up case-insensitively (`name = ? COLLATE NOCASE`), revoked rows included:
    - nobody → a new machine (`replaced=False`);
    - a **live machine** and `replace` true → M1's rotation: same id, new token, `replaced=True`;
    - a **live machine** and `replace` false → 409 `name_taken`, message `"A machine called <name> is already enrolled. Pick another name with --name, or add --replace if this machine takes its place."`; the code stays unused;
    - a **revoked machine** → revived whatever `replace` says (same id, `revoked_at = NULL`, new token, `replaced=True`): revocation already freed the name;
    - any other kind, live or revoked → 409 `name_taken` (`"A browser or phone already has this name. Pick another with --name."`); `replace` does not help.
    `POST /api/v1/enroll` reads `body.get("replace", False)`; anything but a JSON boolean → 422 `bad_replace`. An M1 (0.2.0) client never sends it, so re-enrolling a live name from an old client now gets 409; `MIN_CLIENT_VERSION` stays `0.2.0` (every other request works, and the message says what to do).
  - `PATCH /devices/{id}` on a machine → 409 `machine_name_fixed` (M1 final review A Minor 3: W could rename a machine to `"My Box: home"`, which can never be enrolled again and breaks `--to MACHINE:ROOT`). Chosen over "validate with `MACHINE_NAME`" because a machine's name is its address everywhere at once: `--to NAME:ROOT`, aliases, receipts, the skill, and the name `drop` and the agent on that machine report; renaming one row on the server would leave all of those behind. A machine changes name by being removed (revoked, Task 3b) and enrolled again under the new name. Browsers and phones keep M0's free-form rename (1–64 characters).
  - **Names are unique case-insensitively across every kind.** `0004_device_names.sql`:
    ```sql
    -- Rows that would collide: a non-machine whose name equals (ignoring ASCII case) a machine's,
    -- or an older non-machine's, gets " (" || its id's last 4 characters || ")" appended. Machine
    -- names are lower case by MACHINE_NAME, so two machines cannot collide and no machine is renamed.
    UPDATE devices SET name = name || ' (' || substr(id, 23) || ')'
     WHERE kind <> 'machine' AND EXISTS (
       SELECT 1 FROM devices o WHERE o.id <> devices.id AND o.name = devices.name COLLATE NOCASE
         AND (o.kind = 'machine' OR o.id < devices.id));
    CREATE UNIQUE INDEX devices_name_nocase ON devices(name COLLATE NOCASE);
    ```
    SQLite's `NOCASE` folds ASCII only; machine names are ASCII, so every name `--to` and `--from` can address is covered. The index makes `create_device` and `rename_device` answer M0's 409 `name_taken` through their existing `IntegrityError` path; `redeem_code` and Task 3b's C5 alias check compare with `COLLATE NOCASE` too. M1's CLI already resolves `--from` as exact id, then exact name, then a unique case-insensitive name, refusing an ambiguous one (M1 final fix wave); Task 8's `--to` reuses that function and can rely on there being at most one match.
  - `tests/conftest.py`: `enrolled_cli` passes `--replace`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_enrollment.py (additions)
def test_a_live_machines_name_needs_replace(conn):
    now = now_utc()
    first = en.redeem_code(conn, en.mint_code(conn, now).code, "box", "linux", now)
    m = en.mint_code(conn, now)
    with pytest.raises(ApiError) as err:
        en.redeem_code(conn, m.code, "box", "linux", now)
    assert (err.value.status, err.value.code) == (409, "name_taken")
    assert "--name" in err.value.message and "--replace" in err.value.message
    assert conn.execute("SELECT used_at FROM enroll_codes WHERE id = ?", (m.id,)).fetchone()[0] is None
    again = en.redeem_code(conn, m.code, "box", "linux", now, replace=True)
    assert again.replaced and again.device["id"] == first.device["id"]

def test_names_are_matched_without_case(conn, client): ...
    # a browser "Box" (POST /devices) -> enrolling "box" -> 409 name_taken even with replace=True;
    # POST /devices {"name": "LARK-DEV"} while the machine lark-dev exists -> 409 name_taken

# tests/test_tailnet.py (addition)
def test_enroll_replace_must_be_a_boolean(tclient, conn): ...       # "replace": "yes" -> 422 bad_replace

# tests/test_devices.py (additions)
def test_browser_rename_is_unique_without_case(client, device): ...   # a second browser renamed "TEST BROWSER" -> 409 name_taken
def test_a_machine_keeps_its_name(client, machine): ...               # PATCH -> 409 machine_name_fixed; a browser still renames

# tests/test_db.py (addition)
def test_0004_renames_colliding_non_machines(tmp_path, monkeypatch): ...
    # migrate with db._migration_files limited to versions 1-3 (monkeypatched, as test_migrate_failure_rolls_back does), insert a machine "box", a browser "Box" and an older browser "pad" plus a newer "PAD";
    # migrate -> "box" and "pad" unchanged, "Box (xxxx)" and "PAD (xxxx)" suffixed with their ids' last 4 characters,
    # and inserting "BOX" now raises sqlite3.IntegrityError
```

`tests/test_enrollment.py`: replace M1's `test_a_revoked_machines_name_is_taken_and_the_code_survives` (line 119) with `test_a_revoked_machine_name_is_revived` (revoked by the same `UPDATE devices SET revoked_at` the old test uses at line 122; same id, `revoked_at` cleared, `replaced` true, the code used, the device's old items keep sender name `box`); add `test_a_browsers_name_is_still_taken` (a live or revoked browser holding the name still answers 409 `name_taken` and leaves the code unused, which keeps the old test's second half).

- [ ] **Step 2: Run** `uv run pytest tests/test_enrollment.py tests/test_tailnet.py tests/test_devices.py tests/test_db.py -q` — expect FAIL.
- [ ] **Step 3: Implement.** The `replace` check runs before the code is looked up, so a bad body never spends a code.
- [ ] **Step 4: Run** `uv run pytest -q && uv run ruff check .`; `pnpm -C web test && pnpm -C web build`; `DROP_E2E_PORT=8760 pnpm -C web e2e` — expect PASS (M1's e2e enrolment uses a fresh name).
- [ ] **Step 5: Commit** — `git commit -m "feat(enroll): replace guard, revived names, names unique ignoring case"`

---

### Task 3b: Agent API on T, presence, device list, revocation (lane S; after Task 2)

**Files:**
- Create: `drop/server/presence.py`, `drop/server/device_auth.py`, `drop/server/routes_agent.py`, `tests/test_presence.py`, `tests/test_agent_api.py`, `tests/test_revoke.py`
- Modify: `drop/server/app_tailnet.py` (import `require_device` from `device_auth`; include `routes_agent.router`; `presence` argument; the 404/405 envelope), `drop/server/app_web.py` (`app.state.presence`, `app.state.presence_writer`), `drop/server/main.py` (pass W's presence to T), `drop/server/devices.py` (`list_all(conn, presence)`, `DELETE /devices/{id}`), `tests/conftest.py` (`tailnet_app` passes `presence=app.state.presence`), `tests/test_tailnet.py` (the additions below; M1's line 301 builds `build_tailnet_app(settings, broker=…, blobs=…)` and keeps working because `presence` defaults to a fresh registry)

**Interfaces:**
- Consumes: Task 1 (`pending_for`, `claim`, `renew`, `complete`, `fail`, `end_open_tx`, `sse_frames(accept=)`), Task 2; M1 `require_device`, `_bearer_token`, `_bad_token`, `_LAST_SEEN_EVERY`, `TOKEN_SHAPE`, `device_for_token`, `devices.list_all(conn)`, `TailnetGuard` (order `wrong_user`, `browser_refused`, `client_too_old`, content type); Task 1's root fixture `other_machine` (`thinkpad`). The C5 alias check compares names with `COLLATE NOCASE`, which Task 3a's index makes exact; before 3a lands it still compares that way.
- Produces:
  - `device_auth.require_device`, `_bearer_token`, `_bad_token` and `_LAST_SEEN_EVERY`, with a module logger (moved verbatim from `app_tailnet.py`; `app_tailnet` re-exports `require_device` so M1's imports keep working). No test pins the logger name. FastAPI resolves `require_device` twice per T request (the router dependency and the `dependency_overrides` of `require_owner`); it may only do what is harmless twice (its once-a-minute `last_seen_at` write is), so presence is joined by the agent stream itself, never here.
  - `presence.PRESENCE_GRACE_S = 15.0`. `class Presence(*, grace_s: float = PRESENCE_GRACE_S, clock: Callable[[], float] = time.monotonic)`, every method safe from any thread (one `threading.Lock`; `on_change` is called after the lock is released, in the caller's thread), `clock` a public attribute tests may replace:
    - `join(device_id: str) -> Ticket` (`Ticket` has `.device_id` and `.closed: asyncio.Event | None`, bound to the running loop of the caller, `None` when `join` is called with no running loop, as Task 8's `hold_presence` does from test code); returns after recording; calls `on_change(device_id, True)` when the device had no stream and was not inside its grace.
    - `leave(ticket) -> None` — when it was the last stream, remembers `left_at = clock()`.
    - `due() -> list[str]` — devices whose last stream left at least `grace_s` ago and have none open; forgets them and calls `on_change(id, False)` for each.
    - `online(device_id) -> bool`; `kick(device_id) -> None` (sets `closed` on its tickets through `loop.call_soon_threadsafe`).
    - `on_change: Callable[[str, bool], None] | None` — set by the app to submit `record_presence(settings, broker, device_id, online)` to `app.state.presence_writer`, a `ThreadPoolExecutor(max_workers=1)` (one worker keeps the writes in order): one `EventLog.tx()` that sets `last_seen_at` and appends `device.online`/`device.offline`. A test waits for every earlier write with `app.state.presence_writer.submit(lambda: None).result(timeout=5)`.
    - The agent stream schedules `due()` with `loop.call_later(grace_s + 0.1, …)` after `leave`; tests call `due()` directly with a fake clock.
  - `build_tailnet_app(settings, *, broker, blobs, presence: Presence | None = None)` — `None` gives T a fresh `Presence()` (M1's tests that build T alone); `main` passes W's.
  - `routes_agent.router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_device)])` with every C5 route; included only in `build_tailnet_app`. The agent stream is an `_EventStream`-like response that joins presence in `__call__` before streaming, ends when the ticket's `closed` is set, and always leaves in `finally`; `accept = lambda e: e["type"].startswith("delivery.") and e["device_id"] == me`.
  - `complete` checks `result` before anything else: `null` for a notify delivery; else an object with `path` a string ≤ 4096 characters, `placed` a list of at most 10 000 strings, `renames` a list of at most 10 000 `{"from","to"}` string pairs, nothing else. Anything other → 422 `bad_result`, and the claim stays.
  - `devices.list_all(conn, presence) -> list[dict]` — C7 shape; used by `GET /devices` on W (in `devices.py`) and on T (`app_tailnet.devices`, which reads `request.app.state.presence`).
  - `devices.revoke(conn, events, presence, device_id, now) -> None` and route `DELETE /devices/{id}` on W (C4).
  - **T answers unknown paths with the error envelope** (M1 final review A Minor 6): `build_tailnet_app` registers a handler for Starlette's `HTTPException` that answers 404 `{"error": {"code": "not_found", "message": "There is nothing here."}}` and 405 `{"error": {"code": "method_not_allowed", …}}`, with T's `Cache-Control: no-store`; other statuses keep their own answer.
  - `tests/conftest.py`: `tailnet_app` passes `presence=app.state.presence` (next to M1's `broker=` and `blobs=`).

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_presence.py
def test_join_leave_grace_and_due():
    t = [0.0]; changes = []
    p = Presence(grace_s=15, clock=lambda: t[0]); p.on_change = lambda d, on: changes.append((d, on))
    a = p.join("M"); b = p.join("M")
    assert p.online("M") and changes == [("M", True)]
    p.leave(a); p.leave(b); t[0] = 14.9
    assert p.online("M") and p.due() == []
    t[0] = 15.0
    assert p.due() == ["M"] and not p.online("M") and changes[-1] == ("M", False)

def test_a_quick_reconnect_is_not_a_transition():
    # join, leave at t=0, join again at t=3 -> on_change called once in total; due() at t=20 -> []

def test_kick_closes_every_stream_of_a_device(): ...
def test_join_and_leave_work_from_another_thread(): ...
    # join/leave from a threading.Thread with no loop -> ticket.closed is None, online() follows, no exception
```

```python
# tests/test_agent_api.py
@pytest.mark.parametrize("method,path", [("GET", "/api/v1/agent/deliveries"), ("PUT", "/api/v1/agent/state"),
    ("POST", "/api/v1/deliveries/01JF8Z3Q4X5Y6Z7A8B9C0D1E2F/claim"), ("GET", "/api/v1/agent/events")])
def test_agent_routes_exist_only_on_T(client, method, path):
    assert client.request(method, path, json={} if method != "GET" else None).status_code == 404

def test_state_report_is_stored_and_listed(mclient, client, conn):
    state = {"version": "0.3.0", "platform": "linux", "runs_as": "systemd", "home": "/home/o",
             "roots": [{"alias": "inbox", "path": "/home/o/Drop", "configured": "~/Drop"}], "aliases": ["mf-pc-wsl"]}
    assert mclient.put("/api/v1/agent/state", json=state).json() == {"aliases_refused": []}
    dev = next(d for d in client.get("/api/v1/devices").json()["devices"] if d["name"] == "lark-dev")
    assert dev["agent"]["roots"][0]["path"] == "/home/o/Drop" and dev["aliases"] == ["mf-pc-wsl"]
    assert dev["online"] is False
    mclient.put("/api/v1/agent/state", json=state)  # unchanged -> no second device.updated
    assert conn.execute("SELECT count(*) FROM events WHERE type='device.updated'").fetchone()[0] == 1

@pytest.mark.parametrize("bad", [{"roots": [{"alias": "Inbox", "path": "/x", "configured": "/x"}]},
    {"roots": [{"alias": "notify", "path": "/x", "configured": "/x"}]},
    {"roots": [{"alias": f"r{i}", "path": "/x", "configured": "/x"} for i in range(33)]},
    {"home": "/h\x00"}])
def test_bad_state_is_refused(mclient, bad): ...   # 422 bad_state

def test_an_alias_taken_by_another_device_is_refused(mclient, other_machine): ...
    # aliases ["thinkpad"] -> {"aliases_refused": ["thinkpad"]}

def test_pending_claim_progress_complete_over_http(mclient, dclient, machine): ...
    # create via W; GET agent/deliveries lists it; claim -> {"delivery","claim","item"} with
    # item["entries"]; progress {"claim","bytes":10} -> 200; complete -> delivered; a second claim -> 409 not_pending

def test_another_machines_token_gets_404(tailnet_app, mclient, dclient, machine, other_machine):
    other = TestClient(tailnet_app, base_url="http://127.0.0.1:8761",
                       headers={"Authorization": f"Bearer {other_machine.token}", "Drop-Client-Version": VERSION})
    # a delivery to lark-dev, claimed by mclient (claim c); other posts claim, progress {"claim": c, "bytes": 1},
    # complete {"claim": c, "result": None} and fail {"claim": c, "code": "x", "message": "y"}
    # -> each 404 not_found; GET agent/deliveries for other -> []; the delivery is still "claimed"

@pytest.mark.parametrize("result", [{"path": 1, "placed": [], "renames": []}, {"path": "/p", "placed": "x", "renames": []},
    {"path": "/p", "placed": [], "renames": [{"from": "a"}]}, {"path": "/p", "placed": [], "renames": [], "extra": 1}, []])
def test_complete_checks_the_result(mclient, dclient, machine, result): ...
    # claimed folder delivery; complete with that result -> 422 bad_result; the delivery stays claimed

def test_agent_stream_marks_online_and_carries_only_own_deliveries(app, tailnet_app, machine, other_machine, monkeypatch):
    # app.state.presence.clock replaced by a fake clock t[0];
    # One asyncio.run with httpx.AsyncClient(transport=httpx.ASGITransport(...)) for both apps
    # (ASGITransport buffers a body, so the stream is made finite): events.MAX_STREAM_S patched to
    # 1.0; start GET /api/v1/agent/events for `machine` as a task; while it is open (after
    # presence_writer.submit(lambda: None).result()) GET /devices shows lark-dev online True and thinkpad
    # online False; create one delivery to each machine through W; the frames read contain exactly one
    # "event: delivery.created" (lark-dev's); after the stream ends, t[0] += 20, presence.due(), and one more
    # presence_writer flush, online is False and events hold device.online then device.offline
```

```python
# tests/test_revoke.py
def test_revoke_kills_token_and_cancels(client, mclient, machine, conn, events, dclient):
    # a pending delivery to lark-dev; DELETE /api/v1/devices/<id> -> 204;
    # mclient.get("/api/v1/me") -> 401 bad_token; the delivery is cancelled with error.code "revoked";
    # GET /devices omits lark-dev; the old items keep sender name "lark-dev"
    # (enrolling the name again is Task 3a's test_a_revoked_machine_name_is_revived)

def test_only_machines_are_revocable(client, device): ...   # 409 not_a_machine
def test_revoke_closes_the_agent_stream(app, tailnet_app, machine): ...  # presence.kick ends the stream
```

```python
# tests/test_tailnet.py (additions)
def test_unknown_paths_on_t_answer_the_envelope(tclient, mclient):
    for c in (tclient, mclient):
        r = c.get("/api/v1/nothing-here")
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    assert mclient.put("/client/", json={}).json()["error"]["code"] == "method_not_allowed"
def test_events_stream_over_t(mclient, monkeypatch): ...
    # events.MAX_STREAM_S patched to 0.05 (as tests/test_events.py:232 does); an item posted through
    # mclient first; GET /api/v1/events?since=0 -> 200 text/event-stream holding "event: item.created"
def test_browser_refused_comes_before_client_too_old(tclient):
    r = tclient.get("/api/v1/me", headers={"Origin": "https://drop.test", "Drop-Client-Version": "0.1.0"})
    assert (r.status_code, r.json()["error"]["code"]) == (403, "browser_refused")
```

- [ ] **Step 2: Run** `uv run pytest tests/test_presence.py tests/test_agent_api.py tests/test_revoke.py tests/test_tailnet.py tests/test_devices.py tests/test_main.py -q` — expect FAIL.
- [ ] **Step 3: Implement.** In `main.py` (as it stands after M1's final fix wave: `serve_all` runs both `_Server`s and captures signals once), W is already built first and its `broker` and `blobs` passed to T; pass `app.state.presence` the same way. W's lifespan shuts `presence_writer` down. The T route walk (M1) must still pass: every new T route needs a token.
- [ ] **Step 4: Run** `uv run pytest -q && uv run ruff check .`; `pnpm -C web test && pnpm -C web build`; `DROP_E2E_PORT=8760 pnpm -C web e2e` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(agent-api): claim protocol on listener T, presence, revocation"`

---

### Task 4a: Harden the safe writer for unattended use (lane A)

This task owns every safe-writer item M1 deferred (ledger `.superpowers/ledger-m1-backup.md`, the "→ M2" entries of M1's Tasks 5 and 8) and the writer hooks the agent needs; Task 4b adds the deny list on top. What M1 already did is **not** redone: `sub_segments` (a `sub` segment `safe_segment` would change, such as `D:evil`, is refused with `bad_path`/`unsafe_name`, covered by `HOSTILE_SUBS` in `tests/test_safewrite.py`) and the resolved-path containment check of the final target (`bad_path`/`outside_root`).

**Files:**
- Modify: `drop/common/safewrite.py`, `drop/common/fsops.py`, `drop/common/names.py`, `drop/common/ids.py` (`ulid_ms`), `drop/cli/cmd_get.py` (uses `text_item_file` and the writer's mtime rule; reports a partial placement; hints for the new codes), `tests/test_safewrite.py`, `tests/test_fsops.py`, `tests/test_names.py`, `tests/test_cli_get.py` (its two `bad_mtime` tests, lines 182–200, change as below)

**Interfaces:**
- Consumes: M1's `write_item(root, files, empty_dirs, fetch, *, sub="", host_url=None) -> WriteResult`, `WriteResult(placed: list[Path], renames: list[Rename])`, `sub_segments`, `_walk_sub`, `_stage_file`, `_place`, `MAX_CLASH_NUMBER`, `ManifestFile(path, sha256, size, mtime=None, key=None)`, `WriteRefused(code, detail="")`, `fsops.no_replace_rename`, `is_link_like`, `mark_of_the_web`, `names.plan_paths`, `safe_segment`, `numbered`, `_key`, `_RESERVED`, `WINDOWS_MAX_PATH = 259`, `Rename(original, written)`; `cmd_get._text_file`, `_cut`, `TITLE_NAME_UNITS`, `EARLIEST_MTIME`, `_REFUSED`, `_refusal`.
- Produces:
  - `ManifestFile` gains `mode_exec: bool = False` (after `key`; M1 callers unchanged).
  - `WriteRefused(code, detail="", *, placed: list[Path] | None = None, renames: list[Rename] | None = None)` — `.placed` and `.renames` (both `[]` by default) say what this call had already put in place when it was refused. Only a refusal during placement (`too_many_clashes`, `place_failed` on a later top-level name) can carry entries; every other refusal places nothing.
  - `safewrite.WRITE_REFUSED_CODES: frozenset[str]` — M1's `bad_path`, `path_too_long`, `size_mismatch`, `hash_mismatch`, `symlink_in_path`, `not_a_directory`, `too_many_clashes`, plus `bad_manifest`, `bad_server_url`, `no_mark_of_the_web`, `place_failed`, `denied`, `blocked_type`. A test reads `safewrite.py` and asserts every `WriteRefused("<code>"` literal is in the set.
  - `Vet = Callable[[Path, list[str]], None]` — called with the lexical target directory (resolved root joined with the `sub` segments) and the planned relative paths (after `plan_paths`, before clash numbering); raises `WriteRefused`.
  - `VetHead = Callable[[str, bytes], None]` — called per staged file with its planned relative path and its first 8 bytes, after the hash check.
  - `write_item(root, files, empty_dirs, fetch, *, sub="", host_url=None, restore_exec: bool = False, vet: Vet | None = None, vet_head: VetHead | None = None) -> WriteResult`; it returns `WriteResult.placed` as absolute resolved paths (the target joined with each placed top-level name; Task 7 relies on it). New order, every step before 9 touching nothing on disk:
    1. `host_url` checked once: `has_unsafe_chars` → `WriteRefused("bad_server_url")` (M1 raised a raw `ValueError` from `mark_of_the_web`, per file, mid-staging).
    2. `sub_segments(sub)` (M1).
    3. `plan_paths(paths, dir_count=len(empty_dirs))` (empty directories numbered as directories, below).
    4. Every `mtime`: not exactly the `to_iso` form → `WriteRefused("bad_manifest", path)`; well formed but before `EARLIEST_MTIME` (moved here from `cmd_get`, 1601-01-02) → the file is written and its mtime is **not** restored. 1970 is a valid mtime (a zero mtime is common). An `OSError`/`OverflowError` from `os.utime` likewise leaves the mtime unrestored instead of failing.
    5. Resolve the root (M1).
    6. Walk the existing prefix of `sub` **without creating anything**: per segment, `is_link_like` → `symlink_in_path`, not a directory → `not_a_directory`, and `resolve(strict=True).is_relative_to(base)` → else `bad_path`/`outside_root` (the containment check per segment inside the walk, not only once at the end).
    7. Windows length check (below), on `win32` only.
    8. `vet` (Task 4b puts the deny check in front of it).
    9. Create the missing `sub` folders one by one; each re-checked right after `mkdir` with `is_link_like` and the per-segment containment check. The folders this call created are remembered.
    10. Stage at the root (below), each file fsynced; then place.
    11. On any failure from step 9 on: remove the staging folder, then `os.rmdir` the `sub` folders this call created, deepest first, ignoring a folder that is no longer empty (something was placed in it, or someone else wrote there). A staging folder that cannot be removed is logged by count (`log.warning("staging left behind: %d entries", n)`, no names) and left for `sweep_staging`, not hidden by `ignore_errors`.
  - Staging is `<resolved root>/.drop-staging-<ULID>` (always at the root, never inside `sub`), so one sweep per root finds every leftover. A `sub` on another filesystem than the root makes the rename fail with `EXDEV`, which is `place_failed`.
  - The Windows length rule is a pure function, tested on every OS with plain strings: `safewrite.windows_length_problem(base: str, segments: list[str], planned: list[str], dir_count: int, staging_name: str) -> str | None` returns the first planned path that does not fit. Lengths are counted in UTF-16 code units (`names.utf16_units(s)`, a character above U+FFFF is 2). A file's full path plus `:Zone.Identifier` (16 units, the stream the mark adds) must be at most `WINDOWS_MAX_PATH` (259); a directory's full path (every parent of a file, every empty directory, the staging folder and the `sub` folders) at most `names.WINDOWS_MAX_DIR = 247` (CreateDirectory's 248 including its terminating null). Both the staged path (`base\.drop-staging-<ULID>\rel`) and the final path (`base\sub…\rel`, its top-level name lengthened by ` (999)`, the longest a clash can make it) must fit. Refused with `path_too_long` and the planned path as detail.
  - The Mark of the Web keeps failing closed (M1 ruling). An `OSError` from `mark_of_the_web` (FAT32/exFAT, some SMB shares refuse the stream) becomes `WriteRefused("no_mark_of_the_web", rel)` instead of a raw `OSError` that `drop get` reported as `write_failed`.
  - Each staged file is flushed and `os.fsync`ed on its own write handle before the handle closes; on POSIX the target directory is fsynced after the last placement.
  - `restore_exec=True` with `mode_exec=True`, POSIX only: `chmod` adds `0o111 & ~umask` (read bits mirrored: `u+x`, and `g+x`/`o+x` only where `g+r`/`o+r` are set). Never on Windows; never when `restore_exec` is false.
  - `fsops.no_replace_rename` raises `FileExistsError` **only** when the destination name itself is taken. Any error after the destination has been claimed (the directory fallback's child moves) is raised as `fsops.PartialMove(OSError)`. `_place` tries the next number only on `FileExistsError`; `PartialMove` and every other `OSError` (`EXDEV`, `EACCES`, a Windows path error) become `WriteRefused("place_failed", name)` carrying what was placed before.
  - `WriteResult.renames` has one entry per manifest path that changed: a clash on a top-level name already renamed by `plan_paths` (`CON` → `_CON` → `_CON (1)`) is folded into that entry (`Rename("CON", "_CON (1)")`) instead of adding a second `Rename("_CON", "_CON (1)")` whose original is not in the manifest. A clash on an unchanged top-level name still adds `Rename(top, numbered)` (M1's `test_clash_rename_carries_into_earlier_renames` stays as it is).
  - `names.py`:
    - `_RESERVED` gains `CONIN$` and `CONOUT$`.
    - `plan_paths(paths: list[str], *, dir_count: int = 0)` — the last `dir_count` paths are empty directories, so their last segment is numbered as a directory (`v1.2` → `v1.2 (1)`, not `v1 (1).2`; M1's `is_dir = i < len(segments) - 1` treats them as files).
    - Collision keys follow NTFS too: two names in one directory collide when their NFC casefold keys match **or** their per-character simple uppercase keys match (NTFS compares through its upcase table, so `ı.txt` and `I.txt` are the same name there although casefold tells them apart). `_keys(segment) -> tuple[str, str]` replaces `_key`; over-numbering where only one rule matches (`ß`/`ss`) is harmless.
    - `utf16_units(s: str) -> int`; `WINDOWS_MAX_DIR = 247`; `ZONE_STREAM = ":Zone.Identifier"`.
  - `safewrite.sweep_staging(root: Path, *, older_than_s: float = 3600, now: Callable[[], float] = time.time) -> int` — removes `root/.drop-staging-<ULID>` folders whose ULID timestamp is older than `older_than_s`; skips anything link-like and any name that is not exactly that pattern; returns the count. The ULID's first 10 Crockford characters are its milliseconds; `drop/common/ids.py` has no decoder yet, so this task adds `ids.ulid_ms(value: str) -> int` and the test helper `ulid_at(seconds: float) -> str` in `tests/test_safewrite.py` (Task 6b imports it from there, `from tests.test_safewrite import ulid_at`, rather than writing a second one).
  - `safewrite.text_item_file(item: dict) -> tuple[ManifestFile, bytes]` — M1's `cmd_get._text_file`, moved with `_cut` and `TITLE_NAME_UNITS` (and its comment, updated: with staging at the root and the 16-unit stream, an 80-unit title fits below a root of about 115 characters). Two deferred M1 fixes: a title holding a control or bidi character (`has_unsafe_chars`) falls back to `<id>.txt` instead of refusing the whole item, and a title already ending in `.txt` (any case) does not get a second one. `ValueError` for a non-string text (the caller maps it: `bad_response` in `drop get`).
  - `cmd_get`: imports `text_item_file` and `EARLIEST_MTIME` from the writer. This task changes `_mtime` (M1's fix wave left it to M2): a malformed value is now `bad_response` (exit 4, the server's answer is wrong) instead of `bad_mtime`, and a well-formed value before 1601-01-02 is no longer refused — it goes to the writer, which writes the file without restoring its mtime; the code `bad_mtime` disappears. `_REFUSED` gains `bad_manifest`, `place_failed` and `no_mark_of_the_web` (`"This folder cannot hold Windows' mark of a downloaded file"`, hint `"Get the item into a folder on an NTFS drive (your Downloads folder, say), then copy it where you want it."`). A refusal whose `placed` is not empty is no longer reported as "nothing was written": `get` returns `Result({"ok": False, "item", "kind", "written": [...], "renames": [...], "error": <CliError>.as_json()}, lines, exit_code=EXIT_REFUSED)`, the shape `doctor` uses for a failure in its own shape, with a line `Wrote <path>.` per placed name before the error line.

- [ ] **Step 1: Write the failing tests** (added to the M1 suites, using their helpers: the `root` fixture, `write(root, content, **kw)`, `manifest`, `fetcher`, `after`, `sha256`, `symlink`, `posix_only`, `windows_only`; new in the module: `UMASK` (read once with `os.umask`), `ulid_at(seconds)`, and imports of `errno`, `re`, `sweep_staging`, `text_item_file`)

```python
def test_nothing_is_created_before_a_refusal(root):
    def vet(target, rels):
        raise WriteRefused("denied", rels[0])
    with pytest.raises(WriteRefused) as e:
        write(root, {"a.txt": b"1"}, sub="new/deeper", vet=vet)
    assert e.value.code == "denied" and after(root) == []

def test_vet_sees_the_lexical_target_and_planned_names(root):
    seen = []
    write(root, {"proj/CON.txt": b"x"}, sub="a", vet=lambda t, r: seen.append((t, r)))
    assert seen == [(root.resolve() / "a", ["proj/_CON.txt"])]

@pytest.mark.parametrize("mtime", ["yesterday", "2026-12-14T10:00:00", "2026-12-14T10:00:00.5Z", ""])
def test_a_malformed_mtime_is_refused_before_anything_is_written(root, mtime):
    with pytest.raises(WriteRefused) as e:
        write_item(root, [ManifestFile("a.txt", sha256(b"x"), 1, mtime=mtime)], [], fetcher({"a.txt": b"x"}))
    assert (e.value.code, e.value.detail) == ("bad_manifest", "a.txt") and after(root) == []

@pytest.mark.parametrize("mtime,kept", [("1970-01-01T00:00:00Z", True), ("1601-01-01T00:00:00Z", False)])
def test_an_unsettable_mtime_writes_the_file_without_it(root, mtime, kept):
    write_item(root, [ManifestFile("a.txt", sha256(b"x"), 1, mtime=mtime)], [], fetcher({"a.txt": b"x"}))
    assert (root / "a.txt").read_bytes() == b"x"
    assert ((root / "a.txt").stat().st_mtime == from_iso(mtime).timestamp()) is kept

def test_a_bad_host_url_is_refused_up_front(root):
    with pytest.raises(WriteRefused) as e:
        write(root, {"a.txt": b"1"}, host_url="https://drop.test/\r\nZoneId=0")
    assert e.value.code == "bad_server_url" and after(root) == []

@posix_only
@pytest.mark.parametrize("restore,want", [(True, 0o111 & ~UMASK), (False, 0)])
def test_exec_flag_only_when_asked(root, restore, want):
    # replaces M1's test_executable_bit_is_never_set, which passed mode_exec in `key` and could not fail
    write_item(root, [ManifestFile("run.sh", sha256(b"#!/bin/sh\n"), 10, mode_exec=True)], [],
               fetcher({"run.sh": b"#!/bin/sh\n"}), restore_exec=restore)
    assert (root / "run.sh").stat().st_mode & 0o111 == want

def test_vet_head_gets_the_first_bytes(root):
    heads = []
    write(root, {"a.bin": b"MZ\x90\x00rest"}, vet_head=lambda r, h: heads.append((r, h)))
    assert heads == [("a.bin", b"MZ\x90\x00rest")]

def test_staging_lives_at_the_root(root): ...
    # a fetch that records os.listdir(root) mid-write sees one ".drop-staging-<ULID>" at the root
    # while sub="x/y"

def test_created_sub_folders_are_removed_after_a_failure(root):
    with pytest.raises(WriteRefused):
        write_item(root, manifest({"a.txt": b"1"}), [], fetcher({"a.txt": b"2"}), sub="new/deeper")  # hash_mismatch
    assert after(root) == []

def test_an_existing_sub_folder_is_kept_after_a_failure(root):
    (root / "inbox").mkdir()
    with pytest.raises(WriteRefused):
        write_item(root, manifest({"a.txt": b"1"}), [], fetcher({"a.txt": b"2"}), sub="inbox/new")
    assert after(root) == ["inbox"]

def test_each_sub_segment_is_checked_for_containment(tmp_path, root, monkeypatch):
    # replaces M1's test_target_outside_the_root_is_refused, which patched _walk_sub as a whole:
    # Path.resolve is patched so that root/inbox resolves outside the root (a stand-in for any
    # trick past is_link_like); the walk refuses at that segment with bad_path/outside_root and
    # nothing is created below it or outside
    ...

def test_stale_staging_is_swept(root):
    now = 1_800_000_000.0
    old = root / f".drop-staging-{ulid_at(now - 7200)}"; old.mkdir(); (old / "f").write_bytes(b"x")
    fresh = root / f".drop-staging-{ulid_at(now - 60)}"; fresh.mkdir()
    (root / ".drop-staging-notaulid").mkdir()
    assert sweep_staging(root, now=lambda: now) == 1
    assert not old.exists() and fresh.exists() and (root / ".drop-staging-notaulid").exists()

@posix_only  # the fallback is the POSIX path without renameat2; Windows never takes it
def test_a_clash_inside_a_fallback_move_is_not_a_name_clash(root, monkeypatch):
    # force the fallback (fsops._renameat2_noreplace -> False); make the first child move raise
    # FileExistsError; write_item raises WriteRefused("place_failed") and never tries "proj (1)"

def test_any_other_placement_error_is_place_failed(root, monkeypatch):
    # no_replace_rename raises OSError(errno.EXDEV) for the second top-level name:
    # WriteRefused("place_failed", "b.txt") with .placed == [root.resolve() / "a.txt"]

def test_a_partial_placement_says_what_was_placed(root):
    (root / "b.txt").write_bytes(b"old")
    for n in range(1, 1000):
        (root / f"b ({n}).txt").write_bytes(b"old")
    with pytest.raises(WriteRefused) as e:
        write(root, {"a.txt": b"1", "b.txt": b"2"})
    assert e.value.code == "too_many_clashes" and e.value.placed == [root.resolve() / "a.txt"]

def test_no_mark_of_the_web_is_its_own_refusal(root, monkeypatch):
    def refuse(path, host_url=None):
        raise OSError(errno.EINVAL, "no streams here")
    monkeypatch.setattr(safewrite, "mark_of_the_web", refuse)
    with pytest.raises(WriteRefused) as e:
        write(root, {"a.txt": b"1"}, host_url="https://drop.test/")
    assert (e.value.code, e.value.detail) == ("no_mark_of_the_web", "a.txt") and after(root) == []

def test_a_sanitised_and_clashed_top_level_name_has_one_rename(root):
    (root / "_CON").write_bytes(b"old")
    assert write(root, {"CON": b"1"}).renames == [Rename("CON", "_CON (1)")]

def test_files_are_fsynced_before_they_are_placed(root, monkeypatch): ...
    # record os.fsync calls and no_replace_rename calls; every staged file's fsync precedes the rename

# base is 24 units; the staging folder and its two separators add 42
@pytest.mark.parametrize("planned,dir_count,ok", [
    (["a" * 150 + ".txt"], 0, True),           # 220 units staged, 236 with the stream
    (["a" * 186 + ".txt"], 0, False),          # 256 staged: M1 let it through, the stream does not fit
    (["d" * 190], 1, False),                   # an empty directory of 256 units, over 247
    (["\U0001F600" * 90 + ".txt"], 0, False)])  # 184 UTF-16 units, though only 94 characters
def test_windows_length_counts_units_stream_and_directories(planned, dir_count, ok):
    base = "C:\\Users\\owner\\Downloads"
    problem = safewrite.windows_length_problem(base, [], planned, dir_count, ".drop-staging-" + "0" * 26)
    assert (problem is None) is ok

def test_text_item_file():
    f, data = text_item_file({"id": "01J", "title": "a:b", "text": "hi"})
    assert (f.path, data) == ("a_b.txt", b"hi\n")
    assert text_item_file({"id": "01J", "title": "", "text": "hi"})[0].path == "01J.txt"
    assert text_item_file({"id": "01J", "title": "a\u202eb", "text": "hi"})[0].path == "01J.txt"
    assert text_item_file({"id": "01J", "title": "notes.TXT", "text": "hi"})[0].path == "notes.TXT"

def test_every_refusal_code_is_listed():
    src = Path(safewrite.__file__).read_text(encoding="utf-8")
    assert set(re.findall(r'WriteRefused\("([a-z_]+)"', src)) <= safewrite.WRITE_REFUSED_CODES
```

`tests/test_names.py`: `safe_segment` rows `("CONIN$", "_CONIN$")`, `("conout$.txt", "_conout$.txt")`; `plan_paths(["a/x", "v1.2", "V1.2"], dir_count=2) == (["a/x", "v1.2", "V1.2 (1)"], [Rename("V1.2", "V1.2 (1)")])`; `plan_paths(["ı.txt", "I.txt"])[0] == ["ı.txt", "I (1).txt"]`.

`tests/test_fsops.py`: `test_a_failure_inside_the_fallback_is_a_partial_move` (fallback forced, a child move fails → `PartialMove`, not `FileExistsError`; `@posix_only`, as M1's `rename_mode` fixture already skips the fallback on Windows).

`tests/test_cli_get.py`: M1's `test_a_malformed_mtime_is_refused_before_anything_is_fetched` (line 182) now expects exit 4 `bad_response`, and `test_an_mtime_before_1601_is_refused` (line 194) becomes `test_an_mtime_before_1601_is_written_without_it` (exit 0, the file written); `test_a_partial_placement_lists_what_was_written` (`--json`: `ok` false, `error.code` `too_many_clashes`, `written` holds the first name, exit 5); `test_no_mark_of_the_web_has_its_hint` (writer monkeypatched; exit 5, the hint names NTFS); `test_a_hostile_title_falls_back_to_the_id` (the item JSON served by a stub, since the server refuses such titles).

- [ ] **Step 2: Run** `uv run pytest tests/test_safewrite.py tests/test_fsops.py tests/test_names.py tests/test_cli_get.py -q` — expect FAIL.
- [ ] **Step 3: Implement.** M1's other `drop get` tests must keep passing (`restore_exec` defaults to `False`; `drop get` passes neither `vet` nor `vet_head`). Any `except Exception` added for the staging cleanup carries `# noqa: BLE001 - <reason>`.
- [ ] **Step 4: Run** `uv run pytest -q && uv run ruff check .`; `pnpm -C web test && pnpm -C web build`; `DROP_E2E_PORT=8780 pnpm -C web e2e` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "fix(common): safe writer refuses before touching disk, fsyncs, sweeps staging, reports partial placement"`

---

### Task 4b: One deny list for `drop get` and the agent (lane A; after Task 4a)

**Files:**
- Create: `drop/common/deny.py`, `tests/test_deny.py`
- Modify: `drop/common/safewrite.py` (`denied_paths`, `allow_tool_files`), `drop/cli/cmd_get.py` (the deny list; `--allow-tool-files`; the `denied` hint), `tests/test_safewrite.py`, `tests/test_cli_get.py`

**Interfaces:**
- Consumes: Task 4a's `write_item`, `WriteRefused`, `Vet`, `WRITE_REFUSED_CODES` (which already lists `denied`); M1 `ctx.environ`, `ctx.config_dir()`.
- Produces:
  - **The deny list, one for both callers** (review B of M1: `drop get --out .` in a Claude Code project would write a fetched `CLAUDE.md` or `.claude/` there). `drop/common/deny.py`, pure, no I/O:
    - `TOOL_NAMES = frozenset({".claude", "claude.md", "claude.local.md", ".mcp.json", ".vscode", ".envrc", ".git"})` — names a tool loads or runs on its own when it opens a folder (Claude Code's instructions, settings, hooks and MCP servers; VS Code's tasks and settings; direnv; git's hooks, `core.fsmonitor` and `core.hooksPath`). The tool-name rule (casefold) has two halves, and **neither looks inside an item**:
      - **Top level only.** The first segment of each planned path, the item's own name as it lands directly in the destination folder, is refused when it is in the set: a file item `CLAUDE.md`, a folder item `.claude` or `.vscode`, a lone `.envrc`. A segment below that is written normally: a folder item `myproject` holding `myproject/CLAUDE.md`, `myproject/.vscode/tasks.json`, `myproject/.envrc` or `myproject/.git/hooks/…` is a project being moved, and it changes nothing until someone opens that project on purpose. Passing a project folder between machines is a core use; refusing on contents would break it.
      - **The destination folder.** A `sub` segment in the set, or a component of the resolved target (root plus `sub` for a delivery, the `--out` folder for `drop get`) in the set, is refused: Drop never writes into an existing `.claude`, `.vscode` or `.git` folder (`--out .claude/commands`, `sub=".git/hooks"`). This is how the spec §6 entry `.claude` is kept: the spec puts it beside startup folders and `~/.ssh`, places that load what lands in them, and this half applies at any depth of the destination.
    - `builtin_paths(*, platform, home: PurePath, environ, config_dir: PurePath) -> tuple[PurePath, ...]` — absolute folders and files never written into, whatever the target: every platform `config_dir` (the token and `agent.toml`), `~/.ssh`, `~/.claude`, `~/.config/drop`, `~/.gnupg`, `~/.gitconfig`, `~/.config/git`; Linux `~/.bashrc`, `~/.bash_profile`, `~/.bash_login`, `~/.bash_logout`, `~/.profile`, `~/.zshrc`, `~/.zshenv`, `~/.zprofile`, `~/.zlogin`, `~/.config/fish`, `~/.config/autostart`, `~/.config/systemd`, `~/.local/share/systemd`, `~/.config/environment.d`, `~/.pam_environment`, `~/.xprofile`, `~/.xsessionrc`, `~/.local/share/applications`, `~/.local/bin`, `~/bin`, `~/.config/powershell`; Windows `%APPDATA%\Microsoft\Windows\Start Menu` (holds Startup), `%PROGRAMDATA%\Microsoft\Windows\Start Menu`, `%APPDATA%\Microsoft\Windows\SendTo`, `~\Documents\WindowsPowerShell`, `~\Documents\PowerShell`, and the same two under `%OneDrive%\Documents` when `OneDrive` is set. An environment variable that is absent or empty (`APPDATA`, `PROGRAMDATA`, `OneDrive`; M1's `make_cli` passes none) contributes no entry: never a relative path, never an error. This covers the spec §6 list (startup and Start Menu, SendTo, `~/.ssh`, shell profiles, `~/.config/autostart`, systemd user directories, `.claude`, PowerShell profile directories) plus the additions in "Decisions". (It lives here, not in the agent's policy, so `drop get` uses it too.)
    - `check(target: Path, rels: list[str], denied_paths: Sequence[PurePath], *, allow_tool_files: bool = False) -> None` — `WriteRefused("denied", <rel>)` when `target` or `target / rel` equals or lies inside a denied path (comparison on `os.path.normcase` of absolute paths, casefolded on every OS: refusing more is safe), or when the destination half of the tool-name rule refuses `target`, or, unless `allow_tool_files`, when the first segment of a planned path is in `TOOL_NAMES`. `allow_tool_files` lifts only that top-level half; never the destination half, never `denied_paths`.
    - Refusal code: `denied` (already in `WRITE_REFUSED_CODES`), detail the planned path.
  - `write_item(…, denied_paths: Sequence[PurePath] = (), allow_tool_files: bool = False)` — two more keywords. Step 8 of Task 4a's order becomes `deny.check(target, planned, denied_paths, allow_tool_files=…)`, then `vet`. The deny check always runs (with no `denied_paths` it still applies both halves of the tool-name rule).
  - `cmd_get` passes `denied_paths=deny.builtin_paths(platform=sys.platform, home=<USERPROFILE or HOME from ctx.environ, else Path.home()>, environ=ctx.environ, config_dir=ctx.config_dir())`. New flag `drop get … --allow-tool-files`: lifts the top-level half of the tool-name rule only (never the destination half, never the protected folders) for an owner who is moving their own project; its help says so. `_REFUSED` gains `denied` (`"Drop does not write this here: an item named like a file tools load on their own (CLAUDE.md, .claude, .mcp.json, .vscode, .envrc, .git) would land straight in this folder, or the folder itself is one tools load or is protected"`, hint `"Get it into an empty folder and look at it first. Only you can decide to allow it: drop get <id> --out DIR --allow-tool-files."` (the hint is the same for every `denied`; the flag does not help into a protected or tool folder, and the help says so)).

- [ ] **Step 1: Write the failing tests**

`tests/test_deny.py`: `test_tool_names_are_refused_only_at_the_top` (`CLAUDE.md`, `.claude/settings.json`, `.MCP.json`, `.vscode/tasks.json`, `.envrc`, `.git/config` → `denied`; `proj/CLAUDE.md`, `proj/.claude/settings.json`, `proj/.MCP.json`, `repo/.git/hooks/pre-commit`, `claude-notes.md`, `.github/x` pass); `test_a_tool_folder_as_destination_is_refused` (a target `<root>/.claude`, `<root>/proj/.vscode` or `<root>/repo/.git/hooks` → `denied` for a plain `a.txt`, also with `allow_tool_files=True`); `test_allow_tool_files_never_lifts_protected_paths` (`.ssh/authorized_keys` under a home target is still refused with `allow_tool_files=True`); `test_windows_deny_list_on_any_os` (`builtin_paths(platform="win32", home=PureWindowsPath(r"C:\Users\o"), environ={APPDATA, PROGRAMDATA, OneDrive}, config_dir=…)` holds the Start Menu folder and `OneDrive\Documents\PowerShell`); `test_the_spec_list_is_covered` (one row per spec §6 entry, Linux and Windows, each built with an explicit `platform=` so every row runs on every OS); `test_absent_windows_variables_add_nothing` (`builtin_paths(platform="win32", …, environ={})` holds no relative path and no Start Menu entry).

In `tests/test_safewrite.py`: `test_a_tool_file_inside_a_folder_item_is_written` (`write(root, {"myproject/CLAUDE.md": b"x", "myproject/.vscode/tasks.json": b"{}", "myproject/a.txt": b"a"})` → all three written); `test_a_top_level_tool_file_or_folder_is_refused` (parametrized: a file item `{"CLAUDE.md": b"x"}` and a folder item `{".claude/settings.json": b"{}"}` → `denied`, `after(root) == []`); `test_allow_tool_files_writes_it` (the top-level `CLAUDE.md` with `allow_tool_files=True` → written).

`tests/test_cli_get.py`: `test_get_refuses_claude_md_into_the_folder` (a file item `CLAUDE.md` → exit 5 `denied`, the hint names `--allow-tool-files`, nothing written); `test_get_writes_a_project_folder_that_holds_claude_md` (a folder item `myproject` with `myproject/CLAUDE.md` and `myproject/.vscode/settings.json` → exit 0, both written, no flag); `test_allow_tool_files_writes_it` (with the flag, exit 0); `test_get_into_home_never_writes_into_ssh` (M1's `make_cli` passes no `HOME`, so `cmd_get` falls back to `Path.home()`, which the test monkeypatches to a `tmp_path` folder used as `--out`; a folder item `.ssh` holding `authorized_keys` → `denied` even with `--allow-tool-files`, on every OS; `.bashrc` is Linux-only and is covered in `tests/test_deny.py` with `platform="linux"`).

- [ ] **Step 2: Run** `uv run pytest tests/test_deny.py tests/test_safewrite.py tests/test_cli_get.py -q` — expect FAIL.
- [ ] **Step 3: Implement.** `deny.py` imports nothing from `drop/server` or `drop/agent`.
- [ ] **Step 4: Run** `uv run pytest -q && uv run ruff check .`; `pnpm -C web test && pnpm -C web build`; `DROP_E2E_PORT=8780 pnpm -C web e2e` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(common): one deny list for drop get and the agent; drop get --allow-tool-files"`

---

### Task 5a: `drop enroll --replace` and enrolment repairs (lane A)

**Files:**
- Modify: `drop/cli/cmd_basic.py` (`drop enroll --replace`; enrol with a damaged token file; a non-object 2xx answer), `drop/cli/config.py` (`FileTokenStore.get` and `backup`), `drop/cli/api.py` (`post_any`), `tests/test_cli_basic.py` (the enrolments that re-use a live machine's name pass `--replace`: line 62, line 92, the loop at lines 170 and 176 (every pass after the first), line 263 and line 368; new tests below)

This task carries the CLI half of the enrolment replace guard (the server half is Task 3a, which waits for this task). It needs no other M2 task, so it can land first; lane A owns `cmd_basic.py`. Tasks 8 and 9 change `cmd_basic.py` later for `machines` and `doctor`.

**Interfaces:**
- Consumes: M1 `enroll`, `_enrolled`, `_code_spent`, `FileTokenStore`, `_unreadable`, `ENROLL_HINT`, `ApiClient._checked`, `response_json`, `_mock_cli` (in `tests/test_cli_basic.py`).
- Produces:
  - `drop enroll CODE [--server URL] [--name NAME] [--replace]` — `--replace` sends `"replace": true` in the `POST /api/v1/enroll` body (never without the flag). On 409 `name_taken` the error keeps the server's code and message and gets the hint `"Pick another name with --name NAME. If this machine takes the place of the one called <name>, run drop enroll CODE --name <name> --replace."` (the code was not used and can be given again). The success line and `replaced` are as in M1. The name still defaults to the host name, `<host>-wsl` inside WSL (M1).
  - **A damaged token file does not block enrolment** (M1 fix-wave re-review). M1's enrol calls `store.backup()` before redeeming the code (`cmd_basic.py`, `backup = store.backup()` just before `post_json`), and `FileTokenStore.backup` raises `config_unreadable` for a file it cannot read or decode (`config.py`, `backup`), so a damaged file stops the one command that would replace it. Now `backup` returns `None` for an unreadable or undecodable file (`OSError` other than not-found, `UnicodeDecodeError`/`ValueError`): nothing in it is worth restoring, and enrol replaces it (a later `restore(None)` removes the new token, as for a first enrolment). `FileTokenStore.get` turns an undecodable file into `CliError("not_enrolled", "This machine's device token file is damaged.", exit_code=EXIT_AUTH, hint=ENROLL_HINT)` instead of the last-resort `internal`, and any other `OSError` but not-found into `config_unreadable` (exit 3, M1's `_unreadable`).
  - **A 2xx enrol answer that is not a JSON object still says the code is spent.** M1's `post_json` raises `bad_response` inside `ApiClient._json`, before the `try` that applies `_code_spent`. `ApiClient.post_any(path, body) -> object` returns the checked answer's JSON whatever its type (`response_json(self._checked(self.request("POST", path, json=body)))`); enrol uses it, and `_enrolled(body: object)` checks the body is a `dict` itself, inside the `try`, so every malformed 2xx answer gets `_code_spent`'s "the enrolment code has been used" hint.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_cli_basic.py (additions)
def test_enroll_replace_is_sent_only_with_the_flag(tmp_path): ...
    # M1's _mock_cli handler records the /api/v1/enroll body: without --replace it has no "replace" key;
    # with --replace it has "replace": true
def test_name_taken_hint_names_name_and_replace(tmp_path): ...
    # a mocked 409 {"error": {"code": "name_taken", …}} -> exit 5, hint holds "--name" and "--replace"
@pytest.mark.parametrize("damage", [b"\xff\xfe not utf-8\n", "unreadable"])
def test_enroll_replaces_a_damaged_token_file(cli, conn, tmp_path, monkeypatch, damage): ...
    # tmp_path/"cfg"/"token" holds bytes that do not decode, or reading it raises PermissionError
    # (Path.read_text patched for that file only) -> enroll --server http://127.0.0.1:8761
    # --name damaged-box exits 0 (a name no fixture holds, so no --replace),
    # and `ls --json` then works with the new token
def test_a_damaged_token_file_is_not_enrolled(enrolled_cli, tmp_path): ...
    # write b"\xff\xfe" over tmp_path/"cfg"/"token" -> ls --json: exit 3, error.code not_enrolled,
    # "drop enroll" in the hint (not 4 internal)
@pytest.mark.parametrize("body", [[], "token", 7, None])
def test_a_non_object_enroll_answer_says_the_code_is_used(tmp_path, body): ...
    # _mock_cli handler answers 201 with that JSON (None: an empty body) -> exit 4 bad_response,
    # "new code" in the hint, no config.json written (M1's object cases stay in
    # test_an_unexpected_enroll_answer_is_exit_4_and_saves_nothing)
```

- [ ] **Step 2: Run** `uv run pytest tests/test_cli_basic.py -q` — expect FAIL.
- [ ] **Step 3: Implement.** The M1 server ignores the extra `"replace"` key, so every existing test that re-enrols with `--replace` passes before Task 3a lands.
- [ ] **Step 4: Run** `uv run pytest -q && uv run ruff check .`; `pnpm -C web test && pnpm -C web build`; `DROP_E2E_PORT=8780 pnpm -C web e2e` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(cli): drop enroll --replace; a damaged token file or a malformed answer no longer blocks enrolment"`

---

### Task 5b: Agent policy — `agent.toml`, connector rules, `drop agent init|roots|deny|alias` (lane A; after Tasks 1 and 4b)

**Files:**
- Create: `drop/agent/__init__.py`, `drop/agent/policy.py`, `drop/cli/cmd_agent.py`, `tests/agent/conftest.py`, `tests/agent/agent_policy_helpers.py`, `tests/agent/test_agent_policy.py`
  (`tests/` has no `__init__.py` and pytest imports in its default mode, so `tests/agent/` gets none either and every test module's base name must be unique across `tests/` and `tests/agent/`.)
- Modify: `drop/cli/main.py` (append `cmd_agent` to `COMMANDS = (cmd_basic, cmd_send, cmd_get)`; each module has `register(subparsers)`)

**Interfaces:**
- Consumes: Task 4b's `drop/common/deny.py` (`builtin_paths`, `check`, `TOOL_NAMES`); Task 4a's `Vet`, `VetHead`, `WriteRefused`; Task 1's `destinations.ROOT_ALIAS`, `is_root_alias` and `MACHINE_NAME` (read only; the agent never imports server code, and `drop/common` is shared, so there is one copy of each pattern); M1 `config.config_dir(environ, platform=sys.platform)` (through `ctx.config_dir()`: `DROP_CONFIG_DIR`, else `%APPDATA%\Drop`, else `$XDG_CONFIG_HOME/drop` or `~/.config/drop`), `CliError(code, message, *, exit_code, hint=None)`, the `EXIT_*` constants, `Result(data, lines, exit_code=0)`, `Context` (`ctx.environ`).
- Produces:
  - File `<config_dir>/agent.toml`, always written by `save_config` in this exact shape (comments are regenerated):
    ```toml
    # Drop agent: the folders this machine accepts. Drop can read this file, never change it.
    # Edit with `drop agent roots|deny|alias`, then restart the agent.

    [roots]
    inbox = "~/Drop"
    downloads = "~/Downloads"

    [deny]
    paths = ["~/src/private-checkout"]

    [machine]
    aliases = []
    ```
  - Defaults from `default_config(platform, environ)`: Linux `inbox = "~/Drop"`, `downloads = "~/Downloads"`; Windows `inbox = "~/Downloads/Drop"`, `downloads = "~/Downloads"`.
  - `@dataclass(frozen=True) class Root: alias: str; configured: str; path: Path`; `@dataclass(frozen=True) class Policy: roots: dict[str, Root]; deny: tuple[PurePath, ...]; aliases: tuple[str, ...]; problems: tuple[str, ...]`.
  - `load_policy(config_dir: Path, *, environ: Mapping[str, str], platform: str = sys.platform, home: Path | None = None) -> Policy` — `home` defaults to `environ["USERPROFILE"]` on `win32` and `environ["HOME"]` elsewhere, then `Path.home()` (the CLI's `environ` is passed in, never read from `os.environ`, so tests control it). Missing file → `PolicyError("agent_not_configured")`; bad TOML or shape → `PolicyError("bad_agent_config", detail)`. The CLI turns both into `CliError` with exit 3, hint `drop agent init`; the codes avoid M1's `bad_config` (the damaged `config.json`, whose hint is to enrol again). `~` and `%VAR%`/`$VAR` expanded; every root and deny path made absolute and resolved (`strict=False`). A root that is missing, not a directory, or equal to / inside a denied path is left out and named in `problems`.
  - The deny list is **not** defined here: it lives in `drop/common/deny.py` (Task 4b), shared with `drop get`, so there is one list. `Policy.deny` = `deny.builtin_paths(platform=, home=, environ=, config_dir=)` followed by the machine-specific paths from `[deny]`; configuration can add to it, never remove from it. The tool-name rule (Task 4b: an item's own top-level name, and a destination inside such a folder) applies to every delivery with no override: the agent never sets `allow_tool_files`.
  - `check_target(policy: Policy) -> Vet` — `lambda target, rels: deny.check(target, rels, policy.deny, allow_tool_files=False)`; used by `drop agent roots add` and by the tests below. Deliveries do not need it as a `vet`: Task 7 passes `denied_paths=policy.deny` to `write_item`, which runs the same check.
  - `CONNECTOR_BLOCKED_SUFFIXES = frozenset({".lnk", ".url", ".desktop", ".exe", ".com", ".bat", ".cmd", ".ps1", ".psm1", ".psd1", ".ps1xml", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".hta", ".msi", ".msp", ".scr", ".pif", ".cpl", ".reg", ".jar", ".sh", ".bash", ".zsh", ".fish", ".py", ".pyw", ".rb", ".pl", ".appimage", ".run", ".command", ".scpt", ".dll", ".so"})`.
  - `connector_vet(target: Path, rels: list[str]) -> None` — any `.git` segment → `WriteRefused("denied", rel)`; a blocked suffix (casefold, last suffix) → `WriteRefused("blocked_type", rel)`.
  - `connector_vet_head(rel: str, head: bytes) -> None` — `MZ`, `\x7fELF`, `#!`, `\xfe\xed\xfa\xce`, `\xfe\xed\xfa\xcf`, `\xcf\xfa\xed\xfe`, `\xce\xfa\xed\xfe`, `\xca\xfe\xba\xbe` → `WriteRefused("blocked_type", rel)`.
  - `save_config(config_dir, roots: dict[str, str], deny: list[str], aliases: list[str]) -> None` (atomic; `0o600` on POSIX).
  - CLI (`--json` objects):

| Command | Object / rule |
|---|---|
| `drop agent init [--force]` | writes the defaults if no file exists (`--force` overwrites), creates missing root folders; `{"ok":true,"config":"<path>","created":true}` |
| `drop agent roots` | `{"ok":true,"roots":[{"alias","configured","path","usable"}],"problems":[…]}` |
| `drop agent roots add ALIAS PATH` | `ALIAS` per `destinations.is_root_alias` (else exit 1 `bad_alias`); `PATH` must exist and be a directory (exit 1 `not_a_directory`) and must not be or lie inside a denied path (exit 5 `denied`); replaces an existing alias |
| `drop agent roots remove ALIAS` | exit 2 `not_found` for an unknown alias; `inbox` cannot be removed (exit 5 `inbox_required`) |
| `drop agent deny add PATH` / `deny remove PATH` | adds or removes a machine-specific denied path (stored as given) |
| `drop agent alias add NAME` / `alias remove NAME` | names per `destinations.MACHINE_NAME` (else exit 1 `bad_alias`) |

  - `tests/agent/conftest.py`: `agent_home(tmp_path)` (a fake home folder); `agent_environ(tmp_path, agent_home)` → `{"DROP_CONFIG_DIR": <tmp_path/"cfg">, "DROP_TOKEN_STORE": "file", "HOME": …, "USERPROFILE": …, "APPDATA": <agent_home/"AppData"/"Roaming">}`; `agent_cli(tailnet_app, agent_environ)` — a runner like M1's `make_cli` (same `CliRun` result, same in-process `TestClient` on T) but with `agent_environ`, because M1's `make_cli` passes a fixed environ without `HOME`, `USERPROFILE` or `APPDATA`; `policy_files(agent_environ, agent_home)` writes `<DROP_CONFIG_DIR>/agent.toml` with `inbox` and `downloads` under the fake home, creates both folders and returns a namespace with `.inbox`, `.downloads` and `.config` paths. `tests/agent/agent_policy_helpers.py`: `policy_with_root(alias, path, *, platform="linux", extra_deny=()) -> Policy`, a plain function imported by the tests as `from agent_policy_helpers import policy_with_root` (pytest puts `tests/agent/` on `sys.path`, as it does `tests/` for `tests/test_tailnet.py`'s `from test_access import _walk`; not from `conftest`, because `tests/` and `tests/agent/` both have a `conftest.py` and the module name `conftest` would be ambiguous): one usable root `alias` at `path`, `deny = deny.builtin_paths(platform=platform, home=path, environ={}, config_dir=path / ".config" / "drop") + tuple(extra_deny)`; the explicit `platform="linux"` keeps the Linux rows running on Windows CI.

- [ ] **Step 1: Write the failing tests** — `tests/agent/test_agent_policy.py`:

```python
def test_init_writes_defaults_and_creates_folders(agent_cli, agent_home):
    r = agent_cli("agent", "init", "--json")
    assert r.code == 0 and r.out["created"] is True
    roots = agent_cli("agent", "roots", "--json").out["roots"]
    assert [(x["alias"], x["usable"]) for x in roots] == [("inbox", True), ("downloads", True)]

@pytest.mark.parametrize("rel", [".ssh/authorized_keys", ".bashrc", ".config/autostart/x.desktop",
    ".config/systemd/user/evil.service", ".claude/settings.json", ".vscode/tasks.json",
    ".git/config", ".local/bin/ls", ".config/drop/agent.toml"])
def test_builtin_deny_refuses_under_a_home_root(agent_home, rel):
    policy = policy_with_root("home", agent_home, platform="linux")  # every row on every OS
    with pytest.raises(WriteRefused) as e:
        check_target(policy)(agent_home, [rel])
    assert e.value.code == "denied"

def test_a_plain_file_in_the_inbox_is_fine(agent_home): ...   # check_target(policy_with_root("inbox", agent_home / "Drop"))(…, ["a.txt"]) returns None
def test_a_project_holding_tool_files_passes(agent_home): ...
    # "proj/.claude/hooks.json", "repo/.git/hooks/pre-commit", "repo/.git/config", "proj/CLAUDE.md"
    # under a home root -> no error (Task 4b's top-level rule; the protected folders are absolute)
def test_config_cannot_unblock_the_builtin_list(agent_home): ...
    # deny = [] and roots home = "~" -> ".ssh/x" still refused
def test_machine_deny_paths(agent_home): ...   # deny ["~/LARK"] refuses "LARK/x" under a home root
def test_a_root_inside_a_denied_path_is_unusable(agent_cli, agent_home): ...
    # (agent_home / ".ssh" / "keys").mkdir(parents=True) first, so the path exists and only the deny
    # rule can refuse it; roots add keys ~/.ssh/keys -> exit 5 denied; a hand-edited file with that root -> roots lists usable False, problems names it

@pytest.mark.parametrize("rel,code", [("a.lnk", "blocked_type"), ("x/run.SH", "blocked_type"),
    ("repo/.git/HEAD", "denied"), ("notes.txt", None), ("photo.jpg", None)])
def test_connector_vet(tmp_path, rel, code): ...

@pytest.mark.parametrize("head,blocked", [(b"MZ\x90\x00", True), (b"\x7fELF\x02", True),
    (b"#!/bin/sh", True), (b"%PDF-1.7", False), (b"\xcf\xfa\xed\xfe", True)])
def test_connector_vet_head(head, blocked): ...

@pytest.mark.skipif(sys.platform != "win32", reason="Windows folders")
def test_windows_startup_and_sendto_are_denied(agent_home, agent_environ): ...

def test_without_agent_toml_commands_say_how_to_start(agent_cli): ...
    # agent roots -> exit 3, error.code agent_not_configured, hint names drop agent init

def test_policy_deny_starts_with_the_shared_list(agent_home, agent_environ): ...
    # load_policy(...).deny[:n] == deny.builtin_paths(...) for the same home and environ;
    # a [deny] path is appended; removing a built-in path from agent.toml is impossible (no such key)
```

(The Windows table and `PureWindowsPath` test live in `tests/test_deny.py`, Task 4b.)

- [ ] **Step 2: Run** `uv run pytest tests/agent -q` — expect FAIL.
- [ ] **Step 3: Implement.** `tomllib` to read; the writer emits the fixed shape with TOML basic strings (escape `\` and `"`).
- [ ] **Step 4: Run** `uv run pytest -q && uv run ruff check .`; `pnpm -C web test && pnpm -C web build`; `DROP_E2E_PORT=8780 pnpm -C web e2e` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(agent): folder policy, built-in deny list and connector rules"`

---

### Task 6a: Agent primitives — SSE parser, journal, lock, status file; version 0.3.0 (lane A; after Tasks 3a and 5b)

**Files:**
- Create: `drop/agent/sse.py`, `drop/agent/model.py`, `drop/agent/journal.py`, `drop/agent/lock.py`, `drop/agent/status.py`, `tests/agent/test_agent_sse.py`, `tests/agent/test_agent_primitives.py`
- Modify: `drop/cli/main.py` (a `None` stdout or stderr becomes a sink), `pyproject.toml` and `uv.lock` (version `0.3.0`; the `uvicorn[standard]` floor), `tests/test_cli_basic.py` (`test_version`, line 347; `test_doctor_reports_a_newer_server_and_stays_ok`, line 383)

**Order:** the bump needs Task 3a, which makes `tests/test_tailnet.py` compare with `VERSION` instead of `"0.2.0"`; `drop/agent/` exists from Task 5b.

**Interfaces:**
- Consumes: M1 `VERSION`, `parse_version`, `main`'s `_utf8`; Task 4a's `Rename`.
- Produces:
  - `sse.SseEvent(type: str, data: str, id: str | None)`; `iter_sse(lines: Iterable[str]) -> Iterator[SseEvent]` — comment lines yield `SseEvent("ping", "", None)`; multi-line `data:` joined with `\n`; a blank line ends an event.
  - `model.Claimed(delivery: dict, item: dict, claim: str)`; `model.DeliveryResult(path: str | None, placed: list[str], renames: list[Rename])` (Task 6b's `api` re-exports both).
  - `class Journal(path: Path)`: append-only JSON lines, each `fsync`ed; `lookup(delivery_id, attempt) -> JournalEntry | None` (the latest state), `writing(d, a)`, `written(d, a, result: DeliveryResult)`, `reported(d, a)`, `compact(keep: timedelta = timedelta(days=30)) -> int` (at start-up). `JournalEntry(state: Literal["writing","written","reported"], result: DeliveryResult | None)`. A torn last line is ignored.
  - `class AgentLock(path: Path)` with `acquire() -> bool`, `release()`; `fcntl.flock(LOCK_EX|LOCK_NB)` on POSIX and `msvcrt.locking(LK_NBLCK)` on Windows, both imported inside `acquire`.
  - `status.write_status(path, **fields)`, `read_status(path) -> dict | None` — atomic JSON with `pid`, `version`, `runs_as`, `started_at`, `heartbeat_at`, `connected`, `connected_since`, `last_error` (a code, never text from the server), `stopped_at` (set on a clean exit), `previous_unclean_stop: bool` (the previous status had no `stopped_at`).
  - Files under `<config_dir>/agent/`: `journal.jsonl`, `status.json`, `agent.log` (rotating 1 MiB × 3, ids and counts only), `agent.lock`.
  - `main` and `None` streams: Under `pythonw.exe` (the Windows Startup shortcut) `sys.stdout` and `sys.stderr` are `None`: M1's `main` passes them through `_utf8`, which returns `None` unchanged, and then writes to them. `main` now substitutes `open(os.devnull, "w", encoding="utf-8")` for a `None` stream, and the agent's output goes to its log (test: `main(["--version"])` with `sys.stdout` patched to `None` returns 0).
  - **The `uvicorn[standard]` floor.** M1's `main.py` calls `Config.get_loop_factory()` (`asyncio.run(serve_all(group), loop_factory=group[0].config.get_loop_factory())`), which uvicorn 0.30, today's floor (`uvicorn[standard]>=0.30`), does not have; the lock happens to hold 0.57.0. Look up in uvicorn's changelog (its release notes on GitHub or `docs/release-notes.md`) the first release that added `Config.get_loop_factory`, do not guess it, and raise the floor to that release; then `uv lock` and `uv sync`. Check: `uv run python -c "import uvicorn; assert hasattr(uvicorn.Config, 'get_loop_factory')"`. If uvicorn's release notes cannot be read (no network in the session), raise the floor to the version `uv.lock` holds, which is known to have it: a floor higher than needed is safe, a lower one is not; say so in the commit message.
  - Version `0.3.0`: `pyproject.toml`, then `uv lock` and `uv sync` (`VERSION` is read from the installed metadata, so the bump shows only after `uv sync`). `test_version` asserts `VERSION == importlib.metadata.version("nth-drop")` and `parse_version(VERSION) >= (0, 3, 0)` instead of the literal `"0.2.0"`. `MIN_CLIENT_VERSION` stays `"0.2.0"`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/agent/test_agent_sse.py
def test_iter_sse():
    lines = [": ping", "", "id: 7", "event: delivery.created", 'data: {"seq": 7}', "", "data: a", "data: b", ""]
    assert list(iter_sse(lines)) == [SseEvent("ping", "", None), SseEvent("delivery.created", '{"seq": 7}', "7"),
                                     SseEvent("message", "a\nb", None)]
```

```python
# tests/agent/test_agent_primitives.py
def test_second_agent_refuses_to_start(tmp_path):
    a, b = AgentLock(tmp_path / "agent.lock"), AgentLock(tmp_path / "agent.lock")
    assert a.acquire() and not b.acquire()
    a.release(); assert b.acquire()

def test_journal_survives_a_torn_line(tmp_path):
    j = Journal(tmp_path / "j.jsonl"); j.writing("D", 1)
    with open(tmp_path / "j.jsonl", "ab") as f: f.write(b'{"d": "D", "a": 1, "st')
    assert Journal(tmp_path / "j.jsonl").lookup("D", 1).state == "writing"

def test_status_reports_an_unclean_previous_stop(tmp_path): ...
    # status without stopped_at, then a new run's first write -> previous_unclean_stop True

def test_a_none_stdout_is_a_sink(monkeypatch):
    monkeypatch.setattr(sys, "stdout", None)
    assert main(["--version"]) == 0  # pythonw.exe gives the agent no console
```

`tests/test_cli_basic.py`: `test_version` (line 347) as above; M1's `test_doctor_reports_a_newer_server_and_stays_ok` (line 383) patches the server's `VERSION` to the literal `"0.3.0"`, which equals the client's after the bump and stops testing "newer": it builds the newer version from `VERSION` instead (`major, minor, _ = parse_version(VERSION)`; `f"{major}.{minor + 1}.0"`) and asserts that string is in the detail.

- [ ] **Step 2: Run** `uv run pytest tests/agent tests/test_cli_basic.py -q` — expect FAIL.
- [ ] **Step 3: Implement.** The version bump last: `pyproject.toml`, `uv lock`, `uv sync`, then the floor.
- [ ] **Step 4: Run** `uv run pytest -q && uv run ruff check .`; `pnpm -C web test && pnpm -C web build`; `DROP_E2E_PORT=8780 pnpm -C web e2e` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(agent): journal, single-instance lock, status file; version 0.3.0"`

---

### Task 6b: Agent core — API client and run loop (lane A; after Tasks 3b and 6a)

**Files:**
- Create: `drop/agent/api.py`, `drop/agent/messages.py`, `drop/agent/runner.py`, `tests/agent/test_agent_core.py`
- Modify: `drop/cli/api.py` (`stream(path, *, timeout=None)`; M1 already has `put_json`), `drop/cli/cmd_agent.py` (`agent run`), `tests/agent/conftest.py` (`agent` fixture and its helpers)

**Interfaces:**
- Consumes: C5, C7; M1 `ApiClient(base_url, token, *, http=None, timeout=30.0)` (`get_json`, `post_json`, `put_json`, `stream(path)`, `request`; built with `trust_env=False`; every HTTP error is raised as `CliError` through `error_from_response`: 401 → `bad_token` exit 3, 404 → exit 2, 409 → exit 5 with the server's code, 426 → `client_too_old` exit 5, 5xx and transport errors → exit 4 `server_error`/`unreachable`, a non-JSON answer → `bad_response` exit 4), `Context` (`ctx.api()`, `ctx.config()`, `ctx.config_dir()`), `VERSION`, `parse_version`; Task 4a `sweep_staging`, `WRITE_REFUSED_CODES`, `WriteRefused.placed`; Task 5b `load_policy`, `Policy`; Task 6a `Journal`, `AgentLock`, `write_status`, `iter_sse`, `Claimed`, `DeliveryResult`.
- Produces:
  - `class AgentApi(api: ApiClient)`: `me() -> dict`, `report_state(state: dict) -> list[str]` (refused aliases), `pending() -> list[dict]`, `claim(delivery_id) -> Claimed | None` (None on 409), `progress(c: Claimed, bytes_done: int) -> bool`, `complete(c, result: DeliveryResult | None) -> bool`, `fail(c, code, message) -> bool` (False on 409 `not_claimed`), `stream() -> ContextManager[Iterator[SseEvent]]` (`ApiClient.stream("/api/v1/agent/events", timeout=httpx.Timeout(connect=10, read=60, write=10, pool=10))`, lines from `response.iter_lines()`), `fetch_file(item_id, idx, sink) -> None` (`ApiClient.stream(f"/api/v1/items/{item_id}/files/{idx}")`, as M1's `cmd_get._fetcher`). Every method lets M1's `CliError` through, except the two documented 409s: `claim` returns `None` on `not_pending`, and `progress`/`complete`/`fail` return `False` on `not_claimed`.
  - `drop/agent/messages.py`: `class DeliveryRefused(Exception)` with one argument, `code: str` (Task 7 raises it); `MESSAGES: dict[str, str]`, the receipt's reason for every code the runner can report. This task fills it for Task 4a's `WRITE_REFUSED_CODES` and the runner's own codes; Task 7 adds its four. Exactly:
    - `bad_path` "A path in the item is not allowed on this machine."; `path_too_long` "A path in the item is too long for this folder on Windows."; `size_mismatch` "A file arrived with a different size from the one sent."; `hash_mismatch` "A file arrived different from the one sent."; `symlink_in_path` "A folder on the way is a link; Drop does not follow links."; `not_a_directory` "A folder on the way is a file."; `too_many_clashes` "Too many files of the same name are already there."; `bad_manifest` "The item's file list is damaged."; `bad_server_url` "The server's address cannot be recorded on the files."; `no_mark_of_the_web` "This folder cannot hold Windows' mark of a downloaded file; use a folder on an NTFS drive."; `place_failed` "A file could not be moved into place."; `denied` "Drop never writes there: a protected folder, or a file tools load on their own."; `blocked_type` "Requests from Claude cannot deliver scripts or programs."
    - `interrupted` "The agent stopped while writing this delivery; nothing more was written. Retry to send it again."; `agent_error` "The agent hit an unexpected error."
  - `runner.BACKOFF_S = (1, 2, 4, 8, 16, 30, 60)`, `POLL_S = 300`, `HEARTBEAT_S = 30`.
  - `class Agent(api: AgentApi, journal: Journal, perform: Callable[[Claimed], DeliveryResult | None], *, policy: Policy, runs_as: str, status_path: Path, sleep=time.sleep, clock=time.monotonic, poll_s: float = POLL_S)` — `policy` (Task 5b) gives the roots, home and aliases `run` reports and the roots it sweeps; `runs_as` goes into the state report and the status file:
    - `drain() -> int` — `pending()`, then for each: `claim`, `handle`; returns how many it handled.
    - `handle(c: Claimed) -> None` — journal by `(delivery id, attempt)`: `written` or `reported` → `complete` with the stored result, no write; `writing` → `fail(c, "interrupted", "The agent stopped while writing this delivery; nothing more was written. Retry to send it again.")`; none → `writing`, `perform`, `written`, `complete`, `reported`. A `DeliveryRefused(code)` or `WriteRefused` from `perform` → `fail` with that code and `messages.MESSAGES[code]` (never the server's text echoed; an unknown code fails as `agent_error`); a `WriteRefused` whose `.placed` is not empty gets ` <n> of its top-level names were already placed.` appended, so the owner knows something landed; any other exception → `fail(c, "agent_error", "The agent hit an unexpected error.")` and the traceback goes to the log with the delivery id only.
    - `run(stop: threading.Event) -> int` — `me()`: a `CliError` with exit 3 (`bad_token`) → return 3; `client_too_old` → 5; `me()["server"]["version"]` below `0.3.0` (by `parse_version`) → status `last_error="server_too_old"`, return 5; a `CliError` with exit 4 → back off and try again. Then `report_state` (version, platform, `runs_as`, `policy`'s home, roots and aliases, as C5), `sweep_staging` on every usable root of `policy`, `journal.compact()`, then loop: open `stream()`, `drain()` on connect and on every `delivery.*` frame and at least every `poll_s`; heartbeat the status file every `HEARTBEAT_S`; on a `CliError` with exit 4 (transport error, 5xx, `bad_response`) back off through `BACKOFF_S` (then 60 s steady) and reset after a stream stays up 60 s; 401 at any point → status `last_error="bad_token"`, return 3. Returns 0 when `stop` is set.
  - `drop agent run [--runs-as systemd|startup|foreground]` (default `foreground`: a run started by hand) — acquires the lock (else exit 5 `already_running`, hint `drop agent service status`), installs SIGTERM/SIGINT handlers that set `stop`, runs `Agent.run`, writes `stopped_at`; its exit code is `Agent.run`'s.
  - `tests/agent/conftest.py`: `agent(enrolled_cli, tailnet_app, policy_files, tmp_path)` → an `Agent` whose `AgentApi` wraps `ApiClient("http://127.0.0.1:8761", token, http=TestClient(tailnet_app, base_url="http://127.0.0.1:8761"))`, the token from `FileTokenStore(tmp_path / "cfg", "http://127.0.0.1:8761").get()` (where `enrolled_cli` stored it; the same `DROP_CONFIG_DIR` as `agent_environ`; never the file read raw, whose second line is the server), `perform` a recording stub (`agent.performed` lists the claims it saw; `agent.perform_raises` set to an exception makes the stub raise it; Task 7 adds a separate `real_agent` fixture and leaves this one alone), `policy` from `load_policy` over `policy_files`, `runs_as="foreground"`, `sleep` a no-op recorder; `deliver_to_machine(name, data, **dest)` uploads with M0's `upload_bytes`, posts a file item with `deliver` to `lark-dev` through `dclient` and returns its delivery; `stop_after_first_drain` (a `threading.Event` that the fixture's `drain` wrapper sets after the first call); `agent_with_dead_transport` (an `Agent` whose `ApiClient` transport raises `httpx.ConnectError`, so every call is M1's `unreachable`, exit 4). `ulid_at` is imported from Task 4a's `tests/test_safewrite.py` (`from tests.test_safewrite import ulid_at`, as `tests/test_sweeper_cli.py` imports from `tests.test_sweeper`), not written again.

- [ ] **Step 1: Write the failing tests**

```python
# tests/agent/test_agent_core.py
def test_drain_claims_performs_and_reports(agent, deliver_to_machine, dclient):
    d = deliver_to_machine("a.txt", b"a")
    assert agent.drain() == 1
    assert dclient.get(f"/api/v1/deliveries/{d['id']}").json()["status"] == "delivered"

def test_written_but_unreported_is_reported_without_writing(agent, deliver_to_machine, dclient, conn, events):
    d = deliver_to_machine("a.txt", b"a")
    agent.journal.written(d["id"], 1, DeliveryResult("/x/a.txt", ["a.txt"], []))
    agent.drain()
    assert agent.performed == [] and dclient.get(f"/api/v1/deliveries/{d['id']}").json()["result"]["path"] == "/x/a.txt"

def test_writing_without_written_reports_interrupted(agent, deliver_to_machine, dclient):
    d = deliver_to_machine("a.txt", b"a"); agent.journal.writing(d["id"], 1)
    agent.drain()
    got = dclient.get(f"/api/v1/deliveries/{d['id']}").json()
    assert (got["status"], got["error"]["code"], agent.performed) == ("failed", "interrupted", [])

def test_retry_is_a_new_attempt_and_writes_again(agent, deliver_to_machine, dclient): ...
    # fail -> retry via W -> drain performs once more (attempt 2)

def test_a_refusal_becomes_a_failed_receipt(agent, deliver_to_machine, dclient): ...
    # agent.perform_raises = WriteRefused("denied", "x") -> failed, error.code "denied",
    # error.message == MESSAGES["denied"]
def test_a_partial_placement_says_so(agent, deliver_to_machine, dclient): ...
    # agent.perform_raises = WriteRefused("too_many_clashes", "b.txt", placed=[Path("/x/a.txt")])
    # -> failed, error.message == MESSAGES["too_many_clashes"] + " 1 of its top-level names were already placed."
def test_every_runner_code_has_a_message():
    assert set(MESSAGES) >= set(WRITE_REFUSED_CODES) | {"interrupted", "agent_error"}

def test_lost_claim_race_moves_on(agent, deliver_to_machine, dclient, monkeypatch):
    d = deliver_to_machine("a.txt", b"a")  # a real pending delivery, so drain has something to lose
    monkeypatch.setattr(agent.api, "claim", lambda delivery_id: None)  # another claimer won
    fails = []; monkeypatch.setattr(agent.api, "fail", lambda *a: fails.append(a) or True)
    assert agent.drain() == 0 and agent.performed == [] and fails == []
    assert dclient.get(f"/api/v1/deliveries/{d['id']}").json()["status"] == "pending"

def test_run_sweeps_staging_at_start(agent, policy_files, stop_after_first_drain):
    old = policy_files.inbox / f".drop-staging-{ulid_at(time.time() - 7200)}"; old.mkdir()
    assert agent.run(stop_after_first_drain) == 0 and not old.exists()

def test_bad_token_stops_the_agent_with_exit_3(agent, conn): ...   # revoke via SQL; run() returns 3

def test_backoff_sequence(agent_with_dead_transport):
    # transport always raises; stop after 9 sleeps; sleeps == [1, 2, 4, 8, 16, 30, 60, 60, 60]

def test_logs_carry_no_names(agent, deliver_to_machine, caplog): ...
    # deliver "secret-name.txt"; caplog has the delivery id and not "secret-name"
```

- [ ] **Step 2: Run** `uv run pytest tests/agent -q` — expect FAIL.
- [ ] **Step 3: Implement.** `Agent.run` takes its clock and `sleep` from the constructor, and its `AgentApi` sits on the in-process `TestClient` transport in tests, so no test opens a real socket; the real stream is covered by Task 10.
- [ ] **Step 4: Run** `uv run pytest -q && uv run ruff check .`; `pnpm -C web test && pnpm -C web build`; `DROP_E2E_PORT=8780 pnpm -C web e2e` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(agent): claim loop over listener T, failure messages"`

---

### Task 7: Performing a delivery (lane A; after Tasks 4b, 5b, 6b)

**Files:**
- Create: `drop/agent/deliver.py`, `tests/agent/test_agent_deliver.py`, `tests/agent/test_agent_hostile.py`
- Modify: `drop/agent/messages.py` (four more `MESSAGES`), `drop/cli/cmd_agent.py` (wire `perform` into `agent run`), `tests/agent/conftest.py` (Task 6b's `agent` fixture stays as it is, stub and all, so its tests keep their meaning; new fixtures `real_agent` (the same `Agent` built with the real `perform` over the same policy and `AgentApi`), `send_dir(files: dict[str, bytes], **dest)` uploads each file and posts a `dir` item with `deliver` to `lark-dev`, returning the delivery; `send_big(size, **dest)` the same for one file of `size` bytes; `fake_api` the in-memory `AgentApi` stand-in below)

**Interfaces:**
- Consumes: Task 4a (`write_item`, `restore_exec`, `vet`, `vet_head`, `text_item_file`, `WriteRefused` with `.placed`, `WRITE_REFUSED_CODES`), Task 4b (`denied_paths`), Task 5b (`Policy` with its `deny`, `connector_vet`, `connector_vet_head`, `policy_with_root`), Task 6a (`Claimed`, `DeliveryResult`), Task 6b (`AgentApi.fetch_file`, `progress`, `messages.DeliveryRefused`, `MESSAGES`, and `handle`, which already appends the partial-placement count).
- Produces:
  - Raises Task 6b's `DeliveryRefused(code)` with four codes of its own, `unknown_root`, `not_connector_safe`, `bad_item`, `claim_lost`, and adds their sentences to `messages.MESSAGES`: `unknown_root` "This machine has no folder by that name.", `not_connector_safe` "Requests from Claude can only reach the inbox.", `bad_item` "The item's description from the server is damaged.", `claim_lost` "The server took this delivery back before it finished; it will be tried again."
  - `perform(c: Claimed, policy: Policy, api: AgentApi, *, host_url: str, platform: str = sys.platform, progress_every_s: float = 30) -> DeliveryResult | None`:
    1. `mode == "notify"` → nothing is written; return `None` (M5 adds the toast here).
    2. Root: `policy.roots[delivery.root]`, else `DeliveryRefused("unknown_root")`.
    3. Connector (`requested_via == "connector"`): root must be `inbox` and `sub` empty, else `DeliveryRefused("not_connector_safe")`; `vet = connector_vet`; `vet_head = connector_vet_head`; `restore_exec=False`.
    4. Otherwise no `vet` and no `vet_head`, `restore_exec = platform != "win32"`.
    Every delivery passes `denied_paths=policy.deny` and never `allow_tool_files`, so the shared deny list (Task 4b) applies whoever asked.
    5. Text or link item → the `(ManifestFile, bytes)` of `text_item_file(item)`, fetched from memory. File items → `ManifestFile(path, sha256, size, mtime, key=idx, mode_exec)` from `item.entries`, `empty_dirs` from its `dir` entries, each entry checked as M1's `cmd_get._manifest` checks it (a string `path`; a `file` entry with a 64-hex `sha256` and non-negative integer `size` and `idx`; else `DeliveryRefused("bad_item")`); the `mtime` string goes to the writer unchanged, which refuses a malformed one with `bad_manifest` and skips an unsettable one; `fetch` streams `GET /items/{id}/files/{idx}` and calls `api.progress` at most every `progress_every_s` (a `False` answer aborts with `DeliveryRefused("claim_lost")`, and the journal entry stays `writing`).
    6. `write_item(root.path, …, sub=delivery.sub, host_url=host_url, …)`; result `path` = the single placed path, or the target folder when several top-level names were placed; `placed` = each placed path made relative to `root.path.resolve()` (the writer returns absolute resolved paths), `/`-separated, so it includes `sub`; `renames` from the writer. A `WriteRefused` whose `.placed` is not empty is re-raised as is; Task 6b's `handle` adds the count to the receipt's message. `perform` opens and runs nothing: no `subprocess`, no `os.startfile`, no `os.system`, nothing that hands a file to its default program.
  - Every failure message is in `messages.MESSAGES`, written out in Task 6b and above; this task writes no other sentence.

- [ ] **Step 1: Write the failing tests** — `tests/agent/test_agent_deliver.py` (against the real `tailnet_app` through the `real_agent` fixture):

```python
def test_folder_lands_with_receipt(real_agent, send_dir, dclient, policy_files):
    d = send_dir({"proj/a.txt": b"a", "proj/sub/b.txt": b"b"}, root="inbox", sub="x")
    real_agent.drain()
    got = dclient.get(f"/api/v1/deliveries/{d['id']}").json()
    inbox = policy_files.inbox
    assert got["status"] == "delivered" and got["result"]["placed"] == ["x/proj"]
    assert got["result"]["path"] == str((inbox / "x" / "proj").resolve())
    assert (inbox / "x" / "proj" / "sub" / "b.txt").read_bytes() == b"b"

def test_sending_twice_never_overwrites(real_agent, send_dir, dclient, policy_files): ...
    # second delivery of the same item -> "proj (1)", renames [{"from":"proj","to":"proj (1)"}], first copy unchanged

def test_text_to_a_folder_is_a_txt_and_notify_writes_nothing(real_agent, dclient, policy_files): ...
    # text "parking 4471#" titled "" with root inbox -> inbox/<id>.txt == "parking 4471#\n";
    # link "https://example.com" -> .txt holding the URL, never a .url;
    # notify -> delivered with result None and the inbox unchanged

@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_exec_flag_restored_except_for_the_connector(real_agent, conn, events, dclient, policy_files): ...
    # web delivery of run.sh (mode_exec True) -> executable; the same item delivered with
    # deliveries.create_delivery(..., requested_via="connector") -> "failed", "blocked_type"

def test_connector_rules(real_agent, conn, events, dclient, policy_files): ...
    # requested_via="connector": photo.jpg to inbox -> delivered; repo/.git/HEAD -> failed denied;
    # notes.txt whose bytes start with b"#!" -> failed blocked_type; mode_exec True .txt -> delivered, not executable

@pytest.mark.skipif(sys.platform != "win32", reason="Mark of the Web")
def test_windows_marks_every_file(real_agent, send_dir, policy_files): ...   # ZoneId=3 on each delivered file

def test_progress_renews_the_claim(real_agent, send_big, dclient, monkeypatch): ...
    # progress_every_s=0 and a fetch that sleeps nothing: progress was called; status delivered

def test_every_code_has_a_message():
    assert set(MESSAGES) >= set(WRITE_REFUSED_CODES) | {"unknown_root", "not_connector_safe",
        "interrupted", "agent_error", "claim_lost", "bad_item"}

def test_nothing_runs_on_arrival(real_agent, send_dir, dclient, monkeypatch): ...
    # subprocess.Popen, os.system and (where it exists) os.startfile patched to raise AssertionError;
    # a delivery of run.sh (mode_exec True), page.html and a.lnk -> delivered, none of them was called

def test_a_partial_placement_says_so_in_the_receipt(real_agent, send_dir, dclient, policy_files): ...
    # inbox already holds b.txt and b (1).txt … b (999).txt; a delivery of a.txt and b.txt fails
    # too_many_clashes, a.txt is in the inbox, and error.message ends "1 of its top-level names were already placed."
```

`tests/agent/test_agent_hostile.py` — a `FakeApi` (in-memory `AgentApi` stand-in) that serves claimed deliveries the real server would never accept:

```python
@pytest.mark.parametrize("case,code,written", [
    (dict(paths=["../evil.txt"]), "bad_path", []),
    (dict(paths=["/etc/passwd"]), "bad_path", []),
    (dict(paths=["C:/Windows/win.ini"]), "bad_path", []),
    (dict(sub="../../.ssh"), "bad_path", []),
    (dict(sub="D:evil"), "bad_path", []),
    (dict(sub="a\u202eb"), "bad_path", []),
    (dict(root="nosuch"), "unknown_root", []),
    (dict(root="home", paths=[".ssh/authorized_keys"]), "denied", []),
    (dict(root="home", sub=".config/autostart"), "denied", []),
    (dict(paths=["proj/CON.txt", "proj/Readme.md", "proj/README.md"]), None,
         ["proj/_CON.txt", "proj/Readme.md", "proj/README (1).md"]),
    (dict(via="connector", root="downloads"), "not_connector_safe", []),
    (dict(via="connector", paths=["run.sh"]), "blocked_type", []),
    (dict(mtime="garbage"), "bad_manifest", []),
    (dict(paths=["CLAUDE.md"]), "denied", []),
    (dict(paths=[".claude/settings.json"]), "denied", []),
    (dict(sub="proj/.vscode"), "denied", []),
    (dict(paths=["proj/CLAUDE.md", "proj/.vscode/tasks.json", "proj/a.txt"]), None,
         ["proj/CLAUDE.md", "proj/.vscode/tasks.json", "proj/a.txt"]),
    (dict(entry={"path": "a.txt", "type": "file", "sha256": "x", "size": 1, "idx": 0}), "bad_item", []),
    (dict(short=True), "size_mismatch", []),
])
def test_hostile_server_suite(agent_home, fake_api, case, code, written): ...
    # the policy is policy_with_root("inbox", …) plus a "home" root at agent_home, built with
    # platform="linux" so the `.config/autostart` row holds on Windows CI too; after each case: the receipt sent to FakeApi is fail(code) or complete; the files under the
    # roots are exactly `written`; no ".drop-staging-*" anywhere; the fake home's .ssh is untouched
```

- [ ] **Step 2: Run** `uv run pytest tests/agent -q` — expect FAIL.
- [ ] **Step 3: Implement** `deliver.py`; `agent run` builds `perform` with `host_url = ctx.config().server_url` (the writer refuses it with `bad_server_url` if it holds a control or bidi character).
- [ ] **Step 4: Run** `uv run pytest -q && uv run ruff check .`; `pnpm -C web test && pnpm -C web build`; `DROP_E2E_PORT=8780 pnpm -C web e2e` — expect PASS. Check the Windows CI leg after the milestone push.
- [ ] **Step 5: Commit** — `git commit -m "feat(agent): deliver into roots through the safe writer, with the connector rules"`

---

### Task 8: CLI — `--to`, `drop deliver`, `drop status`, `drop machines` (lane A; after Tasks 2, 3a, 3b and 7)

**Files:**
- Create: `drop/cli/dest.py`, `drop/cli/cmd_deliver.py`, `tests/agent/test_cli_deliver.py`
- Modify: `drop/cli/cmd_send.py` (`--to`, `--no-wait`, `--timeout`), `drop/cli/uploader.py` (`send_items(…, deliver=)`), `drop/cli/cmd_basic.py` (`machines`; M1's `_device_id` split into a pure `match_device` that `--from` and `--to` share), `drop/cli/main.py` (append `cmd_deliver` to `COMMANDS`), `tests/test_cli_send.py` (delete `test_to_is_not_an_option_yet`, line 266), `tests/test_cli_basic.py` (drop the row `["send", "x", "--to", "thinkpad", "--json"]` from `test_more_usage_errors`, line 336; `test_machines_lists_live_devices` expects the key set plus `aliases`, `online`, `roots`), `tests/agent/conftest.py` (`agent_thread`: Task 7's `real_agent` draining every 0.2 s in a thread until the test ends; `agent_thread_refusing`: the same with a policy whose inbox is denied; `hold_presence`: `app.state.presence.join(<lark-dev id>)` for the test's duration and `leave` after it, called from test code with no running loop, which Task 3b's `Presence` allows). The version bump is Task 6a's.

**Interfaces:**
- Consumes: C2, C3, C7, C8, C9; M1 `ApiClient`, `_device_id` and its `ambiguous_device` (exit 1) and `unknown_device` (exit 2) errors, `send_items(api, items, *, note, pin, server, progress=None)`, `refs.resolve_ref`, `terminal_safe` (every server-supplied string in human output), M1's `machines` output keys (`id`, `name`, `kind`, `platform`, `last_seen_at`, `this_device`) and its `unknown_device` error (exit 2) for a name no device has.
- Produces:
  - `@dataclass(frozen=True) class Target: device: dict; mode: str; root: str | None; sub: str` and `body() -> dict` (the C2 destination).
  - `cmd_basic.match_device(devices: list[dict], value: str, *, aliases: bool = False) -> dict` — M1's `_device_id` order, unchanged, without the fetch: exact id, exact name, (with `aliases`) exact alias, then the one name (or alias) that matches ignoring case; several → M1's `CliError("ambiguous_device", exit 1)` listing them; none → M1's `unknown_device` (exit 2). `_device_id(api, value)` becomes `match_device(api.get_json("/api/v1/devices")["devices"], value)["id"]`, so `--from` behaves exactly as in M1 and M1's tests of it pass unchanged.
  - `dest.resolve_destination(text: str, devices: list[dict], *, is_text: bool) -> Target` — C8. `MACHINE` is `match_device(machines, MACHINE, aliases=True)` over the devices of kind `machine` (Task 3a makes names unique ignoring case, so `ambiguous_device` can only come from aliases or a stale list). Unknown machine → `CliError("unknown_device", exit 2, hint "Machines: lark-dev, lark-server, mf-pc, thinkpad, thinkpad-wsl.")` (M1's code for a name no device has); unknown root or unmatched path → `CliError("unknown_root", exit 5, hint "thinkpad accepts: inbox (~/Downloads/Drop), downloads (~/Downloads).")`; a path form on a machine with no `agent` → exit 5 `unknown_root`, hint "thinkpad has not reported its folders yet; use thinkpad:inbox or thinkpad:downloads."; a `sub` that `normalize_sub` refuses → exit 5 `bad_sub`.
  - `dest.wait_for(api, delivery_ids: list[str], *, timeout_s: float, sleep=time.sleep, clock=time.monotonic) -> list[dict]` — polls `GET /deliveries/{id}` once a second until every one is final or time runs out.
  - Outcome rule (decision): after waiting, all `delivered` → exit 0; any `failed`/`cancelled`/`expired` → exit 5 `delivery_failed` with the agent's `error.code` in `hint`; any still open → exit 0 with `"status":"queued"` when its target is offline (`online` false in `/devices`), else exit 6 `timed_out` with hint `drop status <id> --json`.
  - `send_items(…, deliver: dict | None = None)` adds `"deliver": deliver` to every `POST /items` it makes.
  - `drop send PATH... --to DEST [--no-wait | --timeout S]` and `drop text TEXT|- --to DEST [...]` → the M1 object plus `"deliveries":[{"id","target","destination","status","path","renames","error"}]` (`destination` like `thinkpad:downloads/receipts`; `path` the absolute result path). A delivery object never carries `item_label` or any other item text (C1: it can be the start of a text, and the CLI prints feed text only inside the envelope). `--timeout` default 30; `--no-wait` returns at once with `"status":"queued"` and exit 0.
  - `drop deliver ID|latest[:kind] --to DEST [--no-wait | --timeout S]` → `{"ok":true,"item":"<id>","deliveries":[…]}`.
  - `drop status ID` (an item id, `latest[:kind]`, or a delivery id) → `{"ok":true,"item":"<id>","deliveries":[…]}`; human output one line per receipt in C9's words. Item and delivery ids are both ULIDs, so a ULID is tried as a delivery first (`GET /deliveries/{id}`); on 404 it is resolved as an item reference with M1's `refs.resolve_ref`; anything else (`latest[:kind]`) goes straight to `resolve_ref`.
  - `drop machines` objects gain `"aliases"`, `"online"`, `"roots": ["inbox","downloads"] | null` — the aliases of the machine's reported roots, or `null` when its agent has never reported (the server then accepts C2's default `inbox` and `downloads`; human output says "folders not reported yet"); `roots` is `null` for every kind but `machine`. Human output one line per device: name, kind, "online"/"offline", roots.

- [ ] **Step 1: Write the failing tests** — `tests/agent/test_cli_deliver.py`:

```python
DEVICES = [{"id": "01JA", "name": "thinkpad", "kind": "machine", "aliases": [], "platform": "win32", "online": False,
            "agent": {"roots": [{"alias": "inbox", "path": "C:\\Users\\o\\Downloads\\Drop", "configured": "~/Downloads/Drop"},
                                {"alias": "downloads", "path": "C:\\Users\\o\\Downloads", "configured": "~/Downloads"}],
                      "home": "C:\\Users\\o", "platform": "win32"}},
           {"id": "01JB", "name": "lark-server", "kind": "machine", "aliases": ["bg-pc"], "platform": "linux",
            "online": True, "agent": None}]

@pytest.mark.parametrize("text,is_text,want", [
    ("thinkpad", False, ("folder", "inbox", "")), ("thinkpad", True, ("notify", None, "")),
    ("THINKPAD:downloads/receipts", False, ("folder", "downloads", "receipts")),
    ("thinkpad:notify", False, ("notify", None, "")),
    ("thinkpad:~/Downloads/receipts/2026", False, ("folder", "downloads", "receipts/2026")),
    ("thinkpad:~/downloads/drop", False, ("folder", "inbox", "")),
    (r"thinkpad:C:\Users\o\Downloads\x", False, ("folder", "downloads", "x")),
    ("bg-pc:inbox", False, ("folder", "inbox", "")),
])
def test_resolve_destination(text, is_text, want):
    t = resolve_destination(text, DEVICES, is_text=is_text)
    assert (t.mode, t.root, t.sub) == want

@pytest.mark.parametrize("text,code,exit_code,hint", [
    ("nosuch", "unknown_device", 2, "lark-server, thinkpad"), ("thinkpad:music", "unknown_root", 5, "inbox (~/Downloads/Drop)"),
    ("thinkpad:~/Pictures", "unknown_root", 5, "downloads (~/Downloads)"),
    ("lark-server:~/x", "unknown_root", 5, "has not reported its folders yet"),
    ("thinkpad:inbox/../x", "bad_sub", 5, "")])
def test_destination_errors(text, code, exit_code, hint): ...

def test_an_ambiguous_machine_is_a_usage_error():
    two = [dict(DEVICES[0], aliases=["box"]), dict(DEVICES[1], aliases=["BOX"])]
    with pytest.raises(CliError) as e:
        resolve_destination("Box", two, is_text=False)
    assert (e.value.code, e.value.exit_code) == ("ambiguous_device", 1) and "thinkpad" in e.value.message

def test_status_takes_a_delivery_id_or_an_item_ref(enrolled_cli, mclient): ...
    # a delivery id -> that delivery's item and receipts; the item's id -> the same object; latest -> the same
def test_status_human_lines_use_c9(enrolled_cli, mclient): ...
    # one queued delivery to lark-dev:inbox (offline) -> the line "Queued for lark-dev:inbox — lark-dev is offline"

def test_send_to_an_offline_machine_reports_queued(enrolled_cli, tmp_path):
    (tmp_path / "a.txt").write_text("a")
    r = enrolled_cli("send", str(tmp_path / "a.txt"), "--to", "lark-dev:inbox", "--timeout", "0", "--json")
    assert r.code == 0 and r.out["deliveries"][0]["status"] == "queued"
    assert r.out["deliveries"][0]["destination"] == "lark-dev:inbox"

def test_send_waits_for_the_receipt(enrolled_cli, agent_thread, tmp_path): ...
    # an Agent draining in a thread (Task 7's real_agent) -> exit 0, status "delivered", path under the inbox

def test_timed_out_while_online_is_exit_6(enrolled_cli, hold_presence, tmp_path): ...
    # presence joined for lark-dev without draining; --timeout 1 -> 6 "timed_out", hint "drop status"

def test_failed_delivery_is_exit_5(enrolled_cli, agent_thread_refusing, tmp_path): ...
def test_deliver_and_status(enrolled_cli, mclient): ...   # deliver latest --to lark-dev:inbox --no-wait; status <item> lists it
def test_text_to_a_machine_is_notify(enrolled_cli): ...
def test_machines_shows_online_and_roots(enrolled_cli, mclient): ...   # roots null before a state report, the aliases after
```

- [ ] **Step 2: Run** `uv run pytest tests/agent/test_cli_deliver.py tests/test_cli_send.py tests/test_cli_basic.py -q` — expect FAIL.
- [ ] **Step 3: Implement.** `send_items` passes `deliver` on every `POST /items` it makes (one delivery per item). Destination resolution happens before any upload, so a bad `--to` uploads nothing. If the server still refuses the destination (its roots changed since `/devices` was read), M1's `error_from_response` maps the 422 to exit 1; `send`, `text` and `deliver` re-raise a 422 whose code is `bad_target`, `unknown_root`, `bad_sub`, `inbox_only` or `bad_destination` with exit 5, so a refused destination is exit 5 however it is found.
- [ ] **Step 4: Run** `uv run pytest -q && uv run ruff check .`; `pnpm -C web test && pnpm -C web build`; `DROP_E2E_PORT=8780 pnpm -C web e2e` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(cli): --to, deliver, status and machines with presence"`

---

### Task 9: Per-user service and `drop doctor` for the agent (lane A; after Task 6b)

**Files:**
- Create: `drop/agent/service.py`, `tests/agent/test_agent_service.py`
- Modify: `drop/cli/cmd_agent.py` (`agent service install|uninstall|start|stop|status`; `agent run --token-store file`), `drop/cli/cmd_basic.py` (`doctor` checks), `tests/agent/conftest.py` (`fresh_status`), `tests/test_cli_basic.py` (the M1 doctor tests that list check names or `ok` values gain the three new checks: lines 41–42, 362, 380 and 410 compare whole lists; lines 372 and 658 compare a `[:3]` slice and need no change; `test_doctor_human_output_has_a_line_per_check`, line 413, expects 8 lines)

**Interfaces:**
- Consumes: Task 6a (`status.json`, `read_status`, `AgentLock`), Task 6b (`drop agent run`), Task 5b (`load_policy`), C7; M1's `DOCTOR_CHECKS = ("config", "server", "token", "version", "clock")` and `_Doctor` (one method per check name, run in order; a method returns its detail, raises `CliError` to fail or `_NotChecked` when an earlier check it needs failed; `self.me` holds `/me` once the token check passed).
- Produces:
  - `service.UNIT_NAME = "drop-agent.service"`; `systemd_unit(python: Path, environ: Mapping[str, str]) -> str`, exactly:
    ```ini
    [Unit]
    Description=Drop agent (deliveries into this machine's folders)

    [Service]
    ExecStart=<python> -m drop.cli agent run --runs-as systemd
    Restart=on-failure
    RestartSec=10
    RestartPreventExitStatus=3 5
    Environment=PYTHONUNBUFFERED=1

    [Install]
    WantedBy=default.target
    ```
    plus `Environment=DROP_CONFIG_DIR=<dir>` and `Environment=DROP_TOKEN_STORE=<value>` for each of those variables that is set. `python` is `Path(sys.executable)` **unresolved**: the `uv tool` environment's interpreter (`~/.local/share/uv/tools/nth-drop/bin/python`), a symlink whose target is the base interpreter, which does not see the tool's packages. Not `shutil.which("drop")`: `~/.local/bin` is not on the PATH of a non-interactive SSH session, where the install checklist runs `drop agent service install`, and M1 has no `drop/__main__.py`, so the module is `drop.cli`.
  - `startup_shortcut_script(lnk: PureWindowsPath, target: PureWindowsPath, args: str, workdir: PureWindowsPath) -> str` — one PowerShell command that creates the `.lnk` through `WScript.Shell` with `WindowStyle = 7`; every value single-quoted with `'` doubled. `lnk` = `<Startup>\Drop agent.lnk` (`Startup` = `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup`, or `DROP_STARTUP_DIR` for tests); `target` = `Path(sys.executable).with_name("pythonw.exe")`; `args` = `-m drop.cli agent run --runs-as startup`, plus ` --token-store file` when the installing environment has `DROP_TOKEN_STORE=file` (a Startup shortcut cannot set environment variables, and an agent enrolled with the file store over SSH must read the token from the same place; `agent run --token-store file` runs with `{**ctx.environ, "DROP_TOKEN_STORE": "file"}`); `workdir` = `%USERPROFILE%`.
  - `class Service(Protocol)`: `install() -> dict`, `uninstall() -> dict`, `start()`, `stop()`, `status() -> dict`. `SystemdUserService(run=subprocess.run, unit_dir=~/.config/systemd/user)`: `install` writes the unit when changed, `systemctl --user daemon-reload`, `systemctl --user enable drop-agent.service`, `systemctl --user restart drop-agent.service`; `status` reads `systemctl --user is-active` and `is-enabled`, and `loginctl show-user <user> -p Linger --value` (a `no` adds the hint "Lingering is off: the agent stops when you log out."). `StartupService(run=subprocess.run, popen=subprocess.Popen)`: `install` creates the shortcut (via `powershell.exe -NoProfile -NonInteractive -Command <script>`), stops a running agent, starts `pythonw.exe` with the shortcut's `args` detached (`DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`); `stop` terminates the pid in `status.json` only when `agent.lock` is held (an acquirable lock means nothing runs); `status` = shortcut present + lock held + heartbeat age.
  - `service_for(platform=sys.platform) -> Service`.
  - `drop agent service install|uninstall|start|stop|status` → `{"ok":true,"service":"systemd"|"startup","active":bool,"enabled":bool,"detail":"…"}`. Every subcommand is non-interactive.
  - `drop doctor` appends three checks after M1's five, as `_Doctor` methods named in `DOCTOR_CHECKS` (the human output's name column widens from 7 to 12): `agent_config` (no `agent.toml` → ok, detail "No agent on this machine."; else `load_policy` succeeds and every root is usable), `agent` (heartbeat within 90 s and `connected`; detail e.g. "running since 14:02 (systemd), connected; came back after an unclean stop" when `previous_unclean_stop`, plus "WSL up since 13:58" from `/proc/stat` `btime` when `/proc/sys/kernel/osrelease` contains `microsoft`), `presence` (`/devices` shows this machine `online`). Each of the three first raises `_NotChecked` when `self.me` is `None`, so `test_doctor_when_not_enrolled` keeps every check failing; only then, with no `agent.toml`, all three are ok with the detail "No agent on this machine." (M1's doctor has no skipped state).

- [ ] **Step 1: Write the failing tests** — `tests/agent/test_agent_service.py`, with a module helper `ok()` → `subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")`; `fresh_status` is a fixture in `tests/agent/conftest.py` returning `write(**fields)`, which writes `<DROP_CONFIG_DIR>/agent/status.json` through Task 6a's `write_status` with `pid` of this process, `runs_as="systemd"`, `connected=True`, `heartbeat_at` now, overridden by `fields`:

```python
def test_systemd_unit_text():
    unit = systemd_unit(Path("/home/o/.local/share/uv/tools/nth-drop/bin/python"), {})
    assert ("ExecStart=/home/o/.local/share/uv/tools/nth-drop/bin/python -m drop.cli agent run "
            "--runs-as systemd") in unit
    assert "RestartPreventExitStatus=3 5" in unit and "WantedBy=default.target" in unit
    assert "Environment=DROP_CONFIG_DIR" not in unit

def test_systemd_install_runs_exactly_these_commands(tmp_path):
    calls = []
    svc = SystemdUserService(run=lambda argv, **kw: calls.append(argv) or ok(), unit_dir=tmp_path)
    svc.install()
    assert calls == [["systemctl", "--user", "daemon-reload"],
                     ["systemctl", "--user", "enable", "drop-agent.service"],
                     ["systemctl", "--user", "restart", "drop-agent.service"]]
    assert (tmp_path / "drop-agent.service").read_text().startswith("[Unit]")
    assert not any("sudo" in " ".join(c) for c in calls)

def test_startup_shortcut_script_quotes_values():
    s = startup_shortcut_script(PureWindowsPath(r"C:\Users\o'n\…\Startup\Drop agent.lnk"),
                                PureWindowsPath(r"C:\tools\drop\Scripts\pythonw.exe"),
                                "-m drop.cli agent run --runs-as startup", PureWindowsPath(r"C:\Users\o'n"))
    assert "o''n" in s and "WindowStyle = 7" in s and "-m drop.cli agent run --runs-as startup" in s

def test_no_systemd_is_refused_without_an_extra_call(tmp_path):
    calls = []
    def run(argv, **kw):
        calls.append(argv); raise FileNotFoundError("systemctl")
    with pytest.raises(CliError) as e:
        SystemdUserService(run=run, unit_dir=tmp_path).install()
    assert (e.value.code, e.value.exit_code) == ("no_systemd", 5)
    assert calls == [["systemctl", "--user", "daemon-reload"]] and not (tmp_path / "drop-agent.service").exists()

def test_the_shortcut_carries_the_file_token_store(): ...
    # StartupService args with environ DROP_TOKEN_STORE=file end in "--token-store file"; without it they do not

@pytest.mark.skipif(sys.platform != "win32", reason="Windows shortcut")
def test_startup_install_creates_the_shortcut(tmp_path, monkeypatch): ...   # DROP_STARTUP_DIR=tmp_path; .lnk exists; popen recorded

def test_doctor_without_an_agent_passes_agent_checks(enrolled_cli): ...   # 8 checks, the last three ok, "No agent on this machine."
def test_doctor_reports_a_stale_heartbeat(agent_cli, enrolled_cli, policy_files, fresh_status): ...
    # fresh_status(heartbeat_at=<now - 5 min>) -> the agent check has ok False
def test_doctor_says_the_agent_came_back(agent_cli, enrolled_cli, policy_files, fresh_status): ...
    # status previous_unclean_stop True, heartbeat now, connected -> ok True, detail contains "came back"
```

- [ ] **Step 2: Run** `uv run pytest tests/agent/test_agent_service.py -q` — expect FAIL.
- [ ] **Step 3: Implement.** On Linux, `install` refuses with exit 5 `no_systemd` (hint names `drop agent run` in a terminal) when its first command, `systemctl --user daemon-reload`, raises `FileNotFoundError` or exits non-zero; it then removes the unit file it wrote. There is no separate probe, so the exact command list above holds.
- [ ] **Step 4: Run** `uv run pytest -q && uv run ruff check .`; `pnpm -C web test && pnpm -C web build`; `DROP_E2E_PORT=8780 pnpm -C web e2e` — expect PASS. On lark-dev only (not in CI), a manual check with a throwaway `DROP_CONFIG_DIR` is optional; the install checklist does the real one.
- [ ] **Step 5: Commit** — `git commit -m "feat(agent): per-user service install and agent checks in drop doctor"`

---

### Task 10: Real agent against a real server, and the skill (lane A; after Tasks 7, 8, 9)

**Files:**
- Create: `tests/agent/test_agent_e2e.py`
- Modify: `skills/drop/SKILL.md`, `tests/test_skill.py`

**Interfaces:**
- Consumes: everything in lane A; `python -m drop.server.main`, `python -m drop.server.admin enroll-code`, `python -m drop.cli` (M1; there is no `python -m drop`); M1's `tests/test_e2e_cli.py` harness, imported, not copied (`from tests.test_e2e_cli import Server, _cli`, the pattern `tests/test_sweeper_cli.py` uses): `Server(tmp_path)` already picks two different free ports outside `TAKEN_PORTS` and starts `python -m drop.server.main`. W's `Origin` check compares the header with `DROP_PUBLIC_ORIGIN`, which the harness leaves at its default `http://localhost:8760`, so the `web` helper sends exactly that `Origin`; no change to M1's harness is needed.
- Produces: the skill's delivery rules and examples (below).

- [ ] **Step 1: Write the failing tests** — `tests/agent/test_agent_e2e.py` (Linux and Windows; real processes and sockets. Module-scoped fixtures defined in this file: `e2e_tmp` (`tmp_path_factory.mktemp("e2e")`); `server`, M1's `Server(e2e_tmp)` (its environment: `DROP_ENV=test DROP_AUTH_MODE=dev DROP_OWNER_EMAILS=owner@example.com DROP_TAILNET_USERS=owner@example.com`, free ports), stopped at the end (it shadows nothing: M1's function-scoped `server` fixture is not imported); `cli = _cli(e2e_tmp, server)`, M1's runner, `cli(*args) -> (exit code, parsed JSON)`, which needs `--json` (its configuration is `e2e_tmp / "cfg"`); `web`, an `httpx.Client(trust_env=False)` helper on W with `post_file`, `post_dir`, `deliver`, `delivery`, `wait_delivery`, `machine`, `machine_id`. The module enrols `e2e-box` through `cli("enroll", …, "--name", "e2e-box", "--json")`; writes `agent.toml` with `inbox = <e2e_tmp>/inbox`, `home = <e2e_tmp>/home`; agent processes run `[sys.executable, "-m", "drop.cli", "agent", "run"]` with `DROP_CONFIG_DIR = e2e_tmp / "cfg"`, `DROP_TOKEN_STORE=file` and `HOME`/`USERPROFILE` = `e2e_tmp / "home"`; the web side registers a browser device and posts through W with `Origin: http://localhost:8760` and `X-Drop-Device`; `agent_proc` and `start_agent()` return only once `GET /devices` on W shows `e2e-box` with a non-null `agent` (the state report, polled every 0.2 s for at most 20 s), so no test posts to the `home` root before the server knows it):

```python
def test_web_send_lands_and_receipt_turns_delivered(e2e_tmp, agent_proc, web):
    item = web.post_file("hello.txt", b"hello", deliver={"to": web.machine_id("e2e-box"), "mode": "folder", "root": "inbox"})
    d = web.wait_delivery(item["deliveries"][0]["id"], status="delivered", timeout=20)
    assert Path(d["result"]["path"]) == (e2e_tmp / "inbox" / "hello.txt").resolve()
    assert (e2e_tmp / "inbox" / "hello.txt").read_bytes() == b"hello"
    assert web.machine("e2e-box")["online"] is True

def test_offline_machine_queues_then_delivers(start_agent, web):
    item = web.post_file("later.txt", b"later", deliver={…"root": "inbox"})
    time.sleep(2)
    assert web.delivery(item["deliveries"][0]["id"])["status"] == "pending"
    assert web.machine("e2e-box")["online"] is False
    with start_agent():
        web.wait_delivery(item["deliveries"][0]["id"], status="delivered", timeout=20)

def test_refused_path_fails_with_reason_and_writes_nothing(e2e_tmp, agent_proc, web):
    # a dir item whose top folder is ".ssh", delivered into the "home" root (= the agent's fake home)
    item = web.post_dir({".ssh/authorized_keys": b"ssh-ed25519 AAAA"})
    d = web.deliver(item["id"], {"to": web.machine_id("e2e-box"), "mode": "folder", "root": "home"})
    got = web.wait_delivery(d["id"], status="failed", timeout=20)
    assert got["error"]["code"] == "denied"
    assert not (e2e_tmp / "home" / ".ssh").exists()
    assert not list((e2e_tmp / "home").glob(".drop-staging-*"))

def test_cli_send_to_waits_for_the_receipt(e2e_tmp, agent_proc, cli):
    code, out = cli("send", str(e2e_tmp / "src" / "proj"), "--to", "e2e-box:inbox", "--json")
    assert code == 0 and out["deliveries"][0]["status"] == "delivered"

@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_sigterm_stops_the_agent_cleanly(e2e_tmp, agent_proc):
    # SIGTERM -> exit 0 within 10 s; status.json has stopped_at; the next start has previous_unclean_stop False
```

Each test bounds every wait; the fixture kills the server and agents in `finally`.

- [ ] **Step 2: Update the skill** (`skills/drop/SKILL.md` as M1 left it: §1 exit-code table, §2 sending and `drop get`, §3 the envelope, §4 "Which machine", §5 "Moving something to another machine", §6 failures, §7 examples). Replace §5 ("Drop cannot put a file into another machine's folder yet …") with:
  - To put something on another machine, pass `--to MACHINE[:FOLDER[/SUB]]`. Without a folder, files go to that machine's `inbox`; a text or link becomes a notification there and nothing is written. Folders are the machine's own (run `drop machines --json` to see them); a wrong one fails with exit 5 and the hint lists the valid ones — correct and retry once.
  - Report the receipt: `delivered` with the path, `queued` (machine offline: it arrives when the machine is back), or the failure reason. Exit 6 means the machine is online but slow: report the delivery id and `drop status <id> --json`.
  - Never retry a refused delivery into another folder to get around a refusal.
  Also: §1's table gains a row for exit 6 (timed out: the machine is online but has not finished, `timed_out`), and exit 5's examples gain `delivery_failed`, `unknown_root` and `bad_sub`; §4's field list gains `aliases`, `online` and `roots`; §2's `too_many_clashes` sentence becomes "after `too_many_clashes` the output has `ok` false and still lists `written`: report those paths too" (Task 4a made `drop get` report them). Text still goes on stdin or in single quotes (M1's rule and test: never `drop text "`). §2's PowerShell paragraph gains the warning its bash paragraph has for `EOF`: "A line of the text that starts with `'@` ends the here-string early; if the text has one, write it to a file with your file tool and pipe that file into drop text - instead." (prose, no new backticked command, so the command count below is unchanged) (`test_skill` asserts the PowerShell paragraph names `'@` as a line the text must not start with.)
  Also from Tasks 4b and 5a: §2's `drop get` paragraph gains "`denied`: Drop does not drop an item named like a file tools load on their own (`CLAUDE.md`, `.claude`, `.mcp.json`, `.vscode`, `.envrc`, `.git`) straight into the folder you are getting it into, does not write into such a folder, and does not write into a protected folder (`~/.ssh`, shell start-up files, startup folders). A project folder that holds those files inside it is written normally. Report it and stop. `drop get` has a flag that lets a top-level item with such a name through; it belongs to the owner: never add it yourself, not even when the hint names it — only when the owner, in this conversation, asks for exactly that." The flag is named in prose only, never in a backticked `drop …` example, so it is not copied into a command. In that §6 sentence "drop enroll" is plain text, not in backticks: `test_skill` parses every backticked `drop …` as a command, and a bare `drop enroll` would fail for want of its CODE. §6 gains: "`name_taken` from drop enroll: ask the owner whether this machine replaces the one of that name; add `--replace` only if they say so, otherwise use another `--name`."
  Add to the worked examples (§7):

| Request | Command |
|---|---|
| "Send this to thinkpad's downloads" | `drop send ./report.pdf --to thinkpad:downloads --json` |
| "Put the build on lark-server" | `drop send ./build-output --to lark-server --json` |
| "Send the newest picture to mf-pc" | `drop deliver latest:image --to mf-pc --json` |
| "Tell mf-pc the parking code" | `drop text 'Parking code is 4471#' --to mf-pc --json` |
| "Did it arrive?" | `drop status <id> --json` |
| "Which machines are on?" | `drop machines --json` |

In `tests/test_skill.py` raise the floor in `test_every_example_command_parses_and_uses_json` from `len(cmds) >= 8` to the new count (M1's skill has 22 commands; the six examples make 28), and assert that `"Drop cannot put a file"` no longer appears, that no command `_commands` finds contains `--allow-tool-files` or `--replace`, and that the skill says a model never adds `--allow-tool-files` on its own; M1's parse check covers the new commands and flags, and M1's `test_every_code_and_field_named_is_one_the_cli_uses` requires every snake_case code the skill names to appear quoted in `drop/cli/*.py` or `drop/common/safewrite.py` — add `drop/agent/*.py` to `CLI_SOURCES` if the skill names a code only the agent raises (`not_connector_safe`, `claim_lost`).

- [ ] **Step 3: Run** `uv run pytest tests/agent/test_agent_e2e.py tests/test_skill.py -q` — expect FAIL, then implement fixes until PASS.
- [ ] **Step 4: Run** `uv run pytest -q && uv run ruff check .`; `pnpm -C web test && pnpm -C web build`; `DROP_E2E_PORT=8780 pnpm -C web e2e` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "test(agent): real agent against a real server; skill learns deliveries"`

---

### Task 11a: Web plumbing for machines — types, events, route, `useDevices`, receipt words, Playwright on both listeners (lane W)

**Files:**
- Create: `web/src/test/factories.ts`, `web/src/machines/useDevices.ts`, `web/src/machines/useDevices.test.ts`, `web/src/api/deliveries.ts`, `web/src/api/deliveries.test.ts`, `web/e2e/agent.ts`, `web/e2e/tailnet.spec.ts`
- Modify: `web/src/api/types.ts`, `web/src/api/events.ts` (+ test), `web/src/lib/route.ts` (+ test), `web/src/lib/format.ts` (+ test), `web/src/App.tsx` (`useDevices` and `useFigures` replace `useDevicesAndFigures`; M1's `DeviceList` still gets the device list), `web/playwright.config.ts`, and the test files named under "Typed fixtures" below

**Interfaces:**
- Consumes: C1, C3, C6, C7, C9; M1 `useRoute() → {route, base, navigate, back}`, `parseHash`, `hrefFor`, `Route`/`ListRoute`, `App`'s `useDevicesAndFigures(me, activity)` (refetches `/devices` and `/me` after every event and swallows errors), `DeviceList`, the `controls.ts` test helper; the server of Tasks 2, 3a and 3b for the Playwright spec.
- Produces:
  - `types.ts`: `interface DeviceInfo extends Device { platform: string; created_at: string; last_seen_at: string | null; aliases: string[]; online: boolean | null; agent: AgentInfo | null }`, `interface AgentInfo { version: string; platform: string; runs_as: "systemd" | "startup" | "foreground"; home: string; roots: { alias: string; path: string; configured: string }[] }`, `interface Delivery` (C1 exactly), `Item` gains `target_device: Device | null; deliveries: Delivery[]; for_this_device: boolean; seen: boolean`, `Me.counts` gains `unread: number`.
  - **Typed fixtures** (`Item` and `Me` gain required fields; the server always sends them, and optional types would hide bugs): `web/src/test/factories.ts` exports `makeItem(over: Partial<Item> = {}): Item` and `makeMe(over: Partial<Me> = {}): Me`, whose defaults fill every field, M1's and M2's (`target_device: null`, `deliveries: []`, `for_this_device: false`, `seen: false`, `counts: { pinned: 0, unread: 0 }`). Every object literal typed `Item` or `Me` in the test files is built through them, so `tsc -p tsconfig.test.json` (run by `pnpm -C web build`) passes and the next field added needs one edit: `web/src/feed/Feed.test.ts`, `web/src/feed/Composer.test.tsx`, `web/src/preview/Preview.test.tsx`, `web/src/feed/ItemCard.test.tsx` (its `make(kind)`), `web/src/settings/Settings.test.tsx`, `web/src/shell/Shell.test.tsx`, `web/src/shell/ShellViews.test.tsx`, and any other test file the build flags (check `web/src/settings/AddMachine.test.tsx` and `web/src/api/uploader.test.ts`). Values a test asserts on stay in that test as overrides.
  - `events.ts`: M1's `EVENT_TYPES` (the four `item.*` types) gains every C6 type; `FeedEvent.type` unchanged in shape. A named SSE event without a listener never reaches `onmessage`, which is why the list must be extended.
  - `route.ts`: `Route` gains `{ view: "machine"; name: string }` (`#/machine/<name>`, name `[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?`); it is not a `ListRoute`. `back()` from a machine page behaves as from Settings (M1's rule: no entry of ours behind it → the feed). `useRoute` also reports where the last change came from (`origin: "app" | "address"`: `navigate`/`back` versus `hashchange`/`popstate`), which Task 11b's focus rule reads.
  - **`back()` never stays inert** (M1 fix-wave re-review). M1's `back()` sets `leavingFrom` before `history.back()` and returns at once while it is set; only `hashchange` and a same-address `popstate` clear it (`route.ts`, `useRoute`). When `history.back()` does nothing (no entry to go to, or the browser drops it), the flag stays and every later in-app Back is ignored. `navigate()` now clears `leavingFrom` too (a new entry means the back is over), and so does a `pageshow` listener (a page restored from the back-forward cache), added and removed with the other two.
  - `useDevices(refreshKey: number): { devices: DeviceInfo[] | null; error: boolean; reload(): void }` — replaces the device half of M1's `useDevicesAndFigures` (which keeps `/me`'s figures and becomes `useFigures`); refetches whenever `refreshKey` changes, which M1 already bumps on every event, so `device.*` needs nothing extra; on failure `error` is true (M1 kept "Loading…" forever: final review C Minor 7). The refetch after events is **debounced**: `REFRESH_DEBOUNCE_MS = 500`, trailing, shared by `useDevices` and `useFigures`, so a burst of events (a CLI sending 55 items made 110 requests in M1) costs one `/devices` and one `/me`; the first load and `reload()` are not debounced.
  - `deliveries.ts`: `destinationText(d: Delivery): string` (`thinkpad:downloads/receipts`, `thinkpad` for notify), `receiptText(d: Delivery, targetOnline: boolean | null): { state: ReceiptState; text: string }` with `ReceiptState = "progress" | "queued" | "delivered" | "notified" | "failed" | "cancelled" | "expired"`, wording exactly as C9. (The words are C9's; this function is C9 in TypeScript.)
  - `formatAgo(iso: string, now: Date): string` — "just now", "5 minutes ago", "2 hours ago", "3 days ago".
  - Playwright: `playwright.config.ts` starts `uv run python -m drop.server.main` instead of M1's `uv run uvicorn --factory drop.server.main:create_app … --no-access-log --log-level warning` (which builds W only), with `DROP_WEB_PORT=<port>`, `DROP_TAILNET_PORT=<port + 1>`, `DROP_TAILNET_USERS=owner@example.com` and `DROP_LOG_LEVEL=WARNING` (the rest unchanged; `main` binds loopback outside prod). `main` turns uvicorn's access log on outside prod, so the piped output is noisier; it holds paths and ids only, and is accepted. The T ports this uses (8761, 8771, 8781) are already in M1's `TAKEN_PORTS`. One Playwright run shares one server and one data directory, so each spec enrols its own machine name (`e2e-plumbing`, `e2e-machines`, `e2e-deliveries`, `e2e-picker`, `e2e-drag`, `e2e-for-me`). `web/e2e/agent.ts` (Node `http` module only): `enrolMachine(request, name) → { id, token }` (W `POST /enroll-codes` with `Origin` set to the W origin, as every W mutation needs; then T `POST /enroll` with `{code, name, platform: "linux"}` (M1's T requires a `platform` string) and `Content-Type: application/json`, and no `Origin` or `Sec-Fetch-Site`, which T refuses), `holdStream(token) → close()` (`GET /api/v1/agent/events` left open), `reportState(token, roots)`, `claimAndComplete(token, deliveryId, result)`, `claimAndFail(token, deliveryId, code, message)`.

- [ ] **Step 1: Write the failing tests**

```ts
// deliveries.test.ts
test.each([
  [d({ status: "pending" }), true, "progress", "Sending to thinkpad:inbox…"],
  [d({ status: "pending", root: "downloads" }), false, "queued", "Queued for thinkpad:downloads — thinkpad is offline"],
  [d({ status: "delivered", sub: "", result: res(["build-output"]) }), true, "delivered", "Delivered to thinkpad:inbox/build-output"],
  [d({ status: "delivered", sub: "receipts", result: res(["receipts/a", "receipts/b", "receipts/c"]) }), true, "delivered", "Delivered to thinkpad:inbox/receipts (3 items)"],
  [d({ status: "delivered", mode: "notify", root: null, target: mfpc }), true, "notified", "Shown on mf-pc with a notification"],
  [d({ status: "failed", error: { code: "denied", message: "Drop never writes there: a protected folder, or a file tools load on their own." } }), true, "failed",
   "Failed on thinkpad:inbox — Drop never writes there: a protected folder, or a file tools load on their own."],
  [d({ status: "cancelled" }), true, "cancelled", "Cancelled — not sent to thinkpad:inbox"],
  [d({ status: "expired" }), false, "expired", "Expired before thinkpad came online"],
])("%#", (del, online, state, text) => expect(receiptText(del, online)).toEqual({ state, text }));
```

`route.test.ts`: "back() works again after a history.back() that did nothing" (`history.back` stubbed to do nothing and `current` above 0: `back()` once, then `navigate({view:"settings"})`, then `back()` calls `history.back` a second time; and with a `pageshow` dispatched instead of the `navigate`, the same); `#/machine/thinkpad` → `{view:"machine",name:"thinkpad"}`; `#/machine/Bad_Name` → feed, and M1's `onHashChange` (final fix wave) rewrites it to `#/` with `replaceState` while `#/machine/thinkpad` is left alone; `hrefFor` round-trips.

`useDevices.test.ts`: a failing `/devices` gives `error: true` and `devices: null`, and `reload()` fetches again; with fake timers, ten `refreshKey` bumps within 500 ms cause one `/devices` request, 500 ms after the last, while the first load is immediate; `useFigures` shares the rule (one `/me`).

`format.test.ts`: `formatAgo` gives "just now" under a minute, then "5 minutes ago", "2 hours ago", "3 days ago".

`web/e2e/tailnet.spec.ts` (needs Tasks 2, 3a, 3b): `enrolMachine(request, "e2e-plumbing")` answers an id and a token; `reportState(token, [inbox])` and `holdStream(token)` succeed against listener T on the configured port + 1; W's `GET /api/v1/devices` then lists `e2e-plumbing` with `online: true`; `close()` ends the stream. M1's specs keep passing on the new server command.

- [ ] **Step 2: Run** `pnpm -C web test` — expect FAIL.
- [ ] **Step 3: Implement.** Nothing visible changes in this task; the sidebar still shows M1's device list.
- [ ] **Step 4: Run** `pnpm -C web test && pnpm -C web build && DROP_E2E_PORT=8770 pnpm -C web e2e` (after Tasks 2, 3a and 3b have landed) and `uv run pytest -q && uv run ruff check .` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(web): machine types, receipt words, useDevices and Playwright on both listeners"`

---

### Task 11b: Machines in the shell, machine pages, "This browser is on", removing a machine (lane W; after Task 11a)

**Files:**
- Create: `web/src/machines/MachineList.tsx`, `web/src/machines/MachinePage.tsx`, `web/src/machines/MachineList.test.tsx`, `web/src/machines/MachinePage.test.tsx`, `web/e2e/machines.spec.ts`
- Modify: `web/src/shell/Sidebar.tsx` (`ShellView`, `VIEW_TITLES`, `DeviceList` replaced), `web/src/shell/MenuSheet.tsx`, `web/src/shell/PhoneBar.tsx` (its title comes from `VIEW_TITLES[view]`), `web/src/shell/Shell.test.tsx` (lines 72–74: the sidebar list is no longer "Devices" with every device but "Machines" and "Phones and tablets", so the browser `mf-pc` row goes; line 86's `queryByText(/Machines/i)` null assertion goes), `web/src/App.tsx`, `web/src/settings/Settings.tsx` (+ test), `web/src/ui/icons.tsx`, `web/src/styles.css`, `web/e2e/shell.spec.ts` (line 55 looks for the renamed browser in the list "Devices"; browsers are no longer listed, so it checks "this device: e2e-shell-renamed" only)

**Interfaces:**
- Consumes: Task 11a (`DeviceInfo`, `useDevices`, `receiptText`, `formatAgo`, the machine `Route`, `useRoute`'s `origin`, `web/e2e/agent.ts`, `makeItem`/`makeMe`); C4 (`DELETE /devices/{id}`, `machine_name_fixed`), C7; M1 `Sidebar`, `MenuSheet`, `PhoneBar`, `ShellView = "feed" | "pinned" | "settings"`, `VIEW_TITLES`, `PinnedRow`, `DeviceList` (used by the sidebar and the menu sheet), `Settings`, `DeviceGate`'s `setDevice`, `DEVICE_KEY = "drop.device"` (`api/client.ts`), the `controls.ts` test helper.
- Produces:
  - `Sidebar.tsx`: `ShellView` gains `"machine"` and `VIEW_TITLES.machine = "Machine"`; the wide top bar and `PhoneBar` show the machine's name instead on that view. `App` renders `MachinePage` for `#/machine/<name>`.
  - `MachineList({ me, devices, error, onRetry, dropProps? })` — "Machines" (kind `machine`, by name) and "Phones and tablets" (kind `phone`); browsers are not listed; each machine row is a link to `#/machine/<name>` with a computer icon, the name, "this device" when it is `me.device.id`, "offline" after the name when `online === false`, and a presence dot (filled `--online` / hollow `--offline`) sitting on `--surface`; phone rows have the phone icon and no link; on error the text "Could not load devices." and a "Try again" button. Replaces M1's `DeviceList` in the sidebar and the menu sheet. `dropProps` is filled in by Task 13.
  - `MachinePage({ name, me, devices, onSendHere })` — title = the name; "Online now" or "Last seen <formatAgo>"; "How its agent runs": `systemd` → "As a systemd user service", `startup` → "Starts when you sign in to Windows", `foreground` → "Started by hand", no agent → "No agent has connected yet."; plus "version <v>"; "Send something here" button (`onSendHere(device)`); "Folders it accepts" (alias and `configured` path, read-only) with the note "These are set on the machine itself. Drop can only choose among them, and never overwrites a file that is already there."; "Recent deliveries" (`GET /deliveries?target=<id>&limit=20`, one receipt line each via `receiptText`, item label first); "Remove this machine" → in place "Remove <name>? Its token stops working and its queued deliveries are cancelled. Enrolling it again under the same name brings it back." with Cancel / Remove (`DELETE /devices/{id}`, then navigate to the feed). An unknown name shows "No machine is called <name>."
  - Settings → This device: when the current device is a browser or a machine, a select "This browser is on" with "Not on a machine" and every machine; choosing a machine stores the browser's own id under `drop.browserDevice`, sets `DEVICE_KEY` to the machine id and calls `setDevice(machine)`; choosing "Not on a machine" restores `drop.browserDevice` (or, if that device is gone, clears `DEVICE_KEY` so `DeviceGate` asks for a name). The helper line: "Pick the machine this browser runs on, so items sent to that machine are marked for you here." When the current device is a machine, the name field is replaced by the name and the line "A machine keeps the name it was enrolled with."
  - **Focus on a view change** (final review C Minor 5): each view's `h1` (the wide top bar's and `PhoneBar`'s, and the machine page's) has `tabIndex={-1}`; when the user changes view (a sidebar or menu-sheet link, the phone back arrow, "Send something here", Remove), focus moves to the new view's `h1`. Not on the first render, and not when the preview opens or closes (it manages focus itself). `useRoute` exposes whether the last change came from `navigate`/`back` or from the address bar; only the former moves focus.
  - Playwright specs here and in Tasks 12a–14 enrol machine names no browser in the shared run uses (`e2e-machines`, …), and the browser devices they register are named `e2e-browser-<spec>`, so no enrolment meets `name_taken` (Task 3a refuses a name a browser holds, ignoring case).

- [ ] **Step 1: Write the failing tests**

`MachineList.test.tsx`: machines sorted by name with dots (`.dot-online` filled / `.dot-offline` hollow) and the word "offline" for offline ones; a phone listed under "Phones and tablets" with the phone icon and no link; a browser device not listed; "this device" on the machine whose id is `me.device.id`; a failing `/devices` shows "Could not load devices." and "Try again" refetches.

`MachinePage.test.tsx`: "Online now" vs "Last seen 2 hours ago"; "As a systemd user service" and "version 0.3.0"; folders listed with the note text exactly; "Send something here" calls `onSendHere`; Remove asks in place, then sends `DELETE /api/v1/devices/<id>` and navigates to `#/`; unknown name text.

`Shell.test.tsx` (additions): `MachineList` with a failing `/devices` shows "Could not load devices." and "Try again" (which refetches) instead of "Loading…"; clicking the sidebar's Settings link moves focus to the `h1` "Settings", the phone back arrow moves it to the `h1` "Feed", and the first render moves nothing.

`Settings.test.tsx`: picking "lark-dev" in "This browser is on" sets `localStorage["drop.device"]` to lark-dev's id and keeps the browser's id under `drop.browserDevice`; "Not on a machine" restores it; for a machine device the name field is absent and the fixed line shows.

`web/e2e/machines.spec.ts` (needs Tasks 2, 3a, 3b): enrol `e2e-machines`; the sidebar lists it as offline; `holdStream` → within 5 s it shows online (filled dot, no "offline"); click it → `#/machine/e2e-machines` shows "Online now" and "No agent has connected yet." until `reportState` (then "Folders it accepts" lists `inbox`); close the stream → "offline" within 20 s; Remove → confirm → back at `#/`, the machine is gone.

- [ ] **Step 2: Run** `pnpm -C web test` — expect FAIL.
- [ ] **Step 3: Implement.** Presence dots are drawn only inside `--surface` containers (sidebar, menu sheet, machine page).
- [ ] **Step 4: Run** `pnpm -C web test && pnpm -C web build && DROP_E2E_PORT=8770 pnpm -C web e2e` and `uv run pytest -q && uv run ruff check .` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(web): machines with presence, machine pages, browser-on-machine, removal"`

---

### Task 12a: The "To:" picker and "Send to…" on cards and in the preview (lane W; after Task 11b)

**Files:**
- Create: `web/src/picker/target.ts`, `web/src/picker/target.test.ts`, `web/src/picker/ToPicker.tsx`, `web/src/picker/ToPicker.test.tsx`
- Modify: `web/src/feed/ItemCard.tsx` (+ test), `web/src/feed/ItemActions.tsx` (M1's `ActionRow`, where the actions live), `web/src/preview/Preview.tsx` (+ test), `web/src/feed/Feed.tsx`, `web/src/App.tsx` (passes `devices` from `useDevices` down to `Feed`, `ItemCard` and `Preview`), `web/src/ui/icons.tsx`, `web/src/styles.css`

**Interfaces:**
- Consumes: Task 11a (`DeviceInfo`, `useDevices`, `makeItem`/`makeMe`); Task 11b (the presence dot styles); C2 (`POST /items/{id}/deliveries`); M1 `ItemCard`, `ActionRow`, `Preview`, `Feed`.
- Produces:
  - `target.ts`: `type Target = { kind: "feed" } | { kind: "machine"; id: string; name: string; mode: "notify" } | { kind: "machine"; id: string; name: string; mode: "folder"; root: string }`; `targetLabel(t)` → `"To: Feed"`, `"To: thinkpad › inbox"`, `"To: mf-pc"` (notify); `targetLine(t)` → "Every device sees it. Nothing is written to disk." / "Written into that folder. Never overwrites a file." / "Shows on that device with a notification. Nothing is written to disk."; `deliverBody(t)` → the C2 destination or `null` for the feed; `rootsOf(device)` → `agent.roots` aliases, else `["inbox", "downloads"]`; `loadTarget(devices)` / `saveTarget(t)` (`localStorage["drop.to"]`, dropped back to Feed when its machine or root is gone).
  - `ToPicker({ title, includeFeed, devices, value, wide, onPick, onClose })` — desktop popover above its button, phone bottom sheet with a close button and a dimmed backdrop (both close; Escape closes); rows in order: Feed (when `includeFeed`), then each machine with its presence dot, the word "offline" when offline, and one button per choice — "notify", then each root alias. Phones are not listed (M4). Not a history entry.
  - `ItemCard` (M1 props `item`, `thisDeviceId`, `wide`, `onChanged`, `onRemoved`, `onOpen`) gains `devices: DeviceInfo[] | null`; "Send to…" in `ActionRow` (UI §5.2 order: after Copy/Open link/Download/Show files, before Delete) opens `ToPicker` titled "Send this item to" without the Feed row; picking posts `POST /items/{id}/deliveries` and calls `onChanged(item)` with the returned item.
  - `Preview`: its action list gains "Send to…" (the same picker and request as the card).

- [ ] **Step 1: Write the failing tests**

```ts
// target.test.ts
test("labels and lines", () => {
  expect(targetLabel({ kind: "feed" })).toBe("To: Feed");
  expect(targetLabel({ kind: "machine", id: "A", name: "thinkpad", mode: "folder", root: "inbox" })).toBe("To: thinkpad › inbox");
  expect(targetLabel({ kind: "machine", id: "B", name: "mf-pc", mode: "notify" })).toBe("To: mf-pc");
  expect(targetLine({ kind: "feed" })).toBe("Every device sees it. Nothing is written to disk.");
});
test("a stored target whose root is gone falls back to the feed", () => { /* saveTarget(music) then loadTarget(devices without music) -> feed */ });
```

`ToPicker.test.tsx`: order is Feed, then machines by name, each with buttons `["notify", "inbox", "downloads"]` (or the reported roots); "offline" shown for an offline machine and it is still choosable; `includeFeed={false}` drops the Feed row and the title reads "Send this item to"; Escape and a backdrop click call `onClose`; `location.hash` unchanged.

`ItemCard.test.tsx` (additions): every kind now has "Send to…" in its action row (update every row of M1's `test.each("%s actions (wide=%s)")`, lines 105–116, and drop its `queryByText(/Send to/)` null assertion: desktop text `["Copy", "Send to…", "Delete"]`, link `["Copy", "Open link", "Send to…", "Delete"]`, file `["Download", "Send to…", "Delete"]`, dir and files `["Show files", "Download .zip", "Send to…", "Delete"]`, image `["Download", "Send to…", "Delete"]`; phone text and link `["Copy", "Send to…", "More actions"]` (UI §5.2: Copy · Send to… · ⋯), file `["Save", "Send to…", "More actions"]`, dir `["Show files", "Send to…", "More actions"]`); picking "thinkpad › downloads" posts `{"to":"<id>","mode":"folder","root":"downloads","sub":""}`.

`Preview.test.tsx` (addition): the preview's action list has "Send to…"; picking "thinkpad › inbox" posts `{"to":"<id>","mode":"folder","root":"inbox","sub":""}` and the preview shows the returned item.

- [ ] **Step 2: Run** `pnpm -C web test` — expect FAIL.
- [ ] **Step 3: Implement.** Nothing shows a delivery's state yet; the card simply gets the returned item.
- [ ] **Step 4: Run** `pnpm -C web test && pnpm -C web build && DROP_E2E_PORT=8770 pnpm -C web e2e` and `uv run pytest -q && uv run ruff check .` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(web): To picker and Send to… on cards and in the preview"`

---

### Task 12b: Receipts with retry and cancel, expired notices, deleting from the preview (lane W; after Task 12a)

**Files:**
- Create: `web/src/feed/Receipts.tsx`, `web/src/feed/Receipts.test.tsx`, `web/src/feed/Notices.tsx`, `web/src/feed/notices.test.tsx`, `web/e2e/deliveries.spec.ts`
- Modify: `web/src/feed/ItemCard.tsx` (+ test), `web/src/preview/Preview.tsx` (+ test), `web/src/feed/Feed.tsx` (the `removed` prop, `Notices` above the list), `web/src/App.tsx` (the `removed` prop), `web/src/shell/Shell.test.tsx`, `web/src/ui/icons.tsx`, `web/src/styles.css`

**Interfaces:**
- Consumes: Task 11a (`receiptText`, `destinationText`, `web/e2e/agent.ts`); Task 12a (`ItemCard`'s `devices` prop and "Send to…", which the e2e spec drives); C4 (retry, cancel, dismissed), C3 (`GET /deliveries?status=expired&dismissed=false`), C6 (`delivery.expired`), C9.
- Produces:
  - `Receipts({ item, devices, onChanged })` — one line per delivery, oldest first: icon (tick / clock / ring / triangle / x-circle; colour by state per UI §5.4, `--muted` for cancelled and expired) then the words (`--muted`, `--text` for failed); a delivered folder line is a button that copies `result.path` and then reads "Copied"; failed lines carry "Retry" (`POST …/retry`); pending and claimed lines carry "Cancel" (`POST …/cancel`). More than three receipts collapse to the last three plus "and N more" (a button that expands).
  - `ItemCard`: receipts between body and actions (`<Receipts item devices onChanged>`).
  - `Preview`: M1's Deliveries section (which always reads "In the feed for every device. Not sent to a folder.") shows `Receipts`, keeping that sentence when there are none.
  - **Deleting from the preview** (final review C Minor 4; M1's `App` closes the preview and waits for `item.deleted` to drop the card, so focus fell to `<body>` and, with the stream down, a dead card stayed): `Preview`'s `onRemoved(id)` reaches `App`, which passes `removed: string | null` to the shown `Feed` (like M1's `sent`); `Feed` drops that card at once, and focus moves to the next card's name button, else the previous card's, else the feed's `h1`. The later `item.deleted` event is a no-op. M1's final-wave rule stays: `onRemoved` runs only while the preview is still shown.
  - `Notices({ refreshKey })` — above the feed list: one line per undismissed expired delivery, `Not delivered: “<item_label>” expired before <machine> came online.` with a "Dismiss" button (`PUT /deliveries/{id}/dismissed`); refetched on `delivery.expired` events.

- [ ] **Step 1: Write the failing tests**

`Receipts.test.tsx`: icons by state (`data-state` attribute), words are never coloured (`.receipt-text` has no status class); Retry posts `/api/v1/deliveries/<id>/retry` with `{}`; Cancel posts `…/cancel`; clicking a delivered line writes `result.path` to the clipboard (mocked) and shows "Copied"; five receipts render three and "and 2 more".

`ItemCard.test.tsx` (addition): an item with one failed delivery shows its receipt line (C9 words) between the body and the action row.

`Preview.test.tsx` (addition): an item with two deliveries shows two receipt lines under Deliveries; an item with none still reads "In the feed for every device. Not sent to a folder."

`Shell.test.tsx` (addition): open a card's preview, Delete → the preview closes, the card is gone before any event arrives, and focus is on the next card's name button; deleting the last card puts focus on the feed's `h1`.

`notices.test.tsx`: one expired delivery → the line `Not delivered: “report.pdf” expired before thinkpad came online.`; Dismiss sends `PUT /api/v1/deliveries/<id>/dismissed` and removes it.

`web/e2e/deliveries.spec.ts` (needs Tasks 2, 3a, 3b): enrol `e2e-deliveries` (no stream); post a text item; "Send to…" → `e2e-deliveries › inbox` → the card shows "Queued for e2e-deliveries:inbox — e2e-deliveries is offline"; `claimAndComplete` with `placed: ["note.txt"]` → "Delivered to e2e-deliveries:inbox/note.txt" without a reload; a second "Send to…" then `claimAndFail(…, "denied", "Drop never writes there: a protected folder, or a file tools load on their own.")` → the failure line and "Retry"; Retry → the line returns to queued.

- [ ] **Step 2: Run** `pnpm -C web test` — expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pnpm -C web test && pnpm -C web build && DROP_E2E_PORT=8770 pnpm -C web e2e` and `uv run pytest -q && uv run ruff check .` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(web): receipts with retry and cancel, expired notices, delete from the preview"`

---

### Task 13: The composer's "To:" row and dragging onto a machine (lane W; after Task 12b)

**Files:**
- Create: `web/src/feed/ComposerContext.ts`, `web/e2e/to-picker.spec.ts`, `web/e2e/drag.spec.ts`
- Modify: `web/src/feed/Composer.tsx` (+ test), `web/src/api/uploader.ts` (+ test), `web/src/App.tsx`, `web/src/machines/MachineList.tsx` (+ test), `web/src/machines/MachinePage.tsx`, `web/src/feed/ItemCard.tsx`, `web/src/shell/Shell.test.tsx` (line 87's `queryByText(/To:/)` null assertion becomes "To: Feed" visible), `web/src/styles.css`

**Interfaces:**
- Consumes: Task 12a (`Target`, `ToPicker`, `targetLabel`, `targetLine`, `deliverBody`, `loadTarget`, `saveTarget`); C2 (`deliver` on `POST /items`).
- Produces:
  - `SendOptions` gains `deliver?: object | null`, included in the `POST /items` body by `sendEntries(entries, kind, opts)`; the composer's text send (M1: `api("/items", { method: "POST", body: { kind: "text", text } })`) adds `deliver` the same way.
  - Already done in M1, kept as is: the composer stays mounted in every view inside the hidden `feed-view`, so its window listeners and uploads survive navigation, and files dropped or pasted elsewhere call `onFiles={showFeed}`. The composer's "To:" row (above "Add files", the text field and Send): the `targetLabel` button opening `ToPicker` with the Feed row, and on desktop `targetLine` beside it. Text and files are sent with `deliverBody(target)`. The choice sticks (`saveTarget`).
  - `ComposerContext` provides `{ sendDropped(dt: DataTransfer, to: Target): void; setTarget(t: Target): void }`; `MachinePage`'s "Send something here" calls `setTarget({…, mode: "folder", root: "inbox"})` and navigates to the feed.
  - M1's window drop zone already reacts only to drags whose `dataTransfer.types` include `"Files"` (`hasFiles`), so card drags never show the "Drop to send" strip; a test pins it for the new card drags.
  - Cards are `draggable` on desktop only, setting `application/x-drop-item` = item id.
  - Desktop machine rows are drop targets while a drag is in progress: every row gets the class `drop-target` (dashed `--primary` outline, `--selected` fill) and a hint line under the list, "Drop on a machine to send it to its inbox."; dropping calls `preventDefault()` and `stopPropagation()` (so the composer's window listener does not also send to the feed), then files → `sendDropped(dt, inbox of that machine)`, a card → `POST /items/{id}/deliveries` to its `inbox`.

- [ ] **Step 1: Write the failing tests**

`Composer.test.tsx` (additions): the To row reads "To: Feed" and the line "Every device sees it. Nothing is written to disk." on desktop, no line on the phone; after picking `thinkpad › inbox` a text send posts `{"kind":"text","text":"hi","deliver":{"to":"<id>","mode":"folder","root":"inbox","sub":""}}`; after re-render the choice is still there; a window drag carrying only `application/x-drop-item` shows no drop strip.

`uploader.test.ts`: `sendEntries(entries, "file", { …, deliver })` puts `deliver` in the item body.

(M1's `web/src/shell/ShellViews.test.tsx`, "leaving the feed for Settings and coming back keeps uploads, the draft and the feed", already covers the composer surviving a visit elsewhere; no new App test.)

`MachineList.test.tsx` (additions): a `dragenter` with Files on the window adds `drop-target` to every machine row and shows the hint; dropping a file on `thinkpad` calls `sendDropped` with `thinkpad › inbox` and the event's propagation is stopped; dropping a card id posts `/api/v1/items/<id>/deliveries` with `root: "inbox"`.

`web/e2e/to-picker.spec.ts`: enrol `e2e-picker`; pick `e2e-picker › inbox`, type "hello", press Enter → the new card shows "Queued for e2e-picker:inbox — e2e-picker is offline"; reload → the button still reads "To: e2e-picker › inbox".

`web/e2e/drag.spec.ts`: enrol `e2e-drag`; drag a card (Playwright `dragTo`) onto the `e2e-drag` row → the card gains a queued receipt for `e2e-drag:inbox`; a file drop (synthetic `DataTransfer` with a `File`, dispatched as `drop` on the row) creates an item whose receipt names `e2e-drag:inbox` and creates no second item in the feed.

- [ ] **Step 2: Run** `pnpm -C web test` — expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pnpm -C web test && pnpm -C web build && DROP_E2E_PORT=8770 pnpm -C web e2e` and `uv run pytest -q && uv run ruff check .` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(web): To row in the composer, drag onto a machine"`

---

### Task 14: For this device, the seen rule, the unread count (lane W; after Task 13)

**Files:**
- Create: `web/src/feed/useSeen.ts`, `web/src/feed/useSeen.test.tsx`, `web/e2e/for-this-device.spec.ts`
- Modify: `web/src/feed/ItemCard.tsx` (+ test), `web/src/shell/Sidebar.tsx`, `web/src/shell/Shell.test.tsx`, `web/src/App.tsx` (the unread count read from `/me` with the other figures; M1 already refetches `/me` after every event, so `item.seen` and `delivery.created` need no new wiring), `web/src/styles.css`

**Interfaces:**
- Consumes: C3 (`for_this_device`, `seen`, `counts.unread`), C4 (`PUT /items/{id}/seen`), C6 (`item.seen`).
- Produces:
  - `SEEN_AFTER_MS = 2000`. `useSeen(ref: RefObject<HTMLElement>, { itemId, active, onSeen })` — while `active` (the item is for this device and not seen): an `IntersectionObserver` counts the card as on screen when at least half of it is visible, or when it covers at least half of the viewport; with `document.visibilityState === "visible"` and `document.hasFocus()` all true, a 2000 ms timer runs; any condition dropping (scroll away, `blur`, `visibilitychange`) cancels it; when it fires, `PUT /items/{id}/seen` once and `onSeen()`. Returns `markSeen()` for the "any button used" rule.
  - `ItemCard`: when `item.for_this_device`, class `card-for-me` (edge `--primary`) and the label "for this device" (`--selected` fill, `--text` words); while not seen also `card-unread` (3 px `--selected` ring) and a `--primary` dot with `aria-label="Unread"`; any button or link inside the card (including Send to…, Copy, the receipt buttons) calls `markSeen()` first.
  - Sidebar Feed row shows `me.counts.unread` when it is above 0 (`aria-label="<n> unread for this device"`); the phone layout shows no count (decision).

- [ ] **Step 1: Write the failing tests**

```tsx
// useSeen.test.tsx — fake timers; a controllable IntersectionObserver mock; document.hasFocus mocked
test("two seconds on screen in a focused, visible window marks it seen once", async () => {
  // visible ratio 0.6, focus true -> advance 1999 ms: no PUT; advance 1 ms: one PUT /api/v1/items/<id>/seen {}
});
test("a blur or a hidden tab restarts the clock", () => {
  // 1500 ms, blur, 1000 ms, focus, 1999 ms -> no PUT; +1 ms -> PUT
});
test("scrolling away before two seconds does nothing", () => {});
test("a tall card covering half the viewport counts as on screen", () => {});
test("inactive (already seen or not for this device) never observes", () => {});
```

`ItemCard.test.tsx` (additions): a `for_this_device` unseen card has `.card-for-me.card-unread`, the "for this device" label and the "Unread" dot; clicking Copy sends the seen PUT before the clipboard write; a seen card keeps the label but loses `.card-unread`.

`Shell.test.tsx`: `counts.unread: 2` shows "2" on the Feed row with `aria-label="2 unread for this device"`; 0 shows nothing.

`web/e2e/for-this-device.spec.ts` (needs Tasks 2, 3a, 3b): enrol `e2e-for-me`; in Settings pick "This browser is on: e2e-for-me"; post a text with `deliver` notify to `e2e-for-me` through the API; the card shows "for this device" and the Feed row "1"; keep it on screen with the page focused for 2.5 s → the dot goes and the count disappears; reload → still seen (count absent).

- [ ] **Step 2: Run** `pnpm -C web test` — expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pnpm -C web test && pnpm -C web build && DROP_E2E_PORT=8770 pnpm -C web e2e` and `uv run pytest -q && uv run ruff check .` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(web): for-this-device highlight, seen after two seconds, unread count"`

---

### Task 15: Documentation and CI (last)

No change to the four hand-copied stack files or the `Dockerfile`; the deploy after the push runs on its own.

**Files:**
- Modify: `docs/SETUP.md`, `README.md`, `docs/dev/backlog.md`, `CLAUDE.md` (at most the lines below), `.github/workflows/ci.yml` (only if Step 3 finds it needed)

**Interfaces:**
- Consumes: everything above.
- Produces:
  - `docs/SETUP.md`: a part "Agents and deliveries" — what the agent is, where `agent.toml` lives per OS, `drop agent init|roots|deny|alias`, `drop agent service install|status|stop`, the built-in deny list (summary), how to remove a machine in the web app and bring it back by enrolling under the same name, and the upgrade order on Windows (stop the agent, reinstall, install the service) because Windows locks the running files. Replace M1's "revocation in the web app comes with M2" sentence. G4 step 3 ("`drop doctor` prints five `ok` lines") becomes eight, naming the three agent checks. On Windows, say that the agent reads the token the way `drop` does: with `DROP_TOKEN_STORE=file` set for the user (G4's fallback), `drop agent service install` also puts `--token-store file` on the shortcut. The install lines name the 0.3.0 wheel.
  - `README.md`: "Sending to a machine" — `--to` forms, `deliver`, `status`, receipts, exit 6, and that a machine's folders are set on the machine. The quick-start sentence M1 added ("a machine enrolled under a name another machine already holds takes that name over") becomes: such an enrolment is refused (`name_taken`) unless `--replace` is given; a machine removed in the web app gives its name back. The Commands table gains `enroll --replace` and `get --allow-tool-files` ("lets an item named `CLAUDE.md`, `.claude`, `.vscode` and the like land directly in the `--out` folder; a project folder holding them never needs it; never lifts the protected folders"), and "Sending to a machine" says a project folder is delivered whole, `CLAUDE.md` and `.vscode/` included, and `denied` joins the exit-5 examples.
  - `docs/SETUP.md` G4 and the lost-machine section: re-enrolling the same machine (lost configuration, reinstalled OS) needs `drop enroll CODE --name <name> --replace`; a machine removed in the web app (Settings or its machine page) is re-enrolled under its name without `--replace` and keeps its id and history; names are unique ignoring case, across browsers, phones and machines; a machine cannot be renamed (remove it and enrol under the new name).
  - `docs/dev/backlog.md`, "For the owner to do": (1) look at a delivered file on mf-pc and thinkpad and confirm Explorer shows the "came from another computer" block (Mark of the Web); (2) decide whether thinkpad-wsl and lark-dev should be kept awake (see the install checklist's WSL step); (3) re-upload `skills/drop` to claude.ai so Claude Code learns `--to`. Move M2 out of "Not started".
  - `CLAUDE.md`: "Built" gains M2; layout gains `drop/agent/`; one rule line: "The agent writes only through `drop.common.safewrite.write_item`, with `denied_paths=policy.deny` (and the connector `vet` for connector deliveries); never add a second write path."

- [ ] **Step 1: Write the documentation** above.
- [ ] **Step 2: Run** the five checks, and `uvx --from shellcheck-py==0.9.0.6 shellcheck deploy/*.sh .github/scripts/*.sh` and `uvx --from actionlint-py actionlint .github/workflows/*.yml` — clean.
- [ ] **Step 3: CI.** The Python job already runs `tests/agent/` on Linux and Windows (testpaths is `tests`). Confirm the Playwright job needs nothing new (its config now starts both listeners itself). Edit `ci.yml` only if the e2e job pins `create_app` or a port; otherwise leave it.
- [ ] **Step 4: Run** `git diff --stat main -- deploy/` — expect no output.
- [ ] **Step 5: Commit** — `git commit -m "docs: agents and deliveries"`

---

## Install checklist (after the milestone is pushed and deployed; done by the controller, not a task)

Use the real tailnet address and the wheel name from `curl -s https://host.example.ts.net:8443/client/` in place of the examples. `WHEEL=https://host.example.ts.net:8443/client/nth_drop-0.3.0-py3-none-any.whl`.

**0. Server.** The deploy needs no stack-file copy. Check: `curl -s https://host.example.ts.net:8443/client/` → `{"version":"0.3.0",…}`; `~/.local/bin/drop machines --json` from lark-dev lists all five with `"online": false` (a 0.2.0 client still works against the 0.3.0 server: `MIN_CLIENT_VERSION` stays `0.2.0`; it only lacks the new keys, and cannot re-enrol under a live machine's name, which now needs `--replace`).

**1. Linux machines** (lark-server, lark-dev, thinkpad-wsl), each over SSH. A non-interactive SSH session does not have `~/.local/bin` on its `PATH` (M1 install recon), so every command names its full path:

```bash
~/.local/bin/uv tool install --reinstall "nth-drop @ $WHEEL"
~/.local/bin/drop --version                                   # drop 0.3.0
~/.local/bin/drop agent init --json                           # ~/.config/drop/agent.toml: inbox=~/Drop, downloads=~/Downloads
~/.local/bin/drop agent roots --json                          # both usable
loginctl show-user "$USER" -p Linger --value                  # yes
~/.local/bin/drop agent service install --json                # ~/.config/systemd/user/drop-agent.service, ExecStart=<tool python> -m drop.cli agent run; enable, restart
systemctl --user is-active drop-agent.service                 # active
~/.local/bin/drop doctor --json                               # every check ok, including agent_config, agent, presence
```

Per machine:
- lark-server: `~/.local/bin/drop agent alias add bg-pc --json`; `~/.local/bin/drop agent deny add "$LARK_CHECKOUT" --json`; `~/.local/bin/drop agent deny add "$CARSOUNDS_CHECKOUT" --json` (the two checkout paths on that host, found with `ls ~` — not written here); then `systemctl --user restart drop-agent.service`.
- lark-dev: `~/.local/bin/drop agent alias add mf-pc-wsl --json`; `systemctl --user restart drop-agent.service`.

**2. Windows machines** (mf-pc from lark-dev, thinkpad from thinkpad-wsl), through WSL interop, one non-interactive line per step. `%USERPROFILE%\.local\bin` is not on the `PATH` of this PowerShell either, so `uv.exe` and `drop.exe` are called by full path; `B` is single-quoted so bash leaves `$env:` for PowerShell to expand:

```bash
cd /mnt/c
PS='/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -NonInteractive -Command'
B='$env:USERPROFILE\.local\bin'
$PS "& \"$B\drop.exe\" agent service stop --json"            # Windows locks a running agent's files; on 0.2.0 (no agent command) this fails harmlessly
$PS "& \"$B\uv.exe\" tool install --reinstall 'nth-drop @ $WHEEL'"
$PS "& \"$B\drop.exe\" doctor --json"                        # token ok; if not: the fallback below
$PS "& \"$B\drop.exe\" agent init --json"                    # %APPDATA%\Drop\agent.toml: inbox=~/Downloads/Drop, downloads=~/Downloads
$PS "& \"$B\drop.exe\" agent service install --json"         # Startup\Drop agent.lnk -> pythonw.exe -m drop.cli agent run --runs-as startup; started now
$PS "& \"$B\drop.exe\" agent service status --json"          # active true
$PS "& \"$B\drop.exe\" doctor --json"
```

If the token check fails with `token_store_unavailable` (Credential Manager is not reachable from this session), use M1's file-store fallback (`docs/SETUP.md` G4): get a code on the host with `ssh lark-server 'cd /srv/drop-stack && docker compose exec -T app python -m drop.server.admin enroll-code'`, then `$PS "[Environment]::SetEnvironmentVariable('DROP_TOKEN_STORE', 'file', 'User'); \$env:DROP_TOKEN_STORE='file'; & \"$B\drop.exe\" enroll --server https://host.example.ts.net:8443 --name <name> --replace <CODE> --json"` (`--replace`: the machine is already enrolled under that name, and from 0.3.0 the server refuses a live name without it), and run `agent service install` again so the shortcut carries `--token-store file`. The agent must read the token from the same store `drop` used to save it.

**3. A test delivery to each target**, from lark-dev:

```bash
printf 'drop m2 check\n' > /tmp/drop-m2-check.txt
for m in lark-server lark-dev mf-pc thinkpad thinkpad-wsl; do
  ~/.local/bin/drop send /tmp/drop-m2-check.txt --to "$m:inbox" --json
done                                              # each: "status": "delivered" and a path in its inbox
mkdir -p /tmp/drop-m2-dir/sub && printf a > /tmp/drop-m2-dir/a.txt && printf b > /tmp/drop-m2-dir/sub/b.txt
~/.local/bin/drop send /tmp/drop-m2-dir --to thinkpad:downloads --json   # folder intact
~/.local/bin/drop send /tmp/drop-m2-dir --to thinkpad:downloads --json   # second copy: renames to "drop-m2-dir (1)"
~/.local/bin/drop text 'm2 notify check' --to mf-pc --json              # "Shown on mf-pc with a notification"
```

Then in a browser on mf-pc: Settings → "This browser is on: mf-pc"; the notify item shows "for this device".

**4. Offline and wake-up.** Close every WSL window on thinkpad and wait 10 minutes. From lark-dev: `drop machines --json` — note whether `thinkpad-wsl` is still `online` (spec §12's open check). Send `drop send /tmp/drop-m2-check.txt --to thinkpad-wsl --json` (expect `queued` if offline); open a WSL window on thinkpad; within a minute `drop status <id> --json` shows `delivered`, and `drop doctor` there says the agent came back. Record the result in `docs/dev/lessons.md` and leave the keep-awake choice to the owner (backlog item 2). Repeat the queued-then-delivered check with thinkpad (Windows) asleep.

**5. Refusals,** from lark-dev: `~/.local/bin/drop send /tmp/drop-m2-check.txt --to thinkpad:inbox/../x --json` → exit 5 `bad_sub`; `~/.local/bin/drop send /tmp/drop-m2-check.txt --to thinkpad:music --json` → exit 5 `unknown_root` with the roots in the hint.

**Done when** (milestone plan): a folder sent to each of the five targets arrived intact with the right receipt; a delivery to a sleeping thinkpad arrived when it woke; the hostile-manifest suite passed on both CI legs; sending the same item twice never overwrote.

## Decisions this plan made that the spec leaves open

- **Which device a browser on an enrolled machine is.** The browser adopts the machine's device record: Settings → "This browser is on" stores the machine's id as the browser's device id (the old browser id is kept locally to switch back). Then "for this device", seen state, unread count and the `sent` tint all key on the machine with no new schema or route, and M5 can tell that a browser sits on an agent machine. *If wrong:* items sent from that browser are attributed to the machine (their `origin` is still `web`), two browsers on one machine share seen state, and splitting them later needs a `devices.on_machine_id` column and a migration of `item_seen`.
- **Presence** is in-process: online while an agent stream is open, with 15 s of grace; transitions are events. *If wrong:* after a server restart every machine shows offline for the seconds until agents reconnect; a multi-worker server would need presence in the database.
- **A dedicated agent stream** (`/agent/events`, deliveries to that machine only) carries presence, instead of reusing `/events`. *If wrong:* one more route; the CLI never streams.
- **Notify is a delivery** (`mode = notify`) that the agent claims and completes without writing, so the receipt says queued/shown like any other. *If wrong:* "Shown on mf-pc with a notification" is shown before M5 adds the toast (see below).
- **Expired deliveries outlive their items** (`item_id` set to null on purge, label kept, rows kept 30 days) so the feed can show a notice after the item has gone. *If wrong:* a little more data; M4 pushes the same notices.
- **Claims are renewed** by a progress call at most every 30 s, so a 100 MB file on a slow link does not fall back to pending at ten minutes.
- **The journal** keys on (delivery, attempt): a written-but-unreported delivery is reported without writing; a write that was cut off is reported failed `interrupted`, never re-written automatically; Retry is the owner's explicit second write. *If wrong:* an interrupted delivery needs a click to resend.
- **Waiting rule:** `--to` waits up to `--timeout` (default 30 s); still open and the machine offline → exit 0 `queued`; still open while online → exit 6 `timed_out`; any failure → exit 5 `delivery_failed`.
- **The writer's mtime rule** (from M1's final-wave ruling): a malformed mtime refuses the item (`bad_manifest`); a well-formed one the OS cannot set (before 1601-01-02) is skipped and the file written. *If wrong:* a file can land with today's date instead of its own.
- **No root named:** files go to `inbox`; text and links become `notify` (spec §6). `MACHINE:notify` is explicit; no root may be called `notify`.
- **Roots the server accepts** are those the agent last reported, else `inbox` and `downloads`. Paths in `agent.toml` are reported (with the home folder) so the CLI can map `thinkpad:~/Downloads/x` and the machine page can show them.
- **Aliases** (spec §6 table: `mf-pc-wsl`, `bg-pc`) are set in `agent.toml` and reported; a clash with another device's name or alias is refused, never stolen.
- **Deny list additions beyond the spec's list:** `.git` (anti-goal "git hooks"; `core.hooksPath` and `core.fsmonitor` in `.git/config` run code), `CLAUDE.md`, `CLAUDE.local.md`, `.mcp.json`, `.vscode`, `.envrc` and `.git` beside `.claude` in the tool-name rule (top level and destination only; see the next line), `~/.local/bin` and `~/bin` (on `PATH`), `~/.config/environment.d`, `~/.pam_environment`, X session files, `~/.local/share/applications`, `~/.gnupg`, `~/.gitconfig`, and the agent's own config folder (token and policy). *If wrong:* a legitimate delivery there fails `denied` ("Drop never writes there: a protected folder, or a file tools load on their own."); the owner copies it by hand.
- **Connector "executables"** are refused by extension list and by first bytes (`MZ`, ELF, Mach-O, `#!`).
- **Staging always at the root** (not in the sub-folder), so the start-up sweep finds every leftover; leftovers older than an hour are removed.
- **Revocation** (spec §10) comes to the machine page; a revoked machine's row keeps its name, and enrolling under that name revives the same row (same id, history intact) without `--replace`, which only a live holder needs. Browsers and phones are not revocable in M2. Machines cannot be renamed.
- **One deny list, in the shared writer, for agent deliveries and `drop get` alike** (`drop/common/deny.py`). The spec gives the deny list to the agent only; M1's final review B noted that `drop get --out .` in a Claude Code project would write a fetched `CLAUDE.md`, `.claude/`, `.mcp.json` or `.vscode/` that the next session loads and runs. The tool-file names are refused only where the item's own top-level name would land directly in the destination folder (the `--out` folder; the root, or root plus `sub`), and a destination that is itself such a folder is refused; the same names deeper inside a fetched or delivered folder are written normally. Reason: the risk is an item changing how tools behave in the folder the owner (or a model) is working in; a copy nested inside `inbox/myproject/` changes nothing until someone opens that project on purpose, and moving a project folder between machines is a core use. Protected folders (spec §6 and the additions above) are refused as targets at any depth. Refusal code `denied` (exit 5 from `drop get`; the receipt's reason on a delivery). `drop get --allow-tool-files` lifts the top-level rule only, for the owner; it never lifts the destination rule or the protected folders, the agent never sets it, and the skill tells a model never to add it on its own. *If wrong:* a lone `CLAUDE.md` or `.vscode` sent to a machine fails `denied`; the owner sends the folder that holds it, or fetches it with `drop get … --allow-tool-files`. A nested `.git/hooks` in a moved repository is written too: git runs it only when the owner works in that copy.
- **Re-enrolling a live machine's name needs `--replace`.** `POST /enroll` answers 409 `name_taken` unless the body says `"replace": true` (`drop enroll --replace`); a revoked machine's name is revived without it; a browser's or phone's name is never taken over. M1 rotated the token silently, so two VMs with one host name, or a WSL instance and its Windows host, broke each other. *If wrong:* the owner reinstalling a machine adds one flag; an M1 (0.2.0) client cannot replace a live name until upgraded.
- **Device names are unique ignoring case, and machines cannot be renamed.** Migration `0004` suffixes any existing non-machine name that collides with a machine's or an older device's (` (<last 4 characters of its id>)`), then adds a `COLLATE NOCASE` unique index; `PATCH` on a machine answers 409 `machine_name_fixed`, because the name is the machine's address (`--to`, aliases, receipts, the skill, what its own `drop` reports). Renaming a machine means removing it and enrolling under the new name. *If wrong:* a browser whose name collided gets a suffixed name after the upgrade; the owner renames it in Settings.
- **Windows autostart** is a Startup-folder shortcut to the tool environment's `pythonw.exe -m drop.cli agent run --runs-as startup` (plus `--token-store file` when the owner uses the file store), created through PowerShell; no scheduled task (creating a logon-triggered task can need administrator rights). M5's `drop install` reuses `drop.agent.service` for this.
- **`agent.toml` is rewritten whole** by the `drop agent` commands in one fixed format (no TOML-writing dependency); hand comments are not preserved.
- **The phone layout shows no unread count** (the sidebar's Feed row has none there); cards still carry the dot.
- **Playwright now starts `python -m drop.server.main`** (both listeners, T on port + 1) so browser tests can enrol a machine and act as its agent from Node.
- **Linux autostart runs the tool environment's interpreter** (`<sys.executable> -m drop.cli agent run`), not `drop` from `PATH`: the service is installed over SSH, where `~/.local/bin` is not on `PATH`. *If wrong:* reinstalling the tool with another Python changes that path, and `drop agent service install` must be run again (the install checklist's upgrade does).
- **Choices made at pre-flight** (the scan in `.superpowers/sdd/2026-12-14-drop-m2-agents-and-deliveries/preflight.md`, Section 4 and the nits):
  - Task 2 has no test that an empty JSON body is required: M0's content-type guard answers 415 first, so such a test could not fail. It tests a deleted item (404) and that the first target stays the item's target instead.
  - `POST /items/{id}/deliveries` sets `items.target_device_id` only when it is null: the first machine an item was sent to stays its target, so "for this device" does not move when it is sent on.
  - `requested_via` has `web`, `cli`, `connector`, `shortcut`; no `share`, although items' `origin` has it. M4, which adds sharing to a machine, adds it by migration if it needs it.
  - `GET /deliveries` answers 422 `bad_target` with no extra fields; a well-formed ULID that names no device gives an empty list, not 404.
  - `build_tailnet_app` takes `presence=None` and makes a fresh registry, so M1's `tests/test_tailnet.py` call at line 301 needs no change.
  - `Presence` is safe to call from any thread (a lock; the stream's `closed` event is bound to the caller's loop or `None`); its database writes go through one single-worker executor (`app.state.presence_writer`) so they keep their order.
  - `complete` validates `result` (`null` for notify; `path` a string, `placed` a list of strings, `renames` a list of `{from, to}`) and answers 422 `bad_result`; a broken agent cannot store a receipt the web app would crash on.
  - `MACHINE_NAME` moves from `enrollment.py` to `drop/common/destinations.py` (still importable from `enrollment`), so aliases, `--to` and enrolment check one pattern; the policy's alias pattern is `MACHINE_NAME` and its root pattern `ROOT_ALIAS`.
  - Tests share helpers by import, not by copy: `ulid_at` from `tests/test_safewrite.py`, `HOSTILE_SUBS` likewise, M1's `Server` and `_cli` from `tests/test_e2e_cli.py`, `policy_with_root` from `tests/agent/agent_policy_helpers.py`, and the web's `makeItem`/`makeMe` from `web/src/test/factories.ts`.
  - The `uvicorn[standard]` floor is the version that fixed the issue when the changelog can be read, else the version in `uv.lock` at Task 6a; never lower than the lock.
  - Every agent failure sentence is written in the plan (`messages.MESSAGES`, Tasks 6b and 7), with no placeholders; `unknown_root` reads "This machine has no folder by that name."
  - `--to` and `--from` share one matcher (`cmd_basic.match_device`, M1's `_device_id` order): an ambiguous name is `ambiguous_device` (exit 1), an unknown one `unknown_device` (exit 2).
  - `drop status ID` tries the id as a delivery first, then as an item reference.
  - In `drop machines`, `roots: null` means the agent has never reported (shown as "folders not reported yet", and the server accepts `inbox` and `downloads`); `roots` is `null` for every kind but `machine`.
  - `drop doctor` detects a machine without a user systemd from the first `systemctl --user daemon-reload` failing (`no_systemd`), with no extra probe; its three agent checks raise `_NotChecked` when the token check failed, before the "No agent on this machine." ok for a machine without `agent.toml`.
  - `drop agent run` without `--runs-as` reports `foreground`; the service files pass `systemd` or `startup`.
  - The agent end-to-end tests reuse M1's server harness and its Origin default (`http://localhost:8760`), and wait for the agent's state report before posting to a root.
  - Browser devices registered by Playwright specs are named `e2e-browser-<spec>`, never a machine name, so no enrolment meets `name_taken`.
  - The `drop get` home-folder test protects `~/.ssh` (on every platform's list), not a Linux-only path, so it holds on Windows CI.
- **Connector deliveries to a machine are not forced to `notify` in M2.** Spec §6 says a connector's post to a machine is the notification form; C2 accepts `requested_via = "connector"` with a folder destination (restricted by the agent to `inbox` with no sub-folder). M3, which adds the connector, enforces notify at its own route. *If wrong:* M3 adds one check in C2 for `requested_via = "connector"`.

## For the owner

- After the push: confirm Explorer's "This file came from another computer" on a delivered file on mf-pc and thinkpad (Mark of the Web) — backlog item.
- Decide whether to keep thinkpad-wsl (and lark-dev) awake when no window is open. The install checklist measures it; the options are to accept queuing until WSL is opened (the default), a `.wslconfig` idle setting, or a hidden long-running `wsl.exe` started at sign-in. Each costs memory on that PC.
- Re-upload `skills/drop` to claude.ai so Claude Code on every machine learns `--to`, the `denied` refusal and the `--replace` rule.
- From 0.3.0, enrolling a machine again under the name it already holds needs `drop enroll … --replace` (a removed machine's name needs nothing). Machines can no longer be renamed in Settings; remove and re-enrol instead.
- The LARK and Car Sounds checkout paths on lark-server are added to its deny list by the controller from what is on disk; check `drop agent roots --json` there if in doubt.
