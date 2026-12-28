"""A plain-words summary of each change, written by the repo's configured model.

One call per change, fed the change's title, message, files, its deterministic
structure facts (:mod:`.structure`, so the text cannot contradict them) and a
diff excerpt. The reply is kept in ``change_summaries`` under the change's head
sha and :data:`PROMPT_VERSION`: the same input is never sent twice, and a full
re-index, which rebuilds ``changes``, keeps every summary.

Nothing here runs on the index's clock. :func:`start_summaries` hands the work
to a detached process (:mod:`.summary_job`) after an update commits, and does
nothing when ``changes.summaries`` is off, ``REPOWISE_OFFLINE`` is set or no
model is configured.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import structlog

logger = structlog.get_logger(__name__)

#: Bumped when the prompt or the fields change; older summaries are then
#: written again, once, for the changes still in the window.
PROMPT_VERSION = 1

#: The fields every surface reads, in order.
FIELDS = ("headline", "before_after", "mechanism", "architecture", "watch")

#: Changes summarised per run: the newest this many that have none yet.
NEWEST = 50

#: Calls in flight at once.
CONCURRENCY = 4

#: How often a run waiting out an index looks again.
QUIET_POLL_SECONDS = 2.0

#: The label the spend is recorded under (``repowise costs``).
OPERATION = "change_summary"

#: Characters of diff the model reads; the structure facts carry the rest.
DIFF_CHARS = 14_000

MAX_TOKENS = 1_200

#: Longest headline kept whole; surfaces that list changes show it in place of the title.
HEADLINE_CHARS = 100

SYSTEM_PROMPT = """You explain one code change to people who must keep an accurate picture of a codebase that changes fast.
Write for two readers at once: someone who uses or directs the product and wants to know what is now different, and an engineer who wants the mechanism.
Be concrete and faithful to the diff. Never invent behaviour the diff does not show. The structural facts are measured: never contradict them, and do not call anything breaking unless they list a public API change. Plain words, no hype, no em dashes.
Return JSON with keys:
 "headline": one sentence of at most 90 characters a non-programmer understands, saying what this change made different for someone using the product. When the change only edits documentation, tests or release notes, start with "Docs:" or "Tests:" and say what that text now says, never describing the feature as if this change built it; start with "Internal:" when nothing visible changed,
 "before_after": one or two sentences, "Before, ... Now, ..." in plain words,
 "mechanism": two or three sentences for an engineer: which parts changed and how they now work, naming files or functions,
 "architecture": one sentence on any structural effect (new module, new link between parts, new dependency, moved responsibility) taken from the structural facts, or "none",
 "watch": one sentence on what a reader should keep in mind (a new rule, a behaviour that could surprise, a risk), or "none"."""


# -- the input ------------------------------------------------------------------


def _structure_facts(facts: Any) -> dict[str, Any]:
    """The measured facts as the model reads them; an unread one is left out."""
    out: dict[str, Any] = {}
    files = {s: [r["path"] for r in facts.files if r["status"] == s] for s in ("added", "removed")}
    out.update({f"files_{k}": v[:30] for k, v in files.items() if v})
    renamed = [f"{r['from']} -> {r['path']}" for r in facts.files if r["status"] == "renamed"]
    if renamed:
        out["files_renamed"] = renamed[:15]
    if facts.dependencies:
        out["dependencies"] = [f"{r['change']}: {r['name']} ({r['ecosystem']})" for r in facts.dependencies]
    if facts.links:
        out["new_links_between_components"] = [
            f"{r['from_component']} -> {r['to_component']}" for r in facts.links
        ][:20]
    if facts.api is not None:
        out["public_api_changes"] = [
            f"{r['symbol_id']} {r['change']}" + (f": {r['reason']}" if r.get("reason") else "")
            for r in facts.api
        ][:20]
    return out


def _diff_paths(files: Sequence[Mapping[str, Any]], origins: Mapping[str, str]) -> list[str]:
    """Files in a language the index reads, production first; generated and
    vendored files never. A file in no known language (``.env``, keys, data,
    lockfiles) is never sent: the file list names it, the diff does not."""
    from repowise.core.analysis.change_health.analyzer import language_of

    skipped = {"generated", "vendored", "build"}
    paths = [
        f["path"]
        for f in files
        if origins.get(f["path"]) not in skipped and language_of(f["path"]) is not None
    ]
    return sorted(paths, key=lambda p: origins.get(p) != "production")[:25]


def build_input(repo_root: Path | str, row: Any, facts: Any, origins: Mapping[str, str]) -> str:
    """The text one call reads for the stored change *row*."""
    from repowise.core.git_refs import _read

    root = str(repo_root)
    files = json.loads(row.files_json or "[]")
    message = _read(root, ["log", "-1", "--format=%B", row.head_sha])[:3000]
    listed = "\n".join(
        f"  {f['path']} (+{f.get('added', 0)} -{f.get('deleted', 0)})" for f in files[:40]
    )
    paths = _diff_paths(files, origins)
    # Against the first parent, a root commit against nothing; paths literal,
    # so a file named like a pathspec magic word cannot widen the diff.
    diff = (
        _read(
            root,
            ["show", "--format=", "-U2", "--diff-merges=first-parent", row.head_sha, "--"]
            + [f":(literal){p}" for p in paths],
        )
        if paths
        else ""
    )
    return (
        f"Change {row.change_id} ({row.shape}, +{row.lines_added} -{row.lines_deleted}, "
        f"{row.files_changed} files)\nTitle: {row.title}\n\nMessage:\n{message}\n\n"
        f"Files:\n{listed}\n\nStructural facts (measured):\n"
        f"{json.dumps(_structure_facts(facts), indent=1)}\n\nDiff excerpt:\n{diff[:DIFF_CHARS]}"
    )


# -- the reply ------------------------------------------------------------------


def plain_copy(text: str) -> str:
    """Model text as every surface shows it: no em dashes (the model is told so,
    and held to it), and no half of a surrogate pair, which UTF-8 cannot store."""
    text = text.encode("utf-8", "replace").decode()
    return text.strip().replace(" — ", ", ").replace("—", ", ")


def read_reply(content: str) -> dict[str, str] | None:
    """The kept fields of a reply, or ``None`` when it is not the asked-for JSON.

    The provider layer asks for JSON by instruction, not by an API flag, so a
    reply may come fenced or with prose around it on any provider; the shared
    parser takes the object out either way.
    """
    from repowise.core.generation.concept_tree.naming import parse_json_object

    data = parse_json_object(content)
    if not isinstance(data.get("headline"), str):
        return None
    out = {}
    for key in FIELDS:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = plain_copy(value)
    if not out.get("headline"):
        return None
    out["headline"] = out["headline"][:HEADLINE_CHARS]
    return out


# -- the run ------------------------------------------------------------------


def summaries_wanted(repo_path: Path | str) -> bool:
    """Whether summaries run here: the setting on, online, and a model chosen.

    Nobody starts these by hand, so a key that was only found is not used.
    Constructs nothing and never raises: a broken config reads as no model.
    """
    from repowise.core.platform.offline import is_offline
    from repowise.core.providers.llm.registry import provider_available_for_repo
    from repowise.core.providers.llm.resolve import background_model_allowed
    from repowise.core.settings.writers import current

    try:
        if not current(repo_path, "changes.summaries").value:
            return False
        if not background_model_allowed(repo_path):
            return False
    except Exception:
        return False
    return not is_offline() and provider_available_for_repo(repo_path)


def build_provider(repo_path: Path | str, tracker: Any) -> Any:
    """The repo's configured provider and model, its spend recorded on *tracker*."""
    from repowise.core.providers import get_provider
    from repowise.core.providers.llm.resolve import llm_provider_kwargs, resolve_llm

    selection = resolve_llm(repo_path)
    if selection.provider is None:
        return None
    provider = get_provider(selection.provider, **llm_provider_kwargs(selection, repo_path))
    provider._cost_tracker = tracker
    return provider


#: What is kept for a reply that is not the asked-for JSON: the same input is
#: not paid for again, and every reader takes it as no summary.
UNREADABLE: dict[str, str] = {}


async def _ask(provider: Any, text: str) -> dict[str, str] | None:
    """The reply's fields, :data:`UNREADABLE` for an answer that is not the asked-for
    JSON, ``None`` when the call failed (tried again next run)."""
    from repowise.core.providers.llm.base import light_reasoning

    try:
        reply = await provider.generate(
            SYSTEM_PROMPT,
            text,
            max_tokens=MAX_TOKENS,
            temperature=0.2,
            reasoning=light_reasoning(provider),
        )
    except Exception as exc:  # one failed call costs its own change only
        logger.debug("change_summary_failed", error=f"{type(exc).__name__}: {exc}")
        return None
    return read_reply(reply.content) or UNREADABLE


async def _until_quiet(stop: Any) -> None:
    """Wait while an index runs: the store is its own until it finishes."""
    while stop is not None and stop():
        await asyncio.sleep(QUIET_POLL_SECONDS)


async def _keep(session_factory: Any, repo_id: str, row: Any, summary: dict, provider: Any) -> bool:
    """Store one reply as soon as it lands, so a stopped run loses no paid answer."""
    from repowise.core.persistence.crud import keep_change_summary
    from repowise.core.persistence.database import get_session

    try:
        async with get_session(session_factory) as session:
            await keep_change_summary(
                session,
                repo_id,
                row.head_sha,
                PROMPT_VERSION,
                summary,
                provider=str(getattr(provider, "provider_name", "") or ""),
                model=str(getattr(provider, "model_name", "") or ""),
            )
    except Exception as exc:  # a busy store or a twin run's row: the next run reads it
        logger.debug("change_summary_keep_failed", change=row.change_id, error=str(exc))
        return False
    return True


async def _inputs(
    session: Any, repo_id: str, repo_root: Path, rows: Sequence[Any]
) -> list[tuple[Any, str]]:
    """``(row, text)`` per change whose facts could be read; read one at a time
    because they share *session*."""
    from repowise.core.changes.collect import change_structure, file_origins

    out = []
    for row in rows:
        try:
            facts = await change_structure(session, repo_id, repo_root, row)
            files = [f["path"] for f in json.loads(row.files_json or "[]")]
            origins = await file_origins(session, repo_id, files)
            text = await asyncio.to_thread(build_input, repo_root, row, facts, origins)
        except Exception as exc:  # an unreadable change is skipped, and tried again next run
            logger.debug("change_summary_input_failed", change=row.change_id, error=str(exc))
            continue
        out.append((row, text))
    return out


async def summarize_pending(
    session_factory: Any,
    repo_id: str,
    repo_root: Path | str,
    provider: Any,
    *,
    newest: int = NEWEST,
    stop: Any = None,
) -> int:
    """Summarise the newest *newest* changes that have none; returns how many were kept.

    *stop* is a callable: true while an update or init runs. Each call and each
    write waits until it is false, so this run never writes beside an index,
    and each reply is kept as it lands.
    """
    from repowise.core.persistence.crud import changes_without_summary
    from repowise.core.persistence.database import get_session

    root = Path(repo_root)
    async with get_session(session_factory) as session:
        rows = await changes_without_summary(session, repo_id, PROMPT_VERSION, newest=newest)
        work = await _inputs(session, repo_id, root, rows)
    if not work:
        return 0
    gate = asyncio.Semaphore(CONCURRENCY)
    store = asyncio.Lock()  # one writer from this run at a time

    async def one(row: Any, text: str) -> bool:
        async with gate:
            await _until_quiet(stop)
            summary = await _ask(provider, text)
        if summary is None:
            return False
        async with store:
            await _until_quiet(stop)
            return await _keep(session_factory, repo_id, row, summary, provider) and bool(summary)

    tracker = getattr(provider, "_cost_tracker", None)
    scope = tracker.record_as(OPERATION) if tracker is not None else contextlib.nullcontext()
    with scope:
        done = await asyncio.gather(*(one(row, text) for row, text in work))
    return sum(done)


async def summaries_for(
    session: Any, repo_id: str, head_shas: Sequence[str]
) -> dict[str, dict[str, Any]]:
    """``{head_sha: summary}`` kept under the current prompt, for every surface."""
    from repowise.core.persistence.crud import get_change_summaries

    if not head_shas:
        return {}
    return await get_change_summaries(session, repo_id, head_shas, PROMPT_VERSION)


async def start_if_missing(session: Any, repo_id: str, repo_path: Path | str) -> bool:
    """For a surface: start a run when one of the newest changes has no summary.

    What gets an ``init``'s changes summarised when no update has run since.
    One SQL read when every change has one; the spawn runs off the event loop.
    """
    from repowise.core.persistence.crud import changes_without_summary

    if not repo_path:
        return False
    if not await changes_without_summary(session, repo_id, PROMPT_VERSION, newest=NEWEST):
        return False
    return await asyncio.to_thread(start_summaries, repo_path, repo_id, reader=True)


async def start_after_update(session_factory: Any, repo_id: str, repo_path: Path | str) -> int:
    """For an update whose index has committed: start a run when one of the
    newest changes has no summary. Never raises.

    Returns how many changes the started run is asked to summarise, one model
    call each; ``0`` when none was started.
    """
    from repowise.core.persistence.crud import changes_without_summary
    from repowise.core.persistence.database import get_session

    try:
        if not summaries_wanted(repo_path):
            return 0
        async with get_session(session_factory) as session:
            pending = await changes_without_summary(
                session, repo_id, PROMPT_VERSION, newest=NEWEST
            )
    except Exception as exc:
        logger.debug("change_summary_check_failed", error=str(exc))
        return 0
    return len(pending) if pending and start_summaries(repo_path, repo_id) else 0


def background_spend_line(repo_path: Path | str, calls: int) -> str:
    """What an update says about the *calls* it just handed to the background.

    The run spends after the update has printed its own cost, so the update
    names the calls, their estimated price and the setting that stops them.
    """
    from repowise.core.cost_estimator import PageTypePlan, estimate_cost
    from repowise.core.providers.llm.resolve import resolve_llm
    from repowise.core.providers.llm.specs import PROVIDER_SPECS

    price = ""
    with contextlib.suppress(Exception):  # an unread price must not hide the calls
        selection = resolve_llm(repo_path)
        provider, model = selection.provider or "", selection.model or ""
        spec = PROVIDER_SPECS.get(provider)
        if spec is not None and spec.agent:
            price = f" ({spec.note})"
        elif spec is None or not spec.local:  # a local model is free, whatever its name
            plan = PageTypePlan(page_type=OPERATION, count=calls, level=0)
            usd = estimate_cost([plan], provider, model).estimated_cost_usd
            if usd:  # nothing for a model without a known price
                amount = "under $0.01" if usd < 0.01 else f"about ${usd:.2f}"
                price = f", {amount} with {model}"
    count = f"up to {calls} model call{'' if calls == 1 else 's'}"
    return (
        f"Change summaries: {count} in the background{price}, not part of this update's cost. "
        "Turn off: repowise config set changes.summaries false"
    )


def start_summaries(repo_path: Path | str, repo_id: str, *, reader: bool = False) -> bool:
    """Hand summaries to a detached process; never raises.

    An update calls it once its index has committed. ``init`` does not: an
    init that has returned leaves ``wiki.db`` alone (callers archive it at
    once), so the changes it read are summarised by the next update, or when
    a surface first finds them without a summary (*reader*). ``False``
    (nothing started) when summaries do not run here, or one run is already
    going: it reads the window when it starts, so it covers this one.
    """
    try:
        if not summaries_wanted(repo_path):
            return False
        from repowise.core.changes.summary_job import start

        return start(Path(repo_path), repo_id, reader=reader)
    except Exception as exc:
        logger.debug("change_summary_start_failed", error=str(exc))
        return False


__all__ = [
    "FIELDS",
    "NEWEST",
    "PROMPT_VERSION",
    "background_spend_line",
    "build_input",
    "build_provider",
    "read_reply",
    "start_after_update",
    "start_if_missing",
    "start_summaries",
    "summaries_for",
    "summaries_wanted",
    "summarize_pending",
]
