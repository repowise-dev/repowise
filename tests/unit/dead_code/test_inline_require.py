"""A file that is only required inside an expression is used."""

from __future__ import annotations

from pathlib import Path

from tests.unit.dead_code.test_text_loads import _dead


def test_files_required_inside_an_expression_are_reachable(tmp_path: Path) -> None:
    files = {
        "package.json": '{"name": "app", "main": "index.js"}',
        "index.js": (
            "const app = {};\n"
            "require('./lib/called')(app);\n"
            "require('./lib/started').start();\n"
            "app.parts = [require('./lib/listed')];\n"
            "module.exports = app;\n"
        ),
        **{
            f"lib/{name}.js": f"module.exports = function {name}(app) {{ app.{name} = 1; }};\n"
            for name in ("called", "started", "listed", "lost")
        },
    }
    dead = _dead(tmp_path, files)
    assert {d for d in dead if "::" not in d} == {"lib/lost.js"}
