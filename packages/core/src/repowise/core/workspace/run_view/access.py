"""What a reader does with a stored run view: open it first, offer it or not, and hide repos.

Both take the stored rows alone, so a view with some repos hidden is judged on
what is left and never tells of the rest.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Iterable
from typing import Any

from ..part_kinds import GATEWAY, MIN_ROUTED, SERVICE

Row = dict[str, Any]

#: Node kinds that are a name several repos can write.
SHARED = frozenset({"topic", "outside"})
_RUNNING = frozenset({"app", "worker", "job", "gateway"})
#: Node kinds that are code of the repos, whether or not a deploy file starts them.
_CODE = _RUNNING | {"client"}
_DATA_KINDS = frozenset({"writes", "reads", "uses"})


def services_first(nodes: Iterable[Row], edges: Iterable[Row]) -> Row:
    """Whether what runs is the view to open first, or one to ``offer``, and the counts that say so.

    It opens first when two programs a deploy file starts are joined: one calls the
    other, one publishes what the other is delivered, or both use one store. It is
    offered when any two parts of the code are, so that their links are on a page.
    """
    nodes = list(nodes)
    counted: dict[str, tuple[Any, ...]] = {
        n["id"]: (n["repo"], n["path"], n["detail"].get("command", ""), n["name"])
        for n in nodes
        if n["kind"] in _RUNNING and n["basis"] == "deploy_file" and n["repo"] is not None
    }
    running = len({key[:3] if key[2] else key for key in counted.values()})
    code = {n["id"] for n in nodes if n["kind"] in _CODE}
    joined = [pair for pair in _joined(edges) if len(pair) == 2 and pair <= code]
    connections = sum(1 for pair in joined if pair <= counted.keys())
    show = running >= 2 and connections >= 1
    # What the files say, not that it runs now.
    why = (
        f"{running or 'no'} unit{'' if running == 1 else 's'} in the deploy files, "
        f"{connections or 'no'} known connection{'' if connections == 1 else 's'}"
    )
    return {
        "show": show,
        "offer": bool(joined),
        "why": why,
        "running": running,
        "connections": connections,
    }


def _joined(edges: Iterable[Row]) -> set[frozenset[str]]:
    """The pairs that call each other, or share a topic or a store."""
    joined: set[frozenset[str]] = set()
    senders: dict[str, set[str]] = defaultdict(set)
    readers: dict[str, set[str]] = defaultdict(set)
    users: dict[str, set[str]] = defaultdict(set)
    for edge in edges:
        source, target, kind = edge["source"], edge["target"], edge["kind"]
        if kind in ("calls", "routes"):
            joined.add(frozenset((source, target)))
        elif kind == "publishes":
            senders[target].add(source)
        elif kind == "delivers":
            readers[source].add(target)
        elif kind in _DATA_KINDS:
            user, store = (target, source) if kind == "reads" else (source, target)
            users[store].add(user)
    for topic, sending in senders.items():
        joined |= {frozenset((s, r)) for s in sending for r in readers[topic]}
    for using in users.values():
        joined |= {frozenset((a, b)) for a in using for b in using}
    return joined


def visible_run_view(view: Row, allowed_repos: Collection[str]) -> Row:
    """*view* for a reader who may see *allowed_repos* only, with no trace of the others.

    What was read from one place (a program, a store, an image) needs every repo
    it was read from. A topic or an outside system is a name that several repos
    write, and needs one of them. A topic needs one that names it itself
    (``named_by``): the name can be found in another repo. ``says_own``,
    ``part_kind_own`` and ``provides_own`` stand in for what was told with the help of another repo. A
    view stored without these marks may name one, so its topics are left out and
    its evidence is a file and a line without words. A row read from a file at the
    workspace root (``root_file``) can name any repo, so only a reader of every
    repo sees it.
    """
    allowed = frozenset(allowed_repos)
    if allowed.issuperset(view["repos"]):
        return view

    nodes = {row["id"]: row for n in view["nodes"] if (row := _visible_node(n, allowed))}
    edges = [
        row
        for edge in view["edges"]
        if edge["source"] in nodes
        and edge["target"] in nodes
        and (row := _visible_edge(edge, allowed)) is not None
    ]
    _lower_gateways(nodes, edges)

    # What no deploy file starts is listed for its links. Alone, it would tell
    # that a hidden repo has the other end.
    linked = {end for e in edges for end in (e["source"], e["target"])}
    left = [n for n in nodes.values() if n["id"] in linked or n["basis"] == "deploy_file"]
    return {
        **view,
        "repos": [r for r in view["repos"] if r in allowed],
        "services_first": services_first(left, edges),
        "nodes": left,
        "edges": edges,
        "notes": [n for n in view["notes"] if n["repo"] in allowed],
    }


def _lower_gateways(nodes: dict[str, Row], edges: Iterable[Row]) -> None:
    """A gateway whose visible *edges* do not say so is a program like any other."""
    routed = Counter(e["source"] for e in edges if e["kind"] == "routes")
    for node in nodes.values():
        if routed[node["id"]] < MIN_ROUTED:
            if node["kind"] == "gateway":
                node["kind"] = "app"
            if node.get("part_kind") == GATEWAY:
                node["part_kind"] = SERVICE


def _visible_node(node: Row, allowed: frozenset[str]) -> Row | None:
    shared = node["kind"] in SHARED
    repos = [r for r in node["repos"] if r in allowed]
    if not shared and (node["root_file"] or len(repos) < len(node["repos"])):
        return None
    if not repos or (row := _with_visible_evidence(node, allowed)) is None:
        return None
    row["repos"] = repos
    if node["kind"] == "topic":
        row["named_by"] = [r for r in node.get("named_by", ()) if r in allowed]
        if not row["named_by"]:
            return None
    if (provides := row.pop("provides_own", None)) is not None:
        row["provides"] = provides
    if (part_kind := row.pop("part_kind_own", None)) is not None:
        row["part_kind"] = part_kind
    if shared:
        # Read from any of its repos. "No reader found" may be false, and
        # leaving it out for some topics only would tell which.
        row["detail"] = {"host": row["name"]} if row["kind"] == "outside" else {}
        row["root_file"] = False
        row.pop("unread", None)
        row.pop("unwritten", None)
    return row


def _visible_edge(edge: Row, allowed: frozenset[str]) -> Row | None:
    if edge["root_file"] or not allowed.issuperset(edge["repos"]):
        return None
    return _with_visible_evidence(edge, allowed)


def _own_words(evidence: Row) -> Row:
    says = (evidence["says_own"] or evidence["says"]) if "says_own" in evidence else ""
    return {**evidence, "says": says, "says_own": None}


def _with_visible_evidence(row: Row, allowed: frozenset[str]) -> Row | None:
    """*row* with its visible evidence; the total from before would tell of the rest."""
    evidence = [_own_words(e) for e in row["evidence"] if e["repo"] in allowed]
    if not evidence:
        return None
    more = {r: n for r, n in row.get("evidence_more", {}).items() if r in allowed}
    total = len(evidence) + sum(more.values())
    rest = {k: v for k, v in row.items() if k != "evidence_more"}
    shown = {**rest, "evidence": evidence, "evidence_total": total}
    return {**shown, "evidence_more": more} if more else shown


__all__ = ["services_first", "visible_run_view"]
