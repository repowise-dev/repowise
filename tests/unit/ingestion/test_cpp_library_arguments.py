"""Calls whose arguments or receivers have a type of a library that the repo does not hold."""

from __future__ import annotations

from pathlib import Path

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

CLIPBOARD = """#pragma once
class Picture;
class Clipboard {
public:
  static void copy(const Picture& picture);
  static void copy(const Text& text, const Text& note = "");
};
"""


def _calls(root: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    for path, text in files.items():
        (root / path).write_text(text, encoding="utf-8", newline="\n")
    builder, parser = GraphBuilder(root), ASTParser()
    for info in FileTraverser(root).traverse():
        builder.add_file(parser.parse_file(info, Path(info.abs_path).read_bytes()))
    edges = builder.build().edges(data=True)
    return {(u, v) for u, v, d in edges if d.get("edge_type") == "calls"}


def test_a_default_argument_ranks_no_lower(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        {
            "clipboard.h": CLIPBOARD,
            "clipboard.cpp": """#include "clipboard.h"
void Clipboard::copy(const Picture& picture) {}
void Clipboard::copy(const Text& text, const Text& note) {}
""",
            "use.cpp": """#include "clipboard.h"
void text(const Text& url) { Clipboard::copy(url); }
void picture(const Picture& shot) { Clipboard::copy(shot); }
void unknown(const Link& link) { Clipboard::copy(link.shown()); }
""",
        },
    )
    chosen = {u.split("::")[1]: v for u, v in calls if u.startswith("use.cpp")}
    assert chosen == {
        "text": "clipboard.cpp::Clipboard::copy#2",
        "picture": "clipboard.cpp::Clipboard::copy#1",
    }


def test_a_method_of_a_library_list_is_no_method_of_the_repo(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        {
            "buttons.h": "#pragma once\nclass Buttons {\npublic:\n  bool contains(int at) const;\n};\n",
            "buttons.cpp": '#include "buttons.h"\nbool Buttons::contains(int at) const { return at > 0; }\n',
            "option.h": "#pragma once\nclass Option {\npublic:\n  TextList names() const;\n};\n",
            "parse.cpp": """#include "buttons.h"
#include "option.h"
bool parse(const List<Option>& options, const Text& arg) {
  for (auto i = options.cbegin(); i != options.cend(); ++i) {
    if ((*i).names().contains(arg)) return true;
  }
  return false;
}
""",
        },
    )
    assert not {v for u, v in calls if u.startswith("parse.cpp") and v.endswith("::contains")}
