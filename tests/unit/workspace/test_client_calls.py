"""The shared HTTP client-call layer: URL expression resolution per language,
method inference from an argument, and the contract loop the dialects share.

The claim under test is that a URL argument is read as an *expression* and
refused when it cannot be settled in the file, so a guessed edge never forms.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from repowise.core.workspace.extractors.base import ScanContext, iter_source_files
from repowise.core.workspace.extractors.http import HttpExtractor
from repowise.core.workspace.extractors.http.client_calls import (
    ClientCallMatch,
    consumer_contracts,
    method_from_argument,
)
from repowise.core.workspace.extractors.http.dialect import (
    build_consumer_contract,
    method_from_callee,
)
from repowise.core.workspace.extractors.http.paths import (
    absolute_host,
    extract_path_from_url,
    flatten_interpolations,
    host_prefix,
)
from repowise.core.workspace.extractors.socket import SocketExtractor
from repowise.core.workspace.extractors.strings import (
    CSHARP_SYNTAX,
    GO_SYNTAX,
    JAVA_SYNTAX,
    JS_SYNTAX,
    KOTLIN_SYNTAX,
    PHP_SYNTAX,
    PYTHON_SYNTAX,
    RUBY_SYNTAX,
    RUST_SYNTAX,
    _rebound_names,
    call_arguments,
    resolve_string,
    split_first_arg,
    string_constants,
)


class TestLiterals:
    @pytest.mark.parametrize(
        ("syntax", "expr", "expected"),
        [
            (JS_SYNTAX, "'/api/users'", "/api/users"),
            (JS_SYNTAX, "`${BASE}/users/${id}`", "${BASE}/users/${id}"),
            (JS_SYNTAX, '`/a/${id}${q ? `?${q}` : ""}`', '/a/${id}${q ? `?${q}` : ""}'),
            (PYTHON_SYNTAX, '"/api/users"', "/api/users"),
            (PYTHON_SYNTAX, 'f"{base}/users/{uid}"', "${base}/users/${uid}"),
            (PYTHON_SYNTAX, 'r"/raw"', "/raw"),
            (RUST_SYNTAX, '"http://svc/health"', "http://svc/health"),
            (CSHARP_SYNTAX, '$"{_baseUrl}/vix/{id}/bid"', "${_baseUrl}/vix/${id}/bid"),
            (CSHARP_SYNTAX, '@"/verbatim/{notinterp}"', "/verbatim/{notinterp}"),
            (GO_SYNTAX, '"/api/v1"', "/api/v1"),
            (GO_SYNTAX, "`/raw/path`", "/raw/path"),
            (
                RUBY_SYNTAX,
                '"#{BASE_URL}/accounts/#{@account_id}"',
                "${BASE_URL}/accounts/${@account_id}",
            ),
            (RUBY_SYNTAX, "'#{not_interpolated}'", "#{not_interpolated}"),
            (KOTLIN_SYNTAX, '"$TEST_SERVER/echo_query"', "${TEST_SERVER}/echo_query"),
            (KOTLIN_SYNTAX, '"${server.url}/x"', "${server.url}/x"),
            (KOTLIN_SYNTAX, '"""$BASE/raw"""', "${BASE}/raw"),
            (PHP_SYNTAX, '"$base/users/{$id}"', "${base}/users/${id}"),
            (PHP_SYNTAX, "'$literal/x'", "$literal/x"),
        ],
    )
    def test_literal_bodies(self, syntax, expr, expected):
        assert resolve_string(expr, syntax) == expected

    @pytest.mark.parametrize(
        ("syntax", "expr"),
        [
            (JS_SYNTAX, "path"),
            (JS_SYNTAX, '"/a" + buildPath(id)'),
            (JS_SYNTAX, "buildPath(id)"),
            (JS_SYNTAX, "`/a` || `/b`"),
            (PYTHON_SYNTAX, 'b"/bytes"'),
            (PYTHON_SYNTAX, 'f"/x/{{literal}}"'),
            (RUST_SYNTAX, "&url"),
            (GO_SYNTAX, "u"),
        ],
    )
    def test_unsettled_expressions_are_refused(self, syntax, expr):
        assert resolve_string(expr, syntax) is None


class TestFormatCalls:
    def test_rust_format(self):
        expr = 'format!("{}/systems/{}", base, id)'
        assert resolve_string(expr, RUST_SYNTAX) == "${x}/systems/${x}"

    def test_go_sprintf(self):
        expr = 'fmt.Sprintf("%s/%s/@v/%s.zip", proxy, mod, ver)'
        assert resolve_string(expr, GO_SYNTAX) == "${x}/${x}/@v/${x}.zip"

    def test_java_string_format(self):
        expr = 'String.format("https://api.example.com/v3/price?ids=%s", ids)'
        assert resolve_string(expr, JAVA_SYNTAX) == "https://api.example.com/v3/price?ids=${x}"

    def test_a_format_call_whose_template_is_not_a_literal_is_refused(self):
        assert resolve_string("fmt.Sprintf(tmpl, a)", GO_SYNTAX) is None


class TestUnwrapAndConcat:
    def test_java_uri_create_is_unwrapped(self):
        assert resolve_string('URI.create(base + "/echo")', JAVA_SYNTAX) == "${base}/echo"

    def test_js_concat_with_a_trailing_name(self):
        assert resolve_string("'/users/' + id", JS_SYNTAX) == "/users/${id}"

    def test_go_concat_with_a_trailing_name(self):
        assert resolve_string('"/users/" + id', GO_SYNTAX) == "/users/${id}"

    def test_php_concat(self):
        assert resolve_string("$this->base . '/contacts/' . $id", PHP_SYNTAX) == (
            "${$this->base}/contacts/${$id}"
        )

    def test_concat_with_a_call_is_refused(self):
        assert resolve_string('base + "/" + fmt(x)', GO_SYNTAX) is None

    def test_a_converted_name_past_the_base_is_a_parameter(self):
        expr = 'base + "/catalogue/" + req.body.id.toString()'
        assert resolve_string(expr, JS_SYNTAX) == "${base}/catalogue/${req.body.id}"
        assert resolve_string('getBase() + "/x"', JS_SYNTAX) is None
        assert resolve_string('base.trim() + "/x"', JS_SYNTAX) is None
        assert resolve_string('"/a/" + cfg.getBasePath()', JS_SYNTAX) is None

    def test_python_concat_and_format_method(self):
        assert resolve_string('"/product/" + product', PYTHON_SYNTAX) == "/product/${product}"
        expr = "'/api/rate/{}/{}'.format(item['sku'], randint(1, 5))"
        assert resolve_string(expr, PYTHON_SYNTAX) == "/api/rate/${x}/${x}"
        assert resolve_string("'/a/{}'.format(x).strip()", PYTHON_SYNTAX) is None
        assert resolve_string("tmpl.format(x)", PYTHON_SYNTAX) is None
        assert resolve_string('"/x/{{y}}".format(a)', PYTHON_SYNTAX) is None

    def test_node_util_format(self):
        expr = 'util.format("http://carts%s/carts", domain)'
        assert resolve_string(expr, JS_SYNTAX) == "http://carts${x}/carts"
        assert resolve_string('util.format("/a%20b/%s", x)', JS_SYNTAX) == "/a%20b/${x}"

    def test_a_concat_of_two_names_carries_no_path(self):
        assert resolve_string("c.InfoAPIURL + id.Name", GO_SYNTAX) == "${c.InfoAPIURL}${id.Name}"


class TestConstantFolding:
    def test_python_single_assignment_folds(self):
        content = 'BASE = "http://svc"\nurl = f"{BASE}/users"\nrequests.get(url)\n'
        constants = string_constants(content, PYTHON_SYNTAX)
        assert resolve_string("url", PYTHON_SYNTAX, constants) == "http://svc/users"

    def test_a_reassigned_name_is_retired(self):
        content = 'url = "/a"\nurl = "/b"\n'
        assert string_constants(content, PYTHON_SYNTAX) == {}

    def test_go_short_declaration(self):
        content = 'u := fmt.Sprintf("%s/x", base)\nresp, err := http.Get(u)\n'
        constants = string_constants(content, GO_SYNTAX)
        # A format call bound once folds at the call site like a literal.
        assert resolve_string("u", GO_SYNTAX, constants) == "${x}/x"
        assert resolve_string("other", GO_SYNTAX, constants) is None
        content = 'const liveReloadSourceURL = "https://example.com/livereload.js"\n'
        constants = string_constants(content, GO_SYNTAX)
        assert resolve_string("liveReloadSourceURL", GO_SYNTAX, constants) == (
            "https://example.com/livereload.js"
        )

    def test_ruby_frozen_constant(self):
        content = "CLEARBIT_ENDPOINT = 'https://person.clearbit.com/v2/find'.freeze\n"
        constants = string_constants(content, RUBY_SYNTAX)
        assert resolve_string("CLEARBIT_ENDPOINT", RUBY_SYNTAX, constants) == (
            "https://person.clearbit.com/v2/find"
        )

    def test_ruby_interpolated_constant_folds_inline(self):
        content = "BASE_URL = 'https://api.dyte.io/v2'\n"
        constants = string_constants(content, RUBY_SYNTAX)
        expr = '"#{BASE_URL}/accounts/#{@account_id}/kit"'
        assert resolve_string(expr, RUBY_SYNTAX, constants) == (
            "https://api.dyte.io/v2/accounts/${@account_id}/kit"
        )

    def test_java_field_initialiser(self):
        content = 'private static final String BASE = "https://svc/api";\n'
        constants = string_constants(content, JAVA_SYNTAX)
        assert resolve_string('BASE + "/users"', JAVA_SYNTAX, constants) == "https://svc/api/users"

    def test_kotlin_const_val(self):
        content = 'const val TEST_SERVER = "http://127.0.0.1:8080"\n'
        constants = string_constants(content, KOTLIN_SYNTAX)
        assert resolve_string('"$TEST_SERVER/echo"', KOTLIN_SYNTAX, constants) == (
            "http://127.0.0.1:8080/echo"
        )

    def test_php_variable_and_const(self):
        content = "$base = 'https://svc';\nconst PATH = '/x';\n"
        constants = string_constants(content, PHP_SYNTAX)
        assert resolve_string("$base . PATH", PHP_SYNTAX, constants) == "https://svc/x"

    def test_a_comparison_is_not_an_assignment(self):
        assert string_constants('if (a == "x") {}\n', JAVA_SYNTAX) == {}

    @pytest.mark.parametrize(
        ("syntax", "content"),
        [
            (GO_SYNTAX, 'base := "http://host"\nbase += "/v1"\n'),
            (GO_SYNTAX, 'url := "https://host/v1"\nurl, err = build(id)\n'),
            (PHP_SYNTAX, "$b = 'http://host';\n$b .= '/v1';\n"),
            (KOTLIN_SYNTAX, 'var b = "http://host"\nb += "/v1"\n'),
        ],
    )
    def test_a_compound_or_multiple_assignment_retires_the_name(self, syntax, content):
        assert string_constants(content, syntax) == {}

    def test_a_field_assignment_is_not_a_local(self):
        content = 'this.baseUrl = "https://prod/api";\nString f(String baseUrl) {}\n'
        assert string_constants(content, JAVA_SYNTAX) == {}

    @pytest.mark.parametrize(
        ("syntax", "content"),
        [
            (JAVA_SYNTAX, '/** String url = "/v1/example"; */\n'),
            (KOTLIN_SYNTAX, '// val base = "/v1/example"\n'),
            (RUBY_SYNTAX, "# BASE = 'https://h/root'\n"),
        ],
    )
    def test_an_assignment_in_a_comment_is_not_a_binding(self, syntax, content):
        assert string_constants(content, syntax) == {}

    def test_an_unwrap_or_format_call_must_be_the_whole_expression(self):
        constants = {"BASE": '"https://h/root"'}
        assert resolve_string('URI.create(BASE).resolve("/v2")', JAVA_SYNTAX, constants) is None
        assert resolve_string('fmt.Sprintf("%s/api", b) + "/v2"', GO_SYNTAX) is None
        assert resolve_string("URI.parse(BASE) + '/x'", RUBY_SYNTAX, constants) is None

    def test_a_doubled_percent_is_a_literal(self):
        assert resolve_string('fmt.Sprintf("/a/100%%/%s", x)', GO_SYNTAX) == "/a/100%/${x}"

    def test_csharp_escaped_braces_are_refused(self):
        assert resolve_string('$"/a/{{lit}}/{id}"', CSHARP_SYNTAX) is None


class TestMethodFromArgument:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("'GET'", "GET"),
            ('"post"', "POST"),
            ("http.MethodGet", "GET"),
            ("HttpMethod.POST", "POST"),
            ("HTTPMethods.Get", "GET"),
            ("Net::HTTP::Get", "GET"),
            ("o.Method", None),
            ("method", None),
            ("options", None),
            ("GET", "GET"),
            ('"BUY"', None),
        ],
    )
    def test_verbs(self, text, expected):
        assert method_from_argument(text) == expected


class TestArgumentScanning:
    def test_call_arguments_split_at_top_level(self):
        src = 'http.NewRequest(http.MethodGet, fmt.Sprintf("%s/x", a), nil)'
        assert call_arguments(src, src.index("(")) == [
            "http.MethodGet",
            'fmt.Sprintf("%s/x", a)',
            "nil",
        ]

    def test_an_unclosed_call_is_none_and_no_arguments_is_empty(self):
        assert call_arguments("f(a, b", 1) is None
        assert call_arguments("f( )", 1) == []

    def test_split_first_arg_keeps_the_rest(self):
        assert split_first_arg("`/a/${f(x, y)}`, { method: 'POST' }") == (
            "`/a/${f(x, y)}`",
            " { method: 'POST' }",
        )


class TestLiteralSpan:
    def test_a_capture_cut_at_an_inner_quote_reads_the_whole_template(self):
        from repowise.core.workspace.extractors.http.js_clients import fetch_calls

        content = "fetch(`https://h/v1/links?${new URLSearchParams({ a: 'x' })}`)"
        (row,) = fetch_calls(content)
        assert row.url == "`https://h/v1/links?${new URLSearchParams({ a: 'x' })}`"
        assert resolve_string(row.url, JS_SYNTAX) == row.url[1:-1]

    def test_a_nested_template_keeps_the_fetch_method(self):
        from repowise.core.workspace.extractors.http.js_clients import fetch_calls, wrapper_calls

        content = (
            'fetch(`${API}/repos${q ? `?${q}` : ""}`, { method: "POST" });\n'
            'apiCall(`/wins${q ? `?${q}` : ""}`, { method: "DELETE" });\n'
        )
        (row,) = fetch_calls(content)
        assert (row.url, row.method) == ('`${API}/repos${q ? `?${q}` : ""}`', "POST")
        (row,) = wrapper_calls(content, frozenset())
        assert (row.url, row.method) == ('`/wins${q ? `?${q}` : ""}`', "DELETE")


class TestFetchCallee:
    @pytest.mark.parametrize(
        "content",
        [
            "if (m.startsWith('Failed to fetch (') && m.endsWith(')')) {}",
            "const hint = \"call fetch('/api/x') first\";",
            "prefetch('/api/x');",
            "refetch('/api/x');",
            "this.#fetch('/api/x');",
            "router.fetch('/api/x');",
            "router\n  .fetch('/api/x');",
            "router.\n  fetch('/api/x');",
            "it('doesn\\'t', () => 'Failed to fetch (' + ')');",
        ],
    )
    def test_text_that_only_looks_like_a_fetch_call_is_not_read(self, content):
        from repowise.core.workspace.extractors.http.js_clients import fetch_calls

        assert list(fetch_calls(content)) == []

    @pytest.mark.parametrize(
        ("content", "url"),
        [
            ("fetch('/x');", "'/x'"),
            ("await fetch(`/x`);", "`/x`"),
            ("window.fetch('/x');", "'/x'"),
            ("globalThis.fetch('/x');", "'/x'"),
            ("window\n  .fetch('/x');", "'/x'"),
            ("window?.fetch('/x');", "'/x'"),
            ("return fetch('/x');", "'/x'"),
            ("<p>Don't</p>\n<a onClick={() => fetch('/x')} />", "'/x'"),
            ("<p>Don't wait</p><a onClick={() => fetch('/x')} />", "'/x'"),
            ("ofetch('/x');", "'/x'"),
            ("$fetch('/x');", "'/x'"),
            ("const a = `${await fetch('/x')}`;", "'/x'"),
        ],
    )
    def test_a_fetch_call_is_still_read(self, content, url):
        from repowise.core.workspace.extractors.http.js_clients import fetch_calls

        (row,) = fetch_calls(content)
        assert (row.url, row.method) == (url, None)


class TestOptionsMethod:
    def test_a_method_on_a_later_line_of_the_options_is_read(self):
        from repowise.core.workspace.extractors.http.js_clients import fetch_calls, wrapper_calls

        content = (
            "await apiRequest(`/api/sessions/${id}`, {\n"
            "  headers: { 'Content-Type': 'application/json' },\n"
            "  method: 'DELETE',\n"
            "});\n"
            "fetch('/api/events', {\n  headers: { a: 'b' },\n  method: 'POST',\n});\n"
        )
        (row,) = wrapper_calls(content, frozenset())
        assert row.method == "DELETE"
        (row,) = fetch_calls(content)
        assert row.method == "POST"

    def test_a_method_inside_the_body_is_not_the_verb(self):
        from repowise.core.workspace.extractors.http.js_clients import fetch_calls

        content = "fetch('/api/rpc', { body: JSON.stringify({ method: 'DELETE' }) });"
        (row,) = fetch_calls(content)
        assert row.method is None

    @pytest.mark.parametrize(
        ("options", "method"),
        [
            ("{ method: 'DELETE' as const }", "DELETE"),
            ("{ method: 'POST' } as RequestInit", "POST"),
            ("{ method: 'POST' } as unknown as RequestInit", "POST"),
            ("{ method: 'PATCH' as unknown as Method }", "PATCH"),
            ("{ method: 'POST' } satisfies RequestInit", "POST"),
            ("{ ...opts, method: 'PUT' }", "PUT"),
            ("{ headers }", None),
            ("{ body: { method } }", None),
            # A method that is there and not read is not the GET of a call without one.
            ("{ method: 'card', amount: 10 }", ""),
            ("{ method }", ""),
            ("{ method: verb ?? 'POST' }", ""),
        ],
    )
    def test_the_options_method_reads_through_casts_and_spreads(self, options, method):
        from repowise.core.workspace.extractors.http.js_clients import fetch_calls

        (row,) = fetch_calls(f"fetch('/api/a', {options});")
        assert row.method == method

    @pytest.mark.parametrize(
        "source",
        [
            "fetch('/api/a', { method: id ? 'PUT' : 'POST' });",
            "const method = id ? 'PUT' : 'POST';\nfetch('/api/a', { method });",
        ],
    )
    def test_a_choice_of_two_methods_is_two_calls(self, source):
        from repowise.core.workspace.extractors.http.js_clients import fetch_calls

        assert [r.method for r in fetch_calls(source)] == ["PUT", "POST"]

    def test_one_url_fetched_twice_gives_a_row_per_call(self):
        from repowise.core.workspace.extractors.http.js_clients import fetch_calls

        content = "fetch('/api/a');\nfetch('/api/a', { method: 'POST' });\n"
        assert [r.method for r in fetch_calls(content)] == [None, "POST"]

    def test_a_typed_wrapper_call_is_read_with_its_name_verb(self):
        from repowise.core.workspace.extractors.http.js_clients import wrapper_calls

        content = (
            "return apiGet<Paginated<CommitResponse>>(`/api/repos/${repoId}/commits`, {\n"
            "  limit,\n});\n"
            "return apiDelete<{ ok: boolean }>(`/api/repos/${repoId}`);\n"
            'return apiPost<Paginated<Array<Commit>>>("/api/commits");\n'
        )
        rows = list(wrapper_calls(content, frozenset()))
        assert [r.callee for r in rows] == ["apiGet", "apiDelete", "apiPost"]
        assert {r.method for r in rows} == {None}
        assert [method_from_callee(r.callee) for r in rows] == ["GET", "DELETE", "POST"]


class TestConsumerContracts:
    def _ctx(self, content: str, suffix: str = ".go") -> ScanContext:
        return ScanContext("svc", f"client{suffix}", suffix, content, {}, None)

    def test_method_falls_back_to_the_callee_name(self):
        content = 'apiPost("/users")'
        rows = [ClientCallMatch(client="w", url='"/users"', offset=0, callee="apiPost")]
        (c,) = consumer_contracts(self._ctx(content), rows, GO_SYNTAX)
        assert c.contract_id == "http::POST::/users"
        assert c.line == 1
        assert c.meta["client"] == "w"

    def test_an_unresolved_url_emits_nothing(self):
        rows = [ClientCallMatch(client="w", url="u", offset=0, method="GET")]
        assert consumer_contracts(self._ctx("f(u)"), rows, GO_SYNTAX) == []

    def test_rooted_only_drops_a_base_relative_path(self):
        rows = [
            ClientCallMatch(client="w", url='"some/path"', offset=0, method="GET"),
            ClientCallMatch(client="w", url='"/rooted"', offset=0, method="GET"),
            ClientCallMatch(client="w", url='"${b}/x"', offset=0, method="GET"),
        ]
        got = consumer_contracts(self._ctx("x", ".js"), rows, JS_SYNTAX, rooted_only=True)
        assert [c.contract_id for c in got] == ["http::GET::/rooted", "http::GET::/x"]

    def test_path_only_drops_a_key_lookup(self):
        rows = [ClientCallMatch(client="w", url='"database_url"', offset=0, method="GET")]
        assert consumer_contracts(self._ctx("x"), rows, GO_SYNTAX, path_only=True) == []
        assert len(consumer_contracts(self._ctx("x"), rows, GO_SYNTAX)) == 1


class TestConsumerUrlShapes:
    @pytest.mark.parametrize(("url", "host"), [
        ("http://[::1]:8080/", "::1"),
        ("http://[::1]/api", "::1"),
        ("//[2001:DB8::1]:8080/api", "2001:db8::1"),
        ("${proto}://[2001:DB8::1]/api", "2001:db8::1"),
        ("http://[2001:DB8::1]/api/${id}", "2001:db8::1"),
        ("https://BACKEND:8000/api", "backend"),
        ("http://127.0.0.1:8080/", "127.0.0.1"),
        ("//cdn.example.com/x", "cdn.example.com"),
        ("${API_BASE}/users", None),
        ("http://${HOST}:8080/api", None),
        ("http://[::1]:${PORT}/api", "::1"),
        ("http://127.0.0.1:${port}/health", "127.0.0.1"),
        ("http://${host}:3000/api", None),
        ("http://127.0.0.1${suffix}/api", None),
        ("http://127.0.0.1:${port}${path}", None),
        ("http://[::1/api", None),
    ])
    def test_absolute_host(self, url, host):
        assert absolute_host(url) == host

    @pytest.mark.parametrize(("url", "prefix"), [
        ("http://user${domain}/cards", "user"),
        ("http://User{domain}:8080/cards", "user"),
        ("${proto}://user-db${domain}", "user-db"),
        ("http://user/cards", None),
        ("http://user:${port}/cards", None),
        ("http://${host}/cards", None),
        ("https://api${env}.example.com/x", None),
        ("https://user.${zone}/cards", None),
        ("http://127.0.0.1${suffix}/x", None),
        ("http://user${d}:pw@shop/x", None),
        ("/user${id}/cards", None),
    ])
    def test_host_prefix(self, url, prefix):
        assert host_prefix(url) == prefix
        ctx = ScanContext("svc", "client.ts", ".ts", "", {}, None)
        contract = build_consumer_contract(ctx, method="GET", url=f"{url}/a", client="fetch")
        assert contract is not None
        assert contract.meta.get("host_prefix") == prefix

    @pytest.mark.parametrize("url", ["http://[::1]:8080/", "//[::1]/"])
    def test_ipv6_loopback_root_names_no_service(self, url):
        ctx = ScanContext("svc", "client.ts", ".ts", "", {}, None)
        assert build_consumer_contract(ctx, method="GET", url=url, client="fetch") is None

    @pytest.mark.parametrize(
        "url",
        ["website:${id}", "data:image/png;base64,AA/B=", "blob:https://x.io/1", "mailto:a@b.c"],
    )
    def test_a_url_with_no_server_path_is_refused(self, url):
        ctx = ScanContext("svc", "client.ts", ".ts", "", {}, None)
        assert build_consumer_contract(ctx, method="GET", url=url, client="fetch") is None

    @pytest.mark.parametrize(
        "url", ["localhost:8080/users", "localhost:${PORT}/users", "api:80/users", "api:${PORT}/users", "data:8080/users"]
    )
    def test_a_host_with_a_port_and_no_scheme_is_a_url(self, url):
        ctx = ScanContext("svc", "client.ts", ".ts", "", {}, None)
        assert build_consumer_contract(ctx, method="GET", url=url, client="fetch") is not None

    def test_nonlocal_ipv6_root_keeps_its_host(self):
        ctx = ScanContext("svc", "client.ts", ".ts", "", {}, None)
        contract = build_consumer_contract(
            ctx, method="GET", url="http://[2001:DB8::1]:8080/", client="fetch"
        )
        assert contract is not None
        assert contract.contract_id == "http::GET::/"
        assert contract.meta["host"] == "2001:db8::1"

    def test_nested_braces_in_an_interpolation_stay_one_segment(self):
        assert flatten_interpolations("/rate/${format(d, F, { in: utc })}/x") == "/rate/${expr}/x"
        assert flatten_interpolations("/a/${id}/b") == "/a/${id}/b"
        assert flatten_interpolations("/a/${broken") == "/a/${broken"

    def test_a_query_hole_ends_the_path(self):
        assert flatten_interpolations('/a/${id}${q ? `?${q}` : ""}') == "/a/${id}"
        assert flatten_interpolations("/a/${id}${qs ? '?' + qs : ''}") == "/a/${id}"
        assert flatten_interpolations("/a/${b ? `/${c}` : ''}/d") == "/a/${expr}/d"
        assert flatten_interpolations('/a/${k=="x"?id:0}/d') == '/a/${k=="x"?id:0}/d'
        # Only a last hole is a query suffix; a mid-path one keeps the tail.
        assert flatten_interpolations('/a/${c ? `?a` : `/b`}/z') == "/a/${c ? `?a` : `/b`}/z"

    def test_a_scheme_inside_an_interpolation_is_not_the_host(self):
        url = "${prod ? 'https://x.io' : ''}/api/status"
        assert absolute_host(url) is None
        assert extract_path_from_url(url) == url
        assert absolute_host("https://x.io/${p}") == "x.io"

    def test_a_scheme_after_a_leading_interpolation_is_the_urls(self):
        assert absolute_host("${proto}://h.com/api/u") == "h.com"
        assert extract_path_from_url("${proto}://h.com/api/u") == "/api/u"


class TestLocust:
    _FILE = (
        "from locust import HttpUser, task\n"
        "def browse(l):\n"
        "    l.client.get('/product/' + product)\n"
        "class U(HttpUser):\n"
        "    @task\n"
        "    def load(self):\n"
        "        self.client.get('/')\n"
        "        self.client.put('/api/rate/{}/{}'.format(sku, 5), headers=h)\n"
        "        self.client.post('/cart', {'id': 1})\n"
        "        # self.client.get('/api/commented')\n"
        "        self.client.get('relative')\n"
    )

    def _ids(self, content: str) -> list[str]:
        from repowise.core.workspace.extractors.http.python_clients import PythonClientsDialect

        ctx = ScanContext("load", "locustfile.py", ".py", content, {}, None)
        return sorted(c.contract_id for c in PythonClientsDialect().extract(ctx))

    def test_user_client_calls_are_consumers(self):
        assert self._ids(self._FILE) == [
            "http::GET::/product/{param}",
            "http::POST::/cart",
            "http::PUT::/api/rate/{param}/{param}",
        ]

    def test_a_client_attribute_without_locust_is_not_read(self):
        assert self._ids(self._FILE.replace("from locust import", "from mylib import")) == []


def test_a_spaced_comparison_is_not_read_as_type_arguments():
    from repowise.core.workspace.extractors.http.js_clients import wrapper_calls

    assert list(wrapper_calls('if (api < limit && max > ("/api/x")) {}', frozenset())) == []


class TestImportedUrlBuilders:
    def _extract_paths(self, tmp_path, files: dict[str, str]) -> set[tuple[str, str, str]]:
        from repowise.core.workspace.extractors.http import HttpExtractor

        for rel, text in files.items():
            p = tmp_path / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        return {
            (c.meta["client"], c.meta["method"], c.meta["path"])
            for c in HttpExtractor().extract(tmp_path, "web")
            if c.role == "consumer"
        }

    def test_namespace_import(self, tmp_path):
        files = {
            "src/endpoints.ts": "export const user = () => `/api/user`;\n",
            "src/svc.ts": (
                "import axios from 'axios';\n"
                "import * as endpoints from './endpoints';\n"
                "axios.get(endpoints.user());\n"
            ),
        }
        assert self._extract_paths(tmp_path, files) == {("axios", "GET", "/api/user")}

    def test_named_import(self, tmp_path):
        files = {
            "src/endpoints.ts": "export const user = () => `/api/user`;\n",
            "src/svc.ts": (
                "import axios from 'axios';\n"
                "import { user } from './endpoints';\n"
                "axios.get(user());\n"
            ),
        }
        assert self._extract_paths(tmp_path, files) == {("axios", "GET", "/api/user")}

    def test_argument_hole(self, tmp_path):
        files = {
            "src/endpoints.ts": (
                "export const conv = (id: string) => `/api/conv/${id}`;\n"
                "export const userByOrg = (org: string, u: string) => `/api/orgs/${org}/users/${u}`;\n"
            ),
            "src/svc.ts": (
                "import axios from 'axios';\n"
                "import * as endpoints from './endpoints';\n"
                "axios.get(endpoints.conv(123));\n"
                "axios.post(endpoints.userByOrg('org1', 'u1'), data);\n"
            ),
        }
        assert self._extract_paths(tmp_path, files) == {
            ("axios", "GET", "/api/conv/{param}"),
            ("axios", "POST", "/api/orgs/{param}/users/{param}"),
        }

    def test_object_members_beside_an_inline_source_map(self):
        from repowise.core.workspace.extractors.http.url_builders import url_builder_mounts

        # A 300k-character word: tried at every character it took minutes.
        source_map = "//# sourceMappingURL=data:application/json;base64," + "eyJ2" * 75_000
        # A long run of digits: stepped over in one go, holding no state per digit.
        digits = "const big = '" + "9" * 2_000_000 + "';"
        content = (
            "export default {\n"
            "  user: () => '/api/user',\n"
            "  conv: (id) => `/api/conv/${id}`,\n"
            "  $org: () => '/api/org',\n"
            "};\n" + digits + "\n" + source_map + "\n"
        )
        mounts = url_builder_mounts(ScanContext("web", "src/endpoints.ts", ".ts", content))
        assert mounts == {
            "url-builder:endpoints:user": "/api/user",
            "url-builder:endpoints:conv": "/api/conv/{param}",
            "url-builder:endpoints:$org": "/api/org",
            "url-builders-present": "",
        }

    def test_branching_builder_is_unresolved(self, tmp_path):
        files = {
            "src/endpoints.ts": (
                "export const branching = (m: string) => m === 'admin' ? '/admin' : '/user';\n"
                "export const user = () => '/api/user';\n"
            ),
            "src/svc.ts": (
                "import axios from 'axios';\n"
                "import * as endpoints from './endpoints';\n"
                "axios.get(endpoints.branching('admin'));\n"
                "axios.get(endpoints.user());\n"
            ),
        }
        assert self._extract_paths(tmp_path, files) == {("axios", "GET", "/api/user")}


class TestWrapperDetectionGates:
    """The two wrapper-detection gaps of repowise-dev/repowise#6447."""

    def test_a_url_nested_in_a_query_builder_is_read_as_the_outer_call(self):
        from repowise.core.workspace.extractors.http.js_clients import wrapper_calls

        content = 'request(withQuery(`${base}/x`, { a: 1 }));'
        (row,) = wrapper_calls(content, frozenset())
        assert (row.callee, row.url) == ("request", "`${base}/x`")

    def test_a_non_http_inner_and_outer_callee_is_not_read(self):
        from repowise.core.workspace.extractors.http.js_clients import wrapper_calls

        assert list(wrapper_calls('format(escape(`/x`))', frozenset())) == []

    def test_an_http_sounding_factory_name_is_not_a_call(self):
        from repowise.core.workspace.extractors.http.js_clients import wrapper_calls

        assert list(wrapper_calls("createUsersApi('/api/v1')", frozenset())) == []

    def test_a_factory_call_with_a_method_option_still_reads(self):
        from repowise.core.workspace.extractors.http.js_clients import wrapper_calls

        content = "makeRequest('/api/v1', { method: 'POST' });"
        (row,) = wrapper_calls(content, frozenset())
        assert row.method == "POST"

    def test_outer_call_options_set_the_method(self):
        from repowise.core.workspace.extractors.http.js_clients import wrapper_calls

        content = "request(withQuery('/x', { a: 1 }), { method: 'POST' });"
        (row,) = wrapper_calls(content, frozenset())
        assert row.callee == "request"
        assert row.method == "POST"

    def test_an_http_sounding_factory_adopted_outward_is_not_a_call(self):
        from repowise.core.workspace.extractors.http.js_clients import wrapper_calls

        assert list(wrapper_calls("createUsersApi(withPrefix('/api/v1'))", frozenset())) == []

    def test_a_make_call_with_a_path_parameter_and_query_still_reads(self):
        from repowise.core.workspace.extractors.http.js_clients import wrapper_calls

        content = "makeRequest<Overview>(`/overview/${userId}?date_range=30`)"
        (row,) = wrapper_calls(content, frozenset())
        assert row.url == "`/overview/${userId}?date_range=30`"

    def test_a_make_call_that_is_not_a_factory_name_still_reads(self):
        from repowise.core.workspace.extractors.http.js_clients import wrapper_calls

        # makeRequest builds nothing: it does not end in api/clients, so the
        # factory skip must not swallow its bare-prefix call either.
        (row,) = wrapper_calls("makeRequest('/api/users')", frozenset())
        assert (row.callee, row.url) == ("makeRequest", "'/api/users'")

    def test_a_literal_inside_a_callback_argument_is_not_read_outward(self):
        from repowise.core.workspace.extractors.http.js_clients import wrapper_calls

        content = "apiRequest(opts, function () { track(`${base}/users`) })"
        assert list(wrapper_calls(content, frozenset())) == []

    def test_the_outer_call_is_found_past_balanced_sibling_calls(self):
        from repowise.core.workspace.extractors.http.js_clients import wrapper_calls

        content = "request (a(b(1)), c(), withQuery( '/x'), { method: 'PUT' })"
        (row,) = wrapper_calls(content, frozenset())
        assert (row.callee, row.url, row.method) == ("request", "'/x'", "PUT")

    def test_a_method_key_only_before_the_call_names_no_verb(self):
        from repowise.core.workspace.extractors.http.js_clients import wrapper_calls

        content = "const opts = { method: 'POST' };\napiCall('/x', opts)"
        (row,) = wrapper_calls(content, frozenset())
        assert (row.callee, row.method) == ("apiCall", None)

    @pytest.mark.parametrize(
        "call",
        [
            "apiFetch('/x', { // don't cache\n  method: 'DELETE' });",
            "apiFetch('/x', { /* don't cache */ method: 'DELETE' });",
            "request(withQuery('/x'), { // don't cache\n  method: 'DELETE' });",
            "apiFetch('/x', { q: s.replace(/'/g, ''), method: 'DELETE' });",
        ],
    )
    def test_a_quote_in_a_comment_or_a_regex_keeps_the_verb(self, tmp_path: Path, call: str) -> None:
        (tmp_path / "a.js").write_text(f"import {{ apiFetch }} from 'lib';\n{call}\n", encoding="utf-8")
        [found] = HttpExtractor().extract(tmp_path, "r")
        assert found.contract_id == "http::DELETE::/x"


_ALL = "import axios from 'axios';\nconst base = '/all';\n"


@pytest.mark.parametrize(
    "code",
    [
        "function f(base) { return axios.get(base + '/orders'); }",
        "const f = (id, base: string) => axios.get(`${base}/orders`);",
        "const f = base => axios.get(`${base}/orders`);",
        "class A {\n  async f(base: string): Promise<void> {\n    await axios.get(base + '/orders');\n  }\n}",
        "function f(base /* c */) { return axios.get(base + '/orders'); }",
        "function f({ base }) { return axios.get(base + '/orders'); }",
        "function f(cfg) {\n  var base = cfg.root;\n  return axios.get(base + '/orders');\n}",
        "function f(cfg) {\n  const base = cfg.root;\n  return axios.get(base + '/orders');\n}",
        "function f() {\n  const base = '/x';\n  return axios.get(base + '/orders');\n}",
        "function f(cfg) {\n  const { base } = cfg;\n  return axios.get(base + '/orders');\n}",
        "function f(base) {\n  const api = axios.create({ baseURL: base });\n  return api.get('/orders');\n}",
        "class A { constructor(private base: string) { axios.get(base + '/orders'); } }",
        "class A { constructor(@Inject(ROOT) base: string) { axios.get(base + '/orders'); } }",
        "class A { f(@Root base: string) { axios.get(base + '/orders'); } }",
        "const f = (done: () => void, base: string) => axios.get(base + '/orders');",
        "function f(c) { if (c) { var base = c.x; } return axios.get(base + '/orders'); }",
        "function f(base) { return fetch(`${base}/orders`); }",
        "function f(base) { $.get(base + '/orders'); }",
        "function f(base) { return apiFetch(`${base}/orders`); }",
    ],
)
def test_a_parameter_or_a_local_is_not_the_constant_of_its_name(tmp_path: Path, code: str) -> None:
    (tmp_path / "a.ts").write_text(_ALL + code + "\n", encoding="utf-8")
    [found] = HttpExtractor().extract(tmp_path, "r")
    assert found.contract_id == "http::GET::/orders"


@pytest.mark.parametrize(
    "code",
    [
        "function g(base) { return base; }\nfunction f() { return axios.get(base + '/orders'); }",
        "const g = base => base.x;\nconst f = () => axios.get(`${base}/orders`);",
        "for (const base of xs) use(base);\naxios.get(base + '/orders');",
        "// function f(base) {\naxios.get(base + '/orders');",
        "class A extends withBase(base) { f() { return axios.get(base + '/orders'); } }",
        "type Cb = (base: string) => void;\naxios.get(base + '/orders');",
        "interface A { f(base: string): void }\naxios.get(base + '/orders');",
        "declare function g(base: string): void;\naxios.get(base + '/orders');",
        "const f = (g: (base: string) => void) => axios.get(base + '/orders');",
        "const x = c ? mk(base) : { p: axios.get(base + '/orders') };",
        "// \u00e9\u00e9\u00e9\u00e9\u00e9\u00e9\nfunction g(base) { return base; }\naxios.get(base + '/orders');",
    ],
)
def test_a_constant_is_read_where_no_function_hides_it(tmp_path: Path, code: str) -> None:
    (tmp_path / "a.ts").write_text(_ALL + code + "\n", encoding="utf-8")
    [found] = HttpExtractor().extract(tmp_path, "r")
    assert found.contract_id == "http::GET::/all/orders"


def test_scopes_of_a_long_chain_take_no_longer_with_its_depth(tmp_path: Path) -> None:
    chain = "z" + ".then(function (base) {})" * 3000 + ";\n"
    (tmp_path / "a.js").write_text(_ALL + chain + "axios.get(base + '/orders');\n", encoding="utf-8")
    start = time.perf_counter()
    [found] = HttpExtractor().extract(tmp_path, "r")
    assert found.contract_id == "http::GET::/all/orders"
    assert time.perf_counter() - start < 5


def test_a_constant_declared_inside_the_function_is_the_nearer_one(tmp_path: Path) -> None:
    code = (
        "import axios from 'axios';\nfunction f(base) {\n  return () => {\n"
        "    const base = '/all';\n    return axios.get(base + '/orders');\n  };\n}\n"
    )
    (tmp_path / "a.ts").write_text(code, encoding="utf-8")
    [found] = HttpExtractor().extract(tmp_path, "r")
    assert found.contract_id == "http::GET::/all/orders"


_BASE_WITH_A_PATH = [
    ("a.js", "const API = `${HOST}/api`;\nfetch(`${API}/x`);\n"),
    ("a.ts", "import axios from 'axios';\nconst API = process.env.H + '/api';\naxios.get(API + '/x');\n"),
    ("a.py", 'import requests\nAPI = f"http://{HOST}/api"\nrequests.get(f"{API}/x")\n'),
    ("b.py", 'import requests\nAPI = "https://h.example/api/"\nrequests.get(API + "x")\n'),
    ("slash.js", "const API = `${HOST}/api/`;\nfetch(`${API}/x`);\n"),
    ("a.php", '<?php\n$api = "http://$host/api";\nHttp::get("$api/x");\n'),
    ("a.rb", 'API = "http://#{h}/api"\nHTTParty.get("#{API}/x")\n'),
]


@pytest.mark.parametrize(("name", "source"), _BASE_WITH_A_PATH, ids=[n for n, _ in _BASE_WITH_A_PATH])
def test_a_base_with_a_path_of_its_own_keeps_it(tmp_path: Path, name: str, source: str) -> None:
    (tmp_path / name).write_text(source, encoding="utf-8")
    found = [c.contract_id for c in HttpExtractor().extract(tmp_path) if c.role == "consumer"]
    assert found == ["http::GET::/api/x"]


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("a.py", 'import requests\nAPI = "https://h.example/v1"\ndef f(p):\n    requests.get(f"{API}{p}")\n'),
        ("b.py", 'import requests\nAPI = "http://users/api"\ndef f(p):\n    requests.get(API + p)\n'),
        ("a.js", "const API = `http://${HOST}/api`;\nconst f = (m, p) => fetch(`${API}${p}`);\n"),
        ("a.rb", 'API = "http://#{h}/api"\ndef f(p)\n  HTTParty.get("#{API}#{p}")\nend\n'),
    ],
)
def test_a_base_with_only_the_callers_path_glued_on_is_no_call(
    tmp_path: Path, name: str, source: str
) -> None:
    (tmp_path / name).write_text(source, encoding="utf-8")
    assert [c.contract_id for c in HttpExtractor().extract(tmp_path) if c.role == "consumer"] == []


def test_a_base_on_a_literal_host_with_an_open_port_brings_its_host(tmp_path: Path) -> None:
    source = "const API = `http://localhost:${PORT}/api`;\nfetch(`${API}/x`);\n"
    (tmp_path / "a.js").write_text(source, encoding="utf-8")
    [call] = [c for c in HttpExtractor().extract(tmp_path) if c.role == "consumer"]
    assert (call.contract_id, call.meta["host"]) == ("http::GET::/api/x", "localhost")
    assert "base_token" not in call.meta


@pytest.mark.parametrize(
    "source",
    [
        # A host alone: its name is what places the call.
        'API = "https://h.example"\ndef f():\n    requests.get(f"{API}/x")\n',
        # The parameter is not the module's constant.
        'API = "https://h.example/api"\ndef f(API):\n    requests.get(f"{API}/x")\n',
        # Set twice.
        'API = "https://h.example/a"\nAPI = "https://h.example/b"\nrequests.get(f"{API}/x")\n',
        # Read from the environment.
        'API = os.getenv("API", "https://h.example/api")\nrequests.get(f"{API}/x")\n',
        # A hole in the path could be empty or several segments.
        'API = f"https://h.example/{PREFIX}"\nrequests.get(f"{API}/x")\n',
    ],
)
def test_a_base_that_is_not_settled_stays_a_placeholder(tmp_path: Path, source: str) -> None:
    (tmp_path / "a.py").write_text("import os\nimport requests\n" + source, encoding="utf-8")
    [call] = [c for c in HttpExtractor().extract(tmp_path) if c.role == "consumer"]
    assert (call.contract_id, call.meta["base_token"]) == ("http::GET::/x", "API")


@pytest.mark.parametrize(
    "use",
    [
        "function f(API) { fetch(`${API}/x`); }",
        "const f = (API) => fetch(`${API}/x`);",
        "const f = ({ API }) => fetch(`${API}/x`);",
        "function f() { const { API } = cfg; fetch(`${API}/x`); }",
    ],
)
def test_a_js_base_another_binding_shadows_stays_a_placeholder(tmp_path: Path, use: str) -> None:
    (tmp_path / "a.js").write_text(f"const API = `${{HOST}}/admin`;\n{use}\n", encoding="utf-8")
    [call] = [c for c in HttpExtractor().extract(tmp_path) if c.role == "consumer"]
    assert (call.contract_id, call.meta["base_token"]) == ("http::GET::/x", "API")


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("a.rb", 'base = "http://#{h}/admin"\nxs.each { |base| HTTParty.get("#{base}/x") }\n'),
        ("a.php", '<?php\n$b = "http://$h/admin";\nforeach ($xs as $b) { Http::get("$b/x"); }\n'),
        ("b.php", '<?php\n$b = "http://$h/admin";\nfunction f($b) { Http::get("$b/x"); }\n'),
        ("b.rb", 'base = "http://#{h}/admin"\ndef f base\n  HTTParty.get("#{base}/x")\nend\n'),
        (
            "b.go",
            'package a\nimport "net/http"\nvar base = h + "/admin"\n'
            'func f() { base, err := pick(); http.Get(base + "/x") }\n',
        ),
        ("a.js", "let b = `${H}/admin`;\nb = other;\nfetch(`${b}/x`);\n"),
        (
            "a.go",
            'package a\nimport "net/http"\nvar base = h + "/admin"\n'
            'func f() { for _, base := range xs { http.Get(base + "/x") } }\n',
        ),
    ],
)
def test_a_base_bound_again_stays_a_placeholder(tmp_path: Path, name: str, source: str) -> None:
    (tmp_path / name).write_text(source, encoding="utf-8")
    found = [c.contract_id for c in HttpExtractor().extract(tmp_path) if c.role == "consumer"]
    assert found == ["http::GET::/x"]


def test_a_long_word_is_read_once() -> None:
    started = time.perf_counter()
    assert _rebound_names("x" * 100_000 + " API") == frozenset()
    assert time.perf_counter() - started < 5


def test_a_base_on_an_unknown_host_keeps_its_own_name(tmp_path: Path) -> None:
    source = "const USERS_URL = `${GATEWAY}/api`;\nfetch(`${USERS_URL}/x`);\n"
    (tmp_path / "a.js").write_text(source, encoding="utf-8")
    [call] = [c for c in HttpExtractor().extract(tmp_path) if c.role == "consumer"]
    assert (call.contract_id, call.meta["base_token"]) == ("http::GET::/api/x", "USERS_URL")


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ("$.ajax({ url: '/orders', type: 'DELETE', data });", ["DELETE::/orders"]),
        ("$.ajax({ url: '/orders/' + id, method: 'PUT' });", ["PUT::/orders/{param}"]),
        ("jQuery.ajax('/orders', { method: 'POST' });", ["POST::/orders"]),
        ("$.ajax({ url: `/orders/${id}` });", ["GET::/orders/{param}"]),
        ("$.ajax({ url: '/orders', type: id ? 'PUT' : 'POST' });", ["POST::/orders", "PUT::/orders"]),
        ("$.get('/orders', done);", ["GET::/orders"]),
        ("$.getJSON('/orders');", ["GET::/orders"]),
        ("$.post('/orders', body);", ["POST::/orders"]),
        ("$.ajax({ url: '/orders', type: verb });", []),
        ("$.ajax('/orders', { method: verb });", []),
        ("$.ajax(options);", []),
        ("$.ajax({ url: '/orders', type: 'GET', method: 'POST' });", ["POST::/orders"]),
        ("$.ajax({ url: '/orders', type: 'GET', method: verb });", []),
        ("$.ajax({ url: '/orders',\n // send it\n type: 'POST' });", ["POST::/orders"]),
        ("$.ajax('/orders', $.extend({ type: 'POST' }, o));", []),
        ("var o = { type: 'POST' };\n$.ajax('/orders', o);", ["POST::/orders"]),
        ("var o = { type: 'POST' }; o.data = d;\n$.ajax('/orders', o);", []),
        ("$.ajax('/orders', o);", []),
        ("$.ajax({ url: '/orders', ...o });", []),
        ("$.ajax({ ...o, url: '/orders', type: 'PUT' });", ["PUT::/orders"]),
        ("$.ajaxSetup({ type: 'POST' });\n$.ajax({ url: '/orders' });", []),
        ("$.ajaxSetup(defaults);\n$.ajax({ url: '/orders' });", []),
        ("$.ajaxSetup({ headers: { type: 'x' } });\n$.ajax({ url: '/orders' });", ["GET::/orders"]),
        ("$.post('/orders', { method: 'DELETE' });", ["POST::/orders"]),
        ("$.ajax({ url: url(), type: 'GET' });", []),
        ("$.getJSON('orders/open', show);", ["GET::/orders/open"]),
        ("jQuery.post('orders/open', body);", ["POST::/orders/open"]),
        ("const url = '/orders';\n$.ajax({ url, type: 'PUT' });", ["PUT::/orders"]),
        ("const url = '/orders/' + id;\n$.get(url);", ["GET::/orders/{param}"]),
        ("const API = '/api';\n$.get(API + '/orders');", ["GET::/api/orders"]),
        ("const url = `/${x}`;\nfunction f(url) { $.ajax({ url, type: 'PUT' }); }", []),
        ("$cache.get('/orders');", []),
    ],
)
def test_jquery_calls(tmp_path: Path, source: str, found: list[str]) -> None:
    (tmp_path / "a.js").write_text(source, encoding="utf-8")
    calls = [c.contract_id for c in HttpExtractor().extract(tmp_path) if c.role == "consumer"]
    assert sorted(calls) == [f"http::{f}" for f in found]


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ("fetch('/orders/' + id);", ["GET::/orders/{param}"]),
        ("fetch('/orders/' + id, { method: 'DELETE' });", ["DELETE::/orders/{param}"]),
        ("fetch('/orders/' +\n  id + '/lines', init);", ["GET::/orders/{param}/lines"]),
        ("fetch('/orders/' + encodeURIComponent(order.id));", ["GET::/orders/{param}"]),
        ("fetch(`/shops/${shop}/orders/` + id);", ["GET::/shops/{param}/orders/{param}"]),
        ("apiFetch('/orders/' + id, { method: 'PUT' });", ["PUT::/orders/{param}"]),
        ("axios.get('/orders/' + encodeURIComponent(id));", ["GET::/orders/{param}"]),
        ("fetch('/orders?q=' + query());", ["GET::/orders"]),
        ("fetch('/orders?' + $.param(extra), { method: 'POST' });", ["POST::/orders"]),
        ("fetch('/orders/' + pick(id));", []),
        ("fetch('/orders/' + (all ? 'all' : id));", []),
        ("fetch('/orders').then(r => r.status + 1);", ["GET::/orders"]),
        ("const S = '/lines';\nfetch('/orders/' + id + S);", ["GET::/orders/{param}/lines"]),
        ("const V = 'v2';\napiFetch('/api/' + V + '/orders');", ["GET::/api/v2/orders"]),
        ("fetch('/orders/' + id + '?q=' + text(q));", ["GET::/orders/{param}"]),
        ("fetch('/orders' + '?' + new URLSearchParams(p));", ["GET::/orders"]),
        ("fetch(`/orders/${f({ a: 1 })?.id}` + '/lines');", ["GET::/orders/{param}/lines"]),
        ("apiFetch('/orders/' /* one */ + id // the order\n);", ["GET::/orders/{param}"]),
        ("fetch('/orders/' + id", []),
        ('apiFetch(`/orders/${m["k"]}/` + id /* c */);', ["GET::/orders/{param}/{param}"]),
    ],
)
def test_a_url_joined_from_parts_is_read_whole(
    tmp_path: Path, source: str, found: list[str]
) -> None:
    (tmp_path / "a.js").write_text(source, encoding="utf-8")
    calls = [c.contract_id for c in HttpExtractor().extract(tmp_path) if c.role == "consumer"]
    assert calls == [f"http::{f}" for f in found]


def test_an_imported_part_of_a_joined_url_is_read(tmp_path: Path) -> None:
    (tmp_path / "paths.ts").write_text("export const LINES = '/lines';\n", encoding="utf-8")
    (tmp_path / "a.ts").write_text(
        "import { LINES } from './paths';\nfetch('/orders/' + id + LINES);\n", encoding="utf-8"
    )
    calls = [c.contract_id for c in HttpExtractor().extract(tmp_path) if c.role == "consumer"]
    assert calls == ["http::GET::/orders/{param}/lines"]


@pytest.mark.parametrize(
    ("name", "source"),
    [
        (
            "a.vue",
            "<template>\n  <p>é fetch('/text')</p>\n</template>\n"
            "<script setup lang=\"ts\">\nawait fetch('/orders', { method: 'PUT' });\n</script>\n"
            "<style>/* fetch('/style') */</style>\n",
        ),
        (
            "a.svelte",
            "<p>é fetch('/text')</p>\n{#if open}<b>x</b>{/if}\n\n<script>\n"
            "  fetch('/orders', { method: 'PUT' });\n</script>\n",
        ),
    ],
)
def test_the_script_of_a_component_is_read(tmp_path: Path, name: str, source: str) -> None:
    (tmp_path / name).write_text(source, encoding="utf-8")
    calls = [c for c in HttpExtractor().extract(tmp_path) if c.role == "consumer"]
    assert [(c.contract_id, c.line) for c in calls] == [("http::PUT::/orders", 5)]


def test_only_the_http_reader_is_handed_a_component(tmp_path: Path) -> None:
    text = "<script>\nio().emit('join');\nfetch('/orders');\n</script>\n"
    (tmp_path / "a.vue").write_text(text, encoding="utf-8")
    http, socket = HttpExtractor(), SocketExtractor()
    files = list(
        iter_source_files(tmp_path, http.source_extensions() | socket.source_extensions())
    )
    assert [c.contract_id for c in http.extract(tmp_path, "", None, files)] == ["http::GET::/orders"]
    assert socket.extract(tmp_path, "", None, files) == []


def test_a_component_calls_a_wrapper_it_imports(tmp_path: Path) -> None:
    (tmp_path / "api.ts").write_text(
        "export const send = (p, o) => fetch(`/api${p}`, { ...o });\n", encoding="utf-8"
    )
    (tmp_path / "a.vue").write_text(
        "<script>\nimport { send } from './api';\nsend('/orders', { method: 'POST' });\n</script>\n",
        encoding="utf-8",
    )
    calls = [c for c in HttpExtractor().extract(tmp_path) if c.role == "consumer"]
    assert [(c.file_path, c.contract_id) for c in calls] == [("a.vue", "http::POST::/api/orders")]


@pytest.mark.parametrize(
    ("options", "found"),
    [
        ("init", ["http::GET::/api/orders"]),  # handed on whole, naming no method
        ("on ? { method: 'POST' } : undefined", []),
    ],
)
def test_a_fetch_whose_options_name_no_method_is_a_get(
    tmp_path: Path, options: str, found: list[str]
) -> None:
    source = f"export const send = (on, init) => fetch('/api/orders', {options});\n"
    (tmp_path / "a.js").write_text(source, encoding="utf-8")
    calls = [c for c in HttpExtractor().extract(tmp_path) if c.role == "consumer"]
    assert [c.contract_id for c in calls] == found
