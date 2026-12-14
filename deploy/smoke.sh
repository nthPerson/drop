#!/usr/bin/env bash
# Outside-in smoke test. Usage: smoke.sh <public-origin> [cookie-string]
# Run from a machine on the plain internet, not through the tailnet. The optional cookie string
# (for example "CF_Authorization=...") enables the authenticated cache-header check; it is never
# printed.
set -euo pipefail

if [ "$#" -lt 1 ] || [ "$#" -gt 2 ] || [ -z "$1" ]; then
  echo "usage: $0 <public-origin> [cookie-string]" >&2
  exit 2
fi
origin="${1%/}"
cookie="${2:-}"
failed=0

pass() { echo "PASS $1"; }
fail() { echo "FAIL $1"; failed=1; }

# Unauthenticated request, redirects not followed: passes on a 302 whose Location is on
# cloudflareaccess.com.
check_redirect() {
  local path="$1" out code location
  if ! out="$(curl -sS --max-time 15 -o /dev/null -w '%{http_code} %{redirect_url}' "$origin$path" 2>&1)"; then
    fail "GET $path: request failed"
    return
  fi
  code="${out%% *}"
  location="${out#* }"
  if [ "$code" = 302 ] && [[ "$location" =~ ^https://([^/?#]*\.)?cloudflareaccess\.com([/?#]|$) ]]; then
    pass "GET $path redirects to Access"
  else
    fail "GET $path: expected 302 to cloudflareaccess.com, got $code"
  fi
}

check_redirect /
check_redirect /api/v1/items
check_redirect /healthz
check_redirect /readyz

if [ -z "$cookie" ]; then
  echo "SKIP authenticated check: no cookie given"
else
  if ! headers="$(curl -sS --max-time 15 -o /dev/null -D - --cookie "$cookie" "$origin/api/v1/me" 2>&1)"; then
    fail "GET /api/v1/me (authenticated): request failed"
  else
    headers="$(printf '%s' "$headers" | tr -d '\r')"
    status="$(printf '%s\n' "$headers" | awk 'toupper($1) ~ /^HTTP/ {s=$2} END {print s}')"
    if [ "$status" != 200 ]; then
      fail "GET /api/v1/me (authenticated): expected 200, got ${status:-none}"
    elif ! printf '%s\n' "$headers" | grep -qiE '^cache-control:[[:space:]]*private,[[:space:]]*no-store[[:space:]]*$'; then
      fail "GET /api/v1/me (authenticated): Cache-Control is not 'private, no-store'"
    elif printf '%s\n' "$headers" | grep -qiE '^cf-cache-status:[[:space:]]*HIT'; then
      fail "GET /api/v1/me (authenticated): CF-Cache-Status is HIT"
    else
      pass "GET /api/v1/me (authenticated) is private, no-store and not cached"
    fi
  fi
fi

exit "$failed"
