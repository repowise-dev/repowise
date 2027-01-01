"""The template text of a repo report: one table, written from facts.

:func:`template_prose` fills ``report.prose`` with the shape every writer
fills and every renderer prints::

    {"writer": "template", "summary": str, "headline": str,
     "titles": {section: str}, "sections": {section: intro},
     "items": {item_id: text}, "setup": {action_id: text}}

Every sentence is written from an item's ``title_facts`` and a section's
counts, never from source text. A secret is a kind and a place: its value is
never in the facts, so it can never be in the text. A rule with no writer of
its own reads :func:`generic_item`, and :func:`has_writer` says which rules
have one, so a new rule is a visible gap rather than a silent placeholder.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from repowise.core.analysis.actions.rules._text import code, few, plural
from repowise.core.analysis.actions.rules.hygiene import PUBLIC_ENV_KIND, SECRET_KINDS
from repowise.core.analysis.dead_code.serving import NEED_A_LOOK_COMMAND, need_a_look_text
from repowise.core.analysis.health.biomarker_labels import biomarker_phrase
from repowise.core.analysis.health.fix_first.text import basename, uses_it
from repowise.core.analysis.health.grading import format_score
from repowise.core.analysis.security.paths import is_provider_key
from repowise.core.paste import paste_word

from .model import FirstLookReport, Item, SectionBlock, section_cap

WRITER = "template"

#: Section headings, in report order.
TITLES: dict[str, str] = {
    "security": "Security",
    "performance": "Performance",
    "health": "Code health: refactor first",
    "tests": "Tests and coverage",
    "dead_code": "Dead code",
    "docs": "Docs",
    "decisions": "Decisions",
    "hygiene": "Repo hygiene",
    "ownership": "Ownership",
}

_ROTATE = "Deleting the line is not enough: it stays in git history. Rotate {it} with its provider first."
_CHECK = (
    "Check whether {it} is a private credential first: a public app key is shipped on "
    "purpose. Rotate a private one with its provider, since deleting the line leaves it "
    "in git history."
)


def _num(value: Any) -> str:
    """A count with thousands separators; a float keeps one decimal."""
    if isinstance(value, float) and not value.is_integer():
        return f"{value:,.1f}"
    return f"{int(value or 0):,}"


def _pct(value: Any) -> str:
    return f"{float(value):.1f}%"


def _months(days: Any) -> str:
    months = max(1, round(int(days or 0) / 30))
    return "month" if months == 1 else f"{months} months"


def title(key: str) -> str:
    """The heading of section *key*; a plugin section reads its key."""
    return TITLES.get(key) or key.replace("_", " ").capitalize()


# ---------------------------------------------------------------------------
# Items: one writer per rule
# ---------------------------------------------------------------------------


def _secret(item: Item) -> str:
    f = item.title_facts
    # A group of kinds reads as what they share.
    rules = item.rules or (item.rule,)
    label = SECRET_KINDS.get(item.rule, "credential") if len(rules) == 1 else "hard-coded credential"
    count = int(f.get("locations") or len(item.locations) or 1)
    if not any(is_provider_key(r) for r in rules):
        # A keyword match: a public app key reads the same, so check before rotating.
        if count == 1:
            return (
                f"Check whether the {label} (value redacted) is a private credential; if it "
                "is, rotate it and read it from an environment variable."
            )
        return (
            f"Check whether the {_num(count)} {label}s (values redacted) are private "
            "credentials; rotate any that are and read them from environment variables."
        )
    if count == 1:
        return (
            f"Rotate the {label} (value redacted), then read it from an environment variable."
        )
    return (
        f"Rotate the {_num(count)} {label}s (values redacted), then read them from "
        "environment variables."
    )


def _public_env(item: Item) -> str:
    count = int(item.title_facts.get("locations") or len(item.locations) or 1)
    if count > 1:
        return (
            f"{_num(count)} secrets in public environment variables, values redacted. A web "
            "build ships them to every visitor: read each from a server-side variable instead."
        )
    return (
        "A secret in a public environment variable, value redacted. A web build ships it "
        "to every visitor: read it from a server-side variable instead."
    )


def _perf(item: Item) -> str:
    f = item.title_facts
    symbol = f.get("symbol")
    head = f"{code(symbol)}: {biomarker_phrase(item.rule)}." if symbol else (
        f"{biomarker_phrase(item.rule)[0].upper()}{biomarker_phrase(item.rule)[1:]}."
    )
    tail = []
    if f.get("role") == "request":
        tail.append("It runs on a request path.")
    sites = int(f.get("call_sites") or 0)
    if sites > 1:
        tail.append(f"Reached from {plural(sites, 'call site')}.")
    return " ".join([head, *tail])


#: Fix-first counts quoted after the title: the fact's label, and how a count reads.
#: An item is a function or class, so the count is its file's. The second label is
#: the first one's name in queues stored before 0.66.
_FIX_FACTS = (
    ("files that use its file", lambda n: uses_it(n, function=True)),
    ("files that import its file", lambda n: uses_it(n, function=True)),
    ("files that use its package", lambda n: uses_it(n, unit="package")),
    ("files that use its module", lambda n: uses_it(n, unit="module")),
    ("changes in 90 days", lambda n: f"{plural(n, 'change')} in 90 days"),
)


def _count(value: Any) -> int | None:
    try:
        return int(str(value).replace(",", ""))
    except ValueError:
        return None


def _fix(item: Item) -> str:
    f = item.title_facts
    facts: Mapping[str, Any] = f.get("facts") or {}
    head = str(f.get("title") or f.get("symbol") or "Refactor this code").rstrip(".")
    parts = [head + "."]
    detail = []
    if facts.get("finding") and facts.get("size"):
        size = str(facts["size"])
        # A title that already states the size keeps only the finding's name.
        detail.append(str(facts["finding"]) + ("" if size.split(",")[0] in head else f", {size}"))
    for key, reads in _FIX_FACTS:
        n = _count(facts.get(key))
        if n:
            detail.append(reads(n))
    if detail:
        parts.append("; ".join(detail) + ".")
    return " ".join(parts)


def _code_action(item: Item) -> str:
    """A Do next action in its own words: the step, then the counts behind it."""
    f = item.title_facts
    return f"{f.get('title')}. {f.get('impact') or ''}".strip()


def _lowest(item: Item) -> str:
    f = item.title_facts
    lines = f" over {plural(int(f['nloc']), 'code line')}" if f.get("nloc") else ""
    head = f"Health {f.get('score')}/10{lines}, one of the lowest-scoring production files."
    if not item.locations:
        return head
    path = paste_word(item.locations[0].path)
    if path is None:
        return head
    command = code(f"repowise health --file {path}")
    return f"{head} {command} lists the findings behind the score."


def _file_name(item: Item) -> str | None:
    """*item*'s first file by its base name, set in mono; ``None`` without one."""
    return code(basename(item.locations[0].path)) if item.locations else None


def _fragile(item: Item) -> str:
    f = item.title_facts
    name = _file_name(item)
    covered = f"{_pct(f.get('line_pct') or 0)} covered"
    head = f"{name} is {covered}, yet" if name else f"{covered}, yet"
    return (
        f"{head} {_num(f.get('fix_commits_90d'))} of its "
        f"{plural(int(f.get('commits_90d') or 0), 'commit')} in 90 days were bug fixes. "
        "Add tests before the next change."
    )


def _safe_exports(item: Item) -> str:
    f = item.title_facts
    count = int(f.get("symbols") or item.locations_total or 1)
    lines = f", {plural(int(f['lines']), 'line')}" if f.get("lines") else ""
    them = "it" if count == 1 else "them"
    return (
        f"{plural(count, 'unused export')}{lines}, safe to delete: nothing imports, calls "
        f"or loads {them}. Remove only the {'name' if count == 1 else 'names'} listed."
    )


def _unreachable(item: Item) -> str:
    f = item.title_facts
    lines = f" ({plural(int(f['lines']), 'line')})" if f.get("lines") else ""
    return (
        f"Nothing reaches this file{lines}. Check that nothing loads it by path, then delete it."
    )


def _doc_refs(item: Item) -> str:
    f = item.title_facts
    count = int(f.get("references") or item.locations_total or 1)
    doc = item.locations[0].path if item.locations else None
    # An anchor in the document itself reads as ``#anchor``.
    targets = [
        "#" + t.split("#", 1)[1] if doc and t.startswith(f"{doc}#") else str(t)
        for t in f.get("targets") or ()
    ]
    shown = ", ".join(code(t) for t in targets[:3])
    more = f" and {_num(count - 3)} more" if count > 3 and targets else ""
    if "anchor" in (f.get("kinds") or ()) and "path" not in (f.get("kinds") or ()):
        what = f"{plural(count, 'anchor')} that match no heading"
    else:
        what = f"{plural(count, 'reference')} to something that no longer exists"
    return f"{what[0].upper()}{what[1:]}" + (f": {shown}{more}." if shown else ".")


def _stale_decision(item: Item) -> str:
    f = item.title_facts
    name, files = f.get("title"), list(f.get("files") or ())
    which = f'The decision "{name}"' if name else "An accepted decision"
    named = f": {few(files, total=f.get('files_total'))}" if files else ""
    return f"{which} governs files that changed since it was accepted{named}. Check it still holds."


def _cycle(item: Item) -> str:
    n = int(item.title_facts.get("files") or item.locations_total or 2)
    return f"{_num(n)} files in a loop. {_cut(item.title_facts)}"


def _cut(f: Mapping[str, Any]) -> str:
    """The link that opens the loop, where one is enough."""
    if not f.get("cut_in"):
        return "To open it: move what they share into a module none of them imports back."
    names = ", ".join(code(n) for n in f.get("imports_only") or ())
    lead = "One way to open it" if f.get("other_cuts_as_light") else "To open it"
    return f"{lead}: {_link(f['cut_in'], f['cut_import_of'], f'only {names} from ' if names else '')}."


def _link(importer: str, imported: str, only: str = "") -> str:
    return f"{code(_short(importer, imported))} imports {only}{code(_short(imported, importer))}"


def _short(path: str, other: str) -> str:
    """*path*'s name, with as many folders as tell it from *other* (two ``index.ts``)."""
    parts = path.split("/")
    for n in range(1, len(parts)):
        tail = "/".join(parts[-n:])
        if not f"/{other}".endswith(f"/{tail}"):
            return tail
    return path


def _vendored(item: Item) -> str:
    n = int(item.title_facts.get("files") or item.locations_total or 1)
    them = "it" if n == 1 else "them"
    return (
        f"{plural(n, 'vendored file')} in the code tree. Move {them} under a vendor or "
        f"third_party folder, so tools and reviewers skip {them}."
    )


def _bus_factor(item: Item) -> str:
    f = item.title_facts
    return (
        f"In {_num(f.get('bus_factor_1'))} of "
        f"{plural(int(f.get('components') or 0), 'component')}, one person is the primary "
        "owner of over half the owned files. Pair a second reviewer on them."
    )


ItemWriter = Callable[[Item], str]

#: Writer per ``(section, rule)``; ``(section, None)`` covers a section whose rule
#: is an open vocabulary (a performance marker, a Fix-first kind).
ITEM_WRITERS: dict[tuple[str, str | None], ItemWriter] = {
    **{("security", kind): _secret for kind in SECRET_KINDS},
    ("security", PUBLIC_ENV_KIND): _public_env,
    ("performance", None): _perf,
    ("health", "lowest_health_file"): _lowest,
    **{
        ("health", rule): _code_action
        for rule in ("fresh_regressions", "fragile_file", "fix_concentration")
    },
    ("health", None): _fix,
    ("tests", "fragile_measured_coverage"): _fragile,
    ("dead_code", "safe_to_delete"): _safe_exports,
    ("dead_code", "unreachable_file"): _unreachable,
    ("docs", "broken_doc_refs"): _doc_refs,
    ("decisions", "stale_decision"): _stale_decision,
    ("hygiene", "import_cycle"): _cycle,
    ("hygiene", "vendored_in_tree"): _vendored,
    ("ownership", "bus_factor"): _bus_factor,
}


def _writer(item: Item) -> ItemWriter | None:
    return ITEM_WRITERS.get((item.section, item.rule)) or ITEM_WRITERS.get((item.section, None))


def has_writer(section: str, rule: str) -> bool:
    """Whether ``(section, rule)`` has text of its own rather than :func:`generic_item`."""
    return (section, rule) in ITEM_WRITERS or (section, None) in ITEM_WRITERS


def generic_item(item: Item) -> str:
    """The text of a rule no writer covers (a plugin section's): its rule and place."""
    where = f" in {code(item.locations[0].path)}" if item.locations else ""
    return f"{item.rule.replace('_', ' ').capitalize()}{where}."


def item_text(item: Item) -> str:
    """The template sentence for *item*."""
    writer = _writer(item)
    return writer(item) if writer is not None else generic_item(item)


# ---------------------------------------------------------------------------
# Section intros: one writer per section, from its counts
# ---------------------------------------------------------------------------


def _security_intro(block: SectionBlock) -> str:
    history = int(block.facts.get("history_only") or 0)
    also = (
        f" {plural(history, 'credential')} also sit in git history only: rotate those too."
        if history
        else ""
    )
    if not block.items:
        return "No live secrets in tracked files." + also
    kinds = {r for i in block.items for r in (i.rules or (i.rule,))}
    if len(kinds) == 1 and next(iter(kinds)) in SECRET_KINDS:
        label = SECRET_KINDS[next(iter(kinds))]
        held = f"{'an' if label[0] in 'AEIOU' else 'a'} {label}"
    else:
        held = "a credential"
    files = len(_secret_files(block))
    verb = "holds" if files == 1 else "hold"
    # One keyword match in the block and the intro checks first; each item says its own step.
    step = _ROTATE if all(is_provider_key(k) for k in kinds) else _CHECK
    rotate = step.format(it="it" if files == 1 else "each one")
    return f"{plural(files, 'tracked file')} {verb} {held}. {rotate}{also}"


def _secret_files(block: SectionBlock) -> set[str]:
    return {loc.path for i in block.items for loc in i.locations}


def _performance_intro(block: SectionBlock) -> str:
    n = len(block.items)
    total = int(block.facts.get("production_causes") or 0)
    of = f", of {_num(total)} found in production code" if total > n else ""
    worth = "is" if n == 1 else "are"
    return f"{plural(n, 'cause')} {worth} worth fixing now{of}."


def _health_intro(block: SectionBlock) -> str:
    accuracy = block.facts.get("defect_accuracy")
    lead = _defect_line(accuracy) + " " if accuracy else ""
    landing = any(i.rule == "fragile_file" for i in block.items)
    first = "the files bug fixes keep landing in, then " if landing else ""
    return lead + f"Start with {first}the Fix-first items, then the lowest-scoring files."


def _defect_line(stat: Mapping[str, Any]) -> str:
    line = (
        f"{_num(stat['hits'])} of the {_num(stat['k'])} lowest-health files had a bug fix "
        f"in the last {_months(stat.get('window_days'))}"
    )
    if stat.get("lift") is not None and stat.get("base_rate") is not None:
        # One decimal, as every surface shows the multiplier.
        lift = float(stat["lift"])
        line += f", {lift:.1f}x the {round(float(stat['base_rate']) * 100)}% baseline"
    return line + "."


def _tests_intro(block: SectionBlock) -> str:
    f = block.facts
    if not f.get("files_measured"):
        return "No coverage report recorded yet."
    parts = []
    if f.get("line_pct") is not None:
        parts.append(f"{_pct(f['line_pct'])} of lines")
    if f.get("branch_pct") is not None:
        parts.append(f"{_pct(f['branch_pct'])} of branches")
    measured = plural(int(f["files_measured"]), "measured file")
    text = (
        f"{' and '.join(parts)} covered across {measured}."
        if parts
        else f"Coverage from {measured}."
    )
    if f.get("partial"):
        text += " Some report paths did not map to files in the index."
    if block.items:
        where = "this file" if len(block.items) == 1 else "these files"
        text += f" Bug fixes keep landing where coverage is lowest: add tests to {where} first."
    return text


def _dead_intro(block: SectionBlock) -> str:
    f = block.facts
    parts = []
    safe = int(f.get("safe_exports") or 0)
    files = sum(1 for i in block.items if i.rule == "safe_to_delete")
    if safe:
        parts.append(
            f"{plural(safe, 'unused export')} {'is' if safe == 1 else 'are'} safe to delete "
            f"({plural(files, 'file')})"
        )
    unreachable = int(f.get("unreachable_files") or 0)
    if unreachable:
        parts.append(
            f"{plural(unreachable, 'file')} nothing reaches (check each one, then delete)"
        )
    text = (" and ".join(parts) + ".") if parts else ""
    rest = int(f.get("not_listed") or 0)
    if rest:
        text += f" {plural(rest, 'other finding')} {'is' if rest == 1 else 'are'} in the app."
    if more := need_a_look_text(int(f.get("need_a_look") or 0), f"`{NEED_A_LOOK_COMMAND}`"):
        text += f" {more}."
    return text.strip()


def _docs_intro(block: SectionBlock) -> str:
    refs = sum(int(i.title_facts.get("references") or 0) for i in block.items)
    n = len(block.items)
    return f"{plural(n, 'document')} {'has' if n == 1 else 'have'} broken references ({_num(refs)} in all)."


def _decisions_intro(block: SectionBlock) -> str:
    n = len(block.items)
    accepted = int(block.facts.get("accepted") or 0)
    head = (
        f"{_num(n)} of the {_num(accepted)} decisions in force"
        if accepted >= n
        else f"{plural(n, 'decision')} in force"
    )
    text = f"{head} to review: the files they govern changed after they were accepted."
    cap = section_cap(block.key)
    if n > cap:
        text += f" Check that each still holds, these {_num(cap)} first."
    return text


def _hygiene_intro(block: SectionBlock) -> str:
    cycles = sum(1 for i in block.items if i.rule == "import_cycle")
    inside = int(block.facts.get("cycles_inside_folder") or 0)
    vendored = sum(
        int(i.title_facts.get("files") or 0) for i in block.items if i.rule == "vendored_in_tree"
    )
    parts = []
    if cycles:
        runs = "runs" if cycles == 1 else "run"
        parts.append(
            f"{plural(cycles, 'static import cycle')} {runs} between folders. The files in such a "
            "loop depend on each other, so they are harder to move or change one at a time."
        )
    if inside:
        # Said beside another finding only: a loop inside one folder is no item.
        named = f"{_num(inside)} more" if cycles else plural(inside, "static import cycle")
        parts.append(f"{named} {'stays' if inside == 1 else 'stay'} inside one folder.")
    if vendored:
        parts.append(f"{plural(vendored, 'vendored file')} inside the code tree.")
    return " ".join(parts)


def _ownership_intro(block: SectionBlock) -> str:
    n = int(block.facts.get("components") or 0)
    single = sum(int(i.title_facts.get("bus_factor_1") or 0) for i in block.items)
    if not single:
        return (
            f"In none of {plural(n, 'component')} is one person the primary owner of over "
            "half the owned files. Owners are counted, never named."
        )
    return (
        f"In {_num(single)} of {plural(n, 'component')}, one person is the primary owner of "
        "over half the owned files: a standing risk to plan around, not a task to finish. Owners "
        "are counted, never named."
    )


SECTION_WRITERS: dict[str, Callable[[SectionBlock], str]] = {
    "security": _security_intro,
    "performance": _performance_intro,
    "health": _health_intro,
    "tests": _tests_intro,
    "dead_code": _dead_intro,
    "docs": _docs_intro,
    "decisions": _decisions_intro,
    "hygiene": _hygiene_intro,
    "ownership": _ownership_intro,
}


def section_text(block: SectionBlock) -> str:
    writer = SECTION_WRITERS.get(block.key)
    if writer is None:
        return f"{plural(len(block.items), 'item')}."
    return writer(block)


# ---------------------------------------------------------------------------
# The summary and the headline
# ---------------------------------------------------------------------------

#: What the summary says about the first item to do, by section: the clause
#: after its name.
_START_WHY: dict[str, str] = {
    "security": "which holds a live secret",
    "performance": "where a performance cause is worth fixing now",
    "health": "the first refactor to do",
    "tests": "where bug fixes keep landing",
    "dead_code": "which nothing reaches",
    "docs": "where references are broken",
    "hygiene": "part of an import cycle",
}

#: The same for a rule whose reason is not its section's.
_START_WHY_RULE: dict[str, str] = {
    "fragile_file": "where bug fixes keep landing",
    "fix_concentration": "in the folder bug fixes keep landing in",
    "fresh_regressions": "which recent commits made worse",
}


def _is_provider_item(item: Item) -> bool:
    """Whether every rule of *item* is a provider's key format (rotate, not check)."""
    return all(is_provider_key(r) for r in (item.rules or (item.rule,)))


def _start_with(item: Item) -> str:
    """The summary's last sentence: the first item to do, by name and why."""
    symbol = item.title_facts.get("symbol") if item.section == "health" else None
    name = code(str(symbol)) if symbol else _file_name(item)
    why = _START_WHY_RULE.get(item.rule) or _START_WHY.get(item.section)
    if item.section == "security" and not _is_provider_item(item):
        why = "which holds a hard-coded credential to check"
    if name is None:
        return f"Start with {title(item.section).split(':')[0]}."
    return f"Start with {name}, {why}." if why else f"Start with {name}."


def _need(n: int) -> str:
    return "needs" if n == 1 else "need"


def _secret_risk(report: FirstLookReport) -> str:
    """The security half of the risk line. A provider key format is rotated; a
    keyword match is checked first, as its section says, so the two are
    counted apart."""
    security = next((b for b in report.sections if b.key == "security"), None)
    counts = {True: 0, False: 0}
    for i in security.items if security else ():
        counts[_is_provider_item(i)] += max(i.locations_total, 1)
    keys, matches = counts[True], counts[False]
    check = f"{plural(matches, 'hard-coded credential')}"
    if not keys:
        return f"{check} in tracked files {_need(matches)} checking first." if matches else ""
    line = f"{plural(keys, 'live secret')} in tracked files {_need(keys)} rotating first"
    return line + (f", and {check} {_need(matches)} checking." if matches else ".")


def _defect_risk(report: FirstLookReport) -> str:
    """The measured defect half of the risk line."""
    for fact in report.repo.get("headline_facts") or ():
        if fact.get("id") == "defect_accuracy" and fact.get("k"):
            hits, k = int(fact["hits"]), int(fact["k"])
            share = "every one" if hits == k else _num(hits)
            return (
                f"The risk is concentrated: {share} of the {_num(k)} lowest-scoring files "
                f"needed a bug fix in the last {_months(fact.get('window_days'))}."
            )
    return ""


def _risk_line(report: FirstLookReport) -> str:
    """Where the risk sits: secrets first, else the measured defect line."""
    return _secret_risk(report) or _defect_risk(report)


def _summary(report: FirstLookReport) -> str:
    """A conclusion in two or three sentences: how the code is, where the risk
    sits, and the one thing to start with."""
    health = report.repo.get("health") or {}
    parts = []
    if health.get("score") is not None:
        band = f", {health['band_label']}" if health.get("band_label") else ""
        # Floored as every page shows the score, so the sentence and the figure agree.
        parts.append(f"Health is {format_score(float(health['score']))} out of 10{band}.")
    first = report.item(report.top[0]) if report.top else None
    if first is None:
        parts.append("Nothing to act on was found at the precision this report lists.")
        return " ".join(parts)
    risk = _risk_line(report)
    if risk:
        parts.append(risk)
    parts.append(_start_with(first))
    return " ".join(parts)


def _headline(report: FirstLookReport) -> str:
    for fact in report.repo.get("headline_facts") or ():
        if fact.get("id") == "defect_accuracy":
            return _defect_line(fact)
    return ""


def template_prose(report: FirstLookReport) -> dict[str, Any]:
    """The template text for every section, item and setup step of *report*."""
    return {
        "writer": WRITER,
        "summary": _summary(report),
        "headline": _headline(report),
        "titles": {b.key: title(b.key) for b in report.sections},
        "sections": {b.key: section_text(b) for b in report.sections},
        "items": {i.id: item_text(i) for i in report.items()},
        "setup": {s.action_id: s.title for s in report.setup},
    }


def _first_place(item: Mapping[str, Any]) -> tuple[str | None, int]:
    """*item*'s first place as ``path:line`` (``None`` without one) and how many others it names."""
    locations = item.get("locations") or ()
    # A file's symbols on one line are one place, as the report's chips show them.
    places = list(dict.fromkeys((loc["path"], loc.get("line")) for loc in locations))
    if not places:
        return None, 0
    path, line = places[0]
    unlisted = max(int(item.get("locations_total") or 0) - len(locations), 0)
    return (f"{path}:{line}" if line else path), len(places) - 1 + unlisted


def top_items_summary(report_json: Mapping[str, Any], n: int | None = None) -> list[dict[str, Any]]:
    """The "Do these first" lines of a report's JSON, as the Markdown export writes them.

    One dict per listed item, in order (the first *n*, all when ``None``):
    ``id``, ``section``, ``title`` (the section heading before any colon),
    ``text`` (the item's prose on one line, backtick spans kept), ``where``
    (its first place as ``path:line`` or ``path``; ``None`` when it names
    none), ``more`` (how many other places it names) and ``item`` (the item's
    JSON). *report_json* is ``FirstLookReport.to_json()``, the living report's,
    or a document :func:`.write.render_document` returned.
    """
    by_id = {
        i["id"]: (s, i) for s in report_json.get("sections") or () for i in s.get("items") or ()
    }
    prose = report_json.get("prose") or {}
    titles, texts = prose.get("titles") or {}, prose.get("items") or {}
    ids = [i for i in report_json.get("top") or () if i in by_id]
    out = []
    for item_id in ids if n is None else ids[:n]:
        section, item = by_id[item_id]
        where, more = _first_place(item)
        out.append(
            {
                "id": item_id,
                "section": section["key"],
                "title": str(titles.get(section["key"]) or section["key"]).split(":")[0],
                "text": " ".join(str(texts.get(item_id) or "").split()),
                "where": where,
                "more": more,
                "item": item,
            }
        )
    return out


__all__ = [
    "ITEM_WRITERS",
    "SECTION_WRITERS",
    "TITLES",
    "WRITER",
    "generic_item",
    "has_writer",
    "item_text",
    "section_text",
    "template_prose",
    "title",
    "top_items_summary",
]
