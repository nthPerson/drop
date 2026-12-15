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
- `tests/test_events.py::test_stream_ends_at_cut_off_despite_a_steady_flow_of_events` is
  timing-sensitive: on a busy machine it can fail with `assert 481 > 481`. Run it alone
  before investigating.
- On this WSL machine something listens on 127.0.0.1:9 and never answers, so "connect to
  port 9" is a 30-second timeout, not a refusal. For an unreachable server in a test, bind
  port 0, close it and use that port.
- Agents' file-writing tools can turn `\u200b`-style escapes into the literal, invisible
  characters; ruff flags them (PLE25xx). After writing a test with zero-width, combining
  or bidi characters, check the file for the raw characters and re-escape them.
- ruff 0.17 enables `BLE001` by default: a deliberate catch-all `except Exception` needs
  `# noqa: BLE001` and a reason.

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
