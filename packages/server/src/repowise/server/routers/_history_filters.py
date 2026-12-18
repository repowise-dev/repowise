"""Query parameters the commit and change history surfaces share, as dependencies."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fastapi import Query

from repowise.core.analysis.history import DELTA_FILTERS
from repowise.core.persistence import crud
from repowise.core.utc import as_utc

_DELTA_PATTERN = f"^({'|'.join(DELTA_FILTERS)})$"

# The hosted commit-history router imports this name; the owner is core.utc.as_utc.
utc = as_utc


@dataclass(frozen=True)
class HistoryParams:
    author: str | None
    area: str | None
    since: datetime | None
    until: datetime | None
    delta: str | None
    touches_hotspot: bool

    def commit_filter(self, **feed: Any) -> crud.CommitFilter:
        """The commit filter, plus the caller's own fields (the feed's
        *authorship* / *kind* / *high_shas*, the current analyzer *stamp*)."""
        return crud.CommitFilter(
            **feed,
            author=self.author,
            area=self.area,
            since=self.since,
            until=self.until,
            delta=self.delta,
            touches_hotspot=self.touches_hotspot,
        )


def history_params(
    author: str | None = Query(None, description="Author email (any case) or exact name"),
    area: str | None = Query(None, description="A directory or file path; keeps work touching it"),
    since: datetime | None = Query(None, description="ISO 8601, inclusive"),
    until: datetime | None = Query(None, description="ISO 8601, exclusive"),
    delta: str | None = Query(
        None,
        pattern=_DELTA_PATTERN,
        description=(
            "What it did to health: improved | worsened (each includes mixed) | mixed | "
            "neutral. Never-scanned work matches none."
        ),
    ),
    touches_hotspot: bool = Query(False, description="Only work that touched a hotspot file"),
) -> HistoryParams:
    return HistoryParams(author, area, as_utc(since), as_utc(until), delta, touches_hotspot)
