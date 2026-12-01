# infra/docker — Image build standards and the container hardening baseline

> Deployment unit: n-a (applies to every unit)
> Spec sections: 08, 09, 11
> Phase: P0 (baseline for all P0 units), P1-P3 (same baseline, new units)

## 1. Responsibility

This folder defines how every DocAgent image is built and how every container is constrained.
The spec's isolation requirements — non-root, temporary filesystem, CPU/RAM/PID limits, closed
outbound network except explicitly needed destinations, no Docker socket, no sensitive host
mount, distinct service identities and secrets — are implemented here, once, for all units.
A unit that cannot satisfy the baseline does not ship.

**Owns**
- Dockerfiles for `web`, `api`, `worker-ocr`, `worker-agent` and the thin `edge-auth` config image.
- The hardening baseline applied to every container.
- Base image pinning policy, scanning, SBOM generation and reproducible-build rules.
- The per-unit outbound destination allowlist.

**Does not own**
- Which units exist and their limits — `infra/compose/`.
- Alert rules on image age or scan failures — `infra/observability/`.
- Secret storage itself (external secret store; images only read names at runtime).

## 2. Planned structure

```
infra/docker/
  README.md                 # this file
  web.Dockerfile            # Next.js: deps -> build -> runtime (standalone output)
  api.Dockerfile            # FastAPI: builder wheels -> slim runtime
  worker-ocr.Dockerfile     # LiteParse + OCRia-nano-1, model weights baked, no egress
  worker-agent.Dockerfile   # LangGraph + agents, shares the api base layer
  edge-auth.Dockerfile      # reverse proxy + Tinyauth config only
  base/
    python-base.Dockerfile  # pinned Python slim + CA bundle, shared by api and workers
    node-base.Dockerfile    # pinned Node slim, used by web
  hardening.md              # the baseline as a checklist, one line per control
  egress-allowlist.md       # per-unit outbound destinations and the reason for each
  pins.lock                 # base image name@sha256 digests, one per line
  scan/
    policy.md               # severity thresholds that fail a build
    sbom.md                 # SBOM format, where it is stored, how it is diffed
```

## 3. Interfaces & contracts

**Build inputs** — a pinned base digest from `pins.lock`, a lockfile (`uv.lock` / `pnpm-lock.yaml`),
and build args that carry **no secrets**: `BASE_DIGEST`, `SOURCE_DATE_EPOCH`, `GIT_SHA`.
Secrets needed at build time (private index credentials, if ever) use BuildKit secret mounts and
never appear in a layer, an `ENV`, or the history.

**Build outputs** — one image per unit tagged `docagent/<unit>:<git-sha>` plus an SBOM artifact
and a scan report. Production compose references the **digest**, never a moving tag.

**Runtime contract per container** — runs as a fixed non-root UID/GID, read-only root filesystem,
`tmpfs` for scratch, all capabilities dropped, no new privileges, explicit memory / CPU / PID
limits, and an egress policy from `egress-allowlist.md`.

**Outbound destinations each unit actually needs.**

| Unit | Allowed egress | Reason |
| --- | --- | --- |
| `edge-auth` | Inbound 443 only; ACME endpoint if certificates are automated | TLS |
| `web` | `api` on the internal network | BFF calls |
| `api` | Data unit; antivirus scanner; OTLP collector | Jobs, scanning, telemetry |
| `worker-ocr` | Data unit; OTLP collector | **No internet at all** — models are baked in |
| `worker-agent` | Data unit; OTLP collector; tenant-activated LLM/embedding endpoint (HTTPS); Qdrant if enabled; GitHub API only under the `github-docs` profile | Provider calls, retrieval |
| Data services | Internal network only | No egress |
| Alloy collector | External Grafana stack when externalized | Telemetry shipping |
| Backup job | Off-VPS backup destination | Backups |

Tenant-supplied endpoints must be HTTPS; private, loopback and cloud-metadata addresses are
refused; redirects and DNS resolution are re-checked at call time. A private local endpoint
requires `platform_admin` authorization. In doubt, refuse.

## 4. Implementation plan

### P0
- [ ] Write `base/python-base.Dockerfile` and `base/node-base.Dockerfile` pinned by digest in
      `pins.lock`.
- [ ] Write multi-stage `api.Dockerfile` and `web.Dockerfile`: build stage with toolchain, runtime
      stage with no compiler, no package manager cache, no source tarballs.
- [ ] Write `worker-ocr.Dockerfile` with model weights baked into the image layer so the running
      container needs zero egress.
- [ ] Create a non-root user per image with a fixed UID/GID; assert `id -u != 0` in a smoke test.
- [ ] Apply the read-only rootfs + `tmpfs` scratch pattern; every temporary file lands in the
      tmpfs and is destroyed when the job ends.
- [ ] Drop all capabilities, set `no-new-privileges`, set a PID limit per container.
- [ ] Assert in CI that no compose file mounts the Docker socket or a sensitive host path.
- [ ] Wire the image scanner into CI with the thresholds in `scan/policy.md`; a failing scan fails
      the build.
- [ ] Generate and store an SBOM per image; diff it against the previous release in review.
- [ ] Make builds reproducible: `SOURCE_DATE_EPOCH`, deterministic lockfile installs, no
      timestamps or hostnames in layers; two builds of the same commit must produce the same digest.

### P1
- [ ] Add `worker-agent.Dockerfile` reusing `python-base`; enforce its egress allowlist.
- [ ] Give each unit a distinct service identity and distinct database / queue / storage
      credentials; verify no credential is shared across two units.

### P2
- [ ] Add the Qdrant image pin and its egress entry when the `qdrant` profile is enabled.

### P3
- [ ] Add the `github-docs` worker image: read-only clone, no code execution, no shell for the
      agent, GitHub API egress only.
- [ ] Automate base-image digest refresh with a scheduled rebuild and a scan gate.

## 5. Rules & constraints

- **Multi-stage always.** The runtime stage contains the application and its runtime
  dependencies; no compilers, no package manager caches, no `.git`, no test fixtures.
- **Pinned bases and digests.** Reference `name:tag@sha256:...`. A floating tag is a build
  failure, not a warning. `pins.lock` is reviewed like code.
- **Non-root users.** Fixed UID/GID per image, no `root` fallback, no `sudo` in the image.
- **Read-only root filesystem** with `tmpfs` mounts for scratch, OCR intermediates and rendered
  pages. Nothing persists in a container layer.
- **All capabilities dropped**, `no-new-privileges` set. Add a capability only with a written
  justification in `hardening.md`.
- **CPU, RAM and PID limits** on every container, derived from `infra/README.md`.
- **No Docker socket, no sensitive host mount** — not for logging, not for metrics, not for
  debugging. CI asserts this.
- **Per-service identities and distinct secrets.** Agents hold no general storage credentials;
  compromising one worker must not grant another unit's access.
- **Outbound network closed by default**, opened only to the destinations listed above.
  `worker-ocr` stays fully offline.
- **No API key, cookie or token in a build arg, an `ENV`, a layer or a log line.** Secrets are
  injected at runtime from the secret store; images know variable **names** only.
- **Scanning and SBOM are gates, not reports.** A build that cannot produce an SBOM does not ship.
- **No weakening to make a build pass**: no `--no-verify`, no disabled TLS verification, no
  ignored scanner rule without a dated, reviewed exception.

## 6. Definition of Done

- [ ] Image contract documented and versioned; `pins.lock` and `hardening.md` current.
- [ ] Tests: non-root smoke test, read-only rootfs test, capability-drop test, no-socket/no-mount
      assertion, egress-denial test per unit, reproducible-build comparison.
- [ ] Build and runtime logs carry `correlation_id` where applicable and contain no secrets.
- [ ] Memory, CPU, PID and timeout limits set for every image.
- [ ] Metrics and acceptance evidence: image size, scan result, SBOM stored, digest recorded.
- [ ] Operator doc covering rebuild, re-pin and rollback to a previous digest.
- [ ] Retention and erasure tables updated if an image introduces a new persistent path.

## 7. Related

- [`../README.md`](../README.md) — capacity contract
- [`../compose/README.md`](../compose/README.md) — units, limits, networks, profiles
- [`../observability/README.md`](../observability/README.md) — telemetry endpoints and alerts
- [`../../scripts/README.md`](../../scripts/README.md) — build, scan and smoke-test scripts
- Spec: 08 (isolated workers, secrets, prompt injection), 09 (encryption), 11 (limits)
