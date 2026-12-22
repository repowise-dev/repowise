"""The string members a CommonJS module exports, for the files that ``require`` it.

Older Node services keep their service URLs in one module
(``module.exports = { cartsUrl: util.format("http://carts%s/carts", domain) }``)
and every route file reads them as ``endpoints.cartsUrl``. The members travel
through the orchestrator's mount pass keyed by module path, and a file binding
the module (``var endpoints = require("../endpoints")``) has
``endpoints.cartsUrl`` settled to the member's text. A member that does not
resolve is left out, so the name stays a ``${endpoints.cartsUrl}`` base token.

A member that is one read of the environment (``billingUrl: process.env.BILLING_URL``)
settles to ``${process.env.BILLING_URL}``, so the call is placed by the variable.

Ceilings, stated rather than guessed at. Such a member is refused where its module may give it
another value: the module assigns to ``process.env`` or names it as a parameter (also as a
default, ``f(a = process.env.X) {``), or names ``process['env']``; it names ``exports`` again;
``module.exports = {`` is in a block, after a control header or in an expression; a later entry
sets the key, a parent of it, or may set any key (a spread, a shorthand, a method, a getter, a
computed key, a comment that holds a comma); or another ``module.exports`` module of its folder
(``config/`` for ``config/index.js``) gives the key or a parent of it another value, or holds
such an entry: one file per environment, which a build picks. Not seen, so the member takes the
variable: a module that a build puts in its place from another folder, or from its folder
without the key, a module of its folder that sets its exports in another form
(``export default``, ``exports.k =``, ``module.exports = require(...)``), and a write to the
environment through an alias of ``process.env``, a destructured ``env``, ``||=``, ``??=``,
``&&=``, ``delete``, ``Object.defineProperty`` or ``Reflect.set``. A fallback or a TypeScript
assertion (``as string``, ``!``) around the read gives no member; a template around it is a
string member like any other.
"""

from __future__ import annotations

import json
import posixpath
import re
from typing import TYPE_CHECKING

from ..langs import JS_EXTENSION_RE
from ..strings import (
    ENV_HOLE,
    JS_SYNTAX,
    _block_end,
    _js_rebinding_re,
    match_paren,
    object_members,
    resolve_string,
    string_constants,
)
from .mounts import declare_mount, declared_mount

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from ..base import ScanContext

_KEY = "commonjs-exports:"
# Present when any file of the repo exports members, so a file is only looked up then.
_ANY = "commonjs-exports"
_EXPORTS_RE = re.compile(r"module\.exports\s*=\s*\{")
_EXPORTS_WORD_RE = re.compile(r"(?<![\w$])exports(?![\w$])")
_EXPORTS_NAMED_RE = re.compile(r"""\bmodule\s*[\[,]\s*(['"`])exports\1""")
_PROCESS_ENV_NAMED_RE = re.compile(r"""\bprocess\s*\[\s*(['"`])env\1""")
_HEADER_OPEN_RE = re.compile(r"(?<![\w$.])(?:if|for(?:\s+await)?|while|with)\s*\(")
# The end of the code before a statement that a control header or an expression holds.
_HELD_RE = re.compile(r"(?:\b(?:if|else|do|while|for|with)\b[^;{}]*|=>|[=?:&|,(])$")
# `<module>:<member>` of a member read from the environment, declared with the module's folder.
_ENV_MEMBER_KEY = "commonjs-env:"
# `<folder>:<key>` of each key, and `{` of each parent: the merge of mounts drops a key two
# modules of one folder give two values. `<folder>:<parent>.*` declares the module of an entry
# with no key of its own.
_MEMBER_KEY = "commonjs-member:"


def _module_path(rel_path: str) -> str:
    path = JS_EXTENSION_RE.sub("", rel_path)
    return path.removesuffix("/index") if path.endswith("/index") else path


def _sole_exports(ctx: ScanContext, at: int) -> bool:
    # A member read from the environment has the deployment's value only where nothing else sets it.
    code = ctx._mask(strings=True)
    if code is None or ctx.in_string(at):
        return False
    head = code[:at].rstrip()
    return not (
        _HELD_RE.search(head, head.rfind("\n") + 1)
        or (head.endswith(")") and _ends_header(code, head))
        or _block_end(code, at, len(code)) < len(code)
        or len(_EXPORTS_WORD_RE.findall(code)) > 1
        or _EXPORTS_NAMED_RE.search(ctx._mask() or "")
        or _PROCESS_ENV_NAMED_RE.search(ctx._mask() or "")
        or _js_rebinding_re("process.env").search(code)
    )


def _ends_header(code: str, head: str) -> bool:
    # A header written over several lines holds the statement after it too.
    heads = _HEADER_OPEN_RE.finditer(head)
    return any(match_paren(code, h.end() - 1) == len(head) - 1 for h in heads)


def _settled(mounts: Mapping[str, str], at: str, member: str, text: str, module: str) -> bool:
    # Each module of the folder that sets the member, a parent of it or an entry with no key of
    # its own above it sets it the same way.
    parts = member.split(".")
    for i in range(len(parts)):
        parent = ".".join(parts[:i])
        if i and mounts.get(at + parent) != "{":
            return False
        mark = f"{at}{parent}.*" if i else f"{at}*"
        if declared_mount(mounts, mark) not in ((False, None), (True, module)):
            return False
    return mounts.get(at + member) == f"={text}"


def _entry_mounts(key: str, text: str | None, at: str, module: str) -> dict[str, str]:
    # A text starts with `=`, so no string equals the `{` of a parent.
    if key.endswith("*"):
        return declare_mount(at + key, module)
    return {at + key[:i]: "{" for i, c in enumerate(key) if c == "."} | {at + key: f"={text or ''}"}


def exports_mounts(ctx: ScanContext) -> dict[str, str]:
    """The string members *ctx*'s ``module.exports = {...}`` holds, as mount entries."""
    if "module.exports" not in ctx.content:
        return {}
    content = ctx.content
    m = _EXPORTS_RE.search(content)
    if m is None or ctx.in_comment(m.start()):
        return {}
    constants = string_constants(content, JS_SYNTAX)
    module, folder = _module_path(ctx.rel_path), posixpath.dirname(ctx.rel_path)
    members: dict[str, str] = {}
    out: dict[str, str] = {}
    keep_env = "process.env" in content and _sole_exports(ctx, m.start())
    for key, value in object_members(content, m.end() - 1, JS_SYNTAX, keep_env=keep_env).items():
        env = value is not None and value.startswith(ENV_HOLE)
        text = value if env or value is None else resolve_string(value, JS_SYNTAX, constants)
        out |= _entry_mounts(key, text, f"{_MEMBER_KEY}{folder}:", module)
        if env:
            out |= declare_mount(f"{_ENV_MEMBER_KEY}{module}:{key}", folder)
        if text is not None:
            members[key] = text
    if members:
        out |= {_KEY + module: json.dumps(members, sort_keys=True), _ANY: ""}
    return out


def imported_exports(ctx: ScanContext, imports: Iterable[tuple[str, str, str]]) -> dict[str, str]:
    """``local.member -> text`` for each module *ctx* binds by a relative ``require`` or default import.

    *imports* is ``(local, imported, specifier)`` per binding.
    """
    if _ANY not in ctx.mounts:
        return {}
    out: dict[str, str] = {}
    for local, imported, spec in imports:
        if imported != "default" or not spec.startswith("."):
            continue
        path = posixpath.normpath(posixpath.join(posixpath.dirname(ctx.rel_path), spec))
        module = _module_path(path)
        value = ctx.mounts.get(_KEY + module)
        if value is None:
            continue
        for member, text in json.loads(value).items():
            env, folder = declared_mount(ctx.mounts, f"{_ENV_MEMBER_KEY}{module}:{member}")
            at = f"{_MEMBER_KEY}{folder}:"
            if env and (folder is None or not _settled(ctx.mounts, at, member, text, module)):
                continue
            out[f"{local}.{member}"] = text
    return out


__all__ = ["exports_mounts", "imported_exports"]
