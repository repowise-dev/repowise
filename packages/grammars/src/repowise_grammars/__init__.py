"""Prebuilt tree-sitter grammars repowise otherwise downloads on first use.

A platform wheel ships them in ``cache/``, laid out as the language pack's own
cache (``tree-sitter-language-pack/v<version>/libs``), so repowise points the
pack at ``CACHE_DIR`` and nothing downloads. A build from the sdist ships no
libraries, and the pack downloads them on first use.
"""

from __future__ import annotations

from pathlib import Path

CACHE_DIR = Path(__file__).parent / "cache"
