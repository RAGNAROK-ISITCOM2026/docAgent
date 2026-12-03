"""The (intent, domain) -> template mapping and the contract's fallback chain. Frozen at import."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType

from docagent_shared.errors import StructureSelectionError
from docagent_shared.subject import SubjectDomain, SubjectIntent
from pydantic import BaseModel, ConfigDict

from .definitions import ALL_TEMPLATES, BASELINE_TEMPLATE, ReportTemplate

FALLBACK_KEY_PREFIX = "structurer.fallback."


class FallbackLevel(StrEnum):
    """How far the lookup had to fall; the selector reports it so a reviewer sees the degradation."""

    EXACT = "exact"
    INTENT_GENERAL = "intent_general"
    BASELINE = "baseline"


# Audit ids appended to ReportStructure.adapted when the exact pair was not in the catalogue.
_ADAPTATION_IDS: Mapping[FallbackLevel, str | None] = MappingProxyType(
    {
        FallbackLevel.EXACT: None,
        FallbackLevel.INTENT_GENERAL: "template_fallback_intent_general",
        FallbackLevel.BASELINE: "template_fallback_baseline",
    }
)


class TemplateResolution(BaseModel):
    """A lookup result: the template plus why it, and not a more specific one, was returned."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    template: ReportTemplate
    level: FallbackLevel
    requested_intent: SubjectIntent
    requested_domain: SubjectDomain
    fallback_key: str
    adaptation_id: str | None = None

    @property
    def is_exact(self) -> bool:
        return self.level is FallbackLevel.EXACT

    def log_fields(self) -> dict[str, object]:
        return {
            "template_id": self.template.template_id,
            "fallback_level": self.level.value,
            "requested_intent": self.requested_intent.value,
            "requested_domain": self.requested_domain.value,
        }


def _build_registry() -> Mapping[tuple[SubjectIntent, SubjectDomain], ReportTemplate]:
    """Pure in-memory build: no file read, no network, no environment lookup."""
    mapping: dict[tuple[SubjectIntent, SubjectDomain], ReportTemplate] = {}
    seen_ids: set[str] = set()
    for template in ALL_TEMPLATES:
        key = (template.intent, template.domain)
        if key in mapping:
            raise StructureSelectionError(
                "two templates claim the same (intent, domain)", template_id=template.template_id
            )
        if template.template_id in seen_ids:
            raise StructureSelectionError("duplicate template_id", template_id=template.template_id)
        seen_ids.add(template.template_id)
        mapping[key] = template
    baseline_key = (BASELINE_TEMPLATE.intent, BASELINE_TEMPLATE.domain)
    if mapping.get(baseline_key) is not BASELINE_TEMPLATE:
        # Without the baseline the fallback chain has no floor, so the module must not import.
        raise StructureSelectionError("the baseline template is not registered")
    return MappingProxyType(mapping)


TEMPLATE_REGISTRY: Mapping[tuple[SubjectIntent, SubjectDomain], ReportTemplate] = _build_registry()

_SORTED_TEMPLATES: tuple[ReportTemplate, ...] = tuple(
    sorted(TEMPLATE_REGISTRY.values(), key=lambda template: template.template_id)
)


def _coerce_intent(value: object) -> SubjectIntent:
    # Only a str can name a StrEnum member; anything else is unclassifiable by construction.
    if isinstance(value, SubjectIntent):
        return value
    if isinstance(value, str):
        try:
            return SubjectIntent(value)
        except ValueError:
            return SubjectIntent.UNKNOWN
    return SubjectIntent.UNKNOWN  # an unclassifiable intent is UNKNOWN, never an error


def _coerce_domain(value: object) -> SubjectDomain:
    if isinstance(value, SubjectDomain):
        return value
    if isinstance(value, str):
        try:
            return SubjectDomain(value)
        except ValueError:
            return SubjectDomain.GENERAL
    return SubjectDomain.GENERAL


def resolve_template(intent: SubjectIntent, domain: SubjectDomain) -> TemplateResolution:
    """Exact (intent, domain) -> (intent, GENERAL) -> baseline. Never None, never raises."""
    safe_intent = _coerce_intent(intent)
    safe_domain = _coerce_domain(domain)

    template = TEMPLATE_REGISTRY.get((safe_intent, safe_domain))
    level = FallbackLevel.EXACT
    if template is None:
        template = TEMPLATE_REGISTRY.get((safe_intent, SubjectDomain.GENERAL))
        level = FallbackLevel.INTENT_GENERAL
    if template is None:
        template = BASELINE_TEMPLATE
        level = FallbackLevel.BASELINE

    return TemplateResolution(
        template=template,
        level=level,
        requested_intent=safe_intent,
        requested_domain=safe_domain,
        fallback_key=f"{FALLBACK_KEY_PREFIX}{level.value}",
        adaptation_id=_ADAPTATION_IDS[level],
    )


def get_template(intent: SubjectIntent, domain: SubjectDomain) -> ReportTemplate:
    """The template for a pair; falls back to the baseline instead of failing."""
    return resolve_template(intent, domain).template


def get_baseline_template() -> ReportTemplate:
    """The SUMMARIZE/GENERAL baseline, used directly on low subject confidence (contract 6.2)."""
    return BASELINE_TEMPLATE


def list_templates() -> tuple[ReportTemplate, ...]:
    """The whole catalogue, always ordered by template_id."""
    return _SORTED_TEMPLATES


def i18n_keys() -> tuple[str, ...]:
    """Every key the FR / AR / EN catalogues must translate, including the fallback reasons."""
    keys: set[str] = {f"{FALLBACK_KEY_PREFIX}{level.value}" for level in FallbackLevel}
    for template in _SORTED_TEMPLATES:
        keys.add(template.rationale_key)
        keys.update(section.title_key for section in template.sections)
    return tuple(sorted(keys))


__all__ = [
    "FALLBACK_KEY_PREFIX",
    "TEMPLATE_REGISTRY",
    "FallbackLevel",
    "TemplateResolution",
    "get_baseline_template",
    "get_template",
    "i18n_keys",
    "list_templates",
    "resolve_template",
]
