"""``get_headline_health``: the badge's one number, without the dataset.

The public badge endpoints render a single float and were reading the whole
health dataset to get it. The narrow read has to agree with
``get_health_summary`` exactly, or the badge in a README disagrees with the
dashboard it links to.
"""

from __future__ import annotations

from repowise.core.persistence.crud import (
    get_headline_health,
    get_health_summary,
    save_health_metrics,
    upsert_repository,
)


def _metric(path: str, score: float, nloc: int) -> dict:
    return {
        "file_path": path,
        "score": score,
        "max_ccn": 1,
        "max_nesting": 1,
        "nloc": nloc,
        "has_test_file": False,
        "module": path.split("/")[0],
    }


async def test_matches_the_summary_and_is_nloc_weighted(async_session, tmp_path) -> None:
    """Deliberately lopsided NLOC: a plain mean would give 5.5, not 1.9."""
    repo = await upsert_repository(async_session, name="repo", local_path=str(tmp_path))
    await save_health_metrics(
        async_session,
        repo.id,
        [_metric("src/big.py", 1.0, 900), _metric("src/small.py", 10.0, 100)],
    )

    avg, share = await get_headline_health(async_session, repo.id)

    assert avg == 1.9  # (1.0*900 + 10.0*100) / 1000
    assert share == 1.0
    assert avg == (await get_health_summary(async_session, repo.id))["average_health"]


async def test_zero_nloc_rows_fall_back_to_a_plain_mean(async_session, tmp_path) -> None:
    """``max(nloc, 1)`` floors the weight, matching the summary's arithmetic."""
    repo = await upsert_repository(async_session, name="repo", local_path=str(tmp_path))
    await save_health_metrics(
        async_session, repo.id, [_metric("a.py", 2.0, 0), _metric("b.py", 8.0, 0)]
    )

    assert (await get_headline_health(async_session, repo.id))[0] == 5.0
    assert (
        (await get_headline_health(async_session, repo.id))[0]
        == (await get_health_summary(async_session, repo.id))["average_health"]
    )


async def test_honors_the_exclusion_spec(async_session, tmp_path) -> None:
    """The reason this is a narrow select reduced in Python, not a SQL ``AVG``.

    Exclusion is a compiled pathspec, so SQL cannot apply it. An ``AVG()`` would
    have averaged the excluded rows in and reported a different number than the
    dashboard — silently, and only on repos that configure excludes.
    """
    repo = await upsert_repository(
        async_session,
        name="repo",
        local_path=str(tmp_path),
        settings={"exclude_patterns": ["generated/"]},
    )
    await save_health_metrics(
        async_session,
        repo.id,
        [_metric("src/app.py", 8.0, 100), _metric("generated/pb.py", 1.0, 900)],
    )

    # Unfiltered this would be 1.7; the excluded file must not count at all.
    assert (await get_headline_health(async_session, repo.id))[0] == 8.0
    assert (
        (await get_headline_health(async_session, repo.id))[0]
        == (await get_health_summary(async_session, repo.id))["average_health"]
    )


async def test_unmeasured_repo_reports_none_rather_than_a_perfect_score(
    async_session, tmp_path
) -> None:
    """No rows is "not measured", not 10.0, in the summary and the badge alike.

    A repository of only data and config files has no rows, since those files
    never get one, so a 10.0 here would badge it as perfect.
    """
    repo = await upsert_repository(async_session, name="repo", local_path=str(tmp_path))

    assert (await get_headline_health(async_session, repo.id))[0] is None
    assert (await get_health_summary(async_session, repo.id))["average_health"] is None


async def test_share_counts_unscored_files_like_the_summary(async_session, tmp_path) -> None:
    """The badge's band gate reads the same share the dashboard does."""
    repo = await upsert_repository(async_session, name="repo", local_path=str(tmp_path))
    unscored = [{**_metric(f"u{i}.swift", 0.0, 10), "score": None} for i in range(3)]
    await save_health_metrics(async_session, repo.id, [_metric("a.py", 9.0, 10), *unscored])

    avg, share = await get_headline_health(async_session, repo.id)

    assert avg == 9.0
    assert share == 0.25
    assert share == (await get_health_summary(async_session, repo.id))["analysed_share"]


async def _graph_languages(session, repo_id: int | str, languages: dict[str, str]) -> None:
    from repowise.core.persistence.crud.analysis.health.metrics import GraphNode

    for path, language in languages.items():
        session.add(
            GraphNode(node_id=path, repository_id=repo_id, node_type="file", language=language)
        )
    await session.flush()


async def test_unsupported_languages_are_named_beside_the_share(async_session, tmp_path) -> None:
    """A file health left unscored names its language, most files first."""
    repo = await upsert_repository(async_session, name="repo", local_path=str(tmp_path))
    unscored = [
        {**_metric(f"lib/{name}", 0.0, 10), "score": None}
        for name in ("a.lua", "b.lua", "c.hs", "d.unknown")
    ]
    await save_health_metrics(
        async_session, repo.id, [*unscored, _metric("src/small.py", 8.0, 100)]
    )
    await _graph_languages(
        async_session,
        repo.id,
        {"lib/a.lua": "lua", "lib/b.lua": "lua", "lib/c.hs": "haskell", "src/small.py": "python"},
    )

    summary = await get_health_summary(async_session, repo.id)

    # ``d.unknown`` has no graph node, so no language: it is named as that.
    assert summary["health_unsupported_languages"] == [("lua", 2), ("haskell", 1), ("unknown", 1)]
    assert summary["unanalysed_file_count"] == 4
    # The named files are exactly the ones the count leaves out.
    assert sum(n for _, n in summary["health_unsupported_languages"]) == 4


async def test_a_fully_scored_repository_names_no_language(async_session, tmp_path) -> None:
    repo = await upsert_repository(async_session, name="repo", local_path=str(tmp_path))
    await save_health_metrics(async_session, repo.id, [_metric("src/a.py", 8.0, 100)])

    summary = await get_health_summary(async_session, repo.id)

    assert summary["health_unsupported_languages"] == []


async def test_a_repository_of_only_unsupported_files_still_names_them(
    async_session, tmp_path
) -> None:
    repo = await upsert_repository(async_session, name="repo", local_path=str(tmp_path))
    await save_health_metrics(
        async_session, repo.id, [{**_metric("lib/a.lua", 0.0, 10), "score": None}]
    )
    await _graph_languages(async_session, repo.id, {"lib/a.lua": "lua"})

    summary = await get_health_summary(async_session, repo.id)

    assert summary["file_count"] == 0
    assert summary["health_unsupported_languages"] == [("lua", 1)]
