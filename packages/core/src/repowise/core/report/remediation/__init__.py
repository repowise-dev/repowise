"""``repowise report remediation``: a sized, grouped backlog built from stored findings.

:mod:`.model` holds the document's shape, its vocabularies and the stable
unit and package ids. The other modules build or read documents of that shape.
"""

from __future__ import annotations

from repowise.core.report.remediation.model import (
    REMEDIATION_KIND,
    REMEDIATION_SCHEMA_VERSION,
    package_id,
    unit_id,
    validate,
)

__all__ = [
    "REMEDIATION_KIND",
    "REMEDIATION_SCHEMA_VERSION",
    "package_id",
    "unit_id",
    "validate",
]
