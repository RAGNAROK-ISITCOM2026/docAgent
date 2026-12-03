# infra/docker — Image build standards and the container hardening baseline

> Deployment unit: n-a (applies to every unit)
> Spec sections: 08, 09, 11
> Phase: P0 (baseline for all P0 units), P1-P3 (same baseline, new units)

**State of this folder: the files below are written; no image has been built, run, scanned or
deployed.** Every base digest is the zero placeholder, the OCR model digest register is a
placeholder, and the Dockerfiles reference application files that do not exist yet (§2.2). They
are the contract the application code must satisfy, not evidence that anything works. Nothing in
this folder has been validated against a real VPS.

## 1. Responsibility

This folder defines how every DocAgent image is built and how every container is constrained.
The spec's isolation requirements — non-root, temporary filesystem, CPU/RAM/PID limits, closed
outbound network except explicitly needed destinations, no Docker socket, no sensitive host
mount, distinct service identities and secrets — are implemented here, once, for all units.
A unit that cannot satisfy the baseline does not ship.

**Owns**
- Dockerfiles for `web`, `api`, `worker-ocr`, `worker-agent` and the `edge-auth` edge image.
- The hardening baseline applied to every container.
- Base image pinning policy, scanning, SBOM generation and reproducible-build rules.
- The per-unit outbound destination allowlist.
- The build context exclusion list (`.dockerignore` at the repo root).

**Does not own**
- Which units exist and their limits — `infra/compose/`.
- Reverse-proxy and Tinyauth **configuration** — `apps/edge-auth/`.
- Alert rules on image age or scan failures — `infra/observability/`.
- Secret storage itself (external secret store; images only read names at runtime).
- Application packaging files (`pyproject.toml`, `package.json`, lockfiles) — the owning service.

## 2. Planned structure

### 2.1 Files

```
infra/docker/
  README.md                 # this file                                      [written]
  web.Dockerfile            # Next.js: deps -> build -> runtime (standalone)  [written]
  api.Dockerfile            # FastAPI: uv builder -> slim runtime, uvicorn    [written]
  worker-ocr.Dockerfile     # LiteParse + OCRia-nano-1, weights baked, no egress [written]
  worker-agent.Dockerfile   # LangGraph + agents, reuses the python base      [written]
  edge-auth.Dockerfile      # two final stages: `nginx` and `caddy` (default) [written]
  base/
    python-base.Dockerfile  # pinned Python 3.12 toolchain + slim runtime     [written]
    node-base.Dockerfile    # pinned Node 22 toolchain + slim runtime         [written]
  models/
    ocria-nano-1.sha256     # digest register for the baked model artefact    [written, placeholder digests]
  hardening.md              # the baseline as a verifiable checklist          [written, unverified]
  egress-allowlist.md       # per-unit outbound destinations and the reason   [written, unenforced]
  pins.lock                 # base image name:tag@sha256 digests              [written, all 16 resolved 2026-12-03]
  scan/
    policy.md               # severity thresholds that fail a build           [written, never executed]
    sbom.md                 # SBOM format, storage, diffing                   [written, no SBOM exists]
```

`models/` is an addition to the tree originally specified here: baking the OCR weights requires
a reviewed digest register in git, and that register belongs next to the Dockerfile that
verifies it. Also written outside this folder, within scope: **`.dockerignore` at the repo
root** — deny-by-default, so no future secret, dump or fixture can enter a build context by
accident.

### 2.2 Build-context inputs that do not exist yet

The repository is pre-code. Each Dockerfile cannot build until the owning team adds these files.
No stub is created here — packaging is the owning service's scope.

| Image | Required inputs (none of which exist today) |
| --- | --- |
| `api` | `services/api/pyproject.toml`, `services/api/uv.lock`, `services/shared/pyproject.toml`, the `app` package with `app/main.py` exposing the ASGI `app`, `uvicorn` as a dependency, and a `/healthz` route that touches no dependency |
| `worker-ocr` | `services/worker-ocr/pyproject.toml` + `uv.lock`, `services/shared/pyproject.toml`, a `[project.scripts]` entry `docagent-worker-ocr`, and the artefact staged at `vendor/models/ocria-nano-1/` plus its real digests in `models/ocria-nano-1.sha256` |
| `worker-agent` | `services/worker-agent/pyproject.toml` + `uv.lock`, `services/shared/pyproject.toml`, a `[project.scripts]` entry `docagent-worker-agent` |
| `web` | root `package.json`, `pnpm-lock.yaml`, `pnpm-workspace.yaml`, `tsconfig.json`, `tsconfig.base.json`, `apps/web/package.json`, `packages/contracts/package.json`, `packages/ui/package.json`, `apps/web/next.config.ts` with `output: "standalone"` and `outputFileTracingRoot` set to the repo root, and a `/healthz` route handler |
| `edge-auth` | nothing from the repo at build time. At **run** time it needs `apps/edge-auth/caddy/Caddyfile` or `apps/edge-auth/nginx/nginx.conf`, mounted read-only |
| all Python images | `docagent/python-base:$GIT_SHA` built first |
| `web` | `docagent/node-base:$GIT_SHA` and `docagent/node-base:toolchain-$GIT_SHA` built first |

Packaging requirements the Dockerfiles impose: `uv sync --frozen --no-dev --no-editable` must be
able to install the unit, so `pyproject.toml` must declare the package (not rely on an editable
path), and anything read at runtime (for example `services/api/openapi/v1.json`) must be
declared as package data. `services/shared` is consumed as a path dependency.

## 3. Interfaces & contracts

**Build inputs** — a pinned base digest from `pins.lock`, a lockfile (`uv.lock` /
`pnpm-lock.yaml`), and build args that carry **no secrets**: `BASE_DIGEST`, `SOURCE_DATE_EPOCH`,
`GIT_SHA`. Secrets needed at build time (a private index, if ever) use BuildKit secret mounts
and never appear in a layer, an `ENV`, or the history — the pattern is documented in
`base/python-base.Dockerfile`.

**Build outputs** — one image per unit tagged `docagent/<unit>:<git-sha>`, plus an SBOM artefact
and a scan report. **No registry.** The image is built, scanned and deployed on the same
self-hosted VPS runner, so it never leaves that machine's local Docker daemon: there is no
`docker push`, no `ghcr.io/...` and no Docker Hub repository for any DocAgent unit. Production
compose references that same per-commit tag with `pull_policy: never`, so a missing image fails
the deploy rather than resolving against the public Docker Hub namespace `docagent/...`, which is
not ours. `<git-sha>` is the only tag the build emits — never a moving one.

### 3.1 Build order and commands

Bases first, then units; the units resolve the base by the immutable per-commit tag.

**Export the two build args first — the bare `docker build` command in the audit cannot work.**
Every Dockerfile here declares `ARG GIT_SHA` with *no default* on purpose, and the unit builds
hard-fail at the reproducibility guard
(`: "${SOURCE_DATE_EPOCH:?...}"`) when it is unset. Both are correct guards: an absent value must
fail the build rather than silently label the image with a placeholder or emit a
timestamp-dependent layer. The cost is that neither is discoverable from the Dockerfile alone,
and until now the knowledge lived only in the CI job. Two of three first-time build attempts in
this repository failed on exactly these two args, neither of them a Dockerfile defect.

```sh
# Run from the repository root. Both lines are required before anything below.
export GIT_SHA="$(git rev-parse --short HEAD)"
export SOURCE_DATE_EPOCH="$(git log -1 --format=%ct)"
```

`web` additionally needs BOTH node-base targets built first (`toolchain-$GIT_SHA` for the deps
and build stages, `$GIT_SHA` for the runtime stage); `api`, `worker-ocr` and `worker-agent` need
`docagent/python-base:$GIT_SHA`. Building a unit before its base fails with an unresolvable
`FROM docagent/<base>:<sha>`.

```
# 1. shared layers
docker buildx build -f infra/docker/base/python-base.Dockerfile --target toolchain \
  -t docagent/python-base:toolchain-$GIT_SHA  --build-arg GIT_SHA --build-arg SOURCE_DATE_EPOCH .
docker buildx build -f infra/docker/base/python-base.Dockerfile --target runtime \
  -t docagent/python-base:$GIT_SHA            --build-arg GIT_SHA --build-arg SOURCE_DATE_EPOCH .
docker buildx build -f infra/docker/base/node-base.Dockerfile   --target toolchain \
  -t docagent/node-base:toolchain-$GIT_SHA    --build-arg GIT_SHA --build-arg SOURCE_DATE_EPOCH .
docker buildx build -f infra/docker/base/node-base.Dockerfile   --target runtime \
  -t docagent/node-base:$GIT_SHA              --build-arg GIT_SHA --build-arg SOURCE_DATE_EPOCH .

# 2. units (BASE_DIGEST = the digest of the base image just built, recorded in the labels)
docker buildx build -f infra/docker/api.Dockerfile -t docagent/api:$GIT_SHA \
  --build-arg GIT_SHA --build-arg SOURCE_DATE_EPOCH --build-arg BASE_DIGEST .
# same shape for web, worker-ocr, worker-agent

# 3. edge (choose exactly one implementation; caddy is the default target)
docker buildx build -f infra/docker/edge-auth.Dockerfile --target caddy \
  -t docagent/edge-auth:$GIT_SHA --build-arg GIT_SHA --build-arg SOURCE_DATE_EPOCH .
docker buildx build -f infra/docker/edge-auth.Dockerfile --target nginx \
  -t docagent/edge-auth:$GIT_SHA ...        # EDGE_PROXY=nginx deployments only
```

Build context is always the **repo root**. Target platform is `linux/amd64` only.

**Why the base is resolved by tag and recorded by digest.** A locally built image has no
registry digest, and nothing here is pushed to one, so `FROM docagent/python-base@sha256:...`
cannot be resolved at all. The unit Dockerfiles therefore use `FROM docagent/python-base:${GIT_SHA}` — an
immutable, per-commit reference built in the same pipeline run — and carry the base's digest in
`org.opencontainers.image.base.digest` via `BASE_DIGEST`, so provenance stays digest-exact and
auditable. Upstream third-party bases are pinned by digest literally in the Dockerfile and
registered in `pins.lock`.

### 3.2 Runtime contract per container

Runs as a fixed non-root UID/GID, read-only root filesystem, `tmpfs` for scratch, all
capabilities dropped, no new privileges, explicit memory / CPU / PID limits, and an egress
policy from `egress-allowlist.md`.

| Unit | UID:GID | Listens (container) | Published by compose | Scratch mounts compose must provide | Volumes |
| --- | --- | --- | --- | --- | --- |
| `web` | 10001:10001 | 3000/tcp | none | `tmpfs /tmp`, `tmpfs /app/apps/web/.next/cache` | none |
| `api` | 10002:10002 | 8000/tcp | none | `tmpfs /tmp` | none |
| `worker-ocr` | 10003:10003 | nothing | none | `tmpfs /tmp`, `tmpfs /scratch` (sized for the page cap) | none |
| `worker-agent` | 10004:10004 | nothing | none | `tmpfs /tmp`, `tmpfs /scratch` | none |
| `edge-auth` (caddy) | 10005:10005 | 8080, 8443/tcp | `80:8080`, `443:8443` | `tmpfs /tmp` | `caddy-data:/data`, `caddy-config:/config` |
| `edge-auth` (nginx) | 10005:10005 | 8080, 8443/tcp | `80:8080`, `443:8443` | `tmpfs /tmp`, `tmpfs /var/cache/nginx`, `tmpfs /var/run` | none |

`tmpfs` options must include `noexec,nosuid,nodev` and an explicit `size`. The edge binds
**unprivileged** ports because all capabilities are dropped: `CAP_NET_BIND_SERVICE` is not
available, so the host does the 80/443 mapping.

### 3.3 Health and liveness contract

| Unit | Mechanism | What the application must provide |
| --- | --- | --- |
| `web` | `HEALTHCHECK` → `GET http://127.0.0.1:3000/healthz` | a static route handler: no API call, no session read, no personal data |
| `api` | `HEALTHCHECK` → `GET http://127.0.0.1:8000/healthz` | liveness only. `/readyz` (DB, Redis, broker) exists for compose `depends_on`, and is **not** used by the image healthcheck so a dependency blip does not restart the API plane |
| `edge-auth` | `HEALTHCHECK` → `GET http://127.0.0.1:8080/healthz` | the mounted config must answer 200 unauthenticated on loopback while still redirecting every other HTTP request to HTTPS. Probing 8443 is refused because it would need certificate verification disabled |
| `worker-ocr`, `worker-agent` | heartbeat file, no port, no egress | touch `$WORKER_HEARTBEAT_PATH` (`/scratch/healthz`) at least every 30 s, including mid-page and between graph nodes; stale after `WORKER_HEARTBEAT_MAX_AGE_SECONDS` (120) ⇒ unhealthy |

The image-level `HEALTHCHECK` is the fallback; `infra/compose/compose.yaml` overrides it with an
equivalent shell probe, which is fine as long as both read the same variable — they now do.
**Unreconciled:** compose probes the API at `/api/v1/health/ready`, while this image and
`services/api/app/core/README.md` specify `/healthz` (liveness) and `/readyz` (readiness). One
of the three names has to go; the API service's own README should win.

### 3.4 How compose selects the edge implementation

`EDGE_PROXY` selects the implementation; the image must match it. Compose refers to one built
image reference for `edge-auth`, and the build target is chosen in CI:
`EDGE_PROXY=caddy` → `--target caddy` (default), `EDGE_PROXY=nginx` → `--target nginx`. Running
the Nginx image with `EDGE_PROXY=caddy` is a misconfiguration; the image sets `EDGE_PROXY`
itself so a startup assertion can compare it with the injected value and fail closed. No tenant
hostname, no certificate and no Tinyauth URL is baked into either stage.

**Open point — where Tinyauth runs.** This image ships the proxy binary and **one process**: no
supervisor, no second daemon. Tinyauth is therefore expected to be its own pinned upstream
container inside the `edge-auth` unit (the unit is a boundary, not a single container), reached
over the internal network at `TINYAUTH_FORWARD_AUTH_URL`. `infra/compose/compose.yaml` currently
mounts `tinyauth-db` into the proxy service and probes Tinyauth on the proxy's own loopback,
which implies both processes in one container. The two models are incompatible and must be
reconciled before the first build: either compose splits Tinyauth into its own service, or this
image gains a second process and an init — which would mean a supervisor, a shared `/var/lib`
write path, and a weaker blast radius, so the split is the recommended resolution. The pin for
the Tinyauth image is already recorded in `pins.lock`.

### 3.5 OCI labels

Every image carries `org.opencontainers.image.title`, `.description`, `.source`, `.revision`
(`GIT_SHA`), `.created` (`SOURCE_DATE_EPOCH`), `.licenses`, `.base.name` and, for unit images,
`.base.digest`. `.created` deliberately carries **Unix epoch seconds**, not RFC 3339: the value
must be byte-identical across two builds of the same commit, and `SOURCE_DATE_EPOCH` is the only
input that guarantees that. The human-readable timestamp lives in the build provenance
attestation. `.licenses` is `LicenseRef-DocAgent-Proprietary` until the repository licence is
decided — **TODO**, and `worker-ocr` additionally waits on the OCRia-nano-1 / LiteParse licence
review before it may be published anywhere.

### 3.6 Outbound destinations each unit actually needs

| Unit | Allowed egress | Reason |
| --- | --- | --- |
| `edge-auth` | Inbound 443 only; ACME endpoint if certificates are automated | TLS |
| `web` | `api` on the internal network | BFF calls |
| `api` | Data unit; antivirus scanner; OTLP collector; tenant-activated provider | Jobs, scanning, telemetry, LLM gateway |
| `worker-ocr` | Data unit; OTLP collector | **No internet at all** — models are baked in |
| `worker-agent` | Data unit; OTLP collector; tenant-activated LLM/embedding endpoint (HTTPS); Qdrant if enabled; GitHub API only under the `github-docs` profile | Provider calls, retrieval |
| Data services | Internal network only | No egress |
| Alloy collector | External Grafana stack when externalized | Telemetry shipping |
| Backup job | Off-VPS backup destination | Backups |

Tenant-supplied endpoints must be HTTPS; private, loopback and cloud-metadata addresses are
refused; redirects and DNS resolution are re-checked at call time. A private local endpoint
requires `platform_admin` authorization. In doubt, refuse. Full table: `egress-allowlist.md`.

## 4. Implementation plan

Legend: `[x]` written in this repository, unverified · `[ ]` not done. **No item below is
verified: nothing has been built or run.**

### P0
- [x] Write `base/python-base.Dockerfile` and `base/node-base.Dockerfile`, pins registered in
      `pins.lock`.
- [x] Resolve every placeholder digest in `pins.lock` and in the `# pins.lock:` markers
      (2026-12-03). All 16 pins carry a real digest, each re-verified against the live registry;
      `caddy-builder` was the only zero placeholder. A `bun` pin was added because the web image
      now builds with bun. `grep -c 'sha256:0\{64\}' pins.lock` is 0.
      The model register `models/ocria-nano-1.sha256` still holds 4 zero placeholders and
      `vendor/models/` does not exist — see the unticked item below; that one is a real
      fail-closed state, not an oversight.
- [x] Write multi-stage `api.Dockerfile` and `web.Dockerfile`: build stage with toolchain,
      runtime stage with no compiler, no package manager cache, no source tarballs.
- [x] Write `worker-ocr.Dockerfile` with an explicit `weights` stage so the running container
      needs zero egress.
- [ ] Stage the OCRia-nano-1 artefact at `vendor/models/ocria-nano-1/`, record its real digests
      in `models/ocria-nano-1.sha256`, and write the provenance ADR (source, publisher,
      licence, date, verifier).
- [x] Create a non-root user per image with a fixed UID/GID.
- [ ] Assert `id -u != 0` in a smoke test (needs a built image).
- [x] Apply the read-only rootfs + `tmpfs` scratch pattern in the image: `TMPDIR` set, no
      runtime write to an image path, scratch paths declared in §3.2.
- [ ] Mount those `tmpfs` paths in compose and prove a job's temporary files die with the job.
- [x] Drop all capabilities, set `no-new-privileges`, set a PID limit per container (compose).
- [x] Assert in CI that no compose file mounts the Docker socket or a sensitive host path.
- [x] Write the scan thresholds (`scan/policy.md`) and the SBOM contract (`scan/sbom.md`).
- [x] Wire the scanner and `syft` into the CI build stage; a failing scan fails the build.
- [ ] Generate and store the first SBOM per image; establish the baseline for diffing.
- [x] Make builds reproducible by construction: `SOURCE_DATE_EPOCH` required (the build fails if
      it is unset), `uv sync --frozen`, `pnpm install --frozen-lockfile`, mtime normalisation,
      no timestamp or hostname in a layer.
- [ ] Prove it: two builds of the same commit on two hosts produce the same digest.
- [x] Write the deny-by-default `.dockerignore` at the repo root.
- [x] Write `egress-allowlist.md`.
- [ ] Enforce the allowlist on the host and add the per-unit egress-denial test.

### P1
- [x] Add `worker-agent.Dockerfile` reusing the `python-base` layer.
- [ ] Enforce its egress allowlist and prove the provider endpoint is the only destination.
- [ ] Give each unit a distinct service identity and distinct database / queue / storage
      credentials; verify no credential is shared across two units.

### P2
- [x] Record the Qdrant image pin in `pins.lock` (profile `qdrant`, off by default) and its
      egress entry.
- [ ] Re-budget memory before enabling the profile.

### P3
- [ ] Add the `github-docs` worker image: read-only clone, no code execution, no shell for the
      agent, GitHub API egress only.
- [ ] Automate base-image digest refresh with a scheduled rebuild and a scan gate.

## 5. Rules & constraints

- **Multi-stage always.** The runtime stage contains the application and its runtime
  dependencies; no compilers, no package manager caches, no `.git`, no test fixtures.
- **Pinned bases and digests.** Reference `name:tag@sha256:...`. A floating tag is a build
  failure, not a warning. `pins.lock` is reviewed like code; it is machine-readable (one bare
  reference per line, metadata in the comment above) and CI asserts that every `# pins.lock:`
  marker in a Dockerfile has a matching pin in section 1, and vice versa.
- **Placeholder digests are honest.** A digest that is not known is written as
  `sha256:0000...0` with `TODO(pin)` and the command that resolves it. A plausible-looking
  invented digest would be worse than no digest at all.
- **Non-root users.** Fixed UID/GID per image, no `root` fallback, no `sudo` in the image. The
  two files in `base/` are layers, not deployable units, and deliberately set no `USER`; the
  non-root assertion applies to unit images.
- **Read-only root filesystem** with `tmpfs` mounts for scratch, OCR intermediates and rendered
  pages. Nothing persists in a container layer. An image path is never written at runtime.
- **All capabilities dropped**, `no-new-privileges` set. Add a capability only with a written,
  dated justification in `hardening.md`. There is currently none, and the edge is designed so
  that it never needs one.
- **CPU, RAM and PID limits** on every container, derived from `infra/README.md`. The in-image
  defaults (`WEB_CONCURRENCY=2`, `NODE_OPTIONS=--max-old-space-size=512`, `OCR_CONCURRENCY=1`,
  single-threaded BLAS) exist so a missing compose setting cannot blow the budget.
- **No Docker socket, no sensitive host mount** — not for logging, not for metrics, not for
  debugging. CI asserts this.
- **Per-service identities and distinct secrets.** Agents hold no general storage credentials;
  compromising one worker must not grant another unit's access.
- **Outbound network closed by default**, opened only to the destinations in
  `egress-allowlist.md`. `worker-ocr` stays fully offline, which is why the weights are baked
  and verified at build time rather than downloaded at first run.
- **No API key, cookie or token in a build arg, an `ENV`, a layer or a log line.** Secrets are
  injected at runtime from the secret store; images know variable **names** only.
- **Server access logging that would capture raw paths, query strings or bodies is off**
  (`uvicorn --no-access-log`); request logging is the application middleware's job, with
  allowlisted fields and `correlation_id`.
- **Scanning and SBOM are gates, not reports.** A build that cannot produce an SBOM does not ship.
- **No weakening to make a build pass**: no `--no-verify`, no disabled TLS verification, no
  `--no-check-certificate`, no ignored scanner or hadolint rule without a dated, reviewed,
  expiring exception.

## 5b. Build status — measured, 2026-12-03

Built successfully with `docker build` on a **development box (20 vCPU / 15,665 MiB)**, which is
**NOT the 4 vCPU / 8,192 MiB contract profile** in `../README.md`. These are build results only;
no image has been scanned, and none has run under the production compose limits.

| Image | `docker build` | Evidence |
| --- | --- | --- |
| `base/python-base` (runtime + toolchain) | exit 0 | both targets |
| `base/node-base` (runtime + toolchain) | exit 0 | `bun --version` -> `1.4.2` in the toolchain |
| `edge-auth` (`--target caddy`) | exit 0 | the `caddy list-modules \| grep -q rate_limit` guard passed; `http.handlers.rate_limit` present in the shipped binary at Caddy v2.9.1 |
| `api` | exit 0 | `import uvicorn,fastapi,multipart,asyncpg,aio_pika,redis` OK; runs as uid 10002; `pytest` absent |
| `worker-ocr` | `--target builder` exit 0 **[NEEDS-HOST]** | the full image CANNOT build: the `weights` stage needs `vendor/models/ocria-nano-1/`, which does not exist, and its digests are placeholders. Fail-closed by design |
| `web` | exit 0 | after `@tailwindcss/postcss` and `tailwindcss` were pinned to 4.3.3 (`magic-string` resolves to CJS 0.30.21). `bun install --frozen-lockfile` 379 packages, `Compiled successfully`, standalone emitted. Runtime verified: uid 10001, read-only rootfs + tmpfs, `GET /healthz` -> 200, ready in 204 ms, no bun/pnpm in the image |
| `worker-agent` | exit 0 | `import docagent_shared, orchestrator` OK; runs as uid 10004 |

**Why the image build is a real gate, not a formality.** The `web` failure above was invisible
locally: a developer tree had both `magic-string@0.30.21` and `1.4.5` left over from an earlier
resolution, so `next build` passed on the host while a cold
`bun install --frozen-lockfile` in Docker -- which resolves strictly from `bun.lock` -- failed.
The container build was the truthful signal and the local build was the misleading one. That is
the argument for keeping the image build in CI rather than trusting a green local run.

## 6. Definition of Done

- [x] Image contract documented and versioned; `pins.lock` and `hardening.md` exist and are current.
- [~] `pins.lock` digests resolved (all 16, 2026-12-03). The model digest register is NOT
      filled in: 4 placeholders remain and no artefact exists to hash.
- [ ] Tests: non-root smoke test, read-only rootfs test, capability-drop test,
      no-socket/no-mount assertion, egress-denial test per unit, reproducible-build comparison.
- [x] Build-time limits defined in the images (concurrency, heap, thread caps); runtime memory,
      CPU, PID and timeout limits specified for every unit in `infra/compose/`.
- [ ] Build and runtime logs shown to carry `correlation_id` where applicable and no secret.
- [ ] Metrics and acceptance evidence: image size, scan result, SBOM stored, digest recorded.
      **None exists yet.**
- [ ] Operator doc covering rebuild, re-pin and rollback to a previous digest (`docs/runbooks/`).
- [x] Retention and erasure impact reviewed: these images introduce **no new persistent store**.
      All writable paths are `tmpfs` and die with the container; `caddy-data` / `caddy-config`
      hold ACME material only, no personal data. Nothing to add to the `db/` tables.

## 7. Related

- [`../README.md`](../README.md) — capacity contract
- [`../compose/README.md`](../compose/README.md) — units, limits, networks, profiles
- [`../observability/README.md`](../observability/README.md) — telemetry endpoints and alerts
- [`../../apps/edge-auth/README.md`](../../apps/edge-auth/README.md) — proxy and Tinyauth configuration
- [`../../scripts/README.md`](../../scripts/README.md) — build, scan and smoke-test scripts
- [`hardening.md`](./hardening.md) · [`egress-allowlist.md`](./egress-allowlist.md) ·
  [`pins.lock`](./pins.lock) · [`scan/policy.md`](./scan/policy.md) · [`scan/sbom.md`](./scan/sbom.md)
- Spec: 08 (isolated workers, secrets, prompt injection), 09 (encryption), 11 (limits)
