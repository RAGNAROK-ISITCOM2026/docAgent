# scripts/runner — self-hosted GitHub Actions runner: install, register, harden

> Status: **written, never executed.** No runner has been installed or registered on any host.
> Every command below is unverified against a real VPS. The scripts have been syntax-checked and
> their refusal paths exercised locally; nothing has been run against GitHub or systemd.

Operational procedure:
[`../../docs/runbooks/15-ci-cd-and-self-hosted-runner.md`](../../docs/runbooks/15-ci-cd-and-self-hosted-runner.md).
That runbook is the authority on *when*; this README is the authority on *what each script does*.

## 1. Responsibility

Bring one Linux VPS from "no runner" to "a hardened, ephemeral, repository-scoped runner that
`.github/workflows/ci-cd.yml` can use", and take it back out again cleanly.

In scope: the host baseline check, the `gh-runner` system user, a checksum-verified runner
tarball, registration and de-registration, and the systemd unit that keeps a build inside the
VPS budget.

Out of scope: the workflows themselves (`.github/workflows/`), image pinning
(`infra/docker/pins.lock`), deployment (`../deploy-stack.sh`), and the GitHub repository settings
of step 2 below — those are clicks in a browser, and no script here can make them for you.

## 2. Planned structure

| File | What it is | Mutates? |
| --- | --- | --- |
| `runner-preflight.sh` | Host baseline: root, cgroup v2, runtime, RAM, disk | No — read-only |
| `install-self-hosted-runner.sh` | User, verified tarball, directories, systemd unit | Yes, root |
| `register-runner.sh` | Registers with one repository, ephemeral by default | Yes, root |
| `unregister-runner.sh` | De-registers and removes local credentials | Yes, root |
| `github-runner@.service` | Hardened, templated systemd unit | Installed by the installer |

## 3. Interfaces & contracts

Exit codes, identical across all four scripts and to the rest of `scripts/`:

| Code | Meaning |
| --- | --- |
| `0` | Pass — the script verified something, or had genuinely nothing to do |
| `1` | A gate ran and failed (checksum mismatch, RAM floor breached, removal rejected) |
| `2` | Misuse, a missing prerequisite, or `--yes` absent (plan printed, nothing changed) |
| `3` | Environment unavailable (no runner installed, no cgroup v2, no TTY for the prompt) |

`--help` works everywhere, touches nothing, exits 0. `--json` writes the shared result object to
**stdout** while human progress goes to **stderr**, so piping to `jq` stays safe:

```json
{"script":"runner-preflight.sh","version":"1","status":"pass|fail","failures":0,
 "checks":[{"id":"...","status":"pass|fail|skip","detail":"..."}]}
```

Flags, in full:

```
runner-preflight.sh  [--json] [--mode install|build|deploy] [--allow-docker-group]
                     [--repo-root DIR]

install-self-hosted-runner.sh  --version X.Y.Z [--sha256 HEX] [--tarball PATH]
                     [--instance NAME] [--install-deps] --yes [--json] [--repo-root DIR]

register-runner.sh   [--ephemeral | --no-ephemeral --i-accept-persistent-runner-risk]
                     [--labels CSV] [--repo OWNER/NAME] [--token-env VARNAME] [--name NAME]
                     [--instance NAME] [--replace] --yes [--json] [--repo-root DIR]

unregister-runner.sh [--instance NAME] [--token-env VARNAME] [--repo OWNER/NAME]
                     [--force-local] --yes [--json] [--repo-root DIR]
```

There is deliberately **no `--token` flag** on either token-taking script. Passing one is refused
by name, with the reason. Tokens come from a TTY prompt or from `--token-env VARNAME`, which names
an environment variable rather than carrying its value.

`runner-preflight.sh --mode` is required by CI, not optional decoration:
`.github/workflows/ci-cd.yml` calls `--mode build` and `--mode deploy`.

## 4. Implementation plan — the operator steps, in order

Each step states how to verify it. **Stop at the first verification that does not pass.**
Steps 1–6 here are steps 3–5 of runbook 15, expanded.

### Step 1 — Host baseline

```
scripts/runner/runner-preflight.sh --json
```

Asserts: not running as root; cgroup v2 with the `memory` and `pids` controllers (without them
the unit's `MemoryMax` is decoration); rootless Docker or a BuildKit socket; `MemAvailable`
>= 1536 MB in install mode; >= 5 GB free on the container data root.

Before deploy-mode preflight, CI prunes **unused Docker build cache only**. This does not prune
images, containers or volumes, so the current and rollback image tags remain available. The
5 GB disk guard still runs afterward; if it fails, provision more disk or free other data without
deleting persistent volumes.

**Verify:** exit 0. Exit 1 means the host is too small or you are root — fix the cause. Exit 2
means a tool is missing, exit 3 that a kernel feature is. There is no flag that skips a check.

### Step 2 — Lock down GitHub *before* the runner exists

This is the step that cannot be scripted and must not be deferred. Read section 5 first, then in
repository settings:

1. Runner scope: **this repository only**. Never org-wide.
2. Actions → Fork pull request workflows: **require approval for all outside collaborators**.
3. Confirm no workflow uses `pull_request_target`:
   `grep -rn 'pull_request_target' .github/workflows/` must return nothing.
4. Create the `production` environment with a required reviewer, limited to `main`. `main` is
   the existing production branch. Push-triggered deploys pause at this approval gate; unattended
   deployment would require an explicit Environment-protection change.
5. `GITHUB_TOKEN` default permissions: read-only.

**Verify:** the grep is empty, the `production` environment lists a reviewer, and
the `build` and `deploy` jobs in `ci-cd.yml` both target `[self-hosted, linux, x64]`.

### Step 3 — Install, with a verified checksum

```
sudo scripts/runner/install-self-hosted-runner.sh --version <pinned> --yes
```

It refuses to run as a non-root invoker rather than install half of itself, and it refuses a
version it has no SHA-256 pin for. **Today the pin register is empty on purpose**, so this exits
2 until someone resolves and records a checksum — the same fail-closed rule as the zero
placeholders in `infra/docker/pins.lock`. Resolve it, then pass `--sha256 <hex>` or add the line
to `RUNNER_SHA256` in the script:

```
gh release view v<version> --repo actions/runner | grep -i -A2 'linux-x64'
```

The tarball is written to a scratch directory, hashed, and extracted **only** if the hash
matches. On a mismatch the download is deleted and nothing is extracted. Do not "fix" a mismatch
by updating the pin to the value you just saw — that is how a swapped artifact gets installed.

**Verify:** exit 0; `/opt/github-runner/gh-runner/config.sh` exists and is owned by `gh-runner`;
`/etc/systemd/system/github-runner@.service` exists and the unit is **not** enabled.

### Step 4 — Register, ephemeral, one repository

```
sudo scripts/runner/register-runner.sh --ephemeral --labels docagent-vps --yes
```

Generate a registration token now (it expires in about an hour and is single-use) and paste it at
the prompt. It is not echoed, not stored, and not written to any file.

```
gh api -X POST repos/OWNER/NAME/actions/runners/registration-token --jq .token
```

The script adds `self-hosted,linux,x64` itself and **refuses** if `docagent-vps` is absent,
because without it every job queues forever against no runner. It refuses anything that is not
exactly `OWNER/NAME`, and `--no-ephemeral` needs a second explicit opt-in.

**Verify:** exit 0, the JSON `labels` check passes (it re-reads the written `.runner` rather than
trusting what was requested), and the runner appears **Idle** in repository settings with
`self-hosted, linux, x64, docagent-vps`.

### Step 5 — Start the hardened unit

```
sudo systemctl enable --now github-runner@gh-runner
systemctl show github-runner@gh-runner -p MemoryMax -p CPUQuota -p TasksMax
```

**Verify:** `MemoryMax=536870912` (512 MB), `CPUQuota` reports 100% of one core, `TasksMax=256`.
If `systemctl show` reports no caps, the unit did not apply and a build can starve the API.

### Step 6 — Remove it again

```
sudo systemctl disable --now github-runner@gh-runner     # stop first
sudo scripts/runner/unregister-runner.sh --yes           # then de-register
```

Order matters: pulling credentials from under a running job leaves a half-finished workflow. The
script refuses while the unit is active. It needs a **removal** token, which is not the
registration token:

```
gh api -X POST repos/OWNER/NAME/actions/runners/remove-token --jq .token
```

Running it when nothing is registered is safe: it says so and exits 0. That is also the normal
state of an ephemeral runner between jobs.

**Verify:** exit 0, no `.runner` / `.credentials` / `.credentials_rsaparams` under the install
directory, and no runner listed in repository settings. Removing the runner only blocks CI — it
never touches the deployed stack or any tenant data.

## 5. Rules & constraints

### A self-hosted runner that accepts a fork pull request is arbitrary code execution on the VPS that holds tenant documents

This is the single highest-severity mistake available in this directory, so it gets stated
without hedging. A pull request is code. A workflow triggered by a pull request runs that code.
If that workflow lands on a self-hosted runner, a stranger's code executes on the machine holding
PostgreSQL, the object store and every tenant document.

The defences, all of which must hold:

- **Fork-PR approval required for all outside collaborators.** A browser setting, step 2 above.
  No script can assert it; nothing here substitutes for it.
- **Repository-scoped runner only.** `register-runner.sh` refuses anything but `OWNER/NAME`. An
  org-wide runner is offered to every repository in the org, including any public one — and a
  public repository plus a self-hosted runner is arbitrary code execution from strangers.
- **No `pull_request_target`.** It runs the base repository's workflow *with secrets* in the
  context of a PR. Combined with a self-hosted runner it is the textbook compromise.
  `ci-cd.yml` limits self-hosted build/deploy jobs to pushes on `main` in the canonical
  repository, and its job guards refuse any other event or repository — belt and braces,
  deliberately.
- **Ephemeral registration.** One job per registration. A persistent runner hands job N's
  filesystem, Docker layer cache, leaked credentials and any planted binary to job N+1; one
  poisoned run becomes every later run. `--no-ephemeral` needs
  `--i-accept-persistent-runner-risk` and an ADR.

If a fork PR ever does run here: SEV1. Assume the VPS is compromised and the runner credential
leaked. Escalate per runbook 15.

### Rootless Docker vs the `docker` group — the trade-off, plainly

**Membership of the `docker` group is effective root on the host.** Not "a bit risky" — the
Docker socket will start a privileged container with the host root filesystem bind-mounted, so
anyone who can reach it can read and write anything. If `gh-runner` is in the `docker` group,
every CI job can read every tenant volume, every database file and every secret on the box. The
systemd hardening in `github-runner@.service` does not help: the job does not need to escape its
own cgroup, it just asks the root daemon nicely.

| | Rootless Docker | `docker` group |
| --- | --- | --- |
| Compromise of a job yields | that user's files | the whole host, root |
| Tenant documents readable | no | **yes** |
| Setup cost | `dockerd-rootless-setuptool.sh install`, cgroup delegation | one `usermod` |
| Build performance | slightly slower (fuse-overlayfs, userspace networking) | native |
| Project baseline | **this one** | ADR required |

`runner-preflight.sh` **fails** on a root daemon unless you pass `--allow-docker-group`, which
writes the acceptance into the JSON output so it cannot quietly become the norm. If you take that
path, record an ADR saying who accepted it and why.

`install-self-hosted-runner.sh` never adds `gh-runner` to the `docker` group, and warns if
something else has.

### The budget, and the one thing the systemd caps do not cover

From [`../../infra/capacity/budget.md`](../../infra/capacity/budget.md): 8192 MB host, 6592 MB
committed to the stack, a hard floor of 1024 MB free → **576 MB of real headroom**. The unit
takes 512 MB of that, one core of four, `TasksMax=256`, `CPUWeight=20` so the API wins under
contention, and `OOMScoreAdjust=800` so the runner dies before PostgreSQL does.

**The caps bound the runner agent, not the image build.** With rootless Docker, BuildKit runs
under the user's own `dockerd` service in a different cgroup, so `docker buildx build` is not
accounted against `MemoryMax` here. Stated plainly because it is easy to read the unit and
believe otherwise. Cap the build as well — a matching `MemoryMax`/`CPUQuota` on the rootless
docker user unit, `--memory` on the build, or move image builds off the VPS entirely, which
`infra/README.md` section 5 already contemplates. Runner concurrency stays **1**.

### Secrets

No token, registration secret or provider key ever goes into these scripts, into
`github-runner@.service`, into a systemd drop-in, or into an env file. `/etc/systemd/system` is
world-readable and `systemctl show` prints `Environment=` verbatim. Tokens are read at run time
from a prompt or a named environment variable, held in one shell variable, and cleared by a
`trap cleanup EXIT` that survives failure.

One residual exposure, stated rather than hidden: the runner's own `config.sh` accepts its token
only as an argument, so for the few seconds it runs, that child process's argv is readable in
`/proc` by processes of the same user. It cannot be avoided with the official CLI. It is
mitigated by the token being short-lived and single-use — which is why `register-runner.sh`
rejects a long-lived personal access token by shape.

## 6. Definition of Done

- [x] Input/output contract documented and versioned — section 3
- [ ] Unit, integration, security and edge-case tests — **not met.** The scripts are
      syntax-checked (`bash -n`), their `--help` is exercised, and the refusal paths (non-root
      installer, `--token`, absent checksum pin, unregister-when-absent, all three preflight
      modes) have been run locally. No test exists for a successful install or registration,
      because that needs a real VPS and a real repository.
- [x] Logs carry no personal data — these scripts print paths, uids, counts and check ids. No
      token, no document content, no email.
- [x] Time, memory, retry and budget limits defined — unit caps and preflight thresholds
- [ ] Metrics and acceptance evidence recorded — **not met**, nothing has been run on a host.
      Runbook 15 *Evidence to keep* lists what to capture on first use.
- [x] Operator documentation and rollback procedure — section 4, steps 1–6
- [x] No new store holding personal data — the runner holds none; nothing to add to the
      retention or erasure tables
- [x] Erasure / inter-tenant / log-leak tests — not applicable: no tenant data path here

## 7. Related

- [`../../docs/runbooks/15-ci-cd-and-self-hosted-runner.md`](../../docs/runbooks/15-ci-cd-and-self-hosted-runner.md)
  — the ordered procedure and its escalation table
- [`../README.md`](../README.md) — the `scripts/` inventory and shared safety rules
- [`../../.github/workflows/ci-cd.yml`](../../.github/workflows/ci-cd.yml) — the gated build and
  deployment pipeline this runner serves
- [`../../infra/capacity/budget.md`](../../infra/capacity/budget.md) — where the memory and CPU
  numbers come from
- [`../../infra/README.md`](../../infra/README.md) — the VPS capacity contract
