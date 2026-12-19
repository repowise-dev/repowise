"""Point at get_why where an accepted decision governs what a call touches.

One line, only when a decision binds a named file, so a response about a file
nobody ruled on stays byte for byte the same. The server instructions carry the
repository-level half: where the decisions sit, or what get_why reads when
there are none.
"""

from __future__ import annotations

import asyncio
import json
import posixpath
from collections import Counter
from collections.abc import Iterable
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker

from repowise.core.analysis.next_call import render_call
from repowise.core.persistence.crud.authority import (
    accepted_predicate,
    decision_currencies,
    governing_decisions_by_file,
)
from repowise.core.persistence.database import (
    create_engine,
    get_configured_db_url,
    get_repo_db_path,
    get_session,
    resolve_db_url,
)
from repowise.core.persistence.models import DecisionRecord, Repository
from repowise.core.repo_config import has_repo_index
from repowise.server.mcp_server._helpers import (
    LIKE_ESCAPE,
    _get_repo,
    _is_workspace_mode,
    escape_like,
)

#: Governed files a pointer names in its call. More are counted, not listed.
_MAX_POINTER_FILES = 3
#: Areas the server instructions name, and the line's length: it shares the
#: instructions' cap with the static lines and the workspace tool lines.
_MAX_LINE_CHARS = 100
_MAX_AREAS = 3


async def why_pointer(ctx: Any, paths: Iterable[str]) -> str | None:
    """``Decision "<title>" governs <file name>: get_why(targets=[...])``, or ``None``.

    ``, needs review`` follows the file name when the named decision's files
    changed since it was accepted: it still binds, but may no longer hold.

    *ctx* is the served repository's context; *paths* are the call's targets,
    a ``path::Symbol`` target counting as its file. In a workspace the call
    names the repository. Best-effort: a store that cannot answer adds nothing.
    One query when no accepted record names a target, the usual case; the
    governing read (currency per record) runs only when one does.
    """
    from repowise.core.analysis.decisions.policy_store import layer_mode

    files = list(dict.fromkeys(str(p).split("::", 1)[0] for p in paths if p))
    session_factory = getattr(ctx, "session_factory", None)
    if not files or session_factory is None or layer_mode(getattr(ctx, "path", None)) == "off":
        return None
    try:
        async with get_session(session_factory) as session:
            if not await _named_by_an_accepted_record(session, files):
                return None
            repository = await _get_repo(session)
            by_file = await governing_decisions_by_file(session, repository.id)
            governed = [f for f in files if by_file.get(f)]
            if not governed:
                return None
            review = await _needs_review(session, repository.id, by_file[governed[0]][0][0])
    except (SQLAlchemyError, LookupError):
        return None
    return _pointer_line(by_file, governed, getattr(ctx, "alias", None), needs_review=review)


async def _needs_review(session: Any, repository_id: str, decision_id: str) -> bool:
    """Whether the decision a pointer names is at the ``needs_review`` currency."""
    record = await session.get(DecisionRecord, decision_id)
    if record is None:
        return False
    currencies = await decision_currencies(session, repository_id, [record])
    return currencies.get(decision_id) == "needs_review"


async def _named_by_an_accepted_record(session: Any, files: list[str]) -> bool:
    """Whether any accepted record's file list spells one of *files*.

    A superset of "governs" (currency and scope basis are not read here), so a
    False is final and a True is checked by the full governing read.
    """
    named = or_(
        *(
            DecisionRecord.affected_files_json.like(
                f"%{escape_like(json.dumps(f))}%", escape=LIKE_ESCAPE
            )
            for f in files
        )
    )
    query = select(DecisionRecord.id).where(named, accepted_predicate()).limit(1)
    return (await session.execute(query)).first() is not None


async def attach_why_pointer(response: dict[str, Any], ctx: Any, paths: Iterable[str]) -> None:
    """Set ``response["governing_decision"]`` when a decision governs one of *paths*."""
    pointer = await why_pointer(ctx, paths)
    if pointer:
        response["governing_decision"] = pointer


def _pointer_line(
    by_file: dict[str, list[tuple[str, str]]],
    governed: list[str],
    alias: str | None,
    *,
    needs_review: bool = False,
) -> str:
    first_id, title = by_file[governed[0]][0]
    others = {did for f in governed for did, _ in by_file[f]} - {first_id}
    more = f" (+{len(others)} more)" if others else ""
    args: dict[str, Any] = {"targets": governed[:_MAX_POINTER_FILES]}
    if alias and _is_workspace_mode():
        args["repo"] = alias
    # The file by name only: the call beside it carries the full path.
    review = ", needs review" if needs_review else ""
    name = posixpath.basename(governed[0]) or governed[0]
    return f'Decision "{title}"{more} governs {name}{review}: {render_call("get_why", args)}'


def decisions_line(repo_path: str | None) -> str | None:
    """The server-instructions line for *repo_path*'s index, or ``None``.

    Read before the transport starts: the handshake's instructions are fixed
    once the server runs. ``None`` when there is no index or it cannot be read,
    so a store error never reads as "no decisions".
    """
    from repowise.core.analysis.decisions.policy_store import layer_mode

    if not repo_path or get_configured_db_url() is not None:
        return None
    if (
        not has_repo_index(repo_path)
        or layer_mode(repo_path) == "off"
        or not get_repo_db_path(repo_path).exists()
    ):
        return None
    if _loop_running():
        return None  # built from async code: no blocking read on its loop
    try:
        return asyncio.run(_read_line(resolve_db_url(repo_path)))
    except Exception:  # an optional line must never stop the server starting
        return None


def _loop_running() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


async def _read_line(db_url: str) -> str | None:
    engine = create_engine(db_url)
    try:
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        async with get_session(session_factory) as session:
            # A store holding several repositories (a workspace root) has no
            # single answer to give.
            if (await session.execute(select(func.count(Repository.id)))).scalar_one() != 1:
                return None
        return await governed_areas_line(session_factory)
    finally:
        await engine.dispose()


async def governed_areas_line(session_factory: Any) -> str | None:
    """The server-instructions line on what get_why holds for this repository."""
    try:
        async with get_session(session_factory) as session:
            repository = await _get_repo(session)
            by_file = await governing_decisions_by_file(session, repository.id)
    except (SQLAlchemyError, LookupError, OSError):
        return None
    decisions = _decision_ids(by_file)
    if not decisions:
        return "- No decisions recorded yet: get_why reads git history and code comments."
    per_dir: Counter[str] = Counter()
    for path, rows in by_file.items():
        per_dir[posixpath.dirname(path) or "."] += len(rows)
    names = [f"{posixpath.basename(d) or d}/" for d, _ in per_dir.most_common(_MAX_AREAS)]
    # Fewer areas until the line fits; none when one name alone is too long.
    for n in range(len(names), 0, -1):
        line = (
            f"- {len(decisions)} decisions govern files, most in {', '.join(names[:n])}: "
            "get_why(targets=[file]) first."
        )
        if len(line) <= _MAX_LINE_CHARS:
            return line
    return f"- {len(decisions)} decisions govern files here: get_why(targets=[file]) first."


def _decision_ids(by_file: dict[str, list[tuple[str, str]]]) -> set[str]:
    return {did for rows in by_file.values() for did, _ in rows}


async def decisions_in_force(session_factory: Any) -> int | None:
    """Decisions governing a file here, the count :func:`governed_areas_line` names.

    ``None`` when the store cannot answer. A store with no authority row has
    none, from one count; otherwise the count is kept per index state and
    authority-log length, since both bound what it reads. Ceiling: a run
    that rewrites a record's staleness without either moving (none does
    today) is seen at the next update or restart.
    """
    from repowise.core.persistence.crud.host_authority import acceptances
    from repowise.server.mcp_server._graph_files import per_index

    try:
        async with get_session(session_factory) as session:
            repository = await _get_repo(session)
            a = acceptances()
            logged = (
                await session.execute(
                    select(func.count()).select_from(a).where(a.repository_id == repository.id)
                )
            ).scalar_one()
            if not logged:
                return 0

            async def build() -> int:
                return len(
                    _decision_ids(await governing_decisions_by_file(session, repository.id))
                )

            return await per_index(session, repository.id, f"decisions_in_force:{logged}", build)
    except (SQLAlchemyError, LookupError, OSError):
        return None
