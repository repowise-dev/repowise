"""``import p.*`` links the files of ``p`` whose names the importer writes, not the package."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.lang_helpers.jvm_header import jvm_module_name
from repowise.core.ingestion.source_mask import drop_jvm_comments


def _linked(repo: Path, files: dict[str, str], importer: str) -> set[str]:
    for name, text in files.items():
        path = repo / "src" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    parser = ASTParser()
    builder = GraphBuilder(repo_path=repo)
    for info in FileTraverser(repo).traverse():
        builder.add_file(parser.parse_file(info, Path(info.abs_path).read_bytes()))
    return {
        t.removeprefix("src/")
        for _, t, d in builder.build().out_edges(f"src/{importer}", data=True)
        if d.get("edge_type") in ("imports", "type_use")
    }


_PACKAGE = {
    "com/shop/Order.java": "package com.shop;\npublic class Order {}\n",
    "com/shop/Invoice.java": "package com.shop;\npublic class Invoice {}\n",
    "com/shop/Refund.java": "package com.shop;\npublic class Refund {}\n",
}


def test_a_java_wildcard_links_the_types_the_file_names(tmp_path: Path) -> None:
    files = _PACKAGE | {
        "app/Main.java": (
            "package app;\nimport com.shop.*;\n/** Never a Refund. */\n"
            "class Main { Order order; } // nor an Invoice\n"
        )
    }
    assert _linked(tmp_path, files, "app/Main.java") == {"com/shop/Order.java"}


def test_a_wildcard_no_name_of_which_is_used_links_nothing(tmp_path: Path) -> None:
    files = _PACKAGE | {"app/Main.java": "package app;\nimport com.shop.*;\nclass Main {}\n"}
    assert _linked(tmp_path, files, "app/Main.java") == set()


def test_a_static_wildcard_still_links_the_type_it_opens(tmp_path: Path) -> None:
    files = {
        "com/shop/Rates.java": "package com.shop;\npublic class Rates { static int VAT = 20; }\n",
        "app/Main.java": (
            "package app;\nimport static com.shop.Rates.*;\nclass Main { int x = VAT; }\n"
        ),
    }
    assert _linked(tmp_path, files, "app/Main.java") == {"com/shop/Rates.java"}


def test_a_kotlin_wildcard_links_types_functions_and_properties(tmp_path: Path) -> None:
    files = {
        "com/shop/Order.kt": "package com.shop\nclass Order\n",
        "com/shop/Format.kt": 'package com.shop\nfun Order.pretty() = ""\n',
        "com/shop/Limits.kt": "package com.shop\nval maxItems = 3\n",
        "com/shop/Unused.kt": "package com.shop\nfun other() {}\n",
        "app/Main.kt": (
            "package app\nimport com.shop.*\n"
            'fun main() { println("${Order().pretty()} $maxItems") }\n'
        ),
    }
    assert _linked(tmp_path, files, "app/Main.kt") == {
        "com/shop/Order.kt",
        "com/shop/Format.kt",
        "com/shop/Limits.kt",
    }


@pytest.mark.parametrize(
    ("declared", "used"),
    [
        ("operator fun Int.plus(o: Any) = o", "1 + this"),
        ("operator fun Any.getValue(a: Any?, b: Any) = 1", "val x by this"),
        ("operator fun Any.component1() = 1", "val (x) = this"),
    ],
)
def test_a_kotlin_operator_is_used_without_its_name(
    tmp_path: Path, declared: str, used: str
) -> None:
    files = {
        "com/shop/Ops.kt": f"package com.shop\n{declared}\n",
        "app/Main.kt": f"package app\nimport com.shop.*\nfun Any.run() {{ {used} }}\n",
    }
    assert _linked(tmp_path, files, "app/Main.kt") == {"com/shop/Ops.kt"}


@pytest.mark.parametrize("path", ["com/shop/Format.kt", "com/shop/format.kt"])
def test_java_reaches_kotlin_functions_through_the_file_class(tmp_path: Path, path: str) -> None:
    files = {
        path: "package com.shop\nfun pretty() = 1\n",
        "app/Main.java": (
            "package app;\nimport com.shop.*;\nclass Main { int x = FormatKt.pretty(); }\n"
        ),
    }
    assert _linked(tmp_path, files, "app/Main.java") == {path}


@pytest.mark.parametrize(
    ("extension", "declared"),
    [
        ("kt", "@Serializable data class Order(val a: Int)"),
        ("kt", '@SerialName("order (1)") @Serializable data class Order(val a: Int)'),
        ("kt", "@JvmInline value class Order(val a: Int)"),
        ("kt", "fun interface Order { fun go() }"),
        ("java", "public @interface Order {}"),
        ("java", '@Table(name = "o", keys = @Key({1, 2})) public final class Order {}'),
        ("java", "public non-sealed class Order extends Base {}"),
    ],
)
def test_a_type_behind_an_annotation_or_a_rare_modifier_is_linked(
    tmp_path: Path, extension: str, declared: str
) -> None:
    end = ";" if extension == "java" else ""
    files = {
        # Not the file's own name, so only the declaration can link it. A second
        # type keeps the file from being one with no readable name.
        f"com/shop/Types.{extension}": f"package com.shop{end}\n{declared}\nclass Second {{}}\n",
        "com/shop/Other.java": "package com.shop;\npublic class Other {}\n",
        "app/Main.java": "package app;\nimport com.shop.*;\nclass Main { Order order; }\n",
    }
    assert _linked(tmp_path, files, "app/Main.java") == {f"com/shop/Types.{extension}"}


def test_a_file_whose_names_cannot_be_read_stays_linked(tmp_path: Path) -> None:
    files = _PACKAGE | {
        "com/shop/Odd.java": "package com.shop;\npublic /*a*/ unheard class Odd {}\n",
        "com/shop/package-info.java": "package com.shop;\n",
        "app/Main.java": "package app;\nimport com.shop.*;\nclass Main { Order order; }\n",
    }
    assert _linked(tmp_path, files, "app/Main.java") == {
        "com/shop/Order.java",
        "com/shop/Odd.java",
    }


def test_a_scala_symbol_does_not_hide_a_comment() -> None:
    text = "package com.shop\nclass Order { val s = 'a // don't\n}\n"
    assert drop_jvm_comments(text) == "package com.shop\nclass Order { val s = 'a  \n}\n"
    assert drop_jvm_comments("char a = '\\'', b = '\"'; // c\n") == (
        "char a = '\\'', b = '\"';  \n"
    )


@pytest.mark.parametrize(
    "imported",
    [
        "import com.shop.*;",
        "import com.shop.{name};",
        "import static com.shop.{name}.getLimit;",
        "import static com.shop.{name}.*;",
    ],
)
@pytest.mark.parametrize(
    ("header", "name"),
    [
        ("", "FormatKt"),
        ('@file:JvmName("Texts")\n', "Texts"),
        ('@file:[JvmMultifileClass JvmName("Texts")]\n', "Texts"),
        ('@file:[\n    JvmMultifileClass\n    JvmName("Texts")\n]\n', "Texts"),
        ('@file:Suppress("X", "Y") @file:JvmName("Texts")\n', "Texts"),
        ('@file:Suppress("X")\n\n@file:JvmName(name = "Texts")\n', "Texts"),
    ],
)
def test_java_reaches_the_class_a_kotlin_file_is_named(
    tmp_path: Path, header: str, name: str, imported: str
) -> None:
    files = {
        "com/shop/Format.kt": f"{header}package com.shop\nval limit = 1\n",
        "com/shop/Other.kt": "package com.shop\nval other = 1\n",
        "app/Main.java": (
            f"package app;\n{imported.format(name=name)}\n"
            f"class Main {{ int x = {name}.getLimit(); }}\n"
        ),
    }
    assert _linked(tmp_path, files, "app/Main.java") == {"com/shop/Format.kt"}


def test_a_function_annotation_does_not_name_the_file(tmp_path: Path) -> None:
    files = {
        "com/shop/Format.kt": (
            '@file:Suppress("X")\npackage com.shop\n@JvmName("Texts")\nfun pretty() = 1\n'
        ),
        "app/Main.java": "package app;\nimport com.shop.FormatKt;\nclass Main {}\n",
    }
    assert _linked(tmp_path, files, "app/Main.java") == {"com/shop/Format.kt"}


@pytest.mark.parametrize(
    ("body", "name"), [("val limit = 1", "com.shop.FormatKt"), ("class Format", "com.shop")]
)
def test_only_a_kotlin_file_with_top_level_members_has_a_file_class(body: str, name: str) -> None:
    assert jvm_module_name("com/shop/Format.kt", f"package com.shop\n{body}\n") == name


def test_a_package_word_in_a_comment_does_not_name_the_package(tmp_path: Path) -> None:
    files = {
        "com/shop/Order.java": (
            "/*\n * Licence.\n package private types only\n */\n"
            "package com.shop;\npublic class Order {}\n"
        ),
        "app/Main.java": "package app;\nimport com.shop.*;\nclass Main { Order order; }\n",
    }
    assert _linked(tmp_path, files, "app/Main.java") == {"com/shop/Order.java"}
