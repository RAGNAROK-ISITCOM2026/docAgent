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
- The schema or migration content — `db/` and `packages/db/migrations/`.
- Dashboards and alert rules — `infra/observability/`.
- CI workflow definitions — repository CI configuration; scripts are called from there.

## 2. Planned structure

```
scripts/
  README.md                     # this file
  # --- CI gates (work today) -------------------------------------------------
  ci-verify-hardening.sh        # container + workflow hardening baseline; delegates env checks
  ci-verify-env-examples.sh     # names only + config completeness; excludes virtualenv dependencies
  ci-verify-tenant-scoping.sh   # static: no repository call built without a tenant scope;
                                #   130 files scanned, 0 findings; --self-test proves it goes red
  # --- quality gates (exit 2 until ruff/mypy/pytest-cov are added) ----------
  lint.sh                       # ruff format --check + ruff check, per package
  typecheck.sh                  # mypy, per package, targets discovered from pytest config
  test-unit.sh                  # pytest ONE PACKAGE PER INVOCATION; 0 collected = failure
  test-integration.sh           # ephemeral stack, teardown from an EXIT trap even on failure
  test-security.sh              # composes the two CI gates + pip-audit + trivy (--deps-only in CI tests)
  test-e2e.sh                   # upload -> OCR -> run -> review -> export, 10-step journey
  # --- stack lifecycle -------------------------------------------------------
  bootstrap-local.sh            # toolchain check, .venv, locked deps, env templates (never overwrites)
  stack-up.sh                   # compose up + wait healthy; observability overlay in every render
  ci-verify-schema-drift.sh     # live catalog vs what the chain produces on an empty database,
                                #   plus cluster role/membership state vs what the chain
                                #   declares. The only gate that sees a migration edited in
                                #   place (a kept revision id means `alembic current` cannot)
                                #   or a role made by hand outside any migration. Also asserts
                                #   the connecting role is not a superuser - without that, a
                                #   leak test passes against a database with no policies.
  dev-stack.sh                  # WORKSTATION only: data services + identity edge as plain
                                #   containers, then migrations. Not compose, not the VPS.
                                #   Labels them com.docker.compose.project=docagent so
                                #   vps-capacity-probe.sh can sample them; a container
                                #   created before that label existed is invisible to it.
  stack-down.sh                 # volumes preserved unless --purge --yes --target; production refused
  deploy-stack.sh               # pull by digest, up -d, wait healthy, smoke
  rollback-stack.sh             # restore the previous digest set and re-verify
  smoke-test.sh                 # edge TLS, 80->443, http /healthz, forged Remote-* denied, port surface
  # --- schema and contracts --------------------------------------------------
  migrate.sh                    # apply migrations; asserts a single head, never auto-merges
  migrate-new.sh                # scaffold with the 8 declarations; TODO(personal-data) by default
  migrate-check.sh              # single head, chain, naming, declarations + the privacy gate
  seed-synthetic.sh             # synthetic seeds; target AND host allowlist, production absent
  contracts-generate.sh         # generate from packages/contracts; --check proves drift unwritten
  # --- privacy and isolation gates (P0, fail closed) -------------------------
  log-leak-test.sh              # 6 canary classes over 12 sinks; reports field paths, never values
  tenant-leak-test.sh           # 44 cross-tenant attacks over 8 surfaces
  erasure-e2e-test.sh           # 15 stores, cross-checked against packages/db/schema/erasure.md
  # --- capacity and performance ---------------------------------------------
  vps-capacity-probe.sh         # per-unit RSS/CPU/disk; asserts the >= 1 GB free-RAM floor
  queue-backpressure-probe.sh   # refusal is the pass condition, not acceptance
  ocr-benchmark.sh              # FR / MSA / bilingual corpus: pages/min, per-page, peak RSS, CER/WER
  load-test.sh                  # multi-tenant profile; P50/P95/P99 and the saturation point
  # --- backup, restore, providers -------------------------------------------
  backup-run.sh                 # 5 scopes; an unverified archive is not a backup
  restore-drill.sh              # isolated target only; replays the erasure register
  provider-registry-verify.sh   # HTTPS only, private/metadata addresses refused, keys by NAME
  cost-report.sh                # per-tenant spend; states plainly that it does not cap spend
  # --- self-hosted runner ----------------------------------------------------
  runner/
    runner-preflight.sh         # --mode install|build|deploy; read-only
    install-self-hosted-runner.sh  # pinned version + SHA-256 verified; never curl-pipe-to-shell
    register-runner.sh          # ephemeral by default; token never a flag
    unregister-runner.sh        # idempotent
    github-runner@.service      # hardened systemd template, inside the VPS budget
    README.md                   # operator steps, each with its verification
```

**State: all 34 scripts are written; none has run against a real service.** Only the two
`ci-verify-*` gates and `bootstrap-local.sh` do real work today. `test-unit.sh` really runs the
suites (1345 passing) but then exits 2, because `pytest-cov` is absent and an unenforceable
coverage floor is not a passed gate. Everything else exits **2** (missing prerequisite) or **3**
(environment unavailable), naming the cause.

**No script exits 0 because it could not run** — verified by invoking all 34. A green tick over
an unexecuted gate is the one outcome worse than a red one, so the distinction between
"failed" (1), "cannot run" (2/3) and "passed" (0) is load-bearing throughout.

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
- [x] `bootstrap-local.sh`, `stack-up.sh`, `stack-down.sh` with health-wait and clear failure output.
- [x] `lint.sh`, `typecheck.sh`, `test-unit.sh`, `test-integration.sh`, `test-security.sh`.
- [x] `migrate.sh`, `migrate-new.sh`, `migrate-check.sh`, `seed-synthetic.sh`.
- [ ] `ocr-benchmark.sh` on the representative corpus; record the baseline in `infra/capacity/`.
- [x] `vps-capacity-probe.sh` asserting the 1 GB free-RAM floor and per-unit RSS budgets.
- [x] `log-leak-test.sh`, `tenant-leak-test.sh`, `erasure-e2e-test.sh` — all three are release gates.
- [ ] `backup-run.sh` and `restore-drill.sh`; execute the first restore drill in P0.
- [ ] Wire every script above into CI; a red gate blocks the release.

### P1
- [x] `provider-registry-verify.sh` and `cost-report.sh`.
- [x] `test-e2e.sh` covering the full user journey including human review.
- [x] `queue-backpressure-probe.sh`.

### P2
- [x] Extend `erasure-e2e-test.sh` to assert Qdrant point deletion by `tenant_id` + `document_id`.
- [ ] Add a retrieval-quality run to the benchmark script using the evaluation test set.

### P3
- [ ] `load-test.sh` with a multi-tenant profile; publish the saturation point.
- [ ] Schedule periodic `restore-drill.sh` runs and keep the drill log current.

## 5. Rules & constraints

- **Run `mypy` and `pytest` with the package as the working directory, never from the repo root.**
  `mypy` reads its configuration from the cwd, so `mypy services/api` from the root logs
  `Config File: Default`, drops `strict` and every `[[tool.mypy.overrides]]`, and reports phantom
  errors (11 for `services/api`, where the authoritative run is clean). `pytest` has the mirror
  problem: `services/shared` and `services/worker-agent` each ship a `tests/conftest.py`, and one
  root invocation puts both on `sys.path` so `from conftest import ...` fails in whichever loses.
  `typecheck.sh`, `lint.sh` and `test-unit.sh` all iterate per package for this reason — reproduce
  a finding the way they run it before believing it.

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
- [`../packages/db/migrations/README.md`](../packages/db/migrations/README.md) — migration helpers and gates
- Spec: 10 (log-leak test), 11 (capacity policy), 13 (metrics), 14 (Definition of Done)
