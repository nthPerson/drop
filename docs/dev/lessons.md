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

## Hosts

- From lark-dev, Windows programs on mf-pc run through WSL interop
  (`/mnt/c/Windows/System32/cmd.exe /c ...`); they are not on `PATH`, and `cmd.exe`
  complains about a UNC working directory, so `cd /mnt/c` first. `ssh thinkpad` lands in
  thinkpad's WSL, and its Windows side is reached the same way from there.
- `tailscale serve status` works on lark-server without `sudo`. `uv` was not installed
  there or in thinkpad's WSL as of 2026-12-14.
