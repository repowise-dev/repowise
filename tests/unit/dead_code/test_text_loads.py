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
    return {
        f"{f.file_path}::{f.symbol_name}" if f.symbol_name else f.file_path for f in report.findings
    }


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


def test_a_stapler_adjunct_loads_its_script(tmp_path: Path) -> None:
    files = {
        "core/src/main/resources/lib/form/link.jelly": '<st:adjunct includes="lib.form.link.link"/>',
        "core/src/main/resources/lib/form/link/link.js": _SCRIPT,
    }
    assert "core/src/main/resources/lib/form/link/link.js" not in _dead(tmp_path, files)


def test_a_bare_name_after_a_computed_prefix_is_a_url(tmp_path: Path) -> None:
    files = {
        "core/src/main/resources/template/simple/head.ftl": (
            '<@s.script src="${base}${attributes.staticContentPath}/utils.js" />'
        ),
        "core/src/main/resources/static/utils.js": _SCRIPT,
    }
    assert "core/src/main/resources/static/utils.js" not in _dead(tmp_path, files)


def test_the_source_of_a_minified_build_kept_in_the_repo_is_not_loaded(tmp_path: Path) -> None:
    folder = "src/main/resources/static/libs"
    files = {
        "src/main/resources/templates/page.html": '<script src="/libs/suggest.min.js"></script>',
        f"{folder}/suggest.js": _SCRIPT,
        f"{folder}/suggest.min.js": "var a=1;",
        f"{folder}/picker.js": _SCRIPT,
        "src/main/resources/templates/other.html": '<script src="/libs/picker.min.js"></script>',
    }
    dead = _dead(tmp_path, files)
    assert f"{folder}/suggest.js" in dead
    assert f"{folder}/picker.js" not in dead


def test_a_class_a_config_file_names_is_used(tmp_path: Path) -> None:
    java = "src/main/java/org/acme/chat"

    def cls(name: str) -> str:
        return f"package org.acme.chat;\npublic class {name} {{}}\n"

    files = {
        "src/main/webapp/WEB-INF/applicationContext.xml": (
            '<beans><bean id="rooms" class="org.acme.chat.RoomsAction" scope="prototype"/></beans>'
        ),
        "src/main/resources/app.properties": "filter.class=org.acme.chat.AuthFilter\n",
        f"{java}/RoomsAction.java": cls("RoomsAction"),
        f"{java}/AuthFilter.java": cls("AuthFilter"),
        f"{java}/Leftover.java": cls("Leftover"),
    }
    dead = {d.partition("::")[0] for d in _dead(tmp_path, files)}
    assert dead == {f"{java}/Leftover.java"}


def test_a_descriptor_or_jsp_names_a_class_in_the_default_package(tmp_path: Path) -> None:
    classes = "webapps/examples/WEB-INF/classes"
    files = {
        "webapps/examples/WEB-INF/web.xml": "<servlet><servlet-class>SessionExample</servlet-class></servlet>",
        "webapps/examples/jsp/carts.jsp": '<jsp:useBean id="cart" class="sessions.DummyCart" />',
        f"{classes}/SessionExample.java": "public class SessionExample {}\n",
        f"{classes}/sessions/DummyCart.java": "package sessions;\npublic class DummyCart {}\n",
        f"{classes}/Unused.java": "public class Unused {}\n",
    }
    dead = {d.partition("::")[0] for d in _dead(tmp_path, files)}
    assert dead == {f"{classes}/Unused.java"}


def test_a_commented_out_bean_and_a_same_named_script_load_nothing(tmp_path: Path) -> None:
    files = {
        "src/main/webapp/WEB-INF/beans.xml": '<!-- <bean class="org.acme.Old"/> -->\n<bean class="org.acme.Widget"/>',
        "src/main/java/org/acme/Old.java": "package org.acme;\npublic class Old {}\n",
        "src/main/java/org/acme/Widget.java": "package org.acme;\npublic class Widget {}\n",
        "web/org/acme/Widget.js": _SCRIPT,
    }
    dead = {d.partition("::")[0] for d in _dead(tmp_path, files)}
    assert "src/main/java/org/acme/Old.java" in dead
    assert "web/org/acme/Widget.js" in dead
    assert "src/main/java/org/acme/Widget.java" not in dead


def test_an_unclosed_comment_is_read_in_linear_time() -> None:
    assert page_loads(b"<!--js" * 200_000).paths == set()


def test_a_cc_on_comment_tail_is_no_razor_comment() -> None:
    """``@*/`` ends a JS ``/*@cc_on ... @*/``: the scripts after it still load."""
    page = b'<script>/*@cc_on var ie = true; @*/</script>\n<script src="/js/site.js"></script>\n'
    assert page_loads(page).paths == {"/js/site.js"}


def test_an_opener_nothing_closes_hides_nothing_after_it() -> None:
    page = b'<p>@* draft</p>\n<script src="/js/site.js"></script>\n'
    assert page_loads(page).paths == {"/js/site.js"}
    assert page_loads(b'@* a *@<script src="/js/a.js"></script>').paths == {"/js/a.js"}


@pytest.mark.parametrize(
    "written",
    [
        '<h:outputScript name="js/progress.js" />',
        '<h:outputScript library="js" name="progress.js" target="head"/>',
        "<link href=\"#{resource['js:progress.js']}\"/>",
        '<o:deferredScript library="js" name="progress.js" rendered="#{a > b}"/>',
    ],
)
def test_a_faces_page_loads_a_script_from_its_resources(tmp_path: Path, written: str) -> None:
    script = "src/main/webapp/resources/js/progress.js"
    page = "src/main/webapp/admin/about.xhtml"
    dead = _dead(tmp_path, {page: f"<ui:composition>{written}</ui:composition>", script: _SCRIPT})
    assert script not in dead


@pytest.mark.parametrize(
    "written",
    [
        '<h:outputScript library="vendor" name="progress.js"/>',
        '<ui:param name="progress.js" value="x"/>',
        '<h:outputScript library="#{skin.library}" name="progress.js"/>',
    ],
)
def test_another_library_or_a_parameter_loads_nothing(tmp_path: Path, written: str) -> None:
    script = "src/main/webapp/resources/progress.js"
    page = "src/main/webapp/admin/about.xhtml"
    assert script in _dead(tmp_path, {page: written, script: _SCRIPT})


def test_a_faces_script_without_a_library_sits_in_resources(tmp_path: Path) -> None:
    script = "src/main/resources/META-INF/resources/progress.js"
    page = "src/main/webapp/admin/about.xhtml"
    written = '<h:outputScript name="progress.js"/>'
    assert script not in _dead(tmp_path, {page: written, script: _SCRIPT})


def test_a_faces_tag_is_read_in_linear_time() -> None:
    assert page_loads(b'<h:outputScript name="' * 20_000).paths == set()


@pytest.mark.parametrize(
    ("written", "loaded"),
    [
        ("require(`./handlers/${name}`)", {"alpha"}),
        ("require('./handlers/' + name + '.js')", {"alpha"}),
        ("require('./handlers/' + (name || 'plain') + '.js')", {"alpha"}),
        ("require(`./handlers/al${name}.js`)", {"alpha"}),
        ("import(/* webpackChunkName: 'h' */ `../app/handlers/${name}.js`)", {"alpha"}),
        ("require(path.join(__dirname, 'handlers', name))", {"alpha"}),
        ("require(path.join(__dirname, 'handlers', `${name}.js`))", {"alpha"}),
        ("require(path.join(__dirname, 'handlers', 'al' + name + '.js'))", {"alpha"}),
        ("require(`./handlers/${name}` + '.js')", {"alpha"}),
        ("require(__dirname + '/handlers/' + name)", {"alpha"}),
        ("require(`${__dirname}/handlers/${name}/setup.js`)", {"nested"}),
        ("require(`./${kind}/${name}.js`)", {"alpha", "gamma"}),
        # Not a computed path of this folder, or no load at all.
        ("require('./handlers/' + 'pha.js')", set()),
        ("require(path.join(__dirname, 'handlers', 'user-' + name + '.js'))", set()),
        ("import(`./handlers/${name}.mjs`)", set()),
        ("const example = 'require(`./handlers/${name}`)'", set()),
        ("require(`./handlers/${name}.json`)", set()),
        ("require(name)", set()),
        ("require(`${name}/alpha`)", set()),
        ("// require(`./handlers/${name}`)", set()),
        ("log(`./handlers/${name}`)", set()),
        ("require.main === module; x('./handlers/' + name)", set()),
        # The file's own ``require`` loads nothing, in the scope that declares it.
        ("/* é */ const require = (key) => key; require('./handlers/' + name)", set()),
        ("function require(key) {}\nrequire(`./handlers/${name}`)", set()),
        ("const require = (key) => key; import('./handlers/' + name)", {"alpha"}),
        ("const require = createRequire(__filename); require('./handlers/' + name)", {"alpha"}),
        ("function f() { const require = g; }\nrequire('./handlers/' + name)", {"alpha"}),
        ("function f(require = g) {}\nrequire('./handlers/' + name)", {"alpha"}),
    ],
)
def test_a_file_a_computed_require_can_mean_is_used(
    tmp_path: Path, written: str, loaded: set[str]
) -> None:
    files = {
        "alpha": "app/handlers/alpha.js",
        "nested": "app/handlers/nested/setup.js",
        "gamma": "app/lost/gamma.js",
        "other": "handlers/other.js",
    }
    sources = {path: "export function start() {}\n" for path in files.values()}
    main = f"const path = require('path');\nconst name = process.argv[2];\n{written};\n"
    exports = {f"{path}::start" for path in files.values()}
    assert exports <= _dead(tmp_path, {**sources, "app/main.js": ""})
    dead = _dead(tmp_path, {**sources, "app/main.js": main})
    assert {name for name, path in files.items() if path not in dead} == loaded
    assert exports & dead == {f"{path}::start" for name, path in files.items() if name not in loaded}
