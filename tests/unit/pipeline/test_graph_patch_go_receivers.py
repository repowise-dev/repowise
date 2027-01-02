"""A Go edit that moves a receiver's type reaches the calls of the package it types."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit._graph_parity import PatchedRepo

_TYPES = (
    "package x\n\ntype B struct{}\n\nfunc (b *B) Run() {}\n\ntype C struct{}\n\nfunc (c *C) Run() {}\n"
)
#: What ``decl.go`` holds, with the type the edit changes in braces, and the calling body.
_CASES = {
    "alias": ("type A = {}\n", "func use(v any) {{\n\tswitch a := v.(type) {{\n\tcase *A:\n\t\ta.Run()\n\t}}\n}}\n"),
    "element": ("type List []*{}\n", "func use(all List) {{\n\tall[0].Run()\n}}\n"),
    "field": ("type Box struct {{\n\titems []*{}\n}}\n", "func use(b *Box) {{\n\tfor _, one := range b.items {{\n\t\tone.Run()\n\t}}\n}}\n"),
    "result": ("func pick() (*{}, error) {{ return nil, nil }}\n", "func use() {{\n\tgot, _ := pick()\n\tgot.Run()\n}}\n"),
    "named-of-named": ("type Inner []*{}\n", "type Outer Inner\n\nfunc use(all Outer) {{\n\tfor _, one := range all {{\n\t\tone.Run()\n\t}}\n}}\n"),
}


@pytest.mark.parametrize("name", _CASES)
def test_a_changed_declaration_moves_the_calls_it_types(name: str, tmp_path: Path) -> None:
    declared, use = _CASES[name]
    files = {
        "go.mod": "module example.com/x\n\ngo 1.22\n",
        "types.go": _TYPES,
        "use.go": "package x\n\n" + use.format(),
    }
    versions = {t: {**files, "decl.go": "package x\n\n" + declared.format(t)} for t in "BC"}
    repo = PatchedRepo(tmp_path, versions["B"])
    for target in "CB":
        _, wrong, _ = repo.update(versions[target])
        assert not wrong
        assert {t for s, t in repo.full[1] if s == "use.go::use" and t.startswith("types.go")} == {
            f"types.go::{target}::Run"
        }


@pytest.mark.parametrize("name", _CASES)
def test_a_second_type_of_the_name_moves_the_calls(name: str, tmp_path: Path) -> None:
    """A type another build declares again makes the receiver's type one of two."""
    declared, use = _CASES[name]
    files = {
        "go.mod": "module example.com/x\n\ngo 1.22\n",
        "types.go": _TYPES,
        "use.go": "package x\n\n" + use.format(),
        "decl.go": "package x\n\n" + declared.format("B"),
    }
    repo = PatchedRepo(tmp_path, files)
    other = {"more_windows.go": "package x\n\ntype B struct{}\n"}
    for update in ({**files, **other}, files):
        _, wrong, _ = repo.update(update)
        assert not wrong
