"""Select a bounded stale template batch from the generator's native census."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from types import SimpleNamespace
from typing import Any

from .. import onboarding
from ..interlinking import LinkIndex
from ..models import compute_page_id
from ..related_pages import attach_related_pages
from ..scope import selection_page_ids
from ..structural_labels import structural_page_title
from . import levels
from .reuse import files_digest

RENDER_REVISION = "render_revision"
_FILE_TYPES = {"file_page", "symbol_spotlight", "api_contract", "infra_page"}


def _module_subjects(run: Any, candidates: set[str]) -> dict[str, set[str]]:
    heads = levels._heads(run.sel_module_groups)
    subjects = {}
    for group in run.sel_module_groups:
        pid = compute_page_id("module_page", group.key)
        material = set(getattr(group, "context_paths", ()) or group.file_paths)
        contexts = [run.file_page_contexts[path] for path in material
                    if path in run.file_page_contexts]
        has_parts = bool(getattr(group, "is_rollup", False) or
                         levels._part_pages(group, run.sel_module_groups, heads))
        if not contexts or levels._is_empty_module(contexts, has_parts):
            candidates.discard(pid)
        subjects[pid] = material
    return subjects


async def _render_census(run: Any) -> tuple[set[str], dict[str, set[str]]]:
    candidates = selection_page_ids(run.selection, run.repo_name)
    await levels.assemble_file_contexts(run)
    subjects = _module_subjects(run, candidates)
    subjects.update({compute_page_id("scc_page", key): set(members)
                     for key, members in run.sel_scc_groups})
    if run.config.file_pages_only:
        candidates = {pid for pid in candidates if pid.split(":", 1)[0] in _FILE_TYPES}
    else:
        for plan in run.flow_plans():
            candidates.add(plan.page_id)
            subjects[plan.page_id] = set(plan.files)
        if run.config.enable_onboarding:
            specs = onboarding.iter_specs()
            signals = await levels._onboarding_signals(run, specs)
            for spec in specs:
                if spec.build_context(signals) is not None:
                    candidates.add(compute_page_id("onboarding", onboarding.target_path(spec.slot)))
    if run.only_page_ids is not None:
        candidates &= run.only_page_ids
    return candidates, subjects


def _renderer_revision(run: Any) -> str:
    from ...repo_config import config_dependency_fingerprints

    templates = _template_fingerprints(run)
    generation = (
        config_dependency_fingerprints(run.repo_path)["generation"] if run.repo_path else ""
    )
    return hashlib.sha256("\x00".join(
        [generation, onboarding.ONBOARDING_GENERATION_VERSION, *templates]
    ).encode()).hexdigest()


def _template_fingerprints(run: Any) -> list[str]:
    templates = ["file_page.j2", "symbol_spotlight.j2", "api_contract.j2",
                 "infra_page.j2", "scc_page.j2", "stub/module_page.j2",
                 "stub/repo_overview.j2", "stub/flow_page.j2"]
    templates.extend(f"stub/onboarding/{spec.template}" for spec in onboarding.iter_specs())
    return [run.gen._structural_fingerprint(template) for template in templates]


def _subject_paths(pid: str, subjects: dict[str, set[str]], all_paths: set[str]) -> set[str]:
    if pid in subjects:
        return subjects[pid]
    kind, target = pid.split(":", 1)
    return {target.split("::", 1)[0]} if kind in _FILE_TYPES else all_paths


def _stale_priority(
    prior: Any, revision: dict, source_changed: bool, template_changed: bool = False
) -> bool | None:
    """None preserves a current/model page; False puts changed sources first."""
    if prior is None:
        return not source_changed
    if prior.provider_name != "template":
        return None
    previous = prior.metadata.get(RENDER_REVISION, {})
    if prior.freshness_status == "fresh":
        if previous == revision:
            return None
        if not previous and not template_changed and not source_changed:
            # A page rendered outside a budget run stores no record, so there is
            # nothing to compare against. Its absence says how the page was
            # written, not that its subject changed; reading it as stale marked
            # the whole template wiki stale after every init or plain update.
            # A changed source still refreshes it.
            return None
    source_changed = source_changed or (bool(previous) and previous.get("source") != revision["source"])
    source_changed = source_changed or (bool(previous) and previous.get("facts") != revision["facts"])
    return not source_changed


def _fact_digests(run: Any) -> dict[str, str]:
    """Version structural facts as well as source; prior prose is not a fact."""
    digests = {}
    for path in run.source_map:
        context = run.file_page_contexts.get(path)
        facts = asdict(context) if context is not None else {}
        facts.pop("rag_context", None)
        facts.pop("dependency_summaries", None)
        facts["git_metadata"] = (run.git_meta_map or {}).get(path)
        digests[path] = hashlib.sha256(json.dumps(
            facts, sort_keys=True, separators=(",", ":"), default=str,
        ).encode()).hexdigest()
    return digests


def _record_plan(run: Any, candidates: set[str], stale: list, budget: int) -> None:
    prior_pages = run.gen._prior_pages
    selected = {pid for _, pid in sorted(stale)[:budget]}
    run.only_page_ids = selected
    run.gen.render_selected_ids = selected
    run.gen.render_backlog = len(stale) - len(selected)
    run.gen.render_page_ids = candidates | {
        pid for pid, prior in prior_pages.items()
        if prior is not None and prior.provider_name != "template"
    }
    run.gen.render_stale_ids = {pid for _, pid in stale}
    for pid in candidates:
        prior_pages.setdefault(pid, None)
    members = {compute_page_id("module_page", group.key): list(group.file_paths)
               for group in run.sel_module_groups}
    titles = {compute_page_id("module_page", group.key): group.display
              for group in run.sel_module_groups}
    links = []
    for pid in sorted(candidates):
        kind, target = pid.split(":", 1)
        prior = prior_pages.get(pid)
        if prior is not None and prior.provider_name != "template":
            title = prior.title or target
        elif kind in _FILE_TYPES:
            title = structural_page_title(run.gen._language, kind, target)
        else:
            title = titles.get(pid, target)
        links.append(SimpleNamespace(
            page_id=pid, page_type=kind, target_path=target, title=title,
            metadata={"file_paths": members.get(pid, [])},
        ))
    run.render_link_index = LinkIndex.build(links, run.parsed_files)
    run.render_link_index.add_prior_page_ids(prior_pages)
    attach_related_pages(links, import_edges=run._file_import_edges(),
                         git_meta_map=run.git_meta_map, module_groups=run.sel_module_groups,
                         pagerank=run.pagerank, prior_page_ids=prior_pages)
    run.render_related_pages = {page.page_id: page.metadata.get("related_pages", [])
                                for page in links}
    if run.render_stats is not None:
        run.render_stats["render_stale_ids"] = run.gen.render_stale_ids


async def select_render_batch(
    run: Any, budget: int, changed_paths: set[str], *, template_changed: bool = False
) -> None:
    """Keep current pages and select changed subjects before renderer-only work."""
    candidates, subjects = await _render_census(run)
    renderer = _renderer_revision(run)
    all_paths = set(run.source_map)
    run.render_revisions = {}
    source_digests: dict[frozenset[str], str] = {}
    facts = _fact_digests(run)
    stale = []
    for pid in sorted(candidates):
        paths = _subject_paths(pid, subjects, all_paths)
        subject = frozenset(paths)
        if subject not in source_digests:
            source_digests[subject] = hashlib.sha256(
                files_digest(paths, run.source_map).encode()
            ).hexdigest()
        revision = {"renderer": renderer, "source": source_digests[subject],
                    "facts": hashlib.sha256("\x00".join(
                        facts.get(path, "") for path in sorted(paths)
                    ).encode()).hexdigest()}
        run.render_revisions[pid] = revision
        priority = _stale_priority(
            run.gen._prior_pages.get(pid), revision, bool(paths & changed_paths),
            template_changed=template_changed,
        )
        if priority is not None:
            stale.append((priority, pid))
    _record_plan(run, candidates, stale, budget)
