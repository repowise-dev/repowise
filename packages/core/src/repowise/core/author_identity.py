"""Author-identity canonicalization shared across the ingestion + serving paths.

Forges stamp web-UI commits and merges with a synthetic *noreply* address
instead of the author's real email (GitHub's ``NNN+login@users.noreply.github.com``
or the older ``login@...``), so one person fans out into several contributor
buckets whenever identity is keyed on the raw email.

:func:`canonicalize_author_email` folds every noreply variant for a login onto
one stable key so those buckets collapse. Which addresses fold and which
authors are automation is read from ``repowise.core.forges``; system authors
such as ``noreply@github.com`` stay their own bucket, never merged into a person.

:func:`build_identity_resolver` goes further across a whole repo's authors,
merging emails into people by union-find over a few evidence edges (see its
docstring). False merges are worse than splits, so every edge beyond an exact
email match is guarded and can be rolled back.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable
from functools import lru_cache
from typing import Literal

from repowise.core import forges

IdentityKind = Literal["human", "agent", "bot"]

# A noreply login this generic names a machine or a shared account, not a
# person, so it never bridges to a real email by display name. Human first
# names never belong here: a short or common login is handled by the length
# floor and the per-login email cap instead.
_SYSTEM_LOGINS = frozenset({"root", "admin", "user", "ubuntu", "runner", "git", "dev", "test"})
_MIN_BRIDGE_LOGIN_LEN = 4
# A login whose name matches more real emails than this is a common word, not
# one person's handle.
_MAX_EMAILS_PER_LOGIN = 3

# Host labels that only exist on a local network or a single machine
# (``user@Users-MacBook-Pro.local``, ``me@box.localdomain``).
_LOCAL_HOST_LABELS = frozenset({"local", "localdomain", "localhost", "lan", "home", "internal"})


def clean_git_text(value: str | None) -> str | None:
    """Escape undecodable bytes from a GitPython string without merging identities."""
    if value is None:
        return None
    return value.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")


def canonicalize_author_email(email: str | None) -> str | None:
    """Return a stable identity email, folding a forge's noreply variants.

    ``NNN+login@users.noreply.github.com`` and ``login@users.noreply.github.com``
    both collapse to ``login@users.noreply.github.com``; any other address is
    returned lower-cased (see ``forges.canonical_email``). ``None``/empty passes
    through unchanged so callers can keep their existing "no email → fall back
    to name" handling.
    """
    email = clean_git_text(email)
    if not email:
        return email
    return forges.canonical_email(email)


def is_noreply(email: str | None) -> bool:
    """Whether *email* is a forge's synthetic noreply address for a login."""
    return forges.noreply_login(email) is not None


def author_identity_key(author_name: str | None, author_email: str | None) -> str:
    """Stable per-person key for counting commits.

    Folds noreply variants onto one login first, falling back to the display
    name when there is no usable email. Anything that tallies commits per author
    must key on this, or one person splits across buckets and every count that
    depends on it (author experience, "is this a new contributor") comes out low
    for exactly the people who commit through GitHub's web UI.
    """
    canonical = canonicalize_author_email(author_email) or author_email
    return (canonical or author_name or "").strip().lower()


@lru_cache(maxsize=4096)
def _identity(name: str | None, email: str | None) -> tuple[IdentityKind, str | None]:
    """``(kind, agent label)`` for one author observation."""
    # Imported here: the provenance module loads the whole git indexer package.
    from repowise.core.ingestion.git_indexer.agent_provenance import agent_from_identity

    agent = agent_from_identity(name, email)
    if agent:
        return "agent", agent
    if forges.is_bot(name, email):
        return "bot", None
    return "human", None


def identity_kind(name: str | None, email: str | None) -> IdentityKind:
    """Who an author identity is: a coding agent, other automation, or a person.

    Identity only: an agent-*assisted* commit still has a human author.
    """
    return _identity(name, email)[0]


def is_bot(name: str | None, email: str | None) -> bool:
    """True when this author is automation (CI or a coding agent's own identity)."""
    return identity_kind(name, email) != "human"


# ``Name <email>`` inside a ``Co-authored-by`` trailer value.
TRAILER_PERSON_RE = re.compile(r"^\s*(?P<name>[^<]*?)\s*<(?P<email>[^>]*)>\s*$")
_COAUTHOR_LINE_RE = re.compile(r"^co-authored-by:(?P<value>.*)$", re.IGNORECASE | re.MULTILINE)


def accountable_human(
    author_name: str | None,
    author_email: str | None,
    committer_name: str | None,
    committer_email: str | None,
    body: str | None,
) -> tuple[str, str] | None:
    """The person to credit for a commit a coding agent authored, from git alone.

    Only an author of kind ``agent`` is re-credited; a human or bot author
    returns ``None`` (kept as is). The first ``Co-authored-by`` trailer naming
    a human wins, else a human committer (who then differs from the agent
    author). With neither, ``None``: the commit stays the agent's, and every
    owner figure shows it as an agent, never as a person.
    """
    if identity_kind(author_name, author_email) != "agent":
        return None
    candidates = [*_co_authors(body or ""), (committer_name or "", committer_email or "")]
    for name, email in candidates:
        if _is_person(name, email):
            return name or email, email
    return None


def _co_authors(body: str) -> list[tuple[str, str]]:
    """``(name, email)`` of each ``Co-authored-by`` trailer in *body*, in order."""
    people = []
    for line in _COAUTHOR_LINE_RE.finditer(body):
        m = TRAILER_PERSON_RE.match(line["value"])
        if m:
            people.append((m["name"].strip('"'), m["email"]))
    return people


def _is_person(name: str, email: str) -> bool:
    """A human with a real address: a machine-local one (a container's
    ``user@host.local``) names a box, not who answers for the change."""
    canonical = canonicalize_author_email(email)
    if not canonical:
        return False
    return identity_kind(name, email) == "human" and not _is_machine_local(canonical)


def _is_machine_local(canonical_email: str) -> bool:
    """An address git made up from a hostname: ``(none)`` (alone or after a
    host, ``root@1a2b3c.(none)``), ``localhost``, a ``.local`` host, or a
    domain with no dot (so no public TLD)."""
    domain = canonical_email.rpartition("@")[2]
    if "(none)" in domain.split("."):
        return True
    domain = domain.strip("()")
    if not domain or domain == "none" or "." not in domain:
        return True
    return any(label in _LOCAL_HOST_LABELS for label in domain.split("."))


def _clean_name(name: str | None) -> str:
    return " ".join((name or "").split())


def _node(name: str | None, email: str | None, shared: Collection[str] = ()) -> str:
    """An observation's node: its canonical email, else ``name:<name>``.

    An email in *shared* (a machine-local address several names commit under,
    :func:`_shared_local`) is no identity, so an observation with a name is
    keyed by that name instead. With no name, the address is all there is.
    """
    canon = canonicalize_author_email(email)
    named = bool(name and name.strip())
    if canon and not (named and canon.strip().lower() in shared):
        return canon.strip().lower()
    if named:
        return f"name:{name.strip()}"
    return ""


def _shared_local(pairs: Iterable[tuple[str | None, str | None]]) -> frozenset[str]:
    """Machine-local addresses that more than one name commits under.

    An imported history gives everyone it could not map one placeholder
    (``none@none``), and a build box commits as whoever is logged in
    (``build@ci-box.local``): such an address is shared, not a person. Names
    that differ only in case are one name here. A machine-local address only
    one name uses (``jdoe@intranet``) stays that person's.
    """
    names: dict[str, set[str]] = defaultdict(set)
    for raw_name, raw_email in pairs:
        canon = (canonicalize_author_email(clean_git_text(raw_email)) or "").strip().lower()
        name = _clean_name(clean_git_text(raw_name))
        if canon and name and _is_machine_local(canon):
            names[canon].add(name.casefold())
    return frozenset(e for e, seen in names.items() if len(seen) > 1)


def _case_edges(nodes: Iterable[str], bots: Collection[str]) -> list[tuple[str, str]]:
    """E6: an edge between name nodes whose names differ only in case."""
    by_case: dict[str, list[str]] = defaultdict(list)
    for node in nodes:
        if node.startswith("name:") and node not in bots:
            by_case[_clean_name(node.removeprefix("name:")).casefold()].append(node)
    return [(group[0], other) for group in by_case.values() for other in group[1:]]


def same_person_on_screen(
    people: Iterable[tuple[str | None, str | None]],
) -> list[list[int]]:
    """Positions in *people* (``(name, email)``, one per identity) that a
    displayed list shows as one person, in first-seen order.

    For display only: the same full name (2+ words, any case, no bot) counts as
    one person here, which :func:`build_identity_resolver` never assumes. Stored
    keys, counts and scores stay per identity, and a surface that joins rows
    keeps every address visible.
    """
    groups: dict[str | int, list[int]] = {}
    for i, (name, email) in enumerate(people):
        full = _clean_name(clean_git_text(name)).casefold()
        joins = len(full.split()) >= 2 and not is_bot(name, email)
        groups.setdefault(full if joins else i, []).append(i)
    return list(groups.values())


class _UnionFind:
    def __init__(self, items: Iterable[str]) -> None:
        self.parent = {x: x for x in items}

    def find(self, x: str) -> str:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        self.parent[self.find(a)] = self.find(b)

    def groups(self) -> list[list[str]]:
        out: dict[str, list[str]] = defaultdict(list)
        for x in self.parent:
            out[self.find(x)].append(x)
        return list(out.values())


class IdentityResolver:
    """``resolve(name, email) -> identity key`` over one repo's authors.

    Keys match ``owner_key``'s shape: a lower-cased email (the identity's most
    used real email), or ``name:<name>`` when no email is known. An author the
    resolver was not built from resolves to its own canonical email.
    """

    def __init__(
        self,
        key_of: dict[str, str],
        names: dict[str, Counter[str]],
        kinds: dict[str, IdentityKind],
        agents: dict[str, str],
        shared: frozenset[str] = frozenset(),
    ):
        self._key_of = key_of
        # Machine-local addresses several names share: no identity (:func:`_node`).
        self._shared = shared
        self._names = names
        # Automation identities only; every other key is a person.
        self._kinds = kinds
        self._agents = agents
        # key -> its member emails, built on the first ``aliases`` call.
        self._members: dict[str, list[str]] | None = None

    def __call__(self, name: str | None, email: str | None) -> str:
        node = _node(name, email, self._shared)
        return self._key_of.get(node, node)

    def display_name(self, key: str, default: str | None = None) -> str:
        """The identity's most frequent name, preferring names of 2+ words.

        An identity the resolver was not built from has no names: *default*
        (the caller's own observed name), else the key itself.
        """
        names = self._names.get(key)
        if not names:
            return default or key.removeprefix("name:")
        pool = Counter({n: c for n, c in names.items() if len(n.split()) >= 2}) or names
        # Ties break alphabetically so the name is stable across runs.
        return min(pool, key=lambda n: (-pool[n], n))

    def email(self, key: str) -> str:
        """The identity's email: its key, or ``""`` for a name-only identity."""
        return "" if key.startswith("name:") else key

    def kind(self, key: str) -> IdentityKind:
        return self._kinds.get(key, "human")

    def agent_of(self, key: str) -> str | None:
        """The coding agent behind an agent identity, else ``None``."""
        return self._agents.get(key)

    def is_bot(self, key: str) -> bool:
        return key in self._kinds

    def people(self) -> set[str]:
        """Every human identity the resolver was built from."""
        return set(self._names) - set(self._kinds)

    def aliases(self, key: str) -> tuple[list[str], list[str]]:
        """``(names, emails)`` folded into the identity *key*, each sorted.

        The names are every display name it was seen under; the emails every
        canonical address that resolves to it, its own key included.
        """
        if self._members is None:
            self._members = defaultdict(list)
            for node, k in self._key_of.items():
                if not node.startswith("name:"):
                    self._members[k].append(node)
        return sorted(self._names.get(key, ())), sorted(self._members.get(key, ()))


def build_identity_resolver(
    pairs: Iterable[tuple[str | None, str | None]],
    evidence: Iterable[tuple[str | None, str | None]] = (),
) -> IdentityResolver:
    """Merge a repo's author ``(name, email)`` observations into people.

    Pass one pair per observation (a commit, or a file's author entry): the
    counts pick each identity's key and display name. Nodes are canonical
    emails, which already folds the exact edges:

    - **E1** the same email under any name or casing is one node, except a
      machine-local address several names share (``none@none`` from an
      imported history): it is no identity, so each name is its own node;
    - **E2** every noreply variant of one login is one node.

    Union-find then adds the guarded edges:

    - **E3** a noreply login joins the real email of the same display name,
      when that name has 2+ words and exactly one real email;
    - **E4** a noreply login ``L`` joins every real email whose display name is
      ``L`` (case-insensitive), when ``L`` has 4+ characters, is not a system
      account, and names at most 3 real emails;
    - **E5** a machine-local email (``*.local``, ``localhost``, ``(none)``, no
      public TLD), or a name seen under a shared one, joins the single real
      email of the same 2+ word name;
    - **E6** name nodes whose names differ only in case are one person
      (``AndreyMaz``, ``andreymaz``). Spellings are never merged.

    Guardrails, since a false merge is worse than a split: the same display
    name alone never joins two real emails; a node whose names point E3/E5 at
    two different real emails takes neither; bots take no E3-E5 edge; and an
    identity that would hold two different noreply addresses has its E3-E5
    edges rolled back. (E2 already folds one GitHub login's re-issued ids, so
    two GitHub nodes are two logins; GitLab keeps the id, so the same login on
    two ids or hosts is two nodes, possibly two accounts.)

    ``evidence`` pairs (``Co-authored-by`` trailers) never create a node or an
    edge: they only add their name to the display-name tally of an identity
    whose email the author pairs already know.
    """
    names: dict[str, Counter[str]] = defaultdict(Counter)
    kind_votes: dict[str, Counter[str]] = defaultdict(Counter)
    agent_votes: dict[str, Counter[str]] = defaultdict(Counter)
    identity_cache: dict[tuple[str | None, str | None], tuple[IdentityKind, str | None]] = {}
    logins: dict[str, str] = {}
    pairs = list(pairs)
    shared = _shared_local(pairs)
    # Name nodes seen under a shared machine-local address: they keep E5.
    local_names: set[str] = set()
    for raw_name, raw_email in pairs:
        name = clean_git_text(raw_name)
        email = clean_git_text(raw_email)
        node = _node(name, email, shared)
        if not node:
            continue
        if node.startswith("name:") and email and email.strip():
            local_names.add(node)
        names[node][_clean_name(name) or node] += 1
        if (name, email) not in identity_cache:
            identity_cache[(name, email)] = _identity(name, email)
        obs_kind, agent = identity_cache[(name, email)]
        kind_votes[node][obs_kind] += 1
        if agent:
            agent_votes[node][agent] += 1
        noreply = forges.noreply_login(email)
        if noreply:
            logins[node] = noreply[1]
    # A node is automation when most of its observations say so (a tie stays
    # human); an agent/bot tie goes to the more specific agent.
    auto_kinds: dict[str, IdentityKind] = {}
    for node, votes in kind_votes.items():
        if votes["agent"] + votes["bot"] > votes["human"]:
            auto_kinds[node] = "agent" if votes["agent"] >= votes["bot"] else "bot"
    bots = set(auto_kinds)

    def kind(node: str) -> str:
        if node in local_names:
            return "local"
        if node.startswith("name:"):
            return "name"
        if node in logins:
            return "noreply"
        return "local" if _is_machine_local(node) else "real"

    kinds = {n: kind(n) for n in names}
    real_by_name: dict[str, set[str]] = defaultdict(set)
    for node, counter in names.items():
        if kinds[node] == "real" and node not in bots:
            for n in counter:
                real_by_name[n.lower()].add(node)

    soft: list[tuple[str, str]] = []
    for node, counter in names.items():
        if node in bots or kinds[node] not in ("noreply", "local"):
            continue
        # E3 (noreply) and E5 (machine-local): the one real email of that
        # name. A one-word name ("Kirill", "Samuel") is shared by too many
        # people to vouch for anyone; a handle-like one is E4's job.
        by_name: set[str] = set()
        for n in counter:
            if len(n.split()) < 2:
                continue
            reals = real_by_name.get(n.lower(), set())
            if len(reals) == 1:
                by_name |= reals
        # A shared alias seen under two people's names would bridge them both.
        if len(by_name) == 1:
            soft.append((node, next(iter(by_name))))
        # E4: the login is the display name of a few real emails.
        login = logins.get(node, "")
        reals = real_by_name.get(login, set())
        if (
            len(login) >= _MIN_BRIDGE_LOGIN_LEN
            and login not in _SYSTEM_LOGINS
            and len(reals) <= _MAX_EMAILS_PER_LOGIN
        ):
            soft.extend((node, r) for r in reals)
    soft.extend(_case_edges(names, bots))

    def merge(edges: list[tuple[str, str]]) -> _UnionFind:
        uf = _UnionFind(names)
        for a, b in edges:
            uf.union(a, b)
        return uf

    uf = merge(soft)
    conflicted = set()
    for nodes in uf.groups():
        if sum(n in logins for n in nodes) > 1:
            conflicted.add(uf.find(nodes[0]))
    if conflicted:
        uf = merge([(a, b) for a, b in soft if uf.find(a) not in conflicted])

    rank = {"real": 0, "noreply": 1, "local": 2, "name": 3}
    key_of: dict[str, str] = {}
    merged: dict[str, Counter[str]] = {}
    for nodes in uf.groups():
        key = min(nodes, key=lambda n: (rank[kinds[n]], -names[n].total(), n))
        merged[key] = sum((names[n] for n in nodes), Counter())
        key_of.update(dict.fromkeys(nodes, key))

    for raw_name, raw_email in evidence:
        name = clean_git_text(raw_name)
        email = clean_git_text(raw_email)
        evidence_key = key_of.get(_node(None, email))
        if evidence_key and _clean_name(name):
            merged[evidence_key][_clean_name(name)] += 1

    # Bots never merge, so a bot's identity is its own node.
    agents = {
        n: min(agent_votes[n], key=lambda a: (-agent_votes[n][a], a))
        for n, k in auto_kinds.items()
        if k == "agent" and agent_votes[n]
    }
    return IdentityResolver(key_of, merged, auto_kinds, agents, shared)
