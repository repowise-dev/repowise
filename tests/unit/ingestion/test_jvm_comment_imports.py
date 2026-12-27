"""Java and Kotlin imports that only a comment uses."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

CONFIG = "package a;\npublic class Config {}\nclass Helper {}\n"


def _hint(tmp_path: Path, user: str, *, ext: str = "java", config: str = CONFIG) -> str | None:
    """The hint on the import edge from ``b/User`` to ``a/Config``."""
    for name, text in {f"a/Config.{ext}": config, f"b/User.{ext}": user}.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    parser, builder = ASTParser(), GraphBuilder(tmp_path)
    for info in FileTraverser(tmp_path).traverse():
        builder.add_file(parser.parse_file(info, Path(info.abs_path).read_bytes()))
    edge = builder.build().get_edge_data(f"b/User.{ext}", f"a/Config.{ext}")
    assert edge is not None and edge["edge_type"] == "imports"
    return edge.get("hint_source")


@pytest.mark.parametrize(
    "comment", ["/** {@link Config#load} */", "/** @see Config */", "// Config"]
)
def test_java_import_used_only_in_a_comment(tmp_path: Path, comment: str) -> None:
    text = f"package b;\nimport a.Config;\n{comment}\npublic class User {{}}\n"
    assert _hint(tmp_path, text) == "doc_comment"


@pytest.mark.parametrize(
    "body",
    [
        "Config c;",
        "@Config void f() {}",
        "Object o = Config.class;",
        'String s = "Config";',
    ],
)
def test_java_import_used_in_code(tmp_path: Path, body: str) -> None:
    text = (
        f"package b;\nimport a.Config;\n/** {{@link Config}} */\npublic class User {{ {body} }}\n"
    )
    assert _hint(tmp_path, text) is None


def test_an_import_nothing_mentions_is_left_alone(tmp_path: Path) -> None:
    assert _hint(tmp_path, "package b;\nimport a.Config;\npublic class User {}\n") is None


def test_a_sibling_type_reached_through_a_wildcard_is_a_use(tmp_path: Path) -> None:
    text = (
        "package b;\nimport a.*;\nimport a.Config;\n"
        "/** {@link Config} */\npublic class User { Helper h; }\n"
    )
    assert _hint(tmp_path, text) is None


KT = "package a\nclass Config\nfun loadIt() = 1\n"


def test_kotlin_import_used_only_in_kdoc(tmp_path: Path) -> None:
    text = "package b\nimport a.Config\n/** Loads the [page][Config]. */\nclass User\n"
    assert _hint(tmp_path, text, ext="kt", config=KT) == "doc_comment"


@pytest.mark.parametrize(
    "text",
    [
        "package b\nimport a.Config as Cfg\n/** [Config] */\nclass User(val c: Cfg)\n",
        'package b\nimport a.Config\n/** [Config] */\nval s = "${Config()}"\n',
        # Lower-case names can be used without being written.
        "package b\nimport a.loadIt\n/** [loadIt] */\nclass User\n",
    ],
)
def test_kotlin_import_used_in_code_or_not_a_type(tmp_path: Path, text: str) -> None:
    assert _hint(tmp_path, text, ext="kt", config=KT) is None
