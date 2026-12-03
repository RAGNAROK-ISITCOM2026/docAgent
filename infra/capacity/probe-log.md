# infra/capacity/probe-log.md — capacity probe evidence (append-only)

Written by `scripts/vps-capacity-probe.sh`, one record per run, oldest first. **Never edit,
reorder or delete a record.** This is the measurement history from which the limits in
[`budget.md`](./budget.md) are re-derived (section 4), and the deploy runbook keeps the
before/after pair as release evidence.

A run that could not sample the stack is recorded as `unmeasured` and carries no per-unit
numbers. A missing number here means nothing was measured; it never means zero.

A record whose `host` line does not match the contract profile (4 vCPU / 8192 MiB) was taken
on a development machine. It is evidence that the probe ran, **never** a capacity baseline,
and the limits in `budget.md` are re-derived only from records taken on the target VPS. Such
records are kept rather than deleted: this log is append-only, and removing an inconvenient
measurement is how an evidence trail stops being evidence.

Records carry unit names, byte counts, percentages and filesystem paths only: no document
content, no tenant filename, no environment value.

## 2026-12-02T21:39:11Z — unmeasured

- commit: `926cca4`
- sampling: 3 sample(s) at 2s
- host: 20 vCPU / 15665 MiB total, load 2.47 1.76 1.37 (contract profile 4 vCPU / 8192 MiB)
- free system RAM: 5198 MiB (floor 1024 MiB, read from infra/capacity/budget.md)
- units sampled: 0 — no running container carries label com.docker.compose.project=docagent
- filesystem: /home/abdelkarim/Desktop/docAgent=48% used, 250841 MiB avail
- filesystem: /var/lib/docker=48% used, 250841 MiB avail
- failing checks: 0
- raw: -

## 2026-12-02T21:43:24Z — unmeasured

- commit: `926cca4`
- sampling: 3 sample(s) at 2s
- host: 20 vCPU / 15665 MiB total, load 0.97 1.44 1.33 (contract profile 4 vCPU / 8192 MiB)
- free system RAM: 5616 MiB (floor 1024 MiB, read from infra/capacity/budget.md)
- units sampled: 0 — no running container carries label com.docker.compose.project=docagent
- filesystem: /home/abdelkarim/Desktop/docAgent=48% used, 250838 MiB avail
- filesystem: /var/lib/docker=48% used, 250838 MiB avail
- failing checks: 0
- raw: -

## 2026-12-03T21:16:23Z — unmeasured

- commit: `e6a6203`
- sampling: 3 sample(s) at 2s
- host: 20 vCPU / 15665 MiB total, load 1.96 1.64 1.55 (contract profile 4 vCPU / 8192 MiB)
- free system RAM: 5233 MiB (floor 1024 MiB, read from infra/capacity/budget.md)
- units sampled: 0 — no running container carries label com.docker.compose.project=docagent
- filesystem: /home/abdelkarim/Desktop/docAgent=50% used, 243632 MiB avail
- filesystem: /var/lib/docker=50% used, 243632 MiB avail
- failing checks: 0
- raw: -

