"""The repo-wide name tier in Python, JavaScript and TypeScript.

``global_unique`` (0.50) answers a call with the one repo symbol carrying its
name. With no std-library method list for these languages,
``json.dumps(x).encode()`` bound to ``YoutubeDL.encode`` and ``rows.map(f)`` to
an e2e spec's ``map``. Two rules close that: a built-in method name is never
answered by a namesake, and a production caller never lands in test, tooling or
docs-example code on this tier.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

import pytest

from repowise.core.ingestion.language_data import get_builtin_methods
from tests.unit.ingestion.test_bare_name_index_kinds import (
    _edges,
    _edges_with_imports,
    _parse_all,
)


@pytest.mark.parametrize(
    ("language", "name"),
    [
        ("python", "encode"),
        ("python", "groups"),
        ("python", "update"),
        ("javascript", "map"),
        ("typescript", "then"),
        ("svelte", "at"),
        ("vue", "includes"),
        ("astro", "trim"),
    ],
)
def test_the_lists_hold_the_prototype_and_type_methods(language: str, name: str) -> None:
    assert name in get_builtin_methods(language)


class TestABuiltinMethodNameIsNotAnswered:
    def test_python_chained_str_method(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "pkg/youtube.py": (
                    "python",
                    "class YoutubeDL:\n    def encode(self, s):\n        return s\n",
                ),
                "pkg/extractor.py": (
                    "python",
                    "import json\n\ndef run(x):\n    return json.dumps(x).encode()\n",
                ),
            },
        )
        assert not [e for e in _edges(parsed, tmp_path) if e[1].endswith("::encode")]

    def test_javascript_library_call(self, tmp_path: Path) -> None:
        """Lodash's ``map``, imported from a package, is not the repo's ``map``."""
        parsed = _parse_all(
            tmp_path,
            {
                "src/geo.js": ("javascript", "export function map(a) { return a; }\n"),
                "src/table.js": (
                    "javascript",
                    'import { map } from "lodash";\n'
                    "export function rows(r) { return map(r, String); }\n",
                ),
            },
        )
        assert not [e for e in _edges(parsed, tmp_path) if e[1] == "src/geo.js::map"]

    def test_a_name_left_off_the_list_still_answers(self, tmp_path: Path) -> None:
        """Control: a chained call to a repo-only name keeps its 0.50 lead."""
        parsed = _parse_all(
            tmp_path,
            {
                "pkg/segments.py": (
                    "python",
                    "class Segments:\n    def first(self):\n        return self\n",
                ),
                "pkg/rule.py": ("python", "def run(ctx):\n    return ctx.children().first()\n"),
            },
        )
        assert ("pkg/rule.py::run", "pkg/segments.py::Segments::first", "global_unique") in (
            _edges(parsed, tmp_path)
        )

    def test_a_python_star_import_still_binds_the_name(self, tmp_path: Path) -> None:
        """``from m import *`` puts m's ``update`` in scope: that bare call is m's."""
        parsed = _parse_all(
            tmp_path,
            {
                "pkg/utils.py": ("python", "def update(x):\n    return x\n"),
                "pkg/main.py": (
                    "python",
                    "from pkg.utils import *\n\ndef run(x):\n    return update(x)\n",
                ),
            },
        )
        parsed["pkg/main.py"].imports[0].resolved_file = "pkg/utils.py"
        edges = _edges_with_imports(
            parsed, tmp_path, {"pkg/main.py": {"pkg/utils.py"}, "pkg/utils.py": set()}
        )
        assert ("pkg/main.py::run", "pkg/utils.py::update", "import_merged") in edges

    def test_two_star_imports_keep_the_merged_choice(self, tmp_path: Path) -> None:
        """The star-import exception keeps the edge the merged tier chose, not a re-pick."""
        parsed = _parse_all(
            tmp_path,
            {
                "pkg/aaa.py": ("python", "def update(x):\n    return x\n"),
                "pkg/zzz.py": ("python", "def update(x):\n    return x\n"),
                "pkg/main.py": (
                    "python",
                    "from pkg.zzz import *\nfrom pkg.aaa import *\n\n"
                    "def run(x):\n    return update(x)\n",
                ),
            },
        )
        parsed["pkg/main.py"].imports[0].resolved_file = "pkg/zzz.py"
        parsed["pkg/main.py"].imports[1].resolved_file = "pkg/aaa.py"
        edges = _edges_with_imports(
            parsed,
            tmp_path,
            {"pkg/main.py": {"pkg/aaa.py", "pkg/zzz.py"}, "pkg/aaa.py": set(), "pkg/zzz.py": set()},
        )
        assert [e for e in edges if e[0] == "pkg/main.py::run"] == [
            ("pkg/main.py::run", "pkg/aaa.py::update", "import_merged")
        ]


class TestProductionCodeDoesNotGuessIntoTests:
    _FILES: ClassVar[dict[str, tuple[str, str]]] = {
        "client/cypress/integration/choropleth.spec.ts": (
            "typescript",
            "export function renderChoropleth(x: any) { return x; }\n",
        ),
        "src/renderer.ts": (
            "typescript",
            "export function draw(row: any) { return renderChoropleth(row); }\n",
        ),
        "tests/helper.spec.ts": (
            "typescript",
            "export function check(row: any) { return renderChoropleth(row); }\n",
        ),
    }

    def test_a_production_caller_gets_no_edge_into_a_test_file(self, tmp_path: Path) -> None:
        edges = _edges(_parse_all(tmp_path, self._FILES), tmp_path)
        assert not [e for e in edges if e[0] == "src/renderer.ts::draw"]

    def test_a_test_caller_still_gets_its_lead(self, tmp_path: Path) -> None:
        edges = _edges(_parse_all(tmp_path, self._FILES), tmp_path)
        assert (
            "tests/helper.spec.ts::check",
            "client/cypress/integration/choropleth.spec.ts::renderChoropleth",
            "global_unique",
        ) in edges

    def test_a_production_target_still_answers(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "src/geo.ts": ("typescript", "export function project(x: any) { return x; }\n"),
                "src/renderer.ts": (
                    "typescript",
                    "export function draw(row: any) { return project(row); }\n",
                ),
            },
        )
        assert ("src/renderer.ts::draw", "src/geo.ts::project", "global_unique") in (
            _edges(parsed, tmp_path)
        )

    def test_a_production_caller_gets_no_edge_into_tooling(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "scripts/release_notes.py": ("python", "def render_notes(x):\n    return x\n"),
                "pkg/report.py": (
                    "python",
                    "def build(x):\n    return render_notes(x)\n",
                ),
            },
        )
        assert not [e for e in _edges(parsed, tmp_path) if e[0] == "pkg/report.py::build"]


class TestAnUnimportedJsNameIsNotAnswered:
    def test_a_bare_get_does_not_reach_a_method_of_an_imported_file(self, tmp_path: Path) -> None:
        """``get(error, "status")`` is lodash's, not the ``get`` of a file imported for another name.

        An ES module only sees what it imports by name, so the merged-import
        tier's match on a built-in method name is a namesake.
        """
        parsed = _parse_all(
            tmp_path,
            {
                "src/query.js": (
                    "javascript",
                    "export class Parameters { get(k) { return k; } }\n"
                    "export function runQuery(q) { return q; }\n",
                ),
                "src/hooks.js": (
                    "javascript",
                    'import { runQuery } from "./query";\n'
                    'export function status(error) { return get(error, "status") || runQuery(1); }\n',
                ),
            },
        )
        edges = _edges_with_imports(
            parsed, tmp_path, {"src/hooks.js": {"src/query.js"}, "src/query.js": set()}
        )
        assert not [e for e in edges if e[1].endswith("::get")]
        assert [e for e in edges if e[1] == "src/query.js::runQuery"]
