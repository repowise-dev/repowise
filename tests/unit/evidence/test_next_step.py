"""The next step for a measured row, from its callees, leaves and drivers.

Rows are the shapes ``profile_convert`` writes for the gate profiles (a CLI
status command, an Express app and a Go service under load, a Python CLI that
inserts a CSV), trimmed to what the rule reads.
"""

from __future__ import annotations

from typing import Any

import pytest

from repowise.core.evidence.next_step import (
    NextStep,
    eager_default_fact,
    explain,
    grouped_read_fact,
    next_step,
    static_finding,
    verify_command,
    workload_command,
)


def _row(
    symbol: str,
    inside: list[dict[str, Any]],
    drivers: list[dict[str, Any]] | None = None,
    workload: str = "app",
    klass: str = "load_test",
) -> dict[str, Any]:
    return {
        "symbol_id": symbol,
        "inside": inside,
        "drivers": drivers or [],
        "workload_name": workload,
        "workload_class": klass,
    }


def _c(
    name: str, kind: str, share: float, leaf: tuple[str, str, float] | None = None
) -> dict[str, Any]:
    item: dict[str, Any] = {"name": name, "kind": kind, "share": share}
    if leaf:
        item["leaf"] = {"name": leaf[0], "kind": leaf[1], "share": leaf[2]}
    return item


GORM_FIRST = _c("gorm.io/gorm.(*DB).First", "library", 0.999, ("runtime.cgocall", "native", 0.99))


def test_a_measured_share_under_one_percent_reads_as_less_than_one_percent() -> None:
    from repowise.core.evidence.next_step import _pct

    assert _pct(0.003) == "<1%"
    assert _pct(0.0) == "0%"
    assert _pct(0.01) == "1%"


def test_stat_per_entry_in_a_directory_walk_names_scandir() -> None:
    row = _row(
        "cli/status_cmd.py::_index_storage_bytes",
        [
            _c("is_file", "library", 0.569, ("stat", "native", 0.569)),
            _c("select_recursive", "library", 0.249, ("select_wildcard", "library", 0.211)),
            _c("stat", "library", 0.146, ("stat", "native", 0.146)),
        ],
        workload="repowise status",
        klass="entry_point",
    )
    step = next_step(row, "python")
    assert step is not None and step.rule == "filesystem"
    assert "directory walk" in step.why and "57% is_file" in step.why
    assert "os.scandir" in step.next
    assert step.verify.startswith("repowise perf measure --save before -- repowise status")


@pytest.mark.parametrize(
    ("symbol", "language", "inside", "drivers"),
    [
        # A Python import inside the function.
        (
            "state.py::read_index_synced_at",
            "python",
            [
                _c("_find_and_load", "import", 0.816, ("open_code", "native", 0.162)),
                _c("state.py::synced_at_iso", "repo", 0.116),
            ],
            [],
        ),
        # A memoized lazy loader: its whole job is the import, on demand.
        (
            "app/clients.py::_load_client_cls",
            "python",
            [_c("_find_and_load", "import", 1.0)],
            [{"name": "_ClientProxy.__call__", "share": 1.0}],
        ),
        # A dynamic import whose modules load later in the run anyway.
        (
            "src/entry.ts::prepareFailureReporter",
            "typescript",
            [_c("importModuleDynamicallyCallback", "import", 1.0)],
            [{"name": "runMain", "share": 1.0}],
        ),
    ],
)
def test_an_import_inside_the_function_takes_no_step(
    symbol: str, language: str, inside: list[dict[str, Any]], drivers: list[dict[str, Any]]
) -> None:
    # The import already waits for the call; a profile cannot show whether
    # moving it again saves anything or only moves the cost.
    row = _row(symbol, inside, drivers, klass="entry_point")
    assert next_step(row, language) is None
    found = explain(row, language)
    assert found.reason == "import" and found.share == inside[0]["share"]


def test_template_engine_reading_files_per_render_turns_on_the_view_cache() -> None:
    row = _row(
        "lib/view.js::View::render",
        [
            _c("exports.renderFile", "library", 0.80, ("open", "native", 0.186)),
            _c("lib/response.js::render", "repo", 0.197),
        ],
    )
    step = next_step(row, "javascript")
    assert step.rule == "template_reread" and step.leaf == "open"
    assert "app.enable('view cache')" in step.next


def test_template_include_checks_stay_silent() -> None:
    # The view cache is on: ejs still checks each include path with existsSync,
    # inside the engine, where no setting of the app removes it.
    row = _row(
        "lib/view.js::View::render",
        [
            _c("exports.renderFile", "library", 0.552, ("existsSync", "native", 0.397)),
            _c("lib/response.js::render", "repo", 0.441),
        ],
    )
    assert next_step(row, "javascript") is None
    found = explain(row, "javascript")
    assert (found.reason, found.callee) == ("template_include", "exports.renderFile")


def test_a_type_check_then_a_stat_per_path_asks_for_one_stat() -> None:
    # A short run sampled no walk frame: is_file and stat per path, one walk unseen.
    row = _row(
        "cli/status_cmd.py::_index_storage_bytes",
        [
            _c("is_file", "library", 0.4996, ("stat", "native", 0.4996)),
            _c("stat", "library", 0.3749, ("stat", "native", 0.3124)),
            _c("(own code)", "own", 0.0628),
        ],
        klass="entry_point",
    )
    step = next_step(row, "python")
    assert step.rule == "filesystem" and "a file type check and a stat" in step.why
    assert "where a path gets is_file then stat, stat it once" in step.next
    assert "os.scandir" in step.next
    assert "cache the answer" not in step.next
    # One kind of metadata call per path keeps the per-call step.
    one = _row("app.py::load", [_c("is_file", "library", 0.9, ("stat", "native", 0.9))])
    assert "cache the answer" in next_step(one, "python").next
    # An lstat describes the link itself: one stat cannot answer both.
    link = _row(
        "app.py::links",
        [_c("is_file", "library", 0.5, ("stat", "native", 0.5)), _c("lstat", "library", 0.4)],
    )
    assert "cache the answer" in next_step(link, "python").next


def test_a_bare_write_is_a_response_write_only_over_a_socket() -> None:
    socket = _row("lib/response.js::send", [_c("end", "library", 0.735, ("writev", "native", 0.4))])
    assert explain(socket, "javascript").reason == "response_write"
    # A JSON file store's ``write``: no rule reads it, and no wait is claimed.
    store = _row("src/db.ts::save", [_c("write", "library", 0.99, ("stringify", "native", 0.98))])
    found = explain(store, "javascript")
    assert (found.reason, found.callee) == ("unnamed", "write")
    # Node's own response classes need no leaf.
    named = _row("lib/send.js::finish", [_c("ServerResponse.end", "library", 0.9)])
    assert explain(named, "javascript").reason == "response_write"


def test_etag_hash_per_response() -> None:
    row = _row(
        "lib/utils.js::createETagGenerator",
        [_c("etag", "library", 0.991, ("Hash", "library", 0.42))],
    )
    step = next_step(row, "javascript")
    assert step.rule == "etag" and "app.set('etag', false)" in step.next


def test_stat_per_call_keyed_on_the_leaf_or_the_callee() -> None:
    by_callee = _row(
        "lib/view.js::tryStat", [_c("statSync", "library", 0.993, ("stat", "native", 0.757))]
    )
    assert next_step(by_callee, "javascript").rule == "filesystem"
    # A library callee whose time is a stat underneath.
    by_leaf = _row("app.js::load", [_c("lookup", "library", 0.9, ("lstatSync", "native", 0.8))])
    assert next_step(by_leaf, "javascript").rule == "filesystem"


@pytest.mark.parametrize(
    ("symbol", "inside"),
    [
        # The router and middleware chain, even with a stat among its leaves.
        (
            "lib/application.js::handle",
            [
                _c("handle", "library", 0.922, ("stat", "native", 0.9)),
                _c("(own code)", "own", 0.07),
            ],
        ),
        # A socket write.
        (
            "lib/response.js::send",
            [
                _c("end", "library", 0.735, ("writev", "native", 0.337)),
                _c("lib/utils.js::createETagGenerator", "repo", 0.069),
            ],
        ),
        # gin's spine.
        (
            "gin.go::Engine::ServeHTTP",
            [_c("github.com/gin-gonic/gin.(*Context).Next", "library", 0.95)],
        ),
        # An event loop the function waits on.
        ("cli/console.py::run_async", [_c("run", "wait", 1.0, ("select", "native", 0.9))]),
        # Its own code.
        (
            "utils.py::ValueTracker::get_tests",
            [_c("(own code)", "own", 0.492), _c("str.startswith", "native", 0.445)],
        ),
        # No family holds half.
        (
            "traverser.py::is_candidate_source_path",
            [
                _c("traverser.py::in_blocked_dir", "repo", 0.239),
                _c("match_file", "library", 0.174),
                _c("flow.py::is_legacy_flow_path", "repo", 0.174),
            ],
        ),
        # cgo time with nothing above it saying what it is.
        ("db.go::load", [_c("runtime.cgocall", "native", 0.97)]),
        (
            "db.go::load",
            [
                _c(
                    "github.com/x/sqlite3.(*conn).step",
                    "library",
                    0.97,
                    ("runtime.cgocall", "native", 0.96),
                )
            ],
        ),
    ],
)
def test_silence(symbol: str, inside: list[dict[str, Any]]) -> None:
    language = (
        "go"
        if symbol.endswith((".go",)) or ".go::" in symbol
        else ("javascript" if ".js::" in symbol else "python")
    )
    assert next_step(_row(symbol, inside), language) is None


def test_orm_read_nothing_shows_repeating_is_silent() -> None:
    # No loop, lazy load or middleware says how often one request runs it: a
    # page query run once and a per-row read look the same, so no step (F-HO-3).
    row = _row(
        "users/models.go::UserModel::isFollowing",
        [GORM_FIRST, _c("gorm.io/gorm.(*DB).Where", "library", 0.001)],
        [
            {
                "name": "users.serializers.ProfileSerializer.Response",
                "share": 1.0,
                "symbol": "users/serializers.go::ProfileSerializer::Response",
            }
        ],
    )
    assert next_step(row, "go") is None
    found = explain(row, "go")
    assert found.reason == "db_read" and found.callee == "gorm.io/gorm.(*DB).First"
    assert found.share == pytest.approx(1.0, abs=0.01)


def test_orm_read_in_a_loop_on_the_driver_chain_says_batch() -> None:
    drivers = [
        {
            "name": "Response",
            "share": 1.0,
            "symbol": "users/serializers.go::ProfileSerializer::Response",
        }
    ]
    loop = static_finding(
        "articles/serializers.go",
        "Response",
        "io_in_loop",
        "a database call ...",
        {
            "boundary_kind": "db",
            "cross_function": True,
            "path": [
                "articles/serializers.go::ArticlesSerializer::Response",
                "users/serializers.go::ProfileSerializer::Response",
                "users/models.go::UserModel::isFollowing",
            ],
        },
    )
    step = next_step(
        _row("users/models.go::UserModel::isFollowing", [GORM_FIRST], drivers), "go", [loop]
    )
    assert "N+1" in step.next and "ArticlesSerializer.Response" in step.next
    assert "one ORM or driver call" in step.why and "runtime.cgocall" in step.why
    assert "cannot split" in step.why  # never a CPU cost claim
    # A loop in some other caller, not a measured driver, does not count.
    other = {**loop, "path": ["x.go::Other", "users/models.go::UserModel::isFollowing"]}
    row = _row("users/models.go::UserModel::isFollowing", [GORM_FIRST], drivers)
    assert next_step(row, "go", [other]) is None


def test_orm_read_from_middleware_runs_per_request() -> None:
    row = _row(
        "users/middlewares.go::UpdateContextUserModel",
        [GORM_FIRST],
        [
            {
                "name": "AuthMiddleware",
                "share": 1.0,
                "symbol": "users/middlewares.go::AuthMiddleware",
            }
        ],
    )
    assert "every request from AuthMiddleware" in next_step(row, "go").next


def test_two_queries_name_both_and_builders_are_not_queries() -> None:
    row = _row(
        "articles/models.go::FindManyArticle",
        [
            _c("gorm.io/gorm.(*DB).Find", "library", 0.85, ("runtime.cgocall", "native", 0.76)),
            _c("gorm.io/gorm.(*DB).Count", "library", 0.149, ("runtime.cgocall", "native", 0.14)),
            _c("gorm.io/gorm.(*DB).Model", "library", 0.001),
        ],
        [
            {
                "name": "AuthMiddleware",
                "share": 1.0,
                "symbol": "users/middlewares.go::AuthMiddleware",
            }
        ],
    )
    step = next_step(row, "go")
    assert "2 ORM or driver calls" in step.why and "Count" in step.why and "Model" not in step.why


def test_a_write_per_request_is_silent() -> None:
    row = _row(
        "articles/models.go::SaveOne",
        [_c("gorm.io/gorm.(*DB).Save", "library", 1.0, ("runtime.cgocall", "native", 0.98))],
        [
            {
                "name": "ArticleCommentCreate",
                "share": 1.0,
                "symbol": "articles/routers.go::ArticleCommentCreate",
            }
        ],
    )
    assert next_step(row, "go") is None


def test_a_commit_per_item_of_a_loop_in_a_cli_run_says_one_transaction() -> None:
    drivers = [{"name": "insert_chunk", "share": 0.999, "symbol": "db.py::Table::insert_chunk"}]
    loop = static_finding(
        "db.py",
        "insert_all",
        "io_in_loop",
        "a database call is reached once per loop iteration",
        {
            "boundary_kind": "db",
            "cross_function": True,
            "path": [
                "db.py::Table::insert_all",
                "db.py::Table::insert_chunk",
                "db.py::Table::add_column",
            ],
        },
    )
    row = _row(
        "db.py::Database::atomic",
        [_c("Connection.execute", "native", 1.0)],
        drivers,
        workload="sqlite-utils insert",
        klass="entry_point",
    )
    step = next_step(row, "python", [loop])
    assert step.rule == "db_write_loop"
    assert "Table.insert_all" in step.next and "one transaction" in step.next
    # Without the loop, or under load (each request commits), it stays silent.
    assert next_step(row, "python") is None
    assert next_step({**row, "workload_class": "load_test"}, "python", [loop]) is None


def test_a_thin_wrapper_named_like_its_callee_is_silent() -> None:
    row = _row(
        "db.py::Database::execute", [_c("Connection.execute", "native", 1.0)], klass="entry_point"
    )
    assert next_step(row, "python") is None


def test_a_static_finding_writes_why_only_when_it_agrees_with_the_callee() -> None:
    sub = static_finding(
        "git_cli.py",
        "run_git",
        "hot_path_sync_io",
        "a blocking subprocess spawn",
        {"boundary_kind": "subprocess"},
    )
    row = _row(
        "git_cli.py::run_git",
        [_c("run", "wait", 1.0, ("_ThreadHandle.join", "native", 0.85))],
        klass="entry_point",
    )
    # A wait is silent unless a static finding says the function spawns a process.
    assert next_step(row, "python") is None
    step = next_step(row, "python", [sub])
    assert step.rule == "subprocess" and step.static == "hot_path_sync_io"
    assert step.why.startswith("a blocking subprocess spawn (measured: 100%")
    # A finding about something else on the same function stays out of the row.
    other = static_finding(
        "cli/status_cmd.py",
        "_index_storage_bytes",
        "io_in_loop",
        "a db call",
        {"boundary_kind": "db"},
    )
    fs_row = _row(
        "cli/status_cmd.py::_index_storage_bytes",
        [_c("is_file", "library", 0.9)],
        klass="entry_point",
    )
    assert next_step(fs_row, "python", [other]).static is None


@pytest.mark.parametrize(
    ("symbol", "language", "inside", "rule"),
    [
        (
            "context.go::getMapFromFormData",
            "go",
            [
                _c("runtime.mapassign_faststr", "native", 0.33),
                _c("runtime.mapIterNext", "native", 0.27),
                _c("runtime.mapIterStart", "native", 0.12),
            ],
            "map_build",
        ),
        (
            "flow.py::is_legacy_flow_path",
            "python",
            [_c("suffix", "library", 0.875, ("_tail", "library", 0.375))],
            "path_parse",
        ),
        ("conf.go::load", "go", [_c("encoding/json.Unmarshal", "library", 0.8)], "parse"),
        ("conf.go::load", "go", [_c("regexp.MustCompile", "library", 0.7)], "regex_compile"),
        (
            "conf.py::load",
            "python",
            [_c("loads", "library", 0.8, ("raw_decode", "native", 0.7))],
            "parse",
        ),
        ("conf.py::snapshot", "python", [_c("deepcopy", "library", 0.8)], "deep_copy"),
        ("poll.py::wait_ready", "python", [_c("sleep", "wait", 0.9)], "sleep"),
        ("run.go::build", "go", [_c("os/exec.(*Cmd).Run", "library", 0.9)], "subprocess"),
    ],
)
def test_lexicon_entries(
    symbol: str, language: str, inside: list[dict[str, Any]], rule: str
) -> None:
    step = next_step(_row(symbol, inside, klass="entry_point"), language)
    assert step is not None and step.rule == rule


def test_a_library_call_spent_deep_copying_names_the_copy() -> None:
    from repowise.core.evidence.next_step import Silence

    # Prisma's contract validation (F-PH-4): arktype's attach clones the whole input
    # (deepClone) because one schema default queues a morph.
    attach = _c("BaseNode.attach", "library", 0.96, ("deepClone", "library", 0.53))
    row = _row("validators.ts::validateSqlContractStructure", [attach], klass="entry_point")
    step = next_step(row, "typescript")
    assert step is not None and (step.rule, step.leaf) == ("library_copy", "deepClone")
    assert step.why == "53% of it is deepClone deep-copying data inside BaseNode.attach"
    assert step.next.startswith("BaseNode.attach spends most of its time deep-copying its input (deepClone)")
    # Two callees that each copy a little pool into one family, but neither copy holds
    # a quarter of the function: no step about the first.
    pooled = [
        _c("prepareA", "library", 0.31, ("deepClone", "library", 0.16)),
        _c("prepareB", "library", 0.30, ("deepClone", "library", 0.15)),
    ]
    assert next_step(_row("v.ts::validate", pooled, klass="entry_point"), "typescript") is None
    # Silent when the copy holds under half the callee's time, or the leaf is a
    # helper outside the closed list (a bare or private clone may copy one level).
    for leaf in (("deepClone", "library", 0.4), ("_clone", "library", 0.53), ("clone", "library", 0.9)):
        quiet = _c("BaseNode.attach", "library", 0.96, leaf)
        found = explain(_row("v.ts::validate", [quiet], klass="entry_point"), "typescript")
        assert isinstance(found, Silence) and found.reason == "unnamed"
    # Python's copy.deepcopy under a library call reads the same.
    py = _c("BaseModel.model_copy", "library", 0.9, ("deepcopy", "library", 0.8))
    step = next_step(_row("svc.py::snapshot", [py], klass="entry_point"), "python")
    assert step is not None and step.rule == "library_copy"


def test_a_deep_copy_step_skips_the_copy_of_a_value_nothing_else_holds() -> None:
    # The copy protects a value something else keeps; one nothing else reads needs none (F-HO-AN-3).
    row = _row("conf.py::snapshot", [_c("deepcopy", "library", 0.8)], klass="entry_point")
    step = next_step(row, "python")
    assert step.next.startswith("skip the copy when nothing else keeps the original")


# Irreducible work (F-NS-2, F-NS-4): decoding the run's input, plugin discovery.


def test_a_stream_decoder_reading_the_input_is_silent() -> None:
    # A CLI's input iterator: a json.Decoder over stdin returns the next value
    # each call (the run's input, read once); "parse once" would be wrong.
    row = _row(
        "cli/inputs.go::newJSONInputIter",
        [
            _c(
                "encoding/json.(*Decoder).Decode",
                "library",
                1.0,
                ("encoding/json.(*Decoder).readValue", "library", 0.1183),
            )
        ],
        [{"name": "Next", "share": 1.0, "symbol": "cli/inputs.go::jsonInputIter::Next"}],
        klass="entry_point",
    )
    assert next_step(row, "go") is None
    for decoder in ("encoding/xml.(*Decoder).Decode", "gopkg.in/yaml.v3.(*Decoder).Decode"):
        assert next_step(_row("api.go::bind", [_c(decoder, "library", 0.9)]), "go") is None


def test_parsing_a_value_the_function_holds_still_says_parse_once() -> None:
    for symbol, language, callee in (
        ("conf.go::load", "go", "encoding/json.Unmarshal"),
        ("conf.go::load", "go", "encoding/xml.Unmarshal"),
        ("conf.py::load", "python", "loads"),
        ("conf.py::load", "python", "safe_load"),
        # load_all reads a stream or a held string alike: a parse.
        ("conf.py::documents", "python", "load_all"),
    ):
        step = next_step(_row(symbol, [_c(callee, "library", 0.8)], klass="entry_point"), language)
        assert step is not None and step.rule == "parse", callee
        assert "parse once" in step.next


def test_plugin_discovery_scanning_package_metadata_is_silent() -> None:
    # Plugin discovery: entry_points scans installed metadata once per process,
    # on the commands that load plugins, so neither half of a step applies.
    row = _row(
        "registry/plugins.py::_discover",
        [_c("entry_points", "library", 1.0, ("open", "library", 0.204))],
        [{"name": "load_plugins", "share": 1.0, "symbol": "registry/plugins.py::load_plugins"}],
        workload="app status",
        klass="entry_point",
    )
    assert next_step(row, "python") is None
    # Its leaves are file stats: still the metadata scan, never a filesystem step.
    stat_leaf = _row(
        "registry/plugins.py::_discover",
        [_c("entry_points", "library", 0.9, ("stat", "native", 0.75))],
        klass="entry_point",
    )
    assert next_step(stat_leaf, "python") is None


# One grouped read (F-NS-3).


def _counts_row(inside: list[dict[str, Any]]) -> dict[str, Any]:
    return _row(
        "articles/models.go::BatchGetFavoriteCounts",
        inside,
        [
            {
                "name": "ArticlesSerializer.Response",
                "share": 1.0,
                "symbol": "articles/serializers.go::ArticlesSerializer::Response",
            }
        ],
    )


def _read_as(row: dict[str, Any], language: str, findings: list[dict[str, Any]] = ()) -> str:
    """``step:<rule>`` for a row with a step, ``silent:<reason>`` for one without."""
    found = explain(row, language, findings)
    if isinstance(found, NextStep):
        return f"step:{found.rule}"
    return f"silent:{found.reason}"


GORM_FIND = _c("gorm.io/gorm.(*DB).Find", "library", 0.9956, ("runtime.cgocall", "native", 0.9356))
GORM_GROUP = _c(
    "gorm.io/gorm.(*DB).Group",
    "library",
    0.0022,
    ("internal/runtime/maps.(*Map).getWithoutKeySmallFastStr", "library", 0.0022),
)


def test_one_grouped_read_is_silent() -> None:
    # A count per article for a whole page in one GROUP BY: already one query.
    where = _c("gorm.io/gorm.(*DB).Where", "library", 0.0022)
    assert next_step(_counts_row([GORM_FIND, GORM_GROUP, where]), "go") is None
    py = _row(
        "app.py::counts",
        [_c("Session.execute", "library", 0.9), _c("GenerativeSelect.group_by", "library", 0.01)],
    )
    assert next_step(py, "python") is None
    in_list = _row(
        "app.py::by_ids",
        [_c("Session.execute", "library", 0.9), _c("ColumnOperators.in_", "library", 0.004)],
    )
    assert next_step(in_list, "python") is None


def test_a_read_without_a_grouping_builder_is_no_grouped_read() -> None:
    # The run did not sample a builder: nothing says the query is grouped.
    assert _read_as(_counts_row([GORM_FIND]), "go") == "silent:db_read"
    # A Group from a package that is not a database driver says nothing.
    other = _c("example.com/stats.(*Agg).Group", "library", 0.01)
    assert _read_as(_counts_row([GORM_FIND, other]), "go") == "silent:db_read"
    # A dataframe group_by, or the repo's own group_by, is no query builder.
    for name, kind in (("DataFrame.group_by", "library"), ("report.group_by", "repo")):
        row = _row("report.py::rows", [_c("Session.execute", "library", 0.9), _c(name, kind, 0.03)])
        assert _read_as(row, "python") == "silent:db_read", name


def test_a_grouped_read_beside_another_query_or_in_a_loop_is_no_grouped_read() -> None:
    count = _c("gorm.io/gorm.(*DB).Count", "library", 0.2, ("runtime.cgocall", "native", 0.2))
    find = _c("gorm.io/gorm.(*DB).Find", "library", 0.78, ("runtime.cgocall", "native", 0.7))
    assert _read_as(_counts_row([find, count, GORM_GROUP]), "go") == "silent:db_read"
    # A second read, however small its share, is a second query.
    tiny = _c("gorm.io/gorm.(*DB).Count", "library", 0.005)
    assert _read_as(_counts_row([GORM_FIND, GORM_GROUP, tiny]), "go") == "silent:db_read"
    # A loop in the function itself repeats the grouped read. It stays silent
    # as a read: the finding does not say whether that loop reads in chunks.
    own = static_finding(
        "articles/models.go",
        "BatchGetFavoriteCounts",
        "io_in_loop",
        "a database call runs once per loop iteration",
        {"boundary_kind": "db", "sink_call": "Find"},
    )
    assert _read_as(_counts_row([GORM_FIND, GORM_GROUP]), "go", [own]) == "silent:db_read_own_loop"
    # A loop in the function over some other I/O does not repeat the read.
    http = {**own, "boundary": "network", "sink": "http.Get"}
    assert next_step(_counts_row([GORM_FIND, GORM_GROUP]), "go", [http]) is None
    # Nor does a loop over another database call, one the run never measured.
    count = {**own, "sink": "Count"}
    assert next_step(_counts_row([GORM_FIND, GORM_GROUP]), "go", [count]) is None
    # A loop whose sink is the grouped read, or names none, makes it a read again.
    for sink in ("db.Find(&rows)", None):
        found = {**own, "sink": sink}
        assert (
            _read_as(_counts_row([GORM_FIND, GORM_GROUP]), "go", [found])
            == "silent:db_read_own_loop"
        )
    loop = static_finding(
        "articles/serializers.go",
        "Response",
        "io_in_loop",
        "a database call ...",
        {
            "boundary_kind": "db",
            "path": [
                "articles/serializers.go::ArticlesSerializer::Response",
                "articles/models.go::BatchGetFavoriteCounts",
            ],
        },
    )
    step = next_step(_counts_row([GORM_FIND, GORM_GROUP]), "go", [loop])
    assert step.rule == "db_read" and "N+1" in step.next


def test_only_leading_workloads_get_a_step() -> None:
    inside = [_c("statSync", "library", 0.99)]
    for klass in ("unit_test", "benchmark", None):
        assert next_step(_row("a.js::f", inside, klass=klass), "javascript") is None
    assert next_step(_row("a.js::f", [], klass="load_test"), "javascript") is None


def test_verify_command_per_workload_class() -> None:
    assert verify_command("repowise status", "entry_point") == (
        "repowise perf measure --save before -- repowise status\n"
        "repowise perf measure --against before -- repowise status"
    )
    assert verify_command("repowise status", "entry_point", check="pytest tests/test_a.py") == (
        'repowise perf measure --save before --check "pytest tests/test_a.py" -- repowise status\n'
        "repowise perf measure --against before -- repowise status"
    )
    assert '--workload "api load" --class load_test' in verify_command("api load", "load_test")
    assert (
        verify_command("checkout", "production") == "compare this row in the next checkout window"
    )
    assert verify_command("pytest", "unit_test") is None
    assert verify_command(None, "entry_point") is None


@pytest.mark.parametrize(
    "name",
    [
        "repowise status",
        "python -m mypkg build",
        "python3.12 tools/run.py",
        "uv run mypkg",
        "node bin/cli.js",
        "go run ./cmd/server",
        "cargo run --release",
        "./build.sh fast",
        ".venv/Scripts/python.exe app.py",
        "bin/run.sh",
        r"C:\tools\App.EXE serve",
        "../venv/bin/python app.py",
        "python manage.py runserver",
        "python.EXE -X importtime app.py",
        "pkg insert rows data.csv --csv",
    ],
)
def test_a_name_that_reads_as_a_command_is_the_command(name: str) -> None:
    assert workload_command(name) == name
    assert verify_command(name, "entry_point") == (
        f"repowise perf measure --save before -- {name}\n"
        f"repowise perf measure --against before -- {name}"
    )


@pytest.mark.parametrize(
    "name",
    [
        "wiki compile",
        "cli build",
        "w-r1",
        "wiki - compile",
        "packages/cli: repowise status --json",
        "black src",
        "wiki/compile",
        "api/v1 login",
        "checkout -5% discount",
        "serve app:app",
        "jvm run",
        "CPU/IO baseline",
        "wiki compile -- nightly",
        "Python startup baseline",
        "python startup baseline",
        "node server warm",
    ],
)
def test_a_descriptive_name_gets_a_placeholder_never_a_fake_command(name: str) -> None:
    placeholder = f"<command that runs {name}>"
    assert verify_command(name, "entry_point") == (
        f"repowise perf measure --save before -- {placeholder}\n"
        f"repowise perf measure --against before -- {placeholder}"
    )
    # A load test's name is a name there: it stays as written.
    assert f'--workload "{name}" --class load_test' in verify_command(name, "load_test")


@pytest.mark.parametrize("name", ["black src", "wiki compile", "python -m app"])
def test_a_stored_command_is_what_the_rerun_runs(name: str) -> None:
    assert workload_command(name, "uv run black src") == "uv run black src"
    assert verify_command(name, "entry_point", "pytest t.py", command="uv run black src") == (
        'repowise perf measure --save before --check "pytest t.py" -- uv run black src\n'
        "repowise perf measure --against before -- uv run black src"
    )
    # Load tests and production windows name the workload, never the command.
    assert verify_command(name, "load_test", command="x") == verify_command(name, "load_test")
    assert verify_command(name, "production", command="x") == verify_command(name, "production")
    assert verify_command(name, "unit_test", command="x") is None
    # No command (None or empty): the name decides, as before.
    assert verify_command(name, "entry_point", command="") == verify_command(name, "entry_point")


def test_a_row_carries_its_runs_command_into_the_step() -> None:
    row = _row(
        "lib/view.js::tryStat",
        [_c("statSync", "library", 0.99)],
        workload="view build",
        klass="entry_point",
    )
    without = next_step(row, "javascript")
    assert "<command that runs view build>" in without.verify
    step = next_step({**row, "workload_command": "node bin/view.js build"}, "javascript")
    assert step.verify == without.verify.replace(
        "<command that runs view build>", "node bin/view.js build"
    )


def test_as_dict_drops_empty_fields() -> None:
    step = next_step(
        _row("lib/view.js::tryStat", [_c("statSync", "library", 0.99)], workload=""), "javascript"
    )
    assert set(step.as_dict()) == {"rule", "why", "next", "callee", "share"}


@pytest.mark.parametrize(
    ("name", "leaf"),
    [
        ("walk", None),  # ast.walk
        ("exists", None),  # Redis.exists
        ("Session.get", None),  # an HTTP session
        ("glob", ("fnmatch", "library", 0.5)),
    ],
)
def test_names_other_libraries_spell_too_are_not_filesystem_or_database(
    name: str, leaf: tuple[str, str, float] | None
) -> None:
    assert (
        next_step(_row("a.py::f", [_c(name, "library", 0.8, leaf)], klass="entry_point"), "python")
        is None
    )


def test_an_ambiguous_walk_counts_when_its_stacks_end_in_the_filesystem() -> None:
    row = _row(
        "a.py::f", [_c("walk", "library", 0.8, ("scandir", "native", 0.6))], klass="entry_point"
    )
    assert next_step(row, "python").rule == "filesystem"


def test_only_a_loop_finding_makes_a_database_read_an_n_plus_one() -> None:
    drivers = [{"name": "hold", "share": 1.0, "symbol": "a.py::hold"}]
    lock = static_finding(
        "a.py",
        "hold",
        "blocking_io_under_lock",
        "io under a lock",
        {"boundary_kind": "db", "path": ["a.py::hold", "a.py::read"]},
    )
    row = _row("a.py::read", [_c("Session.execute", "library", 0.9)], drivers, klass="entry_point")
    assert next_step(row, "python", [lock]) is None
    assert "N+1" in next_step(row, "python", [{**lock, "kind": "io_in_loop"}]).next


def test_a_lock_wait_stays_silent_beside_a_subprocess_finding() -> None:
    sub = static_finding(
        "a.py",
        "f",
        "hot_path_sync_io",
        "a blocking subprocess spawn",
        {"boundary_kind": "subprocess"},
    )
    row = _row("a.py::f", [_c("RLock.acquire", "wait", 0.9)], klass="entry_point")
    assert next_step(row, "python", [sub]) is None


def test_only_a_transaction_named_function_reads_its_sql_as_a_commit() -> None:
    drivers = [{"name": "each", "share": 1.0, "symbol": "a.py::each"}]
    loop = static_finding(
        "a.py",
        "run",
        "io_in_loop",
        "a database call per item",
        {"boundary_kind": "db", "path": ["a.py::run", "a.py::each"]},
    )
    read = _row(
        "a.py::get_transaction",
        [_c("Session.execute", "library", 0.9)],
        drivers,
        klass="entry_point",
    )
    assert next_step(read, "python", [loop]).rule == "db_read"
    commit = _row(
        "a.py::atomic", [_c("Session.execute", "library", 0.9)], drivers, klass="entry_point"
    )
    assert next_step(commit, "python", [loop]).rule == "db_write_loop"


def test_a_loop_in_a_driver_around_a_direct_call_is_an_n_plus_one() -> None:
    drivers = [{"name": "each", "share": 1.0, "symbol": "a.py::each"}]
    direct = static_finding(
        "a.py",
        "each",
        "io_in_loop",
        "a database call runs once per loop iteration",
        {"boundary_kind": "db", "sink_call": "self.db.load_row", "role_owner": "a.py::each"},
    )
    row = _row(
        "a.py::load_row", [_c("Session.execute", "library", 0.9)], drivers, klass="entry_point"
    )
    assert "loop in each (N+1)" in next_step(row, "python", [direct]).next


# Django ORM: the shapes a Django site's page load writes (a template tag that
# lists menu pages, a model method a template calls), trimmed to what the rule reads.
DJANGO_ITER = _c(
    "QuerySet.__iter__",
    "library",
    0.938,
    ("DatabaseErrorWrapper.__call__.<locals>.inner", "library", 0.395),
)


def test_django_queryset_evaluation_is_database_work() -> None:
    row = _row(
        "app/templatetags/navigation_tags.py::top_menu",
        [DJANGO_ITER, _c("MP_Node.get_children", "library", 0.049)],
        [{"name": "InclusionNode.render", "share": 0.954}],
    )
    # A template tag's read: nothing says it runs once per item, so no step.
    assert next_step(row, "python") is None
    found = explain(row, "python")
    assert found.reason == "db_read" and found.share == pytest.approx(0.938)
    for name in ("QuerySet.__len__", "QuerySet.__bool__", "QuerySet.iterator"):
        assert _read_as(_row("a.py::f", [_c(name, "library", 0.9)]), "python") == "silent:db_read"


@pytest.mark.parametrize(
    "inside",
    [
        # One row per render (a footer lookup): the request's own work.
        [_c("QuerySet.first", "library", 0.946, ("SQLiteCursorWrapper.execute", "library", 0.635))],
        [_c("QuerySet.get", "library", 0.9), _c("QuerySet.count", "library", 0.05)],
        # Building a queryset runs nothing.
        [_c("QuerySet.filter", "library", 0.6), _c("QuerySet.all", "library", 0.3)],
        # A paginator counting rows, with the cursor only as its leaf.
        [_c("Paginator.page", "library", 0.889, ("SQLiteCursorWrapper.execute", "library", 0.556))],
        # Raw SQL through Django can be a write: nothing in the row says which.
        [_c("RawQuerySet.__iter__", "library", 0.9)],
        [
            _c(
                "CursorWrapper.execute",
                "library",
                0.9,
                ("SQLiteCursorWrapper.execute", "library", 0.8),
            )
        ],
    ],
)
def test_django_single_row_lookups_builders_and_raw_sql_stay_silent(
    inside: list[dict[str, Any]],
) -> None:
    row = _row("app/views.py::page", inside, [{"name": "InclusionNode.render", "share": 1.0}])
    assert next_step(row, "python") is None


def test_a_django_queryset_in_a_loop_on_the_driver_chain_says_batch() -> None:
    drivers = [{"name": "listing", "share": 1.0, "symbol": "app/models.py::Index::listing"}]
    loop = static_finding(
        "app/models.py",
        "listing",
        "io_in_loop",
        "a database call per item",
        {
            "boundary_kind": "db",
            "path": ["app/models.py::Index::listing", "app/models.py::Post::tags"],
        },
    )
    row = _row("app/models.py::Post::tags", [DJANGO_ITER], drivers)
    assert "loop in Index.listing (N+1)" in next_step(row, "python", [loop]).next


# --- a regular expression run per call ---------------------------------------

_TIMESTAMP_FULL = (
    r"RegExp: ^([0-9][0-9][0-9][0-9])-([0-9][0-9]?)-([0-9][0-9]?)(?:[Tt]|[ \t]+)"
    r"([0-9][0-9]?):([0-9][0-9]):([0-9][0-9])(?:\.([0-9]*))?$"
)


def _regex_row(symbol: str, callee: str, share: float = 0.9, **kw: Any) -> dict[str, Any]:
    kind = kw.pop("kind", "library")
    leaf = kw.pop("leaf", None)
    return _row(symbol, [_c(callee, kind, share, leaf)], klass="entry_point")


def test_a_number_writer_spending_its_time_in_a_matcher_tests_a_cheap_condition_first() -> None:
    # A JSON writer that validates every number's string form against a pattern (JFR).
    row = _row(
        "src/main/java/stream/JsonWriter.java::JsonWriter::value#1(Number)",
        [
            _c("java.util.regex.Matcher.matches()", "library", 0.6683),
            _c(
                "stream.JsonWriter.JsonWriter.writeDeferredName",
                "repo",
                0.2284,
                ("java.lang.AbstractStringBuilder.ensureCapacityInternal(int)", "library", 0.17),
            ),
        ],
        klass="entry_point",
    )
    step = next_step(row, "java")
    assert step is not None and step.rule == "regex_match"
    assert (
        step.why == "67% of it is regular expression matching (67% java.util.regex.Matcher.matches)"
    )
    assert step.next.startswith("settle the common inputs without the regex: a cheap check first")
    assert "startsWith or indexOf" in step.next
    assert "hand-written scan that accepts exactly the same strings" in step.next


def test_two_patterns_per_call_add_up_and_print_short() -> None:
    # A YAML scalar resolver trying two date patterns on every plain scalar (V8).
    row = _row(
        "lib/type/timestamp.js::resolveYamlTimestamp",
        [
            _c("(own code)", "own", 0.4421),
            _c(_TIMESTAMP_FULL, "library", 0.3688),
            _c("RegExp: ^([0-9][0-9][0-9][0-9])-([0-9][0-9])-([0-9][0-9])$", "native", 0.189),
        ],
        klass="entry_point",
    )
    step = next_step(row, "javascript")
    assert step is not None and step.rule == "regex_match" and step.share == 0.5578
    assert "37% RegExp /^([0-9][0-9][0-9][0-9])-([0-9][0-9]?)-([.../" in step.why
    assert "19% RegExp /^([0-9][0-9][0-9][0-9])-([0-9][0-9])-([0.../" in step.why
    assert "startsWith or includes" in step.next and "lastIndex" in step.next


@pytest.mark.parametrize(
    ("language", "callee", "kind", "methods"),
    [
        ("go", "regexp.(*Regexp).MatchString", "library", "strings.HasPrefix"),
        ("go", "regexp.(*Regexp).doMatch", "library", "strings.HasPrefix"),
        ("java", "java/util/regex/Matcher.find", "library", "indexOf"),
        ("java", "java/util/regex/Matcher.matches()Z_[j]", "library", "indexOf"),
        ("kotlin", "kotlin.text.Regex.containsMatchIn(CharSequence)", "library", "indexOf"),
        ("python", "Pattern.match", "native", "str.startswith"),
        ("python", "<method 'fullmatch' of 're.Pattern' objects>", "native", "str.startswith"),
        # A pattern source ending in a word another family holds (``end``).
        ("typescript", r"RegExp: ^\/api\/end", "native", "startsWith"),
    ],
)
def test_regex_match_per_language(language: str, callee: str, kind: str, methods: str) -> None:
    step = next_step(_regex_row("src/util.x::is_valid_id", callee, kind=kind), language)
    assert step is not None and step.rule == "regex_match"
    assert methods in step.next


@pytest.mark.parametrize(
    ("language", "callee", "leaf", "build"),
    [
        ("java", "java.lang.String.matches(String)", None, "a static final Pattern"),
        # The compile is the engine's own leaf: still the pattern built per call.
        (
            "java",
            "java/lang/String.replaceAll",
            ("java.util.regex.Pattern.compile(String)", "library", 0.7),
            "a static final Pattern",
        ),
        (
            "go",
            "regexp.MatchString",
            ("regexp.compile", "library", 0.7),
            "a package-level regexp.MustCompile for a literal pattern",
        ),
    ],
)
def test_a_call_that_compiles_its_pattern_each_time_says_build_it_once(
    language: str, callee: str, leaf: tuple[str, str, float] | None, build: str
) -> None:
    row = _regex_row("src/util.x::is_valid_id", callee, leaf=leaf)
    step = next_step(row, language)
    assert step is not None and step.rule == "regex_match"
    assert "whose pattern is compiled on each call" in step.why
    assert "when the pattern is a constant" in step.next and build in step.next


@pytest.mark.parametrize(
    ("symbol", "language", "callee"),
    [
        ("src/lexer.js::next", "javascript", "RegExp: ^[a-z]+"),
        ("src/expr.lexer.ts::next", "typescript", "RegExp: ^[a-z]+"),
        ("src/util.java::Lexer::next", "java", "java.util.regex.Matcher.lookingAt()"),
        ("src/read.go::readToken", "go", "regexp.(*Regexp).FindStringIndex"),
        ("app/views.py::parse_header", "python", "Pattern.match"),
        (
            "src/Input.java::Input::parse#1(java.lang.String)",
            "java",
            "java.util.regex.Matcher.matches()",
        ),
        ("src/http.router.ts::accept", "typescript", "RegExp: ^\\/users"),
    ],
)
def test_a_function_whose_job_is_matching_stays_silent(
    symbol: str, language: str, callee: str
) -> None:
    kind = "native" if language == "python" else "library"
    assert next_step(_regex_row(symbol, callee, kind=kind), language) is None
    # The same call in a function whose name says nothing about matching fires.
    neutral = next_step(_regex_row("src/util.x::is_valid_id", callee, kind=kind), language)
    assert neutral is not None and neutral.rule == "regex_match"


@pytest.mark.parametrize(
    "symbol",
    [
        "src/ComplexValue.java::ComplexValue::write",  # ``lex`` inside a word
        "src/Out.java::Out::value#1(Token)",  # a parameter type
    ],
)
def test_matching_words_count_only_as_whole_words_of_the_name(symbol: str) -> None:
    step = next_step(_regex_row(symbol, "java.util.regex.Matcher.matches()"), "java")
    assert step is not None and step.rule == "regex_match"


def test_regex_match_fires_at_half_and_not_below() -> None:
    def row(share: float) -> dict[str, Any]:
        return _row(
            "lib/scalar.js::captureSegment",
            [_c("(own code)", "own", 1 - share), _c(r"RegExp: [\x00-\x08]", "native", share)],
            klass="entry_point",
        )

    assert next_step(row(0.5), "javascript").rule == "regex_match"
    # A segment checker whose own scan leads.
    assert next_step(row(0.4356), "javascript") is None


@pytest.mark.parametrize(
    ("language", "callee", "kind", "leaf"),
    [
        # Bare names other libraries spell too.
        ("python", "match", "library", None),
        ("javascript", "test", "native", None),
        # Not the standard library's matcher.
        ("java", "com.vendor.Matcher.matches(Object)", "library", None),
        ("go", "example.com/custom/regexp.(*Regexp).MatchString", "library", None),
        ("python", "Pattern.match", "library", None),
        # Calls that run no match in the call.
        ("go", "regexp.(*Regexp).SubexpIndex", "library", None),
        ("go", "regexp.(*Regexp).UnmarshalText", "library", None),
        ("java", "java.util.regex.Matcher.results()", "library", None),
        ("kotlin", "kotlin.text.Regex.findAll(CharSequence, int)", "library", None),
        # A literal-string replace in JavaScript.
        ("javascript", "String.replaceAll", "native", None),
        # A replacement callback whose time is a file read.
        (
            "go",
            "regexp.(*Regexp).ReplaceAllStringFunc",
            "library",
            ("os.Stat", "library", 0.75),
        ),
        ("python", "Pattern.sub", "native", ("stat", "native", 0.8)),
    ],
)
def test_regex_match_stays_silent(
    language: str, callee: str, kind: str, leaf: tuple[str, str, float] | None
) -> None:
    step = next_step(_regex_row("src/util.x::is_valid_id", callee, kind=kind, leaf=leaf), language)
    assert step is None or step.rule != "regex_match"


def test_a_callback_leaf_keeps_its_own_family() -> None:
    row = _regex_row(
        "a.go::rewrite",
        "regexp.(*Regexp).ReplaceAllStringFunc",
        leaf=("os.Stat", "library", 0.75),
    )
    assert next_step(row, "go").rule == "filesystem"


def test_a_v8_pattern_is_never_read_as_a_call_name() -> None:
    step = next_step(_regex_row("a.js::f", r"RegExp: ^foo\/regexp.MatchString"), "javascript")
    assert step is not None and step.rule == "regex_match"
    assert "compiled on each call" not in step.why


def test_a_v8_pattern_ending_in_the_function_name_is_no_thin_wrapper() -> None:
    step = next_step(_regex_row("api.js::end", r"RegExp: ^\/api\/end"), "javascript")
    assert step is not None and step.rule == "regex_match"


@pytest.mark.parametrize("leaf", ["parse", "_parse", "_compile"])
def test_a_python_replacement_callback_is_no_regex_time(leaf: str) -> None:
    row = _regex_row("a.py::render", "Pattern.sub", kind="native", leaf=(leaf, "library", 0.8))
    assert next_step(row, "python") is None


def test_a_small_compile_per_call_beside_a_built_matcher_reads_as_matching() -> None:
    row = _row(
        "a.go::check",
        [
            _c("regexp.(*Regexp).MatchString", "library", 0.55),
            _c("regexp.MatchString", "library", 0.01),
        ],
        klass="entry_point",
    )
    step = next_step(row, "go")
    assert step is not None and step.rule == "regex_match"
    assert step.why.startswith("56% of it is regular expression matching")
    assert "compiled on each call" not in step.why


def test_a_python_matcher_leaf_is_regex_time() -> None:
    row = _regex_row(
        "a.py::clean", "Pattern.sub", kind="native", leaf=("Pattern.match", "native", 0.7)
    )
    step = next_step(row, "python")
    assert step is not None and step.rule == "regex_match"


# --- an eager setdefault default (F-A2-2) ------------------------------------

_WRAP = "sqlite_utils/utils.py::TypeTracker::wrap"
_WRAP_FACT = eager_default_fact(_WRAP, '[["ValueTracker", 445]]')
# A CSV insert's column-type tracker, as the corpus row measured it.
_WRAP_INSIDE = [
    _c(
        "sqlite_utils.utils.ValueTracker.__init__",
        "repo",
        0.7311,
        ("sqlite_utils.utils.ValueTracker.get_tests", "repo", 0.2604),
    ),
    _c("sqlite_utils.utils.ValueTracker.evaluate", "repo", 0.1456),
    _c("<genexpr>", "repo", 0.0672),
]


def test_a_dominant_build_as_a_setdefault_default_says_build_only_when_missing() -> None:
    row = _row(_WRAP, _WRAP_INSIDE, [{"name": "<genexpr>", "share": 1.0}], "insert", "entry_point")
    step = next_step(row, "python", [_WRAP_FACT])
    assert step is not None and step.rule == "eager_default"
    assert step.why.startswith("73% of it builds ValueTracker() (")
    assert "on every call, even when the key is already there" in step.why
    assert step.next.startswith(
        "at sqlite_utils/utils.py:445, build the default only when the key is missing: with the "
        "mapping and the key evaluated once, d[key] if key in d else "
        "d.setdefault(key, ValueTracker(...))"
    )
    assert step.callee == "sqlite_utils.utils.ValueTracker.__init__" and step.share == 0.7311


def test_the_constructor_row_names_the_driver_that_builds_it_eagerly() -> None:
    row = _row(
        "sqlite_utils/utils.py::ValueTracker::__init__",
        [
            _c("sqlite_utils.utils.ValueTracker.get_tests", "repo", 0.7239),
            _c("(own code)", "own", 0.18),
        ],
        [{"name": "sqlite_utils.utils.TypeTracker.wrap", "share": 1.0, "symbol": _WRAP}],
        "insert",
        "entry_point",
    )
    step = next_step(row, "python", [_WRAP_FACT])
    assert step is not None and step.rule == "eager_default"
    assert step.why.startswith(
        "TypeTracker.wrap, which drives 100% of its time, builds a ValueTracker"
    )
    assert step.next.startswith("at sqlite_utils/utils.py:445 in TypeTracker.wrap,")
    # A plain function's own row is not read: only a constructor names what it builds.
    factory = _row(
        "pkg/m.py::make_tracker",
        [_c("(own code)", "own", 1.0)],
        [{"name": "wrap", "share": 0.9, "symbol": "pkg/m.py::wrap"}],
    )
    fact = eager_default_fact("pkg/m.py::wrap", '[["make_tracker", 9]]')
    assert next_step(factory, "python", [fact]) is None


@pytest.mark.parametrize(
    ("inside", "drivers", "language", "facts"),
    [
        # The build holds less than half of the time.
        (
            [_c("sqlite_utils.utils.ValueTracker.__init__", "repo", 0.49), _c("x", "repo", 0.3)],
            [],
            "python",
            [_WRAP_FACT],
        ),
        # The dominant callee is something else the function builds no default of.
        ([_c("pkg.Other.__init__", "repo", 0.9)], [], "python", [_WRAP_FACT]),
        # No fact: the walk found no eager default here.
        (_WRAP_INSIDE, [], "python", []),
        # Python only.
        (_WRAP_INSIDE, [], "javascript", [_WRAP_FACT]),
        # A call written with another module in front builds another class.
        (
            [_c("pkg.hot.Tracker.__init__", "repo", 0.9)],
            [],
            "python",
            [eager_default_fact(_WRAP, '[["cheap.Tracker", 3]]')],
        ),
        # A wait or the framework spine never reads as a build.
        ([_c("ValueTracker", "wait", 0.9)], [], "python", [_WRAP_FACT]),
        ([_c("dispatch_request", "library", 0.9)], [], "python", [_WRAP_FACT]),
    ],
)
def test_an_eager_default_stays_silent(inside, drivers, language, facts) -> None:
    row = _row(_WRAP, inside, drivers, "insert", "entry_point")
    step = next_step(row, language, facts)
    assert step is None or step.rule != "eager_default"


def test_the_constructor_row_stays_silent_on_a_minor_or_unrelated_driver() -> None:
    init = "sqlite_utils/utils.py::ValueTracker::__init__"
    inside = [_c("(own code)", "own", 1.0)]
    minor = _row(
        init, inside, [{"name": "wrap", "share": 0.4, "symbol": _WRAP}], "i", "entry_point"
    )
    assert next_step(minor, "python", [_WRAP_FACT]) is None
    other = _row(
        "pkg/m.py::Other::__init__", inside, [{"name": "w", "share": 1.0, "symbol": _WRAP}]
    )
    assert next_step(other, "python", [_WRAP_FACT]) is None
    # The driver builds a Tracker from another module than this one.
    fact = eager_default_fact(_WRAP, '[["cheap.ValueTracker", 445]]')
    hot = _row(init, inside, [{"name": "w", "share": 1.0, "symbol": _WRAP}], "i", "entry_point")
    assert next_step(hot, "python", [fact]) is None
    same = eager_default_fact(_WRAP, '[["utils.ValueTracker", 445]]')
    assert next_step(hot, "python", [same]).rule == "eager_default"
    # A package's __init__.py is the package: pkg.Tracker() builds pkg/__init__.py's class.
    pkg = _row(
        "pkg/__init__.py::Tracker::__init__",
        inside,
        [{"name": "w", "share": 1.0, "symbol": _WRAP}],
        "i",
        "entry_point",
    )
    assert next_step(pkg, "python", [eager_default_fact(_WRAP, '[["pkg.Tracker", 5]]')])
    other_pkg = eager_default_fact(_WRAP, '[["other.pkg.Tracker", 5]]')
    assert next_step(pkg, "python", [other_pkg]) is None
    # A unit test run never gets a step.
    tests = _row(
        init, inside, [{"name": "w", "share": 1.0, "symbol": _WRAP}], "pytest", "unit_test"
    )
    assert next_step(tests, "python", [_WRAP_FACT]) is None


@pytest.mark.parametrize("stored", [None, "", "not json", "{}", "[]", '[["x"]]', "[[1, 2]]"])
def test_an_unreadable_or_empty_eager_fact_is_no_fact(stored: str | None) -> None:
    assert eager_default_fact(_WRAP, stored) is None


@pytest.mark.parametrize("language", ["c", "cpp"])
def test_a_c_or_cpp_row_takes_no_step_from_names_other_languages_mean(language: str) -> None:
    # A content hash a C++ asset cooker computes is its job, not a cache-me hint.
    row = _row(
        "src/asset_cooker.cpp::AssetCooker::Cook",
        [_c("sha256", "library", 0.95, ("sha256_block", "native", 0.95))],
        klass="entry_point",
    )
    assert next_step(row, "javascript") is not None
    assert next_step(row, language) is None


# --- the source says the read is grouped (F-NSP-1) ---------------------------

_COUNTS_SOURCE = """func BatchGetFavoriteCounts(articleIDs []uint) map[uint]uint {
	var results []result
	db.Model(&FavoriteModel{}).
		Select("favorite_id, COUNT(*) as count").
		Where("favorite_id IN ?", articleIDs).
		Group("favorite_id").
		Find(&results)
	return countMap
}"""


def test_a_go_read_whose_source_groups_is_silent_when_the_run_missed_the_builder() -> None:
    # The mixed profile sampled only (*DB).Find; the body builds one grouped IN read.
    fact = grouped_read_fact("articles/models.go::BatchGetFavoriteCounts", _COUNTS_SOURCE)
    assert fact is not None
    assert next_step(_counts_row([GORM_FIND]), "go", [fact]) is None
    # A loop in the function itself still repeats it.
    own = static_finding(
        "articles/models.go",
        "BatchGetFavoriteCounts",
        "io_in_loop",
        "a database call runs once per loop iteration",
        {"boundary_kind": "db", "sink_call": "Find"},
    )
    assert _read_as(_counts_row([GORM_FIND]), "go", [fact, own]) == "silent:db_read_own_loop"
    # A fact about another function says nothing about this one.
    other = grouped_read_fact("articles/models.go::Other", _COUNTS_SOURCE)
    assert _read_as(_counts_row([GORM_FIND]), "go", [other]) == "silent:db_read"


@pytest.mark.parametrize(
    ("source", "grouped"),
    [
        ('db.Where("id IN ?", ids).Find(&rows)', True),
        # Any letter, a newline escape and an escaped quote inside the literal.
        ('db.Where("name IN ?", ids).Find(&rows)', True),
        (r'db.Where("note = \"n\\n\" AND created_on IN ?", ids).Find(&rows)', True),
        ("db.Raw(`SELECT a, count(*) FROM t GROUP BY a`).Scan(&rows)", True),
        ('c := \'"\'; db.Where("id IN ?", ids).Find(&rows)', True),
        # A .Group( call alone is no SQL: gin and echo route groups share the name.
        ('q.Group("a").Find(&rows)', False),
        ('api := r.Group("/api"); db.Find(&rows)', False),
        # Lower-case ``in`` reads as prose; comments are never read as SQL.
        ('db.Raw("select * from t where id in (?)", ids)', False),
        ('db.Where("a = ?", a).Find(&rows) // GROUP BY a in a comment', False),
        ('db.Find(&rows) /* "id IN ?" later */', False),
        ('log.Printf("failed in (%s)", err)', False),
        ('log.Print("missing GROUP BY"); db.Find(&rows)', False),
        # The grouping must be the one query's: a second query may be the plain read.
        ('db.Where("id IN ?", ids).Find(&a); db.Where("x = ?", x).First(&b)', False),
        # SQL text in a log string is no query's.
        ('log.Print("expected GROUP BY category"); db.First(&a, id)', False),
        # database/sql: Scan reads the one query's row.
        ("db.QueryRowContext(ctx, `SELECT a, count(*) FROM t GROUP BY a`).Scan(&a, &n)", True),
    ],
)
def test_grouped_read_fact_reads_sql_in_strings_of_one_query(source: str, grouped: bool) -> None:
    assert (grouped_read_fact("a/b.go::f", source) is not None) is grouped


def test_grouped_read_fact_is_go_only() -> None:
    assert grouped_read_fact("a/b.py::f", 'db.Where("id IN ?").Group("a")') is None


# --- regex lexicon and per-op steps -------------------------------------------

_MATCHER = "java.util.regex.Pattern.matcher(CharSequence)"
_RESET = ("java.util.regex.Matcher.reset()", "library", 0.5)


def test_a_matcher_built_per_call_says_reuse_one_even_in_a_lexer() -> None:
    # A javadoc lexer's tryConsumeRegex: pattern.matcher(input).region(...).lookingAt().
    row = _row(
        "javadoc/CharStream.java::CharStream::tryConsumeRegex",
        [
            _c(_MATCHER, "library", 0.524, _RESET),
            _c("java.util.regex.Matcher.lookingAt()", "library", 0.229),
            _c("java.util.regex.Matcher.region(int, int)", "library", 0.229, _RESET),
        ],
        klass="entry_point",
    )
    step = next_step(row, "java")
    assert step is not None and step.rule == "regex_match"
    assert step.why.startswith("75% of it is regular expression work, most of it building")
    assert "keep one Matcher per pattern" in step.next and "region(start, end)" in step.next
    assert "never in a shared static" in step.next


def test_a_reset_or_region_on_a_kept_matcher_stays_outside_the_lexicon() -> None:
    # The code already reuses its matcher: no build per call, and no step.
    for callee in (
        "java.util.regex.Matcher.reset(CharSequence)",
        "java.util.regex.Matcher.region(int, int)",
    ):
        row = _regex_row("src/Util.java::Util::check", callee, leaf=_RESET)
        assert next_step(row, "java") is None
    # Beside matching, a reset leaves the matching row's text as it was.
    row = _row(
        "src/Util.java::Util::check",
        [
            _c("java.util.regex.Matcher.matches()", "library", 0.7),
            _c("java.util.regex.Matcher.reset(CharSequence)", "library", 0.2, _RESET),
        ],
        klass="entry_point",
    )
    step = next_step(row, "java")
    assert (
        step.why == "70% of it is regular expression matching (70% java.util.regex.Matcher.matches)"
    )


@pytest.mark.parametrize(
    ("language", "callee", "kind"),
    [
        ("go", "regexp.(*Regexp).ReplaceAllStringFunc", "library"),
        ("go", "regexp.(*Regexp).replaceAll", "library"),
        ("go", "regexp.(*Regexp).doMatch", "library"),
        ("go", "regexp.(*Regexp).allMatches", "library"),
        ("go", "regexp.(*Regexp).Split", "library"),
        ("java", "java.util.regex.Matcher.replaceAll(String)", "library"),
        ("java", "java.util.regex.Pattern.split(CharSequence)", "library"),
        ("kotlin", "kotlin.text.Regex.replaceFirst(CharSequence, String)", "library"),
        ("python", "Pattern.sub", "native"),
        ("python", "<method 'findall' of 're.Pattern' objects>", "native"),
        ("python", "Pattern.split", "native"),
    ],
)
def test_replace_search_and_split_keep_the_matching_step(
    language: str, callee: str, kind: str
) -> None:
    # Their frames do not say whether the pattern needs a fixed character (a
    # character class of control characters has none), so no op-specific lever.
    step = next_step(_regex_row("src/util.x::clean_value", callee, kind=kind), language)
    assert step is not None and step.rule == "regex_match"
    assert step.why.startswith("90% of it is regular expression matching (")
    assert step.next.startswith("settle the common inputs without the regex")


def test_a_matcher_build_short_of_half_keeps_the_matching_step() -> None:
    row = _row(
        "src/StringUtil.java::StringUtil::strip",
        [
            _c("java.util.regex.Matcher.replaceAll(String)", "library", 0.91),
            _c(_MATCHER, "library", 0.09),
        ],
        klass="entry_point",
    )
    step = next_step(row, "java")
    assert step.why.startswith("100% of it is regular expression matching (")
    assert step.next.startswith("settle the common inputs without the regex")


@pytest.mark.parametrize("method", ["matchesAt", "matchAt"])
def test_kotlin_anchored_matches_read_as_matching(method: str) -> None:
    callee = f"kotlin.text.Regex.{method}(CharSequence, int)"
    step = next_step(_regex_row("src/a.kt::check", callee), "kotlin")
    assert step is not None and step.rule == "regex_match"
    assert step.why.startswith("90% of it is regular expression matching")


@pytest.mark.parametrize(
    "inside",
    [
        [
            _c("runtime.makemap_small", "native", 0.612),
            _c("(own code)", "own", 0.316),
            _c("runtime.mapIterStart", "native", 0.061),
        ],
        [_c("runtime.mapassign_faststr", "native", 0.6), _c("runtime.mapIterNext", "native", 0.1)],
    ],
)
def test_a_go_map_row_keeps_the_plain_map_step(inside: list[dict[str, Any]]) -> None:
    # A make- or insert-specific lever was judged wrong on held-out code (the map
    # was already sized, or held a live index), so every map op keeps one step.
    step = next_step(_row("ctx.go::childContext", inside, klass="entry_point"), "go")
    assert step is not None and step.rule == "map_build"
    assert "builds and walks a map per call" in step.why
    assert step.next == "build the map once and reuse it, or look up the keys you need directly"


# A template line that counts each loop item's rows (calibre-web's sidebar), and a
# Flask-Caching lookup that asks Redis on every call (CTFd's get_config): the
# shapes the H1 hunt's top rows wrote.

SIDEBAR_LINE = "cps/templates/layout.html::<template>:126"
SIDEBAR_COUNT = {
    "kind": "template_count",
    "symbol": SIDEBAR_LINE,
    "file_path": "cps/templates/layout.html",
    "line": 126,
    "receiver": "shelf",
    "attr": "books",
    "loads_rows": True,
}
SIDEBAR_INSIDE = [
    _c("Context.call", "library", 0.9338, ("CursorFetchStrategy.fetchall", "library", 0.3255)),
    _c("Environment.getattr", "library", 0.0276),
    _c("(own code)", "own", 0.0182),
]


def test_a_template_line_counting_each_loop_items_rows_names_one_grouped_count() -> None:
    step = next_step(_row(SIDEBAR_LINE, SIDEBAR_INSIDE), "html", [SIDEBAR_COUNT])
    assert step is not None and step.rule == "count_per_item"
    assert "`shelf.books.all()|length`" in step.why and "once per shelf" in step.why
    assert step.next.startswith("N+1: count every shelf's books in one grouped query")
    assert (step.callee, step.leaf) == ("Context.call", "CursorFetchStrategy.fetchall")
    count = {**SIDEBAR_COUNT, "loads_rows": False}
    assert (
        "sends one count query for shelf.books"
        in next_step(_row(SIDEBAR_LINE, SIDEBAR_INSIDE), "html", [count]).why
    )


def test_a_template_count_needs_the_fact_a_database_leaf_and_the_call_leading() -> None:
    silent = explain(_row(SIDEBAR_LINE, SIDEBAR_INSIDE), "html", [])
    assert (silent.reason, silent.callee) == ("unnamed", "Context.call")
    # Another line's fact.
    other = {**SIDEBAR_COUNT, "symbol": "cps/templates/layout.html::<template>:127"}
    assert next_step(_row(SIDEBAR_LINE, SIDEBAR_INSIDE), "html", [other]) is None
    # The call's time is not the database (a url_for, a gettext).
    no_db = [_c("Context.call", "library", 0.93, ("Flask.inject_url_defaults", "library", 0.4))]
    assert next_step(_row(SIDEBAR_LINE, no_db), "html", [SIDEBAR_COUNT]) is None
    # The call holds less than half of the line.
    small = [
        _c("Context.call", "library", 0.45, ("DefaultDialect.do_execute", "library", 0.4)),
        _c("Environment.getattr", "library", 0.55),
    ]
    assert next_step(_row(SIDEBAR_LINE, small), "html", [SIDEBAR_COUNT]) is None


MEMOIZE = "Cache.memoize.<locals>.memoize.<locals>.decorated_function"
CONFIG_INSIDE = [
    _c(MEMOIZE, "library", 0.99, ("SocketMixin.recv", "library", 0.2626)),
    _c("(own code)", "own", 0.0059),
]
CONFIG_DRIVERS = [
    {"name": "x", "symbol": "CTFd/utils/modes/__init__.py::generate_account_url", "share": 0.6771},
    {"name": "y", "symbol": "CTFd/models/__init__.py::Submissions::account_id", "share": 0.1849},
    {"name": "z", "symbol": "CTFd/utils/config/visibility.py::scores_visible", "share": 0.03},
]


def test_a_cache_lookup_that_asks_the_server_per_call_is_read_once_per_request() -> None:
    row = _row("CTFd/utils/__init__.py::get_config", CONFIG_INSIDE, CONFIG_DRIVERS)
    step = next_step(row, "python")
    assert step is not None and step.rule == "cache_round_trip"
    assert "(SocketMixin.recv) on every call, a cache hit included" in step.why
    assert step.why.endswith(
        "a cache hit included, and two or more callers each drive 10% or more of it"
    )
    assert step.next.startswith("read each value once per request and reuse it")
    assert step.leaf == "SocketMixin.recv"


def test_a_cache_lookup_with_one_caller_or_no_network_leaf_reads_as_before() -> None:
    one = _row("CTFd/utils/__init__.py::get_asset_json", CONFIG_INSIDE, CONFIG_DRIVERS[:1])
    found = explain(one, "python")
    assert (found.reason, found.callee, found.share) == ("unnamed", MEMOIZE, 0.99)
    # agate's memoize answers from memory (csvkit): no round trip to name.
    local = [
        _c("memoize.<locals>.wrapper", "library", 1.0, ("Column.values_distinct", "library", 0.65))
    ]
    in_memory = explain(
        _row("csvkit/utilities/csvstat.py::get_unique", local, CONFIG_DRIVERS), "python"
    )
    assert in_memory.reason == "unnamed"
    flask = [_c(MEMOIZE, "library", 0.99, ("Query.first", "library", 0.6))]
    assert next_step(_row("app/x.py::f", flask, CONFIG_DRIVERS), "python") is None


def test_two_cache_callees_under_half_with_one_caller_read_exactly_as_before() -> None:
    # Pooled, the two cache reads would lead (44%); before the rule json.loads led (30%).
    inside = [
        _c("RedisCache.get", "library", 0.22, ("recv", "library", 0.2)),
        _c("RedisCache.get_many", "library", 0.22, ("recv", "library", 0.2)),
        _c("json.loads", "library", 0.30),
        _c("(own code)", "own", 0.26),
    ]
    found = explain(_row("app/x.py::f", inside, CONFIG_DRIVERS[:1]), "python")
    assert (found.reason, found.callee, found.share) == ("spread", "json.loads", 0.3)
    many = explain(_row("app/x.py::f", inside, CONFIG_DRIVERS), "python")
    assert (many.reason, many.callee, many.share) == ("spread", "json.loads", 0.3)


def test_a_cache_caller_counts_from_ten_percent() -> None:
    drivers = [{"symbol": "a.py::x", "share": 0.85}, {"symbol": "a.py::y", "share": 0.1}]
    row = _row("CTFd/utils/__init__.py::get_config", CONFIG_INSIDE, drivers)
    assert next_step(row, "python") is not None
    drivers[1]["share"] = 0.09
    assert next_step(row, "python") is None
