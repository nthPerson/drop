#!/usr/bin/env bash
# Usage: needs-deploy.sh <commit before the push> <commit after the push>
# Prints "false" when every file the push changed is documentation (anything under docs/, or a
# Markdown file anywhere), otherwise "true". Whatever is unclear answers "true": a starting
# commit that is missing or not a full commit id (a new branch, a force push), a push that
# changed nothing, a file name git had to quote. A deploy too many restarts the app for a few
# seconds; a deploy too few leaves an old version running.
set -euo pipefail

before="${1:-}"
after="${2:-}"

if [[ ! "$before" =~ ^[0-9a-f]{40}$ ]] || [[ ! "$after" =~ ^[0-9a-f]{40}$ ]] \
  || ! git cat-file -e "$before^{commit}" 2>/dev/null \
  || ! git cat-file -e "$after^{commit}" 2>/dev/null; then
  echo true
  exit 0
fi

if ! files="$(git diff --name-only "$before" "$after" -- 2>/dev/null)" || [ -z "$files" ]; then
  echo true
  exit 0
fi

while IFS= read -r file; do
  case "$file" in
    docs/* | *.md) ;;
    *)
      echo true
      exit 0
      ;;
  esac
done <<<"$files"
echo false
