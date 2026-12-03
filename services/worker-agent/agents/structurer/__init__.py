"""Subject analysis, report-template registry and structure selection. Library only (P2)."""

from __future__ import annotations

from .adapt import adapt_to_evidence
from .selector import select_structure
from .subject import analyse_subject
from .templates import get_template

__all__ = ["adapt_to_evidence", "analyse_subject", "get_template", "select_structure"]
