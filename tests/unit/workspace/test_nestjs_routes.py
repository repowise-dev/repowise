"""NestJS controllers as HTTP providers.

The served path is the global prefix (unless excluded), the URI version, the
controller prefix and the route's own path, in that order. The prefix and the
versioning are declared in the app's bootstrap, usually another file, so every
test here extracts a whole repo.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.workspace.extractors.http import HttpExtractor

_COMMON = "import { Controller, Get, Post, Delete, Version } from '@nestjs/common';\n"


def _write(repo: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return repo


def _routes(repo: Path) -> set[tuple[str, str]]:
    return {
        (c.meta["method"], c.meta["path"])
        for c in HttpExtractor().extract(repo, "api")
        if c.role == "provider" and c.meta.get("framework") == "nestjs"
    }


def _controller(body: str, head: str = "@Controller('cats')") -> str:
    return f"{_COMMON}{head}\nexport class CatsController {{\n{body}\n}}\n"


class TestControllers:
    def test_verbs_under_the_controller_prefix(self, tmp_path: Path) -> None:
        body = (
            "  @Get()\n  findAll() {}\n"
            "  @Get(':id')\n  findOne() {}\n"
            "  @Post()\n  create() {}\n"
            "  @Delete(':id/toys/:toy')\n  remove() {}\n"
        )
        repo = _write(tmp_path, {"src/cats/cats.controller.ts": _controller(body)})
        assert _routes(repo) == {
            ("GET", "/cats"),
            ("GET", "/cats/{param}"),
            ("POST", "/cats"),
            ("DELETE", "/cats/{param}/toys/{param}"),
        }

    def test_path_arrays_object_prefix_and_constants(self, tmp_path: Path) -> None:
        body = "  @Get(['a', PATH])\n  many() {}\n"
        head = "const PATH = 'b';\n@Controller({ path: 'v', host: 'x.io' })"
        repo = _write(tmp_path, {"src/c.controller.ts": _controller(body, head)})
        assert _routes(repo) == {("GET", "/v/a"), ("GET", "/v/b")}

    def test_a_controller_with_no_path_serves_at_the_root(self, tmp_path: Path) -> None:
        body = "  @Get('health')\n  health() {}\n"
        repo = _write(
            tmp_path,
            {
                "a.controller.ts": _controller(body, "@Controller()"),
                "b.controller.ts": _controller(body.replace("health", "ping"), "@Controller({ host: 'h' })"),
            },
        )
        assert _routes(repo) == {("GET", "/health"), ("GET", "/ping")}

    def test_sse_is_a_get_and_all_head_options_are_not_recorded(self, tmp_path: Path) -> None:
        body = "  @Sse('events')\n  s() {}\n  @All('any')\n  a() {}\n  @Head('h')\n  h() {}\n"
        repo = _write(tmp_path, {"c.controller.ts": _controller(body)})
        assert _routes(repo) == {("GET", "/cats/events")}

    def test_stacked_decorators_and_comments_reach_the_handler(self, tmp_path: Path) -> None:
        body = (
            "  @Get(':id')\n  @UseGuards(AuthGuard('jwt'))\n  // cached\n"
            "  @Header('Cache-Control', 'none')\n  async findOne(@Param('id') id: string) {}\n"
        )
        repo = _write(tmp_path, {"c.controller.ts": _controller(body)})
        (row,) = [c for c in HttpExtractor().extract(repo, "api") if c.role == "provider"]
        assert row.meta["handler"] == "CatsController.findOne"
        assert row.line == 4

    def test_an_unreadable_path_is_refused(self, tmp_path: Path) -> None:
        body = "  @Get(routes.one)\n  one() {}\n  @Get('two')\n  two() {}\n"
        repo = _write(
            tmp_path,
            {
                "a.controller.ts": _controller(body),
                "b.controller.ts": _controller("  @Get('x')\n  x() {}\n", "@Controller(prefixFor('b'))"),
            },
        )
        assert _routes(repo) == {("GET", "/cats/two")}

    def test_without_the_nest_import_nothing_is_read(self, tmp_path: Path) -> None:
        text = "@Controller('cats')\nclass C {\n  @Get(':id')\n  one() {}\n}\n"
        repo = _write(tmp_path, {"c.ts": text})
        assert _routes(repo) == set()


class TestGlobalPrefix:
    _MAIN = (
        "import { NestFactory } from '@nestjs/core';\n"
        "async function bootstrap() {\n  const app = await NestFactory.create(AppModule);\n"
        "  app.setGlobalPrefix({args});\n  await app.listen(3000);\n}\n"
    )

    def _app(self, tmp_path: Path, args: str, body: str = "  @Get(':id')\n  one() {}\n") -> Path:
        return _write(
            tmp_path,
            {
                "src/main.ts": self._MAIN.replace("{args}", args),
                "src/cats/cats.controller.ts": _controller(body),
            },
        )

    def test_the_prefix_from_the_bootstrap_file(self, tmp_path: Path) -> None:
        assert _routes(self._app(tmp_path, "'api/v1'")) == {("GET", "/api/v1/cats/{param}")}

    def test_excluded_routes_keep_their_own_path(self, tmp_path: Path) -> None:
        body = "  @Get('health')\n  h() {}\n  @Get(':id')\n  one() {}\n  @Post('health')\n  p() {}\n"
        args = "'api', { exclude: [{ path: 'cats/health', method: RequestMethod.GET }] }"
        assert _routes(self._app(tmp_path, args, body)) == {
            ("GET", "/cats/health"),
            ("GET", "/api/cats/{param}"),
            ("POST", "/api/cats/health"),
        }

    def test_a_wildcard_exclude_covers_everything_below_it(self, tmp_path: Path) -> None:
        body = "  @Get('a')\n  a() {}\n"
        assert _routes(self._app(tmp_path, "'api', { exclude: ['cats/(.*)'] }", body)) == {
            ("GET", "/cats/a")
        }

    def test_an_unread_exclude_list_excludes_nothing(self, tmp_path: Path) -> None:
        assert _routes(self._app(tmp_path, "'api', { exclude: excludePaths }")) == {
            ("GET", "/api/cats/{param}")
        }

    def test_an_unreadable_prefix_refuses_the_app(self, tmp_path: Path) -> None:
        assert _routes(self._app(tmp_path, "config.prefix")) == set()

    def test_each_app_of_a_monorepo_takes_its_own_prefix(self, tmp_path: Path) -> None:
        main = self._MAIN
        repo = _write(
            tmp_path,
            {
                "apps/api/src/main.ts": main.replace("{args}", "'api'"),
                "apps/api/src/cats.controller.ts": _controller("  @Get()\n  a() {}\n"),
                "apps/api-admin/src/main.ts": main.replace("{args}", "'admin'"),
                "apps/api-admin/src/cats.controller.ts": _controller("  @Post()\n  b() {}\n"),
                # A bootstrap of its own with no prefix: nothing inherited.
                "apps/plain/src/main.ts": "const app = await NestFactory.create(M);\n",
                "apps/plain/src/cats.controller.ts": _controller("  @Delete()\n  c() {}\n"),
                # A library shared by apps that disagree is served where this cannot tell.
                "libs/users/src/users.controller.ts": _controller("  @Patch()\n  d() {}\n"),
            },
        )
        assert _routes(repo) == {("GET", "/api/cats"), ("POST", "/admin/cats"), ("DELETE", "/cats")}

    def test_a_library_controller_takes_the_one_apps_prefix(self, tmp_path: Path) -> None:
        repo = _write(
            tmp_path,
            {
                "apps/api/src/main.ts": self._MAIN.replace("{args}", "'api'"),
                "libs/users/src/lib/users.controller.ts": _controller("  @Get()\n  a() {}\n"),
            },
        )
        assert _routes(repo) == {("GET", "/api/cats")}

    def test_two_disagreeing_declarations_refuse_the_app(self, tmp_path: Path) -> None:
        repo = self._app(tmp_path, "'api'")
        _write(repo, {"src/other.ts": "app.setGlobalPrefix('v2');\n"})
        assert _routes(repo) == set()


class TestVersioning:
    def _app(self, tmp_path: Path, versioning: str, controllers: dict[str, str]) -> Path:
        main = f"app.setGlobalPrefix('api');\napp.enableVersioning({versioning});\n"
        return _write(tmp_path, {"src/main.ts": main, **controllers})

    def test_uri_versions_sit_between_the_prefix_and_the_controller(self, tmp_path: Path) -> None:
        body = (
            "  @Get()\n  all() {}\n"
            "  @Version('2')\n  @Get(':id')\n  one() {}\n"
            "  @Get('n')\n  @Version(VERSION_NEUTRAL)\n  n() {}\n"
        )
        head = "@Controller({ path: 'cats', version: ['1', '3'] })"
        repo = self._app(
            tmp_path,
            "{ type: VersioningType.URI }",
            {"src/c.controller.ts": _controller(body, head)},
        )
        assert _routes(repo) == {
            ("GET", "/api/v1/cats"),
            ("GET", "/api/v3/cats"),
            ("GET", "/api/v2/cats/{param}"),
            ("GET", "/api/cats/n"),
        }

    def test_the_default_version_and_a_custom_prefix(self, tmp_path: Path) -> None:
        repo = self._app(
            tmp_path,
            "{ type: VersioningType.URI, prefix: 'version', defaultVersion: '1' }",
            {"src/c.controller.ts": _controller("  @Get()\n  all() {}\n")},
        )
        assert _routes(repo) == {("GET", "/api/version1/cats")}

    def test_a_class_version_decorator(self, tmp_path: Path) -> None:
        text = f"{_COMMON}@Version('4')\n@Controller('cats')\nexport class C {{\n  @Get()\n  a() {{}}\n}}\n"
        repo = self._app(tmp_path, "", {"src/c.controller.ts": text})
        assert _routes(repo) == {("GET", "/api/v4/cats")}

    def test_header_versioning_leaves_paths_alone(self, tmp_path: Path) -> None:
        repo = self._app(
            tmp_path,
            "{ type: VersioningType.HEADER, header: 'X-Version' }",
            {"src/c.controller.ts": _controller("  @Version('2')\n  @Get()\n  a() {}\n")},
        )
        assert _routes(repo) == {("GET", "/api/cats")}


class TestReviewedEdges:
    def test_two_controllers_in_one_file_and_a_commented_route(self, tmp_path: Path) -> None:
        text = (
            f"{_COMMON}@Controller('a')\nexport class A {{\n  // @Get('old')\n  @Get('new')\n  n() {{}}\n}}\n"
            "@Controller('b')\nexport class B {\n  @Get()\n  m() {}\n}\n"
        )
        repo = _write(tmp_path, {"c.controller.ts": text})
        rows = sorted(
            (c.meta["path"], c.meta["handler"])
            for c in HttpExtractor().extract(repo, "api")
            if c.role == "provider"
        )
        assert rows == [("/a/new", "A.n"), ("/b", "B.m")]

    def test_neutral_inside_version_arrays(self, tmp_path: Path) -> None:
        body = "  @Version(['1', VERSION_NEUTRAL])\n  @Get()\n  a() {}\n"
        repo = _write(
            tmp_path,
            {
                "src/main.ts": "app.setGlobalPrefix('api');\napp.enableVersioning({ defaultVersion: [VERSION_NEUTRAL, '2'] });\n",
                "src/c.controller.ts": _controller(body + "  @Get('d')\n  d() {}\n"),
            },
        )
        assert _routes(repo) == {
            ("GET", "/api/v1/cats"),
            ("GET", "/api/cats"),
            ("GET", "/api/cats/d"),
            ("GET", "/api/v2/cats/d"),
        }

    def test_an_unreadable_version_drops_only_its_route(self, tmp_path: Path) -> None:
        body = "  @Version(V)\n  @Get('x')\n  x() {}\n  @Get('y')\n  y() {}\n"
        repo = _write(
            tmp_path,
            {"src/main.ts": "app.enableVersioning({ prefix: false, defaultVersion: '1' });\n", "src/c.controller.ts": _controller(body)},
        )
        assert _routes(repo) == {("GET", "/1/cats/y")}

    def test_versioning_options_in_a_variable_refuse_the_app(self, tmp_path: Path) -> None:
        repo = _write(
            tmp_path,
            {"src/main.ts": "app.enableVersioning(versioningOptions);\n", "src/c.controller.ts": _controller("  @Get()\n  a() {}\n")},
        )
        assert _routes(repo) == set()

    def test_exclude_wildcards_and_methods(self, tmp_path: Path) -> None:
        body = (
            "  @Get()\n  base() {}\n  @Get('x/y')\n  deep() {}\n"
            "  @Post('h')\n  h() {}\n"
        )
        main = "app.setGlobalPrefix('api', { exclude: ['cats/*', { path: 'cats/h', method: RequestMethod.ALL }] });\n"
        repo = _write(tmp_path, {"src/main.ts": main, "src/c.controller.ts": _controller(body)})
        assert _routes(repo) == {("GET", "/api/cats"), ("GET", "/cats/x/y"), ("POST", "/cats/h")}

    def test_a_splat_exclude_covers_the_path_itself(self, tmp_path: Path) -> None:
        main = "app.setGlobalPrefix('api', { exclude: ['cats/{*splat}'] });\n"
        repo = _write(tmp_path, {"src/main.ts": main, "src/c.controller.ts": _controller("  @Get()\n  a() {}\n")})
        assert _routes(repo) == {("GET", "/cats")}

    def test_only_the_disagreeing_app_is_refused(self, tmp_path: Path) -> None:
        repo = _write(
            tmp_path,
            {
                "apps/a/src/main.ts": "app.setGlobalPrefix('api');\n",
                "apps/a/src/other.ts": "app.setGlobalPrefix('v2');\n",
                "apps/a/src/c.controller.ts": _controller("  @Get()\n  a() {}\n"),
                "apps/b/src/main.ts": "app.setGlobalPrefix('b');\n",
                "apps/b/src/c.controller.ts": _controller("  @Post()\n  b() {}\n"),
            },
        )
        assert _routes(repo) == {("POST", "/b/cats")}


def _left_out(repo: Path) -> int:
    stats: dict[str, int] = {}
    HttpExtractor().extract(repo, "api", stats=stats)
    return stats.get("http_provider_unresolved", 0)


_GET = _controller("  @Get()\n  a() {}\n  @Get('b')\n  b() {}\n")


class TestImportedConstants:
    """What the bootstrap or a decorator names in another module."""

    @pytest.mark.parametrize(
        ("main", "module"),
        [
            ("import { PREFIX } from './k';\napp.setGlobalPrefix(PREFIX);\n", "export const PREFIX = 'api';\n"),
            ("import { PREFIX as P } from './k.js';\napp.setGlobalPrefix(`${P}`);\n", "const PREFIX = 'api';\nexport { PREFIX };\n"),
            ("import { K } from './k';\napp.setGlobalPrefix(K.app.prefix);\n", "export const K = { app: { prefix: 'api' } } as const;\n"),
            ("import { K } from 'src/k';\napp.setGlobalPrefix(K.P);\n", "export enum K { P = 'api' }\n"),
            ("import { K } from './k';\nconst p = `${K.A}i`;\napp.setGlobalPrefix(p);\n", "export class K { static readonly A = 'ap'; }\n"),
            ("import K from './k';\napp.setGlobalPrefix(K.P);\n", "const Keys = { P: 'api' };\nexport default Keys;\n"),
            (
                "import { PREFIX } from './k';\n// import { PREFIX } from './old';\napp.setGlobalPrefix(PREFIX);\n",
                "/*\nexport const PREFIX = 'old';\n*/\nexport const PREFIX = 'api'; // was 'v1'\n",
            ),
            (
                "import { PREFIX } from './k';\napp.setGlobalPrefix(PREFIX);\n",
                "const BASE = 'a';\nexport const PREFIX = BASE\n  + `${'pi'}`;\nfunction f() { const other = 'x'; }\n",
            ),
            (
                "import { K } from './k';\nconsole.log(K['P'], Object.keys(K));\napp.setGlobalPrefix(K.P);\n",
                "export const K = Object.freeze({\n  // P: 'old',\n  P: 'api',\n  n: 1,\n  f() {},\n});\n",
            ),
        ],
    )
    def test_a_settled_one_is_read(self, tmp_path: Path, main: str, module: str) -> None:
        repo = _write(tmp_path, {"src/main.ts": main, "src/k.ts": module, "src/c.controller.ts": _GET})
        assert _routes(repo) == {("GET", "/api/cats"), ("GET", "/api/cats/b")}
        assert _left_out(repo) == 0

    @pytest.mark.parametrize("barrel", [False, True])
    def test_one_behind_a_path_alias_is_read(self, tmp_path: Path, barrel: bool) -> None:
        files = {
            "tsconfig.json": '{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["./src/*"]}}}',
            "src/main.ts": "import { P } from '@/config';\napp.setGlobalPrefix(P);\n",
            "src/c.controller.ts": _GET,
        }
        declared = "export const P = 'api';\n"
        if barrel:
            files |= {"src/config/index.ts": "export * from '@/config/app';\n"}
            files |= {"src/config/app.ts": declared}
        else:
            files |= {"src/config.ts": declared}
        repo = _write(tmp_path, files)
        assert _routes(repo) == {("GET", "/api/cats"), ("GET", "/api/cats/b")}
        assert _left_out(repo) == 0

    @pytest.mark.parametrize("first", ["import { P } from './k';", "const P = 'api';"])
    def test_a_parameter_of_its_name_hides_it(self, tmp_path: Path, first: str) -> None:
        main = f"{first}\nfunction setup(app, P) {{\n  app.setGlobalPrefix(P);\n}}\n"
        files = {"src/main.ts": main, "src/k.ts": "export const P = 'api';\n"}
        repo = _write(tmp_path, {**files, "src/c.controller.ts": _GET})
        assert _routes(repo) == set()
        assert _left_out(repo) == 2

    def test_a_package_of_the_same_name_is_not_the_file(self, tmp_path: Path) -> None:
        files = {
            "src/main.ts": "import { P } from 'config';\napp.setGlobalPrefix(P);\n",
            "src/config.ts": "export const P = 'api';\n",
        }
        repo = _write(tmp_path, {**files, "src/c.controller.ts": _GET})
        assert _routes(repo) == set()
        assert _left_out(repo) == 2

    @pytest.mark.parametrize(
        "module",
        [
            "export const PREFIX = process.env.PREFIX || 'api';\n",
            "export const PREFIX = getContextPath('api');\n",
            "export let PREFIX = 'api';\n",
            "const PREFIX = 'api';\n",  # not exported
            "export * from './x';\nexport * from './y';\n",  # two declare it
            "export { PREFIX } from '@org/config';\n",
            "export * from './x';\nexport let PREFIX = 'l';\n",  # its own export wins over the star's
            "export * from './x';\nexport const { PREFIX } = env;\n",
            "export * from './x';\nexport const Q = 1, PREFIX = env.x;\n",
            "export * from './x';\nexport function PREFIX() {}\n",
            "export * from './x';\nexport declare const PREFIX: string;\n",
            "export type * from './x';\n",
            "export * from './x';\nexport * as PREFIX from './y';\n",
            "export const PREFIX = 'api/'\n  + process.env.X;\n",
            "export const PREFIX = 'api'\n  .concat(x);\n",
            "export const PREFIX = { a: 'api' }[env];\n",
            "import { PREFIX } from './x';\nfunction f() { const PREFIX = 'inner'; }\nexport { PREFIX };\n",
        ],
    )
    def test_one_the_source_does_not_settle_is_counted(self, tmp_path: Path, module: str) -> None:
        main = "import { PREFIX } from './k';\napp.enableVersioning({ prefix: `${PREFIX}v`, defaultVersion: '1' });\n"
        repo = _write(
            tmp_path,
            {
                "src/main.ts": main,
                "src/k.ts": module,
                "src/x.ts": "export const PREFIX = 'x';\n",
                "src/y.ts": "export const PREFIX = 'y';\n",
                "src/c.controller.ts": _GET,
                "test/c.controller.ts": _GET,  # no part of what the app serves
            },
        )
        assert _routes(repo) == set()
        assert _left_out(repo) == 2

    @pytest.mark.parametrize(
        ("main", "module"),
        [
            ("", "export const K = { p: 'api' };\nK.p = process.env.P;\n"),
            ("", "export const K = { p: 'api' };\nK['p'] = process.env.P;\n"),
            ("", "export const K = { p: 'api' };\nObject.assign(K, load());\n"),
            ("", "export const K = { p: 'api', ...over };\n"),
            ("", "export const K = { p: 'api', [k]: 'x' };\n"),
            ("", "export const K = { p: 'api' } || x;\n"),
            ("", "export const K = { p: 'api', get p() { return x; } };\n"),
            ("", "export const K = { p: 'api', p };\n"),
            ("", "export const K = { p: 'api' };\nconst c = K;\nc.p = process.env.P;\n"),
            ("", "export const K = { p: 'api' };\n(<any>K).p = process.env.P;\n"),
            ("", "export const K = { p: 'api' };\n[K.p] = f();\n"),
            ("", "export class K { static p = 'api'; static { this.p = process.env.P; } }\n"),
            ("", "export const K = { p: 'api' 'x' };\n"),
            ("merge(K, load());\n", "export const K = { p: 'api' };\n"),
            ("", "export const K = { p: 'api' };\nconst c = K as any;\nc.p = process.env.P;\n"),
            ("", "export const K = { p: 'api' };\nconst L = { K };\nL.K.p = process.env.P;\n"),
            ("", "export const K = { p: 'api' };\nfor (const c of [K]) c.p = process.env.P;\n"),
            ("", "export const K = { p: 'api' };\nK[name] = process.env.P;\n"),
            ("", "export const K = { p: 'api', init() { this.p = process.env.P; } };\n"),
            ("", "export class K { static p = 'api'; static f() { const s = this; s.p = x; } }\n"),
            ("K.p = process.env.P;\n", "export const K = { p: 'api' };\n"),
        ],
    )
    def test_an_object_something_else_may_set_is_not_read(
        self, tmp_path: Path, main: str, module: str
    ) -> None:
        main = f"import {{ K }} from './k';\n{main}app.setGlobalPrefix(K.p);\n"
        repo = _write(tmp_path, {"src/main.ts": main, "src/k.ts": module, "src/c.controller.ts": _GET})
        assert _routes(repo) == set()
        assert _left_out(repo) == 2

    @pytest.mark.parametrize(
        ("use", "settled"),
        [
            ("f(K.app)", False),  # it may write to `K.app.p`
            ("const c = K.app; c.p = x", False),
            ("f(K[name])", False),
            ("Object.values(K).forEach(f)", False),
            ("const c = Object.freeze(K); c.app.p = x", False),
            ("f(K.app.p, K.q)", True),
            ("const c = K.other; c.p = x", True),
            ("K.app.q = x", True),
            ("log(`${K.app.p}` + K.q, typeof K)", True),
        ],
    )
    def test_only_the_members_a_use_can_reach_are_in_doubt(
        self, tmp_path: Path, use: str, settled: bool
    ) -> None:
        module = "export const K = { app: { p: 'api' }, 'app.p': 'other', other: { p: 'b' }, q: 'q' };\n"
        main = f"import {{ K }} from './k';\n{use};\napp.setGlobalPrefix(K.app.p);\n"
        repo = _write(tmp_path, {"src/main.ts": main, "src/k.ts": module, "src/c.controller.ts": _GET})
        assert _left_out(repo) == (0 if settled else 2)
        assert _routes(repo) == ({("GET", "/api/cats"), ("GET", "/api/cats/b")} if settled else set())

    @pytest.mark.parametrize(
        ("use", "settled"), [("registerEnumType(K, { name })", True), ("(K as any).P = x", False)]
    )
    def test_an_enum_handed_on_stays_as_declared(self, tmp_path: Path, use: str, settled: bool) -> None:
        main = f"import {{ K }} from './k';\n{use};\napp.setGlobalPrefix(K.P);\n"
        module = "export enum K { P = 'api' }\nIsEnum(K);\n"
        repo = _write(tmp_path, {"src/main.ts": main, "src/k.ts": module, "src/c.controller.ts": _GET})
        assert _left_out(repo) == (0 if settled else 2)

    def test_an_instance_that_sets_its_own_fields_leaves_the_statics(self, tmp_path: Path) -> None:
        module = "export class K { static P = 'api'; constructor(a) { this.P = a; } }\n"
        main = "import { K } from './k';\napp.setGlobalPrefix(K.P);\n"
        repo = _write(tmp_path, {"src/main.ts": main, "src/k.ts": module, "src/c.controller.ts": _GET})
        assert _left_out(repo) == 0

    @pytest.mark.parametrize(
        "main",
        [
            "function setup(app, P: string) {\n  app.setGlobalPrefix(P);\n}\n",
            "const setup = P => app.setGlobalPrefix(P);\n",
            "const [P] = f();\napp.setGlobalPrefix(P);\n",
            "function setup({ P }) { app.setGlobalPrefix(P); }\n",
        ],
    )
    def test_a_name_the_file_binds_itself_is_not_the_import(self, tmp_path: Path, main: str) -> None:
        files = {"src/main.ts": "import { P } from './k';\n" + main, "src/k.ts": "export const P = 'api';\n"}
        repo = _write(tmp_path, {**files, "src/c.controller.ts": _GET})
        assert _routes(repo) == set()
        assert _left_out(repo) == 2

    @pytest.mark.parametrize("module", ["enum K { A = 'api', P = A }", "class K { static A = 'api'; static P = K.A }"])
    def test_a_member_names_the_one_beside_it(self, tmp_path: Path, module: str) -> None:
        main = "import { K } from './k';\napp.setGlobalPrefix(K.P);\n"
        files = {"src/main.ts": main, "src/k.ts": f"const A = 'outer';\nexport {module}\n"}
        repo = _write(tmp_path, {**files, "src/c.controller.ts": _GET})
        assert _routes(repo) == {("GET", "/api/cats"), ("GET", "/api/cats/b")}

    def test_members_built_from_each_other_do_not_multiply_the_work(self, tmp_path: Path) -> None:
        lines = ["export const K0 = { p: 'a', q: 'b' };\n"]
        lines += [
            f"export const K{n} = {{ p: `${{K{n - 1}.p}}${{K{n - 1}.q}}`, q: K{n - 1}.q }};\n"
            for n in range(1, 30)
        ]
        main = "import { K29 } from './k';\napp.setGlobalPrefix(K29.q);\n"
        repo = _write(tmp_path, {"src/main.ts": main, "src/k.ts": "".join(lines), "src/c.controller.ts": _GET})
        assert _routes(repo) == {("GET", "/b/cats"), ("GET", "/b/cats/b")}

    @pytest.mark.parametrize("spec", [".", "./", "../boot/"])
    def test_a_directory_is_its_index_not_the_file_beside_it(self, tmp_path: Path, spec: str) -> None:
        repo = _write(
            tmp_path,
            {
                "src/boot/main.ts": f"import {{ P }} from '{spec}';\napp.setGlobalPrefix(P);\n",
                "src/boot/index.ts": "export const P = 'api';\n",
                "src/boot.ts": "export const P = 'wrong';\n",
                "src/c.controller.ts": _GET,
            },
        )
        assert _routes(repo) == {("GET", "/api/cats"), ("GET", "/api/cats/b")}

    def test_a_barrel_a_controller_reads_its_path_and_version_through(self, tmp_path: Path) -> None:
        head = "import { V, ROUTES } from '../common';\n@Controller({ path: ROUTES.CATS, version: V.TWO })"
        repo = _write(
            tmp_path,
            {
                "src/main.ts": "app.enableVersioning();\n",
                "src/common/index.ts": "export * from './other';\nexport { V } from './v';\nexport * from './routes';\n"
                    "export * from './again';\n",
                # A second barrel over the same module, and back to the first.
                "src/common/again.ts": "export * from './routes';\nexport * from './index';\n",
                "src/common/other.ts": "export const OTHER = 1;\n",
                "src/common/v.ts": "export enum V { ONE = '1', TWO = '2' }\n",
                "src/common/routes.ts": "export const ROUTES = { CATS: 'cats' };\n",
                "src/cats/c.controller.ts": _controller("  @Get()\n  a() {}\n", head),
            },
        )
        assert _routes(repo) == {("GET", "/v2/cats")}


def test_a_declared_mount_two_files_disagree_on_reads_as_ambiguous() -> None:
    from repowise.core.workspace.extractors.http.mounts import (
        declare_mount,
        declared_mount,
        merge_mount_maps,
    )

    merged = merge_mount_maps([declare_mount("k", "a"), declare_mount("k", "b"), declare_mount("j", None)])
    assert declared_mount(merged, "k") == (True, None)
    assert declared_mount(merged, "j") == (True, None)
    assert declared_mount(merge_mount_maps([declare_mount("k", "a")]), "k") == (True, "a")
    assert declared_mount(merged, "other") == (False, None)
