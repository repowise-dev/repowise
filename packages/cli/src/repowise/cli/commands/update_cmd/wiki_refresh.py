"""The whole render a wiki built from code gets with the weekly health re-score.

An ordinary update renders the pages of the changed files. The pages that describe many
files (modules, overview, onboarding) move with almost every commit, so they wait for the
update that re-scores every file: weekly, or forced by a config, parser or coverage change.
That is health's own decision (``_full_rescore_this_run``), and that update also groups the
modules afresh.

``state["wiki_refresh"]`` keeps the two apart when one of them fails. ``"owed"``: due, and
not written. ``"written"``: written, and health has not succeeded since. While that lasts
the pages are not written again at every commit.
"""

from __future__ import annotations

from typing import Any

from repowise.core.docs_mode import resolve_docs_mode

from .options import UpdateRun

WIKI_REFRESH_KEY = "wiki_refresh"
_OWED = "owed"
_WRITTEN = "written"


def plan_wiki_refresh(run: UpdateRun, *, rescores: bool) -> None:
    """Decide whether the whole wiki is due, and whether this run can render it.

    *rescores* is whether health scores every file in this run.
    """
    if not run.index_only or resolve_docs_mode(run.state) != "deterministic":
        return
    note = run.state.get(WIKI_REFRESH_KEY)
    if note != _OWED and (note == _WRITTEN or not rescores):
        return
    by_model = _model_wrote_pages(run)
    run.wiki_refresh_due = by_model is not True
    run.wiki_refresh = by_model is False and not run.defer_docs and not run.working_tree_only


def _model_wrote_pages(run: UpdateRun) -> bool | None:
    """`generate` can write some pages with a model; a render from code would replace them."""
    from repowise.cli.helpers import run_async

    from .deterministic import model_wrote_pages

    return run_async(model_wrote_pages(run.repo_path))


def give_up_wiki_refresh(run: UpdateRun) -> None:
    """Go back to the ordinary page plan. The refresh stays owed."""
    if not run.wiki_refresh:
        return
    run.wiki_refresh = False
    if run.ordinary_plan is not None and not run.whole_wiki:
        run.affected = run.ordinary_plan


def record_wiki_refresh(
    run: UpdateRun, *, written: bool, failed_pages: int, rescores: bool
) -> None:
    """Note what this run did, before health stamps its re-score in the same state.

    A page that failed gets one more try. If it always fails, it must not bring the whole
    wiki back at every commit: it keeps its stored version until the next refresh.
    """
    if not written or (failed_pages and run.state.get(WIKI_REFRESH_KEY) != _OWED):
        if run.wiki_refresh_due:
            run.state[WIKI_REFRESH_KEY] = _OWED
    elif rescores:
        run.state[WIKI_REFRESH_KEY] = _WRITTEN
    else:
        run.state.pop(WIKI_REFRESH_KEY, None)


def settle_wiki_refresh(state: dict[str, Any]) -> None:
    """Health scored every file: the next re-score brings the next refresh."""
    if state.get(WIKI_REFRESH_KEY) == _WRITTEN:
        del state[WIKI_REFRESH_KEY]


def owe_wiki_refresh(state: dict[str, Any]) -> None:
    """For a run that scores every file and writes no page."""
    if resolve_docs_mode(state) == "deterministic":
        state[WIKI_REFRESH_KEY] = _OWED
