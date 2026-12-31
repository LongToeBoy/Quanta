"""MQTT nodes (paho-mqtt 2.x). The client runs paho's network thread; received messages are
handed to the engine loop and fanned out to every MQTT Receive Stream whose topic filter
matches. Each Receive node subscribes to its own filter, so no separate Subscribe step is
needed."""
from __future__ import annotations

import asyncio
import collections
import json

from quanta.sdk import EventOutput, Input, Node, NodeError, Output, Parameter

from .common import MQTT, LoopResource, client_tls, decode, register_type, tls_params, to_bytes

CAT = "Network/MQTT"


def _paho_client(client_id: str, transport: str, protocol: str):
    import paho.mqtt.client as mqtt
    proto = {"3.1.1": mqtt.MQTTv311, "5": mqtt.MQTTv5}[protocol]
    return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id, transport=transport, protocol=proto)


CLIENT_FACTORY = _paho_client  # tests replace this with a fake


def topic_matches(sub: str, topic: str) -> bool:
    s, t = sub.split("/"), topic.split("/")
    for i, part in enumerate(s):
        if part == "#":
            return True
        if i >= len(t) or (part != "+" and part != t[i]):
            return False
    return len(s) == len(t)


class MqttClient(LoopResource):
    kind = "mqtt"

    def __init__(self, client, label: str) -> None:
        super().__init__(label)
        self.client = client
        self.connected = asyncio.Event()
        self.first: asyncio.Future = self.loop.create_future()
        self.subscribers: list[tuple[str, collections.deque, asyncio.Event]] = []
        self.received = self.published = self.dropped = 0
        self.last_error = ""
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message

    # paho thread -> loop
    def _call(self, fn, *a):
        if not self.loop.is_closed():
            try:
                self.loop.call_soon_threadsafe(fn, *a)
            except RuntimeError:
                pass

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        failed = getattr(reason_code, "is_failure", False) or (isinstance(reason_code, int) and reason_code != 0)
        self._call(self._connected, not failed, str(reason_code))

    def _connected(self, ok: bool, why: str) -> None:
        if ok:
            self.connected.set()
            for (topic, qos), _q, _ev in self.subscribers:  # restore subscriptions after a reconnect
                self.client.subscribe(topic, qos)
        else:
            self.last_error = why
        if not self.first.done():
            self.first.set_result((ok, why))

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        self._call(self.connected.clear)

    def _on_message(self, client, userdata, msg):
        self._call(self._deliver, msg.topic, bytes(msg.payload), msg.qos, bool(msg.retain))

    def _deliver(self, topic, payload, qos, retain) -> None:
        self.received += 1
        for (sub, _qos), q, ev in self.subscribers:
            if topic_matches(sub, topic):
                if len(q) == q.maxlen:
                    self.dropped += 1
                q.append((topic, payload, qos, retain))
                ev.set()

    def add(self, topic: str, qos: int, size: int):
        entry = ((topic, qos), collections.deque(maxlen=size), asyncio.Event())
        self.subscribers.append(entry)
        self.client.subscribe(topic, qos)
        return entry

    def remove(self, entry) -> None:
        if entry in self.subscribers:
            self.subscribers.remove(entry)
            if not self.closed and not any(e[0][0] == entry[0][0] for e in self.subscribers):
                try:
                    self.client.unsubscribe(entry[0][0])
                except Exception:  # noqa: BLE001
                    pass

    def _close_now(self) -> None:
        for _, _, ev in self.subscribers:
            ev.set()
        try:
            self.client.disconnect()
        finally:
            self.client.loop_stop()

    def info(self):
        return {"connected": self.connected.is_set(), "subscriptions": sorted({e[0][0] for e in self.subscribers}),
                "received": self.received, "published": self.published, "dropped": self.dropped}


register_type(MQTT, MqttClient, "MQTT Client", "#8e24aa", "A connected MQTT client")


def _client():
    return {"client": Input(MQTT)}, {"client": Output(MQTT, description="the same client, for chaining")}


class MqttConnect(Node):
    """Connects to an MQTT broker and stays connected (paho reconnects automatically).
    ``password`` is a secret. Turn on ``tls`` for port 8883 brokers."""
    identifier = "quanta.network.mqtt_connect"
    display_name = "MQTT Connect"
    category = CAT
    side_effects = True
    run_in_thread = False
    outputs = {"client": Output(MQTT)}
    parameters = {"host": Parameter("string", default="127.0.0.1"),
                  "port": Parameter("int", default=1883, minimum=1, maximum=65535),
                  "client_id": Parameter("string", default="", description="empty = random"),
                  "username": Parameter("string", default=""),
                  "password": Parameter("secret", default=""),
                  "keepalive": Parameter("int", default=60, minimum=5, maximum=3600, unit="s"),
                  "protocol": Parameter("choice", default="3.1.1", choices=["3.1.1", "5"]),
                  "transport": Parameter("choice", default="tcp", choices=["tcp", "websockets"]),
                  "timeout": Parameter("float", default=10.0, minimum=0.1, maximum=600, unit="s"),
                  **tls_params()}

    async def process(self, inputs, ctx):
        p = self.parameters
        try:
            client = CLIENT_FACTORY(p["client_id"], p["transport"], p["protocol"])
        except ImportError:
            raise NodeError("paho-mqtt is not installed") from None
        if p["username"]:
            client.username_pw_set(p["username"], p["password"] or None)
        tls = client_tls(p)
        if tls is not None:
            client.tls_set_context(tls)
        c = ctx.own(MqttClient(client, f"{p['host']}:{p['port']}"))
        try:
            client.connect_async(p["host"], p["port"], p["keepalive"])
            client.loop_start()
            ok, why = await asyncio.wait_for(asyncio.shield(c.first), p["timeout"])
        except asyncio.TimeoutError:
            c.close("connect timed out")
            raise NodeError(f"no answer from the broker at {p['host']}:{p['port']} within {p['timeout']} s") from None
        except (OSError, ValueError) as exc:
            c.close(str(exc))
            raise NodeError(f"cannot connect to {p['host']}:{p['port']}: {exc}") from None
        if not ok:
            c.close(why)
            raise NodeError(f"the broker refused the connection: {why}")
        return {"client": c}


class MqttPublish(Node):
    """Publishes one message. dict and list payloads are sent as JSON. With QoS 1 or 2 it waits
    until the broker acknowledges (up to ``timeout``)."""
    identifier = "quanta.network.mqtt_publish"
    display_name = "MQTT Publish"
    category = CAT
    side_effects = True
    run_in_thread = False
    inputs = {**_client()[0], "payload": Input("core.any", optional=True),
              "topic": Input("core.string", optional=True, description="overrides the parameter")}
    outputs = _client()[1]
    parameters = {"topic": Parameter("string", default="quanta/out"),
                  "qos": Parameter("choice", default="0", choices=["0", "1", "2"]),
                  "retain": Parameter("bool", default=False),
                  "timeout": Parameter("float", default=10.0, minimum=0.1, maximum=600, unit="s")}

    async def process(self, inputs, ctx):
        c: MqttClient = inputs["client"]
        c.check()
        p = self.parameters
        topic = inputs.get("topic") or p["topic"]
        if not topic or "+" in topic or "#" in topic:
            raise NodeError(f"invalid publish topic {topic!r}")
        qos = int(p["qos"])
        info = c.client.publish(topic, to_bytes(inputs.get("payload")), qos, p["retain"])
        rc = getattr(info, "rc", 0)
        if rc:
            raise NodeError(f"publish failed (code {rc}); is the client connected?")
        if qos:
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, info.wait_for_publish, p["timeout"])
            if not info.is_published():
                raise NodeError(f"the broker did not acknowledge within {p['timeout']} s")
        c.published += 1
        return {"client": c}


class MqttReceive(Node):
    """Subscribes to ``topic`` (wildcards + and # allowed) and emits each message (a streaming
    node). ``parse_json`` also decodes JSON payloads to ``json``."""
    identifier = "quanta.network.mqtt_receive"
    display_name = "MQTT Receive Stream"
    category = CAT
    streaming = True
    run_in_thread = False
    inputs = _client()[0]
    outputs = {"topic": Output("core.string"), "payload": Output("core.bytes"), "text": Output("core.string"),
               "json": Output("core.any"), "retained": Output("core.bool")}
    event_outputs = {"received": EventOutput(description="payload: the message text (bytes without encoding)")}
    parameters = {"topic": Parameter("string", default="quanta/#"),
                  "qos": Parameter("choice", default="0", choices=["0", "1", "2"]),
                  "encoding": Parameter("string", default="utf-8"),
                  "parse_json": Parameter("bool", default=False),
                  "queue_size": Parameter("int", default=1024, minimum=1, maximum=1_000_000,
                                          description="messages kept while the workflow is busy; older dropped")}

    def setup(self, ctx):
        self._stream = None

    def cancel(self):
        if self._stream is not None:
            self._stream.cancel()

    async def process(self, inputs, ctx):
        c: MqttClient = inputs["client"]
        c.check()
        p = dict(self.parameters)
        if not p["topic"]:
            raise NodeError("topic is empty")
        if self._stream is not None:
            self._stream.cancel()
        enc = p["encoding"]

        async def body(stream):
            entry = c.add(p["topic"], int(p["qos"]), p["queue_size"])  # inside: a stream that never starts leaks nothing
            _, q, ev = entry
            try:
                while not c.closed:
                    if not q:
                        ev.clear()
                        await ev.wait()
                        continue
                    topic, payload, _qos, retain = q.popleft()
                    text = decode(payload, enc)
                    value = None
                    if p["parse_json"]:
                        try:
                            value = json.loads(text or payload)
                        except ValueError:
                            stream.count("invalid_json")
                    stream.count("messages")
                    await stream.emit({"topic": topic, "payload": payload, "text": text, "json": value,
                                       "retained": retain}, {"received": text if enc else payload})
            finally:
                c.remove(entry)
        self._stream = ctx.stream(body)


class MqttDisconnect(Node):
    """Disconnects now (owned clients also disconnect when the run ends)."""
    identifier = "quanta.network.mqtt_disconnect"
    display_name = "MQTT Disconnect"
    category = CAT
    side_effects = True
    run_in_thread = False
    inputs = _client()[0]
    outputs = {"closed": Output("core.bool")}

    async def process(self, inputs, ctx):
        return {"closed": inputs["client"].close(f"closed by {ctx.node_id}")}


MQTT_NODES = [MqttConnect, MqttPublish, MqttReceive, MqttDisconnect]
