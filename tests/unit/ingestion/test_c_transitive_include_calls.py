"""A C file calls a macro from a header it reaches only through another header.

A ``.h`` is parsed as C++, so the repo-wide tier saw a C caller and a C++
callee and refused the edge. The include puts the header in the caller's
translation unit, so a name declared once there binds.
"""

from __future__ import annotations

from pathlib import Path

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

_LIST_H = """\
#ifndef LIST_H
#define LIST_H
typedef struct list { int len; } list;
#define listLength(l) ((l)->len)
#endif
"""


# The header declares something of its own: a header that only forwards
# includes is already merged through.
_SERVER_H = '#include "list.h"\nint serve(void);\n'


def _build(repo: Path):
    parser = ASTParser()
    builder = GraphBuilder(repo_path=repo)
    for fi in FileTraverser(repo).traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    return builder.build()


def _call_origin(graph, caller: str, callee: str) -> str | None:
    if not graph.has_edge(caller, callee):
        return None
    data = graph[caller][callee]
    return data.get("resolution_origin") if data.get("edge_type") == "calls" else None


def _write(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (repo / name).write_text(text)


def test_macro_through_an_intermediate_header_binds(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "list.h": _LIST_H,
            "server.h": _SERVER_H,
            # No ``list`` in the signature: a used type would widen the
            # caller's scope to the header on its own.
            "use.c": '#include "server.h"\nint count(void *l) { return listLength(l); }\n',
        },
    )
    graph = _build(tmp_path)
    assert _call_origin(graph, "use.c::count", "list.h::listLength") is not None


def test_a_header_under_tools_still_binds_through_the_include(tmp_path: Path) -> None:
    """The repo-wide tier's origin gate is not C's: an included tools/ header is in the unit."""
    (tmp_path / "tools").mkdir()
    (tmp_path / "src").mkdir()
    _write(
        tmp_path,
        {
            "tools/list.h": _LIST_H,
            "src/server.h": '#include "../tools/list.h"\nint serve(void);\n',
            "src/use.c": '#include "server.h"\nint count(void *l) { return listLength(l); }\n',
        },
    )
    graph = _build(tmp_path)
    assert _call_origin(graph, "src/use.c::count", "tools/list.h::listLength") is not None


def test_direct_include_keeps_its_origin(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "list.h": _LIST_H,
            "use.c": '#include "list.h"\nint count(list *l) { return listLength(l); }\n',
        },
    )
    graph = _build(tmp_path)
    assert _call_origin(graph, "use.c::count", "list.h::listLength") == "import_merged"


def test_header_the_file_never_includes_draws_no_edge(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "list.h": _LIST_H,
            "server.h": "int unrelated(void);\n",
            "use.c": '#include "server.h"\nint count(void *l) { return listLength(l); }\n',
        },
    )
    graph = _build(tmp_path)
    assert _call_origin(graph, "use.c::count", "list.h::listLength") is None


def test_macro_with_several_define_arms_draws_no_edge(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "list.h": (
                "#ifdef DEBUG\n#define listFirst(l) ((l)->len)\n"
                "#else\n#define listFirst(l) 0\n#endif\n"
            ),
            "server.h": _SERVER_H,
            "use.c": '#include "server.h"\nint first(void *l) { return listFirst(l); }\n',
        },
    )
    graph = _build(tmp_path)
    assert _call_origin(graph, "use.c::first", "list.h::listFirst") is None


def test_per_header_copies_bind_the_one_the_file_includes(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "a.h": "#define UNUSED(x) (void)(x)\n",
            "b.h": "#define UNUSED(x) ((void)(x))\n",
            "server.h": '#include "a.h"\nint serve(void);\n',
            "use.c": '#include "server.h"\nint f(int x) { UNUSED(x); return 0; }\n',
        },
    )
    graph = _build(tmp_path)
    assert _call_origin(graph, "use.c::f", "a.h::UNUSED") == "import_merged"
    assert _call_origin(graph, "use.c::f", "b.h::UNUSED") is None


def test_a_type_the_middle_header_uses_is_not_an_include(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "thing.h": "typedef struct Thing { int n; } Thing;\n#define thingSize(t) ((t)->n)\n",
            # Names ``Thing`` without including thing.h.
            "server.h": "int serve(Thing *t);\n",
            "use.c": '#include "server.h"\nint size(void *t) { return thingSize(t); }\n',
        },
    )
    graph = _build(tmp_path)
    assert _call_origin(graph, "use.c::size", "thing.h::thingSize") is None
