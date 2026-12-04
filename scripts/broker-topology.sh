#!/usr/bin/env bash
# Declare the RabbitMQ topology the API publishes into. IDEMPOTENT; declares only.
#
# WHY THIS EXISTS
# ---------------
# Nothing declared it. `services/api/app/composition.py:AmqpQueueDepth` reads the back-pressure
# depth with a PASSIVE queue declare, deliberately - "so the probe cannot conjure the queue it is
# measuring and a missing queue is an error rather than a reassuring zero". That is correct, and
# it means some other step has to create the queue. No step did: the vhost had zero queues, so
# the api's /readyz answered
#   {"ready":false,"probes":[{"name":"database","ok":true},{"name":"broker","ok":false,
#    "error_code":"unavailable"}]}
# and the container sat permanently unhealthy behind a working login. Normally the consumer
# declares its own queue, but neither worker can start today (worker-ocr has no OCRia artefact,
# worker-agent refuses on the P2 retrieval stack), so the topology had no owner at all.
#
# THE SOURCE OF TRUTH IS `ROUTES`
# -------------------------------
# services/api/app/jobs/routing.py:ROUTES maps each JobKind to (exchange, routing_key). The table
# below is that table, transcribed - not invented here. Queue name = routing key, which is what
# the api's own back-pressure probe assumes when it passively declares `ocr.extract`.
#
# Keep this in step with ROUTES. A routing key with no bound queue means a published job is
# dropped by the exchange with no error anywhere, which is the one failure mode worse than the
# unhealthy container this replaced.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
CONTAINER="${RABBITMQ_CONTAINER:-docagent-rabbitmq-1}"
VHOST="${RABBITMQ_DEFAULT_VHOST:-docagent}"

# exchange | routing_key (= queue name) | JobKind
# Durable topic exchanges and durable queues: a broker restart must not lose the binding, or the
# next publish is silently discarded until someone re-runs this.
ROUTES=(
  "docagent.ocr.v1|ocr.extract|ocr"
  "docagent.agent.v1|agent.run|agent"
  "docagent.agent.v1|export.render|export"
  "docagent.privacy.erasure.v1|privacy.erase|privacy"
)

usage() {
  cat <<USAGE
${SCRIPT_NAME} - declare the broker exchanges, queues and bindings from jobs/routing.py:ROUTES

  ${SCRIPT_NAME} [--check]

  --check   report what exists and exit non-zero if anything is missing; declares nothing

Environment:
  RABBITMQ_CONTAINER       container running rabbitmq (default: docagent-rabbitmq-1)
  RABBITMQ_DEFAULT_VHOST   vhost to declare into (default: docagent)

Exit: 0 all present (or declared), 1 missing under --check, 2 misuse or broker unreachable.
USAGE
}

CHECK=false
case "${1:-}" in
  --check) CHECK=true ;;
  -h|--help) usage; exit 0 ;;
  "") ;;
  *) usage >&2; exit 2 ;;
esac

docker exec "$CONTAINER" rabbitmqctl status >/dev/null 2>&1 || {
  echo "${SCRIPT_NAME}: ${CONTAINER} is not running or rabbitmqctl is unavailable" >&2
  exit 2
}

# Declared over AMQP, the same protocol the publishers use, rather than through rabbitmqctl.
# `rabbitmqctl eval` cannot do it: #binding{} is a record defined in rabbit's own .hrl, which the
# eval context does not include, so every attempt returns
#   {{:undefined_record, :binding}, ...}
# AMQP also means the declaration is exactly what a publisher would get, including the durability
# and type flags - an exchange declared here with different flags than the api expects would make
# every later publish fail on a channel-level PRECONDITION_FAILED instead of working.
#
# The client is aio-pika inside the api container: it is the unit that publishes these routes, so
# it necessarily has the library. Nothing is written to its filesystem (its rootfs is read-only by
# design); the program arrives on stdin.
AMQP_CLIENT_CONTAINER="${AMQP_CLIENT_CONTAINER:-docagent-api-1}"

declare_all() {
  docker exec -i "$AMQP_CLIENT_CONTAINER" python - "$@" <<'PYEOF'
import asyncio, os, sys

import aio_pika


async def main() -> int:
    url = os.environ["RABBITMQ_URL"]
    connection = await aio_pika.connect_robust(url)
    try:
        channel = await connection.channel()
        for spec in sys.argv[1:]:
            exchange_name, queue_name = spec.split("|", 1)
            # durable=True on both: a broker restart must not lose the binding, or the next
            # publish is discarded by the exchange with no error raised anywhere.
            exchange = await channel.declare_exchange(
                exchange_name, aio_pika.ExchangeType.TOPIC, durable=True
            )
            queue = await channel.declare_queue(queue_name, durable=True)
            # Routing key == queue name, which is what jobs/routing.py:ROUTES publishes with and
            # what the api's back-pressure probe passively declares.
            await queue.bind(exchange, routing_key=queue_name)
            print(f"declared {queue_name} <- {exchange_name}")
    finally:
        await connection.close()
    return 0


raise SystemExit(asyncio.run(main()))
PYEOF
}

missing=0
pending=()
for row in "${ROUTES[@]}"; do
  IFS='|' read -r exchange queue kind <<<"$row"
  if docker exec "$CONTAINER" rabbitmqctl list_queues -p "$VHOST" --quiet --no-table-headers name \
       2>/dev/null | grep -qx "$queue"; then
    printf '  ok       %-28s %-30s (%s)\n' "$queue" "$exchange" "$kind"
    continue
  fi
  if [[ "$CHECK" == true ]]; then
    printf '  MISSING  %-28s %-30s (%s)\n' "$queue" "$exchange" "$kind"
    missing=$((missing + 1))
    continue
  fi
  pending+=("${exchange}|${queue}")
  printf '  to-do    %-28s %-30s (%s)\n' "$queue" "$exchange" "$kind"
done

# One connection for all of them: four connections would be four audit entries for one operation.
if (( ${#pending[@]} )); then
  declare_all "${pending[@]}" | sed 's/^/  /'
fi

if [[ "$CHECK" == true && $missing -gt 0 ]]; then
  echo "${SCRIPT_NAME}: ${missing} queue(s) missing; run without --check to declare them" >&2
  exit 1
fi
echo "${SCRIPT_NAME}: topology matches jobs/routing.py:ROUTES (${#ROUTES[@]} route(s), vhost ${VHOST})"
