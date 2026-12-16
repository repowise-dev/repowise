"""``buckets``: the default ``remediation-sizer``. Size only, never hours.

A unit keeps the measured size its source gave it (a driver, its value and
an S to XL bucket). ``buckets`` writes no ``effort`` on a unit and adds
nothing to a package's: packages and phases are counted in size points
(bucket weights S 1, M 2, L 3, XL 5) and grouped under a fixed points cap.
Hours, ranges and cost come only from a sizer plugin.

A profile file is optional. ``buckets`` reads only the keys the core uses:
``name``, ``grouping`` (``max_package``, ``min_package`` in size points),
``phase_overrides`` and ``disposition_overrides``.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import yaml

from repowise.core.analysis.health.effort import EFFORT_WEIGHT
from repowise.core.report.remediation.backlog import DEFAULT_GROUPING_POINTS
from repowise.core.report.remediation.seams import remediation_sizers
from repowise.core.report.remediation.units import size_ladders

NAME = "buckets"
_KEYS = ("grouping", "phase_overrides", "disposition_overrides")


class BucketsSizer:
    """The OSS :class:`~.seams.Sizer`: size points, no hours."""

    name = NAME

    def load(self, profile: Path | None) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": NAME,
            "calibration": "none",
            "sha256": None,
            "grouping": dict(DEFAULT_GROUPING_POINTS),
            "phase_overrides": {},
            "disposition_overrides": {},
        }
        if profile is None:
            return out
        raw = Path(profile).read_bytes()
        data = yaml.safe_load(raw) or {}
        if not isinstance(data, dict):
            raise ValueError(f"{Path(profile).name}: a sizing profile is a mapping")
        out["name"] = str(data.get("name") or NAME)
        out["sha256"] = hashlib.sha256(raw).hexdigest()
        for key in _KEYS:
            section = data.get(key) or {}
            if not isinstance(section, dict):
                raise ValueError(f"{key}: expected a mapping, got {type(section).__name__}")
            out[key] = {**out[key], **section}
        return out

    def size_unit(self, unit: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any] | None:
        return None

    def size_package(
        self, package: dict[str, Any], units: list[dict[str, Any]], profile: dict[str, Any]
    ) -> dict[str, Any]:
        return {}

    def describe(self, profile: dict[str, Any]) -> dict[str, Any]:
        return {
            "sizer": NAME,
            "profile": {
                "name": profile["name"],
                "calibration": profile["calibration"],
                "sha256": profile["sha256"],
            },
            "values": {
                "measure": "size_points",
                "bucket_weights": dict(EFFORT_WEIGHT),
                "bucket_ceilings": size_ladders(),
                "grouping": dict(profile["grouping"]),
                "phase_overrides": dict(profile["phase_overrides"]),
                "disposition_overrides": dict(profile["disposition_overrides"]),
            },
        }


remediation_sizers.register(NAME, BucketsSizer(), default=True)

__all__ = ["NAME", "BucketsSizer"]
