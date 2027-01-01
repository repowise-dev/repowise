"""An updated graph equals a full build when Astro components change what others see."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit._graph_parity import (
    PatchedRepo,
    differences,
    graph_of,
    parse_in_process,
    write_files,
)

_CONFIG = "import { defineConfig } from 'astro/config';\nexport default defineConfig({ %s });\n"
_ICON = "---\nconst { name } = Astro.props;\n---\n<i>{name}</i>\n"
_TABS = "<slot />\n"

_APP = {
    "package.json": '{"name": "site", "dependencies": {"astro": "5"}}',
    "astro.config.mjs": _CONFIG % "publicDir: './public'",
    "src/components/Card.astro": (
        "---\nimport Icon from './icon-mark.astro';\nimport { track } from '../lib';\n"
        "export interface Props { title: string }\nconst n = track();\n---\n<Icon /><p>{n}</p>\n"
    ),
    # Written ``<IconMark />`` where nothing imports it, and ``<Tabs />`` for the folder.
    "src/components/icon-mark.astro": _ICON,
    "src/components/tabs/index.astro": _TABS,
    "src/lib/index.ts": (
        "export * from './stores';\nexport { default as Card } from '../components/Card.astro';\n"
    ),
    "src/lib/stores.ts": "export function track() { return 0; }\nexport const count = make();\n",
    "src/lib/render.ts": (
        "import { Card } from './index';\nimport type { Props } from '../components/Card.astro';\n"
        "export function render(p: Props) { return Card(p); }\n"
    ),
    "src/scripts/menu.ts": "export function menu() { return 1; }\n",
    "src/layouts/Base.astro": (
        "---\nimport Tabs from '../components/tabs/index.astro';\n---\n"
        "<script is:inline src='/app.js'></script><script is:inline src='/site/late.js'></script>\n"
        "<script src='../scripts/menu.ts'></script>\n"
        "<script>\n  import { track } from '../lib/stores';\n  track();\n</script>\n<Tabs /><slot />\n"
    ),
    "src/pages/index.astro": (
        "---\nimport Base from '../layouts/Base.astro';\nimport { Card, count } from '../lib';\n"
        "import Late from '../components/Late.astro';\n---\n"
        "<Base><Card title='a' />{count}<Late /></Base>\n"
    ),
    # Names components it never imports.
    "src/pages/about.astro": "<Banner /><IconMark />\n",
    "src/content/post.mdx": "import Soon from '../components/Soon.astro';\n\n<Soon />\n",
    "public/app.js": "export function boot() {}\n",
    "static/app.js": "export function other() {}\n",
    # Served only where the config makes ``site`` the source directory.
    "site/late.js": "export function late() {}\n",
}


@pytest.fixture(autouse=True)
def _no_parse_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    parse_in_process(monkeypatch)


def _swapped(path: str, old: str, new: str) -> dict[str, str]:
    assert _APP[path].count(old) == 1
    return {path: _APP[path].replace(old, new)}


@pytest.mark.parametrize(
    ("edit", "moved"),
    [
        pytest.param(
            _swapped("src/lib/stores.ts", "function track()", "function follow()"),
            {"src/components/Card.astro", "src/layouts/Base.astro"},
            id="a-script-a-component-calls-is-renamed",
        ),
        pytest.param(
            _swapped("src/components/Card.astro", "<Icon />", ""),
            set(),
            id="component-used-only-in-the-markup-is-dropped",
        ),
        pytest.param(
            _swapped("src/components/Card.astro", "interface Props", "interface Fields"),
            set(),
            id="frontmatter-loses-an-imported-type",
        ),
        pytest.param(
            _swapped("src/lib/index.ts", "default as Card", "default as Tile"),
            {"src/pages/index.astro"},
            id="barrel-renames-a-component",
        ),
        pytest.param(
            {"src/components/icon-mark.astro": None},
            {"src/components/Card.astro", "src/pages/about.astro"},
            id="a-component-with-a-dash-is-removed",
        ),
        pytest.param(
            {"src/components/icon-mark.astro": None, "src/components/x/icon-mark.astro": _ICON},
            {"src/components/Card.astro", "src/pages/about.astro"},
            id="a-component-moves",
        ),
        pytest.param(
            {"src/components/tabs/index.astro": None, "src/components/Tabs.astro": _TABS},
            {"src/layouts/Base.astro"},
            id="a-folder-component-becomes-a-file",
        ),
        pytest.param(
            {"src/components/Late.astro": "<p>late</p>\n"},
            {"src/pages/index.astro"},
            id="an-imported-component-appears",
        ),
        pytest.param(
            {"src/components/Banner.astro": "<p>hi</p>\n"},
            {"src/pages/about.astro"},
            id="a-component-used-without-an-import-appears",
        ),
        pytest.param(
            {"public/app.js": None}, {"src/layouts/Base.astro"}, id="a-served-script-is-removed"
        ),
        pytest.param(
            {"src/scripts/menu.ts": None}, {"src/layouts/Base.astro"}, id="a-bundled-script-is-removed"
        ),
        pytest.param(
            {"astro.config.mjs": _CONFIG % "publicDir: './public', site: 'https://example.com'"},
            set(),
            id="a-config-value-the-build-does-not-read",
        ),
        pytest.param(
            {
                "src/pages/blog/[slug].astro": (
                    "---\nimport { track } from '../../lib/stores';\n"
                    "export function getStaticPaths() { return track(); }\n---\n<p />\n"
                )
            },
            set(),
            id="a-page-is-added",
        ),
        pytest.param({"src/pages/about.astro": None}, set(), id="a-page-is-removed"),
    ],
)
def test_a_component_edit_patches_to_the_full_graph(
    edit: dict[str, str | None], moved: set[str], tmp_path: Path
) -> None:
    repo = PatchedRepo(tmp_path, _APP)
    files = {p: t for p, t in {**_APP, **edit}.items() if t is not None}
    for step in (files, _APP):
        plan, wrong, found = repo.update(step)
        assert plan.eligible, plan.reason
        assert not wrong, "\n".join(wrong)
        assert moved <= found


@pytest.mark.parametrize(
    "config",
    [
        pytest.param(_CONFIG % "publicDir: './static'", id="the-public-directory-moves"),
        pytest.param(
            _CONFIG % "publicDir: './public', srcDir: './site'", id="the-source-directory-moves"
        ),
        # The build reads the config as text, so a comment above the value wins.
        pytest.param(
            "// publicDir: './static',\n" + _APP["astro.config.mjs"], id="a-comment-names-another"
        ),
    ],
)
def test_a_config_edit_the_build_reads_rebuilds(config: str, tmp_path: Path) -> None:
    repo = PatchedRepo(tmp_path, _APP)
    for text in (config, _APP["astro.config.mjs"]):
        plan, wrong, moved = repo.update({**_APP, "astro.config.mjs": text})
        assert plan.reason == "astro.config.mjs: a field the graph build reads changed"
        assert not wrong, "\n".join(wrong)
        assert "src/layouts/Base.astro" in moved


def test_a_component_only_mdx_imports_is_kept_alive(tmp_path: Path) -> None:
    repo = PatchedRepo(tmp_path, _APP)
    soon = "src/components/Soon.astro"
    plan, wrong, _ = repo.update({**_APP, soon: "<p>soon</p>\n"})
    assert plan.eligible, plan.reason
    assert not wrong, "\n".join(wrong)
    assert dict(repo.full[0][soon])["is_reachability_root"]


@pytest.mark.parametrize("caller", ["src/use.ts", "src/Use.astro"])
@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param(
            "export function open() { return 1; }\n",
            "export class Queue { open() { return 2; } }\n",
            id="declarations",
        ),
        pytest.param("export * from './a';\n", "export * from './b';\n", id="star-exports"),
    ],
)
def test_a_new_order_in_the_frontmatter_patches_to_the_full_graph(
    first: str, second: str, caller: str, tmp_path: Path
) -> None:
    calls = "import { open } from './Box.astro';\nexport function go() { open(); }\n"
    calls = f"---\n{calls}---\n" if caller.endswith(".astro") else calls
    opens = "export function open() { return 1; }\n"
    tree = {"src/a.ts": opens, "src/b.ts": opens, caller: calls}
    repo = PatchedRepo(tmp_path, {**tree, "src/Box.astro": f"---\n{first}{second}---\n"})
    for script in (second + first, first + second):
        plan, wrong, _ = repo.update({**tree, "src/Box.astro": f"---\n{script}---\n"})
        assert plan.eligible, plan.reason
        assert not wrong, "\n".join(wrong)


def test_a_word_of_the_markup_reaches_nothing(tmp_path: Path) -> None:
    """``track`` stands in the text, a comment and an expression, and names nothing there."""
    page = {"src/pages/notes.astro": "<!-- track --><p class='track'>track {track()}</p>\n"}
    files = {**_APP, **page}
    repo = PatchedRepo(tmp_path, files)
    renamed = _swapped("src/lib/stores.ts", "function track()", "function follow()")
    plan, wrong, _ = repo.update({**files, **renamed})
    assert plan.eligible, plan.reason
    assert not wrong, "\n".join(wrong)
    assert page.keys().isdisjoint(plan.scope)


def test_no_resolver_reads_the_text_of_a_component(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A patch looks for names in the parse of a component, so its text must decide nothing."""
    from repowise.core.ingestion.call_receiver_typing import ReceiverTypingMixin
    from repowise.core.ingestion.graph import GraphBuilder
    from repowise.core.pipeline.incremental import build_repo_graph

    write_files(tmp_path, _APP)
    read = graph_of(build_repo_graph(tmp_path, [], collect_sources=True)[2])
    given = GraphBuilder.set_source_map

    def without_components(self: GraphBuilder, sources: dict[str, bytes] | None) -> None:
        given(self, {p: b"\n" if p.endswith(".astro") else s for p, s in (sources or {}).items()})

    text_of = ReceiverTypingMixin._text_of
    monkeypatch.setattr(GraphBuilder, "set_source_map", without_components)
    monkeypatch.setattr(
        ReceiverTypingMixin, "_text_of", lambda self, p: "" if p.endswith(".astro") else text_of(self, p)
    )
    assert not differences(graph_of(build_repo_graph(tmp_path, [], collect_sources=True)[2]), read)
