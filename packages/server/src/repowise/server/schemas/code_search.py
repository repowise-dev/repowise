"""Wire shapes for ``GET /api/code-search``: literal, regex and file-name
search over the checked-out source of every indexed repository."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class CodeSearchLineMatch(BaseModel):
    """One matching line. ``ranges`` are ``[start, end)`` offsets in Unicode
    code points into ``text`` the UI highlights; empty when only the path
    matched."""

    line: int
    text: str
    ranges: list[tuple[int, int]] = Field(default_factory=list)


class CodeSearchFileHit(BaseModel):
    repo_id: str
    repo_name: str
    file_path: str
    # Whether the file page can open it: that page serves indexed files only.
    indexed: bool
    # Offsets into ``file_path`` for a file-name hit.
    path_ranges: list[tuple[int, int]] = Field(default_factory=list)
    matches: list[CodeSearchLineMatch] = Field(default_factory=list)
    # Every matching line in the file (0 for a file-name hit); ``matches``
    # carries at most ``max_lines_per_file`` of them.
    match_count: int = 0
    # True when the file held more matching lines than ``matches`` carries.
    more_matches: bool = False


class CodeSearchRepoStatus(BaseModel):
    repo_id: str
    repo_name: str
    files: int
    matches: int
    truncated: bool
    error: str | None = None
    # A caveat on an answer that did not fail (e.g. the regex ran as POSIX
    # extended because this git lacks PCRE).
    notice: str | None = None


class CodeSearchResponse(BaseModel):
    query: str
    mode: Literal["content", "path"]
    results: list[CodeSearchFileHit]
    repos: list[CodeSearchRepoStatus]
    total_files: int
    total_matches: int
    # True when any cap (results, per-file lines, time) cut the answer short.
    truncated: bool
    elapsed_ms: int
