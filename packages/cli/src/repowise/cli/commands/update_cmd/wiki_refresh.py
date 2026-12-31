"""The whole render a wiki built from code gets with the weekly health re-score.

An ordinary update renders the pages of the changed files. The pages that describe many
files (modules, overview, onboarding) move with almost every commit, so they wait for the
update that re-scores every file. That is health's own decision (``full_rescore_due``).

``state["wiki_refresh"]`` keeps the two apart when one of them fails. ``"owed"``: due, and
not written. A time stamp: written by a due run that found this ``last_full_rescore_at``.
While health fails, the stamp stays and the pages are not written again at every commit.
"""

from __future__ import annotations

from repowise.core.docs_mode import resolve_docs_mode

from .options import UpdateRun

WIKI_REFRESH_KEY = "wiki_refresh"
_OWED = "owed"
_NEVER = "never"


def plan_wiki_refresh(run: UpdateRun) -> None:
    """Decide whether the whole wiki is due, and whether this run can render it."""
    if not run.index_only or resolve_docs_mode(run.state) != "deterministic":
        return
    run.wiki_refresh_due = _is_due(run) and not _model_wrote_pages(run)
    run.wiki_refresh = (
        run.wiki_refresh_due and not run.defer_docs and not run.working_tree_only
    )


def _is_due(run: UpdateRun) -> bool:
    from .persistence import full_rescore_due

    written = run.state.get(WIKI_REFRESH_KEY, _NEVER)
    return written == _OWED or (
        full_rescore_due(run.state, run.head_ts)
        and written != run.state.get("last_full_rescore_at")
    )


def _model_wrote_pages(run: UpdateRun) -> bool:
    """`generate` can write some pages with a model; a render from code would replace them."""
    from repowise.cli.helpers import run_async

    from .deterministic import model_wrote_pages

    return run_async(model_wrote_pages(run.repo_path))


def record_wiki_refresh(run: UpdateRun, *, written: bool) -> None:
    """Note what this run did, before health stamps its re-score in the same state."""
    from .persistence import full_rescore_due

    if not written:
        if run.wiki_refresh_due:
            run.state[WIKI_REFRESH_KEY] = _OWED
    elif full_rescore_due(run.state, run.head_ts):
        run.state[WIKI_REFRESH_KEY] = run.state.get("last_full_rescore_at")
    else:
        run.state.pop(WIKI_REFRESH_KEY, None)
