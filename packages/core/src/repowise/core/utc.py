"""The one owner of "this stored time, as aware UTC".

SQLite hands ``DateTime(timezone=True)`` columns back naive (it keeps no
zone), Postgres hands them back aware, and artifacts carry ISO text. Every
reader that compares, sorts, subtracts or prints a stored time goes through
:func:`as_utc` so a naive and an aware time never meet and one instant always
prints the same way. Input parsers that refuse a time without an offset
(``evidence/format_v1``, ``profile_formats/model``) are validation, not this.
"""

from __future__ import annotations

from datetime import UTC, datetime


def as_utc(stamp: datetime | str | None) -> datetime | None:
    """*stamp* as aware UTC: a naive time is read as UTC, an aware one is
    converted, ISO text is parsed. ``None`` when absent or unparseable;
    ``ValueError`` for a time whose offset puts it outside the years UTC can hold."""
    if isinstance(stamp, str):
        try:
            return as_utc(datetime.fromisoformat(stamp.replace("Z", "+00:00")))
        except ValueError:
            return None
    if not isinstance(stamp, datetime):
        return None
    if stamp.tzinfo is None:
        return stamp.replace(tzinfo=UTC)
    try:
        return stamp.astimezone(UTC)
    except OverflowError:
        raise ValueError(f"{stamp.isoformat()} is out of range in UTC") from None
