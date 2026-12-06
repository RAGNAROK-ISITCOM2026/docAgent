# Exception: `gcp-service-account` secret finding in the anthropic SDK

| Field | Value |
| --- | --- |
| Finding | Trivy secret rule `gcp-service-account`, severity CRITICAL |
| Affected unit | `worker-agent` image (also run as `worker-export`) |
| Affected package | `anthropic==2.17.0` (`services/worker-agent/pyproject.toml`, extra `runtime`) |
| Paths suppressed | `**/site-packages/anthropic/**`, for this rule only |
| Suppression | `.trivyignore.yaml`, passed to `trivy image` with `--ignorefile` |
| Approver | 17med |
| Granted | 2026-12-06 |
| Expires | 2027-01-05 (30 days, the policy maximum) |

## Why it is a false positive

The rule matches the text `"type": "service_account"`, which opens a real Google Cloud key
file. The SDK uses that literal in docstrings for the Managed Agents `execution_identity` option,
for example `types/beta/agent_create_params.py:39`:

```
Omitting it, sending null, or sending `{"type": "service_account"}` stores the
```

Every flagged file in the failing log (run of commit `ba3330b`) was one of the SDK's own
generated type or resource modules. In the six we checked against the local `anthropic==2.17.0`
copy, there is no `private_key`, `client_email` or `BEGIN PRIVATE KEY`. The suppression is scoped
to the package directory, so other SDK modules that quote the same literal are covered too. The
finding is a documentation string, not a credential.

## Why it cannot be fixed now

The text belongs to a third-party package. The SDK is required by the Anthropic extractor
(`orchestrator/adapters/anthropic_extractor.py`). Pinning an older release to avoid the docstring
would trade a scanner false positive for an unreviewed dependency change.

## Compensating controls

- The rule stays active on every other path in every image. Only this package's directory is
  exempt, and only from this one rule. Every other secret rule still applies there.
- Vulnerability scanning of the package is unchanged. Only the secret finding is suppressed.
- The package is pinned to an exact version, so its contents change only through a reviewed
  dependency bump.
- `gitleaks` still scans the repository tree and the build context (policy §1). A key committed
  to this repository is caught there before any image is built.

## On expiry

On 2027-01-05 Trivy stops applying the suppression and the build fails. At that point, either
confirm that a newer SDK no longer matches and delete this record and the ignore entry, or renew
with a new dated record. Never renew silently.
