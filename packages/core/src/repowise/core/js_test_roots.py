"""Where a JS/TS test runner collects tests from, read from Vitest and Jest config files.

A JavaScript or TypeScript file named like a custom test (``core/stream/charStream.vitest.ts``,
``evals/prompt.eval.ts``) is a test when a governing Vitest or Jest configuration collects it:
Vitest specifies ``test.include``, and Jest specifies ``testMatch`` and ``testRegex``.
The traverser and test selection ask :meth:`JsTestRoots.collects`.

Node's own runner and AVA find tests by file name and need no config, so a ``package.json``
script that runs one stands in for it: ``test.js`` beside ``"test": "node --test"`` is a test.
Ceiling: the files a script names itself (``node --test checks/*.js``) are not read.

Pure: callers hand in config text (or the already-parsed ``package.json`` dictionary),
so ingestion reads each config once during the walk it already makes and passes the
resulting roots into classification.

Each config governs its own directory and any files beneath it, nearest first.
A file that any config above it collects counts as collected, stopping at an unknown config.

Promotion semantics:
Unlike pytest, JVM, and PHPUnit runner configs that demote test-shaped names outside
test trees back to production code, JS/TS test runner configs **promote** files. A
JS/TS source file a governing Vitest or Jest configuration collects becomes a test
even without a conventional test-shaped filename or test directory, once its text
also declares a test case (:func:`~repowise.core.analysis.test_case_text.collected_by_config`):
an ``include`` of ``src/**/*.ts`` must not turn production code into tests.

Promoting a file flips its downstream ingestion and analysis status:
- Health scope: the file is treated as test material rather than production code.
- Dead code: exempt from production dead-code detection.
- Entry-point stamping: prevented from being stamped as a production entry point
  (``entry and not is_test`` in :class:`~repowise.core.ingestion.traverser.FileTraverser`).

Existing ``.test.``/``.spec.`` files remain tests even if a config omits them. Unreadable
or dynamic configs (containing spreads, variables, imports, or function calls) return
``None``, falling back safely to standard filename and directory heuristics.
"""

from __future__ import annotations

import itertools
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from tree_sitter import Node

VITEST_CONFIG_NAMES: tuple[str, ...] = (
    "vitest.config.ts",
    "vitest.config.js",
    "vitest.config.mts",
    "vitest.config.mjs",
    "vitest.config.cts",
    "vitest.config.cjs",
    "vite.config.ts",
    "vite.config.js",
    "vite.config.mts",
    "vite.config.mjs",
    "vite.config.cts",
    "vite.config.cjs",
    "vitest.workspace.ts",
    "vitest.workspace.js",
    "vitest.workspace.mts",
    "vitest.workspace.mjs",
    "vitest.workspace.cts",
    "vitest.workspace.cjs",
    "vitest.workspace.json",
)

JEST_CONFIG_NAMES: tuple[str, ...] = (
    "jest.config.ts",
    "jest.config.js",
    "jest.config.mts",
    "jest.config.mjs",
    "jest.config.cts",
    "jest.config.cjs",
    "jest.config.json",
    "package.json",
)

JS_TEST_CONFIG_NAMES: frozenset[str] = frozenset(VITEST_CONFIG_NAMES + JEST_CONFIG_NAMES)

# What the runners that need no config collect by default, less the names that read as
# tests already (``*.test.js``, ``*_test.js``, a ``test/`` folder).
# https://nodejs.org/api/test.html#running-tests-from-the-command-line
_NODE_TEST_NAMES = "**/{test,test-*,*-test}.{js,cjs,mjs,ts,cts,mts}"
# https://github.com/avajs/ava/blob/main/docs/05-command-line.md
_AVA_TEST_NAMES = "{test,src/test,source/test,**/test-*}.{js,mjs}"

_JS_CONFIG_PRECEDENCE: dict[str, int] = {
    name: rank for rank, name in enumerate(VITEST_CONFIG_NAMES + JEST_CONFIG_NAMES)
}


@dataclass(frozen=True, slots=True)
class _JsCollection:
    patterns: tuple[str, ...] = ()
    regexes: tuple[str, ...] = ()
    root: PurePosixPath = field(default_factory=PurePosixPath)


@dataclass(frozen=True, slots=True)
class JsTestRoots:
    """Test collection patterns for each directory holding a config, or a script that is one."""

    by_dir: Mapping[str, tuple[_JsCollection, ...]] = field(default_factory=dict)
    unreadable: frozenset[str] = frozenset()

    def collects(self, path: str) -> bool | None:
        """Whether a governing Vitest or Jest config collects *path*.

        Returns:
            True: at least one governing config collects *path*.
            False: governing config(s) exist, but none collects *path*.
            None: no config governs *path*, or governing config is unknown.
        """
        if len(path) > _MAX_PATH:
            return None
        p = PurePosixPath(path)
        seen = False
        for parent in p.parents:
            key = "" if str(parent) == "." else str(parent)
            if (collections := self.by_dir.get(key)) is not None:
                seen = True
                if any(_project_collects(p, parent, rules) for rules in collections):
                    return True
            if key in self.unreadable:
                break
        return False if seen else None


def _project_collects(path: PurePosixPath, parent: PurePosixPath, rules: _JsCollection) -> bool:
    root = parent / rules.root
    return path.is_relative_to(root) and _js_collected(path, path.relative_to(root), rules)


def _expand_braces(pattern: str) -> list[str] | None:
    """Expand simple brace lists like ``{ts,tsx}``; ``None`` past :data:`_MAX_GLOBS`."""
    if len(pattern) > _MAX_PATTERN:
        return None
    done: list[str] = []
    todo = [pattern]
    while todo:
        glob = todo.pop()
        match = _BRACES.search(glob)
        if match is None:
            done.append(glob)
        else:
            start, end = glob[: match.start()], glob[match.end() :]
            todo += [f"{start}{part}{end}" for part in reversed(match[1].split(","))]
        if len(done) + len(todo) > _MAX_GLOBS:
            return None
    return done


def _js_collected(path: PurePosixPath, rel: PurePosixPath, rules: _JsCollection) -> bool:
    # Jest matches ``testRegex`` against the absolute path, so a folder at the
    # repository root still has a slash before it.
    absolute = f"/{path.as_posix()}"
    if any(regex.search(absolute) for regex in _compiled_regexes(rules.regexes)):
        return True
    # Vitest ``include`` and Jest ``testMatch`` are relative to the config's root.
    globs = _compiled_globs(rules.patterns)
    if globs is None:
        return False
    positives, negations = globs
    posix_rel = rel.as_posix()
    return any(p.fullmatch(posix_rel) for p in positives) and not any(
        n.fullmatch(posix_rel) for n in negations
    )


# The patterns come from the indexed repository and Python's ``re`` has no time
# limit, so one that could backtrack for long is not run. Over a limit a pattern
# promotes nothing, as with any other pattern that cannot be read.
_MAX_GLOBS = 64
_MAX_PATTERN = 200
_MAX_GLOB_WILDCARDS = 8
_MAX_SEGMENT_WILDCARDS = 2
_MAX_SPANS = 3
_MAX_PATH = 300
_WILDCARD = re.compile(r"\*+|[?+@]\(|\|")
_BRACES = re.compile(r"\{([^{}]+)\}")
_ONE_CHARACTER = re.compile(r"\\.|\[(?:\\.|[^\]\\])*\]")


def _bounded_regex(regex: str) -> bool:
    """Whether *regex* tries few enough ways to match a path.

    Each repeat multiplies the work by the path's length and each choice doubles
    it, so a second repeat leaves room for a short pattern with one choice. A
    repeated group is out.
    """
    if len(regex) > _MAX_PATTERN:
        return False
    body = _ONE_CHARACTER.sub("c", regex)
    # Flags inside a pattern are Python's own, and change what a repeat applies to.
    if re.search(r"\)[*+{]|\(\?[a-zA-Z-]", body):
        return False
    repeats = len(re.findall(r"[*+{]", body))
    choices = body.count("|") + body.count("?")
    return (repeats <= 1 and choices <= 6) or (repeats == 2 and choices <= 1 and len(regex) <= 60)


def _bounded_glob(glob: str) -> bool:
    """The same for a glob: a match retries each wildcard of a segment against the others."""
    if len(glob) > _MAX_PATTERN or len(_WILDCARD.findall(glob)) > _MAX_GLOB_WILDCARDS:
        return False
    segments = glob.split("/")
    return segments.count("**") <= _MAX_SPANS and all(
        seg.count("*") <= _MAX_SEGMENT_WILDCARDS for seg in segments
    )


def _compiled(regex: str) -> re.Pattern[str] | None:
    try:
        return re.compile(regex)
    except (re.error, OverflowError):
        return None


@lru_cache(maxsize=256)
def _compiled_regexes(patterns: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    return tuple(filter(None, map(_compiled, filter(_bounded_regex, patterns))))


@lru_cache(maxsize=256)
def _compiled_globs(
    patterns: tuple[str, ...],
) -> tuple[tuple[re.Pattern[str], ...], tuple[re.Pattern[str], ...]] | None:
    """``(positive, negation)`` regexes for *patterns*, or ``None`` if a negation is unreadable.

    A positive pattern the translator cannot read never matches, and a negation it
    cannot read makes the whole set collect nothing: either way no file is promoted.
    """
    positives: list[re.Pattern[str]] = []
    negations: list[re.Pattern[str]] = []
    for pat in patterns:
        globs = _expand_braces(pat)
        if globs is None:
            if pat.startswith("!"):
                return None
            continue
        for glob in globs:
            negated = glob.startswith("!") and not glob.startswith("!(")
            regex = _glob_regex(glob[1:] if negated else glob) if _bounded_glob(glob) else None
            compiled = None if regex is None else _compiled(regex)
            if compiled is None:
                if negated:
                    return None
                continue
            (negations if negated else positives).append(compiled)
    return tuple(positives), tuple(negations)


def _glob_regex(glob: str) -> str | None:
    """Regex for one brace-expanded glob with picomatch semantics, or ``None``.

    ``**`` as a whole segment spans zero or more segments; ``*``, ``?``, ``[...]``
    and the extglobs ``?() *() +() @()`` stay inside one segment. ``!(...)`` is
    not supported.
    """
    while glob.startswith("./"):
        glob = glob[2:]
    parts = glob.split("/")
    out: list[str] = []
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        if part == "**":
            out.append(".*" if last else "(?:[^/]+/)*")
            continue
        seg = _segment_regex(part)
        if seg is None:
            return None
        out.append(seg if last else seg + "/")
    return "".join(out)


# A repeat stops at three, which no real name passes and no crafted one can abuse.
_EXTGLOB_QUANTIFIERS = {"?": "?", "*": "{0,3}", "+": "{1,3}", "@": ""}


def _segment_regex(seg: str) -> str | None:
    """Regex for glob text that cannot cross ``/``, or ``None`` if unsupported."""
    out: list[str] = []
    i = 0
    while i < len(seg):
        c = seg[i]
        nxt = seg[i + 1] if i + 1 < len(seg) else ""
        if nxt == "(" and c in "?*+@!":
            if c == "!":
                return None
            end = _closing_paren(seg, i + 1)
            if end is None:
                return None
            raw = _split_alternatives(seg[i + 2 : end])
            raw_alts = [_segment_regex(alt) for alt in raw]
            alts = [a for a in raw_alts if a is not None]
            # A wildcard or a group inside a repeat would be tried once per round.
            if len(alts) != len(raw_alts) or (c in "*+" and re.search(r"[*(]", "".join(raw))):
                return None
            out.append(f"(?:{'|'.join(alts)}){_EXTGLOB_QUANTIFIERS[c]}")
            i = end + 1
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            close = seg.find("]", i + 2)
            if close == -1:
                out.append(re.escape(c))
                i += 1
                continue
            body = seg[i + 1 : close]
            negate = body[:1] in ("!", "^")
            body = body[1:] if negate else body
            body = body.replace("\\", "\\\\")
            out.append(f"[^/{body}]" if negate else f"[{body}]")
            i = close + 1
        elif c == "\\" and nxt:
            out.append(re.escape(nxt))
            i += 2
        else:
            out.append(re.escape(c))
            i += 1
    return "".join(out)


def _closing_paren(text: str, start: int) -> int | None:
    depth = 0
    for j in range(start, len(text)):
        if text[j] == "(":
            depth += 1
        elif text[j] == ")":
            depth -= 1
            if depth == 0:
                return j
    return None


def _split_alternatives(text: str) -> list[str]:
    alts: list[str] = []
    depth = 0
    current: list[str] = []
    for ch in text:
        if ch == "|" and depth == 0:
            alts.append("".join(current))
            current = []
            continue
        depth += ch == "("
        depth -= ch == ")"
        current.append(ch)
    alts.append("".join(current))
    return alts


def _normalize_jest_glob(glob: str) -> str:
    """Normalize ``<rootDir>`` tokens in Jest glob patterns."""
    negation = "!" if glob.startswith("!") else ""
    body = glob.removeprefix("!")
    if body.startswith("<rootDir>"):
        body = body.removeprefix("<rootDir>").removeprefix("/")
    return negation + body


def _unquote_string(text: str) -> str | None:
    if len(text) >= 2 and text[0] in ('"', "'") and text[0] == text[-1]:
        content = text[1:-1]
        return content.replace(r"\"", '"').replace(r"\'", "'").replace(r"\\", "\\")
    if len(text) >= 2 and text[0] == "`" and text[-1] == "`":
        if "${" in text:
            return None
        return text[1:-1].replace(r"\`", "`").replace(r"\\", "\\")
    return None


def _extract_ast_string(node: Node) -> str | None:
    if node.type == "string":
        return _unquote_string(node.text.decode("utf-8"))
    if node.type == "template_string":
        if any(c.type == "template_substitution" for c in node.children):
            return None
        return _unquote_string(node.text.decode("utf-8"))
    return None


def _extract_ast_string_array(array_node: Node) -> list[str] | None:
    if array_node.type != "array":
        return None
    results: list[str] = []
    for child in array_node.children:
        if child.type in ("[", "]", ",", "comment"):
            continue
        val = _extract_ast_string(child)
        if val is None:
            # Spread, variable, call, or non-literal string
            return None
        results.append(val)
    return results


def _node_key(pair: Node) -> str | None:
    key_node = pair.child_by_field_name("key")
    if key_node is None or key_node.type == "computed_property_name":
        return None
    return key_node.text.decode("utf-8").strip("'\"`")


def _node_value(pair: Node) -> Node | None:
    return pair.child_by_field_name("value")


def _config_export(root: Node) -> Node | None:
    for statement in root.named_children:
        if (
            statement.type == "export_statement"
            and (value := statement.child_by_field_name("value")) is not None
        ):
            return value
        if statement.type != "expression_statement" or not statement.named_children:
            continue
        assignment = statement.named_children[0]
        left = assignment.child_by_field_name("left")
        if assignment.type == "assignment_expression" and left and left.text == b"module.exports":
            return assignment.child_by_field_name("right")
    return None


def _config_argument(value: Node) -> Node | None:
    if value.type != "call_expression":
        return value
    call = value.child_by_field_name("function")
    args = value.child_by_field_name("arguments")
    if call is None or call.text not in (b"defineConfig", b"defineWorkspace", b"defineProject"):
        return None
    children = [child for child in args.named_children if child.type != "comment"] if args else []
    return children[0] if len(children) == 1 else None


def _config_fields(node: Node | None) -> dict[str, Node] | None:
    if node is None or node.type != "object":
        return None
    fields: dict[str, Node] = {}
    for child in node.named_children:
        if child.type == "comment":
            continue
        if child.type != "pair":
            return None
        key, value = _node_key(child), _node_value(child)
        if key is None or value is None:
            return None
        fields[key] = value
    return fields


def _ast_patterns(fields: Mapping[str, Node], key: str) -> tuple[str, ...] | None:
    value = fields.get(key)
    if value is None:
        return ()
    items = _extract_ast_string_array(value)
    return tuple(items) if items is not None else None


def _static_root(root: str | None) -> str | None:
    if root is None:
        return None
    path = PurePosixPath(root)
    if path.is_absolute() or ".." in path.parts or "\\" in root:
        return None
    return str(path)


def _ast_root(node: Node | None) -> str | None:
    return "." if node is None else _static_root(_extract_ast_string(node))


def _vitest_rules(config: Mapping[str, Node], *, project: bool) -> dict[str, Any] | None:
    test = _config_fields(config["test"]) if "test" in config else config if project else None
    if test is None or "dir" in test:
        return None
    root = _ast_root(test.get("root", config.get("root")))
    include = _ast_patterns(test, "include")
    exclude = _ast_patterns(test, "exclude")
    if root is None or include is None or exclude is None:
        return None
    return {"root": root, "patterns": (*include, *(f"!{p}" for p in exclude)), "regexes": ()}


def _vitest_projects(array: Node) -> tuple[dict[str, Any], ...] | None:
    if array.type != "array":
        return None
    projects = []
    for child in array.named_children:
        if child.type == "comment":
            continue
        # Separate config paths are found by the regular manifest walk.
        if _extract_ast_string(child) is not None:
            continue
        fields = _config_fields(_config_argument(child))
        if fields is None or (rules := _vitest_rules(fields, project=True)) is None:
            return None
        projects.append(rules)
    return tuple(projects)


def _parse_vitest_ast(root: Node, *, is_workspace: bool = False) -> dict[str, Any] | None:
    value = _config_export(root)
    config = _config_argument(value) if value is not None else None
    if config is None:
        return None
    if is_workspace:
        projects = _vitest_projects(config)
        return {"projects": projects} if projects is not None else None
    fields = _config_fields(config)
    if fields is None or (rules := _vitest_rules(fields, project=False)) is None:
        return None
    test = _config_fields(fields.get("test"))
    if test and "projects" in test:
        projects = _vitest_projects(test["projects"])
        if projects is None:
            return None
        rules["projects"] = projects
    return rules


# What a config collects cannot be told without these, and they are not read.
_JEST_NARROWS = ("roots", "projects", "testPathIgnorePatterns")


def _jest_is_read(options: Mapping[str, Any]) -> bool:
    """Whether *options* name the tests, and by nothing but the keys read here."""
    return ("testMatch" in options or "testRegex" in options) and not any(
        key in options for key in _JEST_NARROWS
    )


def _parse_jest_ast(root: Node) -> dict[str, Any] | None:
    value = _config_export(root)
    fields = _config_fields(_config_argument(value)) if value is not None else None
    if fields is None or not _jest_is_read(fields):
        return None
    patterns = _ast_patterns(fields, "testMatch")
    root_dir = _ast_root(fields.get("rootDir"))
    regexes = _jest_ast_regexes(fields.get("testRegex"))
    if patterns is None or regexes is None or root_dir is None:
        return None
    return _jest_options(patterns, regexes, root_dir)


def _jest_ast_regexes(value: Node | None) -> tuple[str, ...] | None:
    if value is None:
        return ()
    if (regex := _extract_ast_string(value)) is not None:
        return (regex,)
    return _ast_patterns({"testRegex": value}, "testRegex")


def _jest_options(
    patterns: tuple[str, ...], regexes: tuple[str, ...], root_dir: str
) -> dict[str, Any]:
    options: dict[str, Any] = {
        "patterns": tuple(_normalize_jest_glob(p) for p in patterns),
        "regexes": regexes,
    }
    if root_dir != ".":
        options["root"] = root_dir
    return options


def _json_strings(value: object) -> tuple[str, ...] | None:
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return tuple(value)
    return None


def _jest_json_options(data: object) -> dict[str, Any] | None:
    if not isinstance(data, Mapping) or not _jest_is_read(data):
        return None
    patterns = _json_strings(data.get("testMatch", []))
    raw_regexes = data.get("testRegex", [])
    regexes = (raw_regexes,) if isinstance(raw_regexes, str) else _json_strings(raw_regexes)
    raw_root = data.get("rootDir", ".")
    root_dir = _static_root(raw_root) if isinstance(raw_root, str) else None
    if patterns is None or regexes is None or root_dir is None:
        return None
    return _jest_options(patterns, regexes, root_dir)


def _vitest_json_project(item: object) -> dict[str, Any] | None:
    if not isinstance(item, Mapping):
        return None
    test = item.get("test", item)
    if not isinstance(test, Mapping) or "dir" in test:
        return None
    raw_root = test.get("root", item.get("root", "."))
    root = _static_root(raw_root) if isinstance(raw_root, str) else None
    patterns = _json_strings(test.get("include", []))
    if root is None or patterns is None:
        return None
    return {"root": root, "patterns": patterns, "regexes": ()}


def _vitest_json_options(data: object) -> dict[str, Any] | None:
    if not isinstance(data, list):
        return None
    projects = []
    for item in data:
        if isinstance(item, str):
            continue
        options = _vitest_json_project(item)
        if options is None:
            return None
        projects.append(options)
    return {"projects": tuple(projects)}


_COMMAND_END = re.compile(r"&&|\|\||[;|&\n]")
# Options of ``node`` and ``tsx`` whose value may be the next word, as test scripts use them.
# One left out only reads as a script's name, which leaves the folder without an opinion.
_NODE_VALUE_OPTIONS = frozenset(
    {
        "-C", "--conditions", "-r", "--require", "--import", "--loader", "--experimental-loader",
        "--experimental-default-type", "--env-file", "--env-file-if-exists", "--tsconfig",
        "--disable-warning", "--unhandled-rejections", "--watch-path", "--test-concurrency",
        "--test-coverage-branches", "--test-coverage-exclude", "--test-coverage-functions",
        "--test-coverage-include", "--test-coverage-lines", "--test-global-setup",
        "--test-isolation", "--experimental-test-isolation", "--test-name-pattern",
        "--test-random-seed", "--test-reporter", "--test-reporter-destination",
        "--test-rerun-failures", "--test-shard", "--test-skip-pattern", "--test-timeout",
    }
)  # fmt: skip


def _runs_node_test(words: list[str]) -> bool:
    """Whether *words* run ``node --test``, not a script given a ``--test`` of its own."""
    start = next((i for i, word in enumerate(words) if word in ("node", "tsx")), len(words))
    for before, word in itertools.pairwise(words[start:]):
        if word == "--test":
            return True
        if not word.startswith("-") and before not in _NODE_VALUE_OPTIONS:
            return False
    return False


def _script_test_names(scripts: object) -> tuple[str, ...]:
    """The default names of the config-free runners a ``package.json``'s *scripts* run."""
    if not isinstance(scripts, Mapping):
        return ()
    commands = [
        [word.strip("'\"") for word in command.split()]
        for script in scripts.values()
        if isinstance(script, str)
        for command in _COMMAND_END.split(script)
    ]
    names = []
    if any(map(_runs_node_test, commands)):
        names.append(_NODE_TEST_NAMES)
    if any("ava" in words for words in commands):
        names.append(_AVA_TEST_NAMES)
    return tuple(names)


def _package_config(data: object) -> tuple[bool, dict[str, Any] | None]:
    """A ``package.json``'s ``jest`` key, and the names its scripts' runners collect."""
    if not isinstance(data, Mapping):
        return False, None
    names = _script_test_names(data.get("scripts"))
    script = {"script_names": names} if names else {}
    if "jest" not in data:
        return bool(script), script or None
    jest = _jest_json_options(data["jest"])
    if jest is None:
        # The scripts still name their tests where the Jest key does not.
        return True, {**script, "unread": True} if script else None
    return True, {**jest, **script}


def _json_config(name: str, text: str) -> tuple[bool, dict[str, Any] | None]:
    try:
        data = json.loads(text.removeprefix("\ufeff"))
    except (ValueError, RecursionError):
        # A manifest that does not parse may still hold a Jest config.
        return name != "package.json" or '"jest"' in text, None
    if name == "package.json":
        return _package_config(data)
    if name == "vitest.workspace.json":
        return True, _vitest_json_options(data)
    return True, _jest_json_options(data)


def js_test_config(name: str, text: str) -> tuple[bool, dict[str, Any] | None]:
    """Whether a config governs a directory, and its statically known options."""
    if name not in JS_TEST_CONFIG_NAMES:
        return False, None
    if name.endswith(".json"):
        return _json_config(name, text)

    import tree_sitter_typescript
    from tree_sitter import Language, Parser

    parser = Parser(Language(tree_sitter_typescript.language_typescript()))
    root = parser.parse(text.encode("utf-8")).root_node
    if root.has_error:
        return True, None
    if name.startswith("jest.config"):
        return True, _parse_jest_ast(root)
    if name.startswith("vite.config"):
        value = _config_export(root)
        config = _config_argument(value) if value is not None else None
        fields = _config_fields(config)
        if fields is not None and "test" not in fields:
            return False, None
    return True, _parse_vitest_ast(root, is_workspace=name.startswith("vitest.workspace"))


def _collection(options: Mapping[str, Any]) -> _JsCollection:
    return _JsCollection(
        tuple(options.get("patterns", ())),
        tuple(options.get("regexes", ())),
        PurePosixPath(options.get("root", ".")),
    )


def _folder(path: str) -> str:
    parent = str(PurePosixPath(path).parent)
    return "" if parent == "." else parent


def _script_collections(
    configs: Iterable[tuple[str, Mapping[str, Any] | None]],
) -> dict[str, tuple[_JsCollection, ...]]:
    """What the scripts of each folder's ``package.json`` collect."""
    return {
        _folder(path): (_JsCollection(options["script_names"]),)
        for path, options in configs
        if options and "script_names" in options
    }


def js_test_roots(configs: Iterable[tuple[str, Mapping[str, Any] | None]]) -> JsTestRoots:
    """Build roots from configs, including unknown configs that shadow ancestors.

    A folder may hold one config per runner: each collects on its own.
    """
    configs = list(configs)
    chosen: dict[tuple[str, bool], tuple[int, Mapping[str, Any] | None]] = {}
    for path, options in configs:
        name = PurePosixPath(path).name
        key = (_folder(path), name in JEST_CONFIG_NAMES)
        rank = _JS_CONFIG_PRECEDENCE.get(name, len(_JS_CONFIG_PRECEDENCE))
        if key not in chosen or rank < chosen[key][0]:
            chosen[key] = (rank, options)
    by_dir = _script_collections(configs)
    for (key, _jest), (_rank, options) in chosen.items():
        if options is not None:
            # Vitest ignores the root's own ``include`` once it lists projects.
            projects = options.get("projects", (options,))
            by_dir[key] = (*by_dir.get(key, ()), *map(_collection, projects))
    unread = frozenset(
        key
        for (key, _jest), (_rank, options) in chosen.items()
        if options is None or "unread" in options
    )
    return JsTestRoots(by_dir, unread)


def read_js_test_roots(texts: Iterable[tuple[str, str]]) -> JsTestRoots:
    """:func:`js_test_roots` from ``(config path, text)`` pairs."""
    configs = []
    for path, text in texts:
        present, options = js_test_config(PurePosixPath(path).name, text)
        if present:
            configs.append((path, options))
    return js_test_roots(configs)
