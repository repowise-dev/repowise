"""Change Record response models.

The fields mirror ``repowise.core.changes.record.change_record``, the native
versioned JSON every surface serves. A list row leaves out the file and
commit lists and carries their counts.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_serializer

from repowise.server.schemas.git import CommitHealthFindingResponse
from repowise.server.schemas.history import HealthRollupResponse


class ChangeIdentity(BaseModel):
    """``pr`` | ``change_id`` | ``merge`` | ``commit``, first that applies."""

    kind: str
    value: str


class ChangeAuthor(BaseModel):
    name: str
    email: str


class ChangeFile(BaseModel):
    path: str
    added: int
    deleted: int


class ChangeProvenance(BaseModel):
    """Three-state AI provenance over the change's commits, with its coverage."""

    label: str
    agent_commits: int
    human_attested_commits: int
    unknown_commits: int
    coverage: float | None = None


class ChangeForgeMetadata(BaseModel):
    """Forge facts from a metadata source; ``None`` means unknown."""

    source: str | None = None
    reviewers: list[str] | None = None
    approvals: int | None = None
    labels: list[str] | None = None
    #: A bare key, or `key (type, status): title` when a tracker link is stored.
    linked_issues: list[str] | None = None


class ChangeCategoryBasis(BaseModel):
    """What decided ``category``: ``changelog_fragment``, ``forge_label`` or ``title``."""

    signal: str
    #: The fragment path or label; null for the title.
    value: str | None = None


class ChangeNarrative(BaseModel):
    """A change in plain words, written by the repository's configured model."""

    headline: str
    before_after: str | None = None
    mechanism: str | None = None
    architecture: str | None = None
    watch: str | None = None


class ChangeSummary(BaseModel):
    schema_version: int
    id: str
    identity: ChangeIdentity
    shape: str
    forge: str
    forge_ref: str | None = None
    title: str
    merged_at: str | None = None
    head_sha: str
    author: ChangeAuthor
    commit_count: int
    files_changed: int
    lines_added: int
    lines_deleted: int
    category: str
    # Null while AI attribution is off, or on rows indexed before it.
    provenance: ChangeProvenance | None = None
    #: What the change's commits did to health, the row's lead. Null when
    #: none of them was scanned.
    health: HealthRollupResponse | None = None
    #: Files the change touched that are hotspots now.
    touches_hotspot: int = 0
    #: The model-written headline; null without a configured model or before
    #: the change has been summarised.
    headline: str | None = None


class EvidenceLine(BaseModel):
    """An item's value as a message key and its parameters, for a client to word."""

    key: str
    params: dict[str, Any]


class EvidenceItem(BaseModel):
    """One checklist row: what was found, whether it needs a look, how it is known."""

    kind: str
    label: str
    status: Literal["ok", "attention", "unknown"]
    basis: Literal["measured", "inferred", "declared", "unresolved"]
    value: Any = None
    details: list[dict[str, Any]]
    source: str
    #: ``value`` for a reader (``repowise.core.changes.evidence.item_line``).
    line: EvidenceLine | None = None


class ChangeEvidence(BaseModel):
    """The evidence checklist (``repowise.core.changes.evidence``), versioned."""

    schema_version: int
    change_id: str | None = None
    revspec: str | None = None
    generated_at: str
    index_commit: str | None = None
    items: list[EvidenceItem]


class ChangeHealthFindingResponse(CommitHealthFindingResponse):
    """A finding a change's commit introduced or worsened, with that commit."""

    sha: str


class ChangeHealthResponse(HealthRollupResponse):
    """A change's health rollup plus its worse findings, worst first and
    capped: file, lines, symbol and biomarker, enough for a fix prompt."""

    findings: list[ChangeHealthFindingResponse] = Field(default_factory=list)


class ChangeRecord(ChangeSummary):
    health: ChangeHealthResponse | None = None
    category_basis: ChangeCategoryBasis | None = None
    commits: list[str]
    files: list[ChangeFile]
    metadata: ChangeForgeMetadata
    #: The change in plain words; null without a configured model or before
    #: the change has been summarised.
    summary: ChangeNarrative | None = None
    # Present only when the request asked for it (``?evidence=true``).
    evidence: ChangeEvidence | None = None
    # True when the checklist is still being built; ask again shortly.
    evidence_building: bool = False


class ChangeEvidenceSummary(BaseModel):
    """Status counts of a change's kept checklist; never builds one."""

    generated_at: str
    ok: int
    attention: int
    unknown: int


class ChangeListItem(ChangeSummary):
    # Sent only when the list asked for it (``?evidence=true``) and the change
    # has a kept checklist; absent otherwise, so the default row is unchanged.
    evidence_summary: ChangeEvidenceSummary | None = None

    @model_serializer(mode="wrap")
    def _omit_absent_summary(self, handler):  # no return annotation: keeps the schema
        data = handler(self)
        if self.evidence_summary is None:
            data.pop("evidence_summary", None)
        return data


class ChecklistsBuilt(BaseModel):
    """How many of the changes a list's filters match keep an evidence checklist."""

    built: int
    changes: int


class ChangeListResponse(BaseModel):
    items: list[ChangeListItem]
    total: int
    limit: int
    offset: int
    #: False when ``attribution.enabled`` is off for the repository.
    attribution: bool
    # Sent only with ``?evidence=true``; absent otherwise.
    checklists_built: ChecklistsBuilt | None = None

    @model_serializer(mode="wrap")
    def _omit_absent_count(self, handler):  # no return annotation: keeps the schema
        data = handler(self)
        if self.checklists_built is None:
            data.pop("checklists_built", None)
        return data


def summary_from_record(record: dict) -> ChangeListItem:
    return ChangeListItem(
        **{k: v for k, v in record.items() if k in ChangeSummary.model_fields},
        commit_count=len(record["commits"]),
        headline=(record.get("summary") or {}).get("headline"),
    )


class SuspectsRequest(BaseModel):
    """A symptom and the window to rank the changes merged in."""

    symptom: str = Field("", max_length=20_000)
    files: list[str] = Field([], max_length=50)
    trace: str = Field("", max_length=20_000)
    #: ISO 8601; default 14 days before ``until``.
    since: str | None = None
    #: ISO 8601, when the symptom was seen; default now.
    until: str | None = None
    limit: int = Field(10, ge=1, le=200)


class SuspectSignal(BaseModel):
    rank: int
    evidence: list[str]


class Suspect(BaseModel):
    """One change in reading order; ``signals`` holds each signal that fired."""

    id: str
    ref: str | None = None
    title: str
    merged_at: str | None = None
    category: str
    head_sha: str
    files_changed: int
    provenance: str | None = None
    rank: int
    signals: dict[str, SuspectSignal]


class SuspectsResponse(BaseModel):
    window: dict[str, str]
    candidates: int
    candidates_capped: bool
    #: Changes git could not read; they are ranked on title and files alone.
    texts_missing: int = 0
    symptom_files: list[str] = []
    suspects: list[Suspect]
    note: str


# -- the "since you looked" briefing ---------------------------------------------


class BriefingWindow(BaseModel):
    """``7d`` | ``30d`` | ``since``; ``until`` is the merge time of the newest
    change the window holds (inclusive), or of the repository's newest change
    when the window is empty."""

    kind: str
    since: str | None = None
    until: str | None = None
    #: Keep this and send it back as ``after`` for "since last visit": the
    #: changes stored after it, by identity rather than merge time.
    cursor: str | None = None
    #: The newest change seen at ``after`` is gone (history was rewritten) or
    #: the store was built afresh since: the reader's place is lost.
    history_reset: bool = False
    #: With ``history_reset``: the store was built afresh (a new database, a
    #: full re-index), so the reader's place is lost and the window is every
    #: change merged since ``since``. Without it, ``history_reset`` means
    #: history was rewritten and the window is the changes stored since.
    history_rebuilt: bool = False
    #: Set when indexed history starts after ``since`` (the commit limit, a
    #: young repository): the window really covers ``history_from..until``.
    history_from: str | None = None
    changes: int
    #: Changes that edited production code (by ``code_origin``).
    production_changes: int
    #: Components whose production code or shape changed.
    components_touched: int


class BriefingChange(BaseModel):
    id: str
    #: The change as its forge names it: ``#12``, ``!12`` (GitLab), ``PR 12``
    #: (Azure DevOps), ``CL 12``, or a short sha; null for a row stored before refs.
    ref: str | None = None
    title: str
    #: The change's summary headline, when a model wrote one.
    headline: str | None = None
    merged_at: str | None = None
    #: Production lines this change added and deleted in the theme's component.
    production_lines: int | None = None


class BriefingTheme(BaseModel):
    """One of the window's top-ranked components and the changes behind it."""

    component: str
    title: str | None = None
    #: The directory the component covers, when it was derived from one.
    root: str | None = None
    #: Relative to the window's other components, 0..1.
    score: float
    highlight: bool
    #: Counts behind the score: lines, changes, files_added, links,
    #: dependencies, breaking, visible.
    signals: dict[str, int]
    changes: list[BriefingChange]
    more_changes: int = 0


class BriefingBreakGroup(BaseModel):
    component: str
    title: str | None = None
    count: int


class BriefingStoryChange(BaseModel):
    id: str
    title: str
    ref: str | None = None


class BriefingStory(BaseModel):
    """An area several changes worked on: the scope their titles declare, else
    the folder."""

    title: str
    change_count: int
    #: The first 10 of ``change_count``: those that share a phrase, then the
    #: most production lines.
    changes: list[BriefingStoryChange]
    components: list[str]
    #: Up to 3 folders.
    paths: list[str]
    #: Its share of the window and the phrase its changes share, in one line.
    why: str


class BriefingShape(BaseModel):
    """What the changes read for structure did to the code's shape, measured;
    each row names its change. Counts cover the ``read`` changes only."""

    files: dict[str, int]
    files_added: list[dict[str, Any]]
    dependencies: list[dict[str, Any]]
    links: list[dict[str, Any]]
    #: Every dependency change in the window; ``dependencies`` lists the first 20.
    dependencies_total: int = 0
    #: Every link between components with an added file at either end (each
    #: row's ``component`` is its importer's); ``links`` lists the first 20.
    links_total: int = 0
    #: Changes whose structure was read: every count above is over these, not the window.
    read: int = 0
    #: Read changes whose dependency manifests could not be compared: not measured, not none.
    dependencies_unread: int = 0
    #: Read changes whose links could not be read (no index): not measured, not none.
    links_unread: int = 0


class BriefingRanked(BaseModel):
    component: str
    root: str | None = None
    score: float
    highlight: bool


class BriefingCoverage(BaseModel):
    """How much of the window the ranking read; ``structure_pending`` > 0 while
    the largest changes' structure is still being read."""

    changes: int
    structure_read: int
    structure_pending: int
    #: Changes whose structure could not be read; their facts are unknown.
    structure_failed: int = 0
    summaries: int
    #: Production changes: the ones an interface check is for.
    api_eligible: int = 0
    #: Production changes the compare of the window's two ends covered: all or none.
    api_checked: int = 0
    #: Checked changes with a file parsed at one end only, so not compared.
    api_partial: int = 0
    #: Breaks left out, as a commit that landed no change of the window made them.
    api_outside: int = 0
    #: The compare is still to make; ``structure_pending`` counts it too.
    api_pending: bool = False
    #: Why there is no compare, when there is none to wait for.
    api_reason: str | None = None
    #: Every production file the window changed was compared, and no break left out.
    complete: bool = False


class ChangeBriefingResponse(BaseModel):
    """What changed in a window: ranked themes, shape and what might break, and
    the model's prose over them when a model is configured."""

    window: BriefingWindow
    depth: Literal["plain", "technical"]
    #: Up to 3, largest first; empty when no area stands out.
    stories: list[BriefingStory] = []
    themes: list[BriefingTheme]
    #: Public API the window removed or changed in a way not known to be safe,
    #: measured rows first. Each row adds ``ref`` (its change's forge ref),
    #: ``qualified`` (``Class.method``) and ``certainty`` (``measured`` |
    #: ``uncertain``: an effect on callers the comparison could not settle).
    might_break: list[dict[str, Any]]
    #: Every breaking row in the window; ``might_break`` lists 20 at most,
    #: shared across components and changes.
    might_break_total: int = 0
    #: Every one of those rows by component, most first.
    might_break_groups: list[BriefingBreakGroup] = []
    #: The rows whose certainty is ``measured``.
    might_break_measured: int = 0
    shape: BriefingShape
    #: Changes outside the themes.
    other_changes: int
    #: Every component the window touched, highest score first.
    ranked: list[BriefingRanked]
    #: ``{component: directory}`` for every component of the repository, touched or not.
    roots: dict[str, str] = {}
    coverage: BriefingCoverage
    #: Markdown, written by the repository's model; null until written or without
    #: one. Cites changes as ``[pr-12]``; ``refs`` names each as its forge does.
    #: Its "Shape of the code" and "Might break for you" are written from the
    #: measured facts, never by the model; the latter ends with how many
    #: changes were checked.
    prose: str | None = None
    #: ``{change_id: forge ref}`` for every change the prose cites or the themes
    #: and might_break rows name.
    refs: dict[str, str] = {}
    #: ``ready`` | ``writing`` | ``off`` (no model, offline or switched off) |
    #: ``failed`` (the call failed or its reply was rejected; tried again after
    #: a wait, ``writing`` only once it is) | ``none`` (no changes in the window).
    prose_status: str
