# MFA requirements — scope, and the verification that has not happened yet

> Deployment unit: edge-auth
> Status: **specified and UNVERIFIED** — see the gate below
> Configured in: `tinyauth/config.yml`, `tinyauth/groups.yml`
> Variable: `TINYAUTH_MFA_REQUIRED_GROUPS`

## Scope

A second factor (TOTP) is **mandatory** for:

| Group | Why |
| --- | --- |
| `platform_admin` | Operates every unit, quota and upgrade on the host. A stolen password here is a stolen platform. |
| `tenant_admin` | Administers members, corpora, retention settings and RAG opt-in for a tenant. A stolen password here can silently widen an ACL or enable indexing of a corpus the tenant never consented to. |

Not required for `editor`, `reviewer`, `reader`, `auditor`. These roles are bounded by the
API's ACL and tenant filter and cannot change policy. Requiring TOTP for every reader on a
document platform drives people to shared accounts, which is a worse outcome than
single-factor on a scoped role. Revisit this if a tenant's own policy demands otherwise —
it is a per-deployment decision, recorded here.

`platform_admin` gets **no tenant content access** from this layer regardless of MFA. MFA
protects the session; content access remains a business decision made by the API,
tenant-authorized, time-boxed and logged.

## The gate — fail closed

**The admin surface stays closed until this is verified.** Required before
`platform_admin` or `tenant_admin` is usable:

- [ ] Pinned Tinyauth version recorded below (name + tag + `sha256:` digest).
- [ ] Confirmed that this version can **enforce** TOTP for a named group — not merely
      offer enrolment. "Supports MFA" in a changelog is not evidence.
- [ ] Confirmed that an account in a required group which has **not** enrolled cannot
      complete a login (`enforce_before_first_access` in `tinyauth/config.yml`).
- [ ] Confirmed that enrolment cannot be skipped or indefinitely postponed by the user.
- [ ] Evidence attached: the test performed, the date, and the observed result.

If any box cannot be ticked, the correct action is to leave the administrative roles
unprovisioned. Do **not** ship single-factor admin access with a note to fix it later: the
window in which that note is outstanding is exactly the window an attacker needs.

### Verification record

| Field | Value |
| --- | --- |
| Tinyauth image + digest | _not yet pinned_ |
| Enforcement verified | **no** |
| Verified by / date | — |
| Evidence | — |

_Nothing in this unit has been deployed or tested. This table is empty because the
verification has not been performed, not because it was skipped._

## Recovery

Recovery codes are generated at enrolment, stored in the secret store, and never in this
repository, a ticket, a chat message or a log line. A lost second factor is handled by an
administrator re-enrolling the account — which is a deprovision/reprovision, so
`session-revocation.md` applies: the old sessions must be killed, not left to expire.

An account-recovery path that bypasses the second factor is not a recovery path; it is the
second factor's bypass. There is none.

## Related

- [`session-revocation.md`](session-revocation.md) — the departure and re-enrolment runbook
- [`header-allowlist.md`](header-allowlist.md) — what group membership actually conveys
