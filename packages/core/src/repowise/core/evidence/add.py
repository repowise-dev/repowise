"""Read one evidence file (or one evidence-source batch), join it to the index and store the run.

The steps behind ``repowise evidence add``, without the command line, so a
server that receives the same file (a CI upload) runs the same checks and
stores the same run: :func:`ingest_evidence` takes the file's bytes, an open
session, the repository row and the checkout the clone lives in. A file or
option it will not take raises :class:`EvidenceRefusedError`; a run that reads but
does not map returns ``stored: false`` with a ``reason``, like the command.

The command runs the same steps in two parts (:func:`prepare_evidence` before
it opens the index, :func:`store_evidence` inside it) so a file refused on its
content never opens a store. A profile refused against the index (a checkout
file that is bundled output by its stored ``code_origin``) is refused by
:func:`store_evidence` before anything is written.

A batch from a source on the ``evidence-source`` seam (:mod:`.sources`) is
stored by :func:`ingest_batch` through the same steps, as the
``repowise-evidence-v1`` file a user would upload with the same entries.

One run may come in several profiles: a parent process and its workers each
write their own. :func:`prepare_evidence_files` reads them all and merges
them into one run before anything is joined, so the run is stored, ranked
and superseded as one.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import math
import posixpath
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, Any

from repowise.core.git_sha import is_full_sha
from repowise.core.utc import as_utc

from .format_v1 import EVIDENCE_FORMAT, EvidenceDocument, EvidenceFormatError, parse_evidence
from .ingest import PRODUCTION_FLAG_REFUSAL, EvidenceCaps, RunProvenance
from .kinds import FLAG_WORKLOAD_CLASSES, LOCATION_JOINS, ROUTE_JOINS, evidence_kinds
from .profile_formats.error_run import ErrorRun

if TYPE_CHECKING:
    from .commit_chain import CommitChain
    from .sources import SourceBatch

_log = logging.getLogger(__name__)


class EvidenceRefusedError(Exception):
    """A file or option refused before anything is stored.

    *code* is ``file_too_large``, ``invalid_evidence``, ``invalid_option``, or
    ``no_index`` for a source batch with no index to join to;
    *hint* says what to do; *option* names the ``evidence add`` option at
    fault for an ``invalid_option``.
    """

    def __init__(
        self, code: str, message: str, hint: str | None = None, *, option: str | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint
        self.option = option


def _bad_option(option: str, message: str) -> EvidenceRefusedError:
    return EvidenceRefusedError("invalid_option", message, option=option)


#: Why a profile (or Go output) is refused with no checkout.
_NEEDS_CHECKOUT = "this file is read against the checkout's source; name an existing checkout."
#: The runtime root of an error file read with no checkout and none given: no
#: absolute frame path is under it, so only frames placed by name (JVM, .NET)
#: or anchored on the index (a relative in-app path) can join.
_NO_CHECKOUT_ROOT = "/repowise-no-checkout"


@dataclass(frozen=True)
class PreparedEvidence:
    """The file as read and checked: a v1 document (written or converted), or a profile run still to convert."""

    format: str
    #: The checkout the run used; frames are placed on its source. None for
    #: a source batch of entries with no checkout (:func:`ingest_batch`).
    checkout_root: Path | None
    #: The commit the run measured; None only for a production-only kind
    #: whose file names none (its window spans deploys).
    commit: str | None
    #: ``--value-kind`` as given: the clock of a profile still to convert.
    value_kind: str | None
    #: Whether the tree was dirty, as given or as the v1 file says; None when unknown.
    dirty: bool | None
    text: str | None = None
    doc: EvidenceDocument | None = None
    run: Any = None
    #: An error file's groups and raw frames, still to join (:mod:`.error_convert`).
    errors: ErrorRun | None = None
    #: How many profile files the run was merged from.
    profiles: int = 1
    #: The repo-relative directory the file (or every file) was read from
    #: (:func:`evidence_report_dir`); ``""`` when unknown or the root.
    report_dir: str = ""
    #: When the run was measured, as the file records it (:func:`_file_time`); None when it does not.
    measured_at: datetime | None = None
    #: The directory the profiled code ran from, as the runtime saw it, when
    #: not the checkout (``--runtime-root``, :func:`runtime_root_option`).
    runtime_root: str | None = None


@dataclass(frozen=True)
class StoredEvidence:
    """What :func:`store_evidence` did."""

    #: The result ``evidence add --format json`` prints.
    payload: dict[str, Any]
    #: Rows kept after the per-run cap (also when the run was restamped, writing none).
    rows_kept: int = 0


def check_options(
    workload: str | None,
    workload_class: str | None,
    environment: str,
    commit: str | None,
    *,
    verified: bool = False,
    command: str | None = None,
) -> None:
    """Refuse a usage error in the options before anything is read.

    *workload_class* None leaves the class to the file's kind (a production
    kind needs none; any other kind is refused once read,
    :func:`~.ingest.run_class`). ``production`` passes only when *verified*:
    a host that checked who sent the run (CI with OIDC), never a flag.
    *command* (``--command``), when given, is one line of text
    (:func:`_check_command`). *workload* None is named by the file, once it
    is read (an error file's one service).
    """
    _check_command(command)
    if workload_class == "production" and not verified:
        raise _bad_option("--class", PRODUCTION_FLAG_REFUSAL)
    if workload_class is not None and workload_class not in (
        *FLAG_WORKLOAD_CLASSES,
        *(("production",) if verified else ()),
    ):
        raise _bad_option(
            "--class", f"{workload_class!r} is not one of {', '.join(FLAG_WORKLOAD_CLASSES)}."
        )
    if workload is not None and not workload.strip():
        raise _bad_option("--workload", "name the workload that ran.")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", environment):
        raise _bad_option("--environment", "one word of up to 32 letters, digits, '.', '_' or '-'.")
    if commit is not None and not is_full_sha(commit):
        raise _bad_option(
            "--commit", "the full 40- or 64-character SHA, e.g. $(git rev-parse HEAD)."
        )


#: The longest ``--command`` stored; a verify line prints it whole.
MAX_COMMAND_CHARS = 1000
#: What a shell reads as more than one program's arguments: chaining, pipes,
#: redirection, substitution and expansion. A stored command is printed in a
#: verify line an agent runs, and a host stores what an uploader sent.
_SHELL_SYNTAX = frozenset(";&|$`<>(){}!")
#: What a shell still expands inside double quotes.
_DOUBLE_QUOTED_SYNTAX = frozenset("$`!")
#: A command's pieces, in order: a single-quoted word, a double-quoted one (its
#: escapes kept inside), a backslash and the character it escapes, or any one
#: character (a lone quote or backslash is one left open).
_COMMAND_PIECE_RE = re.compile(r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.|.""", re.DOTALL)


def _unquoted_shell_syntax(command: str) -> list[str] | None:
    """The shell syntax (:data:`_SHELL_SYNTAX`) *command* holds outside quotes, and
    what it holds inside double quotes that a shell still expands there; None
    when a quote is left open. Single quotes keep everything literal, so a jq
    filter or an awk program (``jq '.[] | select(.a)' f``) is one argument. A
    backslash keeps a quote from closing, but never makes shell syntax safe:
    PowerShell reads ``\\$x`` as ``\\`` and then ``$x``, and ends a double-quoted
    word at its ``\\"``, so such a word is checked as if it were unquoted."""
    found: set[str] = set()
    for piece in _COMMAND_PIECE_RE.findall(command):
        if piece in ("'", '"', "\\"):
            return None
        if piece[0] == "'" and len(piece) > 1:
            continue
        quoted = piece[0] == '"' and '\\"' not in piece
        found.update((_DOUBLE_QUOTED_SYNTAX if quoted else _SHELL_SYNTAX).intersection(piece))
    return sorted(found)


def _check_command(command: str | None) -> None:
    """Refuse a ``--command`` that is blank, longer than :data:`MAX_COMMAND_CHARS`,
    holds a control character, or holds shell syntax outside quotes
    (:func:`_unquoted_shell_syntax`, which also refuses ``<args>`` left
    unfilled): a verify line prints it as one program for an agent to run.
    Quoted arguments pass as they are, spaces and ``| ( ) $`` in single quotes
    included."""
    if command is None:
        return
    if not command.strip():
        raise _bad_option("--command", "name the command that ran the workload, or leave it out.")
    if len(command) > MAX_COMMAND_CHARS or any(ord(c) < 32 or ord(c) == 127 for c in command):
        raise _bad_option(
            "--command", f"one line of up to {MAX_COMMAND_CHARS} characters, with no control characters."
        )
    found = _unquoted_shell_syntax(command)
    if found is None:
        raise _bad_option("--command", "a quote is left open; close it.")
    if found:
        raise _bad_option(
            "--command",
            f"one program and its arguments, without {' '.join(found)} outside single quotes: "
            "a verify line prints it for an agent to run (single-quote an argument that holds "
            "them, such as a jq filter; fill in <args> if the line still holds it).",
        )


#: Share of a single-profile run spent starting or waiting on other processes
#: from which ``evidence add`` warns that their work was not profiled. Ceiling:
#: a fixed floor so one short ``git`` call stays quiet; calibrate it with the
#: other ``evidence.*`` thresholds if it proves noisy.
UNPROFILED_CHILD_SHARE = 0.01

_OS_NAMES = {"win32": "windows", "cygwin": "windows", "darwin": "macos"}


def detect_environment(env: Mapping[str, str] | None = None, platform: str | None = None) -> str:
    """Where this process runs, the tag ``evidence add`` gives a run by default.

    ``<os>-ci`` in a CI job (:func:`~repowise.core.ci.base.in_ci`), else
    ``<os>-local``: ``linux-ci``, ``macos-local``, ``windows-local``. Only
    the caller that ran the profile can say this, so a server storing an
    upload keeps ``unknown`` unless the upload names it. Runtime versions
    are left out: the profiled program's interpreter need not be this one.
    """
    from repowise.core.ci.base import in_ci

    platform = sys.platform if platform is None else platform
    name = _OS_NAMES.get(platform) or (
        "linux" if platform.startswith("linux") else re.sub(r"[^a-z]", "", platform) or "unknown"
    )
    return f"{name}-{'ci' if in_ci(env) else 'local'}"


def evidence_paths(paths: Sequence[Path]) -> list[Path]:
    """*paths* with each directory replaced by the files directly in it, each file once.

    A profiler that writes one file per process (``node --cpu-prof``) is
    pointed at a directory, and the directory is what ``evidence add``
    takes. Hidden files are left out. A glob that names no file as written
    (``'**/target/surefire-reports/*.xml'``, one JUnit directory per module)
    is expanded from the current directory, as ``coverage add`` expands its
    reports, so no shell has to.
    """
    from repowise.core.analysis.health.coverage.discovery import expand_report_patterns

    out: list[Path] = []
    seen: set[Path] = set()
    for path in paths:
        if not path.exists() and any(ch in str(path) for ch in "*?["):
            found = expand_report_patterns([path.as_posix()], Path.cwd())
            if not found:
                raise _bad_option("FILE", f"{path} matches no file.")
        elif path.is_dir():
            found = sorted(
                p for p in path.iterdir() if p.is_file() and not p.name.startswith(".")
            )
            if not found:
                raise _bad_option("FILE", f"{path} holds no files to add.")
        else:
            found = [path]
        for file in found:
            key = file.resolve()
            if key not in seen:
                seen.add(key)
                out.append(file)
    return out


#: How many times ``evidence.max_file_mb`` a ``jfr print`` text file may be.
#: The text repeats every frame of every sample (0.4 to 4.8 KB a sample on a
#: 2026-12-04 corpus: 2.2 to 24.8 MB for 12-second JVM runs, where every other
#: format's file was under 1 MB), and PowerShell's ``>`` doubles it as UTF-16.
#: Its reader peaks at about 3 times the file, the JSON readers at 5 to 7.
JFR_TEXT_SIZE_FACTOR = 4
#: How many times ``evidence.max_file_mb`` a dotnet-trace speedscope export may
#: be. It writes an open and a close event per frame change on every thread, so
#: two minutes of a busy server is 174 MB (about 9 times the ``.nettrace``), and
#: its events are read one at a time: the reader peaks at about 2 times the file.
#: Ceiling: the ``.nettrace`` dotnet-trace converts from is a ninth the size, but
#: reading it needs a parser for its binary format; the export is what is read.
DOTNET_TRACE_SIZE_FACTOR = 10


def check_file_size(size: int, max_file_mb: float, name: str, head: bytes = b"") -> None:
    """Refuse a file of *size* bytes over ``evidence.max_file_mb``.

    *head* is the file's first bytes: a file whose content reads as ``jfr
    print`` text may be :data:`JFR_TEXT_SIZE_FACTOR` times the setting, and a
    dotnet-trace speedscope export :data:`DOTNET_TRACE_SIZE_FACTOR` times. The
    content decides, not ``--input-format``, so naming the format never lifts
    the cap on another file.
    """
    from .profile_formats import jfr, speedscope

    factor, kind = 1, ""
    if jfr.sniff(head):
        factor, kind = JFR_TEXT_SIZE_FACTOR, "jfr print text"
    elif speedscope.dotnet_trace(head):
        factor, kind = DOTNET_TRACE_SIZE_FACTOR, "a dotnet-trace export"
    if size > max_file_mb * factor * 1024 * 1024:
        mb = size / 1048576
        cap = f"evidence.max_file_mb ({max_file_mb:g})"
        if factor > 1:
            cap = f"{factor} times {cap}, the cap on {kind}"
        raise EvidenceRefusedError(
            "file_too_large",
            f"{name} is {mb:.1f} MB, over {cap}.",
            f"Run `repowise config set evidence.max_file_mb {math.ceil(mb / factor)}`, "
            "then add the file again, or ingest a smaller run.",
        )


def evidence_caps(config: Any) -> tuple[float, EvidenceCaps, list[str]]:
    """``evidence.max_file_mb``, the store caps, and the settings ignored as invalid, from *config*."""
    from repowise.core.settings import resolve

    problems: list[str] = []

    def value(key: str) -> Any:
        resolved = resolve(f"evidence.{key}", config)
        if resolved.problem:
            problems.append(resolved.problem)
        return resolved.value

    max_file_mb = value("max_file_mb")
    caps = EvidenceCaps(
        max_symbols_per_run=value("max_symbols_per_run"),
        max_rows_per_run=value("max_rows_per_run"),
        history_runs=value("history_runs"),
        max_runs=value("max_runs"),
        max_error_workloads=value("errors.max_workloads"),
    )
    return max_file_mb, caps, problems


_WS = frozenset(b" \t\r\n")
_V1_VALUE = EVIDENCE_FORMAT.encode()


def _skip_json_ws(data: bytes, idx: int) -> int:
    while idx < len(data) and data[idx] in _WS:
        idx += 1
    return idx


def _read_json_string_bytes(data: bytes, idx: int) -> tuple[bytes | None, int]:
    if idx >= len(data) or data[idx] != 0x22:  # '"'
        return None, idx
    start = idx + 1
    i = start
    while i < len(data):
        ch = data[i]
        if ch == 0x5C:  # '\\'
            i += 2
            continue
        if ch == 0x22:  # '"'
            return data[start:i], i + 1
        i += 1
    return None, len(data)


def _skip_json_container(data: bytes, idx: int) -> int:
    depth = 1
    i = idx + 1
    while i < len(data) and depth > 0:
        cur = data[i]
        if cur == 0x22:
            _, i = _read_json_string_bytes(data, i)
            continue
        if cur in (0x7B, 0x5B):
            depth += 1
        elif cur in (0x7D, 0x5D):
            depth -= 1
        i += 1
    return i


def _skip_json_value(data: bytes, idx: int) -> int:
    idx = _skip_json_ws(data, idx)
    if idx >= len(data):
        return idx
    ch = data[idx]
    if ch == 0x22:  # '"'
        _, end = _read_json_string_bytes(data, idx)
        return end
    if ch in (0x7B, 0x5B):  # '{' or '['
        return _skip_json_container(data, idx)
    while idx < len(data) and data[idx] not in b",}] \t\r\n":
        idx += 1
    return idx


def _is_v1_head(head: bytes) -> bool:
    buf = head.lstrip(b"\xef\xbb\xbf").lstrip()
    if not buf.startswith(b"{"):
        return False
    i = _skip_json_ws(buf, 1)
    while i < len(buf):
        if buf[i] == 0x7D:  # '}'
            return False
        key, after_key = _read_json_string_bytes(buf, i)
        if key is None:
            return False
        i = _skip_json_ws(buf, after_key)
        if i >= len(buf) or buf[i] != 0x3A:  # ':'
            return False
        i = _skip_json_ws(buf, i + 1)
        if key == b"format":
            val, _ = _read_json_string_bytes(buf, i)
            return val == _V1_VALUE
        i = _skip_json_value(buf, i)
        i = _skip_json_ws(buf, i)
        if i >= len(buf) or buf[i] != 0x2C:  # ','
            return False
        i = _skip_json_ws(buf, i + 1)
    return False


def input_format(given: str | None, data: bytes) -> str:
    """*given* checked against the registry, else the format sniffed from *data*.

    A file no profile format claims is read as v1, whose parser says what is
    wrong with it.
    """
    from .profile_formats import (
        MAX_SNIFF_BYTES,
        SNIFF_BYTES,
        detect_profile_format,
        profile_formats,
    )

    names = [EVIDENCE_FORMAT, *(name for name, _ in profile_formats.all())]
    if given is not None:
        if given not in names:
            raise _bad_option("--input-format", f"{given!r} is not one of {', '.join(names)}.")
        return given
    head = data[:MAX_SNIFF_BYTES]
    if _is_v1_head(head[:SNIFF_BYTES]):
        return EVIDENCE_FORMAT
    return detect_profile_format(head) or EVIDENCE_FORMAT


def prepare_evidence(
    data: bytes,
    *,
    name: str | Path,
    checkout_root: Path | None,
    commit: str | None = None,
    dirty: bool | None = None,
    input_format_name: str | None = None,
    value_kind: str | None = None,
    max_file_mb: float | None = None,
) -> PreparedEvidence:
    """*data* read as v1 or a registered format, with its clock and commit checked.

    *name* names the file in messages. A local ``Path`` also lets a format read
    companion metadata. *max_file_mb*, when given, refuses a larger file.
    Raises :class:`EvidenceRefusedError`.
    """
    from .profile_formats import SNIFF_BYTES, profile_formats

    if max_file_mb is not None:
        check_file_size(len(data), max_file_mb, str(name), data[:SNIFF_BYTES])
    fmt = input_format(input_format_name, data)
    text: str | None = None
    doc: EvidenceDocument | None = None
    run: Any = None
    errors: ErrorRun | None = None
    run_time: datetime | None = None
    try:
        if not data.strip():
            # Every reader would name a format the file lacks; the run that writes it never finished.
            raise EvidenceFormatError(
                f"{name} is empty: the profiled run probably crashed or stopped before writing it",
                "run the command again, check its output for a crash, then ingest the file it writes",
            )
        if fmt == EVIDENCE_FORMAT:
            text = data.decode("utf-8", errors="replace")
            doc = parse_evidence(text)
        else:
            reader = profile_formats.get(fmt)
            # A profile's frames, and Go output's packages, are placed on the
            # checkout; the other report formats name their files already. An
            # error file without one is checked through a host's commit record
            # (:func:`store_evidence`), else joins no frame.
            if checkout_root is None and (reader.read is not None or reader.needs_checkout):
                raise _bad_option("--checkout-root", _NEEDS_CHECKOUT)
            if reader.read_errors is not None:
                errors = reader.read_errors(data)
            elif reader.to_v1 is not None:
                text = json.dumps(reader.convert_to_v1(data, name, checkout_root), sort_keys=True)
                doc = parse_evidence(text)
                run_time = reader.run_time(data) if reader.run_time is not None else None
            else:
                # Compiled positions are refused at conversion, which reads the
                # index: TypeScript a runtime ran itself joins as it is
                # (profile_convert.accept_source_positions).
                run = reader.read(data)
    except EvidenceFormatError as exc:
        raise EvidenceRefusedError("invalid_evidence", str(exc), exc.hint) from None
    if doc is not None and doc.kind == "test_timing" and doc.entries and all(
        e["outcome"] == "error" for e in doc.entries
    ):
        # A collection or session error fails every test before it runs: no time is a test's.
        raise EvidenceRefusedError(
            "invalid_evidence",
            f"every one of the {len(doc.entries):,} tests in {name} errored, so the run timed no test",
            "read the test run's output for the error that stopped every test, fix it, then run it again",
        )
    _check_value_kind(fmt, doc, run if errors is None else errors, value_kind)
    return PreparedEvidence(
        format=fmt,
        checkout_root=checkout_root,
        # An error file's samples carry their own commits (:mod:`.error_convert`).
        commit=commit if errors is not None else _measured_commit(commit, fmt, doc),
        value_kind=value_kind,
        dirty=dirty if dirty is not None or doc is None else doc.dirty,
        text=text,
        doc=doc,
        run=run,
        errors=errors,
        measured_at=errors.window[1] if errors is not None and errors.window else _file_time(doc, run, run_time),
    )


def _file_time(
    doc: EvidenceDocument | None, run: Any, run_time: datetime | None
) -> datetime | None:
    """When the run was measured, from the file alone: a profile's own start
    (:attr:`ProfileRun.measured_at`), a report format's ``run_time``, else the
    end of the window a v1 document covers. Never the file's mtime, which is
    when it was copied as often as when it was written."""
    if run is not None:
        return run.measured_at
    if run_time is not None:
        return run_time
    return doc.window_end if doc is not None else None


def prepare_evidence_files(
    files: Sequence[tuple[str | Path, bytes]],
    *,
    checkout_root: Path | None,
    commit: str | None = None,
    dirty: bool | None = None,
    input_format_name: str | None = None,
    value_kind: str | None = None,
    max_file_mb: float | None = None,
    report_dir: str = "",
    runtime_root: str | None = None,
) -> PreparedEvidence:
    """*files* (display name or local path, bytes) read as one run.

    One file is :func:`prepare_evidence`. Several are profiles of one run
    (a parent and its workers) and merge into one: they share the run's
    options (workload, class, commit, clock), and must share a format, unit
    and tool. A v1 file or benchmark results stand alone, and mixed formats,
    units, tools or clocks are refused with the reason. JUnit XML reports (a
    Maven or Gradle report directory, one file per test class) read as one
    report, and the other files beside them are left out
    (:func:`_junit_reports_as_one`). The merged run does not depend on the
    order the files are named in. *report_dir* is the repo-relative
    directory the files were read from (:func:`evidence_report_dir`).
    *runtime_root* is the directory a profile's code ran from, when not the
    checkout (:func:`runtime_root_option`).
    """
    from .profile_convert import merge_runs

    if not files:
        raise _bad_option("FILE", "name at least one evidence file.")
    files = _junit_reports_as_one(files, input_format_name)
    digests = [hashlib.sha256(data).hexdigest() for _, data in files]
    if len(set(digests)) < len(digests):
        raise EvidenceRefusedError(
            "invalid_evidence",
            "two of the files are byte-identical, so one profile's samples would count twice",
            "name each profile once; two processes rarely write identical profiles",
        )
    ordered = [f for _, f in sorted(zip(digests, files, strict=True), key=lambda pair: pair[0])]
    parts = [
        prepare_evidence(
            data,
            name=name,
            checkout_root=checkout_root,
            commit=commit,
            dirty=dirty,
            input_format_name=input_format_name,
            value_kind=value_kind,
            max_file_mb=max_file_mb,
        )
        for name, data in ordered
    ]
    if len(parts) == 1:
        return _with_runtime_root(replace(parts[0], report_dir=report_dir), runtime_root)
    formats = sorted({p.format for p in parts})
    if len(formats) > 1:
        raise EvidenceRefusedError(
            "invalid_evidence",
            f"the files are in different formats ({', '.join(formats)}); one run merges "
            "profiles of one format",
            "profile every process with the same profiler, or add each file as its own run",
        )
    if any(p.run is None for p in parts):
        raise EvidenceRefusedError(
            "invalid_evidence",
            f"{formats[0]} files do not merge: only the profiles of one run's processes add up",
            "add each file with its own `repowise evidence add`",
        )
    clocks = sorted({p.value_kind or p.run.value_kind for p in parts})
    if len(clocks) > 1:
        raise EvidenceRefusedError(
            "invalid_evidence",
            f"the profiles sampled different clocks ({', '.join(clocks)}), so their "
            "times do not add up",
            "profile every process with the same clock, or add each file as its own run",
        )
    try:
        run = merge_runs([p.run for p in parts])
    except EvidenceFormatError as exc:
        raise EvidenceRefusedError("invalid_evidence", str(exc), exc.hint) from None
    # The earliest process started the run; known only when every profile says when it started.
    times = [p.measured_at for p in parts]
    started = None if None in times else min(t for t in times if t is not None)
    return _with_runtime_root(
        replace(parts[0], run=run, profiles=len(parts), measured_at=started), runtime_root
    )


def runtime_root_option(value: str | None) -> str | None:
    """``--runtime-root`` as given, ``/``-separated, or None when not given.

    The directory the profiled code ran from, as the runtime saw it (a
    container's ``/app``), whose files are the checkout's. It is a path on
    another machine, so it is never read; it must be absolute.
    """
    if value is None:
        return None
    path = value.strip().replace("\\", "/")
    if not (path.startswith("/") or re.match(r"[A-Za-z]:/", path)):
        raise _bad_option(
            "--runtime-root",
            f"{value!r} is not an absolute path; name the directory the code ran from "
            "as the runtime saw it, such as /app",
        )
    return posixpath.normpath(path)


def _runtime_fields(prepared: PreparedEvidence) -> dict[str, str]:
    """The runtime root a run's frames were placed under, in its document and so
    in its key; none for the checkout, so such a run keeps its bytes and key."""
    return {} if prepared.runtime_root is None else {"runtime_root": prepared.runtime_root}


def _with_runtime_root(prepared: PreparedEvidence, runtime_root: str | None) -> PreparedEvidence:
    """*prepared* placing its frames under *runtime_root*; refused for a file with no frames."""
    root = runtime_root_option(runtime_root)
    if root is None:
        return prepared
    if prepared.run is None and prepared.errors is None:
        raise _bad_option(
            "--runtime-root",
            f"a {prepared.format} file names its files already; only a profile's frames "
            "are placed under the runtime root",
        )
    return replace(prepared, runtime_root=root)


def evidence_report_dir(paths: Sequence[Path], checkout_root: Path) -> str:
    """The repo-relative directory every file in *paths* is in; ``""`` when that is the
    root, when they differ, or when one lies outside *checkout_root*."""
    root = checkout_root.resolve()
    try:
        dirs = {p.resolve().parent.relative_to(root).as_posix() for p in paths}
    except (OSError, ValueError):
        return ""
    return dirs.pop() if len(dirs) == 1 and dirs != {"."} else ""


def _junit_reports_as_one(
    files: Sequence[tuple[str | Path, bytes]], input_format_name: str | None
) -> Sequence[tuple[str | Path, bytes]]:
    """Several files holding JUnit XML reports as one report; *files* as given otherwise.

    The files that are not JUnit XML (Surefire's ``.txt`` summaries,
    ``failsafe-summary.xml``) are left out.
    """
    from .profile_formats import SNIFF_BYTES, junit

    if len(files) < 2 or input_format_name not in (None, "junit"):
        return files
    reports = [(name, data) for name, data in files if junit.sniff(data[:SNIFF_BYTES])]
    if not reports:
        return files
    try:
        combined = junit.combine(data for _, data in reports)
    except EvidenceFormatError as exc:
        raise EvidenceRefusedError("invalid_evidence", str(exc), exc.hint) from None
    name = reports[0][0] if len(reports) == 1 else f"{reports[0][0]} and {len(reports) - 1} more"
    return [(name, combined)]


def _check_value_kind(
    fmt: str, doc: EvidenceDocument | None, run: Any, value_kind: str | None
) -> None:
    """A converted profile needs its clock; a v1 file's own must not be contradicted."""
    if doc is not None:
        if value_kind is not None and doc.value_kind is None:
            raise _bad_option(
                "--value-kind",
                f"a {doc.kind} file records no clock; --value-kind names the clock "
                "of a profile only, so leave it out.",
            )
        if value_kind is not None and doc.value_kind != value_kind:
            raise _bad_option(
                "--value-kind",
                f"the file's value_kind is {doc.value_kind}; --value-kind only names "
                "the clock of a converted profile, so pass the same or none.",
            )
        return
    if isinstance(run, ErrorRun):
        if value_kind is not None:
            raise _bad_option("--value-kind", f"a {fmt} file counts errors; it has no clock, so leave it out.")
        return
    if value_kind is None and run.value_kind is None:
        raise _bad_option(
            "--value-kind",
            f"a {fmt} profile does not say which clock it sampled: pass "
            "--value-kind cpu for on-CPU sampling, wall for wall-clock time.",
        )


def _measured_commit(
    commit: str | None, fmt: str, doc: EvidenceDocument | None
) -> str | None:
    """The commit the run measured: *commit* or the file's, which must agree.

    A converted file's commit is what its tool recorded, never taken on its
    own: *commit* is required and the recorded one only cross-checks it. A
    production-only kind needs none: its window spans deploys, and a run that
    does not say which commit ran reads "deployed commit unknown".
    """
    in_file = doc.commit_sha if doc is not None else None
    converted = fmt != EVIDENCE_FORMAT
    if commit is not None and in_file is not None and commit != in_file:
        raise _bad_option(
            "--commit",
            f"the {fmt} file records commit {in_file}, so it did not measure "
            f"{commit}; pass the commit the run measured."
            if converted
            else f"the file says it measured {in_file}; pass the same commit or none.",
        )
    measured = commit or (None if converted else in_file)
    if measured is None and doc is not None and evidence_kinds[doc.kind].production_only:
        return None
    if measured is None:
        raise _bad_option(
            "--commit",
            "say which commit was measured: --commit $(git rev-parse HEAD) at the time "
            "of the run" + ("." if converted else ", or commit_sha in the file."),
        )
    return measured


def _joins_sites(doc: Any) -> bool:
    """Whether *doc* has entries that join through the stored statement sites."""
    return evidence_kinds[doc.kind].join == "statement" or (
        doc.kind == "query_count" and any(e.get("path") is None for e in doc.entries)
    )


async def _statement_sites(session: Any, repo_id: str, doc: Any) -> list[Any]:
    """The stored statement sites, when *doc* has entries that join through them."""
    if not _joins_sites(doc):
        return []
    from repowise.core.persistence.crud.statement_sites import list_statement_sites

    return await list_statement_sites(session, repo_id)


async def _join_stamp(
    session: Any, repo_id: str, doc: Any, samples: Mapping[str | None, Any] | None = None
) -> str:
    """The fingerprints of the stored sites and routes *doc*'s join reads, and
    the sample commits an error document's frames could not join at, so the
    same file joins afresh once they are read another way (``run_key``): a
    sample commit fetched since joins its frames."""
    from repowise.core.persistence.crud.http_routes import stored_routes_fingerprint
    from repowise.core.persistence.crud.statement_sites import stored_sites_fingerprint

    parts = []
    if _joins_sites(doc):
        # Not "None", which older runs that said "no site" carry: one added again is a new run.
        parts.append(f"sites={await stored_sites_fingerprint(session, repo_id) or 'not_read'}")
    if evidence_kinds[doc.kind].join in ROUTE_JOINS:
        parts.append(f"routes={await stored_routes_fingerprint(session, repo_id)}")
    if samples:
        parts.append(f"samples={_samples_stamp(samples)}")
    return ";".join(parts)


def _samples_stamp(samples: Mapping[str | None, Any]) -> str:
    """A digest of what each sample commit's check found (refused, or the files
    that join nothing), so the same error file joins afresh once a commit is
    fetched or a file is edited or restored."""
    digest = hashlib.blake2b(digest_size=8)
    for commit in sorted(c for c in samples if c):
        code = samples[commit]
        digest.update(f"{commit}={code.refused}:{','.join(sorted(code.changed))};".encode())
    return digest.hexdigest()


async def _stored_routes(session: Any, repo_id: str, doc: Any) -> list[Any]:
    """The stored routes (``http_routes``), when *doc*'s entries join through them."""
    if evidence_kinds[doc.kind].join not in ROUTE_JOINS:
        return []
    from repowise.core.persistence.crud.http_routes import list_http_routes

    return await list_http_routes(session, repo_id)


def _with_window(doc: EvidenceDocument, window: tuple[datetime, datetime] | None) -> EvidenceDocument:
    """*doc* covering ``--window``, as a file that states it would: stored with the
    run, named in the add result, its end the run's time when nothing else says
    one. Refused for a file that states its own."""
    if window is None:
        return doc
    if doc.window_start or doc.window_end:
        raise _bad_option("--window", "the file states its own window; leave --window out.")
    start, end = (as_utc(at) for at in window)
    if start is None or end is None or start >= end:
        raise _bad_option("--window", "a window names its start, then a later end.")
    return replace(doc, window_start=start, window_end=end)


async def store_evidence(
    session: Any,
    repo: Any,
    prepared: PreparedEvidence,
    *,
    repo_path: Path,
    workload: str,
    workload_class: str | None,
    environment: str = "unknown",
    allow_partial: bool = False,
    caps: EvidenceCaps,
    source: str = "cli",
    verified: bool = False,
    measured_at: datetime | None = None,
    command: str | None = None,
    ran_at: datetime | None = None,
    window: tuple[datetime, datetime] | None = None,
    history: CommitChain | None = None,
    read_text: Callable[[str], str | None] | None = None,
) -> StoredEvidence:
    """Join *prepared* to the index of *repo* (a repository row) and store the run.

    *repo_path* is the indexed checkout: its HEAD says whether the run is
    stale, and its settings rank the refreshed read model. *workload_class*
    None takes the class from the kind; *verified* lets a host that verified
    the sender store ``production`` (:func:`~.ingest.run_class`).
    *measured_at* is when the run was measured, when the sender knows: it
    wins, and corrects a stored run's time on a re-add. Else the time the file
    records (:attr:`PreparedEvidence.measured_at`), else *ran_at* (when the
    caller ran the workload, ``perf profile``'s start); those only fill a time
    a re-added run lacks.
    *window* (``--window``) is the wall-clock window a run whose file states
    none covers; refused for a file that states one.
    *command* is the command line that ran the workload (``--command``,
    checked here too, since a host may call this directly); without it the
    profile's own, when it names one (:attr:`ProfileRun.command`).
    *history* is the indexed commit's first-parent chain, for a host that
    keeps the index but not the clone (:mod:`.commit_chain`): given, a run's
    commit is compared with the indexed one through it and git is never
    asked, and the index is taken as read from a clean clone. *read_text*
    reads the indexed code for such a host: a repo-relative ``/``-separated
    path (a key: never URL-decoded or passed as an argument) to the text at
    the indexed commit, None when it holds no such file. Given, frames are
    placed on what it reads in place of the checkout's files, for a run
    whose code reads the same as the indexed code (:func:`_indexed_reader`):
    the file as git holds it there, looked up by its exact name, never a
    build output git does not hold. With no checkout, :func:`ingest_evidence`
    takes error files only; a profile comes here. Raises
    :class:`EvidenceRefusedError`, before anything is written, for a profile
    that ran bundled or compiled code of the checkout or a class the kind
    does not take.
    """
    from repowise.core.analysis.health.coverage import live_head_commit
    from repowise.core.persistence.crud import save_evidence_run

    from .hotness import refresh_symbol_hotness
    from .ingest import (
        cap_entries,
        cap_rows,
        entry_paths,
        join_entries,
        load_origins,
        load_symbols,
        run_class,
        run_fields,
        run_key,
        stamp_bodies,
        unlisted_count,
    )

    _check_command(command)
    root = prepared.checkout_root
    index_commit = getattr(repo, "head_commit", None)
    head_sha = live_head_commit(repo_path, repo)
    # Only a profile's frames are checked against the indexed commit; every
    # other kind keeps the uncommitted-edit check alone.
    code, dirty = _code_state(
        root,
        prepared.commit,
        index_commit if _is_profile(prepared) else None,
        prepared.dirty,
        history,
    )
    changed = code.changed

    text, doc, conversion = prepared.text, prepared.doc, None
    if prepared.run is not None:
        if root is None:  # prepare_evidence refuses this first; kept for the type
            raise _bad_option("--checkout-root", _NEEDS_CHECKOUT)
        indexed = _profile_indexed_reader(read_text, prepared, index_commit, code, dirty)
        conversion, changed, code = await _convert(
            session, repo.id, prepared, root, code, indexed
        )
        text = json.dumps({**conversion.document, **_runtime_fields(prepared)}, sort_keys=True)
        doc = parse_evidence(text)
    elif prepared.errors is not None:
        text, environment = await _convert_errors(
            session,
            repo.id,
            prepared,
            index_commit,
            workload,
            environment,
            history,
            None if read_text is None else _indexed_reader(read_text, not dirty),
        )
        doc = parse_evidence(text)

    doc = _with_window(doc, window)
    if window is not None and doc.kind == "error_event":
        # The run key digests the text, which names no window: put it in, so
        # two empty error windows of one source are two runs, never one
        # restamped. (A profile re-added under a corrected window still is.)
        text = f"{text} {window[0].isoformat()}..{window[1].isoformat()}"
    _check_window(doc)
    stored_class, why = run_class(doc.kind, workload_class, verified=verified)
    if stored_class is None:
        raise _bad_option("--class", why or "")
    spec = evidence_kinds[doc.kind]
    over_cap = await _workload_cap_refusal(session, repo.id, spec, workload, environment, caps)
    if over_cap is not None:
        return StoredEvidence(over_cap)
    doc = await _placed_tests(session, repo.id, doc, prepared.report_dir)
    # Caps before the join: what is cut is counted as truncated, never read.
    join_doc, cut = cap_entries(doc)
    samples = _sample_code(spec, root, join_doc, index_commit, history)
    paths = entry_paths(join_doc)
    origins = await load_origins(session, repo.id, paths)
    joined = join_entries(
        join_doc,
        _template_files(doc, conversion) | await load_symbols(session, repo.id, paths),
        origins,
        changed or frozenset(),
        await _statement_sites(session, repo.id, doc),
        await _stored_routes(session, repo.id, doc),
        samples,
    )
    # A group cut before the join counts as one a cap cut after it would.
    joined.matched += cut
    _recount_changed(joined.skipped, code)
    sites_unread = await _recount_unread_sites(session, repo.id, doc, joined)
    # A benchmark or test keeps its row without its function, and a route or
    # statement names none, so only the kinds that need the join can be
    # mostly unmapped.
    outside = await _stores_as_outside(session, repo.id, prepared, doc, joined)
    # A duplicate names a function already matched: not an entry that failed to map.
    measured = len(doc.entries) - joined.skipped["duplicate"]
    partial = not outside and _mostly_unmapped(spec, joined.matched, measured)
    provenance = RunProvenance(
        workload_name=workload,
        workload_class=stored_class,
        commit_sha=prepared.commit,
        checkout_root=str(root) if root is not None else None,
        dirty=dirty,
        environment=environment,
        source=source,
        tests_failed=prepared.run.tests_failed if prepared.run is not None else None,
        workload_command=_workload_command(command, prepared),
    )
    summary = _summary(doc, provenance, joined, partial, index_commit, head_sha)
    summary["input_format"] = prepared.format
    summary["profiles"] = prepared.profiles
    warnings: list[dict[str, Any]] = []
    if sites_unread:
        warnings.append(_SITES_NOT_READ)
    warnings += _commit_check(summary, doc.kind, code)
    if conversion is not None:
        summary["conversion"] = conversion.summary()
        warnings += await _conversion_warnings(session, repo.id, prepared, summary, outside)
    if stored_class == "production":
        summary["window"] = _window(doc)
        # An error group's frames are checked against its own sample's commit.
        if prepared.commit is None and spec.join != "stack":
            warnings.append(_DEPLOYED_COMMIT_UNKNOWN)
    warnings += _stack_summary(spec, summary, join_doc, joined)
    if warnings:
        summary["warnings"] = warnings
    refused = _not_stored(
        partial and not allow_partial,
        # An empty window is stored; a window whose every entry was refused is not.
        bool(joined.rows) or outside or (spec.stores_empty and doc.units_total == 0),
    )
    if refused is not None:
        return await _refused(session, repo.id, prepared, summary, refused)

    rows, truncated = cap_rows(doc.kind, joined.rows, caps)
    truncated += cut
    if doc.kind == "profile":
        await stamp_bodies(
            session,
            repo.id,
            rows,
            index_at_measured_commit=_bodies_measured(index_commit, prepared.commit, code),
        )
    fields = run_fields(
        doc,
        provenance,
        joined,
        key=run_key(
            text,
            provenance,
            doc.kind,
            index_commit,
            prepared.report_dir,
            await _join_stamp(session, repo.id, doc, samples),
        ),
        truncated=truncated,
        mapping_partial=partial,
        unlisted=unlisted_count(joined.rows, origins) if doc.kind == "profile" else None,
    )
    if measured_at is not None:
        fields["measured_at"] = as_utc(measured_at)
    write = await save_evidence_run(
        session,
        repo.id,
        fields,
        rows,
        inferred_measured_at=as_utc(prepared.measured_at or doc.window_end or ran_at),
        history_runs=caps.history_runs,
        max_runs=caps.max_runs,
    )
    if doc.kind == "profile":
        # Profiles are what the read model is built from, and the save may
        # have pruned an older one. Best effort: the run stays stored.
        await refresh_symbol_hotness(
            session, repo.id, head_commit=index_commit, repo_path=repo_path
        )
    await _refresh_ran_dead_code(session, repo.id, doc.kind)
    await _refresh_causes(session, repo.id, doc.kind, index_commit, repo_path)
    if not write.restamped:  # a re-added run was judged when first stored
        await _record_new_error_groups(session, repo.id, write.run_id, doc.kind, stored_class)
    payload = {
        **summary,
        "stored": True,
        "run_id": write.run_id,
        "restamped": write.restamped,
        "rows_written": write.rows_written,
        "truncated": truncated,
        "runs_pruned": write.runs_pruned,
    }
    if doc.kind == "profile":
        # Only when the run ranks nothing, so every other result is unchanged.
        payload.update(await _unranked(session, repo.id, write.run_id, repo_path))
    return StoredEvidence(payload, rows_kept=len(rows))


#: Run kinds the performance causes read (``crud.finalize_performance_opportunities``):
#: measured hotspots from profiles, the ``queries`` facet from query counts, and
#: the N+1 lead from production statement windows.
_CAUSE_KINDS = frozenset({"profile", "query_count", "statement_stats"})


async def _refresh_ran_dead_code(session: Any, repo_id: str, kind: str) -> None:
    """A function on a stored production error's stack is no dead-code cleanup
    candidate (``crud.refresh_ran_findings``). A profile reaches the same rule
    through the ``symbol_hotness`` rebuild."""
    if kind != "error_event":
        return
    from repowise.core.persistence.crud import refresh_ran_findings

    await refresh_ran_findings(session, repo_id)


async def _record_new_error_groups(
    session: Any, repo_id: str, run_id: str, kind: str, run_class: str
) -> None:
    """Record a production error run's new groups on the event bus
    (``events.store.record_error_groups``). Best effort: a failure leaves the
    run stored and records no event."""
    if kind != "error_event" or run_class != "production":
        return
    from repowise.core.events.store import record_error_groups

    try:
        async with session.begin_nested():
            await record_error_groups(session, repo_id, run_id)
    except Exception as exc:  # best effort: the run is what was asked for
        _log.warning("new error group events not recorded: %s", exc)


async def _refresh_causes(
    session: Any, repo_id: str, kind: str, commit: str | None, repo_path: Path
) -> None:
    """Rebuild the performance causes after a run they read is stored, so a
    measured item reaches Fix first at once, not at the next update that
    analyses a file (an update with nothing to analyse never rebuilds them).
    Plans follow the repository's ``refactoring`` settings, as at index time.
    Best effort: a failure leaves the causes as they were and the run stored."""
    if kind not in _CAUSE_KINDS:
        return
    from repowise.core.analysis.health.config import HealthConfig
    from repowise.core.analysis.health.refactoring.performance_fix import PerformancePlanPolicy
    from repowise.core.persistence.crud import finalize_performance_opportunities

    try:
        cfg = HealthConfig.load(repo_path)
        policy = PerformancePlanPolicy(
            enabled=cfg.refactoring_enabled and "performance_fix" not in cfg.disabled_refactorings,
            min_confidence=cfg.refactoring_min_confidence,
        )
        async with session.begin_nested():
            await finalize_performance_opportunities(
                session, repo_id, analyzed_commit=commit, plan_policy=policy
            )
    except Exception as exc:  # best effort: the run is what was asked for
        _log.warning("performance causes not rebuilt after evidence add: %s", exc)


#: Skips for code nobody here maintains (the converter's and the join's): not
#: a fault of the mapping.
_NOT_REPO_CODE = frozenset({"outside_repo", "generated", "vendored"})


async def _stores_as_outside(
    session: Any, repository_id: str, prepared: PreparedEvidence, doc: EvidenceDocument, joined: Any
) -> bool:
    """A profile with no row that is stored anyway: its time ran outside repo
    code (:func:`_outside_repo_code`). One recorded in another checkout of this
    repository reads as all outside too, and is refused as before, never
    stored as library time (:func:`_names_repo_files`)."""
    if joined.rows or not _outside_repo_code(doc, joined.skipped):
        return False
    if prepared.run is None:
        # A v1 file says its split itself; it has no frames to check.
        return True
    if any(not f.path for f in prepared.run.frames):
        # A frame with no file could be repo code the resolver could not place.
        return False
    return not await _names_repo_files(session, repository_id, prepared.run)


def _outside_repo_code(doc: EvidenceDocument, skipped: Mapping[str, int]) -> bool:
    """A profile with no row to store because its time ran outside repo code.

    It recorded its split, repo code itself holds under
    ``evidence.status.REPO_BOUND`` of it, and every frame or entry left out
    ran outside the checkout or in generated or vendored code. Such a run is
    stored with no rows, so "the time is outside your code" is kept as its
    split; a profile with repo frames that did not resolve (a moved function,
    a mismatched line, an edited file) is still refused.
    """
    from .status import outside_repo_code, run_share

    if doc.kind != "profile":
        return False
    shares = {"repo_self_share": run_share(doc.total, doc.repo_self)}
    return outside_repo_code(shares) and set(doc.skipped) | set(skipped) <= _NOT_REPO_CODE


#: A refused profile whose Python frames name repo files by a short relative
#: path: py-spy without ``--full-filenames`` writes each file relative to the
#: ``sys.path`` entry it came from (``mypkg/x.py`` for ``src/mypkg/x.py``).
_FULL_FILENAMES = (
    "Its Python frames name repo files by a path relative to where they were "
    "imported from, which cannot be placed in the checkout. Re-record with "
    "py-spy --full-filenames."
)


async def _refused(
    session: Any,
    repository_id: str,
    prepared: PreparedEvidence,
    summary: dict[str, Any],
    reason: str,
) -> StoredEvidence:
    """A run not stored, with a ``remedy`` when its frames name repo files by
    a short py-spy path (:data:`_FULL_FILENAMES`)."""
    payload = {**summary, "stored": False, "reason": reason}
    if prepared.run is not None and await _names_repo_files(
        session, repository_id, prepared.run, short_python=True
    ):
        payload["remedy"] = _FULL_FILENAMES
    return StoredEvidence(payload)


async def _names_repo_files(
    session: Any, repository_id: str, run: Any, *, short_python: bool = False
) -> bool:
    """Whether a frame of *run* names a file this repository indexes from
    outside the checkout: an absolute path that ends with an indexed path (the
    profile ran another checkout of this code), or a relative path that an
    indexed path ends with (it was written from a subdirectory). Compared
    without case. Read only for a run with no frame in the checkout or one that
    is refused, so the one statement runs rarely. *short_python* reads only Python frames whose
    relative path is a shorter tail of an indexed path (py-spy without
    ``--full-filenames``); a relative path that is an indexed file in full is
    read from the checkout root and is no such frame.

    Ceiling: a library file that shares a root-level file's name (a vendored
    ``utils.py`` beside the repo's own) reads as this code too, and the run is
    refused as it was before, never stored wrongly."""
    frames = {
        f.path.replace("\\", "/").casefold()
        for f in run.frames
        if f.path and (not short_python or f.language == "python")
    }
    if not frames:
        return False
    indexed, tails = await _indexed_paths(session, repository_id)
    names = _names_by_short_path if short_python else _names_indexed_file
    return any(names(frame, indexed, tails) for frame in frames)


async def _indexed_files(session: Any, repository_id: str) -> list[str]:
    """The repository's indexed file paths, as the index spells them."""
    from sqlalchemy import select

    from repowise.core.persistence.models import WikiSymbol

    return list(
        (
            await session.execute(
                select(WikiSymbol.file_path)
                .where(WikiSymbol.repository_id == repository_id)
                .distinct()
            )
        ).scalars()
    )


def _tails(path: str) -> list[str]:
    """Every tail of *path* on a segment boundary: ``a/b/c.py`` gives ``a/b/c.py``, ``b/c.py``, ``c.py``."""
    return ["/".join(path.split("/")[i:]) for i in range(path.count("/") + 1)]


async def _indexed_paths(session: Any, repository_id: str) -> tuple[set[str], set[str]]:
    """The repository's indexed file paths without case, and every tail of each (:func:`_tails`)."""
    indexed = {path.casefold() for path in await _indexed_files(session, repository_id)}
    return indexed, {tail for p in indexed for tail in _tails(p)}


async def _installed_copy(
    session: Any, repository_id: str, run: Any, conversion: Mapping[str, Any]
) -> dict[str, Any] | None:
    """A warning when this repository's own Python code ran from an installed
    copy (``site-packages/<pkg>/...``, a non-editable install) for
    :data:`~.status.HOLDS` or more of a run that spent under
    :data:`~.status.REPO_BOUND` in the checkout's code: those frames are not
    the checkout's files, so none of them joined. A frame is a copy when the
    path below ``site-packages`` is a package module (``pkg/mod.py``, not a
    lone ``mod.py``) that ends an indexed path of the repository's production
    code (``code_origin``: a vendored copy is someone else's, so an installed
    ``requests`` is no copy of ``src/pip/_vendor/requests``), and the run holds
    two such modules or more. Ceiling:
    an installed library that shares a package and module name with one this
    repository maintains reads as a copy."""
    from .status import HOLDS, outside_repo_code

    if not conversion.get("total") or not outside_repo_code(conversion):
        return None
    below = _installed_modules(run)
    if not below:
        return None
    own = await _own_tails(session, repository_id, set(below.values()))
    copies = {i for i, tail in below.items() if tail in own}
    if len({below[i] for i in copies}) < 2:
        # One module is a name collision as often as a copy: a copy runs several.
        return None
    by_package: Counter[str] = Counter()
    for stack in run.stacks:
        if hit := copies.intersection(stack.frames):
            by_package[below[min(hit)].split("/", 1)[0]] += stack.weight
    share = sum(by_package.values()) / conversion["total"]
    if share < HOLDS:
        return None
    package = by_package.most_common(1)[0][0]
    return {
        "code": "installed_copy",
        "installed_copy_share": round(share, 4),
        "message": (
            f"{share:.0%} of this run ran this repository's own code from an installed "
            f"copy (site-packages/{package}), not from the checkout, so none of it joined."
        ),
        "remedy": (
            "Install the package editable (pip install -e ., uv pip install -e .) or run "
            "it from the checkout, then profile again."
        ),
    }


def _installed_modules(run: Any) -> dict[int, str]:
    """Per Python frame of *run* in an installed package module, the path below
    ``site-packages`` without case (``pkg/mod.py``; a lone ``mod.py`` is left out)."""
    from .profile_convert import installed_module_path

    return {
        i: tail.casefold()
        for i, f in enumerate(run.frames)
        if f.language == "python"
        and (tail := installed_module_path(f.path)) is not None
        and "/" in tail
    }


async def _own_tails(session: Any, repository_id: str, wanted: set[str]) -> set[str]:
    """Those of *wanted* that end an indexed path of the repository's production
    code (``code_origin``, stored or by path): not a vendored or generated copy,
    nor an example or test module that shares a library's name."""
    from .ingest import load_origins

    owners: dict[str, list[str]] = {}
    for path in await _indexed_files(session, repository_id):
        for tail in _tails(path.casefold()):
            if tail in wanted:
                owners.setdefault(tail, []).append(path)
    if not owners:
        return set()
    origins = await load_origins(session, repository_id, {p for ps in owners.values() for p in ps})
    return {
        tail
        for tail, paths in owners.items()
        if any(origins.get(p) == "production" for p in paths)
    }


def _names_indexed_file(frame: str, indexed: set[str], tails: set[str]) -> bool:
    """A relative *frame* path an indexed path ends with, or any path ending with one."""
    parts = [p for p in frame.split("/") if p and p != "."]
    if not parts:
        return False
    if "/".join(parts) in tails and not _absolute(frame):
        return True
    return any("/".join(parts[i:]) in indexed for i in range(len(parts)))


def _names_by_short_path(frame: str, indexed: set[str], tails: set[str]) -> bool:
    """A relative *frame* path that is a shorter tail of an indexed path."""
    rel = "/".join(p for p in frame.split("/") if p and p != ".")
    return not _absolute(frame) and rel in tails and rel not in indexed


def _absolute(path: str) -> bool:
    """A POSIX, drive-letter or ``file://`` path, as the frame resolver reads one."""
    return path.startswith("/") or bool(re.match(r"[a-z]:/|file://", path))


def _not_stored(partial: bool, has_rows: bool) -> str | None:
    """Why a joined run is not stored: ``mostly_unmapped`` (a fragment, not
    allowed), ``nothing_matched`` (no row, and not a run outside repo code);
    ``None`` to store it."""
    if partial:
        return "mostly_unmapped"
    return None if has_rows else "nothing_matched"


def _mostly_unmapped(spec: Any, matched: int, entries: int) -> bool:
    """Whether fewer than half the entries mapped, for a kind that needs the
    join: a benchmark or test keeps its row without its function, and a route
    or statement names none, so only the location kinds can be mostly unmapped."""
    from repowise.core.analysis.health.coverage.discovery import mostly_unmapped

    return spec.join in LOCATION_JOINS and not spec.keeps_unlinked and mostly_unmapped(matched, entries)


async def _unranked(
    session: Any, repository_id: str, run_id: str, repo_path: Any
) -> dict[str, str]:
    """``{"unranked": why}`` when the profile run just stored ranks no function
    and a reason holds (``crud.unranked_notes``), else empty."""
    from repowise.core.persistence.crud import unranked_notes
    from repowise.core.persistence.models import EvidenceRun

    from .hotness import rank_floor

    run = await session.get(EvidenceRun, run_id)
    if run is None:
        return {}
    notes = await unranked_notes(session, repository_id, [run], min_samples=rank_floor(repo_path))
    return {"unranked": notes[run_id]} if run_id in notes else {}


#: The warning a production run with no deployed commit gets.
_DEPLOYED_COMMIT_UNKNOWN = {
    "code": "deployed_commit_unknown",
    "message": (
        "The file does not say which commit was deployed, so its rows read as "
        "measured at an unknown commit and never rank against code that changed since."
    ),
    "remedy": (
        "Pass --commit with the deployed commit, or set commit_sha (the newest "
        "deployed) and base_commit_sha (the oldest) in the file."
    ),
}


def _workload_command(command: str | None, prepared: PreparedEvidence) -> str | None:
    """The command stored with the run: *command* as given, else the profile's
    own when it fits :data:`MAX_COMMAND_CHARS`."""
    if command is not None:
        return command.strip()
    found = prepared.run.command if prepared.run is not None else None
    return found if found and len(found) <= MAX_COMMAND_CHARS else None


def _check_window(doc: EvidenceDocument) -> None:
    """Refuse an error run that does not say the window it covers: its counts
    and its "no errors" are claims about that window."""
    if evidence_kinds[doc.kind].join == "stack" and (doc.window_start is None or doc.window_end is None):
        raise _bad_option(
            "--window",
            "an error_event run covers a window: set window.start and window.end in the "
            "file, or pass --window.",
        )


async def _workload_cap_refusal(
    session: Any, repo_id: str, spec: Any, workload: str, environment: str, caps: EvidenceCaps
) -> dict[str, Any] | None:
    """The result of an error run not stored because its (*workload*,
    *environment*) would be one more than ``evidence.errors.max_workloads``;
    None to store it. Retention keeps every workload's newest run, so only
    this bounds the store.

    Ceiling: a soft cap. Two ingests of new workloads at once (parallel hosted
    workers) can each see room for one; upgrade path: lock the repository row
    on Postgres before the read."""
    if spec.join != "stack":
        return None
    from sqlalchemy import select

    from repowise.core.persistence.models import EvidenceRun

    result = await session.execute(
        select(EvidenceRun.workload_name, EvidenceRun.environment)
        .where(EvidenceRun.repository_id == repo_id, EvidenceRun.kind == spec.name)
        .distinct()
    )
    stored = {(row.workload_name, row.environment) for row in result}
    if (workload, environment) in stored or len(stored) < caps.max_error_workloads:
        return None
    return {
        "kind": spec.name,
        "workload": workload,
        "environment": environment,
        "stored": False,
        "reason": "max_workloads",
        "remedy": (
            f"{caps.max_error_workloads} {spec.name} workloads are stored already: raise "
            "evidence.errors.max_workloads, or configure fewer projects or environments."
        ),
    }


def _sample_code(
    spec: Any,
    root: Path | None,
    doc: EvidenceDocument,
    index_commit: str | None,
    history: CommitChain | None = None,
) -> dict[str | None, Any] | None:
    """The :class:`~.error_groups.SampleCode` of each distinct sample commit of
    an error document, compared with the indexed commit once per commit; None
    for a kind that joins no stack.

    Fail closed: no commit, a SHA that is not a commit git can read here, an
    index with no commit, or a checkout whose edits git cannot list joins no
    frame. A production sample ran its commit's committed code, so the files
    that differ between that commit and the indexed one join nothing, nor do
    the files the index read with uncommitted edits. With *history* (a host
    with no clone) the commits are compared through it instead of git.
    """
    from .error_groups import RELEASE_UNKNOWN, SampleCode

    if spec.join != "stack":
        return None
    out: dict[str | None, Any] = {None: SampleCode(refused=RELEASE_UNKNOWN)}
    commits = {e["sample_commit"] for e in doc.entries} - {None}
    edits = _index_edits(root, index_commit, history) if commits else frozenset()
    for commit in commits:
        out[commit] = _one_sample(root, commit, index_commit, edits, history)
    return out


def _index_edits(
    root: Path | None, index_commit: str | None, history: CommitChain | None = None
) -> frozenset[str] | None:
    """The files the index may have read with uncommitted edits: those that
    differ from HEAD when the checkout is at the indexed commit; None when git
    cannot say. A host with *history* and no checkout has none: it indexed a
    clean clone."""
    del history  # the checkout, when there is one, still says what it edited
    if root is None or index_commit is None:
        return frozenset()
    at_head, uncommitted = _head_state(root, index_commit)
    return uncommitted if at_head else frozenset()


def _one_sample(
    root: Path | None,
    commit: str,
    index_commit: str | None,
    edits: frozenset[str] | None,
    history: CommitChain | None = None,
) -> Any:
    """One sample commit's :class:`~.error_groups.SampleCode` (see :func:`_sample_code`)."""
    from .error_groups import INDEX_COMMIT_UNKNOWN, RELEASE_UNREADABLE, SampleCode

    if index_commit is None:
        return SampleCode(refused=INDEX_COMMIT_UNKNOWN)
    if edits is None:
        return SampleCode(refused=RELEASE_UNREADABLE)
    if history is not None:
        # The same answers as git's below, read from the host's record: a
        # commit off it (or a record of another index) is one it cannot read.
        changed = history.paths_between(index_commit, commit)
        if changed is None:
            return SampleCode(refused=RELEASE_UNREADABLE)
        if commit == index_commit:
            return SampleCode(changed=edits, changed_reason="dirty_file")
        return SampleCode(changed=changed | edits)
    if commit == index_commit:
        # Nothing is diffed at the indexed commit, so ask git that it holds it
        # (a shallow clone or a copied index may not): its lines are read from it.
        if not _is_commit(root, commit):
            return SampleCode(refused=RELEASE_UNREADABLE)
        return SampleCode(changed=edits, changed_reason="dirty_file")
    changed = _paths_between(root, index_commit, commit) if _is_commit(root, commit) else None
    if changed is None:
        return SampleCode(refused=RELEASE_UNREADABLE)
    return SampleCode(changed=changed | edits)


def _is_commit(root: Path | None, sha: str) -> bool:
    """Whether *sha* names a commit object git can read under *root* (a tree or
    blob id is not one)."""
    from repowise.core.analysis.git_cli import run_git

    if root is None:
        return False
    try:
        proc = run_git(["cat-file", "-t", sha], root)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "commit"


def _stack_summary(
    spec: Any, summary: dict[str, Any], doc: EvidenceDocument, joined: Any
) -> list[dict[str, Any]]:
    """For an error run: the frames cut in *summary*, and a warning when error
    groups place no frame because their sample's release could not be checked
    against the index. Nothing for any other kind."""
    from .error_groups import RELEASE_REASONS

    if spec.join != "stack":
        return []
    summary["frames_truncated"] = sum(e["frames_cut"] for e in doc.entries)
    groups = sum(n for reason, n in joined.unlinked.items() if reason in RELEASE_REASONS)
    # A window spans deploys, so each sample is checked at its own release, never the
    # run's: every kept group whose release was not refused (RELEASE_REASONS) was.
    summary["samples_checked"] = len(joined.rows) - groups
    if not groups:
        return []
    return [
        {
            "code": "error_release_unchecked",
            "message": (
                f"{groups} error group(s) placed no frame: the sample's release is not a "
                "commit SHA, or git cannot read that commit here."
            ),
            "remedy": (
                "Set the SDK's release to the deployed commit SHA (for example "
                "release=$(git rev-parse HEAD)), and make sure the repository the index "
                "is built from holds that commit."
            ),
        }
    ]


def read_kind(prepared: PreparedEvidence) -> str:
    """The kind *prepared* holds: its document's, else an error file's or a profile's."""
    if prepared.doc is not None:
        return prepared.doc.kind
    return "error_event" if prepared.errors is not None else "profile"


def _is_profile(prepared: PreparedEvidence) -> bool:
    """A profile converted from its tool's file, or a v1 profile document."""
    return prepared.run is not None or (prepared.doc is not None and prepared.doc.kind == "profile")


def _recount_changed(skipped: Any, code: _CodeState) -> None:
    """Count a v1 profile's entries in a file that differs at the indexed
    commit under *code*'s reason, not as an uncommitted ``dirty_file``."""
    if code.reason is not None and skipped.get("dirty_file"):
        skipped[code.reason] += skipped.pop("dirty_file")


async def _recount_unread_sites(session: Any, repo_id: str, doc: Any, joined: Any) -> bool:
    """Count a statement no site matched under ``sites_not_read`` when the index has
    no finished read of the sites: nobody looked, so none may be said to be missing.
    Whether one was counted."""
    from repowise.core.persistence.crud.statement_sites import stored_sites_fingerprint

    missed = [c for c in (joined.skipped, joined.unlinked) if c.get("no_statement_site")]
    if not missed or not _joins_sites(doc):
        return False
    if await stored_sites_fingerprint(session, repo_id) is not None:
        return False
    for counts in missed:
        counts["sites_not_read"] += counts.pop("no_statement_site")
    return True


#: The warning a statement gets when the index holds no read of the statement sites.
_SITES_NOT_READ = {
    "code": "statement_sites_not_read",
    "message": (
        "The index has not read where this repository's code sends its statements, so "
        "the statements counted as sites_not_read could not be matched to a function."
    ),
    "remedy": "Run `repowise update`. This evidence matches once it is added again.",
}


def _commit_check(summary: dict[str, Any], kind: str, code: _CodeState) -> list[dict[str, Any]]:
    """Put whether a profile of another commit was checked in *summary*; the
    warning to add when it could not be."""
    if kind != "profile" or code.checked is None:
        return []
    summary["commit_checked"] = code.checked
    return [] if code.checked else [_COMMIT_UNCHECKED]


def _bodies_measured(index_commit: str | None, commit: str | None, code: _CodeState) -> bool:
    """Whether each joined row's indexed body is the one measured: the index is
    at the commit measured, or the run was checked against it, so every row
    joined a body that reads the same at both."""
    return (index_commit is not None and index_commit == commit) or bool(code.checked)


#: The warning a profile gets when its commit could not be checked against the index.
_COMMIT_UNCHECKED = {
    "code": "profile_commit_unchecked",
    "message": (
        "The profile's commit could not be compared with the indexed commit (one of "
        "them is unknown, or git cannot read the profiled commit here), so its frames "
        "joined by name and line without checking that the code is the same."
    ),
    "remedy": (
        "Pass --commit with the commit the profile ran, fetch it into this checkout, "
        "or run `repowise update` at that commit and add the profile again."
    ),
}


def _window(doc: EvidenceDocument) -> dict[str, Any]:
    """The window a production run covers, as the add result names it."""
    return {
        "start": doc.window_start.isoformat() if doc.window_start else None,
        "end": doc.window_end.isoformat() if doc.window_end else None,
        "base_commit_sha": doc.base_commit_sha,
    }


async def _conversion_warnings(
    session: Any, repo_id: str, prepared: PreparedEvidence, summary: Mapping[str, Any], outside: bool
) -> list[dict[str, Any]]:
    """What a converted profile warns about: an installed copy of the repo's own
    package (:func:`_installed_copy`) and processes it did not profile
    (:func:`_unprofiled_children`). An installed copy explains a run with no
    repo frame, so the server-master reading of it would be a second, wrong remedy."""
    copy = await _installed_copy(session, repo_id, prepared.run, summary["conversion"])
    # A file of several processes (py-spy --subprocesses) holds its workers, as several files do.
    processes = max(prepared.profiles, prepared.run.processes or 1)
    children = _unprofiled_children(summary, processes, stored_outside=outside and copy is None)
    return [w for w in (children, copy) if w is not None]


def _unprofiled_children(
    summary: Mapping[str, Any], profiles: int, *, stored_outside: bool = False
) -> dict[str, Any] | None:
    """A warning when a single profile spent time starting or waiting on other processes.

    Read from the profile's own frames (multiprocessing, process pools and
    subprocess in Python, os/exec in Go, child_process, cluster and worker
    threads in Node): the parent's side is all a profile of one process can
    show. With several profiles the caller has passed the workers, and which
    process a file sampled is not recorded, so no warning is given.

    A run stored as outside repo code (*stored_outside*: not one of another
    checkout, whose frames ran the app under other paths) that sampled no
    frame in repo code (``status.sampled_no_repo_code`` over the *summary*'s
    ``skipped`` and ``matched``) gets it too, however many files: a prefork
    server's master (gunicorn's arbiter) forks its workers without a frame any
    profiler shows, then sleeps, so the frames above never fire on it, yet its
    workers did all the repo's work.
    """
    from .status import sampled_no_repo_code

    conversion = summary["conversion"]
    if (
        stored_outside
        and conversion.get("total")
        and sampled_no_repo_code(summary["skipped"], summary["matched"])
    ):
        return {
            "code": "unprofiled_child_processes",
            "child_process_share": conversion.get("child_process_share"),
            "message": (
                "No sampled frame is in repo code: this profile is of a process that runs "
                "none of it, such as a prefork server's master (gunicorn, uvicorn --workers, "
                "celery prefork) or a launcher, whose workers do the work."
            ),
            "remedy": (
                "Re-record with py-spy record --subprocesses (or profile each worker process) "
                "and pass every profile to one `repowise evidence add`."
            ),
        }
    share = conversion.get("child_process_share")
    if profiles > 1 or share is None or share < UNPROFILED_CHILD_SHARE:
        return None
    return {
        "code": "unprofiled_child_processes",
        "child_process_share": share,
        "message": (
            f"{share:.0%} of this run went to starting or waiting on other processes "
            "(worker pools, subprocesses); their own work is not in this profile."
        ),
        "remedy": (
            "If those processes run repo code, profile each one and pass every profile "
            "to one `repowise evidence add` (several files, or the directory holding them)."
        ),
    }


async def _placed_tests(
    session: Any, repo_id: str, doc: EvidenceDocument, report_dir: str = ""
) -> EvidenceDocument:
    """*doc* with each test placed on an indexed file: one named from *report_dir*, the
    directory its report was read from (:func:`~.ingest.rebase_test_entries`), and one
    named only by its classname (:func:`~.ingest.place_test_entries`).

    The file list is read only when a test needs it.
    """
    rebase = bool(report_dir) and doc.kind == "test_timing"
    if not rebase and not any(entry.get("classname") for entry in doc.entries):
        return doc
    from repowise.core.persistence.crud.analysis.health.metrics import health_file_paths

    from .ingest import place_test_entries, rebase_test_entries

    files = await health_file_paths(session, repo_id)
    return place_test_entries(rebase_test_entries(doc, files, report_dir), files)


async def ingest_evidence(
    session: Any,
    repo: Any,
    data: bytes | Sequence[tuple[str, bytes]],
    *,
    repo_path: Path,
    workload: str,
    workload_class: str | None,
    name: str = "the evidence file",
    checkout_root: Path | None = None,
    commit: str | None = None,
    dirty: bool | None = None,
    environment: str = "unknown",
    input_format_name: str | None = None,
    value_kind: str | None = None,
    allow_partial: bool = False,
    max_file_mb: float | None = None,
    caps: EvidenceCaps | None = None,
    source: str = "cli",
    verified: bool = False,
    measured_at: datetime | None = None,
    expect_kind: str | None = None,
    require_checkout: bool = True,
    command: str | None = None,
    runtime_root: str | None = None,
    history: CommitChain | None = None,
    read_text: Callable[[str], str | None] | None = None,
    window: tuple[datetime, datetime] | None = None,
) -> dict[str, Any]:
    """Read *data*, join it to the index of *repo* and store the run; what ``evidence add`` does.

    *data* is one file's bytes (named *name* in messages), or ``(name,
    bytes)`` for each profile of one run (:func:`prepare_evidence_files`).
    *repo* is the repository row (None reads as ``no_index``), *repo_path*
    the checkout its index was built from; *checkout_root* is the checkout
    the run used (default *repo_path*), whose source places a profile's
    frames; *runtime_root* the directory the code ran from as the runtime saw
    it (default the checkout), the root a frame's path is read under
    (:func:`runtime_root_option`). The other options
    are ``evidence add``'s; *max_file_mb* and *caps* default to the
    repository's ``evidence`` settings. Returns the result ``evidence add
    --format json`` prints. Raises :class:`EvidenceRefusedError` for a file or
    option it will not take, and for a file that is not of *expect_kind* when given.
    *require_checkout* False takes a checkout that is not a directory as none
    (stored as no ``checkout_root``): only for v1 entries, which read no source,
    and error files, whose samples are then checked through *history*
    (:func:`store_evidence`) or join no frame. *read_text* and *window*
    (``--window``) are :func:`store_evidence`'s.
    """
    commit = commit.lower() if commit is not None else None
    check_options(workload, workload_class, environment, commit, verified=verified, command=command)
    root: Path | None = (checkout_root or repo_path).resolve()
    if not root.is_dir():
        if require_checkout:
            raise _bad_option("--checkout-root", f"{root} is not a directory.")
        root = None
    if repo is None:
        return {"stored": False, "reason": "no_index"}
    if max_file_mb is None or caps is None:
        from repowise.core.repo_config import load_repo_config

        default_mb, default_caps, _ = evidence_caps(load_repo_config(repo_path))
        max_file_mb = default_mb if max_file_mb is None else max_file_mb
        caps = default_caps if caps is None else caps
    files = [(name, bytes(data))] if isinstance(data, bytes | bytearray) else list(data)
    prepared = prepare_evidence_files(
        files,
        checkout_root=root,
        commit=commit,
        dirty=dirty,
        input_format_name=input_format_name,
        value_kind=value_kind,
        max_file_mb=max_file_mb,
        runtime_root=runtime_root,
    )
    kind = read_kind(prepared)
    if expect_kind is not None and kind != expect_kind:
        raise EvidenceRefusedError(
            "invalid_evidence", f"{name} holds a {kind} run, not a {expect_kind} run"
        )
    stored = await store_evidence(
        session,
        repo,
        prepared,
        repo_path=repo_path,
        workload=workload.strip(),
        workload_class=workload_class,
        environment=environment,
        allow_partial=allow_partial,
        caps=caps,
        source=source,
        verified=verified,
        measured_at=measured_at,
        command=command,
        window=window,
        history=history,
        read_text=read_text,
    )
    return stored.payload


async def ingest_batch(
    session: Any,
    repo: Any,
    batch: SourceBatch,
    *,
    repo_path: Path,
    checkout_root: Path | None = None,
    caps: EvidenceCaps | None = None,
    history: CommitChain | None = None,
    read_text: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Store one :class:`~.sources.SourceBatch` the way :func:`ingest_evidence` stores a file.

    The batch's entries become the ``repowise-evidence-v1`` file a user would
    upload (:func:`~.sources.batch_v1`), or its bytes are read by their
    ``profile-format``; then the same read, join, store and refresh run, so the
    stored rows match an upload of the same entries. A source is verified by
    the host that registered it, so its batch may carry ``production`` where
    the kind allows it; a typed ``--class`` never can. Everything is written in
    one savepoint: a batch is stored whole or not at all. Raises
    :class:`EvidenceRefusedError` like :func:`ingest_evidence`.

    Only profile bytes and Go output need the checkout (their frames and
    packages are placed on the source). A batch of entries, or of bytes in a
    format that names its files (v1, benchmark and test reports), reads no
    source, so a host with no checkout (hosted) passes one that does not
    exist and the run stores none. Error bytes read no source either; such
    a host passes *history* (:mod:`.commit_chain`) so their samples are
    checked against the indexed commit, and may pass *read_text*
    (:func:`store_evidence`) so frames that need source are placed.
    """
    from .sources import SOURCE_COLUMN, batch_v1

    if repo is None:
        # Refused, not ``stored: false``: the fetch keeps its cursor, so the
        # batch is fetched again once the repository is indexed.
        raise EvidenceRefusedError(
            "no_index",
            "the repository has no index to join the batch to",
            "run `repowise init`, then fetch again",
        )
    if (batch.entries is None) == (batch.data is None):
        raise EvidenceRefusedError(
            "invalid_evidence", "a batch carries exactly one of entries and data"
        )
    if batch.data is not None:
        data, input_format_name = batch.data, batch.format
    else:
        try:
            data, input_format_name = batch_v1(batch), EVIDENCE_FORMAT
        except ValueError as exc:
            raise EvidenceRefusedError("invalid_evidence", str(exc)) from None
    try:
        async with session.begin_nested():
            return await ingest_evidence(
                session,
                repo,
                data,
                repo_path=repo_path,
                workload=batch.workload,
                workload_class=batch.workload_class,
                name=f"the {batch.kind} batch",
                checkout_root=checkout_root,
                commit=batch.commit,
                environment=batch.environment or _batch_environment(batch),
                input_format_name=input_format_name,
                value_kind=batch.value_kind,
                # ``evidence.max_file_mb`` bounds a file someone hands over; a
                # batch is in memory already, and the per-run row caps still apply.
                # Refusing it would stop the cursor on it for good.
                max_file_mb=math.inf,
                caps=caps,
                source=SOURCE_COLUMN,
                verified=True,
                measured_at=batch.measured_at,
                expect_kind=batch.kind,
                # prepare_evidence refuses profile bytes with no checkout itself.
                require_checkout=False,
                runtime_root=batch.runtime_root,
                window=batch.window,
                history=history,
                read_text=read_text,
            )
    except EvidenceRefusedError as exc:
        field = _BATCH_FIELDS.get(exc.option or "")
        if field is None:
            raise
        # Name the batch field at fault, not the ``evidence add`` option it stands in for.
        raise EvidenceRefusedError(exc.code, f"batch {field}: {exc}", exc.hint) from None


def _batch_environment(batch: SourceBatch) -> str:
    """Where a batch that names no environment ran: production ran where users are."""
    spec = evidence_kinds.get(batch.kind)
    production = batch.workload_class == "production" or (
        spec is not None and spec.production_only and batch.workload_class is None
    )
    return "production" if production else "unknown"


#: ``evidence add`` options and the :class:`~.sources.SourceBatch` field each one is.
_BATCH_FIELDS = {
    "--class": "workload_class",
    "--commit": "commit",
    "--environment": "environment",
    "--input-format": "format",
    "--runtime-root": "runtime_root",
    "--value-kind": "value_kind",
    "--window": "window",
    "--workload": "workload",
}


async def _convert(
    session: Any,
    repo_id: str,
    prepared: PreparedEvidence,
    root: Path,
    code: _CodeState,
    indexed: Callable[[str], Sequence[str] | None] | None = None,
) -> tuple[Any, frozenset[str]]:
    """*prepared*'s profile run, its frames joined to the index at *root*, as a
    v1 document (or a refusal), and *code*'s changed files less those the
    resolver checked function by function (:func:`_working_tree_files`).

    A frame's path is read under the runtime root (*prepared*'s, else *root*);
    its source from the checkout at *root*, or from *indexed* (a host's
    reader, :func:`_indexed_reader`) when given."""
    from repowise.core.frame_resolver import (
        frame_paths,
        load_clr_symbols,
        load_cpp_symbols,
        load_frame_symbols,
        load_jvm_source_paths,
        load_php_symbols,
        place_clr_frames,
        place_cpp_frames,
        place_jvm_frames,
        place_php_frames,
    )

    from .profile_convert import convert_profile
    from .source_maps import remap_profile

    run, value_kind = prepared.run, prepared.value_kind
    seen = prepared.runtime_root or str(root)
    changed = code.changed
    from_disk: set[str] = set()
    reader, map_dirty = _profile_source(root, code, indexed, from_disk)
    run = await _anchor_relative(session, repo_id, run, seen)
    run = _anchor_modules(run, root, seen, prepared.format)
    if any(f.language in ("java", "kotlin") for f in run.frames):
        # A JVM profile names classes, not files: put each frame on its class's file.
        files = await load_jvm_source_paths(session, repo_id)
        run = replace(run, frames=place_jvm_frames(run.frames, root=seen, files=files))
    if any(f.language == "csharp" for f in run.frames):
        # A dotnet-trace export names types, not files: put each frame on its type's file.
        cs_symbols = await load_clr_symbols(session, repo_id)
        run = replace(run, frames=place_clr_frames(run.frames, root=seen, symbols_by_file=cs_symbols))
    if any(f.language == "php" and not f.path for f in run.frames):
        # An XHProf profile names classes, not files: put each frame on its class's file.
        php_symbols = await load_php_symbols(session, repo_id)
        run = replace(
            run,
            frames=place_php_frames(
                run.frames, root=seen, symbols_by_file=php_symbols, read_lines=reader
            ),
        )
    if any(f.language in ("c", "cpp") and not f.path for f in run.frames):
        # A collapsed C++ stack names functions, not files: put each frame on its definition.
        cpp_symbols = await load_cpp_symbols(session, repo_id)
        run = replace(
            run,
            frames=place_cpp_frames(
                run.frames, root=seen, symbols_by_file=cpp_symbols, read_lines=reader
            ),
        )
    symbols, origins = await load_frame_symbols(
        session,
        repo_id,
        frame_paths(run.frames, root=seen),
        fold_case=_folds_case(seen),
    )
    try:
        mapped = remap_profile(run, root=seen, read_lines=reader,
                               origins=origins, dirty_paths=map_dirty or ())
        code = _maps_from_disk(code, from_disk, mapped.frames != run.frames)
        # Load original sources as well as the bundle paths in the profile.
        extra = frame_paths(mapped.frames, root=seen) - frame_paths(run.frames, root=seen)
        if extra:
            original_symbols, original_origins = await load_frame_symbols(
                session, repo_id, extra, fold_case=_folds_case(seen),
            )
            symbols.update(original_symbols)
            origins.update(original_origins)
        working_tree = _working_tree_files(root, symbols, code)
        jinja_setup = await _jinja_setup(session, repo_id, mapped.frames, root, code, reader)
        conversion = convert_profile(
            mapped,
            root=seen,
            symbols_by_file=symbols,
            dirty_paths=changed or (),
            origins=origins,
            read_lines=reader,
            value_kind=value_kind,
            map_sources=False,
            working_tree=working_tree,
            changed_reason=code.reason,
            jinja_setup=jinja_setup,
        )
        return conversion, (changed - working_tree.keys() if changed is not None else None), code
    except EvidenceFormatError as exc:
        raise EvidenceRefusedError("invalid_evidence", str(exc), exc.hint) from None


def _profile_source(
    root: Path,
    code: _CodeState,
    indexed: Callable[[str], Sequence[str] | None] | None,
    from_disk: set[str],
) -> tuple[Callable[[str], Sequence[str] | None], frozenset[str] | None]:
    """The ``read_lines`` a profile's frames are placed with, and the files a
    bundle or map may not be read from (:func:`_convert`)."""
    from repowise.core.frame_resolver import checkout_reader

    # Read at the commit that ran, a bundle and its map place frames as they
    # ran; the functions they land on are checked like any other.
    map_dirty = code.changed if code.reason is None else frozenset()
    if indexed is not None:
        return indexed, map_dirty
    if code.ran_at is None:
        return checkout_reader(root), map_dirty
    return _commit_reader(root, code.ran_at, from_disk), map_dirty


async def _anchor_relative(session: Any, repo_id: str, run: Any, root: str) -> Any:
    """*run* with each relative frame path the index holds read from *root*.

    py-spy without ``--full-filenames`` names files relative to the
    ``sys.path`` entry they came from, the checkout's and the standard
    library's alike: only indexed ones are anchored, so a library stays one
    (:func:`~repowise.core.frame_resolver.anchor_relative_frames`). One
    lookup, only for a profile that names a relative path.
    """
    from repowise.core.frame_resolver import (
        anchor_relative_frames,
        load_frame_symbols,
        relative_frame_paths,
    )

    relative = relative_frame_paths(run.frames)
    if not relative:
        return run
    found, _ = await load_frame_symbols(
        session, repo_id, relative, fold_case=_folds_case(root)
    )
    if not found:
        return run
    return replace(run, frames=anchor_relative_frames(run.frames, root=root, indexed=found))


def _anchor_modules(run: Any, checkout: Path, root: str, fmt: str) -> Any:
    """*run* with each Go file named by one of the repository's module paths put under *root*.

    A ``-trimpath`` build names files by import path; the checkout's
    ``go.mod`` files (and their local ``replace`` targets) say which modules
    are this repository's and where they sit, read as ``go-bench`` output's
    packages are (:func:`~repowise.core.ingestion.resolvers.go.read_go_modules`).
    A module path two directories declare names neither, so its files stay
    outside (:func:`~repowise.core.frame_resolver.anchor_module_frames`). A
    pprof profile with no Go file left under a directory names none of them
    and is refused with the reason (:func:`~.profile_formats.pprof.refuse_trimmed_paths`).
    """
    from repowise.core.frame_resolver import anchor_module_frames
    from repowise.core.ingestion.resolvers.go import read_go_modules

    from .profile_formats.pprof import refuse_trimmed_paths

    if any(f.language == "go" and f.path and not _rooted_path(f.path) for f in run.frames):
        dirs: dict[str, set[str]] = {}
        for module_dir, module_path in read_go_modules(checkout):
            dirs.setdefault(module_path, set()).add(module_dir)
        modules = {path: next(iter(found)) for path, found in dirs.items() if len(found) == 1}
        if modules:
            run = replace(run, frames=anchor_module_frames(run.frames, root=root, modules=modules))
    if fmt == "pprof":
        try:
            refuse_trimmed_paths(run.frames)
        except EvidenceFormatError as exc:
            raise EvidenceRefusedError("invalid_evidence", str(exc), exc.hint) from None
    return run


def _rooted_path(path: str) -> bool:
    """Whether *path* names a file under some directory (a POSIX or Windows absolute path)."""
    return PurePosixPath(path).is_absolute() or PureWindowsPath(path).is_absolute()


def _folds_case(root: str | Path) -> bool:
    """Whether paths under *root* compare without case: a Windows host, or a
    Windows runtime root (a drive or a share) wherever the run is added."""
    path = str(root).replace("\\", "/")
    return sys.platform == "win32" or bool(re.match(r"[A-Za-z]:(?:/|$)", path)) or path.startswith("//")


async def _convert_errors(
    session: Any,
    repo_id: str,
    prepared: PreparedEvidence,
    index_commit: str | None,
    workload: str,
    environment: str,
    history: CommitChain | None = None,
    indexed: Callable[[str], Sequence[str] | None] | None = None,
) -> tuple[str, str]:
    """*prepared*'s error run joined to the index as v1 ``error_event`` text
    under its runtime root, each sample checked at its own commit
    (:func:`_error_commit_code`), and the run's environment (the file's one, else
    *environment*). With no checkout (a host), each sample is checked through
    *history*, or refused when there is none, and source is read only
    through *indexed*, a host's reader (:func:`_indexed_reader`)."""
    from .error_convert import convert_errors

    root = prepared.checkout_root
    if prepared.errors is None:  # store_evidence calls this only for an error run
        raise _bad_option("--checkout-root", _NEEDS_CHECKOUT)
    edits = _index_edits(root, index_commit, history)
    try:
        conversion = await convert_errors(
            session,
            repo_id,
            prepared.errors,
            runtime_root=prepared.runtime_root or str(root or _NO_CHECKOUT_ROOT),
            checkout_root=root,
            code_for=functools.cache(
                functools.partial(
                    _error_commit_code,
                    root,
                    index_commit,
                    edits,
                    history=history,
                    indexed=indexed,
                )
            ),
            workload=workload,
            environment=environment,
        )
    except EvidenceFormatError as exc:
        raise EvidenceRefusedError("invalid_evidence", str(exc), exc.hint) from None
    document = conversion.document
    if prepared.runtime_root is not None:
        # Recorded with the run, as a profile's is.
        document = {**document, "runtime_root": prepared.runtime_root}
    return json.dumps(document, sort_keys=True), conversion.environment or environment


def _error_commit_code(
    root: Path | None,
    index_commit: str | None,
    edits: frozenset[str] | None,
    commit: str,
    history: CommitChain | None = None,
    indexed: Callable[[str], Sequence[str] | None] | None = None,
) -> Any:
    """How the code an error sample ran at *commit* compares with the indexed
    code (:func:`_one_sample`, the rule ingest re-applies), with a reader of
    that commit's lines (a file git does not hold there, a build's map, from
    disk), or *indexed*, a host's reader of the indexed code
    (:func:`_indexed_reader`), in place of the checkout when no file differs;
    no reader with neither."""
    from repowise.core.analysis.health.coverage import live_head_commit

    from .error_convert import CommitCode

    sample = _one_sample(root, commit, index_commit, edits, history)
    if sample.refused is not None:
        return CommitCode(sample)
    if indexed is not None:
        return CommitCode(sample, indexed if not sample.changed else _read_nothing)
    if root is None:
        return CommitCode(sample)
    from_disk: set[str] = set()
    return CommitCode(
        sample,
        _commit_reader(root, commit, from_disk),
        from_disk,
        at_head=live_head_commit(root, None) == commit,
    )


def _working_tree_files(
    root: Path,
    symbols: Mapping[str, Sequence[Any]],
    code: _CodeState,
) -> dict[str, Any]:
    """Each indexed file in *symbols* that *code* says differs from the indexed
    code, parsed as the profiled code had it, with the functions whose source
    still reads as at *code*'s ``base``.

    A function is unchanged when its lines read the same in the profiled code
    as at the base, character for character, wherever they moved; an id the
    file declares twice never counts. A file that cannot be read at either
    revision, or parsed, is left out: its frames stay skipped whole.
    """
    from repowise.core.frame_resolver import dirty_path_checker
    from repowise.core.ingestion.change_detector import ChangeDetector

    if not code.changed:
        return {}
    is_dirty = dirty_path_checker(str(root), code.changed)
    detector = ChangeDetector(root)
    out: dict[str, Any] = {}
    # Ceiling: two reads and two parses per changed file the profile ran in,
    # which is what an edit touches; a tree with thousands pays for each.
    for path in sorted(p for p in symbols if is_dirty(p)):
        on_disk = _on_disk_file(detector, root, path, symbols[path], code)
        if on_disk is not None:
            out[path] = on_disk
    return out


def _on_disk_file(
    detector: Any, root: Path, path: str, indexed_symbols: Sequence[Any], code: _CodeState
) -> Any:
    """*path* parsed as the profiled code had it (``frame_resolver.WorkingTreeFile``), or None."""
    from repowise.core.analysis.git_cli import run_git
    from repowise.core.frame_resolver import WorkingTreeFile
    from repowise.core.workspace.repo_index import IndexedSymbol

    try:
        disk = _read_at(root, path, code.ran_at)
        head = run_git(["show", f"{code.base}:./{path}"], root, text=False)
        disk_parse = detector.parse_bytes(disk, path) if disk is not None else None
        head_parse = detector.parse_bytes(head.stdout, path) if head.returncode == 0 else None
    except Exception:  # Any read or parser failure leaves the file skipped whole, never the add failed.
        _log.debug("evidence add: no parse of %s as profiled", path, exc_info=True)
        return None
    if disk is None or disk_parse is None or head_parse is None:
        return None
    same = _same_bodies(path, disk_parse.symbols, disk, head_parse.symbols, head.stdout)
    indexed = {s.symbol_id: s for s in indexed_symbols}
    return WorkingTreeFile(
        symbols=[
            IndexedSymbol(
                symbol_id=s.id, name=s.name, qualified_name=s.qualified_name, kind=s.kind,
                signature="", file_path=path, start_line=s.start_line, end_line=s.end_line,
                visibility="",
            )
            for s in disk_parse.symbols
        ],
        unchanged={sid: indexed[sid] for sid in same if sid in indexed},
    )


def _same_bodies(
    path: str, ran: Sequence[Any], ran_raw: bytes, base: Sequence[Any], base_raw: bytes
) -> set[str]:
    """Ids whose function reads the same in *ran_raw* as in *base_raw*: the
    same lines character for character, or the same normalized body
    (``analysis.symbol_body``: comments and layout aside, the digest that
    reads a stored row as ``body_unchanged``). An id either side declares
    twice names no one body and never counts."""
    ran_text, base_text = _source_by_id(ran, ran_raw), _source_by_id(base, base_raw)
    candidates = ran_text.keys() & base_text.keys()
    same = {sid for sid in candidates if ran_text[sid] == base_text[sid]}
    if same == candidates:
        return same
    ran_digest = _digest_by_id(path, ran, ran_raw)
    base_digest = _digest_by_id(path, base, base_raw)
    return same | {
        sid for sid in candidates - same
        if ran_digest.get(sid) is not None and ran_digest.get(sid) == base_digest.get(sid)
    }


def _digest_by_id(path: str, symbols: Sequence[Any], raw: bytes) -> dict[str, str]:
    """Each symbol's normalized body digest by id; empty when *raw* does not parse."""
    from repowise.core.analysis.change_health.analyzer import language_of
    from repowise.core.analysis.symbol_body import (
        body_digest,
        body_parts,
        file_body_rows,
        rows_between,
    )

    language = language_of(path)
    rows = file_body_rows(language, raw, path) if language else []
    starts = [row[0] for row in rows]
    out: dict[str, str] = {}
    for s in symbols:
        span = rows_between(rows, starts, s.start_line, s.end_line)
        if span:
            out[s.id] = body_digest(body_parts(span, raw, s.name))
    return out


def _source_by_id(symbols: Sequence[Any], raw: bytes) -> dict[str, bytes]:
    """Each symbol's lines by id; an id declared twice is left out (it names no one body)."""
    lines = raw.splitlines()
    out: dict[str, bytes] = {}
    twice: set[str] = set()
    for s in symbols:
        if s.id in out:
            twice.add(s.id)
        out[s.id] = b"\n".join(lines[s.start_line - 1 : s.end_line])
    return {sid: text for sid, text in out.items() if sid not in twice}


def _template_files(doc: Any, conversion: Any) -> dict[str, Any]:
    """The templates a converted profile's frames joined (``frame_resolver._template``),
    as files with no symbols, so their line rows join. A template is not indexed;
    only the resolver's read of the checkout vouches for one, so a hand-written
    document's template entry stays ``unknown_file``."""
    from .format_v1 import TEMPLATE_FUNCTION
    from .ingest import TEMPLATE_FILE

    if conversion is None:
        return {}
    return {e["path"]: TEMPLATE_FILE for e in doc.entries if e.get("function") == TEMPLATE_FUNCTION}


@dataclass(frozen=True)
class _CodeState:
    """How the profiled code compares with the indexed code, file by file.

    *changed* holds the repo-relative files whose text differs between them
    (None when unknown: nothing is checked); *base* is the revision the
    indexed text is read at, *ran_at* the one the profiled text is read at
    (None: the files on disk). *reason* counts the frames a change keeps out
    (None: ``dirty`` and ``edited``, a profile of uncommitted edits).
    *checked* is None when the run measured the indexed commit, True when
    another commit's files were compared with it, False when they could not be.
    """

    changed: frozenset[str] | None
    base: str = "HEAD"
    ran_at: str | None = None
    reason: str | None = None
    checked: bool | None = None


def _code_state(
    root: Path | None,
    commit: str | None,
    index_commit: str | None,
    dirty: bool | None,
    history: CommitChain | None = None,
) -> tuple[_CodeState, bool | None]:
    """What the run's code is checked against, and *dirty* filled in.

    At the indexed commit, files that differ from HEAD are the uncommitted
    edits, known when the commit is the checkout's HEAD and git can say (a
    profile of those edits, :func:`_working_tree_files`). At another commit,
    every file whose text differs between the indexed commit and the code
    profiled (that commit's files, or the files on disk when it is HEAD) is
    checked function by function, so a frame joins only a function whose
    source reads the same at both. A commit git cannot read here, or a run
    with no commit against an index that has one, leaves the frames
    unchecked as before (``checked`` False); an index with no commit has
    nothing to check against. *history* answers in place of git which files
    differ (:func:`_other_commit`).
    """
    if root is None and history is None:
        unchecked = index_commit is not None and commit != index_commit
        return _CodeState(None, checked=False if unchecked else None), dirty
    # A host's index (*history*) has no checkout: its commit is never HEAD here.
    at_head, uncommitted = _head_state(root, commit) if root is not None else (False, None)
    if dirty is None and uncommitted is not None:
        dirty = bool(uncommitted)
    if index_commit is None or commit == index_commit:
        # An index with no commit (no git) has nothing to check against. At the
        # indexed commit behind HEAD, its lines are read from git, not disk.
        behind = index_commit is not None and not at_head
        return _CodeState(uncommitted, ran_at=commit if behind else None), dirty
    return _other_commit(root, commit, index_commit, at_head, uncommitted, dirty, history), dirty


def _head_state(root: Path, commit: str | None) -> tuple[bool, frozenset[str] | None]:
    """Whether *commit* is the checkout's HEAD, and its uncommitted files when it is."""
    from repowise.core.analysis.health.coverage import live_head_commit

    from .ingest import uncommitted_paths

    at_head = commit is not None and live_head_commit(root, None) == commit
    return at_head, uncommitted_paths(root) if at_head else None


def _other_commit(
    root: Path | None,
    commit: str | None,
    index_commit: str,
    at_head: bool,
    uncommitted: frozenset[str] | None,
    dirty: bool | None,
    history: CommitChain | None = None,
) -> _CodeState:
    """The check of a run at *commit* (HEAD when *at_head*) against an index
    at another commit; unchecked when the run has no commit or git (or the
    host's *history*, which has no files on disk) cannot compare the two."""
    # A clean profile at HEAD ran HEAD's committed code, whatever the disk holds now.
    ran_at = None if at_head and dirty is not False and history is None else commit
    if commit is None:
        changed = None
    elif history is not None:
        changed = history.paths_between(index_commit, commit)
    else:
        changed = _paths_between(root, index_commit, ran_at) if root is not None else None
    if changed is None:
        return _CodeState(uncommitted, checked=False)
    return _CodeState(
        changed, base=index_commit, ran_at=ran_at, reason="changed_since_profile", checked=True
    )


def _paths_between(root: Path, base: str, ran_at: str | None) -> frozenset[str] | None:
    """Repo-relative files whose text differs between *base* and *ran_at* (the
    files on disk when None), or None when git cannot say (a commit this
    checkout does not hold)."""
    from repowise.core.analysis.git_cli import run_git

    target = [] if ran_at is None else [ran_at]
    try:
        proc = run_git(
            ["diff", "--name-only", "-z", "--relative", "--no-renames", base, *target, "--"],
            root,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return frozenset(p for p in proc.stdout.split("\0") if p)


#: What a Python file that sets up Jinja holds (:mod:`repowise.core.jinja_setup`).
_JINJA_SETUP_GREP = (
    r"jinja2|Jinja2Templates|jinja_options|jinja_env|trim_blocks|lstrip_blocks|\b(Flask|Quart)\("
)


def _jinja_setup_files(root: Path, rev: str | None) -> list[str] | None:
    """The Python files at *rev* (on disk when None) that may set up Jinja;
    None when git cannot list them."""
    from repowise.core.analysis.git_cli import run_git

    where = [rev] if rev is not None else ["--untracked"]
    try:
        proc = run_git(
            ["grep", "-l", "-z", "-I", "-E", "-e", _JINJA_SETUP_GREP, *where, "--", "*.py"], root
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if proc.returncode not in (0, 1):  # 1: no file matched
        return None
    prefix = f"{rev}:" if rev is not None else ""
    return [name.removeprefix(prefix) for name in proc.stdout.split("\0") if name]


async def _jinja_setup(
    session: Any,
    repo_id: str,
    frames: Sequence[Any],
    root: Path,
    code: _CodeState,
    reader: Any,
) -> Any:
    """The repo's Jinja whitespace settings, read from its Python as *code*
    ran it, for a run that rendered Jinja; None otherwise: a template frame
    then maps under all four. None too when git cannot list the files, or
    when a file read from disk differs from the commit (or git cannot say):
    the run may have had either text. Vendored and generated files are not
    the app's settings."""
    if not any("jinja2/" in frame.path.replace("\\", "/") for frame in frames):
        return None
    from repowise.core.jinja_setup import read_jinja_setup

    from .ingest import load_origins

    paths = _jinja_setup_files(root, code.ran_at)
    if paths is None or (
        code.ran_at is None and (code.changed is None or not code.changed.isdisjoint(paths))
    ):
        return None
    origins = await load_origins(session, repo_id, paths)
    sources = {
        path: "\n".join(lines)
        for path in paths
        if origins[path] not in ("vendored", "generated") and (lines := reader(path)) is not None
    }
    return read_jinja_setup(sources, origins)


def _read_at(root: Path, path: str, rev: str | None) -> bytes | None:
    """*path*'s bytes at *rev*, or on disk when *rev* is None; None when unreadable."""
    from repowise.core.analysis.git_cli import run_git

    if rev is None:
        try:
            return (root / path).read_bytes()
        except OSError:
            return None
    proc = run_git(["show", f"{rev}:./{path}"], root, text=False)
    return proc.stdout if proc.returncode == 0 else None


def _commit_reader(root: Path, rev: str, from_disk: set[str]) -> Any:
    """A ``read_lines`` that reads a repo-relative file as it was at *rev*.

    A file git does not hold at *rev* (an untracked bundle or source map) is
    read from disk and, when it is there, added to *from_disk*; a tracked file that differs at
    the indexed commit is skipped before its lines matter. Ceiling: one ``git show`` per file read,
    cached; a profile spread over thousands of files pays for each.
    """
    from repowise.core.analysis.security.masking import source_lines
    from repowise.core.frame_resolver import checkout_reader

    on_disk = checkout_reader(root)
    cache: dict[str, list[str] | None] = {}

    def read_lines(rel: str) -> list[str] | None:
        if rel not in cache:
            try:
                raw = _read_at(root, rel, rev)
            except (OSError, ValueError, subprocess.SubprocessError):
                raw = None
            text = raw.decode("utf-8", errors="replace") if raw is not None else None
            cache[rel] = source_lines(text) if text is not None else on_disk(rel)
            if text is None and cache[rel] is not None:
                from_disk.add(rel)  # A file on neither side was not read at all.
        return cache[rel]

    return read_lines


def _repo_relative(rel: str) -> str | None:
    """*rel* as a ``/``-separated path under the repository root, or None for
    one that is empty, absolute, names a drive, holds a NUL or climbs out."""
    if not rel or "\0" in rel:
        return None
    raw = rel.replace("\\", "/")
    path = posixpath.normpath(raw)
    # Both spellings are checked: ``a/../C:/x`` normalises to a drive.
    if any(p.startswith("/") or re.match(r"[A-Za-z]:", p) for p in (raw, path)):
        return None
    return None if path in (".", "..") or path.startswith("../") else path


def _indexed_reader(
    read_text: Callable[[str], str | None], same: bool
) -> Callable[[str], Sequence[str] | None]:
    """A ``read_lines`` over a host's reader of the indexed code's text.

    Each path is put under the repository root before *read_text* sees it
    (:func:`_repo_relative`); one that is not reads as no file and is never
    asked for. Text is split as the checkout's is (``source_lines``).

    Nothing is read unless the code that ran reads the same as the indexed
    code (*same*): a file changed or deleted since, read as indexed or as
    missing, would still decide where frames in unchanged files land (a
    name's definitions, the namespaces a run vouches for, which of two
    copies a source map names). Ceiling: a run at another commit with any
    file changed places no frame that needs source; a reader of each commit's
    text would lift it. Answers are cached, a profile asks for one file once
    per frame.
    """
    from repowise.core.analysis.security.masking import source_lines

    cache: dict[str, Sequence[str] | None] = {}

    def read(rel: str) -> Sequence[str] | None:
        path = _repo_relative(rel)
        if path is None or not same:
            return None
        if path not in cache:
            text = read_text(path)
            cache[path] = source_lines(text) if text is not None else None
        return cache[path]

    return read


def _read_nothing(rel: str) -> None:
    """A ``read_lines`` with no file: frames that need source do not join."""
    return None


def _profile_indexed_reader(
    read_text: Callable[[str], str | None] | None,
    prepared: PreparedEvidence,
    index_commit: str | None,
    code: _CodeState,
    dirty: bool | None,
) -> Callable[[str], Sequence[str] | None] | None:
    """A profile's reader over the host's *read_text* (None without one).

    It reads only when the run's code reads the same as the indexed code
    (:func:`_indexed_reader`): the run is at the indexed commit, or at a
    commit compared with it that no file differs from. Never for a run with
    uncommitted edits, an index with no commit, or a run whose commit is
    unknown or was not compared. A run that does not say it was dirty is
    read as clean, as the index is, unless a checkout is there and git could
    not say what it changed."""
    if read_text is None:
        return None
    root = prepared.checkout_root
    same = (
        not dirty
        and index_commit is not None
        and not code.changed
        and (code.changed is not None or root is None or not root.is_dir())
        and (prepared.commit == index_commit or code.checked is True)
    )
    return _indexed_reader(read_text, same)


def _maps_from_disk(code: _CodeState, from_disk: set[str], remapped: bool) -> _CodeState:
    """*code*, unchecked when a source map placed frames from a file git does
    not hold at the profiled commit (a bundle rebuilt since may place them
    elsewhere): its rows join as before but read as unchecked, never as the
    indexed body."""
    if code.checked and remapped and from_disk:
        return replace(code, checked=False)
    return code


def _summary(
    doc: Any,
    provenance: RunProvenance,
    joined: Any,
    partial: bool,
    index_commit: str | None,
    head_sha: str | None,
) -> dict[str, Any]:
    """What the run held and how it mapped, stored or not."""
    from collections import Counter

    from .status import low_signal

    commit = provenance.commit_sha
    return {
        "kind": doc.kind,
        "workload": provenance.workload_name,
        # Only when said, so a run without one reads as before.
        **({"command": provenance.workload_command} if provenance.workload_command else {}),
        "class": provenance.workload_class,
        "commit_sha": commit,
        "environment": provenance.environment,
        "index_commit": index_commit,
        "stale": head_sha is not None and commit is not None and commit != head_sha,
        "dirty": provenance.dirty,
        "entries": len(doc.entries),
        "matched": joined.matched,
        "skipped": dict(sorted((Counter(doc.skipped) + joined.skipped).items())),
        "unlinked": dict(sorted(joined.unlinked.items())),
        "mapping_partial": partial,
        "unmatched_sample": joined.unmatched_sample,
        "tests_failed": provenance.tests_failed,
        "low_signal": low_signal(doc),
    }


__all__ = [
    "EvidenceRefusedError",
    "PreparedEvidence",
    "StoredEvidence",
    "check_file_size",
    "check_options",
    "detect_environment",
    "evidence_caps",
    "evidence_paths",
    "evidence_report_dir",
    "ingest_batch",
    "ingest_evidence",
    "input_format",
    "prepare_evidence",
    "prepare_evidence_files",
    "store_evidence",
]
