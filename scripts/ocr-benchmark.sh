#!/usr/bin/env bash
# Run the representative French / Modern Standard Arabic / bilingual corpus through the OCR
# worker and report pages-per-minute, per-page duration, peak RSS and CER/WER.
#
# Mutates nothing outside its scratch dir and its evidence file: it reads a developer corpus,
# drives the benchmark runner that lives in the worker's own package, and records the numbers.
#
# This is where the capacity contract gets its real numbers (infra/capacity/budget.md
# section 4, step 2), so the one unacceptable outcome is a fabricated number. Every metric
# printed here comes from the runner's measured output; a metric the runner did not return is
# reported as missing and fails the run. No default, no estimate, no carry-over.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
CORPUS_DIR="evaluation/datasets"
RUNNER="services/worker-ocr/benchmark/runner.py"
COMPOSE_PROJECT="docagent"
DATASETS=()
OUT_DIR=""
EVIDENCE_FILE="infra/capacity/ocr-benchmark-log.md"
WRITE_EVIDENCE=true
THRESHOLDS_FILE="infra/capacity/thresholds.md"
BUDGET_FILE="infra/capacity/budget.md"
TIMEOUT=0
SAMPLE_INTERVAL=5

# The three datasets the capacity contract calls "representative": French, Modern Standard
# Arabic and bilingual. The ids and the layout come from evaluation/datasets/README.md
# section 2; they are not invented here.
DEFAULT_DATASETS=(fr-invoices-v1 ar-contracts-v1 bilingual-reports-v1)
REQUIRED_LANGUAGES=(fr ar fr-ar)

usage() {
  cat <<'TXT'
ocr-benchmark.sh - measure OCR throughput, latency, peak RSS and accuracy on the
FR / Modern Standard Arabic / bilingual corpus

Usage:
  scripts/ocr-benchmark.sh [--json] [--dataset ID]... [options]

Options
  --help               Show this help and exit 0. Touches nothing.
  --json               Emit a machine-readable result on stdout (progress goes to stderr).
  --repo-root DIR      Repository root (default: the parent of scripts/).
  --corpus-dir DIR     Corpus root (default: evaluation/datasets).
  --dataset ID         Dataset to run. Repeatable. Default: the three representative sets
                       fr-invoices-v1, ar-contracts-v1, bilingual-reports-v1.
  --runner PATH        Benchmark runner inside the worker package
                       (default: services/worker-ocr/benchmark/runner.py).
  --project NAME       Compose project whose worker-ocr container is sampled
                       (default: docagent).
  --sample-interval S  Seconds between container peak-RSS samples (default: 5).
  --timeout SECONDS    Wall-clock ceiling for one dataset. Default 0 = derive it from
                       OCR_MAX_DURATION_SECONDS x the document count, so the ceiling in force
                       is the capacity contract's and not a number chosen here.
  --out-dir DIR        Write the JSON result to DIR/ocr-benchmark-<utc-timestamp>.json.
  --evidence-file PATH Append-only evidence (default: infra/capacity/ocr-benchmark-log.md).
                       Created with a header if absent; existing records are never rewritten.
  --no-evidence        Do not append an evidence record.

Environment variables REQUIRED (names only - no value is ever printed)
  OCR_MAX_PAGES_PER_FILE     Per-file page cap, in force during the benchmark. The cap must be
                             enforced while measuring or the numbers describe a configuration
                             that will never run in production. Unset -> exit 2.
  OCR_MAX_DURATION_SECONDS   Per-file wall-clock cap. Unset -> exit 2.
  OCR_CONCURRENCY            Must be 1: thresholds.md section 2 pins it and calls it "not
                             negotiable at P0". A benchmark at any other value is not
                             comparable to the contract. Unset -> exit 2; not 1 -> exit 1.
  All three are declared in infra/env/worker-ocr.env.example; the values in force are recorded
  in infra/capacity/thresholds.md section 2.

Corpus layout it expects (evaluation/datasets/README.md section 2)

  evaluation/datasets/
    registry.yaml                 # one entry per dataset: id, version, provenance, owner
    fr-invoices-v1/               # language: fr
      MANIFEST.yaml               # provenance, how produced, approver role, legal basis
      documents/                  # the source files - synthetic or genuinely anonymised
      annotations/<doc>.yaml      # language, pages, critical_fields, tables, blocks_expected
      expected/                   # expected Document IR extracts and critical-field values
    ar-contracts-v1/              # language: ar - Modern Standard Arabic, RTL and mixed
    bilingual-reports-v1/         # language: fr-ar - FR/AR in one document, mixed tables

  A dataset is accepted only with all four of MANIFEST.yaml, documents/, annotations/ and
  expected/. CER/WER need a ground truth: without expected/ this script could measure speed
  but not accuracy, and it refuses to publish half a benchmark as a benchmark. The union of
  the selected datasets must cover fr, ar and fr-ar - a French-only run is not the
  representative corpus the capacity contract asks for.

Runner contract (stdout, one JSON object per dataset)

  {"dataset":"fr-invoices-v1","language":"fr","documents":12,"pages":37,
   "wall_clock_seconds":120.5,"pages_per_minute":18.4,
   "page_duration_seconds":{"p50":1.2,"p95":3.4,"p99":5.1},
   "peak_rss_bytes":734003200,"cer":0.021,"wer":0.058}

  Every field is required. A missing field is reported as missing and fails that dataset.

Exit codes
  0  every selected dataset ran and returned a complete metric set
  1  a gate failed: OCR_CONCURRENCY is not 1, a cap disagrees with thresholds.md, the runner
     returned an incomplete metric set, or a measured peak RSS exceeded the worker-ocr row in
     infra/capacity/budget.md
  2  misuse, or a missing prerequisite: the corpus path, a dataset directory, a required
     environment variable, or the project venv. The missing path or variable NAME is printed.
  3  the environment is unavailable: the benchmark runner does not exist yet, or no worker-ocr
     container of the compose project is running

Privacy: this script prints dataset ids, languages, page counts, durations, byte counts and
error rates. It never prints OCR text, a document, an annotation value or a corpus filename,
and it keeps the runner's stderr out of its own output because stderr may quote page text.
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
    --repo-root) [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"
      REPO_ROOT="$2"; shift 2 ;;
    --corpus-dir) [[ $# -ge 2 ]] || die_misuse "--corpus-dir needs a directory"
      CORPUS_DIR="$2"; shift 2 ;;
    --dataset) [[ $# -ge 2 ]] || die_misuse "--dataset needs an id"; DATASETS+=("$2"); shift 2 ;;
    --runner) [[ $# -ge 2 ]] || die_misuse "--runner needs a path"; RUNNER="$2"; shift 2 ;;
    --project) [[ $# -ge 2 ]] || die_misuse "--project needs a name"
      COMPOSE_PROJECT="$2"; shift 2 ;;
    --sample-interval) [[ $# -ge 2 ]] || die_misuse "--sample-interval needs seconds"
      SAMPLE_INTERVAL="$2"; shift 2 ;;
    --timeout) [[ $# -ge 2 ]] || die_misuse "--timeout needs seconds"; TIMEOUT="$2"; shift 2 ;;
    --out-dir) [[ $# -ge 2 ]] || die_misuse "--out-dir needs a directory"; OUT_DIR="$2"; shift 2 ;;
    --evidence-file) [[ $# -ge 2 ]] || die_misuse "--evidence-file needs a path"
      EVIDENCE_FILE="$2"; shift 2 ;;
    --no-evidence) WRITE_EVIDENCE=false; shift ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

[[ "$TIMEOUT" =~ ^[0-9]+$ ]] || die_misuse "--timeout must be a non-negative integer"
[[ "$SAMPLE_INTERVAL" =~ ^[1-9][0-9]*$ ]] || die_misuse "--sample-interval must be positive"

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"
cd "$REPO_ROOT"

[[ "${#DATASETS[@]}" -gt 0 ]] || DATASETS=("${DEFAULT_DATASETS[@]}")
command -v python3 >/dev/null 2>&1 || die_misuse "python3 is required"

# --- 1. the caps that must be in force while measuring ----------------------
MISSING_VARS=()
[[ -n "${OCR_MAX_PAGES_PER_FILE:-}" ]] || MISSING_VARS+=("OCR_MAX_PAGES_PER_FILE")
[[ -n "${OCR_MAX_DURATION_SECONDS:-}" ]] || MISSING_VARS+=("OCR_MAX_DURATION_SECONDS")
[[ -n "${OCR_CONCURRENCY:-}" ]] || MISSING_VARS+=("OCR_CONCURRENCY")
if [[ "${#MISSING_VARS[@]}" -gt 0 ]]; then
  die_misuse "unset: ${MISSING_VARS[*]}. These caps must be IN FORCE while measuring and this\
 script does not invent them. The names are declared in infra/env/worker-ocr.env.example and\
 the values in force are recorded in ${THRESHOLDS_FILE} section 2."
fi
[[ "$OCR_MAX_PAGES_PER_FILE" =~ ^[1-9][0-9]*$ ]] || die_misuse \
  "OCR_MAX_PAGES_PER_FILE must be a positive integer"
[[ "$OCR_MAX_DURATION_SECONDS" =~ ^[1-9][0-9]*$ ]] || die_misuse \
  "OCR_MAX_DURATION_SECONDS must be a positive integer"

# --- 2. the corpus ----------------------------------------------------------
if [[ ! -d "$CORPUS_DIR" ]]; then
  log "error: corpus root is missing: ${REPO_ROOT}/${CORPUS_DIR}"
  log "       Expected layout (evaluation/datasets/README.md section 2):"
  for ds in "${DATASETS[@]}"; do
    log "         ${CORPUS_DIR}/${ds}/{MANIFEST.yaml,documents/,annotations/,expected/}"
  done
  log "       The corpus must cover fr, ar and fr-ar. No corpus, no benchmark: there is"
  log "       nothing to measure, so nothing is run and nothing is recorded."
  exit 2
fi

MISSING_DATASETS=()
INCOMPLETE_DATASETS=()
PRESENT_DATASETS=()
LANGUAGES_FOUND=()
for ds in "${DATASETS[@]}"; do
  dir="${CORPUS_DIR}/${ds}"
  if [[ ! -d "$dir" ]]; then
    MISSING_DATASETS+=("${REPO_ROOT}/${dir}")
    continue
  fi
  gaps=()
  [[ -r "${dir}/MANIFEST.yaml" ]] || gaps+=("MANIFEST.yaml")
  [[ -d "${dir}/documents" ]] || gaps+=("documents/")
  [[ -d "${dir}/annotations" ]] || gaps+=("annotations/")
  [[ -d "${dir}/expected" ]] || gaps+=("expected/")
  if [[ "${#gaps[@]}" -gt 0 ]]; then
    INCOMPLETE_DATASETS+=("${dir} missing ${gaps[*]}")
    continue
  fi
  PRESENT_DATASETS+=("$ds")
  # Only the value of the `language:` key is read. No other annotation field is touched:
  # annotations carry expected field values, which are document content.
  while IFS= read -r lang; do
    [[ -n "$lang" ]] || continue
    LANGUAGES_FOUND+=("$lang")
  done < <(find "${dir}/annotations" -maxdepth 1 -type f -name '*.yaml' -print0 2>/dev/null \
    | xargs -0 -r sed -nE 's/^language:[[:space:]]*"?([a-z-]+)"?.*/\1/p' 2>/dev/null \
    | sort -u)
done

if [[ "${#MISSING_DATASETS[@]}" -gt 0 || "${#INCOMPLETE_DATASETS[@]}" -gt 0 ]]; then
  log "error: the representative corpus is not assembled."
  for item in "${MISSING_DATASETS[@]+"${MISSING_DATASETS[@]}"}"; do
    log "       missing dataset directory: ${item}"
  done
  for item in "${INCOMPLETE_DATASETS[@]+"${INCOMPLETE_DATASETS[@]}"}"; do
    log "       incomplete dataset: ${item}"
  done
  log "       Each dataset needs MANIFEST.yaml, documents/, annotations/ and expected/."
  log "       expected/ is what makes CER/WER possible; without it this is only a speed test."
  log "       See evaluation/datasets/README.md section 2 and its GUIDELINES.md."
  exit 2
fi

MISSING_LANGS=()
for want in "${REQUIRED_LANGUAGES[@]}"; do
  found=false
  for have in "${LANGUAGES_FOUND[@]+"${LANGUAGES_FOUND[@]}"}"; do
    if [[ "$have" == "$want" ]]; then
      found=true
      break
    fi
  done
  [[ "$found" == true ]] || MISSING_LANGS+=("$want")
done
if [[ "${#MISSING_LANGS[@]}" -gt 0 ]]; then
  die_misuse "the selected datasets declare no annotation for: ${MISSING_LANGS[*]}. The\
 capacity contract asks for a French / Modern Standard Arabic / bilingual corpus\
 (infra/README.md section 4); a partial corpus produces a number that reads like the\
 contract's and is not."
fi

# --- 3. the worker ----------------------------------------------------------
# The worker is checked BEFORE the interpreter on purpose: "the OCR pipeline does not exist"
# is a fact about the environment (exit 3), and it must not be masked by a missing venv on a
# machine that happens to lack one (exit 2).
if [[ ! -r "$RUNNER" ]]; then
  die_env "the benchmark runner does not exist: ${REPO_ROOT}/${RUNNER}. It is planned in\
 services/worker-ocr/README.md section 2 and has not been written, so there is no OCR\
 pipeline to measure. Nothing was run and nothing was recorded."
fi

if [[ -x ".venv/bin/python" ]]; then
  PYTHON_BIN=".venv/bin/python"
else
  die_misuse ".venv/bin/python is missing. The benchmark runner belongs to the worker-ocr\
 package and must not run under the system interpreter."
fi

WORKER_CONTAINER=""
if command -v docker >/dev/null 2>&1 && docker ps >/dev/null 2>&1; then
  WORKER_CONTAINER="$(docker ps \
    --filter "label=com.docker.compose.project=${COMPOSE_PROJECT}" \
    --filter "label=com.docker.compose.service=worker-ocr" \
    --format '{{.ID}}' 2>/dev/null | head -n 1 || true)"
fi
if [[ -z "$WORKER_CONTAINER" ]]; then
  die_env "no running worker-ocr container in compose project '${COMPOSE_PROJECT}'. Peak RSS\
 is a property of that container; without it this run could report throughput but not the\
 memory figure budget.md section 4 needs, so it is not attempted."
fi

# --- 4. preconditions -------------------------------------------------------
if [[ "$OCR_CONCURRENCY" != "1" ]]; then
  record ocr-concurrency fail \
    "OCR_CONCURRENCY is ${OCR_CONCURRENCY}; ${THRESHOLDS_FILE} section 2 pins it to 1 and\
 calls it not negotiable at P0, so this run is not comparable to the contract"
  log "${SCRIPT_NAME}: refusing to produce a number that would be read as the contract's"
  exit 1
fi
record ocr-concurrency pass "OCR_CONCURRENCY=1 as pinned in ${THRESHOLDS_FILE} section 2"

RECORDED_PAGES="$(sed -nE 's/^\|[^|]*\| `OCR_MAX_PAGES_PER_FILE` \| ([0-9]+) \|.*/\1/p' \
  "$THRESHOLDS_FILE" 2>/dev/null | head -n 1)"
if [[ -n "$RECORDED_PAGES" && "$RECORDED_PAGES" != "$OCR_MAX_PAGES_PER_FILE" ]]; then
  record caps-agreement fail \
    "OCR_MAX_PAGES_PER_FILE is ${OCR_MAX_PAGES_PER_FILE} but ${THRESHOLDS_FILE} records\
 ${RECORDED_PAGES} - one setting with two values"
else
  record caps-agreement pass \
    "page cap ${OCR_MAX_PAGES_PER_FILE}, duration cap ${OCR_MAX_DURATION_SECONDS}s in force"
fi

command -v timeout >/dev/null 2>&1 || die_misuse "coreutils 'timeout' is required"

SCRATCH="$(mktemp -d)"
SAMPLER_PID=""
cleanup() {
  if [[ -n "$SAMPLER_PID" ]] && kill -0 "$SAMPLER_PID" 2>/dev/null; then
    kill "$SAMPLER_PID" 2>/dev/null || true
    wait "$SAMPLER_PID" 2>/dev/null || true
  fi
  if [[ -n "${SCRATCH:-}" && -d "$SCRATCH" ]]; then
    find "$SCRATCH" -mindepth 1 -delete
    rmdir "$SCRATCH"
  fi
}
trap cleanup EXIT

# --- 5. run each dataset ----------------------------------------------------
DATASET_LINES=()
TOTAL_PAGES=0
MEASURED=0

sample_worker_rss() {
  local out="$1"
  while true; do
    docker stats --no-stream --format '{{.MemUsage}}' "$WORKER_CONTAINER" \
      >> "$out" 2>/dev/null || true
    sleep "$SAMPLE_INTERVAL"
  done
}

for ds in "${PRESENT_DATASETS[@]}"; do
  doc_count="$(find "${CORPUS_DIR}/${ds}/documents" -maxdepth 1 -type f 2>/dev/null | wc -l)"
  if [[ "$doc_count" -eq 0 ]]; then
    record "dataset[${ds}]" fail "documents/ is empty - nothing to measure"
    continue
  fi
  ds_timeout="$TIMEOUT"
  if [[ "$ds_timeout" -eq 0 ]]; then
    # The ceiling is the contract's per-file cap times the document count, not a guess.
    ds_timeout=$((OCR_MAX_DURATION_SECONDS * doc_count))
  fi
  log "${SCRIPT_NAME}: ${ds}: ${doc_count} document(s), ceiling ${ds_timeout}s"

  rss_file="${SCRATCH}/${ds}.rss"
  : > "$rss_file"
  sample_worker_rss "$rss_file" &
  SAMPLER_PID="$!"

  runner_out="${SCRATCH}/${ds}.json"
  runner_err="${SCRATCH}/${ds}.err"
  runner_rc=0
  timeout "${ds_timeout}" "$PYTHON_BIN" "$RUNNER" \
    --dataset "$ds" \
    --dataset-dir "${CORPUS_DIR}/${ds}" \
    --max-pages-per-file "$OCR_MAX_PAGES_PER_FILE" \
    --max-duration-seconds "$OCR_MAX_DURATION_SECONDS" \
    --json > "$runner_out" 2>"$runner_err" || runner_rc="$?"

  kill "$SAMPLER_PID" 2>/dev/null || true
  wait "$SAMPLER_PID" 2>/dev/null || true
  SAMPLER_PID=""

  if [[ "$runner_rc" -ne 0 ]]; then
    record "dataset[${ds}]" fail \
      "runner exited ${runner_rc} (124 means the ${ds_timeout}s ceiling was hit). Its stderr\
 is deliberately not quoted here because it may contain page text."
    continue
  fi

  parsed="$(python3 - "$runner_out" "$rss_file" <<'PY'
import json, re, sys

result_path, rss_path = sys.argv[1:3]

try:
    with open(result_path, "r", encoding="utf-8") as handle:
        doc = json.load(handle)
except (OSError, ValueError) as exc:
    print("FAIL:runner output is not readable JSON (%s)" % type(exc).__name__)
    raise SystemExit(0)

required = ["dataset", "language", "documents", "pages", "wall_clock_seconds",
            "pages_per_minute", "page_duration_seconds", "peak_rss_bytes", "cer", "wer"]
missing = [key for key in required if not isinstance(doc, dict) or doc.get(key) is None]
percentiles = doc.get("page_duration_seconds") if isinstance(doc, dict) else None
if not isinstance(percentiles, dict):
    percentiles = {}
missing += ["page_duration_seconds.%s" % p for p in ("p50", "p95", "p99")
            if percentiles.get(p) is None]
if missing:
    # An unmeasured metric is never defaulted: the dataset is reported as failed instead.
    print("FAIL:runner returned no " + ", ".join(missing))
    raise SystemExit(0)


def to_mib(raw):
    match = re.match(r"([0-9.]+)\s*([KMGT]?i?B)", raw.strip(), re.I)
    if not match:
        return None
    value, unit = float(match.group(1)), match.group(2).upper().replace("I", "")
    factor = {"B": 1 / 1048576, "KB": 1 / 1024, "MB": 1, "GB": 1024, "TB": 1048576}
    return value * factor.get(unit, 0)


sampled = []
try:
    with open(rss_path, "r", encoding="utf-8") as handle:
        for line in handle:
            mib = to_mib(line.split("/")[0])
            if mib:
                sampled.append(mib)
except OSError:
    pass

print("OK:" + "\x1f".join([
    str(doc["dataset"]),
    str(doc["language"]),
    str(int(doc["documents"])),
    str(int(doc["pages"])),
    "%.3f" % float(doc["wall_clock_seconds"]),
    "%.3f" % float(doc["pages_per_minute"]),
    "%.3f" % float(percentiles["p50"]),
    "%.3f" % float(percentiles["p95"]),
    "%.3f" % float(percentiles["p99"]),
    "%d" % (int(doc["peak_rss_bytes"]) // 1048576),
    ("%d" % int(max(sampled))) if sampled else "-",
    "%.4f" % float(doc["cer"]),
    "%.4f" % float(doc["wer"]),
]))
PY
)"
  if [[ "$parsed" != OK:* ]]; then
    record "dataset[${ds}]" fail "${parsed#FAIL:}"
    continue
  fi
  line="${parsed#OK:}"
  DATASET_LINES+=("$line")
  IFS=$'\x1f' read -r _d lang _docs pages _wall ppm p50 p95 p99 rss_runner rss_sampled \
    cer wer <<< "$line"
  TOTAL_PAGES=$((TOTAL_PAGES + pages))
  MEASURED=$((MEASURED + 1))
  record "dataset[${ds}]" pass \
    "${lang}: ${pages} pages, ${ppm} pages/min, p50 ${p50}s p95 ${p95}s p99 ${p99}s, peak RSS\
 ${rss_runner} MiB (container sampled ${rss_sampled} MiB), CER ${cer}, WER ${wer}"
done

if [[ "$MEASURED" -eq 0 ]]; then
  record benchmark-complete fail "no dataset produced a complete metric set"
fi

# --- 6. measured peak RSS against the worker-ocr budget row -----------------
BUDGET_ROW="$(sed -nE 's/^\| `worker-ocr` \| \*{0,2}([0-9]+)m\*{0,2} \|.*/\1/p' \
  "$BUDGET_FILE" 2>/dev/null | head -n 1)"
if [[ -n "$BUDGET_ROW" && "${#DATASET_LINES[@]}" -gt 0 ]]; then
  worst=0
  for line in "${DATASET_LINES[@]}"; do
    IFS=$'\x1f' read -r _d _l _dc _p _w _ppm _a _b _c rss_runner _s _cer _wer <<< "$line"
    [[ "$rss_runner" -gt "$worst" ]] && worst="$rss_runner"
  done
  if [[ "$worst" -gt "$BUDGET_ROW" ]]; then
    record peak-rss-within-budget fail \
      "peak RSS ${worst} MiB exceeds the ${BUDGET_ROW}m worker-ocr row in ${BUDGET_FILE} -\
 shrink /scratch or re-derive the whole table (section 2), never raise mem_limit alone"
  else
    record peak-rss-within-budget pass \
      "peak RSS ${worst} MiB within the ${BUDGET_ROW}m worker-ocr row"
  fi
else
  record peak-rss-within-budget skip \
    "no worker-ocr row read from ${BUDGET_FILE}, or nothing was measured"
fi

# --- result -----------------------------------------------------------------
STATUS="pass"
[[ "$FAILURES" -gt 0 ]] && STATUS="fail"
TIMESTAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
COMMIT="$(git -C "$REPO_ROOT" rev-parse --short HEAD 2>/dev/null || printf 'unknown')"

render_json() {
  local ids statuses details sets
  ids="$(join_unit "${CHECK_IDS[@]+"${CHECK_IDS[@]}"}")"
  statuses="$(join_unit "${CHECK_STATUSES[@]+"${CHECK_STATUSES[@]}"}")"
  details="$(join_unit "${CHECK_DETAILS[@]+"${CHECK_DETAILS[@]}"}")"
  sets="$(printf '%s\n' "${DATASET_LINES[@]+"${DATASET_LINES[@]}"}")"
  export _CHECK_IDS="$ids" _CHECK_STATUSES="$statuses" _CHECK_DETAILS="$details"
  export _DATASETS="$sets"
  python3 - "$SCRIPT_NAME" "$SCRIPT_VERSION" "$STATUS" "$FAILURES" "$TIMESTAMP" "$COMMIT" \
    "$MEASURED" "$TOTAL_PAGES" "$OCR_MAX_PAGES_PER_FILE" "$OCR_MAX_DURATION_SECONDS" <<'PY'
import json, os, sys

(name, version, status, failures, ts, commit, measured, pages, page_cap,
 duration_cap) = sys.argv[1:11]

fields = ["dataset", "language", "documents", "pages", "wall_clock_seconds",
          "pages_per_minute", "p50_seconds_per_page", "p95_seconds_per_page",
          "p99_seconds_per_page", "peak_rss_mib", "container_sampled_peak_mib", "cer", "wer"]
INTS = ("documents", "pages", "peak_rss_mib", "container_sampled_peak_mib")


def split(key):
    raw = os.environ.get(key, "")
    return raw.split("\x1f") if raw else []


datasets = []
for row in os.environ.get("_DATASETS", "").splitlines():
    if not row.strip():
        continue
    values = row.split("\x1f")
    if len(values) != len(fields):
        continue
    entry = {}
    for key, value in zip(fields, values):
        if value == "-":
            entry[key] = None
        elif key in ("dataset", "language"):
            entry[key] = value
        elif key in INTS:
            entry[key] = int(value)
        else:
            entry[key] = float(value)
    datasets.append(entry)

print(json.dumps({
    "script": name,
    "version": version,
    "timestamp": ts,
    "commit": commit,
    "status": status,
    "failures": int(failures),
    "caps_in_force": {
        "ocr_concurrency": 1,
        "ocr_max_pages_per_file": int(page_cap),
        "ocr_max_duration_seconds": int(duration_cap),
    },
    "datasets_measured": int(measured),
    "pages_measured": int(pages),
    "datasets": datasets,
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
  RAW_REF="${OUT_DIR}/ocr-benchmark-${stamp}.json"
  printf '%s\n' "$RESULT_JSON" > "$RAW_REF"
  log "${SCRIPT_NAME}: raw result written to ${RAW_REF}"
fi

# --- evidence: only a measured run is recorded ------------------------------
if [[ "$WRITE_EVIDENCE" == true && "$MEASURED" -gt 0 ]]; then
  if [[ ! -e "$EVIDENCE_FILE" ]]; then
    mkdir -p "$(dirname "$EVIDENCE_FILE")"
    cat > "$EVIDENCE_FILE" <<'HDR'
# infra/capacity/ocr-benchmark-log.md — OCR benchmark evidence (append-only)

Written by `scripts/ocr-benchmark.sh`, one record per run, oldest first. **Never edit,
reorder or delete a record.** These are the measurements from which the `worker-ocr` row in
[`budget.md`](./budget.md) and the page and duration caps in
[`thresholds.md`](./thresholds.md) are re-derived (budget.md section 4).

Only a run that produced a complete metric set is recorded here. A run that could not measure
writes nothing at all, so the absence of a record means the benchmark did not happen.

Records carry dataset ids, languages, counts, durations, byte counts and error rates. No OCR
text, no annotation value, no corpus filename.

HDR
    log "${SCRIPT_NAME}: created evidence file ${EVIDENCE_FILE}"
  fi
  {
    printf '## %s — %s\n\n' "$TIMESTAMP" "$STATUS"
    printf -- '- commit: `%s`\n' "$COMMIT"
    printf -- '- caps in force: concurrency 1, %s pages/file, %ss/file\n' \
      "$OCR_MAX_PAGES_PER_FILE" "$OCR_MAX_DURATION_SECONDS"
    for line in "${DATASET_LINES[@]}"; do
      IFS=$'\x1f' read -r d lang docs pages wall ppm p50 p95 p99 rss sampled cer wer <<< "$line"
      printf -- '- `%s` (%s): %s doc / %s pages in %ss — %s pages/min, p50 %ss p95 %ss\n' \
        "$d" "$lang" "$docs" "$pages" "$wall" "$ppm" "$p50" "$p95"
      printf '  p99 %ss, peak RSS %s MiB (container sampled %s MiB), CER %s, WER %s\n' \
        "$p99" "$rss" "$sampled" "$cer" "$wer"
    done
    printf -- '- failing checks: %s\n' "$FAILURES"
    printf -- '- raw: %s\n\n' "$RAW_REF"
  } >> "$EVIDENCE_FILE"
  log "${SCRIPT_NAME}: evidence appended to ${EVIDENCE_FILE}"
fi

if [[ "$JSON_OUTPUT" == true ]]; then
  printf '%s\n' "$RESULT_JSON"
fi

if [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} check(s) failed; ${MEASURED} dataset(s) measured"
  exit 1
fi
log "${SCRIPT_NAME}: ${MEASURED} dataset(s), ${TOTAL_PAGES} pages measured"
exit 0
