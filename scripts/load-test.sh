#!/usr/bin/env bash
# Multi-tenant load profile: ramp arrival rate, publish P50/P95/P99 and the saturation point.
#
# MUTATES A TARGET: it creates real jobs for (synthetic) tenants, so it requires --yes and a
# named non-production --target, and it refuses a production target outright.
#
# How this generator caps itself, so it cannot breach the 8 GB budget and corrupt its own
# measurement (infra/capacity/budget.md section 1):
#   1. It refuses to run on the host under test. If the compose project is running locally, the
#      generator and the system under test share the same 4 vCPU and 8192 MiB, and every
#      percentile measures that contention instead of the platform. Running it there needs
#      --on-host-under-test, and then:
#   2. --max-rss-mb becomes mandatory and is enforced with `ulimit -v` in the generator's own
#      subshell. It may not exceed the headroom computed from budget.md (host RAM - committed
#      total - free-RAM floor): the ceiling is read from the contract, never chosen here.
#   3. The generator runs at `nice 19`. CPU priority belongs to the API (infra/README.md
#      section 5), including while the API is being measured.
#   4. In-flight requests are bounded by --max-inflight, so memory is bounded by
#      in-flight x payload instead of by the arrival rate.
#   5. Latency samples live in a fixed-size reservoir (--max-samples): memory is flat in the
#      run length, and a stage whose samples were truncated says so.
#   6. Free system RAM is checked between stages. Falling below the floor aborts the run as a
#      gate failure - the platform should have refused work before the host ran out.
#   7. A stage where the generator could not keep up is marked generator_limited and is never
#      reported as the platform's saturation point.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
CONFIRMED=false
TARGET=""
TENANTS=()
API_BASE_URL=""
SUBMIT_PATH="/api/v1/documents"
COMPOSE_PROJECT="docagent"
RATE_START=1
RATE_STEP=1
RATE_MAX=0
STAGE_DURATION=60
MAX_INFLIGHT=8
MAX_SAMPLES=10000
MAX_RSS_MB=0
ON_HOST=false
CA_BUNDLE=""
REQUEST_TIMEOUT=0
OUT_DIR=""
EVIDENCE_FILE="infra/capacity/load-test-log.md"
WRITE_EVIDENCE=true
THRESHOLDS_FILE="infra/capacity/thresholds.md"
BUDGET_FILE="infra/capacity/budget.md"

usage() {
  cat <<'TXT'
load-test.sh - multi-tenant load profile; publishes P50/P95/P99 and the saturation point

Usage:
  scripts/load-test.sh --yes --target <env> --tenant-id <id> --tenant-id <id> [options]

This script creates jobs on the target. Without --yes and a named --target it prints the plan
and exits 2. --target production is refused outright, as is any production-looking name
(prod, prd, live). At least two tenants are required: a single-tenant ramp is a throughput
test, not the multi-tenant profile infra/README.md section 4 (P3) asks for.

Required
  --yes                   Confirm that load may be generated against the target.
  --target ENV            Named non-production target (for example: staging, perf).
  --tenant-id ID          Synthetic tenant. Repeatable, at least twice.

Options
  --help                  Show this help and exit 0. Touches nothing.
  --json                  Emit a machine-readable result on stdout (progress to stderr).
  --repo-root DIR         Repository root (default: the parent of scripts/).
  --api-base-url URL      API base URL, https only. Default: https://$EDGE_PUBLIC_HOSTNAME.
  --submit-path PATH      Job-creation route (default: /api/v1/documents).
  --project NAME          Compose project used to detect "am I on the host under test?"
                          (default: docagent).
  --rate-start N          First stage's arrival rate in requests/second (default: 1).
  --rate-step N           Increment per stage (default: 1).
  --rate-max N            Stop after this rate even if nothing saturated (default: 0 = ramp
                          until saturation).
  --stage-duration S      Seconds per stage (default: 60).
  --max-inflight N        Concurrent in-flight requests (default: 8). Bounds generator memory.
  --max-samples N         Latency reservoir size (default: 10000). Bounds generator memory.
  --max-rss-mb N          Hard cap on the generator's address space, enforced with ulimit -v.
                          REQUIRED with --on-host-under-test, and may not exceed the headroom
                          computed from infra/capacity/budget.md.
  --on-host-under-test    Allow running on the VPS being measured. Off by default: see the
                          header of this script for why the result would be worthless.
  --ca-bundle FILE        Extra CA bundle for an internal CA. TLS verification is never
                          disabled.
  --request-timeout S     Per-request timeout. Default 0 = read the `api` request ceiling from
                          infra/capacity/thresholds.md section 4 rather than pick a number.
  --out-dir DIR           Write the JSON result to DIR/load-test-<utc-timestamp>.json.
  --evidence-file PATH    Append-only evidence (default: infra/capacity/load-test-log.md).
  --no-evidence           Do not append an evidence record.

Environment variables REQUIRED (names only - no value is ever printed)
  DOCAGENT_PROBE_TOKEN          Bearer credential of a non-production load identity. Written to
                                a 0600 file in the scratch dir, never placed in argv.
  QUEUE_BACKPRESSURE_THRESHOLD  Needed to interpret a 429: above the threshold a refusal is
                                CORRECT behaviour (thresholds.md section 1), not an error, and
                                a load test that scored it as an error would report the
                                platform's own protection as a defect.
  TENANT_MAX_UPLOAD_BYTES       Upload ceiling; the synthetic payload stays far under it.
  AGENT_MAX_CONCURRENT_RUNS     Agent-run concurrency in force, recorded with the result so a
                                later reader knows what the numbers describe.

What it publishes, and what it refuses to invent
  Per stage: arrival rate, requests sent, 2xx, back-pressure refusals, errors, P50/P95/P99,
  per-tenant request counts and per-tenant P95 (so a noisy neighbour is visible), and whether
  the generator itself fell behind.
  Saturation point: the first stage at which back-pressure refusals begin, the error rate
  leaves zero, or P95 reaches the `api` request ceiling.
  There is NO recorded API P95 target in infra/capacity/thresholds.md - budget.md section 5
  speaks of "API P95 degraded beyond target" without recording the target. This script will
  not invent one: it emits a "skip" check naming the gap and defines saturation only from
  observable facts. Record a target in thresholds.md and the check becomes assertable.

Exit codes
  0  the ramp completed and a saturation point (or the --rate-max ceiling) was reached cleanly
  1  a gate failed: free system RAM fell below the floor during the run, or the platform
     returned errors instead of typed back-pressure
  2  misuse, forbidden target, fewer than two tenants, a missing prerequisite, or a missing
     environment variable (named, never its value)
  3  the environment is unavailable: the API did not answer, so nothing was measured

Privacy: the payload is synthetic and generated here. The output carries status codes, counts,
durations and tenant ids only - never a response body, a document, a filename or a credential.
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

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --yes) CONFIRMED=true; shift ;;
    --target) [[ $# -ge 2 ]] || die_misuse "--target needs an environment name"
      TARGET="$2"; shift 2 ;;
    --tenant-id) [[ $# -ge 2 ]] || die_misuse "--tenant-id needs an id"
      TENANTS+=("$2"); shift 2 ;;
    --repo-root) [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"
      REPO_ROOT="$2"; shift 2 ;;
    --api-base-url) [[ $# -ge 2 ]] || die_misuse "--api-base-url needs a URL"
      API_BASE_URL="$2"; shift 2 ;;
    --submit-path) [[ $# -ge 2 ]] || die_misuse "--submit-path needs a path"
      SUBMIT_PATH="$2"; shift 2 ;;
    --project) [[ $# -ge 2 ]] || die_misuse "--project needs a name"
      COMPOSE_PROJECT="$2"; shift 2 ;;
    --rate-start) [[ $# -ge 2 ]] || die_misuse "--rate-start needs an integer"
      RATE_START="$2"; shift 2 ;;
    --rate-step) [[ $# -ge 2 ]] || die_misuse "--rate-step needs an integer"
      RATE_STEP="$2"; shift 2 ;;
    --rate-max) [[ $# -ge 2 ]] || die_misuse "--rate-max needs an integer"
      RATE_MAX="$2"; shift 2 ;;
    --stage-duration) [[ $# -ge 2 ]] || die_misuse "--stage-duration needs seconds"
      STAGE_DURATION="$2"; shift 2 ;;
    --max-inflight) [[ $# -ge 2 ]] || die_misuse "--max-inflight needs an integer"
      MAX_INFLIGHT="$2"; shift 2 ;;
    --max-samples) [[ $# -ge 2 ]] || die_misuse "--max-samples needs an integer"
      MAX_SAMPLES="$2"; shift 2 ;;
    --max-rss-mb) [[ $# -ge 2 ]] || die_misuse "--max-rss-mb needs an integer"
      MAX_RSS_MB="$2"; shift 2 ;;
    --on-host-under-test) ON_HOST=true; shift ;;
    --ca-bundle) [[ $# -ge 2 ]] || die_misuse "--ca-bundle needs a file"
      CA_BUNDLE="$2"; shift 2 ;;
    --request-timeout) [[ $# -ge 2 ]] || die_misuse "--request-timeout needs seconds"
      REQUEST_TIMEOUT="$2"; shift 2 ;;
    --out-dir) [[ $# -ge 2 ]] || die_misuse "--out-dir needs a directory"; OUT_DIR="$2"; shift 2 ;;
    --evidence-file) [[ $# -ge 2 ]] || die_misuse "--evidence-file needs a path"
      EVIDENCE_FILE="$2"; shift 2 ;;
    --no-evidence) WRITE_EVIDENCE=false; shift ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"
cd "$REPO_ROOT"

# --- target gate ------------------------------------------------------------
case "$(printf '%s' "$TARGET" | tr '[:upper:]' '[:lower:]')" in
  production|prod|prd|live)
    log "REFUSED: --target '${TARGET}' is a production target."
    log "A load ramp drives a platform to saturation. It is never pointed at production."
    exit 2
    ;;
esac
if [[ -z "$TARGET" || "$CONFIRMED" != true || "${#TENANTS[@]}" -lt 2 ]]; then
  log "PLAN (no load was generated):"
  log "  1. refuse to run on the host under test unless --on-host-under-test, and cap the"
  log "     generator's address space from the headroom recorded in ${BUDGET_FILE}"
  log "  2. ramp from ${RATE_START} req/s in steps of ${RATE_STEP}, ${STAGE_DURATION}s a stage"
  log "  3. rotate requests across the named tenants; the payload is synthetic, generated here"
  log "  4. publish P50/P95/P99, per-tenant P95, back-pressure rate and error rate per stage"
  log "  5. stop at the first saturated stage and record it as the saturation point"
  log ""
  log "Requires: --yes, --target <non-production env>, and --tenant-id at least twice"
  exit 2
fi

for value in "$RATE_START" "$RATE_STEP" "$STAGE_DURATION" "$MAX_INFLIGHT" "$MAX_SAMPLES"; do
  [[ "$value" =~ ^[1-9][0-9]*$ ]] \
    || die_misuse "rate, duration and bound options must be positive integers"
done
[[ "$RATE_MAX" =~ ^[0-9]+$ ]] || die_misuse "--rate-max must be a non-negative integer"
[[ "$MAX_RSS_MB" =~ ^[0-9]+$ ]] || die_misuse "--max-rss-mb must be a non-negative integer"
[[ "$REQUEST_TIMEOUT" =~ ^[0-9]+$ ]] || die_misuse "--request-timeout must be non-negative"

# --- prerequisites ----------------------------------------------------------
command -v python3 >/dev/null 2>&1 || die_misuse "python3 is required (it is the generator)"
command -v curl >/dev/null 2>&1 || die_misuse "curl is required for the readiness pre-check"
[[ -r "$THRESHOLDS_FILE" ]] || die_misuse "${THRESHOLDS_FILE} is missing: the request ceiling\
 and the back-pressure threshold are read from it"
[[ -r "$BUDGET_FILE" ]] || die_misuse "${BUDGET_FILE} is missing: the generator's own memory\
 ceiling is computed from it"
[[ -z "$CA_BUNDLE" || -r "$CA_BUNDLE" ]] || die_misuse "--ca-bundle is not readable"

MISSING_VARS=()
[[ -n "${DOCAGENT_PROBE_TOKEN:-}" ]] || MISSING_VARS+=("DOCAGENT_PROBE_TOKEN")
[[ -n "${QUEUE_BACKPRESSURE_THRESHOLD:-}" ]] || MISSING_VARS+=("QUEUE_BACKPRESSURE_THRESHOLD")
[[ -n "${TENANT_MAX_UPLOAD_BYTES:-}" ]] || MISSING_VARS+=("TENANT_MAX_UPLOAD_BYTES")
[[ -n "${AGENT_MAX_CONCURRENT_RUNS:-}" ]] || MISSING_VARS+=("AGENT_MAX_CONCURRENT_RUNS")
if [[ "${#MISSING_VARS[@]}" -gt 0 ]]; then
  die_misuse "unset: ${MISSING_VARS[*]}. The load profile is interpreted against the limits in\
 force and this script does not invent them. The names are declared in infra/env/*.env.example\
 and the values in force are recorded in ${THRESHOLDS_FILE}. No value is ever printed here."
fi

if [[ -z "$API_BASE_URL" ]]; then
  [[ -n "${EDGE_PUBLIC_HOSTNAME:-}" ]] || die_misuse \
    "no API base URL: pass --api-base-url or set EDGE_PUBLIC_HOSTNAME"
  API_BASE_URL="https://${EDGE_PUBLIC_HOSTNAME}"
fi
[[ "$API_BASE_URL" == https://* ]] || die_misuse "--api-base-url must be https"
API_BASE_URL="${API_BASE_URL%/}"

# The request ceiling is a recorded number, so it is read rather than chosen.
if [[ "$REQUEST_TIMEOUT" -eq 0 ]]; then
  REQUEST_TIMEOUT="$(sed -nE 's/^\| `api` request ceiling \| ([0-9]+)s? \|.*/\1/p' \
    "$THRESHOLDS_FILE" | head -n 1)"
  [[ "$REQUEST_TIMEOUT" =~ ^[1-9][0-9]*$ ]] || die_misuse \
    "could not read the 'api request ceiling' row from ${THRESHOLDS_FILE} section 4; pass\
 --request-timeout explicitly rather than let this script assume one"
fi

# --- am I on the host under test? -------------------------------------------
LOCAL_STACK=false
if command -v docker >/dev/null 2>&1 && docker ps >/dev/null 2>&1; then
  if [[ -n "$(docker ps --filter "label=com.docker.compose.project=${COMPOSE_PROJECT}" \
    --format '{{.ID}}' 2>/dev/null | head -n 1)" ]]; then
    LOCAL_STACK=true
  fi
fi
if [[ "$LOCAL_STACK" == true && "$ON_HOST" != true ]]; then
  die_misuse "compose project '${COMPOSE_PROJECT}' is running on THIS host. A generator that\
 shares the 4 vCPU and 8192 MiB with the system under test measures its own contention. Run it\
 from another machine, or pass --on-host-under-test together with --max-rss-mb and accept that\
 the numbers are a floor, not a measurement of the platform."
fi

# --- the generator's own ceiling, computed from the contract ----------------
FLOOR_MIB="$(sed -nE 's/.*Floor: at least ([0-9]+) ?MB.*/\1/p' "$BUDGET_FILE" | head -n 1)"
COMMITTED_MIB="$(sed -nE 's/^\| \*\*Total\*\* \| \*\*([0-9]+)m\*\* \|.*/\1/p' "$BUDGET_FILE" \
  | head -n 1)"
HOST_TOTAL_MIB="$(awk '/^MemTotal:/ {printf "%d", $2/1024}' /proc/meminfo 2>/dev/null || true)"
HEADROOM_MIB=""
if [[ "$FLOOR_MIB" =~ ^[0-9]+$ && "$COMMITTED_MIB" =~ ^[0-9]+$ ]]; then
  base_mib="${HOST_TOTAL_MIB:-8192}"
  HEADROOM_MIB=$((base_mib - COMMITTED_MIB - FLOOR_MIB))
  [[ "$HEADROOM_MIB" -lt 0 ]] && HEADROOM_MIB=0
fi

if [[ "$ON_HOST" == true ]]; then
  [[ "$MAX_RSS_MB" -gt 0 ]] || die_misuse "--on-host-under-test requires --max-rss-mb. The\
 ceiling is not guessed here: budget.md leaves ${HEADROOM_MIB:-unknown} MiB of headroom on\
 this host (total ${HOST_TOTAL_MIB:-unknown} - committed ${COMMITTED_MIB:-unknown} - floor\
 ${FLOOR_MIB:-unknown}), and --max-rss-mb must stay at or below it."
  if [[ -n "$HEADROOM_MIB" && "$MAX_RSS_MB" -gt "$HEADROOM_MIB" ]]; then
    die_misuse "--max-rss-mb ${MAX_RSS_MB} exceeds the ${HEADROOM_MIB} MiB of headroom\
 budget.md leaves above the floor. A generator that eats the headroom breaks the very floor it\
 is measuring against."
  fi
  [[ "$MAX_RSS_MB" -ge 64 ]] || die_misuse "--max-rss-mb below 64 will not start a Python\
 interpreter; raise it or run the generator off-host"
fi

SCRATCH="$(mktemp -d)"
cleanup() {
  if [[ -n "${SCRATCH:-}" && -d "$SCRATCH" ]]; then
    find "$SCRATCH" -mindepth 1 -delete
    rmdir "$SCRATCH"
  fi
}
trap cleanup EXIT
chmod 700 "$SCRATCH"

TOKEN_FILE="${SCRATCH}/token"
(umask 077; printf '%s' "$DOCAGENT_PROBE_TOKEN" > "$TOKEN_FILE")

# Synthetic payload, generated here and kept tiny: this measures the request path, not the
# network's ability to move megabytes, and it must stay far under TENANT_MAX_UPLOAD_BYTES.
PAYLOAD_FILE="${SCRATCH}/payload.pdf"
cat > "$PAYLOAD_FILE" <<'PDF'
%PDF-1.4
1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj
2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj
3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj
trailer<</Root 1 0 R/Size 4>>
%%EOF
PDF
payload_bytes="$(wc -c < "$PAYLOAD_FILE")"
if [[ "$payload_bytes" -ge "$TENANT_MAX_UPLOAD_BYTES" ]]; then
  die_misuse "the synthetic payload (${payload_bytes} B) is not under TENANT_MAX_UPLOAD_BYTES"
fi

# --- reachability -----------------------------------------------------------
ready="$(curl --silent --show-error --max-time 15 --proto '=https' --tlsv1.2 \
  ${CA_BUNDLE:+--cacert "$CA_BUNDLE"} --output /dev/null --write-out '%{http_code}' \
  "${API_BASE_URL}/readyz" 2>/dev/null || true)"
if [[ ! "$ready" =~ ^2 ]]; then
  die_env "${API_BASE_URL}/readyz answered '${ready:-nothing}' - there is no API to load. No\
 request was sent and nothing was recorded."
fi

# --- context checks ---------------------------------------------------------
if [[ -s "infra/capacity/probe-log.md" && -s "infra/capacity/ocr-benchmark-log.md" ]]; then
  record p0-baseline-recorded pass "a capacity probe record and an OCR benchmark record exist"
else
  record p0-baseline-recorded warn \
    "no probe-log.md and/or ocr-benchmark-log.md record yet: budget.md section 4 wants an idle\
 baseline and an OCR benchmark before load numbers can be interpreted (P0 before P3)"
fi

if [[ -n "$HEADROOM_MIB" ]]; then
  record generator-capped pass \
    "ulimit -v ${MAX_RSS_MB} MiB (0 = off-host, uncapped), max-inflight ${MAX_INFLIGHT},\
 reservoir ${MAX_SAMPLES}; budget.md headroom on this host is ${HEADROOM_MIB} MiB"
else
  record generator-capped warn \
    "could not compute headroom from ${BUDGET_FILE}; the generator still runs at nice 19 with\
 ${MAX_INFLIGHT} in flight and a ${MAX_SAMPLES}-sample reservoir"
fi
record p95-target-not-recorded skip \
  "no API P95 target is recorded in ${THRESHOLDS_FILE}; budget.md section 5 refers to one\
 without giving a number. Percentiles are published, and saturation is defined from\
 back-pressure, errors and the ${REQUEST_TIMEOUT}s request ceiling, not from an invented SLA."

# --- the generator ----------------------------------------------------------
GEN="${SCRATCH}/generator.py"
cat > "$GEN" <<'PY'
"""One stage of open-loop load. Prints a single JSON object. Response bodies are never read.

Memory is bounded by design: at most --max-inflight requests exist at once, and latency
samples live in a fixed-size reservoir, so a longer stage costs time, not memory.
"""
import argparse, json, random, ssl, threading, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor

parser = argparse.ArgumentParser()
parser.add_argument("--url", required=True)
parser.add_argument("--token-file", required=True)
parser.add_argument("--payload-file", required=True)
parser.add_argument("--tenants", required=True)
parser.add_argument("--rate", type=float, required=True)
parser.add_argument("--duration", type=float, required=True)
parser.add_argument("--max-inflight", type=int, required=True)
parser.add_argument("--max-samples", type=int, required=True)
parser.add_argument("--timeout", type=float, required=True)
parser.add_argument("--ca-bundle", default="")
args = parser.parse_args()

with open(args.token_file, "r", encoding="utf-8") as handle:
    TOKEN = handle.read().strip()
with open(args.payload_file, "rb") as handle:
    PAYLOAD = handle.read()
TENANTS = [t for t in args.tenants.split(",") if t]

# TLS verification stays on. An extra CA bundle is the only knob.
CONTEXT = ssl.create_default_context(cafile=args.ca_bundle or None)
BOUNDARY = "----docagent-load-test-boundary"

lock = threading.Lock()
samples = []
counts = {"ok": 0, "backpressure": 0, "error": 0}
status_codes = {}
per_tenant = {t: {"requests": 0, "samples": []} for t in TENANTS}
seen = 0
inflight = 0


def multipart():
    head = (
        "--%s\r\nContent-Disposition: form-data; name=\"file\"; "
        "filename=\"synthetic.pdf\"\r\nContent-Type: application/pdf\r\n\r\n" % BOUNDARY
    ).encode("ascii")
    tail = ("\r\n--%s--\r\n" % BOUNDARY).encode("ascii")
    return head + PAYLOAD + tail


BODY = multipart()


def reservoir_add(store, value, limit, index_hint):
    """Fixed-size reservoir: flat memory regardless of stage length."""
    if len(store) < limit:
        store.append(value)
        return
    slot = random.randint(0, index_hint)
    if slot < limit:
        store[slot] = value


def fire(tenant):
    global seen, inflight
    request = urllib.request.Request(args.url, data=BODY, method="POST")
    request.add_header("Authorization", "Bearer %s" % TOKEN)
    request.add_header("X-Tenant-Id", tenant)
    request.add_header("Content-Type", "multipart/form-data; boundary=%s" % BOUNDARY)
    started = time.monotonic()
    code = 0
    failure = None
    try:
        with urllib.request.urlopen(request, timeout=args.timeout, context=CONTEXT) as resp:
            code = resp.status
            resp.read(0)  # the body is deliberately not read: it may carry content
    except urllib.error.HTTPError as exc:
        code = exc.code
    except Exception as exc:                      # timeout, TLS failure, connection reset
        code = -1
        failure = "exception:%s" % type(exc).__name__
    elapsed_ms = (time.monotonic() - started) * 1000.0
    with lock:
        if code in (429, 503, 507):
            counts["backpressure"] += 1
        elif 200 <= code < 300:
            counts["ok"] += 1
        else:
            counts["error"] += 1
        key = failure or str(code)
        status_codes[key] = status_codes.get(key, 0) + 1
        reservoir_add(samples, elapsed_ms, args.max_samples, seen)
        seen += 1
        slot = per_tenant[tenant]
        slot["requests"] += 1
        if len(slot["samples"]) < args.max_samples:
            slot["samples"].append(elapsed_ms)
        inflight -= 1


interval = 1.0 / args.rate
start = time.monotonic()
deadline = start + args.duration
scheduled = 0
behind = 0

with ThreadPoolExecutor(max_workers=args.max_inflight) as pool:
    while True:
        now = time.monotonic()
        if now >= deadline:
            break
        target = start + scheduled * interval
        if target > now:
            time.sleep(min(target - now, deadline - now))
        if time.monotonic() >= deadline:
            break
        with lock:
            # An explicit counter, not ThreadPoolExecutor's private queue: when every worker
            # is busy the generator - not the platform - is the limit, and that is counted
            # and reported so the stage is never mistaken for a saturation point.
            if inflight >= args.max_inflight:
                behind += 1
            inflight += 1
        pool.submit(fire, TENANTS[scheduled % len(TENANTS)])
        scheduled += 1

wall = time.monotonic() - start


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    position = int(round(fraction * (len(ordered) - 1)))
    return round(ordered[min(position, len(ordered) - 1)], 3)


total = counts["ok"] + counts["backpressure"] + counts["error"]
print(json.dumps({
    "rate_requested": args.rate,
    "duration_seconds": round(wall, 3),
    "scheduled": scheduled,
    "completed": total,
    "ok": counts["ok"],
    "backpressure": counts["backpressure"],
    "errors": counts["error"],
    "error_rate": round(counts["error"] / total, 5) if total else None,
    "backpressure_rate": round(counts["backpressure"] / total, 5) if total else None,
    "p50_ms": percentile(samples, 0.50),
    "p95_ms": percentile(samples, 0.95),
    "p99_ms": percentile(samples, 0.99),
    "samples_kept": len(samples),
    "samples_truncated": seen > len(samples),
    "generator_limited": behind > 0,
    "generator_behind_count": behind,
    "status_codes": status_codes,
    "per_tenant": {
        t: {"requests": v["requests"], "p95_ms": percentile(v["samples"], 0.95)}
        for t, v in per_tenant.items()
    },
}))
PY

TENANT_LIST="$(IFS=,; printf '%s' "${TENANTS[*]}")"
STAGE_LINES=()
SATURATION_RATE=0
SATURATION_REASON=""
HIGHEST_SUSTAINED=0
FLOOR_ABORT=false

rate="$RATE_START"
while true; do
  if [[ "$RATE_MAX" -gt 0 && "$rate" -gt "$RATE_MAX" ]]; then
    break
  fi
  # Checked between stages: a stage that pushed the host under its floor is a gate failure,
  # because back-pressure should have refused the work before the host ran out of memory.
  current_free="$(awk '/^MemAvailable:/ {printf "%d", $2/1024}' /proc/meminfo 2>/dev/null \
    || true)"
  if [[ "$FLOOR_MIB" =~ ^[0-9]+$ && "$current_free" =~ ^[0-9]+$ ]]; then
    if [[ "$current_free" -lt "$FLOOR_MIB" ]]; then
      record ram-floor-under-load fail \
        "free system RAM fell to ${current_free} MiB, below the ${FLOOR_MIB} MiB floor, before\
 the ${rate} req/s stage - the platform did not refuse work before the host ran out"
      FLOOR_ABORT=true
      SATURATION_RATE="$rate"
      SATURATION_REASON="free system RAM fell below the ${FLOOR_MIB} MiB floor"
      break
    fi
  fi

  log "${SCRIPT_NAME}: stage ${rate} req/s for ${STAGE_DURATION}s over ${#TENANTS[@]} tenants"
  stage_out="${SCRATCH}/stage-${rate}.json"
  stage_rc=0
  (
    if [[ "$MAX_RSS_MB" -gt 0 ]]; then
      # Address space, not RSS: it is the only bound bash can set, and it bounds RSS from
      # above. If python cannot start under it, that is reported, never silently raised.
      ulimit -v $((MAX_RSS_MB * 1024))
    fi
    exec nice -n 19 python3 "$GEN" \
      --url "${API_BASE_URL}${SUBMIT_PATH}" \
      --token-file "$TOKEN_FILE" \
      --payload-file "$PAYLOAD_FILE" \
      --tenants "$TENANT_LIST" \
      --rate "$rate" \
      --duration "$STAGE_DURATION" \
      --max-inflight "$MAX_INFLIGHT" \
      --max-samples "$MAX_SAMPLES" \
      --timeout "$REQUEST_TIMEOUT" \
      --ca-bundle "$CA_BUNDLE"
  ) > "$stage_out" 2>"${SCRATCH}/stage-${rate}.err" || stage_rc="$?"

  if [[ "$stage_rc" -ne 0 ]]; then
    die_misuse "the generator exited ${stage_rc} at ${rate} req/s. With --max-rss-mb set, the\
 interpreter may not fit under the cap; raise it within the ${HEADROOM_MIB:-unknown} MiB of\
 headroom or run off-host. Its stderr is in the scratch dir and is not quoted here."
  fi

  verdict="$(python3 - "$stage_out" "$REQUEST_TIMEOUT" <<'PY'
import json, sys

path, ceiling_s = sys.argv[1:3]
with open(path, "r", encoding="utf-8") as handle:
    stage = json.load(handle)

ceiling_ms = float(ceiling_s) * 1000.0
reasons = []
if (stage.get("backpressure") or 0) > 0:
    reasons.append("back-pressure refusals began (%d)" % stage["backpressure"])
if (stage.get("errors") or 0) > 0:
    reasons.append("error rate left zero (%d error(s))" % stage["errors"])
p95 = stage.get("p95_ms")
if p95 is not None and p95 >= ceiling_ms:
    reasons.append("P95 %.0f ms reached the %s s request ceiling" % (p95, ceiling_s))

fields = [
    stage.get("rate_requested"), stage.get("scheduled"), stage.get("completed"),
    stage.get("ok"), stage.get("backpressure"), stage.get("errors"),
    stage.get("p50_ms"), stage.get("p95_ms"), stage.get("p99_ms"),
    stage.get("samples_kept"), stage.get("generator_limited"),
    "; ".join(reasons),
]
print("\x1f".join("" if f is None else str(f) for f in fields))
PY
)"
  IFS=$'\x1f' read -r _r_rate _r_sched r_done r_ok r_bp r_err r_p50 r_p95 r_p99 _r_samples \
    r_genlim r_reasons <<< "$verdict"
  STAGE_LINES+=("$verdict")
  log "    ${r_done} req, ${r_ok} ok, ${r_bp} back-pressure, ${r_err} error, p50 ${r_p50} ms\
 p95 ${r_p95} ms p99 ${r_p99} ms"

  if [[ -n "$r_reasons" ]]; then
    if [[ "$r_genlim" == "True" ]]; then
      # The generator fell behind, so this stage cannot be called the platform's limit.
      record "stage[${rate}]" warn \
        "saturation signs (${r_reasons}) but the generator itself fell behind: raise\
 --max-inflight or drive the load from more than one machine before believing this rate"
    else
      SATURATION_RATE="$rate"
      SATURATION_REASON="$r_reasons"
      record "stage[${rate}]" pass "saturation point: ${r_reasons}"
      break
    fi
  else
    HIGHEST_SUSTAINED="$rate"
    record "stage[${rate}]" pass \
      "sustained: ${r_ok}/${r_done} ok, no back-pressure, no error, p95 ${r_p95} ms"
  fi
  rate=$((rate + RATE_STEP))
done

if [[ "$FLOOR_ABORT" != true ]]; then
  if [[ "$SATURATION_RATE" -eq 0 ]]; then
    record saturation-point skip \
      "nothing saturated up to ${HIGHEST_SUSTAINED} req/s; the saturation point is above the\
 range tested, so none is recorded"
  else
    record saturation-point pass \
      "saturation at ${SATURATION_RATE} req/s; highest sustained ${HIGHEST_SUSTAINED} req/s"
  fi
fi

# --- result -----------------------------------------------------------------
STATUS="pass"
[[ "$FAILURES" -gt 0 ]] && STATUS="fail"
if [[ "${#STAGE_LINES[@]}" -eq 0 ]]; then
  STATUS="unmeasured"
fi
TIMESTAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
COMMIT="$(git -C "$REPO_ROOT" rev-parse --short HEAD 2>/dev/null || printf 'unknown')"

render_json() {
  local ids statuses details stages
  ids="$(join_unit "${CHECK_IDS[@]+"${CHECK_IDS[@]}"}")"
  statuses="$(join_unit "${CHECK_STATUSES[@]+"${CHECK_STATUSES[@]}"}")"
  details="$(join_unit "${CHECK_DETAILS[@]+"${CHECK_DETAILS[@]}"}")"
  stages="$(printf '%s\n' "${STAGE_LINES[@]+"${STAGE_LINES[@]}"}")"
  export _CHECK_IDS="$ids" _CHECK_STATUSES="$statuses" _CHECK_DETAILS="$details"
  export _STAGES="$stages"
  python3 - "$SCRIPT_NAME" "$SCRIPT_VERSION" "$STATUS" "$FAILURES" "$TIMESTAMP" "$COMMIT" \
    "$TARGET" "${#TENANTS[@]}" "$SATURATION_RATE" "$SATURATION_REASON" "$HIGHEST_SUSTAINED" \
    "$REQUEST_TIMEOUT" "$QUEUE_BACKPRESSURE_THRESHOLD" "$AGENT_MAX_CONCURRENT_RUNS" <<'PY'
import json, os, sys

(name, version, status, failures, ts, commit, target, tenants, sat_rate, sat_reason,
 sustained, ceiling, bp_threshold, agent_runs) = sys.argv[1:15]

fields = ["rate_requested", "scheduled", "completed", "ok", "backpressure", "errors",
          "p50_ms", "p95_ms", "p99_ms", "samples_kept", "generator_limited",
          "saturation_reasons"]


def split(key):
    raw = os.environ.get(key, "")
    return raw.split("\x1f") if raw else []


stages = []
for row in os.environ.get("_STAGES", "").splitlines():
    if not row.strip():
        continue
    values = row.split("\x1f")
    if len(values) != len(fields):
        continue
    entry = {}
    for key, value in zip(fields, values):
        if key == "generator_limited":
            entry[key] = value == "True"
        elif key == "saturation_reasons":
            entry[key] = value or None
        elif value == "":
            entry[key] = None
        elif key.endswith("_ms") or key == "rate_requested":
            entry[key] = float(value)
        else:
            entry[key] = int(value)
    stages.append(entry)

print(json.dumps({
    "script": name,
    "version": version,
    "timestamp": ts,
    "commit": commit,
    "target": target,
    "status": status,
    "failures": int(failures),
    "profile": {
        "tenants": int(tenants),
        "request_ceiling_seconds": int(ceiling),
        "queue_backpressure_threshold": int(bp_threshold),
        "agent_max_concurrent_runs": int(agent_runs),
    },
    "stages": stages,
    "highest_sustained_rate": int(sustained),
    "saturation_rate": int(sat_rate) or None,
    "saturation_reason": sat_reason or None,
    "api_p95_target": None,
    "api_p95_target_note": "not recorded in infra/capacity/thresholds.md; not invented here",
    "checks": [
        {"id": i, "status": s, "detail": d}
        for i, s, d in zip(split("_CHECK_IDS"), split("_CHECK_STATUSES"),
                           split("_CHECK_DETAILS"))
    ],
}, indent=2))
PY
}

RESULT_JSON="$(render_json)"
RAW_REF="-"
if [[ -n "$OUT_DIR" ]]; then
  mkdir -p "$OUT_DIR"
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  RAW_REF="${OUT_DIR}/load-test-${stamp}.json"
  printf '%s\n' "$RESULT_JSON" > "$RAW_REF"
  log "${SCRIPT_NAME}: raw result written to ${RAW_REF}"
fi

if [[ "$WRITE_EVIDENCE" == true && "${#STAGE_LINES[@]}" -gt 0 ]]; then
  if [[ ! -e "$EVIDENCE_FILE" ]]; then
    mkdir -p "$(dirname "$EVIDENCE_FILE")"
    cat > "$EVIDENCE_FILE" <<'HDR'
# infra/capacity/load-test-log.md — load profile evidence (append-only)

Written by `scripts/load-test.sh`, one record per run, oldest first. **Never edit, reorder or
delete a record.** This is the P50/P95/P99 and saturation evidence
[`../README.md`](../README.md) section 4 (P3) and section 6 ask for.

Every record names its target and its tenant count. A stage whose generator fell behind says
so: that stage is the generator's limit, not the platform's, and must never be quoted as a
saturation point. A run that measured nothing writes nothing here.

No API P95 target is recorded in [`thresholds.md`](./thresholds.md), so these records publish
percentiles without a verdict against an SLA. Record a target there and the load test can
assert it.

Records carry rates, counts, durations and tenant ids only: no response body, no document, no
filename.

HDR
    log "${SCRIPT_NAME}: created evidence file ${EVIDENCE_FILE}"
  fi
  {
    printf '## %s — %s\n\n' "$TIMESTAMP" "$STATUS"
    printf -- '- commit: `%s`, target: `%s`, tenants: %s\n' \
      "$COMMIT" "$TARGET" "${#TENANTS[@]}"
    printf -- '- limits in force: request ceiling %ss, back-pressure %s, agent runs %s\n' \
      "$REQUEST_TIMEOUT" "$QUEUE_BACKPRESSURE_THRESHOLD" "$AGENT_MAX_CONCURRENT_RUNS"
    if [[ "$ON_HOST" == true ]]; then
      printf -- '- generator: on the host under test, ulimit -v %s MiB, nice 19\n' "$MAX_RSS_MB"
    else
      printf -- '- generator: off-host, nice 19\n'
    fi
    printf -- '- generator bounds: max-inflight %s, reservoir %s samples\n' \
      "$MAX_INFLIGHT" "$MAX_SAMPLES"
    for line in "${STAGE_LINES[@]}"; do
      IFS=$'\x1f' read -r s_rate _sched s_done s_ok s_bp s_err s_p50 s_p95 s_p99 _sk s_gl \
        s_rs <<< "$line"
      printf -- '- stage %s req/s: %s req, %s ok, %s back-pressure, %s error, p50 %s ms\n' \
        "$s_rate" "$s_done" "$s_ok" "$s_bp" "$s_err" "$s_p50"
      printf '  p95 %s ms, p99 %s ms\n' "$s_p95" "$s_p99"
      if [[ "$s_gl" == "True" ]]; then
        printf '  GENERATOR-LIMITED: this stage measures the generator, not the platform\n'
      fi
      if [[ -n "$s_rs" ]]; then
        printf '  saturation signs: %s\n' "$s_rs"
      fi
    done
    if [[ "$SATURATION_RATE" -gt 0 ]]; then
      printf -- '- saturation point: %s req/s — %s\n' "$SATURATION_RATE" "$SATURATION_REASON"
    else
      printf -- '- saturation point: not reached up to %s req/s\n' "$HIGHEST_SUSTAINED"
    fi
    printf -- '- highest sustained: %s req/s\n' "$HIGHEST_SUSTAINED"
    printf -- '- API P95 target: not recorded in %s; none asserted\n' "$THRESHOLDS_FILE"
    printf -- '- failing checks: %s\n' "$FAILURES"
    printf -- '- raw: %s\n\n' "$RAW_REF"
  } >> "$EVIDENCE_FILE"
  log "${SCRIPT_NAME}: evidence appended to ${EVIDENCE_FILE}"
fi

if [[ "$JSON_OUTPUT" == true ]]; then
  printf '%s\n' "$RESULT_JSON"
fi

if [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} check(s) failed"
  exit 1
fi
if [[ "${#STAGE_LINES[@]}" -eq 0 ]]; then
  log "${SCRIPT_NAME}: no stage ran - nothing was measured"
  exit 3
fi
log "${SCRIPT_NAME}: highest sustained ${HIGHEST_SUSTAINED} req/s, saturation at\
 ${SATURATION_RATE} req/s (0 = not reached)"
exit 0
