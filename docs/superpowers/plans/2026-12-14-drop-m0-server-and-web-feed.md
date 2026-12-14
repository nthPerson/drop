# Drop M0 — Server and Web Feed Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A private feed at `https://drop.nthperson.dev` that takes text, links, files and folders from a desktop browser and shows them on a phone, with pin and 30-day expiry.

**Architecture:** One FastAPI process (listener W only in this milestone) backed by SQLite and a content-addressed blob directory, serving a React single-page app from the same origin. Every request is authenticated at the origin by verifying Cloudflare Access's JWT. It runs on lark-server as a hardened Compose project with its own Cloudflare tunnel.

**Tech Stack:** Python 3.13 (FastAPI, uvicorn, PyJWT, stdlib sqlite3), pytest; TypeScript, React 19, Vite, vitest, Playwright, hash-wasm; Docker Compose, cloudflared, GitHub Actions.

**Spec:** [docs/superpowers/specs/2026-12-14-drop-design.md](../specs/2026-12-14-drop-design.md). Milestone context: [2026-12-14-drop-development-plan.md](2026-12-14-drop-development-plan.md).

## Global Constraints

- Python `requires-python = ">=3.12"`; the container image is `python:3.13-slim`. Distribution name `nth-drop`, import package `drop`.
- All routes under `/api/v1`. All timestamps are UTC ISO 8601 with a `Z` suffix and whole seconds (`2026-12-14T19:03:22Z`). Ids are ULIDs.
- Error bodies are `{"error": {"code": "<snake_case>", "message": "<sentence>"}}`.
- Item limit `104857600` bytes (100 MiB) total per item. Quota `21474836480` bytes (20 GiB). Chunk size `8388608` bytes (8 MiB). Expiry 30 days.
- Server time only for expiry. Never trust a client clock.
- One uvicorn worker. SQLite in WAL mode, `foreign_keys=ON`, `synchronous=NORMAL`, `busy_timeout=5000`, writes inside `BEGIN IMMEDIATE`. Each request opens its own connection (dependency `get_conn`, closed afterwards); the sweeper holds its own. Route handlers may run in worker threads, so nothing shares a connection across threads.
- Timestamps are always written with `to_iso` so they compare correctly as strings in SQL.
- The web app uses CSS classes only: no inline `style` attributes and no inline scripts, because the page's content security policy forbids both.
- Every `/api/` response carries `Cache-Control: private, no-store`.
- The server never decodes media (no Pillow, no ffmpeg) and never fetches a URL found in user content.
- Logs carry ids, never filenames, text bodies or file content.
- Ports on lark-server (verified free 2026-12-14): W `8760` (Compose network only, not published). `8761`, `8762` and serve port `8443` are reserved for M1 and M3.
- Data directory `/srv/drop` on lark-server, mounted at `/data` in the container: `/data/drop.db`, `/data/blobs/`, `/data/snapshots/`.
- Deliveries, device tokens, listeners T and M, the service worker and Web Push are **not** in this milestone.

## Review Focus

Inputs the spec implies that are most likely to bite. Each has a test in the task named.

1. A chunk re-sent at an offset the server already has (a retry after a dropped response) must not duplicate bytes or fail the upload. — Task 5.
2. A zero-byte file, and a folder with empty sub-folders, must upload, list and download as a zip with the empty folders intact. — Tasks 5, 6, 7.
3. Two items sharing one blob: deleting or expiring one must leave the other downloadable. — Task 8.
4. A filename such as `rés"umé\r\n.pdf` or 300 characters long must not break the `Content-Disposition` header, and non-ASCII names must survive the zip. — Tasks 3, 7.
5. The Access session expiring mid-upload must pause the upload and resume from the server's offset after sign-in, not restart or silently drop it. — Task 10.

## File Structure

```
pyproject.toml              project metadata, ruff + pytest config
drop/common/paths.py        relative-path and filename rules (shared with CLI and agent later)
drop/common/timeutil.py     now_utc(), to_iso(), from_iso()
drop/common/ids.py          new_id(): monotonic ULIDs
drop/server/config.py       Settings, loaded from environment
drop/server/db.py           connect(), migrate(), tx()
drop/server/migrations/0001_init.sql
drop/server/access.py       Access JWT verification, require_owner dependency
drop/server/guards.py       ASGI middleware: mutation guard, no-store, app CSP
drop/server/events.py       EventLog (append + in-memory broker), SSE route
drop/server/blobs.py        BlobStore
drop/server/uploads.py      chunked upload service and routes
drop/server/devices.py      browser device registration routes
drop/server/items.py        item service (create, list, get, pin, delete)
drop/server/routes_items.py item routes
drop/server/downloads.py    per-file download with Range, thumbnails, zip stream
drop/server/sweeper.py      expiry sweep, blob GC, daily snapshot, background loop
drop/server/app_web.py      build_web_app(): listener W, static files
drop/server/main.py         entry point
tests/…                     one test module per server module, conftest.py with fixtures
web/                        Vite + React app (see Tasks 9–11)
deploy/                     Dockerfile, compose.yml, .env.example, deploy.sh
docs/SETUP.md               Cloudflare and host setup, smoke test
.github/workflows/ci.yml    tests on ubuntu + windows, image build
```

---

### Task 1: Repository skeleton, health check, CI

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `drop/__init__.py`, `drop/common/__init__.py`, `drop/common/timeutil.py`, `drop/common/ids.py`, `drop/server/__init__.py`, `drop/server/config.py`, `drop/server/app_web.py`, `drop/server/main.py`, `tests/conftest.py`, `tests/test_health.py`, `.github/workflows/ci.yml`

**Interfaces:**
- Produces:
  - `drop.common.timeutil.now_utc() -> datetime` (aware, UTC, microseconds zeroed), `to_iso(dt) -> str`, `from_iso(s) -> datetime`.
  - `drop.common.ids.new_id() -> str` — a 26-character ULID (48-bit millisecond timestamp, 80 random bits, Crockford base32), hand-rolled, thread-safe and strictly increasing within the process: when the millisecond repeats, the previous random part is incremented by one. Feed paging relies on ids sorting in creation order.
  - `drop.server.config.Settings` (frozen dataclass) with fields `env: str` (`"dev"|"test"|"prod"`), `data_dir: Path`, `public_origin: str`, `access_team_domain: str`, `access_aud: str`, `owner_emails: frozenset[str]`, `auth_mode: str` (`"access"|"dev"`), `max_item_bytes: int = 104857600`, `quota_bytes: int = 21474836480`, `chunk_bytes: int = 8388608`, `expiry_days: int = 30`, `web_dist: Path | None`. `Settings.from_env(environ: Mapping[str,str]) -> Settings` reads `DROP_ENV`, `DROP_DATA_DIR`, `DROP_PUBLIC_ORIGIN`, `DROP_ACCESS_TEAM_DOMAIN`, `DROP_ACCESS_AUD`, `DROP_OWNER_EMAILS` (comma-separated, lower-cased), `DROP_AUTH_MODE`, `DROP_WEB_DIST`.
  - `drop.server.app_web.build_web_app(settings: Settings) -> FastAPI`.
  - pytest fixtures in `tests/conftest.py`: `settings` (env `test`, `auth_mode="dev"`, `data_dir=tmp_path`, `public_origin="https://drop.test"`, `owner_emails={"owner@example.com"}`), `app`, `client` (Starlette `TestClient`, entered as a context manager so the app lifespan runs, default headers `Origin: https://drop.test`).

- [ ] **Step 1: Initialise the repository**

```bash
cd /home/robert/drop && git init -b main && git add docs && git commit -m "docs: spec, development plan and research"
```

- [ ] **Step 2: Write the failing tests** in `tests/test_health.py`

```python
def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"ok": True}

def test_ids_are_strictly_increasing():
    from drop.common.ids import new_id
    ids = [new_id() for _ in range(5000)]
    assert ids == sorted(ids) and len(set(ids)) == 5000 and all(len(i) == 26 for i in ids)

def test_prod_refuses_dev_auth():
    import pytest
    from drop.server.config import Settings
    with pytest.raises(ValueError, match="DROP_AUTH_MODE"):
        Settings.from_env({"DROP_ENV": "prod", "DROP_AUTH_MODE": "dev",
                           "DROP_DATA_DIR": "/tmp/x", "DROP_PUBLIC_ORIGIN": "https://d"})

def test_prod_requires_access_settings():
    import pytest
    from drop.server.config import Settings
    with pytest.raises(ValueError, match="DROP_ACCESS_AUD"):
        Settings.from_env({"DROP_ENV": "prod", "DROP_AUTH_MODE": "access",
                           "DROP_DATA_DIR": "/tmp/x", "DROP_PUBLIC_ORIGIN": "https://d",
                           "DROP_ACCESS_TEAM_DOMAIN": "t.cloudflareaccess.com",
                           "DROP_OWNER_EMAILS": "a@b.c"})
```

- [ ] **Step 3: Run** `uv run pytest tests/test_health.py -v` — expect FAIL (import error).

- [ ] **Step 4: Implement.** `pyproject.toml` with dependencies `fastapi>=0.115`, `uvicorn[standard]>=0.30`, `pyjwt[crypto]>=2.9`; dev group `pytest>=8`, `httpx>=0.27`, `ruff`. `Settings.from_env` defaults `DROP_ENV` to `dev` and `DROP_AUTH_MODE` to `access`; in `prod` it raises `ValueError` naming the variable when `auth_mode != "access"` or any of the three Access settings is empty. `build_web_app` registers `GET /healthz`. `main.py` runs uvicorn on `0.0.0.0:8760` with one worker.

- [ ] **Step 5: Run** `uv run pytest -v && uv run ruff check .` — expect PASS.

- [ ] **Step 6: Add CI.** `.github/workflows/ci.yml`: job `python` on a matrix of `ubuntu-latest` and `windows-latest` running `uv sync` then `uv run ruff check .` and `uv run pytest`.

- [ ] **Step 7: Commit** — `git commit -m "chore: project skeleton, settings, health check, CI"`

---

### Task 2: Database and schema

**Files:**
- Create: `drop/server/db.py`, `drop/server/migrations/0001_init.sql`, `tests/test_db.py`
- Modify: `tests/conftest.py` (add `conn` fixture), `drop/server/app_web.py` (lifespan)

**Interfaces:**
- Produces:
  - `db.connect(path: Path) -> sqlite3.Connection` (row factory `sqlite3.Row`, pragmas from Global Constraints, `isolation_level=None`).
  - `db.migrate(conn) -> int` applies `migrations/NNNN_*.sql` in order inside a transaction each, records them in `schema_version(version INTEGER PRIMARY KEY, applied_at TEXT)`, returns the current version.
  - `db.tx(conn)` context manager: `BEGIN IMMEDIATE` … `COMMIT`, `ROLLBACK` on exception.
  - `db.get_conn` FastAPI dependency yielding a per-request connection to `settings.data_dir/"drop.db"`.
  - `build_web_app`'s lifespan creates the data directory and runs `migrate` once at startup.
  - Fixture `conn`: a migrated connection on `tmp_path/"drop.db"`, the same file the `app` fixture uses.
  - Schema (exact; later tasks and milestones rely on these names):

```sql
CREATE TABLE devices (
  id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, aliases TEXT NOT NULL DEFAULT '[]',
  kind TEXT NOT NULL CHECK (kind IN ('machine','browser','phone','connector','shortcut')),
  platform TEXT NOT NULL DEFAULT '', token_hash TEXT,
  created_at TEXT NOT NULL, last_seen_at TEXT, revoked_at TEXT);
CREATE TABLE blobs (sha256 TEXT PRIMARY KEY, size INTEGER NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE uploads (
  id TEXT PRIMARY KEY, device_id TEXT REFERENCES devices(id), size INTEGER NOT NULL,
  received INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE items (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('text','link','file','files','dir')),
  title TEXT NOT NULL DEFAULT '', body_text TEXT,
  sender_device_id TEXT REFERENCES devices(id), target_device_id TEXT REFERENCES devices(id),
  origin TEXT NOT NULL CHECK (origin IN ('web','share','cli','connector','shortcut')),
  total_bytes INTEGER NOT NULL DEFAULT 0, file_count INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, expires_at TEXT, pinned_at TEXT, deleted_at TEXT);
CREATE INDEX items_live ON items(deleted_at, id);
CREATE INDEX items_expiry ON items(expires_at) WHERE deleted_at IS NULL;
CREATE TABLE item_entries (
  item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE, idx INTEGER NOT NULL,
  rel_path TEXT NOT NULL, type TEXT NOT NULL CHECK (type IN ('file','dir')),
  blob_sha256 TEXT REFERENCES blobs(sha256), thumb_sha256 TEXT REFERENCES blobs(sha256),
  size INTEGER NOT NULL DEFAULT 0, mime TEXT NOT NULL DEFAULT 'application/octet-stream',
  mode_exec INTEGER NOT NULL DEFAULT 0, mtime TEXT,
  PRIMARY KEY (item_id, idx));
CREATE INDEX entries_blob ON item_entries(blob_sha256);
CREATE INDEX entries_thumb ON item_entries(thumb_sha256);
CREATE TABLE events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, type TEXT NOT NULL,
  item_id TEXT, device_id TEXT, actor TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '{}');
```

- [ ] **Step 1: Write the failing tests** in `tests/test_db.py`

```python
def test_migrate_is_idempotent(tmp_path):
    from drop.server import db
    c = db.connect(tmp_path / "d.db")
    assert db.migrate(c) == 1
    assert db.migrate(c) == 1
    names = {r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"devices","blobs","uploads","items","item_entries","events","schema_version"} <= names

def test_pragmas(conn):
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1

def test_tx_rolls_back(conn):
    import pytest
    from drop.server import db
    with pytest.raises(RuntimeError):
        with db.tx(conn):
            conn.execute("INSERT INTO blobs VALUES ('a', 1, 'x')")
            raise RuntimeError
    assert conn.execute("SELECT count(*) FROM blobs").fetchone()[0] == 0
```

- [ ] **Step 2: Run** `uv run pytest tests/test_db.py -v` — expect FAIL.
- [ ] **Step 3: Implement** `db.py` and the migration file. Migrations are loaded with `importlib.resources` so they ship in the wheel.
- [ ] **Step 4: Run** `uv run pytest tests/test_db.py -v` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat: sqlite layer and initial schema"`

---

### Task 3: Path rules

**Files:**
- Create: `drop/common/paths.py`, `tests/test_paths.py`

**Interfaces:**
- Produces:
  - `class PathError(ValueError)` with attribute `code: str`.
  - `normalize_rel_path(raw: str) -> str` returns the NFC-normalised path or raises `PathError`. Codes: `empty`, `absolute`, `backslash`, `dotdot`, `empty_segment`, `control_char`, `bidi_override`, `segment_too_long` (>255 UTF-8 bytes), `too_deep` (>32 segments), `drive_letter`.
  - `validate_manifest(paths: list[str]) -> list[str]` normalises each, raises `PathError("duplicate")` on exact duplicates after normalisation, `PathError("file_is_dir")` when one path is a prefix directory of another file path, and `PathError("too_many")` above 10 000 entries.
  - `content_disposition(filename: str, inline: bool) -> str` — RFC 6266 value with an ASCII fallback `filename="…"` (non-ASCII, quotes, backslashes and control characters replaced by `_`) and `filename*=UTF-8''…` percent-encoded; filename truncated to 200 characters keeping the extension.

Windows-specific name rules (reserved names, trailing dots, case collisions) are **not** rejected here: the server stores what Linux can hold and the receiving agent sanitises in M2.

- [ ] **Step 1: Write the failing tests** in `tests/test_paths.py`

```python
import pytest
from drop.common.paths import PathError, normalize_rel_path, validate_manifest, content_disposition

@pytest.mark.parametrize("raw,code", [
    ("", "empty"), ("/etc/passwd", "absolute"), ("a\\b", "backslash"),
    ("a/../b", "dotdot"), ("..", "dotdot"), ("a//b", "empty_segment"), ("a/", "empty_segment"),
    ("a\x00b", "control_char"), ("a\nb", "control_char"), ("ab\u202ecod.exe", "bidi_override"),
    ("C:/x", "drive_letter"), ("x" * 256, "segment_too_long"), ("/".join(["a"] * 33), "too_deep"),
])
def test_rejects(raw, code):
    with pytest.raises(PathError) as e:
        normalize_rel_path(raw)
    assert e.value.code == code

def test_nfc():
    assert normalize_rel_path("re\u0301sume\u0301.pdf") == "r\u00e9sum\u00e9.pdf"

def test_accepts_dots_and_spaces():
    assert normalize_rel_path("a/.env") == "a/.env"
    assert normalize_rel_path("my file (1).txt") == "my file (1).txt"

def test_manifest_duplicate_after_normalisation():
    with pytest.raises(PathError) as e:
        validate_manifest(["re\u0301.txt", "r\u00e9.txt"])
    assert e.value.code == "duplicate"

def test_manifest_file_is_dir():
    with pytest.raises(PathError) as e:
        validate_manifest(["a", "a/b.txt"])
    assert e.value.code == "file_is_dir"

def test_content_disposition_hostile():
    v = content_disposition('r\u00e9s"um\u00e9\r\n.pdf', inline=False)
    assert v.startswith('attachment; filename="')
    assert "\r" not in v and "\n" not in v and v.count('"') == 2
    assert "filename*=UTF-8''r%C3%A9s" in v

def test_content_disposition_long():
    v = content_disposition("a" * 300 + ".pdf", inline=True)
    assert v.startswith("inline; ") and ".pdf" in v and len(v) < 700
```

- [ ] **Step 2: Run** `uv run pytest tests/test_paths.py -v` — expect FAIL.
- [ ] **Step 3: Implement** `drop/common/paths.py`. Control characters are code points below U+0020 and U+007F; bidi overrides are U+202A–U+202E and U+2066–U+2069.
- [ ] **Step 4: Run** `uv run pytest tests/test_paths.py -v` — expect PASS on both CI platforms.
- [ ] **Step 5: Commit** — `git commit -m "feat: relative-path rules and content-disposition"`

---

### Task 4: Access authentication and request guards

**Files:**
- Create: `drop/server/access.py`, `drop/server/guards.py`, `tests/test_access.py`, `tests/test_guards.py`
- Modify: `drop/server/app_web.py`, `tests/conftest.py`

**Interfaces:**
- Produces:
  - `access.AccessVerifier(team_domain: str, aud: str, owner_emails: frozenset[str], fetch_jwks: Callable[[], dict] | None = None)` with `verify(token: str) -> str` returning the lower-cased email, raising `access.AuthError(code)`; codes `missing`, `invalid`, `expired`, `wrong_audience`, `wrong_issuer`, `not_owner`. Algorithm RS256 only; issuer must equal `https://<team_domain>`; JWKS from `https://<team_domain>/cdn-cgi/access/certs`, cached one hour, refetched once on an unknown `kid`.
  - `access.Identity` dataclass: `email: str`, `device_id: str | None`.
  - `access.require_owner` FastAPI dependency returning `Identity`. In `auth_mode="access"` it verifies header `Cf-Access-Jwt-Assertion` and responds 401 `{"error":{"code":"signed_out",…}}` on any `AuthError`. In `auth_mode="dev"` it returns the first owner email without checking. `device_id` comes from header `X-Drop-Device` when that id exists in `devices` and is not revoked, else `None`.
  - `guards.MutationGuard` (pure ASGI): for methods other than GET/HEAD/OPTIONS on `/api/`, require `Origin == settings.public_origin` (else 403 `bad_origin`), require `Sec-Fetch-Site` to be `same-origin` when the header is present (else 403 `cross_site`), and, for POST, PUT and PATCH, require `Content-Type` starting `application/json`, or `application/octet-stream` when the path matches `/api/v1/uploads/<id>` with method PUT (else 415 `bad_content_type`). DELETE carries no body and is exempt from the content-type rule. The guard runs before routing, so it answers even for paths no route handles yet.
  - `guards.ResponseHeaders` (pure ASGI): adds `Cache-Control: private, no-store` to `/api/` responses; adds to non-API responses `Content-Security-Policy: default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`.
  - `GET /api/v1/me` → `{"email", "device": {id,name,kind}|null, "server": {"chunk_bytes","max_item_bytes","quota_bytes","used_bytes","expiry_days"}}`.
  - `/healthz` is the only route exempt from `require_owner`.
  - Fixture `access_keys` (an RSA key pair, a JWKS dict and `make_token(**claims)`) and fixture `access_client` (an app in `auth_mode="access"` wired to that JWKS).

- [ ] **Step 1: Write the failing tests**

`tests/test_access.py` — one test per row, each asserting `GET /api/v1/me` status with `access_client`:

```python
import time, pytest
GOOD = dict(aud="AUD", iss="https://team.cloudflareaccess.com", email="Owner@Example.com")

def test_valid_token(access_client, access_keys):
    r = access_client.get("/api/v1/me", headers={"Cf-Access-Jwt-Assertion": access_keys.make_token(**GOOD)})
    assert r.status_code == 200 and r.json()["email"] == "owner@example.com"

@pytest.mark.parametrize("claims", [
    {**GOOD, "aud": "OTHER"}, {**GOOD, "iss": "https://evil.cloudflareaccess.com"},
    {**GOOD, "email": "someone@else.com"}, {**GOOD, "exp": int(time.time()) - 10},
])
def test_rejected_claims(access_client, access_keys, claims):
    r = access_client.get("/api/v1/me", headers={"Cf-Access-Jwt-Assertion": access_keys.make_token(**claims)})
    assert r.status_code == 401 and r.json()["error"]["code"] == "signed_out"

def test_missing_header(access_client):
    assert access_client.get("/api/v1/me").status_code == 401

def test_wrong_key(access_client, access_keys):
    assert access_client.get("/api/v1/me", headers={
        "Cf-Access-Jwt-Assertion": access_keys.make_token(**GOOD, sign_with_other_key=True)}).status_code == 401

def test_alg_none_rejected(access_client, access_keys):
    assert access_client.get("/api/v1/me", headers={
        "Cf-Access-Jwt-Assertion": access_keys.make_token(**GOOD, alg="none")}).status_code == 401

def test_healthz_needs_no_token(access_client):
    assert access_client.get("/healthz").status_code == 200
```

`tests/test_guards.py`:

```python
def test_post_without_origin_refused(client):
    r = client.post("/api/v1/devices", json={"name": "x", "kind": "browser"}, headers={"Origin": ""})
    assert r.status_code == 403 and r.json()["error"]["code"] == "bad_origin"

def test_post_cross_site_refused(client):
    r = client.post("/api/v1/devices", json={"name": "x", "kind": "browser"},
                    headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "cross_site"

def test_form_post_refused(client):
    r = client.post("/api/v1/devices", data={"name": "x"})
    assert r.status_code == 415

def test_api_responses_are_no_store(client):
    assert client.get("/api/v1/me").headers["cache-control"] == "private, no-store"
```

- [ ] **Step 2: Run** `uv run pytest tests/test_access.py tests/test_guards.py -v` — expect FAIL.
- [ ] **Step 3: Implement** `access.py` with PyJWT (`jwt.decode(..., algorithms=["RS256"], audience=aud, issuer=...)`, key chosen by `kid`), `guards.py`, and wire both plus `/api/v1/me` into `build_web_app`. `used_bytes` is `0` until Task 5 supplies it.
- [ ] **Step 4: Run** the two test modules — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat: origin-side Access JWT check and mutation guards"`

---

### Task 5: Devices, blob store and chunked uploads

**Files:**
- Create: `drop/server/blobs.py`, `drop/server/uploads.py`, `drop/server/devices.py`, `tests/test_blobs.py`, `tests/test_uploads.py`, `tests/test_devices.py`
- Modify: `drop/server/app_web.py`, `tests/conftest.py`

**Interfaces:**
- Consumes: `db.tx`, `require_owner`, `Settings`.
- Produces:
  - `BlobStore(root: Path)`: `path(sha256) -> Path` (`root/ab/cd/<sha256>`), `exists(sha256) -> bool`, `tmp_path(upload_id) -> Path` (`root/tmp/<id>`), `commit(tmp: Path, sha256: str) -> None` (fsync, `os.replace` into place; if the blob exists, delete the temp file), `delete(sha256) -> None`, `open(sha256) -> BinaryIO`.
  - `uploads.used_bytes(conn) -> int` = `SUM(blobs.size) + SUM(uploads.received)`.
  - Routes:
    - `POST /api/v1/devices {name, kind: "browser"|"phone", platform}` → 201 `{id,name,kind}`; 409 `name_taken`. `GET /api/v1/devices` → `{"devices":[…]}`. `PATCH /api/v1/devices/{id} {name}`.
    - `POST /api/v1/uploads {size}` → 201 `{"id","chunk_bytes","received":0}`; 413 `item_too_large` when `size > max_item_bytes`; 507 `quota_exceeded` when `used_bytes + size > quota_bytes`.
    - `GET /api/v1/uploads/{id}` → `{"id","size","received"}`; 404 `not_found`.
    - `PUT /api/v1/uploads/{id}?offset=N`, raw body → `{"received"}`. If `offset + len(body) <= received` it is a replay: return 200 with the current `received` and write nothing. If `offset > received` → 409 `offset_gap` with `{"received"}` in the error. If the write would exceed `size` → 413 `too_many_bytes`. A partial overlap writes only the new tail.
    - `POST /api/v1/uploads/{id}/finish {sha256}` → 200 `{"sha256","size"}`; 409 `incomplete` when `received != size`; 422 `hash_mismatch` (temp file and row deleted) when the computed hash differs. Inserts the `blobs` row if absent and deletes the `uploads` row.
    - `POST /api/v1/blobs/check {"sha256":[…]}` → `{"present":[…]}` (at most 10 000 hashes).
  - Fixtures: `blobs` (a `BlobStore` on the app's data directory), `device` (a registered browser device row), `dclient` (like `client`, plus header `X-Drop-Device: <device id>`), `small_quota_client` (an app with `quota_bytes=10`), and `upload_bytes(client, data: bytes) -> str`, a helper that uploads in one chunk and returns the blob sha256.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_uploads.py
import hashlib

def _finish(client, uid, data):
    return client.post(f"/api/v1/uploads/{uid}/finish", json={"sha256": hashlib.sha256(data).hexdigest()})

def _put(client, uid, offset, body):
    return client.put(f"/api/v1/uploads/{uid}?offset={offset}", content=body,
                      headers={"Content-Type": "application/octet-stream"})

def test_two_chunks_then_finish(client, settings):
    data = b"a" * 10 + b"b" * 7
    uid = client.post("/api/v1/uploads", json={"size": len(data)}).json()["id"]
    assert _put(client, uid, 0, data[:10]).json() == {"received": 10}
    assert _put(client, uid, 10, data[10:]).json() == {"received": 17}
    r = _finish(client, uid, data)
    assert r.status_code == 200 and r.json()["size"] == 17
    assert client.get(f"/api/v1/uploads/{uid}").status_code == 404

def test_replayed_chunk_is_idempotent(client):
    data = b"x" * 20
    uid = client.post("/api/v1/uploads", json={"size": 20}).json()["id"]
    _put(client, uid, 0, data[:10])
    assert _put(client, uid, 0, data[:10]).json() == {"received": 10}   # replay
    assert _put(client, uid, 5, data[5:15]).json() == {"received": 15}  # overlap writes tail only
    _put(client, uid, 15, data[15:])
    assert _finish(client, uid, data).status_code == 200

def test_offset_gap(client):
    uid = client.post("/api/v1/uploads", json={"size": 20}).json()["id"]
    r = _put(client, uid, 5, b"zzz")
    assert r.status_code == 409 and r.json()["error"]["code"] == "offset_gap"

def test_zero_byte_file(client):
    uid = client.post("/api/v1/uploads", json={"size": 0}).json()["id"]
    assert _finish(client, uid, b"").json()["sha256"] == hashlib.sha256(b"").hexdigest()

def test_hash_mismatch(client):
    uid = client.post("/api/v1/uploads", json={"size": 3}).json()["id"]
    _put(client, uid, 0, b"abc")
    r = client.post(f"/api/v1/uploads/{uid}/finish", json={"sha256": "0" * 64})
    assert r.status_code == 422 and r.json()["error"]["code"] == "hash_mismatch"

def test_too_large(client, settings):
    r = client.post("/api/v1/uploads", json={"size": settings.max_item_bytes + 1})
    assert r.status_code == 413 and r.json()["error"]["code"] == "item_too_large"

def test_quota(small_quota_client):
    r = small_quota_client.post("/api/v1/uploads", json={"size": 11})
    assert r.status_code == 507 and r.json()["error"]["code"] == "quota_exceeded"

def test_same_content_twice_stores_one_blob(client, conn, upload_bytes):
    a = upload_bytes(client, b"same"); b = upload_bytes(client, b"same")
    assert a == b and conn.execute("SELECT count(*) FROM blobs").fetchone()[0] == 1

def test_blob_check(client, upload_bytes):
    h = upload_bytes(client, b"hello")
    assert client.post("/api/v1/blobs/check", json={"sha256": [h, "f" * 64]}).json() == {"present": [h]}
```

`tests/test_blobs.py`: `commit` moves the temp file to `root/ab/cd/<sha>`; committing an existing hash removes the temp file and keeps the original; `delete` removes the file. `tests/test_devices.py`: create returns 201; duplicate name returns 409 `name_taken`; `GET /api/v1/me` with `X-Drop-Device` set to the new id returns that device.

- [ ] **Step 2: Run** `uv run pytest tests/test_uploads.py tests/test_blobs.py tests/test_devices.py -v` — expect FAIL.
- [ ] **Step 3: Implement.** Chunk bodies are streamed to the temp file (`request.stream()`), never buffered whole. The hash at `finish` is computed by reading the temp file in 1 MiB blocks. Wire `used_bytes` into `/api/v1/me`.
- [ ] **Step 4: Run** the three modules — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat: devices, blob store and resumable chunked uploads"`

---

### Task 6: Event log, SSE and the items API

**Files:**
- Create: `drop/server/events.py`, `drop/server/items.py`, `drop/server/routes_items.py`, `tests/test_events.py`, `tests/test_items.py`
- Modify: `drop/server/app_web.py`

**Interfaces:**
- Consumes: `validate_manifest`, `BlobStore.exists`, `db.tx`, `Identity`.
- Produces:
  - `events.Broker` — one per process, held in `app.state`: `notify() -> None` (safe to call from any thread) and `async wait(timeout: float) -> bool` (true when notified, false on timeout).
  - `EventLog(conn, broker: Broker | None = None)`: `append(type: str, *, item_id=None, device_id=None, actor="", detail: dict | None = None) -> int` (inserts, then calls `broker.notify()`), `since(seq: int, limit=500) -> list[dict]`. Event types in M0: `item.created`, `item.updated`, `item.deleted`, `item.expired`.
  - `async events.sse_frames(log: EventLog, since: int, ping_s: float = 20) -> AsyncIterator[str]` — yields one frame per event after `since`, formatted `id: <seq>\nevent: <type>\ndata: {"seq","type","item_id","at"}\n\n`, and yields `: ping\n\n` whenever `ping_s` passes with nothing new.
  - `GET /api/v1/events` — `text/event-stream` built on `sse_frames` with its own connection, starting after `Last-Event-ID` (or `?since=`, default: the current highest sequence). Headers `Cache-Control: no-cache`, `X-Accel-Buffering: no`. The route itself is exercised by the end-to-end test in Task 11, because the in-process test client cannot read an endless stream.
  - Fixture `events`: an `EventLog` on the `conn` fixture.
  - `items.create_item(conn, events, blobs, settings, identity, payload: dict) -> dict`, `get_item`, `list_items(conn, before: str | None, limit: int) -> tuple[list[dict], str | None]`, `set_pinned(conn, events, settings, item_id, pinned: bool, now) -> dict`, `delete_item`.
  - Routes:
    - `POST /api/v1/items` body `{"kind": "text"|"file"|"files"|"dir", "text"?, "title"?, "entries"?: [{"path","sha256","size","mime"?,"mode_exec"?,"mtime"?,"thumb_sha256"?}], "empty_dirs"?: [path], "pin"?: bool}` → 201 item.
      - 428 `device_required` when the identity has no device.
      - `text`: 1–1 048 576 characters after stripping, else 422 `bad_text`. Stored as kind `link` when the stripped text is a single `http://` or `https://` URL with no whitespace.
      - `file`: exactly one entry whose path has no `/`. `files`: two or more entries, none with `/`. `dir`: one or more entries or empty dirs, all sharing one first path segment, which becomes the default title. Otherwise 422 `bad_entries`.
      - Paths go through `validate_manifest` (entries and empty dirs together); a `PathError` → 422 `bad_path` with the path code in the message.
      - Every `sha256` and `thumb_sha256` must exist in `blobs` with the stated size → else 422 `unknown_blob`.
      - Sum of entry sizes above `max_item_bytes` → 413 `item_too_large`.
      - `origin` is `web`; `expires_at = created_at + expiry_days`, or `NULL` with `pinned_at` set when `pin` is true.
    - `GET /api/v1/items?before=<id>&limit=<1..100, default 50>` → `{"items":[…newest first…], "next_before": id|null}`; excludes soft-deleted items.
    - `GET /api/v1/items/{id}` → item; 404 for missing or soft-deleted.
    - `PUT /api/v1/items/{id}/pin` sets `pinned_at`, `expires_at = NULL`. `DELETE /api/v1/items/{id}/pin` clears `pinned_at` and sets `expires_at = max(created_at + 30 days, now + 7 days)`.
    - `DELETE /api/v1/items/{id}` → 204; sets `deleted_at`.
  - Item JSON: `{"id","kind","title","text","sender":{"id","name","kind"}|null,"target_device":null,"origin","total_bytes","file_count","created_at","expires_at","pinned","entries":[{"idx","path","type","size","mime","has_thumb"}],"deliveries":[]}`. `entries` is omitted from list responses when an item has more than 50 and replaced by `"entries_truncated": true`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_items.py
def test_text_item(dclient):
    r = dclient.post("/api/v1/items", json={"kind": "text", "text": "  hello  "})
    assert r.status_code == 201
    it = r.json()
    assert it["kind"] == "text" and it["text"] == "hello" and it["pinned"] is False
    assert it["expires_at"] is not None and it["sender"]["name"]

def test_single_url_becomes_link(dclient):
    assert dclient.post("/api/v1/items", json={"kind": "text", "text": "https://example.com/a?b=1"}).json()["kind"] == "link"
    assert dclient.post("/api/v1/items", json={"kind": "text", "text": "see https://example.com"}).json()["kind"] == "text"

def test_device_required(client):
    r = client.post("/api/v1/items", json={"kind": "text", "text": "x"})
    assert r.status_code == 428 and r.json()["error"]["code"] == "device_required"

def test_file_item(dclient, upload_bytes):
    h = upload_bytes(dclient, b"pdfbytes")
    it = dclient.post("/api/v1/items", json={"kind": "file",
        "entries": [{"path": "a.pdf", "sha256": h, "size": 8, "mime": "application/pdf"}]}).json()
    assert it["total_bytes"] == 8 and it["file_count"] == 1 and it["entries"][0]["path"] == "a.pdf"

def test_dir_with_empty_folder_and_zero_byte_file(dclient, upload_bytes):
    h0 = upload_bytes(dclient, b"")
    r = dclient.post("/api/v1/items", json={"kind": "dir",
        "entries": [{"path": "proj/empty.txt", "sha256": h0, "size": 0}],
        "empty_dirs": ["proj/logs"]})
    assert r.status_code == 201
    it = r.json()
    assert it["title"] == "proj" and it["file_count"] == 1
    assert {(e["path"], e["type"]) for e in it["entries"]} == {("proj/empty.txt", "file"), ("proj/logs", "dir")}

def test_unknown_blob(dclient):
    r = dclient.post("/api/v1/items", json={"kind": "file", "entries": [{"path": "a", "sha256": "0"*64, "size": 1}]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_blob"

def test_traversal_rejected(dclient, upload_bytes):
    h = upload_bytes(dclient, b"x")
    r = dclient.post("/api/v1/items", json={"kind": "dir", "entries": [{"path": "p/../../x", "sha256": h, "size": 1}]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_path"

def test_list_newest_first_and_paged(dclient):
    ids = [dclient.post("/api/v1/items", json={"kind": "text", "text": str(i)}).json()["id"] for i in range(3)]
    page = dclient.get("/api/v1/items?limit=2").json()
    assert [i["id"] for i in page["items"]] == ids[::-1][:2] and page["next_before"] == ids[1]
    assert [i["id"] for i in dclient.get(f"/api/v1/items?before={ids[1]}").json()["items"]] == [ids[0]]

def test_pin_and_unpin(dclient):
    i = dclient.post("/api/v1/items", json={"kind": "text", "text": "x"}).json()
    p = dclient.put(f"/api/v1/items/{i['id']}/pin", json={}).json()
    assert p["pinned"] is True and p["expires_at"] is None
    u = dclient.delete(f"/api/v1/items/{i['id']}/pin").json()
    assert u["pinned"] is False and u["expires_at"] == i["expires_at"]   # original is later than now+7d

def test_delete_hides(dclient):
    i = dclient.post("/api/v1/items", json={"kind": "text", "text": "x"}).json()
    assert dclient.delete(f"/api/v1/items/{i['id']}").status_code == 204
    assert dclient.get(f"/api/v1/items/{i['id']}").status_code == 404
    assert dclient.get("/api/v1/items").json()["items"] == []
```

```python
# tests/test_events.py
def test_append_and_since(conn):
    from drop.server.events import EventLog
    log = EventLog(conn)
    a = log.append("item.created", item_id="I1"); b = log.append("item.deleted", item_id="I1")
    assert b == a + 1 and [e["type"] for e in log.since(a)] == ["item.deleted"]

def test_item_create_emits_event(dclient, conn):
    dclient.post("/api/v1/items", json={"kind": "text", "text": "x"})
    assert conn.execute("SELECT type FROM events").fetchone()[0] == "item.created"

def test_sse_frames_replay_then_ping(conn):
    import asyncio
    from drop.server.events import EventLog, sse_frames
    log = EventLog(conn)
    log.append("item.created", item_id="A"); log.append("item.created", item_id="B")
    async def take(n):
        out = []
        async for frame in sse_frames(log, since=1, ping_s=0.01):
            out.append(frame)
            if len(out) == n:
                break
        return out
    frames = asyncio.run(take(2))
    assert frames[0].startswith("id: 2\nevent: item.created\ndata: ")
    assert frames[1] == ": ping\n\n"
```

- [ ] **Step 2: Run** `uv run pytest tests/test_items.py tests/test_events.py -v` — expect FAIL.
- [ ] **Step 3: Implement.** The unpin rule lives in one function `items.unpinned_expiry(created_at, now, expiry_days) -> datetime` and is unit-tested directly with a created date 29 days ago (expect `now + 7 days`).
- [ ] **Step 4: Run** the two modules — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat: event log, SSE stream and items API"`

---

### Task 7: Downloads, thumbnails and zip

**Files:**
- Create: `drop/server/downloads.py`, `tests/test_downloads.py`
- Modify: `drop/server/app_web.py`

**Interfaces:**
- Consumes: `get_item`, `BlobStore.open`, `content_disposition`.
- Produces:
  - `INLINE_TYPES = {"image/png","image/jpeg","image/gif","image/webp","image/avif","audio/mpeg","audio/mp4","audio/ogg","audio/wav","video/mp4","video/webm"}`.
  - `GET /api/v1/items/{id}/files/{idx}` — streams the blob. Supports a single `Range: bytes=a-b` (206 with `Content-Range`; unsatisfiable → 416). `Content-Type` is the stored MIME type when it is in `INLINE_TYPES` (disposition `inline`), otherwise `application/octet-stream` (disposition `attachment`). `?download=1` forces `attachment`. Always sends `X-Content-Type-Options: nosniff`, `Content-Security-Policy: sandbox; default-src 'none'`, `Cross-Origin-Resource-Policy: same-origin`, `Accept-Ranges: bytes`. 404 for a `dir` entry, a missing index, or a deleted item.
  - `GET /api/v1/items/{id}/files/{idx}/thumb` — the thumbnail blob as `image/webp`, same headers; 404 when there is none.
  - `GET /api/v1/items/{id}/zip` — `application/zip`, `attachment` named `<title>.zip`, streamed with stdlib `zipfile` in `ZIP_STORED` mode writing to an unseekable buffer (no third-party zip library, nothing built on disk). Includes empty directories as entries ending in `/`. Only for kinds `files` and `dir`; otherwise 404.

- [ ] **Step 1: Write the failing tests** in `tests/test_downloads.py`

```python
import io, zipfile

def _file_item(dclient, upload_bytes, name, data, mime):
    h = upload_bytes(dclient, data)
    return dclient.post("/api/v1/items", json={"kind": "file",
        "entries": [{"path": name, "sha256": h, "size": len(data), "mime": mime}]}).json()

def test_png_inline_with_safety_headers(dclient, upload_bytes):
    it = _file_item(dclient, upload_bytes, "a.png", b"\x89PNG....", "image/png")
    r = dclient.get(f"/api/v1/items/{it['id']}/files/0")
    assert r.content == b"\x89PNG...." and r.headers["content-type"] == "image/png"
    assert r.headers["content-disposition"].startswith("inline")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-security-policy"] == "sandbox; default-src 'none'"

def test_svg_and_html_are_attachments(dclient, upload_bytes):
    for name, mime in (("x.svg", "image/svg+xml"), ("x.html", "text/html"), ("x.pdf", "application/pdf")):
        it = _file_item(dclient, upload_bytes, name, b"<svg onload=alert(1)>", mime)
        r = dclient.get(f"/api/v1/items/{it['id']}/files/0")
        assert r.headers["content-type"] == "application/octet-stream"
        assert r.headers["content-disposition"].startswith("attachment")

def test_range(dclient, upload_bytes):
    it = _file_item(dclient, upload_bytes, "v.mp4", b"0123456789", "video/mp4")
    r = dclient.get(f"/api/v1/items/{it['id']}/files/0", headers={"Range": "bytes=2-5"})
    assert r.status_code == 206 and r.content == b"2345" and r.headers["content-range"] == "bytes 2-5/10"
    assert dclient.get(f"/api/v1/items/{it['id']}/files/0", headers={"Range": "bytes=50-"}).status_code == 416

def test_hostile_filename_header(dclient, upload_bytes):
    it = _file_item(dclient, upload_bytes, 'r\u00e9s"um\u00e9.pdf', b"x", "application/pdf")
    cd = dclient.get(f"/api/v1/items/{it['id']}/files/0").headers["content-disposition"]
    assert cd.count('"') == 2 and "filename*=UTF-8''" in cd

def test_zip_keeps_tree_empty_dirs_and_zero_byte_files(dclient, upload_bytes):
    h1 = upload_bytes(dclient, b"one"); h0 = upload_bytes(dclient, b"")
    it = dclient.post("/api/v1/items", json={"kind": "dir", "entries": [
        {"path": "p/a/one.txt", "sha256": h1, "size": 3}, {"path": "p/zero.bin", "sha256": h0, "size": 0}],
        "empty_dirs": ["p/logs"]}).json()
    z = zipfile.ZipFile(io.BytesIO(dclient.get(f"/api/v1/items/{it['id']}/zip").content))
    assert set(z.namelist()) == {"p/a/one.txt", "p/zero.bin", "p/logs/"}
    assert z.read("p/a/one.txt") == b"one" and z.read("p/zero.bin") == b""

def test_zip_with_unicode_names(dclient, upload_bytes):
    ha = upload_bytes(dclient, b"a"); hb = upload_bytes(dclient, b"b")
    it = dclient.post("/api/v1/items", json={"kind": "files", "entries": [
        {"path": "r\u00e9sum\u00e9 (1).txt", "sha256": ha, "size": 1}, {"path": "\u65e5\u672c.txt", "sha256": hb, "size": 1}]}).json()
    r = dclient.get(f"/api/v1/items/{it['id']}/zip")
    assert set(zipfile.ZipFile(io.BytesIO(r.content)).namelist()) == {"r\u00e9sum\u00e9 (1).txt", "\u65e5\u672c.txt"}
    assert r.headers["content-disposition"].startswith("attachment")

def test_deleted_item_not_downloadable(dclient, upload_bytes):
    it = _file_item(dclient, upload_bytes, "a.txt", b"x", "text/plain")
    dclient.delete(f"/api/v1/items/{it['id']}")
    assert dclient.get(f"/api/v1/items/{it['id']}/files/0").status_code == 404
```

- [ ] **Step 2: Run** `uv run pytest tests/test_downloads.py -v` — expect FAIL.
- [ ] **Step 3: Implement** `downloads.py`.
- [ ] **Step 4: Run** — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat: safe file downloads, thumbnails and streamed zip"`

---

### Task 8: Expiry sweeper, blob GC, snapshot, readiness

**Files:**
- Create: `drop/server/sweeper.py`, `tests/test_sweeper.py`
- Modify: `drop/server/app_web.py` (start the loop in the app lifespan except when `env == "test"`; add `/readyz`)

**Interfaces:**
- Consumes: `EventLog.append`, `BlobStore.delete`, `db.tx`.
- Produces:
  - `sweeper.sweep(conn, blobs, events, now: datetime) -> dict` returning `{"expired","purged","blobs_deleted","uploads_deleted","events_pruned"}`. In order: (1) set `deleted_at = now` on unpinned live items with `expires_at <= now`, appending `item.expired` for each; (2) delete rows of items whose `deleted_at <= now - 24 h`; (3) delete blobs referenced by no `item_entries` row (as `blob_sha256` or `thumb_sha256`) and created more than 1 hour ago, row then file; (4) delete uploads created more than 24 hours ago, with their temp files; (5) delete events older than 365 days.
  - `sweeper.snapshot(conn, data_dir: Path, now: datetime) -> Path` writes `data_dir/snapshots/YYYY-MM-DD/drop.db` using the SQLite backup API and hard-links (falling back to copying) every blob referenced by a pinned live item into `…/blobs/`, then removes all but the 14 newest snapshot directories. Idempotent within a day.
  - `async sweeper.run_forever(app_state, interval_s: int = 900)` calls `sweep` every 15 minutes and `snapshot` once per UTC day after 03:00; exceptions are logged and the loop continues.
  - `GET /readyz` → 200 `{"ok":true,"used_bytes","quota_bytes","last_sweep_at"}`, or 503 when the database is not writable or `used_bytes >= quota_bytes`. Exempt from `require_owner` like `/healthz`.

- [ ] **Step 1: Write the failing tests** in `tests/test_sweeper.py`. Use a helper `make_item(conn, *, created, expires, pinned=False, deleted=None, blob=None)` that inserts rows directly and a helper `put_blob(blobs, conn, data, created)`.

```python
from datetime import timedelta
from drop.common.timeutil import now_utc, to_iso
from drop.server.sweeper import sweep, snapshot
NOW = now_utc()

def test_expired_item_is_soft_deleted_then_purged(conn, blobs, events):
    i = make_item(conn, created=NOW - timedelta(days=31), expires=NOW - timedelta(days=1))
    assert sweep(conn, blobs, events, NOW)["expired"] == 1
    assert conn.execute("SELECT deleted_at FROM items WHERE id=?", (i,)).fetchone()[0] is not None
    assert conn.execute("SELECT type FROM events").fetchone()[0] == "item.expired"
    assert sweep(conn, blobs, events, NOW + timedelta(hours=25))["purged"] == 1
    assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 0

def test_pinned_item_survives(conn, blobs, events):
    make_item(conn, created=NOW - timedelta(days=400), expires=None, pinned=True)
    assert sweep(conn, blobs, events, NOW)["expired"] == 0

def test_shared_blob_survives_until_last_reference(conn, blobs, events):
    h = put_blob(blobs, conn, b"shared", created=NOW - timedelta(days=2))
    a = make_item(conn, created=NOW - timedelta(days=31), expires=NOW - timedelta(days=2),
                  deleted=NOW - timedelta(days=2), blob=h)
    make_item(conn, created=NOW, expires=NOW + timedelta(days=30), blob=h)
    r = sweep(conn, blobs, events, NOW)
    assert r["purged"] == 1 and r["blobs_deleted"] == 0 and blobs.exists(h)

def test_orphan_blob_deleted_after_grace(conn, blobs, events):
    young = put_blob(blobs, conn, b"young", created=NOW - timedelta(minutes=10))
    old = put_blob(blobs, conn, b"old", created=NOW - timedelta(hours=2))
    assert sweep(conn, blobs, events, NOW)["blobs_deleted"] == 1
    assert blobs.exists(young) and not blobs.exists(old)

def test_stale_upload_removed(conn, blobs, events):
    conn.execute("INSERT INTO uploads VALUES ('U1', NULL, 10, 4, ?)", (to_iso(NOW - timedelta(hours=25)),))
    blobs.tmp_path("U1").parent.mkdir(parents=True, exist_ok=True); blobs.tmp_path("U1").write_bytes(b"abcd")
    assert sweep(conn, blobs, events, NOW)["uploads_deleted"] == 1 and not blobs.tmp_path("U1").exists()

def test_snapshot_contains_db_and_pinned_blobs_only(conn, blobs, tmp_path):
    hp = put_blob(blobs, conn, b"pinned", created=NOW); hu = put_blob(blobs, conn, b"unpinned", created=NOW)
    make_item(conn, created=NOW, expires=None, pinned=True, blob=hp)
    make_item(conn, created=NOW, expires=NOW + timedelta(days=30), blob=hu)
    d = snapshot(conn, tmp_path, NOW)
    assert (d / "drop.db").stat().st_size > 0
    assert {p.name for p in (d / "blobs").rglob("*") if p.is_file()} == {hp}

def test_snapshot_keeps_14(conn, blobs, tmp_path):
    for n in range(16):
        snapshot(conn, tmp_path, NOW + timedelta(days=n))
    assert len(list((tmp_path / "snapshots").iterdir())) == 14
```

- [ ] **Step 2: Run** `uv run pytest tests/test_sweeper.py -v` — expect FAIL.
- [ ] **Step 3: Implement** `sweeper.py`; step (3) runs the reference check and the row delete in one transaction, then unlinks the file.
- [ ] **Step 4: Run** the full suite `uv run pytest` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat: expiry sweeper, blob GC, daily snapshot, readiness"`

---

### Task 9: Web app shell, API client, device naming, feed

**Files:**
- Create: `web/package.json`, `web/vite.config.ts`, `web/tsconfig.json`, `web/index.html`, `web/src/main.tsx`, `web/src/App.tsx`, `web/src/styles.css`, `web/src/api/types.ts`, `web/src/api/client.ts`, `web/src/api/events.ts`, `web/src/device/DeviceGate.tsx`, `web/src/feed/Feed.tsx`, `web/src/feed/ItemCard.tsx`, `web/src/lib/format.ts`, `web/src/api/client.test.ts`, `web/src/lib/format.test.ts`, `web/src/feed/ItemCard.test.tsx`
- Modify: `drop/server/app_web.py` (serve `settings.web_dist` at `/`, with `index.html` as the fallback for non-API, non-file paths), `.github/workflows/ci.yml` (job `web`: `pnpm -C web install --frozen-lockfile`, `pnpm -C web test`, `pnpm -C web build`)

**Interfaces:**
- Consumes: the JSON shapes produced by Tasks 4–7.
- Produces:
  - `types.ts`: `Item`, `Entry`, `Device`, `Me`, `ApiError` mirroring the server JSON exactly.
  - `client.ts`: `class SignedOutError extends Error`; `api<T>(path: string, init?: RequestInit): Promise<T>` — prefixes `/api/v1`, sets `redirect: "manual"`, `X-Requested-With: XMLHttpRequest`, `X-Drop-Device` from `localStorage["drop.device"]`, JSON-encodes object bodies; throws `SignedOutError` on status 401, 403 with code `signed_out`, or a response of type `opaqueredirect`; throws `ApiError` otherwise for non-2xx. `onSignedOut(cb)` registers a listener. `waitForSignIn(): Promise<void>` polls `GET /me` every 3 seconds and resolves on the first success.
  - `events.ts`: `subscribe(onEvent: (e: {seq:number,type:string,item_id:string|null}) => void): () => void` using `EventSource("/api/v1/events")`, tracking the last sequence and reconnecting with it as `?since=`.
  - `format.ts`: `formatBytes(n)`, `expiryLabel(expiresAt: string | null, now: Date): {text: string, urgent: boolean} | null` (`null` when pinned; `urgent` when under 3 days; text `expires in N d` or `expires today`), `dayLabel(iso, now)`.
  - `DeviceGate`: when `/me` returns `device: null`, shows a "Name this device" sheet prefilled from the user agent (`"iPhone – Safari"` style), posts `/devices`, stores the id in `localStorage["drop.device"]`; on 409 shows "That name is taken".
  - `Feed`: loads `/items`, renders newest at the bottom with day separators, loads older pages when scrolled to the top, and refetches the affected item on each SSE event. `ItemCard` renders per kind: text (wrapped, Copy), link (anchor with `rel="noopener noreferrer"`, only for http/https; Copy), image entries (thumbnail if `has_thumb`, else the file URL for `INLINE_TYPES` under 5 MB, else an icon), other files (name, size, Download via `?download=1`), `files`/`dir` (count, total size, collapsible tree, "Download .zip"). Footer: sender name, time, expiry badge, pin toggle, Delete (with `confirm`).
  - A signed-out banner at the top of `App` with a "Sign in again" button that opens `/` in a new tab (`window.open`), so the page and its in-progress uploads stay alive; the banner clears when `waitForSignIn()` resolves.
  - Exact copy and hooks the end-to-end test relies on: page `<title>Drop</title>`; the device sheet's input is labelled `Name this device` and its button reads `Continue`; each card has `data-testid="item-card"`; card controls have the accessible names `Pin`, `Unpin`, `Delete`, `Copy`, and the download link reads `Download`.
  - All user text is rendered as React text nodes; no `dangerouslySetInnerHTML` anywhere.

- [ ] **Step 1: Scaffold** `web/` with Vite (React + TypeScript), add `vitest`, `@testing-library/react`, `@testing-library/jest-dom`, `jsdom`, `hash-wasm`. `textItem(text)` and `linkItem(url)` in the card test are local helpers that build an `Item`. Configure `vite.config.ts` with a dev proxy from `/api` to `http://127.0.0.1:8760`.

- [ ] **Step 2: Write the failing tests**

```ts
// web/src/api/client.test.ts
import { api, SignedOutError } from "./client";
test("401 becomes SignedOutError", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 401 })));
  await expect(api("/me")).rejects.toBeInstanceOf(SignedOutError);
});
test("opaque redirect becomes SignedOutError", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => ({ type: "opaqueredirect", status: 0, ok: false })));
  await expect(api("/me")).rejects.toBeInstanceOf(SignedOutError);
});
test("sends device header and manual redirect", async () => {
  localStorage.setItem("drop.device", "D1");
  const f = vi.fn(async () => new Response("{}", { status: 200 }));
  vi.stubGlobal("fetch", f);
  await api("/me");
  const [url, init] = f.mock.calls[0];
  expect(url).toBe("/api/v1/me");
  expect(init.redirect).toBe("manual");
  expect(new Headers(init.headers).get("X-Drop-Device")).toBe("D1");
});

// web/src/lib/format.test.ts
import { expiryLabel, formatBytes } from "./format";
const now = new Date("2026-12-14T12:00:00Z");
test("expiry labels", () => {
  expect(expiryLabel(null, now)).toBeNull();
  expect(expiryLabel("2026-12-26T12:00:00Z", now)).toEqual({ text: "expires in 12 d", urgent: false });
  expect(expiryLabel("2026-12-16T12:00:00Z", now)).toEqual({ text: "expires in 2 d", urgent: true });
  expect(expiryLabel("2026-12-14T20:00:00Z", now)).toEqual({ text: "expires today", urgent: true });
});
test("bytes", () => { expect(formatBytes(0)).toBe("0 B"); expect(formatBytes(24117248)).toBe("23 MB"); });

// web/src/feed/ItemCard.test.tsx
test("text containing markup is shown literally", () => {
  render(<ItemCard item={textItem('<img src=x onerror="alert(1)">')} />);
  expect(screen.getByText('<img src=x onerror="alert(1)">')).toBeInTheDocument();
  expect(document.querySelector("img")).toBeNull();
});
test("javascript: links are not anchors", () => {
  render(<ItemCard item={linkItem("javascript:alert(1)")} />);
  expect(document.querySelector("a")).toBeNull();
});
```

- [ ] **Step 3: Run** `pnpm -C web test` — expect FAIL.
- [ ] **Step 4: Implement** the files above and the static-file serving in `app_web.py`. Layout follows spec §8: one column on phones; on widths ≥ 900 px a left rail listing devices and storage used.
- [ ] **Step 5: Run** `pnpm -C web test && pnpm -C web build` and `uv run pytest` — expect PASS.
- [ ] **Step 6: Commit** — `git commit -m "feat(web): app shell, API client, device naming and feed"`

---

### Task 10: Composer and resumable uploader

**Files:**
- Create: `web/src/api/uploader.ts`, `web/src/api/uploader.test.ts`, `web/src/lib/folder.ts`, `web/src/lib/folder.test.ts`, `web/src/lib/thumbnail.ts`, `web/src/feed/Composer.tsx`, `web/src/feed/PendingCard.tsx`
- Modify: `web/src/App.tsx`, `web/src/feed/Feed.tsx`

**Interfaces:**
- Consumes: `api`, `SignedOutError`, routes from Tasks 5–6.
- Produces:
  - `uploader.ts`:
    - `hashFile(file: Blob, onProgress?): Promise<string>` — incremental SHA-256 with `hash-wasm`, reading 4 MiB slices.
    - `uploadBlob(file: Blob, opts: {chunkBytes: number, signal?: AbortSignal, onProgress?: (sent: number) => void}): Promise<{sha256: string, size: number}>` — hashes, asks `/blobs/check`, and if absent creates an upload and PUTs chunks. On `SignedOutError` it awaits `waitForSignIn()`, then `GET /uploads/{id}` and continues from `received`. On a network error it retries the chunk up to 5 times with backoff, re-reading `received` first. On 409 `offset_gap` it continues from the `received` value in the error.
    - `sendEntries(entries: PendingEntry[], kind: "file"|"files"|"dir", opts): Promise<Item>` — uploads each file (two at a time), uploads thumbnails, then posts the item.
  - `folder.ts`: `entriesFromFileList(files: FileList): PendingEntry[]` (uses `webkitRelativePath` when present) and `entriesFromDataTransfer(items: DataTransferItemList): Promise<{entries: PendingEntry[], emptyDirs: string[]}>` (walks `webkitGetAsEntry()` trees). `PendingEntry = {path: string, file: File}`. `kindFor(entries, emptyDirs): "file"|"files"|"dir"`.
  - `thumbnail.ts`: `makeThumbnail(file: File): Promise<Blob | null>` — for `image/*` only: decode with `createImageBitmap`, draw to a canvas with the longest side 512 px, export WebP quality 0.8; returns `null` on any failure or for non-images.
  - `Composer`: multi-line text field (Enter sends, Shift+Enter adds a line), placeholder `Type, paste or drop anything…`, a "+" menu (Files via an input with `data-testid="file-input"`, Folder on desktop via `<input webkitdirectory data-testid="folder-input">`, Photos), paste handling for `clipboardData.files`, a window-wide drop zone. Refuses a selection over `max_item_bytes` with the message `That's over the 100 MB limit.` before uploading. The target chip row is **not** built in this milestone.
  - `PendingCard`: name, a `<progress>` element, Cancel; shows `Paused — sign in to continue` while signed out.

- [ ] **Step 1: Write the failing tests**

```ts
// web/src/api/uploader.test.ts — fakeServer(): an in-memory implementation of the
// /blobs/check, /uploads, PUT and /finish routes with hooks to fail a given call.
test("uploads in chunks and finishes", async () => {
  const s = fakeServer();
  const r = await uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8 });
  expect(s.puts.map(p => p.offset)).toEqual([0, 8, 16]);
  expect(r.size).toBe(20);
});
test("skips bytes the server already has", async () => {
  const s = fakeServer({ present: true });
  await uploadBlob(new Blob(["hello"]), { chunkBytes: 8 });
  expect(s.puts).toHaveLength(0);
});
test("pauses on sign-out and resumes from the server offset", async () => {
  const s = fakeServer({ signOutOnPut: 2 });           // second PUT answers 401
  const p = uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8 });
  await s.untilPaused();
  expect(s.received).toBe(8);
  s.signIn();                                           // GET /me succeeds again
  await p;
  expect(s.puts.map(p => p.offset)).toEqual([0, 8, 8, 16]);
  expect(s.finished).toBe(true);
});
test("retries a chunk after a network error using the server's offset", async () => {
  const s = fakeServer({ dropResponseOnPut: 1 });       // bytes stored, response lost
  await uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8 });
  expect(s.received).toBe(20);
  expect(s.duplicateBytesWritten).toBe(0);
});

// web/src/lib/folder.test.ts
test("kindFor", () => {
  expect(kindFor([e("a.txt")], [])).toBe("file");
  expect(kindFor([e("a.txt"), e("b.txt")], [])).toBe("files");
  expect(kindFor([e("p/a.txt")], [])).toBe("dir");
  expect(kindFor([], ["p/empty"])).toBe("dir");
});
test("entriesFromFileList keeps relative paths", () => {
  expect(entriesFromFileList(fileList([["proj/src/a.ts", "x"]]))[0].path).toBe("proj/src/a.ts");
});
```

- [ ] **Step 2: Run** `pnpm -C web test` — expect FAIL.
- [ ] **Step 3: Implement** the files above.
- [ ] **Step 4: Run** `pnpm -C web test && pnpm -C web build` — expect PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(web): composer, folders, thumbnails and resumable uploads"`

---

### Task 11: End-to-end test

**Files:**
- Create: `web/playwright.config.ts`, `web/e2e/feed.spec.ts`, `web/e2e/fixtures/` (a 3-file folder with one empty sub-folder, a small PNG)
- Modify: `.github/workflows/ci.yml` (job `e2e` on ubuntu: build web, start the server with `DROP_ENV=test DROP_AUTH_MODE=dev DROP_PUBLIC_ORIGIN=http://127.0.0.1:8760 DROP_WEB_DIST=web/dist`, run Playwright with Chromium)

- [ ] **Step 1: Write the test** `web/e2e/feed.spec.ts`

```ts
async function nameDevice(page, name: string) {
  await page.goto("/");
  await page.getByLabel("Name this device").fill(name);
  await page.getByRole("button", { name: "Continue" }).click();
}
const composer = (page) => page.getByPlaceholder("Type, paste or drop anything…");
const card = (page, text: string) => page.getByTestId("item-card").filter({ hasText: text });

test("post text, upload a file and a folder, pin, delete", async ({ page }) => {
  await nameDevice(page, "e2e-browser");

  await composer(page).fill("hello from e2e");
  await page.keyboard.press("Enter");
  await expect(card(page, "hello from e2e")).toBeVisible();

  await page.getByTestId("file-input").setInputFiles("e2e/fixtures/pixel.png");
  await expect(card(page, "pixel.png")).toBeVisible();
  const dl = page.waitForEvent("download");
  await card(page, "pixel.png").getByRole("link", { name: "Download" }).click();
  expect((await dl).suggestedFilename()).toBe("pixel.png");

  await page.getByTestId("folder-input").setInputFiles("e2e/fixtures/proj");
  await expect(card(page, "proj").getByText("3 files")).toBeVisible();

  await expect(card(page, "hello from e2e").getByText(/expires in/)).toBeVisible();
  await card(page, "hello from e2e").getByRole("button", { name: "Pin" }).click();
  await expect(card(page, "hello from e2e").getByText(/expires/)).toHaveCount(0);

  page.once("dialog", d => d.accept());
  await card(page, "pixel.png").getByRole("button", { name: "Delete" }).click();
  await expect(card(page, "pixel.png")).toHaveCount(0);
});

test("a second tab sees a new item without reloading", async ({ page, context }) => {
  await nameDevice(page, "e2e-live");
  const other = await context.newPage();
  await other.goto("/");
  await composer(page).fill("live update");
  await page.keyboard.press("Enter");
  await expect(card(other, "live update")).toBeVisible({ timeout: 5000 });
});
```

- [ ] **Step 2: Run** `pnpm -C web exec playwright test` against a locally started server — expect PASS; fix the app, not the test, on failure.
- [ ] **Step 3: Commit** — `git commit -m "test: end-to-end feed test"`

---

### Task 12: Container image, Compose stack, deploy script

**Files:**
- Create: `deploy/Dockerfile`, `deploy/compose.yml`, `deploy/.env.example`, `deploy/deploy.sh`, `.dockerignore`
- Modify: `.github/workflows/ci.yml` (job `image`, on `main` only: build and push `ghcr.io/<owner>/drop:<sha>` and `:main`)

**Interfaces:**
- Produces a Compose project `drop` with:
  - `app`: the image; `user: "10001:10001"`; `read_only: true`; `tmpfs: /tmp`; `cap_drop: [ALL]`; `security_opt: [no-new-privileges:true]`; `mem_limit: 512m`; `pids_limit: 200`; volume `/srv/drop:/data`; environment from `.env` plus `DROP_ENV=prod`, `DROP_AUTH_MODE=access`, `DROP_DATA_DIR=/data`, `DROP_WEB_DIST=/app/web`; **no `ports:`**; healthcheck `python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8760/healthz')"` every 30 s; `stop_grace_period: 20s`; logging `json-file`, `max-size: 50m`, `max-file: 5`.
  - `cloudflared`: `cloudflare/cloudflared` pinned to an explicit version tag, command `tunnel --no-autoupdate run`, `TUNNEL_TOKEN` from `.env`, same hardening, depends on `app` being healthy.
  - one network `drop_net`; no reference to any external network.
- `.env.example` documents `DROP_PUBLIC_ORIGIN`, `DROP_ACCESS_TEAM_DOMAIN`, `DROP_ACCESS_AUD`, `DROP_OWNER_EMAILS`, `TUNNEL_TOKEN`, `DROP_IMAGE`. The real `.env` is never committed.
- `deploy.sh <image-tag>`: `docker compose pull`, `docker compose stop app`, `docker compose up -d`, wait up to 60 s for `app` to be healthy, print the previous tag and exit non-zero if not.

- [ ] **Step 1: Write `deploy/Dockerfile`** — stage `web` (`node:22-slim`, pnpm, `pnpm build`), stage `app` (`python:3.13-slim`, install the wheel with `uv pip install --system`, copy `web/dist` to `/app/web`, create user 10001, `CMD ["python","-m","drop.server.main"]`).
- [ ] **Step 2: Verify locally**

```bash
docker build -f deploy/Dockerfile -t drop:dev . \
 && mkdir -p /tmp/drop-data && sudo chown 10001:10001 /tmp/drop-data \
 && docker run --rm -d --name drop-dev --read-only --tmpfs /tmp --cap-drop ALL \
      -u 10001:10001 -v /tmp/drop-data:/data -p 127.0.0.1:8760:8760 \
      -e DROP_ENV=dev -e DROP_AUTH_MODE=dev -e DROP_DATA_DIR=/data \
      -e DROP_PUBLIC_ORIGIN=http://127.0.0.1:8760 -e DROP_WEB_DIST=/app/web drop:dev \
 && sleep 3 && curl -fsS http://127.0.0.1:8760/healthz && curl -fsS http://127.0.0.1:8760/ | grep -q "<title>Drop" \
 ; docker rm -f drop-dev
```

Expected: `{"ok":true}` and exit status 0 from the `grep`.

- [ ] **Step 3: Validate the Compose file** — `docker compose -f deploy/compose.yml --env-file deploy/.env.example config -q` exits 0, and `grep -c "ports:" deploy/compose.yml` prints `0`.
- [ ] **Step 4: Commit** — `git commit -m "feat(deploy): image, hardened compose stack, deploy script"`

---

### Task 13: Cloudflare and host setup, first deploy, smoke test

This task changes things outside the repository. **Every step marked (owner) needs the owner's go-ahead or the owner's hands**; do not create Cloudflare resources, GitHub repositories or host directories without it.

**Files:**
- Create: `docs/SETUP.md`, `deploy/smoke.sh`

- [ ] **Step 1: Write `deploy/smoke.sh <public-origin>`** — run from a machine outside the tailnet path (plain internet). It must check, and exit non-zero on any failure:
  - `GET <origin>/` without cookies answers 302 with a `Location` on `cloudflareaccess.com`.
  - `GET <origin>/api/v1/items` answers 302 to Access, not 200 or 401 from the origin.
  - `GET <origin>/healthz` answers 302 to Access.
  - Response to an authenticated `GET /api/v1/me` (cookie passed with `--cookie`, optional) has `Cache-Control: private, no-store` and no `CF-Cache-Status: HIT`.
- [ ] **Step 2: Write `docs/SETUP.md`** covering, in order: create the GitHub repository and push; (Cloudflare) create remotely managed tunnel `drop` with public hostname `drop.nthperson.dev` → `http://app:8760`; create Access application "Drop" on that hostname with one Allow policy for the owner's emails and a 1-month session, no Bypass policy and no path-scoped application; note the application's AUD tag; add a Cache Rule for the hostname set to bypass cache; (host) create `/srv/drop` owned by `10001:10001`; place `deploy/compose.yml`, `deploy.sh` and `.env` in `/srv/drop-stack`; confirm `/srv/drop` is outside, or excluded from, LARK's restic backup; first deploy; run `smoke.sh`; the manual acceptance checklist in Step 5.
- [ ] **Step 3 (owner): Create the GitHub repository, tunnel, Access application and Cache Rule** as written in `docs/SETUP.md`.
- [ ] **Step 4 (owner go-ahead): Prepare lark-server and deploy** — create the directories, write `.env`, run `deploy.sh`. Then `./deploy/smoke.sh https://drop.nthperson.dev` — expect exit 0.
- [ ] **Step 5 (owner): Acceptance checklist**
  - Sign in on a desktop browser, name the device, post text.
  - Upload a file of about 95 MB; watch the progress; download it on the phone and compare the size.
  - Upload a folder of about 200 files; download the zip on another machine; the tree matches.
  - Open the feed on the iPhone and an Android tablet; items posted on the desktop appear without a reload.
  - Pin one item. Using `docker compose exec app python -m drop.server.sweeper --expire-item <id>` (a test hook that sets `expires_at` to now and runs one sweep), expire an unpinned item; it disappears from every open feed, and the pinned one stays.
- [ ] **Step 6: Commit** — `git commit -m "docs: setup guide and outside-in smoke test"`

Add the `--expire-item` hook to `drop/server/sweeper.py` in this task (`python -m drop.server.sweeper --expire-item ID`), with a unit test asserting the item is soft-deleted afterwards.

---

## Spec coverage

| Spec section | Where |
|---|---|
| §5.1 single process, one writer | Tasks 1, 2 |
| §5.2 data model (deliveries deferred to M2) | Task 2 |
| §5.3 chunked uploads, hash check, dedupe | Task 5 |
| §5.4 directories as manifests, zip on the fly, path validation | Tasks 3, 6, 7 |
| §5.5 expiry, unpin rule, blob GC | Tasks 6, 8 |
| §8 feed, composer, device naming, client-side thumbnails, signed-out handling, expiry badge | Tasks 9, 10 |
| §10 Access JWT at origin, safe serving, cross-site guard, no caching, isolation | Tasks 4, 7, 12, 13 |
| §11 Compose, snapshot, quota, health, logs | Tasks 8, 12, 13 |
| Not in M0 | listeners T and M, deliveries, agent, CLI, connector, service worker, share target, Web Push, tray |
