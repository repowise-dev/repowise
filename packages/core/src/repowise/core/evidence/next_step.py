"""Why a measured function costs what it does, and the next step: one pure fold.

:func:`next_step` reads a measured row's ``inside`` (the callees its time went
to, each with its heaviest ``leaf``; ``profile_convert``) and ``drivers`` and
names what the time is and what to do, from a small per-language lexicon keyed
on the callee and its leaf. :func:`verify_command` says how to check a change
for the row's workload. :func:`explain` returns the step or, when there is
none, the :class:`Silence` that says why (the verdict fold in :mod:`.verdict`
reads it). Nothing here reads a store: the host passes the row,
the language and the static performance findings it holds
(:func:`static_finding` turns a stored ``health_findings`` row into one).

Silence is the default. No step when:

- the workload does not lead (unit tests and benchmarks speak elsewhere);
- no callee family holds :data:`DOMINANT` of the function's time, or the
  function's own code does;
- the dominant time is a wait (an event loop, a thread or lock, a child process
  with no static finding that says it spawns one), the framework spine (router
  and middleware chain), a response write, or a database write or commit that
  no loop repeats: each request needs its own, and "batch" would be wrong;
- the dominant time is a database read that nothing the row holds shows
  repeating (no static loop on its driver chain, no typed per-row lazy load,
  no middleware that runs it on every request): a profile has no call counts,
  so a read a page runs once and one it runs per row look the same, and
  "cache it when it repeats" on a once-per-request read is a guess;
- the dominant time is irreducible work: a stream decoder reading the next
  value from its reader (decoding the run's input or a request body reads each
  byte once, so "parse once" has nothing to reuse), a package metadata scan
  (plugin discovery runs once per process on the commands that load plugins),
  or one grouped or ``IN`` read that no loop repeats (it already loads the
  rows for every item at once);
- the function is a thin wrapper named like its dominant callee (the cost
  belongs to its drivers);
- the dominant time is a module import inside the function
  (``_find_and_load``, ``importModuleDynamicallyCallback``): the import is
  already deferred to the call (a lazy loader is nothing else), and moving it
  again saves time only when nothing later in the run loads the same modules,
  which a profile cannot show (a later import of a loaded module takes no
  samples);
- the dominant time is a regular expression run by a function whose job is
  matching its input (a lexer, tokenizer, parser or router, by its name or its
  file's): the regex is the work;
- the row is a module body's import time (``<path>::<module>``), unless its
  heaviest item is a library the run loaded and never ran (``"called": false``,
  ``profile_convert``) holding :data:`IMPORT_LEADS` of the import, and the
  repo calls that package only from inside functions, in the files that import
  it (a :func:`package_calls` fact): then the step is to import it inside those
  functions. A package the repo calls at import time (``log =
  structlog.get_logger()``, a decorator, a class body, a default value), reads
  outside a function (:func:`reads_at_import`), calls through a function
  import-time code runs, or imports in a file that never calls it is needed at
  startup by construction, and one with no proven call site may be read some
  other way, so they stay silent (the host proves these, ``read_at_import``).
  So do the standard library and the program's entry script, whose items
  carry no ``called``;
- the time sits under ``runtime.cgocall`` and no database call above it says
  what the C code is: a Go profile taken on Windows samples threads inside cgo
  while they wait, so that time is unknown, never a cost claim.

A value built as an eager ``setdefault`` default (``d.setdefault(k, Tracker())``
builds a Tracker on every call, even on a hit) is named only when the build
holds :data:`DOMINANT` of the time: the function's own callee, or, on the
constructor's own row, a driver holding that much of its time
(:func:`eager_default_fact`, read on the walk; Python only).

A database call says "batch" only when a static loop sits on the driver chain:
an ``io_in_loop`` finding whose loop calls the function, or calls a driver
that holds most of its time. A Django read says "per row (N+1)" when a
``lazy_load_in_loop`` finding types a loop of the function itself over model
rows (a queryset, never ``get``, ``first`` or a one-row slice) and the measured
database time agrees with its access kind: a forward foreign key or one-to-one
read (``ForwardManyToOneDescriptor.__get__``) for ``select_related``, a related
manager frame for ``prefetch_related``; the step names the
finding's eager load. Those descriptor and manager frames count as database
only then, so a lone ``obj.fk`` read stays silent. A static finding on the
function itself becomes the "why" only when its boundary agrees with the
dominant callee family.

A Python cache lookup that asks a cache server (a Flask-Caching ``memoize`` or
``cached`` wrapper, a Redis or memcached backend's ``get``) whose heaviest leaf
is the network says "read it once per request" only when the run measured at
least :data:`_CACHE_CALLERS` callers of the function holding :data:`ALSO` of
its time each; with one, that caller may read it once per request already,
so the row reads as it did before the rule. A template line speaks only as a
per-item count (:data:`COUNT_PER_ITEM`): Jinja's call frame holds
:data:`DOMINANT` of the line with a database leaf, and the host read the line
as one ``item.attr.all()|length`` or ``item.attr.count()`` of a ``{% for %}``
loop's item (a :data:`TEMPLATE_COUNT` fact).

Ceiling: one leaf per callee (``profile_convert`` keeps the heaviest), so a
template engine whose leaves split between file reads and path checks is read
by whichever leads. Upgrade path: keep the top leaves per callee.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from repowise.core.analysis.health.perf.dialects.python_lexicon import (
    PY_DB_NEEDS_EVIDENCE,
    PY_DB_UNAMBIGUOUS,
    PY_SUBPROC_METHODS,
)
from repowise.core.analysis.health.perf.loop_lexicon import words
from repowise.core.frame_resolver import parse_jvm_frame
from repowise.core.ingestion.external_systems.io_kind import classify_io_kind
from repowise.core.ingestion.languages.python_modules import STDLIB_NAMES
from repowise.core.ingestion.symbol_identity import base_symbol_id, file_of_symbol
from repowise.core.pyparse import parse_python

from .format_v1 import is_import_row, template_row_line

#: Workload classes whose rows lead, so their rows get a step.
STEP_CLASSES = frozenset({"entry_point", "load_test", "production"})
#: Share of the function's time one callee family must hold to be the reason.
DOMINANT = 0.5
#: A leaf names its callee's cost when it holds this much of the callee's time.
LEAF_LEADS = 0.5
#: Share of the function's time a library's deep copy must hold to be its step:
#: a leaf leading a dominant callee (:data:`LEAF_LEADS` of :data:`DOMINANT`).
#: Prisma 8's contract load held 53% in arktype's ``deepClone``.
COPY_LEADS = LEAF_LEADS * DOMINANT
#: A second family worth naming beside the dominant one (a walk beside its stats).
ALSO = 0.1
#: The rule, and the fact kind, of a value built as an eager ``setdefault`` default.
EAGER_DEFAULT = "eager_default"
_CONSTRUCTORS = frozenset({"__init__", "__new__"})

#: Share of an import row's time one never-run library must hold to be named: an
#: import spreads its time over many packages, and the step moves one of them.
IMPORT_LEADS = 0.25
#: The :func:`next_step` *findings* kind of a :func:`package_calls` fact.
PACKAGE_CALLS = "package_calls"
#: Caller kinds that run only when called; any other caller (a module-level
#: assignment, a class body, the module itself) runs at import time.
CALLED_KINDS = frozenset({"function", "method"})
#: The :func:`next_step` *findings* kind of a :func:`grouped_read_fact`.
GROUPED_READ = "grouped_read"
#: The :func:`next_step` *findings* kind of a template line that counts a
#: query's rows once per item of its ``{% for %}`` loop
#: (``template_loads.template_count_fact``), and the rule of its step.
TEMPLATE_COUNT = "template_count"
#: The :func:`next_step` *findings* kind of the callers above a row's measured
#: callers that drive :data:`DOMINANT` of its time in one run
#: (``covering.driven_from_above``): ``symbol``, ``run_id``, ``drivers``
#: (``{caller: share of the row}``) and ``driven_by`` (``{caller: its callers
#: that drove DOMINANT of the row's time through it}``, ``covering.drivers_through``).
DRIVEN_ABOVE = "driven_above"
COUNT_PER_ITEM = "count_per_item"
#: The rule of a cache lookup that is a network round trip on every call.
CACHE_ROUND_TRIP = "cache_round_trip"
#: The :class:`Silence` reason of a database read a loop of the function itself
#: runs: the stored finding does not say whether that loop already reads in chunks.
_OWN_LOOP_READ = "db_read_own_loop"
#: Callers of a cache round trip the run must measure, each holding at least
#: :data:`ALSO` of its time, before "read it once per request" is named.
_CACHE_CALLERS = 2
#: Functions a step names before it counts them instead.
_NAMED_CALLERS = 3

# --- the lexicon: last name segments, per family -----------------------------

_FS_METADATA = frozenset(
    {
        "stat",
        "lstat",
        "statSync",
        "lstatSync",
        "existsSync",
        "accessSync",
        "is_file",
        "is_dir",
        "is_symlink",
        "isfile",
        "isdir",
        "islink",
        "getmtime",
        "getsize",
        "realpathSync",
        "os.Stat",
        "os.Lstat",
    }
)
# A metadata call that answers only the file's type, and one that returns its stat.
_TYPE_CHECKS = frozenset({"is_file", "is_dir", "isfile", "isdir"})
# Symlink-following only: an lstat describes the link, which a type check does not.
_STATS = frozenset({"stat", "statSync", "getsize", "getmtime"})
_DIR_WALK = frozenset(
    {
        "rglob",
        "iterdir",
        "listdir",
        "scandir",
        "select_recursive",
        "_select_recursive",
        "select_wildcard",
        "readdirSync",
        "opendirSync",
        "filepath.Walk",
        "filepath.WalkDir",
        "os.ReadDir",
        "fs.WalkDir",
    }
)
# Names other libraries spell too (``ast.walk``, ``Redis.exists``): filesystem only
# when the module says so or the stacks end in the filesystem.
_FS_AMBIGUOUS = frozenset({"walk", "glob", "iglob", "readdir", "exists", "access"})
_FS_QUALIFIED = frozenset(
    {
        "os.walk",
        "Path.walk",
        "glob.glob",
        "glob.iglob",
        "Path.glob",
        "Path.exists",
        "path.exists",
        "os.access",
        "fs.readdir",
        "fs.exists",
        "fs.access",
    }
)
# Template engines: the call that renders, and calls that always read and compile.
_TEMPLATE_RENDER = frozenset(
    {
        "renderFile",
        "tryHandleCache",
        "handleCache",
        "renderString",
        "render_template",
        "render_to_string",
        "Template.render",
        "ExecuteTemplate",
    }
)
_TEMPLATE_LOAD = frozenset({"ParseFiles", "ParseGlob"})
_FILE_READ_LEAVES = frozenset(
    {
        "open",
        "openSync",
        "read",
        "readSync",
        "readFileSync",
        "readFile",
        "close",
        "closeSync",
        "fstat",
        "compile",
        "Template",
        "read_text",
        "io.open",
    }
)
_ETAG = frozenset({"etag", "generateETag", "entitytag", "generate_etag"})
_HASH = frozenset(
    {"createHash", "digest", "hexdigest", "sha1", "sha256", "sha512", "md5", "blake2b"}
)
_SPINE = frozenset(
    {
        "handle",
        "next",
        "dispatch",
        "processParams",
        "trim_prefix",
        "handle_request",
        "call_next",
        "wsgi_app",
        "full_dispatch_request",
        "dispatch_request",
        "get_response",
        "_get_response",
        # Django's wrapper around each middleware: what a middleware's
        # ``self.get_response(request)`` runs.
        "convert_exception_to_response.<locals>.inner",
        "(*Context).Next",
        "(*Engine).ServeHTTP",
        "(*Engine).handleHTTPRequest",
        "(*ServeMux).ServeHTTP",
        "HandlerFunc.ServeHTTP",
    }
)
_RESPONSE_WRITE = frozenset(
    {
        "writev",
        "writeHead",
        "_send",
        "flushHeaders",
        "uncork",
        "sendall",
        "(*response).Write",
        "(*response).Flush",
        "(*conn).Write",
        "ServerResponse.end",
        "ServerResponse.write",
        "OutgoingMessage.end",
        "OutgoingMessage.write",
    }
)
# ``end`` and ``write`` also name file and archive writers (a JSON store's
# ``write``): a response write only when its time ends in a socket write.
# Ceiling: Node's native ``writev`` also ends a corked file stream's write.
_WRITE_AMBIGUOUS = frozenset({"end", "write"})
_SOCKET_WRITE = frozenset(
    {"writev", "writevGeneric", "writeGeneric", "writeUtf8String", "writeLatin1String", "sendall"}
)
_SLEEP = frozenset({"sleep", "Sleep", "time.Sleep", "setTimeout"})
# Calls that run or wait on a child process (``subprocess.run`` reads as a wait).
_CHILD_WAITS = PY_SUBPROC_METHODS | {"communicate", "wait", "_wait", "_communicate", "waitpid"}
_IMPORT_PY = frozenset({"_find_and_load", "_gcd_import", "import_module", "__import__"})
_REGEX_COMPILE = frozenset({"regexp.MustCompile", "regexp.Compile", "Pattern.compile"})
_PY_RE_MISS_LEAVES = frozenset({"parse", "_parse", "_parse_sub", "_code", "compile"})
# A regular expression run in the call: the matcher's own frames, by owner. V8
# names the compiled pattern ``RegExp: <source>`` whichever call ran it (test,
# exec, match, replace); Python's are the compiled pattern's C methods as
# pyinstrument (``Pattern.match``) and cProfile name them. Methods that return a
# lazy sequence (``Matcher.results``, Kotlin's ``findAll``) match nothing in the
# call and stay out. Ceiling: py-spy names ``re.match`` bare (``match``), which
# other libraries spell too, so a module-level ``re`` call is not read. Upgrade
# path: key it on the frame's file (``re/__init__.py``) once ``inside`` carries it.
_JVM_REGEX_RUNS = {
    "java.util.regex.Matcher": frozenset(
        {"matches", "find", "lookingAt", "replaceAll", "replaceFirst"}
    ),
    "java.util.regex.Pattern": frozenset({"split"}),
    "kotlin.text.Regex": frozenset(
        {
            "matches",
            "matchEntire",
            "matchAt",
            "matchesAt",
            "containsMatchIn",
            "find",
            "replace",
            "replaceFirst",
            "split",
        }
    ),
}
# Building a JVM matcher: set-up the engine runs before any match, on every
# ``pattern.matcher(input)``. ``reset`` and ``region`` on a kept matcher are no
# build (the code already reuses it), so they stay outside the lexicon.
_JVM_MATCHER_SETUP = {
    "java.util.regex.Pattern": frozenset({"matcher"}),
}
# The exported calls, and the unexported ones they inline into (a profile names
# ``(*Regexp).doMatch`` when ``MatchString`` was inlined into its caller).
_GO_REGEX_RUNS = re.compile(
    r"regexp\.\(\*Regexp\)\.(?:Match\w*|Find\w*|ReplaceAll\w*|Split|doMatch|replaceAll|allMatches)"
)
_PY_PATTERN_VERBS = frozenset({"match", "search", "fullmatch", "findall", "sub", "subn", "split"})
_PY_CPROFILE_PATTERN = re.compile(r"<method '(\w+)' of 're\.Pattern' objects>")
# Calls that compile their pattern each time they run them.
_JVM_REGEX_PER_CALL = {
    "java.lang.String": frozenset({"matches", "replaceAll", "replaceFirst"}),
    "java.util.regex.Pattern": frozenset({"matches"}),
}
_GO_REGEX_PER_CALL = frozenset({"regexp.MatchString", "regexp.Match", "regexp.MatchReader"})
# Words of a function, class or file name whose job is matching its input: the
# regex is the work.
_MATCHING_JOB_WORDS = frozenset(
    {
        "lex",
        "lexer",
        "lexing",
        "token",
        "tokens",
        "tokenize",
        "tokenizer",
        "tokenise",
        "tokeniser",
        "scan",
        "scanner",
        "parse",
        "parser",
        "parsing",
        "grammar",
        "match",
        "matcher",
        "matches",
        "matching",
        "regex",
        "regexp",
        "pattern",
        "patterns",
        "glob",
        "route",
        "router",
        "routes",
        "routing",
        "highlight",
        "highlighter",
        "syntax",
    }
)
_PARSE = frozenset(
    {
        "loads",
        "safe_load",
        "load_all",
        "fromstring",
        "literal_eval",
        "json.Unmarshal",
        "yaml.Unmarshal",
        "xml.Unmarshal",
    }
)
# Stream decoders: each call reads the next value off a reader (Go's json, xml,
# gob and yaml ``Decoder``, a type that only reads a stream), so the bytes are
# new every call. PyYAML's ``load_all`` takes a stream or a held string alike,
# so it stays a parse. Ceiling: a decoder built per call over the same buffer
# re-parses it and stays silent too; upgrade path: a static fact that the
# reader wraps a value the function already holds.
_STREAM_DECODE = frozenset({"(*Decoder).Decode"})
_DEEP_COPY = frozenset(
    {"deepcopy", "_deepcopy_dict", "_deepcopy_list", "cloneDeep", "structuredClone"}
)
#: Library calls that deep-copy a whole value, by last name segment: Python's
#: ``copy.deepcopy``, lodash's ``cloneDeep`` and ``cloneDeepWith``, the platform's
#: ``structuredClone``, and ``deepClone`` (arktype, among others). A closed list:
#: a bare ``clone`` or a library's private helper (arktype's ``_clone``) may copy
#: one level. ``profile_convert`` names a callee's leaf by the outermost of these
#: on its stacks, so a recursive copy reads as the copy, not its last recursion.
LIBRARY_COPIES = frozenset(
    {"deepcopy", "deepClone", "cloneDeep", "cloneDeepWith", "structuredClone"}
)
_PATH_PARSE = frozenset(
    {
        "suffix",
        "suffixes",
        "stem",
        "parts",
        "parent",
        "parents",
        "with_suffix",
        "joinpath",
        "__truediv__",
        "relative_to",
        "_from_parts",
        "_parse_args",
        "_parse_path",
        "_tail",
        "_load_parts",
        "_make_child",
    }
)
_PATH_INTERNALS = frozenset(
    {
        "_tail",
        "_parse_path",
        "_from_parts",
        "_parse_args",
        "_load_parts",
        "splitroot",
        "_make_child",
    }
)
_PACKAGE_METADATA = frozenset({"entry_points", "distributions", "packages_distributions"})
# Query builders that make one read cover many items: a GROUP BY, or an IN over
# a list of keys (gorm's ``(*DB).Group``; SQLAlchemy's ``group_by`` and
# ``ColumnOperators.in_``). Builders cost little, so they show only when the run
# sampled them: silence on what the run saw, never a guess from the name.
_GO_GROUPED = frozenset({"(*DB).Group"})
_PY_GROUPED = frozenset(
    {"Query.group_by", "Select.group_by", "GenerativeSelect.group_by", "ColumnOperators.in_"}
)
_GO_MAP = re.compile(r"^(?:runtime\.(?:mapassign|makemap|mapiter|mapIter)|internal/runtime/maps\.)")
_GO_CGO = "runtime.cgocall"

# A Go function's source that builds one grouped or ``IN`` read: a SQL literal
# holding ``GROUP BY <column>`` or ``<column> IN ?`` / ``IN (`` (SQL keywords as
# SQL writes them) passed straight to a query or builder call, in a function
# with exactly one query, so the grouping is that query's. Comments and rune
# literals are read as such; a ``.Group(`` call alone does not count (gin and
# echo route groups share it), nor does SQL text in a log or error string.
_GO_TOKEN = re.compile(
    r'"(?:[^"\\\n]|\\.)*"|`[^`]*`|//[^\n]*|/\*.*?\*/|\'(?:[^\'\\\n]|\\.)*\'', re.DOTALL
)
_GO_SQL_ARG = re.compile(
    r"\.\s*(?:Where|Or|Not|Having|Joins|Raw|Query|QueryRow|QueryContext|QueryRowContext)"
    r'\(\s*(?:\w+\s*,\s*)?("(?:[^"\\\n]|\\.)*"|`[^`]*`)'
)
_SQL_GROUPED = re.compile(r"(?i:\bgroup\s+by\s+\w)|\w\s+IN\s*(?:\?|\()")
# One query each: gorm's finishers and ``Raw``, database/sql's ``Query*`` (a
# ``Scan`` or ``Rows`` reads that query's result, so it is no second query).
_GO_QUERY_CALL = re.compile(
    r"\.\s*(?:Find|First|Take|Last|Pluck|Count|Raw|Query|QueryRow|QueryContext"
    r"|QueryRowContext)\("
)

# Database calls: reads repeat per item, writes and commits are per request.
_DB_WRITE_VERBS = frozenset(
    {
        "Save",
        "Create",
        "CreateInBatches",
        "Update",
        "Updates",
        "UpdateColumn",
        "UpdateColumns",
        "Delete",
        "Exec",
        "ExecContext",
        "Commit",
        "commit",
        "flush",
        "add",
        "add_all",
        "merge",
        "persist",
        "saveOrUpdate",
        "executeUpdate",
        "bulkCreate",
        "destroy",
        "upsert",
        "createMany",
        "updateMany",
        "deleteMany",
        "insertMany",
        "executemany",
        "bulk_save_objects",
    }
)
# Go calls that run a statement (gorm's ``Where`` or ``Preload`` only build one).
_GO_DB_EXEC = (
    frozenset(
        {
            "First",
            "Find",
            "Take",
            "Last",
            "Count",
            "Scan",
            "Pluck",
            "Row",
            "Rows",
            "FirstOrCreate",
            "FirstOrInit",
            "Query",
            "QueryRow",
            "QueryContext",
            "QueryRowContext",
            "Get",
        }
    )
    | _DB_WRITE_VERBS
)
_PY_DB_RECEIVERS = frozenset(
    {
        "Session",
        "AsyncSession",
        "scoped_session",
        "Connection",
        "AsyncConnection",
        "Cursor",
        "Query",
        "Result",
        "Engine",
    }
)
_PY_DB_VERBS = PY_DB_UNAMBIGUOUS | PY_DB_NEEDS_EVIDENCE | {"all", "first", "one", "one_or_none"}
# Django: iterating a queryset (or ``len``, ``bool``, ``iterator()``) runs its query;
# ``filter`` or ``all`` only build one. Left out: single-row lookups (``first``,
# ``get``, ``count``), whose one call per request is the request's own work, and
# raw SQL (``RawQuerySet``, cursor ``execute``), which can be a write: nothing in the
# row says which (ceiling; upgrade path: read them once the static loop analysis
# sees Django ORM calls and the statement kind).
_DJANGO_EVALUATE = frozenset({"__iter__", "__len__", "__bool__", "iterator"})
# Django's lazy related reads as py-spy names them: a forward foreign key or
# one-to-one (``ForwardOneToOneDescriptor`` inherits this ``__get__``), the
# reverse one-to-one, and the managers built per relation (``<locals>``).
_DJANGO_RELATED_OBJECT = frozenset(
    {"ForwardManyToOneDescriptor.__get__", "ReverseOneToOneDescriptor.__get__"}
)
_DJANGO_RELATED_MANAGERS = frozenset({"RelatedManager", "ManyRelatedManager"})
# The biomarker of a lazy relation read once per row of a loop over model rows.
_LAZY_LOAD = "lazy_load_in_loop"
_JS_DB_READS = frozenset(
    {
        "findOne",
        "findAll",
        "findByPk",
        "findOrCreate",
        "findAndCountAll",
        "findMany",
        "findUnique",
        "findFirst",
        "countDocuments",
    }
)
_JVM_DB_RECEIVERS = frozenset(
    {
        "Session",
        "SessionImpl",
        "EntityManager",
        "Query",
        "TypedQuery",
        "Statement",
        "PreparedStatement",
        "JdbcTemplate",
    }
)
_JVM_DB_VERBS = frozenset(
    {"find", "getResultList", "getSingleResult", "list", "uniqueResult", "executeQuery", "query"}
)
# A cache lookup that asks a cache server: Flask-Caching's ``memoize`` / ``cached``
# wrappers and the cache backends' reads (Flask-Caching, cachelib, Django).
_CACHE_WRAPPER = re.compile(r"(?:^|\.)Cache\.(?:memoize|cached)\.<locals>\.")
_CACHE_READS = frozenset(
    {
        f"{backend}.{verb}"
        for backend in (
            "Cache", "RedisCache", "RedisClusterCache", "RedisSentinelCache", "MemcachedCache",
            "PyMemcacheCache", "PyLibMCCache", "BaseMemcachedCache",
        )
        for verb in ("get", "get_many", "get_dict", "has")
    }
)  # fmt: skip
# A leaf that is a read from or a write to the network (the cache server's reply).
_NETWORK_IO = frozenset(
    {"recv", "recv_into", "_read_from_socket", "read_response", "sendall", "_recv"}
)
# The frame Jinja runs a call of a template expression under (``x.y()``).
_TEMPLATE_CALL = frozenset({"Context.call", "SandboxedEnvironment.call"})
# A database leaf under a template's call: the call ran a query.
_DB_LEAVES = frozenset(
    {
        "DefaultDialect.do_execute",
        "DefaultDialect.do_executemany",
        "DefaultDialect.do_execute_no_params",
        "CursorFetchStrategy.fetchall",
        "CursorFetchStrategy.fetchone",
        "CursorFetchStrategy.fetchmany",
        "Cursor.execute",
        "Cursor.fetchall",
        "Cursor.fetchone",
        "Cursor.fetchmany",
    }
)
# A function whose own name says it ends a transaction: its SQL time is a commit.
_TRANSACTION_NAME = re.compile(r"(?i)_?(?:atomic|transaction|commit|savepoint|release_savepoint)")
_MIDDLEWARE = re.compile(r"(?i)middleware")

# Static finding boundaries that agree with a callee family (S2).
_AGREES = {
    "filesystem": frozenset({"filesystem", "template_reread"}),
    "subprocess": frozenset({"subprocess"}),
    "db": frozenset({"db_read", "db_write_loop"}),
}

#: Languages whose rows join but have no lexicon yet: the bare callee names the
#: rules match (``write``, ``read``, ``end``) mean other things in C and C++, so
#: their rows stay silent until a measured corpus says which rules hold.
_NO_LEXICON = frozenset({"c", "cpp"})

_SILENT = frozenset(
    {
        "wait",
        "spine",
        "response_write",
        # The engine stats template files at each render (an include's path, or
        # a cached template's freshness): the frames do not say which, so no
        # lever is named.
        "template_include",
        "db_write",
        "db_grouped",
        "unknown_native",
        "regex_work",
        "input_decode",
        "package_metadata",
        # Names what the time is but no lever the profile proves (module
        # docstring). Ceiling: a Python import of a package the run never called
        # and no production file imports at its top level would prove one;
        # upgrade path: the converter's ``called`` mark on a function's imports
        # plus a ``package_calls``-style fact.
        "import",
    }
)


@dataclass(frozen=True)
class NextStep:
    """What a measured function's time is, and what to do about it."""

    #: The lexicon entry that fired (``filesystem``, ``import``, ``database`` ...).
    rule: str
    #: What the time is: the callee split in words (or the agreeing static finding).
    why: str
    #: What to do.
    next: str
    #: How to check a change for this workload, when it has a command.
    verify: str | None
    #: The dominant callee and its share of the function's time.
    callee: str
    share: float
    #: The callee's heaviest leaf, when it named the cost.
    leaf: str | None = None
    #: The static finding (biomarker) that wrote ``why``, when one agreed.
    static: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


#: Programs whose name opens a runnable command line: interpreters, package
#: runners and build tools, and ``repowise`` itself (the verify runs it anyway).
_LAUNCHERS = frozenset(
    [
        "repowise",
        "python",
        "python3",
        "py",
        "pypy",
        "pypy3",
        "uv",
        "uvx",
        "poetry",
        "pipenv",
        "pdm",
        "hatch",
        "tox",
        "nox",
        "pytest",
        "node",
        "npx",
        "npm",
        "pnpm",
        "yarn",
        "bun",
        "deno",
        "tsx",
        "go",
        "cargo",
        "java",
        "mvn",
        "gradle",
        "kotlin",
        "dotnet",
        "ruby",
        "bundle",
        "rake",
        "php",
        "make",
        "sh",
        "bash",
    ]
)
_PYTHON_VERSIONED = re.compile(r"python3\.\d+")
#: A program path: explicit (``./``, ``../``, ``/``, ``~/``, a drive) or one
#: naming a script or executable (``tools/run.py``). ``wiki/compile`` is a name.
_PROGRAM_PATH = re.compile(
    r"(?:\.{1,2}[/\\]|[/\\~]|[A-Za-z]:[/\\]).*|.+\.(?:sh|py|js|mjs|cjs|ts|rb|pl|php|exe|bat|cmd|ps1)",
    re.IGNORECASE,
)
#: Launchers whose first argument is a script or an option, never a word:
#: ``python startup baseline`` is a label, ``python -m pkg`` a command.
_INTERPRETERS = frozenset(
    ["python", "python3", "py", "pypy", "pypy3", "node", "ruby", "php", "java", "sh", "bash"]
)
#: An option: ``-v``, ``--fast``, ``--out=x`` (never ``-5%`` or ``---``).
_FLAG = re.compile(r"--?[A-Za-z][\w.=:/-]*")


def workload_command(workload_name: str, command: str | None = None) -> str:
    """The command ``perf measure`` runs for *workload_name*: *command*, the
    run's stored command line (``evidence add --command`` or the profile's
    own), when it has one. Otherwise the name itself when it reads as a
    command line (it opens with a program in :data:`_LAUNCHERS`, an
    interpreter given a script or option, or a path to a program,
    :data:`_PROGRAM_PATH`, or passes a flag, ``mytool load --fast``), else a
    placeholder naming it. Program names match as typed: ``Python startup`` is
    a label.

    ``evidence add --workload`` takes any text ("wiki compile"), so without a
    stored command a name that does not read as a command line is never
    printed as one. A unit's recipe name (``packages/cli: repowise status``)
    reads as a name too, and so does a repository's own console script by
    bare name (``black src``): its run needs the command stored.
    """
    if command:
        return command
    placeholder = f"<command that runs {workload_name}>"
    first, *rest = workload_name.split() or [""]
    if first.endswith(":"):
        return placeholder
    if _PROGRAM_PATH.fullmatch(first) or any(_FLAG.fullmatch(arg) for arg in rest):
        return workload_name
    return workload_name if _launches(re.sub(r"(?i)\.exe$", "", first), rest) else placeholder


def _launches(program: str, args: Sequence[str]) -> bool:
    """Whether *program* with *args* reads as a command line: a launcher, and an
    interpreter only with a script or option first (:data:`_INTERPRETERS`)."""
    if program in _INTERPRETERS or _PYTHON_VERSIONED.fullmatch(program):
        return not args or bool(_FLAG.fullmatch(args[0]) or re.search(r"[./\\]", args[0]))
    return program in _LAUNCHERS


def verify_command(
    workload_name: str | None,
    workload_class: str | None,
    check: str | None = None,
    command: str | None = None,
) -> str | None:
    """How to check a change against *workload_name*: ``perf measure`` for an
    entry point (:func:`workload_command`, *command* being the run's stored
    command line), the load run again for a load test, the next window for
    production.

    *check* is the command running the function's tests: ``perf measure``
    runs it on each side as its ``--check``, so a fix that changes behaviour
    gets no speed verdict. Without one the text is as it always was.
    """
    if not workload_name:
        return None
    if workload_class == "entry_point":
        flag = f' --check "{check}"' if check else ""
        # Two whole commands (#7052): the prose tail was never runnable, and
        # ``--against`` needs the command repeated after ``--``. ``--check``
        # rides the ``--save`` line only — ``--against`` reruns the check the
        # baseline stored.
        return (
            f"repowise perf measure --save before{flag} -- "
            f"{workload_command(workload_name, command)}\n"
            f"repowise perf measure --against before -- "
            f"{workload_command(workload_name, command)}"
        )
    if workload_class == "load_test":
        return (
            f'run the load again and repowise evidence add <profile> --workload "{workload_name}"'
            " --class load_test"
        )
    if workload_class == "production":
        return f"compare this row in the next {workload_name} window"
    return None


def row_verify_command(row: Mapping[str, Any]) -> str | None:
    """:func:`verify_command` for a row carrying its run's ``workload_name``,
    ``workload_class`` and, when stored, ``workload_command``."""
    return verify_command(
        row.get("workload_name"), row.get("workload_class"), command=row.get("workload_command")
    )


def static_finding(
    file_path: str,
    function_name: str | None,
    biomarker_type: str,
    reason: str | None,
    details: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """A stored performance ``health_findings`` row in the shape :func:`next_step` reads."""
    details = details or {}
    return {
        "file_path": file_path,
        "function": function_name,
        "kind": biomarker_type,
        "reason": reason,
        "boundary": details.get("boundary_kind"),
        "owner": details.get("role_owner"),
        "path": list(details.get("path") or ()),
        "sink": details.get("sink_call"),
        "relationship": details.get("relationship"),
        "eager_load": details.get("eager_load"),
        "orm": details.get("orm"),
    }


def grouped_read_fact(symbol_id: str, source: str) -> dict[str, Any] | None:
    """The fact that the Go function *symbol_id*, whose body is *source*, builds a
    grouped or ``IN`` read (:data:`_SQL_GROUPED`); ``None`` for any other
    function or language. The host reads the body from the checkout; a run that
    never sampled the builder (``(*DB).Group`` costs little) still reads as one
    grouped read."""
    if not file_of_symbol(symbol_id).endswith(".go"):
        return None
    # Comments out, strings kept: the SQL must sit in a call's own argument.
    keep = _GO_TOKEN.sub(lambda m: m.group(0) if m.group(0)[0] in "\"`'" else " ", source)
    code = _GO_TOKEN.sub(" ", source)
    if len(_GO_QUERY_CALL.findall(code)) != 1 or not any(
        _SQL_GROUPED.search(m.group(1)) for m in _GO_SQL_ARG.finditer(keep)
    ):
        return None
    return {"kind": GROUPED_READ, "symbol": symbol_id}


def eager_default_fact(symbol_id: str, eager_defaults_json: str | None) -> dict[str, Any] | None:
    """A function's stored eager defaults (``function_facts.eager_defaults_json``)
    in the shape :func:`next_step` reads beside the static findings; ``None``
    when there are none or the value does not parse."""
    try:
        raw = json.loads(eager_defaults_json or "[]")
    except ValueError:
        return None
    builds = [
        (b[0], b[1])
        for b in (raw if isinstance(raw, list) else ())
        if isinstance(b, list) and len(b) == 2 and isinstance(b[0], str) and isinstance(b[1], int)
    ]
    if not builds:
        return None
    return {
        "kind": EAGER_DEFAULT,
        "symbol": symbol_id,
        "file_path": file_of_symbol(symbol_id),
        "function": symbol_id.rsplit("::", 1)[-1],
        "builds": builds,
    }


def never_called(inside: Iterable[Any] | None) -> list[str]:
    """The libraries an import row's *inside* says the run loaded and never ran.

    Never the standard library, whatever the row says: a C accelerator or a
    second spelling of the module can hide its use (``profile_convert`` never
    marks one, and a hand-written v1 document is held to the same rule).
    """
    return [
        str(item["name"])
        for item in _items(inside)
        if item.get("kind") == "library"
        and item.get("called") is False
        and item.get("name")
        and str(item["name"]) not in STDLIB_NAMES
    ]


def reads_at_import(source: str, package: str) -> bool:
    """Whether a Python module's import-time code reads a name it imported from *package*.

    Import time is everything outside function bodies: the top level, class
    bodies, decorators and default values (annotations too, unless the module
    defers them). ``Client = dep.Client``, a bare ``@dep.decorate`` and a name
    ``__all__`` re-exports all read it; a star import or a source that does not
    parse reads as yes, since what it binds is unknown.
    """
    try:
        tree = parse_python(source)
    except (SyntaxError, ValueError):
        return True
    lazy = any(
        isinstance(node, ast.ImportFrom)
        and node.module == "__future__"
        and any(a.name == "annotations" for a in node.names)
        for node in tree.body
    )
    bound: set[str] = set()
    loads: set[str] = set()
    exported: set[str] = set()
    pending: list[ast.AST] = [tree]
    while pending:
        node = pending.pop()
        pending.extend(_evaluated_now(node, lazy))
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = _binds(node, package)
            if names is None:
                return True
            bound |= names
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            loads.add(node.id)
        else:
            exported |= _all_names(node)
    return bool(bound & (loads | exported))


def _evaluated_now(node: ast.AST, lazy_annotations: bool) -> list[ast.AST]:
    """The child nodes that run when *node* runs: a function's body runs when
    called, while its defaults, decorators and (unless deferred) annotations
    run when it is defined."""
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        return list(ast.iter_child_nodes(node))
    args = node.args
    now: list[ast.AST] = [*args.defaults, *(d for d in args.kw_defaults if d is not None)]
    if isinstance(node, ast.Lambda):
        return now
    now += node.decorator_list
    if not lazy_annotations:
        every = [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
        now += [a.annotation for a in every if a is not None and a.annotation is not None]
        now += [node.returns] if node.returns is not None else []
    return now


def _binds(node: ast.Import | ast.ImportFrom, package: str) -> set[str] | None:
    """The names an import binds to *package*; None for a star import of it."""
    if isinstance(node, ast.Import):
        return {a.asname or package for a in node.names if a.name.split(".")[0] == package}
    if node.level or (node.module or "").split(".")[0] != package:
        return set()
    names = {a.asname or a.name for a in node.names}
    return None if "*" in names else names


def _all_names(node: ast.AST) -> set[str]:
    """The strings an ``__all__`` assignment lists, else nothing."""
    if not isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)) or node.value is None:
        return set()
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    if not any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
        return set()
    return {
        c.value
        for c in ast.walk(node.value)
        if isinstance(c, ast.Constant) and isinstance(c.value, str)
    }


def package_calls(
    package: str,
    callers: Iterable[tuple[str, str | None]],
    importers: Iterable[str] = (),
    *,
    read_at_import: bool = False,
) -> dict[str, Any]:
    """A package's production call sites as :func:`next_step` reads them.

    *callers* are ``(caller symbol id, its symbol kind)`` per call site the
    index proved (``external_call_sites``); a kind outside function and method
    (a module-level assignment, a class body, ``None`` for the module itself or
    a call in a function's signature, such as a default value) runs the call at
    import time. *importers* are the production files that import the package
    at their top level: one that holds none of the calling functions imports it
    for something the step cannot move (a side effect, a re-export, an
    attribute read), so the package counts as needed at import time.
    *read_at_import* is the host's proof of another import-time use: an importer
    reading the package outside its functions (:func:`reads_at_import`), or
    import-time code that calls one of the calling functions.
    """
    callers = list(callers)
    functions = sorted({sid for sid, kind in callers if kind in CALLED_KINDS})
    calling_files = {file_of_symbol(sid) for sid in functions}
    return {
        "kind": PACKAGE_CALLS,
        "package": package,
        "callers": functions[:_NAMED_CALLERS],
        "callers_total": len(functions),
        "at_import": read_at_import
        or any(kind not in CALLED_KINDS for _, kind in callers)
        or any(path not in calling_files for path in importers),
    }


@dataclass(frozen=True)
class Silence:
    """Why a leading row has no next step (:func:`explain`).

    *reason* is the silent lexicon family that holds the time (``wait``,
    ``spine``, ``response_write``, ``db_write`` ...), or why no family does:
    :data:`NO_INSIDE`, :data:`IMPORT_TIME`, :data:`NO_LEXICON`, :data:`OWN`,
    :data:`SPREAD`, :data:`WRAPPER`, or :data:`UNNAMED` (a callee no rule
    reads). *callee* is the heaviest callee behind it, *share* that callee's
    family's share of the function's time and *kind* the callee's ``inside``
    kind (``repo``, ``library`` ...).
    """

    reason: str
    callee: str = ""
    share: float | None = None
    kind: str | None = None


#: :class:`Silence` reasons when no lexicon family names the time.
NO_INSIDE = "no_inside"
IMPORT_TIME = "import_time"
NO_LEXICON = "no_lexicon"
OWN = "own"
SPREAD = "spread"
WRAPPER = "wrapper"
UNNAMED = "unnamed"


def next_step(
    row: Mapping[str, Any],
    language: str,
    findings: Iterable[Mapping[str, Any]] = (),
) -> NextStep | None:
    """The next step for one measured *row*, or ``None`` (silence).

    *row* carries ``inside``, ``drivers``, ``workload_name``, ``workload_class``
    and ``symbol_id`` (a ``functions`` route row; ``inside`` and ``drivers`` as
    lists). *language* is the function's file language (``python``, ``go``,
    ``javascript`` ...). *findings* are :func:`static_finding` dicts: those on the
    function or naming it or its drivers in a loop are read, the rest ignored;
    and :func:`package_calls` facts, which an import row reads.
    """
    found = explain(row, language, findings)
    return found if isinstance(found, NextStep) else None


def explain(
    row: Mapping[str, Any],
    language: str,
    findings: Iterable[Mapping[str, Any]] = (),
) -> NextStep | Silence | None:
    """:func:`next_step`, or the :class:`Silence` that says why there is none.

    ``None`` only when the row's workload does not lead (a unit-test or a
    benchmark run): those rows speak elsewhere and take no verdict.
    """
    inside = _items(row.get("inside"))
    symbol = row.get("symbol_id") or ""
    findings = list(findings)
    if row.get("workload_class") not in STEP_CLASSES:
        return None
    if not inside:
        return Silence(NO_INSIDE)
    if is_import_row(symbol):
        lead = _lead(inside)
        silent = Silence(IMPORT_TIME, str(lead.get("name") or ""), lead.get("share"))
        return _unused_import(row, inside, findings) or silent
    if template_row_line(symbol) is not None:
        # A template line: only the per-item count speaks (the function steps are
        # worded for a function); otherwise the verdict names what its time went to.
        lead = _lead(inside)
        return _count_per_item(row, symbol, lead, findings) or Silence(
            UNNAMED, str(lead.get("name") or ""), lead.get("share"), lead.get("kind")
        )
    lang = _family(language)
    if lang in _NO_LEXICON:
        return Silence(NO_LEXICON)
    return _read_time(row, symbol, inside, lang, findings)


def _count_per_item(
    row: Mapping[str, Any],
    symbol: str,
    lead: Mapping[str, Any],
    findings: Sequence[Mapping[str, Any]],
) -> NextStep | None:
    """The step of a template line whose time is a query its loop runs per item
    to count rows: Jinja's call frame (:data:`_TEMPLATE_CALL`) holds
    :data:`DOMINANT` of the line, its heaviest leaf is the database
    (:data:`_DB_LEAVES`), and the host read the line as one count of a loop
    variable's relationship (a :data:`TEMPLATE_COUNT` fact)."""
    leaf = _template_query_leaf(lead)
    fact = next(
        (f for f in findings if f.get("kind") == TEMPLATE_COUNT and f.get("symbol") == symbol),
        None,
    )
    if leaf is None or fact is None:
        return None
    share = float(lead.get("share") or 0.0)
    item, attr = str(fact["receiver"]), str(fact["attr"])
    expr = f"{item}.{attr}.all()|length" if fact.get("loads_rows") else f"{item}.{attr}.count()"
    does = (
        f"loads every row of {item}.{attr} to count them"
        if fact.get("loads_rows")
        else f"sends one count query for {item}.{attr}"
    )
    return NextStep(
        rule=COUNT_PER_ITEM,
        why=(
            f"{_pct(share)} of its time is Jinja's call ({_short(str(lead.get('name')))}) running "
            f"`{expr}`, a database read ({leaf}), which {does} once per {item} of its for loop"
        ),
        next=(
            f"N+1: count every {item}'s {attr} in one grouped query for the page "
            f"(GROUP BY the {item} key, over every {item} the loop lists, 0 for one with none) "
            "and read each count from it"
        ),
        verify=row_verify_command(row),
        callee=str(lead.get("name") or ""),
        share=round(share, 4),
        leaf=leaf,
    )


def template_query_line(inside: Any) -> bool:
    """Whether a template row's measured ``inside`` may take the per-item count
    step: Jinja's call frame leads it with a database leaf. The host reads the
    template's source only for such a row."""
    items = _items(inside)
    return bool(items) and _template_query_leaf(_lead(items)) is not None


def _template_query_leaf(lead: Mapping[str, Any]) -> str | None:
    """The database leaf of a template line's lead callee, when that callee is
    Jinja's call frame holding :data:`DOMINANT` of the line; None otherwise."""
    leaf = lead.get("leaf") if isinstance(lead.get("leaf"), Mapping) else {}
    leaf_name = str(leaf.get("name") or "")
    called = bool(_names(str(lead.get("name") or "")) & _TEMPLATE_CALL)
    if not called or float(lead.get("share") or 0.0) < DOMINANT:
        return None
    return _short(leaf_name) if _names(leaf_name) & _DB_LEAVES else None


def _read_time(
    row: Mapping[str, Any],
    symbol: str,
    inside: Sequence[Mapping[str, Any]],
    lang: str,
    findings: Sequence[Mapping[str, Any]],
) -> NextStep | Silence:
    """:func:`explain` for a leading function row in a language with a lexicon."""
    eager = _eager_default(row, symbol, inside, lang, findings)
    if eager is not None:
        return eager
    own_static = [f for f in findings if _on(f, symbol)]
    drivers = _items(row.get("drivers"))
    picked = _picked(inside, lang, own_static, symbol, drivers)
    if isinstance(picked, Silence):
        return picked
    family, share, group = picked
    family, loop = _refine(
        family,
        group,
        inside,
        lang,
        symbol,
        drivers,
        findings,
        row.get("workload_class"),
        _driven_above(row, symbol, findings),
    )
    lead = _lead(group)
    lazy = _lazy_rows(group, own_static) if family == "db_read" and not loop else None
    if _no_step(family, loop, lazy, drivers):
        reason = _silence_reason(family, group, symbol, findings)
        return Silence(reason, str(lead.get("name") or ""), round(share, 4), lead.get("kind"))
    ctx = _Ctx(lang, family, group, share, lead, drivers, loop, lazy)
    return _step(row, ctx, _agreeing(own_static, family))


def _silence_reason(
    family: str,
    group: Sequence[Mapping[str, Any]],
    symbol: str,
    findings: Sequence[Mapping[str, Any]],
) -> str:
    """The family, or :data:`_OWN_LOOP_READ` for a read a loop of the function itself runs."""
    return _OWN_LOOP_READ if family == "db_read" and _own_loop(group, symbol, findings) else family


def _no_step(
    family: str,
    loop: str | None,
    lazy: Mapping[str, Any] | None,
    drivers: Sequence[Mapping[str, Any]],
) -> bool:
    """A silent family, or a database read nothing shows repeating: no loop, no
    per-row lazy load and no middleware driver (module docstring). Ceiling: a
    loop in the function itself stays silent too, since the stored finding does
    not say whether it already reads in chunks (an ``IN`` over 500 ids per pass);
    upgrade path: carry the finding's ``chunked_iteration`` into
    :func:`static_finding` and name an own unchunked loop as the N+1."""
    if family == "db_read":
        return not (loop or lazy or _middleware(drivers))
    return family in _SILENT


def _step(row: Mapping[str, Any], ctx: _Ctx, static: Mapping[str, Any] | None) -> NextStep:
    """The step a rule names for *ctx*, with the static cause that agrees with it."""
    family, share, lead = ctx.family, ctx.share, ctx.lead
    why, step = _WORDS[family](ctx)
    leaf = lead.get("leaf") if isinstance(lead.get("leaf"), Mapping) else None
    return NextStep(
        rule=family,
        why=f"{static['reason']} (measured: {why})" if static and static.get("reason") else why,
        next=step,
        verify=row_verify_command(row),
        callee=str(lead.get("name") or ""),
        share=round(share, 4),
        leaf=str(leaf["name"]) if leaf and family in _LEAF_RULES else None,
        static=static["kind"] if static else None,
    )


def _eager_default(
    row: Mapping[str, Any],
    symbol: str,
    inside: Sequence[Mapping[str, Any]],
    lang: str,
    findings: Sequence[Mapping[str, Any]],
) -> NextStep | None:
    """The eager ``setdefault`` step: the function's own dominant callee is a
    value it builds as one, or this row is that build and a driver holding
    :data:`DOMINANT` of its time builds it so."""
    facts = _eager_facts(findings) if lang == "python" else {}
    found = _eager_build(symbol, row, inside, facts) if facts and symbol else None
    if found is None:
        return None
    why, fact, (call, line), where, callee, share = found
    return NextStep(
        rule=EAGER_DEFAULT,
        why=(
            f"{why} as the default of setdefault on line {line}: the default is built before "
            "the lookup, so one is built on every call, even when the key is already there"
        ),
        next=_eager_next(fact["file_path"], line, call, where),
        verify=row_verify_command(row),
        callee=callee,
        share=round(share, 4),
    )


def _unused_import(
    row: Mapping[str, Any],
    inside: Sequence[Mapping[str, Any]],
    findings: Iterable[Mapping[str, Any]],
) -> NextStep | None:
    """An import row's step: its heaviest item is a library the run never ran,
    which the repo calls only from inside functions (module docstring). A repo
    module the import loads is that module's own row, so it never leads here."""
    own = [c for c in inside if not _is_module_import(c)]
    if not own:
        return None
    lead = _lead(own)
    share = float(lead.get("share") or 0.0)
    package = str(lead.get("name") or "")
    if share < IMPORT_LEADS or package not in never_called([lead]):
        return None
    fact = next(
        (f for f in findings if f.get("kind") == PACKAGE_CALLS and f.get("package") == package),
        None,
    )
    if fact is None or fact.get("at_import") or not fact.get("callers"):
        return None
    where = _callers_words(fact)
    return NextStep(
        rule="unused_import",
        why=f"{_pct(share)} of this import loads {package}, and no sample of the run ran {package}",
        next=(
            f"import {package} inside {where}, not at module level, so a run that never calls "
            f"them skips loading it; a name the module reads from {package} at import time keeps "
            "the load, so move that read too"
        ),
        verify=row_verify_command(row),
        callee=package,
        share=round(share, 4),
    )


def _callers_words(fact: Mapping[str, Any]) -> str:
    """The functions a :func:`package_calls` fact proves call its package, in words."""
    callers = [str(c) for c in fact["callers"]]
    total = int(fact.get("callers_total") or len(callers))
    files = {file_of_symbol(c) for c in callers}
    named = _and([_fn(c) for c in callers]) + (f" in {files.pop()}" if len(files) == 1 else "")
    if total == 1:
        return f"{named}, the one function that calls it"
    if total <= len(callers):
        return f"{named}, the functions that call it"
    return f"the {total} functions that call it"


def _is_module_import(item: Mapping[str, Any]) -> bool:
    """An import row's item naming a repo module it imports (``profile_convert``
    names those by path, kind ``import``), not the machinery or a library."""
    return item.get("kind") == "import" and str(item.get("name") or "").endswith(".py")


def _eager_facts(findings: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """The eager default facts among *findings*, by function symbol id."""
    return {f["symbol"]: f for f in findings if f.get("kind") == EAGER_DEFAULT and f.get("symbol")}


def _eager_build(
    symbol: str,
    row: Mapping[str, Any],
    inside: Sequence[Mapping[str, Any]],
    facts: Mapping[str, Mapping[str, Any]],
) -> tuple[Any, ...] | None:
    return _own_eager_build(symbol, inside, facts) or _driver_eager_build(symbol, row, facts)


def _own_eager_build(
    symbol: str, inside: Sequence[Mapping[str, Any]], facts: Mapping[str, Mapping[str, Any]]
) -> tuple[Any, ...] | None:
    """A dominant callee of the function that is one of its own eager defaults."""
    own = facts.get(symbol)
    for callee in inside if own is not None else ():
        share = float(callee.get("share") or 0.0)
        if share < DOMINANT or callee.get("kind") in ("own", "wait"):
            continue
        name = str(callee.get("name") or "")
        build = next((b for b in own["builds"] if _builds(name, b[0])), None)
        if build is not None:
            why = f"{_pct(share)} of it builds {build[0]}() ({_short(name)})"
            return why, own, build, None, name, share
    return None


def _driver_eager_build(
    symbol: str, row: Mapping[str, Any], facts: Mapping[str, Mapping[str, Any]]
) -> tuple[Any, ...] | None:
    """On a constructor's row, a driver holding :data:`DOMINANT` of its time that
    builds its class as an eager default."""
    if not _built_class(symbol):
        return None
    frame = _frame_of(symbol)
    for driver in _items(row.get("drivers")):
        share = float(driver.get("share") or 0.0)
        fact = facts.get(str(driver.get("symbol") or ""))
        if share < DOMINANT or fact is None:
            continue
        build = next((b for b in fact["builds"] if _builds(frame, b[0])), None)
        if build is not None:
            where = _fn(str(driver["symbol"]))
            why = f"{where}, which drives {_pct(share)} of its time, builds a {build[0]}"
            return why, fact, build, where, build[0], share
    return None


def _builds(callee: str, call: str) -> bool:
    """Whether the profile's *callee* is the value *call* builds: the called
    function itself, or the constructor of the class it names. A call written
    with a module or class in front (``hot.Tracker``) must name the frame's
    (``pkg.cheap.Tracker.__init__`` is no ``hot.Tracker()``); ``self`` and
    ``cls`` name nothing a frame shows."""
    segs = _short(callee).split(".")
    if segs[-1] in _CONSTRUCTORS:
        segs = segs[:-1]
    want = call.split(".")
    if want[0] in ("self", "cls"):
        want = want[-1:]
    return len(segs) >= len(want) and segs[-len(want) :] == want


def _frame_of(symbol: str) -> str:
    """A symbol id as a profile frame names it: ``pkg/hot.py::Tracker::__init__``
    -> ``pkg.hot.Tracker.__init__`` (a package's ``__init__.py`` is the package)."""
    path, _, rest = base_symbol_id(symbol).partition("::")
    module = path.rsplit(".", 1)[0].split("/")
    if module[-1] == "__init__":
        module = module[:-1]
    return ".".join([*module, *rest.split("::")])


def _built_class(symbol: str) -> str:
    """The class a constructor row builds (``m.py::Tracker::__init__``), else ``""``."""
    parts = base_symbol_id(symbol).split("::")
    return parts[-2] if len(parts) >= 3 and parts[-1] in _CONSTRUCTORS else ""


def _eager_next(file_path: str, line: int, call: str, where: str | None) -> str:
    at = f"at {file_path}:{line}" + (f" in {where}" if where else "")
    return (
        f"{at}, build the default only when the key is missing: with the mapping and the key "
        f"evaluated once, d[key] if key in d else d.setdefault(key, {call}(...)) keeps the value "
        f"a plain dict stores and returns; leave it eager only if building a {call} has a side "
        "effect every call needs"
    )


def _and(names: Sequence[str]) -> str:
    """``a``, ``a and b``, ``a, b and c``."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _items(value: Any) -> list[Mapping[str, Any]]:
    return [item for item in value or () if isinstance(item, Mapping)]


def _lead(group: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    return max(group, key=lambda c: c.get("share") or 0.0)


def _dominant(
    inside: Sequence[Mapping[str, Any]],
    lang: str,
    own_static: Sequence[Mapping[str, Any]],
    symbol: str,
    cache: bool = True,
) -> tuple[str, float, list[Mapping[str, Any]]] | Silence:
    """The callee family holding :data:`DOMINANT` of the time, its share and callees;
    a :class:`Silence` for own code, an unknown callee, no family that large, or a
    thin wrapper named like its callee. *cache* False reads a cache round trip
    as the callee of its own it was before that rule."""
    families: dict[str, float] = {}
    members: dict[str, list[Mapping[str, Any]]] = {}
    for callee in inside:
        family = _classify(callee, lang, own_static, cache)
        families[family] = families.get(family, 0.0) + float(callee.get("share") or 0.0)
        members.setdefault(family, []).append(callee)
    family, share = max(families.items(), key=lambda kv: (kv[1], kv[0]))
    top = _lead(members[family])
    lead = str(top.get("name"))
    reason = _unnamed_reason(family, share)
    if reason is not None:
        return Silence(reason, "" if reason == OWN else lead, round(share, 4), top.get("kind"))
    # A V8 pattern's source is no call name (``RegExp: ^\/api\/end`` under ``end``).
    if not lead.startswith("RegExp: ") and _last(symbol.rsplit("::", 1)[-1]) == _last(lead):
        # A thin wrapper: the cost belongs to whoever calls it.
        return Silence(WRAPPER, lead, round(share, 4), top.get("kind"))
    return family, share, members[family]


def _picked(
    inside: Sequence[Mapping[str, Any]],
    lang: str,
    own_static: Sequence[Mapping[str, Any]],
    symbol: str,
    drivers: Sequence[Mapping[str, Any]],
) -> tuple[str, float, list[Mapping[str, Any]]] | Silence:
    """:func:`_dominant` as it read before the cache round trip rule, unless
    that rule names the time and the run measured at least
    :data:`_CACHE_CALLERS` callers of it (one caller may read it once per
    request already). Any other outcome, a silence included, is the old one,
    so two cache callees pooled into one family never move another row."""
    before = _dominant(inside, lang, own_static, symbol, cache=False)
    if len(_cache_callers(drivers)) < _CACHE_CALLERS:
        return before
    picked = _dominant(inside, lang, own_static, symbol)
    if isinstance(picked, Silence) or picked[0] != CACHE_ROUND_TRIP:
        return before
    return picked


def _unnamed_reason(family: str, share: float) -> str | None:
    """Why no rule reads the largest family: :data:`SPREAD`, :data:`OWN` or
    :data:`UNNAMED`; ``None`` when a rule does."""
    if share < DOMINANT:
        return SPREAD
    if family == "own":
        return OWN
    return UNNAMED if family.startswith("other:") else None


def _refine(
    family: str,
    group: Sequence[Mapping[str, Any]],
    inside: Sequence[Mapping[str, Any]],
    lang: str,
    symbol: str,
    drivers: Sequence[Mapping[str, Any]],
    findings: Sequence[Mapping[str, Any]],
    workload_class: Any,
    above: Mapping[str, Collection[str]] | None = None,
) -> tuple[str, str | None]:
    """A database family split into read and write, with the loop that repeats it:
    a write a loop repeats in one entry point run is ``db_write_loop``; one
    grouped or ``IN`` read that no loop repeats (in a caller or in the function
    itself) is ``db_grouped``; *above* are the callers past the drivers that
    drive most of it (:data:`DRIVEN_ABOVE`); a regex run by a function whose job is matching
    its input (a lexer, a parser, a router) is the work (``regex_work``)."""
    if family == "regex_match":
        # Building a matcher per call is no matching, even in a lexer.
        work = _matching_is_the_job(symbol) and not _matcher_built_per_call(group, lang)
        return ("regex_work" if work else family), None
    if family != "database":
        return family, None
    family = _database_family(group, symbol)
    loop = _loop_owner(symbol, drivers, findings, above)
    if family == "db_write" and loop and workload_class == "entry_point":
        family = "db_write_loop"
    if (
        family == "db_read"
        and not loop
        and _one_grouped_read(group, inside, lang, symbol, findings)
    ):
        family = "db_grouped"
    return family, loop


def _own_loop(
    group: Sequence[Mapping[str, Any]], symbol: str, findings: Sequence[Mapping[str, Any]]
) -> bool:
    """A database loop in the function *symbol* whose sink may be its read."""
    read = _last(str(_lead(group).get("name") or ""))
    return any(
        f.get("kind") == "io_in_loop"
        and f.get("boundary") == "db"
        and _on(f, symbol)
        and _sink_may_be(f.get("sink"), read)
        for f in findings
    )


# --- classification ----------------------------------------------------------


def _family(language: str) -> str:
    if language in ("typescript", "javascript", "tsx", "jsx"):
        return "javascript"
    if language in ("java", "kotlin", "scala"):
        return "jvm"
    return language


def _last(name: str) -> str:
    """The last segment of a frame name: ``gorm.io/gorm.(*DB).First`` -> ``First``."""
    return name.split(" (inline)")[0].rsplit("/", 1)[-1].rsplit(".", 1)[-1].rsplit("::", 1)[-1]


def _short(name: str) -> str:
    """A frame name without its Go module path: ``gorm.io/gorm.(*DB).First`` -> ``gorm.(*DB).First``."""
    return name.split(" (inline)")[0].rsplit("/", 1)[-1]


def _names(name: str) -> set[str]:
    """The spellings a lexicon set may hold for *name*: last segment, the last two
    (``os.Stat``, ``Connection.execute``, ``(*Context).Next``), and the short name."""
    short = _short(name)
    segs = short.split(".")
    out = {segs[-1], short}
    if len(segs) >= 2:
        out.add(".".join(segs[-2:]))
    return out


#: Spine names any library may also use for its own work (``celery.dispatch``).
_GENERIC_SPINE = frozenset({"handle", "next", "dispatch"})


def is_request_chain(name: str) -> bool:
    """Whether the frame *name* is the framework's request chain (router and
    middleware) by a name only that chain uses: the ``spine`` family without
    its one-word names (:data:`_GENERIC_SPINE`)."""
    return bool(_names(name) & (_SPINE - _GENERIC_SPINE))


def _receiver(name: str) -> str:
    segs = _short(name).split(".")
    return segs[-2].strip("(*)") if len(segs) >= 2 else ""


def _db_package(name: str) -> bool:
    """A Go frame from a database package (``classify_io_kind`` on its import path)."""
    head = name.split(".(", 1)[0] if ".(" in name else name.rsplit(".", 1)[0]
    return any(classify_io_kind(p) == "db" for p in (head, head.rsplit("/", 1)[-1]) if p)


@dataclass(frozen=True)
class _Callee:
    """One ``inside`` item, read once for the lexicon rules."""

    name: str
    kind: Any
    names: set[str]
    leaf: str
    leaf_names: set[str]
    #: The leaf holds :data:`LEAF_LEADS` of the callee's time.
    leaf_leads: bool
    #: The leaf's share of the function's time.
    leaf_share: float
    lang: str
    #: A static finding on the function says it spawns a process.
    spawns: bool
    #: A Django ``lazy_load_in_loop`` finding sits on the function.
    lazy_rows: bool


def _read_callee(
    callee: Mapping[str, Any], lang: str, own_static: Sequence[Mapping[str, Any]]
) -> _Callee:
    name = str(callee.get("name") or "")
    leaf = callee.get("leaf") if isinstance(callee.get("leaf"), Mapping) else {}
    leaf_name = str(leaf.get("name") or "")
    share = callee.get("share") or 0.0
    return _Callee(
        name=name,
        kind=callee.get("kind"),
        names=_names(name),
        leaf=leaf_name,
        leaf_names=_names(leaf_name) if leaf_name else set(),
        leaf_leads=bool(leaf_name) and (leaf.get("share") or 0.0) >= LEAF_LEADS * share,
        leaf_share=float(leaf.get("share") or 0.0),
        lang=lang,
        spawns=any(f.get("boundary") == "subprocess" for f in own_static),
        lazy_rows=lang == "python" and any(_django_lazy(f) for f in own_static),
    )


def _filesystem_callee(c: _Callee) -> bool:
    if c.names & (_FS_METADATA | _DIR_WALK | _FS_QUALIFIED):
        return True
    # A library whose time is a filesystem call, or a name other libraries share
    # (``walk``, ``exists``) whose stacks end in the filesystem.
    fs_leaf = bool(c.leaf_names & (_FS_METADATA | _DIR_WALK))
    return fs_leaf and (c.leaf_leads or bool(c.names & _FS_AMBIGUOUS))


def _response_write_callee(c: _Callee) -> bool:
    if c.names & _RESPONSE_WRITE:
        return True
    return bool(c.names & _WRITE_AMBIGUOUS and c.leaf_names & _SOCKET_WRITE)


def _regex_callee(c: _Callee) -> bool:
    if c.names & _REGEX_COMPILE:
        return True
    return (
        c.lang == "python" and _last(c.name) == "_compile" and _last(c.leaf) in _PY_RE_MISS_LEAVES
    )


def _jvm_owner(name: str) -> tuple[str, str] | None:
    """A JVM frame's class with its package and its method, in any spelling
    (``java/util/regex/Matcher.matches()Z_[j]`` -> ``java.util.regex.Matcher``, ``matches``)."""
    parsed = parse_jvm_frame(name)
    return (".".join((*parsed.package, parsed.cls)), parsed.method) if parsed else None


def _regex_run(name: str, kind: Any, lang: str) -> str | None:
    """``per_call`` for a call that compiles its pattern each time, ``match`` for a
    matcher run on a built pattern, ``None`` for anything else."""
    if lang == "javascript":
        return "match" if name.startswith("RegExp: ") else None
    if lang == "go":
        bare = name.split(" (inline)")[0]
        if bare in _GO_REGEX_PER_CALL:
            return "per_call"
        return "match" if _GO_REGEX_RUNS.fullmatch(bare) else None
    if lang == "jvm":
        owner = _jvm_owner(name)
        if owner is None:
            return None
        if owner[1] in _JVM_REGEX_PER_CALL.get(owner[0], ()):
            return "per_call"
        if owner[1] in _JVM_MATCHER_SETUP.get(owner[0], ()):
            return "setup"
        return "match" if owner[1] in _JVM_REGEX_RUNS.get(owner[0], ()) else None
    if lang == "python":
        found = _PY_CPROFILE_PATTERN.fullmatch(name)
        # pyinstrument's short spelling only for the built-in: a class of one's own
        # named ``Pattern`` has a file, so it is no native frame.
        short = kind == "native" and _receiver(name) == "Pattern"
        verb = found.group(1) if found else (_last(name) if short else "")
        return "match" if verb in _PY_PATTERN_VERBS else None
    return None


def _matcher_built_per_call(group: Sequence[Mapping[str, Any]], lang: str) -> bool:
    """Whether ``Pattern.matcher`` holds more than half of a JVM regex family's
    time: the one regex lever a frame names well enough to state. Replace, search
    and split frames do not say whether the pattern needs a fixed character, so
    they keep the matching step."""
    if lang != "jvm":
        return False
    total = sum(float(c.get("share") or 0.0) for c in group)
    built = sum(
        float(c.get("share") or 0.0)
        for c in group
        if _regex_run(str(c.get("name")), c.get("kind"), lang) == "setup"
    )
    return built * 2 > total


def _regex_machinery(leaf: str, lang: str) -> bool:
    """Whether a leaf is the regex engine itself, not a callback it ran."""
    if lang == "go":
        return leaf.startswith(("regexp.", "regexp/syntax."))
    if lang == "jvm":
        owner = _jvm_owner(leaf)
        return owner is not None and owner[0].startswith(("java.util.regex.", "kotlin.text."))
    if lang == "python":
        # Only the compiled pattern's own C methods: a bare ``_parse`` may be a callback's.
        return _regex_run(leaf, "native", lang) is not None
    return lang == "javascript" and leaf.startswith("RegExp: ")


def _regex_match_callee(c: _Callee) -> bool:
    """A regular expression run in the callee's own frames; a callee whose time
    ends in something else (a replacement callback's file read) is not one."""
    if _regex_run(c.name, c.kind, c.lang) is None:
        return False
    return not c.leaf_leads or _regex_machinery(c.leaf, c.lang)


def _reflection_callee(c: _Callee) -> bool:
    if c.lang == "go":
        return c.name.startswith("reflect.")
    return c.lang == "jvm" and _last(c.name) == "invoke" and _receiver(c.name) == "Method"


def _path_callee(c: _Callee) -> bool:
    if c.lang != "python" or not c.names & _PATH_PARSE:
        return False
    return bool(c.names & _PATH_INTERNALS) or _last(c.leaf) in _PATH_INTERNALS


def _library_copy_callee(c: _Callee) -> bool:
    """A library call whose leaf is a deep copy (:data:`LIBRARY_COPIES`) holding
    :data:`LEAF_LEADS` of the call and :data:`COPY_LEADS` of the function itself, so
    two callees that each copy a little never pool into one step about the first."""
    return (
        c.kind == "library"
        and c.leaf_leads
        and c.leaf_share >= COPY_LEADS
        and _last(c.leaf) in LIBRARY_COPIES
    )


def _cgo_callee(c: _Callee) -> bool:
    return c.name == _GO_CGO or (c.lang == "go" and c.leaf == _GO_CGO and c.leaf_leads)


def _cache_round_trip_callee(c: _Callee) -> bool:
    """A cache lookup whose heaviest leaf is the network: each call asks the
    cache server, a hit included."""
    lookup = bool(_CACHE_WRAPPER.search(c.name)) or bool(c.names & _CACHE_READS)
    return c.lang == "python" and lookup and _last(c.leaf) in _NETWORK_IO


#: The lexicon, in order: the first rule that holds names a callee's family.
#: ``other`` keeps the callee as a family of its own (its own row, or rendering).
_RULES: tuple[tuple[str, Callable[[_Callee], bool]], ...] = (
    ("own", lambda c: c.kind == "own"),
    ("other", lambda c: c.kind == "repo"),
    ("import", lambda c: c.kind == "import" or (c.lang == "python" and bool(c.names & _IMPORT_PY))),
    ("sleep", lambda c: c.kind == "wait" and bool(c.names & _SLEEP)),
    # A child-process wait, when a static finding says the function spawns one.
    ("subprocess", lambda c: c.kind == "wait" and c.spawns and _last(c.name) in _CHILD_WAITS),
    ("wait", lambda c: c.kind == "wait"),
    (CACHE_ROUND_TRIP, _cache_round_trip_callee),
    # Before the name sets: a V8 pattern's source can end in any word (``\/end``).
    ("regex_match", _regex_match_callee),
    ("spine", lambda c: bool(c.names & _SPINE)),
    ("response_write", _response_write_callee),
    ("database", lambda c: _database(c.name, c.lang)),
    # A lazy related read counts only where a typed loop over model rows makes it.
    ("database", lambda c: c.lazy_rows and _django_related(c.name) is not None),
    ("template_reread", lambda c: bool(c.names & _TEMPLATE_LOAD)),
    (
        "template_include",
        lambda c: bool(c.names & _TEMPLATE_RENDER and c.leaf_names & _FS_METADATA),
    ),
    (
        "template_reread",
        lambda c: bool(c.names & _TEMPLATE_RENDER and c.leaf_names & _FILE_READ_LEAVES),
    ),
    ("other", lambda c: bool(c.names & _TEMPLATE_RENDER)),  # rendering itself is the work
    # Before the filesystem rule: the metadata scan's leaves are file reads and stats.
    ("package_metadata", lambda c: c.lang == "python" and bool(c.names & _PACKAGE_METADATA)),
    ("etag", lambda c: bool(c.names & _ETAG)),
    ("filesystem", _filesystem_callee),
    ("hash", lambda c: bool(c.names & _HASH)),
    ("subprocess", lambda c: _subprocess(c.name, c.lang)),
    ("regex_compile", _regex_callee),
    ("input_decode", lambda c: bool(c.names & _STREAM_DECODE)),
    ("parse", lambda c: bool(c.names & _PARSE)),
    ("deep_copy", lambda c: bool(c.names & _DEEP_COPY)),
    # A library call whose own time is mostly a deep copy of a whole value.
    ("library_copy", _library_copy_callee),
    ("map_build", lambda c: c.lang == "go" and bool(_GO_MAP.match(c.name))),
    ("reflection", _reflection_callee),
    ("path_parse", _path_callee),
    # cgo time with nothing above it saying what it is.
    ("unknown_native", _cgo_callee),
)


def _classify(
    callee: Mapping[str, Any],
    lang: str,
    own_static: Sequence[Mapping[str, Any]],
    cache: bool = True,
) -> str:
    """The lexicon family of one ``inside`` item; ``other:<name>`` when none fits."""
    c = _read_callee(callee, lang, own_static)
    family = next(
        (f for f, holds in _RULES if (cache or f != CACHE_ROUND_TRIP) and holds(c)), "other"
    )
    return f"other:{c.name}" if family == "other" else family


def _cache_callers(drivers: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The measured callers holding at least :data:`ALSO` of the time, largest first."""
    held = [d for d in drivers if (d.get("share") or 0.0) >= ALSO]
    return sorted(held, key=lambda d: -(d.get("share") or 0.0))


def _database(name: str, lang: str) -> bool:
    last = _last(name)
    if lang == "go":
        return last in _GO_DB_EXEC and _db_package(name)
    if lang == "python":
        receiver = _receiver(name)
        if receiver == "QuerySet":
            return last in _DJANGO_EVALUATE
        return receiver in _PY_DB_RECEIVERS and (last in _PY_DB_VERBS or last in _DB_WRITE_VERBS)
    if lang == "javascript":
        return last in _JS_DB_READS
    if lang == "jvm":
        return _receiver(name) in _JVM_DB_RECEIVERS and (
            last in _JVM_DB_VERBS or last in _DB_WRITE_VERBS
        )
    return False


def _django_related(name: str) -> str | None:
    """``object`` for a Django forward or one-to-one related read, ``collection``
    for a related manager's frame, else ``None``."""
    segs = _short(name).split(".")
    if ".".join(segs[-2:]) in _DJANGO_RELATED_OBJECT:
        return "object"
    if "<locals>" in segs and _receiver(name) in _DJANGO_RELATED_MANAGERS:
        return "collection"
    return None


def _django_lazy(finding: Mapping[str, Any]) -> bool:
    return (
        finding.get("kind") == _LAZY_LOAD
        and finding.get("orm") == "django"
        and bool(finding.get("relationship"))
        and bool(finding.get("eager_load"))
    )


def _lazy_rows(
    group: Sequence[Mapping[str, Any]], own_static: Sequence[Mapping[str, Any]]
) -> Mapping[str, Any] | None:
    """A Django ``lazy_load_in_loop`` finding on the function whose access kind
    the measured database callees agree with: a forward or one-to-one read for
    ``select_related``; a related manager's frame for ``prefetch_related`` (a
    bare queryset evaluation may be the rows' own query). The finding typed the
    loop over model rows, so the read repeats per row."""
    kinds = {_django_related(str(c.get("name") or "")) for c in group}
    for finding in own_static:
        if not _django_lazy(finding):
            continue
        wants = (
            "object" if str(finding["eager_load"]).startswith("select_related") else "collection"
        )
        if wants in kinds:
            return finding
    return None


def _sink_may_be(sink: Any, call: str) -> bool:
    """Whether a loop finding's sink call (``Find``, ``db.Find(&rows)``) may be
    *call*; a finding that names no sink may be any call."""
    return not sink or _last(str(sink).split("(")[0]) == call


def _one_grouped_read(
    group: Sequence[Mapping[str, Any]],
    inside: Sequence[Mapping[str, Any]],
    lang: str,
    symbol: str,
    findings: Sequence[Mapping[str, Any]],
) -> bool:
    """One database call (the family's only one, whatever its share) whose query
    the run saw built with a GROUP BY or an ``IN`` (:data:`_GO_GROUPED`,
    :data:`_PY_GROUPED`) or the function's Go source builds so
    (:func:`grouped_read_fact`), and no database loop in the function repeats
    it: it already loads every item's rows at once."""
    if len(group) != 1:
        return False
    seen = any(_grouping_builder(c, lang) for c in inside) or any(
        f.get("kind") == GROUPED_READ and f.get("symbol") == symbol for f in findings
    )
    return seen and not _own_loop(group, symbol, findings)


def _grouping_builder(callee: Mapping[str, Any], lang: str) -> bool:
    name = str(callee.get("name") or "")
    if callee.get("kind") != "library":
        return False
    if lang == "go":
        return bool(_names(name) & _GO_GROUPED) and _db_package(name)
    return lang == "python" and bool(_names(name) & _PY_GROUPED)


def _subprocess(name: str, lang: str) -> bool:
    if lang == "go":
        return name.startswith("os/exec.")
    if lang == "python":
        return _receiver(name) == "Popen" or (
            name.startswith("subprocess.") and _last(name) in PY_SUBPROC_METHODS
        )
    if lang == "javascript":
        return _last(name) in {"spawnSync", "execSync", "execFileSync"}
    return False


def _database_family(callees: Sequence[Mapping[str, Any]], symbol: str) -> str:
    """``db_write`` when the dominant database call writes or the function itself
    ends a transaction (its SQL time is the commit), else ``db_read``."""
    lead = max(callees, key=lambda c: c.get("share") or 0.0)
    if _last(str(lead.get("name"))) in _DB_WRITE_VERBS:
        return "db_write"
    if _TRANSACTION_NAME.fullmatch(_last(symbol.rsplit("::", 1)[-1])):
        return "db_write"
    return "db_read"


def _matching_is_the_job(symbol: str) -> bool:
    """Whether the function's, a class's or its file's name says it matches its
    input (a lexer, a tokenizer, a parser, a router): the regex is the work."""
    path, _, rest = base_symbol_id(symbol).partition("::")
    stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    return any(w in _MATCHING_JOB_WORDS for name in (stem, *rest.split("::")) for w in words(name))


def _on(finding: Mapping[str, Any], symbol: str) -> bool:
    """Whether *finding* sits in the function *symbol* (its file and bare name)."""
    if not symbol or "::" not in symbol:
        return False
    return (
        finding.get("file_path") == file_of_symbol(symbol)
        and finding.get("function") == symbol.rsplit("::", 1)[-1]
    )


def _agreeing(own_static: Sequence[Mapping[str, Any]], family: str) -> Mapping[str, Any] | None:
    """A static finding on the function whose boundary agrees with *family* (S2)."""
    for finding in own_static:
        if family in _AGREES.get(finding.get("boundary") or "", ()):
            return finding
    return None


def _loop_owner(
    symbol: str,
    drivers: Sequence[Mapping[str, Any]],
    findings: Sequence[Mapping[str, Any]],
    above: Mapping[str, Collection[str]] | None = None,
) -> str | None:
    """The function whose loop repeats *symbol*, from static ``io_in_loop`` findings:
    a loop that calls it, or calls the driver holding most of its time. Only
    when none does, a database loop in a function that drove most of a caller
    in *above* (a caller past the drivers holding most of the row) calling it."""
    if not symbol:
        return None
    lead = {d["symbol"] for d in drivers if d.get("symbol") and (d.get("share") or 0) >= DOMINANT}
    callers = {d["symbol"] for d in drivers if d.get("symbol")}
    loops = [f for f in findings if f.get("kind") == "io_in_loop"]
    owners = (
        _loop_in_path(f, symbol, callers, lead) or _loop_around_call(f, symbol, callers)
        for f in loops
    )
    return next((owner for owner in owners if owner), None) or _loop_above(loops, above or {})


def _loop_above(
    loops: Sequence[Mapping[str, Any]], above: Mapping[str, Collection[str]]
) -> str | None:
    """A database loop (``path[0]``) calling a function of *above* (``path[1]``)
    whose time it drove, past the row's drivers, for most of the row.

    The loop's own read must be the database's: no measured chain ties the row
    to the stored sink. Ceiling: shares are per function, and the walk stores
    one path per loop, so a call of ``path[1]`` outside the loop, or a branch
    of it the loop skips, reads the same; the driver rule has that ceiling too."""
    paths = (f.get("path") or [] for f in loops if f.get("boundary") == "db")
    return next((p[0] for p in paths if len(p) >= 2 and p[0] in above.get(p[1], ())), None)


def _driven_above(
    row: Mapping[str, Any], symbol: str, findings: Sequence[Mapping[str, Any]]
) -> dict[str, list[str]]:
    """``{caller: its own main drivers}`` for the callers past *row*'s drivers
    that drive :data:`DOMINANT` of its time in its own run (a
    :data:`DRIVEN_ABOVE` fact); none without the row's run."""
    run = row.get("run_id")
    for fact in findings if run else ():
        if fact.get("kind") == DRIVEN_ABOVE and (fact.get("symbol"), fact.get("run_id")) == (
            symbol,
            run,
        ):
            by = fact.get("driven_by") or {}
            return {
                s: list(by.get(s) or ())
                for s, share in (fact.get("drivers") or {}).items()
                if share >= DOMINANT
            }
    return {}


def _loop_in_path(
    finding: Mapping[str, Any], symbol: str, callers: set[str], lead: set[str]
) -> str | None:
    """A loop (``path[0]``) that calls this function from one of its measured
    drivers, or calls the driver that holds most of its time."""
    path = finding.get("path") or []
    if len(path) < 2:
        return None
    direct = path[1] == symbol and path[0] in callers
    return path[0] if direct or path[1] in lead else None


def _loop_around_call(finding: Mapping[str, Any], symbol: str, callers: set[str]) -> str | None:
    """A loop written in a driver around a direct call to this function."""
    owner, sink = finding.get("owner"), finding.get("sink")
    if owner not in callers or not sink:
        return None
    return owner if _last(str(sink).split("(")[0]) == symbol.rsplit("::", 1)[-1] else None


# --- words -------------------------------------------------------------------


@dataclass(frozen=True)
class _Ctx:
    lang: str
    family: str
    callees: Sequence[Mapping[str, Any]]
    share: float
    lead: Mapping[str, Any]
    drivers: Sequence[Mapping[str, Any]]
    loop: str | None
    #: A Django lazy relation read per row of the function's own loop.
    lazy: Mapping[str, Any] | None = None

    @property
    def pct(self) -> str:
        return _pct(self.share)

    @property
    def callee(self) -> str:
        return _short(str(self.lead.get("name")))

    @property
    def leaf(self) -> str | None:
        leaf = self.lead.get("leaf")
        return _short(str(leaf["name"])) if isinstance(leaf, Mapping) else None

    @property
    def split(self) -> str:
        """``57% is_file, 15% stat``: the family's callees by share."""
        ranked = sorted(self.callees, key=lambda c: -(c.get("share") or 0.0))
        ranked = [c for c in ranked if (c.get("share") or 0.0) >= 0.01] or ranked[:1]
        return ", ".join(
            f"{_pct(c.get('share') or 0.0)} {_short(str(c.get('name')))}" for c in ranked
        )


def _pct(share: float) -> str:
    return f"{round(share * 100)}%"


def _fn(symbol: str) -> str:
    """A symbol id's function as people write it: ``Table.insert_all``."""
    return symbol.rsplit("/", 1)[-1].split("::", 1)[-1].replace("::", ".")


def _filesystem(ctx: _Ctx) -> tuple[str, str]:
    names = {_last(str(c.get("name"))) for c in ctx.callees}
    leaves = {
        _last(str(c["leaf"]["name"])) for c in ctx.callees if isinstance(c.get("leaf"), Mapping)
    }
    walk = bool(
        (names | leaves) & ({_last(n) for n in _DIR_WALK} | {"walk", "glob", "iglob", "readdir"})
    )
    meta = bool((names | leaves) & ({_last(n) for n in _FS_METADATA} | {"exists", "access"}))
    if walk and meta:
        step = {
            "python": "walk with os.scandir and use each entry's is_file() and stat(), which reuse "
            "the directory read, instead of a Path.is_file or stat per path",
            "go": "walk with filepath.WalkDir and use each DirEntry's Type() instead of an os.Stat per entry",
            "javascript": "read directories with withFileTypes: true and use each Dirent instead of a stat per entry",
        }.get(
            ctx.lang,
            "use the file type the directory listing already returns instead of a stat per entry",
        )
        return (
            f"{ctx.pct} of it is filesystem metadata calls during a directory walk ({ctx.split}): a stat per entry",
            step,
        )
    if walk:
        return (
            f"{ctx.pct} of it walks a directory tree ({ctx.split})",
            "walk once and reuse the listing, or narrow the walk to the directories that matter",
        )
    if _type_check_then_stat(ctx.callees):
        return _stat_twice(ctx)
    leaf = f", {ctx.leaf} below it" if ctx.leaf and ctx.leaf != ctx.callee else ""
    return (
        f"{ctx.pct} of it asks the filesystem about a path on every call ({ctx.split}{leaf})",
        "cache the answer for paths that do not change during the run, or check once up front instead of per call",
    )


def _type_check_then_stat(callees: Sequence[Mapping[str, Any]]) -> bool:
    """A file type check and a stat as two callees, each holding :data:`ALSO` of
    the time: two metadata calls per path, the shape of a loop over a listing
    (``if p.is_file(): p.stat()``). A walk frame a short run did not sample
    leaves only this shape, so "cache the answer" would miss it."""
    held = set(_held(callees))
    return bool(held & _TYPE_CHECKS) and bool(held & _STATS)


def _held(callees: Sequence[Mapping[str, Any]]) -> list[str]:
    """The callees holding :data:`ALSO` of the time, heaviest first, by last name."""
    ranked = sorted(callees, key=lambda c: -(c.get("share") or 0.0))
    return [_last(str(c.get("name"))) for c in ranked if (c.get("share") or 0.0) >= ALSO]


def _stat_twice(ctx: _Ctx) -> tuple[str, str]:
    held = _held(ctx.callees)
    check = next(n for n in held if n in _TYPE_CHECKS)
    stat = next(n for n in held if n in _STATS)
    step = {
        "python": f"where a path gets {check} then {stat}, stat it once and read its type from "
        "st_mode (stat.S_ISREG; a missing path raises OSError); for paths from a directory "
        "walk, os.scandir entries answer is_file() from the listing",
    }.get(ctx.lang, f"where a path gets {check} then {stat}, stat it once and read its type")
    return f"{ctx.pct} of it is a file type check and a stat ({ctx.split})", step


def _template_reread(ctx: _Ctx) -> tuple[str, str]:
    step = {
        "javascript": "turn on the view cache: NODE_ENV=production or app.enable('view cache')",
        "python": "load templates once: keep one template environment with its cache on and auto reload off",
        "go": "parse the templates once at startup and execute the parsed set per request",
    }.get(ctx.lang, "turn on the template cache so each template is read and compiled once")
    leaf = f", {ctx.leaf} leads" if ctx.leaf else ""
    return (
        f"{ctx.pct} of it is the template engine reading and compiling template files per render ({ctx.callee}{leaf})",
        step,
    )


def _etag(ctx: _Ctx) -> tuple[str, str]:
    step = (
        "turn ETags off for dynamic responses (app.set('etag', false)) or give app.set('etag', fn) "
        "a cheaper function; a weak ETag still hashes the body"
        if ctx.lang == "javascript"
        else "skip the ETag for dynamic responses or use a cheaper validator"
    )
    leaf = f", {ctx.leaf} below it" if ctx.leaf else ""
    return f"{ctx.pct} of it hashes each response body for an ETag ({ctx.callee}{leaf})", step


def _hash(ctx: _Ctx) -> tuple[str, str]:
    return (
        f"{ctx.pct} of it computes a hash ({ctx.split})",
        "keep the digest when the same input repeats, or use a cheaper non-cryptographic hash where "
        "security does not depend on it",
    )


def _db_read(ctx: _Ctx) -> tuple[str, str]:
    calls = sum(1 for c in ctx.callees if (c.get("share") or 0.0) >= 0.01) or 1
    what = "one ORM or driver call" if calls == 1 else f"{calls} ORM or driver calls"
    cgo = any(
        isinstance(c.get("leaf"), Mapping) and c["leaf"].get("name") == _GO_CGO for c in ctx.callees
    )
    note = (
        "; that time is inside the database driver (runtime.cgocall), which a profile cannot split "
        "into query work and waiting"
        if cgo
        else ""
    )
    why = f"{ctx.pct} of it is database work behind {what} each time it runs ({ctx.split}){note}"
    return why, _db_read_next(ctx)


def _db_read_next(ctx: _Ctx) -> str:
    if ctx.lazy:
        return (
            f"it loads {ctx.lazy['relationship']} once per row of its loop (N+1): on the query "
            f"that loads the rows, add {ctx.lazy['eager_load']}"
        )
    if ctx.loop:
        return (
            f"it runs once per item of a loop in {_fn(ctx.loop)} (N+1): load the rows for all "
            "items in one query"
        )
    return (
        f"it runs on every request from {_fn(_middleware(ctx.drivers))}: cache the row by key or "
        "carry what the handlers need in the session or token"
    )


def _middleware(drivers: Sequence[Mapping[str, Any]]) -> str:
    """The top driver when it is a middleware (it runs on every request), else ``""``."""
    top = max(drivers, key=lambda d: d.get("share") or 0.0) if drivers else {}
    name = str(top.get("symbol") or top.get("name") or "")
    return name if _MIDDLEWARE.search(name) else ""


def _db_write_loop(ctx: _Ctx) -> tuple[str, str]:
    return (
        f"{ctx.pct} of it is a database write or commit per call ({ctx.split})",
        f"it runs once per item of a loop in {_fn(ctx.loop or '')}: wrap the loop in one transaction or "
        "write in larger batches",
    )


def _cache_round_trip(ctx: _Ctx) -> tuple[str, str]:
    # No count: the row's ``driven by`` lists the callers the call graph also
    # holds, so a count of the run's own drivers could disagree with it.
    return (
        f"{ctx.pct} of it is a cache lookup ({ctx.callee}) that asks the cache server over the "
        f"network ({ctx.leaf}) on every call, a cache hit included, and two or more callers "
        f"each drive {ALSO:.0%} or more of it",
        "read each value once per request and reuse it (pass it down or keep it on the "
        "request) instead of a round trip per call",
    )


def _subprocess_words(ctx: _Ctx) -> tuple[str, str]:
    return (
        f"{ctx.pct} of it starts or waits on another process ({ctx.callee})",
        "count the calls: run one process for many inputs, or cache the output when the same command repeats",
    )


def _regex_label(name: str, lang: str) -> str:
    """A regex callee as a row says it: V8's pattern source cut short, a JVM
    frame by class and method, else the call."""
    if name.startswith("RegExp: "):
        source = name[len("RegExp: ") :]
        return f"RegExp /{source[:40]}.../" if len(source) > 40 else f"RegExp /{source}/"
    owner = _jvm_owner(name) if lang == "jvm" else None
    return f"{owner[0]}.{owner[1]}" if owner else _short(name)


def _regex_match(ctx: _Ctx) -> tuple[str, str]:
    ranked = sorted(ctx.callees, key=lambda c: -(c.get("share") or 0.0))
    split = ", ".join(
        f"{_pct(c.get('share') or 0.0)} {_regex_label(str(c.get('name')), ctx.lang)}"
        for c in ranked
    )
    per_call = [
        c for c in ranked if _regex_run(str(c.get("name")), c.get("kind"), ctx.lang) == "per_call"
    ]
    # The compile-per-call step only when those calls hold most of the regex time.
    if sum(c.get("share") or 0.0 for c in per_call) * 2 >= ctx.share:
        build = {
            "jvm": "a static final Pattern whose matcher each call uses",
            "go": "a package-level regexp.MustCompile for a literal pattern",
        }.get(ctx.lang, "a pattern compiled once")
        return (
            f"{ctx.pct} of it is a regular expression whose pattern is compiled on each call ({split})",
            f"{_regex_label(str(per_call[0].get('name')), ctx.lang)} compiles the pattern each time: "
            f"when the pattern is a constant, compile it once ({build}) and reuse it",
        )
    if _matcher_built_per_call(ctx.callees, ctx.lang):
        return (
            f"{ctx.pct} of it is regular expression work, most of it building a Matcher ({split})",
            "Pattern.matcher builds a new Matcher on every call: when the calls run patterns "
            "over one input (a lexer or scanner walking a string), keep one Matcher per pattern "
            "for that input and reposition it on each call (region(start, end), keeping the "
            "anchoring and bounds the code relies on now) instead of calling pattern.matcher "
            "each time; a Matcher is not thread-safe, so keep it with the input, never in a "
            "shared static",
        )
    methods = {
        "javascript": "startsWith or includes",
        "jvm": "startsWith or indexOf",
        "python": "str.startswith or in",
        "go": "strings.HasPrefix or strings.Contains",
    }.get(ctx.lang, "a prefix or substring test")
    state = (
        "; leave a global or sticky pattern's calls unguarded, since lastIndex carries between them"
        if ctx.lang == "javascript"
        else ""
    )
    return (
        f"{ctx.pct} of it is regular expression matching ({split})",
        "settle the common inputs without the regex: a cheap check first (the length, a character "
        f"at a known position, or {methods}) that rejects what the pattern can never match or "
        "accepts the common simple case, and the regex only for the rest; for a small fixed "
        "grammar, a hand-written scan that accepts exactly the same strings can replace it"
        f"{state}",
    )


def _library_copy(ctx: _Ctx) -> tuple[str, str]:
    leaf = ctx.lead["leaf"]
    return (
        f"{_pct(float(leaf.get('share') or 0.0))} of it is {ctx.leaf} deep-copying data "
        f"inside {ctx.callee}",
        f"{ctx.callee} spends most of its time deep-copying its input ({ctx.leaf}): find the "
        "option or default that makes it copy (a clone setting, a default value or a transform "
        "it applies) and avoid it, or copy only the part that changes",
    )


def _simple(why: str, step: str):
    def words(ctx: _Ctx) -> tuple[str, str]:
        return why.format(pct=ctx.pct, split=ctx.split, callee=ctx.callee), step

    return words


_WORDS = {
    "filesystem": _filesystem,
    "template_reread": _template_reread,
    "etag": _etag,
    "hash": _hash,
    "db_read": _db_read,
    "db_write_loop": _db_write_loop,
    CACHE_ROUND_TRIP: _cache_round_trip,
    "subprocess": _subprocess_words,
    "regex_match": _regex_match,
    "sleep": _simple(
        "{pct} of it sleeps ({callee})",
        "wait on the condition itself (an event, or a poll with backoff) instead of a fixed sleep, or shorten it",
    ),
    "regex_compile": _simple(
        "{pct} of it compiles a regular expression ({callee})",
        "compile the pattern once at module level and reuse it",
    ),
    "parse": _simple(
        "{pct} of it parses serialized data ({split})",
        "parse once and reuse the result, or parse only the part you need",
    ),
    "deep_copy": _simple(
        "{pct} of it deep-copies data ({split})",
        "skip the copy when nothing else keeps the original (no cache, caller or later code reads "
        "it); otherwise copy only what changes, or share an immutable value",
    ),
    "library_copy": _library_copy,
    "reflection": _simple(
        "{pct} of it is reflection ({split})",
        "resolve the reflected types or methods once and cache them",
    ),
    "map_build": _simple(
        "{pct} of it builds and walks a map per call ({split})",
        "build the map once and reuse it, or look up the keys you need directly",
    ),
    "path_parse": _simple(
        "{pct} of it builds and parses a path object per call ({split})",
        "test the plain string first (str.endswith, os.path) and build the path object only when that passes",
    ),
}

#: Rules whose callee's leaf is part of what the row says.
_LEAF_RULES = frozenset(
    {"filesystem", "template_reread", "etag", "db_read", CACHE_ROUND_TRIP, "library_copy"}
)


__all__ = [
    "CACHE_ROUND_TRIP",
    "CALLED_KINDS",
    "COUNT_PER_ITEM",
    "DOMINANT",
    "DRIVEN_ABOVE",
    "EAGER_DEFAULT",
    "GROUPED_READ",
    "IMPORT_LEADS",
    "IMPORT_TIME",
    "LIBRARY_COPIES",
    "NO_INSIDE",
    "NO_LEXICON",
    "OWN",
    "PACKAGE_CALLS",
    "SPREAD",
    "STEP_CLASSES",
    "TEMPLATE_COUNT",
    "UNNAMED",
    "WRAPPER",
    "NextStep",
    "Silence",
    "eager_default_fact",
    "explain",
    "grouped_read_fact",
    "never_called",
    "next_step",
    "package_calls",
    "reads_at_import",
    "row_verify_command",
    "static_finding",
    "template_query_line",
    "verify_command",
    "workload_command",
]
