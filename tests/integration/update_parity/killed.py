"""``python -m tests.integration.update_parity.killed <point> <repowise arguments>``

Runs the command line and ends the process at *point* without any clean-up, as a kill does:

- ``writing_rows``: rows are written, their transaction is still open.
- ``rows_committed``: the store has the new rows, nothing after them has run.
- ``writing_state``: only ``state.json`` still names the commit before.

Hooks of SQLAlchemy and Python, so the points need nothing in the product.
"""

from __future__ import annotations

import os
import re
import sys

KILLED = 86
POINTS = ("writing_rows", "rows_committed", "writing_state")
# Written half way through the index transaction, by every update that changes code.
_WRITE = re.compile(r"\s*(?:INSERT INTO|UPDATE|DELETE FROM)\s+health_file_metrics\b")


def _arm(point: str) -> None:
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    reached: set[str] = set()

    @event.listens_for(Engine, "before_cursor_execute")
    def _statement(_conn, _cursor, statement, *_rest) -> None:
        # The commit hook runs before the commit, so the next statement is the first after it.
        if point == "rows_committed" and "commit" in reached:
            os._exit(KILLED)
        if _WRITE.match(statement):
            if point == "writing_rows":
                os._exit(KILLED)
            reached.add("write")

    @event.listens_for(Engine, "commit")
    def _commit(_conn) -> None:
        if "write" in reached:
            reached.add("commit")

    def _file_event(name: str, args: tuple) -> None:
        if name != "os.rename" or "commit" not in reached:
            return
        if os.path.basename(os.fspath(args[1])) == "state.json":
            os._exit(KILLED)

    if point == "writing_state":
        sys.addaudithook(_file_event)


if __name__ == "__main__":
    _point = sys.argv.pop(1)
    assert _point in POINTS, _point
    _arm(_point)
    from repowise.cli.main import cli

    cli()
