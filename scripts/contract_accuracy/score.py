#!/usr/bin/env python3
"""Contract scoreboard: read the contracts of pinned repositories and grade them.

    python scripts/contract_accuracy/score.py                    # every repository
    python scripts/contract_accuracy/score.py flagsmith sockshop # some of them
    python scripts/contract_accuracy/score.py --dump out/after   # and write every row

Exits 1 when a label reads worse than in ``baseline.json``. The ``repowise`` on
``PYTHONPATH`` is the one graded, so another checkout can be graded with this
script. Repositories are fetched at the commit ``repos.toml`` pins and only read:
none of their code is run. ``README.md`` has the rest.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tomllib
from collections import Counter, defaultdict
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "graph_accuracy")]
from grading import (  # noqa: E402
    FOUND,
    GUESSED,
    MISSED,
    REFUSED,
    WRONG,
    Found,
    Label,
    grade,
    moves,
    parse_labels,
)
from run import fetch_repo  # noqa: E402

DEFAULT_WORK_DIR = Path.home() / ".cache" / "repowise-contract-accuracy"


def read_contracts(name: str, repo: Path) -> list[Any]:
    """The contracts of the checkout at *repo*, with its symbols parsed and no index."""
    import structlog

    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(50))
    from repowise.core.ingestion import ASTParser, FileTraverser
    from repowise.core.workspace import contracts
    from repowise.core.workspace.code_api import CodeSurface
    from repowise.core.workspace.config import ContractConfig
    from repowise.core.workspace.extractors import build_message_type_index
    from repowise.core.workspace.extractors.base import make_exclude_predicate
    from repowise.core.workspace.repo_index import IndexedSymbol, RepoIndex, WorkspaceIndex

    repo = repo.resolve()
    parser = ASTParser()
    files = list(FileTraverser(repo).traverse())
    symbols = {
        s.id: IndexedSymbol(
            symbol_id=s.id,
            name=s.name,
            qualified_name=s.qualified_name,
            kind=s.kind,
            signature=s.signature,
            file_path=info.path,
            start_line=s.start_line,
            end_line=s.end_line,
            visibility=s.visibility,
            language=s.language,
        )
        for info in files
        for s in parser.parse_file(info, Path(info.abs_path).read_bytes()).symbols
    }
    index = RepoIndex.from_symbols(name, symbols.values(), repo_id=name)
    config = ContractConfig()
    exclude = make_exclude_predicate(tuple(config.exclude_globs))
    extraction = contracts._RepoExtraction(
        contract_config=config,
        exclude=exclude,
        code_surface=CodeSurface(),
        message_types=build_message_type_index(
            {name: repo}, exclude, config.contract_project_pattern
        ),
        services_by_repo={name: services_of(repo, {info.path for info in files})},
        workspace_index=WorkspaceIndex({name: index}),
    )
    found, _stats = asyncio.run(contracts._extract_one_repo(extraction, name, repo))
    return found


def services_of(repo: Path, paths: set[str]) -> Any:
    """The services an index of *repo* would store, from the build units of its files."""
    import networkx as nx

    from repowise.core.build_units.collect import collect_build_units
    from repowise.core.build_units.services import services_from_units
    from repowise.core.ingestion.resolvers.context import ResolverContext

    units = collect_build_units(
        ResolverContext(path_set=paths, stem_map={}, graph=nx.DiGraph(), repo_path=repo)
    )
    owned: dict[str, list[str]] = defaultdict(list)
    for path, unit_ids in units.file_owners.items():
        for unit_id in unit_ids:
            owned[unit_id].append(path)
    return services_from_units(units.units.values(), owned, paths)


def draw_links(found: dict[str, list[Any]], repos: dict[str, Path], root: Path) -> list[Any]:
    """The links inside each system: the repositories that share the part before ``/``."""
    from repowise.core.workspace.contracts import link_contracts
    from repowise.core.workspace.service_names import build_service_name_map

    systems: dict[str, list[str]] = defaultdict(list)
    for name in found:
        systems[name.partition("/")[0]].append(name)
    links = []
    for members in systems.values():
        names = build_service_name_map({m: repos[m].resolve() for m in members}, root.resolve())
        links += link_contracts([c for m in members for c in found[m]], {}, names).links
    return links


def write_dump(folder: Path, found: dict[str, list[Any]], links: list[Any]) -> None:
    """Every contract and link on a line, sorted, so two runs compare with ``diff -r``."""
    folder.mkdir(parents=True, exist_ok=True)
    files = {f"{name.replace('/', '-')}.contracts": rows for name, rows in found.items()}
    for name, rows in {**files, "links": links}.items():
        lines = sorted(json.dumps(row.to_dict(), sort_keys=True) + "\n" for row in rows)
        (folder / f"{name}.jsonl").write_text("".join(lines), encoding="utf-8", newline="\n")


def verdicts_of(labels: Iterable[Label], found: dict[str, list[Any]]) -> dict[str, str]:
    by_repo: dict[str, list[Label]] = defaultdict(list)
    for label in labels:
        by_repo[label.repo].append(label)
    verdicts: dict[str, str] = {}
    for name, contracts in found.items():
        rows = {
            Found(c.file_path, c.line or 0, c.contract_type, c.role, c.contract_id)
            for c in contracts
        }
        verdicts.update(grade(by_repo[name], rows))
    return verdicts


def report(
    labels: list[Label],
    before: dict[str, str],
    after: dict[str, str],
    found: dict[str, list[Any]],
    links: list[Any],
) -> None:
    print("| Repository | Type | Found | Missed | Wrong | Refused | Guessed |")
    print("|---|---|---|---:|---:|---:|---:|")
    groups: dict[tuple[str, str], list[str]] = defaultdict(list)
    for label in labels:
        if label.key in after:
            groups[label.repo.partition("/")[0], label.type].append(label.key)
            groups["**all**", ""].append(label.key)
    for (name, kind), keys in sorted(groups.items()):
        new, old = Counter(after[k] for k in keys), Counter(before.get(k) for k in keys)
        named = new[FOUND] + new[MISSED] + new[WRONG]
        was = "" if old[FOUND] == new[FOUND] else f"{old[FOUND]} -> "
        cells = [f"{was}{new[FOUND]} of {named}"]
        cells += [str(new[v]) for v in (MISSED, WRONG, REFUSED, GUESSED)]
        print(f"| {name} | {kind} | " + " | ".join(cells) + " |")
    linked = Counter(link.consumer_repo.partition("/")[0] for link in links)
    total = Counter(name.partition("/")[0] for name, rows in found.items() for _ in rows)
    print("\n| System | Contracts | Links |\n|---|---:|---:|")
    for name in sorted(total):
        print(f"| {name} | {total[name]} | {linked[name]} |")


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    ap.add_argument("names", nargs="*", help="repositories or systems to read (default: all)")
    ap.add_argument("--labels", type=Path, default=HERE / "labels.txt")
    ap.add_argument("--repos", type=Path, default=HERE / "repos.toml", help="the pinned list")
    ap.add_argument("--baseline", type=Path, default=HERE / "baseline.json")
    ap.add_argument("--update-baseline", action="store_true", help="store this run's verdicts")
    ap.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_DIR, help="holds the checkouts")
    ap.add_argument("--dump", type=Path, metavar="DIR", help="write every contract and link here")
    ap.add_argument("--jobs", type=int, default=2)
    return ap.parse_args()


def pick(specs: Iterable[str], wanted: set[str]) -> list[str]:
    """The repositories *wanted* names, by themselves or by their system; all when it is empty."""
    names = [n for n in specs if not wanted or wanted & {n, n.partition("/")[0]}]
    if unknown := wanted - {part for n in names for part in (n, n.partition("/")[0])}:
        raise SystemExit(f"not in the pinned list: {', '.join(sorted(unknown))}")
    return names


def main() -> int:
    args = parse_args()
    specs = tomllib.loads(args.repos.read_text(encoding="utf-8"))
    names = pick(specs, set(args.names))
    labels = parse_labels(args.labels.read_text(encoding="utf-8"))
    before = json.loads(args.baseline.read_text("utf-8")) if args.baseline.exists() else {}

    os.environ.update(OMP_NUM_THREADS="1", DO_NOT_TRACK="1")
    root = args.work_dir / "repos"
    repos = {name: fetch_repo(name, specs[name], root) for name in names}
    with ProcessPoolExecutor(args.jobs, max_tasks_per_child=1) as pool:
        running = {n: pool.submit(read_contracts, n, repos[n]) for n in names}
        found = {name: future.result() for name, future in running.items()}
    links = draw_links(found, repos, root)
    after = verdicts_of(labels, found)

    if args.dump:
        write_dump(args.dump, found, links)
    report(labels, before, after, found, links)
    if args.update_baseline:
        kept = {k: v for k, v in before.items() if k.partition(" ")[0] not in found}
        text = json.dumps(dict(sorted({**kept, **after}.items())), indent=2)
        args.baseline.write_text(text + "\n", encoding="utf-8", newline="\n")
        print(f"\nBaseline written: {args.baseline}")
        return 0
    better, worse = moves(before, after)
    for title, rows in (("Better", better), ("Worse", worse)):
        if rows:
            print(f"\n{title}\n" + "\n".join(f"- {row}" for row in rows))
    print("\n" + ("FAIL" if worse else "PASS"))
    return 1 if worse else 0


if __name__ == "__main__":
    sys.exit(main())
