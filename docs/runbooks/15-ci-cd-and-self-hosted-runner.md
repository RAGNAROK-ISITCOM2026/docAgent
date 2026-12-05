# 15 - CI/CD bring-up and the self-hosted runner
Status: untested
Severity: SEV3

> Deployment unit: n-a (the pipeline that deploys all of them)
> Spec sections: 02A, 08, 11
> Phase: P0

**State: written, never executed.** No runner has been registered, no workflow has run, no image
has been built. This is the ordered procedure to take the repository from "files on disk" to
"deployed stack", and every step below is unverified. Stop at the first step whose verification
does not pass — do not carry a failure forward.

This runbook is an addition to the fourteen planned in [`README.md`](README.md); the CI/CD and
runner surface did not exist when that list was written.

## Symptoms

Use this when: setting up CI/CD for the first time; re-registering a runner after a VPS rebuild;
a `build` or `deploy` job cannot find a runner; or auditing why the pipeline is allowed to touch
production.

## Impact

Until step 7 passes, **nothing can be deployed** — by design. The gates are the product here.
A misconfigured self-hosted runner is the single highest-severity mistake available in this
procedure: a self-hosted runner that accepts a fork pull request executes an attacker's code on
the VPS that holds tenant documents. Step 4 exists to prevent exactly that.

## Checks

Before step 1, confirm:

```
git -C . status --short          # know what is uncommitted; this procedure commits nothing
docker --version                 # Docker present; rootless strongly preferred (step 3)
docker compose version           # Compose v2
free -m                          # the 8 GB budget: the runner shares it with the stack
df -h /var/lib/docker            # image builds need room; a full disk fails mid-build
```

The operator needs: `sudo` on the VPS, admin on the GitHub repository, and access to the secret
store. **This repository contains no secret values and no registration token** — every value is
supplied at run time.

## Actions

Ordered. Each step states its verification. `$REPO_ROOT` is the checkout on the VPS.

### Step 1 - Verify the reviewed pins (blocking)

`infra/docker/pins.lock` records the base and upstream image digests as resolved, and workflow
actions are referenced by commit SHA. Verify those controls rather than replacing a pin with a
new value just to clear a warning:

```
scripts/ci-verify-hardening.sh --json
grep -rn '0000000000000000000000000000000000000000' .github/workflows/
```

The Compose production overlay requires the third-party image variables from this pin register;
it has no floating fallback. If the check reports a missing/placeholder pin, stop and resolve it
as a reviewed change before any build or deployment.

### Step 2 - Fill the environment, by name

```
cp infra/env/api.env.example          /etc/docagent/api.env       # repeat per unit
cp apps/edge-auth/.env.example         /etc/docagent/edge-auth.env
```

The deploy job copies `<unit>.env` for all seven units (`edge-auth web api worker-ocr worker-agent
data observability`) from this directory into its checkout for the run, and shreds the copies
when it ends. The directory is `/etc/docagent` unless the repository variable `DOCAGENT_ENV_DIR`
names another. Files must be readable by the runner user (for example `root:<runner-group>`,
mode `0640`). They cannot live in `infra/env/` on the runner: `actions/checkout` runs
`git clean -ffdx` and deletes ignored files on every run.

Fill values **outside the repository**, from the secret store. Set at minimum
`EDGE_PUBLIC_HOSTNAME`, `EDGE_ACME_EMAIL` (Caddy) or the certificate paths (Nginx),
`EDGE_TRUSTED_PROXY_CIDR`, `TINYAUTH_SESSION_SECRET`, and the database / Redis / RabbitMQ / S3
credentials. Choose `EDGE_PROXY=caddy` (default, automatic ACME) or `EDGE_PROXY=nginx` (bring
your own certificates) — see [`../../apps/edge-auth/README.md`](../../apps/edge-auth/README.md).

**Verify:** `scripts/ci-verify-env-examples.sh --json` passes, and
`git status --short` shows **no** `.env` file. A real env file inside the repo is a stop-the-line
event: remove it, then rotate everything it contained.

### Step 2a - Stage the OCR model

The build job copies the OCRia-nano-1 artefact from `/opt/docagent/models/ocria-nano-1` (or the
repository variable `OCR_MODEL_STAGE_DIR`) into `vendor/models/ocria-nano-1` before building
`worker-ocr`, whose `weights` stage checks every file against
[`../../infra/docker/models/ocria-nano-1.sha256`](../../infra/docker/models/ocria-nano-1.sha256).
It lives outside the checkout for the same `git clean -ffdx` reason as the env files. Source,
revision and licence are recorded in
[`../adr/0020-ocria-nano-1-artefact-provenance.md`](../adr/0020-ocria-nano-1-artefact-provenance.md);
read the licence before staging.

Once, on the runner host, from `$REPO_ROOT` (about 47 MB):

```
REV=fcc83535ef41d3d67684cec5878c29a3d880e976
SUMS="$PWD/infra/docker/models/ocria-nano-1.sha256"
sudo install -d -o "$(id -un)" -m 0755 /opt/docagent/models
cd /opt/docagent/models
grep -v '^#' "$SUMS" | while read -r _ path; do
  curl -fsSL --retry 3 --create-dirs -o "$path" \
    "https://huggingface.co/llamaindex/OCRia-nano-1/resolve/${REV}/${path#ocria-nano-1/}"
done
```

**Verify:** `cd /opt/docagent/models && sha256sum --check --strict --quiet "$SUMS"` exits 0. A
mismatch means the files are not the reviewed artefact: delete the folder and download again; never
edit the digest file to match.

### Step 3 - Prepare the runner host

Run the preflight first; it refuses a host that cannot satisfy the baseline:

```
scripts/runner/runner-preflight.sh --mode install --json
```

It checks: not running as root, rootless Docker or a BuildKit socket available, RAM headroom
against the >= 1 GB floor, disk space, and cgroup limits.

`--mode` selects which checks apply: `install` (this step), `build` (image builds need a working
builder and disk headroom) and `deploy` (needs compose and the stack's env files). The
`ci-cd.yml` workflow passes the corresponding mode to each job, so a host that passes install
mode can still fail a job's own preflight.

Prefer **rootless Docker**. Adding the runner user to the `docker` group grants effective root on
the VPS — the runner could then read every tenant volume. If you accept that trade-off, record
the decision as an ADR; do not leave it undocumented.

**Verify:** preflight exits 0. Exit 2 means a missing prerequisite, 3 an unavailable environment
— fix the cause, do not pass a flag to skip it.

### Step 4 - Lock down what the runner will accept (do not skip)

Before registration, in the GitHub repository settings:

1. **Repository-scoped runner only.** Never org-wide while any repository in the org is public.
2. **Actions → Fork pull request workflows:** require approval for **all** outside
   collaborators. A self-hosted runner plus an auto-running fork PR is arbitrary code execution
   on the VPS.
3. Confirm no workflow uses `pull_request_target`, and that no job with secrets checks out PR
   head:
   ```
   grep -rn 'pull_request_target' .github/workflows/   # must return nothing
   ```
4. Create the **`production` environment** with a required reviewer and a deployment branch
   rule limiting it to `main`. `main` is the repository's existing production branch. The
   push-triggered workflow starts automatically but intentionally pauses at this reviewer gate;
   making it unattended would require an explicit change to GitHub Environment protection.
5. Confirm `GITHUB_TOKEN` default permissions are read-only.

**Verify:** the `build` and `deploy` jobs in `.github/workflows/ci-cd.yml` target
`[self-hosted, linux, x64]`, neither job runs on a `pull_request` event, and the
`production` environment lists a reviewer.

### Step 5 - Install and register the runner

```
sudo scripts/runner/install-self-hosted-runner.sh --version <pinned> --yes
```

It creates the non-root `gh-runner` user and verifies the release **checksum** against the pinned
version. It never pipes a download into a shell.

Register with a short-lived token you generate now and paste at the prompt — **never** stored in
the repository, an env file, or your shell history:

```
sudo -u gh-runner scripts/runner/register-runner.sh --ephemeral --labels docagent-vps --yes
```

Run it **as `gh-runner`**, not as yourself and not as root: `config.sh` writes `.credentials`
into a `0750` directory that must be owned by `gh-runner`, and a root-owned credentials file
leaves the service unable to start.

`--ephemeral` makes the runner take exactly one job and de-register, so one job cannot poison the
next. Then enable the hardened unit (`NoNewPrivileges`, `ProtectSystem=strict`, `PrivateTmp`,
`MemoryMax`, `CPUQuota`, `TasksMax`):

```
sudo systemctl enable --now github-runner@gh-runner
systemctl status github-runner@gh-runner
```

Keep **runner concurrency at 1**. The runner shares 8 GB / 4 vCPU with the production stack; a
parallel image build will starve the API plane.

**Verify:** the runner shows **Idle** in repository settings with the expected labels, and
`systemctl show github-runner@gh-runner -p MemoryMax -p CPUQuota` reports the caps.

### Step 6 - Prove the gates fail before you trust them passing

A gate that has never failed is unproven. On a scratch branch, confirm each one **blocks**:

| Inject | Expect |
| --- | --- |
| `privileged: true` on any service | `ci-verify-hardening.sh` fails |
| a Docker socket mount | hardening fails |
| a `ports:` entry on `api` | hardening fails |
| `image: redis:latest` | hardening fails |
| a value in `infra/env/api.env.example` | `ci-verify-env-examples.sh` fails |
| a fake secret in a new file | the secret scan fails |

Then revert every injection. **Verify:** each produced a red check for the stated reason, and
`git status --short` is clean of the injections afterwards.

### Step 7 - First deploy

Open a pull request and let the hosted `gates` and `tests` jobs run. Pull requests never reach the
self-hosted VPS runner. A push to `main` in the canonical repository starts the production build
and deploy automatically, after those jobs pass. The build scans immutable local images; no
DocAgent image registry or image push is used. The existing required reviewer on the `production`
Environment must still approve before the deploy job can access production.

The workflow uses the base + observability + production Compose files. Alloy remains always-on;
the `workers` and `qdrant` profiles are not activated. Compose uses `--no-build` and never removes
orphan containers. The workflow reclaims disposable Docker builder cache before applying the
stack. A pre-existing `worker-agent` or Qdrant container blocks deployment and requires an
operator decision rather than being stopped automatically.

**Prerequisites are not yet proven/configured:** this repository's runner runbook says no runner
has been registered, the OCR artefact must be staged, the image scanner and operator env files
must be available, and required GitHub Environment secrets/variables must be configured. Static
validation also currently reports failures in `ci-verify-env-examples.sh` for API and worker-agent
environment completeness. That required gate must be repaired and pass before a build can run;
do not bypass it or invent env names. These remain fail-closed requirements, not successful
deployments.

**Verify:** `scripts/smoke-test.sh --json` passes — including that an anonymous request forging
`Remote-User: smoke-forged` / `Remote-Groups: platform_admin` is **denied**. If that single
assertion fails, the edge is not stripping client identity headers: stop, do not serve real
documents, and treat it as SEV1.

Then set `Status:` in [`01-deploy-and-rollback.md`](01-deploy-and-rollback.md) to
`tested YYYY-MM-DD`.

## Rollback

| Step | How to undo |
| --- | --- |
| 1-2 | Nothing deployed; revert the files. |
| 3-5 | `sudo -u gh-runner scripts/runner/unregister-runner.sh --yes` (same ownership reason as registration), then `sudo systemctl disable --now github-runner@gh-runner`. Removing the runner only blocks CI; it never touches the stack. |
| 6 | Revert the injected failures. Verify `git status --short` is clean. |
| 7 | [`01-deploy-and-rollback.md`](01-deploy-and-rollback.md) *Rollback*. |

Point of no return: the first deploy that **writes to PostgreSQL or VersityGW**. Before it, the
VPS holds no tenant data and you can start over; after it, use
[`02-restore-from-backup.md`](02-restore-from-backup.md).

## Escalation

| Trigger | Call |
| --- | --- |
| A fork PR ran on the self-hosted runner | security, **immediately**, SEV1 — assume the VPS is compromised and the runner credential leaked |
| A registration token or secret appeared in a log | security; rotate, then [`13-key-rotation.md`](13-key-rotation.md) |
| Smoke test shows forged identity headers accepted | security, SEV1; the edge contract is broken |
| Build starves the stack / RAM floor breached | on-call; drop runner concurrency, consider building off-VPS |

## Evidence to keep

- Resolved digests and action SHAs from step 1, with who resolved them and when.
- The step 4 settings screenshots or API output (fork-PR approval, environment reviewers).
- Runner registration record: labels, ephemeral yes/no, systemd caps, the rootless-vs-docker-group
  decision and its ADR.
- The step 6 results — the proof each gate fails when it should.
- First-deploy workflow URL, immutable image tag, scan report and smoke-test JSON.

Retention: 12 months. Identifiers only — no token, no secret value, no document content.
