"""Spring (Java / Kotlin) HTTP provider dialect.

``@GetMapping("/users")`` names the verb and sub-path; the ``@RequestMapping``
on the type around it is the prefix. The annotations are recognised by
``ingestion.framework_routes``, shared with the graph-edge builder that links
each route to its handler method.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from repowise.core.ingestion.framework_routes import (
    HTTP_METHODS,
    micronaut_annotations,
    spring_class_paths,
    spring_class_verbs,
    spring_route_prefixes,
    spring_route_verbs,
    spring_routes,
)

from ..base import line_at
from ..calls import outside_comments
from ..langs import JAVA, KOTLIN
from .dialect import build_provider_contract
from .mounts import compose_prefix

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext


class SpringDialect:
    name = "spring"
    extensions = JAVA | KOTLIN
    requires = ("Mapping",)

    def extract(self, ctx: ScanContext) -> list[Contract]:
        content = ctx.content
        annotations = micronaut_annotations(content)
        class_paths = spring_class_paths(content, annotations)
        class_verbs = spring_class_verbs(content, annotations)
        out: list[Contract] = []
        for route in outside_comments(ctx, spring_routes(content, annotations)):
            # An unrestricted `@RequestMapping` inherits class-level verbs or
            # serves every verb (`*`) when neither level restricts `method`.
            if route.path is None:
                continue
            verbs = spring_route_verbs(class_verbs, route.offset) if route.verb == "ALL" else (route.verb,)
            methods = [v for v in ("*" if v == "ALL" else v for v in verbs) if v == "*" or v in HTTP_METHODS]
            if not methods:
                continue
            for prefix in spring_route_prefixes(class_paths, route.offset) or ():
                for method in methods:
                    c = build_provider_contract(
                        ctx,
                        method=method,
                        # An empty mapping on an unmapped class is the root route.
                        path_raw=compose_prefix(prefix, route.path) or "/",
                        framework="spring",
                        line=line_at(content, route.offset),
                    )
                    if c is not None:
                        out.append(c)
        return out
