"""Import time as rows: a Python module body's time is the row ``<path>::<module>``."""

from __future__ import annotations

import json
import marshal

import pytest

from repowise.core.evidence import parse_evidence
from repowise.core.evidence.format_v1 import is_import_row
from repowise.core.evidence.ingest import IndexedSymbol, join_entries, symbol_lookup
from repowise.core.evidence.next_step import next_step
from repowise.core.evidence.profile_convert import convert_profile, package_name
from repowise.core.evidence.profile_formats import profile_formats
from tests.unit.evidence.test_profile_formats import ROOT, SYMBOLS, _f

_SITE = "C:\\venv\\Lib\\site-packages"
# Indexed files with no symbols: only a top level.
_INDEXED = {**SYMBOLS, "pkg/db.py": [], "pkg/other.py": []}

FRAMES = [
    {"name": "<module>", "file": "C:\\venv\\Scripts\\app.py", "line": 1},  # 0 entry script
    {"name": "<module>", "file": _f("pkg\\app.py"), "line": 1},  # 1
    {"name": "_find_and_load", "file": "<frozen importlib._bootstrap>", "line": 1},  # 2
    {"name": "<module>", "file": _f("pkg\\db.py"), "line": 1},  # 3
    {"name": "<module>", "file": f"{_SITE}\\sqlalchemy\\__init__.py", "line": 1},  # 4
    {"name": "Mapper.configure", "file": f"{_SITE}\\sqlalchemy\\orm\\mapper.py", "line": 9},  # 5
    {"name": "get_code", "file": "<frozen importlib._bootstrap_external>", "line": 1},  # 6
    {"name": "<module>", "file": "C:\\Python\\Lib\\json\\__init__.py", "line": 1},  # 7
    {"name": "App.run", "file": _f("pkg\\app.py"), "line": 10},  # 8
    {"name": "<module>", "file": _f("pkg\\other.py"), "line": 1},  # 9
    {"name": "loads", "file": "C:\\Python\\Lib\\json\\decoder.py", "line": 3},  # 10
]
SAMPLES = [
    ([0, 1, 2, 3, 2, 4, 5], 6),  # app imports db, which imports sqlalchemy
    ([0, 1, 2, 3], 2),  # db's own top-level code
    ([0, 1, 2, 6], 1),  # the machinery loading db's code
    ([0, 1, 2, 7], 1),  # app imports json
    ([0, 1, 8, 2, 9], 3),  # App.run imports other lazily: an import of its own
    ([0, 1, 8, 2, 10], 2),  # App.run imports a library itself: its own cost
    ([0, 1, 8], 5),  # App.run's own code
]


def _convert(frames=FRAMES, samples=SAMPLES):
    doc = {
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "exporter": "py-spy@0.4.3",
        "shared": {"frames": frames},
        "profiles": [
            {
                "type": "sampled",
                "unit": "seconds",
                "samples": [s for s, _ in samples],
                "weights": [w for _, w in samples],
            }
        ],
    }
    run = profile_formats.get("speedscope").read(json.dumps(doc).encode())
    return convert_profile(run, root=ROOT, symbols_by_file=_INDEXED, value_kind="wall")


def _entries(conv) -> dict[tuple[str, str], dict]:
    return {(e["path"], e["function"]): e for e in conv.document["symbols"]}


def test_each_module_is_a_row_of_its_own_import_cost() -> None:
    conv = _convert()
    entries = _entries(conv)
    app = entries[("pkg/app.py", "<module>")]
    db = entries[("pkg/db.py", "<module>")]
    assert "line" not in app
    # app.py's self time is only its own import: the machinery finding db.py
    # and the json it loads. The whole import, db.py included, is inclusive.
    assert app["self"] == 2 and app["total"] == 20
    # The repo module it imports is named by path; db.py ranks by its own cost.
    assert app["inside"] == [
        {"name": "pkg.app.App.run", "kind": "repo", "share": 0.5},
        {"name": "pkg/db.py", "kind": "import", "share": 0.4},
        {"name": "_find_and_load", "kind": "import", "share": 0.05},
    ]
    assert db["self"] == 8 and db["total"] == 8
    # Libraries by top-level package (the standard library too), never by frame.
    # db.py was imported (not the entry script), so a library it loads that the
    # run never ran says so.
    assert db["inside"] == [
        {"name": "sqlalchemy", "kind": "library", "share": 0.75, "called": False},
        {"name": "(own code)", "kind": "own", "share": 0.25},
    ]
    assert db["drivers"] == [{"function": "<module>", "path": "pkg/app.py", "share": 1.0}]
    # A module a function imports starts its own row, driven by that function,
    # and the import's time is the function's: its call started it.
    other = entries[("pkg/other.py", "<module>")]
    assert other["self"] == 0 and other["total"] == 3
    assert other["drivers"] == [
        {"function": "pkg.app.App.run", "path": "pkg/app.py", "line": 3, "share": 1.0}
    ]
    # A library a function imports stays that function's cost too; the repo
    # module it imports is named by path.
    run = entries[("pkg/app.py", "pkg.app.App.run")]
    assert run["self"] == 10
    assert run["inside"] == [
        {"name": "(own code)", "kind": "own", "share": 0.5},
        {"name": "pkg/other.py", "kind": "import", "share": 0.3},
        {
            "name": "_find_and_load",
            "kind": "import",
            "share": 0.2,
            "leaf": {"name": "loads", "kind": "library", "share": 0.2},
        },
    ]
    # The run split counts what App.run's call imported as repo code, as its
    # row does: the repo module (3) and the standard library it imports
    # itself (json, 2). The module-level imports (sqlalchemy 6, json 1) load
    # libraries no function asked for: import time, in neither bucket.
    assert conv.self_unattributed == {}
    assert conv.repo_self == 10
    assert conv.libraries == 0


_RE_COMPILE = {"name": "compile", "file": r"C:\Python\Lib\re\__init__.py", "line": 1}
_BUILTIN_IMPORT = {"name": "<built-in method builtins.__import__>", "file": "~", "line": 0}
_LAZY_GETATTR = {"name": "__getattr__", "file": rf"{_SITE}\lazylib\__init__.py", "line": 9}
_PROXY_GETATTR = {"name": "Proxy.__getattr__", "file": rf"{_SITE}\lazylib\__init__.py", "line": 30}
_MODULE_GETATTR = {"name": "__getattr__", "file": rf"{_SITE}\lazylib\proxy.py", "line": 9}
_IMPORT_MODULE = {"name": "import_module", "file": r"C:\Python\Lib\importlib\__init__.py", "line": 88}


@pytest.mark.parametrize(
    ("frames", "libraries", "why"),
    [
        ([FRAMES[0], FRAMES[2], FRAMES[3], FRAMES[2], FRAMES[4]], 0, "db.py imports sqlalchemy"),
        (
            [FRAMES[0], FRAMES[2], FRAMES[3], _BUILTIN_IMPORT, FRAMES[2], FRAMES[4]],
            0,
            "cProfile shows the built-in __import__ above the machinery",
        ),
        (
            [FRAMES[0], FRAMES[2], FRAMES[3], _LAZY_GETATTR, _IMPORT_MODULE, FRAMES[2], FRAMES[4]],
            0,
            "db.py reads lib.x, which a library's __getattr__ loads on first use",
        ),
        ([FRAMES[0], FRAMES[2], FRAMES[3], _LAZY_GETATTR], 5, "a __getattr__ that imports nothing"),
        (
            [FRAMES[0], FRAMES[2], FRAMES[3], _PROXY_GETATTR, _IMPORT_MODULE, FRAMES[2], FRAMES[4]],
            5,
            "a proxy class's __getattr__ is a method call, not a lazy module loader",
        ),
        (
            [FRAMES[0], FRAMES[2], FRAMES[3], _MODULE_GETATTR, _IMPORT_MODULE, FRAMES[2], FRAMES[4]],
            5,
            "a __getattr__ outside a package's __init__.py is not read as a lazy loader",
        ),
        ([FRAMES[0], FRAMES[2], FRAMES[3], _RE_COMPILE], 5, "db.py calls re.compile"),
        (
            [FRAMES[0], FRAMES[2], FRAMES[3], _RE_COMPILE, FRAMES[2], FRAMES[4]],
            5,
            "a library db.py calls imports another: a call first, so library time",
        ),
    ],
)
def test_a_library_a_module_body_imports_is_import_time_not_library_time(
    frames: list[dict], libraries: int, why: str
) -> None:
    conv = _convert(frames, [(list(range(len(frames))), 5)])
    # The module row keeps the time either way; only the run split differs.
    assert _entries(conv)[("pkg/db.py", "<module>")]["self"] == 5, why
    assert conv.libraries == libraries, why
    assert conv.repo_self == 0, why


_CLASS_BODY = {"name": "App", "file": _f(r"pkg\app.py"), "line": 1}
_CLASS_LAMBDA = {"name": "App.<lambda>", "file": _f(r"pkg\app.py"), "line": 2}
_APP_LOAD = {"name": "App.load", "file": _f(r"pkg\app.py"), "line": 24}


@pytest.mark.parametrize(
    ("frames", "libraries", "repo_self", "why"),
    [
        (
            [FRAMES[0], FRAMES[2], FRAMES[1], _CLASS_BODY, FRAMES[2], FRAMES[4]],
            0,
            0,
            "App's class body imports sqlalchemy while pkg/app.py loads: import time",
        ),
        (
            [FRAMES[0], FRAMES[2], FRAMES[1], _CLASS_BODY, _RE_COMPILE],
            5,
            0,
            "a class body that calls a library is library time",
        ),
        (
            [FRAMES[0], _APP_LOAD, _CLASS_LAMBDA, FRAMES[2], FRAMES[4]],
            5,
            0,
            "a lambda folded into App runs when App.load calls it: not a class body",
        ),
        (
            [FRAMES[0], _APP_LOAD, _LAZY_GETATTR, _IMPORT_MODULE, FRAMES[2], FRAMES[4]],
            0,
            5,
            "App.load's first lib.x loads it: an import the function's call started",
        ),
    ],
)
def test_a_class_body_or_lazy_getattr_import_is_not_library_time(
    frames: list[dict], libraries: int, repo_self: int, why: str
) -> None:
    conv = _convert(frames, [(list(range(len(frames))), 5)])
    assert conv.libraries == libraries, why
    assert conv.repo_self == repo_self, why


def test_import_rows_rank_with_functions_by_self_time() -> None:
    order = [(e["path"], e["function"]) for e in _convert().document["symbols"]]
    assert order == [
        ("pkg/app.py", "pkg.app.App.run"),
        ("pkg/db.py", "<module>"),
        ("pkg/app.py", "<module>"),
        ("pkg/other.py", "<module>"),
    ]


_PNPM = "/w/node_modules/.pnpm"


@pytest.mark.parametrize(
    ("path", "function", "language", "package"),
    [
        (f"{_PNPM}/prettier@3.1.0/node_modules/prettier/index.mjs", "format", "javascript", "prettier"),
        (f"{_PNPM}/@ark+util@0.56.9/node_modules/@ark/util/out/clone.js", "_clone", "javascript", "@ark/util"),
        ("C:\\app\\node_modules\\express\\node_modules\\qs\\lib\\parse.js", "parse", "javascript", "qs"),
        (f"{_SITE}\\sqlalchemy\\orm\\mapper.py", "Mapper.configure", "python", "sqlalchemy"),
        ("Gson.java", "com/google/gson/Gson.fromJson", "java", "com.google.gson"),
        ("", "java/util/HashMap.get", "java", None),
        ("", "kotlin.collections.CollectionsKt.sorted", "kotlin", None),
        ("C:\\Python\\Lib\\json\\decoder.py", "decode", "python", None),
        ("node:internal/process/task_queues", "processTicksAndRejections", "javascript", None),
    ],
)
def test_a_library_frame_names_its_installed_package(path, function, language, package) -> None:
    from repowise.core.evidence.profile_convert import library_package
    from repowise.core.frame_resolver import ProfileFrame

    frame = ProfileFrame(path=path, line=1, language=language, function=function)
    assert library_package(frame) == package


def test_the_rest_of_an_import_is_the_machinery_and_own_code() -> None:
    conv = _convert(samples=[([0, 1], 1), ([0, 1, 2, 6], 3), ([0, 1, 2, 7], 1)])
    inside = _entries(conv)[("pkg/app.py", "<module>")]["inside"]
    assert inside == [
        {"name": "_find_and_load", "kind": "import", "share": 0.6},
        {"name": "(own code)", "kind": "own", "share": 0.2},
        {"name": "json", "kind": "library", "share": 0.2},
    ]


def test_a_module_body_outside_python_still_charges_no_row() -> None:
    frames = [{"name": "main.init", "file": _f("pkg\\app.go"), "line": 3}]
    symbols = {"pkg/app.go": []}
    doc = {
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "shared": {"frames": frames},
        "profiles": [{"type": "sampled", "unit": "none", "samples": [[0]], "weights": [4]}],
    }
    run = profile_formats.get("speedscope").read(json.dumps(doc).encode())
    conv = convert_profile(run, root=ROOT, symbols_by_file=symbols, value_kind="cpu")
    assert conv.document["symbols"] == []
    assert conv.self_unattributed == {"module_body": 4.0}


def test_package_name_is_the_top_level_import_name() -> None:
    assert package_name(f"{_SITE}\\sqlalchemy\\orm\\__init__.py") == "sqlalchemy"
    assert package_name("/usr/lib/python3/dist-packages/yaml/loader.py") == "yaml"
    assert package_name("C:\\Python\\Lib\\json\\decoder.py") == "json"
    assert package_name("/usr/lib/python3.12/typing.py") == "typing"
    assert package_name("/usr/lib64/python3.12/json/decoder.py") == "json"
    assert package_name("<frozen posixpath>") == "posixpath"
    assert package_name("/opt/tools/helpers/__init__.py") == "helpers"
    assert package_name("/opt/tools/six.py") == "six"


def test_an_import_row_joins_to_its_reserved_id_when_the_file_is_indexed() -> None:
    doc = parse_evidence(
        json.dumps(
            {
                "format": "repowise-evidence-v1",
                "kind": "profile",
                "value_kind": "wall",
                "unit": "seconds",
                "workload": {"name": "cli", "class": "entry_point"},
                "symbols": [
                    {"path": "src/app.py", "function": "<module>", "self": 3, "total": 4},
                    {"path": "src/gone.py", "function": "<module>", "self": 1, "total": 1},
                ],
            }
        )
    )
    by_file = {"src/app.py": symbol_lookup([IndexedSymbol("src/app.py::f", "f", "f", 3)])}
    joined = join_entries(doc, by_file, {"src/app.py": "production"}, frozenset())
    assert [(r["symbol_id"], r["line"]) for r in joined.rows] == [("src/app.py::<module>", None)]
    assert joined.skipped == {"unknown_file": 1}
    assert is_import_row("src/app.py::<module>") and not is_import_row("src/app.py::f")


def test_an_import_row_takes_no_next_step() -> None:
    row = {
        "symbol_id": "src/app.py::<module>",
        "inside": [{"name": "_find_and_load", "kind": "import", "share": 0.9}],
        "drivers": [],
        "workload_name": "app status",
        "workload_class": "entry_point",
    }
    assert next_step(row, "python") is None


# --- a library the run loaded and never ran ----------------------------------

_LOADER = [
    {"name": "<module>", "file": "C:\\venv\\Scripts\\app.py", "line": 1},  # 0 entry script
    {"name": "_find_and_load", "file": "<frozen importlib._bootstrap>", "line": 1},  # 1
    {"name": "<module>", "file": _f("pkg\\app.py"), "line": 1},  # 2 imported module
    {"name": "<module>", "file": f"{_SITE}\\dateutil\\__init__.py", "line": 1},  # 3
    {"name": "_handle_fromlist", "file": "<frozen importlib._bootstrap>", "line": 1},  # 4
    {"name": "__getattr__", "file": f"{_SITE}\\dateutil\\__init__.py", "line": 9},  # 5
    {"name": "<module>", "file": f"{_SITE}\\sqlalchemy\\__init__.py", "line": 1},  # 6
    {"name": "App.run", "file": _f("pkg\\app.py"), "line": 10},  # 7
    {"name": "Mapper.configure", "file": f"{_SITE}\\sqlalchemy\\orm\\mapper.py", "line": 9},  # 8
    {"name": "<module>", "file": f"{_SITE}\\structlog\\__init__.py", "line": 1},  # 9
    {"name": "get_logger", "file": f"{_SITE}\\structlog\\_config.py", "line": 4},  # 10
    {"name": "_parse", "file": f"{_SITE}\\dateutil\\parser\\_parser.py", "line": 7},  # 11
]


def _loaded(samples, frames=_LOADER):
    return _entries(_convert(frames, samples))[("pkg/app.py", "<module>")]["inside"]


def test_a_library_an_import_loads_and_the_run_never_runs_reads_called_false() -> None:
    inside = _loaded(
        [
            ([0, 1, 2, 1, 3], 4),  # importing app loads dateutil
            ([0, 1, 2, 4, 5], 1),  # ``from dateutil import parser``: loading, not use
            ([0, 1, 2, 3, 11], 1),  # dateutil's own top level runs its code: loading
            ([0, 1, 2, 1, 6], 3),  # it loads sqlalchemy, which App.run calls later
            ([0, 7, 8], 5),
            ([0, 1, 2, 1, 9], 2),  # and structlog, which its top level calls
            ([0, 1, 2, 10], 1),
        ]
    )
    called = {item["name"]: item.get("called", True) for item in inside}
    assert called == {"dateutil": False, "sqlalchemy": True, "structlog": True}
    # Only a never-run library says so: every other item reads as before.
    assert [set(item) for item in inside if item["name"] != "dateutil"] == [
        {"name", "kind", "share"},
        {"name", "kind", "share"},
    ]


def test_the_entry_scripts_libraries_carry_no_called() -> None:
    # pkg/app.py runs as the program (no import machinery above it): what it
    # loads is the program's start, and no item says whether the run ran it.
    inside = _loaded([([2, 1, 3], 4), ([2, 1, 6], 3)])
    assert [item["name"] for item in inside] == ["dateutil", "sqlalchemy"]
    assert all("called" not in item for item in inside)


def test_called_false_survives_the_v1_parser() -> None:
    doc = {
        "format": "repowise-evidence-v1",
        "kind": "profile",
        "value_kind": "wall",
        "unit": "s",
        "symbols": [
            {
                "path": "pkg/app.py",
                "function": "<module>",
                "self": 1.0,
                "inside": [
                    {"name": "dateutil", "kind": "library", "share": 0.6, "called": False},
                    {"name": "click", "kind": "library", "share": 0.2, "called": True},
                    {"name": "_find_and_load", "kind": "import", "share": 0.1, "called": False},
                ],
            },
            {
                "path": "pkg/app.py",
                "function": "load",
                "line": 3,
                "self": 1.0,
                "inside": [
                    {
                        "name": "parse",
                        "kind": "library",
                        "share": 0.6,
                        "called": False,
                        "leaf": {"name": "f", "kind": "library", "share": 0.5, "called": False},
                    }
                ],
            },
        ],
    }
    module, fn = parse_evidence(json.dumps(doc).encode()).entries
    # Only an import row's library item says the run never ran it.
    assert module["inside"] == [
        {"name": "dateutil", "kind": "library", "share": 0.6, "called": False},
        {"name": "click", "kind": "library", "share": 0.2},
        {"name": "_find_and_load", "kind": "import", "share": 0.1},
    ]
    assert fn["inside"] == [
        {
            "name": "parse",
            "kind": "library",
            "share": 0.6,
            "leaf": {"name": "f", "kind": "library", "share": 0.5},
        }
    ]


def test_the_standard_library_and_repo_reentry_are_never_judged_unused() -> None:
    stdlib = FRAMES[7]  # the standard library: json
    frames = [*_LOADER, stdlib]
    inside = _loaded(
        [
            ([0, 1, 2, 1, 12], 3),  # app imports json, which the run never calls
            # dateutil's import calls repo code, which calls back into dateutil: use.
            ([0, 1, 2, 1, 3, 7, 11], 2),
        ],
        frames,
    )
    assert [(item["name"], "called" in item) for item in inside] == [
        ("json", False),
        ("dateutil", False),
    ]


def test_a_package_function_named_like_import_machinery_still_calls() -> None:
    # A plugin package's own ``import_module`` calls into sqlalchemy: a call,
    # whatever the function's name; only the interpreter's machinery loads.
    plugin = {"name": "import_module", "file": f"{_SITE}\\plugins\\loader.py", "line": 3}
    inside = _loaded([([0, 1, 2, 1, 6], 3), ([0, 7, 12, 8], 2)], [*_LOADER, plugin])
    assert [(item["name"], "called" in item) for item in inside] == [("sqlalchemy", False)]


def test_a_cprofile_import_is_the_same_row() -> None:
    main = (_f("pkg\\app.py"), 1, "<module>")
    boot = ("<frozen importlib._bootstrap>", 1, "_find_and_load")
    lib = (f"{_SITE}\\sqlalchemy\\__init__.py", 1, "<module>")
    raw = {
        main: (1, 1, 0.02, 0.5, {}),
        boot: (1, 1, 0.01, 0.48, {main: (1, 1, 0.01, 0.48)}),
        lib: (1, 1, 0.3, 0.47, {boot: (1, 1, 0.3, 0.47)}),
    }
    run = profile_formats.get("pstats").read(marshal.dumps(raw))
    conv = convert_profile(run, root=ROOT, symbols_by_file=_INDEXED)
    [row] = conv.document["symbols"]
    assert (row["path"], row["function"]) == ("pkg/app.py", "<module>")
    assert row["self"] == pytest.approx(0.33)
    assert row["inside"][0]["name"] == "sqlalchemy"


def test_a_module_level_lambda_a_function_calls_is_not_import_time() -> None:
    frames = [
        FRAMES[8],
        {"name": "<lambda>", "file": FRAMES[3]["file"], "line": 4},
    ]
    conv = _convert(frames, [([0, 1], 2)])
    assert [(e["path"], e["function"]) for e in conv.document["symbols"]] == [
        ("pkg/app.py", "pkg.app.App.run")
    ]
    assert conv.self_unattributed == {"module_body": 2.0}
    # Run while importing, the same lambda is that import's time.
    genexpr = {"name": "<genexpr>", "file": FRAMES[1]["file"], "line": 50}
    frames = [FRAMES[1], FRAMES[2], genexpr]
    [row] = _convert(frames, [([0, 1, 2], 3)]).document["symbols"]
    assert (row["path"], row["function"], row["self"]) == ("pkg/app.py", "<module>", 3)


def test_measured_hotspots_mint_no_item_for_import_time() -> None:
    from repowise.core.analysis.health.perf.opportunities import measured_hotspots

    module, fn = "src/app.py::<module>", "src/app.py::load"
    items = measured_hotspots({}, {module: "15% of run", fn: "9% of run"}, frozenset({module, fn}))
    assert [i.evidence[0]["function_name"] for i in items] == ["load"]


def test_an_import_row_with_a_step_is_an_item_that_may_lead() -> None:
    from repowise.core.analysis.health.perf.opportunities import measured_hotspots

    module, fn = "src/app.py::<module>", "src/app.py::load"
    step = {"rule": "unused_import", "why": "60% of this import loads dateutil", "next": "x"}
    rows = {module: {"share": 0.15, "next_step": step}, fn: {"share": 0.09, "next_step": None}}
    items = measured_hotspots(
        {}, {module: "15% of run", fn: "9% of run"}, frozenset({module, fn}), rows=rows
    )
    by_name = {i.evidence[0]["function_name"]: i for i in items}
    assert set(by_name) == {"<module>", "load"}
    assert by_name["<module>"].may_lead and not by_name["load"].may_lead


def test_a_module_that_only_imports_others_keeps_their_cost_inclusive() -> None:
    # app imports db, which imports other: each module's own cost is its self time.
    frames = [*FRAMES[:4], FRAMES[9]]
    conv = _convert(frames, [([0, 1, 2, 3, 2, 4], 6), ([0, 1, 2, 3], 3), ([0, 1, 2], 1)])
    entries = _entries(conv)
    app, db, other = (entries[(p, "<module>")] for p in ("pkg/app.py", "pkg/db.py", "pkg/other.py"))
    assert (app["self"], app["total"]) == (1, 10)
    assert (db["self"], db["total"]) == (3, 9)
    assert (other["self"], other["total"]) == (6, 6)
    assert app["inside"][0] == {"name": "pkg/db.py", "kind": "import", "share": 0.9}
    assert db["inside"][0] == {"name": "pkg/other.py", "kind": "import", "share": 0.6667}


def test_the_module_that_loads_a_never_run_library_takes_the_step() -> None:
    from repowise.core.evidence.next_step import package_calls

    entries = _entries(_convert())
    facts = [package_calls("sqlalchemy", [("pkg/store.py::save", "function")])]

    def row(path: str) -> dict:
        return {
            "symbol_id": f"{path}::<module>",
            "inside": entries[(path, "<module>")]["inside"],
            "drivers": [],
            "workload_name": "app status",
            "workload_class": "entry_point",
        }

    step = next_step(row("pkg/db.py"), "python", facts)
    assert step is not None and (step.rule, step.callee) == ("unused_import", "sqlalchemy")
    # The importer above it leads with db.py's import, which is no library.
    assert next_step(row("pkg/app.py"), "python", facts) is None


def test_a_library_the_module_loads_itself_leads_past_a_heavier_child_import() -> None:
    from repowise.core.evidence.next_step import package_calls

    # app imports db (4 of its 6) and loads sqlalchemy itself (2), which never runs.
    frames = [FRAMES[0], FRAMES[2], FRAMES[1], FRAMES[3], FRAMES[4]]
    entries = _entries(_convert(frames, [([0, 1, 2, 1, 3], 4), ([0, 1, 2, 1, 4], 2)]))
    inside = entries[("pkg/app.py", "<module>")]["inside"]
    assert [i["name"] for i in inside] == ["pkg/db.py", "sqlalchemy"]
    row = {
        "symbol_id": "pkg/app.py::<module>",
        "inside": inside,
        "drivers": [],
        "workload_name": "app status",
        "workload_class": "entry_point",
    }
    facts = [package_calls("sqlalchemy", [("pkg/store.py::save", "function")])]
    step = next_step(row, "python", facts)
    assert step is not None and (step.callee, step.share) == ("sqlalchemy", 0.3333)


def test_a_module_run_as_a_script_is_not_an_import_and_never_lists_itself() -> None:
    runpy = {"name": "_run_code", "file": r"C:\Python\Lib\runpy.py", "line": 1}
    frames = [FRAMES[2], FRAMES[1], runpy, FRAMES[3], FRAMES[2], FRAMES[4], FRAMES[2], FRAMES[1]]
    # app (imported) runs db as a script; db loads sqlalchemy; app imports itself again.
    entries = _entries(_convert(frames, [([0, 1, 2, 3, 4, 5], 3), ([0, 1, 6, 7], 1)]))
    db = entries[("pkg/db.py", "<module>")]
    assert db["inside"] == [{"name": "sqlalchemy", "kind": "library", "share": 1.0}]
    app = entries[("pkg/app.py", "<module>")]
    assert "pkg/app.py" not in [i["name"] for i in app["inside"]]


# -- an import a function's call started ----------------------------------------

_LOAD = {"name": "App.load", "file": _f(r"pkg\app.py"), "line": 24}
_BOOT = {"name": "_find_and_load", "file": "<frozen importlib._bootstrap>", "line": 1}
_EXEC = {"name": "exec", "file": "<built-in>", "line": 0}
_DB = {"name": "<module>", "file": _f(r"pkg\db.py"), "line": 1}
_OTHER = {"name": "<module>", "file": _f(r"pkg\other.py"), "line": 1}
_SQLA = {"name": "<module>", "file": rf"{_SITE}\sqlalchemy\__init__.py", "line": 1}
_ENTRY_LOAD = {
    "name": "EntryPoint.load",
    "file": r"C:\Python\Lib\importlib\metadata\__init__.py",
    "line": 1,
}
_PLUGIN_LOADER = {"name": "import_module", "file": rf"{_SITE}\plugin\loader.py", "line": 3}
_CLASS = {"name": "App", "file": _f(r"pkg\app.py"), "line": 1}
_TEST = {"name": "test_run", "file": _f(r"tests\test_app.py"), "line": 2}


def test_an_import_a_function_starts_is_its_time_through_every_module_it_runs() -> None:
    # App.load imports db, which imports other, which loads sqlalchemy.
    frames = [_LOAD, _BOOT, _EXEC, _DB, _BOOT, _OTHER, _BOOT, _SQLA]
    conv = _convert(frames, [([0, 1, 2, 3, 4, 5, 6, 7], 6), ([0, 1, 2, 3], 2), ([0], 2)])
    entries = _entries(conv)
    load = entries[("pkg/app.py", "pkg.app.App.load")]
    assert load["self"] == 10 and load["self_samples"] == 3
    # The import is named by the repo module the function imports.
    assert load["inside"] == [
        {"name": "pkg/db.py", "kind": "import", "share": 0.8},
        {"name": "(own code)", "kind": "own", "share": 0.2},
    ]
    # The module rows keep their inclusive time and what it went to.
    db, other = entries[("pkg/db.py", "<module>")], entries[("pkg/other.py", "<module>")]
    assert (db["self"], db["total"], other["self"], other["total"]) == (0, 8, 0, 6)
    assert other["inside"] == [
        {"name": "sqlalchemy", "kind": "library", "share": 1.0, "called": False}
    ]
    # The run's split agrees with the row: the whole import is repo code, the
    # sqlalchemy it loads included, so no note reads it as library time.
    assert conv.libraries == 0
    assert conv.repo_self == 10
    assert conv.document["symbols"][0]["function"] == "pkg.app.App.load"


@pytest.mark.parametrize(
    ("frames", "repo_self", "why"),
    [
        ([_LOAD, _BOOT, _SQLA], 5, "a production function imports a library itself"),
        ([_TEST, _BOOT, _SQLA], 0, "a test function imports it"),
        ([_LOAD, _PLUGIN_LOADER, _BOOT, _SQLA], 0, "a library's import_module loads it"),
        (
            [_LOAD, {"name": "<built-in method builtins.__import__>", "file": "~", "line": 0},
             _BOOT, _SQLA],
            5,
            "cProfile shows the built-in __import__ above the machinery",
        ),
        (
            [_LOAD, {"name": "import_module", "file": r"C:\external\plugins\loader.py", "line": 3},
             _SQLA],
            0,
            "a helper outside the interpreter is only named like machinery",
        ),
    ],
)
def test_the_split_counts_an_import_as_repo_code_only_when_a_production_function_started_it(
    frames: list[dict], repo_self: int, why: str
) -> None:
    conv = _convert(frames, [(list(range(len(frames))), 5)])
    assert conv.repo_self == repo_self, why
    if repo_self:
        assert conv.libraries == 0, why


def test_a_function_import_row_reads_as_an_import_with_no_step() -> None:
    frames = [_LOAD, _BOOT, _DB, _BOOT, _SQLA]
    inside = _entries(_convert(frames, [([0, 1, 2, 3, 4], 9), ([0], 1)]))[
        ("pkg/app.py", "pkg.app.App.load")
    ]["inside"]
    row = {
        "symbol_id": "pkg/app.py::pkg.app.App.load",
        "inside": inside,
        "drivers": [],
        "workload_name": "app status",
        "workload_class": "entry_point",
    }
    assert next_step(row, "python") is None


@pytest.mark.parametrize(
    ("frames", "why"),
    [
        ([_LOAD, _ENTRY_LOAD, _BOOT, _DB, _BOOT, _SQLA], "a library loads the module"),
        ([_TEST, _BOOT, _DB, _BOOT, _SQLA], "a test function imports it"),
        ([FRAMES[0], _BOOT, _DB, _BOOT, _SQLA], "a module's top level imports it"),
        ([_LOAD, _DB, _BOOT, _SQLA], "no import machinery shows"),
        ([_CLASS, _BOOT, _DB, _BOOT, _SQLA], "a class body, run at import time, imports it"),
        ([_LOAD, _PLUGIN_LOADER, _BOOT, _DB, _BOOT, _SQLA], "a library's import_module loads it"),
    ],
)
def test_the_module_row_keeps_an_import_no_production_function_shows_starting(
    frames: list[dict], why: str
) -> None:
    conv = _convert(frames, [(list(range(len(frames))), 5)])
    entries = _entries(conv)
    db = entries[("pkg/db.py", "<module>")]
    assert db["self"] == 5, why
    # No function owns the import, so the split keeps it out of repo code.
    assert conv.repo_self == 0, why
    assert all(e["self"] == 0 for k, e in entries.items() if k != ("pkg/db.py", "<module>")), why
    # Nor is the import named by the module on any function's row: those rows are as before.
    named = [
        i["name"]
        for e in entries.values()
        if e["function"] != "<module>"
        for i in e.get("inside", ())
    ]
    assert "pkg/db.py" not in named, why


def test_a_pathless_jvm_frame_names_no_package() -> None:
    from tests.unit.evidence.test_profile_formats import _convert as convert_run

    # A pathless class may be this checkout's own, unplaced: the split never calls it
    # library code, so no package is named for it.
    data = b"java/lang/Thread.run;com/google/gson/Gson.fromJson 10\njava/lang/Thread.run 1\n"
    conv = convert_run(profile_formats.get("collapsed").read(data))
    assert "unowned_libraries" not in conv.summary()


def test_unowned_libraries_cut_on_the_exact_share_and_cap_at_three() -> None:
    from repowise.core.evidence.profile_convert import ProfileConversion

    shares = {"a": 4000.0, "b": 2000.0, "c": 1500.0, "d": 1200.0, "e": 999.6}
    conv = ProfileConversion({"symbols": []}, "us", 10_000.0, 0.0, unowned_libraries=shares)
    assert conv.summary()["unowned_libraries"] == {"a": 0.4, "b": 0.2, "c": 0.15}
    near = ProfileConversion({"symbols": []}, "us", 10_000.0, 0.0, unowned_libraries={"e": 999.6})
    assert "unowned_libraries" not in near.summary()
