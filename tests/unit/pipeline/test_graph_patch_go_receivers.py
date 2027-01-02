"""A Go edit that moves a receiver's type reaches the calls of the package it types."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit._graph_parity import PatchedRepo, parse_in_process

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


@pytest.mark.parametrize(
    ("declared", "base"),
    [("type A{}B\n", "B"), ("type (\n\tA{}B\n)\n", "B"), ("type A{}error\n", "error")],
    ids=["alone", "grouped", "built-in-name"],
)
@pytest.mark.parametrize("first", [" = ", " "], ids=["alias-first", "defined-first"])
def test_an_alias_made_a_type_of_its_own_moves_the_calls(
    first: str, declared: str, base: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the alias has the methods of its base, and the edit spells no other name."""
    parse_in_process(monkeypatch)
    files = {
        "go.mod": "module example.com/x\n\ngo 1.22\n",
        "types.go": _TYPES.replace("B", base),
        "use.go": "package x\n\n" + _CASES["alias"][1].format(),
    }
    versions = {
        sign: {**files, "decl.go": f"package x\n\n{declared.format(sign)}\nfunc zero() int {{ return 0 }}\n"}
        for sign in (" = ", " ")
    }

    def calls() -> set[str]:
        return {t for s, t in repo.full[1] if s == "use.go::use" and t.startswith("types.go")}

    repo = PatchedRepo(tmp_path, versions[first])
    assert calls() == ({f"types.go::{base}::Run"} if first == " = " else set())
    second = " " if first == " = " else " = "
    _, wrong, _ = repo.update(versions[second])
    assert not wrong
    assert calls() == ({f"types.go::{base}::Run"} if second == " = " else set())

    # An edit beside the declaration is patched.
    body = versions[second]["decl.go"].replace("return 0", "return 1")
    plan, wrong, _ = repo.update({**versions[second], "decl.go": body})
    assert plan.eligible and not wrong
