"""The pages a file-based router serves, from the files a framework loads."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from .model import UI_PAGE, Entry

_ANCHORS = tuple(f"framework:{n}" for n in ("nextjs", "sveltekit", "nuxt", "astro", "vite-pages"))
_PAGE_EXTS = (".tsx", ".jsx", ".ts", ".js", ".mjs", ".vue", ".svelte", ".astro", ".md", ".mdx")
# ``(group)``, ``@slot`` and ``_private`` folders name no URL segment.
_INERT = re.compile(r"\(.*\)|@.*|_.*")
_DYNAMIC = re.compile(r"\[+\.{0,3}(?P<name>[^\]]+)\]+")


def page_url(path: str) -> str | None:
    """The URL of the page *path* renders, or None when the file is not a page.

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
    return folders[len(folders) - folders[::-1].index(root) :]


def ui_pages(graph: Any) -> Iterator[Entry]:
    """The pages among the files a routing framework loads."""
    for anchor in _ANCHORS:
        for path in graph.successors(anchor) if anchor in graph else ():
            if (url := page_url(path)) is not None:
                yield Entry(path, UI_PAGE, url, path)
