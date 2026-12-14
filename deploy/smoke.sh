#!/usr/bin/env bash
# Outside-in smoke test. Usage: smoke.sh <public-origin> [cookie-string]
# Run from a machine on the plain internet, not through the tailnet. The optional cookie string
# (for example "CF_Authorization=...") enables the authenticated cache-header check; it is never
# printed. Set DROP_ACCESS_TEAM_DOMAIN (for example yourteam.cloudflareaccess.com) to require the
# redirect to go to exactly that Access team; unset, any cloudflareaccess.com host passes.
set -euo pipefail

if [ "$#" -lt 1 ] || [ "$#" -gt 2 ] || [ -z "$1" ]; then
  echo "usage: $0 <public-origin> [cookie-string]" >&2
  exit 2
fi
origin="${1%/}"
cookie="${2:-}"
# Host names compare in ASCII on purpose: [:upper:]/[:lower:] would follow the locale.
# shellcheck disable=SC2018,SC2019
team="$(printf '%s' "${DROP_ACCESS_TEAM_DOMAIN:-}" | tr 'A-Z' 'a-z')"
failed=0

pass() { echo "PASS $1"; }
fail() { echo "FAIL $1"; failed=1; }

# Unauthenticated request, redirects not followed: passes on a 302 whose Location is on
# cloudflareaccess.com.
check_redirect() {
  local path="$1" out code location host
  if ! out="$(curl -sS --max-time 15 -o /dev/null -w '%{http_code} %{redirect_url}' "$origin$path" 2>&1)"; then
    fail "GET $path: request failed"
    return
  fi
  code="${out%% *}"
  location="${out#* }"
  host=""
  # Only a plain host (letters, digits, dots, hyphens), an optional port, then a path, query,
  # fragment or the end. Userinfo ("a@b"), backslashes and anything else do not parse: FAIL.
  if [[ "$location" =~ ^https://([A-Za-z0-9.-]+)(:[0-9]+)?([/?#]|$) ]]; then
    # shellcheck disable=SC2018,SC2019 # ASCII on purpose, as for $team above
    host="$(printf '%s' "${BASH_REMATCH[1]}" | tr 'A-Z' 'a-z')"
  fi
  if [ "$code" = 302 ] && [ -n "$team" ] && [ "$host" = "$team" ]; then
    pass "GET $path redirects to the Access login of $team"
  elif [ "$code" = 302 ] && [ -z "$team" ] && [[ "$host" =~ (^|\.)cloudflareaccess\.com$ ]]; then
    pass "GET $path redirects to Access"
  else
    fail "GET $path: expected 302 to ${team:-cloudflareaccess.com}, got $code ${host:+(host $host)}"
  fi
}

[ -n "$team" ] || echo "NOTE Access team not checked: set DROP_ACCESS_TEAM_DOMAIN to verify it"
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
