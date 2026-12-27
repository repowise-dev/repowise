"""Security findings a repository dismissed, and the one matcher every surface applies.

``.repowise/security-dismissals.yaml`` is committed with the code: each entry
says what was dismissed (one finding's fingerprint, or a set of kinds under a
path glob), why (one of :data:`REASONS` and a note), who and when, and until
when. Git history and the pull-request diff are its audit trail.

:func:`apply_dismissals` is the matcher. The CI gate, the stored working-tree
scan and any other store of dismissals (a hosted table maps its rows to
:class:`Dismissal`) call it, so every surface agrees on what is dismissed. A
dismissed finding is never dropped silently: it moves to the suppressed list
with its reason, author and expiry. Expiry is read when the matcher runs, so an
entry stops silencing the day after it expires.

Rules a dismissal must follow (:meth:`Dismissal.problems`, :meth:`Dismissal.blocks`):

* ``accepted_risk`` needs an expiry at most :data:`MAX_ACCEPTED_RISK_DAYS` after it was made.
* A provider's own key format (AWS, GitHub, Stripe...) keeps its severity in
  every origin, so it can only be a ``false_positive`` or ``revoked``, one
  finding at a time.
* A high finding needs a note.
* ``revoked`` is for a secret rotated at its provider.
* An entry written by ``repowise security dismiss`` under a coding agent
  (``proposed_by``) is a proposal: listed, never applied, until a person
  confirms it. That is defence in depth only. Who typed a line in a text file
  cannot be known here, so the control is the review of the file's diff
  (CODEOWNERS on it for a second reviewer).

The file is generated: reading it back and writing it again gives the same
bytes, so a dismissal is a one-entry diff. Comments are not kept.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from repowise.core.config_text import load_yaml

from .fingerprint import row_fingerprint
from .paths import is_provider_key
from .patterns import SECRET_KINDS

__all__ = [
    "BY_DISMISSAL",
    "DISMISSALS_FILENAME",
    "MAX_ACCEPTED_RISK_DAYS",
    "MAX_NOTE_LENGTH",
    "REASONS",
    "Applied",
    "Dismissal",
    "DismissalsError",
    "apply_dismissals",
    "dismissals_path",
    "justification",
    "load_dismissals",
    "read_dismissals",
    "render_dismissals",
    "today_utc",
    "undismissed_findings",
    "write_dismissals",
]

DISMISSALS_FILENAME = "security-dismissals.yaml"
#: Bumped only for a change an older reader could misread; a newer file stops the gate.
DISMISSALS_VERSION = 1

#: ``false_positive``: not a real issue. ``test_fixture``: deliberate in a test
#: or sample, never shipped. ``accepted_risk``: real and accepted until it
#: expires. ``revoked``: a secret rotated at its provider, still in git history.
REASONS = ("false_positive", "test_fixture", "accepted_risk", "revoked")
#: The only reasons a provider key format can be dismissed for.
PROVIDER_KEY_REASONS = frozenset({"false_positive", "revoked"})
MAX_ACCEPTED_RISK_DAYS = 365
MAX_NOTE_LENGTH = 500

#: ``source`` of a suppressed gate row a dismissal silenced.
BY_DISMISSAL = "dismissal"

_FINGERPRINT = re.compile(r"[0-9a-f]{32}")

_HEADER = (
    "# Security findings this repository dismissed.\n"
    "#\n"
    "# Generated and rewritten by repowise; edits survive, comments do not.\n"
    "# Commit this file: reviewers see every dismissal in the diff.\n"
)


class DismissalsError(ValueError):
    """The dismissals file cannot be used: bad YAML, a newer format, or an invalid entry."""


def today_utc() -> date:
    """Today's UTC date, the day expiry is judged on."""
    return datetime.now(UTC).date()


def _is_secret(kind: str) -> bool:
    return kind in SECRET_KINDS or kind.startswith("custom:")


@lru_cache(maxsize=256)
def _glob(pattern: str) -> Any:
    from repowise.core.analysis.health.config import compile_glob

    return compile_glob(pattern)


@dataclass(frozen=True)
class Dismissal:
    """One dismissal: one finding (*fingerprint*) or *kinds* under *paths* globs.

    *kind* and *path* of a one-finding dismissal are where it was last seen,
    for display; the fingerprint alone decides the match. *source* names the
    store it came from: ``file`` for the committed file, or a caller's own
    (``app`` for a hosted table). *id* is derived from the match fields when
    not given, so dismissing the same finding twice gives the same entry.
    """

    reason: str
    fingerprint: str = ""
    kind: str = ""
    path: str = ""
    paths: tuple[str, ...] = ()
    kinds: tuple[str, ...] = ()
    note: str = ""
    dismissed_by: str = ""
    #: Set instead of *dismissed_by* by an agent: a proposal never silences anything.
    proposed_by: str = ""
    dismissed_at: date | None = None
    expires: date | None = None
    source: str = "file"
    id: str = field(default="")

    def __post_init__(self) -> None:
        if not self.id:
            object.__setattr__(self, "id", _derived_id(self.fingerprint, self.paths, self.kinds))

    @property
    def proposal(self) -> bool:
        return bool(self.proposed_by) and not self.dismissed_by

    def expired(self, today: date) -> bool:
        return self.expires is not None and self.expires < today

    def problems(self) -> list[str]:
        """Every rule this entry breaks on its own, whatever it would match."""
        out = _scope_problems(self)
        if self.reason not in REASONS:
            out.append(f"reason must be one of {', '.join(REASONS)}, got {self.reason!r}.")
        provider_key = bool(self.fingerprint) and is_provider_key(self.kind)
        if provider_key and self.reason not in PROVIDER_KEY_REASONS:
            out.append(
                f"{self.kind} is a provider key format: dismiss it as false_positive "
                "(not a real key) or revoked (rotated at the provider)."
            )
        known = [k for k in (self.kind, *self.kinds) if k]
        if self.reason == "revoked" and known and not all(_is_secret(k) for k in known):
            out.append("revoked is for a secret rotated at its provider, not a code pattern.")
        if not (self.dismissed_by or self.proposed_by):
            out.append("dismissed_by (or proposed_by, for an agent's proposal) is required.")
        if self.dismissed_at is None:
            out.append("dismissed_at (the date it was dismissed) is required.")
        if len(self.note) > MAX_NOTE_LENGTH:
            out.append(f"note is longer than {MAX_NOTE_LENGTH} characters.")
        out.extend(_expiry_problems(self))
        return out

    def covers(self, row: Mapping[str, Any]) -> bool:
        """Whether this entry's scope takes in the gate row *row*, active or not."""
        if self.fingerprint:
            return row.get("fingerprint") == self.fingerprint
        kind = str(row.get("kind", ""))
        if kind not in self.kinds or is_provider_key(kind):
            return False
        path = str(row.get("file_path", ""))
        return any(_glob(p).match_file(path) for p in self.paths)

    def blocks(self, row: Mapping[str, Any]) -> str | None:
        """Why this entry cannot silence *row* it covers, or ``None`` when it can."""
        kind = str(row.get("kind", ""))
        if is_provider_key(kind) and self.reason not in PROVIDER_KEY_REASONS:
            return f"cannot dismiss a provider key ({kind}) as {self.reason}"
        if self.reason == "revoked" and not _is_secret(kind):
            return f"revoked applies to secrets, not {kind}"
        if row.get("severity") == "high" and not self.note.strip():
            return "has no note, which a high finding needs"
        return None

    def summary(self) -> dict[str, Any]:
        """What a suppressed row carries about the dismissal that silenced it."""
        return {
            "id": self.id,
            "reason": self.reason,
            "note": self.note,
            "by": self.dismissed_by,
            "at": self.dismissed_at.isoformat() if self.dismissed_at else None,
            "expires": self.expires.isoformat() if self.expires else None,
            "source": self.source,
        }

    def scope_label(self) -> str:
        if self.fingerprint:
            return f"{self.kind or 'finding'} at {self.path or self.fingerprint[:8]}"
        return f"{', '.join(self.kinds)} in {', '.join(self.paths)}"

    def to_mapping(self) -> dict[str, Any]:
        """The ordered projection written to disk; empty optionals are left out."""
        out: dict[str, Any] = {"id": self.id}
        if self.fingerprint:
            out["fingerprint"] = self.fingerprint
            if self.kind:
                out["kind"] = self.kind
            if self.path:
                out["path"] = self.path
        else:
            out["paths"] = sorted(self.paths)
            out["kinds"] = sorted(self.kinds)
        out["reason"] = self.reason
        if self.note:
            out["note"] = self.note
        if self.dismissed_by:
            out["dismissed_by"] = self.dismissed_by
        if self.proposed_by:
            out["proposed_by"] = self.proposed_by
        if self.dismissed_at:
            out["dismissed_at"] = self.dismissed_at
        if self.expires:
            out["expires"] = self.expires
        return out

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any], *, source: str = "file") -> Dismissal:
        """An entry as the file holds it. Unknown keys are ignored; check :meth:`problems`.

        Raises :class:`DismissalsError` for a value of the wrong type.
        """
        return cls(
            reason=_text(data, "reason"),
            fingerprint=_text(data, "fingerprint").lower(),
            kind=_text(data, "kind"),
            path=_text(data, "path"),
            paths=_texts(data, "paths"),
            kinds=_texts(data, "kinds"),
            note=_text(data, "note"),
            dismissed_by=_text(data, "dismissed_by"),
            proposed_by=_text(data, "proposed_by"),
            dismissed_at=_date(data, "dismissed_at"),
            expires=_date(data, "expires"),
            source=source,
        )


def _derived_id(fingerprint: str, paths: Sequence[str], kinds: Sequence[str]) -> str:
    if fingerprint:
        return f"d-{fingerprint[:8]}"
    key = "\x1f".join([",".join(sorted(paths)), ",".join(sorted(kinds))])
    return f"d-{hashlib.sha256(key.encode('utf-8')).hexdigest()[:8]}"


def _scope_problems(d: Dismissal) -> list[str]:
    if d.fingerprint:
        if d.paths or d.kinds:
            return ["set fingerprint, or paths with kinds, not both."]
        if not _FINGERPRINT.fullmatch(d.fingerprint):
            return ["fingerprint must be the 32 hex characters security check prints."]
        return []
    if not (d.paths and d.kinds):
        return ["set fingerprint (one finding), or paths with kinds."]
    out = []
    if "*" in d.kinds:
        out.append('kinds cannot be "*": turn a kind off with security.ignore_kinds instead.')
    if provider := sorted(k for k in d.kinds if is_provider_key(k)):
        out.append(
            f"{', '.join(provider)}: a provider key format is dismissed one finding at a time."
        )
    return out


def _expiry_problems(d: Dismissal) -> list[str]:
    if d.reason != "accepted_risk":
        return []
    if d.expires is None:
        return [f"accepted_risk needs expires, at most {MAX_ACCEPTED_RISK_DAYS} days out."]
    if d.dismissed_at and (d.expires - d.dismissed_at).days > MAX_ACCEPTED_RISK_DAYS:
        return [f"accepted_risk expires at most {MAX_ACCEPTED_RISK_DAYS} days after dismissed_at."]
    return []


def _text(data: Mapping[str, Any], key: str) -> str:
    value = data.get(key)
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        raise DismissalsError(f"{key} must be text.")
    return str(value).strip()


def _texts(data: Mapping[str, Any], key: str) -> tuple[str, ...]:
    value = data.get(key)
    if value is None:
        return ()
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise DismissalsError(f"{key} must be a list of text.")
    return tuple(v.strip() for v in value if v.strip())


def _date(data: Mapping[str, Any], key: str) -> date | None:
    value = data.get(key)
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise DismissalsError(f"{key} must be a date (YYYY-MM-DD), got {value!r}.") from exc


# ---------------------------------------------------------------------------
# The matcher
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Applied:
    """What :func:`apply_dismissals` made of a list of gate rows."""

    #: Rows no active dismissal silences, in their input order.
    kept: list[dict]
    #: Rows a dismissal silenced, with ``source``, ``reason`` and ``dismissal``.
    dismissed: list[dict]
    #: Kept rows a dismissal covers but cannot silence (expired, or a rule it
    #: breaks); each also carries ``dismissal_lapsed``, the line saying why.
    lapsed: list[dict]


def apply_dismissals(
    rows: Iterable[Mapping[str, Any]],
    dismissals: Sequence[Dismissal],
    today: date | None = None,
) -> Applied:
    """Split gate *rows* into kept and dismissed by *dismissals*, judged on *today* (UTC).

    A row is a gate row: ``fingerprint``, ``kind``, ``severity`` and
    ``file_path`` are read. The first entry in *dismissals* that covers a row
    and may silence it wins, so a caller merging two stores lists the one to
    credit first. Proposals never silence. Rows are copied, never changed.
    """
    day = today or today_utc()
    active = [d for d in dismissals if not d.proposal]
    kept: list[dict] = []
    dismissed: list[dict] = []
    lapsed: list[dict] = []
    for row in rows:
        chosen, why = _match(row, active, day)
        if chosen is not None:
            dismissed.append(
                {
                    **row,
                    "source": BY_DISMISSAL,
                    "reason": chosen.reason,
                    "dismissal": chosen.summary(),
                }
            )
            continue
        out = dict(row)
        if why is not None:
            entry, problem = why
            out["dismissal_lapsed"] = (
                f"dismissal {entry.id} {problem} ({justification(entry.summary())})"
            )
            lapsed.append(out)
        kept.append(out)
    return Applied(kept, dismissed, lapsed)


def _match(
    row: Mapping[str, Any], active: Sequence[Dismissal], today: date
) -> tuple[Dismissal | None, tuple[Dismissal, str] | None]:
    """The entry that silences *row*, else the first covering entry and why it could not."""
    why: tuple[Dismissal, str] | None = None
    for d in active:
        if not d.covers(row):
            continue
        problem = f"expired {d.expires.isoformat()}" if d.expired(today) and d.expires else None
        problem = problem or d.blocks(row)
        if problem is None:
            return d, None
        why = why or (d, problem)
    return None, why


def justification(summary: Mapping[str, Any]) -> str:
    """``reason: note (by, at, expires)`` from :meth:`Dismissal.summary`, the line reports give."""
    text = str(summary["reason"]) + (f": {summary['note']}" if summary.get("note") else "")
    who = [str(summary[k]) for k in ("by", "at") if summary.get(k)]
    if summary.get("expires"):
        who.append(f"expires {summary['expires']}")
    return f"{text} ({', '.join(who)})" if who else text


def undismissed_findings(
    path: str,
    findings: Sequence[Mapping[str, Any]],
    lines: Sequence[str],
    dismissals: Sequence[Dismissal],
    today: date | None = None,
) -> list[dict]:
    """``scan_source`` *findings* in *path* that no active dismissal silences.

    For the stored working-tree scan: like an inline marker, a dismissal drops
    the finding there, so the dashboard and agents can reach a clear state,
    while the gate keeps listing it as suppressed.
    """
    if not dismissals or not findings:
        return [dict(f) for f in findings]
    rows = [
        {
            "file_path": path,
            "kind": f["kind"],
            "severity": f.get("severity"),
            "fingerprint": row_fingerprint(path, f, lines),
            "_at": i,
        }
        for i, f in enumerate(findings)
    ]
    kept = {r["_at"] for r in apply_dismissals(rows, dismissals, today).kept}
    return [dict(f) for i, f in enumerate(findings) if i in kept]


# ---------------------------------------------------------------------------
# The file
# ---------------------------------------------------------------------------


def dismissals_path(repo_root: Path | str) -> Path:
    return Path(repo_root) / ".repowise" / DISMISSALS_FILENAME


def load_dismissals(repo_root: Path | str) -> tuple[list[Dismissal], str]:
    """The file's entries and its raw text; no file reads as none and ``""``.

    Raises :class:`DismissalsError` listing every problem: bad YAML, a format
    newer than this build, or any invalid entry. A file the gate cannot fully
    read stops it rather than silencing less than the team wrote.
    """
    path = dismissals_path(repo_root)
    if not path.is_file():
        return [], ""
    try:
        raw = path.read_text(encoding="utf-8")
        data = load_yaml(raw, path)
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise DismissalsError(f"{path} is not valid YAML: {exc}") from exc
    if data is None:
        return [], raw
    if not isinstance(data, dict):
        raise DismissalsError(f"{path} must hold a mapping with version and dismissals.")
    version = data.get("version", DISMISSALS_VERSION)
    if version != DISMISSALS_VERSION:
        raise DismissalsError(
            f"{path} has format version {version!r}; this build reads {DISMISSALS_VERSION}. "
            "Upgrade repowise."
        )
    entries = data.get("dismissals") or []
    if not isinstance(entries, list):
        raise DismissalsError(f"{path}: dismissals must be a list.")
    dismissals, problems = _parse_entries(entries)
    if problems:
        raise DismissalsError(f"{path}: " + " ".join(problems))
    return dismissals, raw


def _parse_entries(entries: list) -> tuple[list[Dismissal], list[str]]:
    dismissals: list[Dismissal] = []
    problems: list[str] = []
    seen: set[str] = set()
    for i, entry in enumerate(entries):
        label = f"dismissals[{i}]"
        if not isinstance(entry, dict):
            problems.append(f"{label} must be a mapping.")
            continue
        try:
            d = Dismissal.from_mapping(entry)
        except DismissalsError as exc:
            problems.append(f"{label}: {exc}")
            continue
        label = f"{label} ({d.id})"
        problems.extend(f"{label}: {p}" for p in d.problems())
        if d.id in seen:
            problems.append(f"{label}: dismisses the same thing as an earlier entry.")
        seen.add(d.id)
        dismissals.append(d)
    return dismissals, problems


def read_dismissals(repo_root: Path | str | None) -> list[Dismissal]:
    """The file's entries for the stored scan; none when it is missing or invalid.

    The gate is where a bad file is reported. The stored scan keeps every
    finding rather than guess which entries the team meant.
    """
    if not repo_root:
        return []
    try:
        return load_dismissals(repo_root)[0]
    except (DismissalsError, OSError):
        return []


def render_dismissals(dismissals: Iterable[Dismissal]) -> str:
    """The file's text, entries ordered by id so a new one is a one-entry diff."""
    payload = {
        "version": DISMISSALS_VERSION,
        "dismissals": [d.to_mapping() for d in sorted(dismissals, key=lambda d: d.id)],
    }
    body = yaml.safe_dump(
        payload, default_flow_style=False, sort_keys=False, allow_unicode=True, width=100
    )
    return _HEADER + body


def write_dismissals(
    repo_root: Path | str, dismissals: Iterable[Dismissal], *, expected_raw: str
) -> bool:
    """Write the file atomically; whether its bytes changed.

    Raises :class:`DismissalsError` when the file changed since *expected_raw*
    was read, rather than overwrite a colleague's entry.
    """
    from repowise.core.fsutils import atomic_write_text

    path = dismissals_path(repo_root)
    current = path.read_text(encoding="utf-8") if path.is_file() else ""
    if current != expected_raw:
        raise DismissalsError(f"{path} changed since it was read. Run the command again.")
    rendered = render_dismissals(dismissals)
    if rendered == current:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, rendered, newline="\n", fsync=True)
    return True
