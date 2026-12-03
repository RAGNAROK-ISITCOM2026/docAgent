# 09 - Personal data found in logs, traces or metrics
Status: untested
Severity: SEV1

> Deployment unit: observability (alloy), plus the unit that emitted
> Spec sections: 10, 08A
> Phase: P0

**State: written, never executed.** `scripts/log-leak-test.sh` has never been run and the Alloy
allowlist has never dropped a real field. This procedure is unproven.

The prohibition this runbook defends: **never log API keys, cookies, document content or
excerpts, prompts, LLM responses, user questions, filenames, or emails. Not disableable in
production** — no debug flag, no environment override, no "temporary" switch. So a hit here is
never a tuning task. It is a defect in an emitter plus a gap in the collector allowlist, and until
both are fixed the leak is ongoing.

**Order: preserve, scope, contain, fix, re-test.** And one rule above all the others, stated here
because this is the runbook where it is most tempting to break it: **never copy the leaked value
anywhere.** Not into the ticket, not into chat, not into the post-mortem, not into a screenshot.
Logs typically retain 30 days; a ticket system retains for years and is readable by more people.
Pasting the value turns a 30-day leak into a permanent one and creates a second incident that you
caused.

## Symptoms

- `scripts/log-leak-test.sh` fails in CI — this is a **release gate**, and there is no `--skip`,
  no `--allow`, no `--soft-fail` and no environment variable that relaxes it.
- An operator notices content, a filename, an email, a prompt or an LLM response in a log line, a
  span attribute or a metric label.
- A high-cardinality metric label appears — a filename or a document title used as a label is both
  a leak and a cost problem.
- A stack trace carrying a request body or a query-parameter value.
- A secret value in a build or deploy log — then also
  [`13-key-rotation.md`](13-key-rotation.md), and rotate.

## Impact

Telemetry is the easiest place for document content to escape, and it is the place most likely to
be **shipped off-VPS**. The sinks `scripts/log-leak-test.sh` scans are the sinks that matter:
container logs per unit, Loki (`OBS_EXTERNAL_LOKI_ENDPOINT`), the Prometheus label space, and
Tempo if enabled.

| Where it landed | Consequence |
| --- | --- |
| Container logs on the VPS | 30-day telemetry retention; contained, still a breach |
| Loki / Prometheus **on-VPS** | same, plus queryable by anyone with dashboard access |
| An **external** Grafana/Loki stack | the data has crossed to a sub-processor in a documented region — a transfer, and a breach with a wider scope |
| Metric labels | hardest to purge, and cardinality makes it visible in every dashboard |
| A ticket or a chat you pasted it into | the longest-retained copy, and the one nobody will remember to purge |

Per the erasure register, `logs-traces` is a store whose erasure action is **"nothing to erase; a
hit is an incident, not a cleanup task"**. Telemetry must never have contained content in the
first place. That is why this is SEV1 rather than a hygiene task.

## Checks

Read-only and ordered. **Report what class of data leaked and where — never the value.**

1. **Classify without quoting.** Determine the class: content/excerpt, filename, email, prompt,
   LLM response, user question, cookie, API key, or a cookie/token. Record the **class**, the
   **field or label name**, the **unit** that emitted it, and the **time window**. That is a
   complete finding.
2. **Enumerate what the gate knows, read-only.** These modes assert nothing and emit no gate
   result:
   ```
   scripts/log-leak-test.sh --list-canaries
   scripts/log-leak-test.sh --list-sinks
   scripts/log-leak-test.sh --list-stages
   scripts/log-leak-test.sh --help
   ```
   `--list-sinks` prints the scanned sinks **and the allowed sinks** — the second list is what
   tells you whether the data left the VPS.
3. **Scope by counting matches, not by reading them.** Count affected log lines, spans and label
   values per sink and per unit over the window. Counts and identifiers are the scope report.
4. **Establish whether it shipped off-VPS.** If an external Loki or Prometheus remote-write
   endpoint is configured (`OBS_EXTERNAL_LOKI_ENDPOINT`,
   `OBS_EXTERNAL_PROM_REMOTE_WRITE_URL`), assume it shipped and treat the external stack as in
   scope. Purging locally does not purge there.
5. **Find the emitter.** The allowlist is applied at the collector, so a leak means two things
   went wrong: a service emitted a field it must not, **and** the allowlist let it through. Both
   are defects; fixing only the collector leaves the value in the container's stdout.
6. **Check whether pseudonymisation is in place.** User identifiers are pseudonymised **at the
   emission point**, not at the collector. A real `user_id` or an email in a log line means that
   step was bypassed.
7. **Prove the detector works before you trust a clean scan.** A gate that has never gone red is
   unproven:
   ```
   scripts/log-leak-test.sh --self-test --json
   ```
   This plants every canary class in every stage and asserts the matcher **goes red**. Use it on a
   non-production target.

## Actions

Smallest reversible step first.

1. **Preserve the evidence of scope before purging.** Record per sink and per unit: the match
   **count**, the field/label **name**, the canary class or data class, the first and last
   timestamp, and the `correlation_id` range. Store that in the incident record. **Do not export
   the matching lines.** Once you purge, these counts are the only proof of scope you will have.
2. **Stop the bleeding at the collector first** — it is the fastest reversible control. Alloy drops
   every field not on the allowlist; add an explicit drop/redaction rule for the offending field
   so nothing further ships. Expected observation: new lines arriving at the sink no longer carry
   the field.
3. **Fix the emitter in a tracked change.** Remove the field at source; use `document_id` and
   `version_id` instead of a filename; pseudonymise the user identifier at emission. A verbose
   mode may add timing and identifiers, **never content**. Deploy through
   [`01-deploy-and-rollback.md`](01-deploy-and-rollback.md).
4. **Add the field to the allowlist process, not around it.** A new permitted field is added by
   editing the allowlist in a reviewed change; a service cannot opt a field in on its own. If the
   field is needed for debugging, the answer is an identifier, not the value.
5. **Purge the sinks, narrowest first, and only after step 1.** Container logs for the affected
   unit, then the Loki stream for the window, then the metric series. Expected observation: a
   re-scan over the window returns zero matches. Record what you purged and the window.
6. **If it shipped to an external stack, raise a deletion request with the sub-processor** and keep
   the proof. A vendor claim is not proof of erasure — the off-VPS gate requires **proven erasure**
   precisely for this moment. Until you hold the proof, the leak is not closed.
7. **Metric labels are the hard case.** A high-cardinality label often cannot be deleted
   selectively. Drop the series, and change the emitter to a low-cardinality identifier. Do not
   leave it in place because the dashboard is useful.
8. **Re-test, in the right order.** Prove the matcher is live, then prove the system is clean:
   ```
   scripts/log-leak-test.sh --self-test --json                       # the matcher goes red
   scripts/log-leak-test.sh --target <staging> --yes --json          # the gate goes green
   scripts/log-leak-test.sh --target <env> --window 24h --json       # plan mode, read-only
   ```
   Without `--yes` the script runs the read-only plan and exits 2 on a reachable target — that is
   the safe form during an incident. `--yes` **injects canaries**; against a production-looking
   target it additionally demands `--i-understand-production`. Do not inject canaries into
   production to prove a fix: prove it on staging.
9. **Never relax the gate to ship the fix.** There is no soft-fail. If the gate is wrong, fix the
   gate in a tracked change and say so.

## Rollback

| Action | How to undo |
| --- | --- |
| 2 — collector drop rule | Revert the Alloy config and restart the collector. Dropping a field is never harmful, so this rarely needs undoing |
| 3 — emitter fix | Roll back the digest set; the leak resumes, so only do this for an unrelated regression |
| 5 — sink purge | **Not reversible.** The lines are gone, which is the point — but so is anything you failed to count in step 1 |
| 7 — metric series dropped | Not reversible; the series restarts with the new label shape |

**Point of no return: purging a sink.** It destroys the evidence of scope, and it does **not**
undo the exposure — anything already shipped off-VPS, already queried by a dashboard user, or
already in a backup of the telemetry store remains. Count first, purge second.

Second point of no return: **pasting the value into a ticket, a chat, a post-mortem or a vendor
support case.** That copy will outlive every sink you just purged, and you cannot recall it. There
is no step in this runbook that requires the value.

## Escalation

| Trigger | Call | Hand over |
| --- | --- | --- |
| Any confirmed hit | security + DPO, **immediately, SEV1** | class of data, field/label name, sinks, counts, window — no values |
| The data shipped to an external Loki/Prometheus/Tempo | DPO, SEV1 | a transfer occurred; sub-processor, region, deletion request status |
| Personal data of identifiable subjects, at scale | DPO, SEV1 | [`11-data-breach-response.md`](11-data-breach-response.md); the 72-hour clock runs from awareness |
| An **API key, token or cookie** in a log | security, SEV1 | the variable **NAME** only, then rotate: [`13-key-rotation.md`](13-key-rotation.md) |
| A prompt or an LLM response on a span | security + DPO, SEV1 | LLM spans may carry identifiers, model, token count, duration, cost, error code — nothing else |
| Content found in a **queue** message instead | security + DPO, SEV1 | RabbitMQ carries references only: [`05-rabbitmq-dlq-triage.md`](05-rabbitmq-dlq-triage.md) |
| The leak also crossed tenants | security + DPO, SEV1 | [`08-suspected-cross-tenant-leak.md`](08-suspected-cross-tenant-leak.md) |
| `log-leak-test.sh` red in CI and someone proposes bypassing it | platform owner | there is no bypass; the release is blocked |

Order of escalation: [`00-escalation-and-oncall.md`](00-escalation-and-oncall.md).

## Evidence to keep

- Data **class** leaked, the field or metric label **name**, the emitting unit, and the time window
  in UTC.
- Match **counts** per sink, taken before the purge. These are the scope.
- Which sinks were in play, and whether any of them is off-VPS (from `--list-sinks`).
- `scripts/log-leak-test.sh --self-test --json` (matcher proven red) and the subsequent gate run
  green, with their timestamps.
- The emitter fix commit, the allowlist change, and the deployed digest set before and after.
- What was purged, from which sink, over which window, by which role.
- For an external stack: the deletion request, the sub-processor's response, and the **proof** of
  erasure — not the claim.
- The DPO's assessment and, if applicable, the notification decision and its reasoning.

Retention: with the breach register in [`../compliance/`](../compliance/); telemetry itself is
retained 30 days (audit and security log 12 months), so the incident record outlives the evidence
and must therefore be complete at the time of writing.

**Evidence carries identifiers, classes, names and counts only — never the leaked value, never an
excerpt, never a screenshot.** This is the runbook where that rule is most often broken, and
breaking it here is the second leak.
