"""Every CLI failure reason comes from one catalog, and raw exits only go down.

``failure_reason`` on a ``command_run`` event is only readable if the set of
codes is closed: a slug typed at one raise site and nowhere else is a bucket
nobody knows to look at. :data:`repowise.cli.errors.FAILURE_REASONS` is that
set, the CLI twin of the MCP ``ERROR_REASONS``.

The second half is a ratchet. A raw ``ClickException(...)`` or a non-zero
``SystemExit`` / ``ctx.exit`` / ``Exit`` reaches telemetry as a class name and
nothing else. Each file's count of them is recorded below and may only go down:
a new failure uses :func:`~repowise.cli.errors.reasoned_error` (or
:func:`~repowise.cli.errors.failed_exit` after printing its own message).
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

from repowise.cli.errors import FAILURE_REASONS

_CLI_SRC = Path(__file__).resolve().parents[3] / "packages" / "cli" / "src"
_PKG = _CLI_SRC / "repowise" / "cli"

#: Raw failures per file, relative to ``repowise/cli``. Lower a count when you
#: migrate a site; never raise one. A file not listed may have none.
_RAW_FAILURES: dict[str, int] = {
    "_helpers/target.py": 2,
    "_instrumented_group.py": 1,
    "ci.py": 1,
    "commands/_tool_adapters.py": 3,
    "commands/attribution_cmd.py": 1,
    "commands/bot_cmd.py": 3,
    "commands/changes_cmd.py": 2,
    "commands/check_cmd.py": 1,
    "commands/claude_md_cmd.py": 4,
    "commands/components_cmd.py": 1,
    "commands/coverage_check_cmd.py": 1,
    "commands/coverage_cmd.py": 3,
    "commands/delete_cmd.py": 4,
    "commands/distill_cmd.py": 2,
    "commands/doc_drift_cmd.py": 2,
    "commands/events_cmd.py": 1,
    "commands/evidence_cmd.py": 1,
    "commands/export_cmd.py": 1,
    "commands/generate_cmd/command.py": 2,
    "commands/grammars_cmd.py": 1,
    "commands/health_cmd/check.py": 1,
    "commands/health_cmd/codegen.py": 5,
    "commands/health_cmd/command.py": 3,
    "commands/health_cmd/live_score.py": 1,
    "commands/health_cmd/persist.py": 1,
    "commands/hook_cmd.py": 2,
    "commands/hosted_cmd.py": 3,
    "commands/impacted_tests_cmd.py": 2,
    "commands/init_cmd/_exit.py": 1,
    "commands/init_cmd/command.py": 1,
    "commands/login_cmd.py": 13,
    "commands/mark_cmd.py": 1,
    "commands/overlap_cmd.py": 1,
    "commands/packages_cmd.py": 5,
    "commands/pages_cmd.py": 2,
    "commands/perf_cmd.py": 3,
    "commands/perf_profile_cmd.py": 4,
    "commands/plugins_cmd.py": 1,
    "commands/publish_cmd.py": 2,
    "commands/report_assessment_cmd.py": 1,
    "commands/report_estate_cmd.py": 1,
    "commands/report_first_look_cmd.py": 2,
    "commands/restyle_cmd.py": 2,
    "commands/risk_cmd/command.py": 1,
    "commands/search_cmd.py": 2,
    "commands/security_cmd.py": 2,
    "commands/serve_cmd/command.py": 1,
    "commands/sources_cmd.py": 1,
    "commands/suspects_cmd.py": 1,
    "commands/uninstall_cmd.py": 4,
    "commands/update_cmd/workspace.py": 1,
    "commands/upgrade_flow.py": 4,
    "commands/workspace_cmd/update.py": 1,
}


def _files() -> list[Path]:
    return sorted(_PKG.rglob("*.py"))


def _rel(path: Path) -> str:
    return path.relative_to(_PKG).as_posix()


def _name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Attribute):
        return func.attr
    return getattr(func, "id", None)


def _literal(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _reason_literals(tree: ast.Module) -> list[tuple[int, str]]:
    """Every literal reason in *tree*, with its line."""
    found: list[tuple[int, str]] = []

    def add(node: ast.AST, value: str | None) -> None:
        if value is not None:
            found.append((node.lineno, value))

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _name(node.func)
            kwargs = {kw.arg: kw.value for kw in node.keywords}
            if name == "reasoned_error":
                add(node, _literal(kwargs.get("reason")))
            elif name == "failed_exit":
                add(node, _literal(node.args[0] if node.args else kwargs.get("reason")))
            elif name == "with_reason" and len(node.args) > 1:
                add(node, _literal(node.args[1]))
            elif name == "emit_refusal" and node.args:
                # The refusal's ``error`` code is the run's reason.
                add(node, _literal(node.args[0]))
            elif name == "cannot_evaluate" and len(node.args) > 1:
                add(node, _literal(node.args[1]))
        elif isinstance(node, ast.Assign):
            # ``exc.reason = "..."`` on an exception built by hand. Other
            # objects carry a prose ``reason`` (a push result's), so only a
            # slug-shaped value is taken for a failure reason.
            for target in node.targets:
                value = _literal(node.value)
                if (
                    isinstance(target, ast.Attribute)
                    and target.attr == "reason"
                    and value is not None
                    and value.isidentifier()
                ):
                    add(node, value)
        elif isinstance(node, ast.ClassDef) and any(
            (_name(base) or "").endswith(("Exception", "Error")) for base in node.bases
        ):
            for stmt in node.body:
                if isinstance(stmt, ast.Assign) and any(
                    getattr(t, "id", None) == "reason" for t in stmt.targets
                ):
                    add(stmt, _literal(stmt.value))
    return found


def _is_zero(args: list[ast.expr]) -> bool:
    if not args:
        return True
    first = args[0]
    return isinstance(first, ast.Constant) and first.value in (0, None)


def _raw_failures(tree: ast.Module) -> int:
    """Raw ``ClickException(`` calls and non-zero ``SystemExit`` / ``.exit`` / ``Exit``.

    An exit handed straight to ``with_reason`` carries a reason, so it is not raw.
    """
    reasoned = {
        id(node.args[0])
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _name(node.func) == "with_reason" and node.args
    }
    count = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or id(node) in reasoned:
            continue
        name = _name(node.func)
        if name == "ClickException" or (name in ("SystemExit", "Exit") and not _is_zero(node.args)) or (name == "exit" and isinstance(node.func, ast.Attribute) and not _is_zero(node.args)):
            count += 1
    return count


def _scan() -> tuple[list[str], Counter[str]]:
    unknown: list[str] = []
    raw: Counter[str] = Counter()
    for path in _files():
        rel = _rel(path)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        unknown.extend(
            f"{rel}:{line} {value!r}"
            for line, value in _reason_literals(tree)
            if value not in FAILURE_REASONS
        )
        # The helpers themselves build the exceptions they hand out.
        if rel != "errors.py":
            count = _raw_failures(tree)
            if count:
                raw[rel] = count
    return unknown, raw


def test_every_reason_is_in_the_catalog() -> None:
    unknown, _ = _scan()
    assert not unknown, (
        "These failure reasons are not in FAILURE_REASONS (repowise/cli/errors.py). "
        "Reuse an existing slug for the same condition, or add the new one there with "
        "its one-line meaning:\n  " + "\n  ".join(unknown)
    )


def test_catalog_slugs_are_snake_case_with_a_meaning() -> None:
    for slug, meaning in FAILURE_REASONS.items():
        assert slug.isidentifier() and slug == slug.lower(), slug
        assert meaning.strip().endswith("."), slug


def test_raw_failures_only_go_down() -> None:
    _, raw = _scan()
    grew = {
        rel: (count, _RAW_FAILURES.get(rel, 0))
        for rel, count in sorted(raw.items())
        if count > _RAW_FAILURES.get(rel, 0)
    }
    assert not grew, (
        "New raw failures with no reason code. A failure telemetry can only file under "
        "a class name. Raise reasoned_error(message, reason=..., next_step=...) instead "
        "of ClickException, or failed_exit(reason) after printing your own message "
        "instead of SystemExit / ctx.exit / Exit (repowise/cli/errors.py).\n  "
        + "\n  ".join(f"{rel}: {now} (recorded {was})" for rel, (now, was) in grew.items())
    )


def test_shared_mcp_reasons_keep_their_slugs() -> None:
    """The same condition reads the same on both surfaces."""
    from repowise.server.mcp_server._savings.interaction import ERROR_REASONS

    shared = {"no_index", "no_provider", "git_unavailable", "invalid_args", "index_behind"}
    assert shared <= ERROR_REASONS
    assert shared <= FAILURE_REASONS.keys()


def test_the_telemetry_reference_lists_every_code() -> None:
    doc = (_CLI_SRC.parents[2] / "docs" / "reference" / "TELEMETRY.md").read_text(
        encoding="utf-8"
    )
    missing = [slug for slug in FAILURE_REASONS if f"| `{slug}` |" not in doc]
    assert not missing, f"Add these codes to docs/reference/TELEMETRY.md: {missing}"
