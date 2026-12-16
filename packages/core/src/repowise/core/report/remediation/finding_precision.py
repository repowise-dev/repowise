"""Finding precision: which (layer, kind, language family) a remediation report sizes.

``_data/finding_precision.yaml`` beside this module is the one table. Each row
maps a source layer, a kind and a language family to ``sized`` or
``observation`` with the evidence behind it (``precision``, ``n``, ``source``,
``date``). The loader applies the precision bar from the file itself, so
filling in an audit is a data change: a ``sized`` row carrying numbers is sized
only at or above the bar, a ``sized`` row without numbers is sized only when
its source is a measurement or the published policy, and an ``observation``
row always stays an observation.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from repowise.core.ingestion.models import TS_JS_LANGUAGES

DEFAULT_PATH = Path(__file__).parent / "_data" / "finding_precision.yaml"

#: Sources that may be sized without audit numbers.
_UNNUMBERED_SIZED = frozenset({"measured", "policy"})

#: Language id (``ingestion.models.EXTENSION_TO_LANGUAGE``) to family. An
#: advisory is judged on its package ecosystem, which is its own family.
_FAMILY: dict[str, str] = {
    **{k: k for k in ("java", "kotlin", "csharp", "apex", "python")},
    **dict.fromkeys(TS_JS_LANGUAGES, "js_ts"),
    "go": "go",
    **dict.fromkeys(("cobol", "jcl", "bms", "csd"), "cobol"),
    **dict.fromkeys(("c", "cpp", "objectivec"), "c_cpp"),
    **{k: k for k in ("npm", "pypi", "cargo", "maven", "nuget")},
}
FAMILIES: tuple[str, ...] = (*dict.fromkeys(_FAMILY.values()), "other")


def family_of(language: str | None) -> str:
    """The family *language* is judged in; ``other`` for any language not listed."""
    return _FAMILY.get(language or "", "other")


@dataclass
class FindingPrecision:
    """The loaded table. :meth:`verdict` records each row it used for :meth:`summary`."""

    rows: list[dict[str, Any]]
    bar: dict[str, float]
    version: int
    source: str
    sha256: str
    _used: dict[int, dict[str, Any]] = field(default_factory=dict)

    def _row(self, layer: str, kind: str, family: str) -> tuple[int, dict[str, Any]] | None:
        for k, f in ((kind, family), (kind, "*"), ("*", family), ("*", "*")):
            for i, row in enumerate(self.rows):
                if (row["layer"], row["kind"], row["family"]) == (layer, k, f):
                    return i, row
        return None

    def _judge(self, row: dict[str, Any]) -> tuple[str, str]:
        precision, n = row.get("precision"), row.get("n")
        numbered = precision is not None or n is not None
        if numbered and not (
            (precision or 0) >= self.bar["precision"] and (n or 0) >= self.bar["n"]
        ):
            return "observation", "below_bar"
        if row["verdict"] != "sized":
            return "observation", str(row.get("source") or "unaudited")
        if numbered:
            return "sized", "audited"
        if row.get("source") in _UNNUMBERED_SIZED:
            return "sized", str(row["source"])
        return "observation", "no_audit_numbers"

    def verdict(self, layer: str, kind: str, language: str | None) -> tuple[str, str]:
        """``(sized | observation, reason)`` for *kind* from *layer* on *language*.

        The reason is a short slug: ``measured``, ``policy``, ``audited``, or
        for an observation ``unaudited``, ``preview``, ``below_bar``,
        ``no_audit_numbers`` or ``no_row``.
        """
        found = self._row(layer, kind, family_of(language))
        if found is None:
            return "observation", "no_row"
        i, row = found
        verdict, reason = self._judge(row)
        self._used[i] = {**_plain(row), "applied": verdict}
        return verdict, reason

    def summary(self) -> dict[str, Any]:
        """The document's ``finding_precision`` block: the table in force and the rows it used."""
        return {
            "version": self.version,
            "source": self.source,
            "sha256": self.sha256,
            "bar": dict(self.bar),
            "rows_used": [self._used[i] for i in sorted(self._used)],
        }


def _plain(row: dict[str, Any]) -> dict[str, Any]:
    """*row* with a YAML date as an ISO string, so it serializes as JSON."""
    return {k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in row.items()}


def load_finding_precision(path: str | Path | None = None) -> FindingPrecision:
    """The table at *path*, else the bundled ``finding_precision.yaml``.

    Raises :class:`ValueError` on a row missing ``layer``, ``kind``,
    ``family`` or ``verdict``, or a verdict other than sized or observation.
    """
    file = Path(path) if path is not None else DEFAULT_PATH
    raw = file.read_bytes()
    data = yaml.safe_load(raw) or {}
    rows = [
        {**r, "kind": kind}
        for r in data.get("rows") or ()
        for kind in (r["kind"] or [None] if isinstance(r.get("kind"), list) else [r.get("kind")])
    ]
    for i, row in enumerate(rows):
        if any(row.get(k) is None for k in ("layer", "kind", "family", "verdict")):
            raise ValueError(f"{file.name} row {i}: needs layer, kind, family and verdict")
        if row["verdict"] not in ("sized", "observation"):
            raise ValueError(f"{file.name} row {i}: verdict {row['verdict']!r}")
    bar = data.get("bar") or {}
    return FindingPrecision(
        rows=rows,
        bar={"precision": float(bar.get("precision", 0.95)), "n": int(bar.get("n", 50))},
        version=int(data.get("version", 1)),
        source="bundled" if path is None else file.name,
        sha256=hashlib.sha256(raw).hexdigest(),
    )


__all__ = ["DEFAULT_PATH", "FAMILIES", "FindingPrecision", "family_of", "load_finding_precision"]
