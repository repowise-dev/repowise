"""An edit to what a Go file declares patches the graph, and the patch equals a full build.

Every case moves an edge of a file nobody edited, which the test asserts: a case
that moves nothing would pass whatever files the patch re-resolved. Each edit is
also undone, so adding and removing are both patched.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit._graph_parity import PatchedRepo, parse_in_process

_REPO = {
    "go.mod": "module example.com/x\n\ngo 1.21\n",
    "kinds.go": (
        "package x\n\ntype Foo struct{}\n\nfunc (f *Foo) Run() {}\n\nfunc (f *Foo) Next() *Bar { return nil }\n\n"
        "type Bar struct{}\n\nfunc (b *Bar) Run() {}\n"
    ),
    "base.go": "package x\n\ntype Base struct{}\n\nfunc (b *Base) Save() {}\n\ntype Other struct{}\n\nfunc (o *Other) Save() {}\n",
    "child.go": "package x\n\ntype Child struct {\n\tBase\n}\n\ntype Grand struct {\n\tChild\n}\n",
    "holder.go": "package x\n\ntype Inner struct {\n\tItem *Foo\n}\n\ntype Holder struct {\n\tMid Inner\n\tKid *Grand\n}\n",
    "make.go": "package x\n\nfunc Make() *Foo { return nil }\n",
    "job.go": "package x\n\ntype Runner interface {\n\tRun()\n}\n\ntype Task interface {\n\tRunner\n}\n",
    "util/util.go": "package util\n\ntype Tool struct{}\n\nfunc (t *Tool) Cut() {}\n\nfunc Clean() {}\n",
    "util/tool.go": "package util\n\nvar Default = &Tool{}\n",
    "cut.go": 'package x\n\nimport "example.com/x/util"\n\nfunc Cut() {\n\tutil.Default.Cut()\n}\n',
    "use.go": (
        'package x\n\nimport "example.com/x/util"\n\n'
        "func Use(h *Holder, r Runner) {\n"
        "\th.Mid.Item.Run()\n\ta := Make()\n\ta.Run()\n\ta.Next().Run()\n\tr.Run()\n"
        "\tutil.Clean()\n\tt := &util.Tool{}\n\tt.Cut()\n}\n"
    ),
    "loose.go": "package x\n\nfunc Loose() {\n\tPing()\n}\n",
    "extra.go": "package x\n\nfunc Ping() {}\n",
    "hub.go": "package x\n\nvar Hub = &Holder{}\n",
    "save.go": "package x\n\nfunc Save() {\n\tHub.Kid.Save()\n}\n",
    "chain.go": "package x\n\nfunc Chain() {\n\tHub.Mid.Item.Run()\n}\n",
}

Edits = dict[str, tuple[str, str] | str | None]


def _applied(files: dict[str, str], edits: Edits) -> dict[str, str]:
    """*files* with each edit: ``(old, new)`` text, a whole new file, or ``None`` to delete."""
    out = dict(files)
    for path, edit in edits.items():
        if edit is None:
            del out[path]
        elif isinstance(edit, str):
            out[path] = edit
        else:
            assert out[path].count(edit[0]) == 1, (path, edit[0])
            out[path] = out[path].replace(*edit)
    return out


#: ``{case: (files beside the repository's, edits)}``
_CASES: dict[str, tuple[dict[str, str], Edits]] = {
    "function renamed": ({}, {"util/util.go": ("func Clean(", "func Scrub(")}),
    "function removed": ({}, {"extra.go": "package x\n"}),
    "method renamed": ({}, {"util/util.go": (") Cut(", ") Slice(")}),
    "method removed": ({}, {"kinds.go": ("func (b *Bar) Run() {}\n", "")}),
    "function moved to a file of the package": (
        {},
        {"extra.go": "package x\n", "base.go": ("type Other", "func Ping() {}\n\ntype Other")},
    ),
    "method moved to a file of the package": (
        {},
        {
            "kinds.go": ("func (f *Foo) Run() {}\n", ""),
            "extra.go": ("func Ping", "func (f *Foo) Run() {}\n\nfunc Ping"),
        },
    ),
    "function moved to another package": (
        {},
        {
            "extra.go": "package x\n",
            "util/util.go": ("func Clean", "func Ping() {}\n\nfunc Clean"),
        },
    ),
    "return type": ({}, {"make.go": ("Make() *Foo", "Make() *Bar")}),
    "method return type": ({}, {"kinds.go": ("Next() *Bar", "Next() *Foo")}),
    "field type": ({}, {"holder.go": ("Item *Foo", "Item *Bar")}),
    "field type two hops up": (
        {},
        {
            "holder.go": ("Mid Inner", "Mid Outer"),
            "extra.go": ("func Ping", "type Outer struct{ Item *Bar }\n\nfunc Ping"),
        },
    ),
    "type of the same name in a second package": (
        {
            "list.go": "package x\n\ntype List []*Foo\n",
            "each.go": "package x\n\nfunc Each(l List) {\n\tfor _, one := range l {\n\t\tone.Run()\n\t}\n}\n",
        },
        {"other/foo.go": "package other\n\ntype Foo struct{}\n\nfunc (f *Foo) Run() {}\n"},
    ),
    "same name in the package": ({}, {"child.go": ("type Grand", "func Ping() {}\n\ntype Grand")}),
    "file added": ({}, {"util/more.go": "package util\n\nfunc More() {}\n"}),
    "file removed": ({}, {"extra.go": None}),
    "file renamed": ({}, {"base.go": None, "roots.go": _REPO["base.go"]}),
    "imported file renamed": ({}, {"util/util.go": None, "util/core.go": _REPO["util/util.go"]}),
    "two files whose edits meet": (
        {},
        {
            "make.go": ("Make() *Foo", "Make() *Other"),
            "base.go": ("func (o *Other) Save() {}", "func (o *Other) Run() {}"),
        },
    ),
    "called from a test file": (
        {"make_test.go": "package x\n\nfunc check() {\n\tMake().Run()\n}\n"},
        {"make.go": ("Make() *Foo", "Make() *Bar")},
    ),
    "receiver type": (
        {},
        {
            "base.go": ("(b *Base) Save", "(b *Other) Save"),
            "kinds.go": ("type Bar", "type Gap struct{}\n\ntype Bar"),
        },
    ),
    "embedded struct swapped": ({}, {"child.go": ("\tBase\n", "\tOther\n")}),
    "embedded struct removed": ({}, {"child.go": ("\tBase\n", "")}),
    "promoted method shadowed": (
        {},
        {"extra.go": ("func Ping", "func (c *Child) Save() {}\n\nfunc Ping")},
    ),
    "promoted field shadowed": (
        {
            "deep.go": "package x\n\ntype Low struct{ Item *Foo }\n\ntype High struct{ Low }\n",
            "top.go": "package x\n\nvar Top = &High{}\n",
            "deeper.go": "package x\n\nfunc Deeper() {\n\tTop.Item.Run()\n}\n",
        },
        {"deep.go": ("struct{ Low }", "struct {\n\tLow\n\tItem *Bar\n}")},
    ),
    "interface gains a method": ({}, {"job.go": ("\tRun()\n", "\tRun()\n\tNext() *Bar\n")}),
    "interface loses a method": (
        {},
        {"job.go": ("\tRun()\n", "\tHalt()\n")},
    ),
    "interface embeds another": (
        {},
        {
            "job.go": ("\tRunner\n", "\tSaver\n"),
            "extra.go": ("func Ping", "type Saver interface{ Save() }\n\nfunc Ping"),
        },
    ),
    "interface becomes a struct": (
        {},
        {
            "job.go": (
                "type Runner interface {\n\tRun()\n}",
                "type Runner struct{}\n\nfunc (r Runner) Run() {}",
            )
        },
    ),
    "package variable": (
        {
            "state.go": "package x\n\nvar Root = &Foo{}\n",
            "second.go": "package x\n\nvar Second = Root\n",
            "far.go": "package x\n\nfunc Far() {\n\tSecond.Run()\n}\n",
        },
        {"state.go": ("&Foo{}", "&Bar{}")},
    ),
    "package renamed": ({}, {"util/util.go": ("package util", "package tools")}),
    "file leaves the package of its siblings": (
        {
            "loose_test.go": "package x\n\nfunc check() {\n\tPing()\n}\n",
            "z_test.go": "package x_test\n",
        },
        {"extra.go": ("package x", "package x_test")},
    ),
    "package renamed in every file": (
        {},
        {
            "util/util.go": ("package util", "package tools"),
            "util/tool.go": ("package util", "package tools"),
        },
    ),
    "package renamed to the import's name": (
        {
            "lib/lib.go": "package old\n\nvar Main = &Tool{}\n\ntype Tool struct{}\n\nfunc (t *Tool) Go() {}\n",
            "call.go": 'package x\n\nimport "example.com/x/lib"\n\nfunc Call() {\n\tlib.Main.Go()\n}\n',
        },
        {"lib/lib.go": ("package old", "package lib")},
    ),
    "external test package appears": (
        {},
        {"util/util_test.go": "package util_test\n\nfunc check() {}\n"},
    ),
    "aliased import": (
        {
            "call.go": 'package x\n\nimport u "example.com/x/util"\n\nfunc Call() {\n\tu.Clean()\n}\n'
        },
        {"util/util.go": ("func Clean(", "func Scrub(")},
    ),
    "dot import": (
        {"call.go": 'package x\n\nimport . "example.com/x/util"\n\nfunc Call() {\n\tClean()\n}\n'},
        {"util/util.go": ("func Clean(", "func Scrub(")},
    ),
    "external test package": (
        {
            "util/util_test.go": 'package util_test\n\nimport "example.com/x/util"\n\nfunc check() {\n\tutil.Clean()\n}\n'
        },
        {"util/util.go": ("func Clean(", "func Scrub(")},
    ),
    "directory with an import's last word": (
        {"call.go": 'package x\n\nimport "example.com/x/gone"\n\nfunc Call() {\n\tgone.Go()\n}\n'},
        {"gone/go.go": "package gone\n\nfunc Go() {}\n"},
    ),
    "one of two types loses the method": ({}, {"base.go": ("func (b *Base) Save() {}\n", "")}),
    # ``chain.go`` spells ``Mid`` and ``Item``, never the ``Inner`` they pass through.
    "type of a chain's hop declared twice": (
        {},
        {"inner_windows.go": "package x\n\ntype Inner struct{}\n"},
    ),
    "type of a chain's hop declared twice as an alias": (
        {},
        {"zz.go": "package x\n\ntype Inner = Other\n"},
    ),
    "type of a chain's hop leaves the package": (
        {},
        {
            "holder.go": ("type Inner struct {\n\tItem *Foo\n}\n\n", ""),
            "util/tool.go": ("var Default", "type Inner struct {\n\tItem *Tool\n}\n\nvar Default"),
        },
    ),
    "embedded struct supplies another field": (
        {
            "low.go": "package x\n\ntype Low struct{ Item *Foo }\n\ntype Odd struct{ Item *Bar }\n",
            "high.go": "package x\n\ntype High struct{ Low }\n",
            "top.go": "package x\n\nvar Top = &High{}\n",
            "deeper.go": "package x\n\nfunc Deeper() {\n\tTop.Item.Run()\n}\n",
        },
        {"high.go": ("struct{ Low }", "struct{ Odd }")},
    ),
    "embedded interface of an interface": (
        {
            "util/face.go": "package util\n\ntype Closer interface{ Close() }\n\ntype Opener interface{ Open() }\n\ntype Reader interface {\n\tCloser\n}\n",
            "shut.go": 'package x\n\nimport "example.com/x/util"\n\nfunc Shut(r util.Reader) {\n\tr.Close()\n}\n',
        },
        {"util/face.go": ("\tCloser\n", "\tOpener\n")},
    ),
    "build variant added": (
        {},
        {
            "extra.go": "//go:build linux\n\npackage x\n\nfunc Ping() {}\n",
            "extra_windows.go": "package x\n\nfunc Ping() {}\n",
        },
    ),
    "build constraint alone": (
        {
            "ping_a.go": "//go:build linux\n\npackage x\n\nfunc Pong() {}\n",
            "ping_b.go": "//go:build windows\n\npackage x\n\nfunc Pong() {}\n",
            "pong_linux.go": "package x\n\nfunc Table() {\n\tPong()\n}\n",
        },
        {"ping_b.go": ("//go:build windows", "//go:build !windows")},
    ),
    "build constraint of a mid type": (
        {
            "node_a.go": "//go:build linux\n\npackage x\n\ntype Node struct{ Leaf *Foo }\n",
            "node_b.go": "//go:build windows\n\npackage x\n\ntype Knot struct{ Leaf *Bar }\n",
            "tree.go": "package x\n\ntype Tree struct{ Top *Node }\n",
            "walk.go": "package x\n\nfunc Walk(t *Tree) {\n\tt.Top.Leaf.Run()\n}\n",
        },
        {"node_b.go": ("type Knot", "type Node")},
    ),
    "function becomes a variable": (
        {},
        {"make.go": ("func Make() *Foo { return nil }", "var Make = func() *Foo { return nil }")},
    ),
}


def _version(name: str = "util") -> str:
    return (
        f"package {name}\n\ntype Item struct{{}}\n\nfunc (i *Item) Go() {{}}\n\n"
        "type Goer interface {\n\tGo()\n}\n\ntype Case struct{ In *Item }\n\nvar First = &Item{}\n"
    )


def _import_switch(
    declares: str, call: str, to: str = "v2/util", alias: str = ""
) -> tuple[dict[str, str], Edits]:
    """``parts.go`` declares *declares* through ``v1/util``, then imports *to* instead.

    Only the import line is edited, and ``go.go``, whose body is *call*, holds the
    edge that moves.
    """
    old, new = (f'import {alias}"example.com/x/{path}"' for path in ("v1/util", to))
    beside = {
        "v1/util/util.go": _version(),
        "v2/util/util.go": _version(),
        "v3/lib/lib.go": _version(),
        "parts.go": f"package x\n\n{old}\n\n{declares}\n",
        "rack.go": "package x\n\ntype Shelf struct{ Sub *Outer }\n\ntype Rack struct{ Fld Shelf }\n\nvar Hall = &Rack{}\n",
        "go.go": f"package x\n\nfunc Start(p *Part) {{\n\t{call}\n}}\n",
    }
    return beside, {"parts.go": (old, new)}


_EMBEDS = "type Mid struct{ util.Item }\n\ntype Outer struct{ Mid }"
_HOLDS = "type Mid struct{ Pt *util.Item }\n\ntype Outer struct{ Mid }"


def _two_aliases(first: str, second: str) -> str:
    return (
        f'package x\n\nimport (\n\t{first} "example.com/x/v1/util"\n\t{second} "example.com/x/v2/util"\n)\n\n'
        + _HOLDS.replace("util.", "u.")
        + "\n\nvar Last *w.Item\n"
    )


#: Edits of an import path alone: no letter of the declaration using it changes.
_CASES |= {
    "import of an embedded type": _import_switch(_EMBEDS, "Hall.Fld.Sub.Go()"),
    "import of a field's type": _import_switch(_HOLDS, "Hall.Fld.Sub.Pt.Go()"),
    "import under an alias": _import_switch(
        _HOLDS.replace("util.", "u."), "Hall.Fld.Sub.Pt.Go()", alias="u "
    ),
    "import of a package not named as its folder": _import_switch(
        _HOLDS, "Hall.Fld.Sub.Pt.Go()", to="v3/lib"
    ),
    "import becomes external": _import_switch(_HOLDS, "Hall.Fld.Sub.Pt.Go()", to="../other/util"),
    "import of a result's type": _import_switch(
        "func Get() *util.Item { return nil }", "Get().Go()"
    ),
    "import of a variable's type": _import_switch("var Got *util.Item", "Got.Go()"),
    "import of a variable's value": _import_switch("var Got = util.First", "Got.Go()"),
    "import of an embedded interface": _import_switch(
        "type Part interface{ util.Goer }", "var q Part\n\tq.Go()"
    ),
    "import of a composite literal": _import_switch("var Got = &util.Item{}", "Got.Go()"),
    "import of a result kept in a variable": _import_switch(
        "func Get() *util.Item { return nil }", "v := Get()\n\tv.Go()"
    ),
    "import behind a parameter's fields": _import_switch(
        "type Side struct{ Pt *util.Item }\n\ntype Part struct{ Sub *Side }", "p.Sub.Pt.Go()"
    ),
    "import behind a promoted field": _import_switch(
        "type Mid struct{ util.Case }\n\ntype Outer struct{ Mid }", "Hall.Fld.Sub.In.Go()"
    ),
    "two aliases swapped": (
        _import_switch(_HOLDS, "Hall.Fld.Sub.Pt.Go()")[0] | {"parts.go": _two_aliases("u", "w")},
        {"parts.go": _two_aliases("w", "u")},
    ),
    "import added": (
        _import_switch(_HOLDS, "Hall.Fld.Sub.Pt.Go()")[0]
        | {"parts.go": f"package x\n\n{_HOLDS}\n"},
        {"parts.go": f'package x\n\nimport "example.com/x/v1/util"\n\n{_HOLDS}\n'},
    ),
}


@pytest.fixture(autouse=True)
def _no_parse_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    parse_in_process(monkeypatch)


@pytest.mark.parametrize("case", _CASES)
def test_a_changed_declaration_patches_to_the_full_graph(case: str, tmp_path: Path) -> None:
    beside, edits = _CASES[case]
    before = {**_REPO, **beside}
    repo = PatchedRepo(tmp_path, before)
    for step, files in (("edit", _applied(before, edits)), ("undo", before)):
        plan, wrong, moved = repo.update(files)
        assert not wrong, (step, plan.reason, plan.scope, wrong)
        assert moved, step
        # Code typed through an alias spells neither it nor the edit, so that one rebuilds.
        assert plan.eligible is not case.endswith("as an alias"), (step, plan.reason)


def test_an_import_no_declaration_goes_through_reaches_no_other_file(tmp_path: Path) -> None:
    files = {**_REPO, "extra.go": "package x\n\nfunc Ping() Bar { return Bar{} }\n"}
    repo = PatchedRepo(tmp_path, files)
    body = 'package x\n\nimport "example.com/x/util"\n\nfunc Ping() Bar {\n\tutil.Clean()\n\treturn Bar{}\n}\n'
    plan, wrong, _ = repo.update({**files, "extra.go": body})
    assert not wrong
    assert plan.eligible, plan.reason
    assert plan.scope == ("extra.go",)


def test_an_import_a_named_container_goes_through_rebuilds(tmp_path: Path) -> None:
    """A range over the container spells neither the import nor the container."""
    beside, edits = _import_switch("type Row []*util.Item", "")
    files = {
        **_REPO,
        **beside,
        "rack.go": "package x\n\ntype Rack struct{ Items Row }\n",
        "go.go": "package x\n\nfunc Start(r *Rack) {\n\tfor _, i := range r.Items {\n\t\ti.Go()\n\t}\n}\n",
    }
    repo = PatchedRepo(tmp_path, files)
    plan, wrong, _ = repo.update(_applied(files, edits))
    assert not wrong
    assert not plan.eligible
