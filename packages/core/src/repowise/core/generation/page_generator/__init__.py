"""Page generator package — converts context dataclasses into GeneratedPage objects.

Public surface (import path preserved from the former single-module form):

    from repowise.core.generation.page_generator import PageGenerator, SYSTEM_PROMPTS, PriorPage

Internal layout:
    core.py        — the PageGenerator class (provider call, caching, file pages)
    pertype.py     — per-page-type generate_* methods (mixin)
    orchestrate.py — level-by-level generate_all orchestration
    levels.py      — per-level coroutine builders
    structural.py  — renderers that build a page from structure, no model
    prompts.py     — SYSTEM_PROMPTS constants + language names
    validation.py  — hallucination detection for LLM output
    helpers.py     — pure helpers (summaries, significance, clone dedupe)

The names load on first use: every update fingerprints ``structural.py``, and
most have no page to write.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from repowise.core.lazy_exports import lazy_exports

if TYPE_CHECKING:
    from .core import PageGenerator, PriorPage
    from .helpers import (
        _extract_summary,
        _is_infra_file,
        _is_significant_file,
        _now_iso,
        _select_clone_representatives,
    )
    from .prompts import SUPPORTED_LANGUAGES, SYSTEM_PROMPTS
    from .validation import _validate_symbol_references

__all__ = [
    "SUPPORTED_LANGUAGES",
    "SYSTEM_PROMPTS",
    "PageGenerator",
    "PriorPage",
    "_extract_summary",
    "_is_infra_file",
    "_is_significant_file",
    "_now_iso",
    "_select_clone_representatives",
    "_validate_symbol_references",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "SUPPORTED_LANGUAGES": ".prompts",
        "SYSTEM_PROMPTS": ".prompts",
        "PageGenerator": ".core",
        "PriorPage": ".core",
        "_extract_summary": ".helpers",
        "_is_infra_file": ".helpers",
        "_is_significant_file": ".helpers",
        "_now_iso": ".helpers",
        "_select_clone_representatives": ".helpers",
        "_validate_symbol_references": ".validation",
    },
    globals(),
)
