"""An edit of a TypeScript file reaches the files whose typed calls rest on what it changed."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit._graph_edits import _files
from tests.unit._graph_parity import PatchedRepo, parse_in_process

_CHAIN = _files("""
=== src/types.ts
export class Foo { run() { return 1; } }
export class Bar { run() { return 2; } }
=== src/types2.ts
export class Foo { run() { return 3; } }
=== src/deep.ts
import { Bar } from './types';
import { Foo } from './types';
export const limit = new Foo();
export const table = { item: new Foo(), more: () => new Bar() };
export interface Held { value: Foo }
export class Holder { spare = new Foo(); }
export function deepest() { const made = new Foo(); return made; }
=== src/middle.ts
import * as deep from './deep';
export const middle = () => deep.deepest();
export const atLimit = () => deep.limit;
export const tabled = () => deep.table;
export const held = (h: deep.Held) => h;
export const holder = () => new deep.Holder();
=== src/index.ts
export * from './middle';
=== src/use.ts
import { atLimit, held, holder, middle, tabled } from './index';
export function useMade() { middle().run(); }
export function useLimit() { atLimit().run(); }
export function useTable() { tabled().item.run(); }
export function useValues() { Object.values(tabled()).map((v) => v); }
export function useHeld(x: any) { held(x).value.run(); }
export function useHolder() { holder().spare.run(); }
=== src/apart.ts
export function apart(text: string) { return text; }
""")


@pytest.fixture(autouse=True)
def _no_parse_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    parse_in_process(monkeypatch)


def _check(tmp_path: Path, files: dict[str, str], edits: dict[str, str]) -> set[str]:
    """The files the update redid, once it equals the full build and patched."""
    repo = PatchedRepo(tmp_path, files)
    plan, wrong, moved = repo.update({**files, **edits})
    assert plan.eligible, plan.reason
    assert not wrong, "\n".join(wrong)
    assert "src/use.ts" in moved, "the edit must move a file it does not touch"
    return set(plan.scope)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param("made = new Foo()", "made = new Bar()", id="what a function returns"),
        pytest.param("limit = new Foo()", "limit = new Bar()", id="what a constant holds"),
        pytest.param("item: new Foo()", "item: new Bar()", id="what an object holds"),
        pytest.param("value: Foo", "value: Bar", id="how a property is typed"),
        pytest.param("spare = new Foo()", "spare = new Bar()", id="what a field starts with"),
        pytest.param("{ Foo } from './types'", "{ Foo } from './types2'", id="where a name is from"),
    ],
)
def test_an_edit_reaches_a_caller_three_files_away(tmp_path: Path, old: str, new: str) -> None:
    edited = {"src/deep.ts": _CHAIN["src/deep.ts"].replace(old, new)}
    assert "src/apart.ts" not in _check(tmp_path, _CHAIN, edited)


_MISSES = _files("""
=== src/base.ts
export class Base { save() { return 1; } }
=== src/child.ts
import { Base } from './base';
export class Child extends Base {}
=== src/kit.ts
export interface Kit { a: Base }
import { Base } from './base';
=== src/first.ts
export function ping() { return 1; }
=== src/second.ts
export function pong() { return 2; }
=== src/both.ts
export * from './first';
export * from './second';
=== src/use.ts
import { Child } from './child';
import { late, ping } from './both';
import { gone } from './gone';
import type { Kit } from './kit';
export function useChild() { new Child().save(); }
export function useLate() { late(); ping(); }
export function useFile() { gone(); }
export function useAll(kit: Kit) { Object.values(kit).map((v) => v.save()); }
""")


@pytest.mark.parametrize(
    "edits",
    [
        pytest.param(
            {"src/child.ts": _MISSES["src/child.ts"].replace("{}", "{ save() { return 3; } }")},
            id="a nearer class declares the method",
        ),
        pytest.param(
            {"src/second.ts": "export function late() { return 2; }\n"}, id="a star passes the name on"
        ),
        pytest.param({"src/gone.ts": "export function gone() {}\n"}, id="the file is there"),
        pytest.param(
            {"src/kit.ts": _MISSES["src/kit.ts"].replace("a: Base", "a: Base; b: string")},
            id="an interface gets a property",
        ),
    ],
)
def test_what_was_looked_for_in_vain_is_found_once_it_is_there(
    tmp_path: Path, edits: dict[str, str]
) -> None:
    _check(tmp_path, _MISSES, edits)


_BARREL = _files("""
=== src/types.ts
export class Foo { run() { return 1; } }
export class Bar { run() { return 2; } }
=== src/kit/early.ts
export const nothing = 1;
=== src/kit/made.ts
import { Foo } from '../types';
export function make() { return new Foo(); }
function hidden() { return new Foo(); }
class Inside { run() { return 3; } }
=== src/kit/nested/first.ts
import { Foo } from '../../types';
export function nested() { return new Foo(); }
=== src/kit/nested/second.ts
import { Bar } from '../../types';
export function deep() { return new Bar(); }
=== src/kit/nested/index.ts
export * from './first';
=== src/kit/index.ts
export * from './early';
export * from './made';
export * from './nested';
export * from './later';
=== src/use.ts
import { deep, hidden, Inside, late, make, nested } from './kit';
export function useMake() { make().run(); }
export function useNested() { nested().run(); }
export function useDeep() { deep().run(); }
export function useLate() { late().run(); }
export function useHidden() { hidden().run(); }
export function useInside() { new Inside().run(); }
""")
_GIVES_BAR = "import { Bar } from '../types';\nexport function %s() { return new Bar(); }\n"


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        pytest.param("early", None, _GIVES_BAR % "late", id="a module declares the name"),
        pytest.param("later", None, _GIVES_BAR % "late", id="the file of a star is there"),
        pytest.param("made", "function make", "function other", id="a module no longer declares it"),
        pytest.param("early", None, _GIVES_BAR % "make", id="a module before it declares the name too"),
        pytest.param("made", "function hidden", "export function hidden", id="a function is exported"),
        pytest.param("made", "class Inside", "export class Inside", id="a class is exported"),
        pytest.param("made", "export function make", "function make", id="it is no longer exported"),
        pytest.param(
            "nested/index", None, "export * from './first';\nexport * from './second';\n", id="a star more"
        ),
        pytest.param("nested/index", None, "export const none = 1;\n", id="a star less"),
        pytest.param("nested/index", "./first", "./second", id="a star leads elsewhere"),
        pytest.param(
            "index", "export * from './early';", _GIVES_BAR % "make", id="an export of the barrel hides a star"
        ),
        pytest.param(
            "index",
            "export * from './early';",
            "export { deep as make } from './nested/second';",
            id="a named export of the barrel hides a star",
        ),
    ],
)
def test_a_change_behind_a_barrel_reaches_who_asked_it(
    tmp_path: Path, path: str, old: str | None, new: str
) -> None:
    file = f"src/kit/{path}.ts"
    _check(tmp_path, _BARREL, {file: _BARREL[file].replace(old, new) if old else new})
