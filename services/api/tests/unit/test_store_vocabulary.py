"""The three store vocabularies agree, and the mapping between them is total.

DocAgent names each store three ways — a retention policy id (`postgres.audit_journal`), a store
family (`PostgreSQL`, the `Store` column of the two registers) and a runtime id (`postgres-audit`,
what `scripts/erasure-e2e-test.sh` proves against a live stack). None reduces to another:
the policy id carries the duration and the erasure action, the family decides the credential and
the query shape, and the runtime id splits object storage by key prefix. They had drifted.

These tests pin the mapping in every direction. A store that exists in one vocabulary and not
another is a store whose erasure nobody can prove, and that is what they are here to prevent.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.privacy.erasure_queue import (
    ALLOWED_MESSAGE_KEYS,
    QUEUE_STORE_ALIAS,
    REQUIRED_MESSAGE_KEYS,
    alias_covers_retention_table,
)
from app.privacy.retention import ALL_STORES, rule_for
from app.privacy.rights import initial_checklist
from app.privacy.schemas import RightsKind
from app.privacy.stores import (
    ALL_FAMILIES,
    ALL_RUNTIME_IDS,
    RUNTIME_TO_POLICY_IDS,
    STORE_REGISTRY,
    family_of,
    identity_of,
    normalise_family,
    policy_ids_for_family,
    resolve_family,
    runtime_ids_of,
)

REPO = Path(__file__).resolve().parents[4]
ERASURE_MD = REPO / "packages/db/schema/erasure.md"
RETENTION_MD = REPO / "packages/db/schema/retention.md"
E2E_SCRIPT = REPO / "scripts/erasure-e2e-test.sh"
ERASURE_CONTRACT = REPO / "packages/contracts/queues/privacy.erasure.json"


def store_column_cells(path: Path) -> set[str]:
    """Every value in the first column of every markdown table in the file."""
    cells: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("|") or line.count("|") < 3:
            continue
        cell = line.split("|")[1].strip().strip("`* ")
        if cell and cell not in {"Store", "---"} and not set(cell) <= {"-", " "}:
            cells.add(cell)
    return cells


def e2e_store_ids() -> set[str]:
    """The `STORES=(...)` ids the release gate enumerates."""
    text = E2E_SCRIPT.read_text(encoding="utf-8")
    block = text.split("STORES=(", 1)[1].split("\n)", 1)[0]
    return {line.strip().strip('"').split("|")[0] for line in block.splitlines() if line.strip()}


def e2e_alias_keys() -> set[str]:
    """The normalised keys of the gate's own `STORE_ALIAS` map."""
    text = E2E_SCRIPT.read_text(encoding="utf-8")
    block = text.split("declare -A STORE_ALIAS=(", 1)[1].split("\n)", 1)[0]
    return set(re.findall(r"\[([a-z0-9]+)\]=", block))


# ------------------------------------------------------------- registry <-> retention table


def test_the_registry_and_the_retention_table_name_the_same_stores() -> None:
    """Validated at import too, so drift raises before anyone asks for a proof."""
    assert {entry.policy_id for entry in STORE_REGISTRY} == set(ALL_STORES)


def test_every_registry_entry_has_a_finite_retention_rule() -> None:
    for entry in STORE_REGISTRY:
        assert rule_for(entry.policy_id).max_seconds > 0


def test_every_policy_id_is_unique() -> None:
    ids = [entry.policy_id for entry in STORE_REGISTRY]
    assert len(ids) == len(set(ids))


def test_every_entry_says_why_it_is_its_own_policy_unit() -> None:
    """A store with no stated reason to be separate is a store someone will merge by accident."""
    for entry in STORE_REGISTRY:
        assert len(entry.why) > 20, entry.policy_id


def test_an_unregistered_store_raises_rather_than_resolving() -> None:
    from app.errors import ValidationFailed

    with pytest.raises(ValidationFailed):
        identity_of("shadow.store")


# --------------------------------------------------------------- registry <-> the registers


def test_every_family_is_named_in_the_erasure_register() -> None:
    """A store family absent from db/schema/erasure.md has no erasure action and no proof."""
    documented = {normalise_family(cell) for cell in store_column_cells(ERASURE_MD)}
    for family in ALL_FAMILIES:
        assert normalise_family(family) in documented, family


def test_every_store_family_cell_in_the_erasure_register_is_a_known_family() -> None:
    """And the reverse: the register may not name a store the registry has never heard of."""
    unknown = [
        cell
        for cell in store_column_cells(ERASURE_MD)
        if resolve_family(cell) is None and normalise_family(cell) not in _PG_TABLE_KEYS
    ]
    assert not unknown, unknown


def test_every_retained_family_is_named_in_the_retention_register() -> None:
    """Exported copies are an art. 19 obligation, not a store we retain, so they are exempt."""
    documented = {normalise_family(cell) for cell in store_column_cells(RETENTION_MD)}
    for family in ALL_FAMILIES:
        assert normalise_family(family) in documented, family


# ----------------------------------------------------------- registry <-> the release gate


def test_the_runtime_ids_are_exactly_the_ids_the_release_gate_proves() -> None:
    """If these disagree, either the gate skips a store or it fails on one that does not exist."""
    assert set(ALL_RUNTIME_IDS) == e2e_store_ids()


def test_every_family_label_is_classifiable_by_the_release_gate() -> None:
    """The gate fails on a store name its `STORE_ALIAS` cannot map.

    `normalise_family` is byte-for-byte the gate's own normalisation, so this test is what stops a
    tidier-looking label here from turning the release gate red.
    """
    aliases = e2e_alias_keys()
    for family in ALL_FAMILIES:
        assert normalise_family(family) in aliases, f"{family} is not in the gate's STORE_ALIAS"


def test_every_store_family_cell_in_the_register_is_classifiable_by_the_gate() -> None:
    aliases = e2e_alias_keys()
    for cell in store_column_cells(ERASURE_MD):
        key = normalise_family(cell)
        assert key in aliases or key in _PG_TABLE_KEYS, cell


# ------------------------------------------------------------------- the derived bus mapping


def test_the_bus_alias_is_the_derived_registry_mapping_not_a_second_copy() -> None:
    """A hand-written copy of a mapping is the thing that drifted in the first place."""
    assert QUEUE_STORE_ALIAS == RUNTIME_TO_POLICY_IDS


def test_the_bus_alias_covers_every_retention_store() -> None:
    assert alias_covers_retention_table()
    reachable = {s for stores in QUEUE_STORE_ALIAS.values() for s in stores}
    assert reachable == set(ALL_STORES)


def test_every_runtime_id_maps_to_at_least_one_policy_id() -> None:
    for runtime in ALL_RUNTIME_IDS:
        assert RUNTIME_TO_POLICY_IDS[runtime], runtime


def test_the_mapping_round_trips_in_both_directions() -> None:
    for entry in STORE_REGISTRY:
        for runtime in runtime_ids_of(entry.policy_id):
            assert entry.policy_id in RUNTIME_TO_POLICY_IDS[runtime]
        assert entry.policy_id in policy_ids_for_family(family_of(entry.policy_id))


def test_the_audit_journal_is_its_own_runtime_id() -> None:
    """It keeps 12 months and is pseudonymised, not deleted: it must never share a unit."""
    assert runtime_ids_of("postgres.audit_journal") == ("postgres-audit",)
    assert "postgres.audit_journal" not in RUNTIME_TO_POLICY_IDS["postgres"]


def test_quarantine_objects_are_proven_separately_from_document_objects() -> None:
    """The gate checks two key prefixes, so one policy store maps to two runtime ids."""
    assert set(runtime_ids_of("objects.versity_gw")) == {
        "objects-documents",
        "objects-quarantine",
    }


def test_the_art19_obligation_rides_with_the_export_store() -> None:
    assert "exported-copies" in runtime_ids_of("objects.exports")


# ------------------------------------------------------------- the checklist uses policy ids


def test_every_erasure_checklist_store_has_a_canonical_identity() -> None:
    for entry in initial_checklist(RightsKind.ERASURE):
        assert identity_of(entry.store).family in ALL_FAMILIES


# ------------------------------------------------------------------- contract drift guards


def test_the_parser_accepts_exactly_the_contract_fields() -> None:
    """`packages/contracts` is the source of truth; this parser may not quietly diverge."""
    schema = json.loads(ERASURE_CONTRACT.read_text(encoding="utf-8"))
    assert set(schema["properties"]) == set(ALLOWED_MESSAGE_KEYS)
    assert set(schema["required"]) == set(REQUIRED_MESSAGE_KEYS)


def test_the_contract_still_forbids_additional_properties() -> None:
    """The whole basis for refusing an undeclared field."""
    schema = json.loads(ERASURE_CONTRACT.read_text(encoding="utf-8"))
    assert schema["additionalProperties"] is False


def test_the_contract_no_longer_carries_a_per_store_checklist() -> None:
    """The bus carries references; the register holds the checklist."""
    schema = json.loads(ERASURE_CONTRACT.read_text(encoding="utf-8"))
    assert "stores" not in schema["properties"]


def test_the_contract_request_id_is_an_opaque_resource_id() -> None:
    """ADR 0019: no `format: uuid` anywhere; the API mints `req-<32hex>`."""
    schema = json.loads(ERASURE_CONTRACT.read_text(encoding="utf-8"))
    request_id = schema["properties"]["request_id"]
    assert request_id.get("format") != "uuid"
    assert request_id["pattern"] == "^[A-Za-z0-9_-]+$"


# PostgreSQL *table* names also appear in the register's Store column position via the
# per-column rows; the gate resolves those through db/README.md instead of STORE_ALIAS.
_PG_TABLE_KEYS = frozenset(
    normalise_family(name)
    for name in (
        "users",
        "memberships",
        "documents",
        "document_versions",
        "document_blocks",
        "jobs",
        "runs",
        "run_events",
        "agui_event_journal",
        "rights_requests",
        "rights_request_steps",
        "erasure_register",
        "retention_policies",
        "retention_purge_runs",
        "audit_log",
    )
)
