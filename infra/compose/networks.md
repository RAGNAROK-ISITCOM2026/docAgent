# infra/compose/networks.md — the network matrix

> Status: **specified**, not deployed. No reachability test has been executed against a VPS.
> Source of truth for the numbers: [`../README.md`](../README.md) section 3.

## 1. The assertion CI must check

> **Exactly one `ports:` entry exists in the entire deployment, and it belongs to `edge-auth`.**

Nothing else publishes a port — not `api`, not `postgres`, not RabbitMQ's management plugin
(which is not even installed), not in `compose.dev.yaml`, not on `127.0.0.1`, not temporarily
for debugging. Reach a unit with `docker compose exec`, or through `edge-auth`, or not at all.

Machine-checkable form, over the fully merged configuration:

```
docker compose -f compose.yaml -f compose.observability.yaml -f compose.prod.yaml config --format json \
  | jq -e '[ .services | to_entries[] | select(.value.ports != null) | .key ] == ["edge-auth"]'
```

Three sibling assertions belong in the same CI job, over the same merged output:

```
jq -e '[ .services[].volumes // [] | .[]? | (.source // "") ] | map(test("docker\\.sock|^/proc|^/sys|^/var/run$|^/etc/(shadow|ssh)|^/root|^/home")) | any | not'
jq -e '[ .services[] | (.privileged // false), (.cap_add // [])[] ] | all(. == false)'
jq -e '[ .services[].image ] | map(test(":latest$|^[^:@]+$")) | any | not'
```

They encode: no Docker socket and no sensitive host path, no `privileged` and no added
capability, no moving tag.

## 2. Networks

| Network | Driver | Subnet | `internal` | Members |
| --- | --- | --- | --- | --- |
| `docagent-edge` | bridge | 172.27.0.0/24 | no | `edge-auth` only |
| `docagent-internal` | bridge | 172.28.0.0/24 | **yes** | every unit, including `tinyauth` |
| `docagent-egress` | bridge | 172.29.0.0/24 | no | `api`, `worker-agent`; `alloy` under `obs-external`; `worker-github-docs` under `github-docs` |

`docagent-internal` is `internal: true`, so Docker installs no default route and no NAT for it.
Every member is **egress-denied by construction**, not by policy — including `web`, `worker-ocr`
and all four data services.

**Why a third network.** The shared conventions name two networks. `internal: true` is the
strongest possible default, but it is absolute: a container on `docagent-internal` alone cannot
reach the antivirus scanner or a tenant-activated LLM endpoint, which
[`../README.md`](../README.md) section 3 lists as required destinations. Granting egress by
removing `internal: true` would open the data plane too. `docagent-egress` is therefore an
explicit opt-in attach point: a unit joins it only when it has a named outbound destination, and
`compose.yaml` shows that membership on one line per unit. `docagent-edge` still has exactly one
member, so "only `edge-auth` joins both" still holds. **This is a deliberate deviation from the
two-network wording; the lead should confirm it.**

`edge-auth` needs no `docagent-egress` entry: its ACME traffic leaves over `docagent-edge`.

## 3. Who may talk to whom

Rows are callers, columns are callees. `--` means no route exists or none is permitted.

| caller \ callee | edge-auth | tinyauth | web | api | worker-ocr | worker-agent | postgres | redis | rabbitmq | versitygw | alloy | qdrant | internet |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| internet | 443, 80→443 | -- | -- | -- | -- | -- | -- | -- | -- | -- | -- | -- | n/a |
| edge-auth | n/a | 3000 (forward-auth + `/auth/`) | 3000 | 8000 (`/api/v1`), 8000 (`/ws`) | -- | -- | -- | -- | -- | -- | 4317 | -- | ACME only |
| tinyauth | -- | n/a | -- | -- | -- | -- | -- | -- | -- | -- | 4317 | -- | **--** |
| web | -- | -- | n/a | 8000 | -- | -- | -- | -- | -- | -- | 4317 | -- | **--** |
| api | -- | 3000 (session on WS upgrade) | -- | n/a | -- | -- | 5432 | 6379 | 5672 | 7070 | 4317 | 6333 | AV scanner only |
| worker-ocr | -- | -- | -- | -- | n/a | -- | 5432 | -- | 5672 | 7070 | 4317 | -- | **-- (none at all)** |
| worker-agent | -- | -- | -- | -- | -- | n/a | 5432 | 6379 | 5672 | 7070 | 4317 | 6333 | tenant provider only |
| postgres · redis · rabbitmq · versitygw | -- | -- | -- | -- | -- | -- | -- | -- | -- | -- | -- | -- | **--** |
| alloy | -- | -- | -- | -- | -- | -- | -- | -- | -- | -- | n/a | -- | external stack, `obs-external` only |
| qdrant | -- | -- | -- | -- | -- | -- | -- | -- | -- | -- | -- | n/a | **--** |

`worker-ocr` reaches no provider, no index and no internet. Its OCR models are baked into the
image precisely so this row can stay empty.

## 4. Honest limitation: Docker does not segment within a bridge network

[`README.md`](./README.md) requires that "data services accept connections only from `api` and
the workers". `web` and `edge-auth` also sit on `docagent-internal`, and a Docker bridge network
applies **no L3 filtering between its own members**. So the matrix above is a *policy*, and three
things enforce it today:

1. **Credential absence.** `web` has no `DATABASE_URL`, no `RABBITMQ_URL`, no S3 key. It can open
   a TCP socket to PostgreSQL and get nowhere. Each unit has its own least-privilege role, so
   even a reachable store refuses the wrong caller.
2. **Host firewall.** A `DOCKER-USER` ruleset keyed on the fixed subnets above (see section 5).
3. **A CI reachability test** that asserts the matrix from inside the containers.

The structural fix, planned as a **P1 hardening** and not done here, is to split
`docagent-internal` into `docagent-app` (`edge-auth` ↔ `web` ↔ `api`) and `docagent-data`
(`api`, workers, stores), which `web` would not join. It is deferred only because the shared
conventions fix the network names; it should be scheduled.

## 5. Egress enforcement on the host

Network membership is a coarse gate: `docagent-egress` is a normal bridge, so a member can reach
any address unless the host says otherwise. Per-destination filtering is a **host nftables rule
set on `DOCKER-USER`**, owned by `docs/runbooks/` and shaped like this (illustrative, not applied):

```
# default deny for the egress subnet, then one allow per documented destination
ip saddr 172.29.0.0/24 ip daddr != <av-scanner-ip> tcp dport != 443 drop
ip saddr 172.29.0.0/24 ip daddr { <provider-prefixes> } tcp dport 443 accept
ip saddr 172.29.0.0/24 drop
# the data plane and worker-ocr have no route at all; no rule needed
```

Application-level SSRF defence is **not** replaced by this: tenant-supplied endpoints are HTTPS
only, private / loopback / link-local / cloud-metadata addresses are refused, and redirects and
DNS are re-resolved at call time. In doubt, refuse.

## 6. Per-unit egress, and the reason for each

| Unit | Egress | Reason |
| --- | --- | --- |
| `edge-auth` | ACME directory (Caddy variant) or none (Nginx variant, operator certificates) | TLS issuance |
| `tinyauth` | none | a local identity store, not a federation client |
| `web` | none | the BFF only calls `api` |
| `api` | `ANTIVIRUS_ENDPOINT`; OTLP only if the collector is externalized | fail-closed AV scanning |
| `worker-ocr` | **none** | models baked in; nothing to fetch, nothing to leak |
| `worker-agent` | the tenant-activated LLM / embedding endpoint, HTTPS | provider calls |
| `postgres` · `redis` · `rabbitmq` · `versitygw` · `qdrant` | none | no store initiates a connection |
| `alloy` | external Grafana stack, `obs-external` profile only, after the off-VPS checklist | telemetry shipping |
| backup job (`infra/backup/`, not in this stack) | its off-VPS destination | backups are off-VPS from day one |

## 7. Ports inside the container

`edge-auth` listens on **8080** and **8443**, not 80 and 443. The host publishes 80→8080 and
443→8443. Binding a port below 1024 needs `CAP_NET_BIND_SERVICE`, and every container drops all
capabilities; the mapping is what lets `cap_drop: [ALL]` survive contact with a public HTTPS
listener.

**Client address preservation is a daemon setting, not a compose setting.** With Docker's default
userland proxy, `edge-auth` sees the bridge gateway as the source address, which would make the
per-IP rate limit in section 5 rate-limit the *gateway* — i.e. everyone at once. The host's
`/etc/docker/daemon.json` must set `"userland-proxy": false` so the publish is pure DNAT and the
real client address reaches the proxy. `ports[].mode: host` does **not** achieve this: Compose
warns that it is honoured only by the Swarm routing mesh. Owned by `docs/runbooks/`; until it is
set, treat the rate limit as non-functional.

Internal listen ports, none of them published: `web` 3000 · `api` 8000 · `tinyauth` 3000 ·
`postgres` 5432 · `redis` 6379 · `rabbitmq` 5672 · `versitygw` `VGW_PORT` · `alloy` 4317/4318
and 12345 · `qdrant` 6333. `web` and `tinyauth` both listen on 3000 without clashing: they are
separate containers, and nothing is published.
