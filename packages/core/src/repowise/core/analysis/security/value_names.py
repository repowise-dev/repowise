"""Whether a keyword secret's value is the name of something, not a credential.

``INVALID_PASSWORD = "invalidPasswordMessage"`` is a message key and
``CLAIM_TOKEN_FORMAT = "urn:ietf:params:oauth:token-type:jwt"`` a format id. The
value alone does not settle it (``correctHorseBattery`` is a password), so a
camelCase or joined value counts as a name only beside evidence from the name it
is assigned to: it repeats that name's words, or the name says it holds a claim,
a header or a message.
"""

from __future__ import annotations

import base64
import json
import re

from .patterns import _KEYWORD_KINDS, _SQL_OPENING

_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
_RUN = re.compile(r"[A-Za-z0-9]+")
# Letters and the marks that join the words of a name.
_JOINED_LETTERS = re.compile(r"[A-Za-z]+(?:[-_.:+/][A-Za-z]+)*")
# The same with a short number, so less sure (``pm-27086-reset``, ``hash_b64``).
_JOINED_WORDS = re.compile(r"[A-Za-z]+(?:[-_.:+/](?:[A-Za-z]+\d{0,2}|\d{1,5}))*")
_WORD_MAX = 20  # a longer run of letters is as random as any key

# ``logout+jwt``, ``lightweight.claim``, ``.data-api``, ``acme-panel-access-v1``,
# and the prefix ``report-file-``. Six consonants in a row are a key's letters.
_JOINED_LOWER_WORDS = re.compile(
    r"(?!.*[b-df-hj-np-tv-xz]{6})"
    rf"[._-]?[a-z]{{1,{_WORD_MAX}}}"
    rf"(?:[+/][a-z]{{1,{_WORD_MAX}}}|(?:[-_.:][a-z]{{1,{_WORD_MAX}}})+(?:[-_.:/]v\d{{1,2}}|[-_.:/])?)"
)
# ``_Display``, ``.active``: a suffix a name is built with.
_AFFIX = re.compile(rf"[._-][A-Za-z][a-z]{{1,{_WORD_MAX}}}")
# ``App\\Query\\Token``: a namespaced class, its separator often escaped.
_CLASS_WORDS = rf"(?:[A-Z][a-z]{{1,{_WORD_MAX}}})+"
_CLASS_PATH = re.compile(rf"\\{{0,2}}(?:{_CLASS_WORDS}\\{{1,2}}){{2,}}{_CLASS_WORDS}")
# ``[link removed]``, ``(removed)``, ``[GTM_ID]``: what stands where a value was or will be.
_BRACKETED_TEXT = re.compile(r"[\[(][A-Za-z]+(?:[ _][A-Za-z]+)*[\])]")
# A Razor expression (``@Model.Script.ClientToken``, ``@Url.Action(``), a
# translation lookup (``$t('accessKey')``) or a CSS variable (``var(--accent,
# #61a8ff)``), read when the page is drawn.
_MARKUP_EXPRESSION = re.compile(
    r"@(?:Model|Context|ViewBag|ViewData|TempData|Url|Html|Request|User|T)[.(\[].*"
    r"|@[A-Za-z]+(?:\.[A-Za-z]+){2,}|\$t\(.*|var\(--.*"
)
# ``smallrye.config.source.keystore.kc-default.password``: a settings path of
# three or more parts whose last one names the setting.
_PASSWORD_SETTING_PATH = re.compile(
    r"[a-z][a-z0-9_-]*(?:\.[a-z][a-z0-9_-]*)+\.(?:[a-z0-9]+[_-])*(?:password|passwd|pwd)"
)
# The opening words alone may start a passphrase (``delete from-Kq7m``), so a
# statement also has a clause, a list or a parameter.
_SQL_STATEMENT = re.compile(rf"{_SQL_OPENING}\s.*(?:[=(?*]|\b(?:WHERE|VALUES)\b)", re.IGNORECASE)
_URI = re.compile(r"(?:urn:|[a-z][a-z0-9+.-]*://)[^\s@?]+\Z")

_MEMBER_EXPRESSION = re.compile(r"@[a-z]+(?:[A-Z][a-z]+)*\.[A-Za-z]+")
# The code after a string that ends in the keyword (``'?token=' + token``).
_CODE_AFTER_STRING = re.compile(r"\s*\+\s.*")
# A query parameter's name (``&client_secret=``).
_QUERY_PARAMETER = re.compile(r"[?&][A-Za-z_]+=")
# A leading ``--`` is a CSS custom property or a CLI flag.
_FLAG = re.compile(r"--.*")
# A shell command whose output is the value, even when its quotes cut it short.
_COMMAND_OUTPUT = re.compile(r"\$\(.*")
# The characters a generator draws from (``ABCDEFGHJK...abcdefghijk...23456789``).
_ALPHABET = re.compile(r"(?=.*ABCDEFG)(?=.*abcdefg).{30,}")
_NAME_SHAPES = (
    _MARKUP_EXPRESSION, _CODE_AFTER_STRING, _COMMAND_OUTPUT, _QUERY_PARAMETER, _FLAG,
    _BRACKETED_TEXT, _ALPHABET,
)  # fmt: skip
_PASSWORD_NAME_SHAPES = (*_NAME_SHAPES, _PASSWORD_SETTING_PATH)
_SECRET_NAME_SHAPES = (
    *_NAME_SHAPES, _JOINED_LOWER_WORDS, _AFFIX, _CLASS_PATH, _MEMBER_EXPRESSION,
)  # fmt: skip
# Keys a vendor issues to sit in client code: PostHog's project key, a
# publishable Stripe-style key, a public Mapbox token.
_PUBLIC_CLIENT_KEY = re.compile(r"phc_\w{30,}|pk_(?:live|test)_\w+|pk\.eyJ[\w.-]+")
# A reCAPTCHA key. The site key is in every page that shows the widget; the
# secret key has the same shape, so only a name that says captcha and neither
# secret, private nor server (anywhere in it: ``RECAPTCHASECRET``) makes it a
# site key.
_RECAPTCHA_KEY = re.compile(r"6L[\w-]{38}")
_SERVER_KEY_MARKS = ("secret", "priv", "server")
# A JWT, its payload captured. Supabase's anon key is one Supabase issued
# (``iss``, ``supabase-demo`` locally) whose ``role`` is ``anon``: row-level
# security guards it and it ships in the browser. Its payload is well under
# the cap; a longer one is not decoded.
_JWT = re.compile(r"eyJ[\w-]+\.(eyJ[\w-]{1,2048})\.[\w-]+")
# A Stripe test-mode secret or restricted key reaches test data only, never
# live money or customers.
_STRIPE_TEST_KEY = re.compile(r"[sr]k_test_[0-9A-Za-z]+")

_CREDENTIAL_WORDS = frozenset({"key", "password", "passwd", "pwd", "secret", "token"})
# Words of a name that say its value is an identifier or a text, not a secret.
_ROLE_WORDS = frozenset(
    {
        "attr", "attribute", "claim", "column", "cookie", "err", "error", "field", "format",
        "header", "label", "message", "msg", "option", "param", "parameter", "placeholder", "prop",
        "property", "type",
    }
)  # fmt: skip
# Words a message has and a passphrase of random words does not.
_GRAMMAR_WORDS = frozenset(
    {"a", "an", "and", "be", "by", "for", "from", "in", "is", "must", "not", "of", "or", "the",
     "to", "was", "with"}
)  # fmt: skip
# Words that open a message about what went wrong. Read only as the first word:
# a passphrase may hold one further in.
_DIAGNOSTIC_WORDS = frozenset(
    {"cannot", "expected", "failed", "invalid", "missing", "unable", "undefined", "unexpected",
     "unknown", "unsupported"}
)  # fmt: skip
_MESSAGE_WORDS_MIN = 6
# A word, a number, an error code (``PL00073``) or a format slot: a password's
# mixed segment (``8Qv2#N4r``) is none of them.
_MESSAGE_WORD = re.compile(r"[A-Za-z][A-Za-z_'/-]*|[A-Z]*\d*|%\(\w+\)?s?|[%{]\w*[}]?")


def words_of(name: str) -> list[str]:
    """The lowercase words of a camelCase, snake_case, kebab-case or dotted *name*."""
    return [word.lower() for word in _WORD.findall(name)]


def _is_wordy(run: str) -> bool:
    """Whether an alphanumeric *run* reads as words, a version or a date, not a key.

    ``oauth2`` and ``v1`` do, ``7f3a`` does not.
    """
    if run.isdigit():
        return len(run) <= 6
    run = re.sub(r"\d{1,2}\Z", "", run)
    words = words_of(run)
    return run.isalpha() and (
        len(run) <= 5
        or (all(2 <= len(word) <= _WORD_MAX for word in words)
        and len(run) >= 3 * len(words))
    )


def _is_all_wordy(value: str) -> bool:
    return all(map(_is_wordy, _RUN.findall(value)))


def _repeats(words: list[str], name_words: list[str]) -> bool:
    """Whether *words* hold every one of *name_words* in order.

    A name's word may be spelled as several (``NOTMATCH`` in ``notMatch``).
    """
    at = 0
    for name_word in name_words:
        while at < len(words):
            end, joined = at, ""
            while end < len(words) and len(joined) < len(name_word):
                joined += words[end]
                end += 1
            at += 1
            if joined == name_word:
                at = end
                break
        else:
            return False
    return True


def _is_path_to(value: str, name_words: list[str]) -> bool:
    """Whether a dotted *value* ends in the name it is assigned to.

    ``ResetPassword = "Acme.Users.ResetPassword"``
    """
    *path, last = value.split(".")
    return (
        len(name_words) > 1
        and bool(path)
        and all(part.isalpha() for part in path)
        and words_of(last) == name_words
    )


def _is_message(value: str) -> bool:
    """A text of six or more words, two of them grammar words or format slots.

    A first word that says what went wrong (``unknown``) counts as one of the two.
    One alone (``correct horse and battery staple pony``) may sit in a passphrase.
    """
    written = value.split()
    words = [word.strip(".,;:!?\"'()") for word in written]
    slots = sum(word[0] in "%{?" for word in written)
    return (
        len(words) >= _MESSAGE_WORDS_MIN
        and slots
        + sum(word.lower() in _GRAMMAR_WORDS for word in words)
        + (words[0].lower() in _DIAGNOSTIC_WORDS)
        > 1
        and all(_MESSAGE_WORD.fullmatch(word) for word in words)
    )


def _is_word_uri(value: str) -> bool:
    return _URI.match(value) is not None and _is_all_wordy(value)


def _is_rest_of_name(value: str, name: str) -> bool:
    """Whether *value* is *name* without the keyword it ends in.

    A lexer's or a setting's constant: ``PrivateDataToken = "PrivateData"``.
    """
    stem = re.sub(r"(?i)_?(?:token|secret|key)\Z", "", name).replace("_", "")
    return len(stem) > 5 and value.isalpha() and value.lower() == stem.lower()


def _reads_as_one_word(value: str) -> bool:
    """Whether one long run of lowercase letters is words run together.

    ``sessionconfigurationdata``. Letters drawn at random hold five consonants in
    a row long before this length.
    """
    return value.isalpha() and value.islower() and not re.search(r"[^aeiouy]{5}", value)


def _is_named_after(is_password: bool, value: str, name: str) -> bool:
    """Whether *value* is an identifier by the words of the *name* it is assigned to."""
    words, name_words = words_of(value), words_of(name)
    if not name_words or not _JOINED_LETTERS.fullmatch(value):
        return False
    # A variable (``newPassword = "newPasswordString"``) may hold the value itself.
    is_constant = name == name.upper()
    repeats = len(words) > 1 and _repeats(words, name_words)
    if is_password:
        # ``adminPasswordMessage`` goes on past the keyword; ``myAdminPassword``
        # may be the password (:func:`_may_name_something`).
        goes_on = len(name_words) > 1 and words[-1] not in _CREDENTIAL_WORDS
        return is_constant and goes_on and repeats
    return repeats and (is_constant or not value.isalpha())


def _is_sql_statement(value: str) -> bool:
    """``UPDATE users SET password = $1``: a statement, unless it quotes a value of its own."""
    return _SQL_STATEMENT.match(value) is not None and not re.search(r"[\"']", value)


def names_something(kind: str, value: str, name: str) -> bool:
    """Whether *value*, assigned to *name*, is an identifier, a message or a statement."""
    is_password = kind == "hardcoded_password"
    shapes = _PASSWORD_NAME_SHAPES if is_password else _SECRET_NAME_SHAPES
    return (
        any(shape.fullmatch(value) for shape in shapes)
        or _is_message(value)
        or _is_sql_statement(value)
        or _is_word_uri(value)
        or _is_path_to(value, words_of(name))
        or _is_named_after(is_password, value, name)
        or (not is_password and _is_rest_of_name(value, name))
    )


def _may_name_something(kind: str, value: str, name: str) -> bool:
    """Whether *value* reads as an identifier but could be a weak credential.

    A password that repeats its own name (``DB_ADMIN_PASSWORD =
    "myDbAdminPassword"``), a key made of words that names a credential
    (``API_TOKEN = "productionAccessKey"``), or either under a name that says it
    holds an identifier (``CLAIM_TOKEN``, ``USER_PROPERTY_PASSWORD``).
    """
    words, name_words = words_of(value), words_of(name)
    if kind != "hardcoded_password" and _reads_as_one_word(value):
        return True
    if len(words) < 2 or not _JOINED_WORDS.fullmatch(value) or not _is_all_wordy(value):
        return False
    if not _ROLE_WORDS.isdisjoint(name_words):
        return True
    if kind == "hardcoded_password":
        # ``password_hash_b64`` goes on past the keyword too.
        return "password" in words[:-1] or (len(name_words) > 1 and _repeats(words, name_words))
    return not _CREDENTIAL_WORDS.isdisjoint(words)


_SUPABASE_ISSUERS = frozenset({"supabase", "supabase-demo"})


def _is_supabase_anon_key(value: str) -> bool:
    """Whether *value* is a JWT Supabase issued for the ``anon`` role."""
    match = _JWT.fullmatch(value)
    if match is None:
        return False
    payload = match.group(1)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (ValueError, RecursionError):
        return False
    return (
        isinstance(claims, dict)
        and claims.get("role") == "anon"
        and isinstance(claims.get("iss"), str)
        and claims["iss"] in _SUPABASE_ISSUERS
    )


def is_public_client_value(value: str, name: str = "") -> bool:
    """Whether *value* is a key a vendor issues to ship in client code.

    *name* is what it is assigned to, which tells a reCAPTCHA site key from its
    secret key: only one that says captcha, and not secret, takes it for a site key.
    """
    if _PUBLIC_CLIENT_KEY.fullmatch(value) or _is_supabase_anon_key(value):
        return True
    lowered = name.lower()
    return (
        bool(_RECAPTCHA_KEY.fullmatch(value))
        and "captcha" in lowered
        and not any(mark in lowered for mark in _SERVER_KEY_MARKS)
    )


def secret_severity(kind: str, value: str, name: str, severity: str) -> str:
    """*severity*, or ``low`` for a secret that is listed but no leak to rotate.

    A keyword secret or public env value holding a key a vendor issues for
    client code is listed the way a public Google key is, and a Stripe
    test-mode key opens no live account. A keyword secret's value may also be
    a name.
    """
    if kind == "stripe_key":
        return "low" if _STRIPE_TEST_KEY.fullmatch(value) else severity
    if (kind in _KEYWORD_KINDS or kind == "public_env_secret") and is_public_client_value(
        value, name
    ):
        return "low"
    if kind in _KEYWORD_KINDS and _may_name_something(kind, value, name):
        return "low"
    return severity
