# Security policy

## Reporting a vulnerability

**Do not open a public issue.** Use GitHub's private vulnerability reporting
(repository → *Security* → *Advisories* → *Report a vulnerability*). It creates
a private thread visible only to the maintainers.

Include: affected deployment unit (`edge-auth`, `web`, `api`, `worker-ocr`,
`worker-agent`, a data service), the version or image digest, what an attacker
gains, and the minimal reproduction.

**Never include real personal data, a real document, a real token, a cookie or
an API key in a report.** Describe the shape of the value, not the value. A
report containing a live credential is itself an incident.

## Scope we care most about

- Cross-tenant access: reading, retrieving, exporting or approving another tenant's data.
- Identity-header spoofing at the edge (`Remote-*`, `X-Forwarded-User`) bypassing forward-auth.
- Prompt injection through document content or a RAG passage that reaches a tool.
- Personal data in a log, a trace, a metric label or an error message.
- Erasure that reports success without proof.
- Anything that escapes a worker's isolation (capability, host mount, Docker socket, egress).

## Response

Acknowledgement, an impact assessment, a fix or mitigation, then a coordinated
disclosure. A confirmed personal-data breach additionally follows the
notification procedure in `docs/compliance/`.
