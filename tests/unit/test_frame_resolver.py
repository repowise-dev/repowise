"""Profile frames to indexed symbols: every skip has a reason, nothing is guessed."""

from __future__ import annotations

import pytest

from repowise.core.frame_resolver import (
    FrameLanguage,
    ProfileFrame,
    WorkingTreeFile,
    anchor_module_frames,
    anchor_relative_frames,
    app_url_path,
    checkout_reader,
    python_runtime_path,
    relative_frame_paths,
    resolve_frames,
)
from repowise.core.workspace.repo_index import IndexedSymbol

ROOT = "C:/work/repo"


def _sym(path: str, qualified: str, start: int, end: int, kind: str = "function") -> IndexedSymbol:
    name = qualified.rsplit(".", 1)[-1]
    return IndexedSymbol(
        symbol_id=f"{path}::{name}",
        name=name,
        qualified_name=qualified,
        kind=kind,
        signature="",
        file_path=path,
        start_line=start,
        end_line=end,
        visibility="public",
    )


PY_CLASS = _sym("pkg/app.py", "pkg.app.App", 1, 40, "class")
PY_INIT = _sym("pkg/app.py", "pkg.app.App.__init__", 3, 10, "method")
PY_RUN = _sym("pkg/app.py", "pkg.app.App.run", 12, 30, "method")
GO_FLAGS = _sym("command.go", "command.Command.Flags", 100, 110, "method")
GO_PARENT = _sym("command.go", "command.Command.HasParent", 120, 122, "method")
JS_SEND = _sym("lib/response.js", "response.send", 5, 20)
JS_TWIN_A = _sym("lib/twins.js", "twins.a", 1, 1)
JS_TWIN_B = _sym("lib/twins.js", "twins.b", 1, 1)
RS_CART = _sym("src/cart.rs", "src.cart.Cart", 1, 30, "struct")
RS_TOTAL = _sym("src/cart.rs", "src.cart.Cart.total", 14, 23, "method")
RS_HELPER = _sym("src/cart.rs", "src.cart.helper", 26, 28, "function")

SYMBOLS = {
    "pkg/app.py": [PY_CLASS, PY_INIT, PY_RUN],
    "pkg/empty.py": [],
    "command.go": [GO_FLAGS, GO_PARENT],
    "lib/response.js": [JS_SEND],
    "lib/twins.js": [JS_TWIN_A, JS_TWIN_B],
    "src/cart.rs": [RS_CART, RS_TOTAL, RS_HELPER],
    "gen/api_pb2.py": [_sym("gen/api_pb2.py", "gen.api_pb2.f", 1, 5)],
}

JS_SOURCE = {
    "lib/response.js": [""] * 4
    + ["function send(body) { return [1].map(x => x); }"]
    + [""] * 20,
    "lib/twins.js": ["function a() {} function b() {}"],
}


def _resolve(*frames: ProfileFrame, **kw):
    kw.setdefault("root", ROOT)
    kw.setdefault("symbols_by_file", SYMBOLS)
    kw.setdefault("read_lines", JS_SOURCE.get)
    return resolve_frames(frames, **kw)


def _py(line: int, name: str, path: str = "pkg/app.py") -> ProfileFrame:
    return ProfileFrame(f"{ROOT}/{path}", line, "python", function=name)


def _rs(line: int, name: str, path: str = "src/cart.rs") -> ProfileFrame:
    return ProfileFrame(f"{ROOT}/{path}", line, "rust", function=name)


def _one(resolution):
    assert len(resolution.resolved) == 1, resolution.reasons
    return resolution.resolved[0].symbol


# -- paths ---------------------------------------------------------------


def test_python_frame_under_root_resolves_by_qualname() -> None:
    assert _one(_resolve(_py(5, "App.__init__"))) is PY_INIT


def test_frame_under_another_checkout_is_outside_even_when_the_suffix_matches() -> None:
    other = ProfileFrame("C:/bench/repo/pkg/app.py", 5, "python", function="App.__init__")
    assert _resolve(other).skipped == {"outside_root": 1}


def test_sibling_directory_sharing_the_root_prefix_is_outside() -> None:
    sibling = ProfileFrame("C:/work/repo2/pkg/app.py", 5, "python", function="App.__init__")
    assert _resolve(sibling).skipped == {"outside_root": 1}


def test_relative_frame_path_is_outside() -> None:
    rel = ProfileFrame("pkg/app.py", 5, "python", function="App.__init__")
    assert _resolve(rel).skipped == {"outside_root": 1}


def _rel(path: str) -> ProfileFrame:
    return ProfileFrame(path, 5, "python", function="App.__init__")


def test_relative_frame_paths_are_normalised_and_never_climb_out() -> None:
    frames = [
        _rel(r"pkg\app.py"), _rel("./pkg/sub/../app.py"), _rel(r"pkg/sub\x.py"),
        _rel(r"json\__init__.py"), _rel("<frozen runpy>"),
        _rel("../other/pkg/app.py"), _rel(r"..\x.py"), _rel(".."), _rel("."), _rel(""),
        _rel(f"{ROOT}/pkg/app.py"), _rel(r"C:\work\repo\pkg\app.py"), _rel("c:pkg/app.py"),
        _rel("/home/repo/pkg/app.py"), _rel("file:///C:/work/repo/pkg/app.py"),
    ]
    assert relative_frame_paths(frames) == {
        "pkg/app.py", "pkg/sub/x.py", "json/__init__.py", "<frozen runpy>",
    }


def test_a_relative_path_the_index_holds_resolves_from_the_root() -> None:
    # py-spy on Windows without --full-filenames: backslashes, mixed separators, any case.
    for path in (r"pkg\app.py", "./pkg/app.py", r"PKG\App.py", r"pkg/sub\..\app.py"):
        (frame,) = anchor_relative_frames([_rel(path)], root=r"C:\work\repo", indexed=["pkg/app.py"])
        assert frame.path == "C:/work/repo/pkg/app.py"
        assert _one(_resolve(frame)) is PY_INIT


def test_a_relative_path_the_index_does_not_hold_stays_outside() -> None:
    # The standard library, a repo file named from a subdirectory, a climb out.
    frames = [_rel(r"json\__init__.py"), _rel("app.py"), _rel("../repo/pkg/app.py"), _rel("")]
    anchored = anchor_relative_frames(frames, root=ROOT, indexed=["pkg/app.py"])
    assert anchored == frames
    assert _resolve(*anchored).skipped == {"outside_root": 4}


def test_only_python_frames_are_anchored() -> None:
    # A Rust workspace crate's src/lib.rs is relative to that crate, not the root.
    rust = ProfileFrame("src/lib.rs", 5, "rust", function="app::run")
    assert relative_frame_paths([rust]) == set()
    assert anchor_relative_frames([rust], root=ROOT, indexed=["src/lib.rs"]) == [rust]


def test_an_absolute_path_is_never_re_anchored() -> None:
    frames = [_rel("C:/bench/repo/pkg/app.py"), _rel("/pkg/app.py")]
    assert anchor_relative_frames(frames, root=ROOT, indexed=["pkg/app.py"]) == frames


def test_a_posix_root_anchors_with_case() -> None:
    frames = [_rel("Pkg/app.py"), _rel("pkg/app.py")]
    anchored = anchor_relative_frames(frames, root="/home/repo", indexed=["pkg/app.py"])
    assert [f.path for f in anchored] == ["Pkg/app.py", "/home/repo/pkg/app.py"]


def test_a_relative_path_two_indexed_files_differ_only_in_case_from_stays_outside() -> None:
    frame = _rel("pkg/APP.py")
    anchored = anchor_relative_frames([frame], root=ROOT, indexed=["pkg/app.py", "pkg/App.py"])
    assert anchored == [frame]


def test_dot_dot_escape_from_the_root_is_outside() -> None:
    escape = ProfileFrame(f"{ROOT}/../repo2/pkg/app.py", 5, "python", function="App.__init__")
    assert _resolve(escape).skipped == {"outside_root": 1}


def test_windows_paths_compare_without_case_and_take_the_index_spelling() -> None:
    frame = ProfileFrame(r"c:\WORK\repo\PKG\app.py", 5, "python", function="App.__init__")
    res = _resolve(frame)
    assert res.resolved[0].path == "pkg/app.py"


def test_posix_root_compares_with_case() -> None:
    syms = {"a.py": [_sym("a.py", "a.f", 1, 3)]}
    frame = ProfileFrame("/Home/repo/a.py", 2, "python", function="f")
    assert resolve_frames([frame], root="/home/repo", symbols_by_file=syms).skipped == {
        "outside_root": 1
    }
    ok = ProfileFrame("/home/repo/a.py", 2, "python", function="f")
    assert len(resolve_frames([ok], root="/home/repo", symbols_by_file=syms).resolved) == 1


def test_file_url_frame_is_decoded() -> None:
    frame = ProfileFrame(
        "file:///C:/work/repo/lib/response.js", 5, "javascript", function="send", column=14
    )
    assert _one(_resolve(frame)) is JS_SEND


# -- file-level skips ------------------------------------------------------


def test_dirty_file_is_skipped() -> None:
    res = _resolve(_py(5, "App.__init__"), dirty_paths={"pkg/app.py"})
    assert res.skipped == {"dirty": 1}


# On disk, `run` moved down 5 lines (an edit above it) and `__init__` was edited.
ON_DISK = WorkingTreeFile(
    symbols=[
        _sym("pkg/app.py", "pkg.app.App", 1, 45, "class"),
        _sym("pkg/app.py", "pkg.app.App.__init__", 3, 15, "method"),
        _sym("pkg/app.py", "pkg.app.App.run", 17, 35, "method"),
    ],
    unchanged={PY_RUN.symbol_id: PY_RUN},
)


def test_a_dirty_file_parsed_on_disk_joins_an_unchanged_function_at_its_moved_line() -> None:
    # Line 32 is past `run`'s indexed span (12-30); on disk `run` holds it.
    res = _resolve(_py(32, "App.run"), dirty_paths={"pkg/app.py"},
                   working_tree={"pkg/app.py": ON_DISK})
    assert _one(res) is PY_RUN
    assert res.resolved[0].path == "pkg/app.py"


def test_an_edited_function_in_a_dirty_file_is_skipped_as_edited() -> None:
    res = _resolve(_py(5, "App.__init__"), dirty_paths={"pkg/app.py"},
                   working_tree={"pkg/app.py": ON_DISK})
    assert res.skipped == {"edited": 1}


def test_a_bare_nested_frame_in_a_dirty_file_names_the_indexed_function_only_when_unchanged() -> None:
    def resolve(line: int):
        return _resolve(_py(line, "<lambda>"), dirty_paths={"pkg/app.py"},
                        working_tree={"pkg/app.py": ON_DISK})

    moved = resolve(20)
    assert (moved.skipped, moved.nested[0].symbol) == ({"nested_def": 1}, PY_RUN)
    assert resolve(5).skipped == {"edited": 1}


def test_a_frame_the_on_disk_parse_does_not_agree_with_never_joins() -> None:
    # Line 16 lies between the two methods on disk: the class holds it, whose
    # name the frame does not carry; the index's span (`run` 12-30) is not consulted.
    res = _resolve(_py(16, "App.run"), dirty_paths={"pkg/app.py"},
                   working_tree={"pkg/app.py": ON_DISK})
    assert res.resolved == ()
    assert "edited" not in res.skipped


def test_a_javascript_frame_in_a_dirty_file_never_joins_by_position_on_disk() -> None:
    # Position is JavaScript's only signal: a function moved onto it would pass.
    on_disk = WorkingTreeFile(symbols=[JS_SEND], unchanged={JS_SEND.symbol_id: JS_SEND})
    frame = ProfileFrame(f"{ROOT}/lib/response.js", 5, "javascript", function="send", column=14)
    res = _resolve(frame, dirty_paths={"lib/response.js"},
                   working_tree={"lib/response.js": on_disk})
    assert res.skipped == {"dirty": 1}


def test_the_module_body_of_a_dirty_file_stays_skipped() -> None:
    res = _resolve(_py(1, "<module>"), dirty_paths={"pkg/app.py"},
                   working_tree={"pkg/app.py": ON_DISK})
    assert res.skipped == {"dirty": 1}


def test_a_dirty_file_without_an_on_disk_parse_is_skipped_whole() -> None:
    res = _resolve(_py(20, "App.run"), dirty_paths={"pkg/app.py"},
                   working_tree={"command.go": ON_DISK})
    assert res.skipped == {"dirty": 1}


def test_generated_file_is_skipped_from_the_stored_origin() -> None:
    res = _resolve(_py(5, "App.__init__"), origins={"pkg/app.py": "generated"})
    assert res.skipped == {"generated": 1}


def test_generated_file_is_skipped_by_path_origin_without_a_stored_one() -> None:
    res = _resolve(_py(2, "f", path="gen/api_pb2.py"))
    assert res.skipped == {"generated": 1}


def test_stored_origin_wins_over_the_path() -> None:
    res = _resolve(_py(2, "f", path="gen/api_pb2.py"), origins={"gen/api_pb2.py": "production"})
    assert len(res.resolved) == 1


def test_an_installed_python_environment_inside_the_checkout_is_outside_the_repo() -> None:
    # The app's virtualenv holds installed dependencies, not repo code (any case on Windows).
    for path in (".venv/lib/python3.12/site-packages/sa/x.py",
                 "api/venv/lib/python3.13/site-packages/flask/app.py"):
        assert _resolve(_py(3, "f", path=path)).skipped == {"outside_root": 1}, path


def test_dependency_inside_the_checkout_is_vendored() -> None:
    frame = ProfileFrame(f"{ROOT}/node_modules/qs/lib/parse.js", 3, "javascript", column=1)
    assert _resolve(frame).skipped == {"vendored": 1}


def test_file_the_index_lacks_is_not_indexed() -> None:
    assert _resolve(_py(5, "f", path="pkg/new.py")).skipped == {"not_indexed": 1}


def test_line_below_one_is_bad() -> None:
    assert _resolve(_py(0, "App.__init__")).skipped == {"bad_line": 1}


def test_unknown_language_is_unsupported() -> None:
    frame = ProfileFrame(f"{ROOT}/pkg/app.py", 5, "ruby", function="x")  # type: ignore[arg-type]
    assert _resolve(frame).skipped == {"unsupported_language": 1}


# -- Python ------------------------------------------------------------------


def test_python_named_frame_outside_every_symbol_is_no_span() -> None:
    assert _resolve(_py(2, "helper", path="pkg/empty.py")).skipped == {"no_span": 1}


def test_python_qualname_mismatch_is_skipped() -> None:
    assert _resolve(_py(5, "Other.__init__")).skipped == {"second_signal_mismatch": 1}


def test_python_bare_name_matches_the_tail_only_at_a_dot() -> None:
    assert _one(_resolve(_py(13, "run"))) is PY_RUN
    assert _resolve(_py(13, "un")).skipped == {"second_signal_mismatch": 1}


def test_python_nested_def_under_the_wrong_parent_is_a_mismatch() -> None:
    res = _resolve(_py(13, "App.other.<locals>.inner"))
    assert res.skipped == {"second_signal_mismatch": 1}


def test_python_frame_without_a_name_has_no_second_signal() -> None:
    assert _resolve(_py(5, "")).skipped == {"no_second_signal": 1}


# -- Go ----------------------------------------------------------------------


def _go(line: int, start: int | None, name: str = "cobra.(*Command).Flags") -> ProfileFrame:
    return ProfileFrame(f"{ROOT}/command.go", line, "go", function=name, start_line=start)


def test_go_resolves_when_start_lines_agree() -> None:
    assert _one(_resolve(_go(104, 100))) is GO_FLAGS


def test_go_inline_mislabel_is_caught_by_the_start_line() -> None:
    # pprof names CommandPath (starting at 90) at a line inside HasParent.
    res = _resolve(_go(121, 90, "cobra.(*Command).CommandPath"))
    assert res.skipped == {"second_signal_mismatch": 1}


def test_go_closure_of_another_function_is_a_mismatch() -> None:
    res = _resolve(_go(105, 104, "cobra.(*Command).Other.func1"))
    assert res.skipped == {"second_signal_mismatch": 1}


def test_go_without_start_line_has_no_second_signal() -> None:
    assert _resolve(_go(104, None)).skipped == {"no_second_signal": 1}


def test_go_never_joins_by_name() -> None:
    # Right name, wrong start line: skipped.
    assert _resolve(_go(104, 101)).skipped == {"second_signal_mismatch": 1}


# -- JavaScript --------------------------------------------------------------


def _js(line: int, column: int | None, name: str = "", path: str = "lib/response.js"):
    return ProfileFrame(f"{ROOT}/{path}", line, "javascript", function=name, column=column)


def test_javascript_joins_by_start_line_and_column() -> None:
    # "function send(" : the parameter list opens at column 14.
    assert _one(_resolve(_js(5, 14))) is JS_SEND


def test_javascript_ignores_the_name() -> None:
    assert _one(_resolve(_js(5, 14, name="totallyDifferent"))) is JS_SEND


def test_javascript_nested_function_on_the_start_line_is_a_mismatch() -> None:
    # The arrow "x => x" starts after the body opened.
    column = JS_SOURCE["lib/response.js"][4].index("x =>") + 1
    assert _resolve(_js(5, column)).skipped == {"second_signal_mismatch": 1}


def test_javascript_function_outside_every_symbol_is_no_span() -> None:
    syms = {"lib/y.js": [_sym("lib/y.js", "y.f", 10, 12)]}
    frame = ProfileFrame(f"{ROOT}/lib/y.js", 3, "javascript", column=5)
    res = resolve_frames(
        [frame], root=ROOT, symbols_by_file=syms, read_lines=lambda _p: ["x"] * 12
    )
    assert res.skipped == {"no_span": 1}


def test_javascript_two_functions_starting_on_one_line_are_ambiguous() -> None:
    assert _resolve(_js(1, 11, path="lib/twins.js")).skipped == {"ambiguous": 1}


def test_javascript_without_column_has_no_second_signal() -> None:
    assert _resolve(_js(5, None)).skipped == {"no_second_signal": 1}


def test_javascript_without_source_is_skipped() -> None:
    assert _resolve(_js(5, 14), read_lines=None).skipped == {"no_source": 1}


# -- result shape --------------------------------------------------------------


def test_reasons_align_with_input_and_counts_hold_only_reasons_seen() -> None:
    res = _resolve(_py(5, "App.__init__"), _py(5, "Nope"), _go(104, 100))
    assert res.reasons == (None, "second_signal_mismatch", None)
    assert [r.index for r in res.resolved] == [0, 2]
    assert res.skipped == {"second_signal_mismatch": 1}


def test_no_frames_is_empty_not_zero() -> None:
    res = _resolve()
    assert res.resolved == () and res.skipped == {}


# -- review cases ----------------------------------------------------------------


def _js_line(text: str, column: int, start: int = 1):
    sym = _sym("lib/x.js", "x.handler", start, start + 3)
    lines = [""] * (start - 1) + [text, "", "", ""]
    frame = ProfileFrame(f"{ROOT}/lib/x.js", start, "javascript", column=column)
    return resolve_frames(
        [frame], root=ROOT, symbols_by_file={"lib/x.js": [sym]}, read_lines=lambda _p: lines
    )


def test_javascript_unindexed_function_earlier_on_the_line_is_not_the_symbol() -> None:
    text = "items.map(x => x.id); function handler() {}"
    assert _js_line(text, text.index("x =>") + 1).skipped == {"second_signal_mismatch": 1}
    assert _js_line(text, text.index("() {}") + 1).skipped == {"second_signal_mismatch": 1}


def test_javascript_shapes_a_line_declares() -> None:
    for text in (
        "app.handle = function handle(req, res) {",
        "  get: function getrouter() {",
        "const handler = (a, b) => {",
        "const handler = async x => x + 1",
        "  static async *handler(a) {",
        "export default function (req) {",
        "app[method] = function (path) {",
    ):
        column = text.index("x =>") + 1 if "x =>" in text else text.index("(") + 1
        assert len(_js_line(text, column).resolved) == 1, text


def test_javascript_string_before_the_function_is_skipped_not_guessed() -> None:
    text = 'const s = "{"; function handler() {}'
    assert _js_line(text, text.index("() {}") + 1).skipped == {"second_signal_mismatch": 1}


def test_javascript_columns_count_utf16_units() -> None:
    text = "const \U0001d465 = function () {"
    # The astral letter takes two UTF-16 units, so V8's column is one past the code point index.
    column = text.index("(") + 2
    assert len(_js_line(text, column).resolved) == 1


def test_javascript_column_past_the_line_is_a_mismatch() -> None:
    assert _js_line("function handler() {}", 99).skipped == {"second_signal_mismatch": 1}


# -- wrapped handlers: const h = wrap(async (req, res) => ...) --------------------

# Positions as Node 22's cpuprofile reports them (probed): an async arrow at
# ``async``, an arrow with one bare parameter at that parameter, a ``function``
# expression at its parameter list.
WRAPPED = [
    "const catchAsync = (fn) => (req, res, next) => {",  # 1
    "  Promise.resolve(fn(req, res, next)).catch((err) => next(err));",
    "};",
    "const createUser = catchAsync(async (req, res) => {",  # 4
    "  res.send(await make(req.body, (x) => x));",
    "});",
    "export const GET = withWorkspace(",  # 7
    "  async ({ req, workspace }) => {",
    "    return 1;",
    "  },",
    '  { requiredPermissions: ["x"] },',
    ");",
    "const getUser = catchAsync(async function (req) {",  # 13
    "  return 1;",
    "});",
    "const both = withAuth(opts, async (req) => req);",  # 16
    "const nested = withA(withB(req => req));",  # 17
    "const later = await wrap(async () => 1);",  # 18
    "const made = new Wrap(async () => 1);",  # 19
    "function outer() {",  # 20
    "  const inner = wrap(async () => 1);",
    "}",
    "const result = (wrap)(async () => 1);",  # 23
    "const typed: Handler = catchAsync(async (req) => req);",  # 24
    "const names = users.map((u) => u.name);",  # 25
    "const timer = setTimeout(() => tick(), 10);",  # 26
    "const viaMember = api.wrap(async (req) => req);",  # 27
    "export const PUT = withAxiomBodyLog(async (",  # 28
    "  req: Request,",
    "  ctx: Context,",
    ") => {",
    "  return 1;",
    "});",
    "const multiFn = catchAsync(async function (",  # 34
    "  req: Request,",
    "  res: Response,",
    ") {",
    "  return 1;",
    "});",
]
WRAPPED_SYMBOLS = [
    _sym("src/c.js", "c.catchAsync", 1, 3),
    _sym("src/c.js", "c.createUser", 4, 6, "variable"),
    _sym("src/c.js", "c.GET", 7, 12, "constant"),
    _sym("src/c.js", "c.getUser", 13, 15, "variable"),
    _sym("src/c.js", "c.both", 16, 16, "variable"),
    _sym("src/c.js", "c.nested", 17, 17, "variable"),
    _sym("src/c.js", "c.later", 18, 18, "variable"),
    _sym("src/c.js", "c.made", 19, 19, "variable"),
    _sym("src/c.js", "c.outer", 20, 22),
    _sym("src/c.js", "c.result", 23, 23, "variable"),
    _sym("src/c.js", "c.typed", 24, 24, "constant"),
    _sym("src/c.js", "c.names", 25, 25, "constant"),
    _sym("src/c.js", "c.timer", 26, 26, "constant"),
    _sym("src/c.js", "c.viaMember", 27, 27, "constant"),
    _sym("src/c.js", "c.PUT", 28, 33, "constant"),
    _sym("src/c.js", "c.multiFn", 34, 39, "variable"),
]


def _wrapped(line: int, at: str, *, nth: int = 0, symbols=WRAPPED_SYMBOLS):
    text = WRAPPED[line - 1]
    column = -1
    for _ in range(nth + 1):
        column = text.index(at, column + 1)
    frame = ProfileFrame(f"{ROOT}/src/c.js", line, "javascript", column=column + 1)
    res = resolve_frames(
        [frame],
        root=ROOT,
        symbols_by_file={"src/c.js": list(symbols)},
        read_lines=lambda _p: WRAPPED,
    )
    if res.resolved:
        hit = res.resolved[0]
        return hit.symbol.name, hit.folded
    return res.reasons[0]


def test_javascript_wrapped_handler_joins_the_const_it_is_bound_to() -> None:
    assert _wrapped(4, "async") == ("createUser", False)
    assert _wrapped(8, "async") == ("GET", False)  # the call opens a line above
    assert _wrapped(13, "(", nth=1) == ("getUser", False)  # function expression: its parameter list
    assert _wrapped(17, "req") == ("nested", False)  # first argument of nested wrappers
    assert _wrapped(24, "async") == ("typed", False)
    assert _wrapped(28, "async") == ("PUT", False)  # multi-line parameter list
    assert _wrapped(34, "(", nth=1) == ("multiFn", False)  # multi-line function expression


def test_javascript_curried_arrow_folds_into_its_function() -> None:
    # catchAsync's returned (req, res, next) => ... opens on catchAsync's own line.
    assert _wrapped(1, "(req") == ("catchAsync", True)
    # The outer arrow itself still joins unfolded.
    assert _wrapped(1, "(fn)") == ("catchAsync", False)


def test_javascript_curried_arrow_reads_async_as_a_keyword_only_before_a_space_or_bracket() -> None:
    syms = [_sym("src/d.js", "d.outer", 1, 1)]
    text = ["const outer = asyncx => (req) => req;"]
    frame = ProfileFrame(f"{ROOT}/src/d.js", 1, "javascript", column=text[0].index("(req") + 1)
    res = resolve_frames([frame], root=ROOT, symbols_by_file={"src/d.js": syms}, read_lines=lambda _p: text)
    assert [(r.symbol.name, r.folded) for r in res.resolved] == [("outer", True)]


def test_javascript_wrapped_shapes_that_do_not_single_out_the_handler_stay_skipped() -> None:
    assert _wrapped(16, "async") == "no_span"  # not the first argument
    assert _wrapped(5, "(x)") == "no_span"  # a callback written in the handler's body
    assert _wrapped(18, "async") == "no_span"  # awaited: not a wrapper call
    assert _wrapped(19, "async") == "no_span"  # a constructor
    assert _wrapped(23, "async") == "no_span"  # a parenthesised callee
    assert _wrapped(4, "res)") == "no_span"  # a column inside the parameter list
    assert _wrapped(25, "(u)") == "no_span"  # a method's callback, not the binding's function
    assert _wrapped(26, "()") == "no_span"  # a timer's callback
    assert _wrapped(27, "async") == "no_span"  # ceiling: a wrapper reached through a member
    assert _wrapped(29, "req") == "no_span"  # a column inside a multi-line parameter list


def test_javascript_wrapped_const_inside_a_function_folds_into_that_function() -> None:
    assert _wrapped(21, "async") == ("outer", True)


def test_javascript_wrapped_needs_one_binding_holding_the_line() -> None:
    twin = _sym("src/c.js", "c.other", 4, 6, "variable")
    assert _wrapped(4, "async", symbols=[*WRAPPED_SYMBOLS, twin]) == "no_span"


def test_drive_root_without_slash_and_unc_roots_fold_case() -> None:
    syms = {"a.py": [_sym("a.py", "a.f", 1, 3)]}
    frame = ProfileFrame("C:/A.py", 2, "python", function="f")
    assert len(resolve_frames([frame], root="C:", symbols_by_file=syms).resolved) == 1
    unc = ProfileFrame(r"\\SRV\share\repo\a.py", 2, "python", function="f")
    assert len(resolve_frames([unc], root="//srv/share/repo", symbols_by_file=syms).resolved) == 1


def test_file_url_scheme_is_case_insensitive() -> None:
    frame = ProfileFrame("FILE:///C:/work/repo/pkg/app.py", 5, "python", function="App.__init__")
    assert _one(_resolve(frame)) is PY_INIT


def test_dirty_paths_are_normalised() -> None:
    assert _resolve(_py(5, "App.__init__"), dirty_paths={"./pkg/app.py"}).skipped == {"dirty": 1}


def test_dirty_wins_over_generated() -> None:
    res = _resolve(_py(5, "App.__init__"), dirty_paths={"pkg/app.py"}, origins={"pkg/app.py": "generated"})
    assert res.skipped == {"dirty": 1}


def test_go_span_lookup_sees_functions_only() -> None:
    syms = {"t.go": [_sym("t.go", "t.T", 10, 20, "struct"), _sym("t.go", "t.f", 30, 40)]}
    frame = ProfileFrame(f"{ROOT}/t.go", 12, "go", function="t.x", start_line=10)
    assert resolve_frames([frame], root=ROOT, symbols_by_file=syms).skipped == {"no_span": 1}


def test_a_frame_outside_the_root_is_outside_whatever_its_language() -> None:
    frame = ProfileFrame("C:/Python/lib/json.py", 5, "unknown", function="x")  # type: ignore[arg-type]
    assert _resolve(frame).skipped == {"outside_root": 1}


def test_frame_paths_lists_only_files_under_the_root() -> None:
    from repowise.core.frame_resolver import frame_paths

    frames = [
        ProfileFrame(f"{ROOT}/pkg/app.py", 5, "python"),
        ProfileFrame("C:/work/other/pkg/app.py", 5, "python"),
        ProfileFrame("<built-in>", 0, "python"),
    ]
    assert frame_paths(frames, root=ROOT) == {"pkg/app.py"}


# -- Rust ---------------------------------------------------------------------


def test_rust_method_resolves_with_demangled_name() -> None:
    assert _one(_resolve(_rs(15, "cart::Cart::total::h123456789abcdef0"))) is RS_TOTAL
    assert _one(_resolve(_rs(15, "Cart::total"))) is RS_TOTAL
    assert _one(_resolve(_rs(15, "total"))) is RS_TOTAL


def test_rust_bare_function_resolves() -> None:
    assert _one(_resolve(_rs(27, "cart::helper::h123456789abcdef0"))) is RS_HELPER
    assert _one(_resolve(_rs(27, "helper"))) is RS_HELPER


def test_rust_method_mismatch_is_second_signal_mismatch() -> None:
    assert _resolve(_rs(15, "cart::Cart::add::h0123456789abcdef")).skipped == {"second_signal_mismatch": 1}
    assert _resolve(_rs(15, "cart::Other::total::h0123456789abcdef")).skipped == {"second_signal_mismatch": 1}


def test_rust_hash_cut_needs_sixteen_hex_digits() -> None:
    # A method named ``head`` is not a hash: the frame keeps its name.
    head = _sym("src/cart.rs", "src.cart.Cart.head", 14, 23, "method")
    symbols = {**SYMBOLS, "src/cart.rs": [RS_CART, head]}
    assert _one(_resolve(_rs(15, "cart::Cart::head"), symbols_by_file=symbols)) is head


def test_rust_type_line_is_not_put_on_the_file() -> None:
    assert _resolve(_rs(2, "cart::Cart")).skipped == {"no_span": 1}


def test_rust_frame_without_name_is_no_second_signal() -> None:
    assert _resolve(_rs(15, "")).skipped == {"no_second_signal": 1}


# -- Pascal --------------------------------------------------------------

PAS_CLASS = _sym("src/cart.pas", "cart.TCart", 3, 6, "class")
PAS_TOTAL = _sym("src/cart.pas", "cart.TCart.Total", 9, 18, "method")
PAS_TOTAL_STR = _sym("src/cart.pas", "cart.TCart.Total", 19, 19, "method")
PAS_SYMBOLS = {"src/cart.pas": [PAS_CLASS, PAS_TOTAL, PAS_TOTAL_STR], "src/demo.lpr": []}
PAS_SOURCE = {
    "src/cart.pas": [
        "unit cart;",
        "interface",
        "type TCart = class",
        "  function Total(N: Integer): Int64;",
        "  function Total(const S: string): Int64; overload;",
        "end;",
        "implementation",
        "",
        "function TCart.Total(N: Integer): Int64;",
        "  procedure Add(I: Integer);",
        "    PROCEDURE Deep;",
        "    begin Result := Result + I end;",
        "  begin Deep end;",
        "var I: Integer;",
        "begin",
        "  Result := 0;",
        "  for I := 1 to N do Add(I);",
        "end;",
        "function TCart.Total(const S: string): Int64; begin Result := Length(S) end;",
        "initialization",
        "  Prepare;",
        "end.",
    ]
}


def _pas(line: int, name: str, path: str = "src/cart.pas") -> ProfileFrame:
    return ProfileFrame(f"{ROOT}/{path}", line, "pascal", function=name)


def _pas_resolve(*frames: ProfileFrame, **kw):
    kw.setdefault("read_lines", PAS_SOURCE.get)
    return _resolve(*frames, symbols_by_file=PAS_SYMBOLS, **kw)


@pytest.mark.parametrize("name", ["Total", "TOTAL", "TCart.Total", "tcart.total"])
def test_pascal_joins_a_method_by_line_and_name_without_case(name: str) -> None:
    resolution = _pas_resolve(_pas(17, name))
    assert _one(resolution) is PAS_TOTAL
    assert not resolution.resolved[0].folded


def test_pascal_overloads_are_told_apart_by_the_line() -> None:
    assert _one(_pas_resolve(_pas(19, "Total"))) is PAS_TOTAL_STR


@pytest.mark.parametrize(("line", "name"), [(13, "Add"), (12, "Deep"), (12, "deep")])
def test_pascal_nested_routine_folds_into_its_parent(line: int, name: str) -> None:
    resolution = _pas_resolve(_pas(line, name))
    assert _one(resolution) is PAS_TOTAL
    assert resolution.resolved[0].folded


def test_pascal_name_of_no_routine_declared_above_the_line_is_a_mismatch() -> None:
    resolution = _pas_resolve(_pas(17, "Length"), _pas(10, "Deep"), _pas(17, "TOther.Total"))
    assert resolution.skipped == {"second_signal_mismatch": 3}


def test_pascal_nested_routine_needs_the_source() -> None:
    assert _pas_resolve(_pas(12, "Deep"), read_lines=None).skipped == {"no_source": 1}


def test_pascal_frame_without_a_name_has_no_second_signal() -> None:
    assert _pas_resolve(_pas(17, "")).skipped == {"no_second_signal": 1}


@pytest.mark.parametrize(
    ("line", "name", "path"),
    [
        (4, "$main", "src/demo.lpr"),
        (21, "$CART_$$_init$", "src/cart.pas"),
        (21, "$CART_$$_finalize$", "src/cart.pas"),
    ],
)
def test_pascal_program_and_unit_blocks_resolve_to_the_file(line: int, name: str, path: str) -> None:
    resolution = _pas_resolve(_pas(line, name, path))
    assert _one(resolution) is None
    assert not resolution.resolved[0].folded


def test_pascal_routine_outside_every_span_has_no_span() -> None:
    assert _pas_resolve(_pas(21, "Prepare")).skipped == {"no_span": 1}


# -- C and C++ -----------------------------------------------------------------

CPP_TREE = _sym("src/tree.cpp", "src.tree.Tree", 1, 1, "class")
CPP_FIND = _sym("src/tree.cpp", "src.tree.Tree.FindPairs", 10, 40, "method")
CPP_VISIT = _sym("src/tree.cpp", "src.tree.Tree.FindPairs.Visitor.Visit", 22, 25, "method")
CPP_FREE = _sym("src/tree.cpp", "src.tree.sBuild", 45, 50)
CPP_MUL = _sym("src/vec.inl", "src.vec.Vec.operator *", 5, 8, "method")
CPP_MAP_FIND = _sym("src/map.inl", "src.map.Map.Find", 3, 9, "method")
CPP_SYMBOLS = {
    "src/tree.cpp": [CPP_TREE, CPP_FIND, CPP_VISIT, CPP_FREE],
    "src/vec.inl": [CPP_MUL],
    "src/map.inl": [CPP_MAP_FIND],
    "src/plain.c": [_sym("src/plain.c", "src.plain.parse", 2, 9)],
}


def _cpp(
    line: int, name: str, path: str = "src/tree.cpp", start: int | None = None
) -> ProfileFrame:
    lang: FrameLanguage = "c" if path.endswith(".c") else "cpp"
    return ProfileFrame(f"{ROOT}/{path}", line, lang, function=name, start_line=start)


def _cpp_resolve(*frames: ProfileFrame):
    return _resolve(*frames, symbols_by_file=CPP_SYMBOLS)


@pytest.mark.parametrize(
    "name",
    [
        "ns::Tree::FindPairs",
        "ns::Tree::FindPairs(ns::Array<int, ns::Alloc<int> > const&, float) const",
        "void ns::Tree::FindPairs<ns::Visitor>(ns::Visitor&)",
        "decltype(auto) ns::Tree::FindPairs()",
    ],
)
def test_cpp_method_joins_by_line_name_and_class(name: str) -> None:
    resolution = _cpp_resolve(_cpp(20, name))
    assert _one(resolution) is CPP_FIND
    assert not resolution.resolved[0].folded


def test_cpp_template_class_method_joins_its_one_span() -> None:
    assert _one(_cpp_resolve(_cpp(5, "ns::Map<ns::Key, int>::Find", "src/map.inl"))) is CPP_MAP_FIND


@pytest.mark.parametrize("name", ["ns::Vec::operator*", "ns::Vec::operator*(float) const"])
def test_cpp_operator_joins_whatever_its_spacing(name: str) -> None:
    assert _one(_cpp_resolve(_cpp(6, name, "src/vec.inl"))) is CPP_MUL


def test_cpp_free_function_joins_by_name_under_its_namespace() -> None:
    assert _one(_cpp_resolve(_cpp(47, "ns::sBuild"))) is CPP_FREE


def test_c_function_joins_by_name() -> None:
    assert _one(_cpp_resolve(_cpp(4, "parse", "src/plain.c"))).name == "parse"


@pytest.mark.parametrize(
    "name",
    [
        "ns::Tree::FindPairs(int) const::Visitor::VisitBody",
        "ns::Tree::FindPairs(int)::{lambda(int)#1}::operator()(int) const",
        "ns::Tree::FindPairs()::$_0::operator()",
    ],
)
def test_cpp_lambda_or_local_class_folds_into_its_function(name: str) -> None:
    resolution = _cpp_resolve(_cpp(30, name))
    assert _one(resolution) is CPP_FIND
    assert resolution.resolved[0].folded


@pytest.mark.parametrize(
    "name",
    [
        "ns::Other::FindPairs",  # another class's method of the same name
        "ns::Tree::Insert",  # an inlined callee the index has no span for
        "std::__atomic_base::load",  # a library frame the compiler placed on a repo line
        "ns::Other::Run()::$_0::operator()",
        "FindPairs",  # a method's frame with no class to check
    ],
)
def test_cpp_name_that_disagrees_with_the_function_at_the_line_is_a_mismatch(name: str) -> None:
    assert _cpp_resolve(_cpp(20, name)).skipped == {"second_signal_mismatch": 1}


def test_cpp_local_class_method_joins_its_own_symbol_when_indexed() -> None:
    resolution = _cpp_resolve(_cpp(23, "ns::Tree::FindPairs(int) const::Visitor::Visit(int)"))
    assert _one(resolution) is CPP_VISIT
    assert not resolution.resolved[0].folded


def test_cpp_line_outside_every_function_is_no_span() -> None:
    assert _cpp_resolve(_cpp(43, "ns::Tree::FindPairs")).skipped == {"no_span": 1}


def test_cpp_line_zero_is_placed_by_the_declaration_line() -> None:
    assert _one(_cpp_resolve(_cpp(0, "ns::Tree::FindPairs", start=10))) is CPP_FIND
    assert _cpp_resolve(_cpp(0, "ns::Tree::FindPairs")).skipped == {"bad_line": 1}


def test_cpp_frame_without_a_name_has_no_second_signal() -> None:
    assert _cpp_resolve(_cpp(20, "")).skipped == {"no_second_signal": 1}


@pytest.mark.parametrize(
    ("name", "path", "line"),
    [
        ("parse.isra.0", "src/plain.c", 4),
        ("parse.constprop.0.isra.0", "src/plain.c", 4),
        ("parse.part.0", "src/plain.c", 4),
        ("parse.cold", "src/plain.c", 4),
        ("ns::Tree::FindPairs(int) [clone .isra.0]", "src/tree.cpp", 20),
        ("ns::Tree::FindPairs(int) [clone .constprop.0] [clone .cold]", "src/tree.cpp", 20),
    ],
)
def test_cpp_compiler_clone_is_its_function(name: str, path: str, line: int) -> None:
    resolution = _cpp_resolve(_cpp(line, name, path))
    assert _one(resolution).name in ("parse", "FindPairs")
    assert not resolution.resolved[0].folded


def test_openmp_region_body_folds_into_its_function() -> None:
    resolution = _cpp_resolve(_cpp(4, "parse._omp_fn.1", "src/plain.c"))
    assert _one(resolution).name == "parse"
    assert resolution.resolved[0].folded


@pytest.mark.parametrize("name", ["other.isra.0", "parse_all.isra.0", "parse.isra"])
def test_cpp_clone_of_another_function_is_still_a_mismatch(name: str) -> None:
    # ``parse.isra`` with no number is no suffix GCC writes, so the name stays as is.
    assert _cpp_resolve(_cpp(4, name, "src/plain.c")).skipped == {"second_signal_mismatch": 1}


# FindPairs (lines 10-40) with a lambda on lines 12-14 and a one-line lambda on 16.
CPP_LAMBDA_SOURCE = {
    "src/tree.cpp": [""] * 9
    + [
        "void Tree::FindPairs(int n) {",  # 10
        "  // a comment with a [bracket] and a { brace",
        "  auto pick = [&](const Node* a, const Node* b) -> bool {",  # 12
        '    return a->key("{") < b->key;',
        "  };",  # 14
        "  if (v[0]) { run(); }",
        "  std::sort(v.begin(), v.end(), [](int a, int b) { return a < b; });",  # 16
        "  Arr x = Arr{1, 2};",
    ]
    + [""] * 30,
}


@pytest.mark.parametrize("line", [12, 13, 14, 16])
def test_cpp_bare_operator_call_in_a_lambda_body_folds_into_its_function(line: int) -> None:
    resolution = _resolve(
        _cpp(line, "operator()"), symbols_by_file=CPP_SYMBOLS, read_lines=CPP_LAMBDA_SOURCE.get
    )
    assert _one(resolution) is CPP_FIND
    assert resolution.resolved[0].folded


@pytest.mark.parametrize("line", [10, 11, 15, 17])
def test_cpp_bare_operator_call_outside_any_lambda_is_a_mismatch(line: int) -> None:
    resolution = _resolve(
        _cpp(line, "operator()"), symbols_by_file=CPP_SYMBOLS, read_lines=CPP_LAMBDA_SOURCE.get
    )
    assert resolution.skipped == {"second_signal_mismatch": 1}


def _find_body(*body: str) -> dict[str, list[str]]:
    """FindPairs (lines 10-40) whose body starts at line 11."""
    return {"src/tree.cpp": [""] * 9 + ["void Tree::FindPairs(int n) {", *body] + [""] * 30}


@pytest.mark.parametrize(
    "body",
    [
        ("  int a[3]{", "    1,", "    2};"),  # an array's brace initializer
        ("  auto* p = new int[3]{", "    1,", "    2};"),
        ('  auto s = R"(x [&]{ y)";', "  int b = 0;", "  run(b);"),  # a raw string
        ("#if FAST", "  auto f = [&] {", "#else", "  auto f = [=] {", "#endif", "  };"),
        # A // comment continued by a backslash swallows the next line.
        ("  // note \\", "  auto fake = [] {", "  run(n);"),
    ],
)
def test_cpp_bare_operator_call_where_the_scan_cannot_see_a_lambda_is_a_mismatch(body) -> None:
    resolution = _resolve(
        _cpp(12, "operator()"), symbols_by_file=CPP_SYMBOLS, read_lines=_find_body(*body).get
    )
    assert resolution.skipped == {"second_signal_mismatch": 1}


@pytest.mark.parametrize(
    "body",
    [
        ("  return [&](int x) {", "    return x + n;", "  };"),
        ("  #define STEP 2  // don't", "  run([&] {", "    step(STEP);", "  });"),
    ],
)
def test_cpp_bare_operator_call_in_a_returned_or_passed_lambda_folds(body) -> None:
    line = 12 if len(body) == 3 else 13
    resolution = _resolve(
        _cpp(line, "operator()"), symbols_by_file=CPP_SYMBOLS, read_lines=_find_body(*body).get
    )
    assert _one(resolution) is CPP_FIND


def test_cpp_bare_operator_call_without_source_is_a_mismatch() -> None:
    resolution = _resolve(_cpp(13, "operator()"), symbols_by_file=CPP_SYMBOLS, read_lines=None)
    assert resolution.skipped == {"second_signal_mismatch": 1}


def test_an_unsymbolized_library_the_repo_built_is_outside_its_source() -> None:
    # pprof names only the file of an address with no symbols; a .so under the
    # checkout is a build output, never a source row, so it charges its caller.
    frame = ProfileFrame(f"{ROOT}/build/libfoo.so.1", 0, "unknown")
    assert _resolve(frame, symbols_by_file=CPP_SYMBOLS).skipped == {"outside_root": 1}


def test_checkout_reader_numbers_lines_as_git_does_past_a_form_feed(tmp_path) -> None:
    # C sources put a form feed between sections; the profile's line numbers do not break there.
    (tmp_path / "a.c").write_bytes(b"int a;\n\x0c\nint f(void) {\r\n  return 1;\n}\n")
    lines = checkout_reader(tmp_path)("a.c")
    assert lines is not None and lines[2] == "int f(void) {" and lines[3] == "  return 1;"


def test_form_feed_before_a_python_decorator_keeps_its_line(tmp_path) -> None:
    source = "x = 1\x0c\n@dec\ndef f():\n    return 1\n"
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "dec.py").write_bytes(source.encode("utf-8"))
    sym = _sym("pkg/dec.py", "pkg.dec.f", 3, 4)
    frame = _py(2, "f", path="pkg/dec.py")
    res = resolve_frames(
        [frame],
        root=ROOT,
        symbols_by_file={"pkg/dec.py": [sym]},
        read_lines=checkout_reader(tmp_path),
    )
    assert _one(res) is sym


def test_javascript_counts_u2028_and_u2029_as_line_terminators(tmp_path) -> None:
    source = "// note\u2028function send(body) { return 1; }\u2029function next(x) { return x; }\n"
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "sep.js").write_bytes(source.encode("utf-8"))
    send = _sym("lib/sep.js", "lib.sep.send", 2, 2)
    nxt = _sym("lib/sep.js", "lib.sep.next", 3, 3)
    res = resolve_frames(
        [_js(2, 14, path="lib/sep.js"), _js(3, 14, path="lib/sep.js")],
        root=ROOT,
        symbols_by_file={"lib/sep.js": [send, nxt]},
        read_lines=checkout_reader(tmp_path),
    )
    assert [r.symbol for r in res.resolved] == [send, nxt]


def test_commit_reader_splits_by_language_like_checkout_reader(tmp_path) -> None:
    import subprocess
    from repowise.core.evidence.add import _commit_reader

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True)
    (tmp_path / "a.py").write_bytes(b"a = 1\r\nb = 2\rc = 3\x0c\n@dec\ndef f(): pass\n")
    (tmp_path / "a.js").write_bytes("// note\u2028function send() {}\u2029return;\n".encode("utf-8"))
    subprocess.run(["git", "add", "a.py", "a.js"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_path, check=True)
    rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=tmp_path, text=True).strip()

    from_disk: set[str] = set()
    commit_read = _commit_reader(tmp_path, rev, from_disk)
    disk_read = checkout_reader(tmp_path)
    assert commit_read("a.py") == disk_read("a.py") == ["a = 1", "b = 2", "c = 3\x0c", "@dec", "def f(): pass", ""]
    assert commit_read("a.js") == disk_read("a.js") == ["// note", "function send() {}", "return;", ""]
    assert from_disk == set()


CPP_VALUE = _sym("lib/vfvalue.h", "lib.vfvalue.Value", 48, 90, "class")
CPP_VALUE_SYMBOLS = {
    "lib/vfvalue.h": [CPP_VALUE, _sym("lib/vfvalue.h", "lib.vfvalue.Value.isKnown", 60, 62, "method")]
}


@pytest.mark.parametrize(
    "name",
    ["ValueFlow::Value::Value", "ValueFlow::Value::Value(ValueFlow::Value const&)",
     "ValueFlow::Value::~Value", "ValueFlow::Value::operator=(ValueFlow::Value&&)"],
)
def test_cpp_member_the_compiler_wrote_at_its_class_line_folds_into_the_class(name: str) -> None:
    resolution = _resolve(_cpp(48, name, "lib/vfvalue.h"), symbols_by_file=CPP_VALUE_SYMBOLS)
    assert _one(resolution) is CPP_VALUE
    assert resolution.resolved[0].folded


CPP_SMALL_VECTOR = _sym("lib/smallvector.h", "lib.smallvector.SmallVector", 56, 70, "class")
CPP_TEMPLATE_SOURCE = {
    "lib/smallvector.h": [""] * 55
    + ["template<typename T, std::size_t N = 3>", "class SmallVector : public std::vector<T>", "{"]
    + [""] * 20
}


def test_cpp_member_the_compiler_wrote_for_a_template_folds_into_the_class_by_its_head_line() -> None:
    # The index starts a template class at its ``template <...>`` line; DWARF names the class line.
    symbols = {"lib/smallvector.h": [CPP_SMALL_VECTOR]}
    hit = _resolve(
        _cpp(57, "SmallVector::~SmallVector", "lib/smallvector.h"),
        symbols_by_file=symbols,
        read_lines=CPP_TEMPLATE_SOURCE.get,
    )
    assert _one(hit) is CPP_SMALL_VECTOR
    inside = _resolve(
        _cpp(58, "SmallVector::SmallVector", "lib/smallvector.h"),
        symbols_by_file=symbols,
        read_lines=CPP_TEMPLATE_SOURCE.get,
    )
    assert inside.skipped == {"no_span": 1}


@pytest.mark.parametrize(
    ("name", "line"),
    [
        ("ValueFlow::Value::Value", 49),  # not the class's own line
        ("ValueFlow::Value::Other", 48),  # not a member a compiler writes
        ("ValueFlow::Other::Other", 48),  # another class's constructor
        ("Value", 48),  # no class to check
    ],
)
def test_cpp_other_frames_at_a_class_line_stay_no_span(name: str, line: int) -> None:
    resolution = _resolve(_cpp(line, name, "lib/vfvalue.h"), symbols_by_file=CPP_VALUE_SYMBOLS)
    assert resolution.skipped == {"no_span": 1}


# -- Runtime root: where the code ran, read against the checkout -------------------

APP = "/app"


def test_a_runtime_root_places_frames_the_container_wrote() -> None:
    frame = ProfileFrame(f"{APP}/pkg/app.py", 5, "python", function="App.__init__")
    assert _one(_resolve(frame, root=APP)) is PY_INIT
    # The same frame read under the checkout's own path is another checkout's.
    assert _resolve(frame).skipped == {"outside_root": 1}


@pytest.mark.parametrize(
    "path",
    [
        "/srv/app/pkg/app.py",  # outside the runtime root, though the suffix matches
        "/app2/pkg/app.py",  # a sibling sharing the root's prefix
        f"{ROOT}/pkg/app.py",  # the checkout's path, not where the code ran
        "/app/.venv/lib/python3.12/site-packages/pkg/app.py",  # an installed copy under the root
        "/app/../pkg/app.py",
    ],
)
def test_a_path_outside_the_runtime_root_never_joins(path: str) -> None:
    frame = ProfileFrame(path, 5, "python", function="App.__init__")
    assert _resolve(frame, root=APP).skipped == {"outside_root": 1}


def test_a_posix_runtime_root_compares_with_case() -> None:
    frame = ProfileFrame("/APP/pkg/app.py", 5, "python", function="App.__init__")
    assert _resolve(frame, root=APP).skipped == {"outside_root": 1}


def test_an_app_url_is_put_under_the_runtime_root() -> None:
    # Sentry's JavaScript SDKs write app:///<path under the app's root>.
    assert app_url_path("app:///lib/response.js", root=APP) == "/app/lib/response.js"
    frame = ProfileFrame(app_url_path("app:///lib/response.js", root=APP), 5, "javascript", column=1)
    assert _one(_resolve(frame, root=APP)) is JS_SEND
    for path in ("app:///../lib/response.js", "app:///", "/srv/lib/response.js", "lib/response.js"):
        assert app_url_path(path, root=APP) == path, path


def test_the_resolver_itself_never_reads_an_app_url() -> None:
    # A profile never names one; only an SDK's frame, through app_url_path, is placed.
    frame = ProfileFrame("app:///lib/response.js", 5, "javascript", column=1)
    assert _resolve(frame, root=APP).skipped == {"outside_root": 1}


# -- Go: files named by module path (-trimpath, Sentry Go) ---------------------------

MODULES = {"github.com/acme/api": "", "github.com/acme/api/tools": "tools"}


def _go_at(path: str, start: int | None = 100) -> ProfileFrame:
    return ProfileFrame(path, 104, "go", function="api.(*Command).Flags", start_line=start)


def test_a_go_file_named_by_the_repos_module_path_is_put_under_the_root() -> None:
    (frame,) = anchor_module_frames([_go_at("github.com/acme/api/command.go")], root=APP,
                                    modules=MODULES)
    assert frame.path == "/app/command.go"
    assert _one(_resolve(frame, root=APP)) is GO_FLAGS


def test_the_longest_module_path_owns_a_nested_modules_files() -> None:
    frames = anchor_module_frames(
        [_go_at("github.com/acme/api/tools/gen/main.go"), _go_at("github.com/acme/api/toolsx/a.go")],
        root=APP, modules=MODULES,
    )
    assert [f.path for f in frames] == ["/app/tools/gen/main.go", "/app/toolsx/a.go"]


@pytest.mark.parametrize(
    "path",
    [
        "runtime/proc.go",  # the standard library
        "github.com/gin-gonic/gin/context.go",  # a dependency
        "github.com/acme/api@v1.2.0/command.go",  # this module at a released version
        "github.com/acme/api/tools@v0.1.0/gen/main.go",  # a nested module at a version
        "github.com/acme/api/v2@v2.0.0/command.go",  # the module's next major version
        "github.com/acme/apix/command.go",  # a module sharing the prefix
        "example.com/github.com/acme/api/command.go",  # the module path as a suffix
        "github.com/acme/api/../secrets/x.go",
        "/build/github.com/acme/api/command.go",  # absolute: the runtime root decides
    ],
)
def test_any_other_go_path_is_left_as_it_is(path: str) -> None:
    frame = _go_at(path)
    assert anchor_module_frames([frame], root=APP, modules=MODULES) == [frame]


def test_only_go_frames_are_anchored_by_module_path() -> None:
    frame = ProfileFrame("github.com/acme/api/command.py", 5, "python", function="f")
    assert anchor_module_frames([frame], root=APP, modules=MODULES) == [frame]


def test_a_go_frame_with_no_start_line_is_skipped_not_guessed() -> None:
    # Sentry's Go SDK records no start line: the second signal is missing.
    (frame,) = anchor_module_frames([_go_at("github.com/acme/api/command.go", start=None)],
                                    root=APP, modules=MODULES)
    assert _resolve(frame, root=APP).skipped == {"no_second_signal": 1}


# -- Python frames an error tracker reported ----------------------------------------


@pytest.mark.parametrize(
    ("filename", "abs_path", "in_app", "expected"),
    [
        # Under the runtime root: the absolute path, as the runtime saw it.
        ("pkg/app.py", "/app/pkg/app.py", True, "/app/pkg/app.py"),
        ("pkg/app.py", "/app/pkg/app.py", None, "/app/pkg/app.py"),
        # Deployed elsewhere: outside the root, never re-read by its relative name.
        ("pkg/app.py", "/srv/www/pkg/app.py", True, "/srv/www/pkg/app.py"),
        ("pkg/app.py", "/srv/www/pkg/app.py", None, "/srv/www/pkg/app.py"),
        # No absolute path: the relative name, only for an in-app frame.
        ("pkg/app.py", None, True, "pkg/app.py"),
        ("pkg/app.py", "pkg/app.py", True, "pkg/app.py"),
        ("pkg/app.py", None, None, None),
        # A library, or an installed copy of the repo's own package: never placed.
        ("pkg/app.py", "/app/pkg/app.py", False, None),
        ("pkg/app.py", "/usr/local/lib/python3.12/site-packages/pkg/app.py", True, None),
        ("pkg/app.py", "/usr/lib/python3/dist-packages/pkg/app.py", True, None),
        ("pkg/app.py", "/app/.venv/lib/python3.12/site-packages/pkg/app.py", True, None),
        ("pkg/app.py", "C:\\app\\venv\\Lib\\site-packages\\pkg\\app.py", True, None),
        # A relative name that climbs out names no file.
        ("../pkg/app.py", None, True, None),
    ],
)
def test_a_python_error_frame_takes_the_path_the_runtime_root_reads(
    filename, abs_path, in_app, expected
) -> None:
    assert python_runtime_path(filename, abs_path, in_app=in_app, root=APP) == expected


def test_an_in_app_relative_name_is_anchored_only_when_the_index_holds_it() -> None:
    frames = [ProfileFrame(p, 5, "python", function="App.__init__")
              for p in ("pkg/app.py", "app.py")]
    anchored = anchor_relative_frames(frames, root=APP, indexed=SYMBOLS)
    assert [f.path for f in anchored] == ["/app/pkg/app.py", "app.py"]
    res = _resolve(*anchored, root=APP)
    assert [r.symbol for r in res.resolved] == [PY_INIT]
    assert res.skipped == {"outside_root": 1}


# -- Executing positions: an error's stack, not a profile's function starts --------

ERR_JS = "lib/users.js"
ERR_JS_LINES = [
    "function getUser(id) {",  # 1
    "  const rows = db.find(id);",  # 2
    "  return rows.map(r => r.name.trim());",  # 3
    "}",  # 4
    "const handler = async (req) => {",  # 5
    "  throw new Error('x');",  # 6
    "};",  # 7
    "function outer() {",  # 8
    "  function inner() {",  # 9
    "    throw new Error('y');",  # 10
    "  }",  # 11
    "  return inner();",  # 12
    "}",  # 13
    "function a(){return 1} function b(){throw new Error()}",  # 14
]
ERR_GET = _sym(ERR_JS, "users.getUser", 1, 4)
ERR_HANDLER = _sym(ERR_JS, "users.handler", 5, 7)
ERR_OUTER = _sym(ERR_JS, "users.outer", 8, 13)
ERR_INNER = _sym(ERR_JS, "users.outer.inner", 9, 11)
ERR_A = _sym(ERR_JS, "users.a", 14, 14)
ERR_B = _sym(ERR_JS, "users.b", 14, 14)
ERR_SYMBOLS = {ERR_JS: [ERR_GET, ERR_HANDLER, ERR_OUTER, ERR_INNER, ERR_A, ERR_B]}


def _ran(line: int, column: int | None, name: str, *, source: bool = True):
    frame = ProfileFrame(f"{ROOT}/{ERR_JS}", line, "javascript", function=name, column=column)
    return resolve_frames(
        [frame], root=ROOT, symbols_by_file=ERR_SYMBOLS, executing=True,
        read_lines={ERR_JS: ERR_JS_LINES}.get if source else None,
    )


def _placed(res) -> tuple:
    assert len(res.resolved) == 1, res.reasons
    return res.resolved[0].symbol, res.resolved[0].folded


@pytest.mark.parametrize(
    "name", ["getUser", "async getUser", "UserService.getUser", "Object.getUser [as get]"]
)
def test_an_error_frame_joins_the_function_its_name_and_line_agree_on(name: str) -> None:
    assert _placed(_ran(2, 16, name)) == (ERR_GET, False)


def test_an_error_frame_whose_name_is_another_functions_is_a_mismatch() -> None:
    assert _ran(2, 16, "deleteUser").skipped == {"second_signal_mismatch": 1}


def test_a_line_in_no_function_is_no_span() -> None:
    assert _ran(15, 1, "getUser").skipped == {"no_span": 1}
    assert _ran(15, 1, "<anonymous>").skipped == {"no_span": 1}


def test_an_arrow_starting_on_the_throwing_line_is_never_guessed() -> None:
    # Named for the function that ran the line, the frame is getUser's own.
    assert _placed(_ran(3, 3, "getUser")) == (ERR_GET, False)
    # Anonymous, at a column inside the arrow: the arrow ran, not getUser itself.
    assert _ran(3, 26, "<anonymous>").skipped == {"ambiguous": 1}
    assert _ran(3, None, "").skipped == {"ambiguous": 1}


def test_an_anonymous_frame_folds_into_the_one_function_holding_its_line() -> None:
    assert _placed(_ran(2, 16, "<anonymous>")) == (ERR_GET, True)
    assert _placed(_ran(6, 9, "")) == (ERR_HANDLER, True)
    assert _ran(2, 16, "<anonymous>", source=False).skipped == {"no_source": 1}


def test_a_bound_arrow_joins_by_its_binding_name() -> None:
    assert _placed(_ran(6, 9, "handler")) == (ERR_HANDLER, False)


def test_nested_functions_take_their_own_lines() -> None:
    assert _placed(_ran(10, 11, "inner")) == (ERR_INNER, False)
    assert _placed(_ran(12, 10, "outer")) == (ERR_OUTER, False)
    # outer's name on a line inside inner: inner ran it, so the frame is not outer's.
    assert _ran(10, 11, "outer").skipped == {"second_signal_mismatch": 1}
    assert _placed(_ran(10, 11, "<anonymous>")) == (ERR_INNER, True)
    # A Firefox-style made-up nested name reads as anonymous.
    assert _placed(_ran(10, 11, "outer/inner<")) == (ERR_INNER, True)


def test_a_minified_line_without_a_map_never_joins() -> None:
    # Several functions open before the column: even the right name is not enough.
    assert _ran(14, 37, "b").skipped == {"ambiguous": 1}
    assert _ran(14, 37, "t").skipped == {"second_signal_mismatch": 1}
    assert _ran(14, 37, "<anonymous>").skipped == {"ambiguous": 1}


def test_a_profile_reads_the_same_frame_as_a_function_start() -> None:
    # Without executing, line:column is where a function starts (V8 profiles): a
    # function starting on getUser's body line folds into it; one at a function's
    # own start joins it; the anonymous-fold and name rules never apply.
    def profiled(line: int, column: int, name: str):
        frame = ProfileFrame(f"{ROOT}/{ERR_JS}", line, "javascript", function=name, column=column)
        return resolve_frames([frame], root=ROOT, symbols_by_file=ERR_SYMBOLS,
                              read_lines={ERR_JS: ERR_JS_LINES}.get)

    assert _placed(profiled(2, 16, "anything")) == (ERR_GET, True)
    assert _placed(profiled(1, 17, "other")) == (ERR_GET, False)
    assert _placed(profiled(9, 17, "x")) == (ERR_INNER, False)


def _ran_in(lines: list[str], symbols: list, line: int, column: int | None, name: str):
    frame = ProfileFrame(f"{ROOT}/lib/x.js", line, "javascript", function=name, column=column)
    return resolve_frames([frame], root=ROOT, symbols_by_file={"lib/x.js": symbols},
                          read_lines={"lib/x.js": lines}.get, executing=True)


def test_a_same_named_function_inside_another_is_ambiguous() -> None:
    lines = ["function t() {", "  x();", "  function t() {", "    y();", "  }", "}"]
    outer, inner = _sym("lib/x.js", "x.t", 1, 6), _sym("lib/x.js", "x.t.t", 3, 5)
    assert _ran_in(lines, [outer, inner], 4, 5, "t").skipped == {"ambiguous": 1}
    assert _placed(_ran_in(lines, [outer, inner], 2, 3, "t")) == (outer, False)


def test_new_names_only_its_own_classes_constructor() -> None:
    lines = ["class Cart {", "  constructor() {", "    this.x = make();", "  }", "}"]
    ctor = _sym("lib/x.js", "x.Cart.constructor", 2, 4, "method")
    assert _placed(_ran_in(lines, [ctor], 3, 14, "new Cart")) == (ctor, False)
    assert _ran_in(lines, [ctor], 3, 14, "new Order").skipped == {"second_signal_mismatch": 1}


def test_a_binding_joins_only_when_its_value_opens_a_function() -> None:
    lines = ["const config = wrap({", "  a: load(),", "});",
             "const h = async (req) => {", "  go(req);", "};"]
    config = _sym("lib/x.js", "x.config", 1, 3, "variable")
    h = _sym("lib/x.js", "x.h", 4, 6, "variable")
    assert _ran_in(lines, [config, h], 2, 6, "config").skipped == {"no_span": 1}
    assert _placed(_ran_in(lines, [config, h], 5, 3, "h")) == (h, False)
    assert _ran_in(lines, [config, h], 5, 3, "h").resolved[0].symbol is h


def test_an_anonymous_frame_on_a_signature_or_closing_line_is_not_folded() -> None:
    lines = ["function run() {", "  go();", "}).then(function () {"]
    run = _sym("lib/x.js", "x.run", 1, 3)
    assert _ran_in(lines, [run], 3, 1, "").skipped == {"second_signal_mismatch": 1}
    assert _placed(_ran_in(lines, [run], 2, 3, "")) == (run, True)


def test_an_anonymous_frames_column_counts_utf16_units() -> None:
    # The emoji is two UTF-16 units: column 12 is just before the arrow.
    lines = ["function run() {", "  s = '😀'; f(() => g());", "}"]
    run = _sym("lib/x.js", "x.run", 1, 3)
    assert _placed(_ran_in(lines, [run], 2, 12, "")) == (run, True)
    assert _ran_in(lines, [run], 2, 25, "").skipped == {"ambiguous": 1}
    # No usable column: the whole line is read.
    assert _ran_in(lines, [run], 2, 0, "").skipped == {"ambiguous": 1}
    assert _ran_in(lines, [run], 2, None, "").skipped == {"ambiguous": 1}


GO_FUNC = _sym("command.go", "command.Execute", 130, 140, "function")
GO_SYMBOLS = {"command.go": [GO_FLAGS, GO_PARENT, GO_FUNC]}


def _go_ran(line: int, name: str, start: int | None = None):
    frame = ProfileFrame(f"{ROOT}/command.go", line, "go", function=name, start_line=start)
    return resolve_frames([frame], root=ROOT, symbols_by_file=GO_SYMBOLS, executing=True)


@pytest.mark.parametrize(
    "name",
    ["github.com/spf13/cobra.(*Command).Flags", "cobra.Command.Flags",
     "cobra.(*Command[...]).Flags"],
)
def test_a_go_error_frame_joins_by_receiver_and_name(name: str) -> None:
    assert _placed(_go_ran(104, name)) == (GO_FLAGS, False)


def test_a_go_function_frame_joins_a_function_never_a_method() -> None:
    assert _placed(_go_ran(135, "github.com/spf13/cobra.Execute")) == (GO_FUNC, False)
    assert _go_ran(104, "cobra.Flags").skipped == {"second_signal_mismatch": 1}


@pytest.mark.parametrize(
    "name", ["cobra.(*Command).HasParent", "cobra.(*Other).Flags", "cobra", ""]
)
def test_a_go_error_frame_whose_name_disagrees_is_skipped(name: str) -> None:
    res = _go_ran(104, name)
    assert res.resolved == ()
    assert set(res.skipped) <= {"second_signal_mismatch", "no_second_signal"}


def test_a_go_closure_folds_into_the_function_that_holds_it() -> None:
    assert _placed(_go_ran(105, "cobra.(*Command).Flags.func1")) == (GO_FLAGS, True)
    assert _go_ran(105, "cobra.(*Command).Other.func1").skipped == {"second_signal_mismatch": 1}


def test_a_go_error_frame_outside_every_function_is_no_span() -> None:
    assert _go_ran(115, "cobra.(*Command).Flags").skipped == {"no_span": 1}
    # The package initializer runs the file's var declarations: the file.
    res = _go_ran(115, "github.com/spf13/cobra.init")
    assert [(r.path, r.symbol) for r in res.resolved] == [("command.go", None)]


def test_a_go_frame_with_a_start_line_keeps_the_start_line_check() -> None:
    assert _placed(_go_ran(104, "cobra.(*Command).Anything", start=100)) == (GO_FLAGS, False)
    assert _go_ran(104, "cobra.(*Command).Flags", start=101).skipped == {"second_signal_mismatch": 1}


def test_a_profile_go_frame_with_no_start_line_still_has_no_second_signal() -> None:
    frame = ProfileFrame(f"{ROOT}/command.go", 104, "go", function="cobra.(*Command).Flags")
    res = resolve_frames([frame], root=ROOT, symbols_by_file=GO_SYMBOLS)
    assert res.skipped == {"no_second_signal": 1}


def test_python_error_frames_join_as_profile_frames_do() -> None:
    frame = _py(5, "__init__")
    assert _placed(_resolve(frame, executing=True)) == _placed(_resolve(frame))


def test_a_named_frame_in_an_unindexed_callback_on_the_line_is_not_guessed() -> None:
    # The callback's ``a`` threw; the index holds only the declaration on the line.
    lines = ["function a() {} [0].map(function a(){ throw Error(); });"]
    decl = _sym("lib/x.js", "x.a", 1, 1)
    assert _ran_in(lines, [decl], 1, 40, "a").skipped == {"ambiguous": 1}
    assert _ran_in(lines, [decl], 1, None, "a").skipped == {"ambiguous": 1}


def test_a_binding_holding_a_calls_result_is_not_the_function_that_ran() -> None:
    lines = ["const result = [0].map(function result() {", "  throw Error();", "});"]
    result = _sym("lib/x.js", "x.result", 1, 3, "variable")
    assert _ran_in(lines, [result], 2, 3, "result").skipped == {"no_span": 1}


def test_a_go_init_function_joins_by_its_runtime_name() -> None:
    init = _sym("command.go", "command.init", 150, 155, "function")
    frame = ProfileFrame(f"{ROOT}/command.go", 152, "go", function="main.init.0")
    res = resolve_frames([frame], root=ROOT, symbols_by_file={"command.go": [init]}, executing=True)
    assert _placed(res) == (init, False)


def test_a_named_frame_inside_an_unindexed_inner_function_of_that_name_is_not_the_outer() -> None:
    # Only the outer run() is indexed; the inner run(), declared on an earlier
    # line, encloses the throw, so the frame is the inner one's.
    lines = [
        "function run() {",  # 1
        "  setup();",  # 2
        "  function run() {",  # 3
        "    work();",  # 4
        "    throw new Error('x');",  # 5
        "  }",  # 6
        "  return run();",  # 7
        "}",  # 8
    ]
    outer = _sym("lib/x.js", "x.run", 1, 8)
    assert _ran_in(lines, [outer], 5, 5, "run").skipped == {"second_signal_mismatch": 1}
    assert _ran_in(lines, [outer], 5, None, "run").skipped == {"second_signal_mismatch": 1}
    # The outer function's own lines still join it.
    assert _placed(_ran_in(lines, [outer], 2, 3, "run")) == (outer, False)
    assert _placed(_ran_in(lines, [outer], 7, 3, "run")) == (outer, False)


def test_a_named_callback_spanning_lines_blocks_its_same_named_enclosing_function() -> None:
    lines = [
        "export function load(items: string[]): void {",  # 1
        "  items.forEach(function load(item) {",  # 2
        "    use(item);",  # 3
        "  });",  # 4
        "}",  # 5
    ]
    outer = _sym("lib/x.ts", "x.load", 1, 5)
    frame = ProfileFrame(f"{ROOT}/lib/x.ts", 3, "javascript", function="load", column=5)
    res = resolve_frames([frame], root=ROOT, symbols_by_file={"lib/x.ts": [outer]},
                         read_lines={"lib/x.ts": lines}.get, executing=True)
    assert res.skipped == {"second_signal_mismatch": 1}


def test_a_named_frame_in_a_function_the_parse_could_not_read_is_not_guessed() -> None:
    # A syntax error inside run(): the parse may have hidden an inner function.
    lines = ["function run() {", "  let x = @@;", "  work();", "}"]
    outer = _sym("lib/x.js", "x.run", 1, 4)
    assert _ran_in(lines, [outer], 3, 3, "run").skipped == {"ambiguous": 1}


def test_bound_arrows_class_fields_and_tsx_still_join_by_name() -> None:
    lines = [
        "const handler = async (req: Request) => {",  # 1
        "  return <Page id={req.id} />;",  # 2
        "};",  # 3
        "class Cart {",  # 4
        "  total = (items: number[]) => {",  # 5
        "    return items.length;",  # 6
        "  };",  # 7
        "}",  # 8
    ]
    handler = _sym("lib/x.tsx", "x.handler", 1, 3, "variable")
    total = _sym("lib/x.tsx", "x.Cart.total", 5, 7, "method")
    for line, name, symbol in ((2, "handler", handler), (6, "total", total)):
        frame = ProfileFrame(f"{ROOT}/lib/x.tsx", line, "javascript", function=name, column=5)
        res = resolve_frames([frame], root=ROOT, symbols_by_file={"lib/x.tsx": [handler, total]},
                             read_lines={"lib/x.tsx": lines}.get, executing=True)
        assert _placed(res) == (symbol, False), name


def test_a_function_starting_later_on_the_symbols_last_line_is_not_the_symbol() -> None:
    lines = ["function run() {", "  setup();", '} ({ "run"() { throw new Error("x"); } }).run();']
    outer = _sym("lib/x.js", "x.run", 1, 3)
    assert _ran_in(lines, [outer], 3, 22, "Object.run").resolved == ()


def test_a_columnless_frame_on_a_line_holding_an_unindexed_method_is_not_guessed() -> None:
    lines = ["function run() {", '  const o = { run() { throw new Error("x"); } };', "  o.run();", "}"]
    outer = _sym("lib/x.js", "x.run", 1, 4)
    assert _ran_in(lines, [outer], 2, None, "Object.run").resolved == ()
    assert _placed(_ran_in(lines, [outer], 3, None, "run")) == (outer, False)


def test_a_decorated_method_still_joins_its_own_lines() -> None:
    lines = ["class A {", "  @trace()", "  run(): void {", "    work();", "  }", "}"]
    run = _sym("lib/x.ts", "x.A.run", 2, 5, "method")
    frame = ProfileFrame(f"{ROOT}/lib/x.ts", 4, "javascript", function="A.run", column=5)
    res = resolve_frames([frame], root=ROOT, symbols_by_file={"lib/x.ts": [run]},
                         read_lines={"lib/x.ts": lines}.get, executing=True)
    assert _placed(res) == (run, False)



def test_a_sibling_method_on_the_symbols_own_line_is_not_the_symbol() -> None:
    lines = ['function run() {} ({ run() { throw new Error("x"); } }).run();']
    decl = _sym("lib/x.js", "x.run", 1, 1)
    assert _ran_in(lines, [decl], 1, 30, "Object.run").resolved == ()


def test_a_columnless_frame_beside_a_sibling_spanning_lines_is_not_guessed() -> None:
    lines = ["class C { run() {} } ({ run() {", '  throw new Error("x");', "} }).run();"]
    method = _sym("lib/x.js", "x.C.run", 1, 1, "method")
    assert _ran_in(lines, [method], 1, None, "Object.run").resolved == ()


def test_a_columnless_frame_on_a_one_line_function_joins_it() -> None:
    lines = ['function run() { throw new Error("x"); }']
    decl = _sym("lib/x.js", "x.run", 1, 1)
    assert _placed(_ran_in(lines, [decl], 1, None, "run")) == (decl, False)
    assert _placed(_ran_in(lines, [decl], 1, 1, "run")) == (decl, False)


def test_a_syntax_error_outside_the_symbol_does_not_block_it() -> None:
    lines = ["function run() {", "  work();", "}", "let x = @@;"]
    run = _sym("lib/x.js", "x.run", 1, 3)
    assert _placed(_ran_in(lines, [run], 2, 3, "run")) == (run, False)



def test_two_functions_starting_on_the_symbols_line_leave_its_own_unknown() -> None:
    # The quoted method is not indexed; B.run is. Neither may claim the frame.
    lines = ['const a = { "run"() { throw Error("x"); } }; class B { run() {} }']
    b_run = _sym("lib/x.js", "x.B.run", 1, 1, "method")
    assert _ran_in(lines, [b_run], 1, 23, "Object.run").resolved == ()
    # A callback inside the symbol's own function is no rival.
    lines = ["function run() { return [1].map((x) => x.y.z); }"]
    run = _sym("lib/x.js", "x.run", 1, 1)
    assert _placed(_ran_in(lines, [run], 1, 18, "run")) == (run, False)
