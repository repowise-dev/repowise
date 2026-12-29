"""Express routers mounted with no path serve at their parent's prefix, and a
router built and mounted in one chain (``Router().use('/api', api)``) is the
router its binding or default export names."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.workspace.extractors.http import HttpExtractor

_ARTICLES = (
    "import { Router } from 'express';\n"
    "const router = Router();\n"
    "router.get('/articles', list);\n"
    "router.post('/articles', create);\n"
    "export default router;\n"
)
_TAGS = "import { Router } from 'express';\nconst router = Router();\nrouter.get('/tags', tags);\nexport default router;\n"


def _paths(tmp_path: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    for rel, body in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(body, encoding="utf-8")
    return {
        (c.meta["method"], c.meta["path"])
        for c in HttpExtractor().extract(tmp_path, "api")
        if c.role == "provider"
    }


@pytest.mark.parametrize(
    "export",
    [
        "export default Router().use('/api', api);\n",
        "const root = Router().use('/api', api);\nexport default root;\n",
        "module.exports = Router().use('/api', api);\n",
    ],
)
def test_routers_mounted_without_a_path_under_a_chained_router(tmp_path: Path, export: str) -> None:
    # The realworld example app's shape: path-less mounts on a router built in a chain.
    routes = (
        "import { Router } from 'express';\n"
        "import articles from './articles';\n"
        "import tags from './tags';\n"
        "const api = Router()\n  .use(tags)\n  .use(articles);\n" + export
    )
    main = "import express from 'express';\nimport routes from './routes/routes';\nconst app = express();\napp.use(routes);\n"
    paths = _paths(
        tmp_path,
        {
            "src/main.ts": main,
            "src/routes/routes.ts": routes,
            "src/routes/articles.ts": _ARTICLES,
            "src/routes/tags.ts": _TAGS,
        },
    )
    assert paths == {("GET", "/api/articles"), ("POST", "/api/articles"), ("GET", "/api/tags")}


def test_a_pathless_mount_composes_with_a_prefixed_parent(tmp_path: Path) -> None:
    app = (
        "const express = require('express');\nconst app = express();\n"
        "const v1 = express.Router();\nv1.use(require('./tags'));\napp.use('/v1', v1);\n"
    )
    tags = "const router = require('express').Router();\nrouter.get('/tags', tags);\nmodule.exports = router;\n"
    assert _paths(tmp_path, {"app.js": app, "tags.js": tags}) == {("GET", "/v1/tags")}


def test_middleware_and_calls_mounted_without_a_path_are_not_routers(tmp_path: Path) -> None:
    app = (
        "const express = require('express');\nconst app = express();\n"
        "function logger(req, res, next) { next(); }\n"
        "app.use(logger);\napp.use(express.json());\napp.use(cors());\n"
        "app.use('/v1', require('./tags'));\n"
    )
    tags = "const router = require('express').Router();\nrouter.get('/tags', tags);\nmodule.exports = router;\n"
    assert _paths(tmp_path, {"app.js": app, "tags.js": tags}) == {("GET", "/v1/tags")}


def test_a_router_mounted_with_and_without_a_path_keeps_its_own_path(tmp_path: Path) -> None:
    # Served at two prefixes: no one prefix is right, so its in-file path stays.
    app = (
        "const express = require('express');\nconst app = express();\n"
        "const tags = require('./tags');\napp.use(tags);\napp.use('/v1', tags);\n"
    )
    tags = "const router = require('express').Router();\nrouter.get('/tags', tags);\nmodule.exports = router;\n"
    assert _paths(tmp_path, {"app.js": app, "tags.js": tags}) == {("GET", "/tags")}


_TAGS_JS = "const router = require('express').Router();\nrouter.get('/tags', tags);\nmodule.exports = router;\n"


def _app(body: str) -> str:
    return "const express = require('express');\nconst app = express();\n" + body


@pytest.mark.parametrize(
    "extra",
    [
        # A test that mounts the router bare is not where it serves.
        {"tags.test.js": _app("app.use(require('./tags'));\n")},
        # Not a router: a plugin registry's use().
        {"ui.js": "import Vue from 'vue';\nimport tags from './tags';\nVue.use(tags);\n"},
        # In a string, not code.
        {"doc.js": _app("const s = \"app.use(require('./tags'))\";\n")},
    ],
)
def test_bare_mounts_that_are_not_the_routers_home_keep_its_prefix(
    tmp_path: Path, extra: dict[str, str]
) -> None:
    files = {"server.js": _app("app.use('/api', require('./tags'));\n"), "tags.js": _TAGS_JS, **extra}
    assert _paths(tmp_path, files) == {("GET", "/api/tags")}


def test_an_in_file_bare_mount_keeps_the_exported_routers_prefix(tmp_path: Path) -> None:
    srv = _app("const router = express.Router();\nrouter.get('/x', x);\napp.use(router);\nmodule.exports = router;\n")
    main = _app("app.use('/v1', require('./srv'));\n")
    assert _paths(tmp_path, {"main.js": main, "srv.js": srv}) == {("GET", "/v1/x")}


def test_a_chain_that_is_not_the_whole_value_binds_nothing(tmp_path: Path) -> None:
    routes = (
        "const { Router } = require('express');\nconst tags = require('./tags');\n"
        "const api = Router().use('/internal', tags) && Router();\nmodule.exports = api;\n"
    )
    main = _app("app.use('/outer', require('./routes'));\n")
    paths = _paths(tmp_path, {"main.js": main, "routes.js": routes, "tags.js": _TAGS_JS})
    assert ("GET", "/outer/internal/tags") not in paths


def test_a_root_mount_adds_no_segment(tmp_path: Path) -> None:
    app = _app("const api = express.Router();\napi.use(require('./tags'));\napp.use('/', api);\n")
    assert _paths(tmp_path, {"app.js": app, "tags.js": _TAGS_JS}) == {("GET", "/tags")}


def test_a_trailing_comma_still_reads_a_bare_mount(tmp_path: Path) -> None:
    app = _app("const tags = require('./tags');\napp.use(tags,);\napp.use('/v1', tags);\n")
    assert _paths(tmp_path, {"app.js": app, "tags.js": _TAGS_JS}) == {("GET", "/tags")}


@pytest.mark.parametrize(
    "dead",
    ['// const users = require("./routes/old");', '/* const users = require("./routes/old"); */'],
)
def test_a_commented_out_require_does_not_replace_the_real_one(tmp_path: Path, dead: str) -> None:
    app = (
        'const users = require("./routes/users");\n' + dead + "\n"
        'app.use("/api/users", users);\n'
    )
    users = "const router = require('express').Router();\nrouter.get('/:id', show);\nmodule.exports = router;\n"
    got = _paths(tmp_path, {"app.js": app, "routes/users.js": users})
    assert got == {("GET", "/api/users/{param}")}
