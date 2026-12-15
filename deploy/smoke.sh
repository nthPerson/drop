#!/usr/bin/env bash
# Outside-in smoke test. Usage: smoke.sh <public-origin> [cookie-string]
# Run from any machine where the origin resolves to Cloudflare. The optional cookie string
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

# "90 minutes", "2 hours": a number of seconds in the largest unit that keeps it at 2 or more.
span() {
  local s="$1"
  if [ "$s" -ge 172800 ]; then
    echo "$((s / 86400)) days"
  elif [ "$s" -ge 7200 ]; then
    echo "$((s / 3600)) hours"
  elif [ "$s" -ge 120 ]; then
    echo "$((s / 60)) minutes"
  else
    echo "$s seconds"
  fi
}

# Why Access turned the cookie away, as far as the cookie itself shows: one HINT line. It reads
# the token's claims here, on this machine (no signature check), and prints neither the cookie
# nor anything out of it. $1 is the Location Access answered with; its kid names the application.
cookie_hint() {
  local location="$1" name value payload claims exp type wanted now
  name="${cookie%%=*}"
  value="${cookie#*=}"
  if [ "$name" = "$cookie" ] || [ "$name" != CF_Authorization ]; then
    echo 'HINT the cookie must be named CF_Authorization: pass "CF_Authorization=<value>"'
    return
  fi
  if [ -z "$value" ]; then
    echo "HINT the cookie value is empty: the shell variable was empty or unset when this ran"
    return
  fi
  if [[ ! "$value" =~ ^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$ ]]; then
    echo "HINT the cookie value is not a whole token (three parts joined by dots): copy all of it"
    return
  fi
  payload="${value#*.}"
  payload="$(printf '%s' "${payload%%.*}" | tr '_-' '/+')"
  case $((${#payload} % 4)) in
    2) payload="$payload==" ;;
    3) payload="$payload=" ;;
  esac
  claims="$(printf '%s' "$payload" | base64 -d 2>/dev/null | tr -d '\000\n' || true)"
  exp="$(printf '%s' "$claims" | sed -nE 's/.*"exp"[[:space:]]*:[[:space:]]*([0-9]{1,12}).*/\1/p')"
  type="$(printf '%s' "$claims" | sed -nE 's/.*"type"[[:space:]]*:[[:space:]]*"([a-z]+)".*/\1/p')"
  if [ -z "$exp" ]; then
    echo "HINT the cookie value could not be read as an Access token: copy it again"
    return
  fi
  wanted="$(printf '%s' "$location" | sed -nE 's/.*[?&]kid=([0-9a-f]{64})([&#].*)?$/\1/p')"
  now="$(date +%s)"
  if [ "$type" = org ]; then
    echo "HINT this is the cookie of the Access team's own site (a name ending in" \
      "cloudflareaccess.com). In the browser's cookie list choose the site of the app itself" \
      "($origin) and copy CF_Authorization from there"
  elif [ "$exp" -le "$now" ]; then
    echo "HINT this cookie expired $(span "$((now - exp))") ago: sign in again and copy the new value"
  elif [ -n "$wanted" ] && [[ "$claims" != *"\"$wanted\""* ]]; then
    echo "HINT this cookie belongs to another Access application, not the one in front of $origin"
  else
    echo "HINT the cookie looks right for this application and has not expired, yet Access" \
      "refused it: sign in again and copy the new value (the session may have been revoked)"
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
      if [ "$status" = 302 ]; then
        # Access answered, not the app: the request never reached the origin.
        location="$(printf '%s\n' "$headers" | grep -iE '^location:' | tail -n 1 || true)"
        cookie_hint "${location#*:}"
      elif [ "$status" = 401 ] || [ "$status" = 403 ]; then
        echo "HINT Access let the request through and the app refused it: on the host," \
          "'docker compose logs app' has a line 'access denied: <reason>'"
      fi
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
