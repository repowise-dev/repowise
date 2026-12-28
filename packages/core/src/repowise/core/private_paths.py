"""Which files of a checkout are private: the one rule every server reader uses.

Private are the ``.git`` and ``.repowise`` folders (or a worktree's ``.git``
file) and files whose name says they hold credentials, in any folder. A dotenv
file named as a template (``.env.example``) holds none and stays readable.

:func:`is_private_path` judges a path as written, for lists and index rows.
:func:`servable_path` also follows it on disk, for a reader about to open it.
"""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

_PRIVATE_DIRS = frozenset({".git", ".repowise"})
_CREDENTIAL_FILES = frozenset(
    {
        ".env",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ecdsa_sk",
        "id_ed25519",
        "id_ed25519_sk",
        "secrets.yml",
        "secrets.yaml",
        "secrets.json",
    }
)
_TEMPLATE_SUFFIXES = (".example", ".sample", ".template")

# Lists run to a hundred thousand paths: most fail this and are not split.
_MAY_BE_PRIVATE = re.compile(r"\.git|\.repowise|\.env|id_|secrets\.", re.IGNORECASE)


def _is_private_name(name: str) -> bool:
    if not name.isascii():
        # HFS+ ignores format characters in a name.
        name = "".join(c for c in name if unicodedata.category(c) != "Cf")
    # Windows opens ``.env.``, ``.env `` and ``.env::$DATA`` as ``.env``;
    # Windows and macOS open ``.ENV`` as ``.env``.
    name = name.partition(":")[0].rstrip(". ").casefold()
    if name in _PRIVATE_DIRS or name in _CREDENTIAL_FILES:
        return True
    return name.startswith(".env.") and not name.endswith(_TEMPLATE_SUFFIXES)


def is_private_path(rel: str) -> bool:
    """Whether the repo-relative path *rel* names a private file or one in a private folder."""
    if rel.isascii() and not _MAY_BE_PRIVATE.search(rel):
        return False
    return any(_is_private_name(part) for part in rel.replace("\\", "/").split("/") if part)


def servable_path(root: Path | str, rel: str) -> Path | None:
    """*rel* resolved, or ``None`` when it leaves *root* or is private.

    Both the written path and what it resolves to are judged, so a link, a
    Windows short name or a ``..`` cannot rename a private file.
    """
    try:
        base = Path(root).resolve()
        target = (base / rel).resolve()
        inside = target.relative_to(base)
    except (OSError, RuntimeError, ValueError):
        return None
    # An absolute path is judged below *root* only: a checkout may itself sit
    # in a folder with a private name.
    written = rel
    if os.path.isabs(rel):
        try:
            written = str(Path(os.path.normpath(rel)).relative_to(os.path.normpath(root)))
        except ValueError:
            written = ""
    if is_private_path(written) or is_private_path(inside.as_posix()):
        return None
    return target
