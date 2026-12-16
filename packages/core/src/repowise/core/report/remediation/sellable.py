"""The selling gate: which (layer, kind, language family) a remediation report sells.

``sellable.yaml`` beside this module is the one table. Each row maps a source
layer, a kind and a language family to ``sell`` or ``observe`` with the
evidence behind it (``precision``, ``n``, ``source``, ``date``). The loader
applies the precision bar from the file itself, so filling in an audit is a
data change: a ``sell`` row carrying numbers sells only at or above the bar,
a ``sell`` row without numbers sells only when its source is a measurement or
the published sell-now policy, and an ``observe`` row always observes.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_PATH = Path(__file__).with_name("sellable.yaml")

#: Sources that may sell without audit numbers.
_UNNUMBERED_SELL = frozenset({"measured", "policy"})

#: Language id (``ingestion.models.EXTENSION_TO_LANGUAGE``) to family.
_FAMILY: dict[str, str] = {
    **dict.fromkeys(("java", "kotlin", "scala"), "jvm"),
    **dict.fromkeys(("csharp", "vbnet", "fsharp", "razor", "xaml"), "dotnet"),
    "python": "python",
    **dict.fromkeys(("typescript", "javascript", "svelte", "vue", "astro", "arkts"), "js_ts"),
    "go": "go",
    **dict.fromkeys(("cobol", "jcl", "bms", "csd"), "cobol"),
    **dict.fromkeys(("c", "cpp", "objectivec"), "c_cpp"),
}
FAMILIES: tuple[str, ...] = (*dict.fromkeys(_FAMILY.values()), "other")


def family_of(language: str | None) -> str:
    """The family *language* is judged in; ``other`` for any language not listed."""
    return _FAMILY.get(language or "", "other")


@dataclass
class Sellable:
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
        if row["verdict"] != "sell":
            return "observe", str(row.get("source") or "unaudited")
        if precision is not None or n is not None:
            if (precision or 0) >= self.bar["precision"] and (n or 0) >= self.bar["n"]:
                return "sell", "audited"
            return "observe", "below_bar"
        if row.get("source") in _UNNUMBERED_SELL:
            return "sell", str(row["source"])
        return "observe", "no_audit_numbers"

    def verdict(self, layer: str, kind: str, language: str | None) -> tuple[str, str]:
        """``(sell | observe, reason)`` for *kind* from *layer* on *language*.

        The reason is a short slug: ``measured``, ``policy``, ``audited``, or
        for observe ``unaudited``, ``preview``, ``below_bar``,
        ``no_audit_numbers`` or ``no_row``.
        """
        found = self._row(layer, kind, family_of(language))
        if found is None:
            return "observe", "no_row"
        i, row = found
        verdict, reason = self._judge(row)
        self._used[i] = {**_plain(row), "applied": verdict}
        return verdict, reason

    def summary(self) -> dict[str, Any]:
        """The document's ``sellable`` block: the table in force and the rows it used."""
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


def load_sellable(path: str | Path | None = None) -> Sellable:
    """The table at *path*, else the bundled ``sellable.yaml``.

    Raises :class:`ValueError` on a row missing ``layer``, ``kind``,
    ``family`` or ``verdict``, or a verdict other than sell or observe.
    """
    file = Path(path) if path is not None else DEFAULT_PATH
    raw = file.read_bytes()
    data = yaml.safe_load(raw) or {}
    rows = [dict(r) for r in data.get("rows") or ()]
    for i, row in enumerate(rows):
        if any(k not in row for k in ("layer", "kind", "family", "verdict")):
            raise ValueError(f"{file.name} row {i}: needs layer, kind, family and verdict")
        if row["verdict"] not in ("sell", "observe"):
            raise ValueError(f"{file.name} row {i}: verdict {row['verdict']!r}")
    bar = data.get("bar") or {}
    return Sellable(
        rows=rows,
        bar={"precision": float(bar.get("precision", 0.95)), "n": int(bar.get("n", 50))},
        version=int(data.get("version", 1)),
        source="bundled" if path is None else file.name,
        sha256=hashlib.sha256(raw).hexdigest(),
    )


__all__ = ["DEFAULT_PATH", "FAMILIES", "Sellable", "family_of", "load_sellable"]
