# scripts — Operational scripts inventory and their safety rules

> Deployment unit: n-a (operates on all of them)
> Spec sections: 11, 10, 09, 13, 14
> Phase: P0 (bootstrap, stack, quality, migrations, benchmarks, privacy tests, drills), P1-P3 (provider and load scripts)

## 1. Responsibility

`scripts/` holds the small, boring, repeatable commands an operator or CI job runs. Each script
does one thing, prints what it is about to do, and is safe to run twice. The project's acceptance
gates live here in executable form: the OCR benchmark, the VPS capacity probe, the log-leak test,
the inter-tenant leak test, the end-to-end erasure test, the restore drill and the provider
registry verification are all scripts, because a rule that cannot be run is not enforced.

**Owns**
- The script inventory and its invocation contract (flags, exit codes, machine-readable output).
- The safety rules every script obeys.

**Does not own**
- The thresholds the scripts assert against — `infra/README.md` and `infra/capacity/`.
- The schema or migration content — `db/` and `db/migrations/`.
- Dashboards and alert rules — `infra/observability/`.
- CI workflow definitions — repository CI configuration; scripts are called from there.

## 2. Planned structure

```
scripts/
  README.md                     # this file
  bootstrap-local.sh            # install toolchains, create venv/node_modules, copy env examples, verify versions
  stack-up.sh                   # bring up the compose stack with a chosen profile set, wait for healthy
  stack-down.sh                 # stop the stack; volumes preserved unless --purge is passed
  lint.sh                       # run formatters and linters across web, api and workers in check mode
  typecheck.sh                  # run TypeScript and Python type checking across all packages
  test-unit.sh                  # run unit test suites per package with coverage thresholds
  test-integration.sh           # run integration tests against an ephemeral stack, then tear it down
  test-security.sh              # run dependency audit, image scan and the hardening assertions
  test-e2e.sh                   # run the upload -> OCR -> run -> review -> export user journey
  migrate.sh                    # apply migrations to a target database, asserting a single head
  migrate-new.sh                # scaffold a migration file with the required docstring declarations
  migrate-check.sh              # verify pending migrations, naming, isolation proof and the privacy gate
  seed-synthetic.sh             # load synthetic dev seeds; refuses to run against a production URL
  ocr-benchmark.sh              # run the representative FR / MSA / bilingual corpus, report pages-per-minute, per-page duration, peak RSS, CER/WER
  vps-capacity-probe.sh         # sample per-unit RSS, CPU, free system RAM and disk; assert the >= 1 GB floor
  queue-backpressure-probe.sh   # push synthetic jobs to the queue threshold and assert the API refuses cleanly
  log-leak-test.sh              # inject fictitious personal data through the pipeline, fail if it appears in logs, traces or metric labels
  tenant-leak-test.sh           # attempt cross-tenant reads, retrievals, exports and approvals; fail if any succeeds
  erasure-e2e-test.sh           # create a test document, request erasure, verify no trace remains in any active store
  backup-run.sh                 # run the backup jobs for a chosen scope and verify archive integrity
  restore-drill.sh              # restore into an isolated target, replay the erasure register, record the drill entry
  provider-registry-verify.sh   # check each registered provider's endpoint, region, retention, training-use and activation record
  cost-report.sh                # summarize provider spend per tenant against its configured budget
  load-test.sh                  # multi-tenant load profile; publishes P50/P95/P99 and the saturation point
```

## 3. Interfaces & contracts

**Invocation** — `scripts/<name>.sh [--help] [--json] [--yes] [--target <env>]`. `--help` always
works and never touches anything. `--json` emits a machine-readable result for CI. Destructive
scripts require `--yes` plus a named target; without both they print the plan and exit non-zero.

**Exit codes** — `0` pass, `1` assertion failed (a gate was violated), `2` misuse or missing
prerequisite, `3` environment unavailable. CI distinguishes a failed gate from a broken runner.

**Inputs** — environment variable **names** only, read from the shell or the secret store:
`DATABASE_URL`, `REDIS_URL`, `RABBITMQ_URL`, `S3_ENDPOINT`, `OTEL_EXPORTER_OTLP_ENDPOINT`,
`BACKUP_DESTINATION_URL`, `BACKUP_KEY_REF`, `COMPOSE_PROFILES`. A script never prints a value.

**Outputs** — a human summary on stdout, a JSON artifact under a run directory, and an exit code.
Benchmark, probe and drill scripts append a dated record to the relevant log
(`infra/capacity/`, `infra/backup/restore/drill-log.md`) so evidence accumulates.

## 4. Implementation plan

### P0
- [ ] `bootstrap-local.sh`, `stack-up.sh`, `stack-down.sh` with health-wait and clear failure output.
- [ ] `lint.sh`, `typecheck.sh`, `test-unit.sh`, `test-integration.sh`, `test-security.sh`.
- [ ] `migrate.sh`, `migrate-new.sh`, `migrate-check.sh`, `seed-synthetic.sh`.
- [ ] `ocr-benchmark.sh` on the representative corpus; record the baseline in `infra/capacity/`.
- [ ] `vps-capacity-probe.sh` asserting the 1 GB free-RAM floor and per-unit RSS budgets.
- [ ] `log-leak-test.sh`, `tenant-leak-test.sh`, `erasure-e2e-test.sh` — all three are release gates.
- [ ] `backup-run.sh` and `restore-drill.sh`; execute the first restore drill in P0.
- [ ] Wire every script above into CI; a red gate blocks the release.

### P1
- [ ] `provider-registry-verify.sh` and `cost-report.sh`.
- [ ] `test-e2e.sh` covering the full user journey including human review.
- [ ] `queue-backpressure-probe.sh`.

### P2
- [ ] Extend `erasure-e2e-test.sh` to assert Qdrant point deletion by `tenant_id` + `document_id`.
- [ ] Add a retrieval-quality run to the benchmark script using the evaluation test set.

### P3
- [ ] `load-test.sh` with a multi-tenant profile; publish the saturation point.
- [ ] Schedule periodic `restore-drill.sh` runs and keep the drill log current.

## 5. Rules & constraints

- **No destructive command without an explicit confirmation flag.** Anything that drops a
  database, deletes a volume, purges a queue, rewrites a backup or erases real data requires
  `--yes` **and** an explicit `--target`, prints the exact plan first, and refuses when the target
  looks like production unless the operator also passes `--i-understand-production`. Default
  behaviour is dry-run.
- **No secret printed to stdout.** Scripts reference variable names, never values; they redact
  connection strings in their own output; they never `echo` an environment dump, never write a
  secret into a run artifact, and never log a key, cookie or token. The same applies to filenames
  and emails, which are personal data here.
- **Every script is usable in CI**: non-interactive, deterministic, no TTY assumptions, bounded
  runtime with a timeout, a clear exit code, and `--json` output where a gate is asserted.
- **Scripts never commit or push.** No `git commit`, `git push`, `git tag`, branch creation, pull
  request creation, or any other repository write. A script that produces files leaves them in the
  working tree or a run directory for a human to review.
- Idempotent and re-runnable. Re-running a probe, a benchmark or an erasure test must not corrupt
  state or double-count evidence.
- Fail closed and loud: a missing prerequisite exits `2` with the fix, never silently skips a gate.
  A skipped privacy test is a failed privacy test.
- Synthetic data only. No script copies production data into a development environment, and
  `seed-synthetic.sh` refuses a production database URL.
- No script weakens a control to make a run pass: no disabled TLS verification, no relaxed limit,
  no ignored scanner rule, no bypassed ACL check.
- Scripts read the thresholds they assert from `infra/README.md` / `infra/capacity/`, never from a
  number hardcoded in two places.

## 6. Definition of Done

- [ ] Script contract documented and versioned: flags, exit codes, JSON shape, `--help` text.
- [ ] Tests: each gate script has a self-test proving it fails when the condition it guards is
      violated (inject a leak and confirm the leak test goes red).
- [ ] Script logs carry `correlation_id` where they touch the platform, and no personal data.
- [ ] Timeout, retry and resource limits set for every script.
- [ ] Metrics and acceptance evidence: benchmark baselines, capacity probe records, drill log
      entries stored under version control.
- [ ] Operator doc covering when to run each script and how to undo it.
- [ ] Retention and erasure tables updated if a script creates a new artifact store.

## 7. Related

- [`../infra/README.md`](../infra/README.md) — capacity contract and the thresholds asserted here
- [`../infra/compose/README.md`](../infra/compose/README.md) — profiles used by the stack scripts
- [`../infra/observability/README.md`](../infra/observability/README.md) — log allowlist and the leak test
- [`../infra/backup/README.md`](../infra/backup/README.md) — backup scope and restore drill procedure
- [`../db/README.md`](../db/README.md) — isolation strategy the leak test proves
- [`../db/migrations/README.md`](../db/migrations/README.md) — migration helpers and gates
- Spec: 10 (log-leak test), 11 (capacity policy), 13 (metrics), 14 (Definition of Done)
