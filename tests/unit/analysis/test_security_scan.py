"""Security scanner: real-source scanning and idempotent persistence.

Regression anchor: ``persist_ingestion`` used to feed the scanner
``getattr(pf.file_info, "content", "")``, but ``FileInfo`` has no ``content``
attribute, so every line-pattern scan ran against an empty string and could
never produce a finding. The wiring now reads ``result.source_map``. Rows are
also replaced per scanned file instead of appended, so repeated indexing no
longer accumulates duplicates.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest
from sqlalchemy import text

from repowise.core.analysis.security_scan import (
    SecurityScanner,
    _is_low_for_path,
    _is_low_severity_path,
    _redaction,
    scan_source,
    scan_source_map,
)
from tests.unit._timing import assert_linear_growth

SNIPPY = b"""import pickle

password = 'super_secret_password_123'
data = pickle.loads(blob)
x = eval(user_input)
"""

CLEAN = b"""def add(a, b):
    return a + b
"""


def _fake_result(files: dict[str, bytes]):
    parsed = [SimpleNamespace(file_info=SimpleNamespace(path=p), symbols=[]) for p in files]
    return SimpleNamespace(parsed_files=parsed, source_map=dict(files))


async def _fresh_session_factory(tmp_path: Path):
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
    )
    from repowise.core.persistence.models import Repository

    (tmp_path / ".repowise").mkdir(exist_ok=True)
    engine = create_engine(get_db_url_for_repo(tmp_path))
    await init_db(engine)
    sf = create_session_factory(engine)
    async with get_session(sf) as session:
        session.add(Repository(id="repo-1", name="t", local_path=str(tmp_path)))
    return engine, sf


async def _rows(sf) -> list[tuple]:
    from repowise.core.persistence import get_session

    async with get_session(sf) as session:
        res = await session.execute(
            text(
                "SELECT file_path, kind, line_number FROM security_findings "
                "ORDER BY file_path, line_number, kind"
            )
        )
        return [tuple(r) for r in res.fetchall()]


class TestScanFile:
    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            ("obj = pickle.loads(request.body)\n", True),
            ("obj = pickle.loads(blob); copy = pickle.dumps(obj)\n", True),
            ("assert pickle.loads(pickle.dumps(config)) == config\n", False),
            ("gb2 = pickle.loads(pickle.dumps(gb, protocol=pickle.HIGHEST_PROTOCOL))\n", False),
        ],
    )
    def test_pickle_round_trip_is_not_a_load(self, source: str, expected: bool) -> None:
        assert bool([f for f in scan_source("a.py", source) if f["kind"] == "pickle_loads"]) is expected

    def test_line_patterns_fire_on_real_source(self) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("a.py", SNIPPY.decode(), symbols=[]))
        kinds = {f["kind"] for f in findings}
        assert "hardcoded_password" in kinds
        assert "pickle_loads" in kinds
        assert "eval_call" in kinds
        by_kind = {f["kind"]: f for f in findings}
        assert by_kind["hardcoded_password"]["line"] == 3
        # The raw secret value must NOT appear in the snippet.
        pw_snippet = by_kind["hardcoded_password"]["snippet"]
        assert "super_secret_password_123" not in pw_snippet, (
            f"secret value leaked into snippet: {pw_snippet!r}"
        )
        # The masked form must be present.
        assert "supe****" in pw_snippet, (
            f"expected masked form 'supe****' in snippet: {pw_snippet!r}"
        )

    def test_clean_source_yields_nothing(self) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("b.py", CLEAN.decode(), symbols=[]))
        assert findings == []

    @pytest.mark.parametrize(
        "allowed",
        [
            'password = "actualcredential123"  # pragma: allowlist secret\n',
            '# pragma: allowlist nextline secret\npassword = "actualcredential123"\n',
        ],
    )
    def test_detect_secrets_pragmas_exclude_findings_before_storage(self, allowed: str) -> None:
        source = allowed + 'password = "anothercredential456"\n'
        findings = scan_source("config.py", source)
        assert [(f["kind"], f["line"]) for f in findings] == [
            ("hardcoded_password", len(allowed.splitlines()) + 1)
        ]

    def test_detect_secrets_pragma_inside_a_string_does_not_allowlist(self) -> None:
        source = 'password = "actualcredential123 # pragma: allowlist secret"\n'
        assert [(f["kind"], f["line"]) for f in scan_source("config.py", source)] == [
            ("hardcoded_password", 1)
        ]

    def test_detect_secrets_pragma_does_not_hide_non_secret_calls(self) -> None:
        source = 'password = "actualcredential123"; eval(payload)  # pragma: allowlist secret\n'
        assert [(f["kind"], f["line"]) for f in scan_source("config.py", source)] == [
            ("eval_call", 1)
        ]

    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            ("eval(payload)\n", {"eval_call"}),
            ("exec (payload)\n", {"exec_call"}),
            ("eval(\n    payload\n)\n", {"eval_call"}),
            ("builtins.eval(payload)\n", {"eval_call"}),
            ("__builtins__.eval(payload)\n", {"eval_call"}),
            # A method named eval is not the builtin: PyTorch's mode switch,
            # an object's own method, and one reached through a call.
            ("model = Net().to(device).eval()\n", set()),
            ("model.eval()\n", set()),
            ("self.parser.eval(expr)\n", set()),
            # Nor is a method named exec: a Qt dialog's, or a project wrapper's.
            ("builtins.exec(payload)\n", {"exec_call"}),
            ("obj.exec(payload)\n", set()),
            ("app.exec()\n", set()),
            ("super().exec(['devices'], capture_stdout=True)\n", set()),
            ("retrieval (payload)\n", set()),
            ("my_eval(payload)\n", set()),
            ("# eval(payload)\n", set()),
            ('text = "eval(payload)"\n', set()),
            ('"""exec(payload)"""\n', set()),
        ],
    )
    def test_python_eval_exec_call_corpus(self, source: str, expected: set[str]) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("calls.py", source, symbols=[]))
        assert {row["kind"] for row in findings if row["kind"].endswith("_call")} == expected

    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            # An unclosed bracket keeps ast from parsing, so the lexical
            # fallback reads these, and it applies the same eval rule.
            ("x = (\neval(payload)\n", ["eval_call"]),
            ("x = (\nbuiltins . eval(payload)\n", ["eval_call"]),
            ("x = (\nmodel = Net().to(device).eval()\n", []),
            ("x = (\nmodel . eval()\n", []),
            ("x = (\nobj.exec(payload)\n", []),
            ("x = (\nexec (payload)\n", ["exec_call"]),
            ("x = (\n...\neval(payload)\n", ["eval_call"]),
        ],
    )
    def test_python_fallback_eval_is_the_builtin_only(
        self, source: str, expected: list[str]
    ) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("calls.py", source, symbols=[]))
        assert [row["kind"] for row in findings if row["kind"].endswith("_call")] == expected

    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            ("eval (payload);\n", {"eval_call"}),
            ("window.eval(payload);\n", {"eval_call"}),
            ("const result = `${eval(payload)}`;\n", {"eval_call"}),
            ("retrieval (payload);\n", set()),
            ("my_eval(payload);\n", set()),
            ("// eval(payload)\n", set()),
            ("/* exec(payload) */\n", set()),
            ('const text = "eval(payload)";\n', set()),
            # ``exec`` is not a global in JavaScript, so a bare call is a local
            # function, and a call on a receiver is ``RegExp.prototype.exec``.
            # Neither spawns anything; see the corpus test below.
            ("exec\n  (payload);\n", set()),
            ("const m = /^a(b)$/.exec(cell);\n", set()),
            ("while ((m = re.exec(expr)) !== null) {}\n", set()),
        ],
    )
    def test_fallback_eval_exec_call_corpus(self, source: str, expected: set[str]) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("calls.js", source, symbols=[]))
        assert {row["kind"] for row in findings if row["kind"].endswith("_call")} == expected

    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            # PHP's eval is a construct called bare; after ->, ?-> or :: it is a
            # method, such as Redis EVAL running a Lua script (#6294).
            ("<?php\neval($code);\n", {"eval_call"}),
            ("<?php\n$r = eval ('return 1;');\n", {"eval_call"}),
            ("<?php\nreturn $this->redis->eval($script, [], 0);\n", set()),
            ("<?php\n$c->eval('return 1');\n", set()),
            ("<?php\n$c?->eval($script);\n", set()),
            ("<?php\n$c -> eval($script);\n", set()),
            ("<?php\nRedis::eval($script, [], 0);\n", set()),
            ("<?php\n$r = $c->eval($s); eval($code);\n", {"eval_call"}),
            # A decrement, then a comparison: ($n--) > eval($x) is a bare eval.
            ("<?php\nif ($n-->eval($x)) {}\n", {"eval_call"}),
            ("<?php\nif ($n-- > eval($x)) {}\n", {"eval_call"}),
            # Three dashes lex as -- then ->: a method call after a decrement.
            ("<?php\n$n--->eval($x);\n", set()),
        ],
    )
    def test_php_method_eval_is_not_an_eval_call(self, source: str, expected: set[str]) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("src/r.php", source, symbols=[]))
        assert {row["kind"] for row in findings if row["kind"].endswith("_call")} == expected

    def test_method_eval_outside_php_is_still_an_eval_call(self) -> None:
        # Only PHP changes: in JavaScript a receiver's eval stays reported.
        source = "this.redis.eval(script);\n"
        assert [f["kind"] for f in scan_source("calls.js", source)] == ["eval_call"]

    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            ('import { exec } from "child_process";\nexec(cmd);\n', {"exec_call"}),
            ('const cp = require("child_process");\ncp.execSync(cmd);\n', {"exec_call"}),
            # execFile passes argv and runs no shell, like subprocess without shell=True.
            ('import { execFile } from "node:child_process";\nexecFile(bin, args);\n', set()),
            ('import { exec as run } from "child_process";\nrun(cmd);\n', {"exec_call"}),
            ('const { execSync: sh } = require("child_process");\nsh(cmd);\n', {"exec_call"}),
            ('import * as cp from "node:child_process";\ncp.execFile(bin);\n', set()),
            ('import * as cp from "node:child_process";\ncp.exec(cmd);\n', {"exec_call"}),
            ('require("child_process").exec(cmd);\n', {"exec_call"}),
            # A regex's ``.exec`` in a file that also spawns is not bound to the module.
            ('require("child_process");\nconst m = /a/.exec(s);\n', set()),
            # The file's own function named exec, beside an unrelated spawn import.
            (
                'import { spawn } from "node:child_process";\n'
                "function exec(args) { return spawn(bin, args); }\n"
                "exec(args);\n",
                set(),
            ),
            ('import * as cp from "child_process";\n// cp.exec(cmd)\n', set()),
        ],
    )
    def test_js_exec_is_reported_only_when_child_process_is_present(
        self, source: str, expected: set[str]
    ) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("spawn.ts", source, symbols=[]))
        assert {row["kind"] for row in findings if row["kind"].endswith("_call")} == expected

    def test_combined_prefilter_leaves_calls_to_the_call_scan(self) -> None:
        from repowise.core.analysis.security_scan import _ANY_PATTERN

        assert not _ANY_PATTERN.search("eval (")
        assert not _ANY_PATTERN.search("window.exec(")
        assert _ANY_PATTERN.search("os.system(cmd)")

    @pytest.mark.parametrize(
        ("source", "code", "uncommented"),
        [
            ('x = "a\\"b"  # c\ny', "x =            \ny", 'x = "a\\"b"     \ny'),
            ("a /* b\nc */ d", "a     \n     d", "a     \n     d"),
            ("s = '''q\n\"\"\" ''' + k", "s =     \n        + k", "s = '''q\n\"\"\" ''' + k"),
            ('t = `a${f({b: "c"})}d` // e', "t =     f({b:     )        ", 't = `a${f({b: "c"})}d`     '),
            ('open "abc\\', "open      ", 'open "abc\\'),
            ("u = '#' # z", "u =        ", "u = '#'    "),
        ],
    )
    def test_masking_blanks_comments_and_strings_in_place(
        self, source: str, code: str, uncommented: str
    ) -> None:
        from repowise.core.analysis.security_scan import mask_comments_and_strings

        assert mask_comments_and_strings(source) == code
        assert mask_comments_and_strings(source, strings=False) == uncommented

    def test_file_without_a_call_word_skips_the_call_scan(self) -> None:
        from repowise.core.analysis.security_scan import _call_findings

        def unreachable() -> str:
            raise AssertionError("masked source built for a file with no call")

        assert _call_findings("a.ts", "run(executor);\n", unreachable) == []
        assert _call_findings("a.py", "x = 1\n", unreachable) == []

    @pytest.mark.parametrize(
        "source",
        [
            'const API_KEY = "abc123456789";\n',
            "const N8N_API_KEY = 'abc123456789';\n",
            'SECRET = "abc123456789"\n',
            'PASSWORD = "abc123456789"\n',
        ],
    )
    def test_secret_patterns_are_case_insensitive(self, source: str) -> None:
        """The constant form is how a pinned credential is usually written.

        Also covers the prefilter: ``_ANY_PATTERN`` is built from the patterns'
        source text, so a per-pattern ``re.IGNORECASE`` flag would be dropped
        there and the line would never reach the pattern loop.
        """
        from repowise.core.analysis.security_scan import _ANY_PATTERN

        assert _ANY_PATTERN.search(source)
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("config.ts", source, symbols=[]))
        assert {row["kind"] for row in findings} & {"hardcoded_secret", "hardcoded_password"}

    @pytest.mark.parametrize(
        "source",
        [
            'password = ""\n',
            "password = 'short'\n",
            'password = "hunter2"\n',
            'api_key = "1234567"\n',
        ],
    )
    def test_credential_value_length_gate(self, source: str) -> None:
        """Credentials shorter than 8 characters yield no findings."""
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("config.py", source, symbols=[]))
        assert not any(f["kind"] in {"hardcoded_password", "hardcoded_secret"} for f in findings)

    @pytest.mark.parametrize(
        "source",
        [
            'password = "dummy_secret_value_123"\n',
            'password = "changeme_secret_123"\n',
            'password = "changeit"\n',
            'password = "password"\n',
            'password = "placeholder_secret"\n',
            'api_key = "sk-..."\n',
            'api_key = "your-api-key-here"\n',
            'api_key = "<YOUR_API_KEY>"\n',
            'password = "fixture-value"\n',
            'api_key = "«redacted:sk-repo»"\n',
            'OPENAI_API_KEY = "[REDACTED]-k3y-0f-mine"\n',
        ],
    )
    def test_credential_placeholder_filtering(self, source: str) -> None:
        """Values containing placeholder tokens yield no findings."""
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("config.py", source, symbols=[]))
        assert not any(f["kind"] in {"hardcoded_password", "hardcoded_secret"} for f in findings)

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("auth", True),
            ("Password", True),
            ("jwt", True),
            ("crypto", True),
            # A database session, a pytest fixture, a lexer token.
            ("session", False),
            ("SESSION", False),
            ("Token", False),
            ("get_token", False),
        ],
    )
    def test_security_sensitive_symbol_names(self, name: str, expected: bool) -> None:
        sym = SimpleNamespace(name=name, start_line=3)
        kinds = {f["kind"] for f in scan_source("m.py", "", [sym])}
        assert ("security_sensitive_symbol" in kinds) is expected

    @pytest.mark.parametrize(
        "file_path",
        [
            "tests/unit/test_auth.py",
            "tests\\unit\\test_auth.py",
            "test_main.py",
            "fixtures/keys.py",
            "spec/helpers.rb",
            "mocks/auth_mock.ts",
            "examples/demo.py",
        ],
    )
    def test_credential_path_severity_downgrade(self, file_path: str) -> None:
        """Valid credentials in test/fixture paths are downgraded to low severity."""
        source = 'password = "super_secret_real_password_99"\n'
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file(file_path, source, symbols=[]))
        hits = [f for f in findings if f["kind"] in {"hardcoded_password", "hardcoded_secret"}]
        assert len(hits) == 1
        assert hits[0]["severity"] == "low"

    # -- Vendor credential shapes (#2117) ----------------------------------

    @pytest.mark.parametrize(
        ("source", "expected_kind"),
        [
            ('AWS_ACCESS_KEY_ID = "AKIAQZXNRTVYWMPKLBHG"\n', "aws_access_key"),  # pragma: allowlist secret
            (
                'GITHUB_TOKEN = "ghp_ufWGsZlyNsY8bRY6ULvTHQXptCtMW8qEBKaa"\n',  # pragma: allowlist secret
                "github_token",
            ),
            (
                "GH_APP_TOKEN = 'ghu_ufWGsZlyNsY8bRY6ULvTHQXptCtMW8qEBKaa'\n",  # pragma: allowlist secret
                "github_token",
            ),
            (
                'GH_FINE_GRAINED = "github_pat_'
                + "JjO4J6Dt1O6FHwcIrAV3v1IMji06QVaYIRknhB91TdR0U39y7M2MXKkAYybSBnaT7uLLPy9WNaWniyeLTg"
                + '"\n',
                "github_token",
            ),
            ('SLACK_BOT_TOKEN = "xoxb-4721609583-T5Rk9mPz2Qa"\n', "slack_token"),  # pragma: allowlist secret
            (
                'GOOGLE_MAPS_API_KEY = "AIzaSyD9K2vQ7xR4mZ1pL8tY6wU3nB0cF5hD9aX"\n',  # pragma: allowlist secret
                "google_api_key",
            ),
            (
                # Built from parts so the literal "sk_" + "live_" prefix pair
                # never appears contiguous in source: GitHub's push
                # protection flags that Stripe prefix on sight, independent
                # of body entropy.
                'stripe.api_key = "' + "sk_" + "live_" + "Oqor48DetCokfQ6aLJa4ODLR" + '"\n',
                "stripe_key",
            ),
        ],
    )
    def test_vendor_key_shapes_fire_regardless_of_variable_name(
        self, source: str, expected_kind: str
    ) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("config.py", source, symbols=[]))
        kinds = {f["kind"] for f in findings}
        assert expected_kind in kinds

    def test_token_and_access_key_keywords_are_detected(self) -> None:
        """#2117: ``token`` and ``access_key`` were not in the keyword list."""
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        for source in (
            'TOKEN = "a_real_looking_token_value_123"\n',
            'access_key = "a_real_looking_access_key_456"\n',
        ):
            findings = asyncio.run(scanner.scan_file("config.py", source, symbols=[]))
            assert any(f["kind"] == "hardcoded_secret" for f in findings), source

    def test_client_id_vendor_key_is_caught_by_shape_not_name(self) -> None:
        """A vendor key is invisible to the keyword list under a name like
        ``client_id``, so it must be caught by the value shape alone."""
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        source = 'client_id = "AKIAQZXNRTVYWMPKLBHG"\n'  # pragma: allowlist secret
        findings = asyncio.run(scanner.scan_file("config.py", source, symbols=[]))
        assert any(f["kind"] == "aws_access_key" for f in findings)

    def test_pem_private_key_with_body_is_flagged(self) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        source = (
            "-----BEGIN RSA PRIVATE KEY-----\n"
            "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj\n"
            "-----END RSA PRIVATE KEY-----\n"
        )
        findings = asyncio.run(scanner.scan_file("id_rsa.py", source, symbols=[]))
        hits = [f for f in findings if f["kind"] == "private_key_pem"]
        assert len(hits) == 1
        assert hits[0]["line"] == 1

    def test_pem_header_without_body_does_not_fire(self) -> None:
        """Code that assembles PEM text from the header string alone (no key
        material) must not be reported."""
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        source = (
            'PEM_HEADER = "-----BEGIN RSA PRIVATE KEY-----"\n'
            'PEM_FOOTER = "-----END RSA PRIVATE KEY-----"\n'
        )
        findings = asyncio.run(scanner.scan_file("pem_templates.py", source, symbols=[]))
        assert not any(f["kind"] == "private_key_pem" for f in findings)

    def test_vendor_key_shapes_are_gated_by_credential_value_rules(self) -> None:
        """#2121's value gate must apply to the new vendor kinds too. A
        provider key format in a test rates med, not low like the keyword
        kinds."""
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        source = 'AWS_ACCESS_KEY_ID = "AKIAQZXNRTVYWMPKLBHG"\n'  # pragma: allowlist secret
        findings = asyncio.run(scanner.scan_file("tests/fixtures/keys.py", source, symbols=[]))
        hits = [f for f in findings if f["kind"] == "aws_access_key"]
        assert len(hits) == 1
        assert hits[0]["severity"] == "med"

    def test_single_line_subprocess_shell_true_is_flagged(self) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        source = 'subprocess.run("rm -rf " + path, shell=True)\n'
        findings = asyncio.run(scanner.scan_file("a.py", source, symbols=[]))
        hits = [f for f in findings if f["kind"] == "subprocess_shell_true"]
        assert len(hits) == 1
        assert hits[0]["line"] == 1

    def test_multiline_subprocess_shell_true_is_flagged(self) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        source = 'subprocess.run(\n    "rm -rf " + path,\n    shell=True,\n)\n'
        findings = asyncio.run(scanner.scan_file("a.py", source, symbols=[]))
        hits = [f for f in findings if f["kind"] == "subprocess_shell_true"]
        assert len(hits) == 1
        assert hits[0]["line"] == 1

    def test_multiline_popen_shell_true_is_flagged(self) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        source = 'subprocess.Popen(\n    ["/bin/sh"],\n    shell=True,\n)\n'
        findings = asyncio.run(scanner.scan_file("a.py", source, symbols=[]))
        hits = [f for f in findings if f["kind"] == "subprocess_shell_true"]
        assert len(hits) == 1
        assert hits[0]["line"] == 1

    def test_subprocess_without_shell_does_not_fire(self) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        source = 'subprocess.run(\n    ["git", "rev-parse", "HEAD"],\n    capture_output=True,\n)\n'
        findings = asyncio.run(scanner.scan_file("a.py", source, symbols=[]))
        hits = [f for f in findings if f["kind"] == "subprocess_shell_true"]
        assert hits == []

    def test_spanning_pass_does_not_jump_to_later_shell_true(self) -> None:
        """A closed subprocess call must not claim a later column-0 shell=True."""
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        source = 'subprocess.run(["ls"], capture_output=True)\n\nos.popen(cmd, shell=True)\n'
        findings = asyncio.run(scanner.scan_file("a.py", source, symbols=[]))
        hits = [f for f in findings if f["kind"] == "subprocess_shell_true"]
        assert hits == []

    # -- JS/TS patterns (#1935 Tier 1) -------------------------------------

    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            # Non-literal values: a call, a variable, a member expression.
            ("<div dangerouslySetInnerHTML={{ __html: sanitize(raw) }} />\n", True),
            ("<div dangerouslySetInnerHTML={{ __html: markup }} />\n", True),
            ("<div dangerouslySetInnerHTML={{ __html: props.body }} />\n", True),
            # A SCREAMING_CASE constant is still a non-literal reference and
            # still fires — the pattern cannot tell "this name is pinned in
            # source" from "this name holds a request body" without
            # dataflow. This is the corpus noise the docs page calls out,
            # not a regression.
            ("<div dangerouslySetInnerHTML={{ __html: DOCS_CSS }} />\n", True),
            # A string literal is inert and must not fire. This is the case
            # the positive-lookahead value test exists for: a naive negative
            # lookahead excluding a quote, tried before the preceding
            # whitespace, would let this through.
            ('<div dangerouslySetInnerHTML={{ __html: "<b>ok</b>" }} />\n', False),
            ("<div dangerouslySetInnerHTML={{ __html: '' }} />\n", False),
        ],
    )
    def test_unsafe_inner_html_fires_on_non_literal_values(
        self, source: str, expected: bool
    ) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("component.tsx", source, symbols=[]))
        assert bool([f for f in findings if f["kind"] == "unsafe_inner_html"]) is expected

    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            ("const q = `SELECT * FROM users WHERE id = ${id}`;\n", True),
            ("const q = `UPDATE users SET name = ${name} WHERE id = ${id}`;\n", True),
            # The bare verb is an ordinary English word without its clause.
            ("const msg = `Order update failed: ${status}`;\n", False),
            ("const cls = `select-none ${active ? 'opacity-50' : ''}`;\n", False),
            # No interpolation: a literal query is not a finding here.
            ("const q = `SELECT * FROM users`;\n", False),
        ],
    )
    def test_template_literal_sql_requires_verb_and_clause(
        self, source: str, expected: bool
    ) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("db.ts", source, symbols=[]))
        assert bool([f for f in findings if f["kind"] == "template_literal_sql"]) is expected

    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            ("const k = process.env.NEXT_PUBLIC_API_KEY;\n", True),
            ("const k = process.env.NEXT_PUBLIC_N8N_API_KEY;\n", True),
            ("const k = import.meta.env.VITE_SECRET;\n", True),
            ("const k = import.meta.env.VITE_AUTH_TOKEN;\n", True),
            # Public by design, protected by row-level security: excluded
            # rather than flagged, per the corpus noise it made up.
            ("const k = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;\n", False),
            ("const url = process.env.NEXT_PUBLIC_APP_URL;\n", False),
            ("const k = process.env.API_KEY;\n", False),  # not client-exposed
        ],
    )
    def test_public_env_secret_excludes_anon_keys(self, source: str, expected: bool) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("config.ts", source, symbols=[]))
        assert bool([f for f in findings if f["kind"] == "public_env_secret"]) is expected

    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            ('const f = new Function("a", "return a + 1");\n', True),
            ("const f = new Function(body);\n", True),
            ("const f = someFunction(a, b);\n", False),
            ("class Function extends Base {}\n", False),
            ("// never use new Function(body) here\n", False),
            ('const doc = "new Function(body)";\n', False),
        ],
    )
    def test_new_function_call(self, source: str, expected: bool) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("dynamic.ts", source, symbols=[]))
        assert bool([f for f in findings if f["kind"] == "new_function_call"]) is expected

    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            ("const agent = new https.Agent({ rejectUnauthorized: false });\n", True),
            ("axios.get(url, { httpsAgent, rejectUnauthorized: false });\n", True),
            ("const agent = new https.Agent({ rejectUnauthorized: true });\n", False),
            ('const doc = "TLS off (rejectUnauthorized: false).";\n', False),
            ("// rejectUnauthorized: false would disable TLS checks\n", False),
        ],
    )
    def test_reject_unauthorized_false(self, source: str, expected: bool) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("client.ts", source, symbols=[]))
        assert bool([f for f in findings if f["kind"] == "reject_unauthorized_false"]) is expected

    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            ("import requests\nrequests.get(url, verify=False)\n", True),
            ('"tls_verify_false": "TLS verification turned off (verify=False).",\n', False),
            ("# verify=False disables certificate checks\n", False),
        ],
    )
    def test_tls_verify_false_ignores_prose(self, source: str, expected: bool) -> None:
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("client.py", source, symbols=[]))
        assert bool([f for f in findings if f["kind"] == "tls_verify_false"]) is expected

    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            ("import httpx\nhttpx.Client(\n    base_url=url,\n    verify=False,\n)\n", True),
            ('import boto3\nboto3.client("s3", verify=False)\n', True),
            ('import boto3\nc = boto3.session.Session().client("s3", verify=False)\n', True),
            ("from requests import get\nget(url, verify=False)\n", True),
            ("import requests\ns = requests.Session()\ns.get(url, verify=False)\n", True),
            ("import requests as r\nwith r.Session() as s:\n    s.post(url, verify=False)\n", True),
            ("import requests\nclass C:\n    def go(self):\n        self.http.get(u, verify=False)\n", True),
            ("import requests\ns = requests.Session()\ns.verify = False\n", True),
            ("import requests\nclass Backend:\n    verify = False\n", True),
            # A file with no HTTP client library: whatever ``get`` or ``client`` is, not TLS.
            ("rows = db.get(key, verify=False)\n", False),
            ('c = client("s3", verify=False)\n', False),
            ("session.verify = False\n", False),
            ("class Backend:\n    verify = False\n", False),
            # An HTTP library imported, but the receiver is some other object.
            ("import requests\nrows = db.get(key, verify=False)\n", False),
            ("import requests\nGitRepo(io, git_commit_verify=False)\n", False),
            ("import requests\nmock_get.assert_called_with(url, verify=False)\n", False),
            # A function of the project's own whose keyword means something else.
            ("import httpx\nrows = load_fix_first(session, repo_id, verify=False)\n", False),
        ],
    )
    def test_tls_verify_false_needs_an_http_client(self, source: str, expected: bool) -> None:
        findings = scan_source("client.py", source)
        assert bool([f for f in findings if f["kind"] == "tls_verify_false"]) is expected

    def test_tls_verify_false_keeps_the_line_match_when_python_does_not_parse(self) -> None:
        findings = scan_source("client.py", "def broken(:\nload(x, verify=False)\n")
        assert [f["line"] for f in findings if f["kind"] == "tls_verify_false"] == [2]

    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            ("rows = con.execute(f\"SELECT id FROM users WHERE name = '{name}'\")\n", True),
            ('sql = (\n    f"SELECT {cols}, name "\n    f"FROM users WHERE id = {uid}"\n)\n', True),
            ("q = f\"SELECT * FROM docs WHERE title LIKE '%{term}%'\"\n", True),
            ('q = f"SELECT * FROM t WHERE age >= {age} ORDER BY 1"\n', True),
            # Identifiers, fragments and placeholder lists, which cannot be bound.
            ('found = con.execute(f"SELECT MAX(at) FROM {table}").fetchone()\n', False),
            ('q = f"SELECT ref FROM omissions WHERE ref IN ({placeholders})"\n', False),
            ('q = f"SELECT {column}, COUNT(*) FROM episodes{where} GROUP BY {column}"\n', False),
            ('q = f"SELECT id FROM t WHERE id = :id", params={"id": 1}\n', False),
            ('q = f"SELECT a FROM t WHERE b = {{literal}}"\n', False),
            ('q = f"""SELECT id FROM users WHERE id = {uid}"""\n', True),
            ('q = f"""SELECT {cols}\n    FROM users\n    WHERE name = \'{name}\'\n"""\n', True),
            ('q = f"""SELECT id FROM {table}"""\nx = {"a": 1}\n', False),
            # A message about SQL, with no query in it.
            ('reason = f"SELECT * inside a {kind}: the shape changes"\n', False),
            # Python source quoted inside a string, as a test fixture holds it.
            ("src = 'q = f\"SELECT * FROM t WHERE id = {uid}\"'\n", False),
            # An earlier f-string on the same line must not swallow the SQL f-string.
            ('q = f"{prefix}" + f"SELECT * FROM users WHERE id = {user_id}"\n', True),
            ('q = f"{prefix}" + f"SELECT * FROM users"\n', False),
        ],
    )
    def test_fstring_sql_needs_a_value_written_into_a_query(self, source: str, expected: bool) -> None:
        findings = scan_source("db.py", source)
        assert bool([f for f in findings if f["kind"] == "fstring_sql"]) is expected

    def test_match_fstring_sql_helper_branches(self) -> None:
        from repowise.core.analysis.security.patterns import _PATTERNS
        from repowise.core.analysis.security.scanner import _match_fstring_sql

        pattern = next(p for p, k, _ in _PATTERNS if k == "fstring_sql")
        # Case 1: Match starts in masked code (e.g. comment) -> returns None
        line = '# f"SELECT * FROM users WHERE id = {user_id}"'
        masked = " " * len(line)
        assert _match_fstring_sql(pattern, line, masked, [line], 1) is None

        # Case 2: No match in line -> returns None
        line_no_match = "x = 42"
        assert _match_fstring_sql(pattern, line_no_match, line_no_match, [line_no_match], 1) is None

        # Case 3: Match valid in unmasked code -> returns Match
        line_valid = 'q = f"{p}" + f"SELECT * FROM users WHERE id = {uid}"'
        match = _match_fstring_sql(pattern, line_valid, line_valid, [line_valid], 1)
        assert match is not None
        assert "SELECT" in match.group()

    @pytest.mark.parametrize(
        ("line", "kind"),
        [
            ("<div dangerouslySetInnerHTML={{ __html: markup }} />", "unsafe_inner_html"),
            ("const q = `SELECT * FROM users WHERE id = ${id}`;", "template_literal_sql"),
            ("const f = new Function(body);", "new_function_call"),
            ("const a = new https.Agent({ rejectUnauthorized: false });", "reject_unauthorized_false"),
            ("const k = process.env.NEXT_PUBLIC_API_KEY;", "public_env_secret"),
        ],
    )
    def test_javascript_kinds_fire_in_javascript_not_python(self, line: str, kind: str) -> None:
        assert kind in {f["kind"] for f in scan_source("web/app.tsx", line + "\n")}
        quoted = f"CASE = {line!r}\n"
        assert kind not in {f["kind"] for f in scan_source("src/check.py", quoted)}

    @pytest.mark.parametrize(
        ("path", "source", "expected"),
        [
            ("a.py", "digest = hashlib.md5(data).hexdigest()\n", True),
            ("a.py", "mac = hmac.new(key, msg, hashlib.sha1)\n", True),
            ("a.py", 'h = hashlib.new("md5")\n', True),
            ("a.py", "from hashlib import sha1\nkey = sha1(raw)\n", True),
            ("a.js", 'const h = crypto.createHash("md5");\n', True),
            ("A.java", 'MessageDigest md = MessageDigest.getInstance("SHA-1");\n', True),
            ("a.go", "sum := md5.Sum(data)\n", True),
            ("A.cs", "using var h = MD5.Create();\n", True),
            ("a.rb", "Digest::SHA1.hexdigest(s)\n", True),
            ("a.rs", "let d = md5::compute(bytes);\n", True),
            ("a.php", "$h = md5($password);\n", True),
            # A commit id named for its algorithm, and the word in prose.
            ("a.py", 'sha1 = git("rev-parse", "HEAD")\n', False),
            ("a.py", "assert repo.head_commit == sha1\n", False),
            ("a.py", "#: A commit id (sha1 or sha256).\n", False),
            ("a.py", '"weak_hash": "The words md5 or sha1.",\n', False),
            ("a.py", "_commit(repo, \"h.py\", \"hashlib.md5(b'')\")\n", False),
            # Declared a checksum, not a security control.
            ("a.py", "key = hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()\n", False),
            ("a.py", "key = hashlib.sha1(\n    text.encode(), usedforsecurity=False\n)\n", False),
            ("a.py", 'key = hashlib.sha1(f"({a})".encode(), usedforsecurity=False)\n', False),
            ("a.py", 'key = hashlib.sha1(b"usedforsecurity=False")\n', True),
            ("a.py", "key = hashlib.sha1(\n    text.encode()\n)\nok = sha256(b, usedforsecurity=False)\n", True),
            # Cut to a few characters where it is computed, or kept as a key: an id.
            ("a.py", "short = hashlib.md5(name.encode()).hexdigest()[:8]\n", False),
            ("a.py", "short = hashlib.sha1(name.encode()).hexdigest()[0:12]\n", False),
            ("a.js", 'const id = crypto.createHash("md5").update(s).digest("hex").slice(0, 8);\n', False),
            ("a.py", "etag = hashlib.md5(body).hexdigest()\n", False),
            ("a.py", "cache_key = hashlib.sha1(url.encode()).hexdigest()\n", False),
            ("a.ts", 'const cacheKey = createHash("md5").update(url).digest("hex");\n', False),
            ("a.py", 'slug = title + "-" + md5(title.encode()).hexdigest()\n', False),
            # A credential stays a finding, truncated or named as a key.
            ("a.py", "pw = hashlib.md5(password.encode()).hexdigest()[:8]\n", True),
            ("a.py", "cache_key = hashlib.md5(token).hexdigest()\n", True),
            ("a.py", "digest = hashlib.md5(data).hexdigest()[8:]\n", True),
            ("a.py", "full = hashlib.md5(data).digest()\n", True),
            ("a.py", "pw = hashlib.md5(p.encode()).hexdigest()[:8]\n", True),
            ("a.py", "whole = hashlib.md5(data).hexdigest()[:32]\n", True),
            ("a.py", "mac = hmac.new(k, m, hashlib.md5).hexdigest()[:8]\n", True),
            ("a.py", "if cache_key in seen: h = hashlib.md5(data).hexdigest()\n", True),
            ("a.ts", 'const cacheKey: string = createHash("md5").update(url).digest("hex");\n', False),
            ("a.py", 'row = {"etag": hashlib.md5(body).hexdigest()}\n', False),
            ("a.py", "author_slug = hashlib.md5(name.encode()).hexdigest()\n", False),
        ],
    )
    def test_weak_hash_is_an_algorithm_in_use(self, path: str, source: str, expected: bool) -> None:
        assert bool([f for f in scan_source(path, source) if f["kind"] == "weak_hash"]) is expected


class TestPersistSecurityFindings:
    """The persist.py wiring: source_map in, idempotent rows out."""

    def test_findings_fire_from_source_map(self, tmp_path: Path) -> None:
        from repowise.core.pipeline.persist import persist_security_findings

        async def _run():
            engine, sf = await _fresh_session_factory(tmp_path)
            from repowise.core.persistence import get_session

            result = _fake_result({"a.py": SNIPPY, "clean.py": CLEAN})
            async with get_session(sf) as session:
                await persist_security_findings(result, session, "repo-1")
            rows = await _rows(sf)
            await engine.dispose()
            return rows

        rows = asyncio.run(_run())
        assert rows, "line-pattern findings must land from source_map bytes"
        assert all(r[0] == "a.py" for r in rows)

    def test_rescan_does_not_accumulate_duplicates(self, tmp_path: Path) -> None:
        from repowise.core.pipeline.persist import persist_security_findings

        async def _run():
            engine, sf = await _fresh_session_factory(tmp_path)
            from repowise.core.persistence import get_session

            result = _fake_result({"a.py": SNIPPY})
            for _ in range(3):
                async with get_session(sf) as session:
                    await persist_security_findings(result, session, "repo-1")
            rows = await _rows(sf)
            await engine.dispose()
            return rows

        rows = asyncio.run(_run())
        counts = {}
        for r in rows:
            counts[r] = counts.get(r, 0) + 1
        assert all(c == 1 for c in counts.values()), f"duplicated rows: {counts}"

    def test_cleaned_file_loses_its_rows(self, tmp_path: Path) -> None:
        from repowise.core.pipeline.persist import persist_security_findings

        async def _run():
            engine, sf = await _fresh_session_factory(tmp_path)
            from repowise.core.persistence import get_session

            async with get_session(sf) as session:
                await persist_security_findings(_fake_result({"a.py": SNIPPY}), session, "repo-1")
            async with get_session(sf) as session:
                await persist_security_findings(_fake_result({"a.py": CLEAN}), session, "repo-1")
            rows = await _rows(sf)
            await engine.dispose()
            return rows

        assert asyncio.run(_run()) == []

    @pytest.mark.parametrize("update", [False, True])
    def test_a_file_the_scan_fails_on_keeps_its_rows_and_is_named(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, update: bool
    ) -> None:
        from repowise.core.persistence import get_session
        from repowise.core.pipeline.persist import (
            persist_incremental_security_findings,
            persist_security_findings,
        )

        real = scan_source

        def scan(path: str, *args: object, **kwargs: object) -> list[dict]:
            if path == "a.py":
                raise RecursionError
            return real(path, *args, **kwargs)

        async def _run():
            engine, sf = await _fresh_session_factory(tmp_path)
            async with get_session(sf) as session:
                first = _fake_result({"a.py": SNIPPY, "b.py": SNIPPY})
                assert await persist_security_findings(first, session, "repo-1") is None
            before = await _rows(sf)
            monkeypatch.setattr("repowise.core.analysis.security.scanner.scan_source", scan)
            changed = _fake_result({"a.py": b"\n" + SNIPPY, "b.py": CLEAN})
            async with get_session(sf) as session:
                if update:
                    said = await persist_incremental_security_findings(
                        session,
                        "repo-1",
                        changed.parsed_files,
                        changed.source_map,
                        ["a.py", "b.py"],
                    )
                else:
                    said = await persist_security_findings(changed, session, "repo-1")
            after = await _rows(sf)
            await engine.dispose()
            return before, after, said

        before, after, said = asyncio.run(_run())
        assert after == [row for row in before if row[0] == "a.py"] != []
        assert said is not None
        assert "1 file(s): a.py." in said
        assert "not checked" in said

    async def test_the_index_run_tells_the_user_what_was_not_checked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from repowise.core.ingestion import GraphBuilder
        from repowise.core.persistence import get_session
        from repowise.core.pipeline.persist import persist_ingestion

        def scan(*_: object, **__: object) -> list[dict]:
            raise RecursionError

        monkeypatch.setattr("repowise.core.analysis.security.scanner.scan_source", scan)
        said: list[tuple[str, str]] = []
        progress = SimpleNamespace(on_message=lambda level, text: said.append((level, text)))
        result = _fake_result({"a.py": SNIPPY})
        result.execution_flow_report = None
        result.graph_builder = GraphBuilder()
        engine, sf = await _fresh_session_factory(tmp_path)
        async with get_session(sf) as session:
            await persist_ingestion(result, session, "repo-1", progress=progress)
        await engine.dispose()
        assert [level for level, _ in said] == ["warning"]
        assert "a.py" in said[0][1]

    def test_missing_source_map_degrades_to_symbol_scan(self, tmp_path: Path) -> None:
        """A result without source_map (resume views) must not crash and must
        still run the symbol-name scan."""
        from repowise.core.pipeline.persist import persist_security_findings

        async def _run():
            engine, sf = await _fresh_session_factory(tmp_path)
            from repowise.core.persistence import get_session

            # NOTE: _SYMBOL_KEYWORDS uses \b boundaries and underscores are
            # word chars, so the keyword must stand alone in the name.
            sym = SimpleNamespace(name="auth", start_line=7)
            result = SimpleNamespace(
                parsed_files=[
                    SimpleNamespace(file_info=SimpleNamespace(path="auth.py"), symbols=[sym])
                ],
            )
            async with get_session(sf) as session:
                await persist_security_findings(result, session, "repo-1")
            rows = await _rows(sf)
            await engine.dispose()
            return rows

        rows = asyncio.run(_run())
        assert ("auth.py", "security_sensitive_symbol", 7) in rows

    def test_replace_findings_duplicate_key_does_not_lose_rows(self, tmp_path: Path) -> None:
        """Two findings sharing a provenance key must not abort the batch and
        drop the file's other rows (regression for the bulk-INSERT abort that
        swallowed IntegrityError and silently truncated the insert)."""
        from repowise.core.analysis.security_scan import SecurityScanner
        from repowise.core.persistence import get_session

        async def _run():
            engine, sf = await _fresh_session_factory(tmp_path)
            async with get_session(sf) as session:
                scanner = SecurityScanner(session, "repo-1")
                await scanner.replace_findings(
                    {
                        "a.py": [
                            {"kind": "hardcoded_password", "severity": "high", "line": 1},
                            {"kind": "security_sensitive_symbol", "severity": "low", "line": 7},
                            {"kind": "security_sensitive_symbol", "severity": "low", "line": 7},
                        ],
                    },
                    ["a.py"],
                )
            rows = await _rows(sf)
            await engine.dispose()
            return rows

        rows = asyncio.run(_run())
        assert sorted(rows) == [
            ("a.py", "hardcoded_password", 1),
            ("a.py", "security_sensitive_symbol", 7),
        ]

    def test_replace_findings_rescan_keeps_prior_and_new_rows(self, tmp_path: Path) -> None:
        """Re-running replace_findings over the same file must yield the same
        full row set — duplicates on the provenance key are no-ops, never a
        partial insert."""
        from repowise.core.analysis.security_scan import SecurityScanner
        from repowise.core.persistence import get_session

        async def _run():
            engine, sf = await _fresh_session_factory(tmp_path)
            findings = {
                "a.py": [
                    {"kind": "hardcoded_password", "severity": "high", "line": 1},
                    {"kind": "security_sensitive_symbol", "severity": "low", "line": 7},
                    {"kind": "security_sensitive_symbol", "severity": "low", "line": 7},
                ],
            }
            for _ in range(2):
                async with get_session(sf) as session:
                    scanner = SecurityScanner(session, "repo-1")
                    await scanner.replace_findings(findings, ["a.py"])
            rows = await _rows(sf)
            await engine.dispose()
            return rows

        rows = asyncio.run(_run())
        assert sorted(rows) == [
            ("a.py", "hardcoded_password", 1),
            ("a.py", "security_sensitive_symbol", 7),
        ]


class TestSecretMasking:
    """Credential snippets must be masked; non-credential snippets must not."""

    @pytest.mark.parametrize(
        ("val", "expected"),
        [
            ("super_secret_pass_99", "supe****"),
            ("abcd", "abcd****"),
            ("abc", "****"),
        ],
    )
    def test_redaction_keeps_four_chars(self, val: str, expected: str) -> None:
        assert _redaction(val) == expected

    # ------------------------------------------------------------------ #
    # scan_file — credential kinds are masked                              #
    # ------------------------------------------------------------------ #

    @pytest.mark.parametrize(
        ("source", "kind", "raw_val"),
        [
            (
                "password = 'super_secret_password_123'\n",
                "hardcoded_password",
                "super_secret_password_123",
            ),
            (
                'API_KEY = "abc123456789"\n',
                "hardcoded_secret",
                "abc123456789",
            ),
            (
                'SECRET = "abcd1234"\n',
                "hardcoded_secret",
                "abcd1234",
            ),
        ],
    )
    def test_credential_snippet_is_masked(
        self, source: str, kind: str, raw_val: str
    ) -> None:
        """The plaintext secret value must not appear in any snippet."""
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("config.py", source, symbols=[]))
        hits = [f for f in findings if f["kind"] == kind]
        assert hits, f"no finding of kind {kind!r} produced"
        for hit in hits:
            assert raw_val not in hit["snippet"], (
                f"plaintext secret leaked into snippet for {kind!r}: {hit['snippet']!r}"
            )
            # Masked form must be present: first 4 chars + ****.
            expected_mask = raw_val[:4] + "****"
            assert expected_mask in hit["snippet"], (
                f"expected masked form {expected_mask!r} not found in {hit['snippet']!r}"
            )

    def test_credential_finding_carries_no_raw_value_field(self) -> None:
        """A finding holds only the persisted keys, so no raw value rides along."""
        source = "password = 'super_secret_password_123'\n"
        for f in scan_source("config.py", source):
            assert set(f) == {"kind", "severity", "snippet", "line"}

    # ------------------------------------------------------------------ #
    # scan_file — non-credential kinds are NOT masked                      #
    # ------------------------------------------------------------------ #

    def test_non_credential_snippet_is_not_masked(self) -> None:
        """eval_call and pickle_loads snippets must be the raw matched line."""
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(scanner.scan_file("a.py", SNIPPY.decode(), symbols=[]))
        by_kind = {f["kind"]: f for f in findings}
        # eval_call snippet should contain the raw text.
        assert "eval" in by_kind["eval_call"]["snippet"]
        assert "****" not in by_kind["eval_call"]["snippet"]
        # pickle_loads snippet should contain the raw text.
        assert "pickle" in by_kind["pickle_loads"]["snippet"]
        assert "****" not in by_kind["pickle_loads"]["snippet"]

    def test_severity_downgrade_still_masks_credential(self) -> None:
        """Even when severity is downgraded (test-path), the snippet is masked."""
        source = "password = 'super_secret_real_password_99'\n"
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        findings = asyncio.run(
            scanner.scan_file("tests/unit/test_auth.py", source, symbols=[])
        )
        hits = [f for f in findings if f["kind"] == "hardcoded_password"]
        assert hits, "finding must still fire on test path (just downgraded)"
        assert hits[0]["severity"] == "low"
        assert "super_secret_real_password_99" not in hits[0]["snippet"]
        assert "supe****" in hits[0]["snippet"]


class TestScanSource:
    """The session-free entry points, and masking that survives the length cap."""

    def test_long_token_is_masked_before_the_snippet_is_trimmed(self) -> None:
        """A value running past the 120-char cut must not ship its head raw."""
        token = "".join(chr(ord("a") + (i * 7) % 26) for i in range(220))
        findings = scan_source("config.py", f'API_KEY = "{token}"\n')
        hits = [f for f in findings if f["kind"] == "hardcoded_secret"]
        assert hits
        snippet = hits[0]["snippet"]
        assert len(snippet) <= 120
        assert token[:4] + "****" in snippet
        leaked = [token[i : i + 5] for i in range(len(token) - 4) if token[i : i + 5] in snippet]
        assert not leaked, f"raw token substrings in snippet: {leaked[:3]}"

    def test_recurring_value_is_masked_everywhere_on_the_line(self) -> None:
        source = "password = 'hunter2hunter2'  # was hunter2hunter2\n"
        (hit,) = [f for f in scan_source("a.py", source) if f["kind"] == "hardcoded_password"]
        assert "hunter2hunter2" not in hit["snippet"]

    @pytest.mark.parametrize(
        ("source", "raw"),
        [
            ("NEXT_PUBLIC_API_KEY=my_dummy_key\n", "my_dummy_key"),
            ('  "VITE_API_KEY": "abcdef0123456789",\n', "abcdef0123456789"),
            ("VITE_API_TOKEN=abc123\n", "abc123"),
        ],
    )
    def test_public_env_secret_value_is_redacted(self, source: str, raw: str) -> None:
        hits = [f for f in scan_source("config.ts", source) if f["kind"] == "public_env_secret"]
        assert hits, "the finding must still be emitted"
        assert raw not in hits[0]["snippet"]
        assert raw[:4] + "****" in hits[0]["snippet"]

    def test_public_env_secret_without_a_value_is_unchanged(self) -> None:
        source = "const k = process.env.NEXT_PUBLIC_N8N_API_KEY;\n"
        (hit,) = [f for f in scan_source("config.ts", source) if f["kind"] == "public_env_secret"]
        assert hit["snippet"] == source.strip()

    @pytest.mark.parametrize(
        "source",
        [
            "VITE_API_TOKEN=\n",
            'NEXT_PUBLIC_API_SECRET=""\n',
            "VITE_AUTH_TOKEN=''\n",
            "VITE_API_TOKEN= # set in .env.local\n",
        ],
    )
    def test_empty_public_env_secret_is_dropped(self, source: str) -> None:
        assert [f for f in scan_source(".env", source) if f["kind"] == "public_env_secret"] == []

    def test_public_env_secret_with_value_still_fires(self) -> None:
        hits = [f for f in scan_source(".env", "VITE_API_TOKEN=abc123\n") if f["kind"] == "public_env_secret"]
        assert len(hits) == 1
        assert hits[0]["snippet"] == "VITE_API_TOKEN=abc1****"

    def test_public_env_secret_code_read_still_fires(self) -> None:
        hits = [
            f
            for f in scan_source("app.ts", "const t = import.meta.env.VITE_API_TOKEN;\n")
            if f["kind"] == "public_env_secret"
        ]
        assert len(hits) == 1
        assert hits[0]["snippet"] == "const t = import.meta.env.VITE_API_TOKEN;"

    def test_secret_kinds_and_history_gate_are_unchanged(self) -> None:
        from repowise.core.analysis.history_scan import HistorySecurityScanner
        from repowise.core.analysis.security_scan import SECRET_KINDS

        assert (
            frozenset(
                {
                    "hardcoded_password",
                    "hardcoded_secret",
                    "aws_access_key",
                    "github_token",
                    "slack_token",
                    "google_api_key",
                    "stripe_key",
                    "gitlab_token",
                    "azure_devops_pat",
                    "git_url_credentials",
                    "private_key_pem",
                }
            )
            == SECRET_KINDS
        )
        assert not HistorySecurityScanner._passes_gate("public_env_secret", secrets_only=True)

    def test_scan_file_wraps_scan_source(self) -> None:
        source = SNIPPY.decode()
        scanner = SecurityScanner(session=None, repo_id="r1")  # type: ignore[arg-type]
        sym = SimpleNamespace(name="auth", start_line=2)
        assert asyncio.run(scanner.scan_file("a.py", source, [sym])) == scan_source(
            "a.py", source, [sym]
        )

    def test_scan_source_map_returns_replace_findings_inputs(self) -> None:
        result = _fake_result({"a.py": SNIPPY, "clean.py": CLEAN, "s.py": "x = 1\n"})
        findings_by_file, scanned = scan_source_map(result.parsed_files, result.source_map)
        assert scanned == ["a.py", "clean.py", "s.py"]
        assert set(findings_by_file) == {"a.py"}
        assert findings_by_file["a.py"] == scan_source("a.py", SNIPPY.decode())

    def test_ignore_marker_silences_the_stored_scan(self) -> None:
        source = (
            "data = pickle.loads(blob)  # repowise-security-ignore: pickle_loads\n"
            "other = pickle.loads(raw)  # repowise-security-ignore: eval_call\n"
            "os.system(cmd)  # repowise-security-ignore\n"
            "os.system(cmd2)\n"
        )
        # The gate reads scan_source and reports silenced findings as suppressed.
        assert len(scan_source("a.py", source)) == 4
        result = _fake_result({"a.py": source})
        findings_by_file, _ = scan_source_map(result.parsed_files, result.source_map)
        assert sorted((f["kind"], f["line"]) for f in findings_by_file["a.py"]) == [
            ("os_system", 4),
            ("pickle_loads", 2),
        ]

    def test_a_kind_turned_off_in_config_leaves_the_stored_scan(self, tmp_path) -> None:
        (tmp_path / ".repowise").mkdir()
        (tmp_path / ".repowise" / "config.yaml").write_text(
            "security:\n  ignore_kinds: [os_system]\n", encoding="utf-8"
        )
        path, source = "app/run.py", "import os\nos.system(cmd)\npickle.loads(blob)\n"
        info = SimpleNamespace(path=path, abs_path=str(tmp_path / path))
        found, _ = scan_source_map(
            [SimpleNamespace(file_info=info, symbols=[])], {path: source.encode()}
        )
        assert [f["kind"] for f in found[path]] == ["pickle_loads"]

    def test_an_invalid_ignore_kinds_turns_nothing_off_in_the_stored_scan(self, tmp_path) -> None:
        (tmp_path / ".repowise").mkdir()
        (tmp_path / ".repowise" / "config.yaml").write_text(
            "security:\n  ignore_kinds: [os_system, no_such_kind]\n", encoding="utf-8"
        )
        path, source = "app/run.py", "import os\nos.system(cmd)\n"
        info = SimpleNamespace(path=path, abs_path=str(tmp_path / path))
        found, _ = scan_source_map(
            [SimpleNamespace(file_info=info, symbols=[])], {path: source.encode()}
        )
        assert [f["kind"] for f in found[path]] == ["os_system"]

    def test_a_fully_silenced_file_stores_nothing(self) -> None:
        source = "data = pickle.loads(blob)  # repowise-security-ignore\n"
        result = _fake_result({"a.py": source})
        findings_by_file, scanned = scan_source_map(result.parsed_files, result.source_map)
        assert scanned == ["a.py"] and findings_by_file == {}


def _assert_no_raw(snippet: str, raw: str) -> None:
    leaked = [raw[i : i + 5] for i in range(len(raw) - 4) if raw[i : i + 5] in snippet]
    assert not leaked, f"raw value in {snippet!r}"


class TestEverySnippetIsMasked:
    """A secret leaks through whichever finding on its line shows the line."""

    PW, KEY = "Qz8vK2mW9xL4pR7t", "Hj3nB6cX1vM5kS8d"

    def test_two_secrets_on_one_line(self) -> None:
        line = f'password = "{self.PW}"; api_key = "{self.KEY}"\n'
        findings = scan_source("a.py", line)
        assert {f["kind"] for f in findings} >= {"hardcoded_password", "hardcoded_secret"}
        for f in findings:
            _assert_no_raw(f["snippet"], self.PW)
            _assert_no_raw(f["snippet"], self.KEY)

    @pytest.mark.parametrize(
        ("source", "kind"),
        [
            (f'API_KEY = "{KEY}"; h = md5(b)\n', "weak_hash"),
            (f'os.system(cmd); secret = "{KEY}"\n', "os_system"),
            (f'x = eval(y); secret = "{KEY}"\n', "eval_call"),
            (f'subprocess.run(cmd, secret = "{KEY}",\n    shell=True)\n', "subprocess_shell_true"),
        ],
    )
    def test_secret_beside_another_pattern(self, source: str, kind: str) -> None:
        (hit,) = [f for f in scan_source("a.py", source) if f["kind"] == kind]
        _assert_no_raw(hit["snippet"], self.KEY)

    def test_two_public_env_values_on_one_line(self) -> None:
        line = "NEXT_PUBLIC_API_KEY=abcdef0123456789 VITE_AUTH_TOKEN=tok_9876543210\n"
        (hit,) = [f for f in scan_source("a.env.ts", line) if f["kind"] == "public_env_secret"]
        _assert_no_raw(hit["snippet"], "abcdef0123456789")
        _assert_no_raw(hit["snippet"], "tok_9876543210")

    def test_unterminated_value_with_trailing_space(self) -> None:
        (hit,) = scan_source("a.py", f'password = "{self.PW}   \n')
        _assert_no_raw(hit["snippet"], self.PW)

    @pytest.mark.parametrize("pad", range(95, 120))
    def test_trim_never_ends_inside_a_mask(self, pad: int) -> None:
        from repowise.server.services.security_lines import check_finding_line

        line = f'{"x" * pad} password = "{self.PW}"'
        (hit,) = [f for f in scan_source("a.py", line + "\n") if f["kind"] == "hardcoded_password"]
        assert not hit["snippet"].endswith(("*", "**", "***")) or hit["snippet"].endswith("****")
        _assert_no_raw(hit["snippet"], self.PW)
        assert check_finding_line([line], 1, hit["snippet"], hit["kind"]).verified

    def test_a_repeated_value_masks_in_linear_time(self) -> None:
        def source(count: int) -> str:
            return " ".join(f'password = "{self.PW}";' for _ in range(count)) + "\n"

        def scan(text: str) -> None:
            (hit,) = scan_source("a.py", text)
            _assert_no_raw(hit["snippet"], self.PW)

        assert_linear_growth(scan, source(2500), source(10000))

    def test_long_github_pat_straddling_the_cut_is_masked(self) -> None:
        pat = "github_pat_" + "".join(chr(ord("A") + (i * 7) % 26) for i in range(82))
        line = f'{"x" * 80} = Client(auth="{pat}")'
        assert line.index(pat) < 120 < line.index(pat) + len(pat)
        (hit,) = [f for f in scan_source("a.py", line + "\n") if f["kind"] == "github_token"]
        assert "gith****" in hit["snippet"]
        _assert_no_raw(hit["snippet"], pat)

    def test_vendor_token_beside_a_weak_hash_is_masked_in_both(self) -> None:
        token = "ghp_" + "Kq7mZ2xV9pL4rT8wN3bY6cH1jF5dS0gA2eUo"
        findings = scan_source("a.py", f'digest = md5(body); auth = "{token}"\n')
        assert {f["kind"] for f in findings} == {"weak_hash", "github_token"}
        for f in findings:
            _assert_no_raw(f["snippet"], token)

    def test_inline_pem_body_is_masked(self) -> None:
        body = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj"
        line = (
            '  "private_key": "-----BEGIN PRIVATE KEY-----\\n'
            f'{body}\\n{body[::-1]}\\n-----END PRIVATE KEY-----\\n",'
        )
        (hit,) = [f for f in scan_source("sa.json", line + "\n") if f["kind"] == "private_key_pem"]
        _assert_no_raw(hit["snippet"], body)
        _assert_no_raw(hit["snippet"], body[::-1])

    def test_stray_hit_on_a_pem_body_line_is_masked(self) -> None:
        # pragma: allowlist nextline secret
        body = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgE+AKIAQ2Z7RT4WXY5BCDFG/AoIBAQC7VJTUt9Us8cKj"
        source = f"-----BEGIN RSA PRIVATE KEY-----\n{body}\n-----END RSA PRIVATE KEY-----\n"
        (hit,) = [f for f in scan_source("id_rsa", source) if f["kind"] == "aws_access_key"]
        assert hit["line"] == 2
        _assert_no_raw(hit["snippet"], body)


class TestVendorShapeEdges:
    """Edges of the vendor-shape and keyword patterns."""

    @staticmethod
    def _kinds(source: str, path: str = "config.py") -> list[str]:
        return [f["kind"] for f in scan_source(path, source)]

    @pytest.mark.parametrize("prefix", ["sk_live_", "rk_live_", "sk_test_", "sk_prod_"])
    def test_stripe_secret_and_restricted_keys_fire(self, prefix: str) -> None:
        # Split so the contiguous prefix never sits in source for push protection.
        key = prefix[:3] + prefix[3:] + "sOliAkQOhcVa4da1pu5PHJTc"
        assert "stripe_key" in self._kinds(f'stripe_client = Stripe("{key}")\n')

    def test_stripe_publishable_key_does_not_fire(self) -> None:
        key = "pk_" + "live_" + "A" * 24
        assert "stripe_key" not in self._kinds(f'const stripe = loadStripe("{key}");\n', "a.ts")

    @pytest.mark.parametrize(
        "source",
        [
            'ACCESS_TOKEN = "access_token"\n',
            'const token = "auth_token_key";\n',
            'token = "{{ csrf_token }}"\n',
            'API_KEY = "${STRIPE_API_KEY}"\n',
            'key = "glm4.rope.mrope_section"\n',
            'api_key = "mistral3.rope.scaling.mscale"\n',
        ],
    )
    def test_key_names_and_templates_are_not_secrets(self, source: str) -> None:
        assert "hardcoded_secret" not in self._kinds(source)

    @pytest.mark.parametrize(
        "line",
        [
            '  SECRETS$ADD_SECRET = "SECRETS$ADD_SECRET",\n',
            '  SETTINGS$LLM_API_KEY = "SETTINGS$LLM_API_KEY",\n',
            '  FEEDBACK$PASSWORD = "FEEDBACK$PASSWORD",\n',
        ],
    )
    def test_an_enum_member_holding_its_own_dollar_joined_name_is_not_a_secret(
        self, line: str
    ) -> None:
        # i18n key enums join a namespace to the key with ``$``.
        source = "export enum I18nKey {\n" + line + "}\n"
        kinds = set(self._kinds(source, "declaration.ts"))
        assert not {"hardcoded_secret", "hardcoded_password"} & kinds

    def test_a_dollar_name_holding_a_different_value_is_still_a_secret(self) -> None:
        value = "Zq8" + "vR2mT9xLp4"
        assert "hardcoded_secret" in self._kinds(f'const $api_key = "{value}";\n', "a.js")

    @pytest.mark.parametrize(
        ("source", "path"),
        [('password = "pass$word"\n', "config.py"), ('$password = "pass$word";\n', "config.php")],
    )
    def test_a_dollar_inside_a_password_does_not_make_it_the_name(
        self, source: str, path: str
    ) -> None:
        assert "hardcoded_password" in self._kinds(source, path)

    @pytest.mark.parametrize("name", ["publicKeyToken", "$publicKeyToken", "ASSEMBLY$publicKeyToken"])
    def test_an_excluded_key_name_stays_excluded_behind_a_dollar(self, name: str) -> None:
        source = f'{name} = "b03f5f7f11d50a3a"\n'
        assert "hardcoded_secret" not in self._kinds(source, "a.js")

    @pytest.mark.parametrize(
        "value",
        ["COMFY_CLOUD_API_KEY", "NO_REPLY", "HEARTBEAT_OK", "AWS_V2_API_KEY", "TOKEN_123_KEY", "_PRIVATE_KEY"],
    )
    @pytest.mark.parametrize("path", ["config.py", "config.ts", ".env"])
    def test_uppercase_identifiers_are_not_secrets(self, value: str, path: str) -> None:
        assert "hardcoded_secret" not in self._kinds(f'API_KEY = "{value}"\n', path)

    @pytest.mark.parametrize(
        "value",
        ["ABCD_1234_EFGH", "ABCD_1234567890_EFGH", "ABCD_eFGH_12", "ABCD-EFGH-1234"],
    )
    def test_credential_shaped_values_still_fire(self, value: str) -> None:
        assert "hardcoded_secret" in self._kinds(f'API_KEY = "{value}"\n')

    def test_uppercase_password_is_not_exempted(self) -> None:
        assert "hardcoded_password" in self._kinds('password = "SECRET_PHRASE"\n')

    def test_a_password_holding_its_own_name_with_digits_is_reported(self) -> None:
        from repowise.core.analysis.security.credentials import _is_secret_value

        # Digits do not make a password value the constant's own name.
        assert _is_secret_value("hardcoded_password", "password2", "ADMIN_PASSWORD2")
        # A secret keeps the digit-tolerant own-name match (``S3_ACCESS_KEY``).
        assert not _is_secret_value("hardcoded_secret", "s3_access_key", "S3_ACCESS_KEY")

    @pytest.mark.parametrize(
        ("path", "source"),
        [
            ("Constants.java", 'public static final String S3_ACCESS_KEY = "s3_access_key";\n'),
            ("Constants.java", 'public static final String S3_SECRET_KEY = "s3_secret_key";\n'),
            ("config.py", 'OAUTH2_CLIENT_SECRET = "oauth2_client_secret"\n'),
            (
                "TenantConstants.java",
                'public static final String PROPERTY_RO_SCHEMA_PASSWORD = "FINERACT_RO_SCHEMA_PASSWORD";\n',
            ),
            ("settings.py", 'DB_PASSWORD_ENV = "DB_PASSWORD"\n'),
        ],
    )
    def test_config_key_names_are_not_credentials(self, path: str, source: str) -> None:
        kinds = self._kinds(source, path)
        assert "hardcoded_secret" not in kinds
        assert "hardcoded_password" not in kinds

    @pytest.mark.parametrize(
        ("name", "kind"), [("DB_PASSWORD", "hardcoded_password"), ("API_KEY", "hardcoded_secret")]
    )
    @pytest.mark.parametrize(
        "value",
        ["a1b2c3d4_e5f6", "abc_1234_def", "PROD_PASSWORD_2024", "n0t_a_s3cret", "a1_b2_c3"],
    )
    def test_credential_shaped_identifiers_still_fire(self, name: str, kind: str, value: str) -> None:
        assert self._kinds(f'{name} = "{value}"\n') == [kind]

    @pytest.mark.parametrize("value", ["my_secret_password", "admin_pwd", "Summer_PASSWORD"])
    def test_lowercase_password_shaped_values_still_fire(self, value: str) -> None:
        assert self._kinds(f'password = "{value}"\n') == ["hardcoded_password"]

    def test_git_url_password_with_digits_still_fires(self) -> None:
        url = "https://u:" + "s3cr3t_p4ss" + "@github.com/acme/app.git"
        assert self._kinds(f'REMOTE = "{url}"\n') == ["git_url_credentials"]

    def test_env_password_literal_still_fires(self) -> None:
        source = 'export FINERACT_HIKARI_PASSWORD="skdcnwauicn2ucnaecasdsajdnizucawencascdca"\n'
        assert self._kinds(source, "fineract-war/setenv.sh") == ["hardcoded_password"]

    def test_vendor_key_is_not_exempted_by_uppercase_identifier(self) -> None:
        key = "AKIA" + "ZJGSBGUNMNQ3B24M"
        assert "aws_access_key" in self._kinds(f'API_KEY = "{key}"\n')

    def test_vendor_shape_and_keyword_report_one_finding(self) -> None:
        source = 'GITHUB_TOKEN = "ghp_ufWGsZlyNsY8bRY6ULvTHQXptCtMW8qEBKaa"\n'  # pragma: allowlist secret
        assert self._kinds(source) == ["github_token"]

    def test_public_env_secret_deduped_with_credential_kinds(self) -> None:
        stripe = "sk_" + "live_" + "4eC39HqLyjWDarjtT1zdp7dc"
        ghp = "ghp_" + "Kq7mZ2xV9pL4rT8wN3bY6cH1jF5dS0gA2eUo"
        assert self._kinds(f"NEXT_PUBLIC_STRIPE_SECRET={stripe}\n", "web/.env") == ["stripe_key"]
        assert self._kinds(f"NEXT_PUBLIC_GITHUB_TOKEN={ghp}\n", "web/.env") == ["github_token"]
        assert self._kinds('const NEXT_PUBLIC_API_SECRET = "Xk9mQ2vLp7zAbc123";\n', "web/env.ts") == [
            "hardcoded_secret"
        ]
        assert self._kinds(f"NEXT_PUBLIC_STRIPE_SECRET={stripe}  # pragma: allowlist secret\n", "web/.env") == []
        assert self._kinds("VITE_API_TOKEN=abc123\n", "web/.env") == ["public_env_secret"]
        assert self._kinds("const k = process.env.NEXT_PUBLIC_API_KEY;\n", "web/app.ts") == [
            "public_env_secret"
        ]
        multi = f'NEXT_PUBLIC_TOKEN="live"; STRIPE_KEY="{stripe}"\n'
        assert sorted(self._kinds(multi, "web/.env")) == ["public_env_secret", "stripe_key"]

    def test_pem_key_with_escaped_newline_is_flagged(self) -> None:
        source = (
            'PRIVATE_KEY="-----BEGIN PRIVATE KEY-----\\n'
            'MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj\\n"\n'
        )
        assert "private_key_pem" in self._kinds(source, ".env")

    def test_google_key_ending_in_a_dash_is_flagged(self) -> None:
        source = 'MAPS_KEY = "AIzaSyD9K2vQ7xR4mZ1pL8tY6wU3nB0cF5hD9a-"\n'  # pragma: allowlist secret
        assert "google_api_key" in self._kinds(source)

    def test_google_shape_inside_an_integrity_hash_is_ignored(self) -> None:
        run = "AIzaSyD9K2vQ7xR4mZ1pL8tY6wU3nB0cF5hD9aX"  # pragma: allowlist secret
        for integrity in (f"sha512-{run}+Q==", f"sha512-Zm9v/{run}/b2=="):
            source = f'      "integrity": "{integrity}",\n'
            assert "google_api_key" not in self._kinds(source, "package-lock.json")

    @pytest.mark.parametrize(
        ("path", "line"),
        [
            ("lib/firebase_options.dart", "    apiKey: '{key}',\n"),
            ("android/app/google-services.json", '          "current_key": "{key}"\n'),
            ("ios/Runner/GoogleService-Info.plist", "\t<string>{key}</string>\n"),
            ("app/src/main/java/com/x/PlayerWebView.kt", '    const val API_KEY = "{key}"\n'),
            (
                "web/src/firebase.js",
                '  apiKey: "{key}",\n  authDomain: "app.firebaseapp.com",\n  projectId: "app",\n',
            ),
            ("web/index.html", '<script src="https://maps.googleapis.com/maps/api/js?key={key}">\n'),
        ],
    )
    def test_google_key_in_client_config_or_code_is_low(self, path: str, line: str) -> None:
        # A public client key: restricted by app or referrer, never rotated.
        key = "AIza" + "SyD9K2vQ7xR4mZ1pL8tY6wU3nB0cF5hD9aX"
        found = [f for f in scan_source(path, line.format(key=key)) if f["kind"] == "google_api_key"]
        assert [f["severity"] for f in found] == ["low"]

    @pytest.mark.parametrize(
        ("path", "line"),
        [
            ("server/config.py", 'GEMINI_API_KEY = "{key}"\n'),
            ("api/src/llm.ts", 'const client = new Client("{key}");\n'),
            ("src/main/java/com/x/Server.java", 'String key = "{key}";\n'),
            # A server SDK's ``apiKey:`` option is no Firebase config.
            ("server/gemini.ts", 'const ai = new GoogleGenAI({{ apiKey: "{key}" }});\n'),
            ("web/app/page.tsx", 'const ai = new GoogleGenAI({{ apiKey: "{key}" }});\n'),
            # One Firebase field name near a server key is not a web config.
            ("api/upload.ts", 'const k = "{key}";\nconst storageBucket = "b";\n'),
        ],
    )
    def test_google_key_in_server_code_stays_high(self, path: str, line: str) -> None:
        key = "AIza" + "SyD9K2vQ7xR4mZ1pL8tY6wU3nB0cF5hD9aX"
        found = [f for f in scan_source(path, line.format(key=key)) if f["kind"] == "google_api_key"]
        assert [f["severity"] for f in found] == ["high"]


def _jwt(role: str, iss: object = "supabase") -> str:
    """A Supabase-shaped JWT with *role* in its payload and a made-up signature."""
    import base64
    import json

    def part(claims: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()

    payload = {"iss": iss, "ref": "qzxnrtvywmpklbhgacde", "role": role, "exp": 2000000000}
    return f"{part({'alg': 'HS256', 'typ': 'JWT'})}.{part(payload)}.Zq8RkT2mWx9pL4vN7bY3cH1jF5dS0gA2eUo"


# Built from parts so no complete key sits in one literal for push protection.
_STRIPE_BODY = "4eC39HqLyjWDarjtT1zdp7dc"
_RECAPTCHA = "6L" + "cXq8RkT2mWx9pL4vN7bY3Zq8RkT2mWx9pL4vN7"


class TestPublicClientKeys:
    """A key a vendor issues for client code, or one that opens only test mode, is listed low."""

    @staticmethod
    def _found(path: str, source: str) -> list[tuple[str, str]]:
        return [(f["kind"], f["severity"]) for f in scan_source(path, source)]

    @pytest.mark.parametrize(
        ("path", "source", "kind"),
        [
            ("src/pay.ts", 'const stripe = "sk_' + "test_" + _STRIPE_BODY + '";\n', "stripe_key"),
            ("src/pay.ts", 'const STRIPE_SECRET = "rk_' + "test_" + _STRIPE_BODY + '";\n', "stripe_key"),
            ("src/pay.ts", 'const STRIPE_API_KEY = "pk_' + "live_" + _STRIPE_BODY + '";\n', "hardcoded_secret"),
            ("src/captcha.ts", f'const RECAPTCHA_API_KEY = "{_RECAPTCHA}";\n', "hardcoded_secret"),
            ("src/db.ts", f'const SUPABASE_API_KEY = "{_jwt("anon")}";\n', "hardcoded_secret"),
            ("web/.env", "NEXT_PUBLIC_POSTHOG_API_KEY=phc_" + "Zq8RkT2mWx9pL4vN7bY3cH1jF5dS0gA2eUo\n", "public_env_secret"),
            ("web/.env", f"VITE_SUPABASE_API_KEY={_jwt('anon')}\n", "public_env_secret"),
        ],
    )
    def test_a_public_or_test_mode_key_is_low(self, path: str, source: str, kind: str) -> None:
        assert self._found(path, source) == [(kind, "low")]

    @pytest.mark.parametrize(
        ("path", "source", "kind"),
        [
            ("src/pay.ts", 'const stripe = "sk_' + "live_" + _STRIPE_BODY + '";\n', "stripe_key"),
            ("src/pay.ts", 'const stripe = "rk_' + "live_" + _STRIPE_BODY + '";\n', "stripe_key"),
            # A reCAPTCHA secret key has the site key's shape: its name decides.
            ("src/captcha.ts", f'const RECAPTCHA_SECRET = "{_RECAPTCHA}";\n', "hardcoded_secret"),
            ("src/captcha.ts", f'const recaptchaServerApiKey = "{_RECAPTCHA}";\n', "hardcoded_secret"),
            ("src/captcha.ts", f'RECAPTCHASECRET = "{_RECAPTCHA}"\n', "hardcoded_secret"),
            # The shape alone is no reCAPTCHA key: the name must say captcha.
            ("src/db.ts", f'const DB_PASSWORD = "{_RECAPTCHA}";\n', "hardcoded_password"),
            ("web/.env", f"NEXT_PUBLIC_RECAPTCHA_SECRET={_RECAPTCHA}\n", "public_env_secret"),
            ("src/db.ts", f'const SUPABASE_API_KEY = "{_jwt("service_role")}";\n', "hardcoded_secret"),
            ("web/.env", "NEXT_PUBLIC_STRIPE_SECRET=sk_" + "live_" + _STRIPE_BODY + "\n", "stripe_key"),
        ],
    )
    def test_a_live_secret_stays_high(self, path: str, source: str, kind: str) -> None:
        assert self._found(path, source) == [(kind, "high")]

    @pytest.mark.parametrize(
        ("path", "mode", "severity"),
        [
            # A test-mode key is low in a test too, below the med a test file gives a provider key.
            ("tests/test_pay.py", "test_", "low"),
            ("tests/test_pay.py", "live_", "med"),
            ("src/pay.py", "live_", "high"),
        ],
    )
    def test_a_test_mode_key_in_a_test_is_low_and_a_live_one_med(
        self, path: str, mode: str, severity: str
    ) -> None:
        source = 'STRIPE = "sk_' + mode + _STRIPE_BODY + '"\n'
        assert self._found(path, source) == [("stripe_key", severity)]

    def test_a_public_client_key_in_a_test_is_low(self) -> None:
        source = f'SUPABASE_API_KEY = "{_jwt("anon")}"\n'
        assert self._found("tests/test_db.py", source) == [("hardcoded_secret", "low")]

    @pytest.mark.parametrize(
        ("role", "iss"), [("authenticated", "supabase"), ("service_role", "supabase"), ("anon", "acme")]
    )
    def test_any_other_jwt_stays_high(self, role: str, iss: str) -> None:
        source = f'const API_TOKEN = "{_jwt(role, iss)}";\n'
        assert self._found("src/db.ts", source) == [("hardcoded_secret", "high")]

    def test_a_jwt_whose_payload_is_not_claims_stays_high(self) -> None:
        import base64

        nested = base64.urlsafe_b64encode(b'{"a":' + b"[" * 1400).rstrip(b"=").decode()
        for payload in ("eyJ" + "_-_-_-_-", nested if nested.startswith("eyJ") else "eyJ" + nested):
            source = f'const API_TOKEN = "eyJhbGciOiJIUzI1NiJ9.{payload}.Zq8RkT2mWx9pL4vN7bY3";\n'
            assert self._found("src/db.ts", source) == [("hardcoded_secret", "high")]

    def test_an_anon_jwt_with_an_odd_issuer_claim_stays_high(self) -> None:
        source = f'const API_TOKEN = "{_jwt("anon", ["supabase"])}";\n'
        assert self._found("src/db.ts", source) == [("hardcoded_secret", "high")]

    def test_a_chrome_extension_manifest_key_is_not_a_secret(self) -> None:
        # The manifest's ``key`` is the extension's public key, read by Chrome to fix its id.
        body = "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAu7VJTUt9Us8cKjMzEfYyjiWA4R4"
        source = '{\n  "manifest_version": 3,\n  "key": "' + body + '"\n}\n'
        assert self._found("extension/manifest.json", source) == []


# Built from parts so no complete token sits in one literal for push protection.
_BODY = "UI4mA8hloA54innhNWni"
_GLPAT = "glpat" + "-" + _BODY
_AZDO_PAT = "IqxfWADHkrGsVp72umSJE6QDxODCoRxGLE14QOdxc6oGS2srlQkyiXuZ7tK0" + _BODY[:16] + "AZDO" + "0123"


class TestForgeSecretShapes:
    """GitLab and Azure DevOps tokens, and credentials embedded in URLs."""

    @staticmethod
    def _kinds(source: str, path: str = "config.py") -> list[str]:
        return [f["kind"] for f in scan_source(path, source)]

    @pytest.mark.parametrize(
        "token",
        [
            _GLPAT,
            # The routable form: a longer payload, then a version and checksum.
            "glpat" + "-" + _BODY + "_rBhWYvJ" + ".01" + "2kq9xme",
            "gldt" + "-" + _BODY,
            "glrt" + "-" + _BODY,
            "glptt" + "-" + "01cde5e2336e85f55dca980426b3ab7028f46a89",
            "gloas" + "-" + "cG6aOc2v7ZO2ctQsZOcGpmjN1vQdpaJHvzdtgu5qM3p2y2FSCtJOw15pEhzU7AX0l9TWJWKf5SD84UKk",
            "glimt" + "-" + _BODY + "ABCDE",
            "glcbt" + "-" + "64" + "_" + _BODY,
            "GR1348941" + _BODY,
        ],
    )
    def test_gitlab_tokens_fire(self, token: str) -> None:
        assert self._kinds(f'client = Gitlab(url, "{token}")\n') == ["gitlab_token"]

    @pytest.mark.parametrize(
        "source",
        [
            'tok = "glpat' + '-0123456789"\n',  # too short
            'tok = "myglpat-' + _BODY + '"\n',  # inside a longer word
            'tok = "glptt-' + _BODY * 2 + '"\n',  # trigger tokens are hex
            'tok = "glpat-' + "xxxx" + _BODY + '"\n',  # placeholder
        ],
    )
    def test_gitlab_lookalikes_do_not_fire(self, source: str) -> None:
        assert "gitlab_token" not in self._kinds(source)

    def test_azure_devops_pat_fires_on_shape_alone(self) -> None:
        assert len(_AZDO_PAT) == 84
        assert self._kinds(f'auth = ("", "{_AZDO_PAT}")\n') == ["azure_devops_pat"]

    def test_azure_devops_signature_must_sit_at_its_offset(self) -> None:
        shifted = "A" + _AZDO_PAT[:-1]
        assert "azure_devops_pat" not in self._kinds(f'auth = ("", "{shifted}")\n')

    def test_legacy_azure_pat_needs_a_key_name(self) -> None:
        legacy = "abcdefghijklmnopqrstuvwxyz234567" + "abcdefghijklmnopqrst"
        assert self._kinds(f'auth = ("", "{legacy}")\n') == []
        assert self._kinds(f'AZURE_DEVOPS_TOKEN = "{legacy}"\n') == ["hardcoded_secret"]

    @pytest.mark.parametrize(
        "url",
        [
            "https://deploy:S3cr3t-Pa55w0rd@gitlab.internal/group/repo.git",  # pragma: allowlist secret
            "https://ci:Zq8vT2mLw9@github.com/owner/repo",  # pragma: allowlist secret
            "https://ci:Zq8vT2mLw9@GitLab.com:443/o/r",  # pragma: allowlist secret
            "git+https://ci:Zq8vT2mLw9@bitbucket.org/o/r",  # pragma: allowlist secret
            "https://org:Zq8vT2mLw9@dev.azure.com/org/p/_git/r",  # pragma: allowlist secret
            "https://org:Zq8vT2mLw9@org.visualstudio.com/p/_git/r",  # pragma: allowlist secret
            "ssh://ci:Zq8vT2mLw9@git.internal:2222/o/r.git",  # pragma: allowlist secret
            "http://ci:Zq8vT2mLw9@10.0.0.5/o/r.git/info/refs",  # pragma: allowlist secret
        ],
    )
    def test_git_remote_credentials_fire(self, url: str) -> None:
        hits = [f for f in scan_source("settings.py", f'DB = "{url}"\n')]
        assert [f["kind"] for f in hits] == ["git_url_credentials"]
        password = url.split("://")[1].split("@")[0].split(":")[1]
        _assert_no_raw(hits[0]["snippet"], password)

    @pytest.mark.parametrize(
        "url",
        [
            "git@github.com:owner/repo.git",
            "ssh://git@github.com/owner/repo.git",
            "ssh://git@gitlab.com:22/owner/repo.git",
            "https://user:password@host.com/repo.git",
            "https://USERNAME:PASSWORD@host.com/repo.git",
            "https://oauth2:${GITLAB_TOKEN}@gitlab.com/o/r.git",
            "https://oauth2:$CI_JOB_TOKEN@gitlab.com/o/r.git",
            "https://user:%AZURE_PAT%@dev.azure.com/org/p/_git/r",
            "https://user:<token>@host.com/repo.git",
            "https://user:********@host.com/repo.git",
            "https://user:your_token_here@host.com/repo.git",
            "postgres://postgres:postgres@localhost:5432/db",
            # Not a git remote: connection strings and plain web URLs.
            "postgres://app:Zq8vT2mLw9@db.internal:5432/app",
            "amqp://svc:k9Rt2xVb7Lp@[::1]:5672/",
            "redis://default:Zq8vT2mLw9@cache.internal:6379",
            "https://ci:Zq8vT2mLw9@api.internal/v1/items",
            "https://ci:Zq8vT2mLw9@github.company.com/o/r",
            # Local and documentation hosts.
            "https://ci:Zq8vT2mLw9@localhost/o/r.git",
            "https://ci:Zq8vT2mLw9@127.0.0.1:3000/o/r.git",
            "https://ci:Zq8vT2mLw9@git.example.com/o/r.git",
            "https://ci:Zq8vT2mLw9@gitea.local/o/r.git",
            # Words, not tokens.
            "https://ci:deploykey@github.com/o/r",
            "https://ci:Sunshine@github.com/o/r",
            "https://ci:abcdefghijkl@github.com/o/r",
            "https://user:pass1234@github.com/o/r.git",
            "https://user:glpat-notreal@gitlab.com/g/p.git",
            # A constant's name stands in for the token in docs.
            "https://USERNAME:PERSONAL_ACCESS_TOKEN@dev.azure.com/org/proj/_git/repo",
            "https://host.com/path:abcdefgh12@other",
        ],
    )
    def test_non_remotes_placeholders_and_ssh_do_not_fire(self, url: str) -> None:
        assert "git_url_credentials" not in self._kinds(f'REMOTE = "{url}"\n')

    def test_token_in_a_url_is_one_finding_named_by_its_vendor(self) -> None:
        source = f'token = "https://oauth2:{_GLPAT}@gitlab.com/o/r.git"\n'
        (hit,) = scan_source("ci.py", source)
        assert hit["kind"] == "gitlab_token"
        _assert_no_raw(hit["snippet"], _GLPAT)

    @pytest.mark.parametrize(
        ("source", "kind"),
        [
            ('password = "https://ci:Xk29fjQ81z@gitlab.com/o/r.git"\n', "hardcoded_password"),  # pragma: allowlist secret
            ('API_KEY = "https://svc:Xk29fjQ81z@github.com/o/r"\n', "hardcoded_secret"),  # pragma: allowlist secret
        ],
    )
    def test_keyword_named_url_credential_keeps_its_kind(self, source: str, kind: str) -> None:
        # Baselines key on kind, so a finding that predates git_url_credentials must not move.
        assert self._kinds(source) == [kind]

    def test_url_credentials_in_prose_fire(self) -> None:
        source = "Clone with `git clone https://ci:Zq8vT2mLw9@git.internal/r.git`.\n"  # pragma: allowlist secret
        assert self._kinds(source, "README.md") == ["git_url_credentials"]


class TestCallKindsIgnoreProseAndText:
    """pickle.loads / os.system / shell=True only count as code, not as text."""

    _KINDS: ClassVar[set[str]] = {"pickle_loads", "os_system", "subprocess_shell_true"}

    def _hits(self, source: str, path: str = "a.py") -> list[dict]:
        return [f for f in scan_source(path, source) if f["kind"] in self._KINDS]

    def test_docstring_mention_does_not_fire_but_the_call_does(self) -> None:
        source = 'def load(x):\n    """Never call pickle.loads on input."""\n    return pickle.loads(x)\n'
        hits = self._hits(source)
        assert [(f["kind"], f["line"]) for f in hits] == [("pickle_loads", 3)]

    def test_comment_and_string_literal_mentions_do_not_fire(self) -> None:
        source = (
            "# avoid os.system here\n"
            'NAME = "os.system"\n'
            'PATTERN = r"subprocess.run(x, shell=True)"\n'
        )
        assert self._hits(source) == []

    def test_markdown_mention_does_not_fire(self) -> None:
        source = "Replaced `pickle.loads` and `os.system` with safer calls.\n"
        assert self._hits(source, "docs/CHANGELOG.md") == []

    def test_secret_in_markdown_is_still_flagged(self) -> None:
        source = 'AWS_ACCESS_KEY_ID = "AKIAQZXNRTVYWMPKLBHG"\n'  # pragma: allowlist secret
        kinds = [f["kind"] for f in scan_source("README.md", source)]
        assert "aws_access_key" in kinds

    def test_real_calls_under_tests_are_low(self) -> None:
        source = "os.system(cmd)\n"
        hits = self._hits(source, "tests/test_x.py")
        assert [f["severity"] for f in hits] == ["low"]
        assert [f["severity"] for f in self._hits(source, "src/x.py")] == ["high"]

    def test_eval_under_tests_is_low(self) -> None:
        findings = scan_source("tests/test_x.py", "eval(expr)\n")
        assert [f["severity"] for f in findings if f["kind"] == "eval_call"] == ["low"]

    def test_multiline_shell_true_in_a_string_does_not_fire(self) -> None:
        source = 'TEMPLATE = """\nsubprocess.run(\n    x,\n    shell=True,\n)\n"""\n'
        assert self._hits(source) == []


class TestSecretPrecision:
    """A secret kind fires on a credential, never on an example of one."""

    _SECRET: ClassVar[set[str]] = {"hardcoded_secret", "hardcoded_password", "public_env_secret"}

    def _kinds(self, source: str, path: str = "src/app.py") -> set[str]:
        return {f["kind"] for f in scan_source(path, source) if f["kind"] in self._SECRET}

    @pytest.mark.parametrize(
        ("path", "source"),
        [
            ("src/app.py", 'emb = get_embedder("openai", api_key="sk-...")\n'),
            ("README.md", 'export ANTHROPIC_API_KEY="sk-ant-…"\n'),
            ("README.md", 'export OPENAI_API_KEY="your-key-here"\n'),
            ("README.md", 'API_KEY="sk-<your key>"\n'),
            ("README.md", 'SECRET="$(op read op://vault/app/secret)"\n'),
            ("deploy.sh", 'TOKEN="$(kubectl get secret app -o jsonpath=\x27{.data.t}\x27 | base64 -d)"\n'),
            ("src/app.py", 'API_KEY = "prefix-${VAR}-suffix"\n'),
            ("src/app.py", 'TOKEN = "prefix-{{var}}-suffix"\n'),
            ("src/app.py", 'TOKEN = "xxxxxxxxxxxx"\n'),
            ("classes/RD2_NamingService.cls", "String token = '{!npe03__Donor_Name__c}';\n"),
            ("pages/Pay.page", '<c:pay accessToken="{!$Credential.OAuthToken}"/>\n'),
            ("aura/Pay/Pay.cmp", '<c:pay token="{#v.sessionToken}"/>\n'),
            ("classes/Api.cls", "String token = 'Bearer {!$Credential.OAuthToken}';\n"),
            ("classes/RegExps.cls", "static final String EXP_NUMBER_TOKEN = '(_D[0-9]+D_)';\n"),
            ("src/tree.ts", "const TOKEN = '^(-?\\\\d{1,2}|null)$';\n"),
            ("src/ids.py", 'SESSION_TOKEN = r"^tok_(\\w+|anon)_session$"\n'),
            ("src/ids.py", 'API_KEY = "^(live|test)_key$"\n'),
        ],
    )
    def test_elided_or_templated_values_are_not_secrets(self, path: str, source: str) -> None:
        assert self._kinds(source, path) == set()

    @pytest.mark.parametrize(
        "source",
        [
            'client = OpenAI(api_key="ollama")\n',
            'client = OpenAI(api_key="lmstudio")\n',
            '_IGNORE_TOKEN = "repowise-security-ignore"\n',
            'API_KEY_HEADER = "x-api-key"\n',
            '<Bar token="--chart-1" />\n',
        ],
    )
    def test_dummy_values_are_not_secrets(self, source: str) -> None:
        assert self._kinds(source, "src/client.tsx") == set()

    @pytest.mark.parametrize(
        ("path", "source"),
        [
            ("src/Conn.kt", 'const val DISCOVERY_TOKEN = "discoveryToken"\n'),
            ("src/Conn.kt", 'const val KEY_STORE_PASSWORD = "keystorePassword"\n'),
            ("src/tokens.ts", "export const LANGUAGE_SERVER_WS_ADDRESS_TOKEN = 'LANGUAGE_SERVER_WS_ADDRESS_TOKEN';\n"),
            ("src/AuthScheme.kt", 'const val MASKED_PASSWORD = "**************"\n'),
            ("src/Auth.kt", 'val bearerToken = "Bearer ${auth.token.tokenValue}"\n'),
            ("src/auth.ts", 'const token = "Basic ${btoa(user)}";\n'),
            ("README.md", '--spring.datasource.password="DB PASSWORD"\n'),
            ("README.md", 'DB_PASSWORD="YOUR DB PASSWORD"\n'),
            ("a.ts", 'const REF_API_KEY = "@group:reference:api";\n'),
            # An environment lookup read when the tool runs, in either case.
            ("etc/sign.hcl", 'password = "@env:AC_PASSWORD"\n'),
            ("etc/sign.hcl", 'password = "@env:ac_password"\n'),
            ("etc/sign.hcl", 'password = "@env:AC_PASSWORD2"\n'),
            ("etc/sign.hcl", 'password = "@env:AWS_S3_KEY"\n'),
            # No letter or digit: a format string, not a key.
            ("app/queries.py", 'next_token = "{},{},{}".format(a, b, c)\n'),
            ("config.py", 'DB_PASSWORD = "secrets/db/password"\n'),
            ("config.py", 'DB_PASSWORD = "/secrets/db/password"\n'),
            # A shell variable, a XAML markup binding, a message sentence.
            ("ci/sign.sh", 'configure --set-value key.password="$CI_KEYSTORE_PASSWORD"\n'),
            ("Views/Main.xaml", '<b:Filter FilterToken="{Binding Text, ElementName=Box}"/>\n'),
            ("Views/Grid.axaml", '<b:Filter FilterToken="{StaticResource SearchKey}"/>\n'),
            ("tool/android.py", 'MISSING_PASSWORD = "Signing configuration password not set."\n'),
            ("src/Auth.cs", 'const string BadToken = "The access token has expired, sign in again";\n'),
        ],
    )
    def test_additional_placeholders_are_not_secrets(self, path: str, source: str) -> None:
        assert self._kinds(source, path) == set()

    @pytest.mark.parametrize(
        ("source", "kind"),
        [
            ('TOKEN = "xQzRmWpLkVnBtYcH"\n', "hardcoded_secret"),
            ('TOKEN = "Zx9[a]+Qw8Rt5Yu3"\n', "hardcoded_secret"),
            ('TOKEN = "^Zx9Qw8Rt5Yu3$"\n', "hardcoded_secret"),
            ('password = "Zx9\\dQw8Rt5"\n', "hardcoded_password"),
            ('password = "Zx9\\s+Qw8Rt5"\n', "hardcoded_password"),
            ('password = "Zx9\\s+Qw8Rt5$"\n', "hardcoded_password"),
            ('password = "^(Zx9Qw8Rt5)$"\n', "hardcoded_password"),
            ('TOKEN = "Bearer eyJhbGciOiJIUzI1NiJ9abc"\n', "hardcoded_secret"),
            ('const val API_TOKEN = "productionAccessKey"\n', "hardcoded_secret"),
            ('password="Tr0ub4dor 3xyz"\n', "hardcoded_password"),
            ('password = "plain$password123"\n', "hardcoded_password"),
            ('DB_PASSWORD = "admin:hunter@db"\n', "hardcoded_password"),
            ('password = "correct.horse"\n', "hardcoded_password"),
            ('DB_PASSWORD = "admin:hunter"\n', "hardcoded_password"),
            ('password = "$ecretPass1"\n', "hardcoded_password"),
            ('password = "{Zx9Qw8Rt5Yu3}"\n', "hardcoded_password"),
            ('password = "@env:Zx9Qw8Rt5Yu"\n', "hardcoded_password"),
            ('password = "@Zx9Qw8:Rt5Yu"\n', "hardcoded_password"),
            ('password = "@ops:PASS9WORD"\n', "hardcoded_password"),
            ('password = "@env:AB12CD34"\n', "hardcoded_password"),
            ('password = "@ops:ADMIN123"\n', "hardcoded_password"),
            ('next_token = "{1},{2},{3}"\n', "hardcoded_secret"),
            ('password = "Zx9 Qw8 Rt5 Yu3"\n', "hardcoded_password"),
            ('password = "correct horse battery staple"\n', "hardcoded_password"),
            ('password = "Correct Horse Battery Staple Again"\n', "hardcoded_password"),
        ],
    )
    def test_credential_like_values_still_fire(self, source: str, kind: str) -> None:
        assert self._kinds(source) == {kind}

    @pytest.mark.parametrize(
        "source",
        [
            'TOKEN = "sk-live-9f8a7b6c5d4e"\n',
            'SECRET = "k3y-9f8a-7b6c-5d4e-a1b2"\n',
            'API_KEY = "Ab-cd-Ef-gh-ij-kl"\n',
            'API_KEY = "sk-a****"\n',
            f'API_KEY = "{"q" * 40}"\n',
        ],
    )
    def test_credential_shaped_values_still_fire(self, source: str) -> None:
        assert self._kinds(source) == {"hardcoded_secret"}

    def test_windows_manifest_public_key_token_is_not_a_secret(self) -> None:
        source = (
            '<dependency><dependentAssembly>'
            '<assemblyIdentity type="win32" name="Microsoft.Windows.Common-Controls" '
            'version="6.0.0.0" processorArchitecture="*" publicKeyToken="6595b64144ccf1df" language="*"/>'
            '</dependentAssembly></dependency>\n'
        )
        assert self._kinds(source) == set()

    def test_doctest_example_is_not_a_password(self) -> None:
        source = (
            "def mask(line):\n"
            '    """\n'
            "    >>> mask(\"password = 'supersecret99'\")\n"
            '    """\n'
        )
        assert self._kinds(source) == set()

    def test_comment_naming_a_public_env_variable_is_not_a_leak(self) -> None:
        source = "/**\n * Read from NEXT_PUBLIC_REPOWISE_API_KEY on the server.\n */\n"
        assert self._kinds(source, "web/client.ts") == set()

    def test_code_reading_a_public_env_secret_still_fires(self) -> None:
        source = 'const k = process.env.NEXT_PUBLIC_API_KEY; // "NEXT_PUBLIC" is public\n'
        assert self._kinds(source, "web/client.ts") == {"public_env_secret"}

    def test_keyword_secret_after_a_comment_on_the_same_line_is_found_in_code(self) -> None:
        source = 'password = "Tr0ub4dor&3x"  # password = "example"\n'
        assert self._kinds(source) == {"hardcoded_password"}

    def test_vendor_key_in_a_comment_still_fires(self) -> None:
        kinds = {f["kind"] for f in scan_source("src/app.py", "# AKIAQZXNRTVYWMPKLBHG\n")}  # pragma: allowlist secret
        assert kinds == {"aws_access_key"}


class TestNoAlarmOnCodeThatDoesNotShip:
    """Type annotations, release scripts, bundles and marked fixtures raise nothing high."""

    KEY: ClassVar[str] = "AKIA" + "QZXNRTVYWMPKLBHG"

    @staticmethod
    def _found(path: str, source: str) -> list[tuple[str, str]]:
        return [(f["kind"], f["severity"]) for f in scan_source(path, source)]

    @pytest.mark.parametrize("annotation", ["string", "TrustedHTML", "string | TrustedHTML"])
    def test_inner_html_type_annotation_is_not_a_sink(self, annotation: str) -> None:
        source = f"interface Props {{\n  dangerouslySetInnerHTML: {{ __html: {annotation} }};\n}}\n"
        assert self._found("src/props.ts", source) == []

    @pytest.mark.parametrize(
        "source",
        [
            "interface P { __html: string }\n",
            "interface P {\n  __html: string;\n}\n",
            "type P = { __html: string | TrustedHTML };\n",
            "const [h, setH] = useState<{ __html: string }>(init);\n",
            "function f(p: { __html: TrustedHTML }) {}\n",
        ],
    )
    def test_inner_html_in_a_type_position_is_not_a_sink(self, source: str) -> None:
        assert self._found("src/props.tsx", source) == []

    @pytest.mark.parametrize(
        "source",
        [
            "<div dangerouslySetInnerHTML={{__html: string}} />\n",
            "<div dangerouslySetInnerHTML={{ __html: TrustedHTML }} />\n",
            "const props = { __html: string };\n",
            "return {\n  __html: string,\n};\n",
        ],
    )
    def test_inner_html_from_a_value_named_like_a_type_is_still_medium(self, source: str) -> None:
        assert self._found("src/view.tsx", source) == [("unsafe_inner_html", "med")]

    def test_no_written_code_raises_no_symbol_finding(self) -> None:
        sym = SimpleNamespace(name="password", start_line=1)
        source = "declare const password: string;\n"
        for path in ("types/auth.d.ts", "dist/app.min.js"):
            assert scan_source(path, source, [sym]) == []
        kinds = {f["kind"] for f in scan_source("src/auth.ts", source, [sym])}
        assert kinds == {"security_sensitive_symbol"}

    def test_declaration_file_holds_no_sink(self) -> None:
        assert self._found("types/react.d.ts", "type T = { __html: SafeHtml };\n") == []

    def test_a_library_release_in_a_static_resource_holds_no_sink(self) -> None:
        source = 'eval("console.log("+args.join(",")+")")\n'
        resources = "force-app/main/default/staticresources/Libs"
        assert self._found(f"{resources}/arbor-v0.92/src/etc.js", source) == []
        assert self._found(f"{resources}/app/main.js", source) == [("eval_call", "high")]

    def test_inner_html_from_a_value_is_still_medium(self) -> None:
        source = "<div dangerouslySetInnerHTML={{__html: foo}} />\n"
        assert self._found("src/view.tsx", source) == [("unsafe_inner_html", "med")]

    def test_inner_html_from_a_name_starting_with_a_type_word_is_still_medium(self) -> None:
        source = "<div dangerouslySetInnerHTML={{__html: stringValue}} />\n"
        assert self._found("src/view.tsx", source) == [("unsafe_inner_html", "med")]

    def test_a_release_script_sink_is_low(self) -> None:
        source = 'import { execSync } from "child_process";\nexecSync(cmd);\n'
        assert self._found("scripts/release.ts", source) == [("exec_call", "low")]
        assert self._found("src/run.ts", source) == [("exec_call", "high")]

    def test_a_sink_in_a_data_folders_code_is_low_once_the_root_is_known(self, tmp_path) -> None:
        """A data folder is read off disk, so the origin needs the repository root."""
        for i in range(4):
            item = tmp_path / "backend" / "data" / "problems" / f"p{i}"
            item.mkdir(parents=True)
            for n in range(12):
                (item / f"case{n}.json").write_text("{}")
            for name in ("python.py", "Solution.java", "go.go"):
                (item / name).write_text("")
        path = "backend/data/problems/p0/python.py"
        source = "import os\nos.system(cmd)\n"
        assert self._found(path, source) == [("os_system", "high")]
        info = SimpleNamespace(path=path, abs_path=str(tmp_path / path))
        found, _ = scan_source_map(
            [SimpleNamespace(file_info=info, symbols=[])], {path: source.encode()}
        )
        assert [(f["kind"], f["severity"]) for f in found[path]] == [("os_system", "low")]

    def test_a_secret_in_a_script_stays_high(self) -> None:
        source = f'import os\nos.system(cmd)\nAWS = "{self.KEY}"\n'
        assert self._found("scripts/deploy.py", source) == [
            ("os_system", "low"),
            ("aws_access_key", "high"),
        ]

    def test_a_minified_bundle_has_no_call_sink_but_keeps_its_secrets(self) -> None:
        bundle = "var a=1;" * 400 + 'var f=new Function("x",y);'
        assert self._found("static/app.3f2a.js", bundle) == []
        assert self._found("static/app.3f2a.js", bundle + f'var k="{self.KEY}";') == [
            ("aws_access_key", "high")
        ]

    def test_new_function_in_written_source_is_still_high(self) -> None:
        source = 'const f = new Function("x", y);\n'
        assert self._found("src/app.js", source) == [("new_function_call", "high")]

    @pytest.mark.parametrize(
        ("path", "marker"),
        [
            ("cfg.go", "// gitleaks:allow"),
            ("README.md", "#gitleaks:allow"),
            ("cfg.go", "// #nosec G101"),
            ("cfg.py", "# nosec"),
            ("cfg.py", "# trufflehog:ignore"),
            ("cfg.py", "# noqa: E501, S105"),
        ],
    )
    def test_other_scanners_allow_markers_silence_a_secret(self, path: str, marker: str) -> None:
        source = f'key = "{self.KEY}"  {marker}\n'
        assert self._found(path, source) == []

    @pytest.mark.parametrize(
        ("path", "source"),
        [
            ("README.md", "key {key} pragma: allowlist secret\n"),
            ("README.md", "key {key} <!-- nosec -->\n"),
            ("README.md", "key {key} # pragma: allowlist secret\n"),
            ("docs/guide.rst", "key {key} nosec\n"),
            ("README.md", "pragma: allowlist nextline secret\nkey {key}\n"),
        ],
    )
    def test_prose_allow_markers_need_no_comment_opener(self, path: str, source: str) -> None:
        assert self._found(path, source.format(key=self.KEY)) == []

    def test_a_word_containing_a_marker_does_not_silence_prose(self) -> None:
        source = f"key {self.KEY} nosecurity\n"
        assert self._found("README.md", source) == [("aws_access_key", "high")]

    def test_a_bare_marker_outside_a_comment_still_fires_in_code(self) -> None:
        source = f'key = "{self.KEY}"  nosec\n'
        assert self._found("src/settings.py", source) == [("aws_access_key", "high")]

    @pytest.mark.parametrize(
        "source",
        [
            'key = "{key}"  # noqa: E501\n',
            'key = "{key} // gitleaks:allow"\n',
            'key = "{key}"\n',
        ],
    )
    def test_a_secret_without_a_marker_comment_still_fires(self, source: str) -> None:
        source = source.format(key=self.KEY)
        assert self._found("src/settings.py", source) == [("aws_access_key", "high")]

    def test_an_allow_marker_does_not_hide_a_call(self) -> None:
        source = "eval(payload)  # nosec\n"
        assert self._found("src/app.py", source) == [("eval_call", "high")]

    _SIGNING = (
        "android {{\n"
        "    signingConfigs {{\n"
        '        create("release") {{\n'
        '            storeFile = file("{store}")\n'
        '            storePassword = "Kx7#pQ2mZ9"\n'
        '            keyAlias = "release"\n'
        '            keyPassword = "Kx7#pQ2mZ9"\n'
        "        }}\n"
        "    }}\n"
        "}}\n"
    )

    def _gradle(self, root: Path, store: str) -> list[tuple[str, str]]:
        source = self._SIGNING.format(store=store)
        found = scan_source("app/build.gradle.kts", source, repo_root=str(root))
        return [(f["kind"], f["severity"]) for f in found if f["kind"] == "hardcoded_password"]

    def test_a_password_beside_a_committed_keystore_is_low(self, tmp_path: Path) -> None:
        """The keystore ships in the repository, so its password guards nothing."""
        (tmp_path / "tools").mkdir()
        (tmp_path / "tools" / "fallback.jks").write_bytes(b"\xfe\xed")
        (tmp_path / "app").mkdir()
        (tmp_path / "app" / "debug.keystore").write_bytes(b"\xfe\xed")
        low = [("hardcoded_password", "low")] * 2
        assert self._gradle(tmp_path, "$rootDir/tools/fallback.jks") == low
        assert self._gradle(tmp_path, "${rootDir}/tools/fallback.jks") == low
        assert self._gradle(tmp_path, "debug.keystore") == low

    @pytest.mark.parametrize(
        "store",
        [
            "$rootDir/tools/release.jks",  # not in the repository
            "/home/ci/release.jks",  # outside it
            "../../outside.jks",  # escapes the root
            "$keystoreDir/release.jks",  # read at build time
        ],
    )
    def test_a_password_for_a_keystore_kept_elsewhere_stays_high(
        self, tmp_path: Path, store: str
    ) -> None:
        root = tmp_path / "repo"
        (root / "app").mkdir(parents=True)
        (tmp_path / "outside.jks").write_bytes(b"\xfe\xed")
        assert self._gradle(root, store) == [("hardcoded_password", "high")] * 2

    def test_a_committed_keystore_does_not_lower_a_password_in_another_block(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "app").mkdir()
        (tmp_path / "app" / "debug.keystore").write_bytes(b"\xfe\xed")
        source = (
            'debug { storeFile = file("debug.keystore") }\n'
            "release {\n"
            '    storePassword = "Kx7#pQ2mZ9"\n'
            "}\n"
        )
        found = scan_source("app/build.gradle.kts", source, repo_root=str(tmp_path))
        assert [(f["kind"], f["severity"]) for f in found] == [("hardcoded_password", "high")]

    def test_a_one_line_signing_block_ends_on_its_own_line(self, tmp_path: Path) -> None:
        (tmp_path / "app").mkdir()
        (tmp_path / "app" / "d.jks").write_bytes(b"\xfe\xed")
        source = (
            'signingConfigs.create("d") { storeFile = file("d.jks") }\n'
            'val dbPassword = "Zq8!realProdPass"\n'
        )
        found = scan_source("app/build.gradle.kts", source, repo_root=str(tmp_path))
        assert [(f["kind"], f["severity"]) for f in found] == [("hardcoded_password", "high")]

    def test_a_block_closed_and_reopened_on_one_line_ends_the_committed_one(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "app").mkdir()
        (tmp_path / "app" / "d.jks").write_bytes(b"\xfe\xed")
        source = (
            "if (ci) {\n"
            '    storeFile = file("d.jks")\n'
            "} else {\n"
            '    storePassword = "Zq8!realProdPass"\n'
            "}\n"
        )
        found = scan_source("app/build.gradle.kts", source, repo_root=str(tmp_path))
        assert [(f["kind"], f["severity"]) for f in found] == [("hardcoded_password", "high")]

    def test_a_password_on_the_store_file_line_is_low(self, tmp_path: Path) -> None:
        (tmp_path / "app").mkdir()
        (tmp_path / "app" / "d.jks").write_bytes(b"\xfe\xed")
        source = 'create("d") { storeFile = file("d.jks"); storePassword = "Kx7#pQ2mZ9" }\n'
        found = scan_source("app/build.gradle.kts", source, repo_root=str(tmp_path))
        assert [(f["kind"], f["severity"]) for f in found] == [("hardcoded_password", "low")]

    @pytest.mark.parametrize(
        "source",
        [
            # The committed block closes and another opens on the password's line.
            'create("d") {\n    storeFile = file("d.jks")\n} release { storePassword = "Zq8!realProd" }\n',
            # A brace in a comment or a string does not keep the committed block open.
            'create("d") {\n    storeFile = file("d.jks") // {\n    keyAlias = "{"\n}\n'
            'release {\n    storePassword = "Zq8!realProd"\n}\n',
        ],
    )
    def test_a_password_past_the_committed_block_stays_high(
        self, tmp_path: Path, source: str
    ) -> None:
        (tmp_path / "app").mkdir()
        (tmp_path / "app" / "d.jks").write_bytes(b"\xfe\xed")
        found = scan_source("app/build.gradle.kts", source, repo_root=str(tmp_path))
        assert [(f["kind"], f["severity"]) for f in found] == [("hardcoded_password", "high")]

    def test_root_dir_is_the_gradle_root_not_the_repository(self, tmp_path: Path) -> None:
        """A build in a subfolder reads ``$rootDir`` from its own settings file."""
        android = tmp_path / "android"
        (android / "app").mkdir(parents=True)
        (android / "settings.gradle.kts").write_text("")
        (tmp_path / "tools").mkdir()
        (tmp_path / "tools" / "fallback.jks").write_bytes(b"\xfe\xed")
        source = self._SIGNING.format(store="$rootDir/tools/fallback.jks")
        found = scan_source("android/app/build.gradle.kts", source, repo_root=str(tmp_path))
        assert {f["severity"] for f in found} == {"high"}
        (android / "tools").mkdir()
        (android / "tools" / "fallback.jks").write_bytes(b"\xfe\xed")
        found = scan_source("android/app/build.gradle.kts", source, repo_root=str(tmp_path))
        assert {f["severity"] for f in found} == {"low"}

    def test_a_longer_property_name_is_not_project_dir(self, tmp_path: Path) -> None:
        (tmp_path / "app" / "Name").mkdir(parents=True)
        (tmp_path / "app" / "Name" / "d.jks").write_bytes(b"\xfe\xed")
        assert self._gradle(tmp_path, "$projectDirName/d.jks") == [
            ("hardcoded_password", "high")
        ] * 2

    def test_a_gitignored_keystore_on_disk_is_not_committed(self, tmp_path: Path) -> None:
        """A developer's own release key sits on disk but git leaves it out."""
        (tmp_path / ".gitignore").write_text("*.jks\n")
        (tmp_path / "tools").mkdir()
        (tmp_path / "tools" / "fallback.jks").write_bytes(b"\xfe\xed")
        (tmp_path / "app").mkdir()
        found = self._gradle(tmp_path, "$rootDir/tools/fallback.jks")
        assert found == [("hardcoded_password", "high")] * 2

    def test_a_password_in_a_sample_is_low_and_a_vendor_key_there_med(self) -> None:
        """A sample's ``password = ...`` shows the reader how to log in; a provider-shaped
        key there is listed below the default gate."""
        source = f'password = "Kx7#pQ2mZ9"\naws = "{self.KEY}"\n'
        for path in ("samples/demo/app.py", "sample/38-webhooks/src/app.py"):
            assert self._found(path, source) == [
                ("hardcoded_password", "low"),
                ("aws_access_key", "med"),
            ]
        assert self._found("src/app.py", source) == [
            ("hardcoded_password", "high"),
            ("aws_access_key", "high"),
        ]

    def test_a_keyword_secret_in_a_sample_or_docs_page_is_low(self) -> None:
        """A keyword's value is a heuristic match: in a sample or docs it is a demo one."""
        line = 'client_secret = "Hj3nB6cX1vM5kS8dQz8vK2mW"\n'
        assert self._found("samples/demo/app.py", line) == [("hardcoded_secret", "low")]
        assert self._found("docs/guide/setup.py", line) == [("hardcoded_secret", "low")]
        assert self._found("src/app.py", line) == [("hardcoded_secret", "high")]

    @pytest.mark.parametrize(
        "path",
        [
            "web/lib.min.js",
            "web/__generated__/api.ts",
            "seed/rows.CSV",
            "dump/export.ndjson",
            "notes.txt",
            "app/run.log",
            "secrets.baseline",
        ],
    )
    def test_a_keyword_secret_in_vendored_generated_or_data_text_is_low(self, path: str) -> None:
        """Someone else's text or a data record: a keyword's value there is not this repo's secret."""
        line = f'api_key = "Hj3nB6cX1vM5kS8dQz8vK2mW", aws = "{self.KEY}"\n'
        assert self._found(path, line) == [("hardcoded_secret", "low"), ("aws_access_key", "high")]

    def test_a_git_remote_password_in_vendored_code_is_low_but_not_in_a_data_file(self) -> None:
        line = 'REMOTE = "https://deploy:Xk9!mQ2vLp7z@github.com/acme/app.git"\n'
        assert self._found("web/lib.min.js", line) == [("git_url_credentials", "low")]
        assert self._found("seed/remotes.txt", line) == [("git_url_credentials", "high")]

    def test_a_data_folder_lowers_a_keyword_secret_but_not_a_pem_key(self) -> None:
        assert _is_low_for_path("hardcoded_secret", False, "data", "bank/p1/solution.py")
        assert not _is_low_for_path("private_key_pem", False, "data", "bank/creds.json")
        assert _is_low_for_path("private_key_pem", False, "vendored", "third_party/x/key.py")

    @pytest.mark.parametrize("path", ["deploy/compose.yaml", "web/index.html", "src/app.py", "app/nb.ipynb"])
    def test_a_keyword_secret_in_config_or_markup_keeps_its_severity(self, path: str) -> None:
        line = f'api_key = "Hj3nB6cX1vM5kS8dQz8vK2mW", aws = "{self.KEY}"\n'
        assert self._found(path, line) == [("hardcoded_secret", "high"), ("aws_access_key", "high")]

    def test_a_secret_in_a_root_readme_keeps_its_severity(self) -> None:
        """A project's own README is production docs: a key pasted there is a leak."""
        assert self._found("README.md", f'aws = "{self.KEY}"\n') == [("aws_access_key", "high")]

    def test_a_history_path_is_judged_by_its_origin(self) -> None:
        """Hosted passes gitleaks history paths with no origin: the path's origin decides."""
        assert _is_low_severity_path("convert/testdata/model.json")
        assert _is_low_severity_path("sample/38-webhooks/README.md")
        assert not _is_low_severity_path("model/parsers/glm46.go")

    def test_a_key_file_named_as_a_test_key_is_low(self) -> None:
        assert _is_low_severity_path("smf/agent/test-auth-1.key.pem")
        assert _is_low_severity_path("certs/example.com-key.pem")
        assert not _is_low_severity_path("certs/server.key.pem")
        assert not _is_low_severity_path("deploy/testing.pem")
        assert not _is_low_severity_path("certs/test-api.pem")
        assert not _is_low_severity_path("src/test_helpers_live.go.txt")

    def test_a_password_in_a_test_class_by_content_is_low(self) -> None:
        """An Apex ``@IsTest`` class is test code by origin, whatever its path says."""
        source = '@IsTest\nprivate class LoginFlow {\n    String password = "Kx7#pQ2mZ9";\n}\n'
        assert self._found("force-app/classes/LoginFlow.cls", source) == [
            ("hardcoded_password", "low")
        ]

    def test_a_keyword_secret_in_testdata_is_low_and_a_vendor_key_med(self) -> None:
        source = f'var k = "{self.KEY}"\nvar apiKey = "Hj3nB6cX1vM5kS8dQz8vK2mW"\n'
        assert self._found("pkg/testdata/creds.go", source) == [
            ("aws_access_key", "med"),
            ("hardcoded_secret", "low"),
        ]

    def test_slack_prefix_inside_a_document_id_is_not_a_token(self) -> None:
        url = "https://docs.google.com/document/d/1W7KCxOxP-1Fy5EyF2lbJGE2WuKmu5v0suYqoHas1jRM"
        assert self._found("src/links.py", f'URL = "{url}"\n') == []

    def test_kotlin_nested_block_comment_is_comment_to_its_end(self) -> None:
        source = '/* outer /* inner */ password = "Tr0ub4dor&3x" */\nval x = 1\n'
        assert self._found("src/App.kt", source) == []

    def test_go_raw_string_ends_at_a_backslash(self) -> None:
        source = r"s := `C:\dir\`" + '\nt := `password = "Tr0ub4dor&3x"`\n'
        assert self._found("cmd/paths.go", source) == []

    @pytest.mark.parametrize(
        ("options", "masked"),
        [
            ({}, "a " + " " * 12 + " d */ e"),
            ({"nested_comments": True}, "a " + " " * 17 + " e"),
        ],
    )
    def test_masking_nests_block_comments_only_when_asked(
        self, options: dict[str, bool], masked: str
    ) -> None:
        from repowise.core.analysis.security_scan import mask_comments_and_strings

        assert mask_comments_and_strings("a /* b /* c */ d */ e", **options) == masked

    def test_csharp_interpolated_string_quotes_inside_hole_are_masked(self) -> None:
        from repowise.core.analysis.security.masking import mask_comments_and_strings, mask_dialect

        src = 'var u = $"{b}items/by?ids={string.Join("&ids=", ids)}";\nvar x = 1;\n'
        masked = mask_comments_and_strings(
            src, strings=True, hash_comments=False, **mask_dialect("a.cs")
        )
        assert masked == "var u = $  b               string.Join(       , ids)  ;\nvar x = 1;\n"
        assert (
            mask_comments_and_strings(
                src, strings=False, hash_comments=False, **mask_dialect("a.cs")
            )
            == src
        )

    def test_csharp_interpolated_string_comment_inside_hole_does_not_mask_line(self) -> None:
        from repowise.core.analysis.security.masking import mask_comments_and_strings, mask_dialect

        src = 'var u = $"{b}items/by?ids={string.Join("//x", ids)}";\nvar x = 1;\n'
        masked = mask_comments_and_strings(
            src, strings=True, hash_comments=False, **mask_dialect("a.cs")
        )
        assert masked == "var u = $  b               string.Join(     , ids)  ;\nvar x = 1;\n"

    def test_csharp_interpolated_string_verbatim_and_escaped_braces(self) -> None:
        from repowise.core.analysis.security.masking import mask_comments_and_strings, mask_dialect

        src = 'var u = $@"c:\\dir\\{sub}\""name""";\nvar x = 1;\n'
        masked = mask_comments_and_strings(
            src, strings=True, hash_comments=False, **mask_dialect("a.cs")
        )
        assert masked == "var u = $@         sub          ;\nvar x = 1;\n"

        src_braces = 'var u = $"escaped {{literal}} and {hole}";\n'
        masked_braces = mask_comments_and_strings(
            src_braces, strings=True, hash_comments=False, **mask_dialect("a.cs")
        )
        assert masked_braces == "var u = $                          hole  ;\n"


@pytest.mark.parametrize("prefix", ["$@", "@$"])
@pytest.mark.parametrize("strings", [False, True])
def test_verbatim_interpolation_trailing_backslash_preserves_following_code(prefix, strings):
    from repowise.core.analysis.security.masking import mask_dialect
    from repowise.core.analysis.security_scan import mask_comments_and_strings

    literal = r'"c:\dir\"'
    source = f"var p = {prefix}{literal}; DangerousCall(); // real comment\nNext();\n"
    masked = mask_comments_and_strings(
        source, strings=strings, hash_comments=False, **mask_dialect("a.cs")
    )
    expected_literal = " " * len(literal) if strings else literal
    assert masked == (
        f"var p = {prefix}{expected_literal}; DangerousCall(); "
        + " " * len("// real comment")
        + "\nNext();\n"
    )
    assert len(masked) == len(source)


@pytest.mark.parametrize("strings", [False, True])
def test_csharp_plain_verbatim_string_preserves_following_code(strings: bool) -> None:
    from repowise.core.analysis.security.masking import mask_comments_and_strings, mask_dialect
    from repowise.core.analysis.security.scanner import scan_source

    literal = r'"C:\var\log\""quoted"""'
    source = f"var logDir = @{literal}; DangerousCall(); // comment\nNext();\n"
    masked = mask_comments_and_strings(
        source, strings=strings, hash_comments=False, **mask_dialect("App.cs")
    )
    expected_literal = " " * len(literal) if strings else literal
    assert masked == (
        f"var logDir = @{expected_literal}; DangerousCall(); "
        + " " * len("// comment")
        + "\nNext();\n"
    )
    assert len(masked) == len(source)

    secret_src = 'var logDir = @"C:\\var\\log\\";\nvar apiKey = "real_prod_key_123456";\n'
    findings = scan_source("App.cs", secret_src)
    assert any(f["kind"] == "hardcoded_secret" for f in findings)


def test_objc_nsstring_literal_preserves_backslash_escape() -> None:
    from repowise.core.analysis.security.masking import mask_comments_and_strings, mask_dialect

    source = 'NSString *s = @"hello \\"world\\"";\nint x = 42;\n'
    masked = mask_comments_and_strings(
        source, strings=True, hash_comments=False, **mask_dialect("main.m")
    )
    assert "int x = 42;" in masked
    assert masked == 'NSString *s = @                 ;\nint x = 42;\n'


@pytest.mark.parametrize("raw", ['r#"["\']"#', 'r"C:\\"', 'br##"a "# b"##', 'r#"x"#'])
def test_rust_raw_string_ends_at_its_own_quote(raw: str) -> None:
    from repowise.core.analysis.security.masking import mask_comments_and_strings, mask_dialect

    options = {"hash_comments": False, **mask_dialect("src/lib.rs")}
    opener = raw[: raw.index('"')]
    after = '; code(x.r#type); // a "note"\nlet b = "*/*"; more();'
    code = "; code(x.r#type);" + " " * 12 + "\nlet b =      ; more();"
    masked = mask_comments_and_strings(raw + after, **options)
    assert masked == opener + " " * (len(raw) - len(opener)) + code
    kept = mask_comments_and_strings(raw + after, strings=False, **options)
    assert kept == raw + after.replace('// a "note"', " " * 11)


def test_rust_lifetimes_and_labels_do_not_swallow_subsequent_code() -> None:
    from repowise.core.analysis.security.masking import mask_comments_and_strings, mask_dialect
    from repowise.core.analysis.security.scanner import scan_source

    source = (
        "fn process<'a>(input: &'static str, extra: &'a str) -> char {\n"
        "    'outer: loop {\n"
        "        let quote = '\\'';\n"
        '        let password = "real_secret_value_1234";\n'
        "        return 'x';\n"
        "    }\n"
        "}\n"
    )
    masked = mask_comments_and_strings(
        source, strings=True, hash_comments=False, **mask_dialect("src/lib.rs")
    )
    assert "let password = " in masked
    assert "real_secret_value_1234" not in masked
    assert "return    ;" in masked
    assert len(masked) == len(source)

    findings = scan_source("src/lib.rs", source)
    assert any(f["kind"] == "hardcoded_password" for f in findings)


class TestCompiledLanguageCalls:
    """A compiled language has no eval or JavaScript of its own."""

    @staticmethod
    def _lines(path: str, source: str, kind: str) -> list[int]:
        return [f["line"] for f in scan_source(path, source) if f["kind"] == kind]

    @pytest.mark.parametrize(
        ("path", "source", "expected"),
        [
            # Declarations and definitions, and an expression library's member eval.
            ("src/spline.h", "inline T eval(float t) const { return t; }\n", []),
            ("src/spline.h", "val = coeff.eval(u);\nval = m_coeffs[k]->eval(u);\n", []),
            ("src/bridge.cpp", "Variant Bridge::eval(const String &code, bool g) {\n", []),
            ("src/bridge.h", "    Variant eval(const String &code, bool g = false);\n", []),
            ("src/bridge.h", "static Variant\neval(const String &code);\n", []),
            ("src/calc.go", "func (c *Calc) eval(s string) int {\n", []),
            ("src/calc.go", "func eval(s string) int {\n", []),
            ("src/Calc.cs", "var v = expr?.eval(x);\n", []),
            # A free or namespace-qualified call can be an embedded interpreter.
            ("src/py.cpp", "pybind11::object r = pybind11::eval(src, scope);\n", [1]),
            ("src/py.cpp", "return eval(src);\n", [1]),
            ("src/calc.go", "x := eval(s)\n", [1]),
            ("src/run.cpp", "if (ok && eval(src)) {}\n", [1]),
            ("src/run.cpp", "double y = 2 * eval(x);\nbool b = a > eval(x);\n", [1, 2]),
            ("src/run.cpp", "public:\n    std::vector<int> eval(int n);\n", []),
            ("src/run.cpp", "case 1: eval(x); break;\n", [1]),
            ("src/run.cpp", "Interp::eval(src);\n", [1]),
            ("src/lib.rs", "if eval(x) {\nmatch eval(x) {\nlet f = |v| eval(v);\n", [1, 2, 3]),
            ("src/lib.rs", "Some(v) => eval(v),\n", [1]),
            ("src/lib.rs", "pub fn eval(src: &str) -> i32 {\n", []),
            ("src/calc.go", "go eval(s)\ndefer eval(s)\n", [1, 2]),
            ("src/Run.cs", "var r = await eval(x);\nFoo(arg: eval(x));\n", [1, 2]),
            # ``.inc`` is as often a PHP include, which has an eval.
            ("lib/helpers.inc", "<?php\necho eval($code);\n", [2]),
        ],
    )
    def test_eval_is_a_call_only_when_free_or_namespaced(
        self, path: str, source: str, expected: list[int]
    ) -> None:
        assert self._lines(path, source, "eval_call") == expected

    def test_member_eval_in_javascript_is_still_reported(self) -> None:
        assert self._lines("web/run.js", "val = coeff.eval(u);\n", "eval_call") == [1]

    @pytest.mark.parametrize("path", ["src/Layer.cs", "src/layer.cpp", "src/layer.go"])
    def test_new_function_is_the_projects_own_type(self, path: str) -> None:
        source = "return new Function(coordTransform, scale);\n"
        assert self._lines(path, source, "new_function_call") == []

    @pytest.mark.parametrize(
        ("path", "source", "expected"),
        [
            ("core/crypto.h", "static Error md5(const uint8_t *src, int n, uint8_t r[16]);\n", []),
            ("core/crypto.cpp", "Error CryptoCore::md5(const uint8_t *src, int n) {\n", []),
            ("core/sha1.h", "    constexpr Sha1() = default;\n", []),
            ("core/file.cpp", "CryptoCore::md5(data, size, hash);\n", [1]),
            ("core/file.cpp", "ERR_FAIL_COND_V(CryptoCore::md5(d, n, h) != OK, ERR_BUG);\n", [1]),
            ("src/Hash.cs", "using var h = System.Security.Cryptography.MD5.Create();\n", [1]),
            ("src/Hash.cs", "var h = new SHA1Managed();\n", [1]),
            ("core/file.c", "#include <openssl/md5.h>\nmd5(data, n, out);\n", [2]),
        ],
    )
    def test_a_weak_hash_definition_is_not_a_use(
        self, path: str, source: str, expected: list[int]
    ) -> None:
        assert self._lines(path, source, "weak_hash") == expected


class TestTaggedTemplateSql:
    """A tagged template binds its values; an untagged one sent to a query does not."""

    @staticmethod
    def _kinds(source: str, path: str = "db.ts") -> list[str]:
        return [f["kind"] for f in scan_source(path, source)]

    @pytest.mark.parametrize(
        "source",
        [
            "const rows = await sql`SELECT * FROM users WHERE id = ${id}`;\n",
            "const rows = await db.sql<User[]>`SELECT * FROM users WHERE id = ${id}`;\n",
            "const q = Prisma.sql`SELECT * FROM t WHERE x = ${x}`;\n",
            "await tx.sql`UPDATE t SET a = ${a}`;\n",
            "await tx?.sql `UPDATE t SET a = ${a}`;\n",
            "const r = await prisma.$queryRaw`SELECT * FROM t WHERE id = ${id}`;\n",
            # A call or element-access result as the tag.
            "await this.getSql(tx)`UPDATE t SET a = ${a} WHERE id = ${id}`;\n",
            "const rows = await getSql(tx) `SELECT * FROM t WHERE id = ${id}`;\n",
            "const rows = await this.pool(tx).sql<Row[]>`SELECT * FROM t WHERE id = ${id}`;\n",
            'await tags["sql"]`SELECT * FROM t WHERE id = ${id}`;\n',
            "await this.sql!`SELECT * FROM t WHERE id = ${id}`;\n",
            "await this.getSql(tx)!.sql`SELECT * FROM t WHERE id = ${id}`;\n",
            "await db.sql<Map<string, number>>`SELECT * FROM t WHERE id = ${id}`;\n",
            # The tag's last line, when the call is split across lines.
            ")`UPDATE t SET a = ${a}`;\n",
        ],
    )
    def test_a_tagged_template_is_not_reported(self, source: str) -> None:
        assert self._kinds(source) == []

    @pytest.mark.parametrize(
        "source",
        [
            "db.query(`SELECT * FROM users WHERE id = ${id}`);\n",
            "  return `SELECT * FROM users WHERE id = ${id}`;\n",
            "const q = await `SELECT * FROM t WHERE a = ${a}`;\n",
            "const q = String.raw`SELECT * FROM t WHERE a = ${a}`;\n",
            "prisma.$queryRawUnsafe(`SELECT * FROM t WHERE a = ${a}`);\n",
            # A tagged query earlier on the line does not cover an untagged one.
            "f(sql`SELECT 1 FROM t WHERE a = ${a}`, db.query(`SELECT * FROM t WHERE b = ${b}`));\n",
            # A call or element result next to the template, not its tag.
            "db.query(getSql(tx), `SELECT * FROM t WHERE id = ${id}`);\n",
            "const q = parts[0] + `SELECT * FROM t WHERE id = ${id}`;\n",
            "  return !`SELECT * FROM t WHERE id = ${id}`;\n",
            # A ``)`` closing a condition, not a call.
            "if (ready) `SELECT * FROM t WHERE id = ${id}`.split(';').forEach(run);\n",
            "for (const a of f(b)) `UPDATE t SET a = ${a}`;\n",
            "for await (const id of ids) `SELECT * FROM t WHERE id = ${id}`;\n",
            'if (s.endsWith(")")) `SELECT * FROM t WHERE id = ${id}`.split(";").forEach(run);\n',
            "if (s.includes('(')) `SELECT * FROM t WHERE id = ${id}`.split(';').forEach(run);\n",
            # A ``return`` far enough back that the read window cuts the word.
            "  return" + " " * 300 + "`UPDATE t SET a = ${a}`;\n",
        ],
    )
    def test_an_untagged_template_is_still_reported(self, source: str) -> None:
        assert self._kinds(source) == ["template_literal_sql"]


class TestVariableReferenceValues:
    """A value whose secret-shaped part is a shell or CI variable is no secret."""

    @staticmethod
    def _kinds(source: str, path: str = ".github/workflows/deploy.yml") -> list[str]:
        return [f["kind"] for f in scan_source(path, source)]

    @pytest.mark.parametrize(
        "source",
        [
            'TOKEN="Bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN"\n',
            'token = "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=sts.amazonaws.com"\n',
            'API_KEY="https://api.host.io/v1/$SERVICE_KEY"\n',
            'secret = "prefix-$MY_SECRET"\n',
            'api_key = "$api_token"\n',
            'token = "bearer $gh_token"\n',
            'password = "$DB_USER:$DB_PASSWORD"\n',
        ],
    )
    def test_a_variable_reference_is_not_a_secret(self, source: str) -> None:
        assert self._kinds(source) == []

    @pytest.mark.parametrize(
        ("source", "kind"),
        [
            ('password = "pa$$w0rd!x9"\n', "hardcoded_password"),  # pragma: allowlist secret
            ('secret = "s3cr$tK3y9Lm"\n', "hardcoded_secret"),  # pragma: allowlist secret
            ('api_key = "$ecret1234Ab"\n', "hardcoded_secret"),  # pragma: allowlist secret
            ('api_key = "$ecretPass1"\n', "hardcoded_secret"),  # pragma: allowlist secret
            # A key beside a variable is still a key.
            ('token = "Xk29fjQ81zLp-$SUFFIX"\n', "hardcoded_secret"),  # pragma: allowlist secret
        ],
    )
    def test_a_secret_holding_a_dollar_is_still_reported(self, source: str, kind: str) -> None:
        assert self._kinds(source) == [kind]


class TestPlaceholderProviderKeys:
    """A provider-format value whose random part is written out by hand is no key."""

    @staticmethod
    def _kinds(source: str, path: str = "src/billing.py") -> list[str]:
        return [f["kind"] for f in scan_source(path, source)]

    @pytest.mark.parametrize(
        "body",
        [
            "1234567890abcdef",  # a counting run
            "abcdefghijklmnop",
            "aaaaaaaaaaaaaaaa",  # one character
            "abababababababab",  # too few distinct characters
            "test4eC39HqLyjWD",  # a placeholder word
            "Xk29MOCKfjQ81zLp",
            "thisisnotarealkey",  # lowercase words
        ],
    )
    def test_a_written_out_stripe_key_is_not_reported(self, body: str) -> None:
        key = "sk_" + "live_" + body
        assert self._kinds(f'STRIPE_SECRET = "{key}"\n') == []
        assert self._kinds(f'stripe.api_key = "{key}"\n', "tests/test_billing.py") == []

    def test_a_test_mode_prefix_alone_is_not_a_placeholder(self) -> None:
        key = "sk_" + "test_" + "4eC39HqLyjWDarjtT1zdp7dc"
        assert self._kinds(f'stripe.api_key = "{key}"\n') == ["stripe_key"]

    @pytest.mark.parametrize(
        "key",
        [
            "sk_" + "live_" + "4eC39HqLyjWDarjtT1zdp7dc",
            "rk_" + "live_" + "51HqLyjWDarjtT1zdp7dcXYZabQ9rT",
            "ghp_" + "Kq7mZ2xV9pL4rT8wN3bY6cH1jF5dS0gA2eUo",
            "AKIA" + "QZXNRTVYWMPKLBHG",
        ],
    )
    def test_a_random_key_in_a_test_file_is_med(self, key: str) -> None:
        found = scan_source("tests/test_billing.py", f'KEY = "{key}"\n')
        assert [(f["kind"] != "", f["severity"]) for f in found] == [(True, "med")]
        found = scan_source("src/billing.py", f'KEY = "{key}"\n')
        assert [(f["kind"] != "", f["severity"]) for f in found] == [(True, "high")]


class TestValueNamesSomething:
    """A keyword's value that names a message, a setting or a format is no credential."""

    @staticmethod
    def _found(source: str, path: str = "src/main/java/com/x/C.java") -> list[tuple[str, str]]:
        return [(f["kind"], f["severity"]) for f in scan_source(path, source)]

    @pytest.mark.parametrize(
        "source",
        [
            # The constant's own words, in a message key, an element or a header name.
            'static final String INVALID_PASSWORD = "invalidPasswordMessage";\n',
            'static final String NOTMATCH_PASSWORD = "notMatchPasswordMessage";\n',
            'static final String COULD_NOT_OBTAIN_TOKEN = "couldNotObtainTokenMessage";\n',
            'static final String RESPONSE_TOKEN = "SpnegoResponseToken";\n',
            'String REQUESTED_TOKEN = "RequestedSecurityToken";\n',
            'public const string IsApiKey = "Acme-IsApiKey";\n',
            # A settings path.
            'static final String DB_PASSWORD = "db.password";\n',
            'static final String STORE_PASSWORD = "config.source.keystore.kc-default.password";\n',
            'static final String INCLUDE_IN_ACCESS_TOKEN = "lightweight.claim";\n',
            'String accessKey = "management.endpoint.%s.access".formatted(id);\n',
            # A type, a format id, a URI.
            'static final String TOKEN_TYPE_LOGOUT_TOKEN = "logout+jwt";\n',
            'static final String FORMAT_ID_TOKEN = "http://openid.net/specs/connect-core-1_0.html#IDToken";\n',
            'static final String SUBJECT_TOKEN = "urn:ietf:params:oauth:token-type:access_token";\n',
            'public const string ResetPassword = "Acme.Users.ResetPassword";\n',
            'public const string AuthToken = "Twilio.AuthToken";\n',
            'private const string DisplayToken = "_Display";\n',
            "const DATA_API_KEY = '.data-api';\n",
            "const PANEL_ACCESS_KEY = 'acme-free-panel-access-v1';\n",
            # A value the page fills in, or shows in a secret's place.
            '<script data-client-token="@Model.Script.ClientToken"></script>\n',
            '<div data-antiforgery-token="@tokenSet.RequestToken"></div>\n',
            '<form asp-route-token="@Context.Request.Query["token"]">\n',
            'var accentToken = "var(--accent, #61a8ff)";\n',
            "const REDACTED_LINK_TOKEN = '[link removed]';\n",
            'private const string IdToken = "[GTM_ID]";\n',
            'builder.Password = "(removed)";\n',
            'const string CacheBusterToken = "%CACHE_BUSTER%";\n',
            'String password = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#";\n',
            'private const string PrivateDataToken = "PrivateData";\n',
            'internal const string MAXPSVERSIONTOKEN = "MaxPSVersion";\n',
            'static final String THIRD_PARAM_TOKEN = "&client_secret=";\n',
            'String token = "license-provenance-" + id + ".json";\n',
            'static final String EXPORT_USING_PASSWORD = "SCRIPT TO ? COMPRESSION DEFLATE PASSWORD ?";\n',
            "String ACCESS_KEY_SECRET = \"$t('accessKeySecret')\";\n",
            'set_password = \'ALTER USER %(user)s IDENTIFIED BY "%(password)s"\'\n',
            'const TOKEN = "Acme\\\\QueryPlan\\\\Tokenizer\\\\AccessToken";\n',
            # A message and a slot a tool fills in.
            'String NULL_TOKEN = "PL0073: Unable to parse token request: security token is null";\n',
            'const val PLACEHOLDER_TOKEN = "{weblate_token}"\n',
            # One grammar word is enough after an opener that says what went wrong.
            'BAD_TOKEN = "unknown color variable or text style"\n',
            'BAD_PASSWORD = "missing closing quote in string literal"\n',
            '<replacefilter token="#version#" value="1"/>\n',
            '<replacefilter token="&lt;!-- Insert resources here --&gt;" value="1"/>\n',
        ],
    )
    def test_a_name_is_not_reported(self, source: str) -> None:
        assert self._found(source) == []

    @pytest.mark.parametrize("path", ["src/C.java", "src/app.py", "src/app.js", "src/App.cs"])
    @pytest.mark.parametrize(
        "source",
        [
            'KEY_PASSWORD = "jgroups-password".toCharArray()\n',
            'PASSWORD = "Password1!"\n',
            'DEFAULT_PASSWORD = "correctHorseBattery"\n',
            'STORE_PASSWORD = "mysuperstrongstorepassword"\n',
            'password = "hunter.two.three"\n',
            'password = "my secret horse battery staple pony"\n',
            'API_TOKEN = "KqZmXvPlTrWnBc"\n',
            'API_TOKEN = "correctHorseBattery"\n',
            'WEBHOOK_SECRET = "https://hooks.acme.dev/services/T0Zq8RkT2/mWx9pL4vN7bY3"\n',
            'CLAIM_TOKEN = "Zq8RkT2mWx9pL4v"\n',
            'WEBHOOK_SECRET = "https://hooks.acme.dev/services/7f3a/92e1/4b6d/8c20"\n',
            'PASSWORD = "oak and river cloud amber stone 8Qv2#N4r"\n',
            'PASSWORD = "p9!{salt}!q5"\n',
            'API_TOKEN = "skdcnwauicnpqzmxvbtrhgfd"\n',
            'PASSWORD = "correct horse and battery staple pony"\n',
            'PASSWORD = "unknown horse battery staple river pony"\n',
            'PASSWORD = "unknown horse and battery staple"\n',
            'PASSWORD = "correct horse and missing staple pony"\n',
            'API_TOKEN = "yirvkqzarvwtqkmwncxz+gqtmvrxzypqkdjcxmnpw"\n',
            'WEBHOOK_SECRET = "https://hooks.acme.dev/services/93570482/41862753"\n',
            'PASSWORD = "Juniper\\\\Cobalt\\\\Otter"\n',
            'API_TOKEN = "Kq7m\\\\Zx9v\\\\Lp4r"\n',
            'API_TOKEN = "juniper+cobalt/otter+lantern"\n',
        ],
    )
    def test_a_credential_stays_high(self, source: str, path: str) -> None:
        assert [severity for _kind, severity in self._found(source, path)] == ["high"]

    @pytest.mark.parametrize(
        "source",
        [
            'ADMIN_USER_PASSWORD = "myAdminUserPassword"\n',
            'newPassword = "newPasswordString"\n',
            'USER_PROPERTY_CHANGE_PASSWORD = "forcePassword"\n',
            'API_TOKEN = "productionAccessKey"\n',
            'PM27086_ResetInputPassword = "pm-27086-reset-input-password"\n',
            'ClientHashedPassword = "password_hash_b64"\n',
            'OPTION_PASSWORD = "send-mail-password"\n',
            'SESSIONCONFIGTOKEN = "sessionconfigurationdata"\n',
            'COOKIE_SECRET = "OceanBisonCactusSunset"\n',
            # A vendor's public client key.
            'POSTHOG_API_KEY = "phc_' + "Zq8RkT2mWx9pL4vN7bY3cH1jF5dS0gA2eUo" + '"\n',
        ],
    )
    def test_a_value_that_could_be_either_rates_low(self, source: str) -> None:
        assert [severity for _kind, severity in self._found(source)] == ["low"]


    def test_a_password_read_from_a_command_is_not_one(self) -> None:
        source = """DB_PASSWORD="$(grep -oP 'PASSWORD=["]?\\K' .env)"\n"""
        assert self._found(source, "setup.sh") == []

    @pytest.mark.parametrize(("name", "severity"), [("TEST_FAKE_KEY", "low"), ("SIGNING_KEY", "high")])
    def test_a_pem_key_named_as_a_fake_rates_low(self, name: str, severity: str) -> None:
        body = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj"
        source = f'const {name}: &str = "-----BEGIN PRIVATE ' + f'KEY-----\n{body}\n";\n'
        assert self._found(source, "src/keys.rs") == [("private_key_pem", severity)]

    def test_a_password_in_a_markup_comment_is_an_example(self) -> None:
        user = '<User name="a" password="Tr0ub4dor&amp;3x"/>\n'
        assert self._found(f"<!-- {user}{user}-->\n", "data/users.xml") == []
        assert self._found(f"<!-- demo -->\n{user}", "data/users.xml") == [
            ("hardcoded_password", "high")
        ]

    def test_a_comment_marker_in_a_string_hides_nothing(self) -> None:
        source = 'const a = "<!--";\nconst API_TOKEN = "q2Yv2HX3Qe0kz7grP4x9fVBM";\nconst b = "-->";\n'
        assert self._found(source, "src/App.vue") == [("hardcoded_secret", "high")]

    def test_a_long_letter_run_is_read_in_linear_time(self) -> None:
        # A nested repeat over letters made this take seconds.
        assert self._found(f'API_TOKEN = "AbCd{"a" * 200}!"\n') == [("hardcoded_secret", "high")]


class TestDeclaredType:
    """A type between a name and its value changes nothing about the value."""

    # Built here, so the file holds no literal a push-protection scanner would stop.
    _KEY = "Kq7mZ2xV9pL4" + "rT8wN3bY6cH1jF5d"

    @staticmethod
    def _found(path: str, source: str) -> list[tuple[str, str]]:
        return [(f["kind"], f["severity"]) for f in scan_source(path, source + "\n")]

    @pytest.mark.parametrize(
        ("path", "declaration"),
        [
            ("src/app.py", "API_TOKEN: str"),
            ("src/app.py", "API_TOKEN: Final"),
            ("src/app.py", "API_TOKEN: typing.Final[str]"),
            ("src/app.py", "    api_token: ClassVar[Optional[str]]"),
            ("src/app.py", "    api_token: str | None"),
            ("src/app.py", "    api_token: None | str"),
            ("src/app.ts", "const API_TOKEN: string"),
            ("src/app.ts", "  private apiToken: string | undefined"),
            ("src/app.rs", "const API_TOKEN: &str"),
            ("src/app.rs", "static API_TOKEN: &'static str"),
            ("src/app.go", "var apiToken string"),
            ("src/App.kt", "val apiToken: String?"),
            ("src/App.swift", "static let apiToken: String"),
            ("src/App.scala", "val apiToken: java.lang.String"),
            ("src/App.vb", "Const ApiToken As String"),
            ("src/App.vb", "dim ApiToken as string"),
            ("src/app.pas", "const ApiToken: STRING"),
        ],
    )
    def test_a_typed_secret_is_reported_as_an_untyped_one(self, path: str, declaration: str) -> None:
        assert self._found(path, f'{declaration} = "{self._KEY}"') == [("hardcoded_secret", "high")]
        password = declaration.replace("API_TOKEN", "DB_PASSWORD")
        password = password.replace("api_token", "db_password")
        password = password.replace("apiToken", "dbPassword").replace("ApiToken", "DbPassword")
        assert self._found(path, f'{password} = "{self._KEY}"') == [("hardcoded_password", "high")]

    def test_a_typed_secret_is_masked(self) -> None:
        (finding,) = scan_source("src/app.py", f'API_TOKEN: str = "{self._KEY}"\n')
        _assert_no_raw(finding["snippet"], self._KEY)

    @pytest.mark.parametrize(
        ("path", "source"),
        [
            # What excludes an untyped value excludes a typed one.
            ("src/app.py", 'API_TOKEN: str = "your-key-here"'),
            ("src/app.py", 'API_TOKEN: str = "short"'),
            ("src/app.py", 'API_TOKEN: str = os.environ["API_TOKEN"]'),
            ("src/app.py", 'ATTR_ACCESS_TOKEN: Final = "access_token"'),
            ("src/app.py", 'S3_ACCESS_KEY: Final = "s3AccessKey"'),
            ("src/app.py", 'BAD_TOKEN: str = "The access token has expired, sign in again"'),
            ("src/app.py", '# API_TOKEN: str = "KEY"'),
            ("src/app.ts", "const INVALID_PASSWORD: string = 'invalidPasswordMessage';"),
            ("src/app.ts", 'const apiToken: string = "Bearer ${token}";'),
            ("src/App.kt", 'const val DISCOVERY_TOKEN: String = "discoveryToken"'),
            ("deploy/app.go", 'var apiToken string = "${API_TOKEN}"'),
            # An object entry, a renamed key and a ternary declare no type.
            ("src/app.ts", 'const o = { apiToken: "KEY" };'),
            ("src/app.py", 'o = {"apiToken": "KEY"}'),
            ("src/app.ts", 'const { apiToken: key = "KEY" } = options;'),
            ("src/app.ts", 'ok ? token : (label = "KEY");'),
        ],
    )
    def test_no_secret_is_read_from_a_type(self, path: str, source: str) -> None:
        assert self._found(path, source.replace('"KEY"', f'"{self._KEY}"')) == []

    @pytest.mark.parametrize(
        ("path", "source"),
        [
            ("src/app.py", 'def f(token: str = "", secret="KEY"): pass'),
            ("src/app.py", 'def f(token="", secret="KEY"): pass'),
            ("src/app.ts", 'const token: string = "your-key-here"; const secret = "KEY";'),
        ],
    )
    def test_a_rejected_value_hides_no_later_one(self, path: str, source: str) -> None:
        found = self._found(path, source.replace('"KEY"', f'"{self._KEY}"'))
        assert found == [("hardcoded_secret", "high")]

    def test_a_typed_public_env_secret_is_one_finding(self) -> None:
        source = f'const NEXT_PUBLIC_API_KEY: string = "{self._KEY}";'
        assert self._found("src/app.ts", source) == [("hardcoded_secret", "high")]
        assert self._found("src/app.ts", 'const NEXT_PUBLIC_API_KEY: string = "";') == []

    def test_a_typed_secret_in_a_test_file_is_low(self) -> None:
        source = f'API_TOKEN: str = "{self._KEY}"'
        assert self._found("tests/test_app.py", source) == [("hardcoded_secret", "low")]

    @pytest.mark.parametrize(
        ("unit", "end"),
        [
            ("token: ", ""),
            ("token: str | ", ""),
            ("token:a[a[a|a|&'a ", ""),
            ("token string ", ""),
            ('token="",', ""),
            ('token: str = "short", ', ""),
            ("A", " token="),
            ("A", " token: string = "),
        ],
    )
    def test_a_long_line_is_read_in_linear_time(self, unit: str, end: str) -> None:
        def line(units: int) -> str:
            return unit * units + (f'{end}"{self._KEY}"' if end else "")

        assert_linear_growth(lambda text: self._found("dist/app.js", text), line(2_500), line(10_000))


class TestSqlValue:
    """A constant named for a password often holds the statement that writes one."""

    @staticmethod
    def _found(source: str, path: str = "src/db.rs") -> list[tuple[str, str]]:
        return [(f["kind"], f["severity"]) for f in scan_source(path, source + "\n")]

    @pytest.mark.parametrize(
        "statement",
        [
            "UPDATE users SET password = $1 WHERE id = $2",
            "update users set password = ? where id = ?",
            "SELECT id, password FROM users WHERE id = $1",
            "INSERT INTO users (name, password) VALUES (?, ?)",
            "DELETE FROM password_resets WHERE user_id = $1",
            "WITH u AS (SELECT 1) SELECT password FROM u WHERE id = ?",
        ],
    )
    def test_a_statement_is_no_secret(self, statement: str) -> None:
        assert self._found(f'const UPDATE_USER_PASSWORD: &str = "{statement}";') == []
        assert self._found(f'USER_TOKEN = "{statement}"', "src/db.py") == []

    @pytest.mark.parametrize(
        "value",
        [
            "hunter2-prod-9f8a7",
            "update-Kq7mZ2xV9",
            "Select8 from-Kq7mZ2",
            "delete from-Kq7mZ2xV9",
            "Update-Set-Secret9",
            "select horse from battery 9",
            "call me on 555 0199",
            "UPDATE users SET password = 'hunter2-prod-9f8a7'",
            'UPDATE users SET password = \\"hunter2-prod-9f8a7\\"',
        ],
    )
    def test_a_password_is_still_one(self, value: str) -> None:
        source = f'pub static DB_PASSWORD: &str = "{value}";'
        assert self._found(source) == [("hardcoded_password", "high")]


class TestRustInlineTests:
    """Test code inside a Rust source file is rated as a test file is."""

    _TOKEN = "gh" + "p_" + "Ab3dE5fG7hJ9kL1mN2pQ4rS6tU8vW0xY1zA2"

    @staticmethod
    def _found(source: str, path: str = "src/vault.rs") -> list[tuple[str, str, int]]:
        return [(f["kind"], f["severity"], f["line"]) for f in scan_source(path, source)]

    def _source(self, gate: str) -> str:
        return (
            'const DB_PASSWORD: &str = "hunter2-prod-9f8a7";\n'
            f"{gate}\n"
            "mod samples {\n"
            '    const DB_PASSWORD: &str = "hunter2-prod-9f8a7";\n'
            f'    const LINE: &str = "{self._TOKEN}";\n'
            "}\n"
            f'const LINE: &str = "{self._TOKEN}";\n'
        )

    def test_a_value_in_a_test_module_is_rated_as_in_a_test_file(self) -> None:
        assert self._found(self._source("#[cfg(test)]")) == [
            ("hardcoded_password", "high", 1),
            ("hardcoded_password", "low", 4),
            ("github_token", "med", 5),
            ("github_token", "high", 7),
        ]

    def test_a_test_only_field_is_rated_as_in_a_test_file(self) -> None:
        source = (
            "const RULE: Rule = Rule {\n"
            "    #[cfg(test)]\n"
            f'    samples: &["{self._TOKEN}"],\n'
            f'    live: "{self._TOKEN}",\n'
            "};\n"
        )
        assert self._found(source) == [("github_token", "med", 3), ("github_token", "high", 4)]

    @pytest.mark.parametrize(
        ("gate", "path"),
        [("#[cfg(not(test))]", "src/vault.rs"), ("#[cfg(test)]", "src/vault.py")],
    )
    def test_code_that_ships_keeps_its_severity(self, gate: str, path: str) -> None:
        severities = {severity for _, severity, _ in self._found(self._source(gate), path)}
        assert severities == {"high"}


class TestConstantCommands:
    """A command written out in full is listed low: nothing from outside reaches it."""

    _IMPORT = 'import { execSync } from "child_process";\n'

    def _severities(self, call: str, path: str = "src/run.ts") -> list[str]:
        return [f["severity"] for f in scan_source(path, self._IMPORT + call)]

    @pytest.mark.parametrize(
        "call",
        ["execSync('ps x');\n", 'execSync(\n  "yarn build",\n  { cwd });\n', "execSync(`git status`);\n",
         "execSync(/* routine */ 'git status');\n"],
    )
    def test_a_constant_command_is_low(self, call: str) -> None:
        assert self._severities(call) == ["low"]

    def test_many_comments_before_a_variable_are_read_in_linear_time(self) -> None:
        assert self._severities("execSync(" + "/*a*/" * 200 + "cmd);\n") == ["high"]

    @pytest.mark.parametrize(
        "call",
        ["require('child_process').execSync(cmd);\n", "execSync(cmd);\n", "execSync('ls ' + dir);\n",
         "execSync('ls $DIR');\n", "execSync(`ls ${dir}`);\n"]
    )
    def test_a_built_command_stays_high(self, call: str) -> None:
        assert self._severities(call) == ["high"]


class TestJvmCalls:
    """Java, Kotlin and Scala run source text only through a script engine."""

    @staticmethod
    def _lines(source: str, kind: str, path: str = "src/Run.java") -> list[int]:
        return [f["line"] for f in scan_source(path, source) if f["kind"] == kind]

    def test_script_engine_eval_is_reported_and_its_declarations_are_not(self) -> None:
        source = (
            "import javax.script.*;\n"
            "class Run {\n"
            "  @Override public Object eval(Bindings b) { return engine.eval(code, b); }\n"
            "  Object run() { return eval(bindings); }\n"
            "}\n"
        )
        assert self._lines(source, "eval_call") == [3, 4]
        wrapped = "claim = script.eval(bindings);\nGroovyUtil.eval(code);\n"
        assert self._lines(wrapped, "eval_call") == [1, 2]

    @pytest.mark.parametrize(
        ("path", "line"),
        [("src/C.kt", "fun eval(x: Int) = x\n"), ("src/C.scala", "def eval(x: Int): Int = x\n")],
    )
    def test_a_function_below_an_import_is_a_declaration(self, path: str, line: str) -> None:
        assert self._lines("import javax.script.ScriptEngine\n" + line, "eval_call", path) == []

    @pytest.mark.parametrize("path", ["src/Calc.java", "src/Calc.kt", "src/Calc.scala"])
    def test_another_types_eval_is_not_a_script(self, path: str) -> None:
        source = "Result r = redis.eval(script, keys);\npublic Result eval(int id);\neval(x);\n"
        assert self._lines(source, "eval_call", path) == []

    def test_new_function_is_the_projects_own_type(self) -> None:
        assert self._lines("Function f = new Function();\n", "new_function_call") == []

    def test_a_weak_hash_helper_is_reported_where_it_is_used(self) -> None:
        source = "private static String md5(final String s) {\n  return null;\n}\nvar h = md5(s);\n"
        assert self._lines(source, "weak_hash") == [4]
