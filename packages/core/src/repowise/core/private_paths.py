"""Which files of a checkout are private: the one rule every server reader uses.

Private are the ``.git`` and ``.repowise`` folders (or a worktree's ``.git``
file) and files whose name says they hold credentials, in any folder. A file
named as a template (``.env.example``) holds none and stays readable.

:func:`is_private_path` judges a path as written, for lists and index rows.
:func:`servable_path` also follows it on disk, for a reader about to open it.
"""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

#: Said beside ``complete`` in every list of matches, whether one was skipped or not.
NOT_SEARCHED = "private files (.env, keys, secrets)"

_PRIVATE_DIRS = frozenset({".git", ".repowise"})
_SSH_KEYS = ("id_rsa", "id_dsa", "id_ecdsa", "id_ecdsa_sk", "id_ed25519", "id_ed25519_sk")
_CREDENTIAL_FILES = frozenset(
    {
        *_SSH_KEYS,
        ".env",
        ".envrc",
        ".git-credentials",
        ".htpasswd",
        ".netrc",
        "_netrc",
        ".npmrc",
        ".pgpass",
        ".pypirc",
        *(f"{stem}.{ext}" for stem in ("secret", "secrets") for ext in ("json", "toml", "yaml", "yml")),
    }
)
#: A file whose name alone is ordinary, private in this folder.
_CREDENTIAL_PATHS = frozenset(
    {(".aws", "credentials"), (".docker", "config.json"), (".kube", "config")}
)
_CREDENTIAL_SUFFIXES = (".env", ".key", ".pem", ".tfvars", ".tfvars.json")
#: Kubernetes manifests; in a Helm chart's ``templates`` folder they hold placeholders.
_MANIFESTS = frozenset({"secret.yaml", "secret.yml", "secrets.yaml", "secrets.yml"})
_CHART_WORDS = frozenset({"chart", "charts", "helm"})
#: Folders whose ``.key`` files hold translations.
_LOCALE_DIRS = frozenset({"locale", "locales", "i18n", "l10n", "lang", "langs", "translations"})
_SERVICE_ACCOUNT = re.compile(r"service[-_]?account.*\.json")
#: Added to a name by an editor or a person who keeps a copy.
_COPY = re.compile(r"(?:\.(?:bak|backup|old|orig|save)|~)+$")
_TEMPLATE_WORDS = frozenset({"example", "sample", "template"})

# Lists run to a hundred thousand paths: most fail this and are not split.
_MAY_BE_PRIVATE = re.compile(
    r"\.(?:git|repowise|env|key|pem|tfvars|htpasswd|npmrc|pgpass|pypirc|aws|docker|kube)"
    r"|netrc|id_|secret|service[-_]?account",
    re.IGNORECASE,
)


def _plain(name: str) -> str:
    """*name* as the file systems that ignore case and trailing marks open it."""
    if not name.isascii():
        # HFS+ ignores format characters in a name.
        name = "".join(c for c in name if unicodedata.category(c) != "Cf")
    # Windows opens ``.env.``, ``.env `` and ``.env::$DATA`` as ``.env``;
    # Windows and macOS open ``.ENV`` as ``.env``.
    return name.partition(":")[0].rstrip(". ").casefold()


def _is_template(name: str) -> bool:
    words = re.split(r"[._-]", name)
    # ``.env.example``, or ``example.env``; ``.env.example.local`` is a real one.
    return words[-1] in _TEMPLATE_WORDS or (
        not name.startswith(".env") and any(w in _TEMPLATE_WORDS for w in words)
    )


def _in_chart_templates(folders: list[str]) -> bool:
    """Whether *folders* lead into ``templates`` of a chart, as in ``charts/api/templates``."""
    return "templates" in folders and any(
        not _CHART_WORDS.isdisjoint(re.split(r"[._-]", folder))
        for folder in folders[: folders.index("templates")]
    )


def _holds_credentials(folders: list[str], name: str) -> bool:
    """Whether the plain *name*, in *folders*, is that of a file that holds credentials."""
    if _is_template(name) or name.endswith(".schema.json"):
        return False
    name = _COPY.sub("", name)
    if name in _MANIFESTS and _in_chart_templates(folders):
        return False
    if name.endswith(".key") and not _LOCALE_DIRS.isdisjoint(folders):
        return False
    return (
        name in _CREDENTIAL_FILES
        or name.startswith((".env.", ".env-", ".env_"))
        or name.endswith(_CREDENTIAL_SUFFIXES)
        or _SERVICE_ACCOUNT.fullmatch(name) is not None
        or (folders[-1:] and (folders[-1], name) in _CREDENTIAL_PATHS)
    )


def is_private_path(rel: str) -> bool:
    """Whether the repo-relative path *rel* names a private file or one in a private folder."""
    if rel.isascii() and not _MAY_BE_PRIVATE.search(rel):
        return False
    names = [_plain(part) for part in rel.replace("\\", "/").split("/") if part]
    return any(n in _PRIVATE_DIRS or _holds_credentials(names[:i], n) for i, n in enumerate(names))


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
