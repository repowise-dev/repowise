"""Moving declarations around in a file reaches the files whose lookup keeps one of them."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit._graph_parity import PatchedRepo, parse_in_process

_OPEN = "export function open() { return 1; }\n"
_QUEUE = "export class Queue { open() { return 2; } }\n"
_MAKE = "export function constructor() { return 1; }\n"
_MADE = "export class Queue { constructor() {} }\n"
_CALLER = '<script lang="ts">\n  import { constructor, open } from "%s";\n  function go() { open(); constructor(); }\n</script>\n'


@pytest.mark.parametrize("caller", ["Page.svelte", "Page.vue"])
@pytest.mark.parametrize(
    ("files", "path", "swapped"),
    [
        pytest.param(
            {"src/util.ts": _OPEN + _QUEUE, "src/P": "./util"},
            "src/util.ts",
            _QUEUE + _OPEN,
            id="two-symbols-of-one-name",
        ),
        pytest.param(
            {
                "src/a.ts": _OPEN,
                "src/b.ts": _OPEN,
                "src/hub.ts": "export * from './a';\nexport * from './b';\n",
                "src/P": "./hub",
            },
            "src/hub.ts",
            "export * from './b';\nexport * from './a';\n",
            id="two-star-exports",
        ),
        pytest.param(
            {"src/util.ts": _MAKE + _MADE, "src/P": "./util"}, "src/util.ts", _MADE + _MAKE, id="a-constructor"
        ),
        pytest.param(
            {"src/util.ts": _MAKE, "src/P": "./util"}, "src/util.ts", _MAKE + _MADE, id="a-constructor-comes"
        ),
        pytest.param(
            {
                "src/a.ts": _OPEN,
                "src/b.ts": _OPEN,
                "src/hub.ts": "export { open } from './a';\nexport { open } from './b';\n",
                "src/P": "./hub",
            },
            "src/hub.ts",
            "export { open } from './b';\nexport { open } from './a';\n",
            id="two-named-exports",
        ),
    ],
)
def test_a_new_order_updates_to_the_full_graph(
    files: dict[str, str], path: str, swapped: str, caller: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parse_in_process(monkeypatch)
    tree = {p: t for p, t in files.items() if p != "src/P"}
    tree[f"src/{caller}"] = _CALLER % files["src/P"]
    repo = PatchedRepo(tmp_path, tree)

    for step in ({**tree, path: swapped}, tree):
        _, wrong, moved = repo.update(step)
        assert not wrong, "\n".join(wrong)
        assert f"src/{caller}" in moved

_ONE = "export class A { constructor() {} }\n"
_TWO = _ONE + "export class B { constructor() {} }\n"
_BARREL = "export * from './f0';\nexport * from './f1';\n"
_HUB = "".join(f"pub use crate::m{i}::T{i};\n" for i in range(12))


@pytest.mark.parametrize(
    ("path", "before", "after"),
    [
        pytest.param("src/z.ts", _ONE, _TWO, id="a-second-class-with-a-constructor"),
        pytest.param("src/z.ts", None, _TWO, id="a-new-file-with-two-classes"),
        pytest.param("src/barrel.ts", _BARREL, None, id="a-barrel-goes"),
        pytest.param("src/hub.rs", _HUB, _HUB + "pub use crate::m1::f1;\n", id="a-name-more-in-a-hub"),
        pytest.param("src/hub.rs", _HUB, "".join(reversed(_HUB.splitlines(True))), id="a-hub-is-reversed"),
    ],
)
def test_what_is_no_new_order_reaches_no_other_file(
    path: str, before: str | None, after: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parse_in_process(monkeypatch)
    tree = {"Cargo.toml": '[package]\nname = "k"\nversion = "0.1.0"\n'}
    tree["src/lib.rs"] = "mod hub;\n" + "".join(f"mod m{i};\nmod u{i};\n" for i in range(12))
    for i in range(12):
        tree[f"src/m{i}.rs"] = f"pub struct T{i};\npub fn f{i}() {{}}\n"
        tree[f"src/u{i}.rs"] = f"use crate::hub::T{i};\nfn go(t: T{i}) {{}}\n"
        tree[f"src/f{i}.ts"] = f"export function f{i}() {{}}\n"
        tree[f"src/P{i}.svelte"] = (
            f'<script>\n  import {{ f{i} }} from "./f{i}";\n  class L {{ constructor() {{ f{i}(); }} }}\n</script>\n'
        )
    repo = PatchedRepo(tmp_path, {**tree, path: before} if before else tree)

    plan, wrong, _ = repo.update({**tree, path: after} if after else tree)
    assert plan.eligible, plan.reason
    assert not wrong, "\n".join(wrong)
    assert len(plan.scope) <= 1
