# 01 - Deploy a unit and roll back
Status: untested
Severity: SEV2

> Deployment unit: all
> Spec sections: 02A, 08, 11
> Phase: P0

**State: this runbook is written, never executed.** No DocAgent image has been built, no stack
has been brought up, and no rollback has been rehearsed. Every command below is *specified*.
Until an operator runs the first-deployment steps in
[`15-ci-cd-and-self-hosted-runner.md`](15-ci-cd-and-self-hosted-runner.md) and changes this
header to `tested YYYY-MM-DD`, treat the procedure as unproven.

## Symptoms

Not an incident runbook. Use it when:

- A `deploy` workflow run needs to be driven, verified, or understood.
- A deploy failed and the stack must return to the previous digest set.
- A single unit must be rolled forward or back without touching the others.

## Impact

A deploy replaces running containers. The window is per-unit, not global:

| Unit | What a restart costs |
| --- | --- |
| `edge-auth` | Every session's in-flight request fails; TLS reconnects. Seconds. |
| `web` | Page loads fail; no data at risk. |
| `api` | Open WebSocket/AG-UI streams drop and the browser must resubscribe. In-flight HTTP fails. |
| `worker-ocr` | The in-progress page is lost and the job is redelivered by RabbitMQ. A per-file cap bounds the replay. |
| `worker-agent` | The current run is interrupted; the graph resumes from its last checkpoint, not from zero. |
| `postgres` / `versitygw` | **Source of truth.** Never roll these back on a schema change without [`02-restore-from-backup.md`](02-restore-from-backup.md). |

A schema migration is the asymmetry that matters: images roll back in seconds, a migration does
not. See *Rollback* below.

## Checks

Read-only. Run all of them before touching anything.

1. **Know the current digest set** — this is what you roll back *to*. Without it there is no
   rollback, only a guess.
   ```
   docker compose -p docagent ps --format '{{.Service}}\t{{.Image}}'
   cat /var/lib/docagent/deploy/current-digests.json   # written by scripts/deploy-stack.sh
   ```
2. **Confirm the target digests are real and pinned.** A placeholder must fail loudly.
   ```
   scripts/ci-verify-hardening.sh --json
   grep -c '0000000000000000000000000000000000000000' infra/docker/pins.lock   # must be 0
   ```
3. **Confirm host headroom** — the capacity contract requires >= 1 GB system RAM free, and a
   deploy briefly runs old and new containers together.
   ```
   scripts/vps-capacity-probe.sh --json
   df -h /var/lib/docker
   ```
4. **Confirm the stack is currently healthy**, so you do not attribute a pre-existing fault to
   your deploy.
   ```
   docker compose -p docagent ps        # every unit `healthy`, none restarting
   scripts/smoke-test.sh --json
   ```
5. **Check for a pending migration** and whether it is backward-compatible.
   ```
   scripts/migrate-check.sh --json
   ```
6. **Confirm which edge implementation is deployed.** `EDGE_PROXY` selects `caddy` or `nginx`
   and the variant is part of the image name (`docagent/edge-auth-caddy`), so a mismatch between
   image and mounted config is a misconfiguration, not a runtime fallback.

## Actions

Smallest reversible step first.

### A. Normal deploy (CI-driven, the default path)

1. Push to `main`, the repository's existing production branch. Only a push to `main` in the
   canonical repository can reach the self-hosted build/deploy jobs; pull requests, forks and
   manual dispatches cannot deploy. Hosted gates and tests must pass first.
2. The build job builds and scans the immutable per-commit images on the self-hosted VPS. It does
   not push DocAgent images to a registry. Deploy uses that same runner and those local images.
3. The `production` GitHub Environment remains a required-reviewer gate. The workflow starts
   automatically after the push but pauses here until a reviewer approves; this is intentionally
   not an unattended deploy while the existing protection is configured.
4. Deploy uses `compose.yaml` + `compose.observability.yaml` + `compose.prod.yaml`, including
   always-on Alloy **and `worker-agent`**, which has no profile since in-document lexical
   retrieval replaced the missing vector stack. It does not activate the `qdrant` profile and
   does not build or pull DocAgent images. The workflow reclaims unused Docker builder cache but
   does not remove orphan containers.

   **A running Qdrant fails the deploy before anything is touched.** The gate refuses rather
   than stopping it, so a Qdrant started by hand blocks every subsequent deploy with
   `disabled service(s) are already running: qdrant` until an operator removes it. The same
   combination is asserted on the hosted side: the `gates` job fails if the production render
   contains Qdrant or omits `worker-agent`. Enabling it is therefore a reviewed change to this
   workflow and to `infra/capacity/budget.md`, never a flag — see
   [`14-move-qdrant-or-observability.md`](./14-move-qdrant-or-observability.md).
5. Every included unit must become healthy (or a successful one-shot migration) within the
   configured health timeout. `scripts/smoke-test.sh` then runs automatically. Expected
   observation: TLS >= 1.2 on 443, 80
   redirects, `/healthz` answers, an anonymous request to `/api/v1/documents` is **denied even
   when it forges `Remote-*` headers**, and no container publishes a port other than 443/80.
6. On apply, health or smoke-test failure the job attempts an automatic rollback to the previous
   local image set and fails the workflow. A first deploy has no rollback image; read the job
   result and inspect the stack before retrying. Do not race an in-progress rollback.

### B. Manual deploy (runner or Actions unavailable)

Same stack, driven by hand on the VPS as the deploy user:

```
scripts/deploy-stack.sh --target production --digests /path/to/digests.json --yes
```

Without `--yes` **and** a named target it prints the plan and exits non-zero. It never invents a
digest: if `digests.json` is absent, it stops.

### C. Single unit

```
docker compose -p docagent -f infra/compose/compose.yaml -f infra/compose/compose.prod.yaml \
  up -d --no-deps api
```

`--no-deps` is deliberate: it stops Compose from restarting PostgreSQL because `api` depends on
it. Re-run `scripts/smoke-test.sh` afterwards even for one unit.

### E. A deploy succeeded but runs do not move

The stack is healthy, the smoke test passed, and a run still reads `accepted` with no steps and
no tool calls. That is one of five distinct faults, and the browser cannot tell them apart: the
publish never reached the broker, no queue was bound, `worker-agent` is not consuming, the api
refused the worker on `/internal/v1`, or the run reached the review gate and is waiting for a
person. Ask the host rather than guessing:

```
bash scripts/run-pipeline-probe.sh                      # all five links
bash scripts/run-pipeline-probe.sh --run-id run-<id>    # plus that run's row and last events
```

It is read-only: it declares nothing, publishes nothing and restarts nothing, and it prints
states, counts and reason codes only — never a payload, a subject or a credential. The two
faults it is written to catch are the silent ones: a queue with messages and **zero consumers**
(the worker died or refused to start, and `agent.run` just fills up), and an api whose
`API_INTERNAL_PEER_CIDRS` or `API_INTERNAL_AGENT_SERVICE_IDS` is empty — both default to closed,
so every worker callback is refused and the run never settles. `awaiting_review` is not a fault:
the run worked and the gate is doing its job.

### D. Migrations

The `migrations` container is one-shot (`restart: "no"`) and runs before `api` becomes healthy.
Rule: **a migration must be backward-compatible with the previous image**, so the old image can
come back without a down-migration. Expand-then-contract — add a column, deploy code that writes
both, remove the old column in a *later* release. A migration that breaks the previous image
makes image rollback impossible and converts a 30-second rollback into a restore from backup.

## Rollback

1. **Images** — the fast path, and the one that almost always applies:
   ```
   scripts/rollback-stack.sh --target production --yes
   ```
   It restores the previous digest set from `current-digests.json`, brings the stack up, waits
   for healthy, and re-runs the smoke test. Expected observation: every unit healthy on the old
   digests and a passing smoke test.
2. **Config only** (a bad Caddyfile or `nginx.conf`) — revert the file in the working tree and
   restart just the edge unit. The config is a read-only mount, so no rebuild is needed:
   ```
   docker compose -p docagent up -d --no-deps --force-recreate edge-auth
   ```
3. **Point of no return.** Once a **non-backward-compatible migration has run**, or any new
   version has **written to PostgreSQL or VersityGW**, image rollback is no longer sufficient and
   may corrupt data. Stop and switch to [`02-restore-from-backup.md`](02-restore-from-backup.md).
   Do not "roll back and see."
4. **Never roll back by weakening a gate.** Not by skipping the scan, not by disabling a
   healthcheck, not by deploying an unpinned tag, not by `--force`. If the gate is wrong, fix the
   gate in a tracked change.

## Escalation

| Trigger | Call | Hand over |
| --- | --- | --- |
| Rollback done, cause unknown | the on-call engineer | run URL, both digest sets, the failing smoke assertion |
| Migration already applied and incompatible | the database owner **and** on-call | migration id, `migrate-check.sh --json`, last backup timestamp |
| Smoke test shows an anonymous request **succeeding** on a protected route | security, immediately — treat as SEV1 | the exact request, the forged headers, the proxy variant and config revision |
| Any sign of cross-tenant data | security + DPO | freeze, then [`08-suspected-cross-tenant-leak.md`](08-suspected-cross-tenant-leak.md) |
| >= 1 GB RAM floor breached after deploy | on-call | [`04-api-memory-pressure.md`](04-api-memory-pressure.md) |

Full order of escalation: [`00-escalation-and-oncall.md`](00-escalation-and-oncall.md).

## Evidence to keep

- Workflow run URL, commit SHA, and the **previous and new image tag sets** (the audit record of
  what actually ran).
- `scripts/smoke-test.sh --json` output, before and after.
- The image scan report for every deployed local image set.
- `scripts/vps-capacity-probe.sh --json` before and after.
- Who approved the `production` environment, and when.
- For a rollback: the trigger, the decision, the time to recover.

Retention: 12 months with the release record. **Evidence carries identifiers, never document
content** — no filename, no excerpt, no prompt, no email. A log line that would breach that is
itself an incident: [`09-log-leak-incident.md`](09-log-leak-incident.md).
