"""The grading rules and the stored data of the contract scoreboard (scripts/contract_accuracy)."""

from __future__ import annotations

import importlib.util
import json
import sys
import tomllib
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

BOARD = Path(__file__).resolve().parents[3] / "scripts" / "contract_accuracy"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"contract_accuracy_{name}", BOARD / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


grading = _load("grading")
connections = _load("connections")


def _http(line: int, name: str, role: str = "consumer", file: str = "a.py"):
    return grading.Found(file, line, "http", role, f"http::{name}")


def _verdicts(expected: list[tuple[int, str]], *contracts, kind: str = "http") -> list[str]:
    labels = [grading.Label("r", "a.py", line, kind, name, "b1") for line, name in expected]
    verdicts = grading.grade(labels, contracts)
    return [verdicts[label.key] for label in labels]


@pytest.mark.parametrize(
    ("contract", "verdict"),
    [
        (_http(10, "GET::/users/{id}"), "found"),
        (_http(300, "GET::/Users/{x}/"), "found"),
        (_http(10, "*::/users/{id}"), "wrong"),
        (_http(12, "GET::/{id}"), "wrong"),
        (_http(10, "POST::/users/{id}"), "wrong"),
        (_http(15, "GET::/{id}"), "missed"),
        (_http(10, "GET::/users/{id}", role="provider"), "missed"),
        (_http(10, "GET::/users/{id}", file="b.py"), "missed"),
    ],
)
def test_a_named_call(contract, verdict) -> None:
    assert _verdicts([(10, "GET /users/{}")], contract) == [verdict]


def test_a_call_with_no_readable_path_must_stay_unnamed() -> None:
    assert _verdicts([(10, "GET ?")]) == ["refused"]
    assert _verdicts([(10, "GET ?")], _http(11, "GET::/x")) == ["guessed"]
    assert _verdicts([(10, "GET ?")], _http(11, "GET::/")) == ["guessed"]


def test_one_http_contract_answers_one_label() -> None:
    same = [(10, "GET /x"), (40, "GET /x")]
    assert _verdicts(same, _http(41, "GET::/x")) == ["missed", "found"]
    assert _verdicts(same, _http(41, "GET::/x"), _http(10, "GET::/x")) == ["found", "found"]


def test_a_neighbours_contract_is_not_a_wrong_reading() -> None:
    close = [(10, "GET /x"), (12, "GET /y"), (13, "GET ?")]
    assert _verdicts(close, _http(12, "GET::/y")) == ["missed", "found", "refused"]


def test_a_topic_needs_its_side_and_a_table_needs_none() -> None:
    sent = grading.Found("a.py", 1, "topic", "provider", "topic::rabbitmq::orders")
    assert _verdicts([(1, "pub orders")], sent, kind="topic") == ["found"]
    assert _verdicts([(1, "sub orders")], sent, kind="topic") == ["missed"]
    assert _verdicts([(1, "pub order")], sent, kind="topic") == ["missed"]
    table = grading.Found("a.py", 1, "data", "consumer", "data::shop::orders")
    assert _verdicts([(1, "orders"), (9, "orders")], table, kind="data") == ["found", "found"]


def test_two_ends_of_one_table_on_one_line() -> None:
    ends = [grading.Found("a.py", 1, "data", r, "data::orders") for r in ("provider", "consumer")]
    assert _verdicts([(1, "orders")], *ends, kind="data") == ["found"]


def test_moves_name_the_labels_that_got_better_and_worse() -> None:
    before = {"a": "found", "b": "missed", "c": "missed", "d": "refused", "e": "wrong"}
    after = {"a": "missed", "b": "found", "c": "wrong", "d": "guessed", "e": "missed"}
    better, worse = grading.moves(before, after)
    assert better == ["b: missed -> found", "e: wrong -> missed"]
    assert worse == ["a: found -> missed", "c: missed -> wrong", "d: refused -> guessed"]
    assert grading.moves({}, {"new": "found"})[1] == ["1 labels are not in the baseline"]


def test_the_stored_files_agree() -> None:
    labels = grading.parse_labels((BOARD / "labels.txt").read_text(encoding="utf-8"))
    repos = tomllib.loads((BOARD / "repos.toml").read_text(encoding="utf-8"))
    baseline = json.loads((BOARD / "baseline.json").read_text(encoding="utf-8"))
    assert {label.repo for label in labels} <= set(repos)
    assert all(len(spec["commit"]) == 40 for spec in repos.values())
    assert len({label.key for label in labels}) == len(labels)
    assert {label.key for label in labels} == set(baseline)


SYSTEM = """
service | shop | web | shop:web, shop:lib
service | shop | api | shop:api, shop:lib
service | shop | jobs | jobs:
service | bank | ledger | bank:
pair | shop | web | api | http | real | shop:web/a.ts:10 -> shop:api/r.py:20
pair | shop | jobs | api | table | real | jobs:j.py:5 -> shop:api/m.py:7
pair | shop | jobs | web | http | either | jobs:j.py:9 -> shop:web/b.ts:1
pair | shop | api | ? | http | runtime | shop:api/hook.py:3
pair | shop | api | api.stripe.com | http | external | shop:api/pay.py:4
"""


def _end(role: str, repo: str, file: str, line: int, service: str | None = None, **meta: str):
    return SimpleNamespace(
        role=role,
        repo=repo,
        file_path=file,
        line=line,
        service=service,
        contract_type="http",
        meta=meta,
    )


def _link(source: str, target: str, kind: str = "http", service: str | None = None):
    ends = [*source.split(":"), *target.split(":")]
    names = ("consumer_repo", "consumer_file", "provider_repo", "provider_file")
    return SimpleNamespace(
        **dict(zip(names, ends, strict=True)),
        consumer_service=None,
        provider_service=service,
        contract_type=kind,
        contract_id="x",
    )


def _grade(*links, contracts=(), repos=("shop", "jobs", "bank")):
    return connections.grade_connections(
        *connections.parse_connections(SYSTEM), contracts, links, repos
    )


def test_one_link_shows_a_pair_and_an_unlabelled_one_is_wrong() -> None:
    result = _grade(
        _link("shop:web/a.ts", "shop:api/r.py"),
        _link("shop:api/x.py", "shop:web/a.ts"),
        _link("jobs:j.py", "shop:web/b.ts"),
        _link("shop:web/a.ts", "bank:l.py"),
    )
    assert result.found == {"shop: web -> api (http)"}
    assert set(result.missed) == {"shop: jobs -> api (table)"}
    assert set(result.wrong) == {"shop: api -> web (http)", "shop: web -> bank/ledger (http)"}
    assert result.runtime == 1


def test_a_call_in_a_library_is_a_call_of_each_service_that_compiles_it() -> None:
    result = _grade(_link("shop:lib/c.ts", "shop:api/r.py"))
    assert (result.found, result.wrong) == ({"shop: web -> api (http)"}, {})


def test_links_that_are_no_pair() -> None:
    result = _grade(
        _link("shop:web/a.ts", "shop:web/b.ts"),
        _link("shop:lib/c.ts", "shop:web/a.ts"),
        _link("shop:scripts/seed.py", "shop:api/r.py"),
    )
    assert (result.found, result.wrong, result.unplaced) == (set(), {}, 1)


def test_a_link_to_a_repository_of_one_service_shows_that_service() -> None:
    assert set(_grade(_link("jobs:j.py", "bank:")).wrong) == {"shop: jobs -> bank/ledger (http)"}


def test_a_link_with_no_file_is_placed_by_the_service_it_names() -> None:
    link = _link("shop:web/a.ts", "shop:", service="api")
    assert _grade(link).found == {"shop: web -> api (http)"}


def test_a_link_to_a_repository_of_several_services_shows_no_pair() -> None:
    result = _grade(_link("shop:web/a.ts", "shop:"), _link("jobs:j.py", "shop:"))
    assert (result.found, result.wrong, result.unplaced) == (set(), {}, 2)


def test_only_services_whose_home_is_in_the_workspace_count() -> None:
    result = _grade(repos=("shop",))
    assert [c.key for c in result.real] == ["shop: web -> api (http)"]


def test_a_miss_names_the_end_that_was_not_read() -> None:
    key = "shop: web -> api (http)"
    call = _end("consumer", "shop", "web/a.ts", 12, "web")
    route = _end("provider", "shop", "api/r.py", 20, "api")
    assert _grade().missed[key] == "call and route not read"
    assert _grade(contracts=[call]).missed[key] == "route not read"
    assert _grade(contracts=[call, route]).missed[key] == connections.NOT_JOINED
    together = [_end(e.role, e.repo, e.file_path, e.line) for e in (call, route)]
    assert _grade(contracts=together).missed[key] == connections.ONE_SERVICE
    far = _end("consumer", "shop", "web/a.ts", 200)
    assert _grade(contracts=[far, route]).missed[key] == "call not read"


def test_an_outside_service_is_named_by_the_host_of_its_callers_call() -> None:
    key = "shop: api -> api.stripe.com (http)"
    named = _end("consumer", "shop", "api/pay.py", 4, host="api.stripe.com")
    other = _end("consumer", "jobs", "pay.py", 4, host="api.stripe.com")
    assert _grade(contracts=[named]).external == {key: True}
    assert _grade(contracts=[other]).external == {key: False}


def test_a_new_wrong_pair_is_worse_and_a_gone_one_better() -> None:
    better, worse = connections.connection_moves(
        {"a": "found", "b": "wrong", "c": "missed"}, {"a": "missed", "c": "found", "d": "wrong"}
    )
    assert better == ["b: wrong -> not shown", "c: missed -> found"]
    assert worse == ["a: found -> missed", "d: not shown -> wrong"]


def test_a_label_that_leaves_with_its_found_pair_is_worse() -> None:
    assert connections.connection_moves({"a": "found"}, {}) == ([], ["a: found -> not shown"])


def test_a_link_that_changes_when_a_system_has_company_is_a_row() -> None:
    score = _load("score")
    kept, lost = _link("shop:web/a.ts", "shop:api/r.py"), _link("shop:web/b.ts", "shop:api/r.py")
    across = _link("shop:web/a.ts", "bank:l.py")
    workspaces = {
        name: {"setup": "any", "repos": repos}
        for name, repos in (("shop", ["shop"]), ("again", ["shop"]), ("both", ["shop", "bank"]))
    }
    links = {"shop": [kept, lost], "again": [kept, lost], "both": [kept, across]}
    results = {name: _grade(*rows) for name, rows in links.items()}
    assert score.report_setups(results, links, workspaces) == {
        "both | link: shop web/b.ts x shop api/r.py": "gone beside others"
    }
    verdicts = score.connection_verdicts(results)
    assert verdicts["both | shop: web -> api (http)"] == "found"
    assert verdicts["both | shop: web -> bank/ledger (http)"] == "wrong"


def test_the_interval_holds_the_share() -> None:
    low, high = connections.interval(9, 10)
    assert (round(low, 2), round(high, 2)) == (0.60, 0.98)
    assert connections.interval(0, 0) == (0.0, 1.0)


def test_the_stored_connections_agree() -> None:
    services, pairs = connections.parse_connections(
        (BOARD / "connections.txt").read_text(encoding="utf-8")
    )
    repos = tomllib.loads((BOARD / "repos.toml").read_text(encoding="utf-8"))
    workspaces = tomllib.loads((BOARD / "workspaces.toml").read_text(encoding="utf-8"))
    baseline = json.loads((BOARD / "connections_baseline.json").read_text(encoding="utf-8"))

    assert {path.partition(":")[0] for s in services for path in s.paths} <= set(repos)
    assert {end.partition(":")[0] for c in pairs for end in c.ends} <= set(repos)
    assert len({c.key for c in pairs if c.status != "runtime"}) == sum(
        c.status != "runtime" for c in pairs
    )
    named = {(s.system, s.name) for s in services}
    for c in pairs:
        assert c.status in connections.STATUSES
        assert c.kind in connections.KINDS.values()
        assert (c.system, c.source) in named
        inside = c.status in (connections.REAL, connections.EITHER)
        assert ((c.system, c.target) in named) == inside
        assert len(c.ends) == (2 if inside else 1)

    counted = [spec["repos"] for spec in workspaces.values() if "set" in spec]
    assert len({repo for of in counted for repo in of}) == sum(map(len, counted))
    assert all(set(spec["repos"]) <= set(repos) for spec in workspaces.values())
    real = {
        f"{name} | {c.key}"
        for name, spec in workspaces.items()
        for c in connections.grade_connections(services, pairs, [], [], spec["repos"]).real
    }
    assert real == {key for key, verdict in baseline.items() if verdict in ("found", "missed")}


def test_a_real_index_adds_the_calls_the_symbols_alone_do_not_show(tmp_path: Path) -> None:
    score = _load("score")
    (tmp_path / "client.py").write_text(
        "import os\n\nimport requests\n\n\n"
        "class Client:\n"
        "    def __init__(self):\n"
        '        self.base = os.environ["ORDERS_URL"]\n\n'
        "    def order(self, order_id):\n"
        '        url = f"{self.base}/orders/{order_id}"\n'
        "        return requests.get(url)\n"
    )

    def calls(indexed: bool) -> list[str]:
        rows, _services = score.read_contracts("r", tmp_path, indexed)
        return [c.contract_id for c in rows if c.role == "consumer"]

    assert calls(indexed=False) == []
    assert calls(indexed=True) == ["http::GET::/orders/{param}"]
    assert calls(indexed=False) == []  # the stored index changes nothing here


def test_the_baselines_are_not_updated_from_a_real_index() -> None:
    with pytest.raises(SystemExit):
        _load("score").parse_args(["--index", "--update-baseline"])
