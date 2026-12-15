#!/usr/bin/env bash
# Outside-in smoke test. Usage: smoke.sh <public-origin> [cookie-string]
# Run from any machine where the origin resolves to Cloudflare. The optional cookie string
# (for example "CF_Authorization=...") enables the authenticated cache-header check; it is never
# printed. Set DROP_ACCESS_TEAM_DOMAIN (for example yourteam.cloudflareaccess.com) to require the
# redirect to go to exactly that Access team; unset, any cloudflareaccess.com host passes.
# Set DROP_MCP_ORIGIN (for example https://drop-mcp.example.com) to check the Claude connector's
# hostname as well: listener M answers there without Access in front of it.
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
mcp_origin="${DROP_MCP_ORIGIN:-}"
mcp_origin="${mcp_origin%/}"
if [ -n "$mcp_origin" ] && [[ ! "$mcp_origin" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?$ ]]; then
  echo "usage: DROP_MCP_ORIGIN must be the MCP hostname's origin alone, https://<host>[:<port>]" \
    "(for example https://drop-mcp.example.com), without /mcp or any other path" >&2
  exit 2
fi
failed=0

pass() { echo "PASS $1"; }
fail() { echo "FAIL $1"; failed=1; }

# The host a Location names, in lower case, or nothing. Only a plain host (letters, digits, dots,
# hyphens), an optional port, then a path, query, fragment or the end: userinfo ("a@b"),
# backslashes and anything else give nothing.
location_host() {
  if [[ "$1" =~ ^https://([A-Za-z0-9.-]+)(:[0-9]+)?([/?#]|$) ]]; then
    # shellcheck disable=SC2018,SC2019 # ASCII on purpose, as for $team above
    printf '%s' "${BASH_REMATCH[1]}" | tr 'A-Z' 'a-z'
  fi
}

# Unauthenticated request, redirects not followed: passes on a 302 whose Location is on
# cloudflareaccess.com.
check_redirect() {
  local path="$1" out code location host
  if ! out="$(curl -sS --max-time 15 -o /dev/null -w '%{http_code} %{redirect_url}' "$origin$path" 2>&1)"; then
    fail "GET $path: request failed"
    return
  fi
  code="${out%% *}"
  host="$(location_host "${out#* }")"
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

# --- The Claude connector's hostname: listener M, reached without Access ---------------------

# One request to M: a GET, or a POST when the arguments carry --data-raw. Sets m_code (000 when
# no answer came; m_rc is then curl's exit status), m_host (the host a redirect's Location names)
# and m_auth (the WWW-Authenticate header). Redirects are not followed, the body goes to
# /dev/null, and no Origin header is sent: M refuses one that is not Claude's.
mcp_request() {
  local path="$1" out headers
  shift
  m_code=000 m_rc=0 m_host="" m_auth=""
  out="$(curl -sS --max-time 10 -o /dev/null -D - -w '\n%{http_code} %{redirect_url}' \
    "$@" "$mcp_origin$path" 2>/dev/null)" || m_rc=$?
  [ "$m_rc" = 0 ] || return 0
  out="$(printf '%s' "$out" | tr -d '\r')"
  headers="${out%$'\n'*}"
  out="${out##*$'\n'}"
  m_code="${out%% *}"
  m_host="$(location_host "${out#* }")"
  m_auth="$(printf '%s\n' "$headers" |
    awk 'tolower($0) ~ /^www-authenticate:/ {sub(/^[^:]*:[ \t]*/, ""); v = $0} END {print v}')"
  if [ "$m_code" = 302 ] && { [[ "$m_host" =~ (^|\.)cloudflareaccess\.com$ ]] ||
    { [ -n "$team" ] && [ "$m_host" = "$team" ]; }; }; then
    behind_access=1
  fi
}

# What M answered, for a FAIL line: "401", "302 (to x.example)" or "no answer (curl exit 7)".
answered() {
  if [ "$m_code" = 000 ]; then
    echo "no answer (curl exit $m_rc)"
  else
    echo "$m_code${m_host:+ (to $m_host)}"
  fi
}

check_mcp() {
  local ping='{"jsonrpc":"2.0","id":1,"method":"ping"}' code1 code2
  behind_access=0

  mcp_request /mcp -H 'Content-Type: application/json' --data-raw "$ping"
  if [ "$m_code" = 401 ] && [[ "$m_auth" == Bearer* ]]; then
    pass "mcp-anonymous: POST /mcp without a token is 401 with a Bearer challenge"
  elif [ "$m_code" = 401 ]; then
    fail "mcp-anonymous: POST /mcp without a token is 401, but WWW-Authenticate is not Bearer"
  else
    fail "mcp-anonymous: POST /mcp without a token: expected 401, got $(answered)"
  fi

  # A token of the right shape (dropc_ and 43 x "A") that no connector holds.
  mcp_request /mcp -H 'Content-Type: application/json' \
    -H "Authorization: Bearer dropc_$(printf 'A%.0s' {1..43})" --data-raw "$ping"
  if [ "$m_code" = 401 ]; then
    pass "mcp-bad-token: POST /mcp with an unknown token is 401"
  else
    fail "mcp-bad-token: POST /mcp with an unknown token: expected 401, got $(answered)"
  fi

  mcp_request /
  code1="$(answered)"
  mcp_request /api/v1/items
  code2="$(answered)"
  if [ "$code1" = 404 ] && [ "$code2" = 404 ]; then
    pass "mcp-unrouted: GET / and GET /api/v1/items are 404"
  else
    fail "mcp-unrouted: expected 404 for GET / and GET /api/v1/items, got $code1 and $code2"
  fi

  mcp_request /healthz
  if [ "$m_code" = 200 ]; then
    pass "mcp-healthz: GET /healthz is 200"
  else
    fail "mcp-healthz: GET /healthz: expected 200, got $(answered)"
  fi

  if [ "$behind_access" = 1 ]; then
    echo "HINT the MCP hostname is behind Access; it needs a Bypass app (docs/SETUP.md, Part I)"
  fi
}

if [ -z "$mcp_origin" ]; then
  echo "SKIP mcp (DROP_MCP_ORIGIN not set)"
else
  check_mcp
fi

exit "$failed"
