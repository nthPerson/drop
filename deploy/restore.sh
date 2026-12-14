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
# its own half-written temporary copy, drop.db.restoring.
#
# Environment overrides, for tests (production values are the defaults):
#   DROP_DATA_DIR  data directory                       (/srv/drop)
#   DROP_SUDO      prefix for file operations; may be empty (sudo)
#   DROP_DOCKER    docker command                       (docker)
#   DROP_DEPLOY    deploy script                        (<this directory>/deploy.sh)
#   DROP_OWNER     owner of restored files              (10001:10001)
#   DROP_STAMP     timestamp used in directory names    (current UTC time)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$SCRIPT_DIR"  # docker compose finds compose.yml and .env here
DATA="${DROP_DATA_DIR:-/srv/drop}"
DOCKER="${DROP_DOCKER:-docker}"
DEPLOY="${DROP_DEPLOY:-$SCRIPT_DIR/deploy.sh}"
OWNER="${DROP_OWNER:-10001:10001}"
STAMP="${DROP_STAMP:-$(date -u +%Y%m%dT%H%M%SZ)}"
read -r -a SUDO <<< "${DROP_SUDO-sudo}"

DB_FILES=(drop.db drop.db-wal drop.db-shm)

# Progress, for the failure report: validated -> stopped -> moved -> swapped
STAGE=validated
TAG=""
MOVED_TO=""
MODE=""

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

on_exit() {
  local rc=$?
  [ "$rc" -ne 0 ] || return 0
  [ "$STAGE" = validated ] && return 0   # refused before touching anything
  {
    echo
    echo "restore.sh FAILED (exit $rc) at stage: $STAGE"
    if [ "$MODE" = restore ]; then
      priv rm -f -- "$DATA/drop.db.restoring" 2>/dev/null || true  # our own temporary copy
    fi
    case "$STAGE" in
      stopped)
        echo "The app is stopped, but nothing was changed in $DATA."
        echo "Start the app again with: ./deploy.sh $TAG"
        ;;
      moved)
        echo "The app is stopped. The live database files were moved into $MOVED_TO"
        echo "and the restored database is not in place yet. To put the old state back and"
        echo "start it, run: ./restore.sh --undo $MOVED_TO $TAG"
        ;;
      swapped)
        echo "The restored database is in place; the old state is in $MOVED_TO"
        echo "To retry only the start, run: ./deploy.sh $TAG"
        echo "To put the old state back, run: ./restore.sh --undo $MOVED_TO $TAG"
        ;;
      undoing)
        echo "The app is stopped. An undo was in progress: database files may be split between"
        echo "$DATA, $MOVED_TO and $DATA/undone-$STAMP. Nothing was deleted; look in them,"
        echo "move the files back by hand, then run: ./deploy.sh $TAG"
        ;;
    esac
  } >&2
}
trap on_exit EXIT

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

new_dir() {  # a directory that must not exist yet
  [ ! -e "$1" ] && [ ! -L "$1" ] || die "$1 already exists; refusing to reuse it"
}

real_dir() {  # a real directory, not a symlink
  [ -d "$1" ] && [ ! -L "$1" ]
}

move_state_into() {  # move whichever of the three database files exist into directory $1
  local f
  priv mkdir -- "$1"
  for f in "${DB_FILES[@]}"; do
    if [ -e "$DATA/$f" ] || [ -L "$DATA/$f" ]; then
      priv mv -- "$DATA/$f" "$1/$f"
    fi
  done
}

stop_app() {
  (cd "$SCRIPT_DIR" && "$DOCKER" compose -f compose.yml stop app)
  STAGE=stopped
}

fix_ownership() {
  priv chown "$OWNER" -- "$DATA/drop.db"
  if [ -d "$DATA/blobs" ]; then priv chown -R "$OWNER" -- "$DATA/blobs"; fi
}

copy_blobs() {
  # Copy each blob file only if it is not there yet. Blob files are named after the hash of
  # their content, so one that exists is identical and must not be touched. A per-file test is
  # used instead of `cp -n` because the exit status of `cp -n` for skipped files differs between
  # coreutils versions.
  local src="$1/blobs" rel
  [ -d "$src" ] || { echo "snapshot has no blobs/; no blob files to copy"; return 0; }
  priv mkdir -p -- "$DATA/blobs"
  while IFS= read -r -d '' rel; do
    if [ ! -e "$DATA/blobs/$rel" ]; then
      priv mkdir -p -- "$(dirname "$DATA/blobs/$rel")"
      priv cp -a -- "$src/$rel" "$DATA/blobs/$rel.restoring"
      priv mv -- "$DATA/blobs/$rel.restoring" "$DATA/blobs/$rel"
    fi
  done < <(cd "$src" && find . -type f -print0 | sed -z 's|^\./||')
}

do_list() {
  local d
  [ -d "$DATA/snapshots" ] || return 0
  for d in "$DATA"/snapshots/*/; do
    d="${d%/}"
    if real_dir "$d" && [[ "$(basename "$d")" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] \
        && [ -f "$d/drop.db" ] && [ ! -L "$d/drop.db" ]; then
      basename "$d"
    fi
  done
}

do_restore() {
  MODE=restore
  local date="$1" snap
  [[ "$date" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || { echo "not a YYYY-MM-DD date: $date" >&2; usage; }
  snap="$DATA/snapshots/$date"
  real_dir "$snap" || die "no snapshot directory $snap (or it is a symlink)"
  [ -f "$snap/drop.db" ] && [ ! -L "$snap/drop.db" ] || die "$snap has no drop.db; it is incomplete"
  resolve_tag "${2:-}"
  MOVED_TO="$DATA/replaced-$STAMP"
  new_dir "$MOVED_TO"
  echo "restoring $snap, then starting tag $TAG; the live state goes to $MOVED_TO"

  stop_app
  priv cp -- "$snap/drop.db" "$DATA/drop.db.restoring"
  if command -v sqlite3 >/dev/null 2>&1; then
    [ "$(sqlite3 "$DATA/drop.db.restoring" 'PRAGMA quick_check;')" = ok ] \
      || die "the copy of the snapshot database failed its integrity check"
  else
    echo "notice: sqlite3 is not installed; skipping the integrity check of the copy"
  fi

  move_state_into "$MOVED_TO"
  STAGE=moved
  priv mv -- "$DATA/drop.db.restoring" "$DATA/drop.db"
  STAGE=swapped
  copy_blobs "$snap"
  fix_ownership
  "$DEPLOY" "$TAG"
  echo "restored snapshot $date on tag $TAG."
  echo "The previous state is kept in $MOVED_TO. To put it back: ./restore.sh --undo $MOVED_TO $TAG"
}

do_undo() {
  MODE=undo
  local given="${1:-}" dir data_real
  [ -n "$given" ] || usage
  dir="${given%/}"
  real_dir "$dir" || die "$given is not a directory (or is a symlink)"
  data_real="$(cd "$DATA" && pwd -P)"
  [ "$(cd "$(dirname "$dir")" && pwd -P)" = "$data_real" ] \
    || die "$given is not directly inside $DATA"
  case "$(basename "$dir")" in replaced-*) ;; *) die "$given is not named replaced-..." ;; esac
  [ -f "$dir/drop.db" ] && [ ! -L "$dir/drop.db" ] || die "$given has no drop.db"
  resolve_tag "${2:-}"
  local undone="$DATA/undone-$STAMP"
  new_dir "$undone"
  MOVED_TO="$dir"
  echo "undoing: putting $dir back, then starting tag $TAG; the current state goes to $undone"

  stop_app
  STAGE=undoing
  move_state_into "$undone"
  local f
  for f in "${DB_FILES[@]}"; do
    if [ -e "$dir/$f" ]; then priv mv -- "$dir/$f" "$DATA/$f"; fi
  done
  fix_ownership
  "$DEPLOY" "$TAG"
  echo "undone. The restored state (and any WAL beside it) is in $undone."
  echo "Blob files copied by the restore stay in place; the sweep collects any nothing uses."
}

[ "$#" -ge 1 ] || usage
case "$1" in
  --list) [ "$#" -eq 1 ] || usage; do_list ;;
  --undo) [ "$#" -ge 2 ] && [ "$#" -le 3 ] || usage; do_undo "$2" "${3:-}" ;;
  -*) usage ;;
  *) [ "$#" -le 2 ] || usage; do_restore "$1" "${2:-}" ;;
esac
