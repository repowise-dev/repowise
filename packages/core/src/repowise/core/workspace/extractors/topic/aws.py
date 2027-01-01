"""Amazon SQS queues and SNS topics: AWS SDK for JS, boto3, SDK v2 for Java, Spring Cloud AWS.

Every call names its destination by URL or ARN (``QueueUrl``, ``TopicArn``),
never by name, so the name is the URL's last path segment or the ARN's last
field: ``https://sqs.eu-west-1.amazonaws.com/123/orders`` and
``arn:aws:sns:eu-west-1:123:orders`` are both ``orders``. A URL built as
``${base}/orders`` still names its queue. A call is read only when its file
spells the key, so ``bot.sendMessage(chatId, text)`` is never a queue.

The Java SDK names it in a builder chain, ``SendMessageRequest.builder()
.queueUrl(u)``. Spring's ``@SqsListener`` and ``SqsTemplate`` take a queue name,
URL or ARN, and a ``${...}`` property placeholder is refused.
"""

from __future__ import annotations

import re

from repowise.core.workspace.contracts import TOPIC_KIND_QUEUE, TOPIC_KIND_TOPIC

from ..langs import JAVA, JS_TS, KOTLIN, PYTHON
from ..strings import Arg
from .dialect import ReceiverCall, TopicCall, TopicDialect, last_segment

_QUEUE_URL = Arg(keys=("QueueUrl", "queueUrl"))
_TOPIC_ARN = Arg(keys=("TopicArn",))
_SQS = ("QueueUrl", "queueUrl")
_SNS = ("TopicArn",)
_queue_name = last_segment("/")
_topic_name = last_segment(":")
_JVM = JAVA | KOTLIN
_FIRST = Arg(pos=0)
_SPRING = ("io.awspring.cloud.sqs",)


def _spring_queue_name(text: str) -> str | None:
    """A queue name, URL or ARN. A placeholder keeps its hole: ``${q:a/b}`` is not ``b``."""
    if "${" in text:
        return text
    return _topic_name(text) if text.startswith("arn:") else _queue_name(text)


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


def _sqs_builder(request: str, role: str, label: str) -> TopicCall:
    return TopicCall(
        head=re.compile(rf"\b{request}\s*\.\s*builder\s*\("),
        role=role,
        label=label,
        extensions=_JVM,
        name=_FIRST,
        kind=TOPIC_KIND_QUEUE,
        requires=("software.amazon.awssdk.services.sqs",),
        normalize=_queue_name,
        setter="queueUrl",
    )


def _sns_builder(request: str, role: str) -> TopicCall:
    return TopicCall(
        head=re.compile(rf"\b{request}\s*\.\s*builder\s*\("),
        role=role,
        label=request,
        extensions=_JVM,
        name=_FIRST,
        kind=TOPIC_KIND_TOPIC,
        requires=("software.amazon.awssdk.services.sns",),
        normalize=_topic_name,
        setter="topicArn",
    )


def _sqs_template(verbs: str, role: str, label: str) -> ReceiverCall:
    # Two arguments only: `send(payload)` goes to the template's default queue.
    return ReceiverCall(
        types=re.compile(r"\bSqs(?:Template|(?:Async)?Operations)\b"),
        verbs=verbs,
        role=role,
        label=label,
        extensions=_JVM,
        name=_FIRST,
        requires=_SPRING,
        kind=TOPIC_KIND_QUEUE,
        normalize=_spring_queue_name,
        arg_counts=(2,),
    )


SQS = TopicDialect(
    name="sqs",
    receivers=(
        _sqs_template("send(?:Many)?(?:Async)?", "provider", "SqsTemplate.send"),
        _sqs_template("receive(?:Many)?(?:Async)?", "consumer", "SqsTemplate.receive"),
    ),
    calls=(
        _sqs(r"\bnew\s+SendMessage(?:Batch)?Command\s*\(", "provider", "SendMessageCommand", JS_TS),
        _sqs(r"\bnew\s+ReceiveMessageCommand\s*\(", "consumer", "ReceiveMessageCommand", JS_TS),
        _sqs(r"\.\s*sendMessage(?:Batch)?\s*\(", "provider", "sqs.sendMessage", JS_TS),
        _sqs(r"\.\s*receiveMessage\s*\(", "consumer", "sqs.receiveMessage", JS_TS),
        _sqs(r"\bConsumer\s*\.\s*create\s*\(", "consumer", "Consumer.create", JS_TS),
        _sqs(r"\.\s*send_message(?:_batch)?\s*\(", "provider", "send_message", PYTHON),
        _sqs(r"\.\s*receive_message\s*\(", "consumer", "receive_message", PYTHON),
        _sqs_builder("SendMessage(?:Batch)?Request", "provider", "SendMessageRequest"),
        _sqs_builder("ReceiveMessageRequest", "consumer", "ReceiveMessageRequest"),
        TopicCall(
            head=re.compile(r"@SqsListener\s*\("),
            role="consumer",
            label="@SqsListener",
            extensions=_JVM,
            name=Arg(keys=("value", "queueNames"), pos=0),
            kind=TOPIC_KIND_QUEUE,
            requires=_SPRING,
            normalize=_spring_queue_name,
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
        _sns_builder("PublishRequest", "provider"),
        _sns_builder("SubscribeRequest", "consumer"),
    ),
)

__all__ = ["SNS", "SQS"]
