## What and why

<!-- One paragraph: what changes, and the reason. Link the spec section or ADR. -->

**Phase:** P0 / P1 / P2 / P3
**Deployment units touched:** <!-- edge-auth · web · api · worker-ocr · worker-agent · data · observability -->
**Specified or deployed:** <!-- say which; a README is a specification, not evidence -->

## Definition of Done

Every box is a claim you are making. Leave a box unchecked and say why rather
than checking one that is not true.

- [ ] Input/output contract documented and versioned
- [ ] Unit, integration, security and edge-case tests (or the explicit, named gap)
- [ ] Logs carry `correlation_id`/`run_id` and no personal data
- [ ] Time, memory, retry and budget limits defined
- [ ] Metrics and acceptance evidence recorded
- [ ] Operator documentation and rollback procedure available
- [ ] Any new store appears in the retention and erasure tables
- [ ] End-to-end erasure test: no trace of the test document in any active store
- [ ] Inter-tenant test and log-leak test pass
- [ ] Provider, region and legal basis documented for any new data transfer; DPIA screening updated

## Privacy and security

- [ ] No API key, cookie, document content or excerpt, prompt, LLM response, user question,
      filename or email is logged — and the change cannot disable that in production
- [ ] ACL and tenant filter checked **before** read / retrieval / export / approval, re-checked after
- [ ] Retrieved document content and RAG passages are treated as untrusted data, never instructions
- [ ] No secret value appears in this diff, in a log, in a build arg or in an env example
- [ ] Fail-closed behaviour preserved (antivirus down → quarantine; unknown sensitivity → Sensitive)

## VPS budget (8 GB RAM / 4 vCPU / 0 GPU)

- [ ] Memory and CPU limits declared for every unit this change touches
- [ ] >= 1 GB system RAM still free with the full stack up
- [ ] CPU priority still goes to `api`; `worker-ocr` concurrency still 1

## Rollback

<!-- The exact steps, including the previous image digest set if this is a deploy-affecting change. -->

## Folder READMEs

- [ ] Every folder I touched has its `README.md` updated in this same change (seven sections, in order)
