"""TypeScript profiles: joined when the runtime ran the .ts itself, refused when a compiler did."""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from repowise.core.evidence.format_v1 import EvidenceFormatError
from repowise.core.evidence.profile_convert import accept_source_positions, convert_profile
from repowise.core.evidence.profile_formats import profile_formats
from repowise.core.frame_resolver import checkout_reader

from .test_cpuprofile import _profile, _sym

# Real profiles of the fixture, run in /w: `bun --cpu-prof main.ts` (Bun 1.4.5,
# which runs the TypeScript itself) and `vitest run` under Bun 1.4.5 (Vitest 3.2
# compiles test/v.test.ts and src/lib.ts before they run).
FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "cpuprofile_ts"
read = profile_formats.get("cpuprofile").read


def _symbols() -> dict[str, list]:
    """``src/lib.ts`` as the TypeScript parser indexes it, checked against the source."""
    spans = [
        ("lib.heavy", 8, 12, "function", "export function heavy("),
        ("lib.Kls", 14, 26, "class", "export class Kls {"),
        ("lib.Kls.method", 17, 19, "method", "  method(n"),
        ("lib.Kls.later", 21, 25, "method", "  async later("),
        ("lib.arrow", 28, 28, "function", "export const arrow = "),
        ("lib.mapper", 30, 32, "function", "export function mapper("),
        ("lib.generic", 34, 38, "function", "export function generic<"),
    ]
    lines = (FIXTURE / "src" / "lib.ts").read_text(encoding="utf-8").splitlines()
    out = []
    for qualified, start, end, kind, opening in spans:
        assert lines[start - 1].startswith(opening), qualified
        out.append(_sym("src/lib.ts", qualified, start, end, kind))
    return {"src/lib.ts": out, "main.ts": []}


def _checkout(tmp_path: Path, name: str):
    """The fixture checkout at *tmp_path* and its profile *name*, its paths moved there."""
    shutil.copytree(FIXTURE, tmp_path, dirs_exist_ok=True)
    data = (FIXTURE / name).read_text(encoding="utf-8")
    return read(data.replace("file:///w/", tmp_path.as_uri() + "/").encode())


def _convert(run, root: Path, **kw):
    return convert_profile(
        run, root=str(root), symbols_by_file=_symbols(), read_lines=checkout_reader(root), **kw
    )


def test_bun_names_a_files_top_level_as_v8_does(tmp_path: Path) -> None:
    run = _checkout(tmp_path, "bun.cpuprofile")
    main = [f for f in run.frames if f.path.endswith("/main.ts")]

    assert [(f.function, f.line, f.column) for f in main] == [("", 1, 1)]
    assert "(module)" not in {f.function for f in run.frames}


def test_a_typescript_run_bun_ran_itself_joins_its_functions(tmp_path: Path) -> None:
    conv = _convert(_checkout(tmp_path, "bun.cpuprofile"), tmp_path)

    rows = {e["function"]: e for e in conv.document["symbols"]}
    # Every function the samples hit; `generic`'s position, on its third
    # signature line, joins it as a function folded into its span.
    assert set(rows) == {"lib.Kls.method", "lib.heavy", "lib.mapper", "lib.arrow", "lib.generic"}
    assert rows["lib.Kls.method"]["self"] > rows["lib.heavy"]["self"] > 0
    assert conv.document["skipped"] == {"outside_repo": 3}  # Bun's own frames


def test_a_typescript_run_a_compiler_ran_is_refused_with_a_recipe(tmp_path: Path) -> None:
    run = _checkout(tmp_path, "vitest_bun.cpuprofile")

    with pytest.raises(EvidenceFormatError, match="do not start on the lines") as refused:
        _convert(run, tmp_path)
    assert "bun <script>.ts" in refused.value.hint


def _two_functions(lines: tuple[int, int]) -> bytes:
    url = "file:///w/src/lib.ts"
    return _profile(
        [
            (1, "(root)", "", -1, -1, [2]),
            (2, "heavy", url, lines[0], 21, [3]),
            (3, "mapper", url, lines[1], 22, []),
        ],
        [2, 3],
    )


@pytest.mark.parametrize(
    ("lines", "dirty", "accepted"),
    [
        ((7, 29), (), True),  # both start where the index says
        ((7, 4), (), False),  # one lies outside every function of its name
        ((7, 30), (), False),  # one inside its function decides nothing; one agreeing is too few
        ((7, 4), ("src/lib.ts",), False),  # an edited file is not read: nothing agrees
    ],
)
def test_positions_are_the_sources_only_when_the_index_agrees(lines, dirty, accepted) -> None:
    run = read(_two_functions(lines))

    out = accept_source_positions(run, "/w", _symbols(), dirty)

    languages = {f.language for f in out.frames if f.path}
    assert languages == ({"javascript"} if accepted else {"typescript"})


def test_a_format_without_columns_is_never_accepted() -> None:
    run = read(_two_functions((7, 29)))
    lineless = replace(run, frames=tuple(replace(f, column=None) for f in run.frames))

    assert accept_source_positions(lineless, "/w", _symbols()).frames == lineless.frames
