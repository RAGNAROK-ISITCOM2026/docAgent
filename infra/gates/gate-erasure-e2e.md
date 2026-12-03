# gate-erasure-e2e — execution records

Append-only. Newest record last. **An unverified store is not an erased store.**

Declared baseline: [`../../evaluation/baselines/gate-erasure-e2e.md`](../../evaluation/baselines/gate-erasure-e2e.md).

---

## 2026-12-03T21:15Z — first execution against a live database — GATE DID NOT EXECUTE (exit 3)

- commit: `e6a6203` (working tree dirty)
- host: 20 vCPU / 15665 MiB — **not** the contract profile (4 vCPU / 8192 MiB). `[NEEDS-HOST]`
- target: `dev`; database at `0011_run_documents`, all 11 migrations applied
- test marker minted by the script: `ERZ20261203T211531ZXA61960460B3B`

Exact command:

```
DOCAGENT_API_BASE_URL=http://127.0.0.1:8000 \
DOCAGENT_EDGE_BASE_URL=http://127.0.0.1:8080 \
DOCAGENT_RABBITMQ_MGMT_URL=http://127.0.0.1:15672 \
scripts/erasure-e2e-test.sh --target dev --yes
```

Verbatim final lines:

```
erasure-e2e-test.sh: stores proven 0/15 failures=0
erasure-e2e-test.sh: unattempted=30
erasure-e2e-test.sh: GATE DID NOT EXECUTE - no erasure may be reported as complete.
erasure-e2e-test.sh: an unverified store is not an erased store. The gate remains open.
```

`--yes` on this script means "actually create and erase the synthetic test document" — it
mutates. It was run against `dev` only; the script's own allowlist refuses staging and
production, and `production` additionally requires `--i-understand-production`.

### What passed — and it is worth stating, because it is real

All three **enumeration** checks passed:

```
  pass  enumeration:db-readme-stores
  pass  enumeration:db-erasure-table
  pass  enumeration:retention-rows
```

That is the store register verified **by execution** rather than by reading: the 15 enumerated
stores agree across `scripts/erasure-e2e-test.sh`, `db/README.md`'s per-store table,
`packages/db/schema/erasure.md` and `packages/db/schema/retention.md`, and every store has a retention row that
is present and not unlimited. A store added without its register rows would have turned this
red. It did not.

This is the check that previous waves fixed blind (the `STORE_ALIAS` normalisation defect, the
`exportedcopies` alias, the five missing register rows). Those fixes are now confirmed.

### The single named blocker for the other 30 entries

```
  SKIP  lifecycle:create-test-document: upload, OCR, run and export driver not bound to
        the contract yet
```

One missing driver cascades into everything else: with no test document created, no erasure
can run, so all 15 store proofs and all 14 procedure checks skip with `no erasure ran; cannot
assert that …`. The procedure checks blocked this way include the ones that matter most:

- `procedure:access-blocked-first` — access blocked before any store is touched
- `procedure:register-recorded` — register entry held separately from the data
- `procedure:per-store-proof` — a proof per store, not a global claim
- `procedure:no-proof-no-pass` — a store claiming erased without proof is rejected
- `procedure:failed-store-keeps-open` — a failing store leaves the request open
- `procedure:second-run-idempotent` / `third-run-after-failure` — re-runnability
- `procedure:report-not-logged` / `no-marker-in-report` — the report is stored, never logged

Owner: the lifecycle driver lives in `scripts/erasure-e2e-test.sh` but depends on the upload →
OCR → run → export path being bound to the contract. It cannot be written before that exists.

### Honest summary

`stores proven 0/15`. Zero stores proven is **not** zero stores leaking — it is no evidence
either way. Nothing in this run entitles anyone to report an erasure as complete, and the
script is built so that no flag can change that.
