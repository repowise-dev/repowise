"""A header's include guard is kept as a symbol but not listed as its API (issue #6620)."""

from __future__ import annotations

import networkx as nx
import pytest

from repowise.core.generation.context.include_guard import include_guard
from repowise.core.generation.context_assembler import ContextAssembler
from repowise.core.generation.page_generator.file_facts import file_facts
from repowise.core.generation.page_generator.structural import api_symbols, internal_symbols
from repowise.core.ingestion import ASTParser

from .conftest import _make_file_info

GUARDED = """\
// Game world.
#ifndef _RWENGINE_GAMEWORLD_HPP_
#define _RWENGINE_GAMEWORLD_HPP_

class AreaIndicatorInfo {};
class GameWorld {};

#endif  // _RWENGINE_GAMEWORLD_HPP_
"""


def test_a_guarded_header_defines_only_its_classes(sample_config):
    file_info = _make_file_info(path="include/gameworld.hpp", language="cpp")
    parsed = ASTParser().parse_file(file_info, GUARDED.encode())
    ctx = ContextAssembler(sample_config).assemble_file_page(
        parsed, nx.DiGraph(), {}, {}, {}, GUARDED.encode()
    )

    assert file_facts(ctx)["defines"] == ["`AreaIndicatorInfo`", "`GameWorld`"]
    assert [s["name"] for s in api_symbols(ctx.symbols)] == ["AreaIndicatorInfo", "GameWorld"]
    # The symbol row stays: it is listed with the declarations the API leaves out.
    assert [s["name"] for s in internal_symbols(ctx.symbols)] == ["_RWENGINE_GAMEWORLD_HPP_"]


def test_a_guard_is_found_with_the_line_of_its_define():
    assert include_guard("cpp", GUARDED) == ("_RWENGINE_GAMEWORLD_HPP_", 3)
    assert include_guard("c", "#ifndef X_H\n#define X_H\nint f(void);\n#endif\n") == ("X_H", 2)
    block_comments = "/* x.h\n * header */\n#ifndef X_H /* guard */\n#define X_H\n#endif /* X_H */\n"
    assert include_guard("objectivec", block_comments) == ("X_H", 4)


@pytest.mark.parametrize(
    "source",
    [
        # A valued macro is something the header offers.
        "#ifndef X_H\n#define X_H 1\nint f(void);\n#endif\n",
        # A #ifndef default that closes before the end of the file.
        "#ifndef BUFSIZE\n#define BUFSIZE\n#endif\nint f(void);\n",
        # The #define names something other than the #ifndef.
        "#ifndef X_H\n#define Y_H\nint f(void);\n#endif\n",
        # Not directly after the #ifndef.
        "#ifndef X_H\nint f(void);\n#define X_H\n#endif\n",
        # An #else at the guard's level makes it a conditional, not a guard.
        "#ifndef X_H\n#define X_H\nint f(void);\n#else\nint g(void);\n#endif\n",
        # No #endif at all.
        "#ifndef X_H\n#define X_H\nint f(void);\n",
    ],
)
def test_other_macros_are_not_guards(source):
    assert include_guard("cpp", source) is None


def test_a_nested_conditional_inside_the_guard_is_fine():
    source = "#ifndef X_H\n#define X_H\n#ifdef WIN32\nint w(void);\n#else\nint p(void);\n#endif\n#endif\n"
    assert include_guard("cpp", source) == ("X_H", 2)


def test_only_c_family_languages_have_guards():
    assert include_guard("python", "#ifndef X_H\n#define X_H\n#endif\n") is None
