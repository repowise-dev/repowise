"""Express routers mounted from a static route list by one ``forEach`` serve
under the list's paths; any list or callback that is not fully static mounts
nothing."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.workspace.extractors.http import HttpExtractor

_APP = "const express = require('express');\nconst app = express();\napp.use('/v1', require('./routes'));\n"
_AUTH = "const router = require('express').Router();\nrouter.post('/register', register);\nmodule.exports = router;\n"
_USER = (
    "const router = require('express').Router();\n"
    "router.route('/:userId').get(getUser);\n"
    "module.exports = router;\n"
)
_HEAD = (
    "const express = require('express');\n"
    "const authRoute = require('./auth.route');\n"
    "const userRoute = require('./user.route');\n"
    "const router = express.Router();\n"
)
_LIST = (
    "const defaultRoutes = [\n"
    "  { path: '/auth', route: authRoute },\n"
    "  // routes available only in development mode, won't ship\n"
    "  { path: '/users', route: userRoute },\n"
    "];\n"
)
_MOUNTED = {"/v1/auth/register", "/v1/users/{param}"}
_UNMOUNTED = {"/register", "/{param}"}


def _paths(tmp_path: Path, index_js: str) -> set[str]:
    files = {
        "app.js": _APP,
        "routes/index.js": _HEAD + index_js + "module.exports = router;\n",
        "routes/auth.route.js": _AUTH,
        "routes/user.route.js": _USER,
    }
    for rel, body in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(body, encoding="utf-8")
    return {
        c.meta["path"] for c in HttpExtractor().extract(tmp_path, "api") if c.role == "provider"
    }


@pytest.mark.parametrize(
    "loop",
    [
        # The boilerplate's own shape, guarded like its dev routes.
        "if (env === 'dev') {\n  defaultRoutes.forEach((route) => {\n"
        "    router.use(route.path, route.route);\n  });\n}\n",
        "defaultRoutes.forEach(r => router.use(r.path, r.route));\n",
        "defaultRoutes.forEach(function (r) { router.use(r.path, r.route); });\n",
        "defaultRoutes.forEach(({ path, route }) => router.use(path, route));\n",
        "defaultRoutes.forEach(({ route, path }) => { router.use(path, route) });\n",
    ],
)
def test_a_static_route_list_mounts_each_router_under_its_path(tmp_path: Path, loop: str) -> None:
    assert _paths(tmp_path, _LIST + loop) == _MOUNTED


@pytest.mark.parametrize(
    "index_js",
    [
        # A path that is not a literal refuses the whole list.
        _LIST.replace("'/auth'", "AUTH_PATH")
        + "defaultRoutes.forEach(r => router.use(r.path, r.route));\n",
        # A list that can grow.
        _LIST
        + "defaultRoutes.push({ path: '/x', route: authRoute });\n"
        + "defaultRoutes.forEach(r => router.use(r.path, r.route));\n",
        # A list that can be reassigned.
        _LIST.replace("const", "let")
        + "defaultRoutes.forEach(r => router.use(r.path, r.route));\n",
        # A spread element.
        _LIST.replace("];", "  ...extra,\n];")
        + "defaultRoutes.forEach(r => router.use(r.path, r.route));\n",
        # A callback doing more than the mount.
        _LIST + "defaultRoutes.forEach(r => { log(r); router.use(r.path, r.route); });\n",
        # Arguments that are not the element's own path and route.
        _LIST + "defaultRoutes.forEach(r => router.use('/x' + r.path, r.route));\n",
        # Two receivers that disagree.
        _LIST
        + "const other = express.Router();\n"
        + "defaultRoutes.forEach(r => router.use(r.path, r.route));\n"
        + "defaultRoutes.forEach(r => other.use(r.path, r.route));\n",
        # A commented-out loop mounts nothing.
        _LIST + "// defaultRoutes.forEach(r => router.use(r.path, r.route));\n",
        # A parameter that shadows the list: its forEach is not the list's.
        _LIST
        + "function mountAll(defaultRoutes) {\n"
        + "  defaultRoutes.forEach(r => router.use(r.path, r.route));\n}\n",
        # The literal is not the whole value.
        _LIST.replace("];", "].slice(1);")
        + "defaultRoutes.forEach(r => router.use(r.path, r.route));\n",
        _LIST.replace("];", "]\n  .filter(Boolean);")
        + "defaultRoutes.forEach(r => router.use(r.path, r.route));\n",
    ],
)
def test_a_list_or_loop_that_is_not_fully_static_mounts_nothing(
    tmp_path: Path, index_js: str
) -> None:
    assert _paths(tmp_path, index_js) == _UNMOUNTED
