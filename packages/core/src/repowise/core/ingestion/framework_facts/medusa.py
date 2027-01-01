"""Medusa 2 commerce framework conventions."""

from __future__ import annotations

from .base import FrameworkFacts, _js

MEDUSA = FrameworkFacts(
    name="Medusa",
    anchor="framework:medusa",
    npm_packages=("@medusajs/framework", "@medusajs/medusa"),
    front_globs=_js("medusa-config"),
    entry_globs=_js(
        "medusa-config",
        "src/api/*/route",
        "src/api/route",
        "src/api/middlewares",
        "src/workflows/*",
        "src/subscribers/*",
        "src/jobs/*",
        "src/links/*",
        "src/modules/*/index",
        "src/modules/*/service",
        "src/modules/*/models/*",
        "src/modules/*/migrations/*",
        "src/admin/widgets/*",
        "src/admin/routes/*/page",
        "src/admin/routes/page",
    ),
)
