"""Swift call-site extraction for property chains, chained calls and trailing closures."""

from __future__ import annotations

from datetime import datetime

from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import ASTParser


def _parse_calls(source: str, path: str = "Sources/App/Demo.swift"):
    data = source.encode("utf-8")
    parser = ASTParser()
    fi = FileInfo(
        path=path,
        abs_path=f"/tmp/{path}",
        language="swift",
        size_bytes=len(data),
        last_modified=datetime.now(),
        git_hash="",
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )
    return parser.parse_file(fi, data).calls


def test_property_chain_receiver_captures_call() -> None:
    calls = _parse_calls("func load() {\n    let items = Repository.shared.fetchAll()\n}\n")
    assert len(calls) == 1
    assert calls[0].target_name == "fetchAll"
    assert calls[0].receiver_name == "Repository.shared"


def test_self_field_receiver_does_not_duplicate() -> None:
    calls = _parse_calls("func load() {\n    let items = self.repo.fetchAll()\n}\n")
    assert len(calls) == 1
    assert calls[0].target_name == "fetchAll"
    assert calls[0].receiver_name == "self.repo"


def test_chained_call_receiver_captures_both_calls() -> None:
    calls = _parse_calls("func render() {\n    let v = RowView(item: x).cardStyle()\n}\n")
    by_target = {c.target_name: c for c in calls}
    assert len(calls) == 2
    assert set(by_target) == {"RowView", "cardStyle"}
    assert by_target["cardStyle"].receiver_call is not None
    assert by_target["cardStyle"].receiver_call.target_name == "RowView"


def test_trailing_closure_calls_without_value_arguments() -> None:
    src = """\
func body() {
    NavigationStack {
        List {
            RowView(item: x)
                .cardStyle()
                .onAppear {
                    load()
                }
        }
    }
}
"""
    calls = _parse_calls(src)
    targets = [c.target_name for c in calls]
    assert sorted(targets) == [
        "List",
        "NavigationStack",
        "RowView",
        "cardStyle",
        "load",
        "onAppear",
    ]
    on_appear = next(c for c in calls if c.target_name == "onAppear")
    assert on_appear.receiver_call is not None
    assert on_appear.receiver_call.target_name == "cardStyle"


def test_call_with_args_and_trailing_closure_is_not_duplicated() -> None:
    calls = _parse_calls("func run() {\n    foo(1) { bar() }\n}\n")
    assert sorted(c.target_name for c in calls) == ["bar", "foo"]


def test_subscripts_are_excluded_from_calls() -> None:
    calls = _parse_calls("func read() {\n    let a = items[0]\n    let b = obj.items[0]\n}\n")
    assert calls == []


def test_a_call_on_an_element_says_that_its_object_has_no_name() -> None:
    calls = _parse_calls("func read() {\n    items[0].foo()\n    obj.items[0].bar()\n}\n")
    assert [(c.target_name, c.receiver_name, c.on_unnamed_object) for c in calls] == [
        ("foo", None, True),
        ("bar", None, True),
    ]
