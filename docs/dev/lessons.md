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
  port 9" is a 30-second timeout, not a refusal. For an unreachable server in a test, bind
  port 0, close it and use that port.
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

## Web app and API

- The feed loads 50 items at a time and `GET /items` takes only `before` and `limit`.
  Any view that filters (Pinned, search, type, sender) must filter on the server;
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
  `b"[" * 10000`.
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
  (`bad_entries`), so a one-file test item is `kind: "file"`.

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
- An editing tool may decode `\uXXXX` written in a test into the raw character. Check
  the bytes of tests that are about control or bidi characters.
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
  SDK on `httpx` (1.30) stops at protocol 2025-11-25. How M3 deals with this is an open owner
  decision (`backlog.md`).
