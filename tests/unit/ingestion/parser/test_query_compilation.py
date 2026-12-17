"""Every language's tree-sitter query must compile against its grammar.

Regression test for #2165: with `tree-sitter` 0.23.x/0.24.x installed, 13 of
the 27 language queries failed to compile (`Impossible pattern`), and
`_load_compiled_query` swallows that failure and returns `None` — so every
file in the affected languages silently indexed with zero symbols. This
walks the full language registry, compiles each language's query directly,
and asserts on the return value rather than expecting an exception, since
that's exactly what production does.
"""

from __future__ import annotations

import pytest

from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.ingestion.parser import QUERIES_DIR, _compile_query, _load_compiled_query
from repowise.core.ingestion.parser.grammars import (
    _compile_accepted_patterns,
    _get_language,
    _top_level_patterns,
)


def _languages_with_queries() -> list[str]:
    tags = []
    for spec in REGISTRY.all_specs():
        scm_name = spec.scm_file or f"{spec.tag}.scm"
        if (QUERIES_DIR / scm_name).exists():
            tags.append(spec.tag)
    return sorted(tags)


@pytest.mark.parametrize("lang", _languages_with_queries())
def test_query_compiles(lang: str) -> None:
    query = _load_compiled_query(lang)
    assert query is not None, f"{lang}: query failed to compile against its grammar"


@pytest.mark.parametrize("lang", _languages_with_queries())
def test_installed_grammar_accepts_every_pattern(lang: str) -> None:
    # Whole, not through the fallback that drops a rejected pattern.
    _query, err = _compile_query(lang)
    assert err is None, f"{lang}: {err}"


def test_top_level_patterns_skip_brackets_in_comments_and_strings() -> None:
    scm = (
        '; (not a pattern)\n(a (b) @x)\n[(c) (d)] @y\n((e) @z (#eq? @z "(]"))\n(f)* @w\n'
    )
    assert [p.strip() for p in _top_level_patterns(scm)] == [
        "(a (b) @x)",
        "[(c) (d)] @y",
        '((e) @z (#eq? @z "(]"))',
        "(f)* @w",
    ]


def test_a_rejected_pattern_is_dropped_and_the_rest_compiles() -> None:
    from tree_sitter import Query

    language = _get_language("csharp")
    assert language is not None
    scm = "(class_declaration name: (identifier) @name)\n(no_such_node) @bad\n"
    query, err = _compile_accepted_patterns(Query, language, scm, "Invalid node type")
    assert query is not None and query.pattern_count == 1
    assert "no_such_node" in err


def test_a_query_with_nothing_accepted_stays_failed() -> None:
    from tree_sitter import Query

    language = _get_language("csharp")
    query, err = _compile_accepted_patterns(Query, language, "(no_such_node) @bad\n", "boom")
    assert query is None and err == "boom"
