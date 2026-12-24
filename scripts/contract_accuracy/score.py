#!/usr/bin/env python3
"""Contract scoreboard: read the contracts of pinned repositories and grade them.

Two grades: the calls read (``labels.txt``) and the connections between services
shown (``connections.txt``, in the setups of ``workspaces.toml``).

    python scripts/contract_accuracy/score.py                    # every repository
    python scripts/contract_accuracy/score.py flagsmith sockshop # some of them
    python scripts/contract_accuracy/score.py --dump out/after   # and write every row
    python scripts/contract_accuracy/score.py --index sockshop   # read from a real index

Exits 1 when a label or a connection reads worse than in ``baseline.json`` or
``connections_baseline.json``. The ``repowise`` on ``PYTHONPATH`` is the one graded,
so another checkout can be graded with this script. Repositories are fetched at the
commit ``repos.toml`` pins and only read: none of their code is run. ``README.md``
has the rest.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
import shutil
import subprocess
import sys
import tomllib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "graph_accuracy")]
from connections import (  # noqa: E402
    Result,
    connection_moves,
    grade_connections,
    interval,
    parse_connections,
)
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
#: The two ways to read a repository, named in the output.
NO_INDEX = "no index (symbols only, no stored graph)"
INDEXED = "real index, compared with baselines read without one"


def build_index(name: str, repo: Path) -> None:
    """Index the checkout at *repo* with the graded ``repowise``, as ``init`` does."""
    shutil.rmtree(repo / ".repowise", ignore_errors=True)
    command = [sys.executable, "-m", "repowise.cli.main", "init", str(repo), "--index-only", "-y"]
    # A checkout can hold others, each indexed by its own call.
    command += ["--no-workspace", "--no-editor-setup"]
    env = {**os.environ, "REPOWISE_SKIP_EDITOR_SETUP": "1"}  # also skips repairs of editor hooks
    done = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace", env=env)
    # 2: finished, with warnings.
    if done.returncode not in (0, 2) or not (repo / ".repowise" / "wiki.db").is_file():
        raise SystemExit(f"{name}: init failed\n{(done.stdout + done.stderr)[-2000:]}")


async def _stored_index(name: str, repo: Path) -> tuple[Any, Any]:
    """The index and the services that ``init`` stored for *repo*."""
    from repowise.core.workspace.repo_index import load_services_by_repo, open_repo_index

    services = await load_services_by_repo({name: repo})
    return await open_repo_index(name, repo), services[name]


def _parsed_index(name: str, repo: Path) -> tuple[Any, Any]:
    """An index of *repo* with its symbols and no stored graph, and its services."""
    from repowise.core.ingestion import ASTParser, FileTraverser
    from repowise.core.workspace.repo_index import IndexedSymbol, RepoIndex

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
    return index, services_of(repo, {info.path for info in files})


def read_contracts(name: str, repo: Path, indexed: bool = False) -> tuple[list[Any], Any]:
    """The contracts and the services of the checkout at *repo*: from a real index when
    *indexed*, else with its symbols parsed and no stored graph."""
    import structlog

    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(50))
    repo = repo.resolve()
    if indexed:
        build_index(name, repo)
    return asyncio.run(_read_contracts(name, repo, indexed))


async def _read_contracts(name: str, repo: Path, indexed: bool) -> tuple[list[Any], Any]:
    from repowise.core.workspace import contracts
    from repowise.core.workspace.code_api import CodeSurface
    from repowise.core.workspace.config import ContractConfig
    from repowise.core.workspace.extractors import build_message_type_index
    from repowise.core.workspace.extractors.base import make_exclude_predicate
    from repowise.core.workspace.repo_index import WorkspaceIndex

    index, services = await _stored_index(name, repo) if indexed else _parsed_index(name, repo)
    opened = WorkspaceIndex({name: index})
    config = ContractConfig()
    exclude = make_exclude_predicate(tuple(config.exclude_globs))
    try:
        extraction = contracts._RepoExtraction(
            contract_config=config,
            exclude=exclude,
            code_surface=CodeSurface(),
            message_types=build_message_type_index(
                {name: repo}, exclude, config.contract_project_pattern
            ),
            services_by_repo={name: services},
            workspace_index=opened,
        )
        found, _stats = await contracts._extract_one_repo(extraction, name, repo)
    finally:
        if indexed:
            await opened.close()
    return found, services


def services_of(repo: Path, paths: set[str]) -> Any:
    """The services an index of *repo* would store, from the build units of its files."""
    import networkx as nx

    from repowise.core.build_units.collect import collect_build_units
    from repowise.core.build_units.services import services_of_index
    from repowise.core.ingestion.resolvers.context import ResolverContext

    ctx = ResolverContext(path_set=paths, stem_map={}, graph=nx.DiGraph(), repo_path=repo)
    return services_of_index(collect_build_units(ctx), paths)


def link_together(
    found: dict[str, list[Any]], repos: dict[str, Path], root: Path, services: dict[str, Any]
) -> Any:
    """The match state of the repositories in *found* as one workspace at *root*."""
    from repowise.core.workspace.contracts import link_contracts
    from repowise.core.workspace.service_names import build_service_name_map

    paths = {n: repos[n].resolve() for n in found}
    services = {n: services[n] for n in found}
    names = build_service_name_map(paths, root.resolve(), services)
    return link_contracts([c for rows in found.values() for c in rows], {}, names, services)


def draw_links(
    found: dict[str, list[Any]], repos: dict[str, Path], root: Path, services: dict[str, Any]
) -> list[Any]:
    """The links inside each system: the repositories that share the part before ``/``."""
    systems: dict[str, dict[str, list[Any]]] = defaultdict(dict)
    for name, rows in found.items():
        systems[name.partition("/")[0]][name] = rows
    states = [link_together(rows, repos, root, services) for rows in systems.values()]
    return [link for state in states for link in state.links]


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


def nest(
    workspace: str, spec: dict[str, Any], specs: dict[str, Any], root: Path
) -> dict[str, Path]:
    """The checkouts of a workspace whose repositories sit in one of them, ignored by its git."""
    outer = spec["inside"]
    home = fetch_repo(outer, specs[outer], root / workspace)
    folders = {name: name.rpartition("/")[2] for name in spec["repos"] if name != outer}
    ignored = "".join(f"/{folder}/\n" for folder in folders.values())
    (home / ".git" / "info").mkdir(exist_ok=True)
    (home / ".git" / "info" / "exclude").write_text(ignored, encoding="utf-8")
    inner = {name: fetch_repo(folder, specs[name], home) for name, folder in folders.items()}
    return {outer: home, **inner}


def link_id(link: Any) -> tuple[str, ...]:
    return (
        link.consumer_repo,
        link.consumer_file,
        link.contract_id,
        link.provider_repo,
        link.provider_file,
    )


def report_connections(results: dict[str, Result], workspaces: dict[str, Any]) -> None:
    """The tables of the pairs shown, by system, kind, setup and set, then each miss."""
    counted = {name: r for name, r in results.items() if "set" in workspaces[name]}
    print(
        "\n| Connections | Shown | Missed | Wrong | Cannot be read | Outside named | Unplaced links |"
    )
    print("|---|---|---:|---:|---:|---|---:|")
    for name, r in counted.items():
        named = f"{sum(r.external.values())} of {len(r.external)}"
        cells = [name, f"{len(r.found)} of {len(r.real)}", len(r.missed), len(r.wrong)]
        print("| " + " | ".join(map(str, [*cells, r.runtime, named, r.unplaced])) + " |")

    groups: dict[str, list[tuple[bool, bool]]] = defaultdict(list)  # (is real, is shown)
    for name, r in counted.items():
        spec = workspaces[name]
        rows = [(c.kind, True, c.key in r.found) for c in r.real]
        rows += [(key.rpartition("(")[2][:-1], False, True) for key in r.wrong]
        for kind, real, shown in rows:
            for group in ("all", f"set: {spec['set']}", f"kind: {kind}", f"setup: {spec['setup']}"):
                groups[group].append((real, shown))
    print("\n| Pairs | Recall | Precision |\n|---|---|---|")
    for group, rows in sorted(groups.items()):
        real, shown = [s for r, s in rows if r], [r for r, s in rows if s]
        print(f"| {group} | {_share(sum(real), len(real))} | {_share(sum(shown), len(shown))} |")

    missed = [(why, key) for r in counted.values() for key, why in r.missed.items()]
    if missed:
        print("\nMissed\n" + "\n".join(f"- {key}: {why}" for why, key in sorted(missed)))
    wrong = {key: link for r in results.values() for key, link in r.wrong.items()}
    if wrong:
        print("\nShown, not real\n" + "\n".join(f"- {k}: {v}" for k, v in sorted(wrong.items())))


def _share(hits: int, total: int) -> str:
    if not total:
        return "none"
    low, high = interval(hits, total)
    return f"{hits} of {total}, {hits / total:.0%} ({low:.0%} to {high:.0%})"


def report_setups(
    results: dict[str, Result], links: dict[str, list[Any]], workspaces: dict[str, Any]
) -> dict[str, str]:
    """Print each workspace by setup; return the links that change when a system has company."""
    changed: dict[str, set[str]] = {}
    rows: dict[str, str] = {}
    for name in results:
        members = set(workspaces[name]["repos"])
        for alone in results:
            repos = set(workspaces[alone]["repos"])
            if alone == name or "inside" in workspaces[alone] or not repos <= members:
                continue
            inside = {
                link_id(x)
                for x in links[name]
                if x.consumer_repo in repos and x.provider_repo in repos
            }
            before = {link_id(x) for x in links[alone]}
            changed.setdefault(name, set())
            for link in inside ^ before:
                verdict = "gone beside others" if link in before else "only beside others"
                key = f"{name} | link: {' '.join(link)}"
                changed[name].add(key)
                rows[key] = verdict
    print("\n| Setup | Workspace | Shown | Wrong | Unplaced links | Links changed by company |")
    print("|---|---|---|---:|---:|---:|")
    for name, r in sorted(results.items(), key=lambda item: workspaces[item[0]]["setup"]):
        cells = [workspaces[name]["setup"], name, f"{len(r.found)} of {len(r.real)}", len(r.wrong)]
        company = len(changed[name]) if name in changed else ""
        print("| " + " | ".join(map(str, [*cells, r.unplaced, company])) + " |")
    return rows


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    ap.add_argument("names", nargs="*", help="repositories, systems or workspaces (default: all)")
    ap.add_argument("--labels", type=Path, default=HERE / "labels.txt")
    ap.add_argument("--repos", type=Path, default=HERE / "repos.toml", help="the pinned list")
    ap.add_argument("--baseline", type=Path, default=HERE / "baseline.json")
    ap.add_argument("--connections", type=Path, default=HERE / "connections.txt")
    ap.add_argument("--workspaces", type=Path, default=HERE / "workspaces.toml")
    ap.add_argument("--connections-baseline", type=Path, default=HERE / "connections_baseline.json")
    ap.add_argument("--update-baseline", action="store_true", help="store this run's verdicts")
    ap.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_DIR, help="holds the checkouts")
    ap.add_argument("--dump", type=Path, metavar="DIR", help="write every contract and link here")
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument(
        "--index", action="store_true", help="index each repository first, as init does"
    )
    args = ap.parse_args(argv)
    if args.index and args.update_baseline:
        ap.error("--update-baseline: the baselines hold the reading without an index")
    return args


def connection_verdicts(results: dict[str, Result]) -> dict[str, str]:
    """``found``, ``missed`` or ``wrong`` for each pair of each workspace."""
    return {
        f"{name} | {key}": verdict
        for name, r in results.items()
        for verdict, keys in ((FOUND, r.found), (MISSED, r.missed), (WRONG, r.wrong))
        for key in keys
    }


def _stored(path: Path) -> dict[str, str]:
    return json.loads(path.read_text("utf-8")) if path.exists() else {}


def _store(
    path: Path, before: dict[str, str], after: dict[str, str], was_read: Callable[[str], bool]
) -> None:
    """Write this run's verdicts over the stored ones of what it read."""
    kept = {key: verdict for key, verdict in before.items() if not was_read(key)}
    text = json.dumps(dict(sorted({**kept, **after}.items())), indent=2, ensure_ascii=False)
    path.write_text(text + "\n", encoding="utf-8", newline="\n")
    print(f"\nBaseline written: {path}")


def pick(specs: Iterable[str], wanted: set[str]) -> list[str]:
    """The repositories *wanted* names, by themselves or by their system; all when it is empty."""
    names = [n for n in specs if not wanted or wanted & {n, n.partition("/")[0]}]
    if unknown := wanted - {part for n in names for part in (n, n.partition("/")[0])}:
        raise SystemExit(f"not in the pinned list: {', '.join(sorted(unknown))}")
    return names


def main() -> int:
    args = parse_args()
    specs = tomllib.loads(args.repos.read_text(encoding="utf-8"))
    workspaces = tomllib.loads(args.workspaces.read_text(encoding="utf-8"))
    wanted = {r for n in args.names for r in workspaces.get(n, {"repos": [n]})["repos"]}
    names = pick(specs, wanted)
    labels = parse_labels(args.labels.read_text(encoding="utf-8"))
    services, connections = parse_connections(args.connections.read_text(encoding="utf-8"))
    before, shown_before = _stored(args.baseline), _stored(args.connections_baseline)
    workspaces = {n: spec for n, spec in workspaces.items() if set(spec["repos"]) <= set(names)}

    os.environ.update(OMP_NUM_THREADS="1", DO_NOT_TRACK="1")
    root = args.work_dir / "repos"
    repos = {name: fetch_repo(name, specs[name], root) for name in names}
    nested = {
        name: nest(name, spec, specs, args.work_dir / "nested")
        for name, spec in workspaces.items()
        if "inside" in spec
    }
    with ProcessPoolExecutor(args.jobs, max_tasks_per_child=1) as pool:
        running = {n: pool.submit(read_contracts, n, repos[n], args.index) for n in names}
        inside = {
            name: {
                repo: pool.submit(read_contracts, repo, path, args.index)
                for repo, path in paths.items()
            }
            for name, paths in nested.items()
        }
        read = {name: future.result() for name, future in running.items()}
        read_inside = {
            name: {repo: future.result() for repo, future in reads.items()}
            for name, reads in inside.items()
        }
    found, homes = ({n: r[i] for n, r in read.items()} for i in (0, 1))
    results, workspace_links = {}, {}
    for name, spec in workspaces.items():
        reads = read_inside.get(name) or {r: read[r] for r in spec["repos"]}
        # Linking writes on the contracts it reads, so each workspace gets its own.
        rows = {r: copy.deepcopy(contracts) for r, (contracts, _) in reads.items()}
        where = args.work_dir / "nested" / name if name in nested else root
        folders = {r: at for r, (_, at) in reads.items()}
        state = link_together(rows, nested.get(name, repos), where, folders)
        workspace_links[name] = [*state.links, *state.service_links]
        contracts = [c for of_repo in rows.values() for c in of_repo]
        results[name] = grade_connections(
            services, connections, contracts, workspace_links[name], spec["repos"]
        )
    links = draw_links(found, repos, root, homes)
    after, shown = verdicts_of(labels, found), connection_verdicts(results)

    if args.dump:
        write_dump(args.dump, found, links)
    print(f"Mode: {INDEXED if args.index else NO_INDEX}\n")
    report(labels, before, after, found, links)
    if results:
        report_connections(results, workspaces)
        shown |= report_setups(results, workspace_links, workspaces)
    shown_before = {k: v for k, v in shown_before.items() if k.partition(" | ")[0] in results}
    if args.update_baseline:
        _store(args.baseline, before, after, lambda k: k.partition(" ")[0] in found)
        stored = _stored(args.connections_baseline)
        _store(args.connections_baseline, stored, shown, lambda k: k.partition(" | ")[0] in results)
        return 0
    better, worse = moves(before, after)
    for side, rows in zip((better, worse), connection_moves(shown_before, shown), strict=True):
        side += rows
    for title, rows in (("Better", better), ("Worse", worse)):
        if rows:
            print(f"\n{title}\n" + "\n".join(f"- {row}" for row in rows))
    print("\n" + ("FAIL" if worse else "PASS"))
    return 1 if worse else 0


if __name__ == "__main__":
    sys.exit(main())
