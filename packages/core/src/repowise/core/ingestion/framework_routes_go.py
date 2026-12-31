from __future__ import annotations

import re
from collections.abc import Iterator

from .framework_routes import RouteMatch, _blank_outside, scan_code
from .framework_routes_args import call_arg_spans

_SERVING_ARGUMENT = {
    "github.com/gin-gonic/gin": -1,
    "github.com/cloudwego/hertz": -1,
    "github.com/gofiber/fiber": -1,
    "github.com/labstack/echo": 0,
}

_GO_HANDLER_NAME = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")


def go_serving_argument(content: str) -> int | None:
    positions = {index for router, index in _SERVING_ARGUMENT.items() if router in content}
    return positions.pop() if len(positions) == 1 else None


def go_route_handlers(content: str, route: RouteMatch, serving: int | None) -> Iterator[str]:
    if serving is None:
        if route.handler:
            yield route.handler
        return

    spans = call_arg_spans(content, route.paren_offset)
    if not spans:
        return
    if len(spans) <= 2:
        if route.handler and not route.handler_call:
            yield route.handler
        return

    arguments = spans[1:]
    handler = arguments.pop(serving)
    yield from _named_handlers(content, [handler, *arguments])


def _named_handlers(content: str, spans: list[tuple[int, int]]) -> Iterator[str]:
    for start, end in spans:
        expression = content[start:end]
        name = _blank_outside(expression, scan_code(expression)).strip()
        if _GO_HANDLER_NAME.fullmatch(name):
            yield name
