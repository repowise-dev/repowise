"""Amazon SQS queues and SNS topics: AWS SDK v3 commands, v2 client calls, sqs-consumer, boto3.

Every call names its destination by URL or ARN (``QueueUrl``, ``TopicArn``),
never by name, so the name is the URL's last path segment or the ARN's last
field: ``https://sqs.eu-west-1.amazonaws.com/123/orders`` and
``arn:aws:sns:eu-west-1:123:orders`` are both ``orders``. A URL built as
``${base}/orders`` still names its queue. A call is read only when its file
spells the key, so ``bot.sendMessage(chatId, text)`` is never a queue.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from repowise.core.workspace.contracts import TOPIC_KIND_QUEUE, TOPIC_KIND_TOPIC
from repowise.core.workspace.origins import ContractOrigin

from ..langs import JS_TS, PYTHON
from ..strings import Arg
from .dialect import TopicCall, TopicDialect, last_segment, topic_contract

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext

_QUEUE_URL = Arg(keys=("QueueUrl", "queueUrl"))
_TOPIC_ARN = Arg(keys=("TopicArn",))
_SQS = ("QueueUrl", "queueUrl")
_SNS = ("TopicArn",)
_queue_name = last_segment("/")
_topic_name = last_segment(":")


def _sqs(head: str, role: str, label: str, extensions: frozenset[str]) -> TopicCall:
    return TopicCall(
        head=re.compile(head),
        role=role,
        label=label,
        extensions=extensions,
        name=_QUEUE_URL,
        kind=TOPIC_KIND_QUEUE,
        requires=_SQS,
        normalize=_queue_name,
    )


def _sns(head: str, role: str, label: str, extensions: frozenset[str]) -> TopicCall:
    return TopicCall(
        head=re.compile(head),
        role=role,
        label=label,
        extensions=extensions,
        name=_TOPIC_ARN,
        kind=TOPIC_KIND_TOPIC,
        requires=_SNS,
        normalize=_topic_name,
    )


SQS = TopicDialect(
    name="sqs",
    calls=(
        _sqs(r"\bnew\s+SendMessage(?:Batch)?Command\s*\(", "provider", "SendMessageCommand", JS_TS),
        _sqs(r"\bnew\s+ReceiveMessageCommand\s*\(", "consumer", "ReceiveMessageCommand", JS_TS),
        _sqs(r"\.\s*sendMessage(?:Batch)?\s*\(", "provider", "sqs.sendMessage", JS_TS),
        _sqs(r"\.\s*receiveMessage\s*\(", "consumer", "sqs.receiveMessage", JS_TS),
        _sqs(r"\bConsumer\s*\.\s*create\s*\(", "consumer", "Consumer.create", JS_TS),
        _sqs(r"\.\s*send_message(?:_batch)?\s*\(", "provider", "send_message", PYTHON),
        _sqs(r"\.\s*receive_message\s*\(", "consumer", "receive_message", PYTHON),
    ),
)

SNS = TopicDialect(
    name="sns",
    calls=(
        _sns(r"\bnew\s+PublishCommand\s*\(", "provider", "PublishCommand", JS_TS),
        _sns(r"\bnew\s+SubscribeCommand\s*\(", "consumer", "SubscribeCommand", JS_TS),
        _sns(r"\.\s*publish\s*\(", "provider", "sns.publish", JS_TS | PYTHON),
        _sns(r"\.\s*subscribe\s*\(", "consumer", "sns.subscribe", JS_TS | PYTHON),
    ),
)

__all__ = ["EVENTBRIDGE", "SNS", "SQS"]


_EB_BROKER = "eventbridge"
_EB_YAML = frozenset({".yaml", ".yml"})
_EB_EXTENSIONS = JS_TS | PYTHON | _EB_YAML
_EB_REQUIRES = ("PutEvents", "putEvents", "put_events", "eventPattern", "event_pattern", "EventPattern", "EventBridgeRule")

_PUT_EVENTS_RE = re.compile(
    r"(?:\bnew\s+PutEventsCommand|\.\s*putEvents|\.\s*put_events)\s*\("
)
_EVENT_PATTERN_RE = re.compile(
    r"""(?:['"]?(?:eventPattern|event_pattern|EventPattern)['"]?\s*[:=]\s*\{)"""
)
_SOURCE_FIELD_RE = re.compile(r"""['"]?Source['"]?\s*:\s*['"](?P<val>[^'"]+)['"]""")
_DETAIL_TYPE_FIELD_RE = re.compile(r"""['"]?DetailType['"]?\s*:\s*['"](?P<val>[^'"]+)['"]""")
_PATTERN_SOURCE_RE = re.compile(r"""['"]?source['"]?\s*:\s*\[(?P<vals>[^\]]*)\]""")
_PATTERN_DETAIL_TYPE_RE = re.compile(
    r"""['"]?(?:detailType|detail_type|detail-type)['"]?\s*:\s*\[(?P<vals>[^\]]*)\]"""
)
_QUOTED_STR_RE = re.compile(r"""['"]([^'"]+)['"]""")


def _balanced_block(text: str, start: int, open_ch: str, close_ch: str) -> str | None:
    if start >= len(text) or text[start] != open_ch:
        return None
    depth = 0
    in_quote: str | None = None
    escaped = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if in_quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_quote:
                in_quote = None
            continue
        if ch in ("'", '"'):
            in_quote = ch
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[start : idx + 1]
    return None


def _iter_entry_dicts(block: str) -> list[str]:
    entries_match = re.search(r"""['"]?Entries['"]?\s*[:=]\s*\[""", block)
    if not entries_match:
        return []
    list_block = _balanced_block(block, entries_match.end() - 1, "[", "]")
    if not list_block:
        return []
    dicts: list[str] = []
    idx = 0
    while idx < len(list_block):
        if list_block[idx] == "{":
            item = _balanced_block(list_block, idx, "{", "}")
            if item:
                dicts.append(item)
                idx += len(item)
                continue
        idx += 1
    return dicts


def _pattern_pairs(pattern: object) -> list[tuple[str, str]]:
    if not isinstance(pattern, dict):
        return []
    sources = pattern.get("source")
    detail_types = pattern.get("detail-type") or pattern.get("detailType") or pattern.get("detail_type")
    if not isinstance(sources, list) or not isinstance(detail_types, list):
        return []
    out: list[tuple[str, str]] = []
    for src in sources:
        if not isinstance(src, str) or not src:
            continue
        for dt in detail_types:
            if not isinstance(dt, str) or not dt:
                continue
            out.append((src, dt))
    return out


def _walk_cfn_patterns(node: object) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if isinstance(node, dict):
        node_type = node.get("Type")
        props = node.get("Properties")
        if node_type == "AWS::Events::Rule" and isinstance(props, dict):
            out.extend(_pattern_pairs(props.get("EventPattern")))
        elif node_type == "EventBridgeRule" and isinstance(props, dict):
            out.extend(_pattern_pairs(props.get("Pattern")))
        elif "EventPattern" in node and isinstance(node["EventPattern"], dict):
            out.extend(_pattern_pairs(node["EventPattern"]))
        for v in node.values():
            if isinstance(v, (dict, list)):
                out.extend(_walk_cfn_patterns(v))
    elif isinstance(node, list):
        for item in node:
            out.extend(_walk_cfn_patterns(item))
    return out


class EventBridgeDialect:
    """AWS EventBridge PutEvents (producer) and rule event patterns (consumer)."""

    name = _EB_BROKER
    extensions = _EB_EXTENSIONS
    requires = _EB_REQUIRES

    def extract(self, ctx: ScanContext) -> list[Contract]:
        out: list[Contract] = []
        content = ctx.content

        if ctx.suffix in _EB_YAML:
            import yaml

            try:
                docs = list(yaml.safe_load_all(content))
            except (yaml.YAMLError, RecursionError):
                return []
            seen_offset: dict[str, int] = {}
            for doc in docs:
                for src, dt in _walk_cfn_patterns(doc):
                    key = f"{src}/{dt}"
                    start = seen_offset.get(dt, 0)
                    found = re.search(rf"-\s*['\"]?{re.escape(dt)}", content[start:])
                    offset = start + found.start() if found else 0
                    seen_offset[dt] = offset + 1
                    out.append(
                        topic_contract(
                            ctx,
                            name=key,
                            broker=_EB_BROKER,
                            kind=TOPIC_KIND_TOPIC,
                            role="consumer",
                            label="EventPattern",
                            origin=ContractOrigin.ROUTE_REGISTRATION,
                            offset=offset,
                        )
                    )
            return out

        for m in _PUT_EVENTS_RE.finditer(content):
            block = _balanced_block(content, m.end() - 1, "(", ")")
            if not block:
                continue
            for entry in _iter_entry_dicts(block):
                src_m = _SOURCE_FIELD_RE.search(entry)
                dt_m = _DETAIL_TYPE_FIELD_RE.search(entry)
                if src_m and dt_m:
                    name = f"{src_m.group('val')}/{dt_m.group('val')}"
                    out.append(
                        topic_contract(
                            ctx,
                            name=name,
                            broker=_EB_BROKER,
                            kind=TOPIC_KIND_TOPIC,
                            role="provider",
                            label="PutEvents",
                            origin=ContractOrigin.CLIENT_CALL,
                            offset=m.start(),
                        )
                    )

        for m in _EVENT_PATTERN_RE.finditer(content):
            block = _balanced_block(content, m.end() - 1, "{", "}")
            if not block:
                continue
            src_m = _PATTERN_SOURCE_RE.search(block)
            dt_m = _PATTERN_DETAIL_TYPE_RE.search(block)
            if not src_m or not dt_m:
                continue
            sources = _QUOTED_STR_RE.findall(src_m.group("vals"))
            detail_types = _QUOTED_STR_RE.findall(dt_m.group("vals"))
            for src in sources:
                for dt in detail_types:
                    out.append(
                        topic_contract(
                            ctx,
                            name=f"{src}/{dt}",
                            broker=_EB_BROKER,
                            kind=TOPIC_KIND_TOPIC,
                            role="consumer",
                            label="eventPattern",
                            origin=ContractOrigin.ROUTE_REGISTRATION,
                            offset=m.start(),
                        )
                    )
        return out


EVENTBRIDGE = EventBridgeDialect()

