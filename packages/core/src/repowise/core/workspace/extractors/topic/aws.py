"""Amazon SQS queues and SNS topics: JS/TS and Python calls, and the .NET SDK's.

Every call names its destination by URL or ARN (``QueueUrl``, ``TopicArn``),
never by name, so the name is the URL's last path segment or the ARN's last
field: ``https://sqs.eu-west-1.amazonaws.com/123/orders`` and
``arn:aws:sns:eu-west-1:123:orders`` are both ``orders``. A URL built as
``${base}/orders`` still names its queue. A JS/TS or Python call is read only when its file spells the key, so
``bot.sendMessage(chatId, text)`` is never a queue. The .NET SDK takes a
request object (``new SendMessageRequest { QueueUrl = ... }``) or the URL /
ARN itself (``SendMessageAsync(url, body)``, ``PublishAsync(arn, message)``);
the string forms share their names with other libraries, so they are read
only in a file importing the AWS namespace and only when the value is a
queue URL or a topic ARN, never a bare name another library would mean.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from repowise.core.workspace.contracts import TOPIC_KIND_QUEUE, TOPIC_KIND_TOPIC

from ..langs import CSHARP, JS_TS, PYTHON
from ..strings import Arg
from .dialect import TopicCall, TopicDialect, last_segment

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


# The .NET string forms: the value itself must say it is a queue or a topic.
# A queue URL is an http(s) URL whose host names SQS (``sqs.<region>.
# amazonaws.com``, the legacy ``<account>.queue.amazonaws.com``) or whose
# path carries the account id before the queue name, as LocalStack writes
# it (``http://localhost:4566/000000000000/orders``; ElasticMQ writes
# ``/queue/orders``). Anything else --
# ``"orders"``, a configuration value that resolved to a plain name -- is
# another library's call or no destination this file can settle.
_QUEUE_URL_RE = re.compile(
    r"^https?://(?P<host>[^/]+)/(?:(?P<account>\d+|queue)/)?(?P<queue>[^/?#]+)/?$"
)
_TOPIC_ARN_RE = re.compile(r"^arn:aws[a-z-]*:sns:[^:]*:\d*:(?P<topic>[^:]+)$")


def _dotnet_queue_name(text: str) -> str | None:
    m = _QUEUE_URL_RE.match(text.strip())
    if m is None:
        return None
    host = m.group("host").lower()
    if "sqs" not in host and "queue.amazonaws.com" not in host and not m.group("account"):
        return None
    return m.group("queue")


def _dotnet_topic_name(text: str) -> str | None:
    m = _TOPIC_ARN_RE.match(text.strip())
    return m.group("topic") if m else None


def _dotnet(
    head: str,
    role: str,
    label: str,
    *,
    name: Arg,
    kind: str,
    requires: tuple[str, ...],
    normalize: Callable[[str], str | None],
) -> TopicCall:
    return TopicCall(
        head=re.compile(head),
        role=role,
        label=label,
        extensions=CSHARP,
        name=name,
        kind=kind,
        requires=requires,
        normalize=normalize,
    )


_SQS_DOTNET = ("Amazon.SQS",)
_SNS_DOTNET = ("Amazon.SimpleNotificationService",)
# A request object is read by its own row; the string form must not also
# read it as an unresolved name.
_NOT_REQUEST = r"(?!\s*new\b)"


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
        _dotnet(
            r"\bnew\s+SendMessage(?:Batch)?Request\s*\{",
            "provider",
            "SendMessageRequest",
            name=_QUEUE_URL,
            kind=TOPIC_KIND_QUEUE,
            requires=_SQS_DOTNET,
            normalize=_queue_name,
        ),
        _dotnet(
            r"\bnew\s+ReceiveMessageRequest\s*\{",
            "consumer",
            "ReceiveMessageRequest",
            name=_QUEUE_URL,
            kind=TOPIC_KIND_QUEUE,
            requires=_SQS_DOTNET,
            normalize=_queue_name,
        ),
        _dotnet(
            rf"\.\s*SendMessageAsync\s*\({_NOT_REQUEST}",
            "provider",
            "sqs.SendMessageAsync",
            name=Arg(pos=0),
            kind=TOPIC_KIND_QUEUE,
            requires=_SQS_DOTNET,
            normalize=_dotnet_queue_name,
        ),
        _dotnet(
            rf"\.\s*ReceiveMessageAsync\s*\({_NOT_REQUEST}",
            "consumer",
            "sqs.ReceiveMessageAsync",
            name=Arg(pos=0),
            kind=TOPIC_KIND_QUEUE,
            requires=_SQS_DOTNET,
            normalize=_dotnet_queue_name,
        ),
    ),
)

SNS = TopicDialect(
    name="sns",
    calls=(
        _sns(r"\bnew\s+PublishCommand\s*\(", "provider", "PublishCommand", JS_TS),
        _sns(r"\bnew\s+SubscribeCommand\s*\(", "consumer", "SubscribeCommand", JS_TS),
        _sns(r"\.\s*publish\s*\(", "provider", "sns.publish", JS_TS | PYTHON),
        _sns(r"\.\s*subscribe\s*\(", "consumer", "sns.subscribe", JS_TS | PYTHON),
        _dotnet(
            r"\bnew\s+PublishRequest\s*\{",
            "provider",
            "PublishRequest",
            name=_TOPIC_ARN,
            kind=TOPIC_KIND_TOPIC,
            requires=_SNS_DOTNET,
            normalize=_topic_name,
        ),
        _dotnet(
            r"\bnew\s+SubscribeRequest\s*\{",
            "consumer",
            "SubscribeRequest",
            name=_TOPIC_ARN,
            kind=TOPIC_KIND_TOPIC,
            requires=_SNS_DOTNET,
            normalize=_topic_name,
        ),
        _dotnet(
            rf"\.\s*PublishAsync\s*\({_NOT_REQUEST}",
            "provider",
            "sns.PublishAsync",
            name=Arg(pos=0),
            kind=TOPIC_KIND_TOPIC,
            requires=_SNS_DOTNET,
            normalize=_dotnet_topic_name,
        ),
        _dotnet(
            rf"\.\s*SubscribeAsync\s*\({_NOT_REQUEST}",
            "consumer",
            "sns.SubscribeAsync",
            name=Arg(pos=0),
            kind=TOPIC_KIND_TOPIC,
            requires=_SNS_DOTNET,
            normalize=_dotnet_topic_name,
        ),
    ),
)

__all__ = ["SNS", "SQS"]
