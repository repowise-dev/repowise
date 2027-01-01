"""Where the source checkout is that repowise runs from, when it runs from one."""

from __future__ import annotations

from pathlib import Path

#: This module's place in a checkout. An installed copy sits elsewhere.
_IN_CHECKOUT = Path("packages/core/src/repowise/core/source_checkout.py")


def checkout_root(module: str | Path = __file__) -> Path | None:
    """The root of the repowise checkout this code runs from, None for an installed copy.

    Read from this module's own path, not from the working folder. A copy in a
    ``.venv`` or a vendored folder is an installed one.
    """
    path = Path(module).resolve()
    depth = len(_IN_CHECKOUT.parts)
    if path.parts[-depth:] != _IN_CHECKOUT.parts:
        return None
    return path.parents[depth - 1]


__all__ = ["checkout_root"]
