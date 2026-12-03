# 12 - Activate or deactivate an LLM / embedding provider for a tenant
Status: untested
Severity: SEV3

> Deployment unit: api (registry), worker-agent (caller)
> Spec sections: 08A, 13
> Phase: P1

**State: written, never executed.** No provider has been registered for any tenant. Every field
name below comes from the `docagent.provider-registry.v1` snapshot that
`scripts/provider-registry-verify.sh` validates; no activation has been performed.

Not an incident runbook. This is a **change with a privacy consequence**: activation is the moment
a tenant decides that their documents may leave this platform for a named processor, in a named
region, under a named retention policy. The operator executes and records that decision; the
operator does not make it.

## Symptoms

Use this when: a `tenant_admin` asks to enable a provider or model; a provider must be deactivated;
a `verification_date` has gone stale (365 days by default) and the gate is failing; or a long
outage in [`07-llm-provider-outage.md`](07-llm-provider-outage.md) has led the tenant to choose a
different provider.

## Impact

Activation changes where personal data goes. Deactivation stops future calls and nothing else.

| Mode | Who holds the key | What activation requires |
| --- | --- | --- |
| A | the tenant | their own key, by reference; the operator never sees a value |
| B | the tenant, self-hosted / own endpoint | HTTPS endpoint that survives the SSRF gate below |
| C | the platform | a DPA, `sub_processor: true`, and `platform_key_enabled: true` globally — a mode C provider enabled while that flag is false **fails the gate** |

Three consequences to state to the tenant before they decide:

- The provider becomes a **store** that must be erasable: `provider` is one of the fifteen stores
  in [`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md), and a provider whose deletion
  cannot be proven leaves every future erasure unprovable.
- There is **no silent fallback**. If the activated provider is down, runs fail; they do not route
  to another provider, another region or another retention policy.
- For documents classified **Sensitive**, local LLM and local embedding are the default; an
  external provider requires an explicit, logged `tenant_admin` decision plus human review. An
  unknown sensitivity is treated as Sensitive.

## Checks

Read-only and ordered. Nothing is activated before step 7.

1. **Read the required fields, so nothing is filled from memory.**
   ```
   scripts/provider-registry-verify.sh --list-fields
   scripts/provider-registry-verify.sh --help
   ```
2. **Verify the current registry state** and confirm the tenant's existing activations.
   ```
   scripts/provider-registry-verify.sh --from-db --json
   ```
3. **Validate the candidate snapshot offline, before it touches the database.** This is the path
   CI uses, and the right place to iterate.
   ```
   scripts/provider-registry-verify.sh --registry /path/to/candidate.json --json
   ```
   Every finding **fails** — there are no warnings. The gates are `metadata`, `region`,
   `retention`, `legal basis`, `training use`, `activation`, `mode C`, `deactivation`, `fallback`,
   `endpoint SSRF`, `models`, `key material`, `staleness`.
4. **Check the endpoint against the SSRF rules.** `endpoint_url` is refused for: any scheme other
   than **https**; credentials embedded in the URL; a **private, loopback, link-local, CGNAT,
   reserved or multicast** address; a **cloud metadata host**; a `.internal`, `.local` or `.svc`
   suffix; and an **IP literal without a recorded `platform_admin` approval** in
   `endpoint_approved_by`. In doubt, refuse. Note what the gate does *not* do: it contacts no
   endpoint and resolves no hostname — **runtime DNS re-resolution and address pinning belong to
   the gateway**, and redirects are re-resolved there. A static check passing is not a promise the
   runtime target is safe.
5. **Check the privacy record is complete, because each missing field fails closed.**
   `region` (documented *and* verified), `retention_period` **and** `retention_source`,
   `legal_basis`, `transfer_mechanism`, `dpa_reference`, `sub_processor`, and `training_use` which
   must be exactly `none` or `opt-out-confirmed`. No legal basis means the corpus stays blocked.
6. **Check the key material is a NAME, never a value.** `key_ref` must be an
   `UPPER_SNAKE_CASE` secret name. The gate fails on **any secret-shaped string anywhere in the
   snapshot**, reports it by JSON path and field name, and **never prints the value**. Do the same
   in your ticket: refer to `TENANT_PROVIDER_KEY_REF`, never to what it contains.
7. **Check the compliance prerequisites exist** in [`../compliance/`](../compliance/): the
   sub-processor entry with region and transfer analysis, the legal-basis register row, the
   retention row, the erasure row, and the DPIA screening updated. A new transfer without those
   four is not ready to activate, whatever the tenant wants.

## Actions

Smallest reversible step first.

1. **Show the tenant the activation text and keep the hash, not the consent.** The
   `tenant_admin` must see, in the activation screen, the provider, the region, the retention
   period, whether the data is used for training, and the transfer mechanism. Record
   `warning_text_sha256` — the SHA-256 of the **exact text displayed**. The hash is what proves
   later which wording they agreed to; storing the text version alongside it is why the hash is
   enough. Expected observation: the `activation` gate passes with a 64-hex hash present.
2. **Record the activation with its full provenance.** One entry per tenant:
   ```
   {"tenant_id":"...","activated_by_role":"tenant_admin",
    "activated_at":"<ISO-8601>","warning_text_sha256":"<64 hex>",
    "activation_record_id":"...","revoked_at":null}
   ```
   `activated_by_role` must be **`tenant_admin`**. Any other role fails the `activation` gate —
   including `platform_admin`, deliberately: the operator cannot consent on the tenant's behalf.
3. **Re-verify from the database after writing.** Expected observation: exit 0, every gate pass.
   ```
   scripts/provider-registry-verify.sh --from-db --json
   ```
4. **Leave `fallback_to` null.** It may only be set together with a
   `fallback_authorization_record`, and that record is a tenant decision with the same warning
   text and the same hash. There is **no silent fallback across provider, region or retention
   policy** — the gate enforces that, and this step is where people try to work around it.
5. **Confirm egress is scoped to exactly this endpoint.** `worker-agent`'s outbound network is
   closed by default; activation adds one destination. Expected observation: a call to any other
   host fails.
6. **Test with synthetic content only.** Never a real tenant document for a first call. Expected
   observation: a run completes, and its LLM span carries identifiers, model, token count,
   duration, cost and error code — **and nothing else**.
7. **Deactivation** — set `revoked_at` on the activation and `enabled: false` on the provider.
   Both, in the same change: a **disabled provider that still carries a live activation fails the
   `deactivation` gate**, which is the gate catching a half-finished deactivation. Expected
   observation: the gate passes and no further calls appear in the spans.
8. **Re-verification when `staleness` fires.** Re-confirm region, retention, training use and DPA
   from the provider's current terms, then update `verification_date` and `verification_source`.
   Do not bump the date without re-reading the terms — that converts the gate into decoration.

## Rollback

| Action | How to undo |
| --- | --- |
| 1-3 — activation recorded, no call made yet | Set `revoked_at` and `enabled: false`. Fully reversible: nothing has left. |
| 5 — egress opened | Remove the destination; `worker-agent` returns to closed-by-default. |
| 6 — synthetic test call | Nothing to undo; synthetic content only, which is why step 6 says so. |
| 7 — deactivation | Re-activate through steps 1-3, with a **new** warning text, hash and record. A revoked activation is never silently reinstated. |
| 8 — verification date updated | Revert the record; the `staleness` gate fails again, correctly. |

**Point of no return: the first call carrying real tenant content.** After it, the data is held by
a new processor in a named region under its own retention policy. `revoked_at` is forward-looking
only — it does not recall what was sent. From that moment the provider is in scope for every
erasure request and for every breach assessment, and erasure depends on the provider's own
deletion procedure.

Secondary and easy to miss: **activating a provider in a new region creates a transfer** that must
already appear in the sub-processor list, the transfer analysis and the DPIA screening. Doing it in
the wrong order means the first call is also a compliance defect, and there is no rollback for
"the tenants were not informed before the change".

## Escalation

| Trigger | Call | Hand over |
| --- | --- | --- |
| The tenant asks to activate for **Sensitive** documents | DPO, before activation | sensitivity classification, art.9/10 condition, the human-review step that stays mandatory |
| `endpoint SSRF` fails on an address the tenant insists is correct | platform owner + security | the gate finding; an IP literal needs a recorded `platform_admin` approval, or it is refused |
| No DPA, no documented region, or no provable erasure | DPO — **do not activate** | fail closed; the feature stays off |
| A request to activate on behalf of the tenant | refuse; escalate to the `tenant_admin` | only `tenant_admin` may activate |
| `key material` gate reports a secret-shaped string | security, SEV1 | the **JSON path and field name** from the gate output — never the value; then [`13-key-rotation.md`](13-key-rotation.md) |
| Mode C requested while `platform_key_enabled` is false | platform owner | the flag is global and is a platform decision with its own DPA |
| Activation requested to relieve an outage | `tenant_admin` decision required | [`07-llm-provider-outage.md`](07-llm-provider-outage.md); an outage is not a basis |

Order of escalation: [`00-escalation-and-oncall.md`](00-escalation-and-oncall.md).

## Evidence to keep

- `activation_record_id`, `tenant_id`, `activated_by_role`, `activated_at`, and
  `warning_text_sha256` — plus the **stored version of the displayed text** the hash corresponds
  to, held in [`../compliance/`](../compliance/), not in a ticket.
- Provider id, mode, region, retention period and its source, legal basis, transfer mechanism,
  DPA reference, `sub_processor`, `training_use`.
- `verification_date` and `verification_source`, and who verified them.
- `scripts/provider-registry-verify.sh --json` output before and after, with every gate pass.
- The model list activated: model id, version, capabilities, context length, prices, and
  `dimension` for an embedding model (an embedding model without a dimension fails the gate).
- For deactivation: `revoked_at`, who requested it, and the confirmation that no further calls
  appear.
- The sub-processor list entry, the transfer analysis and the DPIA screening update.

Retention: for the life of the activation plus the tenant's contractual retention; the activation
record is evidence of consent and is not deleted when the provider is revoked. **Identifiers,
hashes and field names only** — never a key value, never a prompt, never a document.
