"""Collect implicit + global using namespaces per MSBuild project.

C# 10 introduced ``global using`` directives that apply to every file in
the compilation unit. The .NET 6 SDK auto-injects a set of common
namespaces when ``<ImplicitUsings>enable</ImplicitUsings>`` is set in the
.csproj. Both must be honoured for accurate import resolution.
"""

from __future__ import annotations

import re
from pathlib import Path

from repowise.core.fs_walk import iter_glob

from .msbuild import runtime_id

# Default ImplicitUsings set for SDK ``Microsoft.NET.Sdk`` projects.
# Source: dotnet/sdk repo, Sdks/Microsoft.NET.Sdk/targets/Microsoft.NET.Sdk.ImplicitNamespaceImports.props
_DEFAULT_IMPLICIT_USINGS: frozenset[str] = frozenset(
    {
        "System",
        "System.Collections.Generic",
        "System.IO",
        "System.Linq",
        "System.Net.Http",
        "System.Threading",
        "System.Threading.Tasks",
    }
)


def is_implicit_using(namespace: str) -> bool:
    """Whether ``ImplicitUsings`` adds *namespace* to a project of any SDK."""
    return namespace in _DEFAULT_IMPLICIT_USINGS


# Web SDK adds these on top of the defaults.
_WEB_IMPLICIT_USINGS: frozenset[str] = frozenset(
    {
        "System.Net.Http.Json",
        "Microsoft.AspNetCore.Builder",
        "Microsoft.AspNetCore.Hosting",
        "Microsoft.AspNetCore.Http",
        "Microsoft.AspNetCore.Routing",
        "Microsoft.Extensions.Configuration",
        "Microsoft.Extensions.DependencyInjection",
        "Microsoft.Extensions.Hosting",
        "Microsoft.Extensions.Logging",
    }
)


# The Worker SDK's additions; a subset of the Web SDK's.
_WORKER_IMPLICIT_USINGS = frozenset(
    ns for ns in _WEB_IMPLICIT_USINGS if ns.startswith("Microsoft.Extensions.")
)


def sdk_implicit_usings(sdk: str, properties: dict[str, str]) -> frozenset[str]:
    """The namespaces ``ImplicitUsings`` adds to a project of *sdk*, as the SDK
    itself picks them, given the project's literal *properties* (lower-cased
    names); none unless those enable it.

    :func:`collect_project_global_usings` reads the Web set off a package
    reference instead, and the graph's edges rest on that answer.
    """
    if properties.get("implicitusings", "").lower() not in ("enable", "true"):
        return frozenset()
    name = sdk.partition("/")[0].strip().lower()
    usings = set(_DEFAULT_IMPLICIT_USINGS)
    frameworks = properties.get("targetframework") or properties.get("targetframeworks", "")
    if any(runtime_id(tfm) == "dotnet-framework" for tfm in frameworks.split(";")):
        usings.discard("System.Net.Http")  # the SDK leaves it out for .NET Framework
    if name.endswith((".web", ".worker")):
        usings |= _WEB_IMPLICIT_USINGS if name.endswith(".web") else _WORKER_IMPLICIT_USINGS
    if properties.get("usewindowsforms", "").lower() == "true":
        usings |= {"System.Drawing", "System.Windows.Forms"}
    if properties.get("usewpf", "").lower() == "true":
        usings -= {"System.IO", "System.Net.Http"}
    return frozenset(usings)


_GLOBAL_USING_RE = re.compile(
    r"^[^\S\n]*global\s+using(?:\s+static)?\s+(?:[A-Za-z_]\w*\s*=\s*)?([A-Za-z_][\w.]*)\s*;",
    re.MULTILINE,
)


def scan_global_usings(cs_text: str) -> list[str]:
    """Return every namespace target of a ``global using`` line in *cs_text*."""
    return [m.group(1) for m in _GLOBAL_USING_RE.finditer(cs_text)]


def collect_project_global_usings(
    project_dir: Path,
    implicit_usings: bool,
    sdk_is_web: bool = False,
    *,
    project_texts: dict[Path, str] | None = None,
    prune_nested_git: bool = True,
) -> set[str]:
    """Walk *project_dir* for global using sources and return the merged set.

    Sources merged:
    - Default ImplicitUsings set (when enabled)
    - Web SDK extras (when ``sdk_is_web`` is True)
    - Every ``global using`` directive found in any .cs file under the project
    - Project usings declared in the .csproj are added by the caller

    When *project_texts* is provided (the hot path used by
    ``DotNetProjectIndex.build_index``), the per-project rglob and
    per-file ``read_text`` are skipped — the caller has already done a
    single repo-wide walk and read each file once. The dict should
    contain only files that belong to this project (longest-prefix
    matched), keyed by resolved absolute path.
    """
    result: set[str] = set()
    if implicit_usings:
        result.update(_DEFAULT_IMPLICIT_USINGS)
        if sdk_is_web:
            result.update(_WEB_IMPLICIT_USINGS)

    if project_texts is not None:
        for text in project_texts.values():
            result.update(scan_global_usings(text))
        return result

    skip = {"bin", "obj", ".vs", "node_modules"}
    for cs_path in iter_glob(project_dir, "*.cs", prune_nested_git=prune_nested_git):
        if any(part in skip for part in cs_path.parts):
            continue
        try:
            text = cs_path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        result.update(scan_global_usings(text))

    return result
