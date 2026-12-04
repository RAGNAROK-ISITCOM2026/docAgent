"""Create the two storage buckets, once, as an operator action.

The gateway held **no buckets at all**: `ListAllMyBuckets` returned an empty set, so every signed
request for a document key answered 404 even after the signing was fixed. Nothing in the
repository created them — not compose, not `bootstrap-local.sh`, not the deploy script — and no
request path should, because a route that creates a bucket on a 404 turns a mistyped bucket name
into a new, empty, apparently-working bucket.

So it is this: a one-shot, idempotent, run by `scripts/storage-provision.sh` and by the
`storage-init` unit in compose, which `api` gates on the same way it gates on `migrations`.

    python -m app.documents.provision

Prints one JSON object. Bucket **names** and the region are reported because an operator needs
them to diagnose a mismatch, and neither is a credential; no key, no secret and no endpoint
host is ever printed.

Exit codes: 0 provisioned or already present · 2 storage is not configured · 3 the gateway
refused. 3 includes the region mismatch, which is reported with the variable names to check
rather than as a bucket problem — that confusion is what made the original failure hard to see.
"""

from __future__ import annotations

import asyncio
import json
import sys

from docagent_shared.objectstore import REGION_ENV, S3Config, missing_storage_env

from ..errors import StorageUnavailable
from .objectstore import S3QuarantineWriter

EXIT_OK = 0
EXIT_NOT_CONFIGURED = 2
EXIT_REFUSED = 3


async def provision() -> dict[str, object]:
    """Ensure both buckets exist. Returns the report; raises `StorageUnavailable` on refusal."""
    config = S3Config.from_env()
    if config is None:
        raise LookupError("storage is not configured")
    writer = S3QuarantineWriter(config)
    try:
        created: dict[str, bool] = {}
        # Both, not just quarantine: the worker writes the Document IR into the documents bucket,
        # and a provisioning step that left half the layout absent would move the same 404 one
        # stage later, into the IR write, where it is harder to attribute.
        for bucket in (config.quarantine_bucket, config.documents_bucket):
            created[bucket] = await writer.ensure_bucket(bucket)
        return {
            "region": config.region,
            "buckets": created,
            "created": sorted(name for name, made in created.items() if made),
            "already_present": sorted(name for name, made in created.items() if not made),
        }
    finally:
        await writer.aclose()


def main() -> int:
    try:
        report = asyncio.run(provision())
    except LookupError:
        print(
            json.dumps(
                {
                    "error": "storage_not_configured",
                    "env_var": list(missing_storage_env()),
                }
            )
        )
        return EXIT_NOT_CONFIGURED
    except StorageUnavailable as exc:
        # `exc.code` and the message are written in this repository and carry no key material.
        print(
            json.dumps(
                {
                    "error": exc.code,
                    "message": str(exc),
                    "check_env_var": [REGION_ENV, "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY"],
                    "note": (
                        "a 403 here is this deployment's credential or region, not the bucket: "
                        f"{REGION_ENV} must equal the gateway's VGW_REGION"
                    ),
                }
            )
        )
        return EXIT_REFUSED
    print(json.dumps(report, indent=2, sort_keys=True))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
