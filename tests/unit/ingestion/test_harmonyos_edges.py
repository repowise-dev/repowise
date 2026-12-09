"""Unit tests for HarmonyOS module.json5 / main_pages.json framework edges."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import networkx as nx

from repowise.core.ingestion.framework_edges import add_framework_edges
from repowise.core.ingestion.models import FileInfo, ParsedFile
from repowise.core.ingestion.resolvers import ResolverContext


def _parsed_stub(path: str, abs_path: Path) -> ParsedFile:
    return ParsedFile(
        file_info=FileInfo(
            path=path,
            abs_path=str(abs_path),
            language="arkts",
            size_bytes=0,
            git_hash="",
            last_modified=datetime.now(UTC),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        ),
        symbols=[],
        imports=[],
        exports=[],
        calls=[],
    )


def test_anchors_harmonyos_abilities_and_profile_pages(tmp_path: Path) -> None:
    module_dir = tmp_path / "entry/src/main"
    (module_dir / "ets/entryability").mkdir(parents=True)
    (module_dir / "ets/pages").mkdir(parents=True)
    (module_dir / "resources/base/profile").mkdir(parents=True)

    (module_dir / "module.json5").write_text(
        """\
{
  "module": {
    "name": "entry",
    "type": "entry",
    "pages": "$profile:main_pages",
    "abilities": [
      { "name": "EntryAbility", "srcEntry": "./ets/entryability/EntryAbility.ets" }
    ]
  }
}
""",
        encoding="utf-8",
    )
    (module_dir / "resources/base/profile/main_pages.json").write_text(
        '{"src": ["pages/Index", "pages/Settings"]}',
        encoding="utf-8",
    )

    ability_rel = "entry/src/main/ets/entryability/EntryAbility.ets"
    index_rel = "entry/src/main/ets/pages/Index.ets"
    settings_rel = "entry/src/main/ets/pages/Settings.ets"
    helper_rel = "entry/src/main/ets/common/Helper.ets"

    parsed_files = {}
    graph = nx.DiGraph()
    for rel in (ability_rel, index_rel, settings_rel, helper_rel):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("", encoding="utf-8")
        parsed_files[rel] = _parsed_stub(rel, p)
        graph.add_node(rel, node_type="file", language="arkts", is_entry_point=False)

    path_set = set(parsed_files)
    ctx = ResolverContext(path_set=path_set, stem_map={}, graph=graph, repo_path=tmp_path)
    added = add_framework_edges(graph, parsed_files, ctx, path_set)

    assert added == 3
    for entry in (ability_rel, index_rel, settings_rel):
        assert graph.has_edge("framework:harmonyos", entry)
        assert graph.nodes[entry]["is_entry_point"] is True
    assert not graph.has_edge("framework:harmonyos", helper_rel)
    assert graph.nodes[helper_rel]["is_entry_point"] is False
