"""Topic dialects: what each broker call reads, and what it refuses."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.workspace.extractors.topic import TopicExtractor
from repowise.core.workspace.origins import ContractOrigin


def _extract(tmp_path: Path, rel: str, content: str, alias: str = "svc"):
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return TopicExtractor().extract(tmp_path, alias)


# amqplib's `publish` and `consume` are read only in a file importing it.
_AMQP = "import amqp from 'amqplib';\n"


def _one(contracts, role: str):
    rows = [c for c in contracts if c.role == role]
    assert len(rows) == 1, rows
    return rows[0]


class TestKafka:
    def test_kafka_listener_consumer(self, tmp_path: Path) -> None:
        c = _one(
            _extract(tmp_path, "Consumer.java", '@KafkaListener(topics = "orders")\nvoid f() {}'),
            "consumer",
        )
        assert c.contract_id == "topic::orders"
        assert c.meta == {"topic": "orders", "broker": "kafka", "kind": "topic"}
        assert c.symbol_name == "@KafkaListener('orders')"

    def test_kafka_listener_reads_every_topic_of_an_array(self, tmp_path: Path) -> None:
        rows = _extract(
            tmp_path, "Consumer.java", '@KafkaListener(id = "g", topics = {"orders", "refunds"})'
        )
        assert sorted(c.contract_id for c in rows) == ["topic::orders", "topic::refunds"]

    def test_kafka_template_provider(self, tmp_path: Path) -> None:
        c = _one(
            _extract(tmp_path, "Publisher.java", 'kafkaTemplate.send("orders", p);'), "provider"
        )
        assert c.contract_id == "topic::orders"

    def test_kafkajs_producer_reads_the_topic_key(self, tmp_path: Path) -> None:
        c = _one(
            _extract(
                tmp_path, "producer.js", "await producer.send({ topic: 'payments', messages });"
            ),
            "provider",
        )
        assert c.contract_id == "topic::payments"

    def test_kafkajs_subscribe_reads_a_topics_array(self, tmp_path: Path) -> None:
        rows = _extract(
            tmp_path,
            "consumer.ts",
            "await consumer.subscribe({ topics: ['a.created', 'a.deleted'] });",
        )
        assert sorted(c.contract_id for c in rows) == ["topic::a.created", "topic::a.deleted"]

    def test_python_constant_folds(self, tmp_path: Path) -> None:
        src = 'ORDERS_TOPIC = "orders"\n\nproducer.produce(ORDERS_TOPIC, value=b"x")\n'
        c = _one(_extract(tmp_path, "pub.py", src), "provider")
        assert c.contract_id == "topic::orders"

    def test_a_name_assigned_twice_is_refused(self, tmp_path: Path) -> None:
        src = 'T = "a"\nT = "b"\nproducer.produce(T)\n'
        assert _extract(tmp_path, "pub.py", src) == []

    def test_kafka_listener_singular_topic_key(self, tmp_path: Path) -> None:
        c = _one(_extract(tmp_path, "C.java", '@KafkaListener(topic = "orders")'), "consumer")
        assert c.contract_id == "topic::orders"

    def test_kafkajs_subscribe_singular_topic(self, tmp_path: Path) -> None:
        src = "await consumer.subscribe({ topic: 'orders' });"
        c = _one(_extract(tmp_path, "c.ts", src), "consumer")
        assert c.contract_id == "topic::orders"

    def test_confluent_produce_topic_keyword(self, tmp_path: Path) -> None:
        src = "producer.produce(topic='orders', value=b'x')\n"
        c = _one(_extract(tmp_path, "p.py", src), "provider")
        assert c.contract_id == "topic::orders"

    def test_an_array_keeps_the_elements_it_can_read(self, tmp_path: Path) -> None:
        rows = _extract(tmp_path, "C.java", '@KafkaListener(topics = {"orders", dynamicTopic})')
        assert [c.contract_id for c in rows] == ["topic::orders"]

    def test_a_spring_property_placeholder_is_refused(self, tmp_path: Path) -> None:
        assert _extract(tmp_path, "C.java", '@KafkaListener(topics = "${orders.topic}")') == []

    @pytest.mark.parametrize(
        ("rel", "src"),
        [
            ("pub.go", 'const Orders = "orders"\nc.ConsumePartition(Orders, 0, 0)\n'),
            (
                "Pub.java",
                'static final String ORDERS = "orders";\nkafkaTemplate.send(ORDERS, p);\n',
            ),
        ],
    )
    def test_constants_fold_in_go_and_java(self, tmp_path: Path, rel: str, src: str) -> None:
        assert [c.contract_id for c in _extract(tmp_path, rel, src)] == ["topic::orders"]

    def test_java_listener_shape_is_not_read_in_python(self, tmp_path: Path) -> None:
        assert _extract(tmp_path, "x.py", 'kafkaTemplate.send("orders", p)') == []


class TestRabbitMq:
    def test_send_to_queue_is_a_queue(self, tmp_path: Path) -> None:
        c = _one(
            _extract(tmp_path, "pub.ts", "channel.sendToQueue('ticket.sold', Buffer.from(x));"),
            "provider",
        )
        assert c.contract_id == "topic::ticket.sold"
        assert c.meta["kind"] == "queue"

    def test_publish_carries_exchange_and_routing_key(self, tmp_path: Path) -> None:
        src = _AMQP + "channel.publish('orders', 'order.created', body);"
        c = _one(_extract(tmp_path, "pub.ts", src), "provider")
        assert c.contract_id == "topic::orders"
        assert c.meta["kind"] == "exchange"
        assert c.meta["routing_key"] == "order.created"

    def test_publish_to_the_default_exchange_names_the_queue(self, tmp_path: Path) -> None:
        src = _AMQP + "channel.publish('', 'jobs', body);"
        c = _one(_extract(tmp_path, "pub.ts", src), "provider")
        assert c.contract_id == "topic::jobs"
        assert c.meta["kind"] == "queue"
        assert "routing_key" not in c.meta

    def test_two_routing_keys_on_one_exchange_are_two_rows(self, tmp_path: Path) -> None:
        src = _AMQP + "channel.publish('orders', 'a', b);\nchannel.publish('orders', 'b', b);\n"
        keys = sorted(c.meta["routing_key"] for c in _extract(tmp_path, "pub.ts", src))
        assert keys == ["a", "b"]

    def test_repeated_identical_call_is_one_row(self, tmp_path: Path) -> None:
        src = _AMQP + "channel.consume('jobs', a);\nchannel.consume('jobs', b);\n"
        assert len(_extract(tmp_path, "w.js", src)) == 1

    def test_bind_queue_is_a_binding_consumer_of_the_exchange(self, tmp_path: Path) -> None:
        c = _one(
            _extract(tmp_path, "w.js", "await channel.bindQueue('audit', 'orders', 'order.*');"),
            "consumer",
        )
        assert c.contract_id == "topic::orders"
        assert c.meta == {
            "topic": "orders",
            "broker": "rabbitmq",
            "kind": "binding",
            "routing_key": "order.*",
            "queue": "audit",
        }

    def test_pika_queue_bind_reads_keywords(self, tmp_path: Path) -> None:
        src = "channel.queue_bind(exchange='orders', queue='audit', routing_key='order.#')\n"
        c = _one(_extract(tmp_path, "w.py", src), "consumer")
        assert (c.contract_id, c.meta["queue"], c.meta["routing_key"]) == (
            "topic::orders",
            "audit",
            "order.#",
        )

    def test_pika_basic_publish_default_exchange(self, tmp_path: Path) -> None:
        src = "channel.basic_publish(exchange='', routing_key='jobs', body=b'x')\n"
        c = _one(_extract(tmp_path, "p.py", src), "provider")
        assert (c.contract_id, c.meta["kind"]) == ("topic::jobs", "queue")

    def test_bind_queue_with_an_unreadable_queue_binds_nothing(self, tmp_path: Path) -> None:
        src = "channel.bindQueue(q.queue, 'orders', 'order.*');"
        assert _extract(tmp_path, "w.js", src) == []

    def test_bind_queue_with_an_unreadable_pattern_is_marked(self, tmp_path: Path) -> None:
        src = "channel.bindQueue('audit', 'orders', pattern);"
        c = _one(_extract(tmp_path, "w.js", src), "consumer")
        assert c.meta["routing_key_unresolved"] is True
        assert "routing_key" not in c.meta

    def test_spring_convert_and_send_reads_the_routing_key(self, tmp_path: Path) -> None:
        src = 'rabbitTemplate.convertAndSend("orders", "order.created", event);'
        c = _one(_extract(tmp_path, "P.java", src), "provider")
        assert (c.contract_id, c.meta["kind"], c.meta["routing_key"]) == (
            "topic::orders",
            "exchange",
            "order.created",
        )

    def test_spring_two_argument_send_names_the_queue(self, tmp_path: Path) -> None:
        src = 'rabbitTemplate.convertAndSend("jobs", build(order, now));'
        c = _one(_extract(tmp_path, "P.java", src), "provider")
        assert (c.contract_id, c.meta["kind"]) == ("topic::jobs", "queue")
        assert "routing_key" not in c.meta
        assert "routing_key_unresolved" not in c.meta

    def test_spring_two_argument_send_of_a_cast_message_names_the_queue(
        self, tmp_path: Path
    ) -> None:
        src = 'rabbitTemplate.convertAndSend("jobs", (Object) order);'
        c = _one(_extract(tmp_path, "P.java", src), "provider")
        assert (c.contract_id, c.meta["kind"]) == ("topic::jobs", "queue")

    def test_spring_send_with_a_post_processor_keeps_its_exchange(self, tmp_path: Path) -> None:
        src = 'rabbitTemplate.convertAndSend("orders", "order.created", event, m -> tag(m, id));'
        c = _one(_extract(tmp_path, "P.java", src), "provider")
        assert (c.meta["kind"], c.meta["routing_key"]) == ("exchange", "order.created")

    @pytest.mark.parametrize(
        "args",
        [
            '"hello"',
            '"hello", m -> tag(m)',
            '"hello", (m) -> m',
            '"hello", (MessagePostProcessor) m -> m',
            '"hello", (MessagePostProcessor) (m) -> m',
            '"hello", (org.springframework.amqp.core.MessagePostProcessor) this::tag',
        ],
    )
    def test_spring_send_of_a_message_alone_names_nothing(self, tmp_path: Path, args: str) -> None:
        assert _extract(tmp_path, "P.java", f"rabbitTemplate.convertAndSend({args});") == []

    @pytest.mark.parametrize(
        "call",
        [
            "channel.basic_consume(queue='jobs', on_message_callback=cb)",
            "channel.basic_consume('jobs', cb)",
        ],
    )
    def test_pika_basic_consume(self, tmp_path: Path, call: str) -> None:
        c = _one(_extract(tmp_path, "w.py", call + "\n"), "consumer")
        assert (c.contract_id, c.meta["kind"]) == ("topic::jobs", "queue")

    def test_rabbit_listener_consumer(self, tmp_path: Path) -> None:
        c = _one(_extract(tmp_path, "W.java", '@RabbitListener(queues = "jobs")'), "consumer")
        assert (c.contract_id, c.meta["kind"]) == ("topic::jobs", "queue")

    @pytest.mark.parametrize(
        "call",
        [
            "channel.consume(`jobs.${env}`, h);",
            "channel.consume(queueName, h);",
            "channel.consume('jobs' + suffix, h);",
        ],
    )
    def test_a_name_not_settled_in_the_file_is_refused(self, tmp_path: Path, call: str) -> None:
        assert _extract(tmp_path, "w.js", _AMQP + call) == []

    def test_publish_and_consume_need_the_amqplib_import(self, tmp_path: Path) -> None:
        src = "channel.publish('orders', 'k', b);\nchannel.consume('jobs', h);\n"
        assert _extract(tmp_path, "w.ts", src) == []

    def test_any_channel_name_is_read_in_an_amqplib_file(self, tmp_path: Path) -> None:
        src = _AMQP + "await this.ch.consume('jobs', h);\n"
        assert _one(_extract(tmp_path, "w.ts", src), "consumer").contract_id == "topic::jobs"

    def test_send_to_queue_needs_no_import(self, tmp_path: Path) -> None:
        src = "currentChannel().sendToQueue('jobs', body);\n"
        assert _one(_extract(tmp_path, "w.ts", src), "provider").contract_id == "topic::jobs"

    def test_an_object_member_constant_folds(self, tmp_path: Path) -> None:
        src = (
            _AMQP
            + "export const QUEUES = { ticketSold: 'ticket.sold' } as const;\n"
            + "channel.consume(QUEUES.ticketSold, h);\n"
        )
        assert _one(_extract(tmp_path, "w.ts", src), "consumer").contract_id == "topic::ticket.sold"


class TestPhpAmqplib:
    _USE = "<?php\nuse PhpAmqpLib\\Message\\AMQPMessage;\n"

    def test_publish_to_an_exchange(self, tmp_path: Path) -> None:
        src = self._USE + "$channel->basic_publish($msg, 'orders', 'order.created');\n"
        c = _one(_extract(tmp_path, "Pub.php", src), "provider")
        assert (c.contract_id, c.meta["kind"], c.meta["routing_key"]) == (
            "topic::orders",
            "exchange",
            "order.created",
        )

    def test_publish_to_the_default_exchange_names_the_queue(self, tmp_path: Path) -> None:
        src = self._USE + "$channel->basic_publish($msg, '', 'jobs');\n"
        c = _one(_extract(tmp_path, "Pub.php", src), "provider")
        assert (c.contract_id, c.meta["kind"]) == ("topic::jobs", "queue")

    def test_consume_and_bind(self, tmp_path: Path) -> None:
        src = (
            self._USE
            + "$channel->queue_bind('audit', 'orders', 'order.*');\n"
            + "$channel->basic_consume('audit', '', false, true, false, false, $cb);\n"
        )
        rows = _extract(tmp_path, "Work.php", src)
        assert {(c.contract_id, c.meta["kind"]) for c in rows} == {
            ("topic::orders", "binding"),
            ("topic::audit", "queue"),
        }

    def test_nothing_without_the_library(self, tmp_path: Path) -> None:
        assert _extract(tmp_path, "X.php", "<?php\n$x->basic_publish($m, 'orders');\n") == []


class TestGoAmqp:
    _IMPORT = 'package main\n\nimport "github.com/streadway/amqp"\n\n'

    def test_publish_consume_and_a_bind_on_the_declared_queue(self, tmp_path: Path) -> None:
        src = self._IMPORT + (
            'q, err := ch.QueueDeclare("orders", true, false, false, false, nil)\n'
            'err = ch.QueueBind(q.Name, "orders", "robot-shop", false, nil)\n'
            'msgs, err := ch.Consume(q.Name, "", true, false, false, false, nil)\n'
            'ch.Publish("robot-shop", "order.created", false, false, msg)\n'
        )
        rows = {
            (c.role, c.contract_id, c.meta["kind"]): c for c in _extract(tmp_path, "main.go", src)
        }
        assert set(rows) == {
            ("consumer", "topic::robot-shop", "binding"),
            ("consumer", "topic::orders", "queue"),
            ("provider", "topic::robot-shop", "exchange"),
        }
        assert rows["consumer", "topic::robot-shop", "binding"].meta["queue"] == "orders"
        provider = rows["provider", "topic::robot-shop", "exchange"]
        assert provider.meta["routing_key"] == "order.created"

    def test_with_context_calls_skip_the_context(self, tmp_path: Path) -> None:
        src = 'import amqp "github.com/rabbitmq/amqp091-go"\n' + (
            'ch.PublishWithContext(ctx, "", "jobs", false, false, msg)\n'
            'ch.ConsumeWithContext(ctx, "jobs", "", true, false, false, false, nil)\n'
        )
        rows = {(c.role, c.contract_id, c.meta["kind"]) for c in _extract(tmp_path, "w.go", src)}
        assert rows == {("provider", "topic::jobs", "queue"), ("consumer", "topic::jobs", "queue")}

    @pytest.mark.parametrize(
        "declare",
        [
            'q, err := ch.QueueDeclare("", false, false, true, false, nil)\n',  # server-named
            'q, err := ch.QueueDeclare("a", true, false, false, false, nil)\n'
            'q, err = ch.QueueDeclare("b", true, false, false, false, nil)\n',
            "",  # declared in another file
            'q, err := ch.QueueDeclare("a", true, false, false, false, nil)\n'
            "q := other()\n",  # bound to something else too
            'q, err := ch.QueueDeclare("a", true, false, false, false, nil)\n'
            "func bind(ch *amqp.Channel, q amqp.Queue) {\n",  # a parameter of that name
            'q, err := ch.QueueDeclare("a", true, false, false, false, nil)\n'
            "for _, q := range queues {\n",  # a loop variable of that name
        ],
    )
    def test_an_unsettled_declared_queue_binds_nothing(self, tmp_path: Path, declare: str) -> None:
        src = self._IMPORT + declare + 'ch.QueueBind(q.Name, "", "logs", false, nil)\n'
        assert _extract(tmp_path, "main.go", src) == []

    def test_nothing_without_the_library(self, tmp_path: Path) -> None:
        src = 'package main\n\nch.Publish("orders", "k", false, false, msg)\nch.Consume("jobs")\n'
        assert _extract(tmp_path, "main.go", src) == []


class TestDeclaredQueues:
    def test_amqplib_assert_queue_names_the_bound_and_consumed_queue(self, tmp_path: Path) -> None:
        src = _AMQP + (
            "const q = await ch.assertQueue('audit');\n"
            "await ch.bindQueue(q.queue, 'orders', 'order.*');\n"
            "await ch.consume(q.queue, h);\n"
        )
        rows = {
            (c.contract_id, c.meta["kind"], c.meta.get("queue"))
            for c in _extract(tmp_path, "w.ts", src)
        }
        assert rows == {("topic::orders", "binding", "audit"), ("topic::audit", "queue", None)}

    def test_pika_queue_declare_result_names_the_queue(self, tmp_path: Path) -> None:
        src = (
            "result = channel.queue_declare(queue='audit', durable=True)\n"
            "channel.queue_bind(exchange='orders', queue=result.method.queue)\n"
        )
        c = _one(_extract(tmp_path, "w.py", src), "consumer")
        assert (c.contract_id, c.meta["queue"]) == ("topic::orders", "audit")

    def test_another_member_of_the_result_is_not_the_queue(self, tmp_path: Path) -> None:
        src = _AMQP + "const q = await ch.assertQueue('audit');\nawait ch.consume(q.other, h);\n"
        assert _extract(tmp_path, "w.ts", src) == []


class TestPythonClassConstants:
    def test_pika_publish_reads_unspaced_class_constants_through_self(self, tmp_path: Path) -> None:
        src = (
            "import pika\n\nclass Publisher:\n"
            "    EXCHANGE='robot-shop'\n"
            "    ROUTING_KEY = 'orders'\n\n"
            "    def publish(self, msg):\n"
            "        self._channel.basic_publish(exchange=self.EXCHANGE,\n"
            "                                    routing_key=self.ROUTING_KEY, body=msg)\n"
        )
        c = _one(_extract(tmp_path, "rabbitmq.py", src), "provider")
        assert (c.contract_id, c.meta["routing_key"]) == ("topic::robot-shop", "orders")


_NATS_GO = 'import "github.com/nats-io/nats.go"\n'
_NATS_TS = "import { connect } from 'nats';\n"


class TestNats:
    def test_subscribe_and_publish(self, tmp_path: Path) -> None:
        src = _NATS_GO + 'nc.Subscribe("events.created", h)\nnc.Publish("events.deleted", d)\n'
        rows = _extract(tmp_path, "main.go", src)
        assert {(c.role, c.contract_id) for c in rows} == {
            ("consumer", "topic::events.created"),
            ("provider", "topic::events.deleted"),
        }
        assert {c.meta["kind"] for c in rows} == {"subject"}

    @pytest.mark.parametrize(
        ("rel", "src", "role"),
        [
            ("sub.py", 'import nats\nawait nc.subscribe("events.created", cb=h)\n', "consumer"),
            (
                "Pub.java",
                'import io.nats.client.Connection;\nnc.publish("events.created", data);',
                "provider",
            ),
            ("pub.ts", _NATS_TS + "nc.publish('events.created', sc.encode(x));", "provider"),
            (
                "pub.mjs",
                "import { connect } from '@nats-io/transport-node';\nnc.publish('events.created', x);",
                "provider",
            ),
            (
                "ws.js",
                'import { connect } from "nats.ws";\nnc.publish("events.created", x);',
                "provider",
            ),
            (
                "cjs.js",
                'const { connect } = require("nats");\nnc.publish("events.created", x);',
                "provider",
            ),
            (
                "aio.py",
                "from nats.aio.client import Client\nawait nc.publish('events.created', b)\n",
                "provider",
            ),
            (
                "deno.ts",
                'import { connect } from "npm:nats@2";\nnc.publish("events.created", x);',
                "provider",
            ),
        ],
    )
    def test_nats_in_other_languages(self, tmp_path: Path, rel: str, src: str, role: str) -> None:
        c = _one(_extract(tmp_path, rel, src), role)
        assert c.contract_id == "topic::events.created"

    @pytest.mark.parametrize(
        ("rel", "src"),
        [
            ("ably.ts", "import * as Ably from 'ably';\nclient.publish('orders', d);\n"),
            ("main.go", 'nc.Publish("events.created", d)\n'),
        ],
    )
    def test_nothing_without_a_nats_client(self, tmp_path: Path, rel: str, src: str) -> None:
        assert _extract(tmp_path, rel, src) == []

    def test_an_unrelated_receiver_is_not_nats(self, tmp_path: Path) -> None:
        assert _extract(tmp_path, "x.ts", _NATS_TS + "store.subscribe('state', h);") == []

    def test_bare_sub_is_not_a_nats_receiver(self, tmp_path: Path) -> None:
        assert _extract(tmp_path, "x.ts", _NATS_TS + "sub.subscribe('events.created', h);") == []

    @pytest.mark.parametrize("subject", ["events.*", "events.>"])
    def test_a_wildcard_subscription_is_a_pattern(self, tmp_path: Path, subject: str) -> None:
        src = _NATS_GO + f'nc.Subscribe("{subject}", h)\n'
        c = _one(_extract(tmp_path, "sub.go", src), "consumer")
        assert c.meta["pattern"] == "nats"

    def test_a_plain_subject_is_not_a_pattern(self, tmp_path: Path) -> None:
        src = _NATS_GO + 'nc.Subscribe("events.created", h)\n'
        c = _one(_extract(tmp_path, "sub.go", src), "consumer")
        assert "pattern" not in c.meta


class TestMqtt:
    @pytest.mark.parametrize(
        ("rel", "src"),
        [
            (
                "mqtt.js",
                "const mqtt = require('mqtt');\nclient.publish('home/kitchen/temp', v);\nclient.subscribe('home/#');\n",
            ),
            (
                "paho.py",
                "import paho.mqtt.client as mqtt\nclient.publish('home/kitchen/temp', v)\nclient.subscribe('home/#')\n",
            ),
            (
                "paho.java",
                'import org.eclipse.paho.client.mqttv3.MqttClient;\nclient.publish("home/kitchen/temp", v);\nclient.subscribe("home/#");\n',
            ),
            (
                "hivemq.java",
                'import com.hivemq.client.mqtt.MqttClient;\nclient.topic("home/kitchen/temp");\nclient.topicFilter("home/#");\n',
            ),
            (
                "app.cs",
                'using MQTTnet;\nbuilder.WithTopic("home/kitchen/temp");\nclient.SubscribeAsync("home/#");\n',
            ),
        ],
    )
    def test_mqtt_clients(self, tmp_path: Path, rel: str, src: str) -> None:
        rows = _extract(tmp_path, rel, src)
        pub = _one(rows, "provider")
        sub = _one(rows, "consumer")
        assert pub.contract_id == "topic::home/kitchen/temp"
        assert pub.meta["broker"] == "mqtt"
        assert "pattern" not in pub.meta
        assert sub.contract_id == "topic::home/#"
        assert sub.meta["broker"] == "mqtt"
        assert sub.meta["pattern"] == "mqtt"

    def test_nothing_without_an_mqtt_client(self, tmp_path: Path) -> None:
        src = "client.publish('home/kitchen/temp', v);\nclient.subscribe('home/#');\n"
        assert _extract(tmp_path, "plain.js", src) == []

    @pytest.mark.parametrize(
        ("rel", "src"),
        [
            (
                "hivemq.java",
                "import com.hivemq.client.mqtt.MqttClient;\n"
                'subtopic("x/y"); retopic("x/y"); $topic("x/y"); client.retopicFilter("x/#");\n',
            ),
            (
                "mqttnet.cs",
                'using MQTTnet;\nclient.ReSubscribeAsync("x/#"); builder.BuildWithTopic("x/y");\n',
            ),
        ],
    )
    def test_mqtt_method_suffixes_are_not_contracts(
        self, tmp_path: Path, rel: str, src: str
    ) -> None:
        assert _extract(tmp_path, rel, src) == []

    def test_plain_topic_is_not_a_pattern(self, tmp_path: Path) -> None:
        src = "const mqtt = require('mqtt');\nclient.subscribe('home/kitchen/temp');\n"
        sub = _one(_extract(tmp_path, "mqtt.js", src), "consumer")
        assert "pattern" not in sub.meta

    def test_single_level_wildcard_is_a_pattern(self, tmp_path: Path) -> None:
        src = "const mqtt = require('mqtt');\nclient.subscribe('home/+/temp');\n"
        sub = _one(_extract(tmp_path, "mqtt.js", src), "consumer")
        assert sub.meta["pattern"] == "mqtt"


class TestKafkaPattern:
    def test_topic_pattern_is_a_regex_subscription(self, tmp_path: Path) -> None:
        src = '@KafkaListener(topicPattern = "orders\\\\..*")\nvoid f() {}'
        c = _one(_extract(tmp_path, "C.java", src), "consumer")
        assert c.meta["pattern"] == "regex"
        assert c.meta["topic"] == "orders\\..*"  # the Java escape read as the regex it spells

    def test_a_topics_listener_is_not_a_pattern(self, tmp_path: Path) -> None:
        c = _one(_extract(tmp_path, "C.java", '@KafkaListener(topics = "a.*")'), "consumer")
        assert "pattern" not in c.meta


class TestBullMq:
    _IMPORT = "import { Queue, Worker } from 'bullmq';\n"

    def test_queue_and_worker(self, tmp_path: Path) -> None:
        src = self._IMPORT + "const q = new Queue('emails');\nnew Worker<Job>('emails', process);\n"
        rows = _extract(tmp_path, "q.ts", src)
        assert {(c.role, c.contract_id, c.meta["kind"]) for c in rows} == {
            ("provider", "topic::emails", "queue"),
            ("consumer", "topic::emails", "queue"),
        }

    def test_a_queue_class_of_another_library_is_not_bullmq(self, tmp_path: Path) -> None:
        assert _extract(tmp_path, "q.ts", "const q = new Queue('emails');\n") == []

    def test_nestjs_processor_and_inject_queue(self, tmp_path: Path) -> None:
        src = (
            "import { Processor, InjectQueue } from '@nestjs/bullmq';\n"
            "@Processor('audio')\nclass AudioProcessor {}\n"
            "constructor(@InjectQueue('audio') private q: Queue) {}\n"
        )
        rows = _extract(tmp_path, "audio.ts", src)
        assert {(c.role, c.contract_id) for c in rows} == {
            ("consumer", "topic::audio"),
            ("provider", "topic::audio"),
        }

    def test_a_flow_names_its_queue(self, tmp_path: Path) -> None:
        src = (
            self._IMPORT
            + "const flow = new FlowProducer();\n"
            + "flow.add({ name: 'j', queueName: 'renders' });\n"
        )
        assert _one(_extract(tmp_path, "f.ts", src), "provider").contract_id == "topic::renders"

    @pytest.mark.parametrize(
        "call",
        [
            "visit.process(async (job) => save(job.data));",
            "visit.process(6, async (job) => save(job.data));",
            'visit.process("job", async (job) => save(job.data));',
            'visit.process("job", 6, async (job) => save(job.data));',
        ],
    )
    def test_bull_queue_process_forms_emit_consumer(self, tmp_path: Path, call: str) -> None:
        src = (
            'const Queue = require("bull");\n'
            'const visit = new Queue("visit", { redis: {} });\n'
            f"{call}\n"
        )
        rows = _extract(tmp_path, "queues.js", src)
        assert {(c.role, c.contract_id, c.meta["broker"], c.meta["kind"]) for c in rows} == {
            ("provider", "topic::visit", "bullmq", "queue"),
            ("consumer", "topic::visit", "bullmq", "queue"),
        }

    def test_bee_queue_process_emits_consumer(self, tmp_path: Path) -> None:
        src = (
            "import Queue from 'bee-queue';\n"
            "const jobs = new Queue('emails');\n"
            "jobs.process(4, handleEmail);\n"
        )
        rows = _extract(tmp_path, "worker.ts", src)
        assert {(c.role, c.contract_id, c.meta["kind"]) for c in rows} == {
            ("provider", "topic::emails", "queue"),
            ("consumer", "topic::emails", "queue"),
        }

    def test_bull_queue_process_folds_constant_name_and_this_field(self, tmp_path: Path) -> None:
        src = (
            "import Queue from 'bull';\n"
            "const QUEUE_NAME = 'visit';\n"
            "const visit: Queue = new Queue<Job>(QUEUE_NAME);\n"
            "visit.process(handleVisit);\n"
            "class Runner {\n"
            "  constructor() {\n"
            "    this.audit = new Queue('audit');\n"
            "    this.audit.process(2, handleAudit);\n"
            "  }\n"
            "}\n"
        )
        rows = _extract(tmp_path, "queues.ts", src)
        assert {(c.role, c.contract_id) for c in rows} == {
            ("provider", "topic::visit"),
            ("consumer", "topic::visit"),
            ("provider", "topic::audit"),
            ("consumer", "topic::audit"),
        }

    def test_another_objects_process_is_not_a_consumer(self, tmp_path: Path) -> None:
        src = (
            'const Queue = require("bull");\n'
            'const visit = new Queue("visit");\n'
            "const other = makeRunner();\n"
            "other.process(fn);\n"
            "unbound.process(fn);\n"
            "holder.visit.process(fn);\n"
            "this.visit.process(fn);\n"
        )
        rows = _extract(tmp_path, "queues.js", src)
        assert [(c.role, c.contract_id) for c in rows] == [("provider", "topic::visit")]

    @pytest.mark.parametrize(
        "src",
        [
            (
                'const Queue = require("bull");\n'
                'let q = new Queue("a");\n'
                'q = new Queue("b");\n'
                "q.process(fn);\n"
            ),
            (
                'const Queue = require("bull");\n'
                'let q = new Queue("a");\n'
                'q = new Queue("a");\n'
                "q.process(fn);\n"
            ),
            (
                'const Queue = require("bull");\n'
                'let q = new Queue("a");\n'
                "q = otherQueue;\n"
                "q.process(fn);\n"
            ),
            (
                'const Queue = require("bull");\n'
                'const q = new Queue("a");\n'
                "function run(q) { q.process(fn); }\n"
            ),
        ],
    )
    def test_reassigned_or_shadowed_queue_variable_emits_no_consumer(
        self, tmp_path: Path, src: str
    ) -> None:
        rows = _extract(tmp_path, "queues.js", src)
        assert [c for c in rows if c.role == "consumer"] == []
        assert any(c.role == "provider" and c.contract_id == "topic::a" for c in rows)

    def test_bullmq_and_nest_do_not_read_queue_process(self, tmp_path: Path) -> None:
        bullmq_src = (
            "import { Queue } from 'bullmq';\n"
            "const visit = new Queue('visit');\n"
            "visit.process(fn);\n"
        )
        rows = _extract(tmp_path, "q.ts", bullmq_src)
        assert [(c.role, c.contract_id) for c in rows] == [("provider", "topic::visit")]

        nest_src = (
            "import { InjectQueue } from '@nestjs/bull';\n"
            "const visit = new Queue('visit');\n"
            "visit.process(fn);\n"
        )
        nest_rows = _extract(tmp_path, "nest.ts", nest_src)
        assert [c for c in nest_rows if c.role == "consumer"] == []

    def test_commented_process_is_not_a_consumer(self, tmp_path: Path) -> None:
        src = (
            'const Queue = require("bull");\n'
            '// const visit = new Queue("old");\n'
            'const visit = new Queue("visit");\n'
            "// visit.process(fn);\n"
        )
        rows = _extract(tmp_path, "queues.js", src)
        assert [(c.role, c.contract_id) for c in rows] == [("provider", "topic::visit")]

    def test_bull_subpath_import_emits_provider_and_consumer(self, tmp_path: Path) -> None:
        src = (
            "import Queue from 'bull/lib/queue';\n"
            "const emails = new Queue('emails');\n"
            "emails.process(handleEmail);\n"
        )
        rows = _extract(tmp_path, "subpath.ts", src)
        assert {(c.role, c.contract_id, c.meta["kind"]) for c in rows} == {
            ("provider", "topic::emails", "queue"),
            ("consumer", "topic::emails", "queue"),
        }

    def test_index_assignment_and_ternary_call_do_not_suppress_consumer(
        self, tmp_path: Path
    ) -> None:
        src = (
            'const Queue = require("bull");\n'
            'const visit = new Queue("visit");\n'
            "handlers[visit] = fn;\n"
            "const fallback = ok ? notify(visit) : () => 0;\n"
            "const alt = ok ? notify(visit) : { ok: true };\n"
            "const other = ok ? notify(visit) : x => x;\n"
            "visit.process(handleVisit);\n"
        )
        rows = _extract(tmp_path, "queues.js", src)
        assert {(c.role, c.contract_id) for c in rows} == {
            ("provider", "topic::visit"),
            ("consumer", "topic::visit"),
        }

    @pytest.mark.parametrize(
        "shadow",
        [
            "for await (const q of queues) { q.process(fn); }",
            "for (const { q } of items) { q.process(fn); }",
            "for await (const [q] of pairs) { q.process(fn); }",
            "function run({ q }) { q.process(fn); }",
            "const run = ([q]) => q.process(fn);",
            "const [q] = pair; q.process(fn);",
            "[q] = pair; q.process(fn);",
        ],
    )
    def test_loop_and_destructured_shadowing_emits_no_consumer(
        self, tmp_path: Path, shadow: str
    ) -> None:
        src = (
            'const Queue = require("bull");\n'
            'const q = new Queue("emails");\n'
            f"{shadow}\n"
        )
        rows = _extract(tmp_path, "shadow.js", src)
        assert [c for c in rows if c.role == "consumer"] == []
        assert any(c.role == "provider" and c.contract_id == "topic::emails" for c in rows)

    def test_invalid_process_calls_and_unresolved_queue_emit_no_consumer(
        self, tmp_path: Path
    ) -> None:
        src = (
            'const Queue = require("bull");\n'
            'const visit = new Queue("visit");\n'
            "const dynamic = new Queue(queueName);\n"
            'const s = "visit.process(fn)";\n'
            "visit.process();\n"
            "visit.process('a', 1, fn, extra);\n"
            "dynamic.process(fn);\n"
        )
        rows = _extract(tmp_path, "edge.js", src)
        assert [(c.role, c.contract_id) for c in rows] == [("provider", "topic::visit")]


class TestTemporal:
    @staticmethod
    def _ids(rows) -> set[tuple[str, str]]:
        assert all(c.meta["broker"] == "temporal" and c.meta["kind"] == "queue" for c in rows)
        return {(c.role, c.contract_id) for c in rows}

    def test_typescript_worker_and_client(self, tmp_path: Path) -> None:
        worker = (
            "import { Worker } from '@temporalio/worker';\n"
            "await Worker.create({ taskQueue: 'orders', workflowsPath, activities });\n"
        )
        client = (
            "import { Client } from '@temporalio/client';\n"
            "await client.workflow.start(placeOrder, { taskQueue: 'orders', workflowId });\n"
        )
        assert self._ids(_extract(tmp_path / "worker", "w.ts", worker)) == {
            ("consumer", "topic::orders")
        }
        assert self._ids(_extract(tmp_path / "api", "c.ts", client)) == {
            ("provider", "topic::orders")
        }

    def test_typescript_child_workflow_names_its_queue(self, tmp_path: Path) -> None:
        src = (
            "import { executeChild } from '@temporalio/workflow';\n"
            "await executeChild(refund, { taskQueue: 'refunds' });\n"
        )
        assert self._ids(_extract(tmp_path, "w.ts", src)) == {("provider", "topic::refunds")}

    def test_go_worker_and_client(self, tmp_path: Path) -> None:
        src = (
            'import "go.temporal.io/sdk/worker"\n'
            'w := worker.New(c, "orders", worker.Options{})\n'
            'opts := client.StartWorkflowOptions{ID: "id", TaskQueue: "billing"}\n'
        )
        assert self._ids(_extract(tmp_path, "main.go", src)) == {
            ("consumer", "topic::orders"),
            ("provider", "topic::billing"),
        }

    def test_java_worker_and_client(self, tmp_path: Path) -> None:
        src = (
            "import io.temporal.worker.WorkerFactory;\n"
            'Worker w = factory.newWorker("orders");\n'
            'WorkflowOptions.newBuilder().setTaskQueue("billing").build();\n'
        )
        assert self._ids(_extract(tmp_path, "A.java", src)) == {
            ("consumer", "topic::orders"),
            ("provider", "topic::billing"),
        }

    def test_python_worker_and_client(self, tmp_path: Path) -> None:
        src = (
            "from temporalio.worker import Worker\n"
            'w = Worker(client, task_queue="orders", workflows=[W])\n'
            'await client.start_workflow(W.run, id="i", task_queue="billing")\n'
        )
        assert self._ids(_extract(tmp_path, "m.py", src)) == {
            ("consumer", "topic::orders"),
            ("provider", "topic::billing"),
        }

    def test_dotnet_worker_and_client(self, tmp_path: Path) -> None:
        src = (
            "using Temporalio.Worker;\n"
            'var w = new TemporalWorker(c, new TemporalWorkerOptions("orders"));\n'
            "await c.StartWorkflowAsync(W.Run,\n"
            '    new WorkflowOptions(id: "i", taskQueue: "billing"));\n'
        )
        assert self._ids(_extract(tmp_path, "P.cs", src)) == {
            ("consumer", "topic::orders"),
            ("provider", "topic::billing"),
        }

    def test_a_queue_named_by_a_constant_folds(self, tmp_path: Path) -> None:
        src = (
            "import { Worker } from '@temporalio/worker';\n"
            "const QUEUE = 'orders';\n"
            "await Worker.create({ taskQueue: QUEUE });\n"
        )
        assert self._ids(_extract(tmp_path, "w.ts", src)) == {("consumer", "topic::orders")}

    def test_a_file_not_importing_temporal_is_not_read(self, tmp_path: Path) -> None:
        assert _extract(tmp_path, "w.ts", "await Worker.create({ taskQueue: 'orders' });\n") == []
        assert _extract(tmp_path, "w.py", 'w = Worker(client, task_queue="orders")\n') == []

    def test_a_queue_from_the_environment_is_refused(self, tmp_path: Path) -> None:
        src = (
            "import { Worker } from '@temporalio/worker';\n"
            "await Worker.create({ taskQueue: process.env.QUEUE });\n"
        )
        assert _extract(tmp_path, "w.ts", src) == []


class TestSpringExpressions:
    """``#{...}`` is evaluated at startup, so it names no destination in the file."""

    @pytest.mark.parametrize(
        "annotation",
        [
            '@KafkaListener(topics = "#{cfg.orders}")',
            '@RabbitListener(queues = "#{ordersQueue.name}")',
            '@JmsListener(destination = "#{cfg.orders}")',
            '@KafkaListener(topics = "orders-#{cfg.env}")',
        ],
    )
    def test_an_expression_is_counted_not_read(self, tmp_path: Path, annotation: str) -> None:
        (tmp_path / "L.java").write_text(f"{annotation}\nvoid f(String m) {{}}", encoding="utf-8")
        stats: dict[str, int] = {}
        assert TopicExtractor().extract(tmp_path, "svc", stats=stats) == []
        assert stats == {"topic_names_unresolved": 1}

    def test_a_literal_beside_an_expression_is_still_read(self, tmp_path: Path) -> None:
        src = '@KafkaListener(topics = {"#{cfg.orders}", "refunds"})\nvoid f(String m) {}'
        assert _one(_extract(tmp_path, "L.java", src), "consumer").contract_id == "topic::refunds"


class TestAws:
    def test_sqs_queue_url_names_its_last_segment(self, tmp_path: Path) -> None:
        src = (
            "const URL = 'https://sqs.eu-west-1.amazonaws.com/123456789012/orders';\n"
            "await sqs.send(new SendMessageCommand({ QueueUrl: URL, MessageBody: b }));\n"
            "await sqs.send(new ReceiveMessageCommand({ QueueUrl: `${base}/orders` }));\n"
        )
        rows = _extract(tmp_path, "q.ts", src)
        assert {(c.role, c.contract_id, c.meta["broker"]) for c in rows} == {
            ("provider", "topic::orders", "sqs"),
            ("consumer", "topic::orders", "sqs"),
        }

    def test_a_queue_url_written_as_a_condition_on_a_setting(self, tmp_path: Path) -> None:
        url = "process.env.Q ? `${process.env.Q}/orders` : '/orders'"
        src = f"new SendMessageCommand({{ QueueUrl: {url}, MessageBody: b }});\n"
        assert _one(_extract(tmp_path, "q.ts", src), "provider").contract_id == "topic::orders"

    def test_a_queue_url_from_the_environment_is_refused(self, tmp_path: Path) -> None:
        src = "new SendMessageCommand({ QueueUrl: process.env.QUEUE_URL, MessageBody: b });\n"
        assert _extract(tmp_path, "q.ts", src) == []

    def test_a_refused_name_is_counted_once_per_call_site(self, tmp_path: Path) -> None:
        (tmp_path / "q.ts").write_text(
            "new SendMessageCommand({ QueueUrl: process.env.QUEUE_URL, MessageBody: b });\n"
            "new SendMessageCommand({ QueueUrl: 'https://sqs.x/1/orders', MessageBody: b });\n"
            "// new SendMessageCommand({ QueueUrl: process.env.OLD_URL });\n",
            encoding="utf-8",
        )
        # One client.publish read alike by Redis and NATS is still one call.
        (tmp_path / "pub.js").write_text(
            "const redis = require('redis');\nconst nats = require('nats');\n"
            "client.publish(channelFor(user), msg);\n",
            encoding="utf-8",
        )
        stats: dict[str, int] = {}
        rows = TopicExtractor().extract(tmp_path, "svc", stats=stats)
        assert [c.contract_id for c in rows] == ["topic::orders"]
        assert stats == {"topic_names_unresolved": 2}

    def test_brace_headed_refusals_count_apart(self, tmp_path: Path) -> None:
        (tmp_path / "main.go").write_text(
            'import "github.com/segmentio/kafka-go"\n'
            'w := &kafka.Writer{Topic: os.Getenv("A")}\n'
            'r := kafka.NewReader(kafka.ReaderConfig{Topic: os.Getenv("B")})\n',
            encoding="utf-8",
        )
        stats: dict[str, int] = {}
        assert TopicExtractor().extract(tmp_path, "svc", stats=stats) == []
        assert stats == {"topic_names_unresolved": 2}

    def test_sns_topic_arn_names_its_last_field(self, tmp_path: Path) -> None:
        src = "new PublishCommand({ TopicArn: 'arn:aws:sns:eu-west-1:123:orders', Message: m });\n"
        c = _one(_extract(tmp_path, "p.ts", src), "provider")
        assert (c.contract_id, c.meta["broker"], c.meta["kind"]) == (
            "topic::orders",
            "sns",
            "topic",
        )

    def test_boto3_keywords(self, tmp_path: Path) -> None:
        src = "sqs.send_message(QueueUrl='https://sqs.x/1/jobs', MessageBody='x')\n"
        assert _one(_extract(tmp_path, "p.py", src), "provider").contract_id == "topic::jobs"

    def test_send_message_without_a_queue_url_is_not_sqs(self, tmp_path: Path) -> None:
        assert _extract(tmp_path, "bot.ts", "bot.sendMessage(chatId, 'hello');\n") == []


class TestRedis:
    _IMPORT = "import Redis from 'ioredis';\n"

    def test_publish_subscribe(self, tmp_path: Path) -> None:
        src = self._IMPORT + "pub.publish('scores', x);\nsub.subscribe('scores');\n"
        rows = _extract(tmp_path, "r.ts", src)
        assert {(c.role, c.contract_id, c.meta["broker"], c.meta["kind"]) for c in rows} == {
            ("provider", "topic::scores", "redis", "channel"),
            ("consumer", "topic::scores", "redis", "channel"),
        }

    def test_psubscribe_is_a_glob_pattern(self, tmp_path: Path) -> None:
        src = self._IMPORT + "sub.psubscribe('scores.*');\n"
        assert _one(_extract(tmp_path, "r.ts", src), "consumer").meta["pattern"] == "glob"

    def test_an_rxjs_subscribe_is_not_a_channel(self, tmp_path: Path) -> None:
        src = self._IMPORT + "obs$.subscribe((v) => log(v));\nstore.subscribe(handler);\n"
        assert _extract(tmp_path, "r.ts", src) == []

    def test_nothing_without_a_redis_client(self, tmp_path: Path) -> None:
        assert _extract(tmp_path, "r.ts", "emitter.publish('scores', x);\n") == []

    def test_a_redis_client_named_client_is_redis_not_nats(self, tmp_path: Path) -> None:
        src = "import { createClient } from 'redis';\nclient.publish('scores', x);\n"
        assert _one(_extract(tmp_path, "r.ts", src), "provider").meta["broker"] == "redis"

    def test_laravel_facade(self, tmp_path: Path) -> None:
        src = "<?php\nRedis::publish('scores', $x);\nRedis::subscribe(['scores', 'ranks'], $cb);\n"
        rows = _extract(tmp_path, "R.php", src)
        assert sorted((c.role, c.contract_id) for c in rows) == [
            ("consumer", "topic::ranks"),
            ("consumer", "topic::scores"),
            ("provider", "topic::scores"),
        ]


class TestRedisStreamsAndLanguages:
    """Redis in Go, Java and .NET, and streams: the shapes of issue #4662."""

    _GO = 'import "github.com/redis/go-redis/v9"\n'
    _LETTUCE = "import io.lettuce.core.api.sync.RedisCommands;\n"
    _JEDIS = "import redis.clients.jedis.Jedis;\n"
    _SPRING = "import org.springframework.data.redis.listener.RedisMessageListenerContainer;\n"
    _SE = "using StackExchange.Redis;\n"

    @staticmethod
    def _rows(contracts) -> set[tuple[str, str, str, str]]:
        return {
            (c.role, c.contract_id, c.meta["kind"], c.meta.get("pattern", "")) for c in contracts
        }

    # -- Go ---------------------------------------------------------------

    def test_go_pubsub(self, tmp_path: Path) -> None:
        src = self._GO + (
            'rdb.Publish(ctx, "orders", payload)\n'
            'sub := rdb.Subscribe(ctx, "orders", "refunds")\n'
            'rdb.PSubscribe(ctx, "audit.*")\n'
        )
        assert self._rows(_extract(tmp_path, "main.go", src)) == {
            ("provider", "topic::orders", "channel", ""),
            ("consumer", "topic::orders", "channel", ""),
            ("consumer", "topic::refunds", "channel", ""),
            ("consumer", "topic::audit.*", "channel", "glob"),
        }

    def test_go_xadd_reads_the_stream_field(self, tmp_path: Path) -> None:
        src = self._GO + 'rdb.XAdd(ctx, &redis.XAddArgs{Stream: "orders", Values: m})\n'
        c = _one(_extract(tmp_path, "pub.go", src), "provider")
        assert c.contract_id == "topic::orders"
        assert c.meta == {"topic": "orders", "broker": "redis", "kind": "stream"}
        assert c.symbol_name == "redis.XAdd('orders')"

    def test_go_xreadgroup_drops_the_ids_beside_the_streams(self, tmp_path: Path) -> None:
        src = self._GO + (
            "rdb.XReadGroup(ctx, &redis.XReadGroupArgs{Group: g, Consumer: c,\n"
            '  Streams: []string{"orders", "refunds", ">", ">"}})\n'
        )
        rows = _extract(tmp_path, "w.go", src)
        assert sorted(c.contract_id for c in rows) == ["topic::orders", "topic::refunds"]
        assert {c.role for c in rows} == {"consumer"}

    def test_go_constant_folds_into_a_stream_name(self, tmp_path: Path) -> None:
        src = self._GO + 'const Orders = "orders"\nrdb.XAdd(ctx, &redis.XAddArgs{Stream: Orders})\n'
        assert _one(_extract(tmp_path, "pub.go", src), "provider").contract_id == "topic::orders"

    def test_go_publish_needs_a_go_redis_import(self, tmp_path: Path) -> None:
        assert _extract(tmp_path, "bus.go", 'bus.Publish(ctx, "orders", payload)\n') == []

    def test_go_redis_under_its_former_import_path(self, tmp_path: Path) -> None:
        src = 'import "github.com/go-redis/redis/v8"\nrdb.Publish(ctx, "orders", p)\n'
        assert _one(_extract(tmp_path, "pub.go", src), "provider").contract_id == "topic::orders"

    # -- Java -------------------------------------------------------------

    def test_spring_convert_and_send(self, tmp_path: Path) -> None:
        src = (
            "import org.springframework.data.redis.core.StringRedisTemplate;\n"
            'redisTemplate.convertAndSend("orders", payload);\n'
            'stringRedisTemplate.convertAndSend("refunds", payload);\n'
        )
        rows = _extract(tmp_path, "Pub.java", src)
        assert sorted((c.contract_id, c.meta["broker"]) for c in rows) == [
            ("topic::orders", "redis"),
            ("topic::refunds", "redis"),
        ]

    def test_convert_and_send_on_a_rabbit_template_is_not_redis(self, tmp_path: Path) -> None:
        src = (
            "import org.springframework.data.redis.core.RedisTemplate;\n"
            'rabbitTemplate.convertAndSend("orders", payload);\n'
        )
        assert {c.meta["broker"] for c in _extract(tmp_path, "Pub.java", src)} == {"rabbitmq"}

    def test_spring_listener_container_topics(self, tmp_path: Path) -> None:
        src = self._SPRING + (
            'container.addMessageListener(a, new ChannelTopic("orders"));\n'
            'container.addMessageListener(a, new PatternTopic("audit.*"));\n'
        )
        assert self._rows(_extract(tmp_path, "Cfg.java", src)) == {
            ("consumer", "topic::orders", "channel", ""),
            ("consumer", "topic::audit.*", "channel", "glob"),
        }

    def test_a_channel_topic_with_no_listener_container_is_not_a_consumer(
        self, tmp_path: Path
    ) -> None:
        src = (
            "import org.springframework.data.redis.listener.ChannelTopic;\n"
            'ChannelTopic topic = new ChannelTopic("orders");\n'
        )
        assert _extract(tmp_path, "Pub.java", src) == []

    def test_lettuce_publish_and_subscribe(self, tmp_path: Path) -> None:
        src = self._LETTUCE + (
            'commands.publish("orders", msg);\npubsub.sync().subscribe("orders", "refunds");\n'
        )
        assert self._rows(_extract(tmp_path, "L.java", src)) == {
            ("provider", "topic::orders", "channel", ""),
            ("consumer", "topic::orders", "channel", ""),
            ("consumer", "topic::refunds", "channel", ""),
        }

    def test_jedis_subscribe_skips_the_listener(self, tmp_path: Path) -> None:
        src = self._JEDIS + (
            'jedis.subscribe(listener, "orders", "refunds");\n'
            'jedis.psubscribe(listener, "audit.*");\n'
            'jedis.publish("orders", msg);\n'
        )
        assert self._rows(_extract(tmp_path, "J.java", src)) == {
            ("provider", "topic::orders", "channel", ""),
            ("consumer", "topic::orders", "channel", ""),
            ("consumer", "topic::refunds", "channel", ""),
            ("consumer", "topic::audit.*", "channel", "glob"),
        }

    def test_java_streams(self, tmp_path: Path) -> None:
        src = self._LETTUCE + (
            'commands.xadd("orders", body);\n'
            'commands.xreadgroup(Consumer.from("g", "c"), StreamOffset.lastConsumed("refunds"));\n'
        )
        assert self._rows(_extract(tmp_path, "S.java", src)) == {
            ("provider", "topic::orders", "stream", ""),
            ("consumer", "topic::refunds", "stream", ""),
        }

    def test_jedis_xreadgroup_reads_the_stream_of_its_entry(self, tmp_path: Path) -> None:
        src = self._JEDIS + (
            'jedis.xreadGroup("g", "c", p, Map.entry("orders", StreamEntryID.XREADGROUP_UNDELIVERED_ENTRY));\n'
            'Map.entry("not-a-stream", "x");\n'
        )
        assert [c.contract_id for c in _extract(tmp_path, "J.java", src)] == ["topic::orders"]

    def test_spring_ops_for_stream(self, tmp_path: Path) -> None:
        src = "import org.springframework.data.redis.core.StringRedisTemplate;\n" + (
            'redisTemplate.opsForStream().add("orders", body);\n'
            "redisTemplate.opsForStream().add(record);\n"
        )
        rows = _extract(tmp_path, "S.java", src)
        assert self._rows(rows) == {("provider", "topic::orders", "stream", "")}

    def test_java_calls_need_a_redis_client_import(self, tmp_path: Path) -> None:
        src = 'bus.publish("orders", msg);\nbus.subscribe("orders");\nbus.xadd("orders", b);\n'
        assert _extract(tmp_path, "Bus.java", src) == []

    # -- .NET -------------------------------------------------------------

    def test_stackexchange_pubsub(self, tmp_path: Path) -> None:
        src = self._SE + (
            "await sub.PublishAsync(\n"
            '  new RedisChannel("orders", RedisChannel.PatternMode.Literal), msg);\n'
            'sub.Publish(RedisChannel.Literal("refunds"), msg);\n'
            'await sub.SubscribeAsync(RedisChannel.Pattern("audit.*"), h);\n'
            'sub.Subscribe("plain", h);\n'
        )
        assert self._rows(_extract(tmp_path, "Svc.cs", src)) == {
            ("provider", "topic::orders", "channel", ""),
            ("provider", "topic::refunds", "channel", ""),
            ("consumer", "topic::audit.*", "channel", "glob"),
            ("consumer", "topic::plain", "channel", ""),
        }

    def test_stackexchange_streams(self, tmp_path: Path) -> None:
        src = self._SE + (
            'await db.StreamAddAsync("orders", "k", "v");\n'
            'await db.StreamReadGroupAsync("refunds", "g", "c", ">");\n'
            'db.StreamRead(new[] { new StreamPosition("audit", "0") });\n'
        )
        assert self._rows(_extract(tmp_path, "Svc.cs", src)) == {
            ("provider", "topic::orders", "stream", ""),
            ("consumer", "topic::refunds", "stream", ""),
            ("consumer", "topic::audit", "stream", ""),
        }

    def test_a_dotnet_observable_is_not_a_channel(self, tmp_path: Path) -> None:
        src = self._SE + "events.Subscribe(e => log(e));\n"
        assert _extract(tmp_path, "Svc.cs", src) == []

    def test_dotnet_calls_need_stackexchange_redis(self, tmp_path: Path) -> None:
        assert _extract(tmp_path, "Svc.cs", 'bus.Publish("orders", m);\n') == []

    # -- JS and Python streams -------------------------------------------

    def test_xadd_in_js_and_python(self, tmp_path: Path) -> None:
        js = _extract(
            tmp_path, "p.ts", "import Redis from 'ioredis';\nr.xadd('orders', '*', 'k', 'v');\n"
        )
        py = _extract(tmp_path, "p.py", "import redis\nr.xadd('refunds', {'k': 'v'})\n")
        assert {(c.role, c.contract_id, c.meta["kind"]) for c in js + py} == {
            ("provider", "topic::orders", "stream"),
            ("provider", "topic::refunds", "stream"),
        }

    def test_node_redis_xreadgroup_reads_the_key(self, tmp_path: Path) -> None:
        src = "import { createClient } from 'redis';\nawait c.xReadGroup(g, n, { key: 'orders', id: '>' });\n"
        c = _one(_extract(tmp_path, "w.ts", src), "consumer")
        assert (c.contract_id, c.meta["kind"]) == ("topic::orders", "stream")

    # -- ends meeting -----------------------------------------------------

    def test_a_go_stream_producer_links_a_java_reader(self, tmp_path: Path) -> None:
        from repowise.core.workspace.matching import match_contracts

        go = _extract(
            tmp_path / "go-svc",
            "pub.go",
            self._GO + 'rdb.XAdd(ctx, &redis.XAddArgs{Stream: "orders", Values: m})\n',
            alias="go-svc",
        )
        java = _extract(
            tmp_path / "java-worker",
            "W.java",
            self._LETTUCE + 'commands.xreadgroup(c, StreamOffset.lastConsumed("orders"));\n',
            alias="java-worker",
        )
        links = match_contracts([*go, *java])
        assert [(lk.provider_repo, lk.consumer_repo, lk.contract_id) for lk in links] == [
            ("go-svc", "java-worker", "topic::orders")
        ]

    def test_a_dotnet_publisher_links_a_go_subscriber(self, tmp_path: Path) -> None:
        from repowise.core.workspace.matching import match_contracts

        cs = _extract(
            tmp_path / "cs",
            "Pub.cs",
            self._SE + 'await sub.PublishAsync(RedisChannel.Literal("orders"), msg);\n',
            alias="cs-svc",
        )
        go = _extract(
            tmp_path / "go",
            "sub.go",
            self._GO + 'rdb.Subscribe(ctx, "orders")\n',
            alias="go-svc",
        )
        links = match_contracts([*cs, *go])
        assert [(lk.provider_repo, lk.consumer_repo) for lk in links] == [("cs-svc", "go-svc")]

    def test_bullmq_keeps_its_own_kind(self, tmp_path: Path) -> None:
        src = "import { Queue } from 'bullmq';\nconst q = new Queue('orders');\nawait q.add('job', {});\n"
        assert {c.meta["broker"] for c in _extract(tmp_path, "q.ts", src)} <= {"bullmq"}


class TestNestMicroservices:
    _IMPORT = "import { EventPattern, MessagePattern, ClientProxy } from '@nestjs/microservices';\n"

    def test_handlers(self, tmp_path: Path) -> None:
        src = (
            self._IMPORT + "@EventPattern('ticket.sold')\nf() {}\n@MessagePattern('sum')\ng() {}\n"
        )
        rows = _extract(tmp_path, "c.ts", src)
        assert {(c.role, c.contract_id, c.meta["broker"]) for c in rows} == {
            ("consumer", "topic::ticket.sold", "nestjs"),
            ("consumer", "topic::sum", "nestjs"),
        }

    def test_a_client_proxy_emits_under_any_name(self, tmp_path: Path) -> None:
        src = (
            self._IMPORT
            + "constructor(@Inject('BILLING') private readonly billing: ClientProxy) {}\n"
            + "this.billing.emit('ticket.sold', t);\n"
            + "res.send('ok');\n"
        )
        c = _one(_extract(tmp_path, "s.ts", src), "provider")
        assert (c.contract_id, c.symbol_name) == (
            "topic::ticket.sold",
            "ClientProxy.emit('ticket.sold')",
        )

    def test_an_object_pattern_is_named_as_nest_serializes_it(self, tmp_path: Path) -> None:
        src = (
            self._IMPORT
            + "@MessagePattern({ role: 'math', cmd: 'sum' })\nf() {}\n"
            + "client: ClientProxy;\nthis.client.send({ cmd: 'sum', role: 'math' }, [1, 2]);\n"
        )
        rows = _extract(tmp_path, "m.ts", src)
        assert {c.contract_id for c in rows} == {'topic::{"cmd":"sum","role":"math"}'}
        assert {c.role for c in rows} == {"consumer", "provider"}

    def test_handlers_need_the_microservices_import(self, tmp_path: Path) -> None:
        assert _extract(tmp_path, "c.ts", "@EventPattern('x')\nf() {}\n") == []


class TestDapr:
    _USING = "using Dapr;\nusing Dapr.Client;\n"

    def test_topic_attribute_is_a_consumer(self, tmp_path: Path) -> None:
        src = self._USING + '[Topic("pubsub", "orders")]\npublic Task Handle(OrderPlaced e) { }\n'
        c = _one(_extract(tmp_path, "Orders.cs", src), "consumer")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_publish_event_on_a_dapr_client_is_a_provider(self, tmp_path: Path) -> None:
        src = (
            self._USING
            + "private readonly DaprClient daprClient;\n"
            + 'await daprClient.PublishEventAsync("pubsub", "orders", evt);\n'
        )
        c = _one(_extract(tmp_path, "Pub.cs", src), "provider")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_publish_event_on_another_receiver_is_not_read(self, tmp_path: Path) -> None:
        src = self._USING + 'await bus.PublishEventAsync("pubsub", "orders", evt);\n'
        assert _extract(tmp_path, "Other.cs", src) == []

    def test_topic_attribute_needs_the_dapr_import(self, tmp_path: Path) -> None:
        src = '[Topic("pubsub", "orders")]\npublic Task Handle(OrderPlaced e) { }\n'
        assert _extract(tmp_path, "NoDapr.cs", src) == []

    def test_a_named_topic_name_argument_is_read(self, tmp_path: Path) -> None:
        src = (
            self._USING
            + "private readonly DaprClient dapr;\n"
            + 'await dapr.PublishEventAsync("pubsub", topicName: "orders", evt);\n'
        )
        c = _one(_extract(tmp_path, "Named.cs", src), "provider")
        assert c.contract_id == "topic::orders"

    _SUBSCRIPTION = (
        "apiVersion: dapr.io/v2alpha1\n"
        "kind: Subscription\n"
        "metadata: \n"
        "  name: order-sub\n"
        "spec:\n"
        "  pubsubname: pubsub\n"
        "  topic: orders\n"
        "  routes: \n"
        "    default: /orders\n"
    )

    def test_a_subscription_manifest_is_a_consumer(self, tmp_path: Path) -> None:
        c = _one(_extract(tmp_path, "deploy/sub.yaml", self._SUBSCRIPTION), "consumer")
        assert (c.contract_id, c.meta["broker"], c.line) == ("topic::orders", "dapr", 7)

    def test_every_subscription_in_a_multi_document_file_is_read(self, tmp_path: Path) -> None:
        other = self._SUBSCRIPTION.replace("orders", "refunds")
        rows = _extract(tmp_path, "sub.yml", self._SUBSCRIPTION + "---\n" + other)
        assert {c.contract_id for c in rows} == {"topic::orders", "topic::refunds"}

    def test_only_a_dapr_subscription_is_read(self, tmp_path: Path) -> None:
        component = self._SUBSCRIPTION.replace("Subscription", "Component")
        foreign = self._SUBSCRIPTION.replace("dapr.io/v2alpha1", "example.com/v1")
        assert _extract(tmp_path, "component.yaml", component) == []
        assert _extract(tmp_path, "foreign.yaml", foreign) == []

    def test_a_broken_manifest_is_skipped(self, tmp_path: Path) -> None:
        assert _extract(tmp_path, "bad.yaml", "dapr.io: [unclosed\n  kind: Subscription") == []

    _JAVA_IMPORT = "import io.dapr.Topic;\nimport io.dapr.client.DaprClient;\n"

    def test_java_topic_annotation_is_a_consumer(self, tmp_path: Path) -> None:
        src = (
            self._JAVA_IMPORT
            + '@Topic(name = "orders", pubsubName = "pubsub")\n'
            + "public Mono<Void> handle(CloudEvent<String> e) { }\n"
        )
        c = _one(_extract(tmp_path, "Orders.java", src), "consumer")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_java_publish_event_on_a_dapr_client_is_a_provider(self, tmp_path: Path) -> None:
        src = (
            self._JAVA_IMPORT
            + "private DaprClient client;\n"
            + 'client.publishEvent("pubsub", "orders", evt).block();\n'
        )
        c = _one(_extract(tmp_path, "Pub.java", src), "provider")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_java_publish_event_on_another_receiver_is_not_read(self, tmp_path: Path) -> None:
        src = self._JAVA_IMPORT + 'bus.publishEvent("pubsub", "orders", evt);\n'
        assert _extract(tmp_path, "Other.java", src) == []

    def test_java_topic_annotation_needs_the_dapr_import(self, tmp_path: Path) -> None:
        src = '@Topic(name = "orders", pubsubName = "pubsub")\npublic void handle() { }\n'
        assert _extract(tmp_path, "NoDapr.java", src) == []

    _JS_IMPORT = "import { DaprClient, DaprServer } from '@dapr/dapr';\n"

    def test_js_pubsub_publish_on_a_dapr_client_is_a_provider(self, tmp_path: Path) -> None:
        src = (
            self._JS_IMPORT
            + "const client = new DaprClient({ daprHost });\n"
            + "await client.pubsub.publish(PUBSUB, 'orders', data);\n"
        )
        c = _one(_extract(tmp_path, "pub.ts", src), "provider")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_js_pubsub_subscribe_on_a_dapr_server_is_a_consumer(self, tmp_path: Path) -> None:
        src = (
            self._JS_IMPORT
            + "const server = new DaprServer({ serverHost });\n"
            + "await server.pubsub.subscribe('pubsub', 'orders', async (e) => {});\n"
        )
        c = _one(_extract(tmp_path, "sub.ts", src), "consumer")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_js_pubsub_publish_on_another_receiver_is_not_read(self, tmp_path: Path) -> None:
        src = self._JS_IMPORT + "await bus.pubsub.publish('pubsub', 'orders', data);\n"
        assert _extract(tmp_path, "other.ts", src) == []

    def test_js_pubsub_subscribe_on_another_receiver_is_not_read(self, tmp_path: Path) -> None:
        src = self._JS_IMPORT + "await bus.pubsub.subscribe('pubsub', 'orders', h);\n"
        assert _extract(tmp_path, "other_sub.ts", src) == []

    def test_js_pubsub_needs_the_dapr_import(self, tmp_path: Path) -> None:
        src = (
            "const client = new DaprClient({});\n"
            "await client.pubsub.publish('pubsub', 'orders', data);\n"
        )
        assert _extract(tmp_path, "nodapr.ts", src) == []

    _PY_IMPORT = "from dapr.clients import DaprClient\nfrom dapr.ext.grpc import App\n"

    def test_python_publish_event_is_a_provider(self, tmp_path: Path) -> None:
        src = (
            self._PY_IMPORT
            + "with DaprClient() as client:\n"
            + "    client.publish_event(pubsub_name='pubsub', topic_name='orders', data=d)\n"
        )
        c = _one(_extract(tmp_path, "pub.py", src), "provider")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_python_subscribe_decorator_is_a_consumer(self, tmp_path: Path) -> None:
        src = (
            self._PY_IMPORT
            + "app = App()\n"
            + "@app.subscribe(pubsub_name='pubsub', topic='orders')\n"
            + "def handle(event):\n"
            + "    pass\n"
        )
        c = _one(_extract(tmp_path, "sub.py", src), "consumer")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_python_subscribe_decorator_reads_a_positional_topic(self, tmp_path: Path) -> None:
        src = (
            self._PY_IMPORT
            + "app = App()\n"
            + "@app.subscribe('pubsub', 'orders')\n"
            + "def handle(event):\n"
            + "    pass\n"
        )
        c = _one(_extract(tmp_path, "pos_sub.py", src), "consumer")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_python_publish_event_needs_the_dapr_import(self, tmp_path: Path) -> None:
        src = "client.publish_event(pubsub_name='pubsub', topic_name='orders', data=d)\n"
        assert _extract(tmp_path, "nodapr.py", src) == []

    def test_python_subscribe_decorator_needs_the_dapr_import(self, tmp_path: Path) -> None:
        src = "@app.subscribe(pubsub_name='pubsub', topic='orders')\ndef handle(event):\n    pass\n"
        assert _extract(tmp_path, "nodapr_sub.py", src) == []

    def test_python_publish_event_reads_a_positional_topic(self, tmp_path: Path) -> None:
        src = (
            self._PY_IMPORT
            + "with DaprClient() as client:\n"
            + "    client.publish_event('pubsub', 'orders', d)\n"
        )
        c = _one(_extract(tmp_path, "pos.py", src), "provider")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_python_publish_event_is_read_with_only_the_grpc_import(self, tmp_path: Path) -> None:
        src = (
            "from dapr.ext.grpc import App\n"
            "client.publish_event(pubsub_name='pubsub', topic_name='orders', data=d)\n"
        )
        c = _one(_extract(tmp_path, "grpc_only.py", src), "provider")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_python_subscribe_is_read_with_only_the_clients_import(self, tmp_path: Path) -> None:
        src = (
            "from dapr.clients import DaprClient\n"
            "@app.subscribe(pubsub_name='pubsub', topic='orders')\n"
            "def handle(event):\n"
            "    pass\n"
        )
        c = _one(_extract(tmp_path, "clients_only.py", src), "consumer")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_python_fastapi_subscribe_decorator_is_a_consumer(self, tmp_path: Path) -> None:
        src = (
            "from dapr.ext.fastapi import DaprApp\n"
            "dapr_app = DaprApp(app)\n"
            "@dapr_app.subscribe(pubsub='pubsub', topic='orders')\n"
            "def handle(event):\n"
            "    pass\n"
        )
        c = _one(_extract(tmp_path, "fastapi_sub.py", src), "consumer")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_python_flask_dapr_subscribe_decorator_is_a_consumer(self, tmp_path: Path) -> None:
        src = (
            "from flask_dapr import DaprApp\n"
            "dapr_app = DaprApp(app)\n"
            "@dapr_app.subscribe(pubsub='pubsub', topic='orders')\n"
            "def handle(event):\n"
            "    pass\n"
        )
        c = _one(_extract(tmp_path, "flask_sub.py", src), "consumer")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_python_async_client_publish_event_is_a_provider(self, tmp_path: Path) -> None:
        src = (
            "from dapr.aio.clients import DaprClient\n"
            "async with DaprClient() as client:\n"
            "    await client.publish_event(pubsub_name='pubsub', topic_name='orders', data=d)\n"
        )
        c = _one(_extract(tmp_path, "async_pub.py", src), "provider")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_python_publish_event_definition_is_not_a_provider(self, tmp_path: Path) -> None:
        src = (
            self._PY_IMPORT
            + "async def publish_event(self, pubsub_name, topic_name='orders', data=None):\n"
            + "    pass\n"
        )
        assert not [c for c in _extract(tmp_path, "wrapper.py", src) if c.role == "provider"]

    def test_python_publish_event_needs_a_dapr_import_not_a_lookalike(self, tmp_path: Path) -> None:
        src = (
            "from daprlib import publish_event\n"
            "client.publish_event(pubsub_name='p', topic_name='orders', data=d)\n"
        )
        assert _extract(tmp_path, "daprlib.py", src) == []

    _GO_IMPORT = (
        "import (\n"
        '  dapr "github.com/dapr/go-sdk/client"\n'
        '  "github.com/dapr/go-sdk/service/common"\n'
        ")\n"
    )

    def test_go_publish_event_is_a_provider(self, tmp_path: Path) -> None:
        src = (
            self._GO_IMPORT
            + "client, err := dapr.NewClient()\n"
            + 'err = client.PublishEvent(ctx, "pubsub", "orders", data)\n'
        )
        c = _one(_extract(tmp_path, "pub.go", src), "provider")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_go_subscription_is_a_consumer(self, tmp_path: Path) -> None:
        src = (
            self._GO_IMPORT
            + "var sub = &common.Subscription{\n"
            + '  PubsubName: "pubsub",\n'
            + '  Topic:    "orders",\n'
            + '  Route:    "/checkout",\n'
            + "}\n"
        )
        c = _one(_extract(tmp_path, "sub.go", src), "consumer")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_go_publish_events_is_a_provider(self, tmp_path: Path) -> None:
        src = (
            self._GO_IMPORT
            + "client, err := dapr.NewClient()\n"
            + 'err = client.PublishEvents(ctx, "pubsub", "orders", events)\n'
        )
        c = _one(_extract(tmp_path, "pub_many.go", src), "provider")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_go_subscription_is_read_under_an_import_alias(self, tmp_path: Path) -> None:
        src = (
            "import (\n"
            '  daprcommon "github.com/dapr/go-sdk/service/common"\n'
            ")\n"
            'var sub = &daprcommon.Subscription{PubsubName: "pubsub", Topic: "orders"}\n'
        )
        c = _one(_extract(tmp_path, "alias_sub.go", src), "consumer")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_go_subscription_needs_the_service_common_import(self, tmp_path: Path) -> None:
        src = (
            'import dapr "github.com/dapr/go-sdk/client"\n'
            'var sub = &foo.Subscription{Topic: "orders"}\n'
        )
        assert not [c for c in _extract(tmp_path, "client_only.go", src) if c.role == "consumer"]

    def test_go_publish_event_needs_the_dapr_import(self, tmp_path: Path) -> None:
        src = 'err = client.PublishEvent(ctx, "pubsub", "orders", data)\n'
        assert _extract(tmp_path, "nodapr.go", src) == []

    def test_go_subscription_needs_the_dapr_import(self, tmp_path: Path) -> None:
        src = 'var sub = &common.Subscription{\n  Topic: "orders",\n}\n'
        assert _extract(tmp_path, "nodapr_sub.go", src) == []

    def test_go_subscription_slice_reads_every_element(self, tmp_path: Path) -> None:
        src = (
            self._GO_IMPORT
            + "var subs = []common.Subscription{\n"
            + '  {PubsubName: "pubsub", Topic: "orders"},\n'
            + '  {PubsubName: "pubsub", Topic: "refunds"},\n'
            + "}\n"
        )
        rows = _extract(tmp_path, "subs.go", src)
        assert sorted((c.role, c.contract_id, c.line) for c in rows) == [
            ("consumer", "topic::orders", 6),
            ("consumer", "topic::refunds", 7),
        ]

    def test_a_gcp_pubsub_subscription_is_not_a_dapr_one(self, tmp_path: Path) -> None:
        src = (
            self._GO_IMPORT
            + "sub := &pubsubpb.Subscription{\n"
            + '  Name:  "projects/p/subscriptions/s",\n'
            + '  Topic: "projects/p/topics/t",\n'
            + "}\n"
        )
        assert _extract(tmp_path, "gcp.go", src) == []

    def test_a_local_struct_with_a_pubsubname_field_is_not_a_subscription(
        self, tmp_path: Path
    ) -> None:
        src = (
            self._GO_IMPORT
            + 'cfg := Config{PubsubName: "pubsub", Topic: "orders"}\n'
            + 'cfg2 := &myapp.Settings{PubsubName: "pubsub", Topic: "orders"}\n'
        )
        assert _extract(tmp_path, "config.go", src) == []

    def test_go_subscription_is_bound_to_the_line_of_its_literal(self, tmp_path: Path) -> None:
        src = (
            self._GO_IMPORT
            + "var sub = &common.Subscription{\n"
            + '  PubsubName: "pubsub",\n'
            + '  Topic:      "orders",\n'
            + "}\n"
        )
        c = _one(_extract(tmp_path, "line.go", src), "consumer")
        assert (c.contract_id, c.line) == ("topic::orders", 5)

    def test_an_unresolved_go_subscription_topic_is_counted(self, tmp_path: Path) -> None:
        (tmp_path / "env_sub.go").write_text(
            self._GO_IMPORT
            + 'var sub = &common.Subscription{PubsubName: "pubsub", Topic: os.Getenv("T")}\n',
            encoding="utf-8",
        )
        stats: dict[str, int] = {}
        assert TopicExtractor().extract(tmp_path, "svc", stats=stats) == []
        assert stats == {"topic_names_unresolved": 1}

    def test_js_dapr_subscribe_route_names_a_topic(self, tmp_path: Path) -> None:
        src = (
            "app.get('/dapr/subscribe', (req, res) => {\n"
            "  res.json([{ pubsubname: 'pubsub', topic: 'orders', routes: { default: '/o' } }]);\n"
            "});\n"
        )
        c = _one(_extract(tmp_path, "server.js", src), "consumer")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_python_dapr_subscribe_route_names_a_topic(self, tmp_path: Path) -> None:
        src = (
            "@app.route('/dapr/subscribe', methods=['GET'])\n"
            "def subscribe():\n"
            "    return jsonify([{'pubsubname': 'pubsub', 'topic': 'orders'}])\n"
        )
        c = _one(_extract(tmp_path, "server.py", src), "consumer")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_go_dapr_subscribe_route_names_a_topic(self, tmp_path: Path) -> None:
        src = (
            'router.HandleFunc("/dapr/subscribe", handler)\n'
            "t := []subscription{\n"
            '    {PubsubName: "pubsub", Topic: "orders"},\n'
            "}\n"
        )
        c = _one(_extract(tmp_path, "server.go", src), "consumer")
        assert (c.contract_id, c.meta["broker"]) == ("topic::orders", "dapr")

    def test_a_subscription_object_needs_the_dapr_subscribe_route(self, tmp_path: Path) -> None:
        src = "const s = { pubsubname: 'pubsub', topic: 'orders' };\n"
        assert _extract(tmp_path, "nosub.js", src) == []

    def test_an_object_without_pubsubname_is_not_a_subscription(self, tmp_path: Path) -> None:
        src = "app.get('/dapr/subscribe', h);\nconst s = { topic: 'orders' };\n"
        assert _extract(tmp_path, "nopubsub.js", src) == []


class TestKafkaByReceiverType:
    """A client read on whatever name the file declares it with."""

    def test_kafka_template_under_any_name(self, tmp_path: Path) -> None:
        src = (
            "import org.springframework.kafka.core.KafkaTemplate;\n"
            "class Pub {\n"
            "  private final KafkaTemplate<String, Map<String, Object>> kt;\n"
            '  void f() { kt.send("orders", o); this.kt.send("refunds", o); other.send("x", o); }\n'
            "}\n"
        )
        rows = _extract(tmp_path, "Pub.java", src)
        assert sorted(c.contract_id for c in rows) == ["topic::orders", "topic::refunds"]
        assert {c.origin for c in rows} == {ContractOrigin.CLIENT_CALL}

    def test_a_kafka_template_bean_method_names_no_receiver(self, tmp_path: Path) -> None:
        src = (
            "import org.springframework.kafka.core.KafkaTemplate;\n"
            "KafkaTemplate<String, String> kafkaTemplate(ProducerFactory pf) { return null; }\n"
            'void f() { template.send("orders", o); }\n'
        )
        assert _extract(tmp_path, "Cfg.java", src) == []

    def test_kafka_clients_producer_record(self, tmp_path: Path) -> None:
        src = (
            "import org.apache.kafka.clients.producer.ProducerRecord;\n"
            'p.send(new ProducerRecord<>("payments", k, v));\n'
        )
        c = _one(_extract(tmp_path, "P.java", src), "provider")
        assert c.contract_id == "topic::payments"

    def test_confluent_python_on_a_member_and_a_local(self, tmp_path: Path) -> None:
        src = (
            "from confluent_kafka import Producer, Consumer\n"
            "class P:\n"
            "    def __init__(self, conf):\n"
            "        self._p = Producer(conf)\n"
            "        c = Consumer(conf)\n"
            "        c.subscribe(['shipments', 'returns'])\n"
            "    def go(self):\n"
            "        self._p.produce('invoices', value=b'x')\n"
        )
        rows = _extract(tmp_path, "pub.py", src)
        assert {(c.role, c.contract_id) for c in rows} == {
            ("consumer", "topic::shipments"),
            ("consumer", "topic::returns"),
            ("provider", "topic::invoices"),
        }

    def test_a_qualified_constructor_is_read_only_through_confluent(self, tmp_path: Path) -> None:
        src = (
            "import confluent_kafka\n"
            "p = confluent_kafka.Producer(conf)\n"
            "p.produce('invoices')\n"
            "q = other.Producer(conf)\n"
            "q.produce('nothere')\n"
        )
        rows = _extract(tmp_path, "pub.py", src)
        assert [c.contract_id for c in rows] == ["topic::invoices"]

    def test_a_producer_class_without_confluent_is_not_read(self, tmp_path: Path) -> None:
        src = "p = Producer(conf)\np.produce('invoices')\n"
        assert _extract(tmp_path, "pub.py", src) == []

    def test_kafka_python_and_aiokafka(self, tmp_path: Path) -> None:
        src = (
            "from kafka import KafkaProducer, KafkaConsumer\n"
            "from aiokafka import AIOKafkaProducer\n"
            "pub = KafkaProducer(bootstrap_servers='b')\n"
            "pub.send('audit', b'x')\n"
            "aio = AIOKafkaProducer(bootstrap_servers='b')\n"
            "await aio.send_and_wait('metrics', b'x')\n"
            "cons = KafkaConsumer('a1', 'a2', group_id='g')\n"
        )
        rows = _extract(tmp_path, "kp.py", src)
        assert {(c.role, c.contract_id) for c in rows} == {
            ("provider", "topic::audit"),
            ("provider", "topic::metrics"),
            ("consumer", "topic::a1"),
            ("consumer", "topic::a2"),
        }

    def test_confluent_dotnet(self, tmp_path: Path) -> None:
        src = (
            "using Confluent.Kafka;\n"
            "public class Pub {\n"
            "  private readonly IProducer<Null, string> _producer;\n"
            "  public Pub(IConsumer<Ignore, string> consumer) {\n"
            '    consumer.Subscribe(new[] { "in.a", "in.b" });\n'
            "  }\n"
            "  void Build(ProducerConfig cfg) {\n"
            "    using var p = new ProducerBuilder<Null, string>(cfg).Build();\n"
            '    p.Produce("out.b", m);\n'
            "  }\n"
            '  async Task Go() { await _producer.ProduceAsync("out.a", m); }\n'
            "}\n"
        )
        rows = _extract(tmp_path, "Pub.cs", src)
        assert {(c.role, c.contract_id) for c in rows} == {
            ("consumer", "topic::in.a"),
            ("consumer", "topic::in.b"),
            ("provider", "topic::out.a"),
            ("provider", "topic::out.b"),
        }

    def test_dotnet_needs_the_confluent_import(self, tmp_path: Path) -> None:
        src = 'class P { IProducer<string> p; void F() { p.Produce("x", m); } }\n'
        assert _extract(tmp_path, "P.cs", src) == []

    def test_a_commented_out_send_is_not_read(self, tmp_path: Path) -> None:
        src = (
            "import org.springframework.kafka.core.KafkaTemplate;\n"
            "KafkaTemplate<String, String> kt;\n"
            '// kt.send("orders", o);\n'
        )
        assert _extract(tmp_path, "Pub.java", src) == []


class TestGoKafka:
    def test_sarama_message_and_consumer_group(self, tmp_path: Path) -> None:
        src = (
            'import "github.com/IBM/sarama"\n'
            'const Orders = "orders"\n'
            "var group sarama.ConsumerGroup\n"
            "msg := &sarama.ProducerMessage{Topic: Orders, Value: sarama.StringEncoder(b)}\n"
            'group.Consume(ctx, []string{"payments"}, h)\n'
        )
        rows = _extract(tmp_path, "main.go", src)
        assert {(c.role, c.contract_id) for c in rows} == {
            ("provider", "topic::orders"),
            ("consumer", "topic::payments"),
        }

    def test_segmentio_writer_and_reader(self, tmp_path: Path) -> None:
        src = (
            'import kafka "github.com/segmentio/kafka-go"\n'
            'w := &kafka.Writer{Addr: kafka.TCP("b"), Topic: "out"}\n'
            'r := kafka.NewReader(kafka.ReaderConfig{Brokers: []string{"b"}, Topic: "in"})\n'
        )
        rows = _extract(tmp_path, "main.go", src)
        assert {(c.role, c.contract_id) for c in rows} == {
            ("provider", "topic::out"),
            ("consumer", "topic::in"),
        }

    def test_franz_go(self, tmp_path: Path) -> None:
        src = (
            'import "github.com/twmb/franz-go/pkg/kgo"\n'
            'cl, _ := kgo.NewClient(kgo.ConsumeTopics("a", "b"))\n'
            'cl.Produce(ctx, &kgo.Record{Topic: "c", Value: v}, nil)\n'
        )
        rows = _extract(tmp_path, "main.go", src)
        assert {(c.role, c.contract_id) for c in rows} == {
            ("consumer", "topic::a"),
            ("consumer", "topic::b"),
            ("provider", "topic::c"),
        }

    def test_a_consume_without_a_topic_list_is_not_read(self, tmp_path: Path) -> None:
        src = 'import "github.com/IBM/sarama"\nvar g sarama.ConsumerGroup\ndb.Consume(ctx, "x")\n'
        assert _extract(tmp_path, "main.go", src) == []

    def test_a_segmentio_message_is_not_a_publish(self, tmp_path: Path) -> None:
        src = (
            'import kafka "github.com/segmentio/kafka-go"\n'
            'r.CommitMessages(ctx, kafka.Message{Topic: "in", Offset: 4})\n'
        )
        assert _extract(tmp_path, "main.go", src) == []

    def test_go_shapes_need_their_library(self, tmp_path: Path) -> None:
        src = (
            'w := &kafka.Writer{Topic: "out"}\n'
            'group.Consume(ctx, []string{"payments"}, h)\n'
            'r := kgo.Record{Topic: "c"}\n'
        )
        assert _extract(tmp_path, "main.go", src) == []


_SB = "using Azure.Messaging.ServiceBus;\n"


class TestAzureServiceBus:
    def test_a_sender_and_a_processor_meet_on_the_queue(self, tmp_path: Path) -> None:
        sender = (
            _SB + 'var sender = client.CreateSender("orders");\nawait sender.SendMessageAsync(m);\n'
        )
        processor = (
            _SB
            + 'var processor = client.CreateProcessor("orders", new ServiceBusProcessorOptions());\n'
            + 'var receiver = client.CreateReceiver("refunds");\n'
        )
        _extract(tmp_path, "sender/OrderPublisher.cs", sender)
        rows = _extract(tmp_path, "billing/OrderWorker.cs", processor)
        assert {(c.role, c.contract_id, c.meta["broker"], c.meta["kind"]) for c in rows} == {
            ("provider", "topic::orders", "azure_servicebus", "queue"),
            ("consumer", "topic::orders", "azure_servicebus", "queue"),
            ("consumer", "topic::refunds", "azure_servicebus", "queue"),
        }
        assert {c.origin for c in rows} == {ContractOrigin.CLIENT_CALL}

    @pytest.mark.parametrize(
        "call",
        [
            'client.CreateProcessor("orders", "billing")',
            'client.CreateProcessor("orders", "billing", new ServiceBusProcessorOptions())',
            'client.CreateReceiver("orders", billingSubscription)',
            'client.CreateSessionProcessor("orders", SubscriptionName, options)',
            'client.CreateReceiver(topicName: "orders", subscriptionName: "billing")',
        ],
    )
    def test_a_receive_naming_a_subscription_reads_a_topic(self, tmp_path: Path, call: str) -> None:
        c = _one(_extract(tmp_path, "Worker.cs", _SB + f"var r = {call};\n"), "consumer")
        assert (c.contract_id, c.meta["kind"]) == ("topic::orders", "topic")

    def test_functions_triggers_are_route_registrations(self, tmp_path: Path) -> None:
        src = (
            "public static class RefundFunction {\n"
            '    [Function("Refund")]\n'
            '    public static void Run([ServiceBusTrigger("refunds", Connection = "SB")] string msg) { }\n'
            '    [FunctionName("Audit")]\n'
            '    public static void Audit([ServiceBusTrigger("orders", "audit")] string msg) { }\n'
            "}\n"
        )
        rows = _extract(tmp_path, "RefundFunction.cs", src)
        assert {(c.role, c.contract_id, c.meta["kind"], c.origin) for c in rows} == {
            ("consumer", "topic::refunds", "queue", ContractOrigin.ROUTE_REGISTRATION),
            ("consumer", "topic::orders", "topic", ContractOrigin.ROUTE_REGISTRATION),
        }

    @pytest.mark.parametrize(
        "args", ['"%OrdersQueue%"', '"%OrdersTopic%", "billing"', '"orders-%Env%"']
    )
    def test_a_trigger_naming_an_app_setting_is_counted_not_read(
        self, tmp_path: Path, args: str
    ) -> None:
        src = f'public static void Run([ServiceBusTrigger({args}, Connection = "SB")] string m) {{ }}\n'
        (tmp_path / "Run.cs").write_text(src, encoding="utf-8")
        stats: dict[str, int] = {}
        assert TopicExtractor().extract(tmp_path, "svc", stats=stats) == []
        assert stats == {"topic_names_unresolved": 1}

    def test_a_commented_out_call_is_not_read(self, tmp_path: Path) -> None:
        src = (
            _SB
            + '// var sender = client.CreateSender("old-orders");\n/* client.CreateProcessor("x"); */\n'
        )
        assert _extract(tmp_path, "Old.cs", src) == []

    def test_client_calls_need_the_library_import(self, tmp_path: Path) -> None:
        src = 'var s = factory.CreateSender("orders");\nvar p = pool.CreateProcessor("jobs");\n'
        assert _extract(tmp_path, "Other.cs", src) == []


class TestCloudStream:
    def test_yaml_bindings_and_stream_bridge_pair(self, tmp_path: Path) -> None:
        (tmp_path / "src/main/resources").mkdir(parents=True)
        (tmp_path / "src/main/resources/application.yml").write_text(
            "spring:\n"
            "  cloud:\n"
            "    stream:\n"
            "      bindings:\n"
            "        chargeOrder-in-0:\n"
            "          destination: orders\n"
            "        orderCreated-out-0:\n"
            "          destination: orders\n",
            encoding="utf-8",
        )
        (tmp_path / "src/main/java/com/shop/orders").mkdir(parents=True)
        (tmp_path / "src/main/java/com/shop/orders/OrderPublisher.java").write_text(
            "class OrderPublisher {\n"
            "    private StreamBridge streamBridge;\n"
            "    void publish(Object e) {\n"
            '        streamBridge.send("orderCreated-out-0", e);\n'
            "    }\n"
            "}\n",
            encoding="utf-8",
        )
        rows = TopicExtractor().extract(tmp_path, "orders")
        assert {(c.role, c.contract_id, c.meta["broker"], c.origin) for c in rows} == {
            ("consumer", "topic::orders", "cloud_stream", ContractOrigin.ROUTE_REGISTRATION),
            ("provider", "topic::orders", "cloud_stream", ContractOrigin.ROUTE_REGISTRATION),
        }
        bridge_rows = [c for c in rows if c.file_path.endswith("OrderPublisher.java")]
        assert len(bridge_rows) == 1
        assert bridge_rows[0].role == "provider"
        assert bridge_rows[0].contract_id == "topic::orders"

    def test_binding_without_destination_produces_no_contract(self, tmp_path: Path) -> None:
        (tmp_path / "application.yml").write_text(
            "spring:\n"
            "  cloud:\n"
            "    stream:\n"
            "      bindings:\n"
            "        chargeOrder-in-0:\n"
            "          group: billing\n"
            "        orderCreated-out-0:\n"
            "          contentType: application/json\n",
            encoding="utf-8",
        )
        (tmp_path / "Publisher.java").write_text(
            'class P { StreamBridge b; void f() { b.send("orderCreated-out-0", x); } }\n',
            encoding="utf-8",
        )
        assert TopicExtractor().extract(tmp_path, "svc") == []

    def test_commented_out_stream_bridge_call_is_not_read(self, tmp_path: Path) -> None:
        (tmp_path / "application.yml").write_text(
            "spring:\n"
            "  cloud:\n"
            "    stream:\n"
            "      bindings:\n"
            "        orderCreated-out-0:\n"
            "          destination: orders\n",
            encoding="utf-8",
        )
        (tmp_path / "Publisher.java").write_text(
            "class P {\n"
            "    StreamBridge streamBridge;\n"
            "    void f() {\n"
            '        // streamBridge.send("orderCreated-out-0", x);\n'
            "    }\n"
            "}\n",
            encoding="utf-8",
        )
        rows = TopicExtractor().extract(tmp_path, "svc")
        assert [c for c in rows if c.file_path.endswith("Publisher.java")] == []


class TestEventBridge:
    def test_put_events_python_and_ts_pair_with_cdk_and_sam(self, tmp_path: Path) -> None:
        (tmp_path / "publish.py").write_text(
            "import boto3\n"
            "eb = boto3.client('events')\n"
            "eb.put_events(Entries=[{'Source': 'shop.orders', 'DetailType': 'OrderCreated', 'Detail': '{}'}])\n",
            encoding="utf-8",
        )
        (tmp_path / "publish.ts").write_text(
            "import { PutEventsCommand } from '@aws-sdk/client-eventbridge';\n"
            "await client.send(new PutEventsCommand({\n"
            "  Entries: [{ Source: 'shop.orders', DetailType: 'OrderUpdated', Detail: '{}' }],\n"
            "}));\n",
            encoding="utf-8",
        )
        (tmp_path / "billing-stack.ts").write_text(
            "import * as events from 'aws-cdk-lib/aws-events';\n"
            "new events.Rule(this, 'OrderRule', {\n"
            "  eventPattern: {\n"
            "    source: ['shop.orders'],\n"
            "    detailType: ['OrderCreated'],\n"
            "  },\n"
            "});\n",
            encoding="utf-8",
        )
        (tmp_path / "template.yaml").write_text(
            "Resources:\n"
            "  OrderRule:\n"
            "    Type: AWS::Events::Rule\n"
            "    Properties:\n"
            "      EventPattern:\n"
            "        source:\n"
            "          - shop.orders\n"
            "        detail-type:\n"
            "          - OrderUpdated\n"
            "  OnOrder:\n"
            "    Type: AWS::Serverless::Function\n"
            "    Properties:\n"
            "      Events:\n"
            "        Created:\n"
            "          Type: EventBridgeRule\n"
            "          Properties:\n"
            "            Pattern:\n"
            "              source:\n"
            "                - shop.orders\n"
            "              detail-type:\n"
            "                - OrderCreated\n",
            encoding="utf-8",
        )
        rows = TopicExtractor().extract(tmp_path, "svc")
        assert {(c.role, c.contract_id, c.meta["broker"], c.origin) for c in rows} == {
            ("provider", "topic::shop.orders/ordercreated", "eventbridge", ContractOrigin.CLIENT_CALL),
            ("provider", "topic::shop.orders/orderupdated", "eventbridge", ContractOrigin.CLIENT_CALL),
            ("consumer", "topic::shop.orders/ordercreated", "eventbridge", ContractOrigin.ROUTE_REGISTRATION),
            ("consumer", "topic::shop.orders/orderupdated", "eventbridge", ContractOrigin.ROUTE_REGISTRATION),
        }

    def test_commented_out_put_events_is_not_read(self, tmp_path: Path) -> None:
        src = (
            "import boto3\n"
            "# eb.put_events(Entries=[{'Source': 'shop.orders', 'DetailType': 'Old'}])\n"
        )
        assert _extract(tmp_path, "old.py", src) == []


class TestCelery:
    def test_decorators_and_callers_pair(self, tmp_path: Path) -> None:
        (tmp_path / "demoapp/tasks.py").parent.mkdir(parents=True)
        (tmp_path / "demoapp/tasks.py").write_text(
            "from celery import Celery, shared_task\n"
            "app = Celery('demo')\n"
            "@app.task(name='billing.charge')\n"
            "def charge(order_id):\n"
            "    pass\n"
            "@shared_task\n"
            "def send_receipt(order_id):\n"
            "    pass\n",
            encoding="utf-8",
        )
        (tmp_path / "shop").mkdir(parents=True)
        (tmp_path / "shop/views.py").write_text(
            "from demoapp.tasks import charge, send_receipt\n"
            "def checkout(req):\n"
            "    charge.delay(1)\n"
            "    send_receipt.apply_async(args=[1])\n"
            "    app.send_task('billing.refund', args=[1])\n",
            encoding="utf-8",
        )
        rows = TopicExtractor().extract(tmp_path, "svc")
        assert {(c.role, c.contract_id, c.meta["broker"], c.origin) for c in rows} == {
            ("consumer", "topic::billing.charge", "celery", ContractOrigin.ROUTE_REGISTRATION),
            ("consumer", "topic::demoapp.tasks.send_receipt", "celery", ContractOrigin.NAME_CONVENTION),
            ("provider", "topic::demoapp.tasks.charge", "celery", ContractOrigin.CLIENT_CALL),
            ("provider", "topic::demoapp.tasks.send_receipt", "celery", ContractOrigin.CLIENT_CALL),
            ("provider", "topic::billing.refund", "celery", ContractOrigin.CLIENT_CALL),
        }
        charge_consumer = next(c for c in rows if c.contract_id == "topic::billing.charge")
        assert charge_consumer.meta["task_path"] == "demoapp.tasks.charge"

    def test_commented_out_celery_call_is_not_read(self, tmp_path: Path) -> None:
        src = (
            "from demoapp.tasks import charge\n"
            "# charge.delay(1)\n"
            "# app.send_task('billing.charge')\n"
        )
        assert _extract(tmp_path, "views.py", src) == []

    def test_unresolved_delay_call_is_not_read(self, tmp_path: Path) -> None:
        src = "some_obj.delay(1)\n"
        assert _extract(tmp_path, "other.py", src) == []

