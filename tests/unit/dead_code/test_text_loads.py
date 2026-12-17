"""A script a page loads, or a class a document includes, is used.

Each case runs the whole analysis over a small repository.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.languages.text_loads import page_loads

_SCRIPT = "export function start() {}\nexport function stop() {}\n"
_LOGIN = "src/main/resources/theme/base/login"


def _dead(root: Path, files: dict[str, str]) -> set[str]:
    """Every reported ``file`` and ``file::symbol``."""
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    parser, builder = ASTParser(), GraphBuilder(repo_path=root)
    traverser = FileTraverser(root)
    source_map: dict[str, bytes] = {}
    for info in traverser.traverse():
        source_map[info.path] = Path(info.abs_path).read_bytes()
        builder.add_file(parser.parse_file(info, source_map[info.path]))
    builder.set_source_map(source_map)
    report = DeadCodeAnalyzer(
        builder.build(),
        source_map=source_map,
        repo_root=root,
        unindexed_source_files=traverser.stats.unindexed_source_files(),
    ).analyze({"min_confidence": 0.0})
    return {f"{f.file_path}::{f.symbol_name}" if f.symbol_name else f.file_path for f in report.findings}


@pytest.mark.parametrize(
    ("page", "written"),
    [
        ("page.ftl", 'import { start } from "${url.resourcesPath}/js/auth.js";'),
        ("page.ftl", 'import { start } from ${(url.resourcesPath + "/js/auth.js")?c};'),
        ("page.html", '<script th:src="@{/static/js/auth.js(v=${build})}">start()</script>'),
        ("page.jsp", '<script src="<%= ctx %>/js/auth.js?v=3">start()</script>'),
        ("page.jsp", '<script src="${ctx}/js/auth.min.js">start()</script>'),
        ("page.ftl", 'import { start } from "./resources/js/auth.js";'),
        ("page.jsp", '<!--[if IE]><script src="/js/auth.js">start()</script><![endif]-->'),
    ],
)
def test_a_script_a_page_loads_is_used(tmp_path: Path, page: str, written: str) -> None:
    script = f"{_LOGIN}/resources/js/auth.js"
    dead = _dead(tmp_path, {f"{_LOGIN}/{page}": written, script: _SCRIPT})
    assert script not in dead
    assert f"{script}::start" not in dead
    assert f"{script}::stop" in dead  # no page names it


@pytest.mark.parametrize(
    "written",
    [
        '<%-- <script src="/js/auth.js"> --%>',
        '<#-- <script src="/js/auth.js"> -->',
        '<script src="https://cdn.example.com/js/auth.js">',
        '<script src="/js/auth.json">',
        '<script src="/js/oauth.js">',
        '<suppress files="auth.js" checks="NoHttp" />',
    ],
)
def test_a_comment_or_another_file_loads_nothing(tmp_path: Path, written: str) -> None:
    script = f"{_LOGIN}/resources/js/auth.js"
    assert script in _dead(tmp_path, {f"{_LOGIN}/page.ftl": written, script: _SCRIPT})


def test_the_copy_nearest_the_page_is_the_one_loaded(tmp_path: Path) -> None:
    files = {
        "shop/views/cart.jsp": '<script src="/js/cart.js"></script>',
        "shop/js/cart.js": _SCRIPT,
        "legacy/js/cart.js": _SCRIPT,
    }
    dead = _dead(tmp_path, files)
    assert "shop/js/cart.js" not in dead
    assert "legacy/js/cart.js" in dead


def test_a_computed_name_loads_what_another_file_names(tmp_path: Path) -> None:
    folder = f"{_LOGIN}/resources/js"
    files = {
        f"{_LOGIN}/page.ftl": '<script src="${url.resourcesPath}/js/${key}.js"></script>',
        f"{folder}/numberFormat.js": _SCRIPT,
        f"{folder}/menu-links.js": _SCRIPT,
        "src/main/java/a/Keys.java": 'package a;\nclass Keys { String K = "numberFormat"; }\n',
    }
    dead = _dead(tmp_path, files)
    assert f"{folder}/numberFormat.js" not in dead
    assert f"{folder}/menu-links.js" in dead


def test_a_class_a_document_includes_is_used(tmp_path: Path) -> None:
    java, kotlin = "docs/src/main/java/org/acme/docs", "docs/src/main/kotlin/org/acme/docs"

    def bean(name: str) -> str:
        return f"package org.acme.docs;\npublic class {name} {{}}\n"

    files = {
        "docs/src/docs/io.adoc": (
            "[[io.job-store]]\n= Jobs\n\ninclude-code::custom/MyJob[]\n\n"
            "[source,java]\n----\ninclude::{docs-java}/io/Cache.java[tag=x]\n----\n"
        ),
        f"{java}/io/jobstore/custom/MyJob.java": bean("MyJob"),
        f"{kotlin}/io/jobstore/custom/MyJob.kt": "package org.acme.docs\nclass MyJob\n",
        f"{java}/io/other/MyJob.java": bean("MyJob"),
        f"{java}/io/Cache.java": bean("Cache"),
        f"{java}/io/Left.java": bean("Left"),
    }
    dead = {path.partition("::")[0] for path in _dead(tmp_path, files)}
    assert dead == {f"{java}/io/other/MyJob.java", f"{java}/io/Left.java"}


def test_a_long_run_of_path_characters_is_read_in_linear_time() -> None:
    assert page_loads(b"js" + b"a/" * 500_000).paths == set()
