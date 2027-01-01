"""PageGenerator — renders prompts, calls the provider, wraps responses.

PageGenerator is the main orchestration layer. It:
    1. Calls ContextAssembler to build template context from ingestion data.
    2. Renders the Jinja2 user-prompt template.
    3. Calls the provider with the rendered prompt + system prompt constant.
    4. Wraps the response in a GeneratedPage.
    5. Manages concurrency (asyncio.Semaphore) and prompt caching (SHA256).

The level-by-level orchestration of ``generate_all`` lives in
``orchestrate.py``; the per-type ``generate_*`` methods live in ``pertype.py``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import jinja2
import structlog

from repowise.core.ingestion.models import ParsedFile, RepoStructure
from repowise.core.providers.llm.base import BaseProvider, CacheHint, GeneratedResponse

from ..context.evidence import (
    EvidenceItem,
    EvidenceSelection,
    EvidenceSkip,
    select_prompt_evidence,
)
from ..context_assembler import ContextAssembler, FilePageContext
from ..house_vocabulary import cell
from ..languages import sanitize_language_code
from ..mermaid_safety import renderable_mermaid
from ..models import (
    MODEL_PAGE_CONFIDENCE,
    GeneratedPage,
    GenerationConfig,
    compute_page_id,
)
from ..report import reset_house_terms
from ..structural_labels import resolve_structural_labels, structural_page_title
from ..styles import ONBOARDING_PAGE_TYPE, resolve_style
from .flow import FlowPageMixin
from .helpers import _extract_summary, _now_iso, collapse_empty_duplicate_headings
from .pertype import PerTypeGenerationMixin
from .prompts import CORRECTIVE_RETRY_DIRECTIVE, SUPPORTED_LANGUAGES, SYSTEM_PROMPTS
from .reuse import reuse_prior_response
from .steering import apply_steering
from .structural import (
    StructuralRenderMixin,
    register_filters,
)
from .validation import (
    InvalidGeneratedContentError,
    InvalidMermaidError,
    PageShapeError,
    reset_artifact_check_counts,
    validate_generated_response,
)

if TYPE_CHECKING:
    from pathlib import Path as _Path  # noqa: F401

log = structlog.get_logger(__name__)

# Failures that leave a usable page when the re-ask fails too: a diagram that
# will not render (dropped) and a page over its template's shape budget (kept).
_KEPT_AFTER_RETRY = (InvalidMermaidError, PageShapeError)
# An overview or onboarding prompt's size besides its source evidence.
_SYNTHESIS_FRAME_TOKENS = 8000


def _attach_file_provenance(page: GeneratedPage, ctx: FilePageContext) -> None:
    """Surface KG layer + the inputs a file page was synthesised from.

    Reads only already-assembled context (no new work), so it is cheap and
    safe for both the LLM and the deterministic tier-2 path. The frontend
    renders ``layer_name`` as a zoom-out chip and ``sources`` as a "built
    from" provenance list.
    """
    from ...analysis.knowledge_graph import _slugify
    from ..layers import infer_layer

    if ctx.kg_layer_name:
        page.metadata["layer_name"] = ctx.kg_layer_name
        if ctx.kg_layer_role:
            page.metadata["layer_role"] = ctx.kg_layer_role
    else:
        # Guarantee every file page carries a layer so the Architecture tree
        # can group it. When the knowledge graph has no layer, fall back to
        # path-based inference.
        page.metadata["layer_name"] = infer_layer(ctx.file_path, getattr(ctx, "language", None))

    # ``layer_id`` is the join key every consumer groups on, so guarantee it
    # unconditionally. A curated layer_name without an id used to leave the
    # page unjoinable. The id is the stable slug; ``layer_name`` is display
    # text the LLM enrichment pass rewrites, and must never be a grouping key.
    # Derived with kg_curation's own slugify, so a fallback id is byte-identical
    # to the id that pass would mint for the same layer. A near-miss here points
    # a file page at a layer page that does not exist.
    page.metadata["layer_id"] = ctx.kg_layer_id or "layer:{}".format(
        _slugify(str(page.metadata["layer_name"]))
    )

    sources: list[dict[str, str]] = []
    seen: set[str] = set()
    # Direct dependencies are the upstream files this doc draws on.
    for dep in ctx.dependencies[:10]:
        if dep and dep not in seen:
            seen.add(dep)
            sources.append({"path": dep, "kind": "dependency"})
    # Architectural decisions cite their own evidence file.
    for rec in ctx.decision_records[:5]:
        ev = rec.get("evidence_file") or rec.get("source")
        if ev and ev not in seen:
            seen.add(ev)
            sources.append({"path": ev, "kind": "decision"})
    if sources:
        page.metadata["sources"] = sources


@dataclass(frozen=True)
class PriorPage:
    """Snapshot of a previously-generated page used for cross-run reuse.

    Lives in :class:`PageGenerator` keyed by ``page_id``. Reuse happens when
    the freshly rendered page still matches on the *subject* the page
    documents — ``content_hash`` when both sides have one, else the rendered
    prompt's ``source_hash`` under the same ``model_name`` — and the row was
    actually written by a model (``provider_name != 'template'``).

    ``content_hash`` is the preferred reuse key when both sides have one: it
    stays stable across runs even when the rendered prompt drifts (RAG
    context is rebuilt and populated concurrently each run, so ``source_hash``
    alone almost never matches on a reindex — the defect that made every full
    run re-bill every page, issue #1089). Structural pages compute theirs in
    :meth:`StructuralRenderMixin._structural_content_hash`; model pages
    compute it from their subject material (see
    :func:`.reuse.model_reuse_key`).
    """

    source_hash: str
    model_name: str
    content: str
    digest: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    content_hash: str = ""
    #: The stored page's metadata, for facts a reused page must carry forward.
    metadata: Mapping[str, Any] = field(default_factory=dict)
    #: Persisted ``provider_name``. A row stamped ``template`` was never
    #: written by a model — a keyless stub, or a stub a failed provider call
    #: left behind — so it must never be reused as if it were prose.
    provider_name: str = ""
    #: Persisted ``freshness_status``. A ``tombstone`` row is kept for its
    #: inbound links, not served as a page.
    freshness_status: str = ""
    #: Persisted ``summary``: what a later run reads for a page it does not
    #: rewrite when the vector store holds none (a keyless index embeds nothing).
    summary: str = ""
    #: Persisted ``title``: the name other pages call this one by.
    title: str = ""
    #: Persisted ``updated_at`` (ISO-8601 UTC): when the text was written. A
    #: page that reuses the text keeps the date.
    updated_at: str = ""


class PageGenerator(PerTypeGenerationMixin, FlowPageMixin, StructuralRenderMixin):
    """Generate wiki pages by rendering prompts and calling an LLM provider.

    Args:
        provider:   Any BaseProvider implementation.
        assembler:  ContextAssembler instance.
        config:     GenerationConfig controlling budget, concurrency, caching.
        jinja_env:  Optional Jinja2 Environment (defaults to FileSystemLoader
                    pointing at the templates/ directory next to this package).
    """

    def __init__(
        self,
        provider: BaseProvider,
        assembler: ContextAssembler,
        config: GenerationConfig,
        jinja_env: jinja2.Environment | None = None,
        vector_store: Any | None = None,
        language: str | None = None,
        prior_pages: dict[str, PriorPage] | None = None,
        repo_path: Path | str | None = None,
    ) -> None:
        self._provider = provider
        self._assembler = assembler
        # Material budgets follow the window the model runs with; a local
        # model's is small (see GenerationConfig.material_budget). The
        # assembler sizes module material, so it takes the same window.
        self._config = config.with_provider_window(provider)
        assembler.use_context_window(self._config.context_window)
        self._vector_store = vector_store
        # Output language: explicit arg wins, else the config's, else English.
        self._language = language if language is not None else getattr(config, "language", "en")
        # Resolve the wiki style once ("comprehensive" by default). ``repo_path``
        # lets a user-defined ``.repowise/styles/<name>`` style resolve (Phase 5).
        self._style = resolve_style(getattr(config, "wiki_style", None), repo_path=repo_path)
        self._cache: dict[str, GeneratedResponse] = {}
        # Map of page_id → PriorPage from previous generation runs. When the
        # rendered prompt's source_hash matches the prior page's hash AND the
        # model is the same, the LLM call is skipped and the prior content is
        # reused. Wired by the orchestrator from the persisted wiki_pages
        # table.
        self._prior_pages: dict[str, PriorPage] = prior_pages or {}
        self._reuse_count: int = 0
        # Pages whose vectors failed to land this run. Read by callers after
        # ``generate_all``: a failed embed leaves semantic search without
        # them, which a run must not report as healthy.
        self.embed_failed_pages: int = 0
        # Pages the embedder refuses the text of: only full-text search finds them.
        self.embed_refused_pages: int = 0
        # Pages whose generation raised, so none was returned for them. Read by
        # callers after ``generate_all``: an earlier version of one is out of date.
        self.failed_page_ids: list[str] = []
        # The class of the first exception that failed an embed: which kind
        # of failure it was, never its message.
        self.embed_error_type: str | None = None
        # The JobSystem checkpoint this run created, so a caller reads this
        # run's failures rather than guessing from the jobs directory.
        self.last_job_id: str | None = None
        # This run's page selection, so a caller can report the file pages it
        # meant to write next to the ones it wrote.
        self.selection: Any = None
        # Per-template structural fingerprints, lazily computed; every input
        # they fold is fixed for the generator's lifetime. Keyed by template
        # name because each structural page type folds its own template source.
        # See StructuralRenderMixin._structural_fingerprint.
        self._structural_fingerprints: dict[str, str] = {}

        if jinja_env is None:
            templates_dir = Path(__file__).parent.parent / "templates"
            # A custom style may ship its own templates/ dir (Layer 2). Resolve it
            # first via ChoiceLoader, falling back to the built-in templates for any
            # page type the style does not override.
            if self._style.template_dir is not None:
                loader: jinja2.BaseLoader = jinja2.ChoiceLoader(
                    [
                        jinja2.FileSystemLoader(str(self._style.template_dir)),
                        jinja2.FileSystemLoader(str(templates_dir)),
                    ]
                )
            else:
                loader = jinja2.FileSystemLoader(str(templates_dir))
            jinja_env = jinja2.Environment(
                loader=loader,
                undefined=jinja2.StrictUndefined,
                autoescape=False,
            )
        self._jinja_env = jinja_env
        # Registered on whatever env we ended up with (including one a caller
        # injected), since deterministic templates depend on it.
        register_filters(self._jinja_env)
        # A pipe ends a table cell wherever it appears, and a deterministic
        # template interpolates the repository's own prose — which routinely
        # quotes a shell pipeline. Without this every column to the right of
        # one shifts.
        self._jinja_env.filters.setdefault("table_cell", cell)
        # Fixed copy for the deterministic templates, in the configured
        # language. A global rather than a per-render kwarg because every
        # structural render path would otherwise have to remember to pass it,
        # and under StrictUndefined the one that forgot would raise. Assigned,
        # not setdefault-ed: an env handed to two generators must end up with
        # the language of the one rendering through it.
        self._jinja_env.globals["labels"] = resolve_structural_labels(self._language)

    # ------------------------------------------------------------------
    # generate_all — orchestration (delegates to orchestrate.py)
    # ------------------------------------------------------------------

    async def generate_all(
        self,
        parsed_files: list[ParsedFile],
        source_map: dict[str, bytes],
        graph_builder: Any,  # GraphBuilder
        repo_structure: RepoStructure,
        repo_name: str,
        job_system: Any | None = None,  # JobSystem | None
        on_page_done: Callable[[str], None] | None = None,
        on_total_known: Callable[[int], None] | None = None,
        on_subphase: Callable[[str, int | None], None] | None = None,
        git_meta_map: dict[str, dict] | None = None,
        resume: bool = False,
        repo_path: Path | str | None = None,
        dead_code_report: Any | None = None,
        decision_report: Any | None = None,
        external_systems: list[dict] | None = None,
        on_page_ready: Callable[[GeneratedPage], None] | None = None,
        kg_modules: list[dict] | None = None,
        kg_data: dict | None = None,
        only_page_ids: set[str] | None = None,
        preserved_page_ids: set[str] | None = None,
        timings: Any | None = None,
        on_warning: Callable[[str], None] | None = None,
        persisted_page_ids: set[str] | None = None,
        kept_page_ids: Collection[str] = (),
        on_embed: Callable[[int, bool], None] | None = None,
    ) -> list[GeneratedPage]:
        """Generate all wiki pages for a repository.

        Runs generation in ordered levels. Each level's pages are generated
        concurrently (up to config.max_concurrency). Failures within a level
        are logged but do not abort the remaining levels.

        When ``only_page_ids`` is set, every level emits only the pages whose
        id is in the set. The whole repository is still parsed and its graph
        built, so a repo-wide page (overview, architecture, a module) that IS
        requested is generated from the complete view rather than a truncated
        one. This is the scoped-generation primitive behind ``repowise
        generate`` and the fix for callers that used to regenerate ten
        repo-wide pages as a side effect of asking for one file page.

        ``preserved_page_ids`` is an out-parameter: a ``resume`` run adds to it
        every page id it skipped because a prior run already produced it. The
        caller hands the set to persistence, which must not sweep those ids as
        stale. Harmless to pass on a non-resume run (nothing is skipped for that
        reason, so nothing is added); None when the caller has no use for it.

        ``kept_page_ids`` are stored pages this run must leave as they are. They
        are skipped, and reported in ``preserved_page_ids``, as on a resume.

        ``persisted_page_ids`` is the set of ids that already have a stored
        page row. On ``resume`` a page counts as done only when it is in both
        this set and the vector store; None trusts the vector store alone.

        ``timings`` is the run's shared ``PhaseTimings`` table. Generation
        records its per-level and checkpoint spans into it so they report
        beside the top-level phases; None disables those spans.

        ``on_embed(count, finished)`` brackets each batched embed of ``count``
        pages, so a display can show embedding as its own step.
        """
        from .orchestrate import run_generate_all

        # The artifact-check tallies are per run, and a long-lived process
        # generates more than once.  Reset so the report's denominator counts
        # this run's responses rather than every response since start-up.
        reset_artifact_check_counts()
        # Same reason, and it matters more here: a run that never reaches the
        # onboarding level would otherwise report the previous run's
        # vocabulary as its own.
        reset_house_terms()
        self.embed_failed_pages = 0
        self.embed_refused_pages = 0
        self.failed_page_ids = []
        self.embed_error_type = None
        self.last_job_id = None
        self.selection = None

        return await run_generate_all(
            self,
            parsed_files=parsed_files,
            source_map=source_map,
            graph_builder=graph_builder,
            repo_structure=repo_structure,
            repo_name=repo_name,
            job_system=job_system,
            on_page_done=on_page_done,
            on_total_known=on_total_known,
            on_subphase=on_subphase,
            git_meta_map=git_meta_map,
            resume=resume,
            repo_path=repo_path,
            dead_code_report=dead_code_report,
            decision_report=decision_report,
            external_systems=external_systems,
            on_page_ready=on_page_ready,
            kg_modules=kg_modules,
            kg_data=kg_data,
            only_page_ids=only_page_ids,
            preserved_page_ids=preserved_page_ids,
            kept_page_ids=kept_page_ids,
            timings=timings,
            on_warning=on_warning,
            persisted_page_ids=persisted_page_ids,
            on_embed=on_embed,
        )

    # ------------------------------------------------------------------
    # File-page generation (LLM + deterministic tier-2)
    # ------------------------------------------------------------------

    async def _render_file_page(self, parsed: ParsedFile, ctx: FilePageContext) -> GeneratedPage:
        """Render a file page from structure. The only renderer for this type.

        Built straight from the assembled context via a Jinja template: no
        provider call, no tokens, and no hallucination check, because every
        statement on the page came from the parse, the import graph or git.
        The level runner embeds it for search like any other page.

        ``async`` with nothing awaited: the level runner gathers a list of
        page coroutines, and keeping this one shaped like the rest is cheaper
        than teaching that runner about two kinds of item.
        """
        page = self._structural_page(
            page_type="file_page",
            target_path=parsed.file_info.path,
            title=structural_page_title(self._language, "file_page", parsed.file_info.path),
            template="file_page.j2",
            subject_hash=parsed.content_hash or "",
            ctx=ctx,
        )
        # _render_page extracts the summary skipping a metadata preamble the
        # file template does not emit; keep this type's original extraction.
        page.summary = _extract_summary(page.content)
        _attach_file_provenance(page, ctx)
        # Embedded for search, not rendered (see file_page.j2).
        if ctx.file_vocabulary:
            # Local: persistence pulls SQLAlchemy into every parse worker.
            from repowise.core.persistence.vector_store import FILE_VOCABULARY_KEY

            page.metadata[FILE_VOCABULARY_KEY] = ctx.file_vocabulary
        return page

    # ------------------------------------------------------------------
    # Provider call + page assembly
    # ------------------------------------------------------------------

    async def _call_provider(
        self,
        page_type: str,
        user_prompt: str,
        request_id: str,
        target_path: str | None = None,
        source_salt: str = "",
        reuse_content_hash: str = "",
    ) -> GeneratedResponse:
        """Call the provider with caching, optionally prefixing a language instruction.

        *source_salt* is folded into the source_hash used for cross-run reuse
        without changing the prompt sent to the model. Onboarding pages pass a
        generation-version salt so a builder/template upgrade forces a one-time
        regen even when the rendered prompt is byte-identical. Empty for every
        other page type, so their reuse hashes are unchanged.

        *reuse_content_hash* is the stable subject digest this page's prose is
        keyed on (issue #1089). When the caller provides one, the persistent
        reuse gate prefers it over ``source_hash``: the prompt drifts run to
        run (RAG context is rebuilt concurrently), so a source-hash-only gate
        re-billed every page on every full run, while the subject digest stays
        put for an unchanged file/group/repo. When the prior row was never
        actually written by a model (``provider_name == 'template'`` — a
        keyless stub, or a stub left by a failed provider call), it is never
        reused: copying a placeholder over a placeholder would keep the page
        unwritten forever and hide the failure from ``repowise generate``.

        A one-shot steering instruction (issue #2289) is applied here rather
        than at each caller, because every model-written page type reaches the
        provider through this method and the instruction is keyed on the page id
        this call already resolves. It is appended to the prompt and folded
        into the reuse digest together, so a steered request never returns the
        body the reader just asked to replace.
        """
        user_prompt, reuse_content_hash = apply_steering(
            self._config.steering,
            page_type=page_type,
            target_path=target_path,
            user_prompt=user_prompt,
            reuse_content_hash=reuse_content_hash,
        )
        # Persistent cross-run cache: if the page exists from a prior run, was
        # produced by the same model, and still matches on its subject, reuse
        # the stored content without an LLM call.
        if self._config.cache_enabled and target_path is not None:
            prior = self._prior_pages.get(compute_page_id(page_type, target_path))
            # The overview can name a removed symbol even when its map and
            # summaries hash the same. Other pages have their own evidence
            # keys and may still be reusable after a cascade.
            if page_type == "repo_overview" and prior and prior.freshness_status == "stale":
                prior = None
            reused = reuse_prior_response(
                prior,
                model_name=self._provider.model_name,
                reuse_content_hash=reuse_content_hash,
                prompt=user_prompt + source_salt,
            )
            if reused is not None:
                self._reuse_count += 1
                log.debug(
                    "page_cache.persistent_hit",
                    page_type=page_type,
                    target_path=target_path,
                    key="subject" if reuse_content_hash else "prompt",
                )
                return reused

        key = self._compute_cache_key(page_type, user_prompt)
        if self._config.cache_enabled and key in self._cache:
            log.debug("Cache hit", page_type=page_type, key=key[:8])
            return self._cache[key]

        system_prompt = self._build_system_prompt(page_type)

        # The same system prompt is reused for every page of a given type, so
        # mark it as cacheable. Providers without server-side prompt caching
        # ignore the hint safely.
        cache_hints: tuple[CacheHint, ...] = (
            (CacheHint(segment="system"),) if self._config.cache_enabled else ()
        )

        response = await self._provider.generate(
            system_prompt,
            user_prompt,
            max_tokens=self._config.max_tokens,
            temperature=self._config.temperature,
            request_id=request_id,
            reasoning=self._config.reasoning,
            cache_hints=cache_hints,
        )
        try:
            validate_generated_response(response, page_type)
        except InvalidGeneratedContentError as first_failure:
            # One corrective re-ask. Without it a single banned phrase anywhere
            # in a finished page discards the whole thing with the tokens
            # already spent, and the only recovery is --resume regenerating it
            # from scratch. The re-ask names the rule that was broken, because
            # a blind retry at the same temperature tends to reproduce the
            # sentence that failed.
            if not first_failure.retryable:
                raise
            log.warning(
                "page_generation.retrying_after_validation_failure",
                page_type=page_type,
                target_path=target_path,
                reason=str(first_failure),
            )
            discarded = response
            response = await self._provider.generate(
                system_prompt,
                self._corrective_prompt(user_prompt, first_failure),
                max_tokens=self._config.max_tokens,
                temperature=self._config.temperature,
                request_id=request_id,
                reasoning=self._config.reasoning,
                cache_hints=cache_hints,
            )
            # A second failure raises, so the caller's stub-fallback path is
            # reached exactly as it was before the retry existed. A page lost
            # only to a diagram or to its shape rules is kept (without the
            # diagram): the retry when its own failure is one of those, else
            # the first attempt when that one was. The final check leaves the
            # shape rules out, since they have had their retry. The retry's
            # token counts stay either way; both were billed.
            try:
                validate_generated_response(response, page_type)
            except InvalidGeneratedContentError as second_failure:
                if isinstance(second_failure, _KEPT_AFTER_RETRY):
                    salvage = response
                elif isinstance(first_failure, _KEPT_AFTER_RETRY):
                    salvage = discarded
                else:
                    raise
                response = replace(response, content=renderable_mermaid(salvage.content))
                validate_generated_response(response)
            # The discarded attempt was billed. Carrying its tokens forward is
            # what keeps the run report's totals equal to what the provider
            # actually charged for; the page itself is the retry's content.
            # ``self_repair`` fills the report row of the same name, which
            # distinguishes a page that needed a second attempt from one that
            # was lost — the artifact tallies alone cannot tell them apart.
            response = replace(
                response,
                input_tokens=response.input_tokens + discarded.input_tokens,
                output_tokens=response.output_tokens + discarded.output_tokens,
                cached_tokens=response.cached_tokens + discarded.cached_tokens,
                usage={**response.usage, "self_repair": True},
            )

        if self._config.cache_enabled:
            self._cache[key] = response

        return response

    @staticmethod
    def _corrective_prompt(user_prompt: str, failure: InvalidGeneratedContentError) -> str:
        """The original request plus a note naming what the last attempt broke."""
        return f"{user_prompt}\n\n{CORRECTIVE_RETRY_DIRECTIVE.format(reason=failure.retry_hint)}"

    def _build_system_prompt(self, page_type: str) -> str:
        base_system = SYSTEM_PROMPTS[page_type]
        # Wiki style: append the style's framing note. Constant per run (per page
        # type), so prefix caching still holds. Inert for the default style.
        base_system = base_system + self._style.system_prompt_suffix(
            is_onboarding=page_type == ONBOARDING_PAGE_TYPE
        )
        # Sanitized before it reaches the prompt: user-supplied config must not be
        # able to inject newlines or extra instructions here. Shared with the
        # structural-label lookup so both paths agree on what " DE " means.
        lang_code = sanitize_language_code(self._language)
        if lang_code not in SUPPORTED_LANGUAGES:
            if lang_code != "en":
                log.warning("unknown_language_code", code=lang_code, fallback="en")
            lang_code = "en"
        if lang_code == "en":
            return base_system
        lang_name = SUPPORTED_LANGUAGES[lang_code]
        instruction = (
            f"Generate all documentation content in {lang_name}. "
            "Keep all code, file paths, and symbol names in their original form. "
            "Do not translate them.\n\n"
        )
        return instruction + base_system

    def _compute_cache_key(self, page_type: str, user_prompt: str) -> str:
        """Return SHA256(model + language + style + page_type + user_prompt) as cache key.

        The style fingerprint is already embedded in ``user_prompt`` for active
        styles, but include it explicitly so the in-memory cache never collides
        across styles even if a future change moves the directive out of the prompt
        body.
        """
        raw = (
            f"{self._provider.model_name}:{self._language}:"
            f"{self._style.fingerprint}:{page_type}:{user_prompt}"
        )
        return hashlib.sha256(raw.encode()).hexdigest()

    def _build_generated_page(
        self,
        page_type: str,
        target_path: str,
        title: str,
        response: GeneratedResponse,
        source_hash: str,
        level: int,
        content_hash: str = "",
    ) -> GeneratedPage:
        """Wrap a GeneratedResponse in a GeneratedPage."""
        now = _now_iso()
        # One pass over every model-written page: a heading the model emitted
        # twice with an empty section between the copies is one heading.
        content = collapse_empty_duplicate_headings(response.content)
        page = GeneratedPage(
            page_id=compute_page_id(page_type, target_path),
            page_type=page_type,
            title=title,
            content=content,
            summary=_extract_summary(content),
            source_hash=source_hash,
            model_name=self._provider.model_name,
            provider_name=self._provider.provider_name,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            cached_tokens=response.cached_tokens,
            generation_level=level,
            target_path=target_path,
            created_at=now,
            updated_at=now,
            content_hash=content_hash,
            # A model wrote this from assembled material: grounded in it and
            # checked against it, but a summary of the code rather than an
            # extraction from it. Not the claim a template page makes.
            confidence=MODEL_PAGE_CONFIDENCE,
        )
        # Record the effective style as page provenance (D10). Every built-in
        # style is active; only a voiceless spec leaves no record.
        if self._style.is_active:
            page.metadata["style"] = self._style.name
        # Keep the completion boundary visible after persistence. A successful
        # page normally ends with ``end_turn``; retaining both forms makes an
        # adapter-specific termination diagnosable without changing the shared
        # page schema.
        if response.stop_reason is not None:
            page.metadata["stop_reason"] = response.stop_reason
        if response.provider_stop_reason is not None:
            page.metadata["provider_stop_reason"] = response.provider_stop_reason
        # Content came back verbatim from the prior run's persisted page:
        # downstream (embedding) uses this to skip work whose output already
        # exists byte-identically.
        if response.usage.get("reused_from_prior_run"):
            page.metadata["reused_from_prior_run"] = True
            prior = self._prior_pages.get(page.page_id)
            if prior is not None and prior.updated_at:
                page.updated_at = prior.updated_at
        # A first attempt was rejected and the re-ask produced this page. Feeds
        # the report's "Self-repaired pages" row, so a run says how often the
        # backstop was load-bearing instead of only how often it failed.
        if response.usage.get("self_repair"):
            page.metadata["self_repair"] = True
        return page

    def _render(
        self,
        template_name: str,
        *,
        style_prefix: bool = True,
        word_budget: tuple[int, int] | None = None,
        **kwargs: Any,
    ) -> str:
        """Render a Jinja2 template with the given kwargs.

        For LLM *prompts* (the default), the active wiki style's directive is
        prepended so the model adjusts its voice and — critically — the directive
        becomes part of the rendered text that ``source_hash`` is computed over, so
        a style change invalidates the cache and regenerates the page on update.

        ``style_prefix=False`` is for deterministic templates whose render output is
        the page *content* itself (tier-2 file pages), not a prompt — those must not
        carry a style directive.

        ``word_budget`` is the page's ``(lo, hi)`` prose range. The default style
        states it in its prefix; the template sees ``style_states_length`` and
        leaves its own length line out when that is true, so a page never gets
        two ranges and the other styles keep their own density.
        """
        is_onboarding = template_name.startswith("onboarding/")
        template = self._jinja_env.get_template(template_name)
        body = template.render(
            style_states_length=style_prefix
            and word_budget is not None
            and self._style.states_length(is_onboarding=is_onboarding),
            **kwargs,
        )
        if not style_prefix:
            return body
        prefix = self._style.user_prompt_prefix(
            is_onboarding=is_onboarding, word_budget=word_budget
        )
        return prefix + body if prefix else body

    def _append_source_evidence(
        self,
        user_prompt: str,
        page_key: str,
        source_map: dict[str, bytes],
        *,
        parsed_files: Sequence[ParsedFile] = (),
        references: Sequence[str] = (),
    ) -> tuple[str, EvidenceSelection]:
        """Append bounded repository evidence and report every selection decision."""
        selection = self._select_source_evidence(
            page_key,
            source_map,
            parsed_files=parsed_files,
            references=references,
        )
        prompt = user_prompt + selection.rendered if selection.rendered else user_prompt
        return prompt, selection

    def _select_source_evidence(
        self,
        page_key: str,
        source_map: dict[str, bytes],
        *,
        parsed_files: Sequence[ParsedFile] = (),
        references: Sequence[str] = (),
    ) -> EvidenceSelection:
        """Select bounded repository evidence and log every decision."""
        configured = self._config.source_evidence_files.get(page_key, ())
        evidence = self._config.source_evidence_token_budget
        token_budget = self._config.material_budget(evidence, evidence + _SYNTHESIS_FRAME_TOKENS)
        selection = select_prompt_evidence(
            source_map,
            configured,
            token_budget=token_budget,
            parsed_files=parsed_files,
            references=references,
        )
        if selection.included:
            log.info(
                "source_evidence.selected",
                page_key=page_key,
                paths=[item.path for item in selection.included],
                estimated_tokens=selection.estimated_tokens,
                token_budget=token_budget,
            )
        if selection.skipped:
            log.warning(
                "source_evidence.skipped",
                page_key=page_key,
                skipped=[{"path": item.path, "reason": item.reason} for item in selection.skipped],
            )
        return selection

    def _disabled_source_evidence(
        self,
        page_key: str,
        reason: str,
        references: Sequence[str] = (),
    ) -> EvidenceSelection:
        """Report repository evidence that a non-model path cannot consume."""
        configured_skips = tuple(
            EvidenceSkip(path, reason)
            for path in self._config.source_evidence_files.get(page_key, ())
        )
        reference_skips = tuple(EvidenceSkip(str(reference), reason) for reference in references)
        skipped = configured_skips + reference_skips
        selection = EvidenceSelection(skipped=skipped)
        if skipped:
            log.warning(
                "source_evidence.skipped",
                page_key=page_key,
                skipped=[{"path": item.path, "reason": item.reason} for item in skipped],
            )
        return selection

    def _attach_source_evidence(
        self,
        page: GeneratedPage,
        page_key: str,
        selection: EvidenceSelection,
    ) -> GeneratedPage:
        """Persist evidence provenance on a generated or fallback page."""
        if not selection.included and not selection.skipped:
            return page
        page.metadata["source_evidence"] = {
            "page_key": page_key,
            "token_budget": self._config.source_evidence_token_budget,
            "estimated_tokens": selection.estimated_tokens,
            "included": [self._source_evidence_metadata(item) for item in selection.included],
            "skipped": [{"path": item.path, "reason": item.reason} for item in selection.skipped],
        }
        return page

    @staticmethod
    def _source_evidence_metadata(item: EvidenceItem) -> dict[str, object]:
        """Keep configured-file metadata stable while identifying exact excerpts."""
        metadata: dict[str, object] = {"path": item.path, "truncated": item.truncated}
        if item.symbol is not None:
            metadata.update(
                symbol=item.symbol,
                start_line=item.start_line,
                end_line=item.end_line,
            )
        return metadata
