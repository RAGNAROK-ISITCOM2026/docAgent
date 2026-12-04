#!/usr/bin/env bash
# Generate DocAgent production secrets on a workstation:
#   - push them to the GitHub environment with gh (--push)
#   - write the per-unit env files the VPS needs into the output folder, never into the repo
#   - make a gpg-encrypted archive of the whole bundle for safekeeping
# No value is ever printed. Every file is 0600 and the folder 0700.
#
# Non-interactive use: DOCAGENT_BACKUP_PASSFILE names a file holding the backup passphrase;
# the prompted values can be fed on stdin in prompt order.
set -Eeuo pipefail
umask 077

REPO_ROOT="$(git rev-parse --show-toplevel)"      # read only: the .env.example templates
OUT="${HOME}/docagent-secrets"
PUSH=false; FORCE=false; GH_ENV="production"; GH_REPO=""
UNITS=(data api web edge-auth worker-ocr worker-agent observability)

usage() { echo "usage: $0 [--push] [--repo OWNER/NAME] [--env NAME] [--out DIR] [--force]"; }
while [[ $# -gt 0 ]]; do case "$1" in
  --push) PUSH=true ;; --force) FORCE=true ;;
  --repo) GH_REPO="$2"; shift ;; --env) GH_ENV="$2"; shift ;; --out) OUT="$2"; shift ;;
  -h|--help) usage; exit 0 ;; *) usage; exit 2 ;;
esac; shift; done

command -v openssl >/dev/null || { echo "openssl is required" >&2; exit 1; }
command -v gpg     >/dev/null || { echo "gpg is required for the encrypted backup" >&2; exit 1; }
if $PUSH; then gh auth status >/dev/null 2>&1 || { echo "run: gh auth login" >&2; exit 1; }; fi
if [[ -e "$OUT" ]] && ! $FORCE; then echo "$OUT exists (use --force)" >&2; exit 1; fi

rand() { openssl rand -hex "${1:-24}"; }   # hex only: safe inside URLs and env files
ask()  { local v; read -r -p "$2: " v; printf -v "$1" '%s' "$v"; }
ask_secret() { local v; read -r -s -p "$2 (hidden, Enter to skip): " v; echo; printf -v "$1" '%s' "$v"; }

echo "== Values that cannot be generated =="
ask EDGE_PUBLIC_HOSTNAME "Public hostname, DNS pointing at the VPS (e.g. docagent.example.com)"
[[ -n "$EDGE_PUBLIC_HOSTNAME" ]] || { echo "hostname is required" >&2; exit 1; }
ask EDGE_ACME_EMAIL "Email for Let's Encrypt certificate notices"
ask ADMIN_USER      "First sign-in username"
ask_secret ANTHROPIC_API_KEY         "Anthropic API key (platform LLM key)"
ask_secret GITHUB_DOCS_TOKEN         "GitHub docs token (optional feature)"
ask_secret OBS_EXTERNAL_BEARER_TOKEN "External observability bearer token (optional)"

POSTGRES_DB=docagent; POSTGRES_USER=docagent_admin; POSTGRES_PASSWORD=$(rand)
REDIS_PASSWORD=$(rand)
RABBITMQ_DEFAULT_USER=docagent; RABBITMQ_DEFAULT_PASS=$(rand); RABBITMQ_VHOST=docagent
VGW_ROOT_ACCESS_KEY=$(rand 10); VGW_ROOT_SECRET_KEY=$(rand 24)
# rand N gives 2N hex characters. Tinyauth validates SECRET as exactly 32 characters (`len`) and
# refused to start on the 64 that `rand 32` produced (first VPS deploy, 2026-12-04).
TINYAUTH_SESSION_SECRET=$(rand 16); WEB_SERVER_SESSION_SECRET=$(rand 32)
DOCAGENT_PROBE_TOKEN=$(rand 32)
API_DB_PW=$(rand); WORKER_DB_PW=$(rand); AUDITOR_DB_PW=$(rand)
ADMIN_PASSWORD=$(rand 12)

PG="postgres:5432/$POSTGRES_DB"
AMQP="amqp://$RABBITMQ_DEFAULT_USER:$RABBITMQ_DEFAULT_PASS@rabbitmq:5672/$RABBITMQ_VHOST"
REDIS_URL="redis://:$REDIS_PASSWORD@redis:6379/0"
# psycopg (v3), not psycopg2: the api image's `migrations` extra installs psycopg[binary] only
# (services/api/pyproject.toml), and env.py passes a non-asyncpg driver through unchanged.
MIGRATIONS_DATABASE_URL="postgresql+psycopg://$POSTGRES_USER:$POSTGRES_PASSWORD@$PG"
API_DATABASE_URL="postgresql+asyncpg://docagent_api_login:$API_DB_PW@$PG"
WORKER_DATABASE_URL="postgresql://docagent_worker_login:$WORKER_DB_PW@$PG"

on() { [[ -n "$1" ]] && echo true || echo false; }
LLM_PLATFORM_KEY_ENABLED=$(on "$ANTHROPIC_API_KEY")
GITHUB_DOCS_ENABLED=$(on "$GITHUB_DOCS_TOKEN")
OBS_EXTERNAL_ENABLED=$(on "$OBS_EXTERNAL_BEARER_TOKEN")

# One broker user and the S3 root key for every unit: the simplest first deploy. Per-unit
# identities need users created inside RabbitMQ and VersityGW first.
declare -A S=(
  [POSTGRES_DB]=$POSTGRES_DB [POSTGRES_USER]=$POSTGRES_USER [POSTGRES_PASSWORD]=$POSTGRES_PASSWORD
  [REDIS_PASSWORD]=$REDIS_PASSWORD
  [RABBITMQ_DEFAULT_USER]=$RABBITMQ_DEFAULT_USER [RABBITMQ_DEFAULT_PASS]=$RABBITMQ_DEFAULT_PASS
  [VGW_ROOT_ACCESS_KEY]=$VGW_ROOT_ACCESS_KEY [VGW_ROOT_SECRET_KEY]=$VGW_ROOT_SECRET_KEY
  [TINYAUTH_SESSION_SECRET]=$TINYAUTH_SESSION_SECRET [WEB_SERVER_SESSION_SECRET]=$WEB_SERVER_SESSION_SECRET
  [MIGRATIONS_DATABASE_URL]=$MIGRATIONS_DATABASE_URL
  [API_DATABASE_URL]=$API_DATABASE_URL [API_REDIS_URL]=$REDIS_URL [API_RABBITMQ_URL]=$AMQP
  [API_S3_ACCESS_KEY_ID]=$VGW_ROOT_ACCESS_KEY [API_S3_SECRET_ACCESS_KEY]=$VGW_ROOT_SECRET_KEY
  [WORKER_OCR_DATABASE_URL]=$WORKER_DATABASE_URL [WORKER_OCR_RABBITMQ_URL]=$AMQP
  [WORKER_OCR_S3_ACCESS_KEY_ID]=$VGW_ROOT_ACCESS_KEY [WORKER_OCR_S3_SECRET_ACCESS_KEY]=$VGW_ROOT_SECRET_KEY
  [WORKER_AGENT_DATABASE_URL]=$WORKER_DATABASE_URL [WORKER_AGENT_RABBITMQ_URL]=$AMQP
  [WORKER_AGENT_S3_ACCESS_KEY_ID]=$VGW_ROOT_ACCESS_KEY [WORKER_AGENT_S3_SECRET_ACCESS_KEY]=$VGW_ROOT_SECRET_KEY
  [DOCAGENT_PROBE_TOKEN]=$DOCAGENT_PROBE_TOKEN
)
[[ -n "$ANTHROPIC_API_KEY" ]]         && S[ANTHROPIC_API_KEY]=$ANTHROPIC_API_KEY
[[ -n "$OBS_EXTERNAL_BEARER_TOKEN" ]] && S[OBS_EXTERNAL_BEARER_TOKEN]=$OBS_EXTERNAL_BEARER_TOKEN
# GitHub rejects any secret or variable whose name starts with GITHUB_ (HTTP 422), so the
# workflow's GITHUB_DOCS_TOKEN / GITHUB_DOCS_ENABLED can never be set there. They still go into
# worker-agent.env below; the workflow needs renaming before the feature can be enabled via CI.
if [[ -n "$GITHUB_DOCS_TOKEN" ]]; then
  echo "note: GITHUB_DOCS_TOKEN cannot be stored as a GitHub secret (reserved prefix); env file only" >&2
fi

declare -A VARS=(
  [EDGE_PUBLIC_HOSTNAME]=$EDGE_PUBLIC_HOSTNAME [EDGE_PROXY]=caddy [LOG_LEVEL]=info
  [LLM_PLATFORM_KEY_ENABLED]=$LLM_PLATFORM_KEY_ENABLED [OBS_EXTERNAL_ENABLED]=$OBS_EXTERNAL_ENABLED
)

# ---- 1. the bundle ----
rm -rf "$OUT"; mkdir -p "$OUT/env"; chmod 700 "$OUT" "$OUT/env"
for k in "${!S[@]}";    do printf '%s=%s\n' "$k" "${S[$k]}";    done | sort >"$OUT/github-secrets.env"
for k in "${!VARS[@]}"; do printf '%s=%s\n' "$k" "${VARS[$k]}"; done | sort >"$OUT/github-variables.env"
cat >"$OUT/role-passwords.sql" <<SQL
-- Run once on the VPS AFTER the first migration (roles are created without a password):
--   docker compose exec -T postgres psql -U $POSTGRES_USER -d $POSTGRES_DB < role-passwords.sql
ALTER ROLE docagent_api_login     PASSWORD '$API_DB_PW';
ALTER ROLE docagent_worker_login  PASSWORD '$WORKER_DB_PW';
ALTER ROLE docagent_auditor_login PASSWORD '$AUDITOR_DB_PW';
SQL
printf 'username=%s\npassword=%s\n' "$ADMIN_USER" "$ADMIN_PASSWORD" >"$OUT/admin-login.txt"
if command -v htpasswd >/dev/null; then
  htpasswd -nbB "$ADMIN_USER" "$ADMIN_PASSWORD" >"$OUT/tinyauth-users.txt"
else
  echo "note: htpasswd missing (apt install apache2-utils); no Tinyauth hash written" >&2
fi

# ---- 2. env files for the VPS, built from the repo's templates ----
set_key() {  # file key value: replace the KEY= line, append when absent
  local f="$1" tmp; tmp="$(mktemp "$f.XXXX")"
  K="$2" V="$3" awk 'BEGIN{k=ENVIRON["K"]; v=ENVIRON["V"]; d=0}
    index($0, k"=")==1 {print k"="v; d=1; next} {print} END{if(!d) print k"="v}' "$f" >"$tmp"
  mv "$tmp" "$f"; chmod 600 "$f"
}
E="$OUT/env"
for u in "${UNITS[@]}"; do cp "$REPO_ROOT/infra/env/$u.env.example" "$E/$u.env"; chmod 600 "$E/$u.env"; done
for k in POSTGRES_DB POSTGRES_USER POSTGRES_PASSWORD REDIS_PASSWORD RABBITMQ_DEFAULT_USER \
         RABBITMQ_DEFAULT_PASS VGW_ROOT_ACCESS_KEY VGW_ROOT_SECRET_KEY; do
  set_key "$E/data.env" "$k" "${S[$k]}"
done
set_key "$E/data.env" REDISCLI_AUTH "$REDIS_PASSWORD"
set_key "$E/data.env" RABBITMQ_DEFAULT_VHOST "$RABBITMQ_VHOST"
set_key "$E/api.env" DATABASE_URL "$API_DATABASE_URL"
set_key "$E/api.env" REDIS_URL "$REDIS_URL"
set_key "$E/api.env" RABBITMQ_URL "$AMQP"
set_key "$E/api.env" S3_ACCESS_KEY_ID "$VGW_ROOT_ACCESS_KEY"
set_key "$E/api.env" S3_SECRET_ACCESS_KEY "$VGW_ROOT_SECRET_KEY"
set_key "$E/api.env" LLM_PLATFORM_KEY_ENABLED "$LLM_PLATFORM_KEY_ENABLED"
[[ -n "$ANTHROPIC_API_KEY" ]] && set_key "$E/api.env" ANTHROPIC_API_KEY "$ANTHROPIC_API_KEY"
for u in worker-ocr worker-agent; do
  set_key "$E/$u.env" DATABASE_URL "$WORKER_DATABASE_URL"
  set_key "$E/$u.env" RABBITMQ_URL "$AMQP"
  set_key "$E/$u.env" S3_ACCESS_KEY_ID "$VGW_ROOT_ACCESS_KEY"
  set_key "$E/$u.env" S3_SECRET_ACCESS_KEY "$VGW_ROOT_SECRET_KEY"
done
set_key "$E/worker-agent.env" LLM_PLATFORM_KEY_ENABLED "$LLM_PLATFORM_KEY_ENABLED"
set_key "$E/worker-agent.env" GITHUB_DOCS_ENABLED "$GITHUB_DOCS_ENABLED"
[[ -n "$ANTHROPIC_API_KEY" ]] && set_key "$E/worker-agent.env" ANTHROPIC_API_KEY "$ANTHROPIC_API_KEY"
[[ -n "$GITHUB_DOCS_TOKEN" ]] && set_key "$E/worker-agent.env" GITHUB_DOCS_TOKEN "$GITHUB_DOCS_TOKEN"
set_key "$E/web.env" WEB_SERVER_SESSION_SECRET "$WEB_SERVER_SESSION_SECRET"
set_key "$E/web.env" NEXT_PUBLIC_APP_URL "https://$EDGE_PUBLIC_HOSTNAME"
set_key "$E/edge-auth.env" TINYAUTH_SESSION_SECRET "$TINYAUTH_SESSION_SECRET"
set_key "$E/edge-auth.env" EDGE_PUBLIC_HOSTNAME "$EDGE_PUBLIC_HOSTNAME"
set_key "$E/edge-auth.env" EDGE_ACME_EMAIL "$EDGE_ACME_EMAIL"
if [[ -n "$OBS_EXTERNAL_BEARER_TOKEN" ]]; then
  set_key "$E/observability.env" OBS_EXTERNAL_BEARER_TOKEN "$OBS_EXTERNAL_BEARER_TOKEN"
fi

# ---- 3. push to GitHub ----
if $PUSH; then
  [[ -n "$GH_REPO" ]] || GH_REPO="$(gh repo view --json nameWithOwner -q .nameWithOwner)"
  # Secrets can only be set on an environment that exists; PUT is idempotent.
  gh api -X PUT "repos/$GH_REPO/environments/$GH_ENV" >/dev/null
  args=(--env "$GH_ENV" --repo "$GH_REPO")
  for k in "${!S[@]}"; do   # value on stdin, never on the command line
    printf '%s' "${S[$k]}" | gh secret set "$k" "${args[@]}" >/dev/null && echo "  secret   $k"
  done
  for k in "${!VARS[@]}"; do
    gh variable set "$k" --body "${VARS[$k]}" "${args[@]}" >/dev/null && echo "  variable $k"
  done
fi

# ---- 4. encrypted backup ----
ARCHIVE="$OUT.tar.gz.gpg"
gpg_args=(--symmetric --cipher-algo AES256 --yes -o "$ARCHIVE")
if [[ -n "${DOCAGENT_BACKUP_PASSFILE:-}" ]]; then
  gpg_args+=(--batch --pinentry-mode loopback --passphrase-file "$DOCAGENT_BACKUP_PASSFILE")
fi
tar -C "$(dirname "$OUT")" -czf - "$(basename "$OUT")" | gpg "${gpg_args[@]}"
chmod 600 "$ARCHIVE"

echo
echo "Done. No value was printed."
echo "  bundle : $OUT/   (env/ = the files the VPS needs)"
echo "  backup : $ARCHIVE"
