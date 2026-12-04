#!/usr/bin/env bash
# Render the Nginx edge configuration from its templates.
#
# Nginx has no environment-variable support and the image deliberately has no entrypoint:
# `infra/docker/edge-auth.Dockerfile` deletes /docker-entrypoint.d so nothing runs as root
# against a read-only rootfs. So the templates under apps/edge-auth/nginx/ are rendered HERE,
# on the host, and bind-mounted read-only over the image's config tree.
#
# apps/edge-auth/README.md section 3.2 described this step; nothing implemented it, so the
# Nginx edge had never been rendered and `nginx -t` had never seen the real configuration.
#
# Writes only into the output directory. Substitutes ONLY the names listed below: envsubst
# with no argument list would also eat Nginx's own $host, $remote_addr and $upstream_* runtime
# variables, silently emptying them and producing a config that starts and misroutes.
set -euo pipefail

SCRIPT_NAME="render-edge-nginx.sh"
SRC="apps/edge-auth/nginx"
OUT="${1:-}"

# Every placeholder the templates use. Keep this list in step with them; a name that appears
# in a template and not here is left as a literal ${NAME} and Nginx fails loudly at test time,
# which is the outcome we want over a silent empty value.
VARS=(
  API_UPSTREAM_URL
  EDGE_DEV_REMOTE_GROUPS
  EDGE_INTERNAL_ADDRESS
  EDGE_MAX_BODY_SIZE
  EDGE_PUBLIC_HOSTNAME
  EDGE_RATE_LIMIT_API_PER_MINUTE
  EDGE_RATE_LIMIT_LOGIN_PER_MINUTE
  EDGE_TLS_CERT_PATH
  EDGE_TLS_KEY_PATH
  REALTIME_UPSTREAM_URL
  TINYAUTH_FORWARD_AUTH_URL
  TINYAUTH_UPSTREAM_URL
  WEB_UPSTREAM_URL
)

usage() {
  cat <<USAGE
${SCRIPT_NAME} - render the Nginx edge config from apps/edge-auth/nginx/

  ${SCRIPT_NAME} <output-dir>

Reads every name in VARS from the environment and refuses if one is unset: an edge rendered
with an empty upstream would start and route nowhere. Writes nginx.conf, conf.d/ and
snippets/ into <output-dir>, which is created if absent and never deleted by this script.
USAGE
}

if [[ -z "$OUT" || "$OUT" == "--help" || "$OUT" == "-h" ]]; then
  usage
  [[ -z "$OUT" ]] && exit 2 || exit 0
fi

command -v envsubst >/dev/null 2>&1 || {
  echo "${SCRIPT_NAME}: envsubst is required (package: gettext)" >&2
  exit 2
}
[[ -d "$SRC" ]] || { echo "${SCRIPT_NAME}: ${SRC} not found - run from the repository root" >&2; exit 2; }

# EDGE_DEV_REMOTE_GROUPS is the one name whose correct production value is EMPTY: it feeds a
# fallback that grants roles, so "unset" must mean "grant nothing", not "refuse to render".
# Declared here so it renders as an empty string rather than surviving as a literal ${NAME}.
: "${EDGE_DEV_REMOTE_GROUPS:=}"
export EDGE_DEV_REMOTE_GROUPS

missing=()
for name in "${VARS[@]}"; do
  [[ "$name" == "EDGE_DEV_REMOTE_GROUPS" ]] && continue
  [[ -n "${!name:-}" ]] || missing+=("$name")
done
if (( ${#missing[@]} )); then
  # Names only. A value here would be a credential or an internal address in a log line.
  echo "${SCRIPT_NAME}: unset required variable(s): ${missing[*]}" >&2
  exit 2
fi

SUBST=""
for name in "${VARS[@]}"; do SUBST+="\${${name}} "; done

mkdir -p "$OUT/conf.d" "$OUT/snippets"
count=0
while IFS= read -r -d "" file; do
  rel="${file#"$SRC"/}"
  mkdir -p "$OUT/$(dirname "$rel")"
  envsubst "$SUBST" < "$file" > "$OUT/$rel"
  count=$((count + 1))
done < <(find "$SRC" -type f -name "*.conf" -print0)

# A placeholder that survived means a name is missing from VARS above.
if grep -rqE '\$\{[A-Z_]+\}' "$OUT"; then
  echo "${SCRIPT_NAME}: a \${NAME} placeholder survived rendering - add it to VARS" >&2
  grep -rhoE '\$\{[A-Z_]+\}' "$OUT" | sort -u >&2
  exit 1
fi

echo "${SCRIPT_NAME}: rendered ${count} file(s) into ${OUT}"
