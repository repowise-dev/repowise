"""Named file-extension sets, resolved once from the language registry.

Dialects declare the languages they target by importing these constants instead
of re-deriving extension lists, so the language → extension mapping stays in the
registry and a dialect file reads as "this recogniser is for Rust" at a glance.
"""

from __future__ import annotations

import re

from repowise.core.ingestion.languages.registry import REGISTRY as _REGISTRY

JS_TS = _REGISTRY.extensions_for(["javascript", "typescript"])
# A component file, read as the TypeScript its script and expressions hold.
JS_COMPONENTS = {
    ext: tag for tag in ("vue", "svelte") for ext in _REGISTRY.extensions_for([tag])
}
PYTHON = _REGISTRY.extensions_for(["python"])
JAVA = _REGISTRY.extensions_for(["java"])
KOTLIN = _REGISTRY.extensions_for(["kotlin"])
RUBY = _REGISTRY.extensions_for(["ruby"])
PHP = _REGISTRY.extensions_for(["php"])
GO = _REGISTRY.extensions_for(["go"])
CSHARP = _REGISTRY.extensions_for(["csharp"])
CPP = _REGISTRY.extensions_for(["c", "cpp"])
VBNET = _REGISTRY.extensions_for(["vbnet"])
RUST = _REGISTRY.extensions_for(["rust"])
PROTO = _REGISTRY.extensions_for(["proto"])
APEX = _REGISTRY.extensions_for(["apex"])

# A JS / TS module file's extension, which an import specifier leaves off.
JS_EXTENSION_RE = re.compile(r"\.(?:[cm]?[jt]sx?)$")
