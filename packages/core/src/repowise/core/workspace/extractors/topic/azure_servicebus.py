"""Azure Service Bus queues and topics across .NET, JS/TS, and Python SDKs.

- .NET (``Azure.Messaging.ServiceBus``): ``CreateSender("orders")``,
  ``CreateProcessor`` / ``CreateReceiver`` / ``CreateSessionProcessor`` /
  ``CreateSessionReceiver`` / ``AcceptSessionAsync``, and ``[ServiceBusTrigger]``.
- JS/TS (``@azure/service-bus``): ``createSender("orders")`` and
  ``createReceiver("orders")`` / ``createReceiver("orders", "billing")``.
- Python (``azure.servicebus``): ``get_queue_sender``, ``get_queue_receiver``,
  ``get_topic_sender``, and ``get_subscription_receiver`` (positional or
  ``queue_name=`` / ``topic_name=`` keyword arguments).

A receive that also names a subscription (a second argument that is a string
literal or a name mentioning a subscription) reads a topic; any other call
reads a queue. A sender names only the entity, so it is a queue. The broker
matches by name, so a topic's sender and its subscription's consumer still
meet. Client calls are read only in files importing the respective SDK library;
the .NET trigger names the attribute itself. A trigger's ``%OrdersQueue%`` is
an app setting's name, not the entity's, and is refused.
"""

from __future__ import annotations

import re

from repowise.core.workspace.contracts import TOPIC_KIND_QUEUE, TOPIC_KIND_TOPIC
from repowise.core.workspace.origins import ContractOrigin

from ..langs import CSHARP, JS_TS, PYTHON
from ..strings import Arg
from .dialect import TopicCall, TopicDialect

_ENTITY = Arg(keys=("queueName", "topicName"), pos=0)
_JS_ENTITY = Arg(pos=0)
_PY_QUEUE_ENTITY = Arg(keys=("queue_name",), pos=0)
_PY_TOPIC_ENTITY = Arg(keys=("topic_name",), pos=0)

_CLIENT = ("Azure.Messaging.ServiceBus",)
_TRIGGER = ("ServiceBusTrigger",)
_JS_CLIENT = ("@azure/service-bus",)
_PY_CLIENT = ("azure.servicebus",)

#: A second argument naming a subscription: a string literal, or a name that says so.
_SUBSCRIPTION = (
    r'(?=\s*[^,()]+,\s*(?:(?:"[^"]*"|@"[^"]*"|\w*[Ss]ubscription\w*)\s*[,)]|subscriptionName\s*:))'
)
_NO_SUBSCRIPTION = _SUBSCRIPTION.replace("(?=", "(?!", 1)

_JS_SUBSCRIPTION = (
    r"""(?=\s*[^,()]+,\s*(?:"[^"]*"|'[^']*'|\w*[Ss]ubscription\w*)\s*[,)])"""
)
_JS_NO_SUBSCRIPTION = _JS_SUBSCRIPTION.replace("(?=", "(?!", 1)

_RECEIVERS = r"Create(?:Session)?(?:Processor|Receiver)|AcceptSessionAsync"
# `%Name%`, whole or inside a name: Functions puts the app setting's value there.
_APP_SETTING_RE = re.compile(r"%[^%]+%")


def _trigger_entity(text: str) -> str | None:
    return None if _APP_SETTING_RE.search(text) else text


def _call(
    head: str,
    role: str,
    label: str,
    kind: str,
    requires: tuple[str, ...],
    origin: ContractOrigin = ContractOrigin.CLIENT_CALL,
    *,
    extensions: frozenset[str] = CSHARP,
    name: Arg = _ENTITY,
) -> TopicCall:
    return TopicCall(
        head=re.compile(head),
        role=role,
        label=label,
        extensions=extensions,
        name=name,
        kind=kind,
        origin=origin,
        requires=requires,
        normalize=_trigger_entity if requires is _TRIGGER else None,
    )


AZURE_SERVICE_BUS = TopicDialect(
    name="azure_servicebus",
    calls=(
        # .NET (Azure.Messaging.ServiceBus)
        _call(r"\.\s*CreateSender\s*\(", "provider", "CreateSender", TOPIC_KIND_QUEUE, _CLIENT),
        _call(
            rf"\.\s*(?:{_RECEIVERS})\s*\({_SUBSCRIPTION}",
            "consumer",
            "CreateProcessor",
            TOPIC_KIND_TOPIC,
            _CLIENT,
        ),
        _call(
            rf"\.\s*(?:{_RECEIVERS})\s*\({_NO_SUBSCRIPTION}",
            "consumer",
            "CreateProcessor",
            TOPIC_KIND_QUEUE,
            _CLIENT,
        ),
        _call(
            rf"\bServiceBusTrigger(?:Attribute)?\s*\({_SUBSCRIPTION}",
            "consumer",
            "ServiceBusTrigger",
            TOPIC_KIND_TOPIC,
            _TRIGGER,
            ContractOrigin.ROUTE_REGISTRATION,
        ),
        _call(
            rf"\bServiceBusTrigger(?:Attribute)?\s*\({_NO_SUBSCRIPTION}",
            "consumer",
            "ServiceBusTrigger",
            TOPIC_KIND_QUEUE,
            _TRIGGER,
            ContractOrigin.ROUTE_REGISTRATION,
        ),
        # JS/TS (@azure/service-bus)
        _call(
            r"\.\s*createSender\s*\(",
            "provider",
            "createSender",
            TOPIC_KIND_QUEUE,
            _JS_CLIENT,
            extensions=JS_TS,
            name=_JS_ENTITY,
        ),
        _call(
            rf"\.\s*createReceiver\s*\({_JS_SUBSCRIPTION}",
            "consumer",
            "createReceiver",
            TOPIC_KIND_TOPIC,
            _JS_CLIENT,
            extensions=JS_TS,
            name=_JS_ENTITY,
        ),
        _call(
            rf"\.\s*createReceiver\s*\({_JS_NO_SUBSCRIPTION}",
            "consumer",
            "createReceiver",
            TOPIC_KIND_QUEUE,
            _JS_CLIENT,
            extensions=JS_TS,
            name=_JS_ENTITY,
        ),
        # Python (azure.servicebus)
        _call(
            r"\.\s*get_queue_sender\s*\(",
            "provider",
            "get_queue_sender",
            TOPIC_KIND_QUEUE,
            _PY_CLIENT,
            extensions=PYTHON,
            name=_PY_QUEUE_ENTITY,
        ),
        _call(
            r"\.\s*get_queue_receiver\s*\(",
            "consumer",
            "get_queue_receiver",
            TOPIC_KIND_QUEUE,
            _PY_CLIENT,
            extensions=PYTHON,
            name=_PY_QUEUE_ENTITY,
        ),
        _call(
            r"\.\s*get_topic_sender\s*\(",
            "provider",
            "get_topic_sender",
            TOPIC_KIND_TOPIC,
            _PY_CLIENT,
            extensions=PYTHON,
            name=_PY_TOPIC_ENTITY,
        ),
        _call(
            r"\.\s*get_subscription_receiver\s*\(",
            "consumer",
            "get_subscription_receiver",
            TOPIC_KIND_TOPIC,
            _PY_CLIENT,
            extensions=PYTHON,
            name=_PY_TOPIC_ENTITY,
        ),
    ),
)

__all__ = ["AZURE_SERVICE_BUS"]
