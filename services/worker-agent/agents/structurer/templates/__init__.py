"""Report-structure template registry: the catalogue structure selection chooses from."""

from __future__ import annotations

from .definitions import (
    ALL_TEMPLATES,
    BASELINE_TEMPLATE,
    KINDS_WITHOUT_OWN_EVIDENCE,
    REPORT_TOKEN_CEILING,
    SECTION_TOKEN_CAP,
    SOURCES_SECTION_ID,
    ReportTemplate,
)
from .registry import (
    TEMPLATE_REGISTRY,
    FallbackLevel,
    TemplateResolution,
    get_baseline_template,
    get_template,
    i18n_keys,
    list_templates,
    resolve_template,
)

__all__ = [
    "ALL_TEMPLATES",
    "BASELINE_TEMPLATE",
    "KINDS_WITHOUT_OWN_EVIDENCE",
    "REPORT_TOKEN_CEILING",
    "SECTION_TOKEN_CAP",
    "SOURCES_SECTION_ID",
    "TEMPLATE_REGISTRY",
    "FallbackLevel",
    "ReportTemplate",
    "TemplateResolution",
    "get_baseline_template",
    "get_template",
    "i18n_keys",
    "list_templates",
    "resolve_template",
]
