"""Calls through thin JS/TS wrappers that pass their path argument to a request."""

from __future__ import annotations

from pathlib import Path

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


def test_a_config_object_wrapper_with_an_imported_base(tmp_path: Path) -> None:
    files = {
        "src/constants/index.js": (
            "export const API_BASE_URL = process.env.REACT_APP_API || 'http://localhost:8080/api';\n"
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


def test_stacked_wrappers_travel_to_the_files_importing_them(tmp_path: Path) -> None:
    files = {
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


def test_a_parameter_shadowing_a_wrapper_is_not_it(tmp_path: Path) -> None:
    text = (
        "const api = { get: url => fetch(`/api${url}`) };\n"
        "function load(api) { return api.get('/users'); }\n"
        "api.get('/orders');\n"
    )
    assert _calls(_write(tmp_path, {"a.js": text})) == {("a.js", 3, "GET", "/api/orders")}
