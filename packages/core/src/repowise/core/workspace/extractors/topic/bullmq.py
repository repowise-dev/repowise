"""BullMQ and Bull job queues, directly and through ``@nestjs/bullmq``.

A ``Queue`` adds jobs and a ``Worker`` processes them, both named by the queue.
Bull and ``bee-queue`` have no ``Worker`` class: they register consumers with
``queue.process(...)`` on the queue variable itself, so ``.process()`` is read
when its receiver is unambiguously bound to ``new Queue("name")`` in the same
file (and the file imports ``bull`` or ``bee-queue``). ``Queue`` and ``Worker``
are common class names, so each call is read only in a file importing one of
the libraries.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import TYPE_CHECKING

from repowise.core.workspace.contracts import TOPIC_KIND_QUEUE
from repowise.core.workspace.origins import ContractOrigin

from ..calls import code_matches, file_strings
from ..langs import JS_TS
from ..strings import Arg, call_arguments, match_paren, split_top_level
from .dialect import TopicCall, TopicDialect, topic_contract

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext
    from ..calls import FileStrings

# The import specifiers `bullmq`, `bull`, `@nestjs/bull(mq)` and `bee-queue`.
_BULL = ("bullmq", "'bull'", '"bull"', "/bull", "bee-queue")
_BULL_PROCESS = ("'bull'", '"bull"', "bee-queue")
_NEST_BULL = ("@nestjs/bull",)
_FIRST = Arg(pos=0)

# Actual import/require of `bull` or `bee-queue` (excludes `bullmq` and `@nestjs/bull*`).
_BULL_IMPORT_RE = re.compile(
    r"""(?:(?:\bfrom|\bimport)\s+|\b(?:require|import)\s*\(\s*)['"](?:bull|bee-queue)(?:/[^'"]*)?['"]"""
)
_PROCESS_CALL_RE = re.compile(r"\.\s*process\s*\(")
_PROCESS_RECEIVER_RE = re.compile(r"(?<![\w$.])(?P<receiver>(?:this\s*\.\s*)?[A-Za-z_$][\w$]*)\s*$")
_CONTROL_PAREN_RE = re.compile(r"\b(?:if|for|while|switch|with)\s*$")
_PARAM_BODY_RE = re.compile(r"\s*(?::[^{};=`]*?)?\s*(?:=>|\{)")
_IDENT_RE = re.compile(r"[A-Za-z_$][\w$]*")


@lru_cache(maxsize=256)
def _assignment_re(receiver: str) -> re.Pattern[str]:
    """Every assignment to *receiver*, setting ``ctor`` when it is ``new Queue(``."""
    ctor = r"(?P<ctor>\bnew\s+Queue\s*(?:<[^>()]*>)?\s*\()?"
    if receiver.startswith("this."):
        field = re.escape(receiver.removeprefix("this."))
        return re.compile(
            rf"(?<![\w$.])this\s*\.\s*{field}\s*"
            rf"(?<![=!<>])(?:\|\||&&|\?\?)?=(?![=>])\s*{ctor}"
        )
    r = re.escape(receiver)
    return re.compile(
        rf"(?:"
        rf"\b(?:const|let|var)\s+{r}\s*:\s*(?:[^=;\n{{}},<>]|<[^=;\n{{}}<>]*>)+\s*"
        rf"|(?<![\w$.]){r}\s*"
        rf")(?<![=!<>])(?:\|\||&&|\?\?)?=(?![=>])\s*{ctor}"
    )


@lru_cache(maxsize=256)
def _other_binding_re(receiver: str) -> re.Pattern[str]:
    """Non-assignment bindings of *receiver*: single-param arrow, loop, destructuring."""
    r = re.escape(receiver)
    return re.compile(
        rf"(?<![\w$.]){r}\s*=>"
        rf"|\bfor\s*\(\s*(?:(?:const|let|var)\s+)?{r}\s+(?:of|in)\b"
        rf"|\{{[^{{}}]*(?<![\w$.]){r}(?=\s*[,}}=])[^{{}}]*\}}\s*=(?![=>])"
        rf"|\[[^\[\]]*(?<![\w$.]){r}\b[^\[\]]*\]\s*=(?![=>])"
    )


def _param_names(parameter: str) -> set[str]:
    """Identifiers bound by one JS/TS parameter."""
    parameter = parameter.strip().removeprefix("...").strip()
    if parameter[:1] in ("{", "["):
        closer = "}" if parameter[0] == "{" else "]"
        end = match_paren(parameter, 0, closer=closer)
        if end < 0:
            return set()
        out: set[str] = set()
        for entry in split_top_level(parameter[1:end], ","):
            target = entry.partition("=")[0].rpartition(":")[2]
            out.update(_param_names(target))
        return out
    m = _IDENT_RE.match(parameter)
    return {m.group(0)} if m else set()


def _bound_otherwise(ctx: ScanContext, receiver: str) -> bool:
    """Whether the file binds *receiver* as a parameter, loop or destructured name."""
    if receiver.startswith("this."):
        return False
    code = ctx.uncommented
    for m in _other_binding_re(receiver).finditer(code):
        if not ctx.in_string(m.start()):
            return True
    for m in re.finditer(r"\(", code):
        pos = m.start()
        if ctx.in_string(pos):
            continue
        if _CONTROL_PAREN_RE.search(code, max(0, pos - 16), pos):
            continue
        close = match_paren(code, pos)
        if close < 0:
            continue
        if not _PARAM_BODY_RE.match(code, close + 1):
            continue
        inner = code[pos + 1 : close]
        if receiver not in inner:
            continue
        for param in split_top_level(inner, ","):
            if receiver in _param_names(param):
                return True
    return False


def _queue_for_receiver(ctx: ScanContext, receiver: str, strings: FileStrings) -> str | None:
    """The queue name *receiver* is uniquely bound to via ``new Queue("name")``, or ``None``."""
    if _bound_otherwise(ctx, receiver):
        return None
    queue_name: str | None = None
    assignments = 0
    for m in _assignment_re(receiver).finditer(ctx.content):
        if ctx.in_comment(m.start()) or ctx.in_string(m.start()):
            continue
        assignments += 1
        if assignments > 1 or m.group("ctor") is None:
            return None
        ctor_args = call_arguments(ctx.content, m.end() - 1)
        if not ctor_args:
            return None
        names, refused = strings.resolve(ctor_args, _FIRST)
        if refused or len(names) != 1 or not names[0]:
            return None
        queue_name = names[0]
    return queue_name if assignments == 1 else None


def _process_consumers(ctx: ScanContext, broker: str) -> list[Contract]:
    """``consumer`` contracts for ``queue.process(...)`` calls in Bull / bee-queue files."""
    if "process" not in ctx.content:
        return []
    if _BULL_IMPORT_RE.search(ctx.uncommented) is None:
        return []
    strings: FileStrings | None = None
    resolved: dict[str, str | None] = {}
    out: list[Contract] = []
    uncommented = ctx.uncommented
    for m in code_matches(ctx, _PROCESS_CALL_RE):
        if ctx.in_string(m.start()):
            continue
        rec_match = _PROCESS_RECEIVER_RE.search(uncommented, max(0, m.start() - 80), m.start())
        if rec_match is None:
            continue
        args = call_arguments(ctx.content, m.end() - 1)
        if args is None:
            continue
        if args and not args[-1]:
            args = args[:-1]
        if not (1 <= len(args) <= 3) or not all(args):
            continue
        receiver = re.sub(r"\s+", "", rec_match.group("receiver"))
        if receiver not in resolved:
            if strings is None:
                strings = file_strings(ctx)
                if strings is None:
                    return []
            resolved[receiver] = _queue_for_receiver(ctx, receiver, strings)
        queue_name = resolved[receiver]
        if queue_name:
            out.append(
                topic_contract(
                    ctx,
                    name=queue_name,
                    broker=broker,
                    kind=TOPIC_KIND_QUEUE,
                    role="consumer",
                    label="Queue.process",
                    origin=ContractOrigin.CLIENT_CALL,
                    offset=m.start(),
                )
            )
    return out


def _queue(head: str, role: str, label: str, name: Arg, requires: tuple[str, ...]) -> TopicCall:
    return TopicCall(
        head=re.compile(head),
        role=role,
        label=label,
        extensions=JS_TS,
        name=name,
        kind=TOPIC_KIND_QUEUE,
        requires=requires,
    )


class BullMqDialect(TopicDialect):
    """BullMQ, Bull, ``bee-queue`` and ``@nestjs/bull(mq)`` job queues."""

    def extract(self, ctx: ScanContext) -> list[Contract]:
        out = super().extract(ctx)
        if ctx.has_any(_BULL_PROCESS):
            out.extend(_process_consumers(ctx, self.name))
        return out


BULLMQ = BullMqDialect(
    name="bullmq",
    calls=(
        _queue(r"\bnew\s+Queue\s*(?:<[^>()]*>)?\s*\(", "provider", "new Queue", _FIRST, _BULL),
        _queue(r"\bnew\s+Worker\s*(?:<[^>()]*>)?\s*\(", "consumer", "new Worker", _FIRST, _BULL),
        # A flow adds jobs to the queue its `queueName` names.
        _queue(
            r"\.\s*add(?:Bulk)?\s*\(",
            "provider",
            "FlowProducer.add",
            Arg(keys=("queueName",)),
            ("FlowProducer",),
        ),
        _queue(
            r"@Processor\s*\(",
            "consumer",
            "@Processor",
            Arg(keys=("name",), pos=0),
            _NEST_BULL,
        ),
        _queue(r"@InjectQueue\s*\(", "provider", "@InjectQueue", _FIRST, _NEST_BULL),
    ),
)

__all__ = ["BULLMQ"]
