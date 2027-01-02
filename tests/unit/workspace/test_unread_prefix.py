"""A call whose path starts with what a function returns."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.workspace.contracts import Contract
from repowise.core.workspace.diagnostics import UnmatchedReason, build_diagnostics
from repowise.core.workspace.extractors.http import HttpExtractor
from repowise.core.workspace.matching import annotate_consumer_targets, run_matching

CALL = "\nexport const members = (id) => fetch(`${teamBase(id)}/members`);\n"


def _route(path: str) -> Contract:
    return Contract(
        repo="api",
        contract_id=f"http::GET::{path}",
        contract_type="http",
        role="provider",
        file_path="routes.py",
        symbol_name="x",
        confidence=0.9,
    )


def _read(tmp_path: Path, source: str) -> tuple[list[str], dict[str, int]]:
    """The routes the calls of *source* are linked to, and the reasons of those with no link."""
    (tmp_path / "client.ts").write_text(source, encoding="utf-8")
    calls = HttpExtractor().extract(tmp_path, "web")
    assert calls
    contracts = [_route("/teams/{param}/members"), _route("/members"), *calls]
    annotate_consumer_targets(contracts, None)
    links = run_matching(contracts).links
    return [lk.contract_id for lk in links], build_diagnostics(contracts, links).unmatched_by_reason


@pytest.mark.parametrize(
    "function",
    [
        "const teamBase = (id) => `/teams/${id}`;",
        "const teamBase = (id: string): string => `/teams/${id}`\n",
        "function teamBase(id: string): string {\n  return `/teams/${id}`;\n}",
        "const teamBase = () => '/teams/1';",
        "const teamBase = (id) => `/teams/${id}`;\nlog('teamBase');",
        "const teamBase = (id) => `/teams/${encodeURIComponent(id)}`;",
        "const API = process.env.API_URL || 'http://localhost:80';\nconst teamBase = (t) => `${API}/teams/${t.id}`;",
        "const teamBase = (id) => `${import.meta.env.VITE_API_URL}/teams/${id}`;",
        "const API = '/teams';\nconst teamBase = (id) => `${API}/${id}`;",
        "// function teamBase(id) { return '/old'; }\nfunction teamBase(id) { return `/teams/${id}` }",
    ],
)
def test_a_prefix_written_once_is_read(tmp_path: Path, function: str) -> None:
    assert _read(tmp_path, function + CALL) == (["http::GET::/teams/{param}/members"], {})


@pytest.mark.parametrize(
    "function",
    [
        "const teamBase = (t) => t.org ? `/orgs/${t.org}` : `/teams/${t.id}`;",
        "const teamBase = (t) => t.org\n  ? `/orgs/${t.org}`\n  : `/teams/${t.id}`;",
        "function teamBase(t) {\n  if (t.org) return `/orgs/${t.org}`;\n  return `/teams/${t.id}`;\n}",
        "const teamBase = (t) => t.org ? 'https://api.test/orgs' : 'https://api.test/teams';",
        "function teamBase() {\n  return\n  '/teams/1';\n}",
        "const teamBase = (path) => `/teams${path}`;",
        "const teamBase = (path) => `/teams/${path}`;",
        "const config = { api: '/v1' };\nconst teamBase = (id) => `${config.api}/teams/${id}`;",
        "const API = config.api;\nconst teamBase = (id) => `${API}/teams/${id}`;",
        "const { API } = config;\nconst teamBase = (id) => `${API}/teams/${id}`;",
        "let API;\nif (on) API = '/v1';\nelse API = '/v2';\nconst teamBase = (id) => `${API}/teams/${id}`;",
        "const TEAM = on ? 'a/b' : 'c/d';\nconst teamBase = () => `/teams/${TEAM}`;",
        "const teamBase = (ids) => `/teams/${ids.join('/')}`;",
        "const teamBase = (id) => `/teams/${id}`;\nconst other = () => {\n  const id = 'me';\n  return id;\n};",
        "const teamBase = (id = 'acme/web') => `/teams/${id}`;",
        "const teamBase = id => id ? '/teams' : '/orgs';",
        "const teamBase = (a, b) => on ? a : b;",
        "const API = '/teams'\n  + '/active';\nconst teamBase = (id) => `${API}/${id}`;",
        "const teamBase = () => on ? `teams` : `orgs`;",
        "let teamBase;\nteamBase = id => id ? '/teams' : '/orgs';",
        "const teamBase = () => '/teams'\n  === current ? '/orgs' : '/admin';",
        'import { config } from "./config";\nconfig.api = "/v1";\nconst teamBase = (id) => `${config.api}/teams/${id}`;',
        "const teamBase = () => on ? './teams' : './orgs';",
        "const teamBase = () => on ? '/@me' : '/@all';",
        "function teamBase(id) { return `/teams/${id}` }\nfunction other() { function teamBase() { return '/orgs' } }",
        "const x = 1; const teamBase = () => x ? '/orgs' : '/teams';",
        "const teamBase: (id: string) => string =\n  id => id ? '/orgs' : '/teams';",
        "const API = on ? '/v1' : '/v2';\nconst teamBase = () => API;",
        "const teamBase = id => {\n  const root = '/orgs';\n  return id ? '/teams' : root;\n};",
        "const A = '/teams';\nconst B = '/orgs';\nconst teamBase = (id) => id ? A : B;",
        "let API = location.origin;\nAPI += '/v1';\nconst teamBase = (id) => `${API}/teams/${id}`;",
        "const teamBase = (id) => `/teams/` + id;",
        "const teamBase = (path) => `${path}/teams`;",
        "const teamBase = (id) => `${on ? '/v1' : '/v2'}/teams/${id}`;",
        "const root = () => '/v1';\nconst teamBase = (id) => `${root()}/teams/${id}`;",
        "const API = on ? '/v1' : '/v2';\nconst teamBase = (id) => `${API}/teams/${id}`;",
        "const teamBase = (id) => `/teams/${id}`;\nconst run = (teamBase) => teamBase(1);",
    ],
)
def test_a_prefix_that_is_not_one_text_links_to_nothing(tmp_path: Path, function: str) -> None:
    assert _read(tmp_path, function + CALL) == ([], {UnmatchedReason.UNKNOWN_PREFIX: 1})


def test_a_host_function_writes_no_path_of_a_later_statement(tmp_path: Path) -> None:
    source = "const teamBase = () => window.location.origin\n" + CALL + "const x = () => fetch('/x')\n"
    assert _read(tmp_path, source) == (["http::GET::/members"], {UnmatchedReason.NO_PROVIDER: 1})


@pytest.mark.parametrize(
    "function",
    [
        "const API = '/admin';\nconst teamBase = (id) => `${API}/teams/${id}`;",
        "const TEAM = 'org/1';\nconst teamBase = () => `/teams/${TEAM}`;",
    ],
)
def test_the_path_of_a_constant_is_kept(tmp_path: Path, function: str) -> None:
    source = function + CALL
    assert _read(tmp_path, source) == ([], {UnmatchedReason.NO_PROVIDER: 1})


def test_an_argument_that_is_a_path_is_not_one_segment(tmp_path: Path) -> None:
    source = "const teamBase = (id) => `/teams/${id}`;" + CALL.replace("(id)}", "('a/b')}")
    assert _read(tmp_path, source) == ([], {UnmatchedReason.UNKNOWN_PREFIX: 1})


@pytest.mark.parametrize(
    ("before", "argument"),
    [
        ("const team = 'acme/web';", "team"),
        ("const slug = 'acme/web';\nconst team = slug;", "team"),
        ("const slug = 'acme/web';\nconst team = slug as string;", "team"),
        ("const slug = 'acme/web';\nconst cfg = { team: slug };", "cfg.team"),
        ("const cfg = { team: 'acme/web' };\nconst team = cfg.team;", "team"),
        ("function myTeam() { return 'acme/web'; }", "myTeam()"),
        ("const { team } = { team: 'acme/web' };", "team"),
        ("const team = input ?? fallback;", "team"),
        ("let team;\n({ team } = { team: 'acme/web' });", "team"),
        ("const cfg = {};\ncfg.team = 'acme/web';", "cfg.team"),
        ("", "'me'"),
    ],
)
def test_an_argument_with_a_written_value_is_not_any_segment(
    tmp_path: Path, before: str, argument: str
) -> None:
    source = f"{before}\nconst teamBase = (id) => `/teams/${{id}}`;"
    source += CALL.replace("(id)}", f"({argument})}}")
    assert _read(tmp_path, source) == ([], {UnmatchedReason.UNKNOWN_PREFIX: 1})


@pytest.mark.parametrize(
    "function",
    [
        "function teamBase() {\n  if (typeof window !== 'undefined') return '';\n"
        "  return process.env.API_URL ?? 'http://localhost:80';\n}",
        "const teamBase = () => location.pathname === '/dev' ? 'http://localhost:80' : location.origin;",
        "const teamBase = () => `https://${window.location.host}`;",
        "const isDev = process.env.MODE === 'dev';\n"
        "const teamBase = () => isDev ? 'http://localhost:80' : window.location.origin;",
        "const API = process.env.API_URL;\nconst teamBase = (env) => env === 'dev' ? 'http://localhost:80' : API;",
    ],
)
def test_a_function_that_chooses_between_hosts_adds_no_path(tmp_path: Path, function: str) -> None:
    assert _read(tmp_path, function + CALL) == (["http::GET::/members"], {})


def test_an_awaited_prefix_is_seen(tmp_path: Path) -> None:
    source = "async function teamBase(id) {\n  return id ? '/teams' : '/orgs';\n}"
    source += CALL.replace("${teamBase", "${await teamBase")
    assert _read(tmp_path, source) == ([], {UnmatchedReason.UNKNOWN_PREFIX: 1})


def test_an_object_argument_ends_no_hole(tmp_path: Path) -> None:
    source = "const teamBase = ({ org }) => org ? '/orgs' : '/teams';"
    source += CALL.replace("(id)}", "({ org: id })}")
    assert _read(tmp_path, source) == ([], {UnmatchedReason.UNKNOWN_PREFIX: 1})


def test_a_local_of_another_function_is_not_the_imported_name(tmp_path: Path) -> None:
    source = 'import { API } from "./config";\nconst teamBase = (id) => `${API}/${id}`;\n'
    source += "function other() {\n  const API = '/teams';\n  return API;\n}" + CALL
    assert _read(tmp_path, source)[0] == []


def test_an_imported_function_may_return_only_a_host(tmp_path: Path) -> None:
    source = 'import { teamBase } from "./base";' + CALL
    assert _read(tmp_path, source) == (["http::GET::/members"], {})


def test_a_function_inside_another_is_not_the_one_the_call_sees(tmp_path: Path) -> None:
    other = "\nexport function other() {\n  const teamBase = (id) => `/teams/${id}`;\n  return teamBase(1);\n}"
    source = 'import { teamBase } from "./base";' + other + CALL
    assert _read(tmp_path, source) == ([], {UnmatchedReason.UNKNOWN_PREFIX: 1})


def test_a_linked_call_does_not_hide_an_unread_one(tmp_path: Path) -> None:
    source = "const teamBase = (t) => t.org ? '/orgs' : '/teams';" + CALL
    source += 'export const all = () => fetch("/members");\n'
    assert _read(tmp_path, source) == (["http::GET::/members"], {UnmatchedReason.UNKNOWN_PREFIX: 1})


def test_a_call_with_a_parameter_in_front_does_not_hide_it_either(tmp_path: Path) -> None:
    source = "const teamBase = (t) => t.org ? '/orgs' : '/teams';" + CALL
    source += "export const all = (slug) => fetch(`/${slug}/members`);\n"
    (tmp_path / "client.ts").write_text(source, encoding="utf-8")
    contracts = [_route("/{param}/members"), *HttpExtractor().extract(tmp_path, "web")]
    annotate_consumer_targets(contracts, None)
    links = run_matching(contracts).links
    assert len(links) == 1
    reasons = build_diagnostics(contracts, links).unmatched_by_reason
    assert reasons == {UnmatchedReason.UNKNOWN_PREFIX: 1}


def test_an_imported_prefix_that_reaches_nothing_is_unknown(tmp_path: Path) -> None:
    source = 'import { teamBase } from "./base";' + CALL.replace("/members", "/seats")
    assert _read(tmp_path, source) == ([], {UnmatchedReason.UNKNOWN_PREFIX: 1})


def test_a_base_held_in_a_name_is_no_call(tmp_path: Path) -> None:
    source = 'export const seats = () => fetch(`${BASE.replace(/x$/, "")}/seats`);\n'
    assert _read(tmp_path, source) == ([], {UnmatchedReason.NO_PROVIDER: 1})


def test_a_python_call_keeps_its_reason(tmp_path: Path) -> None:
    (tmp_path / "client.py").write_text(
        'import requests\n\n\ndef seats():\n    return requests.get(f"{base()}/seats")\n', encoding="utf-8"
    )
    calls = HttpExtractor().extract(tmp_path, "web")
    reasons = build_diagnostics([_route("/teams"), *calls], []).unmatched_by_reason
    assert reasons == {UnmatchedReason.NO_PROVIDER: 1}
