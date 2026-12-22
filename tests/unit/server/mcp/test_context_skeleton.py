"""get_context include=["skeleton"] — the distill skeleton block."""

from __future__ import annotations

import pytest


def _write_source(tmp_path, rel="src/auth/service.py", total_lines=100):
    """A real on-disk file matching the populated WikiSymbol bounds.

    AuthService spans 10-100, login 20-40 (see conftest). Everything else is
    filler so the body elision has something to elide.
    """
    lines = ["import os", "import sys"] + ["# preamble"] * 7  # lines 1-9
    lines.append("class AuthService:")  # line 10
    for n in range(11, 20):
        lines.append(f"    setup_{n} = {n}")
    lines.append("    async def login(self, username: str, password: str) -> Token:")  # 20
    for n in range(21, 41):
        lines.append(f"        step_{n} = {n}")
    for n in range(41, total_lines + 1):
        lines.append(f"    tail_{n} = {n}")
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.mark.asyncio
async def test_skeleton_block_for_file_target(setup_mcp, tmp_path, monkeypatch):
    from repowise.server.mcp_server import _state, get_context

    _write_source(tmp_path)
    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))

    result = await get_context(["src/auth/service.py"], include=["skeleton"])
    sk = result["targets"]["src/auth/service.py"]["skeleton"]
    assert "error" not in sk
    assert sk["mode"] == "smart"
    assert "class AuthService:" in sk["text"]
    assert "async def login" in sk["text"]
    assert sk["tokens"] < sk["full_tokens"]
    assert "... " in sk["text"]  # at least one elision marker


@pytest.mark.asyncio
async def test_skeleton_names_the_range_to_read_for_a_fold(setup_mcp, tmp_path, monkeypatch):
    import re

    from repowise.server.mcp_server import _state, get_context

    _write_source(tmp_path)
    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))

    result = await get_context(["src/auth/service.py"], include=["skeleton"])
    sk = result["targets"]["src/auth/service.py"]["skeleton"]
    first = re.search(r"\.\.\. \d+ lines \((\d+)-(\d+)\)", sk["text"])
    assert first
    assert f"Read src/auth/service.py:{first[1]}-{first[2]} " in sk["fold_hint"]
    assert "get_symbol" not in sk["fold_hint"]
    assert "Read" not in sk.get("note", "")


def _write_drifted_source(tmp_path, rel="src/auth/service.py"):
    """Same file as ``_write_source`` but shifted down 5 lines.

    The indexed bounds (AuthService 10-100, login 20-40 from conftest) now point
    into the header filler: synthetic drift. AuthService really sits at line 15,
    login at 25. A skeleton that trusts the stored bounds would render a filler
    line as the AuthService "signature" and elide the real ``class`` line.
    """
    lines = ["import os", "import sys", "import json", "import re", "import abc"]  # 1-5
    lines += ["# preamble"] * 9  # 6-14
    lines.append("class AuthService:")  # line 15
    for n in range(16, 25):
        lines.append(f"    setup_{n} = {n}")
    lines.append("    async def login(self, username: str, password: str) -> Token:")  # 25
    for n in range(26, 46):
        lines.append(f"        step_{n} = {n}")
    for n in range(46, 106):
        lines.append(f"    tail_{n} = {n}")
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.mark.asyncio
async def test_skeleton_verifies_drifted_bounds(setup_mcp, tmp_path, monkeypatch):
    """``verified: True`` must be honest: drifted symbols are relocated, not garbled.

    Without the bounds gate the skeleton slices signatures at the stored (drifted)
    lines and would keep a filler line as the AuthService signature while eliding
    the real ``class`` def, all under a ``verified: True`` claim.
    """
    from repowise.server.mcp_server import _state, get_context

    _write_drifted_source(tmp_path)
    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))

    result = await get_context(["src/auth/service.py"], include=["skeleton"])
    sk = result["targets"]["src/auth/service.py"]["skeleton"]
    assert "error" not in sk
    assert sk["verified"] is True
    # The real signatures render at their relocated positions. Without the gate
    # these class/def lines fall inside the drifted "body" region and get elided,
    # so their presence proves relocation ran.
    assert "class AuthService:" in sk["text"]
    assert "async def login" in sk["text"]


@pytest.mark.asyncio
async def test_skeleton_requires_file_target(setup_mcp, tmp_path, monkeypatch):
    from repowise.server.mcp_server import _state, get_context

    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))
    result = await get_context(["AuthService"], include=["skeleton"])
    sk = result["targets"]["AuthService"]["skeleton"]
    assert "file target" in sk["error"]


@pytest.mark.asyncio
async def test_skeleton_for_symbol_target_renders_defining_file(
    setup_mcp, session, tmp_path, monkeypatch
):
    """A "file.py::Symbol" target must skeleton the DEFINING FILE, not fail
    with an opaque read error on the literal "::"-path (S2 dogfood bug)."""
    from repowise.core.persistence.models import GraphNode, Repository
    from repowise.server.mcp_server import _state, get_context

    _write_source(tmp_path)
    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))

    # get_context resolves a "::Symbol" target via its symbol graph node; the
    # base fixture only has file nodes, so add one for login.
    repo = (await session.execute(__import__("sqlalchemy").select(Repository))).scalars().first()
    target_id = "src/auth/service.py::login"
    session.add(
        GraphNode(
            id="sk_login",
            repository_id=repo.id,
            node_id=target_id,
            node_type="symbol",
            name="login",
            file_path="src/auth/service.py",
            kind="method",
            start_line=20,
            end_line=40,
        )
    )
    await session.flush()

    result = await get_context([target_id], include=["skeleton"])
    sk = result["targets"][target_id]["skeleton"]
    assert "error" not in sk
    assert "class AuthService:" in sk["text"]  # whole file, not just the symbol
    assert sk["of_file"] == "src/auth/service.py"
    # The target's body is whole; the enclosing class's other code is elided.
    assert all(f"step_{n} = {n}" in sk["text"] for n in range(21, 41))
    assert "tail_99 = 99" not in sk["text"]
    assert sk["bodies_kept"] == ["login"]
    assert "every other symbol as its signature" in sk["symbol_hint"]
    assert "mostly_full" not in sk


async def _add_symbol_node(session, name, kind, start, end):
    from sqlalchemy import select

    from repowise.core.persistence.models import GraphNode, Repository

    repo = (await session.execute(select(Repository))).scalars().first()
    target_id = f"src/auth/service.py::{name}"
    session.add(
        GraphNode(
            id=f"sk_{name}",
            repository_id=repo.id,
            node_id=target_id,
            node_type="symbol",
            name=name,
            file_path="src/auth/service.py",
            kind=kind,
            start_line=start,
            end_line=end,
        )
    )
    await session.flush()
    return target_id


@pytest.mark.asyncio
async def test_large_class_target_falls_back_to_ranked_skeleton(
    setup_mcp, session, tmp_path, monkeypatch
):
    """A container over the get_symbol outline threshold is not inlined whole."""
    from repowise.server.mcp_server import _state, get_context

    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))
    target_id = await _add_symbol_node(session, "AuthService", "class", 10, 100)

    _write_source(tmp_path)
    small = (await get_context([target_id], include=["skeleton"]))["targets"][target_id]
    assert small["skeleton"]["bodies_kept"] == ["AuthService"]

    path = _write_source(tmp_path)
    pad = "x" * 300  # 60 tail lines push the class body past 12,000 chars
    path.write_text(
        path.read_text(encoding="utf-8").replace("tail_", f"tail_{pad}_"), encoding="utf-8"
    )
    sk = (await get_context([target_id], include=["skeleton"]))["targets"][target_id]["skeleton"]
    assert "AuthService" not in sk["bodies_kept"]
    assert "class AuthService:" in sk["text"]
    assert f"tail_{pad}_99 = 99" not in sk["text"]
    # Located, so the hint is the live range rather than a lookup call.
    assert sk["symbol_hint"].endswith("read src/auth/service.py:10-100.")


@pytest.mark.asyncio
async def test_symbol_target_with_no_matching_row_takes_the_fallback(
    setup_mcp, session, tmp_path, monkeypatch
):
    from repowise.server.mcp_server import _state, get_context

    _write_source(tmp_path)
    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))
    target_id = await _add_symbol_node(session, "ghost", "function", 20, 40)

    sk = (await get_context([target_id], include=["skeleton"]))["targets"][target_id]["skeleton"]
    assert "error" not in sk
    assert "ghost" not in sk["bodies_kept"]
    assert sk["symbol_hint"].endswith(f"get_symbol('{target_id}').")


@pytest.mark.asyncio
async def test_skeleton_missing_source_file(setup_mcp, tmp_path, monkeypatch):
    from repowise.server.mcp_server import _state, get_context

    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))  # nothing on disk
    result = await get_context(["src/auth/service.py"], include=["skeleton"])
    sk = result["targets"]["src/auth/service.py"]["skeleton"]
    assert "could not be read" in sk["error"]


@pytest.mark.asyncio
async def test_no_skeleton_without_an_explicit_include(setup_mcp, tmp_path, monkeypatch):
    """A file target serves the symbol card, never source bytes, unless asked.

    service.py spans 100 lines and used to auto-upgrade to a skeleton above an
    80-line threshold, on the claim that the skeleton beat the bare signature
    list per token. Re-measured on pinned Textualize/rich the claim is
    inverted — rich/ansi.py's card is 2,171 characters against 6,585 with the
    auto skeleton, of which the skeleton text alone is 5,295 — so source is
    opt-in. See the note on the retired constant in ``tool_context/targets``.
    """
    from repowise.server.mcp_server import _state, get_context

    _write_source(tmp_path)
    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))
    result = await get_context(["src/auth/service.py"])
    card = result["targets"]["src/auth/service.py"]
    assert "skeleton" not in card
    # The navigation the skeleton used to displace survives: names,
    # signatures, line numbers, and the cheap card around them.
    assert card["docs"]["symbols"]
    assert card["docs"].get("summary") is not None


@pytest.mark.asyncio
async def test_include_skeleton_still_serves_the_full_text(setup_mcp, tmp_path, monkeypatch):
    """The other direction: the opt-in path is untouched and carries the text."""
    from repowise.server.mcp_server import _state, get_context

    _write_source(tmp_path)
    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))
    result = await get_context(["src/auth/service.py"], include=["skeleton"])
    card = result["targets"]["src/auth/service.py"]
    assert "class AuthService:" in card["skeleton"]["text"]
    assert card["skeleton"]["verified"] is True


@pytest.mark.asyncio
async def test_untruncated_response_omits_the_empty_truncation_keys(
    setup_mcp, tmp_path, monkeypatch
):
    """60 characters of "nothing happened", on every response that fits."""
    from repowise.server.mcp_server import _state, get_context

    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))
    result = await get_context(["src/db/models.py"])
    assert not result.get("truncated")
    for key in ("truncated", "dropped_targets", "dropped_symbols"):
        assert key not in result, f"{key} shipped on an untruncated response"


@pytest.mark.asyncio
async def test_small_file_keeps_symbol_card(setup_mcp, tmp_path, monkeypatch):
    from repowise.server.mcp_server import _state, get_context

    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))
    result = await get_context(["src/db/models.py"])
    card = result["targets"]["src/db/models.py"]
    assert "skeleton" not in card
    assert card["docs"]["symbols"]


@pytest.mark.asyncio
async def test_compact_false_still_serves_no_skeleton(setup_mcp, tmp_path, monkeypatch):
    from repowise.server.mcp_server import _state, get_context

    _write_source(tmp_path)
    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))
    result = await get_context(["src/auth/service.py"], compact=False)
    card = result["targets"]["src/auth/service.py"]
    assert "skeleton" not in card
    assert card["docs"]["symbols"]


@pytest.mark.asyncio
async def test_default_card_survives_a_missing_source_file(setup_mcp, tmp_path, monkeypatch):
    # Nothing on disk. The default card never touches the source, so it is
    # unaffected; explicit include=["skeleton"] still errors (test above).
    from repowise.server.mcp_server import _state, get_context

    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))
    result = await get_context(["src/auth/service.py"])
    card = result["targets"]["src/auth/service.py"]
    assert "skeleton" not in card
    assert card["docs"]["symbols"]


@pytest.mark.asyncio
async def test_skeleton_plus_keeps_class_code_and_elides_method_bodies(
    setup_mcp, tmp_path, monkeypatch
):
    from repowise.server.mcp_server import _state, get_context

    _write_source(tmp_path)
    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))

    result = await get_context(["src/auth/service.py"], include=["skeleton+"])
    assert "ignored_arguments" not in result
    sk = result["targets"]["src/auth/service.py"]["skeleton"]
    assert sk["mode"] == "plus"
    text = sk["text"]
    # Class-level code outside the method stays, the method body does not.
    assert "    setup_15 = 15" in text
    assert "    tail_90 = 90" in text
    assert "async def login" in text
    assert "step_30" not in text
    assert "        ... 20 lines (21-40)" in text


@pytest.mark.asyncio
async def test_skeleton_and_skeleton_plus_together_render_plus(setup_mcp, tmp_path, monkeypatch):
    from repowise.server.mcp_server import _state, get_context

    _write_source(tmp_path)
    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))

    result = await get_context(["src/auth/service.py"], include=["skeleton", "skeleton+"])
    assert result["targets"]["src/auth/service.py"]["skeleton"]["mode"] == "plus"


async def _add_functions(session, count, start=101):
    """*count* two-line top-level functions after the conftest rows, ranked by index."""
    from sqlalchemy import select

    from repowise.core.persistence.models import GraphNode, Repository, WikiSymbol

    repo = (await session.execute(select(Repository))).scalars().first()
    for n in range(count):
        line = start + 3 * n
        name = f"fn_{n:02d}"
        session.add(
            WikiSymbol(
                id=f"cap_{n}",
                repository_id=repo.id,
                file_path="src/auth/service.py",
                symbol_id=f"src/auth/service.py::{name}",
                name=name,
                qualified_name=f"auth.service.{name}",
                kind="function",
                signature=f"def {name}()",
                start_line=line,
                end_line=line + 1,
                language="python",
            )
        )
        session.add(
            GraphNode(
                id=f"cap_node_{n}",
                repository_id=repo.id,
                node_id=f"src/auth/service.py::{name}",
                node_type="symbol",
                name=name,
                file_path="src/auth/service.py",
                kind="function",
                pagerank=float(n + 1),
            )
        )
    await session.flush()


def _write_with_functions(tmp_path, count):
    path = _write_source(tmp_path)
    tail = "".join(f"def fn_{n:02d}():\n    return {n}\n\n" for n in range(count))
    path.write_text(path.read_text(encoding="utf-8") + tail, encoding="utf-8")


@pytest.mark.asyncio
async def test_a_default_skeleton_renders_the_top_ranked_symbols_and_counts_the_rest(
    setup_mcp, session, tmp_path, monkeypatch
):
    from repowise.server.mcp_server import _state, get_context
    from repowise.server.mcp_server.tool_context.skeleton import SKELETON_MAX_SYMBOLS

    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))
    count = SKELETON_MAX_SYMBOLS + 5
    await _add_functions(session, count)
    _write_with_functions(tmp_path, count)

    sk = (await get_context(["src/auth/service.py"], include=["skeleton"]))["targets"][
        "src/auth/service.py"
    ]["skeleton"]
    shown = [n for n in range(count) if f"def fn_{n:02d}():" in sk["text"]]
    # The highest PageRank win; the two unranked conftest rows lose too.
    assert shown == list(range(count - SKELETON_MAX_SYMBOLS, count))
    assert sk["more"].startswith(f"{SKELETON_MAX_SYMBOLS} of {count + 2} symbols")
    assert 'include=["skeleton+"]' in sk["more"]

    plus = (await get_context(["src/auth/service.py"], include=["skeleton+"]))["targets"][
        "src/auth/service.py"
    ]["skeleton"]
    assert "more" not in plus
    assert all(f"def fn_{n:02d}():" in plus["text"] for n in range(count))


@pytest.mark.asyncio
async def test_a_skeleton_at_the_cap_is_not_counted(setup_mcp, session, tmp_path, monkeypatch):
    from repowise.server.mcp_server import _state, get_context
    from repowise.server.mcp_server.tool_context.skeleton import SKELETON_MAX_SYMBOLS

    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))
    count = SKELETON_MAX_SYMBOLS - 2  # plus the two conftest rows
    await _add_functions(session, count)
    _write_with_functions(tmp_path, count)

    sk = (await get_context(["src/auth/service.py"], include=["skeleton"]))["targets"][
        "src/auth/service.py"
    ]["skeleton"]
    assert "more" not in sk
    assert all(f"def fn_{n:02d}():" in sk["text"] for n in range(count))


def test_a_capped_pick_inside_a_class_brings_its_class_line():
    from repowise.core.distill.skeleton import SkeletonSymbol
    from repowise.server.mcp_server.tool_context.skeleton import SKELETON_MAX_SYMBOLS, _top_symbols

    cls = SkeletonSymbol(name="Store", kind="class", start_line=1, end_line=200)
    methods = [
        SkeletonSymbol(
            name=f"m{n}", kind="method", start_line=2 + 3 * n, end_line=3 + 3 * n, importance=n + 1.0
        )
        for n in range(SKELETON_MAX_SYMBOLS + 3)
    ]
    shown, listed = _top_symbols([cls, *methods], 300)

    assert listed == SKELETON_MAX_SYMBOLS + 4
    assert cls in shown  # unranked, but it holds the picks, inside the limit
    assert len(shown) == SKELETON_MAX_SYMBOLS
    assert methods[-1] in shown and methods[0] not in shown


@pytest.mark.asyncio
async def test_a_cap_that_saves_nothing_is_not_applied(setup_mcp, session, tmp_path, monkeypatch):
    """One-line symbols render verbatim between picks; then the uncapped reply is served."""
    from repowise.server.mcp_server import _state, get_context
    from repowise.server.mcp_server.tool_context.skeleton import SKELETON_MAX_SYMBOLS

    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))
    count = SKELETON_MAX_SYMBOLS + 1
    path = _write_source(tmp_path)
    tail = "".join(f"x_{n:02d} = {n}\n" for n in range(count))
    path.write_text(path.read_text(encoding="utf-8") + tail, encoding="utf-8")
    from sqlalchemy import select

    from repowise.core.persistence.models import Repository, WikiSymbol

    repo = (await session.execute(select(Repository))).scalars().first()
    for n in range(count):
        session.add(
            WikiSymbol(
                id=f"one_{n}",
                repository_id=repo.id,
                file_path="src/auth/service.py",
                symbol_id=f"src/auth/service.py::x_{n:02d}",
                name=f"x_{n:02d}",
                qualified_name=f"auth.service.x_{n:02d}",
                kind="variable",
                signature=f"x_{n:02d} = {n}",
                start_line=101 + n,
                end_line=101 + n,
                language="python",
            )
        )
    await session.flush()

    sk = (await get_context(["src/auth/service.py"], include=["skeleton"]))["targets"][
        "src/auth/service.py"
    ]["skeleton"]
    assert "more" not in sk
    assert all(f"x_{n:02d} = {n}" in sk["text"] for n in range(count))
