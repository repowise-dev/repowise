"""Incremental updates must refresh ``external_systems`` (C4 L1) on manifest change.

The incremental update path historically never re-extracted external systems, so
the C4 architecture panel served the init-time dependency list until a full
re-index. These tests drive the real ``refresh_external_systems`` helper over a
repo whose ``package.json`` changes and assert: a manifest change re-extracts and
reconciles the table (added deps appear, removed deps pruned), and a change that
touches no manifest is a no-op that never re-extracts.
"""

from __future__ import annotations

from types import SimpleNamespace

from repowise.core.persistence.crud import list_external_systems
from repowise.core.pipeline.incremental import refresh_external_systems
from tests.unit.persistence.helpers import insert_repo


def _diff(path: str, status: str = "modified", old_path: str | None = None):
    """Minimal stand-in for a FileDiff — the helper reads ``.path`` and ``.old_path``."""
    diff = SimpleNamespace(path=path, status=status)
    if old_path is not None:
        diff.old_path = old_path
    return diff


async def _names(session, repo_id: str) -> set[str]:
    return {s.name for s in await list_external_systems(session, repo_id)}


async def _versions(session, repo_id: str) -> dict[str, str | None]:
    return {s.name: s.version for s in await list_external_systems(session, repo_id)}


OKHTTP = "com.squareup.okhttp3:okhttp"
_GRADLE_BUILD = f'dependencies {{ implementation "{OKHTTP}:${{okhttpVersion}}" }}\n'


async def _index(session, repo_id: str, root, *paths: str) -> None:
    assert await refresh_external_systems(session, repo_id, root, [_diff(p) for p in paths])
    await session.commit()


async def test_manifest_change_reextracts_and_reconciles(async_session, tmp_path):
    repo = await insert_repo(async_session)

    # v1: two runtime deps.
    (tmp_path / "package.json").write_text(
        '{"dependencies": {"react": "^18.0.0", "lodash": "^4.0.0"}}'
    )
    ran = await refresh_external_systems(async_session, repo.id, tmp_path, [_diff("package.json")])
    await async_session.commit()
    assert ran is True
    assert await _names(async_session, repo.id) == {"react", "lodash"}

    # v2: lodash dropped, axios added. A manifest changed, so re-extract runs;
    # the reconcile must add axios AND prune the now-removed lodash.
    (tmp_path / "package.json").write_text(
        '{"dependencies": {"react": "^18.0.0", "axios": "^1.0.0"}}'
    )
    ran = await refresh_external_systems(async_session, repo.id, tmp_path, [_diff("package.json")])
    await async_session.commit()
    assert ran is True
    assert await _names(async_session, repo.id) == {"react", "axios"}


async def test_non_manifest_change_is_a_noop(async_session, tmp_path):
    """A diff with no dependency manifest never re-extracts (the perf guard)."""
    repo = await insert_repo(async_session)

    (tmp_path / "package.json").write_text('{"dependencies": {"react": "^18.0.0"}}')
    assert await refresh_external_systems(async_session, repo.id, tmp_path, [_diff("package.json")])
    await async_session.commit()
    assert await _names(async_session, repo.id) == {"react"}

    # Edit the manifest on disk but hand the helper a source-only diff: the gate
    # must skip extraction entirely, leaving the init-time rows untouched.
    (tmp_path / "package.json").write_text(
        '{"dependencies": {"react": "^18.0.0", "vue": "^3.0.0"}}'
    )
    ran = await refresh_external_systems(async_session, repo.id, tmp_path, [_diff("src/index.ts")])
    await async_session.commit()
    assert ran is False
    assert await _names(async_session, repo.id) == {"react"}  # vue never picked up


async def test_gradle_properties_edit_alone_refreshes_the_version(async_session, tmp_path):
    repo = await insert_repo(async_session)
    (tmp_path / "build.gradle").write_text(_GRADLE_BUILD)
    (tmp_path / "gradle.properties").write_text("okhttpVersion=4.11.0\n")
    await _index(async_session, repo.id, tmp_path, "build.gradle")
    assert await _versions(async_session, repo.id) == {OKHTTP: "4.11.0"}

    (tmp_path / "gradle.properties").write_text("okhttpVersion=4.12.0\n")
    await _index(async_session, repo.id, tmp_path, "gradle.properties")
    assert await _versions(async_session, repo.id) == {OKHTTP: "4.12.0"}


async def test_nested_gradle_properties_edit_alone_refreshes_the_version(async_session, tmp_path):
    repo = await insert_repo(async_session)
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "build.gradle").write_text(_GRADLE_BUILD)
    (tmp_path / "app" / "gradle.properties").write_text("okhttpVersion=4.11.0\n")
    await _index(async_session, repo.id, tmp_path, "app/build.gradle")
    assert await _versions(async_session, repo.id) == {OKHTTP: "4.11.0"}

    (tmp_path / "app" / "gradle.properties").write_text("okhttpVersion=4.12.0\n")
    await _index(async_session, repo.id, tmp_path, "app/gradle.properties")
    assert await _versions(async_session, repo.id) == {OKHTTP: "4.12.0"}


async def test_unrelated_properties_file_is_a_noop(async_session, tmp_path):
    repo = await insert_repo(async_session)
    (tmp_path / "build.gradle").write_text(_GRADLE_BUILD)
    (tmp_path / "gradle.properties").write_text("okhttpVersion=4.11.0\n")
    await _index(async_session, repo.id, tmp_path, "build.gradle")

    (tmp_path / "gradle.properties").write_text("okhttpVersion=4.12.0\n")
    path = "src/main/resources/application.properties"
    ran = await refresh_external_systems(async_session, repo.id, tmp_path, [_diff(path)])
    assert ran is False
    assert await _versions(async_session, repo.id) == {OKHTTP: "4.11.0"}


async def test_directory_build_props_edit_alone_refreshes_the_version(async_session, tmp_path):
    repo = await insert_repo(async_session)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "App.csproj").write_text(
        '<Project><ItemGroup><PackageReference Include="Serilog" Version="$(SerilogVersion)" />'
        "</ItemGroup></Project>"
    )
    props = tmp_path / "Directory.Build.props"
    props.write_text("<Project><PropertyGroup><SerilogVersion>3.0.0</SerilogVersion></PropertyGroup></Project>")
    await _index(async_session, repo.id, tmp_path, "src/App.csproj")
    assert await _versions(async_session, repo.id) == {"Serilog": "3.0.0"}

    props.write_text("<Project><PropertyGroup><SerilogVersion>4.0.0</SerilogVersion></PropertyGroup></Project>")
    await _index(async_session, repo.id, tmp_path, "Directory.Build.props")
    assert await _versions(async_session, repo.id) == {"Serilog": "4.0.0"}


async def test_directory_build_targets_alone_is_a_noop(async_session, tmp_path):
    repo = await insert_repo(async_session)
    (tmp_path / "App.csproj").write_text(
        '<Project><ItemGroup><PackageReference Include="Serilog" Version="$(SerilogVersion)" />'
        "</ItemGroup></Project>"
    )
    props = tmp_path / "Directory.Build.props"
    props.write_text("<Project><PropertyGroup><SerilogVersion>3.0.0</SerilogVersion></PropertyGroup></Project>")
    await _index(async_session, repo.id, tmp_path, "App.csproj")

    props.write_text("<Project><PropertyGroup><SerilogVersion>4.0.0</SerilogVersion></PropertyGroup></Project>")
    ran = await refresh_external_systems(
        async_session, repo.id, tmp_path, [_diff("Directory.Build.targets")]
    )
    assert ran is False
    assert await _versions(async_session, repo.id) == {"Serilog": "3.0.0"}


async def test_renaming_gradle_properties_away_refreshes_through_old_path(async_session, tmp_path):
    repo = await insert_repo(async_session)
    (tmp_path / "build.gradle").write_text(_GRADLE_BUILD)
    (tmp_path / "gradle.properties").write_text("okhttpVersion=4.11.0\n")
    await _index(async_session, repo.id, tmp_path, "build.gradle")
    assert await _versions(async_session, repo.id) == {OKHTTP: "4.11.0"}

    (tmp_path / "gradle.properties").rename(tmp_path / "gradle.properties.bak")
    diff = _diff("gradle.properties.bak", status="renamed", old_path="gradle.properties")
    assert await refresh_external_systems(async_session, repo.id, tmp_path, [diff])
    await async_session.commit()
    assert await _versions(async_session, repo.id) == {OKHTTP: None}


async def test_diff_without_old_path_attribute_still_works(async_session, tmp_path):
    repo = await insert_repo(async_session)
    (tmp_path / "build.gradle").write_text(_GRADLE_BUILD)
    (tmp_path / "gradle.properties").write_text("okhttpVersion=4.11.0\n")
    diff = _diff("gradle.properties")
    assert not hasattr(diff, "old_path")
    assert await refresh_external_systems(async_session, repo.id, tmp_path, [diff])
    await async_session.commit()
    assert await _versions(async_session, repo.id) == {OKHTTP: "4.11.0"}
    assert await refresh_external_systems(async_session, repo.id, tmp_path, [_diff("src/a.py")]) is False
