"""How relevant a decision record is to a question, and what to say when none is.

Split out of ``tool_why`` because these are the two halves of one judgement —
what to rank first, and when to serve nothing — and both are worth testing
without standing up a repo context.

The scoring problem this solves is specific. ``_score_decision`` adds a weight
per (field, word) hit, so a record is rewarded for saying an ordinary word in
many fields and for being long enough to contain many ordinary words. Measured
on this repo's 614 records: the question "why do we use ruff check instead of
ruff format" is answered by two ``active`` records titled "Never run ruff
format" and "Avoid formatting with ruff", and both lost to records matching
"use", "check", "format" and "instead" while containing no "ruff" at all. One of
the two answers is 48 characters long; under an occurrence count it cannot win
anything.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Collection, Container, Iterable
from typing import Any

from repowise.server.mcp_server._query_terms import content_terms, split_humps
from repowise.server.mcp_server._tool_selection import tool_listed

#: Weighted share of a question's vocabulary a record must carry to be served.
#:
#: Calibrated on a twenty-question set built before this constant existed, half
#: of it questions this store cannot answer, and swept rather than fitted. Every
#: value from 0.55 to 0.65 served the right record for all twelve answerable
#: questions; the first correct answer is suppressed at 0.70, and by 0.85 five
#: of the twelve are. Refusals move the other way — five of eight unanswerable
#: questions at 0.60, six at 0.65, seven at 0.75.
#:
#: This is the middle of the range where nothing correct is lost, rather than
#: its top. The top would score one refusal better and sit 0.03 from the lowest
#: real answer measured, which is a boundary fitted to one question rather than
#: a threshold. The two errors are not symmetric either: an over-served response
#: costs an agent one padded read, while a suppressed answer costs it the tool.
RELEVANCE_FLOOR = 0.6


def topic_names_subject(title: str, tags: Iterable[str], terms: Collection[str]) -> bool:
    """Whether a record's *title* or *tags* carry one of the question's *terms*.

    *terms* come from :func:`question_terms`. Presence is the substring test
    the floor itself uses, and a question with no content terms passes
    everything. Plain values, so a caller without an ORM session can ask it.
    """
    topic = " ".join([title, *tags]).lower()
    return not terms or any(t in topic for t in terms)


def question_terms(query: str, *, prose: bool = False) -> list[str]:
    """Content words of *query*, singularised and deduplicated, longest first.

    ``prose=True`` is for text that names code by its words, comments and
    commit messages: an identifier counts by its parts and every term is kept.
    No commit subject spells ``_narrow_overload``, so weighting it as an unseen
    word put the floor out of reach of every commit for any question naming code.
    """
    seen: dict[str, None] = {}
    terms = (
        content_terms(query, max_terms=None, identifiers=False) if prose else content_terms(query)
    )
    for t in terms:
        seen.setdefault(stem(t), None)
    return list(seen)


def word_set(text: str) -> frozenset[str]:
    """The singularised words of *text*, for whole-word presence.

    Substring presence lets ``tie`` match "tier" and "entire". Splitting humps
    and underscores first lets ``withManagedSignal`` carry "managed".
    """
    return frozenset(stem(w) for w in re.split(r"[^a-z0-9]+", split_humps(text).lower()) if w)


def stem(term: str) -> str:
    """``comments`` -> ``comment``. A trailing plural and nothing more.

    Deliberately the crudest rule that fixes the case it was written for. The
    question "why must issue comments avoid em dashes" is answered by a record
    titled "Close issues and comment with short, simple text (no em dashes)",
    and it was refused because ``comments`` — the rarest word in the question,
    so the one carrying most of its weight — does not occur in a record that
    writes ``comment``.

    Applied to the question and to nothing else, which is why over-stripping is
    the safe direction and under-stripping is not: presence is a substring test,
    so a record writing ``comments`` still contains ``comment``, and ``status``
    reduced to ``statu`` still matches both ``status`` and ``statuses``. Words
    ending ``-ies`` are left whole for the same reason: turning ``queries``
    into ``query`` would stop it matching a record that writes ``queries``.
    :func:`word_set` applies it to the text as well, so whole-word presence
    sees both sides through the same rule.

    Ceiling: English regular plurals. The upgrade path is a real stemmer, which
    is a dependency this earns only once misses appear that a trailing ``s``
    does not explain.
    """
    if term.endswith(("ies", "ss")):
        return term
    # ``-es`` only after the letters that require it: dashes -> dash, boxes ->
    # box, classes -> class. Stripping it unconditionally turned ``files`` into
    # ``fil``, which then matched ``filter`` and ``profile`` and made the
    # question's most ordinary word look like its rarest.
    if len(term) > 4 and term.endswith(("ches", "shes", "sses", "xes", "zes", "ses")):
        return term[:-2]
    if len(term) > 3 and term.endswith("s"):
        return term[:-1]
    return term


def term_idf(terms: list[str], corpus: Collection[Container[str]]) -> dict[str, float]:
    """``{term: weight}``, rarer terms weighing more, from *corpus* itself.

    A count of distinct terms present is the shape the sibling episode ranker
    established (see ``precedent.store.search``), and there BM25 supplies the
    rarity half. There is no BM25 here — the decision table is not an FTS index
    — so the weight is computed directly, over the records being ranked.

    This is not the document-frequency *ceiling* that was tried on session
    bodies and measured worse. That one dropped a term outright once it appeared
    in enough documents, which is a threshold fitted to a corpus's vocabulary.
    This is the continuous weight BM25 already applies, derived per call from
    the records in hand, and it fits no constant to anything.

    The expression is BM25's own, ``1 +`` included, and that guard is load
    bearing at the small end rather than the large one: plain ``log(N/df)``
    gives a term appearing in every record a weight of exactly zero, so on a
    store of three records all about one subsystem a question naming that
    subsystem would score its own answer at nothing and the tool would refuse
    itself. A gentler smoothing was tried first and compressed the range too
    far — on a seven-record store the word appearing once outweighed the word
    appearing seven times by only two to one, which was not enough for a terse
    record carrying the rare word to beat a long one carrying four ordinary
    ones.

    A word no record contains is weighted as if exactly one did. Absence is the
    strongest refusal signal there is — "vue", "candidacy" and "episode" are
    what make three of this store's unanswerable questions unanswerable — so
    dropping such words costs most of it: measured, refusals fell from five of
    eight to two of eight. But an unearnable weight left uncapped can put the
    floor out of reach of every record, and did: on a two-record store, "why is
    JWT used for authentication" scored the record titled "Use JWT for
    authentication" at 0.44, because "used" appears in neither record and, being
    unseen, outweighed both words that identify the answer. Capping at the
    rarest weight the store could actually award says what absence knows without
    claiming more than the corpus can support.

    A corpus entry is a string (substring presence) or a :func:`word_set`.
    """
    n = len(corpus)
    idf: dict[str, float] = {}
    for t in terms:
        df = sum(1 for text in corpus if t in text) or 1
        idf[t] = math.log(1 + (n - df + 0.5) / (df + 0.5))
    return idf


def relevance(text: Container[str], idf: dict[str, float]) -> float:
    """Share of the question's *weight* that *text* carries, 0.0 to 1.0.

    Distinct terms only: a record repeating one word forty times is not more
    relevant than one answering the whole question, which is the failure the
    occurrence count had. Against a string, terms are weighed by
    :func:`term_groups`; a :func:`word_set` tests whole words, where ``#30``
    and ``#300`` are two words, so each term there stands alone.
    """
    groups = term_groups(idf) if isinstance(text, str) else [[t] for t in idf]
    return _carried_share(idf, groups, lambda t: 1.0 if t in text else 0.0)


#: Credit for a question term a record carries only in its background: the
#: rationale, context or consequences, not the title, decision or tags.
#:
#: A record's title, decision and tags say what it is about; the rest is how it
#: got there, and names neighbouring things in passing. Counted in full, those
#: passing names made answers: a record on startup schema reconciliation
#: answered "why does the CLI require an explicit database migration" because
#: its consequences say "explicit" and its context "database". Measured on
#: fifty-seven labelled questions over this repo's records, every value from
#: 0.3 to 0.7 kept every question's correct answer; this is the middle.
BACKGROUND_CREDIT = 0.5


def record_relevance(ruling: str, text: str, idf: dict[str, float]) -> float:
    """:func:`relevance` of a decision record, its background counted at half.

    *ruling* is what the record is about (its title, decision and tags), *text*
    the whole record. Both lowercased by the caller.
    """
    return _carried_share(
        idf,
        term_groups(idf),
        lambda t: 1.0 if t in ruling else BACKGROUND_CREDIT if t in text else 0.0,
    )


def term_groups(idf: dict[str, float]) -> list[list[str]]:
    """The question's terms, each group one piece of evidence, longest term first.

    A term inside a longer question term joins the longest such term's group:
    ``lite`` with ``sqlite``, ``lance`` with ``lancedb``, ``config`` with
    ``xdg_config_home``. Presence in text is a substring test, so a record
    carrying ``sqlite`` always carries ``lite``, and scoring them apart counted
    one word twice. "why store embeddings in LanceDB instead of Postgres" was
    answered by a record on skip directories that names LanceDB once, because
    the name and its fragment together outweighed "embeddings" and "Postgres".
    """
    terms = list(idf)
    parent = {t: max((u for u in terms if u != t and t in u), key=len, default=t) for t in terms}
    groups: dict[str, list[str]] = {}
    for t in sorted(terms, key=len, reverse=True):
        groups.setdefault(parent[t], []).append(t)
    return list(groups.values())


def _carried_share(
    idf: dict[str, float], groups: list[list[str]], credit: Callable[[str], float]
) -> float:
    """Share of the question's weight carried, each group earning its best member.

    A group weighs as its rarest member. One whose whole is absent still earns
    what a fragment carries, so a record naming ``withManagedSignal`` as
    "managed signal" is not refused for spelling it apart. A fragment that
    another group's carried term contains is that term's evidence, not its own:
    in "why SQLite or LiteDB", ``lite`` sits in ``litedb``'s group, and a record
    naming only SQLite carries it inside ``sqlite``.
    """
    total = sum(max(idf[t] for t in g) for g in groups)
    if total <= 0:
        return 0.0
    carried = {t for g in groups for t in g if credit(t) > 0}

    def earned(t: str, group: list[str]) -> float:
        if any(t in u and u not in group for u in carried if u != t):
            return 0.0
        return idf[t] * credit(t)

    return sum(max(earned(t, g) for t in g) for g in groups) / total


def clears_floor(score: float) -> bool:
    """Whether a record is relevant enough to serve.

    One threshold and nothing beside it. A rescue for records carrying the
    question's rarest word alone was written first, for the case of a
    48-character record too terse to cover anything else — and then measured
    inert: presence is a substring test, so ``break`` is carried by
    "KV-cache-breaking" and the rescue admitted whatever the floor rejected,
    flat across every threshold from 0.55 to 0.85. Singularising the question
    (:func:`stem`) turned out to be what those cases actually needed.
    """
    return score >= RELEVANCE_FLOOR


def query_scorer(query: str, corpus: list[str]) -> Callable[[str], float]:
    """A ``text -> relevance`` function bound to *query* and *corpus*'s rarity.

    The same judgement the decision ranker makes, exposed for the blocks a
    target-anchored call carries beside the ranked records. Those blocks are
    built from a path and never saw the question, so on this repo two unrelated
    questions about one file returned byte-identical governing decisions, origin
    stories and episodes — and at 13,397 of a 20,000-char response they crowded
    out the mined comment that actually answered both.

    *corpus* supplies the rarity half, so pass the whole population a block is
    drawn from rather than the survivors: idf computed over three episodes makes
    every word one of them happens to share look ordinary.
    """
    terms = question_terms(query)
    idf = term_idf(terms, corpus)
    return lambda text: relevance(text.lower(), idf)


def floor_ranked(query: str, rows: list[Any], text: Callable[[Any], str], limit: int) -> list[Any]:
    """The *rows* whose ``text(row)`` clears the floor for *query*, best first.

    Rarity comes from every row passed, so pass the whole population (every
    harvested comment, every commit subject), not a shortlist. Ties keep input
    order, so a caller that pre-sorts by strength or recency keeps that order.
    """
    score = query_scorer(query, [text(r).lower() for r in rows])
    scored = [(s, i) for i, r in enumerate(rows) if clears_floor(s := score(text(r)))]
    scored.sort(key=lambda t: -t[0])
    return [rows[i] for _, i in scored[:limit]]


def recovery_note(total: int, recall: str) -> dict[str, Any]:
    """What a block reduces to when a query is present and nothing bears on it.

    A count and the exact call that returns the block in full. Silence would be
    a lie by omission — the reader cannot tell "this file has no history" from
    "none of its history mentions what you asked" — and the full block is the
    padding that teaches an agent the tool is not worth calling.
    """
    return {"suppressed": total, "reason": "query-irrelevant", "recover_with": recall}


# --- Redirect ---------------------------------------------------------------
#
# What to return when nothing clears the floor. The premise of the whole tool is
# that a long low-relevance answer is worse than no answer: an agent that reads
# three unrelated records concludes the tool is not worth calling and greps for
# the rest of the session. So this names the tool that *can* answer, and says in
# one sentence why this one did not.
#
# It fires only when the floor is missed. Stapling it to a good answer as a
# hedge trains the same distrust from the other direction.

_RISK_MARKERS = ("break", "impact of changing", "safe to change", "blast radius")
_CONTEXT_MARKERS = ("file", "module", "package", "class", "function", "directory")


def redirect_for(query: str) -> dict[str, Any]:
    """``{"try_instead": [...], "reason": ...}`` for a question with no record.

    Routed on the question's shape rather than its subject, because the subject
    is exactly what this store was just found to know nothing about.
    """
    q = query.lower().strip()

    if any(m in q for m in _RISK_MARKERS):
        # Without get_risk (the core profile) the callers on a card answer "what breaks".
        tools = ["get_risk" if tool_listed("get_risk") else "get_context"]
    elif q.startswith(("what is", "what are", "what does", "what's")) and any(
        m in q for m in _CONTEXT_MARKERS
    ):
        tools = ["get_context"]
    elif q.startswith(("how ", "where ")):
        tools = ["get_answer", "search_codebase"]
    else:
        # A "why" with no record behind it is still a question about the code,
        # and get_answer reads the code rather than the decision store.
        tools = ["get_answer"]

    return {
        # Only tools this session lists; a narrowed surface may list none of them.
        "try_instead": [tool for tool in tools if tool_listed(tool)],
        "reason": (
            "No recorded rationale: no decision record covers this question. "
            "The store holds none carrying its terms, and the closest ones "
            "would be noise."
        ),
    }


def redirect_when_served(lanes: list[str], recall: str | None) -> dict[str, Any]:
    """The redirect for a call that missed the store but *answered anyway*.

    Once the relevance floor started rejecting target-anchored records, the
    branch that used to serve three unrelated decisions began serving this
    file's mined rationale comments instead — and on the two questions this was
    measured with, that lane carried the exact docstring each one was asking
    about, where ``get_answer`` scoped to the same file returned "No wiki hits"
    and unscoped returned a hedge that said its excerpts did not include the
    symbol.

    So the plain redirect is withdrawn here. Naming another tool beside a
    correct answer is worse than naming none: the agent pays for a second call
    to reach something weaker, and learns from that trade that this tool's
    answers are not to be acted on. What is left is the true and narrower
    statement — the *decision store* was silent, these other lanes were not.

    ``recall`` is None when no file was named: the lanes were then searched
    repository-wide by the question itself, so there is no file to recall.
    """
    served = " and ".join(lanes)
    if recall is None:
        return {
            "reason": (
                f"No decision record covers this question. The {served} below "
                "carry its terms. They are quoted from the code and its history, "
                "not a ruling: read them as evidence, not as the recorded reason."
            )
        }
    return {
        "reason": (
            f"No decision record covers this question. This file's {served} "
            "carry what the store does not. Read them here, as evidence from "
            "the code rather than as a ruling. For this file's full history, "
            f"unfiltered by the question: {recall}."
        )
    }


def redirect_when_governed() -> dict[str, Any]:
    """The reason for a miss that names a governed file.

    The card lists the file's accepted rules by title because they bind it
    whatever the question, but none of them answers it, so ``answer_basis``
    stays unset and the redirect stands.
    """
    return {
        "reason": (
            "No decision record answers this question. The rules listed on the "
            "named files govern them whatever the question; read them before "
            "changing those files."
        )
    }
