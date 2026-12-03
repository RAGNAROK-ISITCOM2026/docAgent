"""Choosing a provider-key custody backend, and the operator procedure that provisions its KEK.

`key_custody.py` has a real cipher - `AesGcmKeyCustody`: AES-256-GCM, a per-tenant per-version
data key derived from the KEK and never stored, a fresh 96-bit nonce per seal, and
`tenant_id|provider_id|key_version` bound as AAD so a blob lifted into another tenant is refused
**by the cipher**. What it has never had is a **key**. No KEK is provisioned under
`DOCAGENT_PROVIDER_KEY_MASTER`, `composition.py` registers `RefusingKeyCustody()`, and a real
cipher with no key is not deployed encryption. This module is the missing selection step and the
written procedure - not a relaxation of either backend.

### The decision, and why it fails closed

`select_key_custody` answers one question: *is there a usable KEK?* Three outcomes, and only the
first one seals anything:

| KEK state            | Backend              | `reason_code`            |
| -------------------- | -------------------- | ------------------------ |
| present, >= 32 chars | `AesGcmKeyCustody`   | `sealing_available`      |
| absent / empty       | `RefusingKeyCustody` | `master_key_unavailable` |
| present, < 32 chars  | `RefusingKeyCustody` | `master_key_too_short`   |

`RefusingKeyCustody` stays the default and stays refusing, exactly as before. There is **no
fallback**: a short or missing KEK never yields a weaker cipher, a plaintext column, or a
platform-wide shared key. CLAUDE.md section 4 - no verified encryption at rest means no real
material - and a short KEK is a malformed one, not a smaller one.

The precise reason is carried on the returned `KeyCustodyDecision` rather than being flattened
into the runtime refusal, because the two answer different questions: an operator needs to know
*which* of the two states they are in to fix it, while a caller at the point of use only needs to
know it must not proceed. `AesGcmKeyCustody` independently re-checks the KEK at the moment of use
and raises `master_key_unavailable` / `master_key_too_short` itself, so a KEK that disappears or
is rotated to something malformed *after* startup still refuses rather than half-working.

### Never, anywhere in this module

No key value is read into a name that outlives the comparison, returned, logged, put in an
exception, or written to a file. The only things that leave here are an env-var **NAME**, a
`SecretRef`, a boolean and a length compared against a constant. `probe_master_key` deliberately
returns a `KekState` enum rather than the length: a length is a small leak, but it is still a fact
about a secret, and nothing needs it.

### Operator procedure - provisioning the KEK

Also in `privacy/README.md` section 1. In order:

1. **Generate it where it will live**, never on a laptop and never through a shell that logs:
   `openssl rand -base64 48` produces 64 characters, comfortably over the 32-character floor.
   Write it straight into the secret manager. Do **not** `echo` it, do not paste it into a ticket,
   a chat, a prompt or a commit, and do not put it in `infra/env/*.env` - a KEK in a file beside
   the database DSN defeats the envelope it is supposed to protect.
2. **Name it `DOCAGENT_PROVIDER_KEY_MASTER`** (`key_custody.MASTER_KEY_REF_NAME`). The API process
   receives it from the secret manager as an environment variable; `SecretRef` resolves it at the
   moment of use and never holds it.
3. **Verify by code, not by value**: the readiness report shows `sealing_available`. If it shows
   `master_key_too_short`, the KEK was truncated in transit - generate a new one rather than
   padding it.
4. **Rotation is a new version, never an overwrite** (`key_custody.next_key_version`): seal under
   `key_version + 1`, leave the old blob openable until every row is re-sealed, then retire it.
   Rotating the KEK itself re-derives every data key, so it invalidates every sealed blob at once
   and is a migration, not a config change.
5. **Rollback**: unset the variable. Every backend returns to refusing, sealed blobs stop opening,
   and nothing is stored in the clear. That is the intended failure mode, not an outage to work
   around - the reference path (`key_custody.tenant_key_ref`) needs no KEK at all and is still the
   primary and preferred mechanism.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from ..core.logging import StructuredLogger
from ..core.secrets import SecretRef
from .key_custody import (
    MASTER_KEY_REF_NAME,
    MIN_MASTER_KEY_CHARS,
    AesGcmKeyCustody,
    KeyCustodyPort,
    RefusingKeyCustody,
)

_log = StructuredLogger()


class KekState(StrEnum):
    """The three states a key-encryption key can be in. Nothing here encodes its value."""

    USABLE = "usable"
    ABSENT = "absent"
    TOO_SHORT = "too_short"


# The reason code reported for each state. `master_key_unavailable` and `master_key_too_short` are
# the same codes `AesGcmKeyCustody` raises at the point of use, so the startup report and the
# runtime refusal name the same condition the same way.
REASON_FOR_STATE: Final[dict[KekState, str]] = {
    KekState.USABLE: "sealing_available",
    KekState.ABSENT: "master_key_unavailable",
    KekState.TOO_SHORT: "master_key_too_short",
}


def probe_master_key(
    master: SecretRef | None = None, env: dict[str, str] | None = None
) -> KekState:
    """Classify the KEK without revealing anything about it.

    Returns a state, never the value and never its length. `env` exists so the suite can exercise
    every branch with a fixed fake string and no real key in the process environment; production
    passes None and reads the secret manager.
    """
    ref = master or SecretRef(MASTER_KEY_REF_NAME)
    if not ref.is_present(env):
        return KekState.ABSENT
    try:
        # Resolved only to measure it: the value is not bound to a name that outlives this
        # expression, not returned, and not logged.
        return (
            KekState.USABLE if len(ref.resolve(env)) >= MIN_MASTER_KEY_CHARS else KekState.TOO_SHORT
        )
    except Exception:  # noqa: BLE001 - an unresolvable secret is an absent one. Fail closed.
        return KekState.ABSENT


@dataclass(frozen=True, slots=True)
class KeyCustodyDecision:
    """Which backend was selected, and the reason an operator can act on.

    `backend` is what callers use. `state` and `reason_code` are what the readiness report and the
    startup log show, so "sealing is off" is never a silent condition.
    """

    backend: KeyCustodyPort
    state: KekState
    reason_code: str
    secret_name: str

    @property
    def seals(self) -> bool:
        """Whether a provider key may be stored at all in this deployment."""
        return self.state is KekState.USABLE

    def __repr__(self) -> str:
        # No backend repr either: an adapter could one day hold a reference to something sensitive.
        return (
            f"KeyCustodyDecision(state={self.state.value!r}, "
            f"reason_code={self.reason_code!r}, secret_name={self.secret_name!r})"
        )

    __str__ = __repr__


def select_key_custody(
    master: SecretRef | None = None, env: dict[str, str] | None = None
) -> KeyCustodyDecision:
    """Pick the custody backend from the KEK's state. Never falls back to a weaker one.

    This is the one place that decides whether DocAgent can seal a provider key. It is a pure
    function of the KEK's presence and length, so the answer is the same for every caller and can
    be reported at startup instead of discovered at the first seal.
    """
    ref = master or SecretRef(MASTER_KEY_REF_NAME)
    state = probe_master_key(ref, env)
    reason = REASON_FOR_STATE[state]

    if state is KekState.USABLE:
        backend: KeyCustodyPort = AesGcmKeyCustody(ref, env)
        _log.info(
            "privacy.provider_key.custody_selected",
            # The NAME of the secret, never the value. `kind` names the backend, not material.
            secret_name=ref.name,
            kind="aes-256-gcm",
            reason_code=reason,
            decision="seal_enabled",
        )
    else:
        backend = RefusingKeyCustody()
        _log.security(
            "privacy.provider_key.custody_refusing",
            secret_name=ref.name,
            reason_code=reason,
            decision="seal_refused",
            limit=MIN_MASTER_KEY_CHARS,
        )

    return KeyCustodyDecision(
        backend=backend, state=state, reason_code=reason, secret_name=ref.name
    )


__all__ = [
    "REASON_FOR_STATE",
    "KekState",
    "KeyCustodyDecision",
    "probe_master_key",
    "select_key_custody",
]
