"""Production error groups on get_answer, get_context and get_health, read
through ``crud.error_groups``: present with an error run, byte-identical without."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from repowise.core.persistence.crud import error_groups
from repowise.core.persistence.models import EvidenceErrorGroup, EvidenceRun, SymbolHotness
from repowise.server.mcp_server.tool_answer.errors import pick_groups, wants_errors
from repowise.server.mcp_server.tool_context.errors import errors_line

FILE = "src/auth/service.py"
LOGIN = f"{FILE}::login"
SERVICE = f"{FILE}::AuthService"
MODELS = "src/db/models.py"
SHA = "c" * 40


def _run(run_id: str, workload: str = "sentry:sentry.io/acme/api", **kw) -> EvidenceRun:
    base = {
        "id": run_id,
        "run_key": run_id,
        "kind": "error_event",
        "format": "repowise-evidence-v1",
        "source": "cli",
        "workload_name": workload,
        "workload_class": "production",
        "environment": "production",
        "unit": "count",
        "window_start": datetime(2026, 12, 5, tzinfo=UTC),
        "window_end": datetime(2026, 12, 6, tzinfo=UTC),
        "measured_at": datetime(2026, 12, 6, tzinfo=UTC),
        "ingested_at": datetime(2026, 12, 6, 1, tzinfo=UTC),
    }
    base.update(kw)
    return EvidenceRun(**base)


def _group(run_id: str, key: str, **kw) -> EvidenceErrorGroup:
    base = {
        "run_id": run_id,
        "group_key": key,
        "fingerprint": "f" * 64,
        "exc_type": "KeyError",
        "handled": False,
        "count": 812,
        "users": 97,
        "first_seen": datetime(2026, 12, 5, 1, tzinfo=UTC),
        "seen_scope": "window",
        "sample_commit": SHA,
        "method": "GET",
        "route": "/api/users/{id}",
        "handler_symbol_id": SERVICE,
        "raised_symbol_id": LOGIN,
        "raised_line": 23,
        "raised_reason": None,
        "frames_json": json.dumps(
            [
                {"symbol_id": LOGIN, "reason": None, "depth": 0, "chain": 0},
                {"symbol_id": SERVICE, "reason": None, "depth": 1, "chain": 0},
            ]
        ),
    }
    base.update(kw)
    return EvidenceErrorGroup(**base)


async def _seed(session, repo_id: str, runs, groups) -> None:
    for run in runs:
        run.repository_id = repo_id
        session.add(run)
    await session.flush()
    for group in groups:
        group.repository_id = repo_id
        session.add(group)
    await session.commit()


async def _seed_api(session, repo_id: str) -> None:
    """One workload: a placed KeyError, a ValueError with fewer users, and a
    TimeoutError whose sample release was unknown."""
    await _seed(
        session,
        repo_id,
        [_run("e1")],
        [
            _group("e1", "g1"),
            _group(
                "e1",
                "g2",
                exc_type="ValueError",
                count=3,
                users=2,
                method=None,
                route=None,
                handler_symbol_id=None,
            ),
            _group(
                "e1",
                "g3",
                exc_type="TimeoutError",
                count=40,
                users=None,
                raised_symbol_id=None,
                raised_line=None,
                raised_reason="release_unknown",
                sample_commit=None,
                handler_symbol_id=None,
                route="/health",
                frames_json="[]",
            ),
        ],
    )


def _wire(response: dict) -> str:
    response = json.loads(json.dumps(response, default=str))
    response.get("_meta", {}).pop("timing_ms", None)
    return json.dumps(response)


# -- the intent rule ----------------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "why does GET /api/users/{id} 500",
        "What does parse_invoice throw?",
        "what fails in prod",
        "Which production errors come from sync_inventory?",
        "Why is checkout crashing for real users?",
        "why does POST /api/orders return 500 in production?",
        "Why are we seeing NullPointerException in CustomerService.loadProfile in prod?",
        "What runtime failures are associated with resolveAccount?",
        "any new crashes since yesterday's deploy?",
        "What went wrong in production on GET /api/tags?",
        "what broke for real users after the release?",
        "Where have we seen SIGFPE in production?",
        "GET /api/orders went wrong, why?",
    ],
)
def test_error_questions_route(question):
    assert wants_errors(question)


@pytest.mark.parametrize(
    "question",
    [
        "How is error handling implemented in the checkout service?",
        "Where is Sentry configured for the Python app?",
        "Why does test_create_order fail when I run it locally?",
        "Why is the integration test for POST /api/orders failing?",
        "Why does the deployment pipeline fail before reaching production?",
        "How do we configure production logging levels?",
        "How does the HTTP client retry 5xx responses?",
        "Does calculate_shipping raise ValueError for a negative weight according to the code?",
        "why is GET /api/v1/products slow",
        "How do transactions roll back on error?",
        "Why does the parser fail in the latest release?",
        "how does the auth service check a token",
        "Which breaking changes reached production in the last release?",
        "How does the worker handle sigterm on shutdown?",
        "Where are the breaking API changes documented for production?",
        "How does GET /default handle page breaks?",
        "How do we render a broken image on live traffic?",
        "",
    ],
)
def test_other_questions_do_not_route(question):
    assert not wants_errors(question)


def _g(**kw) -> dict:
    base = {
        "run_id": "e1",
        "group_key": "g",
        "type": "KeyError",
        "count": 5,
        "users": 1,
        "method": "GET",
        "route": "/api/users/{id}",
        "handler": SERVICE,
        "raised_in": LOGIN,
        "raised_reason": None,
    }
    base.update(kw)
    return base


def test_every_named_subject_must_match_and_none_stands_in():
    login = _g(group_key="a")
    other = _g(
        group_key="b", type="ValueError", raised_in=f"{MODELS}::save", handler=None, route=None
    )
    groups = [login, other]
    assert pick_groups("what fails in prod", groups) == groups
    assert pick_groups("why does GET /api/users/42 500 in prod", groups) == [login]
    assert pick_groups("why does GET /api/orders 500", groups) == []
    assert pick_groups("what does login throw?", groups) == [login]
    assert pick_groups("what does refresh_token throw?", groups) == []
    assert pick_groups("why is ValueError raised in prod", groups) == [other]
    assert pick_groups("why is OSError raised in prod", groups) == []
    assert pick_groups(f"what fails in {MODELS} in prod", groups) == [other]
    # A bare file name is a file subject, matched by name: one no group was
    # raised in (``Next.js`` names a framework here) answers nothing rather
    # than every group.
    assert pick_groups("what fails in prod in models.py", groups) == [other]
    assert pick_groups("what fails in prod since the Next.js upgrade", groups) == []


# -- the reader -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_reader_keeps_each_workloads_newest_run_and_caps_per_run(session, populated_db):
    assert await error_groups(session, populated_db) is None
    await _seed(
        session,
        populated_db,
        [
            _run(
                "old",
                ingested_at=datetime(2026, 12, 1, tzinfo=UTC),
                measured_at=datetime(2026, 12, 1, tzinfo=UTC),
            ),
            _run("new"),
            _run("web", workload="otel:web"),
        ],
        [
            _group("old", "x"),
            _group("new", "a", users=5),
            _group("new", "b", users=None, count=9000),
            _group("new", "c", users=50),
            _group("web", "w", raised_symbol_id=f"{MODELS}::User", handler_symbol_id=None),
        ],
    )
    found = await error_groups(session, populated_db, limit=2)
    assert {r["run_id"] for r in found["runs"]} == {"web", "new"}
    assert "old" not in {g["run_id"] for g in found["groups"]}
    # Most users first, unknown users last, cut per run.
    assert [g["group_key"] for g in found["groups"] if g["run_id"] == "new"] == ["c", "a"]
    new = next(r for r in found["runs"] if r["run_id"] == "new")
    assert (new["groups"], new["placed"], new["unplaced"]) == (3, 3, {})
    c = next(g for g in found["groups"] if g["group_key"] == "c")
    assert (c["raised_in"], c["handler"], c["on_stack"]) == (LOGIN, SERVICE, [SERVICE])

    by_symbol = await error_groups(session, populated_db, symbols={SERVICE})
    assert {g["group_key"] for g in by_symbol["groups"]} == {"a", "b", "c"}
    by_file = await error_groups(session, populated_db, files={MODELS})
    assert [g["group_key"] for g in by_file["groups"]] == ["w"]
    # An underscore in a path is literal, never a one-character wildcard.
    assert (await error_groups(session, populated_db, files={"src/db/models_py"}))["groups"] == []
    assert (await error_groups(session, populated_db, files=set()))["groups"] == []


# -- get_answer -----------------------------------------------------------------


async def _ask(question: str, **kw) -> dict:
    from repowise.server.mcp_server import get_answer

    result = await get_answer(question=question, **kw)
    result.get("_meta", {}).pop("timing_ms", None)
    return result


@pytest.mark.asyncio
async def test_an_error_question_leads_with_the_groups(setup_mcp, session, monkeypatch):
    monkeypatch.setenv("REPOWISE_ANSWER_DISABLE_CACHE", "1")
    await _seed_api(session, setup_mcp)
    reply = await _ask("what fails in production?")
    block = reply["errors"]
    assert [g["type"] for g in block["groups"]] == ["KeyError", "ValueError", "TimeoutError"]
    first = block["groups"][0]
    assert first == {
        "type": "KeyError",
        "events": 812,
        "users": 97,
        "unhandled": True,
        "raised_in": LOGIN,
        "line": 23,
        "route": "GET /api/users/{id}",
        "handler": SERVICE,
        "release": SHA[:12],
        "on_stack": [SERVICE],
    } | ({"tests": first["tests"], "tests_basis": first["tests_basis"]} if "tests" in first else {})
    assert block["groups"][2]["raised_in"] is None
    assert block["groups"][2]["reason"] == "release_unknown"
    assert "release" in block["note"]
    assert block["runs"] == [
        {
            "workload": "sentry:sentry.io/acme/api",
            "environment": "production",
            "window": "2026-12-05 to 2026-12-06",
            "groups": 3,
            "placed": 2,
            "unplaced": {"release_unknown": 1},
        }
    ]
    assert block["more"] == 'get_health(include=["errors"])'
    assert reply["answer"].startswith(
        "Stored production errors over 2026-12-05 to 2026-12-06: `KeyError` raised in "
        f"`{LOGIN}` (812 events, 97 users) on `GET /api/users/{{id}}`;"
    )
    keys = list(reply)
    assert keys.index("errors") == keys.index("answer") + 1

    route = await _ask("why does GET /api/users/7 500?")
    assert [g["type"] for g in route["errors"]["groups"]] == ["KeyError"]
    # A route no group is on: nothing, not the other groups.
    assert "errors" not in await _ask("why does GET /api/orders 500?")


@pytest.mark.asyncio
async def test_answers_without_error_runs_or_intent_are_byte_identical(
    setup_mcp, session, monkeypatch
):
    from repowise.server.mcp_server.tool_answer import errors as errors_mod

    monkeypatch.setenv("REPOWISE_ANSWER_DISABLE_CACHE", "1")
    error_q, other_q = "what fails in production?", "how does the auth service check a token"
    before = {q: _wire(await _ask(q)) for q in (error_q, other_q)}
    assert "errors" not in json.loads(before[error_q])

    await _seed_api(session, setup_mcp)
    assert _wire(await _ask(other_q)) == before[other_q]
    assert "errors" in await _ask(error_q)

    # With error runs stored, removing the feature changes only the errors reply.
    monkeypatch.setattr(errors_mod, "_read_block", lambda *a, **k: _none())
    assert _wire(await _ask(error_q)) == before[error_q]


async def _none():
    return None


# -- get_context ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_cards_carry_an_errors_line_only_where_a_group_is(setup_mcp, session):
    from repowise.server.mcp_server import get_context

    targets = [FILE, LOGIN, MODELS]
    before = _wire(await get_context(targets))
    assert "errors" not in before

    await _seed_api(session, setup_mcp)
    cards = (await get_context(targets))["targets"]
    assert cards[LOGIN]["errors"] == (
        "raised here: KeyError (812 events, 97 users); ValueError (3 events, 2 users); "
        'production "sentry:sentry.io/acme/api" over 2026-12-05 to 2026-12-06; '
        'include=["errors"] lists them'
    )
    assert cards[FILE]["errors"].startswith(
        "raised in this file: KeyError in login (812 events, 97 users); "
        "ValueError in login (3 events, 2 users); production"
    )
    assert "errors" not in cards[MODELS]
    assert "error_groups" not in cards[LOGIN]

    listed = (await get_context([LOGIN], include=["errors"]))["targets"][LOGIN]
    assert [g["type"] for g in listed["error_groups"]] == ["KeyError", "ValueError"]
    assert not listed["errors"].endswith("lists them")


@pytest.mark.asyncio
async def test_a_handler_card_names_its_route_and_a_measured_function_keeps_both_lines(
    setup_mcp, session
):
    from repowise.server.mcp_server import get_context

    await _seed_api(session, setup_mcp)
    session.add(
        SymbolHotness(
            repository_id=setup_mcp,
            symbol_id=LOGIN,
            run_id="r1",
            tier="ranked",
            rank=1,
            samples=10,
            self_share=0.5,
            workload_name="cli",
            workload_class="entry_point",
            ordering_only=False,
            freshness="current",
            measured_at=datetime(2026, 12, 6, tzinfo=UTC),
        )
    )
    await session.commit()
    cards = (await get_context([LOGIN, SERVICE]))["targets"]
    assert "measured" in cards[LOGIN] and "errors" in cards[LOGIN]
    assert cards[SERVICE]["errors"].startswith(
        "handles GET /api/users/{id}: KeyError in login (812 events, 97 users); production"
    )


def test_errors_line_names_several_workloads_by_count():
    runs = {"e1": {}, "e2": {}}
    line = errors_line("symbol", LOGIN, [_g(), _g(run_id="e2", group_key="z")], runs, pointer=False)
    assert line == (
        "raised here: KeyError (5 events, 1 user); KeyError (5 events, 1 user); "
        "across 2 error workloads"
    )


# -- get_health -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_health_lists_groups_only_when_asked(setup_mcp, session, monkeypatch):
    from repowise.server.mcp_server import get_health

    bare = _wire(await get_health())
    assert (await get_health(include=["errors"]))["errors"] == {"status": "no_error_runs"}
    await _seed_api(session, setup_mcp)
    assert _wire(await get_health()) == bare

    block = (await get_health(include=["errors"]))["errors"]
    assert [g["type"] for g in block["groups"]] == ["KeyError", "ValueError", "TimeoutError"]
    assert block["groups_total"] == 3
    assert block["runs"][0]["placed"] == 2
    one = (await get_health(include=["errors"], limit=1))["errors"]
    assert len(one["groups"]) == 1 and one["groups_total"] == 3 and one["next_cursor"] == 1
    page = (await get_health(include=["errors"], limit=1, cursor=2))["errors"]
    assert [g["type"] for g in page["groups"]] == ["TimeoutError"] and "next_cursor" not in page

    scoped = (await get_health(targets=[MODELS], include=["errors"]))["errors"]
    assert scoped["groups"] == [] and scoped["groups_total"] == 0

    seen = []

    async def fake_suspects(session, repo_id, repo_path, symptom, **kw):
        seen.append(symptom)
        return {"suspects": [], "note": "ranked on files"}

    import repowise.core.suspects.index as suspects_index

    monkeypatch.setattr(suspects_index, "find_suspects", fake_suspects)
    with_suspects = (await get_health(include=["errors", "suspects"], limit=1))["errors"]
    found = with_suspects["groups"][0]["suspects"]
    assert (found["suspects"], found["note"]) == ([], "ranked on files")
    (symptom,) = seen
    assert symptom.files == (FILE,) and symptom.text == "KeyError"
    assert symptom.at == datetime(2026, 12, 5, 1, tzinfo=UTC)


def _declare(monkeypatch, *pairs: tuple[str, str]) -> None:
    """The production code declares each ``(tracker, manifest)`` in *pairs*."""
    import repowise.core.evidence.runtime_setup as runtime_setup

    async def declared(session, repo_id):
        return tuple(pairs)

    monkeypatch.setattr(runtime_setup, "error_reporters", declared)


def _rows(monkeypatch, state: str, next_command: str | None, entry_id: str = "sentry") -> list:
    """The catalog reads *entry_id*'s row in *state*; returns ``(root, environ)`` per call."""
    import repowise.core.plugins.catalog as catalog

    calls: list = []

    def rows(root, *, signals, environ=None, errors_stored=False):
        calls.append((root, environ))
        return [catalog.CatalogRow(catalog.entry(entry_id), state, next_command=next_command)]

    monkeypatch.setattr(catalog, "catalog_rows", rows)
    return calls


_PLAN = "repowise evidence setup --format json"


@pytest.mark.asyncio
async def test_the_empty_state_names_the_plugin_and_its_first_step(
    setup_mcp, monkeypatch, tmp_path
):
    from repowise.core.plugins.catalog import entry
    from repowise.server.mcp_server import get_health

    # Sentry wins over OpenTelemetry: its plugin syncs every window.
    _declare(monkeypatch, ("opentelemetry", "svc/go.mod"), ("sentry", "api/pyproject.toml"))
    calls = _rows(monkeypatch, "not_installed", "uv tool install repowise --with repowise-sentry")
    block = (await get_health(include=["errors"]))["errors"]
    assert block == {
        "status": "no_error_runs",
        "connect": {
            "plugin": "sentry",
            "unlocks": entry("sentry").unlocks,
            "command": "uv tool install repowise --with repowise-sentry",
        },
    }
    assert [root for root, _ in calls] == [tmp_path]


@pytest.mark.asyncio
async def test_an_opentelemetry_tracker_names_its_own_step(setup_mcp, monkeypatch):
    from repowise.core.plugins.catalog import entry
    from repowise.server.mcp_server import get_health

    _declare(monkeypatch, ("opentelemetry", "svc/go.mod"))
    _rows(monkeypatch, "not_synced", entry("opentelemetry").verify, entry_id="opentelemetry")
    block = (await get_health(include=["errors"]))["errors"]
    assert block["connect"] == {
        "plugin": "opentelemetry",
        "unlocks": entry("opentelemetry").unlocks,
        "command": "repowise evidence add traces.json",
    }


@pytest.mark.asyncio
async def test_settings_resolve_from_the_served_checkouts_own_env(setup_mcp, monkeypatch, tmp_path):
    from repowise.server.mcp_server import get_health

    (tmp_path / ".repowise").mkdir(exist_ok=True)
    (tmp_path / ".repowise" / ".env").write_text(
        "REPOWISE_PLUGIN_SENTRY_TOKEN=from-this-checkout\n", encoding="utf-8"
    )
    monkeypatch.delenv("REPOWISE_PLUGIN_SENTRY_TOKEN", raising=False)
    _declare(monkeypatch, ("sentry", "api/pyproject.toml"))
    from repowise.core import repo_env

    seen: list = []
    real = repo_env.repo_environ

    def spy(root):
        seen.append(real(root))
        return seen[-1]

    # The catalog resolves plugin settings through the one repo env reader.
    monkeypatch.setattr(repo_env, "repo_environ", spy)
    await get_health(include=["errors"])
    assert seen and seen[-1]["REPOWISE_PLUGIN_SENTRY_TOKEN"] == "from-this-checkout"


@pytest.mark.asyncio
async def test_a_synced_tracker_falls_back_to_the_evidence_plan(setup_mcp, monkeypatch):
    from repowise.server.mcp_server import get_health

    _declare(monkeypatch, ("sentry", "api/pyproject.toml"))
    _rows(monkeypatch, "synced", None)
    block = (await get_health(include=["errors"]))["errors"]
    assert block["connect"] == {"plugin": "sentry", "command": _PLAN}


@pytest.mark.asyncio
async def test_a_failed_catalog_read_falls_back_to_the_evidence_plan(setup_mcp, monkeypatch):
    import repowise.core.plugins.catalog as catalog
    from repowise.core.repo_config import RepoConfigError
    from repowise.server.mcp_server import get_health

    def unreadable(root, **kw):
        raise RepoConfigError("config.yaml is not valid YAML")

    _declare(monkeypatch, ("sentry", "api/pyproject.toml"))
    monkeypatch.setattr(catalog, "catalog_rows", unreadable)
    block = (await get_health(include=["errors"]))["errors"]
    assert block["connect"] == {"plugin": "sentry", "command": _PLAN}


@pytest.mark.asyncio
async def test_no_declared_tracker_keeps_the_bare_empty_state(setup_mcp, monkeypatch):
    from repowise.server.mcp_server import get_health

    _declare(monkeypatch)
    calls = _rows(monkeypatch, "not_installed", "never read")
    assert (await get_health(include=["errors"]))["errors"] == {"status": "no_error_runs"}
    assert calls == []


@pytest.mark.asyncio
async def test_a_failed_tracker_read_keeps_the_empty_state(setup_mcp, monkeypatch):
    import repowise.core.evidence.runtime_setup as runtime_setup
    from repowise.server.mcp_server import get_health

    async def broken(session, repo_id):
        raise RuntimeError("no such column: code_origin")

    monkeypatch.setattr(runtime_setup, "error_reporters", broken)
    assert (await get_health(include=["errors"]))["errors"] == {"status": "no_error_runs"}


def test_a_file_line_says_raised_only_of_groups_raised_in_it():
    elsewhere = _g(group_key="h", raised_in=f"{MODELS}::save", type="OSError")
    line = errors_line("file", FILE, [_g(), elsewhere], {"e1": _RUN}, pointer=False)
    assert line.startswith(
        "raised in this file: KeyError in login (5 events, 1 user); "
        "handles GET /api/users/{id}: OSError in save (5 events, 1 user); production"
    )
    no_route = _g(group_key="n", raised_in=None, route=None, method=None)
    assert errors_line("symbol", SERVICE, [no_route], {"e1": _RUN}, pointer=False).startswith(
        "handles its route: KeyError (function not placed)"
    )


_RUN = {"workload": "w", "environment": "production", "window": {}}


@pytest.mark.asyncio
async def test_a_failed_error_read_leaves_get_health_whole(setup_mcp, session, monkeypatch):
    from repowise.core.persistence import crud
    from repowise.server.mcp_server import get_health

    await _seed_api(session, setup_mcp)

    async def boom(*a, **k):
        raise RuntimeError("store older than the table")

    monkeypatch.setattr(crud, "function_row_tests", boom)
    result = await get_health(include=["errors"])
    assert "errors" not in result and "_meta" in result


@pytest.mark.parametrize(
    ("question", "kept"),
    [
        ("Why does get /api/users/42 return 500 in production?", 1),
        ("What fails in production for /api/orders?", 0),
        ("What does `login` throw?", 1),
        ("What does `refresh` throw in production?", 0),
        ("What does OtherService.login throw in prod?", 0),
        ("What does service.login throw in prod?", 1),
    ],
)
def test_subjects_in_any_case_or_quoted_match_whole(question, kept):
    assert wants_errors(question)
    assert len(pick_groups(question, [_g()])) == kept


@pytest.mark.parametrize(
    "question",
    [
        "How does GET /api/users/42 handle errors?",
        "What errors can GET /api/users/42 return according to the code?",
        "Why does GET /api/users/42 return 500 in staging but work in production?",
    ],
)
def test_route_questions_about_code_or_staging_do_not_route(question):
    assert not wants_errors(question)


def test_a_path_subject_matches_where_the_error_was_raised_not_its_handler():
    # Raised in models.py, surfaced through a handler in service.py.
    through = _g(raised_in=f"{MODELS}::save", handler=SERVICE)
    assert pick_groups(f"which functions in {FILE} failed in prod", [through]) == []
    assert pick_groups(f"which functions in {MODELS} failed in prod", [through]) == [through]
    # A named function still matches by its handler: the error propagated out of it.
    assert pick_groups("what does AuthService throw in prod", [through]) == [through]


@pytest.mark.parametrize(
    ("question", "kept"),
    [
        ("What production failures occurred in the auth package?", ["a"]),
        ("What failed in prod in the `src.db` module?", ["b"]),
        ("What failed in production in the payments package?", []),
        ("What failed in prod under src/auth/?", ["a"]),
        ("What failed in prod under `src/db`?", ["b"]),
        ("What failed in prod under src/billing/?", []),
        ("Which of our modules failed in production?", ["a", "b"]),
        ("What I/O errors and/or crashes happened in production?", ["a", "b"]),
        ("Which functions in `service.py` failed in production?", ["a"]),
        ("What failed in prod inside AuthService?", ["a"]),
        ("Which of the failing modules crashed in production?", ["a", "b"]),
        ("What failed in prod in the `src.auth` modules?", ["a"]),
        ("What failed in prod in src/?", ["a", "b"]),
        ("What failed in prod in ./src/db/?", ["b"]),
        ("What failed in prod in lib/?", []),
        ("What failed in prod under src/db?", ["b"]),
        ("What failed in prod under src/payments?", []),
    ],
)
def test_a_package_directory_or_file_named_is_a_subject(question, kept):
    login = _g(group_key="a", raised_in=f"{FILE}::AuthService::login")
    other = _g(group_key="b", type="ValueError", raised_in=f"{MODELS}::save", handler=None)
    assert wants_errors(question)
    assert [g["group_key"] for g in pick_groups(question, [login, other])] == kept


def test_a_stored_type_is_a_subject_whatever_its_shape():
    segv = _g(group_key="segv", type="SIGSEGV", raised_in="src/faults.cpp::crash_null")
    abrt = _g(group_key="abrt", type="SIGABRT", raised_in="src/faults.cpp::check_invariant")
    plain = _g(group_key="plain", type="runtime.plainError", raised_in="a/b.go::F")
    groups = [segv, abrt, plain]
    assert pick_groups("Which production crashes were recorded as SIGABRT?", groups) == [abrt]
    assert pick_groups("Where have we seen SIGFPE in production?", groups) == []
    assert pick_groups("where did plainError come from in prod", groups) == [plain]
    # A signal no group has is still a type: it never reads as unscoped.
    assert pick_groups("Did SIGBUS crash anything in prod?", groups) == []


def test_a_route_as_written_wins_over_another_converter_of_one_template():
    by_id = _g(group_key="id", route="/project/<int:project_id>")
    by_name = _g(group_key="name", route="/project/<project_name>")
    groups = [by_id, by_name]
    asked = "What failed in production on GET /project/<int:project_id>?"
    assert pick_groups(asked, groups) == [by_id]
    # Written another way, the template still takes both.
    assert pick_groups("What failed in production on GET /project/{id}?", groups) == groups


def test_a_file_stem_alone_is_no_function_and_prose_is_no_type():
    validate = _g(group_key="v", raised_in="a/login.py::validate", handler=None)
    lower = _g(group_key="p", type="panic", raised_in=f"{MODELS}::save", handler=None)
    # ``login`` names a function; one raised in ``login.py`` is not it.
    assert pick_groups("what does login throw in prod", [validate]) == []
    # A stored type in lower case is a word of the sentence too.
    assert pick_groups("any error that made us panic in production?", [validate, lower]) == [
        validate,
        lower,
    ]
    assert not wants_errors("what is the SIGNAL handling in production config?")


def test_routes_types_and_classes_are_not_read_across():
    by_name = _g(group_key="name", route="/project/<project_name>")
    by_id = _g(group_key="id", route="/project/<int:project_id>", type="Timeout")
    # Only the other converter is stored: it is not the asked route.
    assert pick_groups("Why does GET /project/<int:id> fail in production?", [by_name]) == []
    assert pick_groups("Why does GET /project/me fail in production?", [by_id]) == []
    assert pick_groups("Why does GET /project/42 fail in production?", [by_id]) == [by_id]
    # A route's word is the route's, not a type; a type written first is one.
    timeout_route = _g(group_key="t", route="/Timeout")
    assert pick_groups("Why does GET /Timeout return 500?", [timeout_route, by_id]) == [
        timeout_route
    ]
    assert pick_groups("Timeout in production: what failed?", [timeout_route, by_id]) == [by_id]
    # A lower-case name is a function, never the class it shares a name with.
    method = _g(group_key="m", raised_in="src/service.py::auth::fail", handler=None)
    function = _g(group_key="f", raised_in="src/worker.py::auth", handler=None)
    assert pick_groups("What does auth throw in prod?", [method, function]) == [function]
    sig = _g(group_key="s", type="SIGABRT")
    assert pick_groups("Where have we seen sigabrt crashes in production?", [sig, by_id]) == [sig]
