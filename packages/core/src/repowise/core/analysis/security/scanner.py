"""Source scan orchestration: ``scan_source`` and ``scan_source_map``."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from repowise.core.analysis.secret_allowlist import secret_path_allowlist
from repowise.core.code_origin import code_origin
from repowise.core.one_file import only_this_file
from repowise.core.rust_test_code import in_test_lines, rust_test_line_ranges

from .calls import _call_findings, _is_native_declaration, _tls_verify_off_lines
from .credentials import (
    _PEM_BODY_LINE,
    _PEM_HEADER_LINE,
    _assignment_name,
    _is_empty_public_env_assignment,
    _is_secret_value,
    _public_env_value,
    _redaction,
    _snippet,
    _value_span,
)
from .dismissals import read_dismissals, today_utc, undismissed_findings
from .masking import mask_comments_and_strings, mask_dialect, source_lines
from .paths import (
    _PROSE_EXTENSIONS,
    PUBLIC_CLIENT_CONTEXT_LINES,
    _holds_no_written_code,
    _is_compiled_source,
    _is_demo_key_line,
    _is_low_for_path,
    _is_low_severity_path,
    _is_med_for_path,
    _source_language,
    is_public_client_key,
)
from .patterns import (
    _ANY_PATTERN,
    _CALL_KINDS,
    _JS_ONLY_KINDS,
    _KEYWORD_KINDS,
    _MASKED_KINDS,
    _PATTERNS,
    _SECRET_SPECIFICITY,
    _SPANNING_PATTERNS,
    _SYMBOL_KEYWORDS,
    SECRET_KINDS,
    SINK_SEVERITIES,
    matches_any_pattern,
)
from .refinements import (
    _interpolates_sql_value,
    _is_html_type_annotation,
    _lower_committed_keystore_passwords,
    _match_keyword_secret,
    _match_starting_in,
    _match_untagged_template,
    _weak_hash_is_an_id,
)
from .sinks import find_sinks, sink_spec
from .suppression import IGNORE_TOKEN, _allowlisted_lines, repo_ignored_kinds, span_silenced
from .value_names import secret_severity


def _around(lines: list[str], lineno: int) -> str:
    """The lines either side of *lineno* that a public client key is judged by."""
    reach = PUBLIC_CLIENT_CONTEXT_LINES
    return "\n".join(lines[max(0, lineno - 1 - reach) : lineno + reach])


def _is_duplicate_secret(
    rank: int,
    value: str,
    secret_hits: list[tuple[dict[str, Any], str, int]],
) -> bool:
    if rank == -1:
        return any(r > rank and o == value for _, o, r in secret_hits)
    return any(r > rank and (o in value or value in o) for _, o, r in secret_hits)


def _deduplicate_line_secrets(
    findings: list[dict[str, Any]],
    secret_hits: list[tuple[dict[str, Any], str, int]],
) -> None:
    # One secret, one finding: the highest-ranked kind that saw it names it.
    # Either value can hold the other: a keyword's runs to the closing quote.
    for finding, value, rank in secret_hits:
        if _is_duplicate_secret(rank, value, secret_hits):
            findings.remove(finding)


def _match_fstring_sql(
    pattern: re.Pattern[str],
    line: str,
    masked: str,
    lines: list[str],
    lineno: int,
) -> re.Match[str] | None:
    """Return the first *pattern* match starting in code whose f-string interpolates SQL."""
    pos = 0
    while (match := pattern.search(line, pos)) is not None:
        if (
            match.start() < len(masked)
            and masked[match.start()] == line[match.start()]
            and _interpolates_sql_value(line, match.start(), lines, lineno)
        ):
            return match
        pos = match.start() + 1
    return None


def _sink_findings(file_path: str, source: str, lines: list[str]) -> list[dict]:
    """The risky calls the language's syntax tree shows (:mod:`.sinks`)."""
    spec = sink_spec(file_path)
    return [
        {
            "kind": kind,
            "severity": SINK_SEVERITIES[kind],
            "snippet": _snippet(lines[line - 1]),
            "line": line,
            "end_line": end_line,
        }
        for kind, line, end_line in (find_sinks(spec, source) if spec else ())
    ]


def scan_source(
    file_path: str,
    source: str,
    symbols: Iterable[Any] = (),
    *,
    repo_root: str | None = None,
) -> list[dict]:
    """Scan *source* text and symbol names; return finding dicts.

    *repo_root* lets the origin read the folders around the file (a docs site's
    config, a data folder's contents), as indexing does; without it only the
    path rules apply and nothing is read from disk.
    """
    findings: list[dict] = []
    lines = source_lines(source)
    is_prose = file_path.lower().endswith(_PROSE_EXTENSIONS)
    origin = code_origin(file_path, source, repo_root=repo_root)
    secrets_only = is_prose or _holds_no_written_code(file_path, origin)

    # Masking is the costly step and most files match no pattern at all, so
    # each form is built once, on first use. Prose has no comments or strings
    # to set apart: its text is read as written.
    masks: dict[bool, tuple[str, list[str]]] = {}

    def mask(strings: bool = True) -> tuple[str, list[str]]:
        if strings not in masks:
            text = (
                source
                if is_prose
                else mask_comments_and_strings(
                    source, strings=strings, **mask_dialect(file_path)
                )
            )
            masks[strings] = (text, lines if is_prose else source_lines(text))
        return masks[strings]

    def masked_line(lineno: int, line: str, *, strings: bool = True) -> str:
        masked_lines = mask(strings)[1]
        return masked_lines[lineno - 1] if lineno <= len(masked_lines) else line

    if not secrets_only:
        findings.extend(_call_findings(file_path, source, lambda: mask()[0]))
        findings.extend(_sink_findings(file_path, source, lines))

    # Line-by-line pattern scan. A line's edges and the newline around it read
    # alike to every lookaround in the patterns, so a file the whole-source
    # search rejects has no matching line, and most files are such.
    is_low_sev_file = _is_low_severity_path(file_path, origin)
    is_python = file_path.lower().endswith((".py", ".pyi"))
    is_compiled = _is_compiled_source(file_path)
    # ``concat_sql`` is read from the syntax tree where a language has sink rules.
    not_here = (_JS_ONLY_KINDS if is_python or is_compiled else frozenset()) | (
        {"concat_sql"} if sink_spec(file_path) else frozenset()
    )
    tls_lines: list[set[int] | None] = []
    scan_lines = lines if matches_any_pattern(source) else []
    for lineno, line in enumerate(scan_lines, start=1):
        if not _ANY_PATTERN.search(line):
            continue
        snippet: str | None = None
        secret_hits: list[tuple[dict, str, int]] = []
        for pattern, kind, severity in _PATTERNS:
            if kind in _CALL_KINDS:
                continue
            if secrets_only and kind not in SECRET_KINDS:
                continue
            if kind in not_here:
                continue
            if kind in _MASKED_KINDS:
                match = pattern.search(masked_line(lineno, line))
                if match and kind == "tls_verify_false" and is_python:
                    if not tls_lines:
                        tls_lines.append(_tls_verify_off_lines(source))
                    if tls_lines[0] is not None and lineno not in tls_lines[0]:
                        match = None
            elif kind == "fstring_sql":
                # The ``f`` must open a literal in code, not sit inside another
                # string, and the query must interpolate a value. Scan past any
                # earlier non-SQL f-string on the same line.
                match = _match_fstring_sql(pattern, line, masked_line(lineno, line), lines, lineno)
            elif kind == "weak_hash":
                # Written in code, and not a declared or visible id (refinements).
                match = _match_starting_in(pattern, line, masked_line(lineno, line))
                if match and _weak_hash_is_an_id(line, mask()[1], lineno, match.start()):
                    match = None
                # ``static Error md5(...)`` and ``constexpr Sha1()`` define the hash.
                if match and is_compiled:
                    above = mask()[1][max(0, lineno - 4) : lineno - 1]
                    before = "\n".join([*above, masked_line(lineno, line)[: match.start()]])
                    if _is_native_declaration(before):
                        match = None
            elif kind in _KEYWORD_KINDS:
                # ``password = "..."`` in a comment or docstring is an example.
                match = _match_keyword_secret(pattern, kind, line, masked_line(lineno, line))
            elif kind == "public_env_secret":
                # A comment naming the variable is not code reading it. Comments
                # alone: the name is often quoted (``ENV["NEXT_PUBLIC_KEY"]``).
                uncommented = masked_line(lineno, line, strings=False)
                match = _match_starting_in(pattern, line, uncommented)
                if match and _is_empty_public_env_assignment(line, match.end()):
                    match = None
            elif kind == "template_literal_sql":
                # A tagged template (``sql`...```) binds its values as parameters.
                match = _match_untagged_template(pattern, line)
            else:
                # Vendor key shapes are real wherever they sit, comments included.
                match = pattern.search(line)
                if match and kind == "unsafe_inner_html" and _is_html_type_annotation(line, match):
                    match = None
            if match:
                value_span = _value_span(kind, match, line) if match.groups() else (0, 0)
                value = line[slice(*value_span)] if match.groups() else ""
                if kind in SECRET_KINDS:
                    name = _assignment_name(line[: value_span[0]])
                    if not _is_secret_value(kind, value, name):
                        continue
                    severity = secret_severity(kind, value, name, severity)
                elif kind == "public_env_secret":
                    span = _public_env_value(line, match.end())
                    if span is not None:
                        value = line[slice(*span)]
                        severity = secret_severity(kind, value, match.group(0), severity)
                if snippet is None:
                    snippet = _snippet(line)
                finding = {
                    "kind": kind,
                    "severity": severity,
                    "snippet": snippet,
                    "line": lineno,
                }
                findings.append(finding)
                if kind in SECRET_KINDS:
                    secret_hits.append((finding, value, _SECRET_SPECIFICITY.get(kind, 2)))
                elif kind == "public_env_secret" and value:
                    secret_hits.append((finding, value, -1))
        _deduplicate_line_secrets(findings, secret_hits)

    # Calls that open on one line and set ``shell=True`` on a later one; reported
    # on the opening line, unless the per-line pass already did.
    pem_body_lines: set[int] = set()
    for pattern, kind, severity in _SPANNING_PATTERNS:
        if secrets_only and kind not in SECRET_KINDS:
            continue
        if kind in _MASKED_KINDS:
            # The masked pattern opens with this literal, which masking keeps
            # verbatim, so a source without it cannot match.
            if "subprocess." not in source:
                continue
            text = mask()[0]
        else:
            text = source
        for match in pattern.finditer(text):
            if kind in SECRET_KINDS:
                val = match.group(1) if match.groups() else ""
                if not _is_secret_value(kind, val):
                    continue
            start_line = source.count("\n", 0, match.start()) + 1
            end_line = source.count("\n", 0, match.end()) + 1
            if kind == "private_key_pem":
                end = source.find("-----END", match.end())
                end_line = source.count("\n", 0, end if end != -1 else match.end()) + 1
                pem_body_lines.update(range(start_line + 1, end_line + (end == -1)))
            if any(f["kind"] == kind and f["line"] == start_line for f in findings):
                continue
            line_start = source.rfind("\n", 0, match.start()) + 1
            line_end = source.find("\n", match.start())
            if line_end == -1:
                line_end = len(source)
            findings.append(
                {
                    "kind": kind,
                    "severity": "low"
                    if kind == "private_key_pem"
                    and _is_demo_key_line(source[line_start:line_end])
                    else severity,
                    "snippet": _snippet(source[line_start:line_end]),
                    "line": start_line,
                    # The last line the match spans, so a diff-scoped reader
                    # counts an edit anywhere inside the call or key.
                    "end_line": end_line,
                }
            )

    # The base64 lines after a header that ends its line are body whether or not
    # the key validated: an indented YAML block or a key with no END line never
    # matches the pattern above, and its body lines would otherwise reach another
    # kind's snippet. The run stops at the first line that is not base64, so a
    # header constant in code that assembles PEM text marks nothing after it.
    in_body = False
    for lineno, line in enumerate(lines, start=1):
        if in_body and _PEM_BODY_LINE.search(line):
            pem_body_lines.add(lineno)
        else:
            in_body = bool(_PEM_HEADER_LINE.search(line))

    # A key body line matches nothing of its own, so a hit there is stray and its
    # snippet would carry key material: mask the whole line.
    for finding in findings:
        if finding["line"] in pem_body_lines:
            finding["snippet"] = _redaction(lines[finding["line"] - 1].strip())

    # Rust keeps tests beside the code: a finding there is rated as in a test file.
    is_rust = bool(findings) and _source_language(file_path) == "rust"
    test_lines = rust_test_line_ranges(source) if is_rust else []
    for finding in findings:
        in_test = in_test_lines(finding["line"], test_lines)
        line_origin = "test" if in_test else origin
        if _is_low_for_path(
            finding["kind"], in_test or is_low_sev_file, line_origin, file_path
        ) or (
            finding["kind"] == "google_api_key"
            and is_public_client_key(file_path, _around(lines, finding["line"]))
        ):
            finding["severity"] = "low"
        elif finding["severity"] == "high" and _is_med_for_path(finding["kind"], line_origin):
            finding["severity"] = "med"
    _lower_committed_keystore_passwords(
        findings, file_path, lines, lambda: mask()[1], repo_root
    )

    # Symbol-name scan (informational / low). Machine output and declarations
    # hold no written code, so their names are not ours to flag.
    for sym in () if secrets_only else symbols:
        name = getattr(sym, "name", "") or getattr(sym, "qualified_name", "") or ""
        if name and _SYMBOL_KEYWORDS.search(name):
            findings.append(
                {
                    "kind": "security_sensitive_symbol",
                    "severity": "low",
                    "snippet": name,
                    "line": getattr(sym, "start_line", 0) or 0,
                }
            )

    allowed = _allowlisted_lines(file_path, source)
    return [f for f in findings if f["kind"] not in SECRET_KINDS or f["line"] not in allowed]


def _repo_root(file_info: Any) -> str | None:
    """The directory *file_info*'s repo-relative path is taken from, or ``None``."""
    rel = PurePosixPath(file_info.path)
    absolute = Path(getattr(file_info, "abs_path", "") or "")
    if not (rel.parts and absolute.is_absolute()):
        return None
    if absolute.parts[-len(rel.parts) :] != rel.parts:
        return None
    return str(absolute.parents[len(rel.parts) - 1])


def _unsilenced(path: str, findings: list[dict], lines: list[str], dismissals: list) -> list[dict]:
    """*findings* no marker on their span and no active dismissal silences."""
    findings = [
        f
        for f in findings
        if not (
            0 < f["line"] <= len(lines)
            and span_silenced(lines, f["line"], f.get("end_line", f["line"]), f["kind"])
        )
    ]
    return undismissed_findings(path, findings, lines, dismissals, today_utc())


def scan_source_map(
    parsed_files: Iterable[Any],
    source_map: Mapping[str, bytes | str],
) -> tuple[dict[str, list[dict]], list[str]]:
    """Return ``(findings_by_file, scanned_paths)`` for ``replace_findings``.

    A path missing from *source_map* still gets the symbol-name scan. Secret
    findings drop in a path the repository's own secret-scanner config
    allowlists; the root it is read from is the one the parsed files sit under.
    A kind ``security.ignore_kinds`` turns off drops too, and so does a finding
    a ``repowise-security-ignore`` marker or an active entry of
    ``.repowise/security-dismissals.yaml`` silences.

    A file the scan fails on is in neither: it was not checked, so what is
    stored for it stays.
    """
    findings_by_file: dict[str, list[dict]] = {}
    scanned_paths: list[str] = []
    allowlisted: Callable[[str], bool] | None = None
    ignored: frozenset[str] = frozenset()
    dismissals: list = []
    root: str | None = None
    for pf in parsed_files:
        path = pf.file_info.path
        if allowlisted is None:
            root = _repo_root(pf.file_info)
            allowlisted = secret_path_allowlist(root)
            ignored = repo_ignored_kinds(root)
            # Ceiling: applied when a file is scanned. A new entry reaches a
            # file's stored findings on its next scan (an edit, a full index or
            # a scanner bump); a dismissals digest in state.json could trigger
            # a full rescan the way SECURITY_SCANNER_VERSION does.
            dismissals = read_dismissals(root)
        raw = source_map.get(path, b"")
        if isinstance(raw, (bytes, bytearray)):
            source_text = raw.decode("utf-8", errors="replace")
        else:
            source_text = raw or ""
        findings: list[dict] = []
        with only_this_file("security scan", path):
            findings = scan_source(path, source_text, pf.symbols, repo_root=root)
            scanned_paths.append(path)
        if findings and allowlisted(path):
            findings = [f for f in findings if f["kind"] not in SECRET_KINDS]
        if findings and ignored:
            findings = [f for f in findings if f["kind"] not in ignored]
        if findings and (dismissals or IGNORE_TOKEN in source_text):
            # The gate keeps a silenced finding to report it as suppressed; the
            # stored scan is what the dashboard and agents read, so it drops it.
            findings = _unsilenced(path, findings, source_lines(source_text), dismissals)
        if findings:
            findings_by_file[path] = findings
    return findings_by_file, scanned_paths
