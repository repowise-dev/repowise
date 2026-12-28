"""Call-based findings: eval/exec, child_process exec and TLS verification turned off."""

from __future__ import annotations

import ast
import re
from collections.abc import Callable

from repowise.core.pyparse import parse_python

from .credentials import _snippet
from .masking import source_lines
from .paths import _is_compiled_source, _is_jvm_source
from .patterns import _CALL_PATTERNS

# ``exec`` is not a global in JavaScript; the name belongs to
# ``RegExp.prototype.exec``. The receiver-chain prefix above therefore matches
# ``re.exec(str)``, ``/x/.exec(s)`` and ``pattern.exec(xml)`` — idiomatic parsing
# code, reported at ``high``. Measured on a 17-repo TypeScript corpus, every
# ``exec_call`` hit outside Python was a regex match and none was a process
# spawn, so the kind was pure noise on those languages.
#
# The dangerous call in JavaScript comes from ``child_process``, so only a call
# through a name bound to that module counts: a namespace (``cp.exec(``), a named
# import (``exec(`` after ``import { exec } from "child_process"``) or the
# ``require`` result itself. Only ``exec`` and ``execSync`` run a shell;
# ``execFile`` passes its arguments as argv, like a Python ``subprocess.run``
# without ``shell=True``, which does not fire either. A file's own function named ``exec``, or a regex's
# ``.exec`` next to an unrelated ``spawn`` import, is not a shell. ``eval`` needs
# no such gate: it is a genuine global there.
_CP_MODULE = r"""['"](?:node:)?child_process['"]"""
_JS_NAME = r"[A-Za-z_$][\w$]*"
_CP_NAMESPACE = re.compile(
    rf"import\s+(?:\*\s*as\s+)?({_JS_NAME})\s*(?:,\s*\{{[^}}]*\}}\s*)?from\s*{_CP_MODULE}"
    rf"|(?:const|let|var)\s+({_JS_NAME})\s*=\s*require\(\s*{_CP_MODULE}\s*\)"
)
_CP_NAMED = re.compile(
    rf"import\s*(?:{_JS_NAME}\s*,\s*)?\{{([^}}]*)\}}\s*from\s*{_CP_MODULE}"
    rf"|(?:const|let|var)\s*\{{([^}}]*)\}}\s*=\s*require\(\s*{_CP_MODULE}\s*\)"
)
_CP_REQUIRE_CALL = re.compile(
    rf"require\(\s*{_CP_MODULE}\s*\)\s*\.\s*exec(?:Sync)?\s*\("
)
_EXEC_EXPORT = re.compile(r"exec(?:Sync)?")


# One literal, whole. ``"a" + b`` is not one, nor is a text the shell fills in
# itself (``$USER``, a backtick or ``$(...)`` command).
_CONSTANT_COMMAND = re.compile(
    r"""(?:\s|/\*(?:[^*]|\*(?!/))*\*/)*(?:'(?:[^'\\\n$`]|\\.)*'|"(?:[^"\\\n$`]|\\.)*"|`(?:[^`\\$]|\\.)*`)\s*[,)]""",
    re.S,
)


def _child_process_exec_calls(source: str, masked: str) -> list[tuple[int, int]]:
    """Where each ``child_process`` exec-family call starts and its arguments open, found through the file's own bindings.

    Imports are read from raw source because the module name is a string
    literal, which masking blanks; calls are read from masked source, so a
    comment or string naming one does not count.
    """
    namespaces = {n for m in _CP_NAMESPACE.finditer(source) for n in m.groups() if n}
    functions: set[str] = set()
    for m in _CP_NAMED.finditer(source):
        for item in (m.group(1) or m.group(2)).split(","):
            # ``exec as run`` (import) and ``exec: run`` (destructuring) rename.
            parts = re.split(r"\s+as\s+|\s*:\s*", item.strip().removeprefix("type "))
            if parts[0] and _EXEC_EXPORT.fullmatch(parts[0]):
                functions.add(parts[-1].strip())
    spans = [m.span() for m in _CP_REQUIRE_CALL.finditer(source) if not masked[m.start()].isspace()]
    names = [re.escape(n) for n in namespaces]
    if names:
        receiver = rf"(?<![\w$.])(?:{'|'.join(names)})\s*\.\s*exec(?:Sync)?\s*\("
        spans += [m.span() for m in re.finditer(receiver, masked)]
    if functions:
        bare = rf"(?<![\w$.])(?:{'|'.join(map(re.escape, functions))})\s*\("
        spans += [m.span() for m in re.finditer(bare, masked)]
    return sorted(spans)


# ``verify=False`` turns TLS off only when an HTTP client receives it, so the
# file must import an HTTP client library, and a call through a plain name must
# go through that import or a value built from it (``s = requests.Session()``).
# Any other function is free to name a keyword ``verify``. Ceiling: a project's
# own wrapper that forwards ``verify``, imported from another module, is not seen.
_HTTP_LIBS = frozenset(
    {"requests", "httpx", "aiohttp", "urllib3", "boto3", "botocore", "aiobotocore", "aioboto3"}
)
_HTTP_CALLS = frozenset(
    {
        "get",
        "post",
        "put",
        "patch",
        "delete",
        "head",
        "options",
        "request",
        "send",
        "stream",
        "urlopen",
        "Client",
        "AsyncClient",
        "Session",
        "HTTPTransport",
        "AsyncHTTPTransport",
        "client",
        "resource",
    }
)


def _dotted(node: ast.AST) -> str:
    """``a.b.c`` for a name or attribute chain, else ``""``."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and (base := _dotted(node.value)):
        return f"{base}.{node.attr}"
    return ""


def _root(node: ast.AST) -> ast.AST:
    """The expression a chain of calls and attributes starts from."""
    while isinstance(node, (ast.Call, ast.Attribute, ast.Await)):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node


def _http_bindings(tree: ast.AST) -> set[str]:
    """Names and ``self.x`` targets bound to an HTTP client library or a value built from it."""
    bound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in _HTTP_LIBS:
                    bound.add(alias.asname or alias.name.split(".")[0])
        elif (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and (node.module or "").split(".")[0] in _HTTP_LIBS
        ):
            bound.update(alias.asname or alias.name for alias in node.names)
    if not bound:
        return bound
    # Twice, so a value built from a bound value (``c = s.client()``) is bound too.
    for _ in range(2):
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                pairs = [(t, node.value) for t in node.targets]
            elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
                pairs = [(node.target, node.value)]
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                pairs = [(i.optional_vars, i.context_expr) for i in node.items if i.optional_vars]
            else:
                continue
            for target, value in pairs:
                if _dotted(_root(value)) in bound and (name := _dotted(target)):
                    bound.add(name)
    return bound


def _tls_verify_off_lines(source: str) -> set[int] | None:
    """Lines where ``verify=False`` reaches an HTTP client; None when *source* does not parse."""
    try:
        tree = parse_python(source)
    except SyntaxError:
        return None
    bound = _http_bindings(tree)
    if not bound:
        return set()
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute):
                name, receiver = func.attr, _root(func.value)
                # A plain name must be bound; ``self.x`` and call results are
                # taken on trust once the file uses an HTTP client library.
                reaches = (
                    _dotted(receiver) in bound
                    or _dotted(func.value) in bound
                    or not isinstance(receiver, ast.Name)
                    or receiver.id in ("self", "cls")
                )
            elif isinstance(func, ast.Name):
                name, reaches = func.id, func.id in bound
            else:
                continue
            if name in _HTTP_CALLS and reaches:
                found.update(
                    kw.lineno
                    for kw in node.keywords
                    if kw.arg == "verify"
                    and isinstance(kw.value, ast.Constant)
                    and kw.value.value is False
                )
        elif (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and node.value.value is False
        ):
            # ``session.verify = False``, or a ``verify = False`` setting handed
            # to a client later.
            found.update(
                target.lineno
                for target in node.targets
                if (isinstance(target, ast.Attribute) and target.attr == "verify")
                or (isinstance(target, ast.Name) and target.id == "verify")
            )
    return found


# Only the builtins run a string. ``model.eval()`` (a PyTorch mode switch), a Qt
# dialog's ``exec()`` and any other method named ``eval`` or ``exec`` do not.
_PYTHON_EVAL_OWNERS = frozenset({"builtins", "__builtins__"})


def _python_call_name(func: ast.expr) -> str | None:
    """``eval`` or ``exec`` when *func* calls one that runs code, else None."""
    if isinstance(func, ast.Name):
        return func.id
    if not isinstance(func, ast.Attribute):
        return None
    owner = func.value
    return func.attr if isinstance(owner, ast.Name) and owner.id in _PYTHON_EVAL_OWNERS else None


def _is_python_method_call(masked_source: str, match: re.Match) -> bool:
    """Is a lexical ``eval(`` or ``exec(`` match a method call rather than the builtin?"""
    qualifier = re.sub(r"\s+", "", match.group(0)).rpartition("(")[0][:-4]
    if qualifier and qualifier.rstrip(".") not in _PYTHON_EVAL_OWNERS:
        return True
    # ``Net().eval(``: the pattern's qualifier only spans names, so a call or
    # subscript in front of the dot leaves it empty. An ellipsis (``...``) on
    # the line before is a statement, not a method dot.
    prefix = masked_source[: match.start()].rstrip()
    return not qualifier and prefix.endswith(".") and not prefix.endswith("...")


# Words that put a name in an expression or a statement, never in a declaration.
_EXPRESSION_KEYWORDS = frozenset(
    {
        "and",
        "as",
        "await",
        "case",
        "co_await",
        "co_return",
        "co_yield",
        "defer",
        "delete",
        "do",
        "else",
        "for",
        "go",
        "if",
        "in",
        "is",
        "match",
        "new",
        "not",
        "or",
        "return",
        "sizeof",
        "switch",
        "throw",
        "try",
        "unsafe",
        "when",
        "while",
        "yield",
    }
)
# Where the statement holding the name starts: ``;``, a brace, a label's or a
# case's ``:`` (not ``::``), or the end of a preprocessor line.
_STATEMENT_START = re.compile(r"[;{}]|(?<!:):(?!:)|^[ \t]*#.*$", re.M)
# Only names, ``::``, template brackets and pointer or reference marks: the
# return type and qualifiers of a declaration (``static std::vector<T> *``).
_DECLARATOR_PREFIX = re.compile(r"[A-Za-z_][\w:<>,*&\s]*")
# ``@Override``, ``@objc``, ``@Cacheable(...)`` before a declaration.
_ANNOTATION = re.compile(r"@[A-Za-z_][\w.]*(?:\s*\([^()]*\))?")
_QUALIFIER_TAIL = re.compile(r"(?:[A-Za-z_]\w*\s*::\s*)+$")
_GO_RECEIVER = re.compile(r"\bfunc\s*\([^()]*\)\s*$")
_LOOKBEHIND = 200  # a return type or receiver sits well within this


def _is_native_declaration(before: str) -> bool:
    """Whether a name in compiled-language source is being declared, not called.

    *before* is the masked source up to the name. A declaration's statement
    holds only a return type and qualifiers before the name (``T eval(float t)``,
    ``Variant Bridge::eval(...)``, ``fn eval(``, ``func (c *Calc) eval(``). An
    operator, a call, an assignment or a control keyword there makes it a call
    (``x = eval(s)``, ``if eval(x) {``, ``return eval(x)``, ``ns::eval(src)``).
    """
    tail = before[-_LOOKBEHIND:]
    starts = list(_STATEMENT_START.finditer(tail))
    head = tail[starts[-1].end() :] if starts else tail
    if _GO_RECEIVER.search(head):
        return True
    # A ``Class::`` right before the name qualifies it; what precedes that decides.
    head = _QUALIFIER_TAIL.sub("", _ANNOTATION.sub("", head).rstrip()).strip()
    if not _DECLARATOR_PREFIX.fullmatch(head) or head.count(">") > head.count("<"):
        return False
    return _EXPRESSION_KEYWORDS.isdisjoint(re.findall(r"\w+", head))


def _is_php_method_call(masked_source: str, match: re.Match[str]) -> bool:
    """Whether a PHP ``eval(`` match is a method call, not the language construct.

    PHP's ``eval`` is a construct called bare, ``eval($code)``. After ``->``,
    ``?->`` or ``::`` it is a method, such as Redis ``EVAL`` running a Lua
    script (``$this->redis->eval($script)``, ``Redis::eval(...)``).

    A ``->`` can also be the tail of a decrement: ``$n-->eval($x)`` is
    ``($n--) > eval($x)``, a bare eval. PHP's lexer pairs a run of dashes into
    ``--`` from the left, so the last dash before ``>`` starts an arrow only
    when the run is odd.
    """
    eval_at = masked_source.rfind("eval", match.start(), match.end())
    before = masked_source[:eval_at].rstrip()
    if before.endswith("::"):
        return True
    if not before.endswith("->"):
        return False
    dashes = len(before[:-1]) - len(before[:-1].rstrip("-"))
    return dashes % 2 == 1


# A JVM file that can reach an engine whose ``eval`` runs source text: JSR-223
# (``javax.script``), GraalVM's polyglot ``Context``, BeanShell and Jython.
_JVM_SCRIPT_ENGINE = re.compile(
    r"\bjavax\.script\b|\bScriptEngine\b|\borg\.graalvm\.polyglot\b|\bbsh\.|\borg\.python\.util\b"
)

# A wrapper's own ``eval``, told by its receiver (``script.eval(bindings)``,
# ``GroovyUtil.eval(code)``).
_JVM_SCRIPT_RECEIVER = re.compile(
    r"(?i:script|engine|groovy|interpreter)\w{0,20}\s*(?:\(\s*\)\s*)?\.\s*\Z"
)

# ``fun eval(`` and ``def eval(``: no ``;`` ends the import or statement above.
_JVM_FUNCTION = re.compile(r"\b(?:fun|def)\b[^\n=(]*\Z")


def _runs_jvm_script(before: str, masked_source: str) -> bool:
    """Whether the JVM ``eval`` after *before* is a script engine's, not another type's own."""
    has_engine = _JVM_SCRIPT_ENGINE.search(masked_source) is not None
    if before.rstrip().endswith("."):
        return has_engine or _JVM_SCRIPT_RECEIVER.search(before) is not None
    is_declaration = _JVM_FUNCTION.search(before) or _is_native_declaration(before)
    return has_engine and not is_declaration


def _is_lexical_method_or_declaration(
    file_path: str, kind: str, masked_source: str, match: re.Match[str]
) -> bool:
    """Whether a lexical eval/exec match is a method or a declaration, so runs no code."""
    lowered = file_path.lower()
    if lowered.endswith((".py", ".pyi")):
        return _is_python_method_call(masked_source, match)
    if kind != "eval_call":
        return False
    if lowered.endswith(".php"):
        return _is_php_method_call(masked_source, match)
    if not _is_compiled_source(file_path):
        return False
    # A compiled language has no eval of its own: a member call is an
    # expression library's (``coeff.eval(t)``), a declaration is no call.
    before = masked_source[: masked_source.rfind("eval", match.start(), match.end())]
    if _is_jvm_source(file_path):
        return not _runs_jvm_script(before, masked_source)
    return before.rstrip().endswith((".", "->")) or _is_native_declaration(before)


def _call_findings(file_path: str, source: str, masked: Callable[[], str]) -> list[dict]:
    """Find executable eval/exec calls with AST or bounded lexical fallback.

    *masked* returns the source with comments and strings blanked, built on
    first use and shared with the caller.
    """
    is_python = file_path.lower().endswith((".py", ".pyi"))
    # Masking only blanks characters, so every call found below names ``eval``
    # or ``exec`` in the source, and outside Python ``exec`` counts only through
    # ``child_process``. ``ast`` folds non-ASCII identifiers (NFKC), so such
    # Python files still parse.
    words = ("eval", "exec") if is_python else ("eval", "child_process")
    if not any(word in source for word in words) and (not is_python or source.isascii()):
        return []
    if is_python:
        try:
            tree = parse_python(source)
        except SyntaxError:
            pass
        else:
            lines = source_lines(source)
            findings = []
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                call_name = _python_call_name(node.func)
                if call_name not in {"eval", "exec"}:
                    continue
                findings.append(
                    {
                        "kind": f"{call_name}_call",
                        "severity": "high",
                        # ast also breaks lines on a lone ``\r``, which git does
                        # not; such a line number can outrun the split.
                        "snippet": _snippet(lines[node.lineno - 1])
                        if node.lineno <= len(lines)
                        else "",
                        "line": node.lineno,
                    }
                )
            return findings

    masked_source = masked()
    lines = source_lines(source)
    findings = []

    def add(kind: str, severity: str, offset: int) -> None:
        lineno = source.count("\n", 0, offset) + 1
        snippet = _snippet(lines[lineno - 1]) if lineno <= len(lines) else ""
        findings.append({"kind": kind, "severity": severity, "snippet": snippet, "line": lineno})

    for pattern, kind, severity in _CALL_PATTERNS:
        if kind == "exec_call" and not is_python:
            continue  # handled below, gated on child_process
        for match in pattern.finditer(masked_source):
            if not _is_lexical_method_or_declaration(file_path, kind, masked_source, match):
                add(kind, severity, match.start())

    if not is_python:
        for offset, arguments in _child_process_exec_calls(source, masked_source):
            is_constant = _CONSTANT_COMMAND.match(source, arguments) is not None
            add("exec_call", "low" if is_constant else "high", offset)

    return findings
