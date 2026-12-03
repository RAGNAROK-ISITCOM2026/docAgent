#!/usr/bin/env bash
# Local developer stack. NOT the VPS deployment -- infra/compose/ is that, and it cannot build
# yet (no `dev` Dockerfile target, no base images, two unpinned images). This runs the three
# data services as plain containers and the api and web on the host.
#
# Host ports are deliberately non-default: this machine already runs other projects on
# 5432/6379/5672. Everything binds to loopback only.
set -Eeuo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

PG=docagent-dev-pg
REDIS=docagent-dev-redis
MQ=docagent-dev-mq
TINYAUTH=docagent-dev-tinyauth
EDGE=docagent-dev-edge
NET=docagent-dev

require_env() {
  [[ -f infra/env/data.env && -f infra/env/api.env ]] || {
    echo "infra/env/*.env missing. They are gitignored; regenerate them before starting." >&2
    exit 1
  }
}

# scripts/vps-capacity-probe.sh selects units by this label, so a container started here
# without it is invisible to the probe and every run reports "units sampled: 0".
PROBE_LABEL=(--label com.docker.compose.project=docagent)

up() {
  require_env
  set -a; . infra/env/data.env; set +a
  docker network create "$NET" >/dev/null 2>&1 || true

  docker start "$PG" >/dev/null 2>&1 || docker run -d --name "$PG" --network "$NET" \
    "${PROBE_LABEL[@]}" \
    -p 127.0.0.1:55432:5432 \
    -e POSTGRES_DB="$POSTGRES_DB" -e POSTGRES_USER="$POSTGRES_USER" \
    -e POSTGRES_PASSWORD="$POSTGRES_PASSWORD" \
    -e POSTGRES_INITDB_ARGS=--data-checksums postgres:17.6-alpine >/dev/null

  docker start "$REDIS" >/dev/null 2>&1 || docker run -d --name "$REDIS" --network "$NET" \
    "${PROBE_LABEL[@]}" \
    -p 127.0.0.1:56379:6379 redis:7.4-alpine \
    sh -c "exec redis-server --requirepass \"$REDIS_PASSWORD\" --maxmemory 128mb \
      --maxmemory-policy allkeys-lru --save '' --appendonly no" >/dev/null

  docker start "$MQ" >/dev/null 2>&1 || docker run -d --name "$MQ" --network "$NET" \
    "${PROBE_LABEL[@]}" \
    -p 127.0.0.1:55672:5672 \
    -e RABBITMQ_DEFAULT_USER="$RABBITMQ_DEFAULT_USER" \
    -e RABBITMQ_DEFAULT_PASS="$RABBITMQ_DEFAULT_PASS" \
    -e RABBITMQ_DEFAULT_VHOST="$RABBITMQ_DEFAULT_VHOST" rabbitmq:4.1 >/dev/null

  echo "waiting for postgres..."
  for _ in $(seq 1 30); do
    docker exec "$PG" pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1 && break
    sleep 1
  done

  # Alembic runs on the sync driver: env.py passes psycopg2's connect_timeout.
  set -a; . infra/env/api.env; set +a
  DATABASE_URL="${DATABASE_URL/+asyncpg/+psycopg2}" \
  PYTHONPATH="$REPO_ROOT/services/api:$REPO_ROOT/services/shared" \
    .venv/bin/alembic -c packages/db/migrations/alembic.ini upgrade head

  # Identity edge. Tinyauth issues the session; Caddy asserts Remote-User from the
  # forward-auth response and strips anything the client sent.
  set -a; . infra/env/edge-auth.env; set +a
  docker start "$TINYAUTH" >/dev/null 2>&1 || docker run -d --name "$TINYAUTH" --network "$NET" \
    "${PROBE_LABEL[@]}" \
    -e APP_URL="http://localhost:${DEV_EDGE_PORT:-8080}" -e SECRET="$TINYAUTH_SECRET32" \
    -e USERS="$TINYAUTH_USERS" -e COOKIE_SECURE=false -e DISABLE_CONTINUE=true \
    -e SESSION_EXPIRY=28800 ghcr.io/steveiliop56/tinyauth:v3 >/dev/null

  docker start "$EDGE" >/dev/null 2>&1 || docker run -d --name "$EDGE" --network "$NET" \
    "${PROBE_LABEL[@]}" \
    -p "127.0.0.1:${DEV_EDGE_PORT:-8080}:8080" \
    --add-host host.docker.internal:host-gateway \
    -e TINYAUTH_UPSTREAM="$TINYAUTH:3000" \
    -e WEB_UPSTREAM="host.docker.internal:3200" \
    -e API_UPSTREAM="host.docker.internal:8000" \
    -e DEV_REMOTE_GROUPS="$DEV_REMOTE_GROUPS" \
    -e DEV_POST_LOGIN_URL="${DEV_POST_LOGIN_URL:?set DEV_POST_LOGIN_URL in infra/env/edge-auth.env}" \
    -v "$REPO_ROOT/apps/edge-auth/caddy-dev/Caddyfile:/etc/caddy/Caddyfile:ro" \
    caddy:2.9.1-alpine >/dev/null

  echo
  echo "stack up. Open http://localhost:${DEV_EDGE_PORT:-8080} and sign in."
  echo "Credentials: grep DEV_LOGIN infra/env/edge-auth.env"
  echo
  echo "Now, in three terminals:"
  echo "  api  : set -a && . infra/env/api.env && set +a && \\"
  echo "         PYTHONPATH=services/api:services/shared \\"
  echo "         .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --app-dir services/api --reload"
  echo "  web  : bun run dev          # http://127.0.0.1:3200"
  echo "  e2e  : bun run test:e2e"
}

down() {
  # Stops the containers this script started. It never removes them, and never touches a
  # container it did not create.
  docker stop "$EDGE" "$TINYAUTH" "$PG" "$REDIS" "$MQ" >/dev/null 2>&1 || true
  echo "docagent dev containers stopped (not removed; data volumes intact)."
}

case "${1:-up}" in
  up) up ;;
  down) down ;;
  *) echo "usage: $0 [up|down]" >&2; exit 2 ;;
esac
