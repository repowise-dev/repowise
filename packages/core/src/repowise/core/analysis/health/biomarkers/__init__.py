"""Biomarker detectors — see ``README.md``.

The names load on first use, so a reader of ``base`` does not load every detector.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from repowise.core.lazy_exports import lazy_exports

if TYPE_CHECKING:
    from .base import Biomarker, BiomarkerResult, FileContext
    from .registry import continuous_biomarkers, detect_all, registered_biomarkers

__all__ = [
    "Biomarker",
    "BiomarkerResult",
    "FileContext",
    "continuous_biomarkers",
    "detect_all",
    "registered_biomarkers",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "Biomarker": ".base",
        "BiomarkerResult": ".base",
        "FileContext": ".base",
        "continuous_biomarkers": ".registry",
        "detect_all": ".registry",
        "registered_biomarkers": ".registry",
    },
    globals(),
)
