# Image scan policy — the thresholds that fail a build

> Status: **specified, never executed.** No image exists, so no scan has run and no exception
> has been granted. The numbers below are the gate the CI build stage must implement.

Scanning is a gate, not a report. The build stage fails and nothing is pushed when a rule below
is violated. "Fails the build" means a non-zero exit that stops the pipeline before `deploy`.

## 1. Tools and placement

| Stage | Tool | Scope |
| --- | --- | --- |
| test (GitHub-hosted) | `hadolint` | every `infra/docker/**/*.Dockerfile` |
| test (GitHub-hosted) | secret scanner (`gitleaks`) | repository tree and the build context file list |
| build (self-hosted) | `syft` | SBOM per image — see `sbom.md` |
| build (self-hosted) | `trivy image` | OS packages, language dependencies, config, secrets |
| build (self-hosted) | `grype` | second opinion on the SBOM; a finding either tool reports counts |
| scheduled (self-hosted) | `trivy image` on the deployed digest | catches vulnerabilities published after the build |

Scanner databases are refreshed before each run. A stale or unavailable database **fails the
build** — an unscanned image is not a clean image.

## 2. Vulnerability thresholds

| Severity | Fix available | Result |
| --- | --- | --- |
| CRITICAL | yes | **fail**, no exception, no grace period |
| CRITICAL | no | **fail**; ship only with a written, dated exception (§4) and a compensating control |
| HIGH | yes | **fail** |
| HIGH | no | **warn** for 14 days, then **fail**; the clock starts at the vulnerability's publication date, not at the first time it was noticed |
| MEDIUM | any | **warn**; fails if the count grows versus the previous release |
| LOW / UNKNOWN / NEGLIGIBLE | any | recorded in the report, no gate |

Additional hard failures, independent of severity:

- Any finding in a package reachable from untrusted input — image/PDF parsing, archive
  handling, XML/HTML parsing, TLS — is treated as **CRITICAL** regardless of the scanner's
  rating, because `worker-ocr` feeds those libraries attacker-controlled bytes.
- Any secret detected inside an image layer or in the build context: **fail**.
- `USER` missing, or resolving to uid 0, in any unit image: **fail**.
- A `FROM` without a `@sha256:` digest, or a digest absent from `../pins.lock`: **fail**. The
  only permitted exception is a DocAgent base referenced by its immutable per-commit tag
  (`docagent/python-base:$GIT_SHA`, `docagent/node-base:$GIT_SHA`), built in the same pipeline
  run — see `../README.md` §3.1.
- A placeholder digest reaching a build or a deploy: **fail**. `sha256:0000…0` in `pins.lock`,
  in a `# pins.lock:` marker, in `../models/ocria-nano-1.sha256`, or in an image's
  `org.opencontainers.image.base.digest` label means the artefact was never pinned.
- A compiler, package manager cache, `.git` directory or test fixture present in a runtime
  stage: **fail**.
- SBOM generation failure: **fail** (control H32).
- `hadolint` finding at `error` or `warning` level: **fail**. Ignoring a rule is not permitted;
  fix the Dockerfile instead.
- Image age: a deployed digest older than **30 days** must be rebuilt on the pinned-and-refreshed
  bases. At **45 days** the scheduled job fails and raises an alert.

## 3. Licence policy

- Every component's licence is recorded in the SBOM.
- A strong-copyleft licence (AGPL, SSPL, or similar) in an image that is distributed outside the
  VPS: **fail** pending legal review.
- An `UNKNOWN` licence on a direct dependency: **fail**. On a transitive dependency: **warn**,
  and it must be resolved before the next release.
- The OCRia-nano-1 and LiteParse licences are an **open item** (see `services/worker-ocr/README.md`):
  until an ADR records the validated licence and permitted use, `worker-ocr` is not published to
  any registry outside this project.

## 4. Exceptions

An exception is a file change, reviewed like code, recorded in `scan/exceptions/<cve>.md` with:
CVE id, affected unit and package, severity, why it cannot be fixed now, the compensating
control, the approver, the grant date and a hard **expiry date of at most 30 days**. Scanner
suppression files that are not backed by such a record are a policy violation. An expired
exception fails the build on the next run; it is not renewed silently.

The suppression itself lives in `.trivyignore.yaml` at the repository root. CI passes it to
`trivy image` with `--ignorefile`, and each entry carries the record's `expired_at`. Exceptions
in force:

| Record | Finding | Expires |
| --- | --- | --- |
| [`gcp-service-account-anthropic-sdk.md`](exceptions/gcp-service-account-anthropic-sdk.md) | secret rule `gcp-service-account`, anthropic SDK docstrings, worker-agent | 2027-01-05 |

## 5. Evidence to record per build

Image reference and digest, base digests, scanner name and database version, findings by
severity, SBOM artefact id, pass/fail decision, build duration, image size. This is the
acceptance evidence demanded by the Definition of Done; a build with no stored evidence is
treated as not having been scanned.
