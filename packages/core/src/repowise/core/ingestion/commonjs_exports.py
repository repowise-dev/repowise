"""The owner of the CommonJS export forms. A pattern reads comments and strings as code."""

from __future__ import annotations

import re

_EXPORTS_NAME = r"""["'`]exports["'`]"""
_MODULE_EXPORTS = rf"\bmodule\s*(?:\.\s*exports\b|\[\s*{_EXPORTS_NAME}\s*\])"
_MEMBER = r"(?:\.\s*[A-Za-z_$][\w$]*|\[[^\]\n]*\])"
_ASSIGN = r"\s*=(?![=>])"
_ONTO = r"\b(?:defineProperty|assign)\(\s*"

# CommonJS is a write to ``exports``, never a read: ``ext.exports``,
# ``const prev = module.exports`` or a local ``exports.enabled`` is ordinary
# code, and treating it as CommonJS kept every non-exported declaration in the
# file public. A write assigns ``module.exports`` (or a member of it) or a
# member of bare ``exports``, or ``Object.assign``/``defineProperty`` onto one.
EXPORTS_WRITE_RE = re.compile(
    rf"{_MODULE_EXPORTS}(?:\s*{_MEMBER})*{_ASSIGN}"
    rf"|(?<![.\w$])exports(?:\s*{_MEMBER})+{_ASSIGN}"
    rf"|{_ONTO}(?:{_MODULE_EXPORTS}|exports\b|module\s*,\s*{_EXPORTS_NAME})"
)
# A member ``exports`` of any name counts, since the name may be ``module``.
EXPORTS_RE = re.compile(
    rf"{_MODULE_EXPORTS}|\bmodule\s*,\s*{_EXPORTS_NAME}|(?<![\w$])exports(?![\w$])"
)
# A whole-module ``module.exports = x`` (not an object of names) is the default;
# any member ``exports.name`` / ``module.exports.name``, or ``Object.assign`` /
# ``defineProperty`` onto the object, is a named export.
EXPORTS_DEFAULT_RE = re.compile(
    rf"^[ \t]*{_MODULE_EXPORTS}[ \t]*=(?![=>])(?![ \t]*\{{)", re.MULTILINE
)
EXPORTS_MEMBER_RE = re.compile(
    rf"(?:{_MODULE_EXPORTS}|\bexports)\s*(?:\.\s*[A-Za-z_$]|\[)"
    rf"|{_ONTO}(?:{_MODULE_EXPORTS}|exports\b)"
)
