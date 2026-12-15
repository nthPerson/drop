#!/usr/bin/env bash
# The one command the CI deploy key may run on the host. sshd starts it through a forced command
# (authorized_keys: command="/srv/drop-stack/ci-deploy.sh",restrict ...), so the request arrives
# in SSH_ORIGINAL_COMMAND and nothing else the client sends is run. By hand, pass the same words
# as arguments.
#
#   check  <commit> compose.yml=<sha256> deploy.sh=<sha256> restore.sh=<sha256> ci-deploy.sh=<sha256>
#   deploy <commit> compose.yml=<sha256> deploy.sh=<sha256> restore.sh=<sha256> ci-deploy.sh=<sha256>
#
# <commit> is the 40-character commit the image is tagged with. The four checksums are those of
# the stack files in that commit: when a copy here differs, nothing is changed (exit 3) and the
# files have to be copied by hand first. This command can pick which image runs and nothing else.
#
# deploy: pulls the image, runs deploy.sh, and when the new version does not come up healthy,
# deploys the version that was running before.
#
# Exit: 0 done; 2 bad request or broken stack directory; 3 stack files differ; 4 image could not
# be pulled (nothing changed); 5 new version unhealthy, previous version running again;
# 6 new version unhealthy and the previous one could not be brought back; 7 another deploy is
# running.
set -euo pipefail

FILES=(compose.yml deploy.sh restore.sh ci-deploy.sh)

say() { echo "ci-deploy: $*"; }
die() {
  local code="$1"
  shift
  echo "ci-deploy: $*" >&2
  exit "$code"
}

request="${SSH_ORIGINAL_COMMAND:-$*}"
sum='[0-9a-f]{64}'
shape="^(check|deploy) ([0-9a-f]{40}) compose\.yml=($sum) deploy\.sh=($sum) restore\.sh=($sum) ci-deploy\.sh=($sum)\$"
if [[ ! "$request" =~ $shape ]]; then
  die 2 "request not understood: expected 'check|deploy <commit> compose.yml=<sha256>" \
    "deploy.sh=<sha256> restore.sh=<sha256> ci-deploy.sh=<sha256>'"
fi
action="${BASH_REMATCH[1]}"
commit="${BASH_REMATCH[2]}"
wanted=("${BASH_REMATCH[3]}" "${BASH_REMATCH[4]}" "${BASH_REMATCH[5]}" "${BASH_REMATCH[6]}")

cd "$(dirname "$0")"
[ -f .env ] || die 2 ".env is missing in $(pwd)"

# One deploy at a time. The lock is this directory itself, so no lock file is left around.
exec 9<.
flock -n 9 || die 7 "another deploy is running"

differ=()
for i in "${!FILES[@]}"; do
  file="${FILES[$i]}"
  [ -f "$file" ] || die 2 "$file is missing in $(pwd)"
  have="$(sha256sum "$file")"
  [ "${have%% *}" = "${wanted[$i]}" ] || differ+=("$file")
done
if [ "${#differ[@]}" -gt 0 ]; then
  die 3 "stack files differ from commit $commit: ${differ[*]}. Nothing was changed. Copy them" \
    "from that commit into $(pwd) (docs/SETUP.md, step C3) and run the deploy again"
fi
say "stack files match commit $commit"
if [ "$action" = check ]; then
  exit 0
fi

compose=(docker compose -f compose.yml)

running_tag() {
  local cid image
  cid="$("${compose[@]}" ps -q app 2>/dev/null || true)"
  [ -n "$cid" ] || return 0
  image="$(docker inspect --format '{{.Config.Image}}' "$cid" 2>/dev/null || true)"
  case "$image" in
    *:*) echo "${image##*:}" ;;
  esac
}

previous="$(running_tag)"
say "running before: ${previous:-nothing}"

# Pulled first, so a commit without an image fails here with the old version untouched.
if ! DROP_TAG="$commit" "${compose[@]}" pull --quiet app; then
  die 4 "no image could be pulled for commit $commit. Nothing was changed"
fi

if ./deploy.sh "$commit"; then
  say "deployed $commit"
  exit 0
fi

say "commit $commit did not come up healthy"
"${compose[@]}" logs --no-log-prefix --tail 30 app 2>&1 | sed 's/^/ci-deploy: app log: /' || true

if [ -z "$previous" ] || [ "$previous" = "$commit" ]; then
  die 6 "there is no earlier version to go back to. The app is down"
fi
say "going back to $previous"
if ./deploy.sh "$previous"; then
  die 5 "commit $commit was not healthy; $previous is running again"
fi
die 6 "commit $commit was not healthy and $previous did not come back either. The app is down"
