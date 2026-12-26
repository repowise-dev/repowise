"""Tests for the Alpine.js dynamic-hint extractor."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion.dynamic_hints.alpine import AlpineDynamicHints


class TestAlpineDynamicHints:
    def test_resolves_data_registration_to_defining_file(self, tmp_path: Path) -> None:
        (tmp_path / "data").mkdir()
        (tmp_path / "data" / "explorer.js").write_text(
            "export default function explorer() { return {}; }\n"
        )
        (tmp_path / "index.js").write_text(
            "import explorer from './data/explorer.js'\n"
            "Alpine.data('explorer', explorer)\n"
        )
        edges = AlpineDynamicHints().extract(tmp_path)
        assert any(
            e.source == "index.js"
            and e.target == "data/explorer.js"
            and e.edge_type == "dynamic_uses"
            for e in edges
        )

    def test_resolves_store_magic_directive(self, tmp_path: Path) -> None:
        (tmp_path / "search.js").write_text("export const searchStore = {}\n")
        (tmp_path / "clip.js").write_text("function clipboard() {}\n")
        (tmp_path / "tip.js").write_text("const tooltip = () => {}\n")
        (tmp_path / "boot.js").write_text(
            "Alpine.store('search', searchStore)\n"
            "Alpine.magic('clipboard', clipboard)\n"
            "Alpine.directive('tooltip', tooltip)\n"
        )
        targets = {e.target for e in AlpineDynamicHints().extract(tmp_path)}
        assert {"search.js", "clip.js", "tip.js"} <= targets

    def test_inline_handler_emits_no_edge(self, tmp_path: Path) -> None:
        # An inline arrow/object literal has no identifier to resolve.
        (tmp_path / "x.js").write_text("Alpine.data('x', () => ({ open: false }))\n")
        assert AlpineDynamicHints().extract(tmp_path) == []

    def test_unknown_identifier_emits_no_edge(self, tmp_path: Path) -> None:
        # Registration references a symbol defined nowhere in the repo.
        (tmp_path / "x.js").write_text("Alpine.data('x', someExternal)\n")
        assert AlpineDynamicHints().extract(tmp_path) == []

    def test_skips_node_modules(self, tmp_path: Path) -> None:
        nm = tmp_path / "node_modules" / "pkg"
        nm.mkdir(parents=True)
        (nm / "thing.js").write_text("function thing() {}\n")
        (nm / "reg.js").write_text("Alpine.data('thing', thing)\n")
        assert AlpineDynamicHints().extract(tmp_path) == []


def _links(root: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return {(e.source, e.target) for e in AlpineDynamicHints().extract(root)}


class TestSameNameIsNotALink:
    def test_views_registering_their_own_component(self, tmp_path: Path) -> None:
        view = (
            "import Alpine from 'alpinejs';\n"
            "function component() {\n  return {};\n}\n"
            "document.addEventListener('alpine:init', () => {\n"
            "  Alpine.data('%s', component);\n});\n"
        )
        files = {f"views/{name}.js": view % name for name in ("lists", "logs", "forms")}
        assert _links(tmp_path, files) == set()

    @pytest.mark.parametrize("other", ["  const {} = 1;\n", "const {} = 1;\n"])
    @pytest.mark.parametrize(
        ("name", "registers"),
        [
            ("count", 'load().then(r => {\n  let count = r.n;\n  Alpine.store("n", count);\n});\n'),
            ("count", 'on(count => {\n  Alpine.store("n", count);\n});\n'),
            ("data", 'function show(kind, data = null) {\n  Alpine.store("toast", data);\n}\n'),
            ("data", 'const show = (data) => {\n  Alpine.store("toast", data);\n};\n'),
            ("data", 'const { data } = window.page;\nAlpine.store("toast", data);\n'),
        ],
    )
    def test_a_local_value(self, tmp_path: Path, other: str, name: str, registers: str) -> None:
        graph = f"function draw() {{\n{other.format(name)}}}\n"
        assert _links(tmp_path, {"notify.js": registers, "graph.js": graph}) == set()

    def test_an_imported_name_links_only_to_its_module(self, tmp_path: Path) -> None:
        files = {
            "app.js": (
                "import richText from './components/rich-text.js';\n"
                "import persist from '@alpinejs/persist';\n"
                "Alpine.data('richText', richText);\nAlpine.magic('persist', persist);\n"
            ),
            "components/rich-text.js": "export default function richText() {}\n",
            "maps/editor.js": "const richText = 1;\n",
            "lib/persist.js": "export function persist() {}\n",
        }
        assert _links(tmp_path, files) == {("app.js", "components/rich-text.js")}

    @pytest.mark.parametrize(
        ("app", "more"),
        [
            # A parameter hides the import.
            ("import menu from './menu'\nfunction f(menu) {\n  %s\n}\n", {}),
            ("import * as menu from './ui'\n%s\n", {"ui.js": "export const a = 1\n"}),
            ("import menu from 'menu.js'\n%s\n", {}),
            ("function f(menu) {\n  %l\n}\nf(make(1, menu))\n", {}),
            ("const menu = import.meta.env.MENU\n%s\n", {}),
            ("// Alpine.data('menu', menu)\n", {}),
            # The barrel exports another module's definition, not its own private one.
            (
                "import { menu } from './ui'\n%s\n",
                {
                    "ui.js": "const menu = 1\nexport { menu } from './real'\n",
                    "real.js": "export { nav as menu }\nfunction nav() {}\n",
                },
            ),
        ],
    )
    def test_another_meaning_in_the_registering_file(
        self, tmp_path: Path, app: str, more: dict[str, str]
    ) -> None:
        app = app.replace("%s", "Alpine.data('menu', menu)")
        app = app.replace("%l", "Alpine.data(\n    'menu',\n    menu,\n  )")
        files = {"app.js": app, "menu.js": "function menu() {}\n", **more}
        assert _links(tmp_path, files) & {("app.js", "menu.js"), ("app.js", "ui.js")} == set()

    def test_a_global_two_scripts_define(self, tmp_path: Path) -> None:
        files = {
            "app.js": "Alpine.data('menu', menu)\n",
            "a.js": "function menu() {}\n",
            "b.js": "function menu() {}\n",
        }
        assert _links(tmp_path, files) == set()

    def test_what_no_other_file_can_name(self, tmp_path: Path) -> None:
        files = {
            "app.js": "Alpine.data('menu', menu)\n",
            "private.js": "import x from './x'\nfunction menu() {}\n",
            "nested.js": "(function () {\nfunction menu() {}\n})()\n",
            "tests/menu.test.js": "function menu() {}\n",
        }
        assert _links(tmp_path, files) == set()


class TestReachableDefinitions:
    @pytest.mark.parametrize(
        ("binding", "more"),
        [
            ("import { menu } from './ui/menu'", {}),
            ("import menu from './ui/menu.js?v=2'", {}),
            ("import {\n  open, // first\n  menu,\n} from './ui/menu.js'", {}),
            ("import menu from '@/ui/menu'", {}),
            ("import menu from '$ui/menu'", {}),
            ("const { menu } = require('./ui/menu')", {}),
            ("const { menu } = await import('./ui/menu.js')", {}),
            ("const menu = (await import('./ui/menu.js')).default", {}),
            ("import { menu } from './ui/menu'", {"ui/menu/index.js": "export const menu = 1\n"}),
            (
                "import { menu } from './ui'",
                {
                    "ui/index.js": "export * from './menu'\nexport * from './chart'\n",
                    "ui/chart.js": "function menu() {}\nexport const chart = 1\n",
                },
            ),
            ("import { menu } from './ui'", {"ui/index.js": "export { menu } from './menu'\n"}),
            ("import { menu } from './ui'", {"ui/index.js": "export * from './menu'\n"}),
            (
                "import { menu } from './ui'",
                {"ui/index.js": "export { default as menu } from './menu'\n"},
            ),
            (
                "import { menu } from './ui'",
                {"ui/index.js": "import { menu as m } from './menu'\nexport { m as menu }\n"},
            ),
            # Star exports that lead back to each other end.
            (
                "import { menu } from './ui'",
                {
                    "ui/index.js": "export * from './loop'\nexport * from './menu'\n",
                    "ui/loop.js": "export * from './index'\n",
                },
            ),
        ],
    )
    def test_imports(self, tmp_path: Path, binding: str, more: dict[str, str]) -> None:
        files = {
            "app.js": f"{binding}\nAlpine.data('menu', menu)\n",
            "ui/menu.js": "export function menu() {}\nexport default menu\n",
            "other.js": "function menu() {}\n",
            **more,
        }
        assert _links(tmp_path, files) == {("app.js", "ui/menu.js")}

    def test_an_alias_two_apps_share(self, tmp_path: Path) -> None:
        app = "import menu from '@/ui/menu'\nAlpine.data('menu', menu)\n"
        menu = "export default function menu() {}\n"
        files = {f"{d}/src/{f}": t for d in "ab" for f, t in (("app.js", app), ("ui/menu.js", menu))}
        assert _links(tmp_path, files) == {
            ("a/src/app.js", "a/src/ui/menu.js"),
            ("b/src/app.js", "b/src/ui/menu.js"),
        }

    @pytest.mark.parametrize(
        "app",
        [
            "if (menu) {\n  Alpine.data('menu', menu)\n}\n",
            "function toggle(menu) {}\nAlpine.data('menu', menu)\n",
            "function open(el, menu = null) {}\nAlpine.data('menu', menu)\n",
            "Alpine.data('menu', menu); on((menu) => { Alpine.data('m', menu) })\n",
            "Alpine.data(\n  'menu',\n  menu,\n)\nfunction f() {\n  const menu = 1\n  g(menu)\n}\n",
            "// const menu is in menu.js\nAlpine.data('menu', menu)\n",
        ],
    )
    @pytest.mark.parametrize(
        "menu",
        [
            "function menu() {}\n",
            "  function menu() {}\n",
            "const menu = make(), helper = require('./helper')\n",
        ],
    )
    def test_a_global_of_one_script(self, tmp_path: Path, app: str, menu: str) -> None:
        files = {
            "app.js": app,
            "menu.js": menu,
            "chart.js": "function draw() {\n  const menu = 1\n}\n",
            "widget.js": "export function menu() {}\n",
        }
        assert _links(tmp_path, files) == {("app.js", "menu.js")}


_MENU = "function menu() {}\n"
_REGISTERS = "Alpine.data('menu', menu)\n"


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        pytest.param(
            {"app.js": "Alpine.start()\n", "menu.js": _MENU},
            {"app.js": _REGISTERS},
            {("app.js", "menu.js")},
            id="registration-added",
        ),
        pytest.param(
            {"app.js": _REGISTERS, "menu.js": _MENU},
            {"app.js": _MENU + _REGISTERS},
            set(),
            id="registering-file-defines-it",
        ),
        pytest.param(
            {"app.js": _REGISTERS, "menu.js": _MENU},
            {"nav.js": _MENU},
            set(),
            id="second-definition-added",
        ),
        pytest.param(
            {"app.js": _REGISTERS, "menu.js": _MENU, "nav.js": _MENU},
            {"menu.js": None},
            {("app.js", "nav.js")},
            id="second-definition-removed",
        ),
        pytest.param(
            {"app.js": _REGISTERS, "menu.js": _MENU},
            {"menu.js": "function draw() {\n  const menu = 1\n}\n"},
            set(),
            id="definition-becomes-local",
        ),
    ],
)
def test_an_update_equals_a_fresh_index(
    tmp_path: Path, before: dict[str, str], after: dict[str, str | None], expected: set
) -> None:
    from repowise.core.pipeline.incremental import build_repo_graph
    from tests.unit.pipeline.test_incremental_graph_patch import (
        _assert_equals_full,
        _patched,
        _seed_rows,
        _write,
    )

    tree = tmp_path / "repo"
    _write(tree, before)
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    for rel, text in after.items():
        if text is None:
            (tree / rel).unlink()
        else:
            _write(tree, {rel: text})

    patched = _patched(tree, seed)

    links = {
        (u, v)
        for u, v, data in patched.graph().edges(data=True)
        if data.get("hint_source") == "alpine:register"
    }
    assert links == expected
    _assert_equals_full(tree, patched, tmp_path)
