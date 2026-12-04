"""``step_findings`` adds, for a Go row whose source builds a grouped read, that fact."""

from __future__ import annotations

from types import SimpleNamespace

from repowise.core.persistence.crud import step_findings
from tests.unit.persistence.helpers import insert_repo, make_wiki_symbol

MODELS = """package articles

func BatchGetFavoriteCounts(ids []uint) map[uint]uint {
	db.Model(&FavoriteModel{}).
		Where("favorite_id IN ?", ids).
		Group("favorite_id").
		Find(&results)
	return out
}

func GetArticle(id uint) Article {
	db.Where("id = ?", id).First(&a)
	return a
}
"""


def _row(symbol: str) -> SimpleNamespace:
    return SimpleNamespace(symbol_id=symbol, drivers_json=None, inside_json=None, run_id=None)


async def _seed(session, local_path: str | None) -> str:
    repo = await insert_repo(session, local_path=local_path)
    session.add_all(
        [
            make_wiki_symbol(
                repo.id, "articles/models.go", "BatchGetFavoriteCounts", start_line=3, end_line=9
            ),
            make_wiki_symbol(
                repo.id, "articles/models.go", "GetArticle", start_line=11, end_line=14
            ),
        ]
    )
    await session.flush()
    return repo.id


async def test_a_go_row_whose_body_groups_gets_the_fact(async_session, tmp_path) -> None:
    (tmp_path / "articles").mkdir()
    (tmp_path / "articles" / "models.go").write_text(MODELS, encoding="utf-8")
    repo_id = await _seed(async_session, str(tmp_path))
    rows = [
        _row("articles/models.go::BatchGetFavoriteCounts"),
        _row("articles/models.go::GetArticle"),
    ]
    facts = await step_findings(async_session, repo_id, rows)
    assert [f for f in facts if f.get("kind") == "grouped_read"] == [
        {"kind": "grouped_read", "symbol": "articles/models.go::BatchGetFavoriteCounts"}
    ]


async def test_no_fact_without_a_readable_checkout(async_session, tmp_path) -> None:
    repo_id = await _seed(async_session, str(tmp_path / "missing"))
    rows = [_row("articles/models.go::BatchGetFavoriteCounts")]
    assert not [
        f
        for f in await step_findings(async_session, repo_id, rows)
        if f.get("kind") == "grouped_read"
    ]


async def test_a_span_moved_by_an_edit_since_the_index_reads_nothing(
    async_session, tmp_path
) -> None:
    # Two lines added above the function: the indexed span no longer starts at it.
    (tmp_path / "articles").mkdir()
    moved = MODELS.replace("package articles\n", "package articles\n\n// Counts.\n", 1)
    (tmp_path / "articles" / "models.go").write_text(moved, encoding="utf-8")
    repo_id = await _seed(async_session, str(tmp_path))
    rows = [_row("articles/models.go::BatchGetFavoriteCounts")]
    assert not [
        f
        for f in await step_findings(async_session, repo_id, rows)
        if f.get("kind") == "grouped_read"
    ]
