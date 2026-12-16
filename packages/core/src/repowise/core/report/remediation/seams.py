"""The two plugin seams of the remediation report.

``remediation-sizer`` turns a unit's measured size into effort. The OSS
default, ``buckets``, leaves ``effort`` empty and sizes packages in bucket
points; a plugin registers a sizer that writes hours, ranges and cost. The
profile file names the sizer that reads it (``sizer: <name>``); without
``--sizing`` the default runs.

``remediation-renderer`` turns a finished document into a file. It is its own
seam, not ``report-renderer``, because a remediation renderer takes options
(a brand file, a Word template) and may return bytes (a ``.docx``). A
renderer reads only the document and its options, never the index, so a
document can be rendered on another machine.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, TypedDict

from repowise.core.registry.plugins import SeamRegistry


class Sizer(Protocol):
    """Sizes units and packages. Every method reads the profile :meth:`load` returned."""

    def load(self, profile: Path | None) -> dict[str, Any]:
        """The parsed profile, defaults filled in. Keys the core reads:

        ``name`` and ``calibration`` (the document's ``sizing.profile``),
        ``grouping`` (``max_package``, ``min_package``: in hours when the
        sizer writes hours, else in size points), ``phase_overrides``
        (package id to phase) and ``disposition_overrides`` (repo or
        ``repo/component`` to disposition).
        """
        ...

    def size_unit(self, unit: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any] | None:
        """The unit's ``effort`` (``{"hours": [lo, point, hi], "breakdown": {...}}``) or ``None``.

        ``None`` on some units only makes every hour total that holds one partial.
        """
        ...

    def size_package(
        self, package: dict[str, Any], units: list[dict[str, Any]], profile: dict[str, Any]
    ) -> dict[str, Any]:
        """Keys merged into the package's ``effort``: ``hours`` and ``breakdown``
        (setup, overhead, per unit, and ``cost`` as ``{"currency", "range"}``
        when the profile has rates), or nothing for a sizer without hours.
        Not called for a baseline package with no open unit left."""
        ...

    def describe(self, profile: dict[str, Any]) -> dict[str, Any]:
        """The document's ``sizing`` block: ``sizer``, ``profile`` and every value used."""
        ...


remediation_sizers: SeamRegistry[Sizer] = SeamRegistry("remediation-sizer")


class RenderOptions(TypedDict, total=False):
    #: ``--brand``: a brand profile a renderer may read (partner name, logo, colours).
    brand: Path | None
    #: ``--docx-template``: a Word template a ``docx`` renderer may start from.
    template: Path | None


#: ``(document, options) -> text or bytes``.
RemediationRenderer = Callable[[dict[str, Any], RenderOptions], str | bytes]

remediation_renderers: SeamRegistry[RemediationRenderer] = SeamRegistry("remediation-renderer")


# The built-in sizer and renderers register themselves on these seams.
# Imported last, so every reader of the seams sees them.
from repowise.core.report.remediation import buckets as _buckets  # noqa: E402, F401
from repowise.core.report.remediation import render as _render  # noqa: E402, F401

__all__ = [
    "RemediationRenderer",
    "RenderOptions",
    "Sizer",
    "remediation_renderers",
    "remediation_sizers",
]
