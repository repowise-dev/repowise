"""A call to the local machine keeps its link when other files equal the one that serves it.

Equal bytes, or a shared manifest, do not say which file runs. A rule that
drops copies of a route file has to keep each of these.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from repowise.core.workspace.repo_contracts import (
    repo_contracts_path,
    run_repo_contract_extraction,
)
from tests.unit.workspace._repo_index import store_units

EXPRESS = "const app = require('express')();\napp.get('/api/hook', run);\napp.listen(4000);\n"
NEXT = "export async function GET() { return Response.json({}) }\n"
FLASK = (
    "from flask import Flask\napp = Flask(__name__)\n\n@app.get('/info')\ndef info(): return {}\n"
)


@pytest.mark.parametrize(
    ("called", "server", "files"),
    [
        (
            "/api/hook",
            "api/src/server.js",
            {"api/src/server.js": EXPRESS, "api/templates/basic/server.js": EXPRESS},
        ),
        (
            "/v1/items",
            "api/app/api/v1/items/route.ts",
            {
                "api/next.config.js": "module.exports = {}\n",
                **{f"api/app/api/{v}/items/route.ts": NEXT for v in ("v1", "v2")},
            },
        ),
        (
            "/info",
            "api/orders/app.py",
            {
                **{f"api/{name}/app.py": FLASK for name in ("orders", "users")},
                **{f"api/{name}/setup.py": f"# {name}\n" for name in ("orders", "users")},
            },
        ),
    ],
    ids=["a template equals the server", "two versions of a route", "apps marked by setup.py"],
)
def test_the_file_that_serves_a_local_call_keeps_its_link(
    tmp_path: Path, called: str, server: str, files: dict[str, str]
) -> None:
    repo = tmp_path / "shop"
    files = {
        "api/package.json": "{}",
        "web/package.json": "{}",
        "web/call.js": f"export const load = () => fetch('http://localhost:4000{called}');\n",
        **files,
    }
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    asyncio.run(store_units(repo))
    asyncio.run(run_repo_contract_extraction(repo))
    stored = json.loads(repo_contracts_path(repo).read_text(encoding="utf-8"))
    assert server in {link["provider_file"] for link in stored["contract_links"]}
