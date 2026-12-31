"""An updated graph equals a full build when Svelte components change what others see."""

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

_MANIFEST = '{"name": "app", "devDependencies": {"@sveltejs/kit": "2", "svelte": "5"}}'

_APP = {
    "package.json": _MANIFEST,
    "src/lib/Dialog.svelte": (
        '<script module lang="ts">\n  export function open() { return 1; }\n</script>\n'
        '<script lang="ts">\n  import Icon from "./Icon.svelte";\n  export let title = "";\n</script>\n'
        "<Icon name={title} />\n"
    ),
    "src/lib/Icon.svelte": "<script>\n  export let name;\n</script>\n<i>{name}</i>\n",
    "src/lib/index.ts": (
        "export { default as Dialog, open, close } from './Dialog.svelte';\n"
        "export { default as Icon } from './Icon.svelte';\n"
        "export * from './stores';\n"
    ),
    "src/lib/stores.ts": "export function track() { return 0; }\nexport const count = make();\n",
    # Reaches the component's functions through the barrel, one of them not there yet.
    "src/lib/boot.ts": (
        "import { Dialog, close, open } from './index';\n"
        "export function boot() { open(); close(); return new Dialog({}); }\n"
    ),
    "src/routes/+layout.svelte": '<script>\n  import { Dialog } from "$lib";\n</script>\n<Dialog /><slot />\n',
    "src/routes/+page.svelte": (
        '<script lang="ts">\n  import { Icon, count, track } from "$lib";\n'
        '  import Late from "$lib/Late.svelte";\n</script>\n'
        '<Icon name="x" on:click={() => track()} />{$count}<Late />\n'
    ),
    "src/routes/+page.ts": 'import { track } from "$lib/stores";\nexport const load = () => track();\n',
    # Names components it never imports.
    "src/routes/about/+page.svelte": "<Banner /><Über />\n",
}

_OPEN = "  export function open() { return 1; }\n"
_QUEUE = "  export class Queue { open() { return 2; } }\n"
_MODULE = '<script module lang="ts">\n%s</script>\n'
_INSTANCE = '<script lang="ts">\n  function open() { return 3; }\n</script>\n'
_CALLS = 'import { open } from "%s";\nexport function go() { open(); }\n'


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
            _swapped("src/lib/Dialog.svelte", "return 1; }", "return 1; }\n  export function close() {}"),
            {"src/lib/boot.ts"},
            id="module-script-gains-an-imported-name",
        ),
        pytest.param(
            _swapped("src/lib/Dialog.svelte", "function open()", "function show()"),
            {"src/lib/boot.ts"},
            id="module-script-loses-an-imported-name",
        ),
        pytest.param(
            _swapped("src/lib/Dialog.svelte", "<Icon name={title} />", "<p>{title}</p>"),
            set(),
            id="component-used-only-in-the-markup-is-dropped",
        ),
        pytest.param(
            _swapped("src/lib/stores.ts", "function track()", "function follow()"),
            {"src/routes/+page.svelte", "src/routes/+page.ts"},
            id="a-script-a-component-calls-is-renamed",
        ),
        pytest.param(
            _swapped("src/lib/index.ts", "default as Icon", "default as Mark"),
            {"src/routes/+page.svelte"},
            id="barrel-renames-a-component",
        ),
        pytest.param(
            {"src/lib/Late.svelte": "<p>late</p>\n"},
            {"src/routes/+page.svelte"},
            id="an-imported-component-appears",
        ),
        pytest.param(
            {"src/lib/Banner.svelte": "<p>hi</p>\n"},
            {"src/routes/about/+page.svelte"},
            id="a-component-used-without-an-import-appears",
        ),
        pytest.param(
            {"src/lib/Über.svelte": "<p>hi</p>\n"},
            {"src/routes/about/+page.svelte"},
            id="a-component-with-a-name-outside-ascii-appears",
        ),
        pytest.param(
            {"src/lib/Icon.svelte": None},
            {"src/lib/Dialog.svelte", "src/lib/index.ts", "src/routes/+page.svelte"},
            id="a-component-is-removed",
        ),
        pytest.param(
            {"src/lib/Icon.svelte": None, "src/lib/icons/Icon.svelte": _APP["src/lib/Icon.svelte"]},
            {"src/lib/Dialog.svelte", "src/lib/index.ts", "src/routes/+page.svelte"},
            id="a-component-moves",
        ),
        pytest.param(
            {"src/routes/blog/+page.svelte": '<script>\n  import { Icon } from "$lib";\n</script>\n<Icon />\n'},
            set(),
            id="a-page-is-added",
        ),
        pytest.param({"src/routes/+layout.svelte": None}, set(), id="a-layout-is-removed"),
        pytest.param(
            {"src/routes/blog/+layout.svelte": "<slot />\n", "src/routes/blog/+layout.ts": "export const ssr = false;\n"},
            set(),
            id="a-layout-is-added",
        ),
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


@pytest.mark.parametrize("caller", ["src/use.ts", "src/Use.svelte"])
@pytest.mark.parametrize(
    ("path", "before", "after"),
    [
        pytest.param("src/Box.svelte", _MODULE % (_OPEN + _QUEUE), _MODULE % (_QUEUE + _OPEN), id="in-one-script"),
        pytest.param("src/Box.svelte", _MODULE % _OPEN + _INSTANCE, _INSTANCE + _MODULE % _OPEN, id="two-scripts"),
        pytest.param(
            "src/Hub.svelte",
            _MODULE % "  export * from './a';\n  export * from './b';\n",
            _MODULE % "  export * from './b';\n  export * from './a';\n",
            id="star-exports",
        ),
    ],
)
def test_a_new_order_in_a_component_patches_to_the_full_graph(
    path: str, before: str, after: str, caller: str, tmp_path: Path
) -> None:
    calls = _CALLS % f"./{Path(path).name}"
    if caller.endswith(".svelte"):
        calls = f'<script lang="ts">\n{calls}</script>\n'
    tree = {"src/a.ts": _OPEN, "src/b.ts": _OPEN, caller: calls}
    repo = PatchedRepo(tmp_path, {**tree, path: before})
    for text in (after, before):
        plan, wrong, _ = repo.update({**tree, path: text})
        assert plan.eligible, plan.reason
        assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize(
    ("ext", "script"),
    [("svelte", "<script>\n%s</script>\n"), ("astro", "---\n%s---\n"), ("ts", "%s")],
)
def test_a_method_between_underscores_is_a_name_like_any_other(
    ext: str, script: str, tmp_path: Path
) -> None:
    """Python alone calls ``__probe__`` with no call that writes the name."""
    files = {
        f"src/Helpers.{ext}": script % "export function __probe__() { return 1; }\n",
        f"src/Page.{ext}": script % "const value = __probe__();\n",
        f"src/Other.{ext}": script % "export class Rival {}\n",
    }
    rival = {f"src/Other.{ext}": script % "export class Rival { __probe__() { return 2; } }\n"}
    repo = PatchedRepo(tmp_path, files)
    for step in ({**files, **rival}, files):
        plan, wrong, _ = repo.update(step)
        assert plan.eligible, plan.reason
        assert not wrong, "\n".join(wrong)


def test_a_word_of_the_markup_reaches_nothing(tmp_path: Path) -> None:
    """``track`` stands in the text and in a comment of the page, and names nothing there."""
    page = {"src/routes/notes/+page.svelte": "<!-- track --><p class='track'>track the stores</p>\n"}
    files = {**_APP, **page}
    repo = PatchedRepo(tmp_path, files)
    renamed = _swapped("src/lib/stores.ts", "function track()", "function follow()")
    plan, wrong, _ = repo.update({**files, **renamed})
    assert plan.eligible, plan.reason
    assert not wrong, "\n".join(wrong)
    assert page.keys().isdisjoint(plan.scope)


def test_a_new_page_reaches_no_other_page(tmp_path: Path) -> None:
    """Every page is a component called ``page``; declaring the name is not looking it up."""
    repo = PatchedRepo(tmp_path, _APP)
    page = "src/routes/blog/+page.svelte"
    plan, wrong, _ = repo.update({**_APP, page: _APP["src/routes/+page.svelte"]})
    assert not wrong, "\n".join(wrong)
    assert plan.scope == (page,)


def test_no_resolver_reads_the_text_of_a_component(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A patch looks for names in the parse of a component, so its text must decide nothing.

    It may decide what stays inside the file: whether a function calls itself.
    """
    from repowise.core.ingestion.call_receiver_typing import ReceiverTypingMixin
    from repowise.core.ingestion.graph import GraphBuilder
    from repowise.core.pipeline.incremental import build_repo_graph

    write_files(tmp_path, _APP)
    read = graph_of(build_repo_graph(tmp_path, [], collect_sources=True)[2])
    given = GraphBuilder.set_source_map

    def without_components(self: GraphBuilder, sources: dict[str, bytes] | None) -> None:
        given(self, {p: b"\n" if p.endswith(".svelte") else s for p, s in (sources or {}).items()})

    text_of = ReceiverTypingMixin._text_of
    monkeypatch.setattr(GraphBuilder, "set_source_map", without_components)
    monkeypatch.setattr(
        ReceiverTypingMixin, "_text_of", lambda self, p: "" if p.endswith(".svelte") else text_of(self, p)
    )
    assert not differences(graph_of(build_repo_graph(tmp_path, [], collect_sources=True)[2]), read)
