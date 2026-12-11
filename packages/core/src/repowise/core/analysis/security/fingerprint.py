"""The line-independent key of a security finding, shared by every surface that stores one.

The gate, its baseline, the history scan, the stored working-tree scan and the
dismissals file all key a finding the same way, so a finding dismissed or
accepted in one place is recognised in every other.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from typing import Any

from .patterns import SECRET_KINDS

#: Secret kinds matched by the value's own vendor format rather than a variable
#: name; see :func:`fingerprint_of`. A remote URL password can be as weak as
#: any other, so it stays out.
KEY_SHAPE_KINDS = SECRET_KINDS - {
    "hardcoded_password",
    "hardcoded_secret",
    "git_url_credentials",
}

_FINGERPRINT_NAMESPACE = "repowise.security.fingerprint.v1"
_FIELD_SEP = "\x1f"


def fingerprint_of(file_path: str, kind: str, snippet: str, material: str = "") -> str:
    """The line-independent key a baseline holds, over the *masked* snippet.

    *material* is the matched text itself, passed only for the vendor key
    shapes (:data:`KEY_SHAPE_KINDS`): those mask to the vendor's fixed prefix
    (``AKIA****``), so without it a different key on an identical line would
    inherit an accepted key's fingerprint. They are high-entropy by format, so a
    one-way hash of them cannot be walked back. The keyword kinds keep the
    masked-only key, because a short password could be guessed from its hash.
    Custom kinds do too: a repository's own pattern can be as weak as a password.

    Consequence accepted: two identical matched lines in one file share a
    fingerprint, and so do two keyword or custom secrets whose visible prefix and
    line agree.
    """
    parts = (_FINGERPRINT_NAMESPACE, file_path, kind, snippet, material)
    return hashlib.sha256(_FIELD_SEP.join(parts).encode("utf-8")).hexdigest()[:32]


def row_fingerprint(path: str, finding: Mapping[str, Any], lines: Sequence[str]) -> str:
    """:func:`fingerprint_of` for one ``scan_source`` finding in the file whose *lines* are given.

    *finding* carries ``kind``, ``snippet``, ``line`` and optionally
    ``end_line``; a vendor key shape adds the text of its span as material.
    """
    kind = str(finding["kind"])
    material = ""
    if kind in KEY_SHAPE_KINDS:
        start = int(finding["line"])
        end = int(finding.get("end_line") or start)
        material = "\n".join(lines[start - 1 : end])
    return fingerprint_of(path, kind, str(finding.get("snippet") or ""), material)
