"""``GET .../run-view``: mirrors :mod:`repowise.core.workspace.run_view`."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel


class RunViewEvidence(BaseModel):
    #: None for a file at the workspace root, above its repositories.
    repo: str | None
    file: str
    line: int | None
    says: str


class RunViewNode(BaseModel):
    id: str
    kind: Literal[
        "app", "worker", "job", "client", "gateway", "topic", "store", "outside", "unplaced"
    ]
    #: One of ``repowise.core.workspace.part_kinds.PART_KINDS``, the words of a
    #: system-graph node's ``kind``: what a store holds, or what a program is.
    part_kind: str = "service"
    name: str
    #: The repository its code is in; None for topics, stores, outside systems and
    #: images that were not placed.
    repo: str | None
    #: Every repository it was read from.
    repos: list[str]
    #: The system-graph node its code belongs to.
    service_id: str | None
    path: str | None
    #: Why it is listed. ``runnable_code``: it can run, and no deploy file starts it.
    basis: Literal["deploy_file", "runnable_code", "contract", "config"]
    detail: dict[str, Any]
    libraries: list[str]
    #: What its service provides, by contract type, each contract once. Empty when
    #: it provides nothing, or when several programs run the service.
    provides: dict[str, int] = {}
    evidence: list[RunViewEvidence]
    evidence_total: int
    #: Rows over the cap by repo. Absent when every row is in ``evidence``.
    evidence_more: dict[str, int] | None = None
    #: A file at the workspace root says some of it.
    root_file: bool
    #: A topic no reader, or no sender, was found for. Absent when that cannot be told.
    unread: bool | None = None
    unwritten: bool | None = None


class RunViewEdge(BaseModel):
    id: str
    source: str
    target: str
    kind: Literal["calls", "routes", "publishes", "delivers", "writes", "reads", "uses"]
    protocol: str | None
    basis: Literal["contract", "config"]
    #: Distinct contracts behind it; 0 when only configuration names the other end.
    count: int
    #: Those contracts are gRPC services as a whole, not methods of one.
    whole_services: bool = False
    level: Literal["guess", "unmeasured", "proven"] | None
    repos: list[str]
    evidence: list[RunViewEvidence]
    evidence_total: int
    #: Rows over the cap by repo. Absent when every row is in ``evidence``.
    evidence_more: dict[str, int] | None = None
    root_file: bool


class RunViewServicesFirst(BaseModel):
    #: The view to open first.
    show: bool
    #: Two parts of the code are connected, so there is something to see. True whenever
    #: ``show`` is; absent on a view stored before it was worked out.
    offer: bool = False
    why: str
    running: int
    connections: int


class RunViewNote(BaseModel):
    #: None for a note on the files of any repo.
    repo: str | None
    code: str
    text: str


class RunViewResponse(BaseModel):
    available: Literal[True] = True
    version: int
    generated_at: str
    repos: list[str]
    services_first: RunViewServicesFirst
    nodes: list[RunViewNode]
    edges: list[RunViewEdge]
    notes: list[RunViewNote]


class RunViewUnavailable(BaseModel):
    available: Literal[False] = False
    reason: str


__all__ = ["RunViewResponse", "RunViewUnavailable"]
