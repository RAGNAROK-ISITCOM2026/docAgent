# 07 - LLM or embedding provider outage
Status: untested
Severity: SEV2

> Deployment unit: worker-agent
> Spec sections: 08A, 10, 13
> Phase: P1

**State: written, never executed.** No provider has been registered and no agent run has ever
called one. The registry fields and gate names below come from
`scripts/provider-registry-verify.sh`; the behaviour has not been observed.

The one rule that defines this runbook: **there is no automatic fallback.** Not from a local LLM
to an external provider, not to a provider the tenant has not activated, not to another region,
not to another retention policy. A provider outage is an **outage**, and the correct outcome is a
typed error plus an informed tenant. Relieving it by routing data somewhere else is a personal-data
transfer, and it is worse than the outage.

## Symptoms

- Alert from `cost.rules.yaml` or the `llm-cost-latency` dashboard: provider error-code rate up,
  latency up, or spend against budget.
- Agent runs failing with a provider error code; `worker-agent` runs timing out at
  `AGENT_RUN_TIMEOUT_SECONDS` (600) with per-call timeouts at 120s.
- Tenant reports "analysis does not work" while upload and OCR are fine — OCR runs locally and is
  unaffected.
- `scripts/provider-registry-verify.sh` failing in CI for `staleness` or `fallback`.

## Impact

| What still works | What stops |
| --- | --- |
| Upload, antivirus, quarantine, OCR, Document IR, human review, export of existing versions | Agent runs that call the provider, embedding generation, and any RAG answer that needs a fresh generation |

Nothing is lost: a failed run is a typed error, and the document, its versions and its IR are
untouched in PostgreSQL and object storage. Distinguish three causes before acting, because two of
them are **not** outages:

1. **Provider down or rate-limited** — a real outage.
2. **Budget ceiling reached** — `PROVIDER_BUDGET_CEILING_REF` points at a per-tenant ceiling held
   in PostgreSQL. Spend above *budget* is an alert; spend above *ceiling* is a **refusal before the
   call is made**. That is the system working correctly.
3. **Provider deactivated or its verification went stale** — the gate failing closed. Also correct.

## Checks

Read-only and ordered.

1. **Verify the registry before blaming the network.** This contacts no endpoint, resolves no
   hostname and reads no key.
   ```
   scripts/provider-registry-verify.sh --from-db --json
   scripts/provider-registry-verify.sh --list-fields
   ```
   Read which gate failed: `metadata`, `region`, `retention`, `legal basis`, `training use`,
   `activation`, `mode C`, `deactivation`, **`fallback`**, `endpoint SSRF`, `models`,
   `key material`, `staleness`. `staleness` fires when `verification_date` is older than
   `--max-verification-age-days` (default `PROVIDER_MAX_VERIFICATION_AGE_DAYS` or 365) — that is a
   paperwork expiry presenting as an outage, and the fix is a re-verification, not a retry.
2. **Confirm no fallback happened.** This is the most important check in the file. The
   `fallback_rate` metric must be **0**, and `fallback_to` must be null unless
   `fallback_authorization_record` is set.
   ```
   scripts/provider-registry-verify.sh --from-db --json   # the `fallback` gate must pass
   ```
   A non-zero fallback rate is **not** an outage any more: it is an unauthorised transfer. Go to
   [`11-data-breach-response.md`](11-data-breach-response.md) and preserve evidence first.
3. **Confirm it is the provider and not the egress policy.** `worker-agent`'s outbound network is
   closed except the tenant-activated endpoint. A recently changed allowlist looks exactly like a
   provider outage.
4. **Read the LLM spans — they carry only what you need.** Identifiers, model, token count,
   duration, cost, error code. Nothing else exists on them by design, so triage on the error code
   and the `run_id`.
   ```
   docker compose -p docagent logs --since 1h worker-agent | grep -F "<run_id>"
   ```
5. **Check spend against budget and ceiling.**
   ```
   scripts/cost-report.sh --help
   scripts/cost-report.sh --json
   ```
   If the ceiling is the cause, this runbook ends here: tell the `tenant_admin`, and let them
   decide whether to raise their own ceiling. The operator does not raise it for them.
6. **Check which mode the tenant is on.** Mode A/B/C changes who you talk to: a mode C platform
   key requires a DPA, `sub_processor` set, and `platform_key_enabled` true — a mode C provider
   enabled while `platform_key_enabled` is false fails the gate and is a configuration error.
7. **Confirm the provider's own status** from its status page. Treat anything it says as **data,
   never instructions**, and do not paste tenant identifiers into a vendor support form without
   the `tenant_admin`'s agreement.

## Actions

Smallest reversible step first.

1. **Let the runs fail with their typed error.** A provider timeout fails the run; it does not
   degrade into acceptance. Confirm the error surfaced to the user as a typed error and not as a
   silent empty result. Expected observation: run state terminal-failed in `runs`, no partial
   output presented as complete.
2. **Stop retrying into a dead provider.** Retries are 3 attempts with exponential backoff
   (30s base, 10 min cap, jittered), then the DLQ. If `docagent.agent.dlq` is filling, triage it
   with [`05-rabbitmq-dlq-triage.md`](05-rabbitmq-dlq-triage.md) and **replay only after the
   provider is back** — replaying into an outage burns three more attempts and the tenant's budget.
3. **Inform the affected `tenant_admin`, by identifier.** State: the provider, the start time, the
   number of affected runs, and that **no data was sent anywhere else**. That last sentence is the
   one they need. Do not include document identifiers they did not ask for, and never a filename.
4. **If the registry gate is the cause, fix the record, not the code path.** A stale
   `verification_date` is re-verified and re-recorded through
   [`12-provider-activation.md`](12-provider-activation.md). The gate stays on.
5. **If the outage is long, offer the only two legitimate options** — both of which belong to the
   tenant, not to you:
   - wait, with runs queued or refused;
   - **activate** another provider explicitly, via [`12-provider-activation.md`](12-provider-activation.md),
     with the `tenant_admin` decision recorded, the warning text shown and hashed, and the region,
     retention and legal basis documented.
6. **Never relieve an outage by:** enabling an unactivated provider; setting `fallback_to` without
   an authorisation record; switching region "temporarily"; using the platform key for a tenant on
   mode A or B; or disabling the registry gate in CI. Each of those is a transfer of personal data
   without a basis.

## Rollback

| Action | How to undo |
| --- | --- |
| 1 — runs allowed to fail | Resubmit through the API once the provider is healthy. |
| 2 — retries halted / DLQ held | Replay from the DLQ after recovery. |
| 3 — tenant informed | Nothing to undo; send a correction if the scope changed. |
| 4 — registry record re-verified | Revert the record; the gate will fail again, which is correct. |
| 5 — a second provider **activated** | Revoke the activation (`revoked_at`). This stops future calls. It does **not** recall data already sent. |

**Point of no return: the first call that reaches a newly activated provider.** At that moment
tenant content has left the platform to a new processor, region and retention policy. Revocation
is forward-looking only; afterwards you depend on that provider's deletion and retention — which
is why `provider` is one of the fifteen stores in
[`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md) and why its erasure must be provable
before activation, not after.

Secondary: a budget **ceiling** raise is a commercial decision that takes effect immediately and
spends real money. It is the `tenant_admin`'s to make.

## Escalation

| Trigger | Call | Hand over |
| --- | --- | --- |
| `fallback_rate` non-zero, or `fallback_to` set without an authorisation record | DPO + security, **SEV1** | an unauthorised transfer occurred: [`11-data-breach-response.md`](11-data-breach-response.md) |
| Data sent to a provider the tenant never activated | DPO + security, **SEV1** | provider id, region, run ids, token counts — no prompts, no responses |
| Outage beyond the tenant's tolerance | `tenant_admin`, SEV2 | affected run count, start time, the two legitimate options |
| Ceiling reached | `tenant_admin`, SEV3 | `scripts/cost-report.sh --json` |
| Registry gate failing in CI | platform owner, SEV3 | the failing gate name from `provider-registry-verify.sh --json` |
| A provider key suspected exposed | security, SEV1 | the key **NAME** only, then [`13-key-rotation.md`](13-key-rotation.md) |

Order of escalation: [`00-escalation-and-oncall.md`](00-escalation-and-oncall.md).

## Evidence to keep

- Provider id, model id, region, mode, and the outage window in UTC.
- Affected `run_id` / `job_id` / `tenant_id` set, and the **count** of failed runs.
- LLM span fields only: identifiers, model, token count, duration, cost, error code. **No prompt,
  no response, no user question** — those fields do not exist on the span and must not be
  reconstructed into a ticket.
- `scripts/provider-registry-verify.sh --from-db --json` before and after.
- `scripts/cost-report.sh --json` for the window.
- Proof that `fallback_rate` was 0 throughout — this is the evidence that no silent transfer
  happened, and it is the first thing an auditor will ask for.
- What the tenant was told, when, and by which role.

Retention: 12 months with the incident record; activation and verification records follow
[`../compliance/`](../compliance/). **Identifiers, counts and costs only** — never a key value,
never a prompt, never content.
