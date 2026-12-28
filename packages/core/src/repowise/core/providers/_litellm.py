"""What the litellm LLM provider and the litellm embedder share.

One place imports litellm, and one place orders the settings that name its
gateway.
"""

from __future__ import annotations

import os
from typing import Any

from repowise.core.platform.offline import apply_offline_env


def import_litellm(what: str = "The litellm provider", *, bundled_price_map: bool = False) -> Any:
    """Import litellm, or raise naming *what* and the command that installs it.

    litellm ships as the ``repowise[litellm]`` extra, not in the default
    install, and is imported only at call time because it is large.

    The first import in a process downloads litellm's model price map unless
    ``LITELLM_LOCAL_MODEL_COST_MAP`` is ``True``, so whichever caller imports
    first decides for the process. Offline mode always sets it.
    ``bundled_price_map`` also sets it online when the user has not: the
    embedder never reads the map, so a search should not wait on the download.
    The LLM provider does read it, for reasoning support and the model list,
    and leaves the choice to the user.
    """
    apply_offline_env()
    # In its default mode, "DEV", litellm loads the nearest .env on import.
    # repowise reads its settings itself.
    os.environ["LITELLM_MODE"] = "PRODUCTION"
    if bundled_price_map:
        os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    try:
        import litellm  # type: ignore[import-untyped]
    except ImportError:
        from repowise.core.extras import require

        require("litellm", what)
        raise  # installed but broken: the original error says why
    return litellm


def gateway_url(
    api_base: str | None = None,
    base_url: str | None = None,
) -> str | None:
    """*api_base* > *base_url* > the exported variables, in the spec's order.

    Only orders values. It never reads a repo's own settings: a URL from
    there goes through ``check_repo_base_url`` before it is passed in.
    """
    from repowise.core.providers.llm.specs import PROVIDER_SPECS

    exported = (os.environ.get(var) for var in PROVIDER_SPECS["litellm"].base_url_envs)
    return api_base or base_url or next(filter(None, exported), None)
