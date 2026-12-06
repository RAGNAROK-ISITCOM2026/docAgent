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
QDRANT=docagent-dev-qdrant
TINYAUTH=docagent-dev-tinyauth
EDGE=docagent-dev-edge
NET=docagent-dev

# The digest pinned in infra/docker/pins.lock for the `qdrant` compose profile, so the dev
# container and the deployed one are the same build.
QDRANT_IMAGE=qdrant/qdrant:v1.15.0@sha256:709bd2656bb929b745a956260f61a6395d09f8eed72c5bf2131985ae70f95974

# The second loopback address the agent worker originates its internal calls from.
#
# This is not decoration. `internal_principal` refuses a worker whose peer address falls inside
# API_TRUSTED_PROXY_CIDRS, and settings refuse to start when the two CIDR sets overlap -- in
# production the separation is real (docagent-internal vs docagent-edge), but on one host the
# api, the web BFF and the worker would all present 127.0.0.1. 127.0.0.2 is loopback too, so
# nothing is exposed; the api keeps binding 127.0.0.1 and simply sees two different peers.
WORKER_SOURCE_IP=127.0.0.2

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

  # Qdrant. Started so QDRANT_URL points at something real; retrieval does NOT use it yet --
  # ADR 0005 keeps the vector store optional and no client adapter is written, so the agent
  # retrieves lexically over /internal/v1/runs/{id}/evidence-blocks. Running it here is what
  # lets the index work be developed against a live instance instead of a mock.
  # Port 56333, not 6333: a workstation commonly already runs a Qdrant on the default.
  docker start "$QDRANT" >/dev/null 2>&1 || docker run -d --name "$QDRANT" --network "$NET" \
    "${PROBE_LABEL[@]}" \
    -p 127.0.0.1:56333:6333 \
    -e QDRANT__TELEMETRY_DISABLED=true \
    -e QDRANT__SERVICE__ENABLE_CORS=false \
    "$QDRANT_IMAGE" >/dev/null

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
  echo "Now, in four terminals:"
  echo "  api  : set -a && . infra/env/api.env && set +a && \\"
  echo "         PYTHONPATH=services/api:services/shared \\"
  echo "         .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --app-dir services/api --reload"
  echo "  web  : bun run dev          # http://127.0.0.1:3200"
  echo "  agent: bash scripts/dev-stack.sh worker   # without it a run never leaves 'accepted'"
  echo "  e2e  : bun run test:e2e"
}

# The agent worker, on the host beside the api and the web unit.
#
# Nothing consumed `agent.run` before this existed: POST /jobs published the message, the run row
# was written as `accepted`, and there it stayed -- which is what the run page reports when it
# shows "Accepted" with no steps and no tool calls. The live stream is driven by the worker's own
# per-node progress calls, so a stack with no worker has nothing to stream.
worker() {
  require_env
  [[ -f infra/env/worker-agent.env ]] || {
    echo "infra/env/worker-agent.env missing (gitignored; copy the .example and fill it)" >&2
    exit 1
  }
  set -a; . infra/env/worker-agent.env; set +a

  local missing=()
  [[ -n "${RABBITMQ_URL:-}" ]]    || missing+=(RABBITMQ_URL)
  [[ -n "${INTERNAL_API_URL:-}" ]] || missing+=(INTERNAL_API_URL)
  if [[ ${#missing[@]} -gt 0 ]]; then
    echo "worker-agent.env is missing: ${missing[*]}" >&2
    echo "The worker refuses to start without them (exit 78), by design." >&2
    exit 1
  fi

  # Fail here, with the reason, rather than letting the worker dead-letter every delivery on a
  # 403 that reads like a network fault. The api must name this worker and admit its peer.
  local api_env=infra/env/api.env
  grep -qE "^API_INTERNAL_AGENT_SERVICE_IDS=.+" "$api_env" || {
    echo "api.env has no API_INTERNAL_AGENT_SERVICE_IDS: the api allows no agent worker," >&2
    echo "so every callback is refused 403 service_not_allowed." >&2
    exit 1
  }
  grep -qE "^API_INTERNAL_PEER_CIDRS=.+" "$api_env" || {
    echo "api.env has no API_INTERNAL_PEER_CIDRS: /internal/v1 is closed (internal_disabled)." >&2
    exit 1
  }

  local venv=services/worker-agent/.venv
  [[ -x "$venv/bin/python" ]] || {
    echo "$venv missing. Run: (cd services/worker-agent && uv sync --extra runtime)" >&2
    exit 1
  }
  "$venv/bin/python" -c 'import httpx, aio_pika' 2>/dev/null || {
    echo "the runtime extra is not installed in $venv" >&2
    echo "Run: (cd services/worker-agent && uv sync --extra runtime)" >&2
    exit 1
  }

  echo "worker-agent: queue ${AGENT_RUNS_QUEUE:-agent.run}, api ${INTERNAL_API_URL}"
  echo "source address ${INTERNAL_API_LOCAL_ADDRESS:-<default>} (must be inside API_INTERNAL_PEER_CIDRS)"
  PYTHONPATH="$REPO_ROOT/services/worker-agent:$REPO_ROOT/services/shared" \
    exec "$venv/bin/python" -m orchestrator.entrypoint
}

down() {
  # Stops the containers this script started. It never removes them, and never touches a
  # container it did not create.
  docker stop "$EDGE" "$TINYAUTH" "$PG" "$REDIS" "$MQ" "$QDRANT" >/dev/null 2>&1 || true
  echo "docagent dev containers stopped (not removed; data volumes intact)."
}

case "${1:-up}" in
  up) up ;;
  down) down ;;
  worker) worker ;;
  *) echo "usage: $0 [up|down|worker]" >&2; exit 2 ;;
esac
