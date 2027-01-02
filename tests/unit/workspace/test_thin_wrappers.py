"""Calls through thin JS/TS wrappers that pass their path argument to a request."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from repowise.core.analysis.import_drift import import_resolver
from repowise.core.workspace.extractors.http import HttpExtractor


def _write(repo: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return repo


def _calls(repo: Path) -> set[tuple[str, int, str, str]]:
    return {
        (c.file_path, c.line or 0, c.meta["method"], c.meta["path"])
        for c in HttpExtractor().extract(repo, "web")
        if c.role == "consumer"
    }


_AGENT = """import superagentPromise from 'superagent-promise';
import _superagent from 'superagent';

const superagent = superagentPromise(_superagent, global.Promise);
const API_ROOT = 'https://conduit.example.com/api';

const requests = {
  del: url =>
    superagent.del(`${API_ROOT}${url}`).then(res => res.body),
  get: url =>
    superagent.get(`${API_ROOT}${url}`).then(res => res.body),
  put: (url, body) =>
    superagent.put(`${API_ROOT}${url}`, body).then(res => res.body),
};

const Articles = {
  feed: () => requests.get('/articles/feed?limit=10'),
  del: slug => requests.del(`/articles/${slug}`),
  update: article => requests.put(`/articles/${article.slug}`, { article }),
};
"""


def test_object_members_wrapping_a_client_are_read_at_their_calls(tmp_path: Path) -> None:
    assert _calls(_write(tmp_path, {"src/agent.js": _AGENT})) == {
        ("src/agent.js", 17, "GET", "/api/articles/feed"),
        ("src/agent.js", 18, "DELETE", "/api/articles/{param}"),
        ("src/agent.js", 19, "PUT", "/api/articles/{param}"),
    }


def test_a_parameter_inside_the_path_is_an_id_not_a_caller_path(tmp_path: Path) -> None:
    text = (
        "const api = {\n"
        "  article: id => fetch(`/api/articles/${id}`),\n"
        "};\n"
        "api.article('/oops');\n"
    )
    paths = {path for _, _, _, path in _calls(_write(tmp_path, {"a.js": text}))}
    assert "/api/articles/oops" not in paths


def test_a_member_wrapping_no_client_is_no_wrapper(tmp_path: Path) -> None:
    text = (
        "const NS = '/cache';\n"
        "const store = { get: key => map.get(`${NS}${key}`) };\n"
        "store.get('/users');\n"
    )
    assert _calls(_write(tmp_path, {"a.js": text})) == set()


@pytest.mark.parametrize("op", ["||", "??"])
def test_a_config_object_wrapper_with_an_imported_base(tmp_path: Path, op: str) -> None:
    files = {
        "src/constants/index.js": (
            f"export const API_BASE_URL = process.env.REACT_APP_API {op} "
            "'http://localhost:8080/api';\n"
        ),
        "src/util/APIUtils.js": (
            "import { API_BASE_URL } from '../constants';\n"
            "const request = (options) => {\n"
            "  const headers = new Headers({});\n"
            "  options = Object.assign({}, { headers }, options);\n"
            "  return fetch(options.url, options).then(r => r.json());\n"
            "};\n"
            "export function getPolls(page) {\n"
            "  return request({ url: API_BASE_URL + '/polls?page=' + page, method: 'GET' });\n"
            "}\n"
            "export function vote(data) {\n"
            "  return request({\n    url: API_BASE_URL + '/polls/' + data.pollId + '/votes',\n"
            "    method: 'POST',\n  });\n"
            "}\n"
        ),
    }
    assert _calls(_write(tmp_path, files)) == {
        ("src/util/APIUtils.js", 8, "GET", "/api/polls"),
        ("src/util/APIUtils.js", 11, "POST", "/api/polls/{param}/votes"),
    }


def test_a_url_constant_exported_by_a_clause_is_the_base_of_a_wrapper(tmp_path: Path) -> None:
    files = {
        "src/config.js": "const API = 'https://h.example.com/api';\nexport { API };\n",
        "src/api.js": "import { API } from './config';\n"
        "const get = p => fetch(`${API}${p}`);\nget('/polls');\n",
    }
    assert _calls(_write(tmp_path, files)) == {("src/api.js", 3, "GET", "/api/polls")}


def test_stacked_wrappers_travel_to_the_files_importing_them(tmp_path: Path) -> None:
    files = {
        "package.json": "{}",
        "src/common/config.js": (
            'export const API_URL =\n  import.meta.env.VITE_API_URL || "https://api.example.com/api";\n'
        ),
        "src/common/api.service.js": (
            'import { API_URL } from "@/common/config";\n'
            "async function request(method, path, body) {\n"
            "  const options = { method, headers: {} };\n"
            "  const response = await fetch(`${API_URL}/${path}`, options);\n"
            "  return response.json();\n"
            "}\n"
            "const ApiService = {\n"
            "  post(resource, params) {\n"
            '    return request("POST", resource, params);\n'
            "  },\n"
            "  update(resource, slug, params) {\n"
            '    return request("PUT", `${resource}/${slug}`, params);\n'
            "  },\n"
            "};\n"
            "export default ApiService;\n"
            "export const FavoriteService = {\n"
            "  add(slug) {\n"
            "    return ApiService.post(`articles/${slug}/favorite`);\n"
            "  },\n"
            "};\n"
        ),
        "src/store/auth.js": (
            'import ApiService from "@/common/api.service";\n'
            "export async function login(credentials) {\n"
            '  return ApiService.post("users/login", { user: credentials });\n'
            "}\n"
            "export async function save(slug, article) {\n"
            '  return ApiService.update("articles", slug, { article });\n'
            "}\n"
        ),
    }
    assert _calls(_write(tmp_path, files)) == {
        ("src/common/api.service.js", 18, "POST", "/api/articles/{param}/favorite"),
        ("src/store/auth.js", 3, "POST", "/api/users/login"),
        ("src/store/auth.js", 6, "PUT", "/api/articles/{param}"),
    }


def _tokens(repo: Path) -> set[tuple[str, str, str]]:
    return {
        (c.file_path, c.meta["path"], c.meta.get("base_token", ""))
        for c in HttpExtractor().extract(repo, "web")
        if c.role == "consumer"
    }


_CALLER = (
    "import axios from 'axios';\nimport { E as host } from '@/config';\n"
    "axios.get(`${host}/orders`);\n"
)
_SETTING = "export const E = process.env.API;\n"
_X = "const X = process.env.API;\n"


@pytest.mark.parametrize(
    "config",
    [
        {
            "src/config.ts": (
                "const X = import.meta.env.API;\nconst Y = process.env.OTHER;\n"
                "export { X as E };\n// export { Y as E };\n"
            )
        },
        {
            "src/config/index.ts": "export { X as E } from './m0';\n",
            "src/config/m9.ts": _X + "export { X };\n",
            **{f"src/config/m{i}.ts": f"export {{ X }} from './m{i + 1}';\n" for i in range(9)},
        },
        {
            "tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["./*"]}}}',
            "config.ts": _SETTING,
            "src/config.ts": "export const E = process.env.OTHER;\n",
        },
        {"src/config.ts": _SETTING},
        {"src/config.ts": _SETTING, "tsconfig.json": '{"compilerOptions": {"baseUrl": 7}}'},
    ],
)
def test_an_exported_setting_gives_its_variable_where_it_is_imported(
    tmp_path: Path, config: dict[str, str]
) -> None:
    files = {"package.json": "{}", **config, "src/a.ts": _CALLER}
    assert _tokens(_write(tmp_path, files)) == {("src/a.ts", "/orders", "API")}


def test_a_wrapper_base_imported_through_a_re_export_gives_its_variable(tmp_path: Path) -> None:
    files = {
        "src/config/index.ts": "export { E } from './env';\n",
        "src/config/env.ts": "export const E = process.env.API ?? '';\n",
        "src/api.ts": "import { E } from './config';\nexport const get = p => fetch(`${E}${p}`);\n",
        "src/a.ts": "import { get } from './api';\nget('/orders');\n",
    }
    assert _tokens(_write(tmp_path, files)) == {("src/a.ts", "/orders", "API")}


@pytest.mark.parametrize(
    "files",
    [
        {"src/config.ts": "let E = process.env.API;\nE = 'https://x';\nexport { E };\n"},
        {"src/config.ts": "export let E = process.env.API;\nE = 'https://x';\n"},
        {"src/config.ts": "export let E = '/v1';\nexport const use = v => { E = v; };\n"},
        {"src/config.ts": "export let E: string = '/v1';\n[E] = pick();\n"},
        {"src/config.web.ts": _SETTING, "src/config.native.ts": "export const E = '/native';\n"},
        {"src/config.ts": _X + "export { X as Q };\nmodule.exports = { E: X };\n"},
        {"src/config.ts": _X + "export { X as Q };\nexports.E = X;\n"},
        {"src/config.ts": "export { E } from './config';\n"},
    ],
)
def test_an_exported_setting_that_no_code_settles_keeps_its_name(
    tmp_path: Path, files: dict[str, str]
) -> None:
    files = {"package.json": "{}", "src/a.ts": _CALLER, **files}
    assert _tokens(_write(tmp_path, files)) == {("src/a.ts", "/orders", "host")}


@pytest.mark.parametrize(
    "use",
    [
        "const f = host => axios.get(`${host}/orders`);\n",
        "function f(host: string) {\n  axios.get(`${host}/orders`);\n}\n",
        "function f() {\n  const host = pick();\n  axios.get(`${host}/orders`);\n}\n",
        "const f = ({ params = {}, host }) => axios.get(`${host}/orders`);\n",
        "function f() {\n  const { host } = pick();\n  axios.get(`${host}/orders`);\n}\n",
    ],
)
def test_an_imported_name_bound_again_is_not_the_import(tmp_path: Path, use: str) -> None:
    files = {
        "package.json": "{}",
        "src/config.ts": "export const E = '/api/v1';\n",
        "src/a.ts": "import axios from 'axios';\nimport { E as host } from './config';\n" + use,
    }
    assert _tokens(_write(tmp_path, files)) == {("src/a.ts", "/orders", "host")}


@pytest.mark.parametrize(
    "use",
    [
        "const a = <Provider host={host} />;\n",
        "const f = ({ base = host }) => base;\n",
        "const f = (x, base = host) => base;\n",
        "const f = (x: host) => x;\n",
        "const fn = wrap(host);\nfn(host);\n",
        "// host = the base\nconst a = 'host = missing';\n",
    ],
)
def test_a_use_of_an_imported_name_does_not_bind_it(tmp_path: Path, use: str) -> None:
    files = {
        "package.json": "{}",
        "src/config.ts": "export const E = '/api/v1';\n",
        "src/a.tsx": _CALLER.replace("@/config", "./config") + use,
    }
    assert _tokens(_write(tmp_path, files)) == {("src/a.tsx", "/api/v1/orders", "")}


@pytest.mark.parametrize(
    ("names", "path"),
    [
        (("api.js", "api.native.js"), "/api/orders"),
        (("api.service.js", "api.service.native.js"), "/api/orders"),
        (("api.web.js", "api.native.js"), None),
    ],
)
def test_a_file_per_platform(tmp_path: Path, names: tuple[str, ...], path: str | None) -> None:
    spec = "./api.service" if "service" in names[0] else "./api"
    files = {"package.json": "{}"}
    files |= {f"src/{n}": "export const send = p => fetch(`/api${p}`);\n" for n in names}
    files["src/a.js"] = f"import {{ send }} from '{spec}';\nsend('/orders');\n"
    found = {p for f, p, _ in _tokens(_write(tmp_path, files)) if f == "src/a.js"}
    assert found == ({path} if path else set())


def test_the_resolver_is_built_once_and_only_where_a_file_asks(tmp_path: Path) -> None:
    relative = {
        "src/a.ts": "import axios from 'axios';\nimport { f } from './b';\naxios.get('/x');\n",
        "src/b.ts": "export const f = 1;\n",
    }
    asking = {"src/config.ts": _SETTING, "src/a.ts": _CALLER, "src/b.ts": _CALLER}
    with patch(f"{HttpExtractor.__module__}.import_resolver", wraps=import_resolver) as built:
        _tokens(_write(tmp_path / "relative", relative))
        assert built.call_count == 0
        _tokens(_write(tmp_path / "asking", {"package.json": "{}", **asking}))
        assert built.call_count == 1


def test_a_parameter_shadowing_a_wrapper_is_not_it(tmp_path: Path) -> None:
    text = (
        "const api = { get: url => fetch(`/api${url}`) };\n"
        "function load(api) { return api.get('/users'); }\n"
        "api.get('/orders');\n"
    )
    assert _calls(_write(tmp_path, {"a.js": text})) == {("a.js", 3, "GET", "/api/orders")}


@pytest.mark.parametrize(
    ("default", "path", "token"),
    [
        ("https://api.example.com/v1/", "/v1/orders", "API"),
        ("https://api.example.com", "/orders", "API"),
        ("http://localhost:8080/v1", "/v1/orders", ""),
        ("/v1", "/v1/orders", ""),
    ],
)
def test_a_setting_with_a_public_default_stays_the_base(
    tmp_path: Path, default: str, path: str, token: str
) -> None:
    files = {
        "package.json": "{}",
        "src/config.ts": f"export const E = process.env.API || '{default}';\n",
        "src/a.ts": _CALLER,
    }
    assert _tokens(_write(tmp_path, files)) == {("src/a.ts", path, token)}


@pytest.mark.parametrize("call", ["${E}orders", "${E}/orders"])
@pytest.mark.parametrize(
    ("value", "path"),
    [
        ("process.env.API || 'https://api.example.com/v1/'", "/v1/orders"),
        ("process.env.API || 'http://localhost:5000/'", "/orders"),
        ("process.env.API || '/api/'", "/api/orders"),
        ("'https://api.example.com/v1/'", "/v1/orders"),
    ],
)
def test_a_base_ending_in_a_slash(tmp_path: Path, value: str, path: str, call: str) -> None:
    files = {
        "package.json": "{}",
        "src/config.ts": f"export const E = {value};\n",
        "src/a.ts": f"import axios from 'axios';\nimport {{ E }} from './config';\naxios.get(`{call}`);\n",
    }
    assert {p for _, p, _ in _tokens(_write(tmp_path, files))} == {path}


@pytest.mark.parametrize("value", ["'/'", "process.env.API || '/'"])
def test_a_lone_slash_is_not_read_as_the_start_of_a_host(tmp_path: Path, value: str) -> None:
    files = {
        "package.json": "{}",
        "src/config.ts": f"export const E = {value};\n",
        "src/a.ts": "import axios from 'axios';\nimport { E } from './config';\naxios.get(`${E}/orders`);\n",
    }
    found = HttpExtractor().extract(_write(tmp_path, files), "web")
    assert [(c.meta["path"], c.meta.get("host")) for c in found] == [("/orders", None)]


def _verbs(tmp_path: Path, wrapper: str, calls: str) -> list[str]:
    repo = _write(tmp_path, {"api.js": wrapper + calls})
    found = [c for c in HttpExtractor().extract(repo, "web") if c.meta.get("path") == "/orders"]
    return sorted(c.meta["method"] for c in found if c.role == "consumer")


# An HTTP-like name, which the reader that goes by names would take for a GET.
_SPREADS = "const request = (url, options) => fetch(url, %s);\n"


@pytest.mark.parametrize(
    ("sent", "passed", "verbs"),
    [
        ("{ ...options, headers }", ", { method: 'POST' }", ["POST"]),
        ("{ ...options, headers }", "", ["GET"]),
        ("{ ...options, headers }", ", undefined", ["GET"]),
        ("{ ...options, headers }", ", { body }", ["GET"]),
        ("{ ...options, headers }", ", { method: isNew ? 'POST' : 'PUT' }", ["POST", "PUT"]),
        ("{ ...options, headers }", ", options", []),
        ("{ method: 'PUT', ...options }", "", ["PUT"]),
        ("{ method: 'PUT', ...options }", ", { method: 'PATCH' }", ["PATCH"]),
        ("{ ...options, method: 'PUT' }", ", { method: 'PATCH' }", ["PUT"]),
        ("{ ...options, 'method': 'PUT' }", "", ["PUT"]),
        ("{ ...(options || {}), headers }", ", { method: 'POST' }", ["POST"]),
        ("{ ...options ?? {} }", ", { method: 'POST' }", ["POST"]),
        ("{ ...options! /* the caller's */ }", ", { method: 'POST' }", ["POST"]),
        ("{ ...(options as RequestInit) }", ", { method: 'POST' }", ["POST"]),
        ("{ ...(options.body && { body: options.body }) }", "", ["GET"]),
        ("{ ...(options.body ? { body: options.body } : {}) }", "", ["GET"]),
        ("{ ...options?.init }", ", { init: { method: 'POST' } }", []),
        ("{ ...(body && { method: 'PUT', body }) }", "", []),
        ("{ ...(body && { headers: options.headers, ...options }) }", "", ["GET"]),
        ("{ ...(raw ? options : options.body && { body }) }", ", raw", []),
        ("{ ...(options || (body && { body })) }", ", raw", []),
        ("{ ...Object.assign({}, options, body && { body }) }", ", raw", []),
        ("{ ...build(options, raw ? 1 : 2) }", ", raw", []),
        ("{ ...(body && { ...merge(defaults, options) }) }", ", raw", []),
        ("{ ...(body && { [options.key]: 'POST' }) }", ", raw", []),
        ("{ ...(!options?.headers.has('X') && { headers }) }", ", raw", ["GET"]),
        ("{ ...(!isEmpty(Object.keys(options)) && { headers }) }", ", raw", ["GET"]),
        ("{ ...(raw && { headers: { a: `Bearer ${raw}` } }) }", ", raw", ["GET"]),
        ("{ ...((raw || body) && { body: raw || body }) }", ", raw", ["GET"]),
        ("{ ...options }", ", { method: raw.method }", []),
        ("{ ...options }", ", { method: raw.method, ...rest }", []),
        ("{ method: 'POST', ...options }", ", { method: raw.method }", []),
        ("{ method: options.method }", ", { method: raw.method }", []),
        ("{ ...(options?.kind === 'json' ? { headers } : undefined) }", ", raw", ["GET"]),
        ("{ ...defaults, headers }", "", ["GET"]),
        ("{ ...options }", ", x ? { next: 1 } : { cache: 'no-store' }", ["GET"]),
        ("{ ...options }", ", x ? { next: 1 } : undefined", ["GET"]),
        ("{ ...options }", ", x ? { method: 'POST' } : { next: 1 }", []),
        ("{ ...options }", ", x ? { method: 'PUT', a } : { method: 'PUT' }", ["PUT"]),
        ("{ // the caller's\n ...options }", ", { method: 'POST' } as RequestInit", ["POST"]),
    ],
)
def test_a_method_in_options_the_wrapper_spreads(
    tmp_path: Path, sent: str, passed: str, verbs: list[str]
) -> None:
    assert _verbs(tmp_path, _SPREADS % sent, f"request('/orders'{passed});\n") == verbs


@pytest.mark.parametrize(
    ("body", "verbs"),
    [
        ("const { method, ...rest } = options;\n  return fetch(url, { method: 'PATCH', ...rest });", ["PATCH"]),
        ("const { headers = {}, ...rest } = options;\n  return fetch(url, { ...rest });", ["POST"]),
        ("const { auth, ...rest }: Opts = options;\n  return fetch(url, { ...rest });", ["POST"]),
        ("const init: RequestInit = { ...options };\n  return fetch(url, { ...init });", ["POST"]),
        ("const init = { ...options };\n  init.method = 'PUT';\n  return fetch(url, init);", []),
        ("const init = { ...options };\n  init['method'] = 'PUT';\n  return fetch(url, init);", []),
        ("const init = { ...options };\n  init['body'] = b;\n  return fetch(url, init);", ["POST"]),
        ("const init = { ...options };\n  Object.assign(init, { a });\n  return fetch(url, init);", ["POST"]),
        ("const init = { a };\n  Object.assign(init, { ...options });\n  return fetch(url, init);", ["POST"]),
        ("const init = { a };\n  Object.assign(init, { [k]: 'PUT' });\n  return fetch(url, init);", []),
        ("const init = { ...options };\n  Object.assign(init, x);\n  return fetch(url, init);", ["POST"]),
        ("let init: Opts = { headers };\n  if (a) init = { method: b };\n  return fetch(url, init);", []),
        ("const { body = { method: 1 }, ...rest } = options;\n  return fetch(url, { ...rest });", ["POST"]),
    ],
)
def test_a_local_the_wrapper_makes_of_the_callers_options(
    tmp_path: Path, body: str, verbs: list[str]
) -> None:
    wrapper = f"function send(url, options) {{\n  {body}\n}}\n"
    call = "function save() {\n  const opts = { method: 'POST' };\n  send('/orders', opts);\n}\n"
    assert _verbs(tmp_path, wrapper, call) == verbs


_BODY = "async function apiFetch<T>(path: string, options: Opts = {}): Promise<T> {\n  %s\n}\n"


@pytest.mark.parametrize(
    ("body", "left_out"),
    [
        ("const { method = 'GET', body, ...rest } = options;\n  return fetch(path, { method, body, ...rest });", ""),
        ("const { method, body } = options;\n  return fetch(path, { method, body });", ""),
        ("let method = options.method || 'GET';\n  return fetch(path, { ...options, method });", ""),
        ("const method = options.method?.toUpperCase() ?? 'GET';\n  return fetch(path, { method });", ""),
        ("const init: Opts = { ...options };\n  init.method = options.method ?? 'GET';\n  return fetch(path, init);", ""),
        ("return fetch(path, Object.assign({ method: 'GET' }, options));", ""),
        ("log({ method: options.method });\n  log('method:', path);\n  return fetch(path, withAuth(options));", ""),
        # What a call that writes no method sends hangs on more than the options' method.
        ("return fetch(path, { method: options.method || (options.body ? 'POST' : 'GET') });", "GET"),
        ("let method = options.method;\n  if (x) method = 'PUT';\n  return fetch(path, { method });", "GET"),
        ("await fetch('/token', { method: 'POST' });\n  return fetch(path, withAuth(options));", "GET"),
    ],
)
def test_the_method_a_caller_writes_wins(tmp_path: Path, body: str, left_out: str) -> None:
    calls = "apiFetch('/orders');\n" + "".join(
        f"apiFetch<A>('/orders', {{ method: '{verb}' }});\n" for verb in ("DELETE", "POST")
    )
    want = [verb for verb in ("DELETE", "GET", "POST") if verb != left_out]
    assert _verbs(tmp_path, _BODY % body, calls) == want


_HANDS_ON = "const %s = (url, options) => fetch(`/v1${url}`, withAuth(options));\n"
_WRITES = "const %s = (url, options) => request(url, { method: 'POST', ...options });\n" + _HANDS_ON % "request"
_TWO = "const %s = (url, params, options) => fetch(`/v1${url}`, withAuth(options, params));\n"
_NAMED = (
    "const %s = (url, options) => apiPost(url, defaults, options);\n"
    "const apiPost = (url, config, options) => fetch(`/v1${url}`, withAuth(config, options));\n"
)
_MERGES = "const %s = (url, config, options) => fetch(`/v1${url}`, withAuth(config, options));\n"
_NESTS = "const %s = (url, config, options) => fetch(`/v1${url}`, build({ ...config.init, ...options }));\n"
_WAITS = (
    "const %s = (url, config, options) => {\n  wait(config.timeout);\n"
    "  return fetch(`/v1${url}`, withAuth(options));\n};\n"
)
_LAYERED = "const %%s = (url, params, options) => %s(url, params, options);\n" + _TWO
_BUILDS = "const %s = (url, data) => fetch(`/v1${url}`, build('DELETE', data));\n"


@pytest.mark.parametrize(
    ("wrapper", "name", "passed", "rows"),
    [
        (_HANDS_ON, "request", "", ["GET"]),
        (_HANDS_ON, "request", ", init", ["POST"]),
        (_HANDS_ON, "request", ", { init: { method: 'POST' } }", []),
        (_HANDS_ON, "request", ", json(b)", []),
        (_HANDS_ON, "requestApi.request", ", init", ["POST"]),
        (_HANDS_ON, "apiPost", ", { cache }", ["POST"]),
        (_HANDS_ON, "apiPost", ", { method: 'PUT' }", ["PUT"]),
        (_HANDS_ON, "apiPost", ", form", ["POST"]),
        (_HANDS_ON.replace("(url, ", "(url, params, "), "request", ", { page: 1 }, init", ["POST"]),
        (_HANDS_ON.replace("(url, ", "(url, config, "), "request", ", { page: 1 }", ["GET"]),
        (_LAYERED % ("request", "request"), "send", ", { page: 1 }, init", ["POST"]),
        (_LAYERED % ("request", "request"), "send", "", ["GET"]),
        (_LAYERED % ("request", "request"), "send", ", {}, opts", []),
        (_LAYERED % ("request", "request"), "apiGet", ", {}, opts", ["GET"]),
        (_LAYERED % ("apiPost", "apiPost"), "send", ", form", ["POST"]),
        ("const %s = (o) => request('/orders', o, { method: 'PUT' });\n" + _TWO % "request", "send", "", ["PUT"]),
        ("const %s = (o, b) => request('/orders', o, json(b));\n" + _TWO % "request", "send", "", []),
        ("const %s = (o) => request('/orders', { method: 'PUT', ...o });\n" + _HANDS_ON % "request", "send", "", ["PUT"]),
        (_TWO, "request", ", filters", ["GET"]),
        ("const %s = (options) => request('/orders', filters, options);\n" + _TWO % "request", "send", "", ["GET"]),
        (_NAMED, "send", ", { method: 'PUT' }", ["PUT"]),
        (_NAMED, "send", "", ["POST"]),
        (_MERGES, "request", ", init, { method: 'PUT' }", ["PUT"]),
        ("const %s = (o) => request('/orders', defaults, { method: 'PUT', ...o });\n" + _MERGES % "request", "send", "", ["PUT"]),
        ("const %s = (config, o) => request('/orders', config, { method: 'PUT', ...o });\n" + _MERGES % "request", "send", "", ["PUT"]),
        (_NESTS, "request", ", { init: { method: 'POST' } }", []),
        (_WAITS, "request", ", cfg", ["GET"]),
        (_WAITS, "request", ", cfg, { headers }", ["GET"]),
        (_WAITS, "request", ", cfg, init", ["POST"]),
        (_WRITES, "send", "", ["POST"]),
        (_WRITES, "send", ", { headers }", ["POST"]),
        (_WRITES, "send", ", { method: 'PUT' }", ["PUT"]),
        ("const %s = (url, options) => request(url, options);\n" + _HANDS_ON % "request", "send", ", init", ["POST"]),
        ("const %s = (url, options) => apiPost(url, options);\n" + _HANDS_ON % "apiPost", "send", ", { cache }", ["POST"]),
        (_BUILDS, "request", ", { method: 'PUT' }", ["PUT"]),
        (_BUILDS, "apiDelete", ", b", ["DELETE"]),
        (_BUILDS, "request", ", b", []),
    ],
)
@pytest.mark.parametrize("imported", [False, True])
def test_a_wrapper_whose_request_does_not_show_its_method(
    tmp_path: Path, wrapper: str, name: str, passed: str, rows: list[str], imported: bool
) -> None:
    owner, _, member = name.rpartition(".")
    text = wrapper % member
    if owner:
        text = f"const {owner} = {{\n  {text[len('const ') :].replace(' = ', ': ', 1).rstrip(chr(10)).rstrip(';')},\n}};\n"
    used = "const init = { method: 'POST' };\n" + f"{name}('/orders'{passed});\n"
    top = owner or member
    files = (
        {"w.js": "export " + text, "a.js": f"import {{ {top} }} from './w';\n{used}"}
        if imported
        else {"a.js": text + used}
    )
    found = HttpExtractor().extract(_write(tmp_path, files), "web")
    assert [c.contract_id for c in found if c.role == "consumer"] == [
        f"http::{verb}::/v1/orders" for verb in rows
    ]


@pytest.mark.parametrize(
    "above",
    [
        "function request(url: string): Promise<A>\nfunction request(url: string, o: O): Promise<B>\n",
        "declare function request(url: string): void\n",
    ],
)
def test_an_overload_with_no_semicolon_has_no_body(tmp_path: Path, above: str) -> None:
    text = (
        above
        + "function request(\n  url: string,\n  o?: O\n): Promise<\n  A\n  | B\n>\n{\n"
        + "  return fetch(url, { ...o })\n}\n"
    )
    assert _verbs(tmp_path, text, "request('/orders', { method: 'PUT' })\n") == ["PUT"]


def test_a_declared_function_takes_no_body_from_the_next_one(tmp_path: Path) -> None:
    text = (
        "declare function track(url: string): void\n"
        "export function send(url: string) { return fetch(url, { method: 'POST' }) }\n"
    )
    assert _verbs(tmp_path, text, "track('/orders')\n") == []


@pytest.mark.parametrize("name", ["init", "init: RequestInit"])
@pytest.mark.parametrize(
    ("options", "verbs"),
    [("{ method: 'POST', body }", ["POST"]), ("{ body } as RequestInit", ["GET"]), ("x ? { method: 'PUT' } : a", [])],
)
def test_a_fetch_whose_options_are_a_local(
    tmp_path: Path, options: str, verbs: list[str], name: str
) -> None:
    text = f"async function save() {{\n  const {name} = {options};\n"
    assert _verbs(tmp_path, text, "  await fetch('/orders', init);\n}\n") == verbs


@pytest.mark.parametrize(
    ("chosen", "passed", "verbs"),
    [
        ('(options.method ?? "GET").toUpperCase()', "", ["GET"]),
        ('(options.method ?? "GET").toUpperCase()', ", { signal }", ["GET"]),
        ('(options.method ?? "GET").toUpperCase()', ", { method: 'patch' }", ["PATCH"]),
        ("options?.method || 'post'", "", ["POST"]),
        ("options?.method || 'post'", ", { method: 'PUT' }", ["PUT"]),
        ('(options.method ?? "GET").toUpperCase()', ", json(body, 'PATCH')", []),
        ("(options.method ?? fallback).toUpperCase()", "", []),
        ("(other.method ?? 'GET').toUpperCase()", "", []),
        ("options.method ?? 'GET' + suffix", "", []),
    ],
)
def test_a_method_the_wrapper_picks_from_the_callers_options_or_its_own(
    tmp_path: Path, chosen: str, passed: str, verbs: list[str]
) -> None:
    wrapper = (
        "async function send(url, options = {}) {\n"
        f"  const method = {chosen};\n"
        "  return fetch(url, { ...options, method, headers });\n}\n"
    )
    inline = f"const call = (url, options) => fetch(url, {{ method: {chosen} }});\n"
    assert _verbs(tmp_path, wrapper, f"send('/orders'{passed});\n") == verbs
    assert _verbs(tmp_path, inline, f"call('/orders'{passed});\n") == verbs


@pytest.mark.parametrize(
    ("body", "passed", "verbs"),
    [
        ("const o = withAuth(options);\n  return fetch(url, o);", "", ["GET"]),
        ("const o = withAuth(options);\n  return fetch(url, o);", ", { method: 'POST' }", ["POST"]),
        ("const o = withAuth(options);\n  return fetch(url, o);", ", json(body)", []),
        ("return fetch(url, { ...sent(options) });", ", { method: 'PUT' }", ["PUT"]),
        ("options.method = options.method || 'GET';\n  return fetch(url, options);", "", ["GET"]),
        ("return fetch(url, { method: verbOf(url), ...sent(options) });", "", []),
        ("return fetch(url, build({ ...options, 'method': 'POST' }));", "", []),
        ("options['method'] = 'POST';\n  return fetch(url, sent(options));", "", []),
        ("// the caller's method: any\n  return fetch(url, sent(options));", "", ["GET"]),
        ("if (options.method !== 'GET') sign();\n  return fetch(url, sent(options));", "", ["GET"]),
    ],
)
def test_options_the_wrapper_hands_to_other_code(
    tmp_path: Path, body: str, passed: str, verbs: list[str]
) -> None:
    wrapper = f"function request(url, options) {{\n  {body}\n}}\n"
    assert _verbs(tmp_path, wrapper, f"request('/orders'{passed});\n") == verbs


def test_a_body_the_wrapper_turns_into_options_is_not_a_get(tmp_path: Path) -> None:
    wrapper = "const request = (url, body) => fetch(url, jsonPost(body));\n"
    assert _verbs(tmp_path, wrapper, "request('/orders');\n") == []


@pytest.mark.parametrize(
    ("constant", "url", "paths"),
    [
        ("/api/users", "${BASE}/${id}", ["/api/users/{param}"]),
        ("/api/users", "${BASE}/${id}/posts", ["/api/users/{param}/posts"]),
        ("/api/v1", "${BASE}/${id}/items", ["/api/v1/{param}/items"]),
        ("/api/v1", "${BASE}/${id}", []),  # the caller's path
    ],
)
def test_an_id_after_a_path_of_its_own_is_a_route(
    tmp_path: Path, constant: str, url: str, paths: list[str]
) -> None:
    text = (
        f"import axios from 'axios';\nconst BASE = '{constant}';\n"
        f"export const one = (id) => axios.get(`{url}`);\n"
    )
    (tmp_path / "a.ts").write_text(text, encoding="utf-8")
    found = HttpExtractor().extract(tmp_path, "web")
    assert [c.contract_id for c in found] == [f"http::GET::{p}" for p in paths]


def test_a_wrapper_that_hands_its_options_on_keeps_its_imported_base(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "config.ts": "export const API = '/api/v1';\n",
            "a.ts": (
                "import { API } from './config';\nfunction apiFetch(path, options = {}) {\n"
                "  const init = buildInit(options);\n  return fetch(`${API}${path}`, init);\n}\n"
                "apiFetch('/orders');\n"
            ),
        },
    )
    found = HttpExtractor().extract(tmp_path, "web")
    assert [c.contract_id for c in found] == ["http::GET::/api/v1/orders"]


@pytest.mark.parametrize("ext", [".mts", ".cts"])
def test_a_bracket_in_a_comment_does_not_hide_an_mts_helper(tmp_path: Path, ext: str) -> None:
    _write(
        tmp_path,
        {
            f"src/api{ext}": (
                "export function load(path: string) {\n"
                "  // 1) add the prefix\n"
                "  return fetch(`/api${path}`);\n"
                "}\n"
            ),
            f"src/page{ext}": (
                f'import {{ load }} from "./api{ext}";\n'
                "\n"
                "export function users() {\n"
                '  return load("/users");\n'
                "}\n"
            ),
        },
    )
    found = [
        (c.role, c.contract_id, c.file_path, c.line)
        for c in HttpExtractor().extract(tmp_path, "demo")
        if c.role == "consumer"
    ]
    assert found == [("consumer", "http::GET::/api/users", f"src/page{ext}", 4)]


def test_a_fetch_with_an_apostrophe_in_a_comment_of_its_options(tmp_path: Path) -> None:
    text = (
        "async function request(path, method = 'GET') {\n  return fetch(`/api${path}`, {\n"
        "    method,\n    // The browser names a form's own type.\n    headers: {},\n  });\n}\n"
        "request('/orders', 'POST');\n"
    )
    (tmp_path / "a.ts").write_text(text, encoding="utf-8")
    found = HttpExtractor().extract(tmp_path, "web")
    assert [c.contract_id for c in found] == ["http::POST::/api/orders"]


def test_a_member_named_like_a_statement_ends_no_expression(tmp_path: Path) -> None:
    wrapper = (
        "const http = {\n  get: (url) => fetch(url),\n  export: () => fetch('/export'),\n"
        "  put: (url) => fetch(url, { method: 'PUT' }),\n};\n"
    )
    assert "PUT" in _verbs(tmp_path, wrapper, "http.put('/orders');\n")


def test_a_method_in_a_local_of_the_caller(tmp_path: Path) -> None:
    calls = "const verb = 'PUT';\nrequest('/orders', { method: verb });\n"
    assert _verbs(tmp_path, _SPREADS % "{ ...options }", calls) == ["PUT"]


def test_a_route_with_the_method_of_a_request_it_was_handed(tmp_path: Path) -> None:
    calls = "function proxy(req) {\n  return send('/orders', { method: req.method });\n}\n"
    assert _verbs(tmp_path, _SPREADS % "{ ...options }", calls) == []


def test_locals_spread_into_each_other_stay_quick(tmp_path: Path) -> None:
    lines = ["const a0 = {};", "const a1 = {};"]
    lines += [f"const a{n} = {{ ...a{n - 1}, ...a{n - 2} }};" for n in range(2, 40)]
    lines.append("return fetch(url, { ...a39 });")
    wrapper = "function send(url) {\n" + "\n".join(lines) + "\n}\n"
    assert _verbs(tmp_path, wrapper, "send('/orders');\n") == []


@pytest.mark.parametrize(
    "head",
    [
        "async function send<T>(url: string, options: RequestInit = {}): Promise<T> {",
        "function send(url: string, options?: Opts): { ok: boolean } {",
        "const send = async <T>(url: string, options?: Opts): Promise<{ data: T }> => {",
        "const send = (url: string, options?: Opts): Promise<Response> => {",
    ],
)
def test_a_wrapper_with_a_return_type(tmp_path: Path, head: str) -> None:
    wrapper = head + "\n  return fetch(`/api${url}`, { ...options });\n}\n"
    call = "function save() {\n  const opts = { method: 'POST' };\n  send('/orders', opts);\n}\n"
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.ts").write_text(wrapper + call, encoding="utf-8")
    found = [c.contract_id for c in HttpExtractor().extract(tmp_path, "web")]
    assert found == ["http::POST::/api/orders"]


def test_options_spread_into_a_local_first_are_the_callers(tmp_path: Path) -> None:
    wrapper = (
        "function send(url, options = {}) {\n  const config = { ...options, headers };\n"
        "  return fetch(url, config);\n}\n"
    )
    call = "function save() {\n  const opts = { method: 'POST' };\n  send('/orders', opts);\n}\n"
    assert _verbs(tmp_path, wrapper, call) == ["POST"]


def test_the_rest_of_the_callers_options_holds_the_method(tmp_path: Path) -> None:
    wrapper = (
        "function send(url, options) {\n  const { auth, ...rest } = options;\n"
        "  return fetch(url, { ...rest, headers });\n}\n"
    )
    assert _verbs(tmp_path, wrapper, "send('/orders', { method: 'POST' });\n") == ["POST"]


def test_options_set_from_themselves_are_followed_once(tmp_path: Path) -> None:
    wrapper = (
        "const defaults = { a: 1 };\nfunction send(url, items) {\n  const init = { ...defaults };\n"
        "  items.forEach(() => { const defaults = { ...init }; });\n  return fetch(url, init);\n}\n"
    )
    assert _verbs(tmp_path, wrapper, "send('/orders', []);\n") == ["GET"]


def test_a_layer_that_hands_its_options_on_hands_the_method_on(tmp_path: Path) -> None:
    wrapper = (
        "const send = (url, options) => fetch(url, { ...options });\n"
        "const authed = (url, options) => send(url, { ...options, headers });\n"
        "const plain = (url, options) => send(url, options);\n"
    )
    calls = "authed('/orders', { method: 'PUT' });\nplain('/orders', { method: 'DELETE' });\n"
    assert _verbs(tmp_path, wrapper, calls) == ["DELETE", "PUT"]


def test_a_route_of_its_own_keeps_the_method_it_has_when_a_caller_may_add_options(
    tmp_path: Path,
) -> None:
    wrapper = _SPREADS % "{ ...options }"
    assert _verbs(tmp_path, wrapper, "const orders = (o) => request('/orders', o);\n") == ["GET"]


def test_a_method_argument_that_names_no_verb_is_not_a_get(tmp_path: Path) -> None:
    wrapper = "const send = (method, url) => fetch(url, { method });\n"
    calls = "send('POST', '/orders');\nsend(verb, '/orders');\n"
    assert _verbs(tmp_path, wrapper, calls) == ["POST"]


@pytest.mark.parametrize(
    ("config", "path", "token"),
    [
        ("export const ROOT = '';\nexport const E = `${ROOT}/api/v1`;\n", "/api/v1/orders", ""),
        ("export const E = '/api/v1';\n", "/api/v1/orders", ""),
        ("export const E = process.env.API;\n", "/orders", "API"),
        ("export const E = process.env.API || 'https://h.example.com/v2';\n", "/v2/orders", "API"),
        ("export const E = base();\n", "/orders", "E"),
    ],
)
def test_a_fetch_on_a_base_from_another_file(
    tmp_path: Path, config: str, path: str, token: str
) -> None:
    files = {
        "package.json": "{}",
        "src/config.ts": config,
        "src/a.ts": "import { E } from './config';\nawait fetch(`${E}/orders`);\n",
    }
    assert _tokens(_write(tmp_path, files)) == {("src/a.ts", path, token)}


@pytest.mark.parametrize(
    ("host", "path", "token"),
    [
        ("const HOST = window.HOST ?? '';\n", "/api/v1/orders", "API"),
        ("import { HOST } from './config';\n", "/shop/api/v1/orders", "SHOP"),
    ],
)
def test_a_wrapper_on_a_constant_with_a_path_after_an_open_host(
    tmp_path: Path, host: str, path: str, token: str
) -> None:
    files = {
        "src/config.ts": "export const HOST = process.env.SHOP || 'https://x.example.com/shop';\n",
        "src/core.ts": host + "const API = `${HOST}/api/v1`;\n"
        "export async function request<T>(path: string, options?: RequestInit): Promise<T> {\n"
        "  const res = await fetch(`${API}${path}`, { ...options });\n  return res.json();\n}\n",
        "src/a.ts": "import { request } from './core';\nrequest<Order>('/orders');\n",
    }
    found = {row for row in _tokens(_write(tmp_path, files)) if row[0] == "src/a.ts"}
    assert found == {("src/a.ts", path, token)}


def test_a_call_on_a_base_its_function_takes(tmp_path: Path) -> None:
    text = (
        "export async function authFetch(url, options) { return fetch(url, { ...options }); }\n"
        "export const models = (baseUrl = API) => authFetch(`${baseUrl}/api/models`);\n"
        "export const child = (path, id) => authFetch(`${path}/${id}`);\n"
    )
    assert _calls(_write(tmp_path, {"a.js": text})) == {("a.js", 2, "GET", "/api/models")}


def test_a_constant_of_the_file_wins_over_an_import_elsewhere(tmp_path: Path) -> None:
    files = {
        "src/config.ts": "export const E = '/api/v1';\n",
        "src/a.ts": "import { E as Base } from './config';\nconst E = '/own';\n"
        "fetch(`${E}/orders`);\nfetch(`${Base}/orders`);\n",
    }
    found = {path for _file, path, _token in _tokens(_write(tmp_path, files))}
    assert found == {"/own/orders", "/api/v1/orders"}


def test_a_class_field_on_an_imported_base(tmp_path: Path) -> None:
    files = {
        "src/config.ts": "export const E = '/api/v1';\n",
        "src/a.ts": "import { E } from './config';\nclass Orders {\n  private base = `${E}/orders`;\n"
        "  list() { return fetch(`${this.base}/open`); }\n}\n",
    }
    assert _tokens(_write(tmp_path, files)) == {("src/a.ts", "/api/v1/orders/open", "")}
