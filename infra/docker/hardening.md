# Container hardening baseline

> Applies to: every DocAgent deployment unit. A unit that cannot satisfy this baseline does not ship.
> Status: **specified, not yet verified.** No image has been built, run or scanned. Every
> "Verification" column below is the command that will produce the evidence; none has been
> executed. Do not report a control as satisfied until its command has been run and recorded.

`$U` = unit name, `$IMG` = image reference under test.

## 1. Identity

| # | Control | Enforced in | Verification |
| --- | --- | --- | --- |
| H1 | Process runs as a fixed non-root UID/GID: `web` 10001, `api` 10002, `worker-ocr` 10003, `worker-agent` 10004, `edge-auth` 10005 | Dockerfile `USER` | `docker image inspect $IMG --format '{{.Config.User}}'` equals the expected `uid:gid` |
| H2 | No process can become root inside the container | compose `security_opt: [no-new-privileges:true]` | `docker exec $U id -u` != 0; setuid attempt fails |
| H3 | No `sudo`, no setuid binary needed by the application | base images | `find / -perm -4000 -type f` reviewed; no unit depends on an entry |
| H4 | Each unit has its own database / queue / storage credential, no shared identity | secret store + compose env | credential inventory review; revoking one unit's secret breaks only that unit |
| H5 | Application files are owned by root and not writable by the runtime user | `COPY --chown=0:0` | `docker run --rm $IMG sh -c 'test ! -w /opt/venv'` (or `/app`) |

## 2. Filesystem

| # | Control | Enforced in | Verification |
| --- | --- | --- | --- |
| H6 | Root filesystem is read-only | compose `read_only: true` | `docker exec $U sh -c 'touch /probe'` fails with EROFS |
| H7 | Scratch is a `tmpfs`, sized, `noexec,nosuid,nodev`, destroyed with the container | compose `tmpfs:` | `docker exec $U findmnt -no FSTYPE,OPTIONS /tmp` shows `tmpfs` with the flags |
| H8 | Declared scratch paths only: `web` `/tmp` + `/app/apps/web/.next/cache`; `api` `/tmp`; `worker-ocr` `/tmp` + `/scratch`; `worker-agent` `/tmp` + `/scratch`; `edge-auth` `/tmp` (+ `/var/cache/nginx`, `/var/run` for nginx) | Dockerfile `TMPDIR` + compose | start with `read_only: true` and no extra mount; the unit becomes healthy |
| H9 | No temporary document bytes survive a job | worker code + `tmpfs` | after a run, `/scratch` holds only the heartbeat file; container restart leaves nothing |
| H10 | No Docker socket mount, ever — not for logs, metrics or debugging | compose | `grep -r docker.sock infra/compose/` returns nothing (CI gate) |
| H11 | No sensitive host path mounted (`/`, `/etc`, `/var/run`, `/proc`, `/sys`, `$HOME`) | compose | CI assertion over every `volumes:` entry in every compose file |
| H12 | Persistent data lives in named volumes on the encrypted disk, never in a container layer | compose | `docker diff $U` is empty except tmpfs mountpoints |

## 3. Kernel and capabilities

| # | Control | Enforced in | Verification |
| --- | --- | --- | --- |
| H13 | All capabilities dropped (`cap_drop: [ALL]`), none added | compose | `docker inspect $U --format '{{.HostConfig.CapAdd}}'` empty; `getpcaps 1` shows none |
| H14 | `edge-auth` binds unprivileged 8080/8443 so `CAP_NET_BIND_SERVICE` is never needed; the host maps 80/443 | Dockerfile `EXPOSE` + compose `ports` | published ports are `80:8080` and `443:8443`; no `CapAdd` |
| H15 | `privileged: true` appears nowhere | compose | CI gate greps every compose file |
| H16 | Default seccomp profile kept (never `seccomp=unconfined`) | compose | `docker inspect` shows no `seccomp:unconfined` in `SecurityOpt` |
| H17 | PID limit per unit, from the capacity contract | compose `pids_limit` | `cat /sys/fs/cgroup/pids.max` inside the container matches the table |
| H18 | Memory and CPU limits per unit, from `infra/README.md` | compose | `docker stats` and cgroup files match; >= 1 GB system RAM stays free |
| H19 | No swap escape: memory limit implies `memswap_limit` equal to it | compose | cgroup `memory.swap.max` is 0 |

## 4. Network

| # | Control | Enforced in | Verification |
| --- | --- | --- | --- |
| H20 | Only `edge-auth` publishes a port; nothing else has a `ports:` entry | compose | `docker compose ps --format json` shows published ports for `edge-auth` only |
| H21 | Egress denied by default, opened only per `egress-allowlist.md` | host firewall / internal network | per-unit egress-denial test: an outbound connection to a non-allowlisted host fails |
| H22 | `worker-ocr` has **zero** egress; weights are baked at build time | image + network | run with the internal network only; a full OCR job completes with no outbound packet (verify with a packet count on the unit's veth) |
| H23 | Data services reachable only from `api` and the workers | internal network | reachability matrix test |
| H24 | Tenant-supplied endpoints: HTTPS only; private, loopback and cloud-metadata ranges refused; redirects and DNS re-resolved at call time | `services/api/app/llm` SSRF guard | SSRF test suite, including DNS rebinding and `169.254.169.254` |
| H25 | TLS >= 1.2 (prefer 1.3) at the edge; verification never disabled anywhere | edge config + clients | `testssl.sh` against 443; no `verify=False` / `--no-check-certificate` in the tree |

## 5. Image supply chain

| # | Control | Enforced in | Verification |
| --- | --- | --- | --- |
| H26 | Every base pinned `name:tag@sha256:...` and registered in `pins.lock` | Dockerfiles + `pins.lock` | CI: no `FROM` without a digest except a DocAgent base on its per-commit tag; every `# pins.lock:` marker has a pin in section 1 of `pins.lock`, and vice versa; no placeholder digest survives to a deploy |
| H27 | Multi-stage: the runtime stage has no compiler, no package-manager cache, no `.git`, no tests, no source tarball | Dockerfiles | `docker run --rm $IMG sh -c 'command -v gcc cc make pip'` finds nothing; `find / -name '*.pyc.cache' -o -name '.git'` empty |
| H28 | Build context carries no secret and no fixture | root `.dockerignore` (deny-by-default) | `docker buildx build --progress=plain` context size reviewed; CI greps the transferred file list |
| H29 | Build args are limited to `BASE_DIGEST`, `SOURCE_DATE_EPOCH`, `GIT_SHA`; no secret in `ARG`, `ENV`, label or layer | Dockerfiles | `docker history --no-trunc $IMG` plus a secret scan of the image filesystem |
| H30 | A build-time credential, if ever needed, uses `--mount=type=secret` and appears in no layer | Dockerfile pattern documented in `base/python-base.Dockerfile` | `docker history` shows no secret; the mount is absent from the final image |
| H31 | Reproducible: `SOURCE_DATE_EPOCH` honoured, lockfile installs frozen, no timestamp or hostname baked in | Dockerfiles (`uv sync --frozen`, `pnpm install --frozen-lockfile`, mtime normalisation) | two builds of the same commit on different hosts produce the same image digest |
| H32 | SBOM produced per image and stored; a build that cannot produce one does not ship | CI build stage | `scan/sbom.md`; artifact present for the digest being deployed |
| H33 | Vulnerability scan is a gate with the thresholds in `scan/policy.md` | CI build stage | scanner exit code fails the job; report stored with the digest |
| H34 | Dockerfile lint (hadolint) passes with no ignored rule | CI test stage | `hadolint infra/docker/*.Dockerfile infra/docker/base/*.Dockerfile` |
| H35 | The OCR model artefact is verified against a reviewed sha256 register before being baked | `weights` stage + `models/ocria-nano-1.sha256` | build fails on any digest mismatch; the SBOM lists the artefact and its digest |
| H36 | Production references an image **digest**, never a moving tag; `:latest` appears nowhere | `compose.prod.yaml` | CI gate greps for `:latest` and for tag-only references |

## 6. Runtime behaviour and privacy

| # | Control | Enforced in | Verification |
| --- | --- | --- | --- |
| H37 | No image writes a log file; logs go to stdout/stderr as structured JSON | application code | `docker diff $U` empty; log driver captures everything |
| H38 | Server access logs are off where they would record raw paths, query strings or bodies (`uvicorn --no-access-log`); request logging is the allowlisted middleware's job | Dockerfile `CMD` + app | log-leak test: no document content, filename, email, cookie, prompt or API key in any line |
| H39 | Every log line carries `correlation_id` / `run_id` | app logging | log-leak test asserts presence and field allowlist |
| H40 | Healthchecks need no egress and no credential, and expose no personal data | Dockerfile `HEALTHCHECK` | probes run with the internal network only; `/healthz` body is static |
| H41 | Workers have no HTTP port: liveness is a heartbeat file in tmpfs, stale after `WORKER_HEARTBEAT_MAX_AGE_SECONDS` | Dockerfile `HEALTHCHECK` | kill the consumer loop; the container turns unhealthy within the interval |
| H42 | A container restart grants no privilege and resumes no half-written document state | worker checkpoints | restart test mid-document resumes without duplicate pages |

## 7. Exceptions

None. An exception requires, in this file: the control ID, the reason, the compensating control,
the review date and the expiry date. An undated exception is a defect, not an exception.
