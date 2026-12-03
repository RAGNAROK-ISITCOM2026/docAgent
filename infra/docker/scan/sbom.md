# SBOM: format, storage, diffing

> Status: **specified, never produced.** No image exists yet, so there is no SBOM, no baseline
> and no diff. The first build must produce one or it does not ship (control H32).

## 1. Format

- **Primary: CycloneDX JSON 1.6** — richest dependency and provenance data, and the format the
  vulnerability tooling consumes directly.
- **Secondary: SPDX JSON 2.3** — generated from the same scan for anyone who requires SPDX.
- Generated with `syft`, from the **built image**, not from the source tree: the SBOM must
  describe the artefact that will run, including OS packages pulled in by the base.

Minimum content per component: name, version, purl, licence, and the layer digest it came from.

## 2. What must appear

- Every OS package of the runtime stage.
- Every Python distribution in `/opt/venv` (api, worker-ocr, worker-agent).
- Every JavaScript package in the Next.js standalone bundle (web).
- The `edge-auth` proxy binary and its modules (Caddy or Nginx, per build target).
- The **OCRia-nano-1 model artefact** as an explicit component: name, version, source,
  publisher, licence and its sha256 from `../models/ocria-nano-1.sha256`. A model is a
  supply-chain dependency, not data.
- Image metadata: image digest, base digests, `GIT_SHA`, `SOURCE_DATE_EPOCH`.

## 3. What must not appear

No environment variable **values**, no file contents, no path from a developer machine, no
hostname, no token, no tenant identifier. The SBOM is an artefact that may be shared with an
auditor, so it is subject to the same no-personal-data rule as the logs.

## 4. Naming and storage

```
sbom/<unit>/<image-digest>.cdx.json       # CycloneDX, primary
sbom/<unit>/<image-digest>.spdx.json      # SPDX, secondary
sbom/<unit>/<image-digest>.scan.json      # scanner report, same build
```

- Stored as a CI artefact of the `build` job, keyed by image digest, retained **400 days**
  (one audit cycle plus a margin).
- There is no registry to attach an attestation to: DocAgent images are built, scanned and
  deployed on one VPS runner and never pushed. The SBOM is bound to the image by the local image
  id recorded alongside it in the CI artefact, and signed as a file (`cosign sign-blob`) so it
  cannot be silently swapped. If a registry is ever introduced, replace this with
  `cosign attest` against the published digest.
- The digest, SBOM id and scan result of every deployed image are recorded in the release notes
  for the deploy stage, and are what the rollback procedure refers to.

## 5. Diffing

On every build, the SBOM is diffed against the SBOM of the previous **deployed** digest of the
same unit:

1. `syft diff` (or a component-set comparison on `name@version` when the tool is unavailable).
2. The diff is attached to the pull request and to the deploy record.
3. Review rules:
   - a **new direct dependency** requires an explicit reviewer acknowledgement;
   - a **new transitive dependency** that is a parser, a crypto library or a network client is
     treated as a direct dependency for review purposes;
   - a **removed** component must be explained (an accidental removal is as much a defect as an
     accidental addition);
   - a version that moves **backwards** fails the build: a downgrade is how a fixed
     vulnerability returns;
   - a licence change on any component is a blocking review item.
4. An unexpected component count change of more than 10% is a blocking review item: it usually
   means a base image bump nobody intended.

## 6. Reproducibility cross-check

Two builds of the same commit, on different hosts, with the same `SOURCE_DATE_EPOCH` and the
same pins must yield the **same image digest** and therefore an identical SBOM. The comparison
is part of the release checklist; a mismatch is investigated before anything is deployed,
because it means the build inputs are not fully captured.
