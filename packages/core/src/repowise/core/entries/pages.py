"""The pages a file-based router serves, from the files a framework loads."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from repowise.core.build_units.services import NO_SERVICES, RepoServices

from .model import UI_PAGE, Entry

_ANCHORS = tuple(f"framework:{n}" for n in ("nextjs", "sveltekit", "nuxt", "astro", "vite-pages"))
_PAGE_EXTS = (".tsx", ".jsx", ".ts", ".js", ".mjs", ".vue", ".svelte", ".astro", ".md", ".mdx")
# ``(group)``, ``@slot`` and ``_private`` folders name no URL segment.
_INERT = re.compile(r"\(.*\)|@.*|_.*")
_DYNAMIC = re.compile(r"\[+\.{0,3}(?P<name>[^\]]+)\]+")


def page_url(path: str) -> str | None:
    """The URL of the page *path* renders, or None when the file is not a page.
    *path* is relative to the project the router belongs to.

    ``app/**/page.tsx``, ``routes/**/+page.svelte``, and any file below ``pages/``
    except the wrappers (``_app``) and ``pages/api``.
    """
    *folders, name = path.split("/")
    ext = next((e for e in _PAGE_EXTS if name.endswith(e)), None)
    if ext is None:
        return None
    stem = name[: -len(ext)]
    if stem == "page" and "app" in folders:
        below = _after(folders, "app")
    elif stem == "+page" and "routes" in folders:
        below = _after(folders, "routes")
    elif "pages" in folders and not stem.startswith("_"):
        below = _after(folders, "pages") + ([] if stem == "index" else [stem])
        if below[:1] == ["api"]:
            return None
    else:
        return None
    named = (_DYNAMIC.sub(r"{\g<name>}", part) for part in below if not _INERT.fullmatch(part))
    return "/" + "/".join(named)


def _after(folders: list[str], root: str) -> list[str]:
    """The folders below the router's own: the project's ``app/`` or ``src/app/``,
    else the first of that name. A later one is a page of the site."""
    at = [i for i, folder in enumerate(folders) if folder == root]
    own = next((i for i in at if i == 0 or folders[i - 1] == "src"), at[0])
    return folders[own + 1 :]


def ui_pages(graph: Any, services: RepoServices = NO_SERVICES) -> Iterator[Entry]:
    """The pages among the files a routing framework loads."""
    for anchor in _ANCHORS:
        for path in graph.successors(anchor) if anchor in graph else ():
            project = f"{services.service_of(path) or ''}/"
            if (url := page_url(path.removeprefix(project))) is not None:
                yield Entry(path, UI_PAGE, url, path)
