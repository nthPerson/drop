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

## Windows

- `os.fsync` on a handle opened read-only fails with `EBADF` on Windows. It took down
  65 tests at once in CI. Open the file `r+b` before syncing it.
- A test module that imports a POSIX-only module (`fcntl`) at the top breaks test
  *collection* on Windows, not just that test. Import it inside the test.

## Web app and API

- The feed loads 50 items at a time and `GET /items` takes only `before` and `limit`.
  Any view that filters (Pinned, search, type, sender) must filter on the server;
  filtering the loaded pages silently drops older items.
- Only raster images, audio and video are served inline (`INLINE_TYPES` in
  `downloads.py`). PDFs and text download. The owner decided to keep it that way.

## Hosts

- From lark-dev, Windows programs on mf-pc run through WSL interop
  (`/mnt/c/Windows/System32/cmd.exe /c ...`); they are not on `PATH`, and `cmd.exe`
  complains about a UNC working directory, so `cd /mnt/c` first. `ssh thinkpad` lands in
  thinkpad's WSL, and its Windows side is reached the same way from there.
- `tailscale serve status` works on lark-server without `sudo`. `uv` was not installed
  there or in thinkpad's WSL as of 2026-12-14.
