# Session revocation — the departure runbook

> Deployment unit: edge-auth
> Status: **specified**, never executed — this procedure has not been rehearsed
> Touches: `tinyauth/users.yml` (operator-held), the `tinyauth-db` volume

## Why two steps, not one

Disabling an account does **not** invalidate a session that has already been issued. The
session cookie is self-contained from the browser's point of view; until the store is
cleared or the signing key rotated, a logged-in browser keeps working. Treating "I set
enabled: false" as revocation is the single most common offboarding failure.

So: **disable, then kill, then verify.** The verification step is not optional — without
it there is no proof, and this project does not report "revoked" without proof.

## Runbook — single user departing

1. **Disable the account.** Set `enabled: false` in the operator-held account source and
   reload Tinyauth. Record the time.
2. **Remove group membership.** Clear `groups` and `tenants` on the account. If step 4
   ever has to be skipped, this limits what a surviving session can reach — the API's ACL
   re-check happens per request and will now deny.
3. **Kill the stored sessions for that account.** Delete the account's session rows from
   the Tinyauth store on the `tinyauth-db` volume.
   - TODO(verify): record the exact command or admin endpoint for the pinned Tinyauth
     version. If the pinned version offers no per-account session deletion, the only
     available action is step 5 (rotate the signing key, logging everyone out), and that
     limitation must be recorded here rather than worked around.
4. **Verify.** From a browser that was logged in as that account, request `/` and confirm
   a `302` to `/auth/login`. Then request `/api/v1/` and confirm a `401`. Record both
   observed statuses and the time.
5. **Escalation — rotate `TINYAUTH_SESSION_SECRET`.** Invalidates **every** session on the
   platform. Reserved for a suspected session-theft incident or when step 3 is impossible.
   Everyone re-authenticates; announce it.
6. **Close the loop.** Confirm the API also denies: `Remote-Groups` is now empty, so every
   ACL check fails. Record it — the edge and the API must agree.

## Runbook — credential or session compromise

Order changes: **rotate first, investigate second.**

1. Rotate `TINYAUTH_SESSION_SECRET` immediately (step 5 above). Every session dies.
2. Disable the affected account(s).
3. Force TOTP re-enrolment — a leaked recovery code is a leaked second factor.
4. Review access logs for the window, using `correlation_id` and `client_net`. Remember
   the access log carries **no** user identifier, so attribution runs through the API's
   audit journal, not through the edge log. That is by design.
5. If document content may have been read, this is a potential personal-data breach:
   trigger the DPIA/breach procedure in `docs/`. Do not close the incident at the edge.

## Erasure, not just revocation

Revocation ends access. **Erasure** removes the data, and the two are different requests:

- A Tinyauth account holds a display name, an email address and session records — all
  personal data. All of it appears in the retention and erasure tables.
- Deleting an account must delete the account row, its sessions, and its TOTP secret.
- The `Remote-User` identifier persists in the API's audit journal by design: an audit
  trail that can be erased by its subject is not an audit trail. The legal basis and
  retention period for that are documented with the API, not here.
- The erasure register is kept separately and replayed against any backup before that
  backup returns to service — including the `tinyauth-db` backup. A restored backup that
  resurrects a deleted account is an erasure failure, and it must be caught by replay, not
  by a user noticing.
- **Never report "erased" without proof.** If the session store deletion fails, the
  request stays open and access stays blocked.

## Periodic access review

Quarterly, and on every team change:

- Export accounts, groups, tenants and last-login.
- Remove anyone who no longer needs access; remove groups nobody uses.
- Flag any account holding both `editor` and `reviewer` — that combination defeats the
  separation of duties the review step exists to provide.
- Flag any `platform_admin` that also holds a content role.
- Confirm every account in an MFA-required group is actually enrolled.
- Record who reviewed, when, and what changed.

## Definition of Done for this runbook

- [ ] Steps 1–4 scripted, so an offboarding cannot be half-done under time pressure.
- [ ] Rehearsed end to end against a test account, with the observed statuses recorded.
- [ ] The exact session-deletion command for the pinned Tinyauth version filled in above.
- [ ] Erasure test: no trace of the test account in Tinyauth, the session store, or any
      active store — and the erasure register replayed against the latest backup.

_None of these boxes is ticked. This runbook is written and unrehearsed._
