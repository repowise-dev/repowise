"""Regression tests for C/C++ ``#include`` module-text stripping.

C/C++ ``#include <header.h>`` must lose its angle brackets so a project
header resolves, while every other language keeps the historical
quote/backtick stripping.
"""

from __future__ import annotations

from repowise.core.ingestion.parser.imports import _strip_module_text


def test_cpp_angle_brackets_are_stripped() -> None:
    assert _strip_module_text("<header.h>", "cpp") == "header.h"
    assert _strip_module_text("<header.h>", "c") == "header.h"


def test_cpp_quoted_include_is_stripped() -> None:
    assert _strip_module_text('"header.h"', "cpp") == "header.h"
    assert _strip_module_text('"header.h"', "c") == "header.h"


def test_non_c_languages_keep_quote_and_backtick_stripping() -> None:
    assert _strip_module_text('"mod"', "python") == "mod"
    assert _strip_module_text("'mod'", "python") == "mod"
    assert _strip_module_text("`mod`", "javascript") == "mod"


def test_non_c_languages_keep_angle_brackets() -> None:
    # Angle brackets are only meaningful for C/C++ includes.
    assert _strip_module_text("<mod>", "python") == "<mod>"
