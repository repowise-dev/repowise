"""One file nobody can parse costs that file, never the run or the rows of the others."""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli
from repowise.core.update_lock import release_own_update_lock

_TWICE = "def total(rows):\n    found = 0\n" + "".join(
    f"    if rows[{n}] > found:\n        found = rows[{n}] * {n} + found\n" for n in range(20)
) + "    return found\n"
_QUERY = """class {name} {{
  String b;
  void f(java.sql.Statement s, javax.servlet.http.HttpServletRequest r) throws Exception {{
    {body}
    s.executeQuery("SELECT * FROM t WHERE n = '" + a + "'");
  }}
}}
"""
_LONG_SUM = " + ".join(["'a'"] * 1500)
_HEALTHY = {
    "package.json": '{"name": "shop", "dependencies": {"express": "^4"}}',
    "pyproject.toml": '[project]\nname = "shop"\ndependencies = ["flask"]\n',
    "serverless.yml": "functions:\n  get:\n    handler: src/app.items\n",
    "src/app.py": "from src.db import load\n\n\ndef items(event, context):\n    return load()\n",
    "src/db.py": "def load():\n    return []\n",
    "src/sum_a.py": _TWICE,
    "src/sum_b.py": _TWICE,
    "tests/conftest.py": "import pytest\n\n\n@pytest.fixture\ndef rows():\n    return [1]\n",
    "tests/test_app.py": "from pathlib import Path\n\n\ndef test_items(rows):\n    assert rows\n",
    "web/tsconfig.json": '{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}',
    "web/src/db.ts": "export function rows() { return 1; }\n",
    "web/src/page.ts": "import { rows } from '@/db';\nexport const page = rows();\n",
    "go/shape.go": "package shape\n\ntype Shape interface{ Area() int }\n",
    "go/square.go": "package shape\n\ntype Square struct{}\n\nfunc (Square) Area() int { return 1 }\n",
    "java/Find.java": _QUERY.format(name="Find", body="String a = r.getParameter(\"n\");"),
    "rs/Cargo.toml": '[workspace]\nmembers = ["a", "b"]\n',
    "rs/a/Cargo.toml": '[package]\nname = "a"\n[dependencies]\nbb = {path = "../b"}\n',
    "rs/a/src/lib.rs": "use bb::one;\npub fn two() -> i32 { one() + one() }\n",
    "rs/b/Cargo.toml": '[package]\nname = "bb"\n',
    "rs/b/src/lib.rs": "pub fn one() -> i32 { 1 }\n",
}
_DIGITS = "9" * 6000
_BAD = {
    "a/package.json": "[" * 120_000,
    "b/package.json": '{"exports": ' + '{"a": ' * 400 + "1" + "}" * 401,
    "c/package.json": f'{{"name": {_DIGITS}}}',
    "a/pyproject.toml": "a = " + "[" * 5000 + "]" * 5000,
    "b/pyproject.toml": f"a = {_DIGITS}",
    "a/serverless.yml": "a: " + "[" * 5000 + "]" * 5000,
    "b/serverless.yml": "a: 2024-13-45",
    "a/deep.py": "x = q" + ".f(1)" * 3000 + "\n",
    # Files a parser reads and a later step fails on.
    "c/pyproject.toml": "[tool.pytest.ini_options]\ntestpaths = true\n",
    "d/package.json": "[]",
    "a/tsconfig.json": '{"compilerOptions": {"baseUrl": 5}}',
    "b/tsconfig.json": '{"compilerOptions": {"baseUrl": null, "paths": {"@/*": ["src/*"]}}}',
    "a/template.yaml": "Resources:\n  A:\n    Type: [x]\n",
    "a/zero.go": "package a\n\0\0\0\nfunc f() int { return 1 }\n",
    "a/sum.go": f"package a\n\nvar x = {_LONG_SUM}\n".replace("'", '"'),
    "a/test_sum.py": f"from pathlib import Path\n\nX = {_LONG_SUM}\nY = Path(__file__).parent / 'x.py'\n",
    "a/Loop.java": _QUERY.format(name="Loop", body="var a = b.trim(); var b = a.trim();"),
    "a/view.jsx": "export function View(p) {{\n  if (p.x === 0) return 0;\n{}}}\n".format(
        "".join(f"  else if (p.x === {n}) return {n};\n" for n in range(1, 1500))
    ),
    "a/Cargo.toml": '[package]\nname = "x"\n[dependencies]\nfoo = {path = 1}\n',
    "a/src/lib.rs": "pub fn f() {}\n",
}
_ROWS = {
    "nodes": "SELECT node_id, node_type, language, symbol_count FROM graph_nodes",
    "edges": "SELECT source_node_id, target_node_id, edge_type, confidence FROM graph_edges",
    "symbols": "SELECT symbol_id, kind, start_line, end_line FROM wiki_symbols",
    "health": "SELECT file_path, score FROM health_file_metrics",
    "externals": "SELECT name, declared_in FROM external_systems",
    "findings": "SELECT file_path, biomarker_type, line_start FROM health_findings",
    "security": "SELECT file_path, kind, line_number FROM security_findings",
    "dead": "SELECT file_path, symbol_name, kind FROM dead_code_findings",
}


def _write(repo: Path, files: dict[str, str], message: str) -> None:
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    for args in (["init", "-q"], ["add", "-A", "--", *files], ["commit", "-qm", message]):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@e.x", *args],
            cwd=repo,
            check=True,
            capture_output=True,
        )


def _run(command: str, repo: Path, *args: str) -> None:
    try:
        result = CliRunner().invoke(
            cli, [command, str(repo), "--index-only", "--no-workspace", *args], catch_exceptions=False
        )
    finally:
        release_own_update_lock(repo)
    assert result.exit_code == 0, result.output


def _healthy_rows(repo: Path) -> dict[str, list[tuple]]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
        found = {name: db.execute(query).fetchall() for name, query in _ROWS.items()}
    return {
        name: sorted(
            (row for row in rows if not any("bad/" in str(v) for v in row)), key=repr
        )
        for name, rows in found.items()
    }


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("REPOWISE_DB_URL", "REPOWISE_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("REPOWISE_SKIP_EDITOR_SETUP", "1")
    root = tmp_path / "repo"
    root.mkdir()
    _write(root, _HEALTHY, "healthy")
    return root


def test_bad_files_leave_the_rows_of_the_others_as_they_were(repo: Path) -> None:
    _run("init", repo, "--no-hook")
    alone = _healthy_rows(repo)
    linked = {edge[:2] for edge in alone["edges"]}
    for edge in (
        ("serverless.yml", "src/app.py"),
        ("web/src/page.ts", "web/src/db.ts"),
        ("tests/test_app.py", "tests/conftest.py"),
        ("rs/a/src/lib.rs", "rs/b/src/lib.rs"),
        ("go/shape.go::Shape::Area", "go/square.go::Square::Area"),
    ):
        assert edge in linked
    assert ("src/sum_a.py", "dry_violation") in {row[:2] for row in alone["findings"]}
    assert "java/Find.java" in {row[0] for row in alone["security"]}

    _write(repo, {f"bad/{path}": text for path, text in _BAD.items()}, "bad files")
    _run("update", repo)
    assert _healthy_rows(repo) == alone

    shutil.rmtree(repo / ".repowise")
    _run("init", repo, "--no-hook")
    assert _healthy_rows(repo) == alone
