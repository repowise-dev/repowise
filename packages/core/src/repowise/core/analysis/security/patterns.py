"""Pattern registry and kind sets for the security scanner."""

from __future__ import annotations

import re

# Bump whenever a change alters what the scanner reports: a new/removed
# pattern, a changed severity, a precision fix to an existing rule. ``update``
# compares this against the value stamped in state.json and, on a mismatch,
# rescans every tracked working-tree file instead of only the changed ones,
# the same way ``HEALTH_ANALYZER_VERSION`` forces a full health re-score
# (#3072). Without this, a scanner fix only ever reaches a file a user
# happens to edit.
#
# 8 (0.63): sample passwords and a committed keystore's password rate low
# (#6244); a dotted key name is not a secret; in tests, docs and samples a
# heuristic secret rates low and a provider key format keeps its severity.
#
# 9 (0.64): a config key name is no hard-coded credential (#4470), and a public
# client Google key and a named test key file rate low (#7183).
#
# 10 (0.64.1): a tagged SQL template, a secret that is a shell or CI variable
# reference and a hand-written provider key are not reported (#7339), and the
# ignore marker covers every line a finding spans plus a next-line form (#7340).
#
# 11 (0.65): a keyword secret whose value is an identifier, a URI or a message is
# not reported or rates low, a JVM ``eval`` counts only where a script engine is
# in reach, and an ``exec_call`` of a constant command or in a build file is low.
# Java and C# gain SQL, command, deserialization and TLS rules read from the
# syntax tree.
#
# 12 (0.66): a file in an example folder below the root is rated as an example's,
# and Rust test code inside a source file as a test's. An SQL statement is no
# hard-coded credential.
SECURITY_SCANNER_VERSION = 12


def security_scanner_changed(state: dict) -> bool:
    """Whether the stored security findings were written by a different scanner.

    *state* is the repo's ``state.json``. Unlike ``health_analyzer_changed``, a
    state file with no stamp **is** a change: the stamp arrived after 0.55.0
    (#3086), so an unstamped store was written by an older scanner. Reading
    absence as current would also keep it unstamped forever, since only the
    rescan this gates writes the stamp. ``init`` stamps every fresh index, so
    a new install never reads as stale.
    """
    return state.get("security_scanner_version") != SECURITY_SCANNER_VERSION


# ---------------------------------------------------------------------------
# Pattern registry: (compiled_pattern, kind_label, severity)
# ---------------------------------------------------------------------------
_CALL_PATTERNS: list[tuple[re.Pattern, str, str]] = [
    (
        re.compile(r"(?<![\w$])(?:[A-Za-z_$][\w$]*\s*\.\s*)*eval\s*\("),
        "eval_call",
        "high",
    ),
    (
        re.compile(r"(?<![\w$])(?:[A-Za-z_$][\w$]*\s*\.\s*)*exec\s*\("),
        "exec_call",
        "high",
    ),
]
_CALL_KINDS = frozenset(kind for _, kind, _ in _CALL_PATTERNS)

# The text type a declaration may put between a name and its ``=``: ``: str``,
# ``: Final[str]``, ``: string | null``, ``: &'static str``, or without a colon in
# Go and VB (``token string``, ``Token As String``). Only a text type: any other
# word there may be a ternary's branch or a renamed key. Repeats are bounded, so
# a long line costs no more than its length.
_TEXT_TYPE = r"(?:[A-Za-z_]\w{0,30}\.){0,3}(?:str|(?i:string))\b"
_DECLARED_TYPE = (
    r"(?:\s*:\s*(?:(?:typing\.)?Final|"
    r"(?:[A-Za-z_][\w.]{0,40}\[){0,2}(?:\w{1,20}\s*\|\s*){0,2}(?:&(?:'\w{1,20}\s+)?)?"
    rf"{_TEXT_TYPE}(?:\s*\|\s*\w{{1,20}}){{0,2}}\]{{0,2}}[?!]?)"
    r"|\s+(?:(?i:as)\s+)?(?i:string))"
)


# How an SQL statement opens, up to the word that no other text has in that place.
_SQL_OPENING = (
    r"\s*\(?\s*(?:SELECT\b.*\bFROM|INSERT\s+INTO|UPDATE\b.*\bSET|DELETE\s+FROM|MERGE\s+INTO"
    r"|REPLACE\s+INTO|WITH\b.*\bSELECT)"
)

_PATTERNS: list[tuple[re.Pattern, str, str]] = [
    *_CALL_PATTERNS,
    # Not ``pickle.loads(pickle.dumps(x))``: a round trip of the program's own
    # object, which is how a copy or a picklability test is written.
    (re.compile(r"pickle\.loads(?!\s*\(\s*pickle\.dumps\s*\()"), "pickle_loads", "high"),
    (re.compile(r"subprocess\..*shell\s*=\s*True"), "subprocess_shell_true", "high"),
    (re.compile(r"os\.system"), "os_system", "high"),
    # Case-insensitive: a credential pinned in source is usually written as a
    # SCREAMING_CASE constant assigned a quoted literal, and the lowercase-only
    # patterns walked straight past that form. Found by scanning a corpus in
    # which a live n8n key sat unreported under exactly that spelling.
    #
    # Case-insensitivity is written as a scoped inline group rather than the
    # ``re.IGNORECASE`` flag on purpose: ``_ANY_PATTERN`` below is built by
    # concatenating these patterns' *source text*, which drops per-pattern
    # flags. A flag here would leave the prefilter case-sensitive and it would
    # reject the line before the pattern ever ran.
    (
        re.compile(rf"(?i:password)(?:{_DECLARED_TYPE})?\s*=\s*['\"]([^'\"]*)"),
        "hardcoded_password",
        "high",
    ),
    (
        re.compile(
            rf"(?i:api_?key|secret|token|access_?key)(?:{_DECLARED_TYPE})?\s*=\s*['\"]([^'\"]*)"
        ),
        "hardcoded_secret",
        "high",
    ),
    # Value-shape patterns for common vendor credential formats (gitleaks'
    # rule set, MIT-licensed, is the reference for these shapes). These fire
    # regardless of the variable name a key is assigned to, so a vendor key
    # bound to an unlisted name (``client_id``) or passed inline is still
    # caught. Each carries a capture group around the credential value itself
    # so the ``SECRET_KINDS`` gate below (length + placeholder check) applies
    # to it the same as the keyword patterns above.
    (re.compile(r"\b((?:AKIA|ASIA)[A-Z2-7]{16})\b"), "aws_access_key", "high"),
    (
        re.compile(r"\b(gh[oprsu]_[0-9A-Za-z]{36}|github_pat_\w{82})\b"),
        "github_token",
        "high",
    ),
    # Slack writes the prefix in lowercase, at a token's start: ``xOxP-`` inside
    # a document id is not one.
    (re.compile(r"(?<![A-Za-z0-9])(xox[baprs]-[0-9a-zA-Z-]{10,72})"), "slack_token", "high"),
    # Bounded by lookarounds, not ``\b``: a key can end in ``-``, and a base64 run
    # (a lockfile ``sha512-`` integrity hash) must not yield one from its middle.
    (
        re.compile(r"(?<![0-9A-Za-z+/_-])(AIza[0-9A-Za-z_-]{35})(?![0-9A-Za-z_-])"),
        "google_api_key",
        "high",
    ),
    # Secret and restricted keys only: a publishable ``pk_`` key is public by design.
    (
        re.compile(r"\b((?:sk|rk)_(?:live|test|prod)_[0-9A-Za-z]{10,99})\b"),
        "stripe_key",
        "high",
    ),
    # GitLab's prefixed tokens: personal (also the routable form, whose payload
    # ends in ``.`` plus a 9-char version and checksum), deploy, runner,
    # pipeline trigger, OAuth app secret, incoming mail, CI job, and the legacy
    # runner registration token. Minimum lengths, since newer forms run longer.
    (
        re.compile(
            r"(?<![\w-])("
            r"glpat-[\w-]{20,300}(?:\.[0-9a-z]{9})?"
            r"|(?:gldt|glrt)-[\w-]{20,300}"
            r"|glptt-[0-9a-f]{40}"
            r"|gloas-[\w-]{64,300}"
            r"|glimt-[\w-]{25,300}"
            r"|glcbt-[0-9A-Za-z]{1,5}_[\w-]{20,300}"
            r"|GR1348941[\w-]{20,300}"
            r")(?![\w-])"
        ),
        "gitlab_token",
        "high",
    ),
    # The 84-char Azure DevOps PAT carries ``AZDO`` at a fixed offset. The legacy
    # 52-char lowercase base32 PAT has no marker and reads like any hash, so it
    # is left to ``hardcoded_secret``, which needs a key-named variable.
    (re.compile(r"\b([0-9A-Za-z]{76}AZDO[0-9A-Za-z]{4})\b"), "azure_devops_pat", "high"),
    # ``https://user:password@host/repo``, only on a git remote: a forge host or a
    # path ending in ``.git``. Database and broker URLs are left alone, since most
    # in source are local dev defaults. A password that opens a variable
    # (``$TOKEN``, ``${VAR}``, ``%VAR%``) or a slot (``<token>``, ``****``) is a
    # template. ``git@host:o/r`` and ``ssh://git@host`` have no ``user:`` part.
    (
        re.compile(
            r"(?i:\b(?:https?|git\+https|ssh)://)[^\s:/?#@'\"`<>]{1,100}:"
            r"(?![$%{<*])([^\s/?#@'\"`<>]{1,200})@"
            r"(?!(?i:localhost|127\.0\.0\.1|(?:[\w-]+\.)*example\.(?:com|org)|[\w.-]*\.local)"
            r"(?![\w.-]))"
            r"(?:(?i:(?:[\w-]+\.)*(?:github\.com|gitlab\.com|bitbucket\.org|dev\.azure\.com"
            r"|visualstudio\.com)|(?:[\w-]+\.)*gitlab(?:\.[\w-]+)+)(?![\w.-])"
            r"|[\w.-]+(?::\d+)?/[^\s'\"`<>?#]*\.git(?![\w-]))"
        ),
        "git_url_credentials",
        "high",
    ),
    (re.compile(r'f[\'"].*SELECT.*\{.*\}'), "fstring_sql", "med"),
    (re.compile(r"\.execute\(\s*[\'\"]\s*SELECT.*\+"), "concat_sql", "med"),
    (re.compile(r"verify\s*=\s*False"), "tls_verify_false", "med"),
    # A weak algorithm put to use, not the word: a call (``md5(``, ``hashlib.sha1(``,
    # ``DigestUtils.md5Hex(``, ``MD5_Init(``), a type or module function
    # (``MD5.Create()``, ``md5.Sum(``, ``Sha1::new()``, ``Digest::SHA1``), ``hashlib.md5``
    # handed over as a digest, or the algorithm named to a hashing call
    # (``createHash("md5")``, ``getInstance("SHA-1")``). A ``sha1`` variable
    # holding a commit id, or the word in a comment, is neither.
    (
        re.compile(
            r"(?<![\w$])(?i:md5|sha1)(?i:_?(?:hex|file|hash|digest|init|update|final))?\s*\("
            r"|(?<![\w$])(?i:md5|sha1)\s*(?:\.|::)\s*"
            r"(?:New|Sum|Create|new|hexdigest|digest|compute)\b"
            r"|\b(?:MD5|SHA1)(?:CryptoServiceProvider|Managed)\b"
            r"|\bDigest::(?:MD5|SHA1)\b"
            r"|\bhashlib\s*\.\s*(?:md5|sha1)\b"
            r"|\b(?:new|createHash|createHmac|getInstance|hash|hash_hmac|hash_file|digest|Create)"
            r"\s*\(\s*['\"](?i:md5|sha-?1)['\"]"
            r"|\bdigestmod\s*=\s*['\"](?i:md5|sha1)['\"]"
        ),
        "weak_hash",
        "low",
    ),
    # -- JS/TS patterns (#1935 Tier 1) -------------------------------------
    # Measured on the same 17-repo, 1109-file corpus as the exec_call/secret
    # fixes in #1947. Three of these five needed tightening before they were
    # shippable; see docs/layers/SECURITY.md and the PR body for the
    # first-cut vs. after-tightening counts per pattern.
    #
    # ``__html: <value>`` is the React ``dangerouslySetInnerHTML`` shape. A
    # pinned string literal there is inert; the interesting case is a value
    # that is an identifier, a member access or a call. The value test has to
    # be stated positively (an identifier/`$`/`(` lead character) rather than
    # as a negative lookahead excluding quotes: after the variable-width
    # `\s*` before it, a negative lookahead is tried at the position *before*
    # the whitespace, where "not a quote" trivially succeeds and a string
    # literal slips through anyway. Severity is ``med``, not ``high``: on the
    # measured corpus every hit was a name reference to a source-pinned
    # constant (a stylesheet string assigned to a module-level name), which
    # this test cannot distinguish from a genuinely dynamic value without
    # dataflow, so the pattern is a places-to-read signal rather than a
    # confirmed sink. A type annotation (``__html: string``) is dropped by
    # ``_is_html_type_annotation``, which needs the syntax around it.
    (
        re.compile(r"__html\s*:\s*(?=[A-Za-z_$(])"),
        "unsafe_inner_html",
        "med",
    ),
    # Analogue of ``fstring_sql`` for a JS/TS template literal. The bare verb
    # `SELECT` or `UPDATE` is an ordinary English word and fires on prose
    # (`` `Order update failed: ${status}` ``) and even on class names
    # (`select-none`), so each verb needs its companion clause —
    # `SELECT`..`FROM`, `UPDATE`..`SET` — before an interpolation counts.
    (
        re.compile(r"`[^`\n]*\b(?:SELECT\b[^`\n]*\bFROM|UPDATE\b[^`\n]*\bSET)\b[^`\n]*\$\{"),
        "template_literal_sql",
        "med",
    ),
    # A secret-shaped name exposed through a `NEXT_PUBLIC_`/`VITE_` prefix
    # ships straight into the client bundle. The prefix needing the most care
    # against legitimate public config: an `..._ANON_...` name (a Supabase
    # anon key, public by design and meant to be paired with RLS) is excluded
    # rather than flagged, since that class made up most of the corpus noise.
    (
        re.compile(
            r"\b(?:NEXT_PUBLIC|VITE)_(?!\w*ANON)[A-Z0-9_]*"
            r"(?:API_?KEY|SECRET|TOKEN|PASSWORD)[A-Z0-9_]*\b"
        ),
        "public_env_secret",
        "high",
    ),
    (re.compile(r"\bnew\s+Function\s*\("), "new_function_call", "high"),
    # Analogue of ``tls_verify_false`` for Node's https/tls agent options.
    (re.compile(r"rejectUnauthorized\s*:\s*false"), "reject_unauthorized_false", "med"),
]

# Combined prefilter: one search per line rejects the (overwhelmingly common)
# clean lines before the per-pattern loop runs. Matches iff some pattern that
# loop runs matches, so findings are unchanged. Call kinds are found by
# ``_call_findings`` instead, and searching for them here cost a third of it.
_ANY_PATTERN = re.compile(
    "|".join(f"(?:{p.pattern})" for p, kind, _ in _PATTERNS if kind not in _CALL_KINDS)
)

# Lowercase words per kind: every match of the kind's pattern holds one of them,
# whatever its case. A plain word lookup is far cheaper than the pattern, and
# most files hold no word at all. A kind left out is always searched.
_KIND_WORDS: dict[str, tuple[str, ...]] = {
    "pickle_loads": ("pickle.loads",),
    "subprocess_shell_true": ("subprocess.",),
    "os_system": ("os.system",),
    "hardcoded_password": ("password",),
    "hardcoded_secret": ("api_key", "apikey", "secret", "token", "access_key", "accesskey"),
    "aws_access_key": ("akia", "asia"),
    "github_token": ("gho_", "ghp_", "ghr_", "ghs_", "ghu_", "github_pat_"),
    "slack_token": ("xox",),
    "google_api_key": ("aiza",),
    "stripe_key": ("k_live_", "k_test_", "k_prod_"),
    "gitlab_token": (
        "glpat-",
        "gldt-",
        "glrt-",
        "glptt-",
        "gloas-",
        "glimt-",
        "glcbt-",
        "gr1348941",
    ),
    "azure_devops_pat": ("azdo",),
    "git_url_credentials": ("://",),
    "fstring_sql": ("select",),
    "concat_sql": (".execute(",),
    "tls_verify_false": ("verify",),
    "weak_hash": ("md5", "sha1", "sha-1"),
    "unsafe_inner_html": ("__html",),
    "template_literal_sql": ("${",),
    "public_env_secret": ("next_public_", "vite_"),
    "new_function_call": ("function",),
    "reject_unauthorized_false": ("rejectunauthorized",),
}

# The letters a case-insensitive pattern takes for an ``i`` or ``s`` although
# ``str.lower`` does not turn them into one.
_ODD_CASE_LETTERS = "\u0130\u0131\u017f"


def matches_any_pattern(source: str) -> bool:
    """Whether ``_ANY_PATTERN`` matches somewhere in *source*."""
    if any(letter in source for letter in _ODD_CASE_LETTERS):
        return _ANY_PATTERN.search(source) is not None
    lowered = source.lower()
    for pattern, kind, _ in _PATTERNS:
        if kind in _CALL_KINDS:
            continue
        words = _KIND_WORDS.get(kind)
        if (words is None or any(word in lowered for word in words)) and pattern.search(source):
            return True
    return False


# Patterns whose calls legitimately span multiple physical lines: the opening
# ``subprocess.<call>(`` lands on one line and ``shell=True`` on another. The
# per-line loop can never see such a call (``.*`` stops at the newline), so it
# gets an extra whole-source pass.
#
# Continuation is restricted to the same physical line or a newline that is
# followed by indentation (``(?:[^\n]|\n(?=[ \t]))``), so a closed
# ``subprocess.run(...)`` cannot jump to a later ``os.popen(..., shell=True)``
# on a column-0 line. The span is also capped (~200 chars) as a second bound.
_SPANNING_PATTERNS: list[tuple[re.Pattern, str, str]] = [
    (
        re.compile(r"subprocess\.[A-Za-z]+\((?:[^\n]|\n(?=[ \t])){0,200}?shell\s*=\s*True"),
        "subprocess_shell_true",
        "high",
    ),
    # A PEM header alone is not a leak: code that assembles PEM text
    # (``"-----BEGIN " + kind + " PRIVATE KEY-----"``) contains the header
    # string without ever holding key material. Requiring a base64-looking
    # body line right after the header is what tells the two apart, and the
    # capture group around that body line is the value the SECRET_KINDS gate
    # below checks (length + placeholder), same as every other secret kind.
    # The break may be an escaped ``\n``: JSON and .env files hold the key on one line.
    (
        re.compile(
            r"(?i:-----BEGIN[ A-Z0-9_-]{0,100}PRIVATE KEY-----)(?:\r?\n|\\n)([A-Za-z0-9+/=]{20,})"
        ),
        "private_key_pem",
        "high",
    ),
]

# Symbol names that are informational security hotspots. Not ``session`` or
# ``token``: a symbol named only that is a database session, a pytest fixture or
# a lexer token far more often than auth code.
_SYMBOL_KEYWORDS = re.compile(r"\b(auth|password|jwt|crypto)\b", re.IGNORECASE)


# Kinds that name a dangerous call. They are matched against source with
# comments and string literals blanked, so a docstring, a comment or a regex
# literal that merely mentions the call does not fire.
_MASKED_KINDS = frozenset(
    {
        "pickle_loads",
        "subprocess_shell_true",
        "os_system",
        "new_function_call",
        "tls_verify_false",
        "reject_unauthorized_false",
    }
)

# JavaScript sinks. Python has no JSX, template literals, ``new Function`` or
# Node TLS options, and no bundler reads a ``.py`` file into a client, so a
# Python file holding one of these is quoting it, most often as a test fixture.
_JS_ONLY_KINDS = frozenset(
    {
        "unsafe_inner_html",
        "template_literal_sql",
        "new_function_call",
        "reject_unauthorized_false",
        "public_env_secret",
    }
)


# Kinds read from the syntax tree in the languages ``sink_specs`` describes
# (Java and C#), where one call spans lines and the argument decides it. SQL,
# commands and TLS share the kind of the same risk in other languages.
SINK_SEVERITIES: dict[str, str] = {
    "concat_sql": "med",
    "exec_call": "high",
    "tls_verify_false": "med",
    "unsafe_deserialization": "med",
}


#: Every kind the registry reports, which ``security.ignore_kinds`` may name.
#: ``security_sensitive_symbol`` is a symbol-name note, never a gate finding.
RULE_KINDS: frozenset[str] = frozenset(
    kind for _, kind, _ in (*_PATTERNS, *_SPANNING_PATTERNS, *_CALL_PATTERNS)
) | frozenset(SINK_SEVERITIES)


# Patterns whose matches are genuine leaked credentials (as opposed to the
# broader "code smell" patterns like os.system/eval). Full-history scans
# default to this subset: a historical commit that *once* called eval() is
# mostly noise, whereas a committed secret is actionable and persists in
# history. This positions history mode as complementary to gitleaks /
# trufflehog rather than a noisy replacement.
SECRET_KINDS: frozenset[str] = frozenset(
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

# Kinds whose ``snippet`` is a symbol *name* rather than the text of the line
# it sits on (see the symbol-name scan below). Serve-time line verification
# must not treat these like pattern snippets: a bare identifier recurs all over
# a file, so relocating on it lands somewhere arbitrary and failing to find it
# does not mean the code is gone.
SYMBOL_NAME_KINDS: frozenset[str] = frozenset({"security_sensitive_symbol"})


_KEYWORD_KINDS: frozenset[str] = frozenset({"hardcoded_password", "hardcoded_secret"})

# Which kind names a value several kinds saw; vendor shapes are the unlisted 2.
# ``token = "https://oauth2:glpat-...@host"`` matches all three tiers at once.
# ``git_url_credentials`` ranks lowest so it only adds findings: a keyword finding
# that kept its kind keeps its baseline fingerprint.
_SECRET_SPECIFICITY: dict[str, int] = {
    "git_url_credentials": 0,
    "hardcoded_password": 1,
    "hardcoded_secret": 1,
}
