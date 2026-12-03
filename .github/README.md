# .github — CI/CD contract and the pre-first-run blocking tasks

> Deployment unit: n-a (the pipeline that builds and deploys all of them)
> Spec sections: 02A, 08, 11
> Phase: P0

**State: four workflows are written; not one has ever run.** No image has been built, no runner
registered, no environment created. Section 2 lists what must be resolved before the first run,
and several items **fail closed on purpose** — a placeholder is a stop, not a default.

## 1. Responsibility

Owns the three-stage pipeline (`test` → `build` → `deploy`), the scheduled security workflow, the
composite toolchain action, and the repository hygiene files. Owns no application code and no
deployment topology — those are `services/`, `apps/` and `infra/`.

## 2. Pre-first-run blocking tasks

| # | Task | Why it blocks | Where |
| --- | --- | --- | --- |
| 1 | ~~Resolve 34 placeholder action SHAs~~ **DONE** | All 7 distinct actions resolved to commit SHAs via `gh api`, across 26 call sites, plus the 5 CI tool images (trivy, gitleaks, syft, hadolint, actionlint) pinned by digest. | `.github/workflows/*.yml`, `.github/actions/setup-toolchain/action.yml` |
| 2 | ~~Resolve 14 placeholder image digests~~ **DONE** | All 14 resolved from the registry and written into `pins.lock`, the Dockerfiles and the compose files. The `ARG BASE_DIGEST` zero *defaults* were removed too: an absent digest must fail the build, not label an image `0000`. | `infra/docker/pins.lock` |
| 3 | Set `TINYAUTH_IMAGE` and `VERSITYGW_IMAGE` | Declared with the fail-closed `${VAR:?}` form and deliberately given no default. | shell env or `--env-file`, from `pins.lock` |
| 3b | Stage the **OCR model artifact** and record its 4 real digests | `infra/docker/models/ocria-nano-1.sha256` still holds zero digests because the model does not exist in this repo. `worker-ocr` bakes the weights at build time and runs with **zero egress**, so an unverified artifact is a stop. This is the hardening gate's single remaining failure, and correctly so. | `vendor/models/ocria-nano-1/` |
| 4 | ~~Commit a `pnpm-lock.yaml`~~ **DONE** | Generated with the pinned `pnpm@9.15.0` from `package.json#packageManager`, lockfileVersion 9.0, 468 resolutions across all 4 workspace projects. `web.Dockerfile` copies all four manifests and runs `--frozen-lockfile`, so a drifting resolution is a build failure. | repo root |
| 5 | Generate `packages/contracts/generated/ts` and `generated/python` | TypeScript and Pydantic types are generated from the contract, never hand-written. `apps/web` and `packages/ui` each funnel contract types through one file awaiting it, both importing `@docagent/contracts/api-v1` — so generation must emit `generated/ts/api-v1.d.ts` (the package's `.` entry points at the same file, so no barrel is needed). Generators are absent, so `scripts/contracts-generate.sh` exits 2 naming them. | `scripts/contracts-generate.sh` |
| 6 | ~~Install `ruff`, `mypy`, `pytest-cov`~~ **DONE** | ruff 0.17.6, mypy 2.4.1, pytest-cov 7.1.0 are in `.venv`; the lint and typecheck gates now run. `fastapi` and `alembic` remain absent, so the api routers and the migrations are still unexecuted. | `.venv` |
| 7 | Create the **`production` GitHub Environment** with a required reviewer | The human gate in front of production. `deploy.yml` waits on it. | repository settings |
| 8 | Require approval for **all outside-collaborator fork PRs** | A self-hosted runner plus an auto-running fork PR is arbitrary code execution on the VPS holding tenant documents. | repository settings → Actions |
| 9 | Register the self-hosted runner | Labels `[self-hosted, linux, x64, docagent-vps]`, repository-scoped, ephemeral. | `docs/runbooks/15-ci-cd-and-self-hosted-runner.md` |
| 10 | Record the runner tarball **SHA-256** | The checksum register ships empty so an unpinned install fails closed. | `scripts/runner/` |

## 3. Interfaces & contracts

**Stages.** `ci.yml` (GitHub-hosted) → `build.yml` (self-hosted) → `deploy.yml` (self-hosted,
environment-gated). `security.yml` runs on a schedule. Each stage gates the next; `deploy.yml`
never triggers on `pull_request`.

**Secrets and variables — NAMES only.** The pipeline deliberately needs almost nothing:

| Name | Kind | Purpose |
| --- | --- | --- |
| `GITHUB_TOKEN` | automatic | GHCR push in `build.yml` (`packages: write` there only) |
| `EDGE_PROXY` | variable | `caddy` (default) or `nginx`; selects the edge image variant |
| `EDGE_PUBLIC_HOSTNAME` | variable | smoke-test target |
| `DOCAGENT_ENV_FILE` | variable | path to the operator's env file on the runner |

There is **no deploy SSH key**: the runner is the VPS, so no credential crosses a network.

**Jobs that cannot run yet report "GATE PENDING"** and are not green. A missing test suite must
never look like a passing one.

## 4. Implementation plan

### P0
- [ ] Clear every item in section 2.
- [ ] Prove each gate fails before trusting it to pass (runbook 15, step 6).
- [ ] First deploy, with `scripts/smoke-test.sh` passing — including that a forged
      `Remote-User` / `Remote-Groups` request is **denied**.

### P1-P3
- [ ] Add the OCR, agent and RAG evaluation gates once baselines exist.
- [ ] Automate base-image digest refresh behind a scan gate.

## 5. Rules & constraints

- Every third-party action pinned to a **40-hex commit SHA**, version in a trailing comment.
- `permissions:` minimal and per-job; `GITHUB_TOKEN` read-only by default.
- `actions/checkout` with `persist-credentials: false`.
- **Never `pull_request_target`.** Never expose a secret to a fork PR. Workflows carry an explicit
  condition so a fork PR cannot reach the self-hosted runner.
- `timeout-minutes` on every job. `concurrency` cancels CI in progress but **never** a deploy.
- No secret echoed, logged, or passed as a `--build-arg`. Secrets arrive at runtime.
- Runner concurrency **1**: a build must not starve the running stack inside 8 GB / 4 vCPU.
- A failing scan, a placeholder pin, or a hardening violation **fails the build**. No exceptions
  without a dated, reviewed entry.

## 6. Definition of Done

- [ ] Contract documented and versioned *(this file)*
- [x] Hardening assertions executable — `ci-verify-hardening.sh`, 84 pass / 1 intended fail
- [x] Env examples gate — `ci-verify-env-examples.sh`, 8/8
- [ ] Logs carry `correlation_id` and no personal data *(unverified: no run has happened)*
- [x] Timeouts and concurrency limits set on every job
- [ ] Metrics and acceptance evidence recorded *(nothing measured yet)*
- [x] Operator documentation and rollback procedure — runbooks 01 and 15
- [ ] Inter-tenant and log-leak gates pass against a deployed stack

## 7. Related

- [`../docs/runbooks/15-ci-cd-and-self-hosted-runner.md`](../docs/runbooks/15-ci-cd-and-self-hosted-runner.md) — zero to deployed
- [`../docs/runbooks/01-deploy-and-rollback.md`](../docs/runbooks/01-deploy-and-rollback.md) — every deploy after that
- [`../infra/docker/README.md`](../infra/docker/README.md) · [`../infra/compose/README.md`](../infra/compose/README.md) · [`../scripts/README.md`](../scripts/README.md)
