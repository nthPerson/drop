# Lessons, surprises and gotchas

Things that cost time once and should not cost it twice. Newest at the bottom of each
section. The handful every agent must know are repeated in `CLAUDE.md`; everything else
lives here.

## CI and GitHub

- `workflow_dispatch` only appears for a workflow file that exists on the repository's
  **default branch**. While the default was still `m0`, `gh workflow run deploy.yml`
  returned 404 although the file was on `main`.
- `gh run view --log` prints nothing for a job that runs inside a reusable workflow.
  Fetch it with `gh api repos/<owner>/<repo>/actions/jobs/<job id>/logs`.
- The app log's logger name is `uvicorn.error` on every line, including INFO. Grepping
  the log for "error" counts those.
- `tests/test_events.py::test_stream_ends_at_cut_off_despite_a_steady_flow_of_events` was
  timing-sensitive (`assert 481 > 481` on a busy machine); since M2 it runs on a fake clock.
  `tests/test_smoke_script.py::test_refused_cookie_that_expired_says_so` failed once in a full
  run and passed alone: run a failing timing test alone before investigating.
- On this WSL machine something listens on 127.0.0.1:9 and never answers, so "connect to
  port 9" is a 30-second timeout, not a refusal; `https://127.0.0.1:1` hangs the same way. For
  an unreachable server in a test, bind port 0 and keep the socket bound, without `listen()`,
  while the test runs: a port closed again can be taken by a parallel run.
- Agents' file-writing tools can turn `\u200b`-style escapes into the literal, invisible
  characters; ruff flags them (PLE25xx). After writing a test with zero-width, combining
  or bidi characters, check the file for the raw characters and re-escape them.
- ruff 0.17 enables `BLE001` by default: a deliberate catch-all `except Exception` needs
  `# noqa: BLE001` and a reason.
- This repository's ruff also flags `dict(...)` calls (C408: write literals), implicit string
  concatenation inside a `parametrize` tuple (ISC004: wrap the strings in parentheses), and,
  once it can infer a stream's type, a `for` loop of `write` calls (FURB122).
- The full `uv run pytest -q` takes over two minutes, longer than an agent tool's default
  120 s timeout: run it in the background.
- `-W error` breaks test collection here (Starlette's `httpx` deprecation warning is raised at
  import, and silenced in `pyproject.toml` on purpose). Check for clean output with a plain run.
- uvicorn's release notes are `CHANGELOG.md` at the root of `Kludex/uvicorn`, and only GitHub
  Releases from 0.55.0 on; `docs/release-notes.md` is gone from both repositories.
- Never put backticks inside a double-quoted shell string, a commit message included: bash runs
  the backticked text as a command and leaves a hole in the string.
- Killing a command that had swapped a file for a RED check skips its restore step. Restore in
  a separate command, or check `git status` right after stopping it.
- `uv run --python 3.x` inside the project replaces the project's `.venv`. To try another
  interpreter, set `UV_PROJECT_ENVIRONMENT` to a scratch folder.
- `uv pip compile` leaves pre-releases out unless asked (`--prerelease=allow`), which changes
  what a package resolves to: `mcp>=2` pulls `httpx2`, while `mcp==2.0.0b1` does not.
- `uv version X` updates `pyproject.toml` and `uv.lock` together and re-syncs the environment, so
  `drop.common.version.VERSION` (read from the installed metadata) follows at once.

## Windows

- `os.fsync` on a handle opened read-only fails with `EBADF` on Windows. It took down
  65 tests at once in CI. Open the file `r+b` before syncing it.
- A test module that imports a POSIX-only module (`fcntl`) at the top breaks test
  *collection* on Windows, not just that test. Import it inside the test.
- Joining paths on Windows replaces the drive: `Path("C:/base").joinpath("D:evil")` is
  `D:evil`, and so is any later segment that starts `<char>:`. Anything joined under a
  root must refuse `:` in every segment. Linux CI can guard this with `PureWindowsPath`.
- WSL's `/mnt/c` (drvfs) answers `EINVAL` to `renameat2(RENAME_NOREPLACE)` but supports
  `os.link`, so the writer's link-then-unlink fallback is what runs there.
- `DirEntry.is_symlink()` is false for a Windows junction. A walk that must not follow
  links checks `is_junction()` as well, before `is_dir(follow_symlinks=False)`.
- A piped stdin on Windows is decoded with the ANSI code page, not UTF-8. `main`
  reconfigures stdin, stdout and stderr itself.
- Windows Credential Manager calls can fail in a session without an interactive logon
  (Win32 error 1312 over OpenSSH). The CLI reports `token_store_unavailable`;
  `DROP_TOKEN_STORE=file` keeps the token in a file instead.
- In a uv virtual environment, `Scripts\python.exe` is a launcher: `Popen.pid` is the
  launcher's, and the interpreter runs as its child, whose image is the **base** interpreter's
  path with links resolved (uv reaches `cpython-3.12.15-…` through a `cpython-3.12-…` link).
  Identify a Python process by both image forms and its creation time; to stop one a test
  started, end the whole process tree; to know its pid, have it print `os.getpid()`.
- Windows has no signals to stop the agent: `drop agent service stop` uses TerminateProcess, so
  the agent writes no `stopped_at` and its status file's pid is stale after every stop. Prove a
  pid is the agent (image and creation time, one handle) before ending it.
- Windows locks the files of a running program: stop the agent before
  `uv tool install --reinstall`, or the reinstall fails.
- Windows may release a dead process's file lock a little late: poll for it.
- Log rotation fails while another process holds the log open (`PermissionError`); catch it
  and keep appending.
- A POSIX-only function at module level (`os.getuid`) is safe only if nothing calls it on
  Windows, and tests do. Inject it. To simulate Windows by deleting `os.getuid`, stub
  pytest's `_pytest.tmpdir.get_user_id` too, or `tmp_path` itself fails.
- PowerShell ends a single-quoted string at `'` and at the typographic `‘ ’ ‚ ‛` alike: double
  every one of them in a path a person named.
- A test that builds a POSIX path with `Path("/home/o/…")` needs `.as_posix()`: on Windows CI
  `str()` gives backslashes.
- Reading a folder as a file raises `IsADirectoryError` on Linux and `PermissionError` on
  Windows; both are `OSError`, which is what a test should catch.
- WScript.Shell can neither save nor open a `.lnk` whose name has a character outside the ANSI
  code page (`Drop → name.lnk`: "Unable to save shortcut"). Save it under a plain ASCII name in
  the same folder, then `Move-Item -LiteralPath` it to its name. A Linux test cannot see this.

## Web app and API

- The feed loads 50 items at a time and `GET /items` filters on the server (`kind`, `from`,
  `since`, `pinned`, `q`). Any view that filters (Pinned, search, type, sender) must filter on the server;
  filtering the loaded pages silently drops older items.
- Only raster images, audio and video are served inline (`INLINE_TYPES` in
  `downloads.py`). PDFs and text download. The owner decided to keep it that way.
- A `PUT` or `POST` under `/api/` without a JSON content type is refused with 415 by the
  mutation guard, even when it needs no body. Tests and clients send `json={}`.
- The composer owns the window-wide drop listeners and the state of uploads in progress.
  It must stay mounted when the view changes (hide it, do not unmount it), or uploads
  lose their cards and a dropped file navigates the tab away.
- Vitest blanks every CSS import, `?raw` included, unless `test.css.include` names the
  file (`web/vite.config.ts`). A stylesheet test reads `""` and fails confusingly, or
  passes a "does not contain" check for the wrong reason.
- A Playwright screenshot taken straight after opening an animated sheet can catch its
  first, invisible frame.
- `@testing-library`: `getAllByRole(/button|link/)` never matches, because roles are
  compared exactly. `web/src/test/controls.ts` collects buttons and links in order.
- An accessible name trims a leading space inside an element and joins inline siblings with
  none ("lark-serveronline"): put a separate `{" "}` text node between them.
- `useRoute` is per-component state: pass the shell's `navigate` down (`RouteLink`) instead of
  calling the hook again. A plain `<a href="#/…">` click arrives as `hashchange` and cannot
  move focus; the app's links go through `navigate()`.
- Every tab shares `localStorage`, and `api()` reads the device from it on each request: code
  that writes `DEVICE_KEY` must expect another tab to have written it first, and every tab
  must follow `storage` events.
- A layer that opens over another Escape-closing layer catches Escape in the capture phase on
  `document` and stops it there, or both close at once.
- Popovers inside the feed or the preview are clipped by their scroll containers: anchor to the
  action row, flip with a class, portal the phone sheet to `document.body`.
- A held Enter repeats `keydown`, and each repeat presses the focused button again: a control
  that moves focus to another control on press ignores `e.repeat`, and posting buttons keep an
  in-flight guard.
- jsdom's `fireEvent.click` does not focus the button; a real click does. A test of where
  focus goes after a button disappears must `.focus()` it first. Key such buttons by action.
- The server's `item.deleted` event can arrive before the answer to the `DELETE` that caused
  it; only the Playwright run showed it.
- In Chromium a file card's name button is named `"name .ext"` (stem and extension are
  separate spans): match it with a prefix regex.
- `vi.spyOn` on a method that is already a spy returns that spy with its earlier calls:
  restore spies in `afterEach`.
- To prove "not debounced", fake only `setTimeout` and `clearTimeout` after the first render,
  and run no `findBy` or `waitFor` while they are fake.
- W's `POST /items` answers 428 `device_required` without `X-Drop-Device`, in dev sign-in too:
  an end-to-end test registers a browser device first.
- `GET /api/v1/items/{id}` answers the item object itself; only `POST /items/{id}/deliveries`
  wraps it (`{"delivery", "item"}`).
- `tsc -p tsconfig.test.json` runs in `pnpm -C web build`, not in vitest: a test can pass in
  vitest and still break the build (an optional `init` in a mock's call made `init.body`
  possibly undefined). Run the build before calling web tests green.
- Move focus after a state change in `useLayoutEffect`. With a plain `useEffect`, a press that
  comes before the previous commit's effects have run loses the focus move (React 19 flushes
  them at the start of the press's render). A test can force that order by pressing from a
  `MutationObserver` callback.
- Unkeyed sibling branches of a ternary reuse DOM elements, so a focused button can silently
  become a different control (and a focus test pass by accident). Key such branches.
- A screen reader reads out whatever receives focus. After a secret is shown (the connector's
  token), focus goes to its **Copy** button, never to the field holding it.
- Playwright's `request` fixture prints every request header, `Authorization` included, in the
  error it throws. Send a credential through Node's `http` module (`web/e2e/agent.ts`).
- On failure Playwright writes `error-context.md` with an aria snapshot, input values included,
  and CI uploads `web/test-results/`: a secret on screen when a test fails lands in a public
  artifact.
- `--repeat-each` reuses one server, and device names are unique: name a test's device with
  `test.info().repeatEachIndex` in it.
- A controlled `<input type="password">` writes its value into the `value` attribute, so
  `innerHTML` holds the secret: keep secret fields uncontrolled (`settings/ShareFromApps.tsx`).
- Code the service worker imports is typechecked against the WebWorker lib: nothing in its import
  graph may touch `localStorage` or `window` (`share/idb.ts` exists for that). A page cannot build
  a navigation `Request` or an opaque-redirect `Response` in a test: use
  `Object.defineProperty(request, "mode", …)` and a plain object.
- Node 20 cannot run `.ts`: `node -e "await (await import('vite')).runnerImport('./x.ts')"` runs a
  script with no new dependency (`pnpm -C web icons`). `pnpm -C web build --logLevel warn` now
  passes the flag only to the last command of the script, the worker build.
- Web Share Target and the service worker's referrer check: a hostile page's POST to
  `/share-target` is a same-origin URL to the worker, so a share waits for the owner's tap and is
  dropped when its referrer is another http(s) origin. A hostile https page posting to the
  http test server sends no referrer, so the e2e's foreign page is plain http.
- Headless Chromium reports `Notification.permission` as "denied" whatever is granted: stub it
  (`web/e2e/phone.spec.ts`). jsdom's `new File([nodeBlob])` holds the text "[object Blob]": build
  from an `ArrayBuffer`. Test ULIDs must avoid I, L, O and U, or `isUlid` fails and a kept target
  quietly falls back to the feed.
- In the e2e, `browser.newContext()` inherits the file's user agent (so a second "desk" in
  `phone.spec.ts` registers as a phone), and the "To:" picker has no Close button on the desktop
  layout: Escape closes it.

## Server

- Adding a migration no longer breaks `tests/test_db.py`: it reads the expected schema
  version from the newest migration file.
- SQLite `UPDATE ... RETURNING` must be read to the end (`fetchall()`) before the
  transaction commits.
- Two `uvicorn.Server`s in one process each install signal handlers and, on exit,
  restore the previous one and re-raise. The first to stop would kill the process while
  the other is still shutting down. `main.py` captures signals once around both.
- FastAPI caches an overridden dependency under the original callable, so a route that
  depends on both `require_owner` (overridden) and `require_device` runs the override
  twice. Harmless on listener T, but do not put side effects there that must run once.
- `docker compose exec` allocates a terminal by default: stderr is merged into stdout
  and lines end `\r\n`. Use `exec -T` whenever the output is captured (for example the
  enrolment code from `python -m drop.server.admin enroll-code`).
- Starlette's `TestClient` responses carry no `Date` header (uvicorn adds it when really
  serving). `client.event_hooks = {...}` works after construction although the
  constructor takes no such argument.
- uvicorn speaks ASGI 2.3, so Starlette cancels a `StreamingResponse` through an anyio task
  group when the client leaves, and every `await` in the body's clean-up is cancelled again.
  Do not race a task against `anext()` of a generator; let the generator end itself
  (`sse_frames(stop=...)` with a broker notify).
- Starlette 1.10's `TestClient` streams incrementally, so a test can open an endless SSE
  stream; it then blocks until the next frame. Patch `events.MAX_STREAM_S` down as a net.
- FastAPI parses the JSON body and runs `jsonable_encoder` on the event loop even for a plain
  `def` route; only the handler runs in the thread pool. A per-character Python loop costs about
  0.05 s per million characters: use a compiled regex for text checks on large bodies.
- `asyncio.Event.set` through `call_soon_threadsafe` is not visible at once to another thread;
  a check that must not race a kick needs a plain flag set under a lock.
- `json.loads` raises `RecursionError`, not `ValueError`, on deeply nested input such as
  `b"[" * 10000`. That is no limit to rely on: from Python 3.14 the budget follows the real
  stack (`ulimit -s`, the thread), and CI's runner parsed 50,000 levels that Python 3.12 here
  refused. Check depth before parsing, as listener M does (`mcp_protocol.MAX_JSON_DEPTH`, 32).
- A test client cannot send a lone surrogate with `json=` (httpx encodes strictly): send
  `content=json.dumps(body)` with a JSON content type.
- Measure a size cap on what is stored: results are stored as UTF-8 (`ensure_ascii=False`),
  because the `\uXXXX`-escaped size depends on the script of the file names.
- `ApiError(status, code, message, **extra)` takes an extra named `status` only because its
  first three parameters are positional-only.
- Since migration 0004, device names are unique without regard to ASCII case. A test that needs
  two names differing only in case uses non-ASCII letters (`Ärger`, `ärger`): SQLite's
  `NOCASE` folds ASCII only. Migration 0004 renamed existing clashes by a fixed rule; after it,
  check which computer holds a name before `--replace`.
- A machine stays online for 15 s (`PRESENCE_GRACE_S`, not configurable) after its last agent
  stream closes, and its `agent` state stays in `/devices` after the agent stops: a test waits
  out the grace for "offline", and recognises a fresh run by its own `started_at`.
- Two `new_id()` calls in one millisecond differ only in their last characters: a helper that
  cuts ids to 22 characters can make the same id twice.
- `kind: "dir"` items get their top folder as `title`; a `files` item with one entry is refused
  (`bad_entries`), so a one-file test item is `kind: "file"`. A dir item's entries must share
  one top folder.
- `EventLog.tx()` does not nest. A check that must share a write's transaction is passed in as
  `guard=`.
- A listener the internet reaches without Access in front (M) reads no byte of a body before
  the token is checked: no `JsonBodyLimit` there; the body is bounded after
  `require_connector`.
- Starlette's `ServerErrorMiddleware` raises the exception again after the 500 has been sent,
  and uvicorn then logs `Exception in ASGI application` with the whole traceback, message
  included. Only a test of the real process's log shows it, never `TestClient`. A listener whose
  log must not hold content stops the exception in its outermost ASGI layer (`McpHeaders`).
- Exception messages quote what failed to parse (`datetime.strptime`: `time data '…' does not
  match`), so a logged traceback can carry stored or sent text.
- `json.loads` lets `1e999` through as `inf`: `parse_constant` sees only `NaN`, `Infinity` and
  `-Infinity`. Refuse it in `parse_float`.
- FastAPI's `redirect_slashes` (on by default) answers `/mcp/` with a 307 to `/mcp`; a listener
  that must answer 404 to every unrouted path sets `redirect_slashes=False`.
- When several routes share a path and none takes the method, Starlette's 405 carries the
  `Allow` of the route registered **first** on that path.
- A plain `def` handler cannot `await request.body()`; an `async def` dependency can read the
  body, so the handler stays in the thread pool.
- `before` cursors here are exclusive (`id < ?`): a cursor that points at the first item not
  shown loses that item.
- `deliveries.item_id` is `ON DELETE SET NULL`: after a purge a delivery's item is gone. Code
  that shows a delivery to anyone but the owner checks its item; `delivery_json` does not.
- `base64.urlsafe_b64decode` silently drops characters outside its alphabet: check keys with a
  regex before decoding (`push._b64`). `asyncio.to_thread` cannot be cancelled: give the blocking
  pass a `threading.Event` so shutdown is quick (`push.run_notifier`).
- `"x" in row` on a `sqlite3.Row` tests values, not column names: use `row.keys()`.
- A route that must read no byte before its checks pass cannot sit behind `JsonBodyLimit`'s
  buffering: that middleware reads first. Ingest bounds its own body after `require_shortcut`
  (`shortcut.py`, `MAX_TEXT_BODY_BYTES`). A test of read order calls the ASGI app directly with a
  `receive` that counts its calls; `TestClient` cannot show it.
- Starlette's `TestClient(app)` without `with` skips the lifespan: use it for a second client on a
  running app, or for a prod-env app whose lifespan would start the notifier and sweeper.
- Derived data such as a search index must not be able to fail the write of the data it is derived
  from. Keep its writes in a savepoint (`search._write`), and check its health at start, not only
  its row count. After an FTS5 error, roll back the whole transaction and run the write again
  without the index (`IndexLost`, `search.retry_without_index`): rolling back to the savepoint is
  not enough on every SQLite version (on 3.50 a later statement in the same transaction can still
  fail on the damaged table), and some damage ends the transaction itself. FTS5 keeps what a
  statement wrote in memory until the next savepoint or the COMMIT, so a fault in its write or
  merge can show at COMMIT: a second savepoint right after the write makes it write there. FTS5's
  `integrity-check` passes an index whose `_idx` table was emptied, though every lookup then finds
  nothing: a few real lookups catch it. FTS5 cannot drop a table whose `_config` is missing or
  unreadable: replace only `_config` with a stand-in (`version` 4), drop the table, then drop any
  shadow table left over (with all shadow tables dropped first, SQLite 3.46 still cannot open it).
  Test with the real damage, not a mock, over a connection per request as the server has, and on
  the production image's SQLite: FTS5 differs between versions, and its automatic merges can also
  mend some damage.

## Hosts

- From lark-dev, Windows programs on mf-pc run through WSL interop
  (`/mnt/c/Windows/System32/cmd.exe /c ...`); they are not on `PATH`, and `cmd.exe`
  complains about a UNC working directory, so `cd /mnt/c` first. `ssh thinkpad` lands in
  thinkpad's WSL, and its Windows side is reached the same way from there.
- `tailscale serve status` works on lark-server without `sudo`.
- `uv` is installed on every machine, at `~/.local/bin/uv` on Linux and
  `%USERPROFILE%\.local\bin\uv.exe` on Windows, but a non-interactive `ssh host command`
  does not have `~/.local/bin` on `PATH`. Call `uv` and `drop` by full path there. (An
  earlier note here said uv was missing on lark-server and thinkpad's WSL; it was only off
  `PATH`.)
- An installer cannot change the `PATH` of the shell that ran it. Install blocks in the
  docs set `PATH` themselves on the next line, so they work when pasted as one block.
- A port published on `127.0.0.1` by Docker is reachable from the host alone only on
  Docker Engine 28.0 or later. lark-server runs 29.
- WSL has its Windows host's name. `drop enroll` without `--name` therefore defaults to
  `<host>-wsl` inside WSL; the tailnet names differ from the host names anyway
  (lark-dev is the WSL on mf-pc), so always pass `--name` when installing.
- WSL's `/mnt/c` (drvfs) accepts Windows 8.3 short names (`/mnt/c/PROGRA~1`), and
  `os.path.realpath` leaves them unexpanded, so no path check off Windows can see past one.
  Agents off Windows refuse short-name-shaped names, and a root through one is unusable. On
  Python 3.12 `Path.resolve` goes through `os.path.realpath`, which is how a test simulates an
  8.3 alias on Linux.
- Below `/mnt/<letter>/Users/<name>`, a WSL agent reaches a Windows profile: `.ssh`, start-up
  folders, Windows' own Drop configuration. Off Windows the deny list treats
  `<letter>/Users/<name>` anywhere in a path as a home folder.
- WSL stops a while after its last window closes, and a WSL agent with it: deliveries queue
  until a window opens. `drop doctor` in WSL prints when WSL last started.
- Some unused loopback ports in the 87xx range on this WSL machine hang instead of refusing a
  connection (8771 and 8799 did; 45678 refused at once): a test client needs its own timeout.
- `tailscale serve --bg --https=8443 http://127.0.0.1:8761` needs `sudo` on lark-server, so the
  owner runs it; until then only the host reaches listener T.
- `systemd-analyze --user verify <file>` checks a generated unit without touching the user's
  manager, and works on WSL.
- A script piped to `ssh host bash -s` stops after its first Windows program: `powershell.exe`
  (any interop program) reads the rest of the script from the shared standard input. Save the
  script to a temporary file on the far side and run it with `</dev/null`, and give each
  interop call `</dev/null` too.
- `/mnt/c/Users/*/Downloads` matches several profiles (`Public`, `Default`, ...). Find the
  one profile by something only it has (`/mnt/c/Users/*/Downloads/Drop`) before a `cd` or `rm`.
- The M2 rollout (2026-12-15) on all five machines needed no `sudo`: lingering was already on
  for the three Linux users, and the Windows agents start from the Startup shortcut. An agent
  started on Windows through `ssh` and WSL interop keeps running after the `ssh` session ends.
- A machine stays "online" for 15 seconds after its agent stops (`PRESENCE_GRACE_S`), so a
  `drop send --to` in that window waits and ends with exit 6 and a pending delivery, not
  "queued". The delivery arrives when the agent is back (checked on thinkpad-wsl and thinkpad).
- Masking a Windows path inside `--json` output with `sed` breaks the JSON (`\<` is not an
  escape). Parse first, mask the fields after.

## Command-line client

- Every human-mode line and every error message goes through `terminal_safe` in `main`
  (control and bidi characters are escaped). Names from other devices and local file
  names both reach the terminal; do not print around it.
- Text from the feed is shown inside `<drop-item-BOUNDARY ...>` ... `</drop-item-BOUNDARY>`
  with a random 16-hex boundary per call. Do not go back to recognising look-alike
  closing tags: the reader is a language model, and the first attempt at that was a
  quadratic regex that hung on `<` followed by a megabyte of spaces. In general, two
  adjacent `*` runs over the same character class are quadratic.
- A dataclass method named like an imported module (`config`) shadows the module inside
  the class body, where annotations are evaluated. Import the module under another name.
- A path named on the command line is matched against the default excludes like anything
  inside a folder, so `drop send *` cannot ship `.git` or `.venv`.
- `--json` output escapes C1 controls, bidi characters and U+2028/2029 as `\uXXXX` after
  `json.dumps`: JSON itself only escapes C0, and people do run `--json` in a terminal.
- The server refuses an mtime before the year 1000 on Linux, because `strftime("%Y")`
  does not zero-pad the year there. `drop get` refuses mtimes before 1601-01-02
  (Windows' earliest file time) on every OS.
- At enrol the token is stored before the configuration, and the file store keeps the
  server on the token file's second line. Configuration and token must never disagree:
  the other order could send one server's token to another.
- There is no `drop/__main__.py`: the CLI runs as `python -m drop.cli`. `python -m` puts the
  working folder first on `sys.path`, so a service started in the home folder, where
  deliveries land, runs `python -P -m drop.cli`.
- `main` adds `--json` to top-level commands only; a nested command (`drop agent roots add`)
  declares `--json` itself, or `… --json` fails as an unrecognised argument.
- `drop send a.txt b.txt` makes one `files` item, not two: a test that needs several items
  (several deliveries) sends several folders.
- Commands that wait call the wait through its module (`dest.wait_for`), so a test can swap in
  a fake clock without touching `time.sleep`, which an agent thread in the same test uses.
- A dataclass or instance attribute named like a method replaces the method on that instance
  ("'Event' object is not callable").
- `--no-default-excludes`'s help is built from `DEFAULT_EXCLUDES` (`drop/cli/walk.py`) in
  `drop/cli/cmd_send.py`: changing the tuple changes the help.

## Tests

- A guard test must be tried against the input it exists to catch. The first "every
  published port is loopback only" test matched three-part entries only, so `8760:8760`
  (every interface) passed. It now parses the YAML.
- Two calls to a "find a free port" helper can return the same port. Loop until they
  differ.
- A test that acts on something a React `useEffect` sets up (a window listener, a timer)
  must wait for that thing, not for the text that appears in the same commit: effects
  run one macrotask later, and on a busy machine that is after the test has acted. This
  was the cause of two tests failing one run in three.
- Testing Library's `findBy*` and `waitFor` hang under vitest fake timers that include
  `setTimeout`: they advance fake timers only through a `jest` global. Stub
  `jest.advanceTimersByTime` with vitest's, and in `afterEach` call
  `vi.unstubAllGlobals()` before `vi.useRealTimers()`.
- This development machine is WSL, so a test of the default enrol name must pin the WSL
  check.
- An editing tool may decode `\uXXXX` written in a test into the raw character, and a Python
  script that writes a test from a string that is not raw (in a heredoc too) halves its
  backslashes. Check the bytes of tests that are about escapes, control or bidi characters.
- `subprocess.run` calls the `subprocess.Popen` it finds in its module: replacing that with a
  subclass that checks its arguments guards every process a test module starts. The agent's
  service tests use such a guard so they never reach the real systemd or Startup folder.
- Fakes record every call and model a refusal only in the return value: a fake that answered
  "claim lost" by swallowing the call hid the requests the code really sent.
- `from conftest import …` inside `tests/agent` is ambiguous (`tests/conftest.py` is a
  `conftest` too): shared helpers live in `tests/agent/agent_policy_helpers.py`.
- A helper that pads a payload to an exact size by re-serialising after each append is
  quadratic, and one that drops a whole entry when the gap is bigger than one pad loops for
  ever with multi-byte entries. Compute the count first.
- M's port must be set in every harness that starts a real server (Playwright,
  `test_e2e_cli.Server`, and so `test_agent_e2e.py`'s `server`), or lanes collide on 8762.
- A keyword default such as `limit=MAX_JSON_BODY_BYTES` is fixed when the module loads, and
  silently disarms tests that monkeypatch the constant. Default to `None` and read the constant
  at call time.
- On this WSL machine the wall clock steps back a few seconds now and then: a test certificate
  (or anything valid "from now") must be backdated.
- `smoke.sh` is tested against an `https://` origin with a local TLS stub and
  `CURL_CA_BUNDLE`; the script needs no `-k` or test-only switch.
- `items.pinned_by_device_id` is a foreign key: a test that pins as another device must create
  that device (a no-op pin or an unpin passes without it, which can hide the mistake).
- `mcp_types.version` names its tuples `KNOWN_PROTOCOL_VERSIONS`, `HANDSHAKE_PROTOCOL_VERSIONS`,
  `MODERN_PROTOCOL_VERSIONS` and `LATEST_HANDSHAKE_VERSION`. Its `_v*` wire models ignore extra
  fields, so validating a reply with them proves the required fields, not the absence of stray
  ones.
- A hostile-name test cannot put `</drop-item` inside one path segment or a title (both refuse
  `/`); it can span a folder boundary (`a<` / `drop-item…`), or be an untitled text, whose
  label is the start of its text.
- A "the message names no file" check must look for whole paths and file names: short folder
  names (`p`, `a`, `tools`) occur in ordinary words.
- `presence.join(id)` and `presence.leave(ticket)` put a machine online and offline in a test.
- "Claude" is part of the connector's sender name (`Claude (claude.ai)`): a "no hostile word in
  the output" check must not list it bare.
- `HG~1`-style names are refused off Windows before any vet runs (`deny.check`, `protected`),
  so such rows pass in a RED run already.
- A backticked `drop …` in `SKILL.md` is a command `tests/test_skill.py` parses, and it must
  carry `--json`; name a subcommand in prose in plain words.
- A migration test that needs two clashing device names uses two databases: names are already
  unique without regard to case at schema 4 (as the 0005 test does).

## Agent and deliveries

- The deny list for tool files (`.claude`, `CLAUDE.md`, `.vscode`, `.git`, ...) refuses an
  item only by its own top-level name, or a destination inside such a folder; the same names
  deeper in a delivered folder are written, because moving a project between machines is the
  point. A Claude Code worktree (`.claude/worktrees/<name>` holding a `.git`) is exempt as a
  `drop get` destination.
- A test whose configuration folder contains its fake home sees every root refused: the
  configuration folder is on the deny list. Put it beside the home. `policy_with_root(alias,
  path)` makes `path` the home folder.
- `write_item(home=)` defaults to `None`, and then the home dot-name rule does not apply: the
  agent passes `policy.home`.
- The default inbox differs by platform (`~/Drop` on Linux, `~/Downloads/Drop` on Windows):
  tests take it from `drop.agent.policy.default_config`, never from a literal.
- `--json` says `queued` only for a `pending` delivery whose machine is offline (the receipt's
  "Queued for …"); a `claimed` one is never `queued`. After the wait, any open delivery to an
  offline machine is still exit 0, and an open one to an online machine is exit 6.
- The systemd unit's `Environment=` lines are fixed when `drop agent service install` runs: an
  `agent.toml` entry that names a new variable needs the install again, and the unit file holds
  the values, so a secret variable must never be named there.
- `sweep_staging` can remove the staging folder of a write in progress if the write outlasts
  its age limit (one hour): the agent sweeps only at start-up, before any write.
- `agent_thread` and `agent_thread_refusing` share one journal: a test uses one of them.
- The official MCP SDK 2.x requires `httpx2`, which this repository does not install; the last
  SDK on `httpx` (1.30) stops at protocol 2025-11-25. M3 keeps a hand-rolled dispatcher, checked
  against `mcp-types` in tests only. To switch to the SDK, read Task 1's docstring in
  `drop/server/mcp_protocol.py`.
- The server can see what the agent will write without importing `drop/agent/`:
  `entries.item_entries` and `names.plan_paths` (in `drop/common/`) are the agent's own reading
  and naming of an item. A check that mirrors the agent runs on those, not on stored paths.
