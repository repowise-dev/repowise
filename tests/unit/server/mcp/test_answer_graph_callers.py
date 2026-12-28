"""Caller questions answered from the call graph (``tool_answer/callers.py``).

Synthetic graphs in TypeScript, Python and Go. A question asking who calls,
triggers or registers a symbol gets ``graph_callers``; every other question is
answered exactly as before.
"""

from __future__ import annotations

import asyncio
import gc
import json
import subprocess
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from repowise.core.ingestion.resolution_basis import GUESS_PHRASE
from repowise.core.persistence.models import GraphEdge, GraphNode
from repowise.server.mcp_server.tool_answer import callers
from repowise.server.mcp_server.tool_answer.projection import project_answer_payload
from repowise.server.mcp_server.tool_answer.symbols import _extract_question_identifiers

_NOW = datetime(2026, 3, 19, 12, 0, 0, tzinfo=UTC)


def _sym(rid, node_id, *, lines=(10, 40), kind="function", language="typescript"):
    file_path, _, qual = node_id.partition("::")
    return GraphNode(
        id=f"gc_{node_id}",
        repository_id=rid,
        node_id=node_id,
        node_type="symbol",
        name=qual.split(".")[-1],
        file_path=file_path,
        kind=kind,
        language=language,
        start_line=lines[0],
        end_line=lines[1],
        created_at=_NOW,
    )


def _edge(rid, source, target, *, edge_type="calls", confidence=0.9, names=None, origin=None):
    return GraphEdge(
        id=f"gc_{source}->{target}:{edge_type}",
        repository_id=rid,
        source_node_id=source,
        target_node_id=target,
        edge_type=edge_type,
        confidence=confidence,
        resolution_origin=origin,
        imported_names_json=json.dumps(names) if names is not None else None,
        created_at=_NOW,
    )


# ---------------------------------------------------------------------------
# Question shape
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "question, ids",
    [
        ("Which non-test files call parseToken?", {"parseToken"}),
        ("Who calls load_config?", {"load_config"}),
        ("What would break if OpenStore changes its signature?", {"OpenStore"}),
        ("Where is load_config called from?", {"load_config"}),
        ("Which file triggers the nightly sweep?", set()),
        ("Which module registers renderWidget as a plugin?", {"renderWidget"}),
        ("Which handlers depend on load_config?", {"load_config"}),
    ],
)
def test_caller_questions_are_recognised(question, ids):
    assert callers.is_caller_question(question, ids)


@pytest.mark.parametrize(
    "question, ids",
    [
        ("How does parseToken validate the signature?", {"parseToken"}),
        ("What happens to tool calls when the stream closes?", set()),
        ("Which hashing algorithm does the app use?", set()),
        # A registration verb without a code-shaped name is a "where" question.
        ("Which file registers the global hotkey?", set()),
        ("What starts the server?", set()),
        ("Which file registers the global hotkey? List them.", {"List"}),
    ],
)
def test_other_questions_are_not(question, ids):
    assert not callers.is_caller_question(question, ids)


@pytest.mark.parametrize(
    ("question", "named"),
    [
        ("Who calls Daemon::copyText?", ["Daemon.copyText"]),
        ("Who calls Daemon::copyText(QString, notification)?", ["Daemon.copyText"]),
        ("Who calls src/history.rs::HistoryStore::push_all?", ["src.history.HistoryStore.push_all"]),
        ("Who calls src/history.rs::push_all?", ["src.history.push_all"]),
        ("Who calls crate::push_all?", ["push_all"]),
        ("Who calls App\\Models\\UserModel::getName?", ["UserModel.getName"]),
        ("Who calls TagCache.get?", ["TagCache.get"]),
        ("Who calls Daemon::copyText(models.UserId, std::string_view)?", ["Daemon.copyText"]),
        ("Who calls parseToken (and Cache::get)?", ["Cache.get", "parseToken"]),
        # Asked about on its own too.
        ("Who calls TagCache.get, and who builds a TagCache?", ["TagCache", "TagCache.get"]),
        ("Who calls load_config in store.py?", ["load_config"]),
        ("Who calls Config or parseToken?", ["parseToken"]),
    ],
)
def test_a_qualified_name_is_the_name_asked_about(question, named):
    ids = _extract_question_identifiers(question)
    assert callers._named_ids(ids, question) == named


def test_a_written_name_is_tried_once_per_run_of_punctuation():
    """A try from each dash of a long run would read the rest of the run every time."""
    run = "-./\\" * 5
    text = f"{run}run"
    starts = [i for i in range(len(run)) if callers._WRITTEN_NAME.match(text, i)]
    assert starts == [0]
    # A name after a slash still starts where the one before it ends.
    both = callers._WRITTEN_NAME.findall("Foo::run/Foo::stop")
    assert both == ["Foo::run", "/Foo::stop"]


# ---------------------------------------------------------------------------
# The sentence
# ---------------------------------------------------------------------------


def _row(caller, target, *, test=False):
    row = callers.caller_row(caller, caller.split("::")[0], 5, target, "calls")
    return row | ({"test": True} if test else {})


def test_the_sentence_says_which_of_two_same_named_methods_each_row_calls():
    storage, client = "store/category.go::Storage::Create", "client/client.go::Client::Create"
    rows = [
        _row("api/handlers.go::save", storage),
        _row("client/a_test.go::TestA", client, test=True),
        _row("client/b_test.go::TestB", client, test=True),
        _row("store/c_test.go::TestC", storage, test=True),
    ]
    assert callers.caller_sentence(rows) == (
        "From the call graph: save (api/handlers.go:5) calls Storage.Create; "
        "2 test callers of Client.Create; 1 test caller of Storage.Create."
    )
    # Alone, a name needs no owner.
    assert callers.caller_sentence(rows[:1]) == (
        "From the call graph: save (api/handlers.go:5) calls Create."
    )


@pytest.mark.parametrize(
    ("one", "other", "said"),
    [
        ("a/handler.go::Refresh", "b/client.go::Client::Refresh", "Refresh in handler.go"),
        ("a/user.go::Repo::Refresh", "b/feed.go::Repo::Refresh", "Refresh in user.go"),
        ("a/user.go::Repo::Refresh", "b/user.go::Repo::Refresh", "Refresh in a/user.go"),
    ],
)
def test_a_name_its_class_cannot_tell_apart_takes_its_file(one, other, said):
    lines = callers.caller_lines([_row("m.go::main", one), _row("n.go::run", other)])
    assert lines[0] == f"main (m.go:5) calls {said}"


def test_the_sentence_counts_the_callers_it_leaves_out():
    rows = [_row(f"m{i}.go::run{i}", "a.go::Refresh") for i in range(10)]
    assert callers.caller_sentence(rows).endswith("calls Refresh; 2 more not listed.")
    rows = [_row(f"m{i}.go::run{i}", "a.go::Refresh") for i in range(callers._MAX_DIRECT)]
    assert callers.caller_sentence(rows).endswith("; at least 42 more not listed.")


def test_the_sentence_tells_two_classes_of_one_name_apart_and_counts_a_test_once():
    built = [
        _row(f"{f}.py::make", f"{f}.py::Client") | {"via": "constructs Client"} for f in ("a", "b")
    ]
    assert callers.caller_lines(built) == [
        "make (a.py:5) constructs Client in a.py",
        "make (b.py:5) constructs Client in b.py",
    ]
    queued = [
        _row("t.py::test_it", f"{f}.py::Job::run", test=True) | {"edge_type": "starts_job"}
        for f in ("a", "b")
    ]
    assert callers.caller_sentence(queued) == "From the call graph: 1 test that queues the job."


# ---------------------------------------------------------------------------
# caller_evidence
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("language", "ext"), [("cpp", "cpp"), ("rust", "rs"), ("php", "php")]
)
async def test_a_question_about_a_scoped_method_gets_its_callers_only(
    session, populated_db, language, ext
):
    rid = populated_db
    kw = {"language": language}
    target = f"src/clipboard.{ext}::Daemon::copyText"
    method = _sym(rid, target, kind="method", **kw)
    method.name = "copyText"
    rows = [method, _sym(rid, f"src/daemon.{ext}::DaemonApp", kind="class", **kw)]
    # More same-named methods than a bare name may have.
    for i in range(5):
        other = _sym(rid, f"src/w{i}.{ext}::Widget{i}::copyText", kind="method", **kw)
        other.name = "copyText"
        rows += [other, _edge(rid, f"src/main.{ext}::start", other.node_id)]
    rows += [
        _sym(rid, f"src/upload.{ext}::finish", **kw),
        _sym(rid, f"src/main.{ext}::start", **kw),
        _edge(rid, f"src/upload.{ext}::finish", target),
        _edge(rid, f"src/main.{ext}::start", f"src/daemon.{ext}::DaemonApp"),
    ]
    session.add_all(rows)
    await session.flush()
    question = "Who calls Daemon::copyText(DaemonApp, title)?"
    ev = await callers.caller_evidence(
        session, rid, question, _extract_question_identifiers(question), []
    )
    assert ev.named
    assert [(r["caller"], r["target"]) for r in ev.rows] == [(f"src/upload.{ext}::finish", target)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("asked", "file"),
    [
        ("billing::Client::sendAll", "src/billing.rs"),
        ("src/analytics.rs::Client::sendAll", "src/analytics.rs"),
    ],
)
async def test_a_longer_scope_or_a_file_picks_one_of_two_same_named_owners(
    session, populated_db, asked, file
):
    rid = populated_db
    rows = []
    for stem in ("billing", "analytics"):
        method = _sym(rid, f"src/{stem}.rs::Client::sendAll", kind="method", language="rust")
        method.name = "sendAll"
        rows += [method, _edge(rid, f"src/main.rs::{stem}_job", method.node_id)]
    session.add_all(rows)
    await session.flush()
    question = f"Who calls {asked}?"
    ev = await callers.caller_evidence(
        session, rid, question, _extract_question_identifiers(question), []
    )
    assert [r["target"] for r in ev.rows] == [f"{file}::Client::sendAll"]


@pytest.mark.asyncio
async def test_ts_wrapper_and_registration_rows(session, populated_db):
    """Production callers lead, a wrapper's importer is marked, a registering file is found."""
    rid = populated_db
    session.add_all(
        [
            _sym(rid, "src/quality.ts::auditSummary", lines=(200, 230)),
            _sym(rid, "src/quality.runtime.ts::auditSummary", lines=(5, 9)),
            _sym(rid, "src/safeguard.ts::safeguardExtension", lines=(800, 900)),
            _sym(rid, "src/quality.test.ts::__module__", lines=(0, 300), kind="module"),
            _edge(rid, "src/quality.test.ts::__module__", "src/quality.ts::auditSummary"),
            _edge(rid, "src/safeguard.ts::safeguardExtension", "src/quality.ts::auditSummary"),
            _edge(rid, "src/quality.runtime.ts::auditSummary", "src/quality.ts::auditSummary"),
            _edge(rid, "src/diag.ts", "src/quality.runtime.ts", edge_type="imports",
                  confidence=1.0, names=["*"]),
            _edge(rid, "src/runner/extensions.ts", "src/safeguard.ts", edge_type="imports",
                  confidence=1.0, names=["safeguardExtension"]),
            _edge(rid, "src/runner/extensions.test.ts", "src/safeguard.ts", edge_type="imports",
                  confidence=1.0, names=["safeguardExtension"]),
            # A barrel re-exporting everything names no symbol: never a registration.
            _edge(rid, "src/index.ts", "src/safeguard.ts", edge_type="imports",
                  confidence=1.0, names=["*"]),
        ]
    )
    await session.flush()

    ev = await callers.caller_evidence(
        session, rid, "Which file calls auditSummary, and which file registers that caller?",
        {"auditSummary"}, [],
    )
    rows = ev.rows
    files = [r["file"] for r in rows]
    # Both definitions are targets; the runtime wrapper is itself a caller.
    assert "src/safeguard.ts" in files
    assert "src/quality.runtime.ts" in files
    assert "src/index.ts" not in files
    diag = next(r for r in rows if r["file"] == "src/diag.ts")
    assert diag["via_wrapper"] == "src/quality.runtime.ts::auditSummary"
    assert diag["edge_type"] == "imports" and diag["wholesale"] is True
    reg = next(r for r in rows if r["file"] == "src/runner/extensions.ts")
    assert reg == {
        "caller": "src/runner/extensions.ts",
        "file": "src/runner/extensions.ts",
        "target": "src/safeguard.ts::safeguardExtension",
        "edge_type": "imports",
    }
    tests = [i for i, r in enumerate(rows) if r.get("test")]
    assert tests and min(tests) > max(i for i, r in enumerate(rows) if not r.get("test"))
    module_row = next(r for r in rows if r["file"] == "src/quality.test.ts")
    assert "line" not in module_row

    sentence = callers.caller_sentence(rows)
    assert sentence.startswith("From the call graph: ")
    assert "safeguardExtension (src/safeguard.ts:800) calls auditSummary;" in sentence
    # Same-named wrapper and target: the target's file tells them apart.
    assert (
        "auditSummary (src/quality.runtime.ts:5) calls auditSummary in src/quality.ts" in sentence
    )
    assert "src/diag.ts loads src/quality.runtime.ts wholesale" in sentence
    assert "src/runner/extensions.ts imports safeguardExtension" in sentence
    # The test importer is not a caller; only the test module that calls is counted.
    assert sentence.endswith("; 1 test caller.")


@pytest.mark.asyncio
async def test_python_named_target_lists_every_caller(session, populated_db):
    rid = populated_db
    py = {"language": "python"}
    session.add_all(
        [
            _sym(rid, "app/config.py::load_config", **py),
            _sym(rid, "app/config.py::reload", lines=(50, 70), **py),
            _sym(rid, "app/cli.py::main", lines=(1, 30), **py),
            _edge(rid, "app/config.py::reload", "app/config.py::load_config"),
            _edge(rid, "app/cli.py::main", "app/config.py::load_config", confidence=0.95),
            _edge(rid, "app/noise.py::guess", "app/config.py::load_config", confidence=0.5),
        ]
    )
    await session.flush()

    ev = await callers.caller_evidence(
        session, rid, "Who calls load_config?", {"load_config"}, []
    )
    # Same-file callers count for a named target; the 0.5 edge does not.
    assert [r["caller"] for r in ev.rows] == ["app/cli.py::main", "app/config.py::reload"]
    assert ev.rows[0]["line"] == 1
    assert ev.named and ev.graph_answered


def _init(rid, node_id, *, lines=(10, 40)):
    """A Python ``__init__`` node as the indexer stores it: leaf name, dotted qualified name."""
    node = _sym(rid, node_id, lines=lines, kind="method", language="python")
    node.name = "__init__"
    path, _, local = node_id.partition("::")
    node.qualified_name = ".".join([path[:-3].replace("/", "."), *local.split("::")])
    return node


@pytest.mark.asyncio
async def test_python_constructor_callers_include_who_constructs_its_class(session, populated_db):
    """``Factory(...)`` binds to the class node, so ``Factory.__init__``'s callers
    add the class's call in-edges, labelled ``constructs Factory``."""
    rid = populated_db
    py = {"language": "python"}
    init = "app/fmt.py::Factory::__init__"
    session.add_all(
        [
            _sym(rid, "app/fmt.py::Factory", kind="class", **py),
            _init(rid, init),
            _init(rid, "app/sub.py::Sub::__init__", lines=(3, 9)),
            _init(rid, "app/cli.py::Caller::__init__", lines=(5, 20)),
            _edge(rid, "app/sub.py::Sub::__init__", init),
            _edge(rid, "app/cli.py::Caller::__init__", "app/fmt.py::Factory", confidence=0.95),
            _edge(rid, "app/noise.py::guess", "app/fmt.py::Factory", confidence=0.5),
            _edge(rid, "app/types.py::hint", "app/fmt.py::Factory", edge_type="references"),
        ]
    )
    await session.flush()

    ev = await callers.caller_evidence(
        session, rid, "Who calls Factory.__init__?", {"Factory.__init__"}, []
    )
    assert [(r["caller"], r.get("via")) for r in ev.rows] == [
        ("app/sub.py::Sub::__init__", None),
        ("app/cli.py::Caller::__init__", "constructs Factory"),
    ]
    assert ev.rows[1]["target"] == "app/fmt.py::Factory"
    # An excluded constructing caller is dropped before anything reads it.
    spec = SimpleNamespace(match_file=lambda p: p.startswith("app/cli.py"))
    kept = await callers.caller_evidence(
        session, rid, "Who calls Factory.__init__?", {"Factory.__init__"}, [], exclude_spec=spec
    )
    assert [r["caller"] for r in kept.rows] == ["app/sub.py::Sub::__init__"]
    assert "__init__ (app/cli.py:5) constructs Factory." in callers.caller_sentence(ev.rows)


@pytest.mark.asyncio
async def test_qualified_name_keeps_its_qualifier(session, populated_db):
    """``Store.save`` picks the method under ``Store``; an unmatched qualifier drops the name."""
    rid = populated_db
    py = {"language": "python"}
    session.add_all(
        [
            _sym(rid, "app/store.py::Store.save", kind="method", **py),
            _sym(rid, "app/cache.py::Cache.save", kind="method", **py),
            _sym(rid, "app/api.py::put", lines=(1, 20), **py),
            _sym(rid, "app/jobs.py::flush", lines=(1, 20), **py),
            _edge(rid, "app/api.py::put", "app/store.py::Store.save"),
            _edge(rid, "app/jobs.py::flush", "app/cache.py::Cache.save"),
        ]
    )
    await session.flush()

    ev = await callers.caller_evidence(
        session, rid, "Who calls Store.save?", {"Store.save", "Store", "save"}, []
    )
    assert [r["caller"] for r in ev.rows] == ["app/api.py::put"]
    # A module qualifier matches the file stem.
    ev = await callers.caller_evidence(
        session, rid, "Who calls cache.save?", {"cache.save", "save"}, []
    )
    assert [r["caller"] for r in ev.rows] == ["app/jobs.py::flush"]
    missed = await callers.caller_evidence(
        session, rid, "Who calls Ledger.save?", {"Ledger.save", "Ledger", "save"}, []
    )
    assert missed.rows == []


@pytest.mark.asyncio
async def test_a_module_name_means_the_module_when_the_question_names_its_defs(
    session, populated_db
):
    """``symbol_identity`` is a module and a function elsewhere; the topic picks one."""
    rid = populated_db
    py = {"language": "python"}
    module = "core/symbol_identity.py"
    session.add_all(
        [
            GraphNode(
                id=f"gc_{module}", repository_id=rid, node_id=module, node_type="file",
                file_path=module, language="python", created_at=_NOW,
            ),
            _sym(rid, f"{module}::symbol_discriminator", **py),
            _sym(rid, "core/references.py::symbol_identity", **py),
            _sym(rid, "core/parser.py::parse_file", lines=(1, 90), **py),
            _sym(rid, "core/views.py::render", lines=(1, 20), **py),
            _edge(rid, "core/parser.py::parse_file", f"{module}::symbol_discriminator"),
            _edge(rid, "core/views.py::render", "core/references.py::symbol_identity"),
        ]
    )
    await session.flush()
    hits = [
        {
            "target_path": module,
            "symbols": [{"name": "symbol_discriminator", "kind": "function", "_relevance": 9}],
        }
    ]

    ev = await callers.caller_evidence(
        session, rid, "How does symbol_identity pick a discriminator, and where is it called?",
        {"symbol_identity"}, hits,
    )
    assert [r["caller"] for r in ev.rows] == ["core/parser.py::parse_file"]
    # Nothing but the name: the function stays the target.
    ev = await callers.caller_evidence(
        session, rid, "Where is symbol_identity called?", {"symbol_identity"}, hits
    )
    assert [r["caller"] for r in ev.rows] == ["core/views.py::render"]


@pytest.mark.asyncio
async def test_go_target_resolved_from_retrieval_lists_other_files_only(session, populated_db):
    rid = populated_db
    go = {"language": "go"}
    session.add_all(
        [
            _sym(rid, "store/sweep.go::RunNightlySweep", **go),
            _sym(rid, "store/sweep.go::scheduleSweep", lines=(60, 90), **go),
            _sym(rid, "cmd/server/main.go::startJobs", lines=(5, 40), **go),
            _edge(rid, "store/sweep.go::scheduleSweep", "store/sweep.go::RunNightlySweep"),
            _edge(rid, "cmd/server/main.go::startJobs", "store/sweep.go::RunNightlySweep"),
        ]
    )
    await session.flush()
    hits = [
        {
            "target_path": "store/sweep.go",
            "symbols": [
                {"name": "RunNightlySweep", "kind": "function", "_relevance": 6, "start_line": 10},
                {"name": "scheduleSweep", "kind": "function", "_relevance": 3, "start_line": 60},
            ],
        }
    ]

    ev = await callers.caller_evidence(
        session, rid, "Which file triggers the nightly sweep?", set(), hits
    )
    assert [r["caller"] for r in ev.rows] == ["cmd/server/main.go::startJobs"]
    # A target retrieval guessed does not lift a grade.
    assert not ev.named and not ev.graph_answered


@pytest.mark.asyncio
async def test_hub_target_does_not_starve_the_others(session, populated_db, monkeypatch):
    rid = populated_db
    monkeypatch.setattr(callers, "_MAX_DIRECT", 3)
    rows = [
        _sym(rid, "lib/a.ts::hubCall"),
        _sym(rid, "lib/b.ts::hubCall"),
        _sym(rid, "app/only.ts::useB", lines=(1, 20)),
        _edge(rid, "app/only.ts::useB", "lib/b.ts::hubCall", confidence=0.8),
    ]
    for i in range(6):
        rows.append(_sym(rid, f"app/u{i}.ts::useA", lines=(1, 20)))
        rows.append(_edge(rid, f"app/u{i}.ts::useA", "lib/a.ts::hubCall", confidence=0.95))
    session.add_all(rows)
    await session.flush()

    ev = await callers.caller_evidence(session, rid, "Who calls hubCall?", {"hubCall"}, [])
    found = [r["caller"] for r in ev.rows]
    assert "app/only.ts::useB" in found
    assert sum(c.endswith("::useA") for c in found) == 3


def test_only_a_direct_production_call_lifts_the_grade():
    hop = {"caller": "src/app.ts", "file": "src/app.ts", "target": "src/core.ts::run",
           "edge_type": "imports", "via_wrapper": "src/core.runtime.ts::run"}
    via = {"caller": "src/app.ts::main", "file": "src/app.ts", "line": 3,
           "target": "src/core.ts::run", "edge_type": "calls",
           "via_wrapper": "src/core.runtime.ts::run"}
    reg = {"caller": "src/ext.ts", "file": "src/ext.ts", "target": "src/core.ts::run",
           "edge_type": "imports"}
    test_call = {"caller": "src/core.test.ts::__module__", "file": "src/core.test.ts",
                 "target": "src/core.ts::run", "edge_type": "calls", "test": True}
    direct = {"caller": "src/cli.ts::main", "file": "src/cli.ts", "line": 1,
              "target": "src/core.ts::run", "edge_type": "calls"}
    assert not callers.CallerEvidence([hop, via, reg, test_call], named=True).graph_answered
    assert callers.CallerEvidence([direct], named=True).graph_answered
    assert not callers.CallerEvidence([direct], named=False).graph_answered


@pytest.mark.asyncio
async def test_a_job_start_is_named_as_one_and_never_as_a_call(session, populated_db):
    rid = populated_db
    task = "app/tasks.py::sync_users"
    py = {"language": "python"}
    session.add_all(
        [
            _sym(rid, task, **py),
            _sym(rid, "app/views.py::save_user", lines=(8, 20), **py),
            _sym(rid, "tests/test_tasks.py::test_queues_it", lines=(4, 9), **py),
            _edge(rid, "app/views.py::save_user", task, edge_type="starts_job"),
            _edge(rid, "tests/test_tasks.py::test_queues_it", task, edge_type="starts_job"),
        ]
    )
    await session.flush()
    ev = await callers.caller_evidence(session, rid, "What triggers sync_users?", {"sync_users"}, [])
    assert [(r["caller"].split("::")[1], r["edge_type"]) for r in ev.rows] == [
        ("save_user", "starts_job"),
        ("test_queues_it", "starts_job"),
    ]
    assert ev.graph_answered
    assert callers.caller_sentence(ev.rows) == (
        "From the call graph: save_user (app/views.py:8) starts sync_users as a job, "
        "which runs separately; 1 test that queues the job."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("called", ["sync_users", "sync_teams"])
async def test_a_function_that_calls_one_target_and_queues_another_has_both_rows(
    session, populated_db, called
):
    rid = populated_db
    names = ("sync_users", "sync_teams")
    who = ("app/views.py::save_all", "tests/test_tasks.py::test_both")
    session.add_all(_sym(rid, f"app/tasks.py::{n}", language="python") for n in names)
    session.add_all(_sym(rid, w, language="python") for w in who)
    session.add_all(
        _edge(
            rid,
            w,
            f"app/tasks.py::{n}",
            edge_type="calls" if n == called and w == who[0] else "starts_job",
        )
        for w in who
        for n in names
    )
    await session.flush()
    ev = await callers.caller_evidence(
        session, rid, "Who triggers sync_users and sync_teams?", set(names), []
    )
    assert sorted(
        (r["target"].split("::")[1], r["edge_type"]) for r in ev.rows if not r.get("test")
    ) == sorted((n, "calls" if n == called else "starts_job") for n in names)
    assert callers.caller_sentence(ev.rows).endswith("; 1 test that queues the job.")


@pytest.mark.asyncio
async def test_job_starts_of_one_target_leave_room_for_a_call_of_another(session, populated_db):
    rid = populated_db
    users, teams = "app/tasks.py::sync_users", "app/tasks.py::sync_teams"
    queuing = [f"app/views.py::save_{i}" for i in range(9)]
    session.add_all(
        _sym(rid, s, language="python") for s in (users, teams, *queuing, "app/teams.py::merge")
    )
    # Who imports the caller comes after both.
    session.add(_edge(rid, "app/urls.py", "app/teams.py", edge_type="imports", names=["merge"]))
    session.add_all(_edge(rid, s, users, edge_type="starts_job") for s in queuing)
    session.add(_edge(rid, "app/teams.py::merge", teams))
    await session.flush()
    ev = await callers.caller_evidence(
        session, rid, "Who triggers sync_users and sync_teams?", {"sync_users", "sync_teams"}, []
    )
    assert [r["edge_type"] for r in ev.rows] == ["calls", *["starts_job"] * 9, "imports"]
    assert "merge (app/teams.py" in callers.caller_sentence(ev.rows)

    # Asked what queues them, the starts lead.
    ev = await callers.caller_evidence(
        session, rid, "What queues sync_users and sync_teams?", {"sync_users", "sync_teams"}, []
    )
    assert [r["edge_type"] for r in ev.rows] == [*["starts_job"] * 9, "calls", "imports"]


@pytest.mark.asyncio
async def test_a_job_start_shows_its_line_and_who_imports_the_code_that_queues_it(
    session, populated_db, tmp_path
):
    rid = populated_db
    task = "app/tasks.py::sync_users"
    py = {"language": "python"}
    start = _edge(rid, "app/views.py::save_user", task, edge_type="starts_job")
    start.call_lines_json = "[2]"
    session.add_all(
        [
            _sym(rid, task, **py),
            _sym(rid, "app/views.py::save_user", lines=(1, 2), **py),
            start,
            _edge(rid, "app/urls.py", "app/views.py", edge_type="imports", names=["save_user"]),
        ]
    )
    await session.flush()
    (tmp_path / "app").mkdir()
    (tmp_path / "app/views.py").write_text("def save_user(u):\n    sync_users.delay(u.id)\n")
    ev = await callers.caller_evidence(
        session, rid, "What starts sync_users?", {"sync_users"}, [], repo_root=tmp_path
    )
    assert [(r["file"], r["edge_type"]) for r in ev.rows] == [
        ("app/views.py", "starts_job"),
        ("app/urls.py", "imports"),
    ]
    assert ev.rows[0]["call_line"] == 2
    assert ev.rows[0]["text"] == "sync_users.delay(u.id)"

    # The line now calls the function directly, so it is no longer evidence of a start.
    (tmp_path / "app/views.py").write_text("def save_user(u):\n    sync_users(u.id)\n")
    ev = await callers.caller_evidence(
        session, rid, "What starts sync_users?", {"sync_users"}, [], repo_root=tmp_path
    )
    assert "call_line" not in ev.rows[0] and "text" not in ev.rows[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "question", ["What starts UserStore?", "Which service queues events for UserStore?"]
)
async def test_a_start_question_gets_rows_only_where_a_job_is_started(
    session, populated_db, question
):
    rid = populated_db
    store = "src/store.ts::UserStore"
    session.add_all(
        [
            _sym(rid, store, kind="class"),
            _sym(rid, "src/app.ts::main"),
            _edge(rid, "src/app.ts::main", store),
        ]
    )
    await session.flush()
    ev = await callers.caller_evidence(session, rid, question, {"UserStore"}, [])
    assert ev.rows == []
    assert not callers.is_impact_question(question, {"UserStore"})


@pytest.mark.asyncio
async def test_unresolvable_target_yields_nothing(session, populated_db):
    rid = populated_db
    ev = await callers.caller_evidence(
        session, rid, "Which file calls missingThing?", {"missingThing"}, []
    )
    assert ev.rows == []
    # A weak verb without a resolvable named target does not fall back to retrieval.
    ev = await callers.caller_evidence(
        session, rid, "Which module uses missingThing?", {"missingThing"},
        [{"target_path": "a.py", "symbols": [{"name": "x", "kind": "function", "_relevance": 9}]}],
    )
    assert ev.rows == []


# ---------------------------------------------------------------------------
# Projection
# ---------------------------------------------------------------------------


def _degraded_raw(**extra) -> dict:
    return {
        "answer": "No synthesized prose (no-llm-provider).",
        "citations": ["src/a.ts"],
        "confidence": "medium",
        "retrieval_quality": "strong",
        "degraded": "no-llm-provider",
        "retrieval": [{"target_path": "src/a.ts", "score": 3.0}],
        "best_guesses": [{"file": "src/a.ts", "why_relevant": "defines it"}],
        "note": "n",
        "_meta": {},
        **extra,
    }


def test_keyless_answer_leads_with_the_graph_callers():
    rows = [
        {"caller": "src/b.ts::run", "file": "src/b.ts", "line": 4, "target": "src/a.ts::go",
         "edge_type": "calls"},
    ]
    raw = callers.attach_graph_callers(_degraded_raw(), callers.CallerEvidence(rows, named=True))
    out = project_answer_payload(raw, question="Who calls go?")
    assert out["answer"].startswith("From the call graph: run (src/b.ts:4) calls go.")
    assert out["graph_callers"] == rows
    assert "_graph_callers_answer" not in out


def test_test_caller_count_comes_from_every_row_not_the_served_cut():
    rows = [
        {"caller": "src/b.ts::run", "file": "src/b.ts", "line": 4, "target": "src/a.ts::go",
         "edge_type": "calls"},
    ] + [
        {"caller": f"t/t{i}.ts::case", "file": f"t/t{i}.test.ts", "line": 1,
         "target": "src/a.ts::go", "edge_type": "calls", "test": True}
        for i in range(12)
    ]
    raw = callers.attach_graph_callers(_degraded_raw(), callers.CallerEvidence(rows, named=True))
    out = project_answer_payload(raw, question="Who calls go?")
    assert len(out["graph_callers"]) == 8
    assert out["graph_callers_total"] == 13
    assert "12 test callers." in out["answer"]


def test_projection_unchanged_without_graph_callers():
    raw = _degraded_raw()
    assert "From the call graph" not in project_answer_payload(raw, question="x")["answer"]


# ---------------------------------------------------------------------------
# get_answer end to end
# ---------------------------------------------------------------------------


async def _seed_auth_graph(factory, rid: str) -> None:
    async with factory() as s:
        s.add_all(
            [
                _sym(rid, "src/auth/tokens.ts::verifyToken", lines=(12, 40)),
                _sym(rid, "src/api/login.ts::handleLogin", lines=(20, 60)),
                _sym(rid, "src/auth/tokens.test.ts::__module__", lines=(0, 90), kind="module"),
                _edge(rid, "src/api/login.ts::handleLogin", "src/auth/tokens.ts::verifyToken"),
                _edge(rid, "src/auth/tokens.test.ts::__module__", "src/auth/tokens.ts::verifyToken"),
            ]
        )
        await s.commit()


def _patch_retrieval(monkeypatch, answer_mod) -> None:
    async def _fake_retrieve(question, ctx):
        return [
            {"page_id": "file_page:src/auth/tokens.ts", "score": 3.0, "_sources": {"fts"}},
            {"page_id": "file_page:src/auth/session.ts", "score": 1.0, "_sources": {"fts"}},
        ]

    async def _fake_hydrate(hits, ctx, *, scope=None):
        for h in hits:
            h["target_path"] = h["page_id"].removeprefix("file_page:")
            h.update(title=h["target_path"], summary="Token helpers.", snippet="",
                     page_type="file_page")
        return hits

    monkeypatch.setattr(answer_mod, "_hybrid_retrieve", _fake_retrieve)
    monkeypatch.setattr(answer_mod, "_hydrate_hits", _fake_hydrate)
    monkeypatch.setenv("REPOWISE_ANSWER_DISABLE_CACHE", "1")


def _comparable(result: dict) -> str:
    return json.dumps({k: v for k, v in result.items() if k != "_meta"}, sort_keys=True)


@pytest.mark.asyncio
async def test_keyless_caller_question_names_the_callers(setup_mcp, factory, monkeypatch):
    import repowise.server.mcp_server.tool_answer.answer as answer_mod
    from repowise.server.mcp_server import get_answer

    await _seed_auth_graph(factory, setup_mcp)
    _patch_retrieval(monkeypatch, answer_mod)
    monkeypatch.setattr(answer_mod, "_resolve_provider_for_answer", lambda _p: None)

    result = await get_answer("Which non-test files call verifyToken?")
    assert result["answer"].startswith(
        "From the call graph: handleLogin (src/api/login.ts:20) calls verifyToken; "
        "1 test caller."
    )
    assert [r["file"] for r in result["graph_callers"]] == [
        "src/api/login.ts",
        "src/auth/tokens.test.ts",
    ]
    assert result["confidence"] == "medium"


@pytest.mark.asyncio
async def test_keyed_caller_question_hands_the_callers_to_synthesis(
    setup_mcp, factory, monkeypatch
):
    import repowise.server.mcp_server.tool_answer.answer as answer_mod
    from repowise.server.mcp_server import get_answer

    await _seed_auth_graph(factory, setup_mcp)
    _patch_retrieval(monkeypatch, answer_mod)
    prompts: list[str] = []

    class _Provider:
        provider_name = "mock"
        model_name = "mock-1"

        async def generate(self, **kwargs):
            prompts.append(json.dumps(kwargs, default=str))
            return SimpleNamespace(content="handleLogin calls it (src/api/login.ts).")

    monkeypatch.setattr(answer_mod, "_resolve_provider_for_answer", lambda _p: _Provider())

    result = await get_answer("Which non-test files call verifyToken?")
    assert prompts and "Callers from the call graph:" in prompts[0]
    assert "handleLogin (src/api/login.ts:20) calls verifyToken" in prompts[0]
    assert result["answer"] == "handleLogin calls it (src/api/login.ts)."
    assert result["graph_callers"][0]["file"] == "src/api/login.ts"


@pytest.mark.parametrize(
    "question",
    [
        "How does verifyToken check the signature?",
        # A caller question whose named target the graph does not hold.
        "Which files call refreshSessionCookie?",
    ],
)
@pytest.mark.asyncio
async def test_other_answers_are_byte_identical(setup_mcp, factory, monkeypatch, question):
    import repowise.server.mcp_server.tool_answer.answer as answer_mod
    from repowise.server.mcp_server import get_answer

    await _seed_auth_graph(factory, setup_mcp)
    _patch_retrieval(monkeypatch, answer_mod)
    monkeypatch.setattr(answer_mod, "_resolve_provider_for_answer", lambda _p: None)

    with_feature = await get_answer(question)
    monkeypatch.setattr(answer_mod, "may_ask_for_callers", lambda *_a: False)
    without = await get_answer(question)
    assert "graph_callers" not in with_feature
    assert _comparable(with_feature) == _comparable(without)


@pytest.mark.asyncio
async def test_a_guessed_caller_is_marked_in_its_row_and_its_sentence(session, populated_db):
    rid = populated_db
    session.add_all(
        [
            _sym(rid, "src/store.ts::flushAll"),
            _sym(rid, "src/view.ts::save"),
            _sym(rid, "src/job.ts::run"),
            _edge(rid, "src/view.ts::save", "src/store.ts::flushAll", origin="import_scoped"),
            _edge(rid, "src/job.ts::run", "src/store.ts::flushAll", confidence=0.75,
                  origin="receiver_typed_global"),
        ]
    )
    await session.flush()

    rows = (await callers.caller_evidence(session, rid, "Who calls flushAll?", {"flushAll"}, [])).rows
    assert {r["file"]: r.get("guess") for r in rows} == {"src/view.ts": None, "src/job.ts": True}
    said = callers.caller_sentence(rows)
    assert said.count(GUESS_PHRASE) == 1
    assert f"run (src/job.ts:10) calls flushAll ({GUESS_PHRASE})" in said
    # The synthesis prompt reads the same words.
    assert "\n".join(callers.caller_lines(rows)).count(GUESS_PHRASE) == 1


@pytest.fixture
def unresolved_repo(tmp_path):
    """A git repository whose untyped callers of ``Store.flush_rows`` have no edge."""
    files = {
        "pkg/store.py": "class Store:\n    def flush_rows(self):\n        pass\n",
        "pkg/typed.py": "def sync(store):\n    store.flush_rows()\n",
        "pkg/untyped.py": "from pkg.typed import sync\n\n\ndef run(app):\n    app.db().flush_rows()\n",
        "pkg/own.py": "class Other:\n    def flush_rows(self):\n        self.x.flush_rows()\n",
        "pkg/elsewhere.py": "def go(other):\n    other.flush_rows()\n",
        "pkg/words.py": "ready = 1  # db.flush_rows()\nNAME = 'db.flush_rows()'\ndef flush_rows(): ...\n",
        "pkg/store.go": "type Store interface {\n\tflush_rows() error\n}\n",
        "src/store.cpp": "void Store::flush_rows() {}\n",
        "web/run.ts": "export const run = (flush_rows) => [...flush_rows()]\n",
        "deploy.yaml": "run: app.flush_rows()\n",
        "tests/test_store.py": "def test_it(store):\n    store.flush_rows()\n",
        "docs/store.md": "Call `store.flush_rows()`.\n",
    }
    for path, text in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


async def _unresolved_reply(session, rid, root, question="Who calls flush_rows?", tests=0) -> dict:
    target, other = "pkg/store.py::Store.flush_rows", "pkg/own.py::Other.flush_rows"
    session.add_all(
        [
            _sym(rid, target, lines=(2, 3), kind="method", language="python"),
            # A kind the question cannot mean, so the target stays the only one.
            _sym(rid, other, lines=(2, 3), kind="variable", language="python"),
            _sym(rid, "pkg/typed.py::sync", lines=(1, 2), language="python"),
            _edge(rid, "pkg/typed.py::sync", target),
            _edge(rid, "pkg/elsewhere.py::go", other),
            *(_edge(rid, f"tests/test_store.py::test_{i}", target) for i in range(tests)),
        ]
    )
    await session.flush()
    ev = await callers.caller_evidence(session, rid, question, {"flush_rows"}, [], repo_root=root)
    return callers.attach_graph_callers({}, ev)


@pytest.mark.asyncio
async def test_calls_the_graph_could_not_resolve_are_counted_never_listed(
    session, populated_db, unresolved_repo
):
    """Only ``pkg/untyped.py`` counts: importing a caller does not make its own call resolved."""
    reply = await _unresolved_reply(session, populated_db, unresolved_repo)
    assert reply["_graph_callers_answer"].startswith("From the call graph: sync (pkg/typed.py:")
    assert reply["_graph_callers_answer"].endswith(
        " 1 more production file calls this name, unresolved by the graph: "
        'search_codebase("flush_rows").'
    )
    assert "pkg/untyped.py" not in {
        r["file"] for r in reply["graph_callers"] if r["edge_type"] == "calls"
    }


@pytest.mark.asyncio
async def test_unresolved_calls_take_the_place_of_test_rows(session, populated_db, unresolved_repo):
    reply = await _unresolved_reply(session, populated_db, unresolved_repo, tests=5)
    assert "5 test callers" in reply["_graph_callers_answer"]
    assert sum(bool(r.get("test")) for r in reply["graph_callers"]) == 2
    assert reply["graph_callers_omitted"] == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("gone", ["pkg/untyped.py", ".git"])
async def test_nothing_unresolved_changes_nothing(session, populated_db, unresolved_repo, gone):
    """No such call, or no git to list the files with: the reply is the graph's alone."""
    path = unresolved_repo / gone
    path.rename(unresolved_repo.parent / f"{unresolved_repo.name}-gone")
    reply = await _unresolved_reply(session, populated_db, unresolved_repo, tests=5)
    assert "unresolved" not in reply["_graph_callers_answer"]
    assert "graph_callers_omitted" not in reply


@pytest.mark.asyncio
async def test_a_failed_graph_query_leaves_no_unread_error(
    session, populated_db, unresolved_repo, monkeypatch, caplog
):
    """Both the search beside the queries and a query fail: the query's error comes out,
    the search's is a debug line that does not claim to be the cause."""
    caplog.set_level("DEBUG", logger="repowise.mcp.answer")

    def broken_search(*_args, **_kwargs):
        raise MemoryError

    async def broken_query(*_args, **_kwargs):
        await asyncio.sleep(0.2)
        raise RuntimeError("no graph")

    monkeypatch.setattr(callers, "_files_holding", broken_search)
    monkeypatch.setattr(callers, "_construction_edges", broken_query)
    unread: list[dict] = []
    asyncio.get_running_loop().set_exception_handler(lambda _loop, context: unread.append(context))
    with pytest.raises(RuntimeError, match="no graph"):
        await _unresolved_reply(session, populated_db, unresolved_repo)
    gc.collect()
    await asyncio.sleep(0)
    assert unread == []
    (line,) = [r for r in caplog.records if "file search beside" in r.message]
    assert line.levelname == "DEBUG" and line.exc_info[0] is MemoryError
    assert "has another cause" in line.message


@pytest.mark.asyncio
async def test_an_import_question_gets_no_count_of_calls(session, populated_db, unresolved_repo):
    reply = await _unresolved_reply(
        session, populated_db, unresolved_repo, "Which files import flush_rows?"
    )
    assert "unresolved" not in reply.get("_graph_callers_answer", "")
