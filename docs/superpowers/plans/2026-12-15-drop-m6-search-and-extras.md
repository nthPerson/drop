# Drop M6 — Search, Filters and Extras Implementation Plan

> **For agentic workers:** use superpowers:subagent-driven-development (or superpowers:executing-plans), one task at a time. This plan gives decisions, interfaces and tests, not code. Each task is one sitting. Write each named test first and watch it fail.

**Goal:** In Feed and Pinned, the owner types a word and sees every live item whose text, title or file names (folder contents too) contain it, however old, narrowed by type chips and a sender select, with a count and a Clear button. `drop ls --search` does the same from a terminal. A folder's "Download .zip" shows its size and progress. Each device chooses which notifications it gets. The installed app's icon, the tab title and the phone's top bar show how many items sent to this device are unread. Version 0.7.0.

**Architecture:**
- **Search is a server filter like `kind` and `from`.** `GET /items` gains `q` (words, all of which must appear) and `count=true` (adds `total`). The feed, Pinned, `drop ls` and the connector's `drop_list` all go through `items.list_items`, so all of them search the same way.
- **Two engines, one meaning.** Each word is a literal, case-insensitive substring of the title, the text or any entry path. With FTS5's `trigram` tokenizer an index answers words of 3+ characters; anything else (a shorter word, or a SQLite without FTS5) uses the `LIKE` filter that exists today (`items._like`). Results are always newest first and paged by `before`, as the feed is.
- **The index is derived data, not a numbered migration.** `search.ensure_index` runs at the end of `db.migrate`. It probes for FTS5 `trigram`, creates `item_search_v1` if missing, and rebuilds it when it disagrees with the live items (first start, a rollback gap, a restore). Without FTS5 it does nothing and the server runs on `LIKE`. Items are indexed inside `create_item`'s transaction. Results are joined to `items … deleted_at IS NULL`, so a stale row can never surface a deleted item.
- **The web app** keeps the filters in the shell's state, not in the address. While anything filters, a separate result list is shown and the unfiltered feed stays mounted, hidden, so Clear returns to the same place.
- **Notification choices** are two columns on `devices`, read by the existing notifier. The push payload also carries this device's unread count for the app badge.

**Dependencies: none added**, server or web.

**Spec:**
- Design §5.2, §5.4 (zip), §7 (`drop ls`), §8, §14. UI spec §5.2 (unread), §5.5 (addresses), §6 and §7 (where the bar and the ⌕ panel sit), §8 "Search and filters" (wording), §9 row M6.
- Backlog: "Standing decisions" (after M6: unread badges, per-device notification toggles), M3 "`drop_list`'s `query` scans every live text", M4 "The sender list has no filter by sender yet", M4 "switch's lines are wrong on a desktop browser".
- **Already built; not planned again:**
  - The `kind` (with `image`), `from`, `since` and `pinned` filters on `GET /items`.
  - A `LIKE` text filter, `items.ListFilters.text`, used only by `drop_list`'s `query`.
  - Seen per device (`item_seen`, `PUT /items/{id}/seen`, the 2-second rule in `feed/useSeen.ts`) and the card's unread dot and ring.
  - The sidebar's unread count (`/me` `counts.unread`) and the `--sent` tint.
  - The `files`/`dir` zip stream.
  - `Feed`'s `query`/`matches` props (Pinned uses them).
- Read `docs/dev/lessons.md` "Web app and API", "Server" and "Tests" first.

## Global Constraints

- **Routes.** Every new route hangs off `app_web`'s owner router (`test_every_route_but_exempt_ones_requires_owner` stays green). Errors are `{"error": {"code", "message"}}`, times go through `to_iso`, and ids are ULIDs. `/api/` answers stay `private, no-store`.
- **Writes.** Every write goes through `db.tx` or `EventLog.tx()`, and the index is written inside the same transaction as its item. One uvicorn worker: the search mode is one process-wide value.
- **Logs.** Ids, counts, modes and milliseconds only, never a query, a word or an item's text. A test asserts it (Task 1).
- **Hostile query.** The query is bound as a parameter and never formatted into SQL. FTS5 gets one string made only of double-quoted phrases (`"` doubled inside). At most 200 characters and 8 words, no control or bidi characters (`has_unsafe_chars`), and nothing that cannot be encoded. `limit` stays 1 to 100.
- **Migrations.** The only numbered one is `0008` (Task 3): two `ALTER TABLE … ADD COLUMN … DEFAULT 1`, which rewrite no rows. The index rebuild at start reads every live item once and logs its time.
- **Stack files.** `deploy/compose.yml`, `deploy.sh`, `restore.sh` and `ci-deploy.sh` are untouched. No new environment variable.
- **Windows CI** runs the server tests. Tests that need FTS5 skip with "needs FTS5 trigram". The LIKE tests always run.
- **Web.** CSS classes only (CSP: no inline style, no `dangerouslySetInnerHTML`). Phone controls are at least 44 px, and nothing needs a hover. Every string a person reads is given below.
- **Public repository.** `drop.example.com` and `owner@example.com` only.
- **Runs.** Implementers run their focused files. The controller runs all five suites once per lane. Version 0.7.0.

## Verify first (controller, before Task 3 and the deploy)

| Claim | If false |
|---|---|
| The image's SQLite has FTS5 with `trigram` (`docker run --rm python:3.13-slim python -c "import sqlite3;c=sqlite3.connect(':memory:');c.execute(\"create virtual table t using fts5(a,tokenize='trigram case_sensitive 0')\")"`). | Nothing changes in code: the server runs on `LIKE` and `/me` says `"search": "like"`. |
| WebKit's declarative push reads the badge as `notification.app_badge`, a decimal string (webkit.org "Meet Declarative Web Push"). | Task 3 moves the member to where that article puts it; `shapeNotification` reads the same place. |

## Review Focus

1. **FTS syntax in the query** (Task 1). Each of these matches only items containing it literally, or gets 422 `bad_q`, and never a 500: `"`, `a"b`, `abc*`, `^abc`, `-abc`, `abc OR def`, `NEAR(abc def)`, `title:abc`, `(abc`, `AND`, `%`, `_`, `\`, 201 characters, 9 words, NUL, U+202E, a lone surrogate.
2. **The index drifting from the items** (Task 1). Each of these must leave search right: a create (with deliver), a delete, an expiry, a purge, a rollback gap (items created while the index was not maintained), a restore of an older file, and FTS5 missing. A deleted item's text is never found.
3. **The zip's `Content-Length`** (Task 2). A wrong length truncates or hangs every folder download. Check it with empty folders, an empty file, non-ASCII and long names, exec bits, and a file bigger than one chunk.
4. **Live updates in a filtered list** (Task 4). An item that is created, deleted, unpinned, or sent from this page while a filter is on. A chosen sender that is removed. The count after each of these. Typing fast, Escape, and `/` inside the composer.
5. **Who gets which push** (Task 3). An arrival goes to a phone that ticked off arrivals, and a failure to a requester that ticked off problems. A machine whose agent `notifies`. Devices that existed before 0008 default to on.

## Lanes

| Lane | Tasks | Files |
|---|---|---|
| Search server | 1 → 4 | **1:** `drop/server/{search(new),items,routes_items,db,sweeper,mcp_read,app_web}.py`, `drop/cli/cmd_basic.py`, `drop/common/version.py`, tests · **4:** `web/src/lib/filters.ts`(new), `web/src/feed/{FilterBar(new),Feed}.tsx`, `web/src/App.tsx`, `web/src/shell/{PhoneBar.tsx,useUnreadBadge.ts(new)}`, `web/src/api/types.ts` (`ItemPage`), `web/src/styles.css` (own block), `web/e2e/search.spec.ts`(new) |
| Zip | 2 | `drop/server/downloads.py`, `tests/test_downloads.py` |
| Notifications | 3 | `drop/server/migrations/0008_push_prefs.sql`, `drop/server/push.py`, `web/src/settings/{Notifications,Settings}.tsx`, `web/src/push/push.ts`, `web/src/api/{types,deliveries}.ts` (`PushInfo`, wording), `web/src/sw/{handlers,sw}.ts`, `web/src/styles.css` (own block), tests |
| Docs | 5 | `README.md`, `docs/SETUP.md`, `CLAUDE.md`, `docs/dev/{backlog,lessons}.md`, `skills/drop/SKILL.md`, `pyproject.toml`/`uv.lock` (version) |

- Tasks 1, 2 and 3 start together, each in its own worktree. Task 4 may start with them, but its e2e runs only after Task 1 is merged. Task 5 is last.
- Tasks 3 and 4 both touch `types.ts` (different interfaces) and `styles.css`. Each appends one block headed `/* M6: notification choices */` or `/* M6: search and filters */`, and the merge keeps both.
- Fixed here: the query grammar (`q`, `count`, `total`, `bad_q`), `search.parse_query`, the `Filters` type, the column names `push_arrivals`/`push_problems`, the route `PUT /api/v1/push/prefs`, and the payload member `app_badge`.

---

### Task 1 — Search on the server, `drop ls --search`, the connector

`risk: high` (it parses an untrusted query into an FTS5 expression) · `model: opus`

**`drop/server/search.py`** (new). `items` imports it, never the reverse, so `items._like` moves here as `search.like` (`items` uses it from here):
- `QUERY_MAX = 200`, `MAX_WORDS = 8`, `FTS_MIN = 3`, `TABLE = "item_search_v1"`. A changed definition gets a new name, never an `ALTER`.
- `parse_query(raw: str) -> tuple[str, ...]`. It splits on whitespace, drops empty words and duplicates (keeping the first spelling), and keeps their order. It raises `ApiError(422, "bad_q", …)` with one of these messages:
  - "A search is 1 to 200 characters." (empty after stripping, or longer than 200)
  - "A search has at most 8 words."
  - "A search has no control characters." (`has_unsafe_chars`, or not encodable as UTF-8)
- `mode() -> Literal["fts", "like"]`: the process-wide value `ensure_index` last set. The default is `"like"`.
- `ensure_index(conn) -> str`. `_fts_works(conn)` creates and drops `temp.fts_probe USING fts5(x, tokenize='trigram case_sensitive 0')`; an `sqlite3.OperationalError` means False, and then the mode is `"like"` and nothing is touched. Otherwise, inside `db.tx`:
  - `CREATE VIRTUAL TABLE IF NOT EXISTS item_search_v1 USING fts5(item_id UNINDEXED, title, body, names, tokenize='trigram case_sensitive 0')`.
  - It rebuilds (`DELETE`, then one `INSERT … SELECT` over live items, with `names` = `group_concat(rel_path, char(10))` in `idx` order) when `(count, max(item_id))` of the index differs from that of `items WHERE deleted_at IS NULL`.
  - It logs `search index: mode=%s rebuilt=%s items=%d ms=%d` and returns the mode.
- `index_item_tx(conn, item_id)` adds one row from the stored item and its entries. `forget_tx(conn, item_ids)` deletes their rows. `prune_tx(conn)` deletes rows whose item is not live. All three are no-ops in `"like"` mode, and all run inside the caller's transaction.
- `where(terms) -> tuple[str, list]`:
  - In `"fts"` mode, when every term has at least `FTS_MIN` characters: `i.id IN (SELECT item_id FROM item_search_v1 WHERE item_search_v1 MATCH ?)`. The bound value is `" ".join('"' + t.replace('"', '""') + '"' for t in terms)`, which is an implicit AND of literal phrases.
  - Otherwise, one `(title LIKE … OR body_text LIKE … OR EXISTS entry rel_path LIKE …)` clause per term, ANDed, through `search.like` with `ESCAPE '\'`.
  - In the `LIKE` path, case is ignored for A to Z only; FTS folds case as `unicode61` does. Tests assert ASCII behavior in both modes.

**`drop/server/db.py`:** `migrate` ends with `search.ensure_index(conn)`, imported inside the function (`search` uses `db.tx`). It still returns the schema version.

**`drop/server/items.py`:**
- `ListFilters.text` becomes `terms: tuple[str, ...] = ()`, and `_where` uses `search.where`.
- `create_item` calls `search.index_item_tx` after the entries, inside its `events.tx()`.
- `delete_item` calls `search.forget_tx`.
- New `count_items(conn, filters) -> int` uses the same `_where`, without a cursor.

**`drop/server/sweeper.py`:** `_expire` calls `forget_tx(ids)`, and `_purge` calls `prune_tx` in its transaction.

**`drop/server/routes_items.py`:** `GET /items` gains:
- `q: str | None`, read through `parse_query`. A malformed query gives 422 `bad_q`.
- `count: bool = False`. When true, the answer is `{"items", "next_before", "total"}`, where `total` counts every match and ignores `before` and `limit`. Without `count`, there is no `total` key.
- `q` combines with `kind`, `from`, `since` and `pinned` (AND).

**`drop/server/app_web.py`:** `server_info` gains `"search": search.mode()`.

**`drop/server/mcp_read.py`:** `drop_list` passes `terms=search.parse_query(query)`, and an `ApiError` becomes `ToolError("bad_arguments", <its message>)`. The `query` description becomes "Only items whose title, text or file names contain every one of these words (case is ignored)." The tool description's "or words in the title, text or file names" stays.

**CLI (`drop/cli/cmd_basic.py`, `drop/common/version.py`):**
- `MIN_SEARCH_SERVER_VERSION = "0.7.0"`.
- `drop ls` gains `--search TEXT` ("words that must all appear in the title, text or file names") and `--before ID` ("the next_before of an earlier page").
- With `--search`, it first reads `/me`'s `server.version`. Older or unreadable is `CliError("server_too_old", "The Drop server runs <v>; drop ls --search needs 0.7.0 or newer.", exit_code=EXIT_REFUSED, hint="Upgrade the Drop server first.")`, because an older server ignores `q` and would list everything.
- The output shape is unchanged.

**Tests:**
- `tests/test_search.py`:
  - `test_parse_query_splits_dedupes_and_bounds`.
  - `test_parse_query_refuses` (parametrised): `""`, `"   "`, 201 characters, 9 words, `"a\x00b"`, U+202E, `"a\ud800"`, each with `bad_q`.
  - `test_fts_syntax_is_literal` (parametrised over Review Focus 1, against a corpus holding each string once). `test_short_words_use_like`: `ab` finds `xaby`.
  - `test_modes_agree` runs the existing escape corpus (moved from `test_mcp_read.py::test_list_filter_text_escapes_like`) and the word-AND cases in both modes.
  - `test_folder_entry_names_found`: `proj/src/budget-2026.xlsx` is found by `budget`.
  - `test_index_follows_create_delete_expire_purge`. `test_create_with_deliver_rollback_leaves_no_row`: the refused destination leaves no row.
  - `test_ensure_index_builds_for_existing_items`: rows are inserted with FTS off, then it is turned on. `test_rebuilds_after_rollback_gap`: rows are inserted behind the index's back. `test_second_ensure_does_not_rebuild`.
  - `test_without_fts5_runs_on_like`: the probe is monkeypatched to False, `/me` says `"like"`, and search works.
  - `test_logs_carry_no_query_or_text`: caplog through a rebuild and a search for `secretword`.
  - `test_search_paged_newest_first`: 120 matches, pages of 50, cursors.
- `tests/test_items.py`: `test_list_q_filters_route`. `test_list_q_bad_is_422`. `test_count_true_gives_total_ignoring_cursor`. `test_no_total_without_count`. `test_q_and_kind_from_pinned_combine`. `test_me_server_says_search_mode`.
- `tests/test_mcp_read.py`: `test_list_query_words_are_anded`; `test_list_query_nine_words_bad_arguments`.
- `tests/test_cli_basic.py`: `test_ls_search_passes_q`. `test_ls_search_refused_by_0_6_server` (exit 5). `test_ls_before_passes_cursor`. `test_ls_search_bad_q_exit_5`: the server's message is shown.

Focused: these plus `tests/test_db.py`, `tests/test_sweeper.py` and `tests/test_access.py`.

---

### Task 2 — Zip download polish

`risk: high` (it serves files) · `model: opus`

**Today:** `download_zip` streams a stored (uncompressed) zip with no `Content-Length`, so browsers show no size or progress. An untitled `files` item downloads as `drop-<ULID>.zip`. Both are fixed; nothing else changes.

**`drop/server/downloads.py`:**
- `_zip_stream(entries, open_source)` takes `open_source: Callable[[_ZipEntry], BinaryIO]`. The route passes `blobs.open`.
- `zip_length(entries) -> int` runs the same writer over `_Zeros(size)` sources (reads return `bytes(n)` up to the size) into a counting sink. It is the same code path, so the length is exact by construction. It runs in the route's worker thread before the response starts.
- The response sets `Content-Length: str(zip_length(entries))`. The existing "every blob exists" check stays before it.
- Name: the title when set; else, for a `files` item, `"<stem of entry 0> and <n-1> more.zip"` (stem = name before the last `.`, or the whole name); else `drop-<id>.zip`. It goes through `content_disposition` as today.

**Tests (`tests/test_downloads.py`):**
- `test_zip_content_length_equals_body` (parametrised): one empty folder, an empty file, `été/ñ.txt`, a 200-character name, an exec file, a file of `CHUNK + 1` bytes, 3 files and 2 empty folders. `int(headers["content-length"]) == len(body)`, and `zipfile` reads every entry back with the right bytes.
- `test_untitled_files_zip_named_after_first_file`: `report.pdf` and 2 more gives `filename*=…report%20and%202%20more.zip`.
- `test_titled_and_dir_zip_names_unchanged`.
- `test_missing_blob_still_404_before_any_byte`.

Focused: `tests/test_downloads.py`.

---

### Task 3 — Notification choices per device, and the badge in the push

`risk: low` (owner-only settings; the push payload is our own) · `model: opus`

**`drop/server/migrations/0008_push_prefs.sql`:** `ALTER TABLE devices ADD COLUMN push_arrivals INTEGER NOT NULL DEFAULT 1;` and the same for `push_problems`. A comment says that 1 means on, and that an older server ignores both columns.

**`drop/server/push.py`:**
- `_DELIVERY` adds `t.push_arrivals AS target_arrivals` and `r.push_problems AS by_problems`.
- `_notice` gives no `delivery.created` notice when `target_arrivals = 0`, and no `delivery.failed` or `delivery.expired` notice when `by_problems = 0`. The `notifies` rule is unchanged.
- `Notice` gains `badge: int | None = None`. `notices_for` sets it with `dataclasses.replace(notice, badge=items.unread_count(conn, device_id))`.
- `_encode` adds `"app_badge": str(badge)` inside `notification` when the badge is set. `payload`'s cutting is unchanged: the badge is never cut.
- `GET /push` gains `"arrivals"` and `"problems"` (booleans for this device; both true without one).
- **`PUT /api/v1/push/prefs`**, body `{"arrivals"?: bool, "problems"?: bool}` with at least one key and no others:
  - It returns 200 `{"arrivals", "problems"}`.
  - 422 `bad_prefs` "Send arrivals, problems or both, each true or false." 428 `device_required` (as `_device_required`).
  - It writes in `db.tx` and appends no event. It logs `push prefs: device=%s arrivals=%d problems=%d`.

**Web:**
- `PushInfo` gains `arrivals: boolean; problems: boolean`. `push.ts` adds `prefs(): Promise<PushPrefs>` (`GET /push`) and `setPrefs(p: Partial<PushPrefs>): Promise<PushPrefs>`, where `PushPrefs = { arrivals: boolean; problems: boolean }`.
- `api/deliveries.ts`:
  - `PushAction` gains `"save"`, with `PUSH_FAILED.save = "Couldn't save the notification choice"`.
  - `PUSH_STATE_TEXT.on` becomes "On. This device is told about what is ticked below."
  - `PUSH_PREFS_LEGEND = "Notify this device about"`, `ARRIVALS_LABEL = "Items sent to this device"`, `PROBLEMS_LABEL = "Deliveries it asked for that fail or expire"`.
- `Settings` passes `kind={me.device.kind}` to `<Notifications>`.
- While the switch is on, `Notifications` shows a `<fieldset className="push-prefs">` with that legend and native checkboxes:
  - **Arrivals**, only for kind `phone`, or `machine` without `agentNotifies`. A browser is never a target.
  - **Problems**, always.
  - Each change calls `setPrefs` at once and is `aria-disabled` while it is saved. A failure puts the box back and shows `pushErrorText(e, "save")` in the existing `field-error`.
- `sw/handlers.ts`: `Shaped` gains `badge?: number`. `shapeNotification` reads `notification.app_badge` as a non-negative decimal string of at most 6 digits, and ignores anything else.
- `sw.ts`: after `showNotification`, where `"setAppBadge" in self.navigator`, it calls `setAppBadge(badge)` (or `clearAppBadge()` for 0) and swallows errors.

**Tests:**
- `tests/test_db.py::test_0008_adds_push_prefs_defaulting_on`: a schema-7 database with a phone row; after the migration the phone reads `1, 1`.
- `tests/test_push_notifier.py`:
  - `test_arrivals_off_phone_gets_no_notify_push`. `test_problems_off_requester_gets_no_failed_push`. `test_problems_off_requester_gets_no_expired_push`.
  - `test_arrivals_off_does_not_stop_problems`. `test_notify_payload_carries_unread_badge`: 2 unread gives `"app_badge":"2"`. `test_badge_survives_body_cut`.
- `tests/test_push.py`:
  - `test_get_push_reports_prefs`. `test_put_prefs_partial_update`. `test_put_prefs_bad_422` (parametrised): `{}`, `{"arrivals": 1}`, `{"x": true}`, `{"arrivals": null}`.
  - `test_put_prefs_needs_device_428`. `test_put_prefs_requires_owner`.
- `Notifications.test.tsx`: `prefs_shown_only_when_on`. `browser_sees_only_problems`. `notifying_machine_sees_only_problems`. `phone_sees_both`. `unticking_saves_at_once`. `failed_save_reverts_and_says_so`.
- `handlers.test.ts`: `shape_reads_app_badge`; `shape_ignores_bad_badge` (`"-1"`, `"1e9"`, `"9999999"`, `3`).
- `wording.test.ts`: the new strings are present.

Focused: these, plus `tests/test_devices.py` and `web/src/settings/Settings.test.tsx`.

---

### Task 4 — Search field, type chips, sender filter; unread badges in the page

`risk: low` (UI only; the query reaches the server bound, and Task 1 checks it) · `model: opus`

**`web/src/lib/filters.ts`:**
- `type TypeChipId = "all" | "text" | "links" | "images" | "files" | "folders"`.
- `TYPE_CHIPS: readonly { id: TypeChipId; label: string; kinds: string | null }[]` holds All (`null`), Text (`text`), Links (`link`), Images (`image`), Files (`file,files`, images included) and Folders (`dir`).
- `interface Filters { text: string; type: TypeChipId; sender: string | null }`, `EMPTY_FILTERS`, `isFiltering(f)`.
- `filterQuery(f): string` gives `q=…&kind=…&from=…` (encoded, in that order, each omitted when empty; text trimmed and cut to 200).
- `searchWords(text)` mirrors `parse_query`'s split.
- `matchesFilters(item, f)` judges one fresh item for live events: the kind as the chip says (images: a `file` whose entry 0 `mime` starts `image/`), `sender.id`, and every word found by `toLowerCase()` in the title, the text or an entry path.
- `resultCountText(n)` gives "1 item" or "N items". `NO_MATCH = "Nothing matches. Clear the search or the filters to see everything."`

**`web/src/feed/FilterBar.tsx`:** `FilterBar({ filters, onChange, total, devices, thisDeviceId, layout: "bar" | "panel", inputRef })`.
- The `<input type="search" className="search-field" aria-label="Search" placeholder="Search text and file names" maxLength={200} enterKeyHint="search">` keeps its own text. It calls `onChange` 300 ms after the last keystroke, at once on Enter, and never for an unchanged trimmed text.
- Escape in a non-empty field clears it at once. Escape in an empty field blurs it.
- `<div role="group" aria-label="Type" className="type-chips">` holds six `<button aria-pressed>` chips (single choice; `.chip`/`.chip-on`). In the panel they scroll sideways.
- `<select className="sender-select" aria-label="Sender">`: "From anyone" first, then the live `devices` by name, this one labelled "<name> (this device)". When the chosen device leaves `devices`, `onChange({...f, sender: null})`.
- While `isFiltering`: `<span role="status" className="result-count">{total === null ? "" : resultCountText(total)}</span>` and `<button className="text-btn">Clear</button>`, which resets to `EMPTY_FILTERS`, empties the field and focuses it.

**`web/src/feed/Feed.tsx`:**
- New prop `onTotal?: (total: number) => void`. When set, every newest-page request adds `count=true` and reports `page.total`.
- `item.created`, `item.updated`, `item.deleted` and `item.expired` events also run `refreshNewest`, coalesced to at most one in flight and one queued, so the count and the newest page follow.
- `ItemPage` gains `total?: number`.

**`web/src/App.tsx` (Shell):**
- `filters` state lives in `Shell`. It applies to Feed and Pinned, survives opening a preview and visiting Settings, and is not in the address (§5.5 lists no search address).
- **Feed view, while filtering:** the unfiltered `<Feed>` stays mounted inside `<div hidden>`. A result `<Feed key={`${me.device.id}:${q}`} query={q} matches={(i) => matchesFilters(i, filters)} empty={NO_MATCH} onTotal={setTotal}>` is shown above the composer. It gets no `sent`: its own event brings a matching new item in.
- **Pinned:** `query = "pinned=true&" + q`, keyed the same way, with `matches` = pinned and the filters.
- **Desktop:** `<FilterBar layout="bar">` in the `titlebar` header after the `h1`, in Feed and Pinned only. `/` focuses the field when no modifier is held and the focus is not in an `input`, `textarea`, `select` or `[contenteditable]`.
- **Phone:** `PhoneBar` gains `searchOpen` and `onSearch`. In Feed and Pinned it shows an `icon-btn` before Menu, `aria-label` "Search" (or "Close search" when open), `aria-expanded`, `aria-controls` the panel, with a magnifier icon added to `ui/icons.tsx`. Opening shows `<div className="search-panel" id=…>` under the bar with `<FilterBar layout="panel">` and focuses the field. **Closing it clears the filters.**
- `useUnreadBadge(unread)` is called once in `Shell`.

**`web/src/shell/useUnreadBadge.ts`:** sets `document.title` to `"(N) Drop"` when N > 0, else `"Drop"`. It calls `navigator.setAppBadge(N)` (or `clearAppBadge()` at 0) when the API exists, and swallows rejections. It runs on every change of `unread`.

**`PhoneBar`** also shows the unread count beside the title in every view: the existing `nav-count` element with `role="img"` and `aria-label={unreadCountText(n)}`, only when n > 0.

**Tests:**
- `filters.test.ts`: `query_order_and_encoding` (`&`, `#`, `%`, emoji). `files_chip_is_file_and_files`. `matches_each_word_any_field`. `matches_image_chip_by_mime`. `result_count_text`.
- `FilterBar.test.tsx`:
  - `typing_debounced_300ms`. `enter_applies_at_once`. `escape_clears_then_blurs`.
  - `chips_single_choice_aria_pressed`. `sender_lists_devices_this_one_marked`. `removed_sender_resets`.
  - `clear_resets_and_focuses_field`. `count_and_clear_hidden_when_not_filtering`.
- `Feed.test.ts`: `onTotal_requests_count_and_reports`; `filtered_list_refreshes_newest_on_item_event`.
- `Shell.test.tsx`:
  - `slash_focuses_search_not_from_composer`. `filtering_hides_feed_and_clear_restores_scroll`.
  - `filters_apply_in_pinned`. `phone_search_button_opens_panel_and_close_clears`. `no_filter_bar_in_settings_or_machine`.
- `useUnreadBadge.test.tsx`: `title_counts_unread`. `app_badge_set_and_cleared`. `missing_api_and_rejection_are_quiet`.
- `web/e2e/search.spec.ts`:
  - "search finds an item older than the loaded pages": 60 items through the API; the oldest says `zebra-quartz`; searching shows exactly it and "1 item".
  - "a folder's file name is found".
  - "type chips and the sender select ask the server": Images, then Folders, then a second device as sender.
  - "an item sent while searching joins only if it matches, and the count follows".
  - "Clear brings back the feed, and the composer still sends".
  - "phone: Search opens the panel; closing it clears".
  - "Pinned filters too". Each test fails on any CSP console message, as `pinned.spec.ts` does.

Focused: `pnpm -C web test`, then `pnpm -C web e2e search` once Task 1 is merged.

---

### Task 5 — Docs, owner steps, version

`risk: low` · `model: sonnet` (the text is given by Tasks 1–4 and the lists below)

- **Version:** 0.7.0 with `uv version 0.7.0`.
- **`README.md`:** search, the chips and the sender select; `drop ls --search … --before …`; notification choices; badges.
- **`docs/SETUP.md`:**
  - H6 rollout: server first; then, on each machine, the client wheel for `--search` (agents and desktops need nothing).
  - Day-two: the start log line `search index: …`; `/me`'s `server.search`; `like` means slower but correct search; the index lives inside `drop.db` and is rebuilt on start.
- **`skills/drop/SKILL.md`:** `drop ls --search WORDS --json` and `--before`. Commands keep `--json` (lesson).
- **`CLAUDE.md`:** M6 built; `search.py` added to the layout; the rule "Search: the query is bound, FTS5 gets quoted phrases only, logs never carry it".
- **`docs/dev/lessons.md`:** remove the stale "`GET /items` takes only `before` and `limit`".
- **`docs/dev/backlog.md`:**
  - Close: M3 "`drop_list`'s `query` scans every live text" (FTS, or bounded only in `like` mode); M4 "no filter by sender" (the select lists the iPhone Shortcut); M4 "the switch's lines are wrong on a desktop browser" (the arrivals box is hidden there; the off line remains).
  - "Not started": M6 done.
  - Add "Not in this plan" and the decisions below.

---

## Rollout and command-line checks (controller, after the deploy)

**Order:**
1. Push: 0.7.0 deploys. It runs migration 0008 and builds the index on first start.
2. Reinstall the client wheel on lark-dev, lark-server, thinkpad-wsl, and on mf-pc and thinkpad through WSL interop. `drop doctor` on each. Agents may keep running 0.6.0 until then.

**Checks without the screen:**
- The server container's log (`docker compose logs` in the stack folder, `grep 'search index'`) shows `mode=fts rebuilt=True items=N ms=M`, with M under 5,000. After a restart it shows `rebuilt=False`.
- `drop ls --search <a word in a known item> --json` lists it. `drop ls --search '"' --json` exits 0 with no error. Nine words exit 5 with `bad_q` (a 422 is a refusal in `error_from_response`).
- Over T, `/api/v1/me`'s `server.search` reads `fts` (the CLI's token; `drop doctor --json` is enough if it prints `server`; otherwise the owner reads it in item 1).
- W cannot be reached without Access, so the zip length is covered by the tests and by owner item 4.

## Owner checklist

1. **Desktop search.** Type a word from an old item: it appears with "1 item". Clear brings the feed back where it was. Press `/` from anywhere outside the composer to focus the search.
2. **Chips and sender.** Images shows only pictures; From "iPhone Shortcut" shows only its items.
3. **Phone.** ⌕ opens the panel; the chips scroll sideways; closing it shows the whole feed again.
4. **Zip.** Download .zip of a folder: the browser shows its size and progress.
5. **Choices.** On the iPhone, untick "Items sent to this device". Send it a text "To:" it: no notification. Tick it again: the next one comes.
6. **Badges.** Send the iPhone two texts "To:" it. The Home Screen icon shows 2. Opening Drop and looking at both clears it. On a desktop, the tab reads "(2) Drop" until they are seen.

## Not in this plan

- Searching inside files (PDF or document text), relevance ranking, or highlighting matches. Results keep feed order.
- Search in the address (`#/?q=`), and saved searches.
- Filtering by a sender that has been removed (the select lists live devices). A `senders` route would add it.
- Unicode case folding in the `like` fallback (A to Z only); accent-insensitive search.
- Burst merging, and notifications for feed items not sent to this device.
- Changing another device's notification choices from Settings → Devices.
- Zip: local-time or extended timestamps, the Info-ZIP Unicode path field for old Windows Explorer, zipping a sub-folder, resumable (`Range`) zips.
- Unread state for items not addressed to this device (decision 8 of the interface spec stands).

---

## Decisions for the controller

1. **FTS5 `trigram` index, `LIKE` fallback, rebuilt at start rather than in a numbered migration** · alt: keep the existing `LIKE` only · if wrong: about 150 lines and an index of roughly 3× the text inside `drop.db`, or (the other way) every keystroke scans every text.
2. **Words are ANDed literal substrings; a word under 3 characters makes that search use `LIKE`** · alt: the whole query as one phrase (today's `drop_list`), or FTS word tokens with prefix matching · if wrong: "march invoice" finds "invoice for March" (wanted, I think); `drop_list`'s meaning widens.
3. **Index writes are explicit calls in four places, plus a prune in the purge, not SQL triggers** · alt: triggers on `items` · if wrong: a new write path can forget a call (the join still hides deleted items; the next start or purge cleans up). Triggers would name the `fts5` module and break deletes on a SQLite without it.
4. **The search is not in the address; it lives in the shell across Feed, Pinned and the preview** · alt: `#/?q=…` · if wrong: a reload loses the search.
5. **On the phone, closing the search panel clears the filters** · alt: keep them, with a marker on ⌕ · if wrong: the owner retypes a search after peeking at the full feed.
6. **The Files chip is `file,files`, pictures included** · alt: exclude pictures (needs a server "not image" filter) · if wrong: Files also lists photos.
7. **The sender select lists live devices only** · alt: a route listing every past sender · if wrong: items from a removed device cannot be filtered by sender.
8. **The count comes from `count=true`, asked again on each item event while filtering** · alt: no count, or "50+" · if wrong: one `COUNT` per item event while a filter is on.
9. **Two choices per device (arrivals, problems), both on by default, set only from that device** · alt: per subscription, or remotely from Settings → Devices · if wrong: setting a phone's choices needs the phone.
10. **Badges = this device's unread count (`/me`) on the app icon, the tab title and the phone bar; the push carries the same count** · alt: count every unseen item · if wrong: the badge stays 0 for items sent "To: Feed".
11. **Zip `Content-Length` by a dry run over zero bytes through the same writer** · alt: compute the size from the format; or send no length · if wrong: about 0.1 s of CPU per 100 MB zip (the analytic way risks a wrong length after a Python change).
12. **`drop ls --search` refuses a server older than 0.7.0** · alt: send `q` and trust · if wrong: one extra `/me` request per search.

All twelve are accepted as written (controller, pre-flight).

## Amendments by the controller

- **C1. Task reviews by risk.** Tasks 1 (parses the query) and 2 (serves files) get a task
  review. Tasks 3, 4 and 5 go straight to the final review.
- **C2. "Verify first", row 1: checked.** The production image's SQLite is 3.46.1 and creates
  and queries an FTS5 `trigram` table (in memory, 2026-12-15). Row 2 (where WebKit reads the
  badge) stays open until the owner's checklist, item 6.
- **C3. Shared web files.** Task 3 puts its `styles.css` block directly after the existing
  notification rules and edits only `PushInfo` and the push wording in `types.ts` and
  `deliveries.ts`. Task 4 appends its block at the end of `styles.css` and edits only
  `ItemPage` in `types.ts`. Neither reformats the files.
- **C4. Base.** M6 starts from 0.6.0 (`main` at 2fca792). The 0.6.1 hotfix for the Windows
  shortcuts is merged in before Task 5, which sets 0.7.0.
