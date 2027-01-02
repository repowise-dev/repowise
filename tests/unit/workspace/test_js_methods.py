"""The verb a JS or TS client call sends, whoever reads the call."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.workspace.extractors.http import HttpExtractor

from .test_index_clients import _index_for

IMPORTED = 'import { apiFetch, apiPost } from "./http";\n'
AXIOS = 'import axios from "axios";\n'
METHODS = """\
export class Api {
  private async request(path: string, init?: RequestInit) {
    const res = await fetch(`${BASE}${path}`, init);
    if (!res.ok) throw new Error("failed");
    return res;
  }
  private async post<T>(path: string, body: unknown): Promise<T> {
    return (await this.request(path, { method: "POST", body })).json();
  }
"""

LOCAL = "function apiFetch(path, init) { return fetch(path, init); }\n"
CASES = [
    pytest.param(
        IMPORTED + 'export const pin = (on) => apiFetch("/pin", { method: on ? "PUT" : "DELETE" });',
        {"PUT /pin", "DELETE /pin"},
        id="a choice of two verbs is two calls",
    ),
    pytest.param(
        IMPORTED
        + 'export function save() {\n  const init = { method: "PUT" };\n  return apiFetch("/save", init);\n}',
        {"PUT /save"},
        id="options held in a local",
    ),
    pytest.param(
        AXIOS + 'export const pin = (on) => axios({ url: "/pin", method: on ? "put" : "delete" });',
        {"PUT /pin", "DELETE /pin"},
        id="axios config",
    ),
    pytest.param(
        IMPORTED
        + 'export function act() {\n  const method = "PUT";\n  const init = { method };\n'
        '  {\n    const method = "DELETE";\n    return apiFetch("/act", init);\n  }\n}',
        {"PUT /act"},
        id="a name is read where the options are written",
    ),
    pytest.param(
        IMPORTED
        + 'export function act() {\n  const init = { method: "DELETE" };\n'
        '  return apiFetch("/act", { method: "PUT", ...init, headers: {}, });\n}',
        {"DELETE /act"},
        id="a later spread wins",
    ),
    pytest.param(
        IMPORTED
        + 'export function act() {\n  const method = "PUT";\n  const init = { method };\n'
        '  {\n    const method = "DELETE";\n    return apiFetch("/act", { method });\n  }\n}',
        {"DELETE /act"},
        id="options like earlier ones are read where they stand",
    ),
    pytest.param(
        IMPORTED
        + 'export function act() {\n  const method = "PUT";\n  const init = { method };\n'
        '  {\n    const method = "DELETE";\n    return apiFetch("/act", { ...init });\n  }\n}',
        {"PUT /act"},
        id="a spread keeps the verb it was written with",
    ),
    pytest.param(
        IMPORTED
        + 'export function add(body) {\n  const defaults = { method: "POST" };\n'
        '  const init = { ...defaults, headers };\n  return apiFetch("/orders", { ...init, body });\n}',
        {"POST /orders"},
        id="a spread of a spread",
    ),
    pytest.param(
        AXIOS + 'export function act() {\n  const method = "PUT";\n  const config = { url: "/act", method };\n'
        '  {\n    const method = "DELETE";\n    return axios(config);\n  }\n}',
        {"PUT /act"},
        id="a held axios config keeps the verb it was written with",
    ),
    pytest.param(
        'export function act() {\n  const methodInfo = { method: "POST" };\n  audit("/orders", { sent: { method: "card" } }, methodInfo);\n}',
        set(),
        id="a function that is no client",
    ),
    pytest.param(
        IMPORTED + 'export const pay = () => apiFetch("/pay", { method: "card" });',
        {"GET /pay"},
        id="a body field called method",
    ),
    pytest.param(
        IMPORTED + 'export const pay = (kind) => apiPost("/pay", { method: kind });',
        {"POST /pay"},
        id="the name carries the verb",
    ),
    pytest.param(
        IMPORTED
        + 'export function add(target) {\n  const hook = { url: target, method: "GET" };\n'
        '  return apiPost("/hooks", hook);\n}',
        {"POST /hooks"},
        id="a held body does not change the verb of the name",
    ),
    pytest.param(
        IMPORTED
        + 'export function add(target) {\n  const hook = { url: target, method: "GET" };\n'
        '  audit("/hooks", { ...hook, on: true });\n  return apiPost("/hooks", { ...hook, on: true });\n}',
        {"POST /hooks"},
        id="nor does one spread into the body, or make a call of a function that is no client",
    ),
    pytest.param(
        IMPORTED
        + 'export function add(url) {\n  const method = "GET";\n  logger.info("/hooks", { method: method as Verb });\n'
        '  apiPost("/more", { method: method as Verb });\n  return apiPost("/hooks", { url, method });\n}',
        {"POST /hooks", "POST /more"},
        id="nor does a field of the body that a local fills",
    ),
    pytest.param(
        IMPORTED
        + 'export function add(url) {\n  const hook = { url, method: "DELETE" };\n'
        '  requestPost("/one", hook);\n  restPost("/rest", hook);\n  apiJSONPost("/json", hook);\n  send("/two", { method: "POST" }, hook);\n'
        '  return apiPost("/hooks", { method: "POST", ...hook });\n}',
        {"POST /one", "POST /rest", "POST /json", "POST /two", "POST /hooks"},
        id="a verb the call spells wins over one a local holds",
    ),
    pytest.param(
        IMPORTED
        + 'export function add(url) {\n  const hook = { url, method: "GET" };\n'
        '  return fetchPost("/hooks", { method: "POST", ...hook });\n}',
        {"POST /hooks"},
        id="also under a name that may say what is read",
    ),
    pytest.param(
        IMPORTED
        + 'export const add = () => apiPost("/add", { method: HttpMethod.PUT });\n'
        'export const ask = () => apiPost("/ask", { method: "OPTIONS" });\n'
        'export const drop = () => apiPost("/drop", { method: DELETE });',
        {"PUT /add", "OPTIONS /ask", "DELETE /drop"},
        id="a constant of an enum and any verb are spelled out",
    ),
    pytest.param(
        IMPORTED + 'export const log = (isNew) => logger.info("/orders", { method: isNew ? "POST" : "PUT" });',
        set(),
        id="a choice of verbs does not make a function a client",
    ),
    pytest.param(
        AXIOS + 'export function poll() {\n  const defaults = { method: "POST" };\n  const config = {\n'
        '    ...defaults,\n    // Ask for it\n    method: "GET",\n    url: "/job",\n  };\n  return axios.request(config);\n}',
        {"GET /job"},
        id="a comment before the entry",
    ),
    pytest.param(
        IMPORTED + 'export const put = () => apiPost("/put", { method: "PUT" } as RequestInit);',
        {"PUT /put"},
        id="a method written in the call, whatever the name",
    ),
    pytest.param(
        "function loadPost(path: string) { return fetch(new URL(path, location.origin)); }\n"
        'export const first = () => loadPost("/posts/1");',
        {"GET /posts/1"},
        id="a name that says what is read",
    ),
    pytest.param(
        AXIOS + 'export function add() {\n  const $config = { url: "/add", method: "POST" };\n  return axios($config);\n}',
        {"POST /add"},
        id="a local with a dollar sign",
    ),
    pytest.param(
        IMPORTED
        + 'export function add(target) {\n  const hook = { url: target, method: "GET" };\n'
        '  return apiFetch("/hooks", hook, { method: "POST" });\n}',
        {"POST /hooks"},
        id="the options come after the body",
    ),
    pytest.param(
        IMPORTED + 'export const later = () => apiFetch("/later", () => go({ method: "POST" }));',
        {"GET /later"},
        id="a callback's own call",
    ),
    pytest.param(
        IMPORTED + "export const add = () => apiFetch('/add', { method: `post` });",
        {"POST /add"},
        id="a verb in backticks",
    ),
    pytest.param(
        "function apiFetch(path, init) { return fetch(path, init); }\n"
        'export const pin = (on) => apiFetch("/pin", { method: on ? "PUT" : "DELETE" });',
        {"PUT /pin", "DELETE /pin"},
        id="two verbs for a wrapper of this file",
    ),
    pytest.param(
        "function apiFetch(path, init) { return fetch(path, init); }\n"
        'export const pin = (on) => apiFetch("/pin", { method: on ? HttpMethod.PUT : HttpMethod.DELETE });',
        {"PUT /pin", "DELETE /pin"},
        id="two constants for a wrapper of this file",
    ),
    pytest.param(
        LOCAL + 'export const pin = (on) => apiFetch("/pin", { method: on ? "PUT" : "DELETE", headers: { ...auth } });',
        {"PUT /pin", "DELETE /pin"},
        id="a spread in the headers names no verb",
    ),
    pytest.param(
        'const base = { method: "PUT" };\nexport const act = () => fetch("/act", { ...base, ["method"]: "PATCH" });',
        {"PATCH /act"},
        id="a key in brackets",
    ),
    pytest.param(
        LOCAL + 'export const act = () => apiFetch("/act", { ["method"]: "PATCH" });',
        {"PATCH /act"},
        id="a key in brackets for a wrapper of this file",
    ),
    pytest.param(
        LOCAL + 'export const act = (on) => apiFetch("/act", { ...base, method: on ? "PUT" : "PATCH" });',
        {"PUT /act", "PATCH /act"},
        id="a spread before the two verbs",
    ),
    pytest.param(
        IMPORTED + 'export const add = (url, on) => apiPost("/hooks", { url, method: on ? "POST" : "PUT" });',
        {"POST /hooks"},
        id="a choice in the body of a call named for its verb",
    ),
    pytest.param(
        LOCAL + 'const extra = { headers: {} };\n'
        'export const act = (on) => apiFetch("/act", { method: on ? "PUT" : "PATCH", ...extra });',
        {"PUT /act", "PATCH /act"},
        id="a later spread that names no method",
    ),
    pytest.param(
        'export const act = (user) => fetch("/act", { method: user?.id ? "PUT" : "POST" });',
        {"PUT /act", "POST /act"},
        id="a choice on an optional member",
    ),
    pytest.param(
        AXIOS + 'export function act() {\n  const config = { method: "PUT", baseURL: "/api" } as const;\n  return axios("/act", config);\n}',
        {"PUT /api/act"},
        id="a base in the options a local holds",
    ),
    pytest.param(
        'export const act = () => { logger.info("/act", { "method": `POST` }); logger.info("/b", { method: on ? "POST" : "post" }); return fetch("/all"); };',
        {"GET /all"},
        id="a log line is no call",
    ),
]


async def _calls(tmp_path: Path, source: str) -> tuple[set[str], int]:
    """The calls of *source* read with its index, as ``"VERB path"``, and how many were left out."""
    (tmp_path / "client.ts").write_text(source, encoding="utf-8")
    index = await _index_for(tmp_path, "client.ts", source)
    stats: dict[str, int] = {}
    try:
        rows = HttpExtractor().extract(tmp_path, "web", repo_index=index, stats=stats)
    finally:
        await index.close()
    return {f"{c.meta['method']} {c.meta['path']}" for c in rows}, stats.get(
        "http_consumer_unresolved", 0
    )


@pytest.mark.parametrize(("source", "expected"), CASES)
async def test_the_verb_is_the_one_the_call_sends(
    tmp_path: Path, source: str, expected: set[str]
) -> None:
    found, _ = await _calls(tmp_path, source)
    assert found == expected


@pytest.mark.parametrize(
    "source",
    [
        IMPORTED + 'export const act = (method) => apiFetch("/act", { method });',
        IMPORTED + 'export const act = (a) => apiFetch("/act", a ? { method: "PUT" } : undefined);',
        IMPORTED + 'export const act = (a) => apiFetch("/act", { ...(a ? { method: "PUT" } : {}) });',
        IMPORTED + 'export const act = (a, verb) => apiFetch("/act", { ...(a && { method: verb }) });',
        IMPORTED + 'export const act = (a, method) => apiFetch("/act", { ...(a ? { method } : {}) });',
        AXIOS + 'export const act = () => axios({ url: "/act", method: "propfind" });',
        AXIOS + 'export const act = (verb) => axios({ url: "/act", method: verb });',
        'export const act = (verb) => fetch("/act", { method: verb });',
        IMPORTED + 'export const act = (verb) => apiFetch("/act", { method: `${verb}` });',
        LOCAL + 'export const act = (o) => apiFetch("/act", { method: o.method ?? HttpMethod.POST });',
        LOCAL + 'export const act = (o) => apiFetch("/act", { method: "POST", ...o.init });',
        LOCAL + 'export function act(o) {\n  const init = { method: "POST", ...o.init };\n  return apiFetch("/act", init);\n}',
        'export const act = (on) => fetch("/act", on ? { method: "OPTIONS" } : undefined);',
        'export const act = (on) => fetch("/act", on ? { ["method"]: "PUT" } : undefined);',
        LOCAL + 'export const act = (o, method) => apiFetch("/act", { method: "PUT", ...o.init, body: JSON.stringify({ method }) });',
        'const base = { method: "PUT" };\nexport const act = (verb) => fetch("/act", { ...base, [`method`]: verb });',
        'const init = { method: "PUT" };\nexport const act = (key) => fetch("/act", { ...init, [key]: "DELETE" });',
        LOCAL + 'const edit = { method: "PUT" };\n'
        'export const act = (on) => apiFetch("/act", { method: "POST", ...(on && edit) });',
        LOCAL + "export function act(verb: string) { return apiFetch('/act', { method: verb }); }",
        'const base = { method: "POST" };\nconst edit = { method: "PUT" };\n'
        'export const act = (on) => fetch("/act", { ...base, ...(on ? edit : {}) });',
        IMPORTED + 'export function act(o) {\n  const init = { method: o.method ?? HttpMethod.POST };\n  return apiFetch("/act", init);\n}',
        IMPORTED + 'export function act(url) {\n  const hook = { url, method: "GET" };\n  return fetchPost("/act", hook);\n}',
    ],
)
async def test_an_unknown_verb_is_counted_once_and_never_a_get(
    tmp_path: Path, source: str
) -> None:
    assert await _calls(tmp_path, source) == (set(), 1)


def test_an_unknown_verb_is_counted_without_an_index(tmp_path: Path) -> None:
    source = LOCAL + "export function act(verb) { return apiFetch('/act', { method: verb }); }"
    (tmp_path / "client.ts").write_text(source, encoding="utf-8")
    stats: dict[str, int] = {}
    assert HttpExtractor().extract(tmp_path, "web", stats=stats) == []
    assert stats["http_consumer_unresolved"] == 1


async def test_a_call_in_a_comment_is_not_counted(tmp_path: Path) -> None:
    source = IMPORTED + '// apiFetch("/act", { method: verb });\nexport const all = () => apiFetch("/all");'
    assert await _calls(tmp_path, source) == ({"GET /all"}, 0)


async def test_an_unknown_verb_of_a_method_is_counted_once(tmp_path: Path) -> None:
    act = '  act(method: string) {\n    return this.request("/act", { method });\n  }\n}\n'
    request_only = METHODS[: METHODS.index("  private async post")]
    assert await _calls(tmp_path, request_only + act) == (set(), 1)


async def test_a_local_handed_to_a_call_with_no_http_name_settles_nothing(tmp_path: Path) -> None:
    source = METHODS[: METHODS.index("  private async post")]
    source += "  search(path: string, filters: Filters) {\n    return this.request(path + query(filters));\n  }\n"
    source += '  drops() {\n    const filters = { method: "DELETE" };\n    return this.search("/logs", filters);\n  }\n}\n'
    found, _ = await _calls(tmp_path, source)
    assert "DELETE /logs" not in found


async def test_a_method_around_the_request_keeps_its_verb(tmp_path: Path) -> None:
    pin = '  pin(on: boolean) {\n    return this.request("/pin", { method: on ? "PUT" : "DELETE" });\n  }\n'
    source = METHODS + '  make(b: unknown) {\n    return this.post<Made>("/made", b);\n  }\n' + pin
    source += '  pay(kind: string) {\n    return this.post<Paid>("/paid", { method: kind });\n  }\n}\n'
    expected = {"POST /made", "PUT /pin", "DELETE /pin", "POST /paid"}
    found, _ = await _calls(tmp_path, source)
    assert found == expected
