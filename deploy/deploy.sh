#!/usr/bin/env bash
# Usage: deploy.sh <image-tag>
set -euo pipefail

if [ "$#" -ne 1 ] || [ -z "$1" ]; then
  echo "usage: $0 <image-tag>" >&2
  exit 2
fi

cd "$(dirname "$0")"
if [ ! -f .env ]; then
  echo "deploy/.env is missing; copy .env.example and fill it in" >&2
  exit 2
fi

new_tag="$1"
compose=(docker compose -f compose.yml)

previous_tag="none"
cid="$("${compose[@]}" ps -q app 2>/dev/null || true)"
if [ -n "$cid" ]; then
  previous_image="$(docker inspect --format '{{.Config.Image}}' "$cid" 2>/dev/null || true)"
  previous_tag="${previous_image##*:}"
  previous_tag="${previous_tag:-none}"
fi
echo "previous tag: $previous_tag"

export DROP_TAG="$new_tag"
"${compose[@]}" pull
"${compose[@]}" stop app
up_ok=1
"${compose[@]}" up -d || up_ok=0

for _ in $(seq 1 30); do
  [ "$up_ok" = 1 ] || break
  cid="$("${compose[@]}" ps -q app)"
  status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$cid" 2>/dev/null || echo unknown)"
  if [ "$status" = "healthy" ]; then
    echo "app healthy on tag $new_tag (previous tag: $previous_tag)"
    exit 0
  fi
  sleep 2
done

echo "app not healthy after 60s on tag $new_tag; previous tag was: $previous_tag" >&2
exit 1
