"""TypeScript profiles: joined when the runtime ran the .ts itself, refused when a compiler did."""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from repowise.core.evidence.format_v1 import EvidenceFormatError
from repowise.core.evidence.profile_convert import accept_source_positions, convert_profile
from repowise.core.evidence.profile_formats import profile_formats
from repowise.core.frame_resolver import checkout_reader

from .test_cpuprofile import _profile, _sym

# Real profiles of the fixture, run in /w: `bun --cpu-prof main.ts` (Bun 1.4.5,
# which runs the TypeScript itself) and `vitest run` under Bun 1.4.5 (Vitest 3.2
# compiles test/v.test.ts and src/lib.ts before they run).
FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "cpuprofile_ts"
read = read_profile = profile_formats.get("cpuprofile").read


def _symbols() -> dict[str, list]:
    """``src/lib.ts`` as the TypeScript parser indexes it, checked against the source."""
    spans = [
        ("lib.heavy", 8, 12, "function", "export function heavy("),
        ("lib.Kls", 14, 26, "class", "export class Kls {"),
        ("lib.Kls.method", 17, 19, "method", "  method(n"),
        ("lib.Kls.later", 21, 25, "method", "  async later("),
        ("lib.arrow", 28, 28, "function", "export const arrow = "),
        ("lib.mapper", 30, 32, "function", "export function mapper("),
        ("lib.generic", 34, 38, "function", "export function generic<"),
    ]
    lines = (FIXTURE / "src" / "lib.ts").read_text(encoding="utf-8").splitlines()
    out = []
    for qualified, start, end, kind, opening in spans:
        assert lines[start - 1].startswith(opening), qualified
        out.append(_sym("src/lib.ts", qualified, start, end, kind))
    return {"src/lib.ts": out, "main.ts": []}


def _checkout(tmp_path: Path, name: str):
    """The fixture checkout at *tmp_path* and its profile *name*, its paths moved there."""
    shutil.copytree(FIXTURE, tmp_path, dirs_exist_ok=True)
    data = (FIXTURE / name).read_text(encoding="utf-8")
    return read(data.replace("file:///w/", tmp_path.as_uri() + "/").encode())


def _convert(run, root: Path, **kw):
    return convert_profile(
        run, root=str(root), symbols_by_file=_symbols(), read_lines=checkout_reader(root), **kw
    )


def test_bun_names_a_files_top_level_as_v8_does(tmp_path: Path) -> None:
    run = _checkout(tmp_path, "bun.cpuprofile")
    main = [f for f in run.frames if f.path.endswith("/main.ts")]

    assert [(f.function, f.line, f.column) for f in main] == [("", 1, 1)]
    assert "(module)" not in {f.function for f in run.frames}


def test_a_typescript_run_bun_ran_itself_joins_its_functions(tmp_path: Path) -> None:
    conv = _convert(_checkout(tmp_path, "bun.cpuprofile"), tmp_path)

    rows = {e["function"]: e for e in conv.document["symbols"]}
    # Every function the samples hit; `generic`'s position, on its third
    # signature line, joins it as a function folded into its span.
    assert set(rows) == {"lib.Kls.method", "lib.heavy", "lib.mapper", "lib.arrow", "lib.generic"}
    assert rows["lib.Kls.method"]["self"] > rows["lib.heavy"]["self"] > 0
    # Bun's own frames; main.ts runs no named function, so nothing vouches for its positions.
    assert conv.document["skipped"] == {"outside_repo": 3, "unsupported_language": 1}


def test_a_typescript_run_a_compiler_ran_is_refused_with_a_recipe(tmp_path: Path) -> None:
    run = _checkout(tmp_path, "vitest_bun.cpuprofile")

    with pytest.raises(EvidenceFormatError, match="too few of its functions") as refused:
        _convert(run, tmp_path)
    assert "bun <script>.ts" in refused.value.hint


def _two_functions(lines: tuple[int, int]) -> bytes:
    url = "file:///w/src/lib.ts"
    return _profile(
        [
            (1, "(root)", "", -1, -1, [2]),
            (2, "heavy", url, lines[0], 21, [3]),
            (3, "mapper", url, lines[1], 22, []),
        ],
        [2, 3],
    )


@pytest.mark.parametrize(
    ("lines", "dirty", "accepted"),
    [
        ((7, 29), (), True),  # both start where the index says
        ((7, 4), (), False),  # one lies outside every function of its name
        ((7, 30), (), False),  # one inside its function decides nothing; one agreeing is too few
        ((7, 4), ("src/lib.ts",), False),  # an edited file is not read: nothing agrees
    ],
)
def test_positions_are_the_sources_only_when_the_index_agrees(lines, dirty, accepted) -> None:
    run = read(_two_functions(lines))

    out = accept_source_positions(run, "/w", _symbols(), dirty)

    languages = {f.language for f in out.frames if f.path}
    assert languages == ({"javascript"} if accepted else {"typescript"})


def test_a_format_without_columns_is_never_accepted() -> None:
    run = read(_two_functions((7, 29)))
    lineless = replace(run, frames=tuple(replace(f, column=None) for f in run.frames))

    assert accept_source_positions(lineless, "/w", _symbols()).frames == lineless.frames


def _frames(*frames: tuple[str, str, int, int]) -> bytes:
    """A profile of (name, file under /w, 0-based line, 0-based column), one sample each."""
    nodes = [(1, "(root)", "", -1, -1, [2])]
    for i, (name, path, line, col) in enumerate(frames, start=2):
        kids = [i + 1] if i - 1 < len(frames) else []
        nodes.append((i, name, f"file:///w/{path}", line, col, kids))
    return _profile(nodes, list(range(2, len(frames) + 2)))


def _languages(run) -> dict[str, str]:
    return {f.path.rsplit("/w/", 1)[-1]: f.language for f in run.frames if f.path}


def test_only_files_whose_own_functions_agree_are_read_as_source() -> None:
    symbols = {**_symbols(), "src/other.ts": [_sym("src/other.ts", "other.unrelated", 3, 9, "function")]}
    # lib.ts agrees twice; other.ts names no function the index holds there, so
    # nothing vouches for its line, which lands on another function's start.
    run = read(_frames(("heavy", "src/lib.ts", 7, 21), ("mapper", "src/lib.ts", 29, 22),
                       ("compiledName", "src/other.ts", 2, 0)))

    out = accept_source_positions(run, "/w", symbols)

    assert _languages(out) == {"src/lib.ts": "javascript", "src/other.ts": "typescript"}


def test_a_file_with_a_function_elsewhere_stays_unread() -> None:
    symbols = {**_symbols(), "src/store.ts": [_sym("src/store.ts", "store.setState", 10, 10, "method")]}
    # `setState` here is a nested function the index does not hold, on another
    # line than the indexed member of that name: the file is not vouched for.
    run = read(_frames(("heavy", "src/lib.ts", 7, 21), ("mapper", "src/lib.ts", 29, 22),
                       ("setState", "src/store.ts", 65, 49)))

    out = accept_source_positions(run, "/w", symbols)

    assert _languages(out) == {"src/lib.ts": "javascript", "src/store.ts": "typescript"}


def test_one_function_seen_twice_is_not_two() -> None:
    run = read(_frames(("heavy", "src/lib.ts", 7, 21), ("heavy", "src/lib.ts", 7, 30)))

    assert accept_source_positions(run, "/w", _symbols()).frames == run.frames


@pytest.mark.parametrize(("platform", "read"), [("win32", True), ("linux", False)])
def test_a_path_in_another_case_matches_the_index_only_where_paths_fold(
    monkeypatch: pytest.MonkeyPatch, platform: str, read: bool
) -> None:
    from repowise.core.evidence import profile_convert

    monkeypatch.setattr(profile_convert.sys, "platform", platform)
    run = read_profile(_frames(("heavy", "SRC/Lib.ts", 7, 21), ("mapper", "SRC/Lib.ts", 29, 22)))

    out = accept_source_positions(run, "/w", _symbols())

    assert set(_languages(out).values()) == {"javascript" if read else "typescript"}


def test_a_dependency_frame_is_charged_to_its_caller_once_a_file_is_read() -> None:
    run = read_profile(_frames(("heavy", "src/lib.ts", 7, 21), ("mapper", "src/lib.ts", 29, 22),
                               ("dep", "node_modules/dep/index.ts", 0, 10)))

    out = accept_source_positions(run, "/w", _symbols())

    assert _languages(out)["node_modules/dep/index.ts"] == "javascript"


def test_a_function_node_names_module_keeps_its_name() -> None:
    # `{ "(module)": function () {} }`: V8 names it by its key, at its parameters.
    run = read(_frames(("(module)", "app.js", 4, 14)))

    assert [(f.function, f.line) for f in run.frames if f.path] == [("(module)", 5)]


@pytest.mark.parametrize(("ts_weight", "refused", "stack"), [
    (5.0, False, (0, 1, 2)),  # Prisma 8's prisma.config.ts: 5% of contract emit
    (10.0, True, (0, 1, 2)),
    (40.0, True, (0, 1, 2)),
    # A dependency's time is charged to its caller, the compiled config.
    (9.0, False, (1, 2, 3)),
    (10.0, True, (1, 2, 3)),
    # Checkout JavaScript the config imports is charged to itself.
    (40.0, False, (1, 2, 0)),
])
def test_compiled_typescript_refuses_only_when_it_is_charged_time(ts_weight, refused, stack) -> None:
    # A JavaScript run whose CLI loaded one TypeScript config through a compiler
    # (prisma.config.ts) joins; the config frames are skipped.
    from repowise.core.evidence.profile_formats.model import ProfileRun, Stack
    from repowise.core.frame_resolver import ProfileFrame

    run = ProfileRun(
        (ProfileFrame("/w/main.js", 1, "javascript", "main", 1),
         ProfileFrame("/w/prisma.config.ts", 3, "typescript", "", 1),
         ProfileFrame("/w/prisma.config.ts", 5, "typescript", "defineConfig", 20),
         ProfileFrame("/w/node_modules/dep/index.js", 1, "javascript", "dep", 1)),
        (Stack((0,), 100.0 - ts_weight, 1), Stack(stack, ts_weight, 1)),
        "samples", "cpu",
    )
    symbols = {"main.js": [_sym("main.js", "main", 1, 3, "function")], "prisma.config.ts": []}

    def convert():
        return convert_profile(run, root="/w", symbols_by_file=symbols,
                               read_lines=lambda p: ["function main() {", "}", ""])

    if refused:
        with pytest.raises(EvidenceFormatError, match="too few of its functions"):
            convert()
        return
    conv = convert()
    assert [e["function"] for e in conv.document["symbols"]] == ["main"]
    assert conv.document["skipped"]["unsupported_language"] == 2


# A store whose only function the run hits is a `const` arrow nested in an
# indexed function (zustand's setState in createStoreImpl), sharing its name
# with an interface member the index holds.
_STORE = [
    "export interface StoreApi<T> {",  # 1
    "  setState: (s: T) => void",  # 2
    "}",  # 3
    "export const createStore = (init: number) => {",  # 4
    "  let state = init",  # 5
    "  const setState: StoreApi<number>['setState'] = (s) => {",  # 6
    "    state = s",  # 7
    "  }",  # 8
    "  return { setState }",  # 9
    "}",  # 10
]
_STORE_COLUMN = _STORE[5].index("(s) =>") + 1


def _store_symbols() -> dict[str, list]:
    return {
        "src/store.ts": [
            _sym("src/store.ts", "store.StoreApi.setState", 2, 2, "method"),
            _sym("src/store.ts", "store.createStore", 4, 10, "function"),
        ]
    }


def _store_run(column: int = _STORE_COLUMN):
    url = "file:///w/src/store.ts"
    # setState runs on its own: createStore returned long before.
    return read(_profile([(1, "(root)", "", -1, -1, [2]), (2, "setState", url, 5, column - 1, [])], [2, 2]))


def _store_reader(source: list[str]):
    return lambda rel: source if rel == "src/store.ts" else None


def test_a_nested_arrow_bound_under_a_type_vouches_for_its_file_alone() -> None:
    out = accept_source_positions(
        _store_run(), "/w", _store_symbols(), read_lines=_store_reader(_STORE)
    )

    assert {f.language for f in out.frames if f.path} == {"javascript"}


@pytest.mark.parametrize(
    ("source", "column"),
    [
        # No type annotation: a compiler could keep the line, so one function is too few.
        ([*_STORE[:5], "  const setState = (s) => {", *_STORE[6:]], len("  const setState = ") + 1),
        # The column is not where the arrow starts: the name collision stands.
        (_STORE, _STORE_COLUMN + 1),
        # Another name bound on the line.
        ([*_STORE[:5], _STORE[5].replace("const setState", "const update"), *_STORE[6:]], _STORE_COLUMN),
    ],
)
def test_a_nested_arrow_does_not_vouch_when_its_line_cannot_single_it_out(source, column) -> None:
    out = accept_source_positions(
        _store_run(column), "/w", _store_symbols(), read_lines=_store_reader(source)
    )

    assert {f.language for f in out.frames if f.path} == {"typescript"}


def test_a_nested_arrow_run_after_its_function_returned_reads_as_a_closure() -> None:
    conv = convert_profile(
        _store_run(), root="/w", symbols_by_file=_store_symbols(), read_lines=_store_reader(_STORE)
    )

    (row,) = conv.document["symbols"]
    assert row["function"] == "store.createStore"
    assert row["inside"] == [
        {"name": "(own code)", "kind": "own", "share": 1.0,
         "closure": {"line": 6, "name": "setState", "share": 1.0}}
    ]


@pytest.mark.parametrize(
    ("line", "at"),
    [
        # A function expression: V8 starts it at its parameter list.
        ("  const setState: StoreApi<number>['setState'] = function (s) {", "(s)"),
        ("  const setState: StoreApi<number>['setState'] = async (s): Promise<void> => {", "async"),
    ],
)
def test_a_function_expression_bound_under_a_type_vouches_too(line, at) -> None:
    source = [*_STORE[:5], line, *_STORE[6:]]
    out = accept_source_positions(
        _store_run(line.index(at) + 1), "/w", _store_symbols(), read_lines=_store_reader(source)
    )

    assert {f.language for f in out.frames if f.path} == {"javascript"}


@pytest.mark.parametrize(
    "line",
    [
        "  const setState: StoreApi<number>['setState'] = (factory())",  # a call, not a function
        "  const setState: StoreApi<number>['setState'] = (s",  # the parameters do not close here
    ],
)
def test_a_parenthesis_that_opens_no_function_does_not_vouch(line) -> None:
    source = [*_STORE[:5], line, *_STORE[6:]]
    out = accept_source_positions(
        _store_run(line.index("(") + 1), "/w", _store_symbols(), read_lines=_store_reader(source)
    )

    assert {f.language for f in out.frames if f.path} == {"typescript"}
