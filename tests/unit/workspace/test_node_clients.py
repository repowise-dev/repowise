"""axios, ky, got and ofetch consumers, directly and through instances with a base.

An instance is usually created in one module and called from many, so every
test here extracts a whole repo: the base travels with the instance's export.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.workspace.extractors.http import HttpExtractor
from repowise.core.workspace.matching import match_contracts


def _write(repo: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return repo


def _calls(repo: Path) -> set[tuple[str, str, str, str]]:
    return {
        (c.meta["client"], c.meta["method"], c.meta["path"], c.meta.get("base_token", ""))
        for c in HttpExtractor().extract(repo, "web")
        if c.role == "consumer"
    }


class TestDirectCalls:
    def test_axios_verbs_config_and_folded_urls(self, tmp_path: Path) -> None:
        text = (
            "import axios from 'axios';\n"
            "const USERS = '/api/users';\n"
            "axios.post('/api/tickets/refund', body);\n"
            "axios.get<User[]>(USERS);\n"
            "axios.delete(`${USERS}/${id}`);\n"
            "axios({ url: '/api/orders', method: 'put' });\n"
            "axios.request({ url: '/api/sync', method: 'POST' });\n"
            "axios('/api/ping');\n"
        )
        assert _calls(_write(tmp_path, {"a.ts": text})) == {
            ("axios", "POST", "/api/tickets/refund", ""),
            ("axios", "GET", "/api/users", ""),
            ("axios", "DELETE", "/api/users/{param}", ""),
            ("axios", "PUT", "/api/orders", ""),
            ("axios", "POST", "/api/sync", ""),
            ("axios", "GET", "/api/ping", ""),
        }

    def test_a_comment_in_the_options_keeps_the_verb(self, tmp_path: Path) -> None:
        # An apostrophe in a comment opened a string the argument scan never closed,
        # and a comment in front of ``method`` hid the verb behind it.
        text = (
            "import axios from 'axios';\n"
            "export function del(id) {\n"
            "  return axios('/orders', { // don't cache\n"
            "    method: 'DELETE',\n"
            "  });\n"
            "}\n"
            "export function del2(id) {\n"
            "  return axios('/orders2', { // no cache\n"
            "    method: 'DELETE',\n"
            "  });\n"
            "}\n"
        )
        assert _calls(_write(tmp_path, {"a.ts": text})) == {
            ("axios", "DELETE", "/orders", ""),
            ("axios", "DELETE", "/orders2", ""),
        }

    def test_a_comment_in_the_factory_options_keeps_the_base(self, tmp_path: Path) -> None:
        # The same comment blind spot sat on the factory's own arguments, which
        # took the instance's base URL with it.
        text = (
            "import axios from 'axios';\n"
            "const client = axios.create({ // base path\n"
            "  baseURL: '/v2'\n"
            "});\n"
            "client('/orders', { // don't cache\n"
            "  method: 'DELETE',\n"
            "});\n"
            "client.get('/reports');\n"
        )
        assert _calls(_write(tmp_path, {"a.ts": text})) == {
            ("axios", "DELETE", "/v2/orders", ""),
            ("axios", "GET", "/v2/reports", ""),
        }

    def test_ky_and_got_need_their_import(self, tmp_path: Path) -> None:
        text = (
            "import ky from 'ky';\nimport got from 'got';\n"
            "ky.post('/api/a');\nky('/api/b', { method: 'patch' });\ngot.delete('/api/c');\n"
        )
        repo = _write(tmp_path, {"a.ts": text, "b.ts": "ky.post('/api/x');\ngot('/api/y');\n"})
        assert _calls(repo) == {
            ("ky", "POST", "/api/a", ""),
            ("ky", "PATCH", "/api/b", ""),
            ("got", "DELETE", "/api/c", ""),
        }

    def test_a_direct_ofetch_call_is_read_once(self, tmp_path: Path) -> None:
        text = "import { ofetch } from 'ofetch';\nofetch('/api/a');\n"
        assert _calls(_write(tmp_path, {"a.ts": text})) == {("fetch", "GET", "/api/a", "")}


class TestInstances:
    _HTTP = (
        "import axios from 'axios';\n"
        "export const api = axios.create({ baseURL: '/api/v2' });\n"
        "export const remote = axios.create({ baseURL: process.env.API_URL });\n"
        "const internal = axios.create({ baseURL: 'http://svc:8000/internal' });\n"
        "export { internal as svc };\n"
        "export default api;\n"
    )

    def test_a_base_composes_in_the_creating_file(self, tmp_path: Path) -> None:
        text = self._HTTP + "api.get('/users');\ninternal.post('jobs');\n"
        assert _calls(_write(tmp_path, {"src/lib/http.ts": text})) == {
            ("axios", "GET", "/api/v2/users", ""),
            ("axios", "POST", "/internal/jobs", ""),
        }

    def test_named_aliased_and_default_imports(self, tmp_path: Path) -> None:
        caller = (
            "import http, { remote as r, svc } from '@/lib/http';\n"
            "export const a = () => http.get(`/users/${id}`);\n"
            "export const b = () => r.post('orders');\n"
            "export const c = () => svc.delete('/jobs/1');\n"
        )
        repo = _write(tmp_path, {"src/lib/http.ts": self._HTTP, "src/api/users.ts": caller})
        assert _calls(repo) == {
            ("axios", "GET", "/api/v2/users/{param}", ""),
            ("axios", "POST", "/orders", "API_URL"),
            ("axios", "DELETE", "/internal/jobs/1", ""),
        }

    def test_a_default_export_from_an_index_module(self, tmp_path: Path) -> None:
        index = "import ky from 'ky';\nexport default ky.create({ prefixUrl: '/api' });\n"
        caller = "import client from '../client';\nclient.get('things');\n"
        repo = _write(tmp_path, {"src/client/index.ts": index, "src/pages/p.ts": caller})
        assert _calls(repo) == {("ky", "GET", "/api/things", "")}

    def test_a_base_built_from_scheme_and_host_placeholders(self, tmp_path: Path) -> None:
        http = (
            "import axios from 'axios';\n"
            "export const api = axios.create({\n"
            "  baseURL: `${window.location.protocol}//"
            "${import.meta.env.VITE_BACKEND_HOST || window?.location.host}`,\n"
            "});\n"
        )
        caller = (
            "import { api } from './http';\n"
            'export const a = () => api.get<unknown>("/api/keys");\n'
            "export const b = () => api.post<R>(`/api/conversations/${id}/start`, {});\n"
        )
        repo = _write(tmp_path, {"src/api/http.ts": http, "src/api/keys.ts": caller})
        assert _calls(repo) == {
            ("axios", "GET", "/api/keys", "VITE_BACKEND_HOST"),
            ("axios", "POST", "/api/conversations/{param}/start", "VITE_BACKEND_HOST"),
        }

    _CLIENT = (
        "import axios from 'axios';\nimport { ENDPOINT as host } from './config';\n"
        "const apiBase = host ? `${host}/shop/api` : '/shop/api';\n"
        "const client = axios.create({ baseURL: apiBase });\nexport default client;\n"
    )

    def test_a_base_that_is_a_condition_on_an_imported_setting(self, tmp_path: Path) -> None:
        files = {
            "package.json": "{}",
            "src/config/env.ts": "const ENDPOINT = process.env.API ?? '';\nexport { ENDPOINT };\n",
            "src/config/index.ts": "export { ENDPOINT } from './env';\n",
            "src/lib/client.ts": self._CLIENT.replace("'./", "'@/") + "client.get('/health');\n",
            "src/orders.ts": "import client from '@/lib/client';\nclient.get('/orders');\n",
        }
        assert _calls(_write(tmp_path, files)) == {
            ("axios", "GET", "/shop/api/health", "API"),
            ("axios", "GET", "/shop/api/orders", "API"),
        }

    def test_a_barrel_followed_client_keeps_its_imported_setting(self, tmp_path: Path) -> None:
        files = {
            "package.json": "{}",
            "src/config/env.ts": "const ENDPOINT = process.env.API ?? '';\nexport { ENDPOINT };\n",
            "src/config/index.ts": "export { ENDPOINT } from './env';\n",
            "src/lib/client.ts": self._CLIENT.replace("'./", "'@/"),
            "src/lib/index.ts": "export { default as client } from './client';\n",
            "src/orders.ts": "import { client } from '@/lib';\nclient.get('/orders');\n",
        }
        assert _calls(_write(tmp_path, files)) == {
            ("axios", "GET", "/shop/api/orders", "API"),
        }

    def test_two_apps_with_one_client_module_each_read_their_own_setting(
        self, tmp_path: Path
    ) -> None:
        files = {}
        for app in "ab":
            host = f"const host = process.env.{app.upper()}_URL;\n"
            imported = "import { ENDPOINT as host } from './config';\n"
            files[f"{app}/lib/client.ts"] = self._CLIENT.replace(imported, host)
            files[f"{app}/orders.ts"] = "import c from './lib/client';\nc.get('/orders');\n"
        assert _calls(_write(tmp_path, files)) == {
            ("axios", "GET", "/shop/api/orders", "A_URL"),
            ("axios", "GET", "/shop/api/orders", "B_URL"),
        }

    def test_a_base_on_an_imported_setting_in_the_file_of_the_call(self, tmp_path: Path) -> None:
        text = (
            "import axios from 'axios';\nimport { ENDPOINT } from './config';\n"
            "const shop = axios.create({ baseURL: `${ENDPOINT}/shop` });\nshop.get('/orders');\n"
            "const carts = axios.create({ baseURL: ENDPOINT });\ncarts.get('/carts');\n"
            "axios.get('/items', { baseURL: ENDPOINT ? `${ENDPOINT}/shop` : '/shop' });\n"
        )
        files = {"config.ts": "export const ENDPOINT = process.env.API_ENDPOINT;\n", "a.ts": text}
        assert _calls(_write(tmp_path, files)) == {
            ("axios", "GET", "/shop/orders", "API_ENDPOINT"),
            ("axios", "GET", "/carts", "API_ENDPOINT"),
            ("axios", "GET", "/shop/items", "API_ENDPOINT"),
        }

    def test_a_condition_on_an_imported_url_keeps_its_name(self, tmp_path: Path) -> None:
        files = {
            "config.ts": "export const ENDPOINT = 'https://h.example.com';\n",
            "client.ts": self._CLIENT + "client.get('/own');\n",
            "orders.ts": "import c from './client';\nc.get('/orders');\n",
        }
        assert _calls(_write(tmp_path, files)) == {
            ("axios", "GET", "/orders", "apiBase"),
            ("axios", "GET", "/own", "apiBase"),
        }

    def test_got_extend_ofetch_create_and_class_fields(self, tmp_path: Path) -> None:
        text = (
            "import got from 'got';\nimport { ofetch } from 'ofetch';\n"
            "const g = got.extend({ prefixUrl: 'https://billing.internal/v1' });\n"
            "const f = ofetch.create({ baseURL: '/api' });\n"
            "g.post('invoices');\nf('/carts', { method: 'DELETE' });\n"
            "class Svc {\n  private http = axios.create({ baseURL: '/svc' });\n"
            "  run() { return this.http.get('/run'); }\n}\n"
        )
        assert _calls(_write(tmp_path, {"a.ts": text})) == {
            ("got", "POST", "/v1/invoices", ""),
            ("ofetch", "DELETE", "/api/carts", ""),
            ("axios", "GET", "/svc/run", ""),
        }

    def test_an_instance_call_is_not_also_a_wrapper_call(self, tmp_path: Path) -> None:
        text = "import axios from 'axios';\nconst apiClient = axios.create({ baseURL: '/api' });\napiClient('/users');\n"
        assert _calls(_write(tmp_path, {"a.ts": text})) == {("axios", "GET", "/api/users", "")}

    def test_exported_function_returning_axios_instance(self, tmp_path: Path) -> None:
        api_mod = (
            "import axios from 'axios';\n"
            "export default function api() { return axios.create({ baseURL: '/' }); }\n"
        )
        caller = (
            "import api from './api';\n"
            "api().get('/api/v1/accounts');\n"
            "api().post('/api/v1/posts', body);\n"
        )
        repo = _write(tmp_path, {"src/api.ts": api_mod, "src/caller.ts": caller})
        assert _calls(repo) == {
            ("axios", "GET", "/api/v1/accounts", ""),
            ("axios", "POST", "/api/v1/posts", ""),
        }

    def test_two_instances_exported_under_one_name_are_neither(self, tmp_path: Path) -> None:
        make = "import axios from 'axios';\nexport const api = axios.create({{ baseURL: '{}' }});\n"
        repo = _write(
            tmp_path,
            {
                "a/http.ts": make.format("/a"),
                "b/http.ts": make.format("/b"),
                "c.ts": "import { api } from './a/http';\napi.get('/users');\n",
                "d/client.ts": make.format("/d"),
                "e.ts": "import { api } from './d/client';\napi.get('/users');\n",
            },
        )
        assert _calls(repo) == {("axios", "GET", "/d/users", "")}

    def test_an_instance_re_exported_by_a_barrel_is_followed(self, tmp_path: Path) -> None:
        client = (
            "import axios from 'axios';\nexport const api = axios.create({ baseURL: '/v2' });\n"
        )
        files = {
            "web/client.ts": client,
            "web/index.ts": "export { api } from './client';\n",
            "web/aliased.ts": "export { api as client } from './client';\n",
            "web/star.ts": "export * from './client';\n",
            "web/direct.ts": "import { api } from './client';\napi.get('/direct');\n",
            "web/use-named.ts": "import { api } from './index';\napi.get('/named');\n",
            "web/use-alias.ts": "import { client } from './aliased';\nclient.get('/aliased');\n",
            "web/use-star.ts": "import { api } from './star';\napi.get('/star');\n",
        }
        assert _calls(_write(tmp_path, files)) == {
            ("axios", "GET", "/v2/direct", ""),
            ("axios", "GET", "/v2/named", ""),
            ("axios", "GET", "/v2/aliased", ""),
            ("axios", "GET", "/v2/star", ""),
        }

    @pytest.mark.parametrize(
        "inactive",
        [
            "// {}",
            "/* {} */",
            'export const text = "{}";',
            "export const text = `{}`;",
            "export const text = '{}';",
        ],
    )
    @pytest.mark.parametrize(
        ("live_export", "disabled_export"),
        [
            ("export { api } from './client';", "export { api } from './old';"),
            ("export * from './client';", "export * from './old';"),
            ("export * from './client';", "export { api } from './old';"),
            ("export * from './client';", "export const api = { get() {} };"),
            ("export * from './client';", "export { other as api };"),
        ],
    )
    def test_inactive_barrel_exports_do_not_change_client_resolution(
        self, tmp_path: Path, inactive: str, live_export: str, disabled_export: str
    ) -> None:
        make = "import axios from 'axios';\nexport const api = axios.create({{ baseURL: '{}' }});\n"
        files = {
            "web/client.ts": make.format("/v2"),
            "web/old.ts": make.format("/v1"),
            "web/index.ts": live_export
            + "\n"
            + inactive.format(
                disabled_export.replace("'", '"')
                if inactive == "export const text = '{}';"
                else disabled_export
            )
            + "\n",
            "web/use.ts": "import { api } from './index';\napi.get('/orders');\n",
        }
        assert _calls(_write(tmp_path, files)) == {("axios", "GET", "/v2/orders", "")}

    def test_a_package_index_barrel_reaches_the_instance_with_the_bare_spec(
        self, tmp_path: Path
    ) -> None:
        files = {
            "src/api/client.ts": (
                "import axios from 'axios';\nexport const api = axios.create({ baseURL: '/api' });\n"
            ),
            "src/api/index.ts": "export { api as client } from './client';\n",
            "src/pages/use.ts": "import { client } from '@/api';\nclient.get('/users');\n",
        }
        assert _calls(_write(tmp_path, files)) == {("axios", "GET", "/api/users", "")}

    def test_a_diamond_star_reexport_resolves_to_its_one_origin(self, tmp_path: Path) -> None:
        client = (
            "import axios from 'axios';\nexport const api = axios.create({ baseURL: '/v2' });\n"
        )
        files = {
            "web/shared.ts": client,
            "web/b.ts": "export { api } from './shared';\n",
            "web/c.ts": "export { api } from './shared';\n",
            "web/index.ts": "export * from './b';\nexport * from './c';\n",
            "web/use.ts": "import { api } from './index';\napi.get('/users');\n",
        }
        assert _calls(_write(tmp_path, files)) == {("axios", "GET", "/v2/users", "")}

    def test_a_local_non_client_export_shadows_a_star_reexport(self, tmp_path: Path) -> None:
        files = {
            "web/client.ts": (
                "import axios from 'axios';\n"
                "export const api = axios.create({ baseURL: '/v2' });\n"
                "export const other = axios.create({ baseURL: '/v3' });\n"
            ),
            "web/index.ts": (
                "export const api = { get() { return null; } };\nexport * from './client';\n"
            ),
            "web/use-local.ts": "import { api } from './index';\napi.get('/users');\n",
            "web/use-star.ts": "import { other } from './index';\nother.get('/other');\n",
        }
        assert _calls(_write(tmp_path, files)) == {("axios", "GET", "/v3/other", "")}

    @pytest.mark.parametrize("star", ["", "export * from './shared';\n"])
    @pytest.mark.parametrize(
        "local_export",
        ["export const api = x.build();", "const local = x.build();\nexport { local as api };"],
    )
    def test_a_non_client_export_does_not_shadow_another_files_client(
        self, tmp_path: Path, star: str, local_export: str
    ) -> None:
        files = {
            "a/client.ts": (
                "import axios from 'axios';\n"
                "export const api = axios.create({ baseURL: '/api/v2' });\n"
            ),
            "a/use.ts": "import { api } from './client';\napi.get('/users');\n",
            "b/client.ts": "import x from 'y';\n" + star + local_export + "\n",
            "b/shared.ts": (
                "import axios from 'axios';\n"
                "export const api = axios.create({ baseURL: '/old' });\n"
            ),
            "b/use.ts": "import { api } from './client';\napi.get('/not-http');\n",
        }
        assert _calls(_write(tmp_path, files)) == {("axios", "GET", "/api/v2/users", "")}

    def test_a_local_client_still_shadows_a_star_reexport(self, tmp_path: Path) -> None:
        files = {
            "web/shared.ts": (
                "import axios from 'axios';\n"
                "export const api = axios.create({ baseURL: '/old' });\n"
            ),
            "web/index.ts": (
                "import axios from 'axios';\nexport * from './shared';\n"
                "export const api = axios.create({ baseURL: '/new' });\n"
            ),
            "web/use.ts": "import { api } from './index';\napi.get('/users');\n",
        }
        assert _calls(_write(tmp_path, files)) == {("axios", "GET", "/new/users", "")}

    def test_star_reexports_of_one_name_from_two_modules_are_ambiguous(
        self, tmp_path: Path
    ) -> None:
        make = "import axios from 'axios';\nexport const api = axios.create({{ baseURL: '{}' }});\n"
        files = {
            "a/client.ts": make.format("/a"),
            "b/client.ts": make.format("/b"),
            "index.ts": "export * from './a/client';\nexport * from './b/client';\n",
            "use.ts": "import { api } from './index';\napi.get('/users');\n",
        }
        assert _calls(_write(tmp_path, files)) == set()

    def test_a_relative_path_without_a_base_and_non_calls_are_skipped(self, tmp_path: Path) -> None:
        text = (
            "import axios from 'axios';\nconst api = axios.create({ timeout: 5 });\n"
            "api.get('users');\napi.interceptors.request.use(fn);\naxios.defaults.baseURL = '/x';\n"
            "axios.get('/api/ok');\n"
        )
        assert _calls(_write(tmp_path, {"a.ts": text})) == {("axios", "GET", "/api/ok", "")}


def test_an_instance_call_links_to_a_nest_controller(tmp_path: Path) -> None:
    api = _write(
        tmp_path / "api",
        {
            "src/main.ts": "app.setGlobalPrefix('api');\n",
            "src/users.controller.ts": (
                "import { Controller, Get } from '@nestjs/common';\n"
                "@Controller('users')\nexport class UsersController {\n  @Get(':id')\n  one() {}\n}\n"
            ),
        },
    )
    web = _write(
        tmp_path / "web",
        {
            "src/http.ts": "import axios from 'axios';\nexport const api = axios.create({ baseURL: '/api' });\n",
            "src/users.ts": "import { api } from './http';\napi.get(`/users/${id}`);\n",
        },
    )
    contracts = HttpExtractor().extract(api, "api") + HttpExtractor().extract(web, "web")
    links = {
        (link.provider_repo, link.consumer_repo, link.contract_id)
        for link in match_contracts(contracts)
    }
    assert links == {("api", "web", "http::GET::/api/users/{param}")}


class TestReviewedEdges:
    _HTTP = "import axios from 'axios';\nexport default axios.create({ baseURL: '/api' });\nexport const client = axios.create({ baseURL: '/c' });\n"

    def test_package_imports_and_other_modules_are_not_instances(self, tmp_path: Path) -> None:
        repo = _write(
            tmp_path,
            {
                "src/lib/http.ts": self._HTTP,
                "src/server.ts": "import http from 'http';\nimport { client } from './redis';\nhttp.get('/health');\nclient.get('/x');\n",
                "src/ok.ts": "import http from './lib/http';\nhttp.get('/users');\n",
            },
        )
        assert sorted(_calls(repo)) == [("axios", "GET", "/api/users", "")]

    def test_global_and_injected_axios(self, tmp_path: Path) -> None:
        text = "window.axios.get('/api/users');\nthis.$axios.get('/api/items');\nVue.axios.post('/api/v');\nfoo.axios.get('/nope');\n"
        assert _calls(_write(tmp_path, {"a.js": text})) == {
            ("axios", "GET", "/api/users", ""),
            ("axios", "GET", "/api/items", ""),
            ("axios", "POST", "/api/v", ""),
        }

    def test_dollar_and_fetch_named_instances_are_read_once(self, tmp_path: Path) -> None:
        text = (
            "import { ofetch } from 'ofetch';\nimport axios from 'axios';\n"
            "export const $api = ofetch.create({ baseURL: '/api' });\n"
            "const apifetch = ofetch.create({ baseURL: '/f' });\n"
            "const $http = axios.create({ baseURL: '/h' });\n"
            "$api('/users');\napifetch('/x');\n$http('/y');\n"
        )
        rows = [
            (c.meta["client"], c.meta["path"])
            for c in HttpExtractor().extract(_write(tmp_path, {"a.ts": text}), "web")
            if c.role == "consumer"
        ]
        assert sorted(rows) == [("axios", "/h/y"), ("ofetch", "/api/users"), ("ofetch", "/f/x")]

    def test_factories_each_library_has(self, tmp_path: Path) -> None:
        text = (
            "import axios from 'axios';\nimport ky from 'ky';\nimport got from 'got';\n"
            "const a = axios.extend({ baseURL: '/a' });\nconst g = got.create({ prefixUrl: '/g' });\n"
            "const k = ky.extend({ prefixUrl: '/k' });\n"
            "a.get('/1');\ng.get('2');\nk.get('3');\nk.request({ url: '/4' });\n"
        )
        assert _calls(_write(tmp_path, {"a.ts": text})) == {("ky", "GET", "/k/3", "")}

    def test_an_instance_extended_from_an_import_keeps_its_base(self, tmp_path: Path) -> None:
        repo = _write(
            tmp_path,
            {
                "src/http.js": "const axios = require('axios');\nconst api = axios.create({ baseURL: '/api' });\nexport { api as default };\n",
                "src/b.ts": "import api from './http';\nconst slow = api.create({ timeout: 5 });\nslow.get('/users');\napi.get('https://ext.io/x');\n",
            },
        )
        assert _calls(repo) == {("axios", "GET", "/api/users", ""), ("axios", "GET", "/x", "")}

    def test_an_ofetch_instance_has_no_verb_methods(self, tmp_path: Path) -> None:
        text = "import { ofetch } from 'ofetch';\nconst f = ofetch.create({ baseURL: '/api' });\nf.get('/x');\nf('/y');\n"
        assert _calls(_write(tmp_path, {"a.ts": text})) == {("ofetch", "GET", "/api/y", "")}


def test_a_base_in_the_calls_own_options_wins(tmp_path: Path) -> None:
    text = (
        "import axios from 'axios';\nconst api = axios.create({ baseURL: '/api' });\n"
        "axios.get<T>('/ui-settings', { baseURL: this.getBaseUrl() });\n"
        "api.post('/jobs', body, { baseURL: '/v2' });\napi.get('/users', { timeout: 5 });\n"
    )
    assert _calls(_write(tmp_path, {"a.ts": text})) == {
        ("axios", "GET", "/ui-settings", "getBaseUrl"),
        ("axios", "POST", "/v2/jobs", ""),
        ("axios", "GET", "/api/users", ""),
    }


def test_an_axios_call_folds_a_class_field(tmp_path: Path) -> None:
    text = (
        "import axios from 'axios';\nexport class S {\n  private base = '/api/v1';\n"
        "  a() { return axios.get(`${this.base}/users`); }\n}\n"
    )
    assert _calls(_write(tmp_path, {"a.ts": text})) == {("axios", "GET", "/api/v1/users", "")}


def test_an_instance_verb_with_a_method_option_is_not_a_wrapper_row(tmp_path: Path) -> None:
    text = (
        "import axios from 'axios';\nconst api = axios.create({ baseURL: '/api' });\n"
        "api.post('/pay', { method: 'card' });\n"
    )
    rows = [
        c
        for c in HttpExtractor().extract(_write(tmp_path, {"a.ts": text}), "web")
        if c.role == "consumer"
    ]
    assert [(c.meta["client"], c.contract_id) for c in rows] == [("axios", "http::POST::/api/pay")]


class TestRequestSuperagentNeedleAndHttp:
    def test_request_by_url_options_and_verbs(self, tmp_path: Path) -> None:
        text = (
            "var express = require('express')\n"
            "  , request = require('request')\n"
            "app.get('/cart', function (req, res) {\n"
            "  request(base + '/' + custId + '/items', function (e, r, b) {});\n"
            "});\n"
            "app.delete('/cart', function (req, res) {\n"
            "  var options = {\n    uri: base + '/' + custId,\n    method: 'DELETE'\n  };\n"
            "  request(options, function (e, r, b) {});\n"
            "});\n"
            "app.post('/cart', function (req, res) {\n"
            "  var options = { uri: base + '/items/' + req.body.id.toString(), method: 'POST' };\n"
            "  request(options, cb);\n"
            "});\n"
            "request.put('/api/sizes', cb);\n"
        )
        assert _calls(_write(tmp_path, {"api/cart.js": text})) == {
            ("request", "GET", "/{param}/items", "base"),
            ("request", "POST", "/items/{param}", "base"),
            ("request", "PUT", "/api/sizes", ""),
        }

    def test_a_local_from_a_closed_block_or_reassigned_is_not_read(self, tmp_path: Path) -> None:
        text = (
            "const request = require('request');\n"
            "function a() { var options = { uri: '/api/a' };\n}\n"
            "function b(options) { request(options, cb); }\n"
            "function c() { var url = '/api/c';\n  url = next;\n  request(url, cb); }\n"
        )
        assert _calls(_write(tmp_path, {"a.js": text})) == set()

    def test_the_base_comes_from_a_required_module_exports(self, tmp_path: Path) -> None:
        endpoints = (
            "var util = require('util');\nvar domain = '';\n"
            "module.exports = {\n"
            "  cartsUrl: util.format('http://carts%s/carts', domain),\n"
            "  ordersUrl: 'http://orders',\n"
            "};\n"
        )
        cart = (
            "var request = require('request'), endpoints = require('../endpoints');\n"
            "request(endpoints.cartsUrl + '/' + custId + '/items', cb);\n"
            "request.post(endpoints.ordersUrl + '/orders', cb);\n"
        )
        repo = _write(tmp_path, {"api/endpoints.js": endpoints, "api/cart/index.js": cart})
        assert _calls(repo) == {
            ("request", "GET", "/carts/{param}/items", ""),
            ("request", "POST", "/orders", ""),
        }

    _OF = "module.exports = {{ {} }};\n".format
    _E = "api: process.env.BILLING"
    _ENV, _NESTED, _LOCAL = _OF(_E), _OF("a: { " + _E + " }"), _OF("api: 'http://localhost:9'")

    @pytest.mark.parametrize(
        ("files", "member", "token"),
        [
            ({"cfg.js": _ENV}, "api", "BILLING"),
            ({"cfg.js": _OF("api: process.env['BILLING']")}, "api", "BILLING"),
            ({"cfg.js": _NESTED}, "a.api", "BILLING"),
            ({"cfg.js": _OF(_E + " // prod\n")}, "api", "BILLING"),
            ({"cfg.js": _OF(_E + ", // see ...\n")}, "api", "BILLING"),
            ({"cfg.js": _OF(_E + ", a: { ...x }")}, "api", "BILLING"),
            ({"cfg.js": _OF("...base, " + _E)}, "api", "BILLING"),
            ({"cfg.js": _ENV + "// process.env.X = 1; exports.api = 2\n"}, "api", "BILLING"),
            ({"cfg.js": _ENV + "const t = \"module['exports']\";\n"}, "api", "BILLING"),
            ({"cfg.js": _ENV + "const myexports = 1, exports2 = 2;\n"}, "api", "BILLING"),
            ({"cfg.js": _ENV, "prod.js": _ENV}, "api", "BILLING"),
            ({"cfg/index.js": _ENV, "prod.js": _LOCAL}, "api", "BILLING"),
            # Each form below may give the member another value: the token stays its name.
            ({"cfg.js": _OF(_E + " || '/x'")}, "api", "api"),
            ({"cfg.js": _OF("api: process.env.NODE_ENV")}, "api", "api"),
            ({"cfg.js": _ENV + "process.env.BILLING = '/x';"}, "api", "api"),
            ({"cfg.js": _ENV + "process['env'].BILLING = '/x';"}, "api", "api"),
            ({"cfg.js": _ENV + "const s = module.exports;\ns.api = '/x';"}, "api", "api"),
            ({"cfg.js": "if (dev) {\n" + _ENV + "// don't\n}\n"}, "api", "api"),
            ({"cfg.js": "if (dev)\n  " + _ENV}, "api", "api"),
            ({"cfg.js": "x = `" + _ENV + "`;\n"}, "api", "api"),
            ({"cfg.js": _OF(_E + ", api")}, "api", "api"),
            ({"cfg.js": _OF("api: '/x', " + _E)}, "api", "api"),
            ({"cfg.js": _OF("a: { " + _E + " }, a: { b: '/y' }")}, "a.api", "api"),
            ({"cfg.js": _OF("a: 1, a: { " + _E + " }, a: 2")}, "a.api", "api"),
            ({"cfg.js": _OF(_E + " /* a */ || '/x' /* b */")}, "api", "api"),
            ({"cfg.js": _ENV + "module['exports'].api = '/x';\n"}, "api", "api"),
            ({"cfg.js": _ENV + "exports.api = '/x';\n"}, "api", "api"),
            ({"cfg.js": "const m = module;\n" + _ENV + "m.exports.api = '/x';\n"}, "api", "api"),
            ({"cfg.js": _ENV + "Object.defineProperty(module, 'exports', {});\n"}, "api", "api"),
            ({"cfg.js": "if (\n  dev\n)\n" + _ENV}, "api", "api"),
            ({"cfg.js": "dev && (" + _ENV.rstrip(";\n") + ");\n"}, "api", "api"),
            ({"cfg.js": _NESTED, "prod.js": _OF("a: '{'")}, "a.api", "api"),
            ({"cfg.js": _ENV, "cfg/index.js": _ENV, "None/x.js": _ENV}, "api", "api"),
            ({"cfg.js": _ENV, "prod.js": _OF("api: LOCAL")}, "api", "api"),
            ({"cfg/index.js": _ENV, "cfg/prod.js": _LOCAL}, "api", "api"),
            ({"cfg.js": _ENV, "prod.js": _OF("...dev")}, "api", "api"),
            ({"cfg.js": _NESTED, "prod.js": _OF("a: '/x'")}, "a.api", "api"),
        ],
    )
    def test_a_member_read_from_the_environment_gives_its_variable(
        self, tmp_path: Path, files: dict[str, str], member: str, token: str
    ) -> None:
        billing = (
            "const axios = require('axios'), cfg = require('./cfg');\n"
            f"const http = axios.create({{ baseURL: cfg.{member} }});\nhttp.post('/charges');\n"
        )
        repo = _write(tmp_path, {**files, "billing.js": billing})
        assert _calls(repo) == {("axios", "POST", "/charges", token)}

    def test_a_required_member_written_as_a_condition_on_a_setting(self, tmp_path: Path) -> None:
        config = "module.exports = { base: process.env.H ? `${process.env.H}/api` : '/api' };\n"
        text = "const cfg = require('./config');\nconst axios = require('axios');\n"
        files = {"config.js": config, "a.js": text + "axios.get(`${cfg.base}/users`);\n"}
        assert _calls(_write(tmp_path, files)) == {("axios", "GET", "/api/users", "H")}

    def test_superagent_and_needle(self, tmp_path: Path) -> None:
        text = (
            "import superagent from 'superagent';\nconst needle = require('needle');\n"
            "superagent.get('/api/a').end(cb);\n"
            "needle.post('/api/b', body, { json: true }, cb);\n"
            "needle.request('delete', '/api/c', null, cb);\n"
        )
        assert _calls(_write(tmp_path, {"a.js": text})) == {
            ("superagent", "GET", "/api/a", ""),
            ("needle", "POST", "/api/b", ""),
            ("needle", "DELETE", "/api/c", ""),
        }

    def test_request_needs_its_require(self, tmp_path: Path) -> None:
        text = (
            "app.get('/x', (request, res) => { request('/api/nope'); request.get('/api/no'); });\n"
        )
        assert {
            row for row in _calls(_write(tmp_path, {"a.js": text})) if row[0] == "request"
        } == set()

    def test_angularjs_http_by_config_and_verbs(self, tmp_path: Path) -> None:
        text = (
            "app.controller('cart', function($scope, $http) {\n"
            "  $http({\n    url: '/api/catalogue/products/' + category,\n    method: 'GET'\n  });\n"
            "  var url = '/api/cart/add/' + user.id + '/' + $scope.sku;\n"
            "  $http({ url: url, method: 'PUT' }).then(ok);\n"
            "  $http.post('/api/user/login', creds);\n"
            "  // $http.get('/api/commented');\n"
            "});\n"
        )
        assert _calls(_write(tmp_path, {"static/js/controller.js": text})) == {
            ("angularjs", "GET", "/api/catalogue/products/{param}", ""),
            ("angularjs", "PUT", "/api/cart/add/{param}/{param}", ""),
            ("angularjs", "POST", "/api/user/login", ""),
        }


def test_a_node_request_call_links_to_the_service_it_names(tmp_path: Path) -> None:
    catalogue = _write(
        tmp_path / "catalogue",
        {
            "server.js": "const app = require('express')();\napp.get('/product/:sku', (req, res) => {});\n"
        },
    )
    cart = _write(
        tmp_path / "cart",
        {
            "server.js": (
                "const request = require('request');\n"
                "var catalogueHost = process.env.CATALOGUE_HOST || 'catalogue'\n"
                "request('http://' + catalogueHost + ':8080/product/' + sku, (err, res, body) => {});\n"
            )
        },
    )
    contracts = HttpExtractor().extract(catalogue, "catalogue") + HttpExtractor().extract(
        cart, "cart"
    )
    links = {
        (link.provider_repo, link.consumer_repo, link.contract_id)
        for link in match_contracts(contracts)
    }
    assert links == {("catalogue", "cart", "http::GET::/product/{param}")}


def test_only_a_placeholder_host_after_a_scheme_placeholder_is_stripped() -> None:
    from repowise.core.workspace.extractors.http.paths import strip_leading_base_expr

    assert strip_leading_base_expr("${a}//literal.host/x") == ("//literal.host/x", "a")
    assert strip_leading_base_expr("${a}//${b}:${PORT}/x") == ("/x", "b")
    assert strip_leading_base_expr("${a}//${env.HOST ?? location.host}/x") == ("/x", "env.HOST")
    assert strip_leading_base_expr("${API}/users/${id}") == ("/users/${id}", "API")
    # A placeholder that is only part of the host is not a whole base.
    path, _ = strip_leading_base_expr("${s}//${tenant}.example.com/api/users")
    assert path.startswith("//${tenant}")
    assert strip_leading_base_expr("${a}//${b}") == ("/", "b")


def test_a_trailing_hole_after_a_path_parameter_is_stripped() -> None:
    from repowise.core.workspace.extractors.http.paths import strip_trailing_query_expr

    assert strip_trailing_query_expr("${a}${b}") == "${a}"
    path = "/api/repos/${id}/files/${encoded}"
    assert strip_trailing_query_expr(path + "${qs}") == path
    assert strip_trailing_query_expr("/x${path}") == "/x"
    # A lone parameter segment, and one that is part of a composed value, stay.
    assert strip_trailing_query_expr("/users/${id}") == "/users/${id}"
    assert strip_trailing_query_expr("/users/user-${id}") == "/users/user-${id}"


def test_a_hole_after_a_path_parameter_is_a_glued_name() -> None:
    from repowise.core.workspace.extractors.http.paths import trailing_glued_name

    assert trailing_glued_name("/api/v1${endpoint}") == "endpoint"
    assert trailing_glued_name("/repos/${id}${endpoint}") == "endpoint"
    assert trailing_glued_name("${a}${b}") == "b"
    # A parameter segment, and two holes glued onto a literal segment, give None.
    assert trailing_glued_name("/users/${id}") is None
    assert trailing_glued_name("/a${x}${y}") is None


def test_factory_return_func_rejects_parameterized_intervening_declaration(tmp_path: Path) -> None:
    text = (
        "import axios from 'axios';\n"
        "export function ping() { return 1; }\n"
        "export function getApi(baseUrl: string) {\n"
        "  return axios.create({ baseURL: baseUrl });\n"
        "}\n"
        "export const test = () => ping().get('/test');\n"
    )
    (tmp_path / "index.ts").write_text(text, encoding="utf-8")
    paths = {
        (c.meta.get("client"), c.meta.get("path"))
        for c in HttpExtractor().extract(tmp_path, "web")
        if c.role == "consumer"
    }
    assert not any(p == "/test" for _client, p in paths)


def test_factory_return_func_rejects_defaulted_parameter(tmp_path: Path) -> None:
    text = (
        "import axios from 'axios';\n"
        "export const getApi = (prefix = '/v1') => axios.create({ baseURL: prefix });\n"
        "export const test = () => getApi().get('/users');\n"
    )
    (tmp_path / "index.ts").write_text(text, encoding="utf-8")
    paths = {
        (c.meta.get("client"), c.meta.get("path"))
        for c in HttpExtractor().extract(tmp_path, "web")
        if c.role == "consumer"
    }
    assert not any(p == "/users" for _client, p in paths)
