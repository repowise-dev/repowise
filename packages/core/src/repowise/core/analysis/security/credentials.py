"""Secret value validation, redaction and masked snippets."""

from __future__ import annotations

import re
from collections.abc import Iterable
from itertools import pairwise

from .patterns import _DECLARED_TYPE, _KEYWORD_KINDS, _PATTERNS, SECRET_KINDS
from .value_names import names_something

_CREDENTIAL_EXACT_PLACEHOLDERS: frozenset[str] = frozenset({"password", "changeit"})

_CREDENTIAL_SUBSTRING_PLACEHOLDERS: tuple[str, ...] = (
    "example",
    "changeme",
    "placeholder",
    "dummy",
    "sample",
    "fake",
    "xxx",
    "your_",
    "your-",
    "...",
    "\u2026",  # a typographic ellipsis
    "fixture",
    "redacted",
)


# An angle-bracket slot (``sk-<your key>``) is a template, wherever it sits.
_ANGLE_SLOT = re.compile(r"<[^<>]*>")


def _is_valid_credential_value(val: str) -> bool:
    """True when *val* is at least 8 chars and not a known placeholder."""
    if len(val) < 8:
        return False
    v = val.lower().strip()
    if v.startswith("<") or _ANGLE_SLOT.search(v) or v in _CREDENTIAL_EXACT_PLACEHOLDERS:
        return False
    # No letter or digit (``"{},{},{}"``, ``"**********"``): a format string or
    # a mask, never a credential.
    if not any(c.isalnum() for c in v):
        return False
    return not any(p in v for p in _CREDENTIAL_SUBSTRING_PLACEHOLDERS)


# Names matching keyword patterns that are public manifest attributes or
# non-secret metadata rather than credentials.
_KEYWORD_EXCLUDED_NAMES: frozenset[str] = frozenset(
    {
        "publickeytoken",
    }
)

# A snake_case or kebab-case name (``x-api-key``, ``repowise-security-ignore``)
# is a key's or marker's name, a constant holding its own name, and a template
# placeholder or shell substitution is filled in when it runs; none of them is a
# credential. Letters only: a digit or capital makes it look like a key.
# ``{!Contact.Name}`` is a Salesforce merge field (Visualforce, formulas, flows,
# email templates) and ``{#v.value}`` an Aura unbound expression.
_TEMPLATE_VALUE = re.compile(r"\{\{.*?\}\}|\$\{.*?\}|\$\(.*?\)|\{[!#].*?\}")
_SCHEME_TEMPLATE_VALUE = re.compile(
    r"(?i:(?:bearer|basic|token))\s+(?:\{\{.*?\}\}|\$\{.*?\}|\$\(.*?\))"
)
# A regular expression, not a key: a character range with a quantifier
# (``(_D[0-9]+D_)``), or a pattern anchored at both ends around a group with an
# alternation (``^(-?\\d{1,2}|null)$``). The anchors and the alternation together
# keep a password that merely holds ``\s+``, ``^``, ``$`` or ``(...)`` reportable.
_REGEX_VALUE = re.compile(
    r"\[\^?[^\]]*\w-\w[^\]]*\][+*?{]"
    r"|\A\^.*\([^()]*\|[^()]*\).*\$\Z"
)
# ``$`` joins a namespace to a key in JavaScript names (``SECRETS$ADD_SECRET``).
# Digits may follow the first character (``S3_ACCESS_KEY = "s3_access_key"``).
# A dot joins a setting's name (``FHIR_DB_PASSWORD = "fhir.db.password"``).
_OWN_NAME_VALUE = re.compile(r"[A-Za-z_$-][A-Za-z0-9_$.-]*")
_CONSTANT_NAME = re.compile(r"[A-Z][A-Z0-9_]*")
_KEY_NAME_VALUE = re.compile(r"[a-z]+(?:[_-][a-z]+)+|[a-z_]*_[a-z_]*")
# A dotted lowercase key path of three or more parts, each opening with a letter
# (``glm4.rope.mrope_section``, a model file's metadata key): a name, not a key.
_DOTTED_KEY_NAME_VALUE = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){2,}")
# Uppercase env-var names and sentinels can have short version numbers. Four
# consecutive digits are credential-shaped, so keep those values reportable.
_UPPER_KEY_NAME_VALUE = re.compile(r"[A-Z_][A-Z0-9_]*")
_LONG_DIGIT_RUN = re.compile(r"[0-9]{4,}")
# A password value is a name only as an env-var name for a password setting
# (``FINERACT_RO_SCHEMA_PASSWORD``): ``SECRET_PHRASE`` may be the password itself.
_PASSWORD_NAME_SUFFIX = re.compile(r"_(?:PASSWORD|PASSWD|PWD)\Z")


def _is_key_name_value(kind: str, value: str) -> bool:
    """Whether a keyword-matched *value* is a setting's or variable's name."""
    upper_name = (
        "_" in value and _UPPER_KEY_NAME_VALUE.fullmatch(value) and not _LONG_DIGIT_RUN.search(value)
    )
    if kind == "hardcoded_password":
        return bool(upper_name and _PASSWORD_NAME_SUFFIX.search(value))
    return bool(
        _KEY_NAME_VALUE.fullmatch(value) or _DOTTED_KEY_NAME_VALUE.fullmatch(value) or upper_name
    )


# Lookup/reference paths (``@group:reference:api``, ``secrets/db/password``):
# either a leading ``@`` lookup, a leading ``/`` path, or 3+ slash/colon
# segments with no mid-string ``@`` so embedded ``user:pass@host`` credentials
# and lowercase dotted/colon-joined passwords stay flagged. The ``@`` lookup may
# end in an uppercase environment name (``@env:AC_PASSWORD``, ``@env:AWS_S3_KEY``).
# A digit only closes a word of a name joined by ``_``, as for an uppercase key
# name above, so ``@ops:PASS9WORD`` and ``@ops:ADMIN123`` stay passwords.
_REFERENCE_PATH_VALUE = re.compile(
    r"@[a-z]+(?:[:/.][a-z]+)*[:/.]"
    r"(?:[a-z_]+|_?[A-Z]+|_?[A-Z]+[0-9]{0,3}(?:_[A-Z]+[0-9]{0,3})+)"
    r"|/[a-z]+(?:/[a-z]+)+"
    r"|[a-z]+(?:/[a-z]+){2,}"
    r"|[a-z]+(?::[a-z]+){2,}"
)


# Filled in when it runs: a whole-value shell variable (``"$CI_KEYSTORE_PASSWORD"``,
# uppercase like an environment name, so ``$ecretPass1`` stays a key) or a XAML
# markup extension (``{Binding Text, ElementName=Box}``, ``{StaticResource Key}``).
# A build's marker (``#version#``, ``@version@``, ``%CACHE_BUSTER%``, ``<!-- insert here -->``)
# is what the build replaces.
_FILLED_IN_VALUE = re.compile(
    r"\$[A-Z_][A-Z0-9_]*|\{[A-Za-z][\w.:]*[\s,][^{}]*\}"
    r"|([#@%])[A-Za-z]+(?:[._-][A-Za-z]+)*\1|(?:<|&lt;)!--.*--(?:>|&gt;)"
)

# A shell or CI variable anywhere in a value (``"Bearer $ACTIONS_ID_TOKEN"``,
# ``"$TOKEN_URL&audience=sts"``, ``"$api_token"``). The ``$`` opens a word: a
# ``$`` after a letter or digit sits inside a password (``pa$sw0rd``). The name
# is one case, so ``$ecretPass1`` and ``$ecret123`` stay keys: a lowercase name
# joins its words with ``_`` and only those words may carry digits.
_SHELL_VARIABLE = re.compile(
    r"(?<![A-Za-z0-9$])\$(?:[A-Z_][A-Z0-9_]*|[a-z]+(?:_[a-z0-9]+)*)(?![A-Za-z0-9_])"
)
# A format slot between the words of a name (``management.endpoint.%s.access``,
# ``{api_token}``). Any other mark around it (``p9!{salt}!q5``) is a password's.
_FORMAT_SLOT = re.compile(r"(?<![A-Za-z0-9])(?:%(?:\d\$)?[sd]|\{[a-z]+(?:_[a-z]+)*\})(?![A-Za-z0-9_])")
_NAME_AROUND_SLOT = re.compile(r"[\w\s.:/-]*")
_ALNUM_RUN = re.compile(r"[A-Za-z0-9]+")


def _is_variable_reference(value: str) -> bool:
    """Whether every secret-shaped part of *value* is a variable filled in when it runs.

    What is left around the variables may be words and short runs (a scheme, a
    URL's host and ``v1``, a port), never a run long enough to read as a key.
    """
    rest, found = _SHELL_VARIABLE.subn(" ", value)
    if not found:
        rest, found = _FORMAT_SLOT.subn(" ", value)
        found = found and _NAME_AROUND_SLOT.fullmatch(rest) is not None
    return bool(found) and all(
        len(run) <= 5 or _is_plain_word(run) for run in _ALNUM_RUN.findall(rest)
    )


# The fixed head of a provider key format; the rest is the random part a real
# key has and a placeholder fakes. ``sk_test_`` is Stripe's, so the word
# ``test`` is looked for only after it.
_PROVIDER_PREFIX = re.compile(
    r"\A(?:(?:sk|rk)_(?:live|test|prod)_|github_pat_|gh[oprsu]_|xox[a-z]-|AKIA|ASIA|AIza"
    r"|gl[a-z]{2,4}-(?:[0-9A-Za-z]{1,5}_)?|GR1348941)"
)
_PLACEHOLDER_KEY_WORDS = re.compile(r"(?i:test|mock|invalid|notreal|placeholder)")
_REPEATED_RUN = re.compile(r"(.)\1{5}")
_SEQUENCE_RUN = 6
_LOWER_WORDS = re.compile(r"[a-z_-]{16,}")


def _has_sequence(text: str) -> bool:
    """A run of :data:`_SEQUENCE_RUN` consecutive characters (``123456``, ``abcdef``)."""
    run = 1
    for prev, cur in pairwise(text.lower()):
        run = run + 1 if cur.isalnum() and ord(cur) - ord(prev) == 1 else 1
        if run >= _SEQUENCE_RUN:
            return True
    return False


def _is_placeholder_key(val: str) -> bool:
    """Whether a provider-format *val* is a written-out fake, not an issued key.

    Read on the random part: a placeholder word (``sk_live_test1234...``), one
    character repeated, a counting run (``1234567890``, ``abcdef``), lowercase
    letters only, or too few distinct characters. An issued key is random over
    its alphabet and none of these happens to one by chance at any useful rate.
    """
    body = _PROVIDER_PREFIX.sub("", val)
    if len(body) < 8:
        return False
    return bool(
        _PLACEHOLDER_KEY_WORDS.search(body)
        or _REPEATED_RUN.search(body)
        or _has_sequence(body)
        or _LOWER_WORDS.fullmatch(body)
        or len(set(body)) <= max(3, len(body) // 5)
    )


def _is_own_name_value(value: str, name: str) -> bool:
    """Whether a constant holds its own name or a suffix of it.

    Digits are allowed here: ``S3_ACCESS_KEY = "s3_access_key"`` names itself.
    """
    if not _OWN_NAME_VALUE.fullmatch(value):
        return False
    # ``$`` is kept: ``pass$word`` is not the name ``password``.
    normalized_name = re.sub(r"[_-]", "", name).lower()
    normalized_value = re.sub(r"[_.-]", "", value).lower()
    return bool(normalized_name) and normalized_name.endswith(normalized_value)


_ASSIGNED_NAME = re.compile(
    rf"([A-Za-z_$][A-Za-z0-9_$-]*)(?:{_DECLARED_TYPE})?\s*=\s*['\"]?$"
)
# The search is quadratic in the length of a run of name characters, which a
# minified line can hold thousands of.
_ASSIGNMENT_MAX = 256


def _assignment_name(prefix: str) -> str:
    """Name assigned to the literal immediately following *prefix*."""
    assignment = _ASSIGNED_NAME.search(prefix[-_ASSIGNMENT_MAX:])
    return assignment.group(1) if assignment else ""


def _is_secret_value(kind: str, val: str, name: str = "") -> bool:
    """True when *val*, captured by a *kind* pattern, looks like a real credential."""
    if not _is_valid_credential_value(val):
        return False
    if kind == "git_url_credentials":
        # ``ci:deploykey@``, ``user:pass1234@``: a word, not a token, and
        # ``USER:PERSONAL_ACCESS_TOKEN@`` or ``user:glpat-secret@`` names one. A
        # real token is long and mixed, or short and mixes three of lower,
        # upper, digits and symbols.
        if (
            _is_plain_word(val)
            or _CONSTANT_NAME.fullmatch(val)
            or _KEY_NAME_VALUE.fullmatch(val)
        ):
            return False
        classes = (str.islower, str.isupper, str.isdigit, lambda c: not c.isalnum())
        mixed = sum(any(map(f, val)) for f in classes)
        return mixed >= 3 or (mixed >= 2 and len(val) >= 12)
    if kind not in _KEYWORD_KINDS:
        return not _is_placeholder_key(val)
    if name.lower().rsplit("$", 1)[-1] in _KEYWORD_EXCLUDED_NAMES:
        return False
    value = val.strip()
    # Digits count toward a constant's own name only for secrets: a password
    # such as ``ADMIN_PASSWORD2 = "password2"`` is still reported.
    own_name = _is_own_name_value(value, name) and not (
        kind == "hardcoded_password" and any(c.isdigit() for c in value)
    )
    if _is_key_name_value(kind, value) or own_name:
        return False
    return not (
        _TEMPLATE_VALUE.search(value)
        or _SCHEME_TEMPLATE_VALUE.search(value)
        or _REGEX_VALUE.search(value)
        or _is_plain_word(value)
        or bool(_REFERENCE_PATH_VALUE.fullmatch(value))
        or bool(_FILLED_IN_VALUE.fullmatch(value))
        or _is_variable_reference(value)
        or bool(_PROVIDER_PREFIX.match(value) and _is_placeholder_key(value))
        or _is_sentence(value)
        or names_something(kind, value, name)
    )


def _is_sentence(value: str) -> bool:
    """Three or more plain words, punctuated as prose: a message, not a key.

    ``"Signing configuration password not set."`` The punctuation is what keeps
    a passphrase (``correct horse battery staple``) a key, as does a digit or a
    mixed-case word.
    """
    words = [word.rstrip(".,;:!?") for word in value.split()]
    punctuated = value.endswith((".", "!", "?")) or "," in value
    return punctuated and len(words) >= 3 and all(
        word.isalpha() and (word.islower() or word.istitle() or word.isupper()) for word in words
    )


def _is_plain_word(value: str) -> bool:
    """A dictionary-shaped word: the dummy a client insists on (``api_key="lmstudio"``).

    Bounded, because a long run of letters in mixed or single case is as random
    as any key.
    """
    words = value.split(" ")
    single_case = all(word.islower() or word.isupper() or word.istitle() for word in words)
    return (
        1 <= len(words) <= 4
        and all(word.isalpha() for word in words)
        and single_case
        and len(value) <= 20
    )


#: Characters of a value its redaction keeps, before the marker.
_KEPT = 4


def _redaction(val: str) -> str:
    return (val[:_KEPT] + "****") if len(val) >= _KEPT else "****"


# ``public_env_secret`` has no capture group, so its value is found here. In
# ``SECRET_KINDS`` the empty capture would fail validation and drop the finding.
# After the name: the name's own closing quote or bracket, then an operator
# (``=``, ``:``, ``=>``, ``??``, ``||``) or plain whitespace (a Dockerfile
# ``ENV NAME value``), then the value, quoted or not.
_PUBLIC_VALUE = re.compile(
    rf"""\A['"\]]*(?:{_DECLARED_TYPE}\s*=\s*|\s*[:=>?|]+\s*|\s+)(['"`]?)(?=[^\s;,)])"""
)
# Blank template lines (``VITE_API_TOKEN=``, ``NEXT_PUBLIC_KEY=""``, or with
# trailing comment) in .env or config files carry no secret.
_PUBLIC_EMPTY_ASSIGNMENT = re.compile(
    rf"""\A['"\]]*(?:{_DECLARED_TYPE})?\s*(?:=(?!=)|:=|:|=>)\s*(?:""|'')?\s*(?:[,;])?\s*(?:#.*)?\Z"""
)

_SECRET_PATTERNS = [(p, kind) for p, kind, _ in _PATTERNS if kind in SECRET_KINDS]
_PUBLIC_ENV_PATTERN = next(p for p, kind, _ in _PATTERNS if kind == "public_env_secret")
# A PEM body written on its header's line (escaped ``\n`` breaks, or spaces when
# an environment variable flattened it), up to ``-----END``.
_PEM_INLINE_BODY = re.compile(
    r"(?i:-----BEGIN[ A-Z0-9_-]{0,100}PRIVATE KEY-----)(?:\\[rn])*"
    r"((?:[A-Za-z0-9+/=]|\\[rn]|[ \t])+)"
)
# A header that ends its line: the body follows on the next lines.
_PEM_HEADER_LINE = re.compile(r"(?i:-----BEGIN[ A-Z0-9_-]{0,100}PRIVATE KEY-----)['\"]?\s*\Z")
# A line of key body: one base64 run, however indented.
_PEM_BODY_LINE = re.compile(r"\A\s*[A-Za-z0-9+/=]{16,}\s*\Z")
_SECRET_PREFILTER = re.compile(
    "|".join(
        f"(?:{p.pattern})"
        for p in [*(p for p, _ in _SECRET_PATTERNS), _PUBLIC_ENV_PATTERN, _PEM_INLINE_BODY]
    )
)

_SNIPPET_MAX = 120
_MARKER = "****"


def _string_end(line: str, start: int) -> int:
    """Where the string literal holding *start* closes, else the end of *line*.

    The keyword captures stop at the first quote of either kind, so a value
    holding the other quote would otherwise be masked only up to it.
    """
    quote = line[start - 1] if start > 0 else ""
    i = start
    while i < len(line):
        if line[i] == "\\":
            i += 2
        elif line[i] == quote:
            return i
        else:
            i += 1
    return len(line)


def _value_span(kind: str, match: re.Match, line: str) -> tuple[int, int]:
    """The captured credential's span; a keyword value runs to its closing quote."""
    start, end = match.span(1)
    return (start, _string_end(line, start)) if kind in _KEYWORD_KINDS else (start, end)


def _public_env_value(line: str, name_end: int) -> tuple[int, int] | None:
    """The value assigned to a public env name ending at *name_end*, if any."""
    value = _PUBLIC_VALUE.search(line[name_end:])
    if value is None:
        return None
    start = name_end + value.end()
    if value.group(1):
        end = _string_end(line, start)
        return (start, end) if end > start else None
    stop = next((i for i in range(start, len(line)) if line[i].isspace()), len(line))
    return (start, stop) if stop > start else None


def _is_empty_public_env_assignment(line: str, name_end: int) -> bool:
    """Whether the public env name ending at *name_end* is followed by an empty assignment."""
    return _PUBLIC_EMPTY_ASSIGNMENT.search(line[name_end:]) is not None


def _secret_spans(line: str) -> list[tuple[int, int]]:
    """Every credential value on *line*, including repeats of one elsewhere on it."""
    spans: list[tuple[int, int]] = []
    for pattern, kind in _SECRET_PATTERNS:
        for match in pattern.finditer(line):
            start, end = _value_span(kind, match, line)
            if _is_secret_value(kind, line[start:end]):
                spans.append((start, end))
    for match in _PEM_INLINE_BODY.finditer(line):
        if _is_valid_credential_value(match.group(1)):
            spans.append(match.span(1))
    for match in _PUBLIC_ENV_PATTERN.finditer(line):
        if (span := _public_env_value(line, match.end())) is not None:
            spans.append(span)
    for val in {line[start:end] for start, end in spans}:
        if len(val) < 4:
            continue
        at = line.find(val)
        while at != -1:
            spans.append((at, at + len(val)))
            at = line.find(val, at + 1)
    return spans


def _mask_line(line: str, extra: Iterable[tuple[int, int]] = ()) -> str:
    spans = list(extra)
    if _SECRET_PREFILTER.search(line):
        spans += _secret_spans(line)
    if not spans:
        return line
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    out: list[str] = []
    pos = 0
    for start, end in merged:
        out.append(line[pos:start])
        out.append(_redaction(line[start:end]))
        pos = end
    out.append(line[pos:])
    return "".join(out)


def masked_snippet(line: str, spans: Iterable[tuple[int, int]] = ()) -> str:
    """:func:`_snippet` with the ``(start, end)`` *spans* of *line* masked as secrets too.

    For secret shapes defined outside the registry. A line that reads as PEM
    key body is masked whole, as the scan does for body lines.
    """
    if _PEM_BODY_LINE.search(line):
        return _redaction(line.strip())
    return _snippet(line, spans)


def holds_secret(text: str) -> bool:
    """Whether any line of *text* holds a value :func:`masked_snippet` would mask.

    For text written outside the scan (a model's prose) that must never carry one.
    """
    return any(
        _PEM_BODY_LINE.search(line) or (_SECRET_PREFILTER.search(line) and _secret_spans(line))
        for line in text.splitlines()
    )


#: Kinds whose snippet is a credential's own line. ``public_env_secret`` sits
#: outside ``SECRET_KINDS`` only because its value is found differently.
_CREDENTIAL_KINDS = SECRET_KINDS | {"public_env_secret"}

#: Public names for out-of-tree callers; in-tree code uses the private ones.
CREDENTIAL_KINDS = _CREDENTIAL_KINDS
is_secret_value = _is_secret_value


def shown_snippet(kind: str, snippet: str | None) -> str:
    """What any surface may show of a stored *snippet*: nothing of a secret's.

    A masked value keeps its first characters and the rest of its line, so a
    credential finding, or any snippet with a masked value on it, is shown by
    kind and location only. The stored snippet stays for line checks and
    fingerprints. A line with a literal ``****`` is hidden too: failing closed.
    """
    if not snippet or kind in _CREDENTIAL_KINDS or _MARKER in snippet:
        return ""
    return snippet


def _snippet(line: str, extra: Iterable[tuple[int, int]] = ()) -> str:
    """*line* as stored: every secret on it masked, then stripped and trimmed.

    Masking comes first because a value cut by the trim no longer matches.
    """
    text = _mask_line(line, extra).strip()
    cut = _SNIPPET_MAX
    if len(text) > cut:
        # Never end inside a redaction: kept characters cut off from their
        # marker read as plain text, and a bare ``*`` run defeats line
        # verification. So a redaction the cut crosses is dropped whole.
        marker = text.find(_MARKER, cut - _KEPT + 1, cut + _KEPT - 1 + len(_MARKER))
        if marker != -1:
            cut = max(0, marker - _KEPT)
    return text[:cut]
