"""Azure Event Hubs: the JS/TS, Python and .NET clients, which name the hub when built.

The hub name's position depends on the client: second for a producer, third (after
the consumer group) for a JS/TS or .NET consumer, fourth for a .NET
``EventProcessorClient``. Python names it second or as ``eventhub_name=``, and by
keyword alone in ``from_connection_string``. A hub named only inside the
connection string (``EntityPath=``) is not read.
"""

from __future__ import annotations

import re

from ..langs import CSHARP, JS_TS, PYTHON
from ..strings import Arg
from .dialect import TopicCall, TopicDialect

_JS_NET = JS_TS | CSHARP
_JS_NET_CLIENT = ("@azure/event-hubs", "Azure.Messaging.EventHubs")
_PY_CLIENT = ("azure.eventhub",)
# `eventHubName:` is .NET's named argument.
_NET_KEY = ("eventHubName",)
_PY_KEY = ("eventhub_name",)


def _built(
    client: str, role: str, pos: int, extensions: frozenset[str] = _JS_NET
) -> TopicCall:
    """A JS/TS or .NET ``new <client>(...)`` naming the hub at *pos*."""
    return TopicCall(
        head=re.compile(rf"\bnew\s+(?:\w+\s*\.\s*)*{client}\s*\("),
        role=role,
        label=client,
        extensions=extensions,
        name=Arg(keys=_NET_KEY, pos=pos),
        requires=_JS_NET_CLIENT,
    )


def _python(call: str, role: str, pos: int | None = None) -> TopicCall:
    """A Python *call* naming the hub as ``eventhub_name=``, or positionally at *pos*."""
    return TopicCall(
        head=re.compile(rf"\b{re.escape(call)}\s*\("),
        role=role,
        label=call,
        extensions=PYTHON,
        name=Arg(keys=_PY_KEY, pos=pos),
        requires=_PY_CLIENT,
    )


AZURE_EVENT_HUBS = TopicDialect(
    name="azure_eventhubs",
    calls=(
        _built("EventHubProducerClient", "provider", 1),
        _built("EventHubConsumerClient", "consumer", 2),
        _built("EventProcessorClient", "consumer", 3, CSHARP),
        _python("EventHubProducerClient", "provider", 1),
        _python("EventHubConsumerClient", "consumer", 1),
        _python("EventHubProducerClient.from_connection_string", "provider"),
        _python("EventHubConsumerClient.from_connection_string", "consumer"),
    ),
)

__all__ = ["AZURE_EVENT_HUBS"]
