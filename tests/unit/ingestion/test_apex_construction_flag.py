"""Apex constructor-flag tests (no tree-sitter-sfapex grammar required)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from repowise.core.ingestion import GraphBuilder
from repowise.core.ingestion.language_configs import LANGUAGE_CONFIGS
from repowise.core.ingestion.languages.apex_namespace import spell_apex_names
from repowise.core.ingestion.models import CallSite, FileInfo, ParsedFile, Symbol

_CLASSES = "force-app/main/default/classes"


def _file(root: Path, name: str, symbols: list[Symbol], calls: list[CallSite]) -> ParsedFile:
    rel = f"{_CLASSES}/{name}"
    abs_path = root / rel
    abs_path.parent.mkdir(parents=True, exist_ok=True)
    abs_path.write_text("")
    return ParsedFile(
        file_info=FileInfo(
            path=rel,
            abs_path=str(abs_path),
            language="apex",
            size_bytes=0,
            git_hash="0" * 40,
            last_modified=datetime(2026, 1, 1, tzinfo=timezone.utc),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        ),
        symbols=symbols,
        imports=[],
        exports=[],
        calls=calls,
    )


def _sym(file_name: str, sym_id: str, name: str, kind: str, parent: str | None = None) -> Symbol:
    return Symbol(
        id=f"{_CLASSES}/{file_name}::{sym_id}",
        name=name,
        qualified_name=sym_id,
        kind=kind,  # type: ignore[arg-type]
        signature=name,
        start_line=1,
        end_line=1,
        docstring=None,
        language="apex",
        parent_name=parent,
    )


def _build(tmp_path: Path, files: list[ParsedFile]):
    manifest = {"packageDirectories": [{"path": "force-app", "default": True}], "namespace": ""}
    (tmp_path / "sfdx-project.json").write_text(json.dumps(manifest))
    builder = GraphBuilder(repo_path=tmp_path)
    for pf in files:
        builder.add_file(pf)
    return builder.build()


def _calls(graph, caller_id: str) -> dict[str, str]:
    return {
        callee: data.get("resolution_origin")
        for _, callee, data in graph.out_edges(caller_id, data=True)
        if data.get("edge_type") == "calls"
    }


def test_apex_language_config_marks_object_creation_as_construction() -> None:
    cfg = LANGUAGE_CONFIGS["apex"]
    assert "object_creation_expression" in cfg.construction_call_node_types


def test_lowercase_new_resolves_to_type_and_plain_call_does_not(tmp_path: Path) -> None:
    gifts = _file(tmp_path, "Gifts.cls", [_sym("Gifts.cls", "Gifts", "Gifts", "class")], [])
    caller_run = f"{_CLASSES}/Seeder.cls::Seeder::run"
    caller_plain = f"{_CLASSES}/Seeder.cls::Seeder::plain"
    seeder = _file(
        tmp_path,
        "Seeder.cls",
        [
            _sym("Seeder.cls", "Seeder", "Seeder", "class"),
            _sym("Seeder.cls", "Seeder::run", "run", "method", parent="Seeder"),
            _sym("Seeder.cls", "Seeder::plain", "plain", "method", parent="Seeder"),
        ],
        [
            CallSite("gifts", None, caller_run, 2, 0, is_construction=True),
            CallSite("gifts", None, caller_plain, 3, 0, is_construction=False),
        ],
    )
    spell_apex_names([gifts, seeder])
    assert seeder.calls[0].target_name == "Gifts"
    assert seeder.calls[1].target_name == "gifts"

    graph = _build(tmp_path, [gifts, seeder])
    assert _calls(graph, caller_run) == {f"{_CLASSES}/Gifts.cls::Gifts": "same_package"}
    assert _calls(graph, caller_plain) == {}


def test_new_contact_does_not_bind_to_own_contact_method(tmp_path: Path) -> None:
    run_id = f"{_CLASSES}/Seeder.cls::Seeder::run"
    call_id = f"{_CLASSES}/Seeder.cls::Seeder::callMethod"
    contact_method = _sym("Seeder.cls", "Seeder::contact", "contact", "method", parent="Seeder")
    seeder = _file(
        tmp_path,
        "Seeder.cls",
        [
            _sym("Seeder.cls", "Seeder", "Seeder", "class"),
            contact_method,
            _sym("Seeder.cls", "Seeder::run", "run", "method", parent="Seeder"),
            _sym("Seeder.cls", "Seeder::callMethod", "callMethod", "method", parent="Seeder"),
        ],
        [
            CallSite("Contact", None, run_id, 3, 0, is_construction=True),
            CallSite("contact", None, call_id, 4, 0, is_construction=False),
        ],
    )
    spell_apex_names([seeder])
    assert seeder.calls[0].target_name == "Contact"
    assert seeder.calls[1].target_name == "contact"

    graph = _build(tmp_path, [seeder])
    assert _calls(graph, run_id) == {}
    assert _calls(graph, call_id) == {contact_method.id: "same_file"}


def test_scoped_new_outer_inner_resolves_to_nested_type_not_method(tmp_path: Path) -> None:
    inner_type = _sym("Outer.cls", "Outer::Inner", "Inner", "class", parent="Outer")
    inner_method = _sym("Outer.cls", "Outer::inner", "inner", "method", parent="Outer")
    outer = _file(
        tmp_path,
        "Outer.cls",
        [
            _sym("Outer.cls", "Outer", "Outer", "class"),
            inner_type,
            inner_method,
        ],
        [],
    )
    new_caller = f"{_CLASSES}/Caller.cls::Caller::build"
    method_caller = f"{_CLASSES}/Caller.cls::Caller::invoke"
    caller = _file(
        tmp_path,
        "Caller.cls",
        [
            _sym("Caller.cls", "Caller", "Caller", "class"),
            _sym("Caller.cls", "Caller::build", "build", "method", parent="Caller"),
            _sym("Caller.cls", "Caller::invoke", "invoke", "method", parent="Caller"),
        ],
        [
            CallSite("inner", "Outer", new_caller, 2, 0, is_construction=True),
            CallSite("inner", "Outer", method_caller, 3, 0, is_construction=False),
        ],
    )
    spell_apex_names([outer, caller])
    assert caller.calls[0].target_name == "Inner"
    assert caller.calls[1].target_name == "inner"

    graph = _build(tmp_path, [outer, caller])
    assert _calls(graph, new_caller) == {inner_type.id: "receiver_same_package"}
    assert _calls(graph, method_caller) == {inner_method.id: "receiver_same_package"}
