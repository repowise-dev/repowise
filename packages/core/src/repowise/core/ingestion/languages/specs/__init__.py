"""Language specification registry data — one module per language.

Each ``specs/<tag>.py`` defines a single ``SPEC`` (a
:class:`~repowise.core.ingestion.languages.spec.LanguageSpec`). This package
aggregates them into ``ALL_SPECS`` in a stable, deliberate order: the
extension-to-language map is built first-spec-wins, so order is significant
(e.g. TypeScript before JavaScript). Adding a language = drop a new
``specs/<tag>.py`` module and slot it into ``ALL_SPECS`` below.
"""

from __future__ import annotations

from ..spec import LanguageSpec
from .apex import SPEC as _APEX
from .arkts import SPEC as _ARKTS
from .asciidoc import SPEC as _ASCIIDOC
from .astro import SPEC as _ASTRO
from .aura import SPEC as _AURA
from .bms import SPEC as _BMS
from .c import SPEC as _C
from .capnp import SPEC as _CAPNP
from .clojure import SPEC as _CLOJURE
from .cobol import SPEC as _COBOL
from .cpp import SPEC as _CPP
from .crystal import SPEC as _CRYSTAL
from .csd import SPEC as _CSD
from .csharp import SPEC as _CSHARP
from .dart import SPEC as _DART
from .dlang import SPEC as _DLANG
from .dockerfile import SPEC as _DOCKERFILE
from .elixir import SPEC as _ELIXIR
from .elm import SPEC as _ELM
from .erlang import SPEC as _ERLANG
from .fsharp import SPEC as _FSHARP
from .gdscript import SPEC as _GDSCRIPT
from .go import SPEC as _GO
from .godot_resource import SPEC as _GODOT_RESOURCE
from .graphql import SPEC as _GRAPHQL
from .haskell import SPEC as _HASKELL
from .html import SPEC as _HTML
from .java import SPEC as _JAVA
from .javascript import SPEC as _JAVASCRIPT
from .jcl import SPEC as _JCL
from .json import SPEC as _JSON
from .julia import SPEC as _JULIA
from .kotlin import SPEC as _KOTLIN
from .lean import SPEC as _LEAN
from .luau import SPEC as _LUAU
from .makefile import SPEC as _MAKEFILE
from .markdown import SPEC as _MARKDOWN
from .nim import SPEC as _NIM
from .objectivec import SPEC as _OBJECTIVEC
from .ocaml import SPEC as _OCAML
from .openapi import SPEC as _OPENAPI
from .pascal import SPEC as _PASCAL
from .pascal_form import SPEC as _PASCAL_FORM
from .perl import SPEC as _PERL
from .php import SPEC as _PHP
from .proto import SPEC as _PROTO
from .python import SPEC as _PYTHON
from .qml import SPEC as _QML
from .r import SPEC as _R
from .razor import SPEC as _RAZOR
from .rst import SPEC as _RST
from .ruby import SPEC as _RUBY
from .rust import SPEC as _RUST
from .salesforce_flow import SPEC as _SALESFORCE_FLOW
from .salesforce_object import SPEC as _SALESFORCE_OBJECT
from .scala import SPEC as _SCALA
from .shell import SPEC as _SHELL
from .soql import SPEC as _SOQL
from .sql import SPEC as _SQL
from .svelte import SPEC as _SVELTE
from .swift import SPEC as _SWIFT
from .tcl import SPEC as _TCL
from .terraform import SPEC as _TERRAFORM
from .toml import SPEC as _TOML
from .typescript import SPEC as _TYPESCRIPT
from .unknown import SPEC as _UNKNOWN
from .vbnet import SPEC as _VBNET
from .visualforce import SPEC as _VISUALFORCE
from .vue import SPEC as _VUE
from .xaml import SPEC as _XAML
from .yaml import SPEC as _YAML
from .zig import SPEC as _ZIG

# Order matters: the registry builds its extension map first-spec-wins.
ALL_SPECS: tuple[LanguageSpec, ...] = (
    # -----------------------------------------------------------------
    # Full-tier languages (AST + imports + calls + heritage + bindings)
    # -----------------------------------------------------------------
    _PYTHON,
    _TYPESCRIPT,
    _JAVASCRIPT,
    # Must follow _TYPESCRIPT: shares_grammar_with resolves against the
    # registry built so far, so typescript's grammar has to be loaded first.
    _SVELTE,
    _VUE,
    _ASTRO,
    _ARKTS,
    _GO,
    _RUST,
    _JAVA,
    # -----------------------------------------------------------------
    # Partial-tier languages (AST + some imports, gaps in calls/bindings)
    # -----------------------------------------------------------------
    _CPP,
    _C,
    # -----------------------------------------------------------------
    # Traversal-tier languages (scaffolded — grammar not yet wired)
    # -----------------------------------------------------------------
    _KOTLIN,
    _RUBY,
    _CSHARP,
    # Must follow _CSHARP: shares_grammar_with resolves against the registry
    # built so far, so csharp's grammar has to be loaded first. Razor/Blazor
    # markup (.razor, .cshtml) projects its C# regions (``@code`` / ``@{ }``
    # blocks) into a C# buffer via ``sfc_source``, exactly as svelte/vue
    # project into TypeScript.
    _RAZOR,
    _PHP,
    _SWIFT,
    _SCALA,
    _DART,
    _PASCAL,
    # Delphi / FireMonkey / Lazarus forms: no grammar, read by the
    # ``pascal_forms`` framework handler, which links each to its unit.
    _PASCAL_FORM,
    _COBOL,
    _GDSCRIPT,
    _VBNET,
    _APEX,
    _PERL,
    _TCL,
    # -----------------------------------------------------------------
    # Config / data / markup languages (passthrough — no AST)
    # -----------------------------------------------------------------
    _SHELL,
    _YAML,
    _JSON,
    _TOML,
    _PROTO,
    _CAPNP,
    _GRAPHQL,
    _TERRAFORM,
    _DOCKERFILE,
    _MAKEFILE,
    _MARKDOWN,
    _ASCIIDOC,
    _RST,
    _SQL,
    _OPENAPI,
    # HTML carries no symbols, but <script src>/<link href> are real file-level
    # edges — extracted on the no-grammar path and resolved as document- or
    # root-relative asset paths. Markup, so it is never reported as dead code
    # while its edges still anchor what it references.
    _HTML,
    # Salesforce Visualforce markup: no symbols, edges from framework_edges/visualforce.py.
    _VISUALFORCE,
    # XAML / AXAML markup for WPF, WinUI 3, UWP, MAUI, Avalonia, Uno.
    # No AST grammar — handled by the XamlDynamicHints extractor which
    # emits ``dynamic_uses`` edges to bound C# types. Registered here so
    # that the traverser surfaces a file node these edges can attach to.
    _XAML,
    # Godot scenes/resources and project.godot. Data, so never reported as
    # dead, but a Godot script is attached to a scene rather than imported
    # by another script, so these files carry nearly every inbound edge the
    # .gd graph has. See the spec's docstring.
    _GODOT_RESOURCE,
    # Salesforce Aura markup, routed by path (aura/<bundle>/). Edges come from
    # framework_edges/aura.py. See the spec's docstring.
    _AURA,
    # Salesforce flows. See the spec's docstring.
    _SALESFORCE_FLOW,
    # Salesforce object/field metadata and saved SOQL queries.
    _SALESFORCE_OBJECT,
    _SOQL,
    # Mainframe job control, CICS screen maps and CSD definitions; edges from
    # framework_edges/mainframe.py.
    _JCL,
    _BMS,
    _CSD,
    # -----------------------------------------------------------------
    # Extra languages — git blame coverage only (passthrough + is_code)
    # These exist so git_indexer tracks their history even though
    # tree-sitter grammars are not installed.
    # -----------------------------------------------------------------
    _OBJECTIVEC,
    _ELIXIR,
    _ERLANG,
    _LUAU,
    _R,
    _ZIG,
    _JULIA,
    _CLOJURE,
    _ELM,
    _HASKELL,
    _LEAN,
    _QML,
    _OCAML,
    _FSHARP,
    _CRYSTAL,
    _NIM,
    _DLANG,
    # Sentinel for unclassified files
    _UNKNOWN,
)

__all__ = ["ALL_SPECS"]
