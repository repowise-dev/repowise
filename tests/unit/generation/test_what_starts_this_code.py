"""How It Works names what starts the code, by kind."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace

from repowise.core.entries.model import API, CLI, FUNCTION, JOB, PROGRAM, ROUTE, Entry, EntryList
from repowise.core.generation.flow_pages import FlowPlan
from repowise.core.generation.flow_trace import FlowStep
from repowise.core.generation.onboarding.slots import with_next_link
from repowise.core.generation.onboarding.starts import (
    STARTS_KEY,
    run_starts,
    start_groups,
    starts_section,
    stored_starts,
    with_starts,
)


def _listed(*entries: Entry, **more: int) -> EntryList:
    return EntryList(entries, Counter(e.kind for e in entries) + Counter(more))


def _route(name: str, program: str | None = None, file: str = "src/api.py") -> Entry:
    return Entry(f"{file}::{name}", ROUTE, name, program=program, file=file)


def _plan(entry: Entry, title: str) -> FlowPlan:
    step = FlowStep(entry.node, "handler", entry.file, 1, 2, 0, -1, 0)
    return FlowPlan(entry.node, title, [step], 5, 1.0, kind=entry.kind, public=entry.name)


def _holding(*files: str) -> SimpleNamespace:
    """A run that holds these files and no routes."""
    return SimpleNamespace(graph=lambda: dict.fromkeys(files))


def _section(listed: EntryList, *plans: FlowPlan) -> str:
    return starts_section(start_groups(listed, plans), "shop")


def test_every_method_of_a_route_links_its_walkthrough() -> None:
    get, post = _route("GET /orders"), _route("POST /orders")
    plan = replace(
        _plan(get, "Orders"), public="GET or POST /orders", names=(get.name, post.name)
    )
    (group,) = start_groups(_listed(get, post), [plan])
    assert [start.title for start in group.starts] == ["Orders", "Orders"]


def test_each_kind_found_is_a_group_in_a_fixed_order() -> None:
    section = _section(
        _listed(
            Entry("lib/__init__.py", API, "connect", file="lib/__init__.py"),
            _route("GET /orders"),
            Entry("src/main.py", PROGRAM, "orders", file="src/main.py"),
        )
    )
    assert section == (
        "## What starts this code\n"
        "\n### Programs (1)\n\n- `orders` in `src/main.py`"
        "\n\n### HTTP routes (1)\n\n- `GET /orders` in `src/api.py`"
        "\n\n### Public API (1)\n\n- `connect` in `lib/__init__.py`\n"
    )


def test_nothing_is_said_when_nothing_was_found() -> None:
    assert _section(EntryList()) == ""


def test_a_short_list_names_every_entry_and_links_the_walkthroughs() -> None:
    routes = [_route(f"GET /r{i}") for i in range(10)]
    plans = [
        _plan(routes[7], "How a request to GET /r7 is handled"),
        _plan(routes[9], "How orders are read"),
    ]
    assert _section(_listed(*routes), *plans).splitlines()[4:] == [
        *(f"- `GET /r{i}` in `src/api.py`" for i in range(7)),
        "- **How a request to GET /r7 is handled**",
        "- `GET /r8` in `src/api.py`",
        "- `GET /r9`: **How orders are read**",
    ]


def test_entries_that_read_the_same_are_one_row() -> None:
    twice = [Entry(f"src/api.py::h{i}", ROUTE, "GET /list", file="src/api.py") for i in "ab"]
    section = _section(_listed(*twice, _route("GET /list", file="src/admin.py")))
    assert section.splitlines()[2:] == [
        "### HTTP routes (3)",
        "",
        "- `GET /list` in `src/api.py` (2 times)",
        "- `GET /list` in `src/admin.py`",
    ]


def test_a_long_list_is_told_by_its_areas() -> None:
    routes = [
        *(_route(f"DELETE /api/v1/{area}/{{id}}") for area in ("a", "b", "orders")),
        *(_route(f"GET /api/v1/f{i}") for i in range(6)),
        _route("GET /api/v1/orders"),
        _route("POST /api/v1/orders"),
        _route("POST /api/v1/users"),
        _route("POST /api/v1/users/{id}/image"),
    ]
    plan = _plan(routes[-2], "How a request to POST /api/v1/users is handled")
    assert _section(_listed(*routes), plan).splitlines()[4:] == [
        "- `/api/v1/users` (2 routes), such as **How a request to POST /api/v1/users is handled**",
        "- `/api/v1/orders` (3 routes), such as `GET /api/v1/orders` in `src/api.py`",
        "- `DELETE /api/v1/a/{id}` in `src/api.py`",
        "- `DELETE /api/v1/b/{id}` in `src/api.py`",
        *(f"- `GET /api/v1/f{i}` in `src/api.py`" for i in range(4)),
        "- and 2 more",
    ]


def test_what_has_a_walkthrough_comes_first_when_a_kind_is_cut() -> None:
    names = [f"p{i:02}" for i in range(14)]
    programs = [Entry(f"{n}/main.go", PROGRAM, n, file=f"{n}/main.go") for n in names]
    plans = [_plan(programs[i], f"How {names[i]} works") for i in (12, 9)]
    assert _section(_listed(*programs), *plans).splitlines()[4:] == [
        "- **How p09 works**",
        "- **How p12 works**",
        *(f"- `p{i:02}` in `p{i:02}/main.go`" for i in range(6)),
        "- and 6 more",
    ]


def test_an_area_is_told_by_its_walkthrough_and_comes_first() -> None:
    routes = [
        *(_route(f"GET /big/{i}") for i in range(9)),
        *(_route(f"{m} /cart") for m in ("GET", "POST")),
    ]
    plan = _plan(routes[-1], "How a request to POST /cart is handled")
    assert _section(_listed(*routes), plan).splitlines()[4:] == [
        "- `/cart` (2 routes), such as **How a request to POST /cart is handled**",
        "- `/big` (9 routes), such as `GET /big/0` in `src/api.py`",
    ]


def test_a_run_without_routes_links_the_walkthroughs_there_are_now() -> None:
    entry = _route("GET /orders")
    groups = start_groups(_listed(entry), [_plan(entry, "How orders were read")])
    metadata = {STARTS_KEY: stored_starts(groups)}
    now = _plan(entry, "How orders are read")
    run = _holding("src/api.py")
    assert run_starts(run, [], metadata, [now]) == start_groups(_listed(entry), [now])
    assert run_starts(run, [], metadata, []) == start_groups(_listed(entry))


def test_a_run_without_routes_picks_the_rows_a_full_run_picks() -> None:
    programs = [Entry(f"{i}.go", PROGRAM, f"p{i:02}", file=f"{i}.go") for i in range(14)]
    listed = _listed(*programs)
    before = start_groups(listed, [_plan(programs[9], "How p09 works")])
    now = [_plan(programs[13], "How p13 works")]
    run = _holding(*(e.file for e in programs))
    run.stored_entries = listed
    assert run_starts(run, [], {STARTS_KEY: stored_starts(before)}, now) == start_groups(listed, now)


def test_commands_go_by_group_or_verb_and_public_names_by_class() -> None:
    commands = ["app db down", "app db up", "app add-index", "app add-table"]
    commands += [f"app c{i}" for i in range(7)]
    names = [f"Client.m{i}" for i in range(10)] + ["Pool.get", "connect"]
    section = _section(
        _listed(
            *(Entry(f"c.py::{n}", CLI, n, file="c.py") for n in commands),
            *(Entry(f"l.py::{n}", API, n, file="l.py") for n in names),
        )
    )
    assert "- `db` (2 commands), such as `app db down` in `c.py`" in section
    assert "- `add` (2 commands), such as `app add-index` in `c.py`" in section
    assert "- `Client` (10 names), such as `Client.m0` in `l.py`" in section
    assert "- `connect` in `l.py`" in section


def test_the_root_and_a_path_of_parameters_are_one_area() -> None:
    routes = [_route("GET /"), _route("GET /{slug}"), *(_route(f"GET /a/{i}") for i in range(9))]
    section = _section(_listed(*routes))
    assert "- `/a` (9 routes), such as `GET /a/0` in `src/api.py`" in section
    assert "- `/` (2 routes), such as `GET /` in `src/api.py`" in section


def test_the_number_is_the_full_one_when_the_list_was_cut() -> None:
    section = _section(_listed(_route("GET /orders"), route=1200))
    assert "### HTTP routes (1,201)" in section
    assert "- and 1,200 more" in section


def test_routes_of_several_programs_are_grouped_and_no_program_is_left_out() -> None:
    routes = [
        _route("GET /health"),
        *(_route(f"GET /a{i}/{j}", "services/a") for i in range(9) for j in "xy"),
        _route("GET /b", "services/b"),
    ]
    assert _section(_listed(*routes)).splitlines()[4:] == [
        "- `shop`",
        "  - `GET /health` in `src/api.py`",
        "- `services/a`",
        *(f"  - `/a{i}` (2 routes), such as `GET /a{i}/x` in `src/api.py`" for i in range(6)),
        "- `services/b`",
        "  - `GET /b` in `src/api.py`",
        "- and 6 more",
    ]


def test_programs_are_not_grouped_by_themselves() -> None:
    programs = [Entry(f"{n}/main.go", PROGRAM, n, program=n, file=f"{n}/main.go") for n in "ab"]
    assert _section(_listed(*programs)).splitlines()[4:] == [
        "- `a` in `a/main.go`",
        "- `b` in `b/main.go`",
    ]


def test_a_run_without_routes_reads_the_groups_back_from_the_page() -> None:
    routes = [_route(f"GET /{p}{i}", p) for p in ("a", "b", "c") for i in range(4)]
    groups = start_groups(_listed(*routes, Entry("j.py::run", JOB, "nightly", file="j.py")))
    metadata = json.loads(json.dumps({STARTS_KEY: stored_starts(groups)}))
    assert run_starts(_holding("src/api.py", "j.py"), [], metadata, []) == groups
    assert run_starts(_holding(), [], {}, []) == []


def test_when_a_shown_file_is_gone_the_stored_list_speaks_without_it() -> None:
    routes = [
        *(_route(f"GET /a/{i}", file="a.py") for i in range(9)),
        *(_route(f"GET /b/{i}", file="b.py") for i in range(3)),
    ]
    listed = _listed(*routes, Entry("j.py::run", JOB, "nightly", file="j.py"))
    metadata = {STARTS_KEY: stored_starts(start_groups(listed))}
    run = _holding("a.py")
    # Nothing to correct the numbers with: nothing is claimed.
    assert run_starts(run, [], metadata, []) == []
    run.stored_entries = listed
    assert run_starts(run, [], metadata, []) == start_groups(_listed(*routes[:9]))


def test_a_file_the_page_does_not_name_is_counted_out_when_it_is_gone() -> None:
    routes = [
        *(_route(f"GET /a/{i}", file="a.py") for i in range(9)),
        *(_route(f"GET /a/long/{i}", file="b.py") for i in range(2)),
    ]
    listed = _listed(*routes)
    groups = start_groups(listed)
    assert {s.file for g in groups for s in g.starts} == {"a.py"}
    run = _holding("a.py", "b.py")
    run.stored_entries = listed
    assert run_starts(run, [], {STARTS_KEY: stored_starts(groups)}, []) == groups
    run.graph = lambda: {"a.py": None}
    left = start_groups(_listed(*routes[:9]))
    assert run_starts(run, [], {STARTS_KEY: stored_starts(groups)}, []) == left


def test_a_route_goes_with_the_file_that_registers_it() -> None:
    entry = Entry("h.py::list", ROUTE, "GET /orders", source="routes.py:3", file="h.py")
    run = _holding("h.py")
    run.stored_entries = _listed(entry)
    metadata = {STARTS_KEY: stored_starts(start_groups(run.stored_entries))}
    assert run_starts(run, [], metadata, []) == []


def test_a_scheduled_job_goes_with_the_file_that_declares_it(tmp_path) -> None:
    (tmp_path / "vercel.json").write_text('{"crons": []}\n')
    (tmp_path / "gen.py").write_text("# AUTO-GENERATED FILE. DO NOT EDIT.\n\nx = 1\n")
    entry = Entry("gen.py::handler", JOB, "0 5 * * *", source="vercel.json:3", file="gen.py")
    listed = _listed(entry)
    parsed = [
        SimpleNamespace(file_info=SimpleNamespace(path=p, is_test=False))
        for p in ("vercel.json", "gen.py")
    ]
    run = _holding("vercel.json", "gen.py")
    run.stored_entries, run._repo_path = listed, tmp_path
    metadata = {STARTS_KEY: stored_starts(start_groups(listed))}
    assert run_starts(run, parsed, metadata, []) == start_groups(listed)


def test_a_stored_wrangler_jsonc_job_stays_while_the_file_is_on_disk(tmp_path) -> None:
    worker = tmp_path / "worker"
    worker.mkdir()
    (worker / "wrangler.jsonc").write_text('{"triggers": {"crons": ["0 5 * * *"]}}\n')
    (worker / "index.ts").write_text("export default { scheduled() {} }\n")
    entry = Entry(
        "worker/index.ts::scheduled",
        JOB,
        "0 5 * * *",
        source="worker/wrangler.jsonc:4",
        file="worker/index.ts",
    )
    listed = _listed(entry)
    parsed = [SimpleNamespace(file_info=SimpleNamespace(path="worker/index.ts", is_test=False))]
    run = _holding("worker/index.ts")
    run.stored_entries, run._repo_path = listed, tmp_path
    metadata = {STARTS_KEY: stored_starts(start_groups(listed))}
    # wrangler.jsonc has no ingestion language, so the graph never holds it.
    assert run_starts(run, parsed, metadata, []) == start_groups(listed)
    (worker / "wrangler.jsonc").unlink()
    assert run_starts(run, parsed, metadata, []) == []


def test_a_file_that_became_generated_starts_nothing(tmp_path) -> None:
    (tmp_path / "gen.py").write_text("# AUTO-GENERATED FILE. DO NOT EDIT.\n\nx = 1\n")
    (tmp_path / "own.py").write_text("x = 1\n")
    names = ("gen", "own")
    listed = _listed(*(Entry(f"{n}.py::{n}", CLI, f"app {n}", file=f"{n}.py") for n in names))
    parsed = [
        SimpleNamespace(file_info=SimpleNamespace(path=f"{n}.py", is_test=False)) for n in names
    ]
    run = _holding("gen.py", "own.py")
    run.stored_entries, run._repo_path = listed, tmp_path
    metadata = {STARTS_KEY: stored_starts(start_groups(listed))}
    (group,) = run_starts(run, parsed, metadata, [])
    assert (group.count, [s.name for s in group.starts]) == (1, ["app own"])


def test_routes_that_share_a_function_are_not_all_the_same_walkthrough() -> None:
    routes = [Entry("a.py::h", ROUTE, f"{m} /u", file="a.py") for m in ("GET", "POST")]
    plan = _plan(routes[0], "How a request to GET /u is handled")
    assert _section(_listed(*routes), plan).splitlines()[4:] == [
        "- **How a request to GET /u is handled**",
        "- `POST /u` in `a.py`",
    ]
    # A run without routes knows the walkthrough by the function only.
    plan = replace(plan, title="How h works", kind=FUNCTION, public="h")
    assert _section(_listed(*routes), plan).splitlines()[4:] == [
        "- `GET /u`: **How h works**",
        "- `POST /u` in `a.py`",
    ]


def test_a_cut_list_leaves_the_rows_of_the_page_while_nothing_left() -> None:
    routes = [_route("GET /a", file="a.py"), _route("GET /z", file="z.py")]
    old, new = _plan(routes[1], "How z works"), _plan(routes[0], "How a works")
    metadata = {STARTS_KEY: stored_starts(start_groups(_listed(*routes), [old]))}
    run = _holding("a.py", "z.py")
    run.stored_entries = _listed(routes[0], route=1)
    assert run_starts(run, [], metadata, [new]) == start_groups(_listed(*routes), [new])


def test_a_cut_list_does_not_vouch_for_a_file_it_lost() -> None:
    routes = [_route("GET /a", file="a.py"), _route("GET /z", file="z.py")]
    run = _holding("a.py")
    run.stored_entries = _listed(routes[0], route=1)
    metadata = {STARTS_KEY: stored_starts(start_groups(_listed(*routes)))}
    (group,) = run_starts(run, [], metadata, [])
    assert [s.name for s in group.starts] == ["GET /a"]


def test_the_section_is_the_last_one_and_written_once() -> None:
    page = "# How It Works\n\n## Walkthroughs\n\n- one\n\n---\n\n*Built from the code.*\n"
    old = _section(_listed(Entry("a.py::x", CLI, "app old", file="a.py")))
    new = _section(_listed(Entry("a.py::x", CLI, "app new", file="a.py")))
    first = with_next_link(with_starts(page, old), "Getting Started")
    again = with_next_link(with_starts(first, new), "Getting Started")
    assert again == with_next_link(with_starts(page, new), "Getting Started")
    assert again.index("- one") < again.index("app new") < again.index("Next: **")
    assert again.index("Next: **") < again.index("*Built from the code.*")
    assert "app old" not in again
    assert "Next: **Getting Started**" in with_starts(again, "")
    # Nothing starts the code any more.
    assert with_next_link(with_starts(again, ""), None) == with_next_link(page, None)
