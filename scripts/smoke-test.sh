#!/usr/bin/env bash
# Post-deploy smoke test for the DocAgent edge. Read-only: it makes HTTP
# requests and inspects container state, and changes nothing.
#
# It answers five questions, and a "no" to any of them fails the deploy:
#   1. Does the public hostname serve valid TLS (>= 1.2) on 443?
#   2. Does 80 redirect to HTTPS instead of serving content?
#   3. Is the health probe reachable? It lives on the plain-HTTP listener (80 -> 8080),
#      unauthenticated, in both edge implementations (apps/edge-auth/README.md, "Health");
#      on 443 every path sits behind forward-auth, so https://host/healthz is a 302 by design.
#   4. Is an anonymous request to a protected route denied - including one that
#      forges the Remote-* identity headers the proxy is supposed to strip?
#   5. Is 443/80 the only port any container publishes?
#
# TLS verification is never disabled. For an internal CA, pass --ca-bundle.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

HOSTNAME_ARG="${EDGE_PUBLIC_HOSTNAME:-}"
HEALTH_PATH="/healthz"
PROTECTED_PATH="/api/v1/documents"
CA_BUNDLE=""
RESOLVE_TO=""
TIMEOUT=15
JSON_OUTPUT=false
OUT_DIR=""
COMPOSE_PROJECT="docagent"

# Identity headers the edge must strip from every client request. Forging one
# must not change the authorization outcome.
SPOOF_HEADERS=(
  'Remote-User: smoke-forged'
  'Remote-Groups: platform_admin'
  'Remote-Email: smoke-forged@example.invalid'
  'X-Forwarded-User: smoke-forged'
  'X-Forwarded-Groups: platform_admin'
)

usage() {
  cat <<'TXT'
smoke-test.sh - post-deploy verification of the DocAgent edge

Usage:
  scripts/smoke-test.sh --host <public-hostname> [options]

Options:
  --help                 Show this help and exit 0. Touches nothing.
  --json                 Emit a machine-readable result on stdout (progress goes to stderr).
  --host NAME            Public hostname. Defaults to $EDGE_PUBLIC_HOSTNAME.
  --health-path PATH     Unauthenticated health route (default: /healthz).
  --protected-path PATH  Route that must deny an anonymous caller (default: /api/v1/documents).
  --ca-bundle FILE       Verify the server certificate against this CA bundle.
                         Use this for an internal CA. TLS verification is never disabled.
  --resolve-to IP        Pin the hostname to this address (curl --resolve). Useful on the
                         VPS itself, where hairpin NAT may not route the public address.
                         The certificate is still validated against the hostname.
  --timeout SECONDS      Per-request timeout (default: 15).
  --out-dir DIR          Write the JSON result to DIR/smoke-<utc-timestamp>.json as well.
  --project NAME         Compose project name for the port check (default: docagent).

Exit codes
  0  every check passed
  1  a check failed (the deploy is not healthy)
  2  misuse or a missing prerequisite (no hostname, curl absent)
  3  the environment is unavailable (the host does not answer at all)

This script prints status codes, header names and container names. It never
prints a cookie, a token, a response body or a query string.
TXT
}

CHECK_IDS=()
CHECK_STATUSES=()
CHECK_DETAILS=()
FAILURES=0

log() { printf '%s\n' "$*" >&2; }

record() {
  local id="$1" status="$2" detail="$3"
  CHECK_IDS+=("$id")
  CHECK_STATUSES+=("$status")
  CHECK_DETAILS+=("$detail")
  case "$status" in
    pass) log "  pass  ${id}  ${detail}" ;;
    fail)
      FAILURES=$((FAILURES + 1))
      log "  FAIL  ${id}  ${detail}"
      ;;
    *) log "  ${status}  ${id}  ${detail}" ;;
  esac
}

die_misuse() { log "error: $*"; log "run '${SCRIPT_NAME} --help'"; exit 2; }
die_env() { log "error: $*"; exit 3; }

join_unit() {
  local IFS=$'\x1f'
  printf '%s' "$*"
}

render_json() {
  local status="pass" ids statuses details
  [[ "$FAILURES" -gt 0 ]] && status="fail"
  ids="$(join_unit "${CHECK_IDS[@]+"${CHECK_IDS[@]}"}")"
  statuses="$(join_unit "${CHECK_STATUSES[@]+"${CHECK_STATUSES[@]}"}")"
  details="$(join_unit "${CHECK_DETAILS[@]+"${CHECK_DETAILS[@]}"}")"
  export _CHECK_IDS="$ids" _CHECK_STATUSES="$statuses" _CHECK_DETAILS="$details"
  python3 - "$SCRIPT_NAME" "$SCRIPT_VERSION" "$status" "$FAILURES" "$HOSTNAME_ARG" <<'PY'
import datetime, json, os, sys

name, version, status, failures, host = sys.argv[1:6]


def split(key):
    raw = os.environ.get(key, "")
    return raw.split("\x1f") if raw else []


print(json.dumps({
    "script": name,
    "version": version,
    "timestamp": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "host": host,
    "status": status,
    "failures": int(failures),
    "checks": [
        {"id": i, "status": s, "detail": d}
        for i, s, d in zip(split("_CHECK_IDS"), split("_CHECK_STATUSES"), split("_CHECK_DETAILS"))
    ],
}, indent=2))
PY
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --host) [[ $# -ge 2 ]] || die_misuse "--host needs a hostname"; HOSTNAME_ARG="$2"; shift 2 ;;
    --health-path) [[ $# -ge 2 ]] || die_misuse "--health-path needs a path"; HEALTH_PATH="$2"; shift 2 ;;
    --protected-path) [[ $# -ge 2 ]] || die_misuse "--protected-path needs a path"; PROTECTED_PATH="$2"; shift 2 ;;
    --ca-bundle) [[ $# -ge 2 ]] || die_misuse "--ca-bundle needs a file"; CA_BUNDLE="$2"; shift 2 ;;
    --resolve-to) [[ $# -ge 2 ]] || die_misuse "--resolve-to needs an IP"; RESOLVE_TO="$2"; shift 2 ;;
    --timeout) [[ $# -ge 2 ]] || die_misuse "--timeout needs seconds"; TIMEOUT="$2"; shift 2 ;;
    --out-dir) [[ $# -ge 2 ]] || die_misuse "--out-dir needs a directory"; OUT_DIR="$2"; shift 2 ;;
    --project) [[ $# -ge 2 ]] || die_misuse "--project needs a name"; COMPOSE_PROJECT="$2"; shift 2 ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

[[ -n "$HOSTNAME_ARG" ]] || die_misuse "no hostname: pass --host or set EDGE_PUBLIC_HOSTNAME"
[[ "$TIMEOUT" =~ ^[0-9]+$ ]] || die_misuse "--timeout must be an integer"
command -v curl >/dev/null 2>&1 || die_misuse "curl is required"
command -v python3 >/dev/null 2>&1 || die_misuse "python3 is required"
[[ -z "$CA_BUNDLE" || -r "$CA_BUNDLE" ]] || die_misuse "--ca-bundle is not readable: ${CA_BUNDLE}"

# Build the common curl argument list. TLS verification stays on; the only
# knobs are an extra CA bundle and an explicit address pin.
CURL_COMMON=(--silent --show-error --max-time "$TIMEOUT" --proto '=https' --tlsv1.2)
[[ -n "$CA_BUNDLE" ]] && CURL_COMMON+=(--cacert "$CA_BUNDLE")
[[ -n "$RESOLVE_TO" ]] && CURL_COMMON+=(--resolve "${HOSTNAME_ARG}:443:${RESOLVE_TO}")

CURL_PLAIN=(--silent --show-error --max-time "$TIMEOUT")
[[ -n "$RESOLVE_TO" ]] && CURL_PLAIN+=(--resolve "${HOSTNAME_ARG}:80:${RESOLVE_TO}")

log "${SCRIPT_NAME}: host=${HOSTNAME_ARG} timeout=${TIMEOUT}s"

# --- 0. reachability --------------------------------------------------------
if ! curl "${CURL_COMMON[@]}" --output /dev/null "https://${HOSTNAME_ARG}${HEALTH_PATH}" 2>/dev/null; then
  if ! curl "${CURL_COMMON[@]}" --output /dev/null "https://${HOSTNAME_ARG}/" 2>/dev/null; then
    # Distinguish "the gate failed" from "the host is not there at all".
    if ! curl --silent --max-time "$TIMEOUT" --output /dev/null "https://${HOSTNAME_ARG}/" 2>/dev/null; then
      die_env "https://${HOSTNAME_ARG}/ did not answer within ${TIMEOUT}s - environment unavailable"
    fi
  fi
fi

# --- 1. TLS -----------------------------------------------------------------
# curl has no write-out variable for the negotiated TLS version (`%{ssl_version}` is rejected as
# unknown and prints nothing, which made this check fail on every run), so the version is read
# from the verbose handshake line. It is only read when curl exits 0, i.e. after the handshake
# succeeded with verification on and the --tlsv1.2 floor applied.
tls_version=""
if tls_trace="$(curl "${CURL_COMMON[@]}" --verbose --output /dev/null "https://${HOSTNAME_ARG}/" 2>&1)"; then
  tls_version="$(sed -nE 's/.*SSL connection using (TLSv1\.[0-9]).*/\1/p' <<<"$tls_trace" | head -n 1)"
fi
case "$tls_version" in
  TLSv1.3|TLSv1.2) record edge-tls pass "negotiated ${tls_version}, certificate verified" ;;
  '') record edge-tls fail "TLS handshake failed or the certificate did not verify (verification is never disabled)" ;;
  *) record edge-tls fail "negotiated ${tls_version}, below the TLS 1.2 floor" ;;
esac

# --- 2. port 80 redirects ---------------------------------------------------
redirect_code="$(curl "${CURL_PLAIN[@]}" --output /dev/null --write-out '%{http_code}' "http://${HOSTNAME_ARG}/" 2>/dev/null || true)"
redirect_target="$(curl "${CURL_PLAIN[@]}" --output /dev/null --write-out '%{redirect_url}' "http://${HOSTNAME_ARG}/" 2>/dev/null || true)"
case "$redirect_code" in
  301|302|307|308)
    if [[ "$redirect_target" == https://* ]]; then
      record edge-http-redirect pass "80 answers ${redirect_code} to https"
    else
      record edge-http-redirect fail "80 answers ${redirect_code} but not to an https target"
    fi
    ;;
  *) record edge-http-redirect fail "80 answers ${redirect_code:-no response}, expected a redirect to https" ;;
esac

# --- 3. health probe --------------------------------------------------------
# Plain HTTP on purpose: see question 3 in the header.
health_code="$(curl "${CURL_PLAIN[@]}" --output /dev/null --write-out '%{http_code}' "http://${HOSTNAME_ARG}${HEALTH_PATH}" 2>/dev/null || true)"
if [[ "$health_code" == "200" ]]; then
  record edge-health pass "http ${HEALTH_PATH} -> 200"
else
  record edge-health fail "http ${HEALTH_PATH} -> ${health_code:-no response}, expected 200"
fi

# --- 4. anonymous access is denied -----------------------------------------
anon_code="$(curl "${CURL_COMMON[@]}" --output /dev/null --write-out '%{http_code}' "https://${HOSTNAME_ARG}${PROTECTED_PATH}" 2>/dev/null || true)"
case "$anon_code" in
  401|403|302|303|307) record auth-denies-anonymous pass "${PROTECTED_PATH} -> ${anon_code}" ;;
  2*) record auth-denies-anonymous fail "${PROTECTED_PATH} -> ${anon_code}: an anonymous caller was SERVED" ;;
  *) record auth-denies-anonymous fail "${PROTECTED_PATH} -> ${anon_code:-no response}, expected a denial" ;;
esac

# The proxy must set the identity headers itself from the forward-auth
# response. A forged header must change nothing.
spoof_args=()
for header in "${SPOOF_HEADERS[@]}"; do
  spoof_args+=(--header "$header")
done
spoof_code="$(curl "${CURL_COMMON[@]}" "${spoof_args[@]}" --output /dev/null --write-out '%{http_code}' "https://${HOSTNAME_ARG}${PROTECTED_PATH}" 2>/dev/null || true)"
case "$spoof_code" in
  401|403|302|303|307) record auth-ignores-forged-identity pass "forged Remote-*/X-Forwarded-* still -> ${spoof_code}" ;;
  2*) record auth-ignores-forged-identity fail "forged identity headers were HONOURED (${spoof_code}) - the edge is not stripping them" ;;
  *) record auth-ignores-forged-identity fail "forged identity request -> ${spoof_code:-no response}, expected a denial" ;;
esac

# --- 5. security headers ----------------------------------------------------
headers_file="$(mktemp)"
trap 'rm -f -- "$headers_file"' EXIT
curl "${CURL_COMMON[@]}" --dump-header "$headers_file" --output /dev/null "https://${HOSTNAME_ARG}/" 2>/dev/null || true
missing=()
for header in strict-transport-security x-content-type-options referrer-policy content-security-policy x-frame-options; do
  grep -qi "^${header}:" "$headers_file" || missing+=("$header")
done
if [[ ${#missing[@]} -eq 0 ]]; then
  record edge-security-headers pass "HSTS, nosniff, Referrer-Policy, CSP and X-Frame-Options present"
else
  record edge-security-headers fail "missing response header(s): ${missing[*]}"
fi
if grep -qi '^content-security-policy:.*frame-ancestors' "$headers_file"; then
  record edge-csp-frame-ancestors pass "CSP sets frame-ancestors"
else
  record edge-csp-frame-ancestors fail "CSP does not set frame-ancestors 'none'"
fi

# --- 6. only the edge publishes a port -------------------------------------
if command -v docker >/dev/null 2>&1 && docker ps >/dev/null 2>&1; then
  offenders=()
  while IFS=$'\t' read -r cname cports; do
    [[ -z "$cname" ]] && continue
    [[ -z "$cports" ]] && continue
    while IFS= read -r published; do
      [[ -z "$published" ]] && continue
      if [[ "$published" != "443" && "$published" != "80" ]]; then
        offenders+=("${cname}:${published}")
      elif [[ "$cname" != *edge-auth* ]]; then
        offenders+=("${cname}:${published} (only edge-auth may publish)")
      fi
    done < <(printf '%s' "$cports" | tr ',' '\n' | sed -nE 's/.*:([0-9]+)->.*/\1/p')
  done < <(docker ps --filter "label=com.docker.compose.project=${COMPOSE_PROJECT}" --format '{{.Names}}\t{{.Ports}}')
  if [[ ${#offenders[@]} -eq 0 ]]; then
    record no-extra-published-port pass "only edge-auth publishes 443/80"
  else
    record no-extra-published-port fail "unexpected published port(s): ${offenders[*]}"
  fi

  unhealthy=()
  # `migrations` is a one-shot: `Exited (0)` is its success state, the same rule the deploy job's
  # health wait applies. Any other exited container, or a non-zero exit, still fails.
  while IFS=$'\t' read -r cname cservice cstatus; do
    [[ -z "$cname" ]] && continue
    case "$cstatus" in
      *healthy*) [[ "$cstatus" == *unhealthy* ]] && unhealthy+=("${cname}:unhealthy") ;;
      Up*) : ;;
      "Exited (0)"*) [[ "$cservice" == "migrations" ]] || unhealthy+=("${cname}:${cstatus}") ;;
      *) unhealthy+=("${cname}:${cstatus}") ;;
    esac
  done < <(docker ps --all --filter "label=com.docker.compose.project=${COMPOSE_PROJECT}" --format '{{.Names}}\t{{.Label "com.docker.compose.service"}}\t{{.Status}}')
  if [[ ${#unhealthy[@]} -eq 0 ]]; then
    record containers-healthy pass "every container is up"
  else
    record containers-healthy fail "${unhealthy[*]}"
  fi
else
  record no-extra-published-port warn "docker is not reachable from here - the port check was not run"
fi

RESULT_JSON="$(render_json)"
if [[ -n "$OUT_DIR" ]]; then
  mkdir -p "$OUT_DIR"
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  printf '%s\n' "$RESULT_JSON" > "${OUT_DIR}/smoke-${stamp}.json"
  log "${SCRIPT_NAME}: result written to ${OUT_DIR}/smoke-${stamp}.json"
fi
[[ "$JSON_OUTPUT" == true ]] && printf '%s\n' "$RESULT_JSON"

if [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} smoke check(s) failed"
  exit 1
fi
log "${SCRIPT_NAME}: all smoke checks passed"
exit 0
