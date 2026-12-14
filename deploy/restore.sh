#!/usr/bin/env bash
# Restore a Drop snapshot, or undo a restore. Run from /srv/drop-stack, next to deploy.sh, as your
# own user (not root): sudo is used only for file operations on the data directory.
#
#   ./restore.sh --list                          list complete snapshots
#   ./restore.sh <YYYY-MM-DD> [tag]              restore that day's snapshot
#   ./restore.sh --undo <replaced-dir> [tag]     put a previous state back
#
# This script never deletes a database file. Files that must get out of the way are moved into a
# new directory under the data directory: replaced-<UTC timestamp>/ (the live state before a
# restore) or undone-<UTC timestamp>/ (the state an undo displaces). The only thing it removes is
# its own temporary copy, drop.db.restoring. It does not roll back by itself: if it ends early
# for any reason (an error or Ctrl-C), it looks at the disk, prints where every database file is
# and prints the one next command that is safe in that state.
#
# Order of moves. A drop.db in the data directory is only ever there together with its own -wal
# and -shm, because SQLite would read a -wal it finds beside a drop.db as that database's journal:
#   - moving files OUT of the data directory: drop.db first, then -wal, then -shm. If this stops
#     part-way, the data directory has no drop.db, which is plainly incomplete (the report prints
#     the commands that put the moved files back). The other order would leave a drop.db without
#     its -wal, which looks like a normal database and silently lacks the transactions in that -wal.
#   - moving files INTO the data directory (undo): -wal, -shm, then drop.db last, for the same reason.
# These moves are a critical section: INT, TERM and HUP are held until it ends, and the mv
# commands run with those signals ignored, so an interruption cannot land between two moves.
#
# Blob files. The database a restore sets aside refers to blob files the snapshot's database
# knows nothing of, and the restored app's sweeps move such files out of the live store (to
# <data dir>/quarantine/). So, before the critical section, a restore hard-links the live blob
# store (not its tmp/) into replaced-<stamp>/blobs/: no extra space, and the files survive there.
# An undo links back, before its critical section, every file of replaced-.../blobs/ that the live
# store lacks, never replacing one. A failure in either step is reported like any failure before
# the moves: no database file has moved.
#
# Environment overrides, for tests (production values are the defaults):
#   DROP_DATA_DIR  data directory                       (/srv/drop)
#   DROP_SUDO      prefix for file operations; may be empty (sudo)
#   DROP_DOCKER    docker command                       (docker)
#   DROP_DEPLOY    deploy script                        (<this directory>/deploy.sh)
#   DROP_OWNER     owner of restored files              (10001:10001)
#   DROP_STAMP     timestamp used in directory names    (current UTC time)
set -euo pipefail

ORIG_PWD="$PWD"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$SCRIPT_DIR"  # docker compose finds compose.yml and .env here
DATA_GIVEN="${DROP_DATA_DIR:-/srv/drop}"
DOCKER="${DROP_DOCKER:-docker}"
DEPLOY="${DROP_DEPLOY:-$SCRIPT_DIR/deploy.sh}"
OWNER="${DROP_OWNER:-10001:10001}"
STAMP="${DROP_STAMP:-$(date -u +%Y%m%dT%H%M%SZ)}"
read -r -a SUDO <<< "${DROP_SUDO-sudo}"

DB_FILES=(drop.db drop.db-wal drop.db-shm)
INTO_ORDER=(drop.db-wal drop.db-shm drop.db)  # order for moving files into the data directory

# What the exit report needs. It reads the disk; these only say what was there to begin with.
DONE=0          # set by the last statement of a successful run
SIG_RC=0        # 130, 143 or 129 once INT, TERM or HUP has arrived
APP_STOPPING=0  # set just before the app is stopped
FILES_DONE=0    # every file step finished; only deploy.sh was left
RECORDED=0      # ORIG_D / ORIG_R hold what was there after the app stopped
PUT_BACK=0      # undo: linking blob files back into the live store has begun
ORIG_D=()       # database files in the data directory once the app was stopped
ORIG_R=()       # undo: database files in the replaced- directory at that moment
MODE="" TAG="" DATE="" DATA="" R="" U=""

usage() {
  cat >&2 <<'USAGE'
usage: restore.sh --list
       restore.sh <YYYY-MM-DD> [tag]
       restore.sh --undo <replaced-directory> [tag]
USAGE
  exit 2
}

die() { echo "restore.sh: $*" >&2; exit 1; }

priv() { ${SUDO[@]+"${SUDO[@]}"} "$@"; }

present() { [ -e "$1" ] || [ -L "$1" ]; }
regular() { [ -f "$1" ] && [ ! -L "$1" ]; }
real_dir() { [ -d "$1" ] && [ ! -L "$1" ]; }

has() {  # has <word> <list...>
  local x="$1" y
  shift
  for y in "$@"; do [ "$x" != "$y" ] || return 0; done
  return 1
}

files_in() {  # the database files present in directory $1
  local f
  for f in "${DB_FILES[@]}"; do
    if present "$1/$f"; then printf '%s\n' "$f"; fi
  done
}

normpath() {  # absolute form of $1 with //, /./ and trailing slashes removed; fails on ..
  local p="$1" out="" part parts
  case "$p" in *$'\n'*) return 1 ;; esac
  [[ "$p" == /* ]] || p="$ORIG_PWD/$p"
  IFS=/ read -r -a parts <<< "$p"
  for part in "${parts[@]}"; do
    case "$part" in
      '' | .) ;;
      ..) return 1 ;;
      *) out="$out/$part" ;;
    esac
  done
  printf '%s\n' "${out:-/}"
}

no_links_below_data() {  # refuse if any existing component of $1, from $DATA down, is a symlink
  local rest="${1#"$DATA"}" cur="$DATA" part parts
  case "$rest" in *$'\n'*) die "refusing a path with a newline in it" ;; esac
  IFS=/ read -r -a parts <<< "$rest"
  for part in "${parts[@]}"; do
    [ -n "$part" ] || continue
    cur="$cur/$part"
    if [ -L "$cur" ]; then die "$cur is a symlink; refusing to work through it"; fi
  done
}

# ---- signals and the exit report -----------------------------------------------------------

on_signal() { SIG_RC="$1"; exit "$1"; }
normal_traps() {
  trap 'on_signal 130' INT
  trap 'on_signal 143' TERM
  trap 'on_signal 129' HUP
}
held_traps() {  # record a signal, act on it when the critical section ends
  trap 'SIG_RC=130' INT
  trap 'SIG_RC=143' TERM
  trap 'SIG_RC=129' HUP
}
end_critical() {
  normal_traps
  if [ "$SIG_RC" -ne 0 ]; then on_signal "$SIG_RC"; fi
}

q() { printf '%q' "$1"; }
sudo_shown() { if [ "${#SUDO[@]}" -gt 0 ]; then printf '%q ' "${SUDO[@]}"; fi; }
deploy_cmd() {
  if [ "$DEPLOY" = "$SCRIPT_DIR/deploy.sh" ]; then printf './deploy.sh %s' "$(q "$TAG")"
  else printf '%s %s' "$(q "$DEPLOY")" "$(q "$TAG")"; fi
}
undo_cmd() { printf './restore.sh --undo %s %s' "$(q "$R")" "$(q "$TAG")"; }
mv_cmd() { printf '%smv -n -- %s %s' "$(sudo_shown)" "$(q "$1")" "$(q "$2")"; }

print_next() {  # the recommended next action: one command, chained with &&
  local c first=1
  echo "Next step. Run exactly this in $SCRIPT_DIR (one command; it stops at the first error):"
  echo
  for c in "$@"; do
    if [ "$first" = 1 ]; then printf '    %s' "$c"; first=0
    else printf ' \\\n      && %s' "$c"; fi
  done
  printf '\n\n'
}

list_files() {
  local d f any=0
  echo "Database files on disk now:"
  for d in "$DATA" "$R" "$U"; do
    [ -n "$d" ] || continue
    for f in "${DB_FILES[@]}"; do
      if present "$d/$f"; then echo "  $d/$f"; any=1; fi
    done
  done
  [ "$any" = 1 ] || echo "  (none)"
  echo
}

unrecognised() {
  echo "These files are not in a state this script can interpret, so it prints no command."
  echo "Do not start the app and do not run --undo. Nothing was deleted: look at the files listed"
  echo "above and put each drop.db back together with its own -wal and -shm before starting."
}

report_restore() {
  local moved=() f cmds=()
  if [ "$RECORDED" = 1 ]; then
    for f in "${ORIG_D[@]}"; do
      if present "$R/$f"; then moved+=("$f"); fi
    done
  fi
  if [ "$RECORDED" = 0 ] || { [ "${#ORIG_D[@]}" -gt 0 ] && [ "${#moved[@]}" -eq 0 ]; }; then
    for f in "${ORIG_D[@]}"; do present "$DATA/$f" || { unrecognised; return; }; done
    echo "The database files are where they were: nothing was changed. The app may be stopped."
    if [ -n "$R" ] && real_dir "$R/blobs"; then
      echo "$R holds no database file, only links to (or copies of) the live blob files; it can"
      echo "be deleted."
    fi
    print_next "$(deploy_cmd)"
  elif [ "${#moved[@]}" -lt "${#ORIG_D[@]}" ]; then
    for f in "${INTO_ORDER[@]}"; do
      has "$f" "${moved[@]}" || continue
      present "$DATA/$f" && { unrecognised; return; }
      cmds+=("$(mv_cmd "$R/$f" "$DATA/$f")")
    done
    echo "The live database files were only partly moved into $R."
    echo "Do not start the app and do not run --undo before they are back. The command below"
    echo "first moves them back where they came from, then starts the app on the unchanged state."
    print_next "${cmds[@]}" "$(deploy_cmd)"
  elif present "$DATA/drop.db"; then
    if [ "$FILES_DONE" = 1 ]; then
      echo "The restore is complete on disk: the restored database is in place and the previous"
      echo "state is in $R. Only starting the app did not finish."
      print_next "$(deploy_cmd)"
      echo "(The previous state stays in $R; $(undo_cmd) puts it back.)"
    elif [ "${#ORIG_D[@]}" -eq 0 ]; then
      echo "The restored database is in place, but copying blob files or fixing ownership did"
      echo "not finish. The data directory had no database before; run the restore again."
      print_next "./restore.sh $DATE $(q "$TAG")"
    else
      echo "The restored database is in place, but copying blob files or fixing ownership did"
      echo "not finish. The previous state is complete in $R; the command below puts it back."
      print_next "$(undo_cmd)"
    fi
  else
    for f in "${DB_FILES[@]}"; do present "$DATA/$f" && { unrecognised; return; }; done
    if [ "${#ORIG_D[@]}" -eq 0 ]; then
      echo "The data directory had no database and still has none; run the restore again."
      print_next "./restore.sh $DATE $(q "$TAG")"
    else
      echo "All the live database files are in $R and the restored copy is not in place."
      echo "The command below puts the previous state back."
      print_next "$(undo_cmd)"
    fi
  fi
}

report_undo() {
  local f set_aside=() back=() cmds=()
  if [ "$RECORDED" = 1 ]; then
    for f in "${ORIG_D[@]}"; do
      if [ -n "$U" ] && present "$U/$f"; then set_aside+=("$f"); fi
    done
  fi
  if [ "$RECORDED" = 0 ] || { [ "${#ORIG_D[@]}" -gt 0 ] && [ "${#set_aside[@]}" -eq 0 ]; }; then
    for f in "${ORIG_D[@]}"; do present "$DATA/$f" || { unrecognised; return; }; done
    for f in "${ORIG_R[@]}"; do present "$R/$f" || { unrecognised; return; }; done
    echo "The database files are where they were: nothing was changed. The app may be stopped."
    if [ "$PUT_BACK" = 1 ]; then
      echo "Some blob files may already be linked back from $R into $DATA/blobs; that is harmless."
    fi
    print_next "$(deploy_cmd)"
    return
  fi
  if [ "${#set_aside[@]}" -lt "${#ORIG_D[@]}" ]; then
    for f in "${INTO_ORDER[@]}"; do
      has "$f" "${set_aside[@]}" || continue
      present "$DATA/$f" && { unrecognised; return; }
      cmds+=("$(mv_cmd "$U/$f" "$DATA/$f")")
    done
    echo "The current database files were only partly moved into $U."
    echo "Do not start the app and do not run --undo before they are back. The command below"
    echo "first moves them back where they came from, then starts the app on the unchanged state."
    print_next "${cmds[@]}" "$(deploy_cmd)"
    return
  fi
  for f in "${ORIG_R[@]}"; do
    if ! present "$R/$f"; then back+=("$f"); fi
  done
  for f in "${back[@]}"; do present "$DATA/$f" || { unrecognised; return; }; done
  if [ "${#back[@]}" -eq 0 ]; then
    for f in "${DB_FILES[@]}"; do present "$DATA/$f" && { unrecognised; return; }; done
    echo "The current database files are all in ${U:-(nothing to set aside)}; the previous state is"
    echo "still complete in $R. Running the undo again finishes the job."
    print_next "$(undo_cmd)"
  elif [ "${#back[@]}" -lt "${#ORIG_R[@]}" ]; then
    for f in "${back[@]}"; do cmds+=("$(mv_cmd "$DATA/$f" "$R/$f")"); done
    echo "The previous database files were only partly moved back from $R."
    echo "Do not start the app before they are together. The command below first moves them back"
    echo "where they came from, then runs the undo again, which finishes the job."
    print_next "${cmds[@]}" "$(undo_cmd)"
  elif [ "$FILES_DONE" = 1 ]; then
    echo "The undo is complete: the previous database files are in place in $DATA."
    echo "Only starting the app did not finish; nothing else is needed."
    print_next "$(deploy_cmd)"
  else
    local present_files=()
    for f in "${DB_FILES[@]}"; do present "$DATA/$f" && present_files+=("$DATA/$f"); done
    cmds=("$(sudo_shown)chown -h $(q "$OWNER") --$(printf ' %q' "${present_files[@]}")")
    if real_dir "$DATA/blobs"; then
      cmds+=("$(sudo_shown)chown -R $(q "$OWNER") -- $(q "$DATA/blobs")")
    fi
    echo "The previous database files are in place in $DATA, but fixing ownership did not finish."
    print_next "${cmds[@]}" "$(deploy_cmd)"
  fi
}

on_exit() {
  local rc=$?
  set +e
  trap '' INT TERM HUP  # the report itself is not interrupted
  [ "$SIG_RC" -eq 0 ] || rc="$SIG_RC"
  if [ "$DONE" != 1 ]; then
    if [ "$APP_STOPPING" != 1 ]; then
      if [ "$SIG_RC" -ne 0 ]; then
        echo "restore.sh: interrupted (exit $rc) before anything was changed." >&2
      fi
    else
      {
        if [ "$MODE" = restore ] && present "$DATA/drop.db.restoring"; then
          priv rm -f -- "$DATA/drop.db.restoring" </dev/null 2>/dev/null  # its own temporary copy
        fi
        echo
        if [ "$SIG_RC" -ne 0 ]; then
          echo "restore.sh: INTERRUPTED (exit $rc). The $MODE did not complete."
        else
          echo "restore.sh: FAILED (exit $rc). The $MODE did not complete."
        fi
        list_files
        if [ "$MODE" = restore ]; then report_restore; else report_undo; fi
        if [ "$MODE" = restore ] && present "$DATA/drop.db.restoring"; then
          echo "The temporary copy $DATA/drop.db.restoring could not be removed. It is only a"
          echo "copy of the snapshot; remove it before the next restore: $(sudo_shown)rm -- $(q "$DATA/drop.db.restoring")"
        fi
        echo "Nothing was deleted."
      } >&2
    fi
  fi
  exit "$rc"
}
trap on_exit EXIT
normal_traps

# ---- steps ---------------------------------------------------------------------------------

setup_data() {
  DATA="$(normpath "$DATA_GIVEN")" || die "cannot use the data directory '$DATA_GIVEN'"
  real_dir "$DATA" || die "the data directory $DATA is missing or is a symlink"
}

resolve_tag() {
  if [ -n "${1:-}" ]; then
    TAG="$1"
    return
  fi
  local cid image
  cid="$("$DOCKER" compose -f compose.yml ps -a -q app 2>/dev/null | head -n 1 || true)"
  [ -n "$cid" ] || die "cannot find the app container to read its tag; pass the tag: $0 ... <tag>"
  image="$("$DOCKER" inspect --format '{{.Config.Image}}' "$cid" 2>/dev/null || true)"
  case "${image##*/}" in
    *:*) TAG="${image##*:}" ;;
    *) die "cannot read a tag from the app container's image '$image'; pass the tag: $0 ... <tag>" ;;
  esac
  [ -n "$TAG" ] || die "empty tag; pass the tag explicitly"
}

check_live_files() {  # the data directory's database files must be interpretable
  local f
  for f in "${DB_FILES[@]}"; do
    if present "$DATA/$f" && ! regular "$DATA/$f"; then die "$DATA/$f is not a regular file"; fi
  done
  if ! present "$DATA/drop.db" && { present "$DATA/drop.db-wal" || present "$DATA/drop.db-shm"; }; then
    die "$DATA has a drop.db-wal or drop.db-shm but no drop.db, so it cannot tell which database
they belong to. If a restore or undo stopped part-way, its report printed the commands that put
the files back. Nothing was changed."
  fi
}

prime_sudo() {  # ask for the sudo password now, while the app is still running
  if [ "${#SUDO[@]}" -gt 0 ]; then priv true || die "sudo did not work; nothing was changed"; fi
}

stop_app() {
  APP_STOPPING=1
  "$DOCKER" compose -f compose.yml stop app
}

record_state() {
  mapfile -t ORIG_D < <(files_in "$DATA")
  if [ -n "$R" ] && [ "$MODE" = undo ]; then mapfile -t ORIG_R < <(files_in "$R"); fi
  RECORDED=1
}

move() {  # move one file; never replaces anything; the mv ignores INT, TERM and HUP
  if present "$2"; then die "$2 already exists; refusing to replace it"; fi
  ( trap '' INT TERM HUP; priv mv -n -- "$1" "$2" ) </dev/null
}

uri_path() {  # escape the characters that end a path inside an SQLite URI
  local p="$1"
  p="${p//%/%25}"; p="${p//\?/%3f}"; p="${p//#/%23}"
  printf '%s' "$p"
}

sqlite3_ro() {  # run SQL $2 on URI $1; -init /dev/null keeps ~/.sqliterc from changing the output
  sqlite3 -batch -init /dev/null -noheader -list -readonly "$1" "$2" 2>&1 </dev/null
}

check_copy() {
  # Run as the owner's user on a root-owned copy in a directory that user cannot write. The URI
  # opens it read-only and immutable, so SQLite needs no -wal or -shm file even though snapshots
  # are WAL databases. "Could not run" is a notice; a failed check refuses before anything moves.
  # The copy must also have the application's schema: every real snapshot records at least one
  # migration in schema_version. An empty file is refused even when sqlite3 cannot run.
  local f="$1" out uri
  [ -s "$f" ] || die "the copy of the snapshot database is empty"
  if ! command -v sqlite3 >/dev/null 2>&1; then
    echo "notice: sqlite3 is not installed; the copy was not checked"
    return 0
  fi
  out="$(sqlite3_ro 'file:/dev/null?mode=ro&immutable=1' 'PRAGMA quick_check;')" || true
  if [ "$out" != ok ]; then
    echo "notice: this sqlite3 could not run a read-only check here; the copy was not checked"
    return 0
  fi
  if [ ! -r "$f" ]; then
    echo "notice: $f is not readable by $(id -un); the copy was not checked"
    return 0
  fi
  uri="file:$(uri_path "$f")?mode=ro&immutable=1"
  out="$(sqlite3_ro "$uri" 'PRAGMA quick_check;')" || true
  [ "$out" = ok ] || die "the copy of the snapshot database failed its integrity check: $(head -n 3 <<< "$out")"
  out="$(sqlite3_ro "$uri" 'SELECT count(*) FROM schema_version;')" || true
  [[ "$out" =~ ^[1-9][0-9]*$ ]] \
    || die "the copy of the snapshot database has no Drop schema (no migration recorded): $(head -n 3 <<< "$out")"
  echo "integrity check of the copy: ok"
}

fix_ownership() {
  local f files=()
  for f in "${DB_FILES[@]}"; do
    if present "$DATA/$f"; then files+=("$DATA/$f"); fi
  done
  priv chown -h "$OWNER" -- "${files[@]}"
  if real_dir "$DATA/blobs"; then priv chown -R "$OWNER" -- "$DATA/blobs"; fi
}

copy_blobs() {
  # Copy each blob file only if it is not there yet. Blob files are named after the hash of
  # their content, so one that exists is identical and must not be touched. A per-file test is
  # used instead of `cp -n` because the exit status of `cp -n` for skipped files differs between
  # coreutils versions. Nothing is written through a symlink.
  local src="$1/blobs" rel dst
  [ -d "$src" ] || { echo "snapshot has no blobs/; no blob files to copy"; return 0; }
  no_links_below_data "$DATA/blobs"
  priv mkdir -p -- "$DATA/blobs"
  while IFS= read -r -d '' rel; do
    dst="$DATA/blobs/$rel"
    no_links_below_data "$dst"
    if [ ! -e "$dst" ]; then
      priv mkdir -p -- "$(dirname "$dst")"
      no_links_below_data "$dst.restoring"
      priv cp -a -- "$src/$rel" "$dst.restoring"
      priv mv -- "$dst.restoring" "$dst"
    fi
  done < <(cd "$src" && find . -type f -print0 | sed -z 's|^\./||')
}

link_blobs() {
  # Hard-link the live blob store, except tmp/, into $R/blobs in one call; copy instead if linking
  # does not work at all. Links that were made but reported a failure are not mixed with copies:
  # that refuses, before any database file has moved.
  local entries=()
  real_dir "$DATA/blobs" || return 0
  mapfile -d '' -t entries < <(find "$DATA/blobs" -mindepth 1 -maxdepth 1 ! -name tmp -print0)
  [ "${#entries[@]}" -gt 0 ] || return 0
  priv mkdir -- "$R/blobs"
  if priv cp -al -- "${entries[@]}" "$R/blobs/" </dev/null; then
    echo "linked the live blob files into $R/blobs"
    return 0
  fi
  if [ -n "$(find "$R/blobs" -mindepth 1 -print -quit)" ]; then
    die "linking the live blob files into $R/blobs failed part-way"
  fi
  echo "notice: hard links did not work here; copying the live blob files into $R/blobs instead"
  priv cp -a -- "${entries[@]}" "$R/blobs/" </dev/null
}

put_back_blobs() {
  # Link back each file of $R/blobs that the live store lacks (the restored app's sweep may have
  # moved it to quarantine), so every file the undone database refers to is there again. An
  # existing file is never replaced: blob files are named after their content. A link that does
  # not work is replaced by a copy (through a temporary name, then a rename).
  local src="$R/blobs" rel dst
  real_dir "$src" || return 0
  while IFS= read -r -d '' rel; do
    dst="$DATA/blobs/$rel"
    no_links_below_data "$dst"
    if present "$dst"; then continue; fi
    PUT_BACK=1
    priv mkdir -p -- "$(dirname "$dst")"
    if ! priv ln -- "$src/$rel" "$dst" </dev/null && ! present "$dst"; then
      no_links_below_data "$dst.restoring"
      priv cp -a -- "$src/$rel" "$dst.restoring"
      priv mv -- "$dst.restoring" "$dst"
    fi
  done < <(cd "$src" && find . -type f -print0 | sed -z 's|^\./||')
}

do_list() {
  local d
  setup_data
  real_dir "$DATA/snapshots" || return 0
  for d in "$DATA"/snapshots/*/; do
    d="${d%/}"
    if real_dir "$d" && [[ "$(basename "$d")" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] \
        && regular "$d/drop.db"; then
      basename "$d"
    fi
  done
}

validate_restore() {
  local snap="$DATA/snapshots/$DATE"
  real_dir "$DATA/snapshots" || die "no snapshots directory $DATA/snapshots (or it is a symlink)"
  real_dir "$snap" || die "no snapshot directory $snap (or it is a symlink)"
  regular "$snap/drop.db" || die "$snap has no drop.db; it is incomplete"
  if present "$snap/blobs"; then real_dir "$snap/blobs" || die "$snap/blobs is not a directory"; fi
  if present "$DATA/blobs"; then
    real_dir "$DATA/blobs" || die "$DATA/blobs is not a directory"
    [ -z "$(find "$DATA/blobs" -type l -print -quit)" ] \
      || die "$DATA/blobs contains a symlink; refusing to copy blob files through it"
  fi
  check_live_files
  if present "$DATA/drop.db.restoring"; then
    die "$DATA/drop.db.restoring is left over from an earlier run. It is only a temporary copy;
remove it, then run this again: $(sudo_shown)rm -- $(q "$DATA/drop.db.restoring")"
  fi
  if present "$R"; then die "$R already exists; refusing to reuse it"; fi
}

do_restore() {
  MODE=restore
  DATE="$1"
  [[ "$DATE" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || { echo "not a YYYY-MM-DD date: $DATE" >&2; usage; }
  setup_data
  R="$DATA/replaced-$STAMP"
  local snap="$DATA/snapshots/$DATE" f
  validate_restore
  resolve_tag "${2:-}"
  prime_sudo
  echo "restoring $snap, then starting tag $TAG; the live state goes to $R"

  stop_app
  validate_restore  # again: now nothing else can change the data directory
  record_state
  priv cp -- "$snap/drop.db" "$DATA/drop.db.restoring"
  check_copy "$DATA/drop.db.restoring"
  priv mkdir -- "$R"
  link_blobs  # before the critical section: a failure here has moved no database file

  held_traps  # critical section: drop.db first (see the header)
  for f in "${DB_FILES[@]}"; do
    if has "$f" "${ORIG_D[@]}"; then move "$DATA/$f" "$R/$f"; fi
  done
  move "$DATA/drop.db.restoring" "$DATA/drop.db"
  end_critical

  copy_blobs "$snap"
  fix_ownership
  FILES_DONE=1
  "$DEPLOY" "$TAG"
  echo "restored snapshot $DATE on tag $TAG."
  echo "The previous state is kept in $R. To put it back: ./restore.sh --undo $R $TAG"
  echo "$R holds the earlier database and links to the blob files it refers to: they take no"
  echo "extra space until files are removed from the live store, and deleting $R is what finally"
  echo "releases them."
  DONE=1
}

validate_undo() {
  local f
  case "$(basename "$R")" in replaced-?*) ;; *) die "$R is not named replaced-..." ;; esac
  [ "$(dirname "$R")" = "$DATA" ] || die "$R is not directly inside $DATA"
  real_dir "$R" || die "$R is not a directory (or is a symlink)"
  regular "$R/drop.db" || die "$R has no drop.db, so there is no database to put back"
  for f in "${DB_FILES[@]}"; do
    if present "$R/$f" && ! regular "$R/$f"; then die "$R/$f is not a regular file"; fi
  done
  if present "$R/blobs"; then real_dir "$R/blobs" || die "$R/blobs is not a directory"; fi
  if present "$DATA/blobs"; then
    real_dir "$DATA/blobs" || die "$DATA/blobs is not a directory"
    [ -z "$(find "$DATA/blobs" -type l -print -quit)" ] \
      || die "$DATA/blobs contains a symlink; refusing to link blob files back through it"
  fi
  check_live_files
  if present "$U"; then die "$U already exists; refusing to reuse it"; fi
}

do_undo() {
  MODE=undo
  local given="$1" f
  [ -n "$given" ] || usage
  setup_data
  R="$(normpath "$given")" || die "cannot use '$given': give the path without '..'"
  U="$DATA/undone-$STAMP"
  validate_undo
  resolve_tag "${2:-}"
  prime_sudo
  echo "undoing: putting $R back, then starting tag $TAG; the current state goes to $U"

  stop_app
  validate_undo  # again: now nothing else can change the data directory
  record_state
  put_back_blobs  # before the critical section: a failure here has moved no database file
  if [ "${#ORIG_D[@]}" -gt 0 ]; then
    priv mkdir -- "$U"
  else
    echo "the data directory has no database files; nothing to set aside"
    U=""
  fi

  held_traps  # critical section: out of the data directory drop.db first, into it drop.db last
  for f in "${DB_FILES[@]}"; do
    if has "$f" "${ORIG_D[@]}"; then move "$DATA/$f" "$U/$f"; fi
  done
  for f in "${INTO_ORDER[@]}"; do
    if has "$f" "${ORIG_R[@]}"; then move "$R/$f" "$DATA/$f"; fi
  done
  end_critical

  fix_ownership
  FILES_DONE=1
  "$DEPLOY" "$TAG"
  echo "undone. The state you undid (and any WAL beside it) is in ${U:-(nothing was set aside)}."
  echo "Blob files missing from the live store were linked back from $R. Blob files the restore"
  echo "copied stay in place; the sweep moves any that nothing uses to $DATA/quarantine."
  DONE=1
}

[ "$#" -ge 1 ] || usage
case "$1" in
  --list) [ "$#" -eq 1 ] || usage; do_list; DONE=1 ;;
  --undo) if [ "$#" -lt 2 ] || [ "$#" -gt 3 ]; then usage; fi; do_undo "$2" "${3:-}" ;;
  -*) usage ;;
  *) [ "$#" -le 2 ] || usage; do_restore "$1" "${2:-}" ;;
esac
