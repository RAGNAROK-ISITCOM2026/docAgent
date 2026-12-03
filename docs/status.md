# Status — specified / implemented / deployed, per capability

Three states, and they are not a progress bar:

| State | Means |
|---|---|
| **specified** | Written down in a README or the source. No code, or code without a test. |
| **implemented** | Code exists **and** a named test asserts the behaviour. Says nothing about whether it runs. |
| **deployed** | Running on the target host, verified, with a date and a verifier. |

> **Nothing in this repository is `deployed`.** No image has been built, no stack brought up, no
> runner registered. Every row's Deployed column reads `no`, and that is a fact about the project,
> not an omission in this table.

A row moves to **implemented** only with a test or run reference in the Evidence column. A row
moves to **deployed** only with a verifier and a date.

Audit date for every row below: **2026-12-03**, by repository audit (code and tests read, suites
run locally). No row was verified on the target host, because the target host does not exist yet.

---

## Ingestion and extraction

| Capability | State | Deployed | Evidence |
|---|---|---|---|
| Upload caps, MIME sniffing, declared-vs-actual type | implemented | no | `test_upload_caps.py` (11 tests) |
| Quarantine state machine, explicit transitions | implemented | no | `test_quarantine.py` (12 tests) |
| Antivirus fail-closed (unavailable / timeout / error ⇒ quarantine) | implemented | no | `test_scanner_unavailable_raises_an_operational_alert`, `..._timeout_becomes_unavailable`, `..._error_becomes_unavailable` |
| Unknown sensitivity ⇒ Sensitive | implemented | no | `test_unknown_sensitivity_is_treated_as_sensitive` |
| SHA-256 content hash, version chain, immutability | implemented | no | `test_versions_provenance.py` (13 tests) |
| Provenance: an unresolvable citation is a hard error | implemented | no | `test_provenance_requires_a_resolvable_page_and_block` |
| `tenant_id`-first object keys, traversal refused | implemented | no | `test_object_key_starts_with_the_tenant`, `..._refuses_traversal_and_oversized_segments` |
| Document IR, native text before OCR, `needs_review` | implemented | no | `services/worker-ocr/tests/` |
| OCR via OCRia-nano-1 / LiteParse on CPU | **specified** | no | model digests are zero placeholders (`infra/docker/models/ocria-nano-1.sha256`); never run |
| Resumable upload sessions, expiry, cleanup job | **specified** | no | not implemented |

## Authorization and tenancy

| Capability | State | Deployed | Evidence |
|---|---|---|---|
| Role → action matrix, no implicit inheritance | implemented | no | `test_roles.py`, `test_matrix_pairs` (parametrized) |
| `platform_admin` holds no tenant-content action | implemented | no | `test_platform_admin_has_no_content_action` |
| ACL predicate: tenant, role, state, grant — fail closed | implemented | no | `test_acl_predicate.py` (15 tests) |
| ACL re-checked after assembly (`postfilter`) | implemented | no | `test_postfilter_drops_what_the_first_check_would_have_refused` |
| Inter-tenant isolation, incl. 404-not-403 | implemented | no | `test_inter_tenant.py` (8), `test_404_not_403.py` (8) |
| Break-glass: TTL cap, named documents, expiry, revocation | implemented | no | `test_breakglass.py` (17 tests, mutation-verified) |
| Identity spoofing refused outside the trusted CIDR | implemented | no | `test_identity_spoofing.py` (12 tests) |
| **Edge → API identity contract** | **specified — BROKEN** | no | `identity.py:112-119` requires `Remote-Tenant`; `identity.caddy:101,121` never sends it. **Every authenticated request is refused.** See [`architecture/06-interservice-rules.md`](architecture/06-interservice-rules.md) |
| Per-period quotas (documents/day, pages/day, tokens, cost) | **specified** | no | predicate tested, but `jobs/router.py:74,156` pass `used=0` and no counter exists — **never trips** |
| Per-file caps (size, pages, run duration) | implemented | no | `test_upload_caps.py`, `test_quotas_backpressure.py` |
| Back-pressure above the queue threshold, `429` + `Retry-After` | implemented | no | `test_queue_at_threshold_is_refused_with_retry_after`; header set at `factory.py:62` |
| ACL version registry: a forwarded claim cannot raise it | implemented | no | `test_acl_version_trust.py` |
| ACL freeze / access-block actually set on a document | **specified** | no | the predicate honours them (`acl.py:79,82`) but `access_blocked_for` has **no caller** — art. 18 restriction is ineffective |

## Privacy (P0)

| Capability | State | Deployed | Evidence |
|---|---|---|---|
| Log allowlist then redaction; no content field emitted | implemented | no | `test_log_allowlist.py` (11 tests) |
| Retention table as data; no unlimited duration | implemented | no | `test_no_retention_duration_is_unlimited` |
| Erasure proof state machine (never "erased" without proof) | implemented | no | `test_privacy_erasure.py` (17 tests) |
| Erasure **execution** across the stores | **specified** | no | no `erasure/` step module deletes anything |
| Retention purge job | **specified** | no | the `retention_purge_runs` table exists; nothing writes it |
| Legal basis and purpose gate | **specified** | no | `assert_basis_present` has **no caller**; the live gate is `bool(legal_basis_ref)` from a client form field |
| Subject rights: access / portability / objection | **specified — DEFECTIVE** | no | an empty checklist makes `recompute` return `completed` at once, so the one-month deadline can never fire |
| GDPR dossier as requirements | implemented (as documents) | no | [`compliance/`](compliance/) `01`–`15`; a tick means the requirements document exists, never that the obligation is met |
| DPIA screening **completed** | **specified** | no | written, not completed — blocks the first real document |
| End-to-end erasure test in CI | **specified** | no | `scripts/erasure-e2e-test.sh` exists, is in no workflow, has never run |

## LLM and agents

| Capability | State | Deployed | Evidence |
|---|---|---|---|
| SSRF defence on tenant-supplied endpoints | implemented | no | `test_ssrf.py` (15 tests) |
| No silent provider / region / retention fallback | implemented | no | `test_no_provider_fallback.py` (13 tests) |
| Mode C (platform key) disabled by default | implemented | no | `test_platform_key_mode_is_refused_when_disabled` |
| Budget exhaustion stops the run | implemented | no | `test_an_exhausted_budget_stops_the_run`; `gateway.py:132` |
| Per-tenant provider key encryption | **specified** | no | `keys.py` absent |
| Decision Maker: deterministic, cannot drop a mandatory review | implemented | no | `decision.py:148` `plan_dropped_mandatory_review` |
| `agent.runs` contract refuses content fields before pydantic | implemented | no | `test_runs.py` (65 tests) |
| Consumer: `run_id` idempotency, retry classification, budget narrowing | implemented | no | `test_consumer.py` (91), `test_ports.py` (20) |
| A requeued run actually re-executes | **specified — BROKEN** | no | `finish(FAILED)` precedes the requeue, so `claim()` refuses the redelivery; `AGENT_MAX_ATTEMPTS` buys nothing |
| Structurer agent, lexicons, templates | implemented | no | `agents/structurer/tests/` |
| Analyzer / Auditor / Editor / Verifier / Retriever | **specified** | no | not implemented at audit time |
| Tool Broker (schema + allowlist + timeout + audit) | **specified** | no | does not exist; the only bound on tool use is `AGENT_MAX_TOOL_CALLS` |

## Retrieval (P2)

| Capability | State | Deployed | Evidence |
|---|---|---|---|
| Chunking: tables and paragraphs stay whole | implemented | no | `rag/tests/test_chunking.py` |
| Tenant and ACL filter applied **inside** the search | implemented | no | `test_the_filter_goes_inside_the_search` |
| Post-retrieval ACL re-check | implemented | no | `retrieval.py:96` `postcheck_dropped` |
| Relevance threshold ⇒ "insufficient evidence", not a guess | implemented | no | `test_everything_below_the_threshold_returns_an_empty_list` |
| Evidence Pack size bound | implemented | no | `rag/tests/test_budget.py` — note the bound is in tokens, not characters |
| Qdrant store, upsert, real point deletion, control search | **specified** | no | no live store; vector erasure unproven |

## Review and export

| Capability | State | Deployed | Evidence |
|---|---|---|---|
| Event journal written before fan-out | implemented | no | `test_journal_is_written_before_fanout_and_survives_fanout_failure` |
| Monotonic sequence, resume the gap | implemented | no | `test_resume_returns_only_the_gap` |
| Events carry no document text, prompt or response | implemented | no | `test_an_event_cannot_carry_content` |
| `approve` re-authorized at approval time | implemented | no | `test_approve_requires_the_reviewer_role`; `ws_router.py:102` |
| `approve` is idempotent (a retry cannot approve twice) | **specified — DEFECTIVE** | no | no `command_id` or idempotency key anywhere in `realtime/` |
| Export renderers: JSON, CSV, DOCX, PDF (Latin) | implemented | no | `export/` (156 tests) |
| Export manifest with artifact hashes and citations | implemented | no | `export/tests/` |
| Arabic PDF (bidi + shaping + font embedding) | **specified** | no | raises `export_renderer_unavailable`; DOCX carries Arabic correctly |
| Export ACL pre-check and post-check; frozen ⇒ refused | implemented | no | `export/tests/` |

## Contracts, platform, operations

| Capability | State | Deployed | Evidence |
|---|---|---|---|
| OpenAPI and JSON Schemas as the written source of truth | implemented | no | `packages/contracts/` (351 tests) |
| TypeScript generation consumed by the web plane | implemented | no | `apps/web/lib/contracts.ts:17`, `packages/ui/src/contracts.ts:10` |
| Python generation and drift proof | **specified — BROKEN** | no | 4 of 7 generators fail; **no Python service imports `docagent_contracts`**, so schema and code diverge freely |
| Structured logs with `correlation_id` / `run_id` | implemented | no | `core/logging/` |
| OpenTelemetry tracing, span allowlist, span leak test | **specified** | no | `tracing/` absent |
| `/healthz` and `/readyz` | **specified** | no | routes written; probes never wired (`factory.py:87`) |
| Container hardening (non-root, `cap_drop`, no socket, PID limits) | implemented (as config) | no | `compose.yaml:20-33`; asserted by `scripts/ci-verify-hardening.sh` |
| Only `edge-auth` publishes a port | implemented (as config) | no | `compose.yaml:58-68` is the sole `ports:` block |
| Caddy `rate_limit` module present in the image | **specified** | no | `xcaddy` stage added 2026-12-03; two pins remain zero placeholders, so the build fails until they are resolved |
| Capacity: peak RSS, pages per minute, P50/P95/P99 | **specified** | no | both probe records are `unmeasured`, taken on 20 vCPU / 15665 MiB — not the 4 vCPU / 8192 MiB profile |
| Backups with a tested restore | **specified** | no | no restore drill has run |
| CI pipeline | implemented (as files) | no | four workflows written; never run; `pins-resolved` fails by design |

---

## How to change a row

1. **specified → implemented**: name the test. No test, no move. A README checkbox is not evidence.
2. **implemented → deployed**: name the host, the verifier and the date. "It worked locally" is not
   deployed.
3. A capability whose predicate is tested but whose **wiring is absent** stays `specified`, and
   Evidence says so. Several rows above are exactly that, and it is the dominant failure mode in
   this repository: the decision is tested in isolation while nothing calls it. Reading only the
   test count would hide every one of them.

## Related

- [`README.md`](README.md) · [`glossary.md`](glossary.md) · [`spec-index.md`](spec-index.md)
- [`architecture/`](architecture/) — the as-built picture and the verified divergences
- [`compliance/`](compliance/) — GDPR requirements, never a compliance claim
- [`runbooks/`](runbooks/) — operator procedures
